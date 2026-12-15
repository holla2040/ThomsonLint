"""Offline replay of Fusion electronics reads, including complete export assembly."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import fusion_export as fx
import gen_report
import run_review

DATA = Path(__file__).parent / "fixtures" / "fusion"


def load(name):
    return json.loads((DATA / name).read_bytes())


def saved(kind):
    return load(next(DATA.glob(f"temp_*-export-{kind}.json")).name)


class Replay:
    def __init__(self, side="schematic"):
        self.side = side
        self.pages = {s: load(s + "-pages.json") for s in ("schematic", "board")}
        self.commands = []
        self.has_board = True
        self.refused = set()

    def set_rows(self, key, rows):
        pages = {"0": {"items": rows, "coordinate_unit": "mm"}}
        if rows:
            pages[str(len(rows))] = {"items": []}
        self.pages[self.side][key] = pages

    def read(self, entity, obj):
        key = entity.removeprefix("electronics.")
        if key in self.refused:
            raise fx.BridgeError("refused " + entity)
        if key == "Board" and self.side != "board":
            return {"items": []}
        page = obj["pagination"]
        assert page["limit"] == 1000
        return self.pages[self.side][key][str(page["offset"])]

    def execute_script(self, src):
        if src == fx.HAS_BOARD_SCRIPT:
            return {"message": "THOMSONLINT_BOARD " + ("yes" if self.has_board else "no")}
        if src == fx.DOC_INFO_SCRIPT:
            name = "temp sch" if self.side == "schematic" else "temp brd"
            return {"message": "THOMSONLINT_DOC " + json.dumps({"name": name, "unsaved_changes": False})}
        return {"success": True}

    def call_tool(self, name, args):
        assert name == "fusion_mcp_read" and args["operation"] == "open"
        return {"results": [{"name": n, "isModified": False} for n in ("temp sch", "temp brd")]}

    def run_eagle(self, command):
        self.commands.append(command)
        assert command in ("EDIT .brd;", "EDIT .S1;")
        self.side = "board" if command == "EDIT .brd;" else "schematic"
        return {"success": True}


def test_gather_schematic_from_fusion():
    doc = fx.Exporter(Replay()).gather_schematic()
    expected = saved("sch")
    for field in ("components", "nets", "analysis", "notes"):
        assert doc[field] == expected[field]
    assert doc["project"] == {"name": "temp sch.sch", "sheets": 2, "variant": "''", "variants": []}
    parts = {p["ref"]: p for p in doc["components"]}
    assert len(parts) == 33 and parts["U1"]["attributes"]["LCSC"] == "C52717"
    gnd = next(n for n in doc["nets"] if n["name"] == "GND")
    assert {"part": "U1", "pin": "VSS", "direction": "PWR"} in gnd["pins"]
    assert all(pin["part"] in parts for net in doc["nets"] for pin in net["pins"])
    assert doc["analysis"]["floating_inputs"] == [{"part": "U2", "pin": "FB"}]


def test_gather_board_stack_and_waivers_from_fusion(tmp_path):
    exp = fx.Exporter(Replay("board"))
    doc, stack = exp.gather_board()
    expected = saved("brd")
    for field in ("components", "board", "signals", "analysis"):
        assert doc[field] == expected[field]
    fx.apply_copper_weights(stack, tmp_path)
    for field in ("copper_stack", "all_layers", "copper_layer_count"):
        assert stack[field] == saved("stack")[field]
    assert [c["layer_number"] for c in stack["copper_stack"]] == [1, 2, 303, 304]
    assert doc["board"]["area"]["width_mm"] == 29.6
    via = doc["board"]["vias"][0]
    assert (via["signal"], via["start_layer"], via["end_layer"]) == ("GND", 1, 304)
    assert doc["board"]["polygons"][0]["outline_mm"][0] == [-14.605, 1.27]
    cap = doc["analysis"]["decoupling_proximity"][0]
    assert (cap["ic_ref"], cap["ic_pin"], cap["cap_ref"], cap["distance_mm"]) == ("U1", "9", "C3", 2.27)
    drc = exp.gather_drc()
    assert drc["errors"] == saved("drc")["errors"]
    assert (drc["error_count"], drc["active_count"]) == (2, 0)


def test_legacy_export_parity():
    legacy = load("legacy-fields.json")
    sch = fx.Exporter(Replay()).gather_schematic()
    brd, _ = fx.Exporter(Replay("board")).gather_board()
    for doc, field, packages in [(sch, "nets", "sch_packages"), (brd, "signals", "brd_packages")]:
        assert {row["name"]: {k: row[k] for k in ("is_ground", "is_power", "is_clock")}
                for row in doc[field]} == legacy[field]
        assert {part["ref"]: part["package"] for part in doc["components"]} == legacy[packages]


def test_extra_schematic_cases():
    bridge = Replay()
    pages = bridge.pages["schematic"]
    pages["PartAttribute"]["0"]["items"].append({"part_object_id": 2653, "name": "DNP", "value": "1"})
    pages["Net"]["0"]["items"].extend([
        {"object_id": -1, "name": "USB_P", "net_class_number": 7},
        {"object_id": -2, "name": "USB_N"}])
    pages["NetClass"]["0"]["items"].append({"number": 7, "name": "fast", "width": 0.2})
    pages["Pin"]["0"]["items"].append({"object_id": -3, "name": "TX", "direction": 2})
    pages["PinRef"]["0"]["items"].append({"part_object_id": 2653, "net_object_id": -1, "pin_object_id": -3})
    # Edited batches have new terminal offsets.
    for key in ("Net", "NetClass", "Pin", "PinRef", "PartAttribute"):
        bridge.set_rows(key, pages[key]["0"]["items"])
    doc = fx.Exporter(bridge).gather_schematic()
    assert not next(p for p in doc["components"] if p["ref"] == "U1")["populate"]
    pos, neg = doc["nets"][-2:]
    assert pos["class"]["width_mm"] == 0.2 and pos["class"]["name"] == "fast"
    assert (pos["diff_pair_partner"], neg["diff_pair_partner"]) == ("USB_N", "USB_P")
    assert doc["analysis"]["single_pin_nets"] == ["USB_P"]
    assert doc["analysis"]["differential_pairs"][0]["positive"] == "USB_P"


def test_only_later_part_has_dnp():
    bridge = Replay()
    read = bridge.read

    def filtered(entity, obj):
        if entity != "electronics.PartAttribute":
            return read(entity, obj)
        target = [{"property": "part_object_id", "op": "eq", "value": 2653}]
        if obj.get("filters") == target and not obj["pagination"]["offset"]:
            return {"items": [{"part_object_id": 2653, "name": "DNP", "value": "1"}]}
        return {"items": []}

    bridge.read = filtered
    bridge.pages["schematic"]["Part"]["0"]["items"].reverse()
    doc = fx.Exporter(bridge).gather_schematic()
    assert not next(p for p in doc["components"] if p["ref"] == "U1")["populate"]


@pytest.mark.parametrize("side, key, field", [("board", "Error", "errors"), ("schematic", "Text", "notes")])
def test_unavailable_is_distinct_from_empty(side, key, field):
    bridge = Replay(side)
    bridge.pages[side][key]["0"]["items"] = []
    exp = fx.Exporter(bridge)
    gather = exp.gather_drc if side == "board" else exp.gather_schematic
    assert gather()[field] == []
    bridge.refused.add(key)
    result = gather()
    assert (result if side == "board" else result[field]) is None


def test_bottom_pad_and_signal_isolation():
    bridge = Replay("board")
    # Asymmetric package, one connected pad, one unconnected. Only one mm
    # of the bottom segment lies on its own pad. Top and other-net pads overlap.
    data = {
        "Element": [dict(object_id=1, name="U1", package_object_id=2, x=10, y=20, angle=90, mirror=True)],
        "Package": [dict(object_id=2, name="P")],
        "Contact": [dict(name="1", package_object_id=2, x=-1, y=0.5),
                    dict(name="2", package_object_id=2, x=0, y=-2)],
        "ContactRef": [dict(element_object_id=1, contact_object_id=3, signal_object_id=4)],
        "Smd": [dict(object_id=3, name="1", x=10.5, y=19, layer=16, signal="VCC", dx=2, dy=1),
                dict(object_id=5, x=8.5, y=19, layer=1, signal="VCC", dx=2, dy=1),
                dict(object_id=6, x=8.5, y=19, layer=16, signal="OTHER", dx=2, dy=1)],
        "Signal": [dict(object_id=4, name="VCC")],
        "Wire": [dict(signal_object_id=4, layer=304, x1=7.5, y1=19, x2=10.5, y2=19, width=0.2)],
        "Pad": [], "Via": [], "PolyPour": [],
    }
    for key, items in data.items():
        bridge.set_rows(key, items)
    board, _ = fx.Exporter(bridge).gather_board()
    part, = board["components"]
    assert part["side"] == "bottom"
    assert part["pads"] == [{"name": "1", "x_mm": 10.5, "y_mm": 19},
                            {"name": "2", "x_mm": 8, "y_mm": 20}]
    signal, = board["signals"]
    assert (signal["trace_length_mm"], signal["on_pad_length_mm"]) == (2, 1)


@pytest.mark.parametrize("mode", ["full", "no-board", "absent", "interrupted"])
def test_capture_and_recovery(mode, tmp_path, monkeypatch):
    bridge = Replay()
    bridge.has_board = mode != "absent"
    if mode == "interrupted":
        bridge.refused.add("Wire")
    monkeypatch.setattr(fx, "FusionBridge", lambda host: bridge)
    out = tmp_path / "exports" / "temp"
    out.mkdir(parents=True)
    old = out / "temp_brd-thomson-export-brd.json"
    old.write_bytes(b'{"export_date":"1/1/2001 1:00 PM"}')
    args = fx.build_args(["all", "--out", str(out), "--skip-images"] +
                         (["--no-board"] if mode == "no-board" else []))
    assert fx.run(args) == (2 if mode == "interrupted" else 0)
    assert (out / "history" / "20010101-130000" / old.name).read_bytes() == b'{"export_date":"1/1/2001 1:00 PM"}'
    expected = {"temp_sch-thomson-export-sch.json"}
    if mode == "full":
        expected.update(p.name for p in DATA.glob("temp_brd-*.json"))
        assert bridge.commands == ["EDIT .brd;", "EDIT .S1;"]
    elif mode != "interrupted":
        assert not bridge.commands
    assert {p.name for p in out.glob("*.json")} == expected
    if mode != "interrupted":
        assert bridge.side == "schematic"
        _, sch, brd = run_review.detect_project(out.parent, "temp")
        assert (brd is not None) == (mode == "full")
        assert json.loads(sch.read_bytes())["project"]["document"]["unsaved_changes_at_end"] is False
        info = gen_report.collect_design_info(str(out / "temp-findings.json"), "temp")
        assert set(info["files"]) == expected


def test_no_board_capture_with_images(tmp_path, monkeypatch):
    bridge = Replay()

    def image(prefix, dpi):
        assert bridge.side == "schematic"
        path = Path(prefix + "-img-sch-p1.png")
        path.write_bytes(b"new")
        return [str(path)]

    exp = fx.Exporter(bridge)
    monkeypatch.setattr(exp, "images_schematic", image)
    monkeypatch.setattr(exp, "ensure_board", lambda: pytest.fail("board requested"))
    monkeypatch.setattr(exp, "images_board", lambda *a: pytest.fail("board images requested"))
    out = tmp_path / "exports/temp"
    out.mkdir(parents=True)
    stale = out / "temp_brd-img-silk-top.png"
    stale.write_bytes(b"stale")
    args = fx.build_args(["all", "--no-board", "--out", str(out), "--share", str(tmp_path / "share")])
    fx.cmd_all(exp, args)
    assert not stale.exists() and not bridge.commands
    assert (out / "temp_sch-img-sch-p1.png").read_bytes() == b"new"
    assert next((out / "history").glob("*/" + stale.name)).read_bytes() == b"stale"


def test_real_schematic_only_export(tmp_path):
    source = next(DATA.glob("*noboard*json"))
    path = tmp_path / source.name
    path.write_bytes(source.read_bytes())
    name, sch, brd = run_review.detect_project(tmp_path, None)
    assert sch == path and brd is None
    info = gen_report.collect_design_info(str(tmp_path / "findings.json"), name)
    assert [d["role"] for d in info["documents"] if d["role"] != "Design"] == ["Schematic"]


def test_every_net_exports_its_trace_segments():
    """Per-segment width and layer for every net, not only clock and
    high-speed ones: Codex's review had to read the motor rail's segment
    widths from Fusion because the export lacked them."""
    doc, _ = fx.Exporter(Replay("board")).gather_board()
    for s in doc["signals"]:
        segs = s["trace_segments"]
        assert len(segs) == s["segment_count"]
        assert all({"layer", "x1_mm", "y1_mm", "x2_mm", "y2_mm", "width_mm", "length_mm"} <= set(g) for g in segs)
        if segs:
            assert min(g["width_mm"] for g in segs) <= s["min_width_mm"] <= s["max_width_mm"]
            assert max(g["width_mm"] for g in segs) == s["max_width_mm"]
            # the on-pad share comes off the segment lengths to give the trace length
            assert sum(g["length_mm"] - g.get("on_pad_mm", 0) for g in segs) == pytest.approx(
                s["trace_length_mm"], abs=1e-3)
    nine = next(s for s in doc["signals"] if s["name"] == "9V0")
    widths = {g["width_mm"] for g in nine["trace_segments"]}
    assert {0.254, 1.651} <= widths          # a 1.651 mm rail with 0.254 mm necks


def test_decoupling_finds_ics_by_their_whole_prefix():
    """Parts named IC1... had no decoupling rows, and CN1 could pass for a capacitor."""
    replay = Replay("board")
    pages = replay.pages["board"]["Element"]
    for page in pages.values():
        for row in page["items"]:
            row["name"] = {"U1": "IC1", "C1": "CN1"}.get(row["name"], row["name"])
    doc, _ = fx.Exporter(replay).gather_board()
    rows = doc["analysis"]["decoupling_proximity"]
    before = saved("brd")["analysis"]["decoupling_proximity"]
    assert "IC1" in {r["ic_ref"] for r in rows}
    assert {r["ic_ref"] for r in rows} == {r["ic_ref"].replace("U1", "IC1") for r in before}
    assert "CN1" not in {r["cap_ref"] for r in rows}


def test_kicad_decoupling_goes_by_prefix_too():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "kx", Path(__file__).resolve().parents[1] / "tools" / "kicad-export.py")
    kx = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kx)
    parts = [{"ref": r, "pads": [{"name": "1", "net_name": "+5V", "x_mm": x, "y_mm": 0}]}
             for r, x in (("IC1", 0), ("CN1", 1), ("C1", 5))]
    rows = kx.compute_decoupling_proximity(parts)
    assert [(r["ic_ref"], r["cap_ref"], r["distance_mm"]) for r in rows] == [("IC1", "C1", 5.0)]
