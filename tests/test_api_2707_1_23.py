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
        self.filters = []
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
            self.filters.append(flt)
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
    assert exp.bridge.filters == [[{"property": "part_object_id", "op": "eq", "value": i}]
                                  for i in (11, 12)]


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


# ---------------------------------------------------------------------------
# Phase 2: the read-only supplement and the row fields new in 2707.1.23
# ---------------------------------------------------------------------------

import fusion_scripts as fs  # noqa: E402

SCH_FILE = "C:/Temp/Neutron/sch-1/demo sch.sch"
BRD_FILE = "C:/Temp/Neutron/brd-1/demo brd.brd"

PIN_COLS = ["part", "instance", "gate", "pin", "pads", "net",
            "unconnect_marked", "direction", "sheet", "module"]


def make_supplement(**over):
    """What SUPPLEMENT_SCRIPT prints, in the shape measured live on 2707.1.23."""
    supp = {
        "fusion_build": "2707.1.23", "missing": [], "errors": [],
        "active_document": "demo sch", "active_type": "SchematicDocument",
        "schematic": {
            "name": "demo sch", "checked": False, "error_count": 0,
            "classes": [{"number": 0, "name": "default", "width_mm": 0.25,
                         "drill_mm": 0.4, "clearance_mm": 0.2}],
            "variant_defs": [{"name": "LITE", "active": True}],
            "active_variant": "LITE",
            "part_variants": {"R2": [{"variant": "LITE", "populate": False,
                                      "value": "", "technology": ""}]},
            "pin_columns": PIN_COLS,
            "pins": [
                ["U1", "U1A", "A", "OUT", ["1"], "SIG", False, 2, 1, ""],
                ["U1", "U1A", "A", "IN+", ["3"], None, False, 1, 1, ""],
                ["U1", "U1A", "A", "NC", ["8"], None, True, 0, 1, ""],
                ["U1", "U1B", "B", "OUT", ["7"], None, False, 2, 1, ""],
                ["Q1", "Q1", "G$1", "D", ["5", "6", "7"], "SIG", False, 6, 1, ""],
                ["R2", "R2", "G$1", "1", ["1"], None, False, 6, 2, ""],
                ["GND1", "GND1", "G$1", "GND", [], "GND", False, 8, 1, ""],
            ],
            "unconnect_mark_count": 1,
            "counts": {"parts": 4, "nets": 2, "sheets": 2, "modules": 0},
        },
        "board": {
            "name": "demo brd", "checked": True, "error_count": 1,
            "errors_by_type_state": {"4/0": 1},
            "airwires": [
                {"signal": "SIG", "from": {"ref": "U1", "pad": "1", "name": "U1.1"},
                 "to": {"ref": "Q1", "pad": "5", "name": "Q1.5"}, "length_mm": 3.1234567,
                 "x1_mm": 0.0, "y1_mm": 0.0, "x2_mm": 3.0, "y2_mm": 0.87},
                {"signal": "GND", "from": {"ref": "U1", "pad": "4", "name": "U1.4"},
                 "to": None, "length_mm": 1.0, "x1_mm": 1, "y1_mm": 1, "x2_mm": 2, "y2_mm": 1},
            ],
            "elements": {"U1": [True, False], "R2": [False, True]},
            "signals": {"SIG": {"total_length_mm": 12.5, "airwire_count": 1,
                                "class": "default", "pour_layers": []}},
            "classes": [], "variant_defs": [], "counts": {"elements": 2, "signals": 1},
        },
        "modified": {"demo sch": False, "demo brd": False}, "seconds": 0.05,
        "available": True,
    }
    supp.update(over)
    return supp


def sch_doc():
    return {"components": [{"ref": "U1", "populate": True}, {"ref": "Q1", "populate": True},
                           {"ref": "R2", "populate": False}],
            "nets": [{"name": "SIG", "class": {"name": "default", "clearance_mm": None}}],
            "analysis": {"floating_inputs": []}}


def test_supplement_scripts_are_valid_python_and_fully_substituted():
    for src in (fs.supplement_script("C:/x/s.json"), fs.supplement_script(None),
                fs.run_drc_script(), fs.erc_script(False), fs.erc_script(True)):
        compile(src, "<script>", "exec")
        assert "__TL_" not in src
        assert "def run(_context):" in src


def test_parse_marked_takes_the_last_marked_line():
    # A crashed earlier script can leak its stdout into this response.
    msg = ('leaked junk\nTHOMSONLINT_SUPP {"stale": 1}\nmore\n'
           'THOMSONLINT_SUPP {"fusion_build": "2707.1.23"}\n')
    assert fs.parse_marked(msg, fs.MARK_SUPP) == {"fusion_build": "2707.1.23"}
    assert fs.parse_marked("nothing here", fs.MARK_SUPP) is None
    assert fs.parse_marked("THOMSONLINT_SUPP {not json", fs.MARK_SUPP) is None


def test_parse_marked_reads_a_large_result_from_its_file(tmp_path):
    big = tmp_path / "s.json"
    big.write_text(json.dumps({"fusion_build": "x", "schematic": {}}), encoding="utf-8")
    msg = "THOMSONLINT_SUPP " + json.dumps({"file": str(big), "bytes": 99})
    assert fs.parse_marked(msg, fs.MARK_SUPP)["fusion_build"] == "x"


class ScriptBridge:
    def __init__(self, result=None, exc=None):
        self.result, self.exc, self.scripts = result, exc, []

    def execute_script(self, src):
        self.scripts.append(src)
        if self.exc:
            raise self.exc
        return self.result


def test_run_script_never_raises():
    latched = {"success": False,
               "error": "Cannot perform 'script' while a command dialog is open"}
    out = fs.run_script(ScriptBridge(latched), "x", fs.MARK_SUPP)
    assert out["available"] is False and "command dialog" in out["reason"]
    out = fs.run_script(ScriptBridge(exc=fb.BridgeError("timed out")), "x", fs.MARK_SUPP)
    assert out == {"available": False, "reason": "timed out"}
    out = fs.run_script(ScriptBridge({"success": True, "message": ""}), "x", fs.MARK_SUPP)
    assert out["available"] is False            # stdout lost: not "no data"
    ok = {"success": True, "message": "THOMSONLINT_SUPP " + json.dumps({"a": 1})}
    assert fs.run_script(ScriptBridge(ok), "x", fs.MARK_SUPP) == {"a": 1, "available": True}


