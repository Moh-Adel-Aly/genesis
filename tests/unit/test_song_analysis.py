"""Song analysis (docs/analysis.md): key/scale, genre, mapping, API routes, CLI, launcher glue.

No spec T-ID: song analysis is an addition after the spec. Label: simulated. Audio tests use a
synthetic signal generated here (click track + sine melody/bass); no recorded audio is used or
committed. Tests that need librosa / basic-pitch skip when the ``analysis`` extra is missing.
"""
from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from genesis_core.types import GENRES
from genesis_service.analysis import genre as genre_mod
from genesis_service.analysis import mapping, scales
from genesis_service.analysis.model import Estimate, SongAnalysis
from genesis_service.app import create_app
from genesis_service.config import ServiceConfig

REPO = Path(__file__).resolve().parents[2]
FIXTURE = REPO / "contracts" / "fixtures" / "request.valid.composition_ref.json"
TOKEN = "t" * 43
AUTH = {"Authorization": f"Bearer {TOKEN}"}


# ---------------------------------------------------------------- key and scale (pure)

def profile(root, intervals, tonic=2.0, fifth=1.5, rest=1.0, noise=0.02):
    p = [noise] * 12
    for i in intervals:
        p[(root + i) % 12] = rest
    p[root % 12] = tonic
    if 7 in intervals:
        p[(root + 7) % 12] = fifth
    return p


@pytest.mark.parametrize("root", [0, 4, 9, 10])
def test_major_key(root):
    k = scales.estimate_key(profile(root, scales.SCALE_INTERVALS["Major"]))
    assert (k.root, k.scale) == (root, "Major")
    assert k.key_confidence > 0.3


@pytest.mark.parametrize("root", [2, 9])
def test_natural_minor_key(root):
    k = scales.estimate_key(profile(root, scales.SCALE_INTERVALS["Natural Minor"]))
    assert (k.root, k.scale) == (root, "Natural Minor")


def test_harmonic_minor_and_pentatonic():
    k = scales.estimate_key(profile(9, scales.SCALE_INTERVALS["Harmonic Minor"]))
    assert (k.root, k.scale) == (9, "Harmonic Minor")
    k = scales.estimate_key(profile(9, scales.SCALE_INTERVALS["Minor Pentatonic"], noise=0.0))
    assert (k.root, k.scale) == (9, "Minor Pentatonic")


def test_device_scale_list_matches_device():
    names = list(scales.SCALE_NAMES) + ["Active scale"]
    assert len(names) == scales.DEVICE_SCALE_COUNT == 12
    assert scales.SCALE_INTERVALS["Natural Minor"] == (0, 2, 3, 5, 7, 8, 10)
    build = (REPO / "host" / "nitro" / "genesis" / "build.py").read_text(encoding="utf-8")
    for n in names:
        assert f'"{n}"' in build


def test_silent_profile_rejected():
    with pytest.raises(ValueError):
        scales.estimate_key([0.0] * 12)


def test_bass_profile_moves_root_between_relatives():
    # C major / A minor share all notes; a bass on A tips it to A.
    p = profile(0, scales.SCALE_INTERVALS["Major"], tonic=1.0, fifth=1.0)
    bass = [0.0] * 12
    bass[9] = 1.0
    assert scales.estimate_key(p, bass).root == 9


# ---------------------------------------------------------------- genre (pure)

BASE = dict(bpm=124, four_on_floor=1.0, offbeat_hats=0.6, syncopation=0.2, harmonic_ratio=0.6,
            brightness=0.4, pad=0.5, bass16=0.3, percussive=0.6, density=0.4, repetition=0.6, minor=1.0)


def test_genre_outputs_device_names():
    g, c, d = genre_mod.classify(BASE)
    assert g in GENRES and 0 <= c <= 1 and d["method"] == "heuristic"


