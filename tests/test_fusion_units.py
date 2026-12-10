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


# ---------------------------------------------------------------------------
# Wire on pad and copper weight (issue #36)
# ---------------------------------------------------------------------------

def test_wire_on_its_own_pad_is_not_trace():
    import math
    rect = ("rect", 0.0, 0.0, 2.0, 1.0, 0.0)          # 2 x 1 mm pad at origin
    # A wire ending at the pad centre: half of the 2 mm pad length is on it.
    assert math.isclose(fx.on_pad_fraction((-3, 0), (0, 0), [rect]), 1 / 3)
    # Entirely on the pad (a neck-down drawn on the pad itself).
    assert fx.on_pad_fraction((-0.5, 0), (0.5, 0), [rect]) == 1.0
    # Missing it.
    assert fx.on_pad_fraction((-3, 2), (3, 2), [rect]) == 0.0
    # Rotated 90 degrees: now 1 mm wide along x.
    rot = ("rect", 0.0, 0.0, 2.0, 1.0, 90.0)
    assert math.isclose(fx.on_pad_fraction((-2, 0), (2, 0), [rot]), 0.25)
    # Joining two thermal pads: only the gap between them is trace; an
    # overlap is not counted twice.
    a, b = ("rect", 0.0, 0.0, 2.0, 1.0, 0.0), ("rect", 3.0, 0.0, 2.0, 1.0, 0.0)
    assert math.isclose(fx.on_pad_fraction((0, 0), (3, 0), [a, b]), 2 / 3)
    assert math.isclose(fx.on_pad_fraction((-1, 0), (1, 0), [a, a]), 1.0)
    # Through-hole pad: a circle.
    circ = ("circle", 0.0, 0.0, 1.0)
    assert math.isclose(fx.on_pad_fraction((-3, 0), (3, 0), [circ]), 1 / 3)


def test_copper_weights_from_the_design_folder(tmp_path):
    stack = {"copper_stack": [
        {"index": 0, "position": "top", "layer_number": 1, "layer_name": "Top"},
        {"index": 1, "position": "bottom", "layer_number": 304, "layer_name": "Bottom"}]}
    fx.apply_copper_weights(stack, tmp_path)
    assert [e["copper_oz"] for e in stack["copper_stack"]] == [None, None]
    assert stack["copper_weight_source"].startswith("unknown")

    (tmp_path / "copper.json").write_text(
        '{"default_oz": 1, "layers": {"Bottom": 2}}', encoding="utf-8")
    fx.apply_copper_weights(stack, tmp_path)
    assert [e["copper_oz"] for e in stack["copper_stack"]] == [1, 2]
    assert "designer-supplied" in stack["copper_weight_source"]

    (tmp_path / "copper.json").write_text('{"layers": {"304": 0.5}}', encoding="utf-8")
    fx.apply_copper_weights(stack, tmp_path)
    assert [e["copper_oz"] for e in stack["copper_stack"]] == [None, 0.5]


# ---------------------------------------------------------------------------
# Pour outlines and vias in the board export (issue #37)
# ---------------------------------------------------------------------------

def test_chain_outline_orders_and_closes():
    square = [(0, 0, 2, 0), (2, 0, 2, 2), (2, 2, 0, 2), (0, 2, 0, 0)]
    assert fx.chain_outline(square) == [[0, 0], [2, 0], [2, 2], [0, 2]]
    # shuffled and one segment reversed: same polygon
    mixed = [square[0], square[2], (2, 2, 2, 0), square[3]]
    assert fx.chain_outline(mixed) == [[0, 0], [2, 0], [2, 2], [0, 2]]
    # not one chain: read order, no exception
    assert fx.chain_outline([(0, 0, 1, 0), (5, 5, 6, 6)]) == [[0, 0], [5, 5]]
    assert fx.chain_outline([]) == []


def test_thermal_width_is_converted_from_mil():
    rows = fx.rows_to_mm([{"thermal_width": 10.0, "width": 10.0, "layer": 1}], "mil")
    assert rows[0]["thermal_width"] == pytest.approx(0.254)
    assert rows[0]["layer"] == 1