def test_schematic_supplement_adds_pin_map_and_unconnected_pins():
    doc = fx.apply_schematic_supplement(sch_doc(), make_supplement(), SCH_FILE)
    comp = {c["ref"]: c for c in doc["components"]}
    # one pin wired to several pads; pads are strings, as on the board export
    assert comp["Q1"]["pin_map"] == {"D": ["5", "6", "7"]}
    # the same pin name in two gates: merged, and kept apart per gate
    assert comp["U1"]["pin_map"]["OUT"] == ["1", "7"]
    assert comp["U1"]["pin_map_by_gate"]["B"] == {"OUT": ["7"]}
    assert "pin_map_by_gate" not in comp["Q1"]
    assert comp["R2"]["variants"][0] == {"variant": "LITE", "populate": False,
                                         "value": "", "technology": ""}
    un = {(u["part"], u["pin"]): u for u in doc["analysis"]["unconnected_pins"]}
    assert set(un) == {("U1", "IN+"), ("U1", "NC"), ("U1", "OUT"), ("R2", "1")}
    assert un[("U1", "IN+")] == {"part": "U1", "pin": "IN+", "pads": ["3"], "direction": "IN",
                                 "marked_intentional": False, "sheet": 1}
    assert un[("U1", "NC")]["marked_intentional"] is True
    assert un[("R2", "1")]["part_populated"] is False
    # supply symbols (no pads) are never "unconnected"
    assert not any(u["part"] == "GND1" for u in doc["analysis"]["unconnected_pins"])
    assert doc["nets"][0]["class"]["clearance_mm"] == 0.2
    assert doc["supplement"] == {
        "available": True, "source": "fusion_scripts.SUPPLEMENT_SCRIPT",
        "fusion_build": "2707.1.23", "missing": [], "errors": [],
        "erc_checked": False, "erc_error_count": 0,
        "pins": 7, "unconnected_pins": 4, "unconnect_marks": 1}


def test_row_clearance_is_not_overwritten_by_the_supplement():
    doc = sch_doc()
    doc["nets"][0]["class"]["clearance_mm"] = 0.15
    fx.apply_schematic_supplement(doc, make_supplement(), SCH_FILE)
    assert doc["nets"][0]["class"]["clearance_mm"] == 0.15


def test_unavailable_supplement_keeps_the_export_and_says_why():
    doc = fx.apply_schematic_supplement(
        sch_doc(), {"available": False, "reason": "latched"}, SCH_FILE)
    assert doc["supplement"] == {"available": False, "reason": "latched",
                                 "source": "fusion_scripts.SUPPLEMENT_SCRIPT"}
    assert "unconnected_pins" not in doc["analysis"]     # unknown, not "none"
    assert "pin_map" not in doc["components"][0]
    assert doc["nets"][0]["class"]["clearance_mm"] is None


def test_supplement_from_another_design_is_discarded():
    # The wrong-design trap: rows from one design, script from another.
    doc = fx.apply_schematic_supplement(
        sch_doc(), make_supplement(), "C:/Temp/sch-9/other sch.sch")
    assert doc["supplement"]["available"] is False
    assert "'demo sch'" in doc["supplement"]["reason"]
    assert "pin_map" not in doc["components"][0]


def test_closed_board_tab_is_reported_not_guessed():
    supp = make_supplement(linked_board_error="InternalValidationError : boardDoc")
    del supp["board"]
    doc = fx.apply_board_supplement({"components": [], "signals": [], "analysis": {}},
                                    supp, BRD_FILE)
    assert doc["supplement"]["available"] is False
    assert "boardDoc" in doc["supplement"]["reason"]
    assert "airwires" not in doc["analysis"]


def test_board_supplement_names_both_ends_of_each_airwire():
    doc = {"components": [{"ref": "U1"}, {"ref": "R2", "populate": True}],
           "signals": [{"name": "SIG"}, {"name": "GND", "airwire_count": 5}],
           "analysis": {}}
    fx.apply_board_supplement(doc, make_supplement(), BRD_FILE)
    a, b = doc["analysis"]["airwires"]
    assert a == {"signal": "SIG", "from": {"ref": "U1", "pad": "1"},
                 "to": {"ref": "Q1", "pad": "5"}, "length_mm": 3.1235,
                 "x1_mm": 0.0, "y1_mm": 0.0, "x2_mm": 3.0, "y2_mm": 0.87}
    assert b["to"] is None                       # ends on a via, trace or pour
    assert doc["signals"][0]["airwire_count"] == 1
    assert doc["signals"][1]["airwire_count"] == 5          # row value wins
    assert doc["components"][0]["populate"] is True and doc["components"][0]["locked"] is False
    assert doc["components"][1]["populate"] is True          # row value wins
    assert doc["supplement"]["drc_checked"] is True and doc["supplement"]["airwires"] == 2


class TableBridge:
    """Rows per entity plus a canned supplement; refuses unknown entities."""

    def __init__(self, tables, supplement=None, unit="mm"):
        self.tables, self.supp, self.unit, self.scripts = tables, supplement, unit, []

    def read(self, entity, obj=None):
        if entity not in self.tables:
            raise fb.BridgeError(f"read of {entity} refused")
        obj = obj or {}
        if obj.get("pagination", {}).get("offset"):
            return {"items": [], "coordinate_unit": self.unit}
        rows = [dict(r) for r in self.tables[entity]]
        for f in obj.get("filters", []):
            rows = [r for r in rows if r.get(f["property"]) == f["value"]]
        return {"items": rows, "coordinate_unit": self.unit}

    def execute_script(self, src):
        self.scripts.append(src)
        if self.supp is None:
            return {"success": False, "error": "Cannot perform 'script' while a "
                                               "command dialog is open"}
        return {"success": True, "message": fs.MARK_SUPP + json.dumps(self.supp)}

    def call_tool(self, name, args):
        return {"results": []}


