"""DRC type naming: airwires are recognised by description, not by the enum."""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import fusion_export as fx  # noqa: E402


def test_live_airwire_row_is_named_airwire():
    # What Fusion actually returns for an unrouted connection.
    row = {"description": "Air Wire", "type": 4, "layer": 19}
    assert fx.drc_type_name(row) == "airwire"
    # Description must win even if a later build changes the enum.
    assert fx.drc_type_name({"description": "  aIR Wire ", "type": 2}) == "airwire"


def test_other_rows_use_the_measured_numbers():
    # Measured on 2707.1.23: the row's type is the documented enum plus one.
    assert fx.drc_type_name({"description": "Wire Stub", "type": 1}) == "warning"
    assert fx.drc_type_name({"description": "Board Outline Clearance", "type": 2}) == "failure"
    assert fx.drc_type_name({"description": "x", "type": 4}) == "airwire"


def test_unknown_type_passes_through():
    assert fx.drc_type_name({"description": "Something New", "type": 9}) == 9


def test_consistency_and_missing_fields():
    assert fx.drc_type_name({"description": "Net differs", "type": 3}) == "consistency"
    assert fx.drc_type_name({"description": "Wire Stub"}) is None
    assert fx.drc_type_name({"type": 2}) == "failure"
    assert fx.drc_type_name({"description": None, "type": 4}) == "airwire"
    assert fx.drc_type_name({}) is None
