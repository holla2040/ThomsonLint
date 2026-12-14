"""Coordinate-unit normalisation: Fusion reports geometry in the grid unit."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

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


def test_copper_weights_from_the_export_folder(tmp_path):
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


# ---------------------------------------------------------------------------
# copper.json: checked at capture, a bad file stops it (issue #39)
# ---------------------------------------------------------------------------

def _stack():
    return {"copper_stack": [
        {"index": 0, "position": "top", "layer_number": 1, "layer_name": "Top"},
        {"index": 1, "position": "bottom", "layer_number": 304, "layer_name": "Bottom"}]}


def test_invalid_copper_json_names_line_and_column(tmp_path):
    # Turbo's first attempt: several objects after "layers".
    (tmp_path / "copper.json").write_text(
        '{\n    "default_oz": 1,\n    "layers": {\n        "Top": 2\n    }, {\n'
        '        "Bottom": 2\n    }\n}\n', encoding="utf-8")
    with pytest.raises(fx.CaptureError, match=r"copper\.json is not valid JSON: .* "
                                               r"at line 5, column 8"):
        fx.load_copper_config(tmp_path)
    with pytest.raises(fx.CaptureError):
        fx.apply_copper_weights(_stack(), tmp_path)


def test_trailing_commas_are_accepted_with_a_note(tmp_path, capsys):
    # Turbo's second attempt (issue #39), plus a comma inside a string.
    (tmp_path / "copper.json").write_text(
        '{\n    "default_oz": 1,\n    "note": "a, }",\n    "layers": {\n'
        '        "Top": 2,\n        "Bottom": 2,\n    },\n}\n', encoding="utf-8")
    stack = _stack()
    fx.apply_copper_weights(stack, tmp_path)
    assert [e["copper_oz"] for e in stack["copper_stack"]] == [2, 2]
    assert "accepted trailing comma(s) on line(s) 6, 7" in capsys.readouterr().err


def test_copper_json_values_are_checked(tmp_path, capsys):
    f = tmp_path / "copper.json"
    for text, msg in [('[1, 2]', "top level must be an object"),
                      ('{"default_oz": "1"}', "default_oz must be a positive number"),
                      ('{"layers": [2]}', '"layers" must be an object'),
                      ('{"layers": {"Top": 0}}', "layer 'Top': copper weight"),
                      ('{"layers": {"Top": true}}', "layer 'Top': copper weight")]:
        f.write_text(text, encoding="utf-8")
        with pytest.raises(fx.CaptureError, match=msg):
            fx.load_copper_config(tmp_path)
    f.write_text('{"layers": {"Top": 2, "Botom": 2}}', encoding="utf-8")
    fx.apply_copper_weights(_stack(), tmp_path)
    assert "layer 'Botom' is not a copper layer of this board" in capsys.readouterr().err
    f.unlink()
    assert fx.load_copper_config(tmp_path) is None


def test_bad_copper_json_stops_the_capture_before_the_last_run_is_cleared(tmp_path):
    out = tmp_path / "exports" / "d"
    out.mkdir(parents=True)
    old = out / "d-thomson-export-brd.json"
    old.write_text("{}", encoding="utf-8")
    (out / "copper.json").write_text('{"layers": {"Top": 2,}', encoding="utf-8")

    def args(verb, no_board=False):
        return SimpleNamespace(design="d", out=None, exports_root=str(tmp_path / "exports"),
                               archive_kinds=fx.ARCHIVE_KINDS[verb], no_board=no_board)
    for a in (args("all"), args("brd")):
        with pytest.raises(fx.CaptureError, match="line 1, column 22"):
            fx._out_dir(None, a, board_side=False)
        assert old.exists()                  # nothing archived or cleared
    # A schematic-only capture doesn't need copper weights.
    assert fx._out_dir(None, args("all", no_board=True), board_side=False) == out


# ---------------------------------------------------------------------------
# Pads of mirrored (bottom-side) parts: pick the order Fusion uses (issue #42)
# ---------------------------------------------------------------------------

_CONTACTS = [{"name": "1", "x": -1.0, "y": 0.5}, {"name": "2", "x": 1.0, "y": 0.5},
             {"name": "3", "x": 0.0, "y": -2.0}]


def _fusion_pads(el, mirror_first):
    return {c["name"]: fx.Exporter._element_transform(el, c["x"], c["y"], mirror_first)
            for c in _CONTACTS}


@pytest.mark.parametrize("angle", [90.0, 270.0])
@pytest.mark.parametrize("fusion_mirror_first", [True, False])
def test_bottom_side_r90_pads_follow_fusions_own_positions(angle, fusion_mirror_first):
    el = {"x": 10.0, "y": 20.0, "angle": angle, "mirror": True}
    known = _fusion_pads(el, fusion_mirror_first)
    del known["3"]                                   # unconnected pad: no global row
    pads, dev, mirror_first = fx.Exporter.place_pads(el, _CONTACTS, known)
    assert mirror_first is fusion_mirror_first and dev < 1e-3
    expect = _fusion_pads(el, fusion_mirror_first)
    for p in pads:                                   # the unconnected pad follows too
        assert (p["x_mm"], p["y_mm"]) == pytest.approx(expect[p["name"]], abs=1e-4)
    # the two orders really are point reflections through the origin here
    other = _fusion_pads(el, not fusion_mirror_first)["1"]
    assert (other[0] - 10, other[1] - 20) == pytest.approx(
        (-(expect["1"][0] - 10), -(expect["1"][1] - 20)), abs=1e-9)


def test_orders_agree_at_0_and_180_and_top_parts_have_one():
    for angle in (0.0, 180.0):
        el = {"x": 0.0, "y": 0.0, "angle": angle, "mirror": True}
        a, b = _fusion_pads(el, True), _fusion_pads(el, False)
        for k in a:
            assert a[k] == pytest.approx(b[k], abs=1e-9)
    top = {"x": 5.0, "y": 5.0, "angle": 90.0, "mirror": False}
    pads, dev, mirror_first = fx.Exporter.place_pads(top, _CONTACTS, {})
    assert mirror_first is True and dev == 0.0
    assert (pads[0]["x_mm"], pads[0]["y_mm"]) == pytest.approx((4.5, 4.0))