def sch_tables(with_1_23=True):
    t = {
        "electronics.Schematic": [{"objectId": 1, "name": SCH_FILE}],
        "electronics.Sheet": [{"object_id": 2, "number": 1, "module_object_id": 0},
                              {"object_id": 3, "number": 2, "module_object_id": 0}],
        "electronics.Part": [
            {"object_id": 10, "name": "U1", "value": "OPA", "device_object_id": 20,
             "deviceset_object_id": 30},
            {"object_id": 11, "name": "Q1", "value": "FET", "device_object_id": 20,
             "deviceset_object_id": 30},
            {"object_id": 12, "name": "R2", "value": "10k", "device_object_id": 20,
             "deviceset_object_id": 30},
            {"object_id": 13, "name": "GND1", "value": "GND", "device_object_id": 21,
             "deviceset_object_id": 30}],
        "electronics.Device": [{"object_id": 20, "name": "", "package_object_id": 40,
                                "headline": "thing"},
                               {"object_id": 21, "name": "", "package_object_id": 0}],
        "electronics.DeviceSet": [{"object_id": 30, "name": "DS"}],
        "electronics.Package": [{"object_id": 40, "name": "PKG"}],
        "electronics.Net": [{"object_id": 50, "name": "SIG", "net_class_number": 0}],
        "electronics.NetClass": [{"object_id": 0, "name": "default", "number": 0,
                                  "width": 0.25, "drill": 0.4}],
        "electronics.PinRef": [{"part_object_id": 10, "pin_object_id": 60,
                                "net_object_id": 50}],
        "electronics.Pin": [{"object_id": 60, "name": "OUT", "direction": 2}],
        "electronics.VariantDef": [],
        "electronics.Attribute": [],
    }
    if with_1_23:
        del t["electronics.Attribute"]
        t["electronics.PartAttribute"] = [
            {"object_id": -5, "part_object_id": 11, "name": "LCSC", "value": "C1"}]
        t["electronics.NetClass"][0]["clearance"] = 0.2
        t["electronics.VariantDef"] = [{"object_id": 70, "name": "LITE", "active": True},
                                       {"object_id": 71, "name": "FULL", "active": False}]
        t["electronics.Variant"] = [
            {"object_id": 80, "part_object_id": 12, "populate": False,
             "variant_def_object_id": 70},
            {"object_id": 81, "part_object_id": 11, "populate": False,
             "variant_def_object_id": 71}]
    return t


def test_schematic_export_on_1_23_closes_the_gaps():
    exp = fx.Exporter(TableBridge(sch_tables(), make_supplement()))
    doc = exp.gather_schematic()
    assert doc["thomsonlint_version"] == "1.1"
    assert doc["project"]["variant"] == "LITE"
    assert doc["project"]["variants"] == [{"name": "LITE", "active": True},
                                          {"name": "FULL", "active": False}]
    comp = {c["ref"]: c for c in doc["components"]}
    assert comp["R2"]["populate"] is False                 # out of the ACTIVE variant
    assert comp["R2"]["not_populated_because"] == ["variant LITE"]
    assert comp["Q1"]["populate"] is True                  # only out of FULL
    assert comp["Q1"]["attributes"] == {"LCSC": "C1"}
    assert doc["nets"][0]["class"]["clearance_mm"] == 0.2  # from the row
    assert comp["Q1"]["pin_map"] == {"D": ["5", "6", "7"]}
    assert len(doc["analysis"]["unconnected_pins"]) == 4
    assert doc["supplement"]["available"] is True
    assert len(exp.bridge.scripts) == 1


def test_schematic_export_when_the_script_channel_is_latched():
    exp = fx.Exporter(TableBridge(sch_tables(), supplement=None))
    doc = exp.gather_schematic()
    # rows still give variant, populate and clearance; the rest is absent
    assert doc["project"]["variant"] == "LITE"
    assert doc["nets"][0]["class"]["clearance_mm"] == 0.2
    assert doc["supplement"]["available"] is False
    assert "command dialog" in doc["supplement"]["reason"]
    assert "unconnected_pins" not in doc["analysis"]
    assert doc["analysis"]["floating_inputs"] == []


def test_schematic_export_on_an_older_build_is_unchanged():
    exp = fx.Exporter(TableBridge(sch_tables(with_1_23=False), supplement=None),
                      use_supplement=False)
    doc = exp.gather_schematic()
    assert doc["project"]["variant"] == "''"               # ULP parity value
    assert doc["project"]["variants"] == []
    assert doc["nets"][0]["class"]["clearance_mm"] is None
    assert all("not_populated_because" not in c for c in doc["components"])
    assert doc["supplement"]["reason"] == "disabled (--no-supplement)"
    assert exp.bridge.scripts == []


def test_variants_without_an_active_flag_stay_unknown():
    t = sch_tables()
    for v in t["electronics.VariantDef"]:
        del v["active"]                                    # pre-1.23 row shape
    doc = fx.Exporter(TableBridge(t), use_supplement=False).gather_schematic()
    assert doc["project"]["variant"] is None
    assert {c["ref"]: c["populate"] for c in doc["components"]}["R2"] is True


