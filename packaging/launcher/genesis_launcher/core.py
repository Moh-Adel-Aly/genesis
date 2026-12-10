"""Non-GUI logic of the GENESIS launcher: paths, status checks, install. Stdlib only.

Mirrors packaging/GenesisPackaging.psm1 + install.ps1 so GENESIS.exe works without
PowerShell. Everything that touches the machine is injectable (paths, process list,
MIDI port list, key source) so tests run against fake folders.

Read-only except :func:`execute_install`, which only writes the component destinations,
backups and the install record (same JSON as install.ps1, so uninstall.ps1 can use it).
"""
from __future__ import annotations

import csv
import datetime as _dt
import glob
import hashlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Optional

log = logging.getLogger("genesis_launcher")

APP_VERSION = "0.1.0"
NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0  # CREATE_NO_WINDOW
TOKENS = ("RepoRoot", "Documents", "LocalAppData", "DeviceRoot", "ExtensionsDir", "BitwigDir")


# --------------------------------------------------------------------------- locations

def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def exe_dir() -> Path:
    """Folder of GENESIS.exe (frozen) or the repo root (source checkout)."""
    if frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


def documents_dir() -> Path:
    """The user's Documents folder (follows OneDrive/folder redirection)."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0:  # CSIDL_PERSONAL
            return Path(buf.value)
    return Path.home() / "Documents"


def local_appdata() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))


def state_dir() -> Path:
    return local_appdata() / "GENESIS"


def logs_dir() -> Path:
    return state_dir() / "logs"


@dataclass
class Bundle:
    """The manifest plus where each artifact comes from.

    Frozen exe: ``<_MEIPASS>/bundle`` holds manifest.json (with ``bundled``/``bundledFile``
    per component, written by stage_bundle.py), artifacts/ and docs/. Source checkout:
    packaging/manifest.json, artifacts at their manifest ``source`` paths.
    """
    root: Path
    manifest: dict
    is_bundle: bool

    @classmethod
    def load(cls, root: Optional[Path] = None) -> "Bundle":
        if root is None:
            if frozen():
                root = Path(getattr(sys, "_MEIPASS")) / "bundle"
            else:
                root = Path(__file__).resolve().parents[2]  # packaging/
        root = Path(root)
        m = json.loads((root / "manifest.json").read_text(encoding="utf-8-sig"))
        if m.get("schema") != "genesis-install-manifest/1":
            raise ValueError(f"unknown manifest schema {m.get('schema')!r}")
        return cls(root, m, bool(m.get("bundle")))

    def components(self) -> list[dict]:
        return list(self.manifest["components"])

    def artifact(self, comp: dict, paths: "Paths") -> Optional[Path]:
        if self.is_bundle:
            if not comp.get("bundled") or not comp.get("bundledFile"):
                return None
            return self.root / comp["bundledFile"]
        return Path(paths.expand(comp["source"]))

    def doc(self, name: str) -> Optional[Path]:
        for p in (self.root / "docs" / name, exe_dir() / "docs" / name):
            if p.exists():
                return p
        return None


@dataclass
class Paths:
    repo_root: Path
    documents: Path
    local_appdata: Path
    device_root: Path
    extensions_dir: Path
    bitwig_dir: Path
    patchbay_dir: Optional[Path]
    patchbay_state_dir: Path
    state_dir: Path
    dotenv: Path

    def expand(self, template: str) -> str:
        values = {"RepoRoot": self.repo_root, "Documents": self.documents, "LocalAppData": self.local_appdata,
                  "DeviceRoot": self.device_root, "ExtensionsDir": self.extensions_dir, "BitwigDir": self.bitwig_dir}
        out = template
        for k, v in values.items():
            out = out.replace("{" + k + "}", str(v))
        if re.search(r"\{[A-Za-z]+\}", out):
            raise ValueError(f"unresolved token in {template!r}")
        return out


def default_paths(manifest: dict, **override) -> Paths:
    docs = documents_dir()
    lad = local_appdata()
    h = manifest["host"]
    bw = Path(override.pop("bitwig_dir", None) or h["bitwig"]["installDir"])
    p = Paths(repo_root=exe_dir(), documents=docs, local_appdata=lad, device_root=Path(r"C:\BML-devices\genesis"),
              extensions_dir=docs / "Bitwig Studio" / "Extensions", bitwig_dir=bw, patchbay_dir=None,
              patchbay_state_dir=lad / "BML", state_dir=lad / "GENESIS", dotenv=exe_dir() / ".env")
    for k, v in override.items():
        setattr(p, k, Path(v) if v is not None else None)
    if p.patchbay_dir is None:
        p.patchbay_dir = find_patchbay(manifest)
    return p


def find_patchbay(manifest: dict, roots: Optional[Iterable[Path]] = None) -> Optional[Path]:
    """Patchbay unpack folder: the manifest default, else C:\\BML\\BML-*-windows, Downloads, Desktop."""
    launcher = manifest["host"]["patchbay"]["launcher"]
    cands = [Path(manifest["host"]["patchbay"]["installDir"])]
    if roots is None:
        roots = [Path(r"C:\BML"), Path.home() / "Downloads", Path.home() / "Desktop"]
    for r in roots:
        cands += sorted((Path(x) for x in glob.glob(str(r / "BML-*-windows"))), reverse=True)
    for c in cands:
        if (c / launcher).exists():
            return c
    return None


# --------------------------------------------------------------------------- small helpers

def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:  # shared read is the default on Windows for Python opens
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def list_processes() -> list[str]:
    """Image names of running processes (tasklist; no psutil needed)."""
    if sys.platform != "win32":
        return []
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True, timeout=15,
                             creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [row[0] for row in csv.reader(io.StringIO(out)) if row]



def bitwig_versions(host: dict) -> list:
    """Supported Bitwig builds, oldest first: the main entry plus host.bitwig.alsoSupported."""
    b = host["bitwig"]
    return [{"version": b["version"], "files": b["files"], "patchbayMap": b.get("patchbayMap")}] + \
        [dict(v) for v in b.get("alsoSupported", [])]


def installed_bitwig(bitwig_dir: Path, supported: list):
    """The supported entry whose files all match the installation, or None."""
    cache: dict = {}
    for v in supported:
        ok = True
        for f in v["files"]:
            p = bitwig_dir / f["path"]
            if not p.exists():
                ok = False
                break
            if p not in cache:
                cache[p] = sha256_file(p)
            if cache[p] != f["sha256"]:
                ok = False
                break
        if ok:
            return v
    return None


def patchbay_has_map(patchbay_dir: Path, build_key: str) -> bool:
    """True if <Patchbay>/maps holds a pack whose map.json targets build_key (e.g. windows-6.1.10)."""
    maps = patchbay_dir / "maps"
    if not maps.is_dir():
        return False
    for mj in maps.glob("*/map.json"):
        try:
            if json.loads(mj.read_text(encoding="utf-8")).get("target_build_key") == build_key:
                return True
        except (OSError, ValueError):
            continue
    return False

def bitwig_running(pattern: str, processes: Optional[list[str]] = None) -> list[str]:
    names = list_processes() if processes is None else processes
    rx = re.compile(pattern, re.I)
    return sorted({n for n in names if rx.search(re.sub(r"\.exe$", "", n, flags=re.I))})


def midi_input_names() -> tuple[Optional[list[str]], str]:
    """(names, how). Enumerates only; never opens a port. names=None when unavailable."""
    try:
        import mido
        return list(mido.get_input_names()), "MIDI"
    except Exception as exc:  # mido or python-rtmidi missing / no backend
        log.info("mido unavailable: %s", type(exc).__name__)
        return None, "unavailable"


def loopmidi_registry_ports(key: str) -> Optional[list[str]]:
    if sys.platform != "win32":
        return None
    import winreg
    sub = key.split("\\", 1)[1] if key.upper().startswith("HKCU:") else key
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as k:
            names, i = [], 0
            while True:
                try:
                    names.append(winreg.EnumValue(k, i)[0])
                    i += 1
                except OSError:
                    return names
    except OSError:
        return None


def port_present(want: str, names: Iterable[str]) -> bool:
    """Exact name or Windows MME index suffix ('GENESIS Pad 2')."""
    return any(n == want or re.fullmatch(re.escape(want) + r" \d+", n) for n in names)


def read_dotenv_has_key(path: Path, var: str) -> bool:
    if not path.exists():
        return False
    rx = re.compile(r"^\s*(?:export\s+)?" + re.escape(var) + r"\s*=\s*(.*)$")
    for line in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        m = rx.match(line)
        if m and m.group(1).strip().strip('"').strip("'").strip():
            return True
    return False


def credential_saved(target: str) -> bool:
    """cmdkey prints target names only, never the secret."""
    if sys.platform != "win32":
        return False
    try:
        out = subprocess.run(["cmdkey", f"/list:{target}"], capture_output=True, text=True, timeout=10,
                             creationflags=NO_WINDOW).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return re.search(r"(?mi)target=" + re.escape(target) + r"\s*$", out) is not None


KEY_MISSING = "missing (will prompt on first start)"


def api_key_source(manifest: dict, paths: Paths, environ=None,
                   saved: Optional[Callable[[str], bool]] = None) -> str:
    """env / .env / saved on this PC / missing. Never returns or logs the value."""
    k = manifest["host"]["apiKey"]
    env = os.environ if environ is None else environ
    if env.get(k["envVar"]):
        return "env"
    if any(read_dotenv_has_key(p, k["envVar"]) for p in (paths.dotenv, paths.state_dir / ".env")):
        return ".env"                           # same two places the service reads (config.env_file_candidates)
    if (saved or credential_saved)(k["credentialTarget"]):
        return "saved on this PC"
    return KEY_MISSING


# --------------------------------------------------------------------------- checks

@dataclass
class Check:
    id: str
    label: str
    status: str  # OK | WARN | FAIL | INFO
    detail: str

    def as_dict(self) -> dict:
        return {"id": self.id, "label": self.label, "status": self.status, "detail": self.detail}


def _props(path: Path) -> dict:
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().replace("\\:", ":").replace("\\\\", "\\")
    return out


def run_checks(bundle: Bundle, paths: Paths, *, processes: Optional[list[str]] = None,
               midi_names: Optional[Callable[[], tuple]] = None, key_source: Optional[str] = None,
               firewall: Optional[Callable[[str], Optional[bool]]] = None,
               firewall_skipped: Optional[bool] = None) -> list[Check]:
    m = bundle.manifest
    h = m["host"]
    out: list[Check] = []

    # Bitwig: one of the supported exact versions (jar hashes)
    bw = paths.bitwig_dir
    supported = bitwig_versions(h)
    names = " or ".join(v["version"] for v in supported)
    bitwig_match = None
    if not bw.exists():
        out.append(Check("bitwig", f"Bitwig Studio {names}", "FAIL", f"not found at {bw}"))
    else:
        bitwig_match = installed_bitwig(bw, supported)
        if bitwig_match is None:
            out.append(Check("bitwig", f"Bitwig Studio {names}", "FAIL",
                             f"installed Bitwig is not exactly {names}: update Bitwig to {supported[-1]['version']}"))
        else:
            out.append(Check("bitwig", f"Bitwig Studio {bitwig_match['version']}", "OK", str(bw)))
    running = bitwig_running(h["bitwig"]["processPattern"], processes)
    out.append(Check("bitwig_running", "Bitwig running", "INFO", ", ".join(running) if running else "no"))

    # Patchbay
    pb = paths.patchbay_dir
    if pb is None or not (pb / h["patchbay"]["launcher"]).exists():
        out.append(Check("patchbay", "Patchbay", "FAIL",
                         "not found (expected e.g. C:\\BML\\BML-0.36.0-dev.17-windows; see setup guide)"))
    else:
        ver = None
        info = pb / "BUILD-INFO.json"
        if info.exists():
            mm = re.search(r"BML-(.+?)-core\.zip", json.loads(info.read_text(encoding="utf-8")).get("loader", ""))
            ver = mm.group(1) if mm else None
        st = "OK" if ver == h["patchbay"]["version"] else "WARN"
        out.append(Check("patchbay", "Patchbay", st, f"{pb} (version {ver or '?'}; tested {h['patchbay']['version']})"))
        need = (bitwig_match or {}).get("patchbayMap")
        if need:
            if patchbay_has_map(pb, need):
                out.append(Check("patchbay_map", f"Patchbay map for Bitwig {bitwig_match['version']}", "OK", need))
            else:
                out.append(Check("patchbay_map", f"Patchbay map for Bitwig {bitwig_match['version']}", "FAIL",
                                 f"missing: download patchbay-map-{need}-....zip from Patchbay's Maps release, "
                                 "then Patchbay > Maps > Import Map..."))
        exe = str(bw / "Bitwig Studio.exe")
        props = _props(paths.patchbay_state_dir / "bml.properties")
        set_to = props.get("bitwig.executable", "")
        if set_to.lower() == exe.lower():
            out.append(Check("patchbay_bitwig", "Patchbay knows Bitwig", "OK", set_to))
        else:
            out.append(Check("patchbay_bitwig", "Patchbay knows Bitwig", "WARN",
                             f"Patchbay Settings: '{set_to or 'not set'}' (should be {exe})"))
    fw = h["patchbay"]["nitroDevicesFramework"]
    mod_json = (pb / "mods" / fw["id"] / "mod.json") if pb else None
    if mod_json is None or not mod_json.exists():
        out.append(Check("framework", fw["name"], "FAIL", "not found in the Patchbay folder"))
    else:
        v = json.loads(mod_json.read_text(encoding="utf-8")).get("mod", {}).get("version")
        enabled = _props(paths.patchbay_state_dir / "enabled-mods.properties").get(f"mod.{fw['id']}")
        if enabled == "false":
            out.append(Check("framework", fw["name"], "FAIL", "switched off in Patchbay (Mods page): tick it"))
        else:
            out.append(Check("framework", fw["name"], "OK" if v == fw["version"] else "WARN",
                             f"version {v} (tested {fw['version']})"))
        cfg = paths.patchbay_state_dir / "mods" / fw["id"] / "config.json"
        folders = json.loads(cfg.read_text(encoding="utf-8")).get("folders", []) if cfg.exists() else []
        root = str(paths.device_root).rstrip("\\").lower()
        hit = [f for f in folders if root == f.rstrip("\\").lower() or root.startswith(f.rstrip("\\").lower() + "\\")]
        if hit:
            out.append(Check("device_folder", "Device folder in Patchbay", "OK", f"{paths.device_root} (via {hit[0]})"))
        else:
            out.append(Check("device_folder", "Device folder in Patchbay", "WARN",
                             f"add {paths.device_root.parent} in Patchbay > Tools > Device Folders"))

    # loopMIDI: not needed (bank over device parameters). Only reported, never a failure.
    want = h["loopMidi"].get("ports", [])
    optional = h["loopMidi"].get("optionalPorts", [])
    names, how = (midi_names or midi_input_names)()
    if names is None:
        names = loopmidi_registry_ports(h["loopMidi"]["registryKey"])
        how = "loopMIDI settings"
    if want:   # a manifest that still requires ports (older bridge builds)
        if names is None:
            out.append(Check("loopmidi", "loopMIDI port", "WARN", "cannot list MIDI ports; is loopMIDI installed?"))
        else:
            missing = [p for p in want if not port_present(p, names)]
            out.append(Check("loopmidi", "loopMIDI port", "OK" if not missing else "FAIL",
                             f"{', '.join(want)} present ({how})" if not missing
                             else f"missing: {', '.join(missing)} ({how}); create it in loopMIDI while Bitwig is closed"))
    if optional:
        have = [p for p in optional if names is not None and port_present(p, names)]
        out.append(Check("loopmidi_optional", "loopMIDI (not needed)", "INFO",
                         f"not required; {len(have)} of {len(optional)} optional test ports present"))

    # Installed components vs bundled hashes
    for c in bundle.components():
        dst = Path(paths.expand(c["destination"]))
        label = f"{c['name']} installed"
        pinned = c.get("sha256")
        if not dst.exists():
            st = "FAIL" if c.get("required") else "INFO"
            out.append(Check(f"installed_{c['id']}", label, st, "not installed"))
        elif not pinned:
            out.append(Check(f"installed_{c['id']}", label, "WARN", "installed; this GENESIS.exe has no copy to compare"))
        elif sha256_file(dst) == pinned:
            out.append(Check(f"installed_{c['id']}", label, "OK", "matches this GENESIS.exe"))
        else:
            out.append(Check(f"installed_{c['id']}", label, "WARN", "different version installed: use Install / Update"))

    src = key_source if key_source is not None else api_key_source(m, paths)
    out.append(Check("api_key", "Anthropic API key", "OK" if src != KEY_MISSING else "INFO", src))

    from . import firewall as _fw
    fw_state = (firewall or firewall_rule_present)(h["firewallRuleName"])
    if firewall_skipped is None:
        firewall_skipped = bool(_read_launcher_settings().get("firewall_skipped"))
    row = _fw.check_detail(fw_state, firewall_skipped)
    if row is not None:
        out.append(Check("firewall", "Firewall block rule (58017)", *row))
    return out


def _read_launcher_settings() -> dict:
    try:
        return json.loads((state_dir() / "launcher.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def firewall_rule_present(name: str) -> Optional[bool]:
    """netsh read-only query; None when it cannot be determined."""
    from . import firewall as _fw
    return _fw.rule_present(name)


# --------------------------------------------------------------------------- install

class InstallRefused(Exception):
    pass


@dataclass
class Action:
    id: str
    name: str
    source: Path
    destination: Path
    sha256: str
    action: str  # copy | replace | up-to-date
    existing: Optional[str] = None


@dataclass
class Plan:
    actions: list[Action] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def plan_install(bundle: Bundle, paths: Paths, only: Optional[list[str]] = None) -> Plan:
    plan = Plan()
    for c in bundle.components():
        if only and c["id"] not in only:
            continue
        src = bundle.artifact(c, paths)
        if src is None or not src.exists():
            msg = f"{c['name']}: not included in this GENESIS.exe" if bundle.is_bundle else \
                f"{c['name']}: not built ({src})"
            (plan.errors if c.get("required") else plan.skipped).append(msg)
            continue
        pinned = c.get("sha256")
        if not pinned:
            plan.errors.append(f"{c['name']}: no pinned SHA-256")
            continue
        h = sha256_file(src)
        if h != pinned:
            plan.errors.append(f"{c['name']}: file is damaged (SHA-256 {h[:12]}... expected {pinned[:12]}...)")
            continue
        dst = Path(paths.expand(c["destination"]))
        existing = sha256_file(dst) if dst.exists() else None
        act = "copy" if existing is None else ("up-to-date" if existing == h else "replace")
        plan.actions.append(Action(c["id"], c["name"], src, dst, h, act, existing))
    return plan


def execute_install(plan: Plan, bundle: Bundle, paths: Paths, *, processes: Optional[list[str]] = None,
                    now: Optional[_dt.datetime] = None) -> list[str]:
    """Run a plan. Refuses while Bitwig runs or when the plan has errors. Returns log lines."""
    running = bitwig_running(bundle.manifest["host"]["bitwig"]["processPattern"], processes)
    if running:
        raise InstallRefused("Bitwig is running (" + ", ".join(running) + "). Close Bitwig, then try again.")
    if plan.errors:
        raise InstallRefused("; ".join(plan.errors))
    now = now or _dt.datetime.now()
    stamp = now.strftime("%Y%m%d-%H%M%S")
    lines = []
    rec_path = paths.state_dir / "install-record.json"
    record = json.loads(rec_path.read_text(encoding="utf-8-sig")) if rec_path.exists() else None
    entries = {f["id"]: f for f in (record or {}).get("files", [])}
    changed = False

    def save_record() -> None:
        paths.state_dir.mkdir(parents=True, exist_ok=True)
        m = bundle.manifest
        rec = {"package": m["package"]["name"], "version": m["package"]["version"],
               "updatedAt": now.isoformat(), "installedBy": "GENESIS.exe",
               "files": sorted(entries.values(), key=lambda e: e["id"])}
        tmp = rec_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(rec, indent=2), encoding="utf-8")
        os.replace(tmp, rec_path)

    for a in plan.actions:
        if a.action == "up-to-date":
            lines.append(f"{a.name}: already up to date")
            if a.id not in entries:
                entries[a.id] = {"id": a.id, "destination": str(a.destination), "sha256": a.sha256, "backup": None,
                                 "installedAt": now.isoformat()}
                changed = True
            continue
        a.destination.parent.mkdir(parents=True, exist_ok=True)
        backup = None
        if a.action == "replace":
            bdir = paths.state_dir / "backup" / stamp / a.id
            bdir.mkdir(parents=True, exist_ok=True)
            backup = bdir / a.destination.name
            shutil.copy2(a.destination, backup)
            if sha256_file(backup) != a.existing:
                raise OSError(f"backup of {a.destination} failed verification")
            lines.append(f"{a.name}: previous file saved to {backup}")
        tmp = a.destination.with_name(a.destination.name + ".genesis-tmp")
        shutil.copy2(a.source, tmp)
        if sha256_file(tmp) != a.sha256:
            tmp.unlink(missing_ok=True)
            raise OSError(f"copy of {a.name} failed verification")
        os.replace(tmp, a.destination)
        if sha256_file(a.destination) != a.sha256:
            raise OSError(f"{a.destination} failed verification after install")
        prev = entries.get(a.id, {}).get("backup")
        entries[a.id] = {"id": a.id, "destination": str(a.destination), "sha256": a.sha256,
                         "backup": prev or (str(backup) if backup else None), "installedAt": now.isoformat()}
        changed = True
        save_record()          # after every file: a later failure never leaves an untracked install
        lines.append(f"{a.name}: installed to {a.destination}")
    if changed:
        save_record()
    return lines


def read_install_record(paths: Paths) -> Optional[dict]:
    p = paths.state_dir / "install-record.json"
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def execute_uninstall(bundle: Bundle, paths: Paths, *, processes: Optional[list[str]] = None,
                      now: Optional[_dt.datetime] = None) -> list[str]:
    """Move the files GENESIS installed (install-record.json) to
    state_dir/backup/<stamp>-uninstall/<id>/. A file changed since install is left in place.
    Refuses while Bitwig runs. The firewall rule is handled separately (needs Windows permission)."""
    running = bitwig_running(bundle.manifest["host"]["bitwig"]["processPattern"], processes)
    if running:
        raise InstallRefused("Bitwig is running (" + ", ".join(running) + "). Close Bitwig, then try again.")
    rec = read_install_record(paths)
    if not rec or not rec.get("files"):
        return ["Nothing installed by GENESIS was found."]
    now = now or _dt.datetime.now()
    bdir = paths.state_dir / "backup" / (now.strftime("%Y%m%d-%H%M%S") + "-uninstall")
    lines, keep = [], []
    for f in rec["files"]:
        dst = Path(f["destination"])
        if not dst.exists():
            lines.append(f"{f['id']}: already gone ({dst})")
            continue
        if sha256_file(dst) != f.get("sha256"):
            lines.append(f"{f['id']}: changed since install, left in place ({dst})")
            keep.append(f)
            continue
        target = bdir / f["id"] / dst.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(dst), str(target))
        lines.append(f"{f['id']}: removed (kept a copy in {target})")
    rec_path = paths.state_dir / "install-record.json"
    if keep:
        rec["files"] = keep
        rec_path.write_text(json.dumps(rec, indent=2), encoding="utf-8")
    else:
        bdir.mkdir(parents=True, exist_ok=True)
        shutil.move(str(rec_path), str(bdir / "install-record.json"))
    return lines


# --------------------------------------------------------------------------- firewall text

def firewall_instructions(manifest: dict, paths: Paths) -> str:
    """Advanced/manual path (the normal path is the 'Add firewall rule' button)."""
    from . import firewall as _fw
    h = manifest["host"]
    name, port = h["firewallRuleName"], h["bridgePort"]
    add = "netsh " + _fw._cmdline(_fw.netsh_add_args(name, port))
    delete = "netsh " + _fw._cmdline(_fw.netsh_delete_args(name))
    return (
        "Bitwig's remote-control socket (TCP 58017, used by the GENESIS Bridge) listens on all\n"
        "network connections and cannot be limited to this PC. A firewall block rule stops other\n"
        "computers from reaching it. GENESIS on this PC keeps working: Windows Firewall does not\n"
        "filter connections inside this PC (loopback).\n\n"
        "Easiest: click 'Add firewall rule' and answer Yes when Windows asks.\n\n"
        "By hand: Start menu > type cmd > right-click > Run as administrator, then:\n\n"
        f"{delete}\n{add}\n\n"
        "To remove it later (also as administrator):\n"
        f"{delete}\n")


# --------------------------------------------------------------------------- self test

def selftest(bundle: Optional[Bundle] = None, paths: Optional[Paths] = None) -> dict:
    """Headless status report. Enumerates MIDI port names only, never opens a port,
    never connects to the bridge port and never installs anything."""
    bundle = bundle or Bundle.load()
    paths = paths or default_paths(bundle.manifest)
    checks = run_checks(bundle, paths)
    comps = [{"id": c["id"], "name": c["name"], "bundled": bool(bundle.artifact(c, paths) and
                                                                bundle.artifact(c, paths).exists()),
              "sha256": c.get("sha256")} for c in bundle.components()]
    plan = plan_install(bundle, paths)
    return {"app": "GENESIS launcher", "version": APP_VERSION, "frozen": frozen(),
            "bundle": str(bundle.root), "components": comps,
            "install_plan": [{"id": a.id, "action": a.action} for a in plan.actions],
            "install_plan_errors": plan.errors,
            "checks": [c.as_dict() for c in checks],
            "docs": {n: bool(bundle.doc(n)) for n in ("setup.md", "troubleshooting.md")}}
