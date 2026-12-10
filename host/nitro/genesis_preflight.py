"""GENESIS offline preflight for a Bitwig 6.1.7 Note FX, using the external builder's gates.

GENESIS-authored glue. Runs the pinned upstream `scripts/device_preflight.py`
(profile `bitwig-6.1.3-note-hybrid`, the only note profile upstream has) against
a 6.1.7 workspace, with one adaptation, then adds the 6.1.7 reader check.

Adaptation (and why): upstream's note-profile check `inspect_note_input_precision`
calls `decompile_nitrobin` on the compiled payload (device_preflight.py line 1144
at 9a0748c). On the 6.1.7 profile that payload is raw-DEFLATE
(`compiler_profiles.py`, `astCompression: raw-deflate`), so the unmodified gate
crashes with `NitroParseError: Expected leading bool flag (0x09/0x0A), got 0xA5`.
This wrapper inflates the payload with upstream's own
`compiler_profiles.unpack_ast` before that decompile, exactly as upstream's
6.1.7 collection conversion analyses unpacked ASTs (`build-617-collection.py`).
Nothing else in the gate is changed.

Extra 6.1.7 check: every Nitro payload embedded in the built document is fed
to Bitwig 6.1.7's own `NitroFile` reader through upstream's
`tools/host_compiler/NitroReadProbe.java` (the reader check of
`build-617-collection.py`). This still is not a host load or JIT.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile


def main() -> int:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--builder-root", type=Path, required=True)
    cli.add_argument("--workspace", type=Path, required=True)
    cli.add_argument("--compiler-inputs", type=Path, required=True)
    cli.add_argument("--report", type=Path, required=True)
    args = cli.parse_args()
    root = args.builder_root.resolve()
    for entry in (root, root / "scripts"):
        sys.path.insert(0, str(entry))
    os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, (str(root), os.environ.get("PYTHONPATH"))))

    import compiler_profiles
    import device_preflight

    inputs, profile = compiler_profiles.validate_inputs(args.compiler_inputs.resolve())
    if profile.get("astCompression") != "raw-deflate":
        raise SystemExit("this wrapper is only for raw-DEFLATE (6.1.7) profiles")
    upstream_decompile = device_preflight.decompile_nitrobin
    device_preflight.decompile_nitrobin = lambda payload: upstream_decompile(
        compiler_profiles.unpack_ast(payload, profile))

    result = device_preflight.preflight(args.workspace.resolve(), args.report.resolve(),
                                        compiler_inputs=args.compiler_inputs.resolve())
    for check in result["checks"]:
        print(f"[{check['status']}] {check['name']}: {check['detail']}")
    for finding in result["findings"]:
        location = finding["path"] + (f":{finding['line']}" if finding["line"] else "")
        print(f"[{finding['severity']}] {finding['rule']} {location}: {finding['message']}")
    print(f"Upstream gate result: {result['status'].upper()} ({result['decision']})")

    # 6.1.7 reader check on the gate's own artifact.
    reader = {"name": "Bitwig 6.1.7 NitroFile reader on embedded payloads", "status": "skip", "detail": "no artifact"}
    artifact = Path(result["artifact"]) if result.get("artifact") else None
    if artifact is not None and artifact.is_file():
        parser, _ = compiler_profiles.document_parser(inputs, profile)
        document = json.loads(subprocess.run([str(parser), "to-json", str(artifact)], check=True,
                                             capture_output=True, text=True, encoding="utf-8").stdout)
        payloads = []
        for atom in device_preflight.owned_objects(document["body"]):
            storage = atom.get("fields", {}).get("code_storage#10421")
            if storage and storage.get("value"):
                data = bytes(storage["value"])
                if data[:1] != b"\0" or atom["fields"]["is_code_storage_binary_ast#14616"]["value"] is not True:
                    raise SystemExit("expected a binary Nitro AST with a zero storage prefix")
                payloads.append(data[1:])
        with tempfile.TemporaryDirectory(prefix="genesis-reader-") as temporary:
            stage = Path(temporary)
            subprocess.run([inputs["javac"], "--release", "17", "-d", str(stage),
                            str(root / "tools/host_compiler/NitroReadProbe.java")], check=True)
            probes = []
            for index, payload in enumerate(payloads):
                compiler_profiles.unpack_ast(payload, profile)  # must be one complete raw-DEFLATE stream
                probe = stage / f"payload-{index}.ast"
                probe.write_bytes(payload)
                probes.append(str(probe))
            classpath = os.pathsep.join((str(stage), inputs["jar"], inputs["libs"]))
            completed = subprocess.run([inputs["java"], "-cp", classpath, "NitroReadProbe", *probes],
                                       capture_output=True, text=True, encoding="utf-8", errors="replace")
        ok = bool(payloads) and completed.returncode == 0
        reader = {"name": reader["name"], "status": "pass" if ok else "fail",
                  "detail": f"{len(payloads)} payload(s) accepted" if ok else (completed.stderr.strip() or "no payloads")[-800:]}
    print(f"[{reader['status']}] {reader['name']}: {reader['detail']}")

    passed = result["status"] == "pass" and reader["status"] == "pass"
    summary = {
        "schema": 1, "scope": "offline-only", "hostVerified": False,
        "builderRoot": str(root), "profileId": inputs["profileId"],
        "adaptation": "device_preflight.decompile_nitrobin wrapped with compiler_profiles.unpack_ast (raw-DEFLATE 6.1.7 payloads)",
        "upstreamGate": {"status": result["status"], "decision": result["decision"],
                         "artifactSha256": result["artifactSha256"]},
        "readerCheck": reader, "status": "pass" if passed else "fail",
    }
    report = json.loads(args.report.read_text(encoding="utf-8"))
    report["genesis"] = summary
    args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"GENESIS preflight result: {summary['status'].upper()} (artifact {result['artifactSha256']})")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
