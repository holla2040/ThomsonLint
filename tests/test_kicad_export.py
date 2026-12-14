#!/usr/bin/env python3
"""Regression tests for tools/kicad-export.py net resolution (KiCad 9 & 10).

Standalone, standard-library only -- run directly:

    python tests/test_kicad_export.py

Uses tiny inline synthetic .kicad_pcb fixtures so no real (proprietary)
project files need to live in the repo.  Guards the two net-reference
formats the exporter must handle:

  * KiCad 9  (.kicad_pcb version 20241229): a top-level net table declares
    (net <ordinal> "name"); pads carry (net <ordinal> "name") and
    tracks/vias/zones carry the ordinal alone as (net <ordinal>).

  * KiCad 10 (.kicad_pcb version 20260206): no net table, no ordinals --
    pads/tracks/vias/zones all carry the name inline as (net "name").

The KiCad 9 case is the one the initial KiCad 10 support (commit 0bc6aaf)
silently regressed: the integer ordinal in (net 2) was mis-read as a net
*name* "2", so every track/via resolved to net_id 0 and all per-net trace
statistics collapsed to zero.  These tests fail loudly if that returns.
"""

import importlib.util
import math
import json
import subprocess
from pathlib import Path
import os
import sys
import tempfile
from unittest.mock import patch

_HERE = os.path.dirname(os.path.abspath(__file__))
_EXPORT_PY = os.path.join(_HERE, os.pardir, "tools", "kicad-export.py")


