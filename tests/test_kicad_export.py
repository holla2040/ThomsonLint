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


def test_escaped_net_names_are_unescaped():
    """KiCad saves "/VPP/MCLR" as "/VPP{slash}MCLR" in the board file; the
    schematic netlist the capture uses, the ERC / DRC text and the project's
    net-class patterns have the plain name, so the board export does too."""
    print("Escaped net names ({slash}):")
    for kicad, text in ((9, KICAD9_PCB), (10, KICAD10_PCB)):
        bd = _parse(text.replace('"VCC"', '"/VPP{slash}MCLR"').replace('"GND"', '"A{colon}B{nope}"'))
        names = sorted(n for n in bd["nets"].values() if n)
        check(names == ["/VPP/MCLR", "A:B{nope}"], f"KiCad {kicad} net table, got {names}")
        pads = sorted(p["net_name"] for f in bd["footprints"] for p in f["pads"])
        check(pads == ["/VPP/MCLR", "A:B{nope}"], f"KiCad {kicad} pads, got {pads}")
        check([v["net_name"] for v in bd["vias"]] == ["/VPP/MCLR"], f"KiCad {kicad} via")
        check([z["net_name"] for z in bd["zones"]] == ["A:B{nope}"], f"KiCad {kicad} zone")
        check(all(s["net_id"] for s in bd["segments"]), f"KiCad {kicad} segments keep their net")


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
    pad = {"name": "1", "x_mm": 10, "y_mm": 0,
           "corners": [(9, -1), (11, -1), (11, 1), (9, 1)]}    # 2 x 2 mm, by hand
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


def _pins(sch):
    return {n["name"]: [(p["part"], p["pin"]) for p in n["pins"]] for n in sch["nets"]}


def _export(root, name):
    """Run the real CLI; returns {"sch": ..., "brd": ...} of what it wrote."""
    out = Path(root) / "out"
    subprocess.run([sys.executable, _EXPORT_PY, str(Path(root) / f"{name}.kicad_pro"),
                    "-o", str(out)], check=True)
    return {k: json.loads(f.read_text(encoding="utf-8")) for k in ("sch", "brd")
            if (f := out / f"{name}-thomson-export-{k}.json").is_file()}


# A hierarchical design whose nets each make one point. Pad numbers repeat
# across parts with different directions: U1.1 is an input, U2.1 an output,
# R*.1 passive, so a join by pad number alone gives wrong directions.
_LIB = {"L:BUF": {"1": "input", "2": "input", "3": "output", "4": "power_in",
                  "5": "power_in", "6": "input", "7": "passive"},
        "L:DRV": {"1": "output", "2": "bidirectional", "3": "bidirectional", "4": "input",
                  "5": "power_in", "6": "open_collector"},
        "Device:R": {"1": "passive", "2": "passive"}}
_PARTS = {"U1": ("L:BUF", {"1": "ALONE", "2": "DRIVEN", "3": "USB_DP", "4": "RAIL", "5": "GND",
                           "6": "unconnected-(U1-Pad6)", "7": "unconnected-(U1-Pad7)"}),
          "U2": ("L:DRV", {"1": "DRIVEN", "2": "USB_DN", "3": "SCK", "4": "PULLED", "5": "RAIL",
                           "6": "STUB"}),
          "U3": ("L:BUF", {"1": "TWO_INPUTS", "2": "TWO_INPUTS", "4": "RAIL", "5": "GND"}),
          "R1": ("Device:R", {"1": "PULLED", "2": "RAIL"}),
          "R2": ("Device:R", {"1": "SCK", "2": "GND"})}
_PATHS = {"U1": ["/root"], "U2": ["/root"], "U3": ["/root"]}