def brd_tables():
    return {
        "electronics.Board": [{"object_id": 1, "name": BRD_FILE, "checked": False}],
        "electronics.Element": [
            {"object_id": 10, "name": "U1", "value": "OPA", "x": 5.0, "y": 5.0, "angle": 0,
             "mirror": False, "package_object_id": 40, "populate": True, "locked": False},
            {"object_id": 11, "name": "R2", "value": "10k", "x": 8.0, "y": 5.0, "angle": 90,
             "mirror": False, "package_object_id": 40, "populate": False, "locked": True}],
        "electronics.Package": [{"object_id": 40, "name": "PKG"}],
        "electronics.Contact": [{"object_id": 41, "package_object_id": 40, "name": "1",
                                 "x": 1.0, "y": 0.0}],
        "electronics.ContactRef": [], "electronics.Smd": [], "electronics.Pad": [],
        "electronics.Signal": [{"object_id": 50, "name": "SIG", "total_length": 9.749,
                                "air_wire_count": 1}],
        "electronics.Wire": [
            {"layer": 20, "board_object_id": 1, "x1": 0, "y1": 0, "x2": 20, "y2": 0},
            {"layer": 20, "board_object_id": 1, "x1": 20, "y1": 0, "x2": 20, "y2": 10},
            {"layer": 20, "board_object_id": 1, "x1": 20, "y1": 10, "x2": 0, "y2": 10},
            {"layer": 20, "board_object_id": 1, "x1": 0, "y1": 10, "x2": 0, "y2": 0},
            # a 180-degree arc: chord 2.0 mm, true length pi
            {"layer": 1, "signal_object_id": 50, "x1": 4, "y1": 4, "x2": 6, "y2": 4,
             "width": 0.25, "curve": 180, "length": 3.14159},
            {"layer": 304, "signal_object_id": 50, "x1": 6, "y1": 4, "x2": 9, "y2": 8,
             "width": 0.25, "curve": 0, "length": 5.0}],
        "electronics.Via": [{"object_id": 60, "signal_object_id": 50, "x": 6, "y": 4,
                             "drill": 0.35, "diameter": 0, "start_layer": 1,
                             "end_layer": 304}],
        "electronics.PolyPour": [],
        "electronics.Layer": [{"number": 1, "name": "Top", "used": True, "visible": True},
                              {"number": 304, "name": "Bottom", "used": True, "visible": True},
                              {"number": 16, "name": "Route16", "used": False, "visible": False},
                              {"number": 20, "name": "BoardOutline", "used": True,
                               "visible": True}],
        "electronics.Hole": [], "electronics.Circle": [],
        "electronics.Error": [
            {"description": "Air Wire", "type": 4, "state": 0, "layer": 19, "code": 21,
             "x": 1, "y": 1, "signature": "a"},
            {"description": "Clearance", "type": 2, "state": 2, "layer": 1, "code": 2,
             "x": 2, "y": 2, "signature": "b"}],
    }


def test_board_export_on_1_23():
    exp = fx.Exporter(TableBridge(brd_tables(), make_supplement()))
    brd, stack = exp.gather_board()
    comp = {c["ref"]: c for c in brd["components"]}
    assert comp["R2"]["populate"] is False and comp["R2"]["locked"] is True
    sig = brd["signals"][0]
    assert sig["trace_length_mm"] == 8.1416       # Wire.length follows the arc (#36)
    assert "routed_length_mm" not in sig           # would duplicate trace_length_mm
    assert sig["fusion_total_length_mm"] == 9.749  # + board thickness per via
    assert sig["airwire_count"] == 1
    assert "vias" not in sig                       # vias live in board.vias[] (#37)
    assert brd["board"]["vias"] == [{"signal": "SIG", "x_mm": 6.0, "y_mm": 4.0,
                                     "drill_mm": 0.35, "diameter_mm": None,
                                     "start_layer": 1, "end_layer": 304}]
    assert len(brd["analysis"]["airwires"]) == 2
    # bottom copper is 304 on boards made by this build; 16 is not copper here
    assert [l["layer_number"] for l in stack["copper_stack"]] == [1, 304]


def test_drc_export_says_whether_results_are_current():
    exp = fx.Exporter(TableBridge(brd_tables()), use_supplement=False)
    drc = exp.gather_drc()
    assert drc["results_current"] is False and drc["ran_at_capture"] is False
    assert drc["airwire_count"] == 1 and drc["error_count"] == 2
    assert [e["type"] for e in drc["errors"]] == ["airwire", "failure"]
    assert drc["errors"][1]["state"] == "approved"


def test_drc_currency_unknown_on_a_build_without_the_field():
    t = brd_tables()
    del t["electronics.Board"][0]["checked"]
    drc = fx.Exporter(TableBridge(t), use_supplement=False).gather_drc()
    assert drc["results_current"] is None


def test_no_drc_file_on_a_build_without_the_entity():
    t = brd_tables()
    del t["electronics.Error"]
    assert fx.Exporter(TableBridge(t), use_supplement=False).gather_drc() is None


def test_new_length_fields_are_converted_from_the_grid_unit():
    rows = fx.rows_to_mm([{"clearance": 8, "total_length": 1000, "start_point_x": 100,
                           "end_point_y": 50, "thermal_width": 10, "angle": 90}], "mil")
    r = rows[0]
    assert r["clearance"] == pytest.approx(0.2032)
    assert r["total_length"] == pytest.approx(25.4)
    assert r["start_point_x"] == pytest.approx(2.54)
    assert r["end_point_y"] == pytest.approx(1.27)
    assert r["thermal_width"] == pytest.approx(0.254)
    assert r["angle"] == 90


# ---------------------------------------------------------------------------
# Phase 3: fresh DRC (opt-in), ERC export
# ---------------------------------------------------------------------------

class MarkBridge(TableBridge):
    """TableBridge whose scripts answer by the marker they would print."""

    def __init__(self, tables, answers):
        super().__init__(tables, supplement=None)
        self.answers = answers          # {marker: payload dict | None (= refused)}

    def execute_script(self, src):
        self.scripts.append(src)
        if "THOMSONLINT_DOC" in src:
            return {"success": True, "message": 'THOMSONLINT_DOC {"name": "demo", '
                                                '"unsaved_changes": false}'}
        for mark, payload in self.answers.items():
            if mark.strip() in src and "_tl_emit(\"" + mark in src:
                if payload is None:
                    break
                return {"success": True, "message": mark + json.dumps(payload)}
        return {"success": False, "error": "Cannot perform 'script' while a "
                                           "command dialog is open"}