def _load_module():
    spec = importlib.util.spec_from_file_location("kicad_export", _EXPORT_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


kx = _load_module()


# A resistor across VCC (net 2) and GND (net 1), one VCC track segment + via,
# and a GND zone -- enough to exercise pad / segment / via / zone net refs.
KICAD9_PCB = """\
(kicad_pcb
  (version 20241229) (generator "pcbnew") (generator_version "9.0")
  (net 0 "")
  (net 1 "GND")
  (net 2 "VCC")
  (footprint "R_0603"
    (layer "F.Cu") (at 10 10 0)
    (property "Reference" "R1") (property "Value" "10k")
    (pad "1" smd roundrect (at -0.8 0) (net 2 "VCC"))
    (pad "2" smd roundrect (at 0.8 0) (net 1 "GND"))
  )
  (segment (start 10 10) (end 20 10) (width 0.25) (layer "F.Cu") (net 2))
  (segment (start 20 10) (end 30 10) (width 0.25) (layer "F.Cu") (net 2))
  (via (at 20 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net 2))
  (zone (net 1) (net_name "GND") (layer "B.Cu"))
)
"""

# Same board saved by KiCad 10: no net table, ordinals gone, names inline.
KICAD10_PCB = """\
(kicad_pcb
  (version 20260206) (generator "pcbnew") (generator_version "10.0")
  (footprint "R_0603"
    (layer "F.Cu") (at 10 10 0)
    (property "Reference" "R1") (property "Value" "10k")
    (pad "1" smd roundrect (at -0.8 0) (net "VCC"))
    (pad "2" smd roundrect (at 0.8 0) (net "GND"))
  )
  (segment (start 10 10) (end 20 10) (width 0.25) (layer "F.Cu") (net "VCC"))
  (segment (start 20 10) (end 30 10) (width 0.25) (layer "F.Cu") (net "VCC"))
  (via (at 20 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "VCC"))
  (zone (net "GND") (net_name "GND") (layer "B.Cu"))
)
"""


def _parse(text):
    fd, path = tempfile.mkstemp(suffix=".kicad_pcb")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        return kx.parse_board(path)
    finally:
        os.remove(path)


_failures = []


def check(cond, msg):
    print(("  PASS: " if cond else "  FAIL: ") + msg)
    if not cond:
        _failures.append(msg)
        if "pytest" in sys.modules:   # make the failure visible to pytest
            raise AssertionError(msg)


def test_kicad9():
    print("KiCad 9 (top-level net table + integer ordinals):")
    bd = _parse(KICAD9_PCB)

    pad_nets = {p["name"]: (p["net_id"], p["net_name"])
                for f in bd["footprints"] for p in f["pads"]}
    check(pad_nets["1"] == (2, "VCC"), f"pad 1 -> VCC(2), got {pad_nets['1']}")
    check(pad_nets["2"] == (1, "GND"), f"pad 2 -> GND(1), got {pad_nets['2']}")

    seg_ids = [s["net_id"] for s in bd["segments"]]
    check(seg_ids == [2, 2], f"segment ordinals resolve to [2, 2], got {seg_ids}")

    via_ids = [v["net_id"] for v in bd["vias"]]
    check(via_ids == [2], f"via ordinal resolves to [2], got {via_ids}")
    via_names = [v["net_name"] for v in bd["vias"]]
    check(via_names == ["VCC"], f"via ordinal resolves to its net name, got {via_names}")

    # The regression guard: per-net trace stats must be non-zero for VCC.
    sig = {s["name"]: s for s in kx.compute_signal_stats(
        bd["segments"], bd["vias"], bd["nets"])}
    check(sig["VCC"]["trace_length_mm"] == 20.0,
          f"VCC trace length 20mm, got {sig['VCC']['trace_length_mm']}")
    check(sig["VCC"]["via_count"] == 1,
          f"VCC via_count 1, got {sig['VCC']['via_count']}")

    zone_nets = [(z["net_id"], z["net_name"]) for z in bd["zones"]]
    check(zone_nets == [(1, "GND")], f"zone -> GND(1), got {zone_nets}")


def test_kicad10():
    print("KiCad 10 (no net table, name-only inline refs):")
    bd = _parse(KICAD10_PCB)

    # Ordinals are synthesized in discovery order; 0 reserved for unconnected.
    check(bd["nets"].get(0) == "", "net_id 0 reserved for unconnected net")
    name_to_id = {v: k for k, v in bd["nets"].items()}
    check("VCC" in name_to_id and "GND" in name_to_id,
          f"VCC and GND present in synthesized net table, got {bd['nets']}")

    pad_nets = {p["name"]: p["net_name"]
                for f in bd["footprints"] for p in f["pads"]}
    check(pad_nets == {"1": "VCC", "2": "GND"},
          f"pads resolve to names, got {pad_nets}")

    for rows, expected in [
        (bd["footprints"][0]["pads"], ["VCC", "GND"]),
        (bd["segments"], ["VCC", "VCC"]), (bd["vias"], ["VCC"]), (bd["zones"], ["GND"]),
    ]:
        check([bd["nets"][r["net_id"]] for r in rows] == expected, f"net IDs resolve to {expected}")

    sig = {s["name"]: s for s in kx.compute_signal_stats(
        bd["segments"], bd["vias"], bd["nets"])}
    check(sig["VCC"]["trace_length_mm"] == 20.0,
          f"VCC trace length 20mm, got {sig['VCC']['trace_length_mm']}")
    check(sig["VCC"]["via_count"] == 1,
          f"VCC via_count 1, got {sig['VCC']['via_count']}")


# Pad transform: KiCad's Y axis points down and rotation is CCW on screen, so a
# pad at local (+1, 0) of a footprint rotated by 90 deg lands *above* the
# origin.  Back-side pads are stored already mirrored -- no second flip.
ROTATION_PCB = """\
(kicad_pcb
  (version 20260206) (generator "pcbnew") (generator_version "10.0")
  (footprint "R_0603" (layer "F.Cu") (at 10 10 90)
    (property "Reference" "R1")
    (pad "1" smd roundrect (at 1 0 90) (net "A")))
  (footprint "R_0603" (layer "F.Cu") (at 10 10 270)
    (property "Reference" "R2")
    (pad "1" smd roundrect (at 1 0 270) (net "A")))
  (footprint "R_0603" (layer "B.Cu") (at 10 10 0)
    (property "Reference" "R3")
    (pad "1" smd roundrect (at -1 0) (net "A")))
)
"""


def test_pad_transform():
    print("Pad transform (rotation sense, back side):")
    bd = _parse(ROTATION_PCB)
    pos = {f["ref"]: (f["pads"][0]["x_mm"], f["pads"][0]["y_mm"]) for f in bd["footprints"]}
    check(pos["R1"] == (10.0, 9.0), f"rot 90: pad (1,0) -> (10, 9), got {pos['R1']}")
    check(pos["R2"] == (10.0, 11.0), f"rot 270: pad (1,0) -> (10, 11), got {pos['R2']}")
    check(pos["R3"] == (9.0, 10.0), f"back side: stored (-1,0) -> (9, 10), got {pos['R3']}")


@patch.object(kx, "POWER_SYMBOL_NETS", set())
@patch.object(kx, "NET_CLASS_PATTERNS", [])
def test_classification_and_nets():
    print("Net and part classification:")
    check(kx.is_power_net("V3P3"), "V3P3 is a power net")
    check(kx.guess_voltage("V3P3") == "3.3V", f"V3P3 -> 3.3V, got {kx.guess_voltage('V3P3')}")
    check(not kx.is_power_net("VSENSE_A"), "VSENSE_A is not a power net")
    kx.POWER_SYMBOL_NETS.add("RAIL_A")
    check(kx.is_power_net("RAIL_A"), "net named by a power symbol is a power net")
    kx.POWER_SYMBOL_NETS.discard("RAIL_A")
    check(kx.classify_component("H3") == "mounting_hole", "H3 -> mounting_hole")
    check(kx.classify_component("ANT1") == "antenna", "ANT1 -> antenna")
    check(kx.classify_component("D1", "D: MCU WIO-E5-LE") == "IC", "D1 with MCU description -> IC")
    kx.NET_CLASS_PATTERNS[:] = [("*USART*1*", "DEBUG"), ("/BAT*", "BAT")]
    check(kx.net_class_for("USART1_TX", {}) == "DEBUG", "pattern *USART*1* -> DEBUG")
    check(kx.net_class_for("BAT_MEAS", {}) == "BAT", "pattern /BAT* matches local net")
    check(kx.net_class_for("USART1_TX", {"USART1_TX": "BUS"}) == "BUS", "explicit assignment wins")


# Geometry: a 20x10 board with a 2 mm notch in the top edge (x 8..12), a pad
# 0.5 mm below the notch floor, a via, a THT hole and a footprint keepout.
GEOMETRY_PCB = """\
(kicad_pcb
  (version 20260206) (generator "pcbnew") (generator_version "10.0")
  (gr_line (start 0 0) (end 8 0) (layer "Edge.Cuts"))
  (gr_line (start 8 0) (end 8 2) (layer "Edge.Cuts"))
  (gr_line (start 8 2) (end 12 2) (layer "Edge.Cuts"))
  (gr_line (start 12 2) (end 12 0) (layer "Edge.Cuts"))
  (gr_line (start 12 0) (end 20 0) (layer "Edge.Cuts"))
  (gr_line (start 20 0) (end 20 10) (layer "Edge.Cuts"))
  (gr_arc (start 20 10) (mid 19.4142 11.4142) (end 18 12) (layer "Edge.Cuts"))
  (gr_line (start 18 12) (end 0 12) (layer "Edge.Cuts"))
  (gr_line (start 0 12) (end 0 0) (layer "Edge.Cuts"))
  (footprint "R_0603" (layer "F.Cu") (at 10 5 0)
    (property "Reference" "R1")
    (pad "1" smd rect (at 0 -2 0) (size 1 1) (net "A"))
    (pad "2" thru_hole circle (at 0 3 0) (size 1.6 1.6) (drill 0.8) (net "B")))
  (footprint "ANT" (layer "F.Cu") (at 4 6 0)
    (property "Reference" "ANT1")
    (zone (layer "F.Cu") (keepout (tracks not_allowed) (copperpour not_allowed))
      (polygon (pts (xy 2 4) (xy 6 4) (xy 6 8) (xy 2 8)))))
  (via (at 15 5) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "A"))
)
"""


def test_geometry():
    print("Geometry (edge distance from pads, holes, keepouts):")
    bd = _parse(GEOMETRY_PCB)
    edges = {e["ref"]: e for e in kx.compute_edge_distances(bd["footprints"], bd["board_outline"])}
    d = edges.get("R1", {}).get("min_distance_mm")
    check(d == 0.5, f"pad edge 0.5 mm below the notch, got {d}")
    check(edges.get("R1", {}).get("nearest_pad") == "1", "nearest pad is R1.1")
    # A pad straddling a straight edge (card-edge finger, castellation) is 0 mm
    # from it, even though no pad corner or segment end touches the other.
    pad = {"name": "1", "x_mm": 10, "y_mm": 0, "corners": kx._pad_corners(10, 0, 2, 2, 0)}
    over = kx.compute_edge_distances([{"ref": "J1", "x_mm": 10, "y_mm": 0, "pads": [pad]}],
                                     {"x1": 0, "y1": 0, "x2": 50, "y2": 30,
                                      "segments": [((0, 0), (50, 0))]})
    check(over and over[0]["min_distance_mm"] == 0, f"pad overhanging the edge reports 0, got {over}")
    brd = kx.build_board_json(bd)
    holes = brd["board"]["holes"]
    check(sorted(h["kind"] for h in holes) == ["pth", "via"], f"one via and one PTH hole, got {holes}")
    pad = brd["components"][0]["pads"][0]
    check(pad["size_mm"] == [1.0, 1.0] and pad["shape"] == "rect", f"pad size and shape exported, got {pad}")
    ko = [p for p in brd["board"]["polygons"] if p.get("footprint") == "ANT1"]
    check(len(ko) == 1 and ko[0]["keepout"].get("tracks") == "not_allowed" and len(ko[0]["outline_mm"]) == 4,
          f"footprint keepout with outline and rules, got {ko}")
    arc = kx._arc_points((20, 10), (19.4142, 11.4142), (18, 12), steps=4)
    check(abs(arc[2][0] - 19.4142) < 1e-3 and abs(arc[2][1] - 11.4142) < 1e-3,
          f"arc polyline passes the mid point, got {arc[2]}")


# Arcs, pad layers and vias in pads on a 4-layer board.  CLK_OUT runs 2 mm
# straight, then a half circle of radius 2 (start 2,0 - mid 4,2 - end 6,0):
# 2 + 2*pi mm.  U1.1 is a 1x1 mm round-rect pad (corner radius 0.25) at 10,10.
# U2 is rotated 30 degrees: its 4 x 0.4 mm pad points up and to the right
# (counter-clockwise on screen, Y down), so its right end is at 41.73,9.0.
ARC_PCB = """\
(kicad_pcb
  (version 20260206) (generator "pcbnew") (generator_version "10.0")
  (layers (0 "F.Cu" signal) (4 "In1.Cu" power) (6 "In2.Cu" power) (2 "B.Cu" signal)
    (13 "F.Paste" user) (15 "B.Paste" user) (1 "F.Mask" user) (3 "B.Mask" user))
  (segment (start 0 0) (end 2 0) (width 0.2) (layer "F.Cu") (net "CLK_OUT"))
  (arc (start 2 0) (mid 4 2) (end 6 0) (width 0.2) (layer "F.Cu") (net "CLK_OUT"))
  (footprint "QFN" (layer "F.Cu") (at 10 10 0)
    (property "Reference" "U1")
    (pad "1" smd roundrect (at 0 0) (size 1 1) (layers "F.Cu" "F.Paste" "F.Mask")
      (roundrect_rratio 0.25) (net "GND")))
  (footprint "PinHeader" (layer "F.Cu") (at 20 10 0)
    (property "Reference" "J1")
    (pad "1" thru_hole circle (at 0 0) (size 1.7 1.7) (drill 1) (layers "*.Cu" "*.Mask") (net "GND"))
    (pad "" np_thru_hole circle (at 0 5) (size 2 2) (drill 2) (layers "*.Cu" "*.Mask")))
  (footprint "R_0603" (layer "B.Cu") (at 30 10 0)
    (property "Reference" "R2")
    (pad "1" smd rect (at 0 0) (size 1 1) (layers "B.Cu" "B.Paste" "B.Mask") (net "GND")))
  (footprint "Slot" (layer "F.Cu") (at 20 20 0)
    (property "Reference" "H1")
    (pad "" np_thru_hole oval (at 0 0) (size 1 3) (drill oval 1 3) (layers "*.Cu" "*.Mask")))
  (footprint "Shunt" (layer "F.Cu") (at 40 10 30)
    (property "Reference" "U2")
    (pad "1" smd rect (at 0 0 30) (size 4 0.4) (layers "F.Cu" "F.Paste" "F.Mask") (net "GND")))
  (via (at 10 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))
  (via (at 10.55 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))
  (via (at 10.75 10) (size 0.6) (drill 0.3) (layers "F.Cu" "B.Cu") (net "GND"))
  (via (at 10.48 10.48) (size 0.2) (drill 0.1) (layers "F.Cu" "B.Cu") (net "GND"))
  (via blind (at 30 10) (size 0.4) (drill 0.2) (layers "F.Cu" "In1.Cu") (net "GND"))
  (via (at 41.56 9.1) (size 0.3) (drill 0.1) (layers "F.Cu" "B.Cu") (net "GND"))
  (via (at 41.56 10.9) (size 0.3) (drill 0.1) (layers "F.Cu" "B.Cu") (net "GND"))
)
"""


def test_arcs_pad_layers_vias_in_pads():
    print("Arcs, pad layers, vias in pads:")
    bd = _parse(ARC_PCB)
    check(len(bd["segments"]) == 2, f"segment and arc both read, got {len(bd['segments'])}")
    check(abs(kx._arc_length((2, 0), (4, 2), (6, 0)) - 2 * math.pi) < 1e-9, "half circle r=2 is 2*pi long")
    check(abs(kx._arc_length((0, 0), (1, 0), (3, 0)) - 3) < 1e-9, "collinear arc counts as straight")
    brd = kx.build_board_json(bd)
    sig = {s["name"]: s for s in brd["signals"]}["CLK_OUT"]
    check(sig["trace_length_mm"] == round(2 + 2 * math.pi, 4),
          f"CLK_OUT length 2 + 2*pi mm, got {sig['trace_length_mm']}")
    arc = sig["trace_segments"][1]
    check(arc.get("mid_x_mm") == 4.0 and arc.get("mid_y_mm") == 2.0 and arc["length_mm"] == round(2 * math.pi, 4),
          f"arc in trace_segments with mid point and length, got {arc}")

    pads = {(c["ref"], p["name"]): p for c in brd["components"] for p in c["pads"]}
    check(pads[("U1", "1")]["layers"] == ["F.Cu", "F.Paste", "F.Mask"],
          f"top SMD pad layers, got {pads[('U1', '1')]['layers']}")
    check(pads[("J1", "1")]["layers"] == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu", "F.Mask", "B.Mask"],
          f"THT pad on every copper layer top to bottom, got {pads[('J1', '1')]['layers']}")
    check(pads[("J1", "")]["layers"] == ["F.Mask", "B.Mask"],
          f"bare NPTH hole has no copper, got {pads[('J1', '')]['layers']}")
    check(pads[("H1", "")]["layers"] == ["F.Mask", "B.Mask"],
          f"bare NPTH slot has no copper, got {pads[('H1', '')]['layers']}")
    check(pads[("R2", "1")]["layers"] == ["B.Cu", "B.Paste", "B.Mask"],
          f"back-side SMD pad layers, got {pads[('R2', '1')]['layers']}")

    # Centre and partly overlapping vias are in U1.1; the one 0.1 mm off the
    # edge and the one outside the rounded corner are not; the blind via
    # F.Cu-In1.Cu does not reach R2.1 on B.Cu.
    in_pad = pads[("U1", "1")].get("vias_in_pad", [])
    check([(v["x_mm"], v["y_mm"]) for v in in_pad] == [(10.0, 10.0), (10.55, 10.0)],
          f"U1.1 has the centre and the overlapping via, got {in_pad}")
    check("vias_in_pad" not in pads[("R2", "1")], "blind via on other layers is not in R2.1")
    # Rotated pad: the via near its raised right end is in the pad, the one
    # mirrored below the footprint origin is not.
    in_pad = pads[("U2", "1")].get("vias_in_pad", [])
    check([(v["x_mm"], v["y_mm"]) for v in in_pad] == [(41.56, 9.1)],
          f"U2.1 (rotated 30 degrees) has only the via at its right end, got {in_pad}")
    holes = [h for h in brd["board"]["holes"] if h["kind"] == "via"]
    want = [[{"ref": "U1", "pad": "1"}]] * 2 + [None] * 3 + [[{"ref": "U2", "pad": "1"}], None]
    check([h.get("in_pad") for h in holes] == want,
          f"via holes name their pad, got {[h.get('in_pad') for h in holes]}")


def test_schematic_and_board_cli():
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        pro = root / "tiny.kicad_pro"
        pro.write_text("{}")
        pro.with_suffix(".kicad_pcb").write_text(KICAD9_PCB)
        pro.with_suffix(".kicad_sch").write_text("""
(kicad_sch (uuid root) (sheet (uuid sub) (property "Sheetfile" "sub.kicad_sch")))""")
        (root / "sub.kicad_sch").write_text("""
(kicad_sch (uuid sub)
  (symbol (lib_id "Device:R") (dnp yes)
    (property "Value" "10k") (property "Footprint" "R:R_0603")
    (instances (project "tiny" (path "/root/sub" (reference "R1") (unit 1))))))""")
        subprocess.run([sys.executable, _EXPORT_PY, str(pro), "-o", folder], check=True)
        sch = json.loads((root / "tiny-thomson-export-sch.json").read_bytes())
        board = json.loads((root / "tiny-thomson-export-brd.json").read_bytes())
        check(sch["project"]["sheets_count"] == 2, "hierarchical sheets counted")
        part, = sch["components"]
        check((part["ref"], part["package"], part["populate"]) == ("R1", "R_0603", False),
              "schematic resolves reference, package and DNP")
        check({n["name"] for n in sch["nets"]} == {"GND", "VCC"}, "board nets reach schematic")
        vcc = next(s for s in board["signals"] if s["name"] == "VCC")
        check(vcc["trace_length_mm"] == 20 and vcc["via_count"] == 1, "CLI writes VCC routing")


def main():
    test_kicad9()
    test_kicad10()
    test_pad_transform()
    test_classification_and_nets()
    test_geometry()
    test_arcs_pad_layers_vias_in_pads()
    print()
    test_schematic_and_board_cli()
    if _failures:
        print(f"FAILED ({len(_failures)} check(s))")
        sys.exit(1)
    print("All checks passed.")


if __name__ == "__main__":
    main()


def test_every_net_has_trace_segments():
    print("Trace segments on every net (not only high-speed):")
    brd = kx.build_board_json(_parse(KICAD9_PCB))
    vcc = {s["name"]: s for s in brd["signals"]}["VCC"]
    check(len(vcc.get("trace_segments", [])) == 2,
          f"VCC (a plain power net) has both segments, got {vcc.get('trace_segments')}")
    check(all(g["width_mm"] == 0.25 and g["layer"] for g in vcc.get("trace_segments", [])),
          "each segment carries its width and layer")