JOIN_PINS = {
    "ALONE": [("U1", "1", "IN")],
    "DRIVEN": [("U1", "2", "IN"), ("U2", "1", "OUT")],
    "GND": [("U1", "5", "PWR"), ("U3", "5", "PWR"), ("R2", "2", "PAS")],
    "PULLED": [("U2", "4", "IN"), ("R1", "1", "PAS")],
    "RAIL": [("U1", "4", "PWR"), ("U2", "5", "PWR"), ("U3", "4", "PWR"), ("R1", "2", "PAS")],
    "SCK": [("U2", "3", "IO"), ("R2", "1", "PAS")],
    "STUB": [("U2", "6", "OC")],
    "TWO_INPUTS": [("U3", "1", "IN"), ("U3", "2", "IN")],
    "USB_DN": [("U2", "2", "IO")],
    "USB_DP": [("U1", "3", "OUT")],
    "unconnected-(U1-Pad6)": [("U1", "6", "IN")],
    "unconnected-(U1-Pad7)": [("U1", "7", "PAS")],
}
JOIN_ANALYSIS = {
    # RAIL: only its power symbol says it is a supply.
    "power_nets": ["RAIL"],
    "ground_nets": ["GND"],
    "differential_pairs": [{"positive": "USB_DP", "negative": "USB_DN", "interface": "USB"}],
    "clock_nets": ["SCK"],
    # An input left open floats, also when KiCad calls the pad unconnected. One
    # with a driver or a pull does not.
    "floating_inputs": [{"part": "U1", "pin": "1"}, {"part": "U1", "pin": "6"},
                        {"part": "U3", "pin": "1"}, {"part": "U3", "pin": "2"}],
    "single_pin_nets": ["ALONE", "STUB", "USB_DN", "USB_DP"],
}
JOIN_CLASSES = {"USB_DP": "USB90", "USB_DN": "USB90", "SCK": "FAST", "RAIL": "POWER"}


def _join_project(root, kicad):
    nets = sorted({n for _, pads in _PARTS.values() for n in pads.values()})
    ref = (lambda n: f'(net {nets.index(n) + 1} "{n}")') if kicad == 9 else (
        lambda n: f'(net "{n}")')
    board = ['(kicad_pcb (version %d) (generator "pcbnew")' % (20241229 if kicad == 9 else 20260206)]
    if kicad == 9:
        board += ['(net 0 "")'] + [f'(net {i} "{n}")' for i, n in enumerate(nets, 1)]
    for i, (part, (_, pads)) in enumerate(_PARTS.items()):
        board.append(f'(footprint "F" (layer "F.Cu") (at {10 * i} 0 0) (property "Reference" "{part}")'
                     + "".join(f'(pad "{p}" smd rect (at {p} 0) (size 0.5 0.5) {ref(n)})'
                               for p, n in pads.items()) + ")")
    (root / "join.kicad_pcb").write_text("\n".join(board) + ")", encoding="utf-8")

    def symbol(lib, paths):
        rows = "".join(f'(path "{p}" (reference "{r}") (unit 1))' for p, r in paths)
        # Instances of another project sharing the sheet must not add parts.
        rows += ')(project "other" (path "/zzz" (reference "R99") (unit 1))'
        return (f'(symbol (lib_id "{lib}") (property "Value" "v") (property "Footprint" "X:F")'
                f'(instances (project "join" {rows})))')
    lib = "".join(f'(symbol "{name}" (symbol "{name.split(":")[1]}_1_1"' + "".join(
        f'(pin {kind} line (name "~") (number "{n}"))' for n, kind in pins.items()) + "))"
        for name, pins in _LIB.items())
    power = ('(symbol (lib_id "power:RAIL") (property "Value" "RAIL") (instances '
             '(project "join" (path "/root" (reference "#PWR01") (unit 1)))))')
    sheets = "".join(f'(sheet (uuid {u}) (property "Sheetname" "{u}") '
                     f'(property "Sheetfile" "pull.kicad_sch"))' for u in ("s1", "s2"))
    (root / "join.kicad_sch").write_text(
        f'(kicad_sch (uuid root) (lib_symbols {lib}) {power}'
        + "".join(symbol(_PARTS[r][0], [(p, r) for p in paths]) for r, paths in _PATHS.items())
        + sheets + ")", encoding="utf-8")
    # One sheet file used twice: one symbol, two parts.
    (root / "pull.kicad_sch").write_text(
        '(kicad_sch (uuid pull) ' + symbol("Device:R", [("/root/s1", "R1"), ("/root/s2", "R2")])
        + ")", encoding="utf-8")
    (root / "join.kicad_pro").write_text(json.dumps({"net_settings": {
        "classes": [{"name": "Default"}, {"name": "USB90"}, {"name": "FAST"}, {"name": "POWER"}],
        "netclass_assignments": {"RAIL": ["POWER"]},
        "netclass_patterns": [{"netclass": "USB90", "pattern": "USB_D*"},
                              {"netclass": "FAST", "pattern": "/SCK"},
                              {"netclass": "FAST", "pattern": "RAIL"}]}}), encoding="utf-8")


