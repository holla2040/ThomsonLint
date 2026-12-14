"""Schematic notes: the free text on the sheets reaches the export (issue #43)."""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import fusion_export as fx  # noqa: E402

SHEETS = [{"object_id": 10, "number": 1, "module_object_id": 0},
          {"object_id": 20, "number": 2, "module_object_id": 0}]


def text(oid, value, sheet=10, x=0.0, y=0.0, layer=97, **owner):
    row = {"object_id": oid, "sheet_object_id": sheet, "value": value,
           "x": x, "y": y, "layer": layer, "symbol_object_id": 0,
           "package_object_id": 0, "board_object_id": 0}
    row.update(owner)
    return row


def test_free_text_kept_with_its_sheet_number():
    notes = fx.schematic_notes([text(1, "Max output 6 A", sheet=20, x=10, y=50)], SHEETS)
    assert notes == [{"sheet": 2, "text": "Max output 6 A", "layer": 97,
                      "x_mm": 10.0, "y_mm": 50.0}]


def test_symbol_package_board_and_empty_text_left_out():
    rows = [text(1, ">NAME", symbol_object_id=5),
            text(2, ">VALUE", package_object_id=6),
            text(3, "board text", board_object_id=7),
            text(4, "   "),
            text(5, "no sheet", sheet=0),
            text(6, "keep me")]
    assert [n["text"] for n in fx.schematic_notes(rows, SHEETS)] == ["keep me"]


def test_sorted_by_sheet_then_top_to_bottom():
    rows = [text(1, "s2", sheet=20, y=100),
            text(2, "s1 low", y=10),
            text(3, "s1 high", y=90),
            text(5, "left", y=90, x=-10),
            text(4, "unknown sheet", sheet=99)]
    got = fx.schematic_notes(rows, SHEETS)
    assert [n["text"] for n in got] == ["left", "s1 high", "s1 low", "s2", "unknown sheet"]
    assert got[-1]["sheet"] is None
