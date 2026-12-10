"""Build the GENESIS Note FX document for Bitwig Studio 6.1.7 (Windows x64).

GENESIS-authored glue, same pattern as ../genesis-bank-spike/build.py: it runs *inside a
scratch working copy* of the external polarity/bitwig-devices builder (pinned commit, see
host/nitro/README.md) and imports that tree's document helpers at build time. No polarity
source is stored in the GENESIS repository; host/nitro/build-genesis.ps1 stages this folder
into <builder>/devices/genesis before running it.

Parameter atoms carry the stable spec §2.1/§2.3 identifiers as preset_identifier, so the
extension addresses them as "CONTENTS/<id>". Persistent state uses 19 native data arrays
wired to restore0..18 / saved0..18 as in upstream gesture-loop and the GENESIS bank spike
(separately named ports, not a Nitro port array: the upstream note preflight's ABI033 check
counts port declarations).

The compiler's raw-DEFLATE 6.1.7 AST payload is embedded unchanged.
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
from devices.common.hybrid_controls import (ChoiceSpec, DecimalSpec, compiled_ports,  # noqa: E402
                                            configure_choice, configure_decimal, make_port)
from devices.common.standard_output import manifest_output, staged  # noqa: E402
from devices.normalizer import current_format as current  # noqa: E402
import compiler_profiles  # noqa: E402

PROJECT = json.loads((HERE / "bitwig-project.json").read_text(encoding="utf-8"))
NAME = PROJECT["name"]
UUID = PROJECT["identity"]["uuid"]
CREATOR = PROJECT["identity"]["creator"]
DESCRIPTION = ("GENESIS: four-lane generative Note FX (melody ch1, pad ch2, bass ch3, counter ch4). Plays its "
               "starter material offline; AI requests arrive through the GENESIS extension and are revealed "
               "at phrase boundaries.")
KEYWORDS = "genesis generative euclid melody pad bass counter"
REVISION = 1
WIDTH, HEIGHT = 174, 53
COMPONENT = "genesis"

STATE_PAGES = 19
STATE_SIZE = 256
STATE_EVENT_TYPE = f"[ {STATE_SIZE} x float ]"
STATE_ID = "GENESIS_STATE_V1_P{page:02d}"
NOTE_ABI = "{i32, i32, i32, float, i32, i32, i32, [ 16 x i8 ]}"
DRAWING_ID = "GENESIS_DRAWING"  # stable project-state key for the panel shader; see build_document

# Audio-rate decimal parameters, in core port order: (port, stable id, title, short, default, percent).
DECIMALS = (
    ("density", "rhythm.density", "Density", "Dens", 0.4375),
    ("rotation", "rhythm.rotation", "Rotation", "Rot", 0.0),
    ("bass_activity", "lane.bass.activity", "Bass Activity", "Bass", 0.65),
    ("pad_activity", "lane.pad.activity", "Pad Activity", "Pad", 0.35),
    ("counter_activity", "lane.counter.activity", "Counter Activity", "Ctr", 0.25),
    ("variation", "generation.variation", "Variation", "Var", 0.5),
    ("act_rhythm", "action.ai_rhythm", "AI Rhythm", "AI Rh", 0.0),
    ("act_melody", "action.new_melody", "New Melody", "Melody", 0.0),
    ("act_composition", "action.new_composition", "New Composition", "Comp", 0.0),
    ("act_revert", "action.revert", "Revert", "Revert", 0.0),
)
GENRES = ("Melodic Techno", "Hypnotic Techno", "Minimal Techno", "Progressive House", "Deep House",
          "Organic House", "Afro House", "Trance", "Psytrance", "Breakbeat", "Drum & Bass", "Ambient",
          "Experimental", "Custom")
SCALES = ("Natural Minor", "Major", "Dorian", "Phrygian", "Lydian", "Mixolydian", "Locrian",
          "Harmonic Minor", "Melodic Minor", "Minor Pentatonic", "Major Pentatonic", "Active scale")
# Key, Pad Voices and the latencies are lists (click, then pick) like Genre and Scale. The
# device receives the list position: Key 0..11 (C..B), Pad Voices 0..2 (1..3 voices), latency
# position i = 5 * i - 100 ms (genesis.nitro latency_ms). Normalized values are unchanged for
# Key and Pad Voices (position / (n - 1)), so the service reads them as before.
KEYS = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")
LATENCY_STEP_MS = 5
LATENCIES = tuple(f"{ms:+d} ms" if ms else "0 ms" for ms in range(-100, 101, LATENCY_STEP_MS))
LATENCY_ZERO = 100 // LATENCY_STEP_MS
# Value parameters (i32 ports), in core port order: (port, kind, spec).
VALUES = (
    ("steps", "int", ("rhythm.steps", "Steps", 4, 32, 16, "")),
    ("division", "choice", ChoiceSpec("Division", "rhythm.division",
                                      ("1/32", "1/16T", "1/16", "1/8T", "1/8", "1/4", "1/2"), 2)),
    ("setup_genre", "choice", ChoiceSpec("Genre", "setup.genre", GENRES, 0)),
    ("setup_key", "choice", ChoiceSpec("Key", "setup.key", KEYS, 0)),
    ("setup_scale", "choice", ChoiceSpec("Scale", "setup.scale", SCALES, 0)),
    ("setup_phrase", "choice", ChoiceSpec("Phrase Bars", "setup.phrase_bars", ("2", "4", "8", "16"), 1)),
    ("setup_pad_voices", "choice", ChoiceSpec("Pad Voices", "setup.pad_voices", ("1", "2", "3"), 0)),
    ("latency_melody", "choice", ChoiceSpec("Melody Latency", "lane.melody.latency_ms", LATENCIES, LATENCY_ZERO)),
    ("latency_pad", "choice", ChoiceSpec("Pad Latency", "lane.pad.latency_ms", LATENCIES, LATENCY_ZERO)),
    ("latency_bass", "choice", ChoiceSpec("Bass Latency", "lane.bass.latency_ms", LATENCIES, LATENCY_ZERO)),
    ("latency_counter", "choice", ChoiceSpec("Counter Latency", "lane.counter.latency_ms", LATENCIES, LATENCY_ZERO)),
)
# Parameter mailbox (genesis.nitro mb_*; docs/bridge.md): hidden integer parameters the GENESIS
# Bridge writes bank symbols into. Not on the panel; automation and modulation are off so a
# recorded lane can never replay an old batch.
MAILBOX_SIZE = 64
MAILBOX = (
    ("mb_seq", ("bank.mailbox.seq", "Mailbox Seq", 0, 255, 0, "")),
    ("mb_ck_a", ("bank.mailbox.check_a", "Mailbox Check A", 0, 16383, 0, "")),
    ("mb_ck_b", ("bank.mailbox.check_b", "Mailbox Check B", 0, 16383, 0, "")),
    *((f"mb_d{i}", (f"bank.mailbox.d{i}", f"Mailbox {i + 1}", 0, 16383, 0, "")) for i in range(MAILBOX_SIZE)),
)
TRIGGERS = (
    ("press_rhythm", "action.ai_rhythm.press", "AI Rhythm", "AI RHYTHM"),
    ("press_melody", "action.new_melody.press", "New Melody", "NEW MELODY"),
    ("press_composition", "action.new_composition.press", "New Composition", "NEW COMP"),
    ("press_revert", "action.revert.press", "Revert", "REVERT"),
)
TRANSPORT = (("transport_playing", 3, 1), ("beat_time", 1, 1), ("beats_per_frame", 1, 1))
EXPECTED_INPUTS = (
    *((port, 1, 1) for port, *_ in DECIMALS), *TRANSPORT,
    *((port, 3, 1) for port, _, _ in VALUES),
    *((port, 3, 1) for port, _ in MAILBOX),
    *((f"restore{page}", 3, 1) for page in range(STATE_PAGES)),
    *((port, 2, 1) for port, *_ in TRIGGERS), ("note_thru", 2, 0),
)
EXPECTED_OUTPUTS = (("ui_state", 1, 4), ("ui_debug", 1, 4),
                    *((f"saved{page}", 2, 0) for page in range(STATE_PAGES)), ("note_out", 2, 0))
NOTE_OUT_INDEX = 2 + STATE_PAGES

v, obj = panel.value, panel.obj


def configure_core(atom: dict, payload: bytes, profile: dict) -> None:
    """Persist the exact compiler payload and port descriptors derived from its AST."""
    name, ports = compiled_ports(compiler_profiles.unpack_ast(payload, profile), native_note_abi=True)
    if name != COMPONENT:
        raise ValueError(f"expected Nitro component {COMPONENT}, found {name}")
    for is_input, key, expected in ((True, "nitro_inputs#15756", EXPECTED_INPUTS),
                                    (False, "nitro_outputs#15757", EXPECTED_OUTPUTS)):
        expanded = ports[is_input]
        if not is_input:   # f32[256] state events: gesture-loop's array-event descriptor
            for port in expanded:
                if port["name#8557"].startswith("saved"):
                    port.update({"channel_count#8559": 0, "event_size#8565": STATE_SIZE * 4,
                                 "event_type#8566": STATE_EVENT_TYPE})
        actual = tuple((p["name#8557"], p["kind#8561"], p["channel_count#8559"]) for p in expanded)
        if actual != expected:
            raise ValueError(f"{key}: unexpected port order or types {actual}")
        panel.field(atom, key, [
            make_port(source_shell.nitro_port(kind=p["kind#8561"], channels=p["channel_count#8559"],
                                             output=not is_input), p)
            for p in expanded
        ])
    # 1,024-byte event sizes do not fit the template's Byte field (gesture-loop stores Int32).
    for entry in atom["fields"]["nitro_outputs#15757"]["value"]:
        fields = entry["Object"]["fields"]
        if fields["name#8557"]["value"].startswith("saved"):
            fields["event_size#8565"] = v("Int32", STATE_SIZE * 4)
    for entries in (atom["fields"]["nitro_inputs#15756"]["value"], atom["fields"]["nitro_outputs#15757"]["value"]):
        if entries[-1]["Object"]["fields"]["event_type#8566"]["value"] != NOTE_ABI:
            raise ValueError("note port is not the native NoteEvent ABI")
    panel.field(atom, "code_storage#10421", list(b"\0" + payload))
    panel.field(atom, "is_code_storage_binary_ast#14616", True, "Bool")
    panel.field(atom, "use_code_path#11360", False, "Bool")
    panel.field(atom, "code_path#11357", "", "String")


def trigger_atom(identifier: str, title: str) -> dict:
    return obj(239, "trigger_value_atom", {
        "settings#6194": v("Object", current.component_settings()),
        "channel_count#607": v("Byte", 0), "oversampling#608": v("Byte", 0),
        "preset_identifier#701": v("String", identifier),
        "name#374": v("String", title), "short_name#821": v("String", title),
    })


def trigger_item(bounds: tuple[int, int, int, int], title: str, tooltip: str) -> dict:
    return obj(1880, "trigger_panel_item", {
        "layout_settings#6226": v("Object", panel.grid_layout(*bounds)),
        "is_visible#6309": v("Bool", True), "is_enabled#6310": v("Bool", True),
        "tooltip_text#6867": v("String", tooltip),
        "title#6241": v("String", title), "style#6694": v("Int32", 0),
    })


def integer_atom(identifier: str, title: str, minimum: int, maximum: int, default: int, postfix: str,
                 automatable: bool = True) -> dict:
    """integer_value_atom (class 394) as upstream halftime/chord-arp build it."""
    value_type = {
        "min#345": v("Int32", minimum), "max#346": v("Int32", maximum),
        "default_value#6956": v("Int32", default), "pixel_step_size#4724": v("Double", 0.08),
        "is_periodic#16666": v("Bool", False),
    }
    if postfix:
        value_type["value_postfix#820"] = v("String", postfix)
    return obj(394, "integer_value_atom", {
        "settings#6194": v("Object", current.component_settings()),
        "channel_count#607": v("Byte", 0), "oversampling#608": v("Byte", 0),
        "preset_identifier#701": v("String", identifier),
        "name#374": v("String", title), "short_name#821": v("String", title),
        "should_inherit_name#10561": v("Bool", False),
        "modulations_to_ignore#3826": v("String", ""),
        "value_type#702": v("Object", obj(143, "integer_value_type", value_type)),
        "allow_automation#7489": v("Bool", automatable), "allow_modulation#7490": v("Bool", automatable),
        "value#828": v("Int32", default),
    })


def state_array(page: int) -> dict:
    """Native persistent float array (class 1870), as upstream gesture-loop builds it."""
    return obj(1870, "data_array_component", {
        "settings#6194": v("Object", current.component_settings()),
        "preset_identifier#6614": v("String", STATE_ID.format(page=page)),
        "data#6609": v("FloatArray", [0.0] * STATE_SIZE),
        "data_size#6613": v("Int32", STATE_SIZE),
    })


def build_document(payload: bytes, profile: dict) -> dict:
    document = source_shell.note_effect()
    body = document["body"]
    proxy_slot = body["fields"]["proxy_in_ports#177"]["value"][1]
    note_input = proxy_slot["Object"]
    old = {item["class_id"]: item for item in graph.iter_owned_objects(body)}
    core, drawing, surface, knob_template, popup_template = (old[c] for c in (1721, 5512, 5517, 1687, 1714))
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
    decimals = {}
    for port, identifier, title, short, default in DECIMALS:
        atom = configure_decimal(old[289], DecimalSpec(title, identifier, 0.0, 1.0, default, 1))
        panel.field(atom, "short_name#821", short)
        panel.field(atom["fields"]["value_type#702"]["value"], "unit#296", 1)  # percent display
        decimals[port] = atom
    values = {}
    for port, kind, spec in VALUES:
        values[port] = configure_choice(old[180], spec) if kind == "choice" else integer_atom(*spec)
    mailbox = {port: integer_atom(*spec, automatable=False) for port, spec in MAILBOX}
    triggers = {port: trigger_atom(identifier, title) for port, identifier, title, _ in TRIGGERS}
    states = [state_array(page) for page in range(STATE_PAGES)]

    configure_core(core, payload, profile)
    note_wire = panel.connection()
    panel.field(note_wire["Object"], "source_component#248", note_input, "Object")
    proxy_slot.clear()
    proxy_slot["ObjectRef"] = 0
    # Each data array is owned inline by the core's restore connection and registered in the
    # root child list by reference (upstream gesture-loop, GENESIS spikes).
    state_wires = []
    for state in states:
        state_wire = panel.connection()
        panel.field(state_wire["Object"], "source_component#248", state, "Object")
        state_wires.append(state_wire)
    panel.connections(core, [*(wire(decimals[port]) for port, *_ in DECIMALS),
                             *(wire(transport, index) for index in range(len(TRANSPORT))),
                             *(wire(values[port]) for port, _, _ in VALUES),
                             *(wire(mailbox[port]) for port, _ in MAILBOX),
                             *state_wires,
                             *(wire(triggers[port]) for port, *_ in TRIGGERS), note_wire])
    for page, state in enumerate(states):
        panel.connections(state, [wire(core, 2 + page)])  # saved[page] -> data array (feedback boundary)

    shader = (HERE / "panel.sksl").read_text(encoding="utf-8")
    # Bitwig saves the drawing's shader text in the project (class 5516: identifier#697 =
    # this preset_identifier, #16331 = text) and on load restores it by that key, over the
    # device file's #16316. A key that changes per build (the former GENESIS_DRAWING_{sha256})
    # makes every project saved with an older build restore an empty text ("missing 'main'
    # function", blank strip), and the empty text is then re-saved. Keep the key stable.
    # Saved projects may therefore show the shader they were saved with until GENESIS is
    # re-inserted. Non-ASCII text is saved in a wide form no other device uses: keep it ASCII.
    if not shader.isascii():
        raise ValueError("panel.sksl must be ASCII-only")
    panel.field(drawing, "#16316", shader)
    panel.field(drawing, "preset_identifier#701", DRAWING_ID)
    panel.connections(drawing, [wire(core, 0), wire(core, 1)] + [panel.connection() for _ in range(7)])
    panel.layout(surface, 2, 7, 88, 14)
    bind(surface, "data_model#6220", drawing)

    items, labels = [], []

    def label(text: str, bounds: tuple[int, int, int, int], small: bool = True, centered: bool = False) -> None:
        item = copy.deepcopy(old[1683])
        panel.layout(item, *bounds)
        panel.field(item, "text#6219", text)
        panel.field(item, "horizontal_alignment#6400", int(centered))
        if small:
            panel.field(item, "font#7188", 3, "Byte")
        labels.append(item)

    def knob(port: str, bounds: tuple[int, int, int, int], size: int, title: str, tooltip: str) -> None:
        item = copy.deepcopy(knob_template)
        panel.layout(item, *bounds)
        panel.field(item, "title#6241", title)
        panel.field(item, "tooltip_text#6867", tooltip)
        panel.field(item, "attribute_id#11012", 712, "Int16")
        panel.field(item, "knob_size#6223", size, "Byte")
        bind(item, "data_model#6220", decimals[port])
        items.append(item)

    # Performance knobs (spec §2.1), one row under the status strip.
    for column, (port, title, tooltip) in enumerate((
        ("density", "Density", "Master pulses = round(density x steps); applies at the next master step"),
        ("rotation", "Rotation", "Master rotation = round(x x (steps - 1)); applies at the next master step"),
        ("bass_activity", "Bass", "Bass trigger activity; applies at the next master step"),
        ("pad_activity", "Pad", "Pad trigger activity; applies at the next master step"),
        ("counter_activity", "Counter", "Counter trigger activity; applies at the next master step"),
        ("variation", "Variation", "Distance from the current material for the next request"),
    )):
        knob(port, (2 + 19 * column, 22, 14, 14), 2, title, tooltip)

    # Generation buttons (click) and their mappable 0..1 levels (rising edge at >= 50 %).
    for column, ((port, _, title, caption), level) in enumerate(zip(TRIGGERS, (
            "act_rhythm", "act_melody", "act_composition", "act_revert"))):
        x = 2 + 29 * column
        button = trigger_item((x, 38, 22, 6), caption, f"{title} (click)")
        bind(button, "data_model#6220", triggers[port])
        items.append(button)
        knob(level, (x + 22, 37, 7, 8), 1, "",
             f"{title} level (map/automate): rising edge at >= 50 % fires once; re-arms below 50 %")
    label("REQUESTS REVEAL AT PHRASE BOUNDARIES; REVERT AT NEXT BAR", (2, 46, 116, 3))

    # Setup column: native caption + value-only control per row.
    for row, (port, kind, spec) in enumerate(VALUES):
        y = 7 + 4 * row
        title = spec.name if kind == "choice" else spec[1]
        label(title.upper(), (120, y, 30, 4))
        if kind == "choice":
            item = copy.deepcopy(popup_template)
            panel.layout(item, 150, y, 22, 4)
            panel.field(item, "attribute_id#11012", 457, "Int16")
            panel.field(item, "title#6241", "", "String")
            panel.field(item, "label_style#6262", 0, "Byte")
            panel.field(item, "tooltip_text#6867", title)
        else:
            item = current.number_item(0, panel.grid_layout(150, y, 22, 4))
            panel.field(item, "is_enabled#6310", True)
            panel.field(item, "tooltip_text#6867", title)
            panel.field(item, "is_integer#10294", True, "Bool")
        bind(item, "data_model#6220", values[port])
        items.append(item)
    label(NAME, (2, 1, 40, 5), small=False)
    label("CH1 MELODY  CH2 PAD  CH3 BASS  CH4 COUNTER  CH16 STATUS", (44, 2, 128, 3))

    panel.field(old[1681], "items#6221", [{"Object": item} for item in (*items, surface, *labels)])
    panel.field(old[1680], "width#6232", WIDTH)
    panel.field(old[1680], "height#6233", HEIGHT)
    panel.field(old[1680], "expressions#6277", [], "ObjectList")
    state_entries = [{"ObjectRef": 0} for _ in states]
    panel.field(body, "child_components#173",
                [*({"Object": item} for item in (transport, *triggers.values(), *decimals.values(),
                                                 *values.values(), *mailbox.values(), core)),
                 *state_entries, {"Object": drawing}])
    output = body["fields"]["proxy_out_ports#178"]["value"][0]["Object"]
    panel.connections(output, [wire(core, NOTE_OUT_INDEX)])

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
    for entry, state in zip(state_entries, states):
        entry["ObjectRef"] = ids[id(state)]
    for reference, target in bindings:
        reference["value"] = ids[id(target)]
    assert all(1 <= ref <= len(objects) for item in objects for ref in graph.direct_refs(item))
    return document


def build_candidate(directory: Path, output: Path, compiler_inputs: Path) -> dict:
    inputs, profile = compiler_profiles.validate_inputs(compiler_inputs)
    compiler_profiles.require_target(profile, PROJECT["target"])
    if profile.get("astCompression") != "raw-deflate":
        raise ValueError("GENESIS targets the raw-DEFLATE 6.1.7 storage only")
    codec, _ = compiler_profiles.document_parser(inputs, profile)
    directory.mkdir(parents=True, exist_ok=True)
    (source,) = PROJECT["sources"]["nitro"]
    payload_path = directory / Path(source).with_suffix(".nitrobin")
    evidence = compiler_profiles.compile_source(HERE / source, payload_path, compiler_inputs)
    projection = directory / "genesis.json"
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