def test_genre_dnb_trance_ambient():
    assert genre_mod.classify({**BASE, "bpm": 174, "four_on_floor": 0.3, "percussive": 0.9,
                               "density": 0.7})[0] == "Drum & Bass"
    assert genre_mod.classify({**BASE, "bpm": 138, "pad": 1.0, "brightness": 0.9,
                               "bass16": 0.2})[0] == "Trance"
    assert genre_mod.classify({**BASE, "four_on_floor": 0.0, "percussive": 0.05, "pad": 1.0,
                               "density": 0.1})[0] == "Ambient"


def test_genre_no_fit_is_custom_with_hint_words():
    g, c, d = genre_mod.classify({**BASE, "bpm": 92, "four_on_floor": 0.2, "percussive": 0.5,
                                  "harmonic_ratio": 0.8, "density": 0.2, "syncopation": 0.6})
    assert g == "Custom"
    words = set(d["customGenre"].split())
    assert words and words <= {"sparse", "dense", "melodic", "syncopated", "repetitive"}
    from genesis_core.genres import custom_hints
    assert custom_hints(d["customGenre"])


# ---------------------------------------------------------------- mapping (pure)

def fake_analysis(**over) -> SongAnalysis:
    e = lambda v, c=0.8, **d: Estimate(v, c, d)   # noqa: E731
    kw = dict(
        file_name="song.wav", duration_s=200.0, analyzed_s=150.0,
        tempo=e(123.0), meter=e(4), key=e(9, 0.7, label="A Natural Minor"), scale=e("Natural Minor", 0.6),
        genre=e("Deep House", 0.3, scores=[["Deep House", 0.3], ["Afro House", 0.2], ["Trance", 0.1]]),
        phrase=e(8, 0.5), density=e(0.5, 0.7), division=e("1/16", 0.9),
        lanes={"melody": e(0.5), "bass": e(0.7, 0.5), "pad": e(0.3, 0.2), "counter": e(0.2, 0.4)},
    )
    kw.update(over)
    return SongAnalysis(**kw)


def test_plan_gates_by_group_and_confidence():
    items = {i.param_id: i for i in mapping.plan(fake_analysis())}
    assert len(items) == 9 and set(items) == mapping.APPLY_PARAM_IDS
    assert items["setup.key"].apply and items["setup.scale"].apply
    assert not items["setup.genre"].apply and items["setup.genre"].reason == "group not selected"
    assert not items["lane.pad.activity"].apply and "below" in items["lane.pad.activity"].reason
    forced = {i.param_id: i for i in mapping.plan(fake_analysis(), force=["lane.pad.activity"])}
    assert forced["lane.pad.activity"].apply
    only = mapping.plan(fake_analysis(), ["key"])
    assert [i.param_id for i in only if i.apply] == ["setup.key"]
    with pytest.raises(ValueError):
        mapping.plan(fake_analysis(), ["tempo"])


def test_device_writes_round_trip_device_rounding():
    a = fake_analysis(genre=Estimate("Psytrance", 0.9), key=Estimate(11, 0.9), phrase=Estimate(16, 0.9),
                      scale=Estimate("Major Pentatonic", 0.9), division=Estimate("1/8T", 0.9))
    w = dict(mapping.device_writes(mapping.plan(a, mapping.GROUP_NAMES)))
    assert mapping.norm_to_index(w["setup.key"], 12) == 11
    assert mapping.norm_to_index(w["setup.genre"], len(GENRES)) == GENRES.index("Psytrance")
    assert mapping.norm_to_index(w["setup.scale"], 12) == scales.SCALE_NAMES.index("Major Pentatonic")
    assert mapping.norm_to_index(w["setup.phrase_bars"], 4) == 3
    assert mapping.norm_to_index(w["rhythm.division"], 7) == 3
    assert all(0.0 <= v <= 1.0 for v in w.values())
    assert "generation.variation" not in w and "rhythm.rotation" not in w


