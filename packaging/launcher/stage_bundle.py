"""Stage the data bundled into GENESIS.exe (called by packaging/build_exe.ps1).

Writes <out>/manifest.json (packaging/manifest.json + per component: bundled, bundledFile,
sha256, size), <out>/artifacts/<file>, <out>/docs/setup.md + troubleshooting.md.
A missing artifact is not an error: its component is marked "bundled": false.

    python packaging/launcher/stage_bundle.py --out packaging/build/stage \
        --artifact device=PATH --artifact bridge=PATH --artifact grid=PATH
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def sha256(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def stage(out: Path, artifacts: dict[str, Path], manifest_path: Path = REPO / "packaging" / "manifest.json",
          docs: tuple[Path, ...] = (REPO / "docs" / "setup.md", REPO / "docs" / "troubleshooting.md")) -> dict:
    if out.exists():
        shutil.rmtree(out)
    (out / "artifacts").mkdir(parents=True)
    (out / "docs").mkdir()
    m = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    m["bundle"] = True
    for c in m["components"]:
        src = artifacts.get(c["id"])
        if src is not None and src.is_dir():
            want = Path(c["destination"].replace("\\", "/")).name
            src = src / want if (src / want).exists() else None
        if src is None or not src.exists():
            c.update(bundled=False, bundledFile=None, sha256=None, size=None)
            continue
        name = Path(c["destination"].replace("\\", "/")).name
        shutil.copy2(src, out / "artifacts" / name)
        c.update(bundled=True, bundledFile=f"artifacts/{name}", sha256=sha256(src), size=src.stat().st_size,
                 builtFrom=str(src))
    for d in docs:
        if d.exists():
            shutil.copy2(d, out / "docs" / d.name)
    (out / "manifest.json").write_text(json.dumps(m, indent=2), encoding="utf-8")
    return m


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--artifact", action="append", default=[], help="id=path (file or folder)")
    a = ap.parse_args(argv)
    arts = {}
    for item in a.artifact:
        k, _, v = item.partition("=")
        if v:
            arts[k] = Path(v)
    m = stage(a.out, arts)
    for c in m["components"]:
        print(f"{c['id']:7s} {'bundled ' + c['sha256'] if c['bundled'] else 'NOT bundled'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
