"""Coordinate-unit normalisation: Fusion reports geometry in the grid unit."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import fusion_export as fx  # noqa: E402

# The same schematic wire, as Fusion returned it live under each GRID setting.
LIVE = {
    "mm":   {"x1": 139.7,  "y1": 78.74, "width": 0.1524, "length": 2.54},
    "mil":  {"x1": 5500,   "y1": 3100,  "width": 6,      "length": 100},
    "inch": {"x1": 5.5,    "y1": 3.1,   "width": 0.006,  "length": 0.1},
    "mic":  {"x1": 139700, "y1": 78740, "width": 152.4,  "length": 2540},
}


@pytest.mark.parametrize("unit", list(LIVE))
def test_every_grid_unit_lands_on_the_same_mm(unit):
    row = dict(LIVE[unit], layer=91, object_id=3853, angle=90)
    fx.rows_to_mm([row], unit)
    for key, want in LIVE["mm"].items():
        assert row[key] == pytest.approx(want), key
    # Non-length fields are untouched.
    assert (row["layer"], row["object_id"], row["angle"]) == (91, 3853, 90)


def test_missing_unit_is_left_as_is():
    row = {"x": 1.0}
    fx.rows_to_mm([row], None)
    assert row == {"x": 1.0}


def test_unknown_unit_refuses_instead_of_guessing():
    with pytest.raises(fx.CaptureError, match="furlong"):
        fx.rows_to_mm([{"x": 1}], "furlong")


class _FakeBridge:
    """Two pages in mil, then empty — like a mil-grid design."""

    def __init__(self):
        self.pages = [
            {"coordinate_unit": "mil", "items": [{"x": 1000, "y": 0, "width": 10}]},
            {"coordinate_unit": "mil", "items": [{"x": 2000, "y": 500, "width": 20}]},
            {"coordinate_unit": "mil", "items": []},
        ]

    def read(self, entity, obj):
        return self.pages.pop(0)


def test_exporter_read_normalises_every_page():
    exp = fx.Exporter(_FakeBridge())
    rows = exp._read("electronics.Wire")
    assert [r["x"] for r in rows] == pytest.approx([25.4, 50.8])
    assert [r["width"] for r in rows] == pytest.approx([0.254, 0.508])