def test_check_writes_rejects_foreign_ids_and_values():
    assert mapping.check_writes([("setup.key", 6 / 11)]) == [("setup.key", 6 / 11)]
    assert mapping.check_writes([("setup.key", 0.5)]) == [("setup.key", 6 / 11)]   # snapped to the grid
    for bad in ([("generation.variation", 0.5)], [("action.revert", 1.0)], [("setup.key", 1.5)],
                [("setup.key", 0.1), ("setup.key", 0.2)], []):
        with pytest.raises(ValueError):
            mapping.check_writes(bad)


def test_seed_request_validates_against_core():
    from genesis_core.validate import validate_request
    base = json.loads(FIXTURE.read_text(encoding="utf-8"))
    for bars in (2, 4, 8, 16):
        req = mapping.seed_request(fake_analysis(phrase=Estimate(bars, 0.9)), base)
        assert req["settings"]["phraseBars"] == bars
        assert len(req["settings"]["restMasks"]["counter"]) == bars
        assert req["settings"]["root"] == 9 and req["settings"]["scale"] == [0, 2, 3, 5, 7, 8, 10]
        assert req["effectiveControls"]["density"] == 0.5 and req["kind"] == "composition"
        assert [str(v) for v in validate_request(req)] == []
    custom = fake_analysis(genre=Estimate("Custom", 0.3, {"customGenre": "sparse melodic"}))
    s = mapping.request_settings(custom)
    assert (s["genre"], s["customGenre"]) == ("Custom", "sparse melodic")
    assert validate_request(mapping.seed_request(custom, base)) == []


def test_result_round_trip_and_no_path():
    a = fake_analysis()
    d = a.to_dict()
    assert SongAnalysis.from_dict(json.loads(json.dumps(d))).to_dict() == d
    assert d["source"]["fileName"] == "song.wav"
    assert "\\" not in json.dumps(d["source"]) and "/" not in d["source"]["fileName"]


# ---------------------------------------------------------------- HTTP routes

class FakeTx:
    name = "bridge"

    def __init__(self, fail=None):
        self.calls, self.fail = [], fail

    def send_params(self, slot, writes, at_next_bar):
        if self.fail:
            raise self.fail
        self.calls.append((slot, list(writes), at_next_bar))

    def close(self):
        pass


class FakeDelivery:
    def __init__(self, tx):
        self._tx = tx

    def health(self):
        return {"mode": "bridge"}

    def shutdown(self, timeout=2.0):
        pass


def client(tx=None):
    config = ServiceConfig(allowed_hosts=("127.0.0.1", "testserver"))
    app = create_app(config, TOKEN, delivery=FakeDelivery(tx) if tx else None)
    return TestClient(app)


def test_apply_route_writes_through_bridge():
    tx = FakeTx()
    c = client(tx)
    r = c.post("/v1/analyze/apply", headers=AUTH,
               json={"slot": 2, "writes": [{"paramId": "setup.key", "value": 9 / 11},
                                           {"paramId": "rhythm.density", "value": 0.5}]})
    assert r.status_code == 200 and r.json() == {"status": "ok", "written": 2}
    assert tx.calls == [(2, [("setup.key", 9 / 11), ("rhythm.density", 0.5)], False)]


def test_apply_route_refusals():
    from genesis_service.delivery import BridgeRefused, TransportError
    c = client(FakeTx())
    assert c.post("/v1/analyze/apply", json={"slot": 1, "writes": []}).status_code == 401
    bad = [({"slot": 5, "writes": [{"paramId": "setup.key", "value": 0}]}, 400, "invalid_request"),
           ({"slot": 1, "writes": [{"paramId": "generation.variation", "value": 0}]}, 400, "invalid_writes"),
           ({"slot": 1, "writes": "x"}, 400, "invalid_request")]
    for body, code, err in bad:
        r = c.post("/v1/analyze/apply", headers=AUTH, json=body)
        assert (r.status_code, r.json()["error"]["code"]) == (code, err)
    ok = {"slot": 1, "writes": [{"paramId": "setup.key", "value": 0}]}
    r = client(FakeTx(BridgeRefused("slot_unbound"))).post("/v1/analyze/apply", headers=AUTH, json=ok)
    assert (r.status_code, r.json()["error"]["code"]) == (502, "bridge_refused")
    r = client(FakeTx(TransportError("x"))).post("/v1/analyze/apply", headers=AUTH, json=ok)
    assert (r.status_code, r.json()["error"]["code"]) == (503, "bridge_unavailable")