def _check_join(kicad):
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        _join_project(root, kicad)
        made = _export(root, "join")
        sch = made["sch"]
        check(sorted(c["ref"] for c in sch["components"]) == ["R1", "R2", "U1", "U2", "U3"],
              "a sheet used twice gives both its parts, and no other project's")
        check(sch["project"]["sheets_count"] == 3, "root plus the sheet used twice")
        nets = {n["name"]: n for n in sch["nets"]}
        got = {k: [(p["part"], p["pin"], p["direction"]) for p in n["pins"]] for k, n in nets.items()}
        for name in sorted(set(JOIN_PINS) | set(got)):
            check(got.get(name) == JOIN_PINS.get(name),
                  f"KiCad {kicad} {name}: {JOIN_PINS.get(name)}, got {got.get(name)}")
        # KiCad 10 numbers nets by first use, so only the content is compared.
        analysis = {k: sorted(v, key=str) for k, v in sch["analysis"].items()}
        for key, want in JOIN_ANALYSIS.items():
            check(analysis[key] == sorted(want, key=str),
                  f"KiCad {kicad} {key}: {want}, got {analysis[key]}")
        check({k: n["class"] for k, n in nets.items()} == {
            k: JOIN_CLASSES.get(k, "Default") for k in JOIN_PINS},
            f"net classes from the project file, got { {k: n['class'] for k, n in nets.items()} }")
        check((nets["USB_DP"]["diff_pair_partner"], nets["USB_DN"]["diff_pair_partner"],
               nets["SCK"]["diff_pair_partner"]) == ("USB_DN", "USB_DP", None), "pair partners")


def test_pins_join_the_board_kicad9():
    _check_join(9)


def test_pins_join_the_board_kicad10():
    _check_join(10)


def test_schematic_only_and_board_only_cli():
    for missing, kind in ((".kicad_pcb", "sch"), (".kicad_sch", "brd")):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            _join_project(root, 10)
            (root / f"join{missing}").unlink()
            made = _export(root, "join")
            check(list(made) == [kind], f"without {missing} only the {kind} export, got {list(made)}")
            if kind == "sch":
                # No board, no netlist: none invented.
                check(len(made[kind]["components"]) == 5 and made[kind]["nets"] == [],
                      "parts without nets")
                # ... and said so, so "no nets" isn't read as a fact (#53).
                check(made[kind]["nets_source"].startswith("none"),
                      f"nets_source says none, got {made[kind]['nets_source']}")
            else:
                check({c["ref"] for c in made[kind]["components"]} == set(_PARTS),
                      "every footprint on the board")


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
        check(_pins(sch) == {"GND": [("R1", "2")], "VCC": [("R1", "1")]},
              f"each net names its pins, got {_pins(sch)}")
        check(sch["nets_source"] == "board file", "on its own, the nets come from the board")
        vcc = next(s for s in board["signals"] if s["name"] == "VCC")
        check(vcc["trace_length_mm"] == 20 and vcc["via_count"] == 1, "CLI writes VCC routing")


def test_every_net_has_trace_segments():
    print("Trace segments on every net (not only high-speed):")
    # A second routed net with its own width, layer and geometry.
    brd = kx.build_board_json(_parse(KICAD9_PCB.replace(
        '  (via ', '  (segment (start 1 2) (end 4 6) (width 0.4) (layer "B.Cu") (net 1))\n  (via ')))
    gnd, = {s["name"]: s for s in brd["signals"]}["GND"]["trace_segments"]
    check((gnd["x1_mm"], gnd["y1_mm"], gnd["x2_mm"], gnd["y2_mm"]) == (1, 2, 4, 6)
          and (gnd["width_mm"], gnd["layer"], gnd["length_mm"]) == (0.4, "B.Cu", 5),
          f"GND has its own segment, got {gnd}")
    vcc = {s["name"]: s for s in brd["signals"]}["VCC"]
    check(len(vcc.get("trace_segments", [])) == 2,
          f"VCC (a plain power net) has both segments, got {vcc.get('trace_segments')}")
    check(all(g["width_mm"] == 0.25 and g["layer"] for g in vcc.get("trace_segments", [])),
          "each segment carries its width and layer")


def main():
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
    print()
    if _failures:
        print(f"FAILED ({len(_failures)} check(s))")
        sys.exit(1)
    print("All checks passed.")


if __name__ == "__main__":
    main()