ERC_ROWS = [{"code": 104, "description": "POWER pin U2 VCC connected to 3V3", "type": 1,
             "state": 0, "layer": 0, "sheet": 1, "x_mm": 165.1, "y_mm": 96.52,
             "signature": "s", "module": "", "s": ["U2", "VCC", "3V3", "", "", ""]}]


def test_erc_export_reads_existing_results_without_running_anything(monkeypatch):
    bridge = MarkBridge(sch_tables(), {fs.MARK_ERC: {
        "ran": False, "checked_before": False, "checked_after": False, "errors": ERC_ROWS}})
    erc = fx.Exporter(bridge).gather_erc()
    assert erc["ran_at_capture"] is False and erc["results_current"] is False
    assert erc["errors"] == [{
        "code": 104, "description": "POWER pin U2 VCC connected to 3V3",
        "type": "warning", "state": "active", "sheet": 1, "x_mm": 165.1, "y_mm": 96.52,
        "details": ["U2", "VCC", "3V3"], "signature": "s"}]
    assert "erc_run" not in erc
    fusion = FakeFusion()           # the script that was sent runs nothing
    fusion.install(monkeypatch)
    assert fusion.run(bridge.scripts[-1], fs.MARK_ERC)["ran"] is False and fusion.calls == []


def test_run_erc_is_opt_in_and_recorded(monkeypatch):
    bridge = MarkBridge(sch_tables(), {fs.MARK_ERC: {
        "ran": True, "checked_before": False, "checked_after": True, "seconds": 0.08,
        "modified_by_erc": [], "command_status": [[0, []]], "errors": ERC_ROWS}})
    erc = fx.Exporter(bridge).gather_erc(run=True)
    fusion = FakeFusion()
    fusion.install(monkeypatch)
    assert fusion.run(bridge.scripts[-1], fs.MARK_ERC)["ran"] is True
    assert fusion.calls == [("executeCommands", ["ERC;"])]
    assert erc["ran_at_capture"] is True and erc["results_current"] is True
    assert erc["erc_run"]["seconds"] == 0.08
    assert "ERC run by this capture" in erc["source"]


def test_no_erc_file_when_the_script_channel_is_latched(capsys):
    exp = fx.Exporter(MarkBridge(sch_tables(), {fs.MARK_ERC: None}))
    assert exp.gather_erc() is None
    assert capsys.readouterr().err == ""
    assert exp.gather_erc(run=True) is None
    assert "--run-erc did not run" in capsys.readouterr().err
    # The script answered, but the ERC; command was refused.
    exp = fx.Exporter(MarkBridge(sch_tables(), {fs.MARK_ERC: {
        "ran": False, "reason": "dialog open", "checked_after": False, "errors": []}}))
    assert exp.gather_erc(run=True)["ran_at_capture"] is False
    assert "--run-erc did not run (dialog open)" in capsys.readouterr().err


def test_run_drc_exports_fresh_results():
    t = brd_tables()
    t["electronics.Board"][0]["checked"] = True          # what runDrc leaves
    bridge = MarkBridge(t, {fs.MARK_DRC: {
        "ran": True, "seconds": 0.036, "checked_before": False, "checked_after": True,
        "error_count_before": 2, "modified_by_drc": [], "pours": 5, "pours_unfilled": 5,
        "errors": []}})
    drc = fx.Exporter(bridge, use_supplement=False).gather_drc_fresh()
    src = bridge.scripts[-1]
    assert "brd.runDrc()" in src and "runDrc(" not in src.replace("brd.runDrc()", "")
    assert drc["ran_at_capture"] is True and drc["results_current"] is True
    assert "DRC run by this capture" in drc["source"]
    assert drc["drc_run"] == {"ran": True, "seconds": 0.036, "checked_before": False,
                              "checked_after": True, "error_count_before": 2,
                              "modified_by_drc": [], "pours": 5, "pours_unfilled": 5}
    assert drc["error_count"] == 2                        # rows, mm-normalised


def test_run_drc_refused_falls_back_and_says_so(capsys):
    bridge = MarkBridge(brd_tables(), {fs.MARK_DRC: None})
    drc = fx.Exporter(bridge, use_supplement=False).gather_drc_fresh()
    assert drc["ran_at_capture"] is False and drc["results_current"] is False
    assert drc["drc_run"]["ran"] is False
    assert "command dialog" in drc["drc_run"]["reason"]
    assert "existing DRC results" in capsys.readouterr().err
    # A build whose DRC results can't be read either still says so.
    exp = fx.Exporter(MarkBridge(brd_tables(), {fs.MARK_DRC: None}), use_supplement=False)
    read = exp._read

    def refuse_errors(entity, *a, **k):
        if entity == "electronics.Error":
            raise fx.BridgeError("refused")
        return read(entity, *a, **k)
    exp._read = refuse_errors
    assert exp.gather_drc_fresh() is None
    assert "--run-drc did not run" in capsys.readouterr().err


def test_run_drc_reports_a_build_that_marks_the_board_modified(capsys):
    bridge = MarkBridge(brd_tables(), {fs.MARK_DRC: {
        "ran": True, "modified_by_drc": ["demo brd"], "errors": []}})
    fx.Exporter(bridge, use_supplement=False).gather_drc_fresh()
    assert "marked these documents modified: demo brd" in capsys.readouterr().err


def _args(tmp_path, **over):
    from types import SimpleNamespace
    base = dict(out=str(tmp_path / "out"), design=None, exports_root=str(tmp_path),
                archive_kinds=("sch", "brd", "review"), share=str(tmp_path / "share"),
                run_drc=False, run_erc=False, no_supplement=False, _resolved_out=None)
    base.update(over)
    return SimpleNamespace(**base)


