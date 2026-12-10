"""Feed every Nitro payload embedded in a built .bwmodule to Bitwig 6.1.7's own NitroFile reader.

GENESIS-authored glue (same check as host/nitro/genesis_preflight.py does for the
Note FX device). It runs inside the external builder working copy and uses its
document codec and upstream tools/host_compiler/NitroReadProbe.java against the
local Bitwig jars. Offline only: Bitwig is not launched.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("GENESIS_BUILDER_ROOT") or HERE.parents[1]).resolve()
for entry in (ROOT, ROOT / "scripts"):
    sys.path.insert(0, str(entry))
import compiler_profiles  # noqa: E402
from devices.common import document_graph as graph  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path)
    parser.add_argument("--compiler-inputs", type=Path, required=True)
    args = parser.parse_args()
    inputs, profile = compiler_profiles.validate_inputs(args.compiler_inputs)
    codec, _ = compiler_profiles.document_parser(inputs, profile)
    document = json.loads(subprocess.run([str(codec), "to-json", str(args.artifact)], check=True,
                                         capture_output=True, text=True, encoding="utf-8").stdout)
    payloads = []
    for atom in graph.iter_owned_objects(document["body"]):
        storage = atom.get("fields", {}).get("code_storage#10421")
        if storage and storage.get("value"):
            data = bytes(storage["value"])
            if data[:1] != b"\0" or atom["fields"]["is_code_storage_binary_ast#14616"]["value"] is not True:
                raise SystemExit("expected a binary Nitro AST with a zero storage prefix")
            compiler_profiles.unpack_ast(data[1:], profile)  # one complete raw-DEFLATE stream
            payloads.append(data[1:])
    with tempfile.TemporaryDirectory(prefix="genesis-grid-reader-") as temporary:
        stage = Path(temporary)
        subprocess.run([inputs["javac"], "--release", "17", "-d", str(stage),
                        str(ROOT / "tools/host_compiler/NitroReadProbe.java")], check=True)
        probes = []
        for index, payload in enumerate(payloads):
            probe = stage / f"payload-{index}.ast"
            probe.write_bytes(payload)
            probes.append(str(probe))
        classpath = os.pathsep.join((str(stage), inputs["jar"], inputs["libs"]))
        completed = subprocess.run([inputs["java"], "-cp", classpath, "NitroReadProbe", *probes],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace")
    ok = bool(payloads) and completed.returncode == 0
    detail = f"{len(payloads)} payload(s) accepted" if ok else (completed.stderr.strip() or "no payloads")[-800:]
    print(f"[{'pass' if ok else 'fail'}] Bitwig 6.1.7 NitroFile reader on embedded payloads: {detail}")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
