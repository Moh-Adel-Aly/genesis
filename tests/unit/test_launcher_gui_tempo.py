"""Song tab tempo picker helpers (no Tk needed)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packaging" / "launcher"))
from genesis_launcher.gui import _TEMPO_AUTO, _tempo_label, _tempo_value  # noqa: E402


def test_auto_means_detect():
    assert _tempo_value(_TEMPO_AUTO) is None
    assert _tempo_value("") is None


def test_label_round_trips():
    label = _tempo_label({"bpm": 160.67, "why": "x4/3, another section"})
    assert label.startswith("160.7 bpm")
    assert _tempo_value(label) == 160.7


def test_garbage_and_out_of_range_are_auto():
    assert _tempo_value("fast") is None
    assert _tempo_value("5000.0 bpm (x)") is None