def test_sch_and_brd_verbs_write_the_new_files(tmp_path):
    tables = dict(sch_tables(), **brd_tables())
    tables["electronics.Package"] = [{"object_id": 40, "name": "PKG"}]
    bridge = MarkBridge(tables, {
        fs.MARK_SUPP: make_supplement(),
        fs.MARK_ERC: {"ran": False, "checked_after": True, "errors": []},
        fs.MARK_DRC: {"ran": True, "modified_by_drc": [], "errors": []}})
    exp = fx.Exporter(bridge, share=str(tmp_path / "share"))
    args = _args(tmp_path, run_drc=True)
    fx.cmd_sch(exp, args)
    fx.cmd_brd(exp, args)
    out = tmp_path / "out"
    names = sorted(p.name for p in out.iterdir())
    assert names == ["demo_brd-thomson-export-brd.json", "demo_brd-thomson-export-drc.json",
                     "demo_brd-thomson-export-stack.json", "demo_sch-thomson-export-erc.json",
                     "demo_sch-thomson-export-sch.json"]
    sch = json.loads((out / "demo_sch-thomson-export-sch.json").read_text(encoding="utf-8"))
    assert sch["project"]["document"]["fusion_build"] == "2707.1.23"
    assert sch["supplement"]["available"] is True
    brd = json.loads((out / "demo_brd-thomson-export-brd.json").read_text(encoding="utf-8"))
    assert brd["document"]["fusion_build"] == "2707.1.23"
    assert len(brd["analysis"]["airwires"]) == 2
    drc = json.loads((out / "demo_brd-thomson-export-drc.json").read_text(encoding="utf-8"))
    assert drc["ran_at_capture"] is True
    # one supplement script for both verbs
    assert sum("THOMSONLINT_SUPP" in s for s in bridge.scripts) == 1


def test_erc_file_is_archived_and_counts_as_a_design_input(tmp_path):
    import validate_findings as vf
    d = tmp_path / "d"
    d.mkdir()
    for n in ("d_sch-thomson-export-sch.json", "d_sch-thomson-export-erc.json"):
        (d / n).write_text("{}", encoding="utf-8")
    assert [p.name for p in vf.list_design_inputs(d)] == [
        "d_sch-thomson-export-erc.json", "d_sch-thomson-export-sch.json"]
    # A schematic capture's history copy and clean-up include the ERC file.
    import run_history as rh
    assert sorted(p.name for p in rh.generated_files(d, "d", fx.ARCHIVE_KINDS["sch"])) == [
        "d_sch-thomson-export-erc.json", "d_sch-thomson-export-sch.json"]
    # It is schematic-only: a board-only review need not cite it (#30).
    assert vf.out_of_scope(d / "d_sch-thomson-export-erc.json", "board")
    assert not vf.out_of_scope(d / "d_sch-thomson-export-erc.json", "schematic")


def test_board_pads_carry_their_schematic_pin_names():
    # TODO 7.3 acceptance: "is C5 within X mm of U1's VCAP pad" from the
    # board export alone.
    doc = {"components": [{"ref": "U1", "pads": [{"name": "1"}, {"name": "3"}, {"name": "9"}]},
                          {"ref": "Q1", "pads": [{"name": "5"}, {"name": "6"}]}],
           "signals": [],
           "analysis": {"decoupling_proximity": [
               {"ic_ref": "U1", "ic_pin": "3", "cap_ref": "C1", "cap_pin": "1"},
               {"ic_ref": "U9", "ic_pin": "1", "cap_ref": "C2", "cap_pin": "1"}]}}
    fx.apply_board_supplement(doc, make_supplement(), BRD_FILE)
    u1, q1 = doc["components"]
    assert [p.get("pin") for p in u1["pads"]] == ["OUT", "IN+", None]   # pad 9: no pin
    assert [p["pin"] for p in q1["pads"]] == ["D", "D"]
    near = doc["analysis"]["decoupling_proximity"]
    assert near[0]["ic_pin_name"] == "IN+" and "ic_pin_name" not in near[1]
    assert doc["supplement"]["pads_with_pin_names"] == 4


@pytest.mark.parametrize("name", ["C:/T/sch-1/my.design sch.sch", "my.design sch",
                                  r"C:\T\sch-1\my.design sch.sch", " my.design sch "])
def test_design_names_with_dots_still_match(name):
    assert fx._file_stem(name) == "my.design sch"
    supp = make_supplement()
    supp["schematic"]["name"] = "my.design sch"
    doc = fx.apply_schematic_supplement(sch_doc(), supp, name)
    assert doc["supplement"]["available"] is True


def test_commands_script_is_valid_and_keeps_quotes_and_backslashes(monkeypatch):
    # Unused by the capture so far (the image chain still goes through
    # Electron.run); kept compiling so the replacement is ready.
    cmds = ["DISPLAY NONE 20 21;", r"EXPORT IMAGE 'C:\Users\x\a b.png' 300;"]
    fusion = FakeFusion()
    fusion.install(monkeypatch)
    out = fusion.run(fs.commands_script(cmds, target="schematic"), fs.MARK_CMD)
    assert out["ran"] is True and fusion.calls == [("executeCommands", cmds)]
    assert [x["command"] for x in out["results"]] == cmds
    # The fake's board has no executeCommands: said, not raised.
    assert "executeCommands" in fusion.run(fs.commands_script(cmds, target="board"),
                                           fs.MARK_CMD)["reason"]
    with pytest.raises(ValueError):
        fs.commands_script(cmds, target="design")


# ---------------------------------------------------------------------------
# The scripts themselves, executed against a fake adsk object model. This is
# not Fusion: it checks the script's own logic (unit conversion, None
# handling, what it calls) for cases the live designs did not have.
# ---------------------------------------------------------------------------

import contextlib  # noqa: E402
import io  # noqa: E402
import types  # noqa: E402


class Coll:
    def __init__(self, xs=()):
        self.xs = list(xs)

    @property
    def count(self):
        return len(self.xs)

    def item(self, i):
        return self.xs[i]


class Obj:
    """Records every attempt to set an attribute, as a write to the design."""
    writes = []

    def __init__(self, **k):
        self.__dict__.update(k)

    def __setattr__(self, name, value):
        Obj.writes.append((self.__dict__.get("name"), name, value))
        self.__dict__[name] = value


