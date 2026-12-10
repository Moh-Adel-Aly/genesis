"""Build the GENESIS Grid module (.bwmodule) for Bitwig Studio 6.1.7 (Windows x64).

GENESIS-authored glue. It runs *inside a scratch working copy* of the external
polarity/bitwig-devices builder (pinned commit, see host/nitro/README.md) and
imports that tree's Grid module helpers (devices/common/grid_module.py) at
build time. No polarity source is stored in the GENESIS repository;
host/nitro/build-genesis-grid.ps1 stages this folder into
<builder>/grid-modules/genesis-grid before running it.

Document shape = the shape upstream's Grid module gate accepts
(scripts/modulator_preflight.py grid_module_findings): a generic_module root
(class 1904), Grid input jacks (audio_destination_atom 2002) and decimal
controls (289) each feeding one input of one Nitro core (1721), and exactly
one Grid output jack (audio_source_atom 2000) reading the core's first
output. Storage: the 6.1.7 compiler's raw-DEFLATE AST payload, embedded
unchanged (as upstream grid-modules/*/build.py do).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("GENESIS_BUILDER_ROOT") or HERE.parents[1]).resolve()
if not (ROOT / "scripts" / "compiler_profiles.py").is_file():
    raise SystemExit(f"external builder tree not found at {ROOT}; set GENESIS_BUILDER_ROOT")
for entry in (ROOT, ROOT / "scripts"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

import compiler_profiles as compiler  # noqa: E402
import project_contracts  # noqa: E402
from devices.common import document_graph as graph  # noqa: E402
from devices.common.grid_module import (  # noqa: E402
    SIGNAL_COLOR, Jack, connected, control, jack_atom, owned, panel_item, settings,
)
from devices.common.hybrid_controls import compiled_ports, make_port  # noqa: E402
from devices.common.panel_helpers import obj, value as v  # noqa: E402
from devices.common.source_shell import nitro_port  # noqa: E402

MODULE_TYPE = "application/bitwig-module"
REVISION = 1
SORT_ORDER = 0
KEYWORDS = "genesis pitch gate velocity phase euclid sequencer"
UNPATCHED_PHASE = -16777216.0

# Port order must equal the component's declaration order (checked below).
JACKS = (Jack("PHASE", "Phase", default=UNPATCHED_PHASE), Jack("PLAY", "Play", 2, default=1.0))
OUTPUT = Jack("OUT", "Out")
# (preset identifier, name, panel title, default, minimum, maximum, smoothing)
CONTROLS = (
    ("grid.lane", "Lane", "Lane", 1.0, 0.0, 4.0, False),
    ("grid.signal", "Signal", "Signal", 0.0, 0.0, 2.0, False),
    ("rhythm.density", "Density", "Density", 0.4375, 0.0, 1.0, False),
)
EXPECTED_INPUTS = ("phase", "play", "lane", "signal", "density")
EXPECTED_OUTPUTS = ("out",)
WIDTH, HEIGHT = 71, 35
LEGEND = "Lane 0 Mst 1 Mel 2 Pad 3 Bas 4 Ctr  Sig 0 Pit 1 Gat 2 Vel"


def make_panel(ids, inputs, output, controls, name):
    items = []

    def label(text, rect, color=6):
        return panel_item(1683, "label_panel_item", rect, {
            "text#6219": v("String", text), "color#6520": v("Int16", color),
            "horizontal_alignment#6400": v("Byte", 1), "vertical_alignment#6401": v("Byte", 1),
        })

    def port(atom, jack, x):
        items.append(panel_item(2001, "port_panel_item", (x, 5, 5, 5), {
            "data_model#6220": v("ObjectRef", ids[id(atom)]), "attribute_id#11012": v("Byte", 255),
            "title#6241": v("String", ""), "tooltip_text#6867": v("String", jack.name),
            "related_attenuator#10547": v("NullObject"),
        }))

    items.append(label(name, (1, 0, WIDTH - 2, 5), SIGNAL_COLOR))
    for index, (atom, jack) in enumerate(zip(inputs, JACKS, strict=True)):
        port(atom, jack, 3 + 12 * index)
        items.append(label(jack.name, (12 * index, 10, 11, 4)))
    port(output, OUTPUT, WIDTH - 8)
    items.append(label("Out", (WIDTH - 11, 10, 11, 4)))
    for index, (atom, spec) in enumerate(zip(controls, CONTROLS, strict=True)):
        items.append(panel_item(1687, "knob_panel_item", (2 + 12 * index, 15, 11, 11), {
            "data_model#6220": v("ObjectRef", ids[id(atom)]), "attribute_id#11012": v("Byte", 255),
            "title#6241": v("String", spec[2]), "knob_size#6223": v("Byte", 1),
            "knob_style#7055": v("Byte", 3), "show_value_popup#10569": v("Bool", True),
        }))
    items.append(label(LEGEND, (1, 28, WIDTH - 2, 5)))
    root = obj(1681, "grid_panel_item", {
        "items#6221": owned(items), "border_style#6228": v("Byte", 1), "brightness#6245": v("Byte", 0),
        "title#6242": v("String", name), "show_title#6243": v("Bool", False),
        "title_color#6522": v("Int16", SIGNAL_COLOR),
    })
    return obj(1680, "panel", {
        "name#6211": v("String", "Main"), "root_item#6212": v("Object", root),
        "width#6232": v("Byte", WIDTH), "height#6233": v("Byte", HEIGHT), "expressions#6277": owned([]),
    })


def nitro_atom(payload, profile, x, y, links):
    name, ports = compiled_ports(compiler.unpack_ast(payload, profile), grid_abi=True)
    if name != "genesis_grid" or tuple(p["name#8557"] for p in ports[True]) != EXPECTED_INPUTS \
            or tuple(p["name#8557"] for p in ports[False]) != EXPECTED_OUTPUTS:
        raise SystemExit(f"unexpected Nitro port contract: {name} {ports}")
    return obj(1721, "nitro_atom", {
        "settings#6194": settings(x, y, links, polyphonic=True),
        "channel_count#607": v("Byte", 0), "oversampling#608": v("Byte", 0),
        "code_path#11357": v("String", ""), "code_storage#10421": v("ByteArray", [0, *payload]),
        "is_code_storage_binary_ast#14616": v("Bool", True), "use_code_path#11360": v("Bool", False),
        "fft_order#6567": v("Byte", 0), "nitro_properties#9972": owned([]),
        **{key: v("ObjectList", [make_port(nitro_port(kind=1, channels=1, output=not direction), spec)
                                 for spec in ports[direction]])
           for direction, key in ((True, "nitro_inputs#15756"), (False, "nitro_outputs#15757"))},
    })


def document(project, payload, profile):
    name = project["name"]
    identity = project["identity"]
    uuid, category, creator = identity["uuid"], identity["category"], identity["creator"]
    description = project["presentation"]["description"]
    inputs = [jack_atom(jack, 36 + index * 76, 84) for index, jack in enumerate(JACKS)]
    controls = [control(ident, label, 36 + index * 76, default, minimum=lo, maximum=hi, smoothing=smooth)
                for index, (ident, label, _, default, lo, hi, smooth) in enumerate(CONTROLS)]
    links = [connected(atom, jack.default) for atom, jack in zip(inputs, JACKS, strict=True)]
    links.extend(connected(atom) for atom in controls)
    core = nitro_atom(payload, profile, 36, 284, links)
    output = jack_atom(OUTPUT, 36, 384, core)
    body = obj(1904, "generic_module", {
        "settings#6194": v("NullObject"), "child_components#173": owned([output]),
        "panels#6213": owned([]), "proxy_in_ports#177": owned([]), "proxy_out_ports#178": owned([]),
        "fft_order#6566": v("Byte", 0), "analysis_fft_order#11047": v("Byte", 11),
        "analysis_fft_fall_speed#11110": v("Byte", 1), "device_revision#13647": v("Byte", 1),
        "device_UUID#6369": v("Uuid", uuid), "device_name#6370": v("String", name),
        "description#6371": v("String", description), "creator#6372": v("String", creator),
        "keywords#6374": v("String", KEYWORDS), "category#6375": v("String", category),
        "has_been_modified#6376": v("Bool", True), "accent_color#9796": v("Byte", 0),
        "sort_order#10243": v("Byte", SORT_ORDER),
    })
    ids = {id(item): index for index, item in enumerate(graph.iter_owned_objects(body), 1)}
    body["fields"]["child_components#173"]["value"].extend(
        {"ObjectRef": ids[id(item)]} for item in [*inputs, core, *controls])
    body["fields"]["panels#6213"] = owned([make_panel(ids, inputs, output, controls, name)])
    revision_data = bytes([SORT_ORDER, REVISION])
    metadata = {key: v("String", val) for key, val in (
        ("application_version_name", profile["version"]), ("branch", ""), ("comment", ""),
        ("creator", creator), ("device_category", category), ("device_description", description),
        ("device_id", f"module:{uuid}"), ("device_name", name),
        ("revision_id", hashlib.sha1(uuid.encode() + revision_data + payload).hexdigest()),
        ("tags", KEYWORDS), ("type", MODULE_TYPE))}
    metadata.update(device_uuid=v("Uuid", uuid), revision_no=v("Int32", REVISION),
                    sort_order=v("Byte", SORT_ORDER))
    return {
        "header": {"format_version": 3, "serialization_format": 2, "document_version": 202,
                   "object_offset": 0, "resources_offset": 0, "flags": 0},
        "metadata": {"class_id": 4, "class_name": "meta", "wide_names": [False] * len(metadata),
                     "fields": metadata},
        "body": body, "meta_nonce": "0" * 32, "body_nonce": "0" * 32,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler-inputs", type=Path,
                        default=ROOT / "local/host-tools/windows-x86_64-bitwig-6.1.7/compiler-inputs.json")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    project = project_contracts.load(HERE / "bitwig-project.json")
    inputs, profile = compiler.validate_inputs(args.compiler_inputs)
    compiler.require_target(profile, project["target"])
    if profile.get("astCompression") != "raw-deflate":
        raise SystemExit("GENESIS Grid targets the raw-DEFLATE 6.1.7 storage only")
    codec, _ = compiler.document_parser(inputs, profile)
    target = (args.output or HERE / project["output"]["path"]).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    (source,) = project["sources"]["nitro"]
    with tempfile.TemporaryDirectory(prefix="genesis-grid-", dir=target.parent) as temporary:
        stage = Path(temporary)
        ast = stage / Path(source).with_suffix(".nitrobin").name
        compiler.compile_source(HERE / source, ast, args.compiler_inputs)
        description = stage / "module.json"
        description.write_text(json.dumps(document(project, ast.read_bytes(), profile)), encoding="utf-8")
        candidate = stage / target.name
        graph.run([str(codec), "from-json", str(description), str(candidate)])
        graph.run([str(codec), "roundtrip", str(candidate)])
        os.replace(candidate, target)
    print(json.dumps({"name": project["name"], "uuid": project["identity"]["uuid"], "artifact": str(target),
                      "artifact_sha256": graph.digest_file(target)}, indent=2))


if __name__ == "__main__":
    main()
