"""Build the GENESIS Spike Note FX document for Bitwig Studio 6.1.7 (Windows x64).

GENESIS-authored glue. It runs *inside a scratch working copy* of the external
polarity/bitwig-devices builder (pinned commit, see host/nitro/README.md) and
imports that tree's document helpers at build time. No polarity source is
stored in the GENESIS repository; host/nitro/build.ps1 stages this folder into
<builder>/devices/genesis-spike before running it.

Storage format: the Nitro source is compiled by the exact 6.1.7 bridge. The
compiler's raw-DEFLATE AST payload is embedded unchanged (the same storage the
upstream 6.1.7 collection conversion writes); the inflated AST is used only to
derive the persisted port descriptors.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("GENESIS_BUILDER_ROOT") or HERE.parents[1]).resolve()
if not (ROOT / "scripts" / "compiler_profiles.py").is_file():
    raise SystemExit(f"external builder tree not found at {ROOT}; set GENESIS_BUILDER_ROOT")
for entry in (ROOT, ROOT / "scripts"):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from devices.common import document_graph as graph, panel_helpers as panel, source_shell  # noqa: E402
from devices.common.hybrid_controls import DecimalSpec, compiled_ports, configure_decimal, make_port  # noqa: E402
from devices.common.standard_output import manifest_output, staged  # noqa: E402
from devices.normalizer import current_format as current  # noqa: E402
import compiler_profiles  # noqa: E402

PROJECT = json.loads((HERE / "bitwig-project.json").read_text(encoding="utf-8"))
NAME = PROJECT["name"]
UUID = PROJECT["identity"]["uuid"]
CREATOR = PROJECT["identity"]["creator"]
DESCRIPTION = ("GENESIS Spike A/C: Euclid master, four lanes on MIDI channels 1-4. Snapshot = transpose; "
               "New Composition (+2 mod 12) and Revert (swap with previous) commit at the next bar "
               "(mappable 0..1 levels, rising edge at 0.5).")
KEYWORDS = "genesis spike euclid test"
REVISION = 3
WIDTH, HEIGHT = 64, 53
COMPONENT = "genesis_spike"

# Stable preset identifiers (GENESIS spec IDs, kept verbatim).
DENSITY_ID = "rhythm.density"
NEW_COMPOSITION_ID = "action.new_composition"  # automatable 0..1 level, edge-detected in DSP
# The panel's NEW button stays a native trigger (mouse click = one request). It
# needs its own identifier because preset identifiers must be unique; a trigger
# has no stored value, so moving the old identifier to the level loses nothing.
NEW_BUTTON_ID = "action.new_composition.press"
REVERT_ID = "action.revert"  # automatable 0..1 level, same edge rules
REVERT_BUTTON_ID = "action.revert.press"
# Persistent snapshot state (native data_array_component, pattern of upstream
# modulators/gesture-loop): [format, active, previous, has_previous, serial, 0, 0, 0].
STATE_ID = "GENESIS_SPIKE_STATE_V1"
STATE_SIZE = 8
STATE_EVENT_TYPE = f"[ {STATE_SIZE} x float ]"
DENSITY_DEFAULT = 7.0 / 16.0

# transport_component outputs used (upstream source observation, see README).
TRANSPORT = (("transport_playing", 0), ("beat_time", 1), ("beats_per_frame", 2))
NOTE_ABI = "{i32, i32, i32, float, i32, i32, i32, [ 16 x i8 ]}"
EXPECTED_INPUTS = (
    ("density", 1, 1), ("new_composition", 1, 1), ("revert", 1, 1), ("transport_playing", 3, 1),
    ("beat_time", 1, 1), ("beats_per_frame", 1, 1), ("restore", 3, 1), ("new_composition_press", 2, 1),
    ("revert_press", 2, 1), ("note_thru", 2, 0),
)
EXPECTED_OUTPUTS = (("ui_state", 1, 4), ("ui_debug", 1, 4), ("saved", 2, 0), ("note_out", 2, 0))

v, obj = panel.value, panel.obj


def configure_core(atom: dict, payload: bytes, profile: dict) -> None:
    """Persist the exact compiler payload and port descriptors derived from its AST."""
    name, ports = compiled_ports(compiler_profiles.unpack_ast(payload, profile), native_note_abi=True)
    if name != COMPONENT:
        raise ValueError(f"expected Nitro component {COMPONENT}, found {name}")
    # The f32[8] state event output uses the array-event descriptor of upstream
    # gesture-loop's saved pages (channels 0, byte size, "[ N x float ]").
    for port in ports[False]:
        if port["name#8557"] == "saved":
            port.update({"channel_count#8559": 0, "event_size#8565": STATE_SIZE * 4,
                         "event_type#8566": STATE_EVENT_TYPE})
    for is_input, key, expected in ((True, "nitro_inputs#15756", EXPECTED_INPUTS),
                                    (False, "nitro_outputs#15757", EXPECTED_OUTPUTS)):
        actual = tuple((p["name#8557"], p["kind#8561"], p["channel_count#8559"]) for p in ports[is_input])
        if actual != expected:
            raise ValueError(f"{key}: unexpected port order or types {actual}")
        panel.field(atom, key, [
            make_port(source_shell.nitro_port(kind=p["kind#8561"], channels=p["channel_count#8559"],
                                             output=not is_input), p)
            for p in ports[is_input]
        ])
    for port in (ports[True][-1], ports[False][-1]):
        if port["event_type#8566"] != NOTE_ABI:
            raise ValueError(f"{port['name#8557']} is not the native NoteEvent ABI")
    panel.field(atom, "code_storage#10421", list(b"\0" + payload))
    panel.field(atom, "is_code_storage_binary_ast#14616", True, "Bool")
    panel.field(atom, "use_code_path#11360", False, "Bool")
    panel.field(atom, "code_path#11357", "", "String")


def trigger_atom(identifier: str, name: str, short_name: str) -> dict:
    return obj(239, "trigger_value_atom", {
        "settings#6194": v("Object", current.component_settings()),
        "channel_count#607": v("Byte", 0), "oversampling#608": v("Byte", 0),
        "preset_identifier#701": v("String", identifier),
        "name#374": v("String", name), "short_name#821": v("String", short_name),
    })


def trigger_item(bounds: tuple[int, int, int, int], title: str, tooltip: str) -> dict:
    return obj(1880, "trigger_panel_item", {
        "layout_settings#6226": v("Object", panel.grid_layout(*bounds)),
        "is_visible#6309": v("Bool", True), "is_enabled#6310": v("Bool", True),
        "tooltip_text#6867": v("String", tooltip),
        "title#6241": v("String", title), "style#6694": v("Int32", 0),
    })


def state_array() -> dict:
    """Native persistent float array (class 1870), as upstream gesture-loop builds it."""
    return obj(1870, "data_array_component", {
        "settings#6194": v("Object", current.component_settings()),
        "preset_identifier#6614": v("String", STATE_ID),
        "data#6609": v("FloatArray", [0.0] * STATE_SIZE),
        "data_size#6613": v("Int32", STATE_SIZE),
    })


def build_document(payload: bytes, profile: dict) -> dict:
    document = source_shell.note_effect()
    body = document["body"]
    proxy_slot = body["fields"]["proxy_in_ports#177"]["value"][1]
    note_input = proxy_slot["Object"]
    old = {item["class_id"]: item for item in graph.iter_owned_objects(body)}
    core, drawing, surface, knob_template = (old[c] for c in (1721, 5512, 5517, 1687))
    bindings = []

    def bind(item: dict, key: str, target: dict) -> None:
        panel.field(item, key, 0, "ObjectRef")
        bindings.append((item["fields"][key], target))

    def wire(target: dict, output: int = 0) -> dict:
        connection = panel.connection(None, output)
        bind(connection["Object"], "source_component#248", target)
        return connection

    transport = obj(1839, "transport_component", {
        "settings#6194": v("Object", current.component_settings()),
        "use_double_precision_beattime#10070": v("Bool", True),
    })
    trigger = trigger_atom(NEW_BUTTON_ID, "New Composition Button", "NEW")
    revert_trigger = trigger_atom(REVERT_BUTTON_ID, "Revert Button", "REV")
    state = state_array()
    density = configure_decimal(old[289], DecimalSpec("Density", DENSITY_ID, 0.0, 1.0, DENSITY_DEFAULT, 1))
    panel.field(density, "short_name#821", "Dens")
    panel.field(density["fields"]["value_type#702"]["value"], "unit#296", 1)  # percent display
    # action.new_composition: plain 0..1 decimal (automation, modulation and
    # controller mapping like Density), default 0, no smoothing so edges stay crisp.
    level = configure_decimal(old[289], DecimalSpec("New Composition", NEW_COMPOSITION_ID, 0.0, 1.0, 0.0, 1))
    panel.field(level, "short_name#821", "New")
    revert_level = configure_decimal(old[289], DecimalSpec("Revert", REVERT_ID, 0.0, 1.0, 0.0, 1))
    panel.field(revert_level, "short_name#821", "Rev")

    configure_core(core, payload, profile)
    note_wire = panel.connection()
    panel.field(note_wire["Object"], "source_component#248", note_input, "Object")
    proxy_slot.clear()
    proxy_slot["ObjectRef"] = 0
    # As in upstream gesture-loop, the data array is owned inline by the core's
    # restore connection (so its own connection back to the core is not a
    # forward reference) and registered in the root child list by reference.
    state_wire = panel.connection()
    panel.field(state_wire["Object"], "source_component#248", state, "Object")
    panel.connections(core, [wire(density), wire(level), wire(revert_level),
                             *(wire(transport, index) for _, index in TRANSPORT),
                             state_wire, wire(trigger), wire(revert_trigger), note_wire])
    panel.connections(state, [wire(core, 2)])  # saved -> data array (feedback boundary)

    shader = (HERE / "panel.sksl").read_text(encoding="utf-8")
    shader_hash = hashlib.sha256(shader.encode("utf-8")).hexdigest()[:16].upper()
    panel.field(drawing, "#16316", shader)
    panel.field(drawing, "preset_identifier#701", f"GENESIS_SPIKE_DRAWING_{shader_hash}")
    panel.connections(drawing, [wire(core, 0), wire(core, 1)] + [panel.connection() for _ in range(7)])
    panel.layout(surface, 2, 9, 60, 20)
    bind(surface, "data_model#6220", drawing)

    knob = copy.deepcopy(knob_template)
    panel.layout(knob, 2, 32, 21, 20)
    panel.field(knob, "title#6241", "Density")
    panel.field(knob, "tooltip_text#6867", "Euclid pulses per bar: round(density x 16)")
    panel.field(knob, "attribute_id#11012", 712, "Int16")
    panel.field(knob, "knob_size#6223", 3, "Byte")
    bind(knob, "data_model#6220", density)
    level_knob = copy.deepcopy(knob_template)
    panel.layout(level_knob, 24, 34, 9, 12)
    panel.field(level_knob, "title#6241", "New")
    panel.field(level_knob, "tooltip_text#6867",
                "New Composition level (map/automate): rising edge at >= 50 % requests +2 (mod 12) at the "
                "next bar; re-arms below 50 %")
    panel.field(level_knob, "attribute_id#11012", 712, "Int16")
    panel.field(level_knob, "knob_size#6223", 1, "Byte")
    bind(level_knob, "data_model#6220", level)
    revert_knob = copy.deepcopy(knob_template)
    panel.layout(revert_knob, 34, 34, 9, 12)
    panel.field(revert_knob, "title#6241", "Rev")
    panel.field(revert_knob, "tooltip_text#6867",
                "Revert level (map/automate): rising edge at >= 50 % swaps to the previous snapshot at the "
                "next bar; re-arms below 50 %")
    panel.field(revert_knob, "attribute_id#11012", 712, "Int16")
    panel.field(revert_knob, "knob_size#6223", 1, "Byte")
    bind(revert_knob, "data_model#6220", revert_level)
    button = trigger_item((44, 34, 18, 6), "NEW", "New composition (click): +2 semitones (mod 12) at the next bar")
    bind(button, "data_model#6220", trigger)
    revert_button = trigger_item((44, 41, 18, 6), "REV",
                                 "Revert (click): swap with the previous snapshot at the next bar")
    bind(revert_button, "data_model#6220", revert_trigger)

    labels = []
    for text, bounds, small in (
        (NAME, (2, 2, 40, 5), False),
        ("CH1 60  CH2 64  CH3 48  CH4 72", (2, 29, 60, 3), True),
        ("APPLIES AT NEXT BAR", (24, 48, 38, 4), True),
    ):
        label = copy.deepcopy(old[1683])
        panel.layout(label, *bounds)
        panel.field(label, "text#6219", text)
        panel.field(label, "horizontal_alignment#6400", 0)
        if small:
            panel.field(label, "font#7188", 3, "Byte")
        labels.append(label)

    panel.field(old[1681], "items#6221", [{"Object": item} for item in (knob, level_knob, revert_knob, button, revert_button, surface, *labels)])
    panel.field(old[1680], "width#6232", WIDTH)
    panel.field(old[1680], "height#6233", HEIGHT)
    panel.field(old[1680], "expressions#6277", [], "ObjectList")
    state_entry = {"ObjectRef": 0}
    panel.field(body, "child_components#173",
                [*({"Object": item} for item in (transport, trigger, revert_trigger, density, level, revert_level,
                                                 core)), state_entry, {"Object": drawing}])
    output = body["fields"]["proxy_out_ports#178"]["value"][0]["Object"]
    panel.connections(output, [wire(core, 3)])

    for key, data in {
        "device_UUID#385": UUID, "device_name#386": NAME, "creator#387": CREATOR,
        "description#2057": DESCRIPTION, "category#390": "Note FX", "keywords#389": KEYWORDS,
    }.items():
        panel.field(body, key, data, "String")
    panel.field(body, "device_type#391", 1, "Byte")
    panel.field(body, "device_revision#13647", REVISION, "Byte")
    panel.field(body, "suggest_for_note_input#4846", True, "Bool")
    panel.field(body, "suggest_for_audio_input#4847", False, "Bool")
    panel.field(body, "prevent_sleep#14608", True, "Bool")
    metadata = document["metadata"]["fields"]
    for key, data in {
        "creator": CREATOR, "device_creator": CREATOR,
        "device_name": NAME, "preset_name": NAME, "device_id": UUID, "device_uuid": UUID,
        "device_description": DESCRIPTION, "device_type": "note_to_note", "device_category": "Note FX",
        "has_note_input": True, "has_note_output": True,
        "suggest_for_note_input": True, "suggest_for_audio_input": False,
        "tags": KEYWORDS, "revision_no": REVISION,
        "revision_id": hashlib.sha1(f"{UUID}:{REVISION}".encode("ascii")).hexdigest(),
    }.items():
        metadata[key]["value"] = data

    objects = list(graph.iter_owned_objects(body))
    ids = {id(item): index for index, item in enumerate(objects, 1)}
    proxy_slot["ObjectRef"] = ids[id(note_input)]
    state_entry["ObjectRef"] = ids[id(state)]
    for reference, target in bindings:
        reference["value"] = ids[id(target)]
    assert all(1 <= ref <= len(objects) for item in objects for ref in graph.direct_refs(item))
    return document


def build_candidate(directory: Path, output: Path, compiler_inputs: Path) -> dict:
    inputs, profile = compiler_profiles.validate_inputs(compiler_inputs)
    compiler_profiles.require_target(profile, PROJECT["target"])
    if profile.get("astCompression") != "raw-deflate":
        raise ValueError("GENESIS Spike targets the raw-DEFLATE 6.1.7 storage only")
    codec, _ = compiler_profiles.document_parser(inputs, profile)
    directory.mkdir(parents=True, exist_ok=True)
    (source,) = PROJECT["sources"]["nitro"]
    payload_path = directory / Path(source).with_suffix(".nitrobin")
    evidence = compiler_profiles.compile_source(HERE / source, payload_path, compiler_inputs)
    projection = directory / "genesis-spike.json"
    projection.write_text(json.dumps(build_document(payload_path.read_bytes(), profile), ensure_ascii=False),
                          encoding="utf-8")
    output.parent.mkdir(parents=True, exist_ok=True)
    graph.run([str(codec), "from-json", str(projection), str(output)])
    graph.run([str(codec), "roundtrip", str(output)])
    return {"name": NAME, "uuid": UUID, "artifact": str(output),
            "artifact_sha256": graph.digest_file(output), "compiler_evidence": evidence}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--compiler-inputs", type=Path, required=True)
    parser.add_argument("--project-file", type=Path, help="accepted for the preflight adapter; must be the manifest")
    target = parser.add_mutually_exclusive_group()
    target.add_argument("--out", type=Path, help="directory for the artifact and intermediate files")
    target.add_argument("--output", type=Path, help="artifact path for the external builder adapter")
    args = parser.parse_args()
    if args.project_file is not None and args.project_file.resolve() != (HERE / "bitwig-project.json").resolve():
        raise SystemExit("only bitwig-project.json is supported")
    if args.out is not None:
        report = build_candidate(args.out, args.out / f"{NAME}.bwdevice", args.compiler_inputs)
    else:
        output = args.output or manifest_output(HERE, args.compiler_inputs)
        with staged(output) as directory:
            report = build_candidate(Path(directory), output, args.compiler_inputs)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
