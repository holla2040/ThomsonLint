"""Fusion Electronics API 2707.1.23: regressions and the read-only supplement.

Nothing here talks to Fusion: the bridge is faked.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import fusion_bridge as fb  # noqa: E402
import fusion_export as fx  # noqa: E402

REFUSED = {"error": "Validation failed with 2 error(s):\n  1. At "
                    "'/<root>/[\"entity_type\"]': Failed to match against any enum values."}


# ---------------------------------------------------------------------------
# Phase 0: electronics.Attribute is gone; a refused read is not "no rows"
# ---------------------------------------------------------------------------

def test_refused_read_raises_instead_of_reading_empty(monkeypatch):
    bridge = fb.FusionBridge(host="127.0.0.1")
    monkeypatch.setattr(bridge, "call_tool", lambda name, args: dict(REFUSED))
    with pytest.raises(fb.BridgeError, match="electronics.Attribute refused"):
        bridge.read("electronics.Attribute")
    with pytest.raises(fb.BridgeError):
        bridge.read_all("electronics.Attribute")


def test_empty_read_is_still_empty(monkeypatch):
    bridge = fb.FusionBridge(host="127.0.0.1")
    monkeypatch.setattr(bridge, "call_tool",
                        lambda name, args: {"items": [], "coordinate_unit": "mm"})
    assert bridge.read_all("electronics.PlacedAttribute") == []


class AttrBridge:
    """Serves part attributes under the entity names in ``known`` only."""

    def __init__(self, known, filtered_only=False):
        self.known, self.filtered_only, self.reads = known, filtered_only, []
        self.rows = [
            {"object_id": -2147483648, "part_object_id": 11, "name": "LCSC", "value": "C1"},
            {"object_id": -2147483647, "part_object_id": 12, "name": "DNP", "value": "1"},
        ]

    def read(self, entity, obj=None):
        self.reads.append(entity)
        if entity not in self.known:
            raise fb.BridgeError(f"read of {entity} refused: {REFUSED['error']}")
        obj = obj or {}
        if obj.get("pagination", {}).get("offset"):
            return {"items": []}
        flt = obj.get("filters")
        if flt:
            assert flt == [{"property": "part_object_id", "op": "eq", "value": flt[0]["value"]}]
            return {"items": [r for r in self.rows
                              if r["part_object_id"] == flt[0]["value"]]}
        return {"items": [] if self.filtered_only else list(self.rows)}


PARTS = [{"object_id": 11, "name": "R1"}, {"object_id": 12, "name": "R2"}]


def test_attributes_come_from_part_attribute_on_1_23():
    exp = fx.Exporter(AttrBridge({"electronics.PartAttribute"}))
    rows = exp._read_part_attributes(PARTS)
    assert {(r["part_object_id"], r["name"]) for r in rows} == {(11, "LCSC"), (12, "DNP")}
    assert exp.attribute_entity == "electronics.PartAttribute"
    assert "electronics.Attribute" not in exp.bridge.reads


def test_attributes_fall_back_to_the_old_entity_on_older_builds():
    exp = fx.Exporter(AttrBridge({"electronics.Attribute"}))
    rows = exp._read_part_attributes(PARTS)
    assert sorted((r["part_object_id"], r["name"], r["value"]) for r in rows) == [
        (11, "LCSC", "C1"), (12, "DNP", "1")]
    assert exp.attribute_entity == "electronics.Attribute"


def test_attributes_under_a_part_filter_only():
    exp = fx.Exporter(AttrBridge({"electronics.PartAttribute"}, filtered_only=True))
    rows = exp._read_part_attributes(PARTS)
    assert sorted((r["part_object_id"], r["name"], r["value"]) for r in rows) == [
        (11, "LCSC", "C1"), (12, "DNP", "1")]


def test_no_attribute_entity_warns_and_carries_on(capsys):
    exp = fx.Exporter(AttrBridge(set()))
    assert exp._read_part_attributes(PARTS) == []
    assert exp.attribute_entity is None
    assert "attributes are unreadable" in capsys.readouterr().err


def test_read_source_check_flags_the_wrong_design(capsys):
    ok = {"available": True, "name": "comet sch"}
    fx.check_read_source(ok, "C:/Users/x/Temp/Neutron/sch-1/comet sch.sch")
    assert ok["read_source_matches"] is True
    assert capsys.readouterr().err == ""

    bad = {"available": True, "name": "comet project"}
    fx.check_read_source(bad, r"C:\Temp\sch-2\probe-2707-agentic-run2 sch.sch")
    assert bad["read_source_matches"] is False
    assert bad["read_source"] == "probe-2707-agentic-run2 sch"
    assert "wrong design" in capsys.readouterr().err

    latched = {"available": False, "reason": "latched"}
    fx.check_read_source(latched, "x/y.sch")
    assert "read_source_matches" not in latched