class FakeFusion:
    """A linked schematic + board with a variant, a mark and an airwire."""

    def __init__(self, active="Schematic"):
        self.calls = []
        vd = Obj(name="LITE", active=True)
        net = Obj(name="SIG")
        cls = Obj(number=0, name="default", width=80000, drill=128000, clearance=64000)
        pins = Coll([
            Obj(name="OUT", padNumbers=["1"], net=net, isUnconnectMarked=False,
                pin=Obj(direction=2)),
            Obj(name="NC", padNumbers=["8"], net=None, isUnconnectMarked=True,
                pin=Obj(direction=0))])
        part = Obj(name="U1", variants=Coll([Obj(variantDef=vd, populate=False,
                                                 value="", technology="")]))
        inst = Obj(name="U1", part=part, gate=Obj(name="G$1"), pins=pins)
        sheet = Obj(number=1, instances=Coll([inst]), unconnectMarks=Coll([Obj()]))
        erc = Obj(code=104, description="POWER pin", errorType=1, state=0, layer=0, sheet=1,
                  x=320000, y=640000, signature="s", moduleName="", s1="U2", s2="VCC",
                  s3="3V3", s4="", s5="", s6="")
        self.sch = Obj(name="demo sch", checked=False, errors=Coll([erc]),
                       classes=Coll([cls]), variantDefs=Coll([vd]), parts=Coll([part]),
                       sheets=Coll([sheet]), modules=Coll(), nets=Coll([net]))
        el = Obj(name="U1", populate=False, locked=True)
        sig = Obj(name="SIG", totalLength=3200000, netClass=cls,
                  polyPours=Coll([Obj(layer=304, fillVisible=False)]))
        aw = Obj(signal=sig, startContact=Obj(element=el, contact=Obj(name="1"), name="U1.1"),
                 endContact=None, startPoint=Obj(x=0, y=0), endPoint=Obj(x=320000, y=640000),
                 length=715542)
        sig.airWires = Coll([aw])
        drc = Obj(code=21, description="Air Wire", errorType=4, state=0, layer=19, sheet=0,
                  x=0, y=0, signature="a", moduleName="", s1="", s2="", s3="", s4="",
                  s5="", s6="")
        self.brd = Obj(name="demo brd", checked=False, errors=Coll([drc]), airWires=Coll([aw]),
                       elements=Coll([el]), signals=Coll([sig]), classes=Coll([cls]),
                       variantDefs=Coll([vd]))
        self.sch.linkedBoard, self.brd.linkedSchematic = self.brd, self.sch

        def run_drc(*args):
            self.calls.append(("runDrc", args))
            self.brd.checked = True
        self.brd.runDrc = run_drc

        cmds = []

        def execute(ci):
            self.calls.append(("executeCommands", list(cmds)))
            self.sch.checked = True
            return Obj(success=True, startedCommandCount=len(cmds),
                       commandResults=[Obj(command=c, status=0, messages=[]) for c in cmds])
        self.sch.createCommandInput = lambda: Obj(add=cmds.append)
        self.sch.executeCommands = execute

        doc = Obj(name="demo " + ("sch" if active == "Schematic" else "brd"),
                  objectType=f"adsk::electron::{active}Document", isModified=False)
        self.app = Obj(version="2707.1.23", activeDocument=doc, documents=Coll([doc]),
                       executeTextCommand=lambda c: self.calls.append(("text", c)))
        # What would change or save a design, wherever it is called.
        for obj in (doc, self.sch, self.brd, part, inst, el, sig):
            for name in ("save", "saveAs", "deleteMe", "activate", "close"):
                obj.__dict__[name] = lambda *a, n=name: self.calls.append((n, a))

    def install(self, monkeypatch):
        adsk = types.ModuleType("adsk")
        core, electron = types.ModuleType("adsk.core"), types.ModuleType("adsk.electron")
        core.Application = Obj(get=lambda: self.app)
        electron.Units = Obj(u2mm=lambda v: v / 320000.0)
        electron.SchematicDocument = Obj(cast=lambda d: Obj(schematic=self.sch))
        electron.BoardDocument = Obj(cast=lambda d: Obj(board=self.brd))
        adsk.core, adsk.electron = core, electron
        for name, mod in (("adsk", adsk), ("adsk.core", core), ("adsk.electron", electron)):
            monkeypatch.setitem(sys.modules, name, mod)

    def run(self, source, mark):
        Obj.writes.clear()          # what the fake's own setup set
        ns: dict = {}
        exec(compile(source, "<script>", "exec"), ns)
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            ns["run"](None)
        return fs.parse_marked(buf.getvalue(), mark)


@pytest.mark.parametrize("active", ["Schematic", "Board"])
def test_supplement_script_logic(monkeypatch, active):
    fusion = FakeFusion(active)
    fusion.install(monkeypatch)
    out = fusion.run(fs.supplement_script(None), fs.MARK_SUPP)
    assert out["missing"] == [] and out["errors"] == []
    sch, brd = out["schematic"], out["board"]          # both, from either tab
    assert sch["classes"][0] == {"number": 0, "name": "default", "width_mm": 0.25,
                                 "drill_mm": 0.4, "clearance_mm": 0.2}   # 320,000 / mm
    assert sch["active_variant"] == "LITE"
    assert sch["part_variants"]["U1"][0]["populate"] is False
    assert sch["pins"] == [["U1", "U1", "G$1", "OUT", ["1"], "SIG", False, 2, 1, ""],
                           ["U1", "U1", "G$1", "NC", ["8"], None, True, 0, 1, ""]]
    assert sch["unconnect_mark_count"] == 1
    air = brd["airwires"][0]
    assert air["from"] == {"ref": "U1", "pad": "1", "name": "U1.1"} and air["to"] is None
    assert air["length_mm"] == pytest.approx(2.236069) and air["y2_mm"] == 2.0
    assert brd["elements"] == {"U1": [False, True]}
    assert brd["signals"]["SIG"]["total_length_mm"] == 10.0
    assert fusion.calls == [] and Obj.writes == []      # read-only: nothing invoked or set
    # and the exporter accepts exactly this output
    doc = fx.apply_schematic_supplement(
        {"components": [{"ref": "U1", "populate": False}], "nets": [], "analysis": {}},
        dict(out, available=True), "C:/T/demo sch.sch")
    assert doc["analysis"]["unconnected_pins"][0]["marked_intentional"] is True