def test_analyze_route_rejects_bad_paths(tmp_path):
    c = client()
    assert c.post("/v1/analyze", json={"path": "x.wav"}).status_code == 401
    txt = tmp_path / "notes.txt"
    txt.write_text("hi")
    for body in ({"path": str(txt)}, {"path": str(tmp_path / "missing.wav")}):
        r = c.post("/v1/analyze", headers=AUTH, json=body)
        assert (r.status_code, r.json()["error"]["code"]) == (400, "invalid_path")
        assert str(tmp_path) not in r.text            # never echo the path
    r = c.post("/v1/analyze", headers=AUTH, json={"path": str(txt), "seconds": -1})
    assert r.status_code == 400
    r = c.post("/v1/analyze", headers=AUTH, json={"nope": 1})
    assert r.status_code == 400


# ---------------------------------------------------------------- synthetic audio (needs librosa)

SR = 22050
BPM = 120.0
A_MINOR_MELODY = [69, 72, 76, 79, 76, 72, 74, 71]       # A C E G E C D B (A natural minor)


def synth_song(path: Path, seconds: float = 36.0, bpm: float = BPM) -> None:
    np = pytest.importorskip("numpy")
    sf = pytest.importorskip("soundfile")
    n = int(seconds * SR)
    y = np.zeros(n, dtype=np.float64)
    beat = 60.0 / bpm
    rng = np.random.default_rng(7)

    def add(start, dur, sig):
        i = int(start * SR)
        j = min(n, i + len(sig))
        if i < n:
            y[i:j] += sig[: j - i]

    def tone(midi, dur, amp):
        t = np.arange(int(dur * SR)) / SR
        f = 440.0 * 2 ** ((midi - 69) / 12)
        env = np.exp(-t * 3.0) * np.minimum(1.0, t / 0.005)
        return amp * env * (np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t))

    kick_t = np.arange(int(0.15 * SR)) / SR
    kick = 0.9 * np.sin(2 * np.pi * (50 + 80 * np.exp(-kick_t * 30)) * kick_t) * np.exp(-kick_t * 25)
    hat = 0.15 * rng.standard_normal(int(0.03 * SR)) * np.exp(-np.arange(int(0.03 * SR)) / SR * 150)
    beats = int(seconds / beat)
    for b in range(beats):
        add(b * beat, 0.15, kick)
        add(b * beat + beat / 2, 0.03, hat)
        bar_root = 45 if (b // 4) % 2 == 0 else 52            # A2 / E2 bass, one note per beat
        add(b * beat, beat * 0.9, tone(bar_root, beat * 0.9, 0.35))
        for k in range(2):                                      # 8th-note melody
            note = A_MINOR_MELODY[(2 * b + k) % len(A_MINOR_MELODY)]
            add(b * beat + k * beat / 2, beat / 2 * 0.9, tone(note, beat / 2 * 0.9, 0.25))
    y /= np.max(np.abs(y)) * 1.1
    sf.write(str(path), y.astype(np.float32), SR)


@pytest.fixture(scope="module")
def synth(tmp_path_factory):
    pytest.importorskip("librosa")
    p = tmp_path_factory.mktemp("song") / "synthetic song.wav"
    synth_song(p)
    from genesis_service.analysis import analyze
    stages = []
    a = analyze(p, max_seconds=None, notes=False, progress=lambda s, f, m: stages.append((s, f)))
    return p, a, stages


def test_synthetic_tempo_key_meter(synth):
    _, a, stages = synth
    assert abs(float(a.tempo.value) - BPM) <= 2.0, a.tempo
    assert a.meter.value == 4
    assert a.key.value == 9, a.key            # A
    assert a.scale.value in ("Natural Minor", "Dorian", "Minor Pentatonic", "Harmonic Minor",
                             "Melodic Minor"), a.scale
    assert a.division.value in ("1/8", "1/16"), a.division
    assert 0.0 < float(a.density.value) <= 1.0
    assert a.genre.value in GENRES
    assert int(a.phrase.value) in (2, 4, 8, 16)
    assert [s for s, _ in stages][0] == "load" and stages[-1] == ("done", 1.0)
    fr = [f for _, f in stages]
    assert fr == sorted(fr)


def test_synthetic_result_is_device_shaped(synth):
    _, a, _ = synth
    items = mapping.plan(a, mapping.GROUP_NAMES, min_confidence={g: 0.0 for g in mapping.GROUP_NAMES})
    w = mapping.check_writes(mapping.device_writes(items))
    assert {pid for pid, _ in w} == mapping.APPLY_PARAM_IDS
    d = a.to_dict()
    assert d["source"]["fileName"] == "synthetic song.wav"
    assert json.dumps(d)       # JSON-serializable (numpy types converted)


def test_cli_json_and_errors(synth, tmp_path, capsys):
    from genesis_service.analysis.cli import main
    p, _, _ = synth
    out = tmp_path / "r.json"
    assert main([str(p), "--no-notes", "--seconds", "20", "--json", "--out", str(out)]) == 0
    printed = json.loads(capsys.readouterr().out)
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert printed == saved and saved["schema"] == "genesis-analysis-result/1"
    assert saved["analysis"]["source"]["analyzedS"] <= 20.5
    assert {"settings", "effectiveControls", "bitwig"} <= set(saved["preset"])
    assert main([str(tmp_path / "missing.wav")]) == 2
    short = tmp_path / "short.wav"
    synth_song(short, seconds=3.0)
    assert main([str(short), "--no-notes"]) == 2


def test_module_entry_point_routes_analyze(synth, capsys):
    from genesis_service.__main__ import main
    p, _, _ = synth
    assert main(["analyze", str(p), "--no-notes", "--seconds", "15"]) == 0
    assert "GENESIS song analysis" in capsys.readouterr().out


def test_analyze_route_on_synthetic(synth):
    p, _, _ = synth
    r = client().post("/v1/analyze", headers=AUTH, json={"path": str(p), "seconds": 20, "notes": False})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["analysis"]["source"]["fileName"] == p.name and len(body["plan"]) == 9
    ds, dc = body["deviceSettings"], body["deviceSettingsConfidence"]
    assert set(ds) == set(dc) == {"genre", "root", "scale", "phraseBars"}
    assert ds["genre"] in GENRES and ds["scale"] in scales.SCALE_NAMES
    assert 0 <= ds["root"] <= 11 and ds["phraseBars"] in (2, 4, 8, 16)
    assert all(0.0 <= v <= 1.0 for v in dc.values())


def test_notes_with_basic_pitch(synth, tmp_path):
    from genesis_service.analysis import analyze, notes_available
    ok, why = notes_available()
    if not ok:
        pytest.skip(f"basic-pitch not usable here: {why}")
    p, _, _ = synth
    midi = tmp_path / "n.mid"
    a = analyze(p, max_seconds=20, notes=True, midi_out=midi)
    assert a.notes and a.notes["noteCount"] > 10 and midi.stat().st_size > 0
    assert a.notes["keyFromNotes"]["root"] == 9
    assert a.notes["melody"]["inScaleShare"] > 0.8


# ---------------------------------------------------------------- launcher Song tab glue

@pytest.fixture
def song_mod(monkeypatch, tmp_path):
    sys.path.insert(0, str(REPO / "packaging" / "launcher"))
    from genesis_launcher import core, song
    monkeypatch.setattr(core, "state_dir", lambda: tmp_path / "GENESIS")
    return song


def test_launcher_progress_lines(song_mod):
    prog, logs = [], []
    assert song_mod.handle_line('PROGRESS {"stage":"key","fraction":0.45,"message":"estimating key"}',
                                lambda f, m: prog.append(f), logs.append)
    assert prog == [0.45] and logs == ["estimating key"]
    assert not song_mod.handle_line("[C:\\vcpkg\\mpg123] error: No comment text", prog.append, logs.append)
    assert not song_mod.handle_line("WARNING:root:Coremltools is not installed.", prog.append, logs.append)
    assert song_mod.handle_line("genesis_service analyze: file not found", prog.append, logs.append)
    assert logs[-1] == "file not found"


def test_launcher_options_and_names(song_mod, tmp_path):
    o = song_mod.Options(whole_song=False, notes=False, midi=True)
    args = o.cli_args(tmp_path / "r.json", tmp_path / "r.mid")
    assert args[:2] == ["--seconds", str(song_mod.QUICK_SECONDS)] and "--notes" in args and "--midi" in args
    assert song_mod.Options(whole_song=True, notes=False).cli_args(tmp_path / "r.json", None)[:2] == ["--full", "--no-notes"]
    assert song_mod.safe_stem("My Song (final) [v2].mp3") == "My_Song_final_v2"
    run = song_mod.Run(tmp_path / "x.mp3", o, lambda *a: None, lambda *a: None, lambda *a: None)
    cmd = run.command()
    assert "--run-analysis" in cmd and "--progress-json" in cmd
    assert run.out_json.parent == tmp_path / "GENESIS" / "analysis"


def test_launcher_apply_without_service(song_mod):
    with pytest.raises(RuntimeError, match="not running"):
        song_mod.apply_to_device(1, [{"paramId": "setup.key", "normalized": 0.5}])
    with pytest.raises(RuntimeError, match="Nothing"):
        song_mod.apply_to_device(1, [])


def test_launcher_rows_from_result(song_mod):
    a = fake_analysis()
    result = {"analysis": a.to_dict(), "plan": [i.to_dict() for i in mapping.plan(a)]}
    rows = song_mod.info_rows(result)
    assert rows[0]["label"] == "Tempo" and "Bitwig" in rows[0]["note"]
    text = song_mod.summary_text(result)
    assert "123.0 bpm" in text and "[x] Key" in text
    assert song_mod.confidence_level(0.7) == "high" and song_mod.confidence_level(0.1) == "low"


def test_launcher_run_end_to_end(song_mod, synth):
    """The real child process: python -m genesis_launcher --run-analysis ... (source mode)."""
    import queue
    p, _, _ = synth
    q: "queue.Queue" = queue.Queue()
    run = song_mod.Run(p, song_mod.Options(notes=False), lambda f, m: q.put(("p", f)),
                       lambda m: q.put(("l", m)), lambda r, e: q.put(("done", (r, e))))
    run.start()
    events = []
    while True:
        kind, payload = q.get(timeout=180)
        events.append(kind)
        if kind == "done":
            break
    result, err = payload
    assert err is None, err
    assert result["analysis"]["source"]["fileName"] == p.name
    assert "p" in events and math.isfinite(result["analysis"]["tempo"]["value"])


def test_apply_writes_are_strict_and_snapped():
    from genesis_service.analysis.mapping import check_writes
    for bad in ("0.5", True, 10 ** 400, float("nan")):
        with pytest.raises(ValueError):
            check_writes([("setup.key", bad)])
    with pytest.raises(ValueError):
        check_writes([("setup.scale", 1.0)])                   # "Active scale"
    (pid, x), = check_writes([("setup.genre", 0.37)])
    from genesis_core.types import GENRES
    assert abs(x * (len(GENRES) - 1) - round(x * (len(GENRES) - 1))) < 1e-9
    (_, d), = check_writes([("rhythm.density", 0.37)])
    assert d == 0.37


def test_network_paths_are_refused():
    from genesis_service.analysis.features import check_path
    for p in (r"\\server\share\song.wav", "//server/share/song.wav"):
        with pytest.raises(ValueError, match="network"):
            check_path(p)
