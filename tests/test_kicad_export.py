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
import os
import sys
import tempfile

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

    # Every pad/segment/via ordinal must be a real (non-zero) synthesized id.
    all_ids = ([p["net_id"] for f in bd["footprints"] for p in f["pads"]]
               + [s["net_id"] for s in bd["segments"]]
               + [v["net_id"] for v in bd["vias"]])
    check(all(i != 0 for i in all_ids),
          f"no name-only ref collapses to net_id 0, got {all_ids}")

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
    check(kx.net_class_for("GND", {"GND": "GND"}) == "GND", "explicit assignment wins")
    kx.NET_CLASS_PATTERNS.clear()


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


def main():
    test_kicad9()
    test_kicad10()
    test_pad_transform()
    test_classification_and_nets()
    test_geometry()
    print()
    if _failures:
        print(f"FAILED ({len(_failures)} check(s))")
        sys.exit(1)
    print("All checks passed.")


if __name__ == "__main__":
    main()