def test_supplement_script_reports_a_closed_board_tab(monkeypatch):
    fusion = FakeFusion("Schematic")
    fusion.install(monkeypatch)

    class NoBoard(Obj):
        @property
        def linkedBoard(self):
            raise RuntimeError("InternalValidationError : boardDoc")
    fusion.sch = NoBoard(**{k: v for k, v in fusion.sch.__dict__.items()
                            if k != "linkedBoard"})
    out = fusion.run(fs.supplement_script(None), fs.MARK_SUPP)
    assert "board" not in out and "boardDoc" in out["linked_board_error"]
    assert out["schematic"]["counts"]["parts"] == 1


def test_supplement_script_lists_members_an_older_build_lacks(monkeypatch):
    fusion = FakeFusion("Schematic")
    fusion.install(monkeypatch)
    for pin in fusion.sch.sheets.item(0).instances.item(0).pins.xs:
        del pin.padNumbers, pin.isUnconnectMarked
    del fusion.brd.airWires
    out = fusion.run(fs.supplement_script(None), fs.MARK_SUPP)
    assert {"Obj.padNumbers", "Obj.isUnconnectMarked", "Obj.airWires"} <= set(out["missing"])
    assert out["schematic"]["pins"][0][4] == [] and out["board"]["airwires"] == []


def test_run_drc_script_never_passes_a_rules_file(monkeypatch):
    fusion = FakeFusion("Board")
    fusion.install(monkeypatch)
    out = fusion.run(fs.run_drc_script(), fs.MARK_DRC)
    assert fusion.calls == [("runDrc", ())]
    assert out["ran"] is True and out["checked_before"] is False and out["checked_after"] is True
    assert out["modified_by_drc"] == [] and out["pours"] == 1 and out["pours_unfilled"] == 1
    assert out["errors"][0]["type"] == 4 and out["errors"][0]["description"] == "Air Wire"


def test_erc_script_reads_only_unless_asked_to_run(monkeypatch):
    fusion = FakeFusion("Board")                        # from the board tab
    fusion.install(monkeypatch)
    out = fusion.run(fs.erc_script(False), fs.MARK_ERC)
    assert fusion.calls == [] and out["ran"] is False and out["checked_after"] is False
    assert out["errors"][0]["s"] == ["U2", "VCC", "3V3", "", "", ""]
    assert out["errors"][0]["x_mm"] == 1.0 and out["errors"][0]["y_mm"] == 2.0
    out = fusion.run(fs.erc_script(True), fs.MARK_ERC)
    assert fusion.calls == [("executeCommands", ["ERC;"])]
    assert out["ran"] is True and out["checked_after"] is True
    assert out["command_status"] == [[0, []]]


def test_a_slash_in_the_design_name_is_not_another_design(capsys):
    """a design named "Widget (Rev/2)": Fusion's file name has "_"."""
    doc, row = "Widget (Rev/2)", "/var/T/x/Widget (Rev_2).sch"
    assert fx._file_stem(doc) == fx._file_stem(row) == "Widget (Rev_2)"
    info = {"available": True, "name": doc}
    fx.check_read_source(info, row)
    assert info["read_source_matches"] is True and not capsys.readouterr().err
    supp = make_supplement()
    supp["schematic"]["name"] = doc
    assert fx.apply_schematic_supplement(sch_doc(), supp, row)["supplement"]["available"] is True
    fx.check_read_source(info, "/var/T/x/Power.sch")
    assert info["read_source_matches"] is False


def test_sizeable_script_results_go_through_a_file(tmp_path, capsys):
    """Fusion dropped 10,000 characters of stdout on a large design."""
    space = {}
    src = fs.supplement_script("x")
    body = src[src.index("def _tl_emit("):src.index("def _tl_msgs(")]
    exec("import json\n" + body, space)
    path = (tmp_path / "r.json").as_posix()
    big = {"pins": ["p" * 50] * 100}
    space["_tl_emit"](fs.MARK_SUPP, big, path)
    printed = capsys.readouterr().out
    assert len(printed) < 2000 and fs.parse_marked(printed, fs.MARK_SUPP) == big
    space["_tl_emit"](fs.MARK_SUPP, {"a": 1}, path)
    assert capsys.readouterr().out == fs.MARK_SUPP + '{"a": 1}\n'


def test_every_result_script_gets_a_file_to_write_to(tmp_path):
    bridge = MarkBridge(dict(sch_tables(), **brd_tables()), {
        fs.MARK_SUPP: make_supplement(), fs.MARK_ERC: {"ran": True, "errors": []},
        fs.MARK_DRC: {"ran": True, "errors": []}})
    exp = fx.Exporter(bridge, share=str(tmp_path))
    exp.supplement(), exp.run_drc(), exp.gather_erc(run=True)
    sent = "\n".join(bridge.scripts)
    for name in ("supplement", "drc", "erc"):
        assert f"thomsonlint-{name}.json" in sent


def test_script_result_path_under_wsl(monkeypatch):
    monkeypatch.setattr(fs.os, "name", "posix")
    assert fs._local_path("C:/Users/Public/x.json") == "/mnt/c/Users/Public/x.json"
    assert fs._local_path("/Users/me/.thomsonlint/x.json") == "/Users/me/.thomsonlint/x.json"
    monkeypatch.setattr(fs.os, "name", "nt")
    assert fs._local_path("C:/Users/x.json") == "C:/Users/x.json"


def test_a_slash_in_a_bare_name_is_not_a_folder():
    assert fx.extract_base_name("Widget (Rev/2)") == "Widget_(Rev_2)"
    assert fx.extract_base_name("C:/T/my.design sch.sch") == "my.design_sch"
    assert fx.extract_base_name("C:/T/comet sch v12.sch") == "comet_sch"
