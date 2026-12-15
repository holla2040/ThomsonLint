#!/usr/bin/env python3
"""ThomsonLint direct capture — ULP-free export from a live Fusion session.

Replaces the three JSON export ULPs and the images ULP with direct
``fusion_mcp_electronics_read`` queries plus dispatched EAGLE commands
(``EDIT`` / ``RATSNEST`` / ``DISPLAY`` / ``WINDOW FIT`` / ``EXPORT IMAGE``),
per ``docs/Direct_Read_Feasibility.md``. Emits the exact
``-thomson-export-{sch,brd,stack}.json`` contracts the ULPs write, so nothing
downstream changes. None of the dispatched commands contain ``RUN``, so the
post-``RUN`` dialog latch never arms: the whole capture is zero-Escape.

Verbs (run with the wanted editor's design open; the tool switches tabs):

    python tools/fusion_export.py sch      # -sch.json (+ -erc.json)
    python tools/fusion_export.py brd      # -brd.json + -stack.json (+ -drc.json)
    python tools/fusion_export.py images   # schematic + board PNG passes
    python tools/fusion_export.py all      # everything

Known, deliberate differences from the ULP output (each favors this path;
see the feasibility doc):

- ``board.area`` is the **board outline** bbox (layer-20 wires), not EAGLE's
  drawing extent (``B.area`` includes silk/docu overhang). Edge distances
  are measured against the outline, which is what the rule actually means.
- Copper-layer detection uses the stackup ULP's wider test (1-16, 257-304,
  63/64, name fallback) everywhere, so Fusion inner layers like 303 "POWER"
  are counted and their pours exported (the board ULP missed them).
- ``nets[].class.clearance_mm`` is the net class's own clearance on Fusion
  2707.1.23+ and ``null`` before (the row had no clearance; gap 1).
- ``project.variant`` is ``"''"`` (what Fusion's ``variant()`` returns) when
  no variant is active, the active variant's name on 2707.1.23+, and ``null``
  on older builds whose design defines variants (gap 5).

New in this path (no ULP equivalent):

- ``brd`` also writes ``-thomson-export-drc.json`` — Fusion's own DRC results
  from ``electronics.Error`` (Fusion Insider 2707.0.73+, preview API), with
  ``results_current`` saying whether a full DRC ran since the last edit
  (2707.1.23+). On builds without the entity it is skipped.
- Fusion 2707.1.23 fields (export version 1.1, all additive): pin maps,
  unconnected pins, the active variant, airwires with their end pads, via
  spans, arc-true trace lengths. Row fields where they exist; the rest from
  the read-only supplement script in ``fusion_scripts.py``. Each export's
  ``supplement`` block says what was available.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fusion_bridge import (DEFAULT_SHARE, MAX_PAGES, BridgeError, FusionBridge,
                           to_fusion_path, truncated_read)
from run_history import (_repo_rel, clear_generated, keep_unclear, lookalikes, now_export_date,
                         snapshot_run)
from run_history import safe_name as sanitize
import fusion_scripts
from shared_files import PLACEHOLDERS, SHARED, shared_dir

# 1.1: Fusion 2707.1.23 additions (all additive): net-class clearance, the
# active variant, pin maps, unconnected pins, airwires with their end pads,
# via spans, element populate/locked, DRC currency. See README "Export fields".
VERSION = "1.1"

# ---------------------------------------------------------------------------
# Classification helpers — faithful ports of the ULP logic (bug-compatible
# where the ULP has quirks, e.g. "15V0-SERIES" guessing "5V"). Parity with
# the committed exports matters more than fixing heuristics here. Exception:
# component types go by the whole reference prefix, here and in the ULP. By
# first letter, TP refs were transformers, FB fuses and IC refs "other", and a
# review blamed the designer's library for it (issue #46).
# ---------------------------------------------------------------------------

_POWER_TOKENS = (
    "VCC", "VDD", "VBUS", "VIN", "VOUT", "VBAT", "VSYS",
    "+3V", "+5V", "+12V", "+24V", "3V3", "5V0", "1V8", "1V2", "2V5", "PWR",
)
_CLOCK_TOKENS = ("CLK", "XTAL", "SCK", "SCLK", "MCLK", "BCLK", "LRCK", "OSC")

PIN_DIRECTION = {0: "NC", 1: "IN", 2: "OUT", 3: "IO", 4: "OC",
                 5: "PWR", 6: "PAS", 7: "HIZ", 8: "SUP"}

# adsk.electron.ErrorTypes / ErrorStates (preview API). The ErrorTypes enum
# says Warning 0, Failure 1, Consistency 2, Airwire 3, but both
# ``Error.errorType`` and the row field ``type`` are one higher: measured on
# 2707.1.23, warnings ("Wire Stub", ERC warnings) read 1, errors ("Overlap",
# "Clearance", "Board Outline Clearance") read 2 and airwires read 4
# (api-probe-2707.1.23 section 4.4). 3 = consistency is inferred, not seen.
DRC_TYPE = {1: "warning", 2: "failure", 3: "consistency", 4: "airwire"}
DRC_STATE = {0: "active", 1: "processed", 2: "approved"}


def drc_type_name(row: dict):
    """Name an ``electronics.Error`` row's type.

    Live values are the documented enum plus one (see ``DRC_TYPE``). An
    airwire is also recognised by its description, so it is named correctly
    even if the number moves again. An unknown number is passed through
    unchanged.
    """
    if str(row.get("description", "")).strip().lower() == "air wire":
        return "airwire"
    return DRC_TYPE.get(row.get("type"), row.get("type"))


def is_power_net(name: str) -> bool:
    upper = name.upper()
    return any(t in upper for t in _POWER_TOKENS)


def is_ground_net(name: str) -> bool:
    upper = name.upper()
    if upper in ("GND", "AGND", "DGND", "PGND", "SGND"):
        return True
    return "VSS" in upper or "GND" in upper


def is_clock_net(name: str) -> bool:
    upper = name.upper()
    return any(t in upper for t in _CLOCK_TOKENS)


def diff_pair_member(name: str) -> int:
    """1 = positive, -1 = negative, 0 = not differential (ULP port)."""
    upper = name.upper()
    if len(upper) >= 2:
        last2 = upper[-2:]
        if last2 == "_P" or last2 == "DP" or last2 == "D+":
            return 1
        if last2 == "_N" or last2 == "DN" or last2 == "D-":
            return -1
    return 0


def diff_partner(name: str) -> str:
    if len(name) < 2:
        return ""
    swaps = {"_P": "_N", "_N": "_P", "DP": "DN", "DN": "DP", "D+": "D-", "D-": "D+"}
    tail = name[-2:].upper()
    if tail in swaps:
        return name[:-2] + swaps[tail]
    return ""


def guess_voltage(name: str) -> str | None:
    upper = name.upper()
    if "3V3" in upper or "3.3" in upper or "+3V3" in upper:
        return "3.3V"
    if "5V0" in upper or "+5V" in upper or "5V" in upper:
        return "5V"
    if "1V8" in upper or "1.8" in upper:
        return "1.8V"
    if "1V2" in upper or "1.2" in upper:
        return "1.2V"
    if "2V5" in upper or "2.5" in upper:
        return "2.5V"
    if "12V" in upper:
        return "12V"
    if "24V" in upper:
        return "24V"
    if "VBUS" in upper:
        return "5V"
    if "VBAT" in upper:
        return "3.7V"
    return None


def guess_diff_interface(name: str) -> str:
    upper = name.upper()
    if "USB" in upper:
        return "USB"
    if "ETH" in upper or "MDIO" in upper:
        return "Ethernet"
    if "HDMI" in upper:
        return "HDMI"
    if "LVDS" in upper:
        return "LVDS"
    if "CAN" in upper:
        return "CAN"
    if "RS485" in upper or "RS-485" in upper:
        return "RS-485"
    if "PCIE" in upper or "PCI" in upper:
        return "PCIe"
    if "SATA" in upper:
        return "SATA"
    if "MIPI" in upper:
        return "MIPI"
    return "unknown"


# Reference prefix (all its letters) -> type. The same table is in
# fusion-electronics-export.ulp and kicad-export.py: change all three.
REF_TYPES = {
    "U": "IC", "IC": "IC", "C": "capacitor", "R": "resistor", "L": "inductor",
    "Q": "transistor", "J": "connector", "CN": "connector", "CON": "connector",
    "X": "crystal", "Y": "crystal", "F": "fuse", "FB": "ferrite_bead", "T": "transformer",
    "TP": "test_point", "K": "relay", "S": "switch", "SW": "switch", "BT": "battery",
    "CONN": "connector", "JST": "connector", "JTAG": "connector", "XTAL": "crystal",
    "RES": "resistor", "CAP": "capacitor",
    "CIN": "capacitor", "COUT": "capacitor", "CBULK": "capacitor", "CBOOT": "capacitor",
    "CBYP": "capacitor", "RSENSE": "resistor", "RSH": "resistor", "RSHUNT": "resistor",
    "LOUT": "inductor",
    "CVCC": "capacitor", "CVDD": "capacitor", "CDEC": "capacitor", "CVIN": "capacitor",
    "CSS": "capacitor", "CFF": "capacitor", "RFB": "resistor", "RPU": "resistor",
    "RPD": "resistor",
    "LED": "LED", "TVS": "TVS", "FID": "fiducial",
}


def classify_component(ref: str, desc: str) -> str:
    """Type from the whole letter prefix of the reference. An unknown prefix
    of two letters goes by its first (RN1: resistor); a longer one is a name,
    not a prefix (DBGSER is no diode)."""
    if not ref:
        return "unknown"
    prefix = re.match(r"[A-Za-z]*", ref).group().upper()
    if prefix in REF_TYPES:
        return REF_TYPES[prefix]
    if prefix == "DIODE" or (prefix[:1] == "D" and len(prefix) <= 2):
        upper = desc.upper()
        if "LED" in upper:
            return "LED"
        if "TVS" in upper or "ESD" in upper:
            return "TVS"
        if "ZENER" in upper:
            return "zener"
        return "diode"
    if len(prefix) == 2 and prefix[0] != "S":       # SP1, SH1: no switch
        return REF_TYPES.get(prefix[0], "other")
    return "other"


def component_description(attributes: dict, headline: str) -> str:
    """The description of the placed part (issue #44).

    ``headline`` is written once for the whole device set, so it can describe
    another variant. A ``DESCRIPTION`` attribute (or ``DESC_VAR``, its name in
    some public libraries) belongs to the placed variant and wins.
    """
    for name in ("DESCRIPTION", "DESC_VAR"):
        text = str(attributes.get(name) or "").strip()
        if text.lower() not in PLACEHOLDERS:
            return text
    return headline


def component_type(ref: str, description: str, headline: str) -> str:
    """``classify_component`` from the placed part's description, or from the
    library headline if that says only "diode": a DESCRIPTION attribute may
    leave out the word TVS or LED."""
    kind = classify_component(ref, description)
    return classify_component(ref, headline) if kind == "diode" else kind


def check_summary(kind: str, doc: dict) -> tuple[str, str | None]:
    """One line with the ERC / DRC counts, and a warning if any error is
    neither fixed nor approved (issue #37). A warning, never a stop: Fusion
    can leave every pour unfilled after a move, and each pad it fed then
    counts as an airwire."""
    active = doc["active_count"]
    approved = sum(e["state"] == "approved" for e in doc["errors"])
    open_air = sum(e["state"] == "active" and e["type"] == "airwire"
                   for e in doc["errors"])
    if doc["ran_at_capture"]:
        when = "run by this capture"
    elif doc["results_current"]:
        when = "last run in Fusion, still current"
    else:
        when = "last run in Fusion, may be out of date"
    airwires = f" ({open_air} airwires)" if open_air else ""
    line = f"{kind}: {active} active{airwires}, {approved} approved; {when}"
    if not active:
        return line, None
    warning = (f"WARNING: {kind} has {active} unapproved error(s){airwires}; fix or "
               "approve them in Fusion. Continuing.")
    unfilled = (doc.get("drc_run") or {}).get("pours_unfilled")
    if open_air and unfilled:
        warning += (f" {unfilled} pour(s) are not filled, so airwires on their nets may "
                    "only need a re-pour (RATSNEST).")
    return line, warning


def report_checks(kind: str, doc: dict) -> None:
    line, warning = check_summary(kind, doc)
    print(line, flush=True)     # keep it above its warning when piped
    if warning:
        print(warning, file=sys.stderr)


def is_copper_layer(num: int, name: str = "") -> bool:
    """Copper detection: EAGLE 1-16, Fusion 257-304, 63/64 legacy, plus a
    name fallback for renamed layers in odd slots. Unlike the ULPs, the
    EAGLE system layers 17-52 (Pads/Vias/Unrouted/silk/docu...) are excluded
    unconditionally — the stackup ULP's bare name fallback classified layer
    19 "Unrouted" as copper ("ROUTE" substring), which drags airwires into
    trace aggregates and the copper stack."""
    if 1 <= num <= 16 or 257 <= num <= 304 or num in (63, 64):
        return True
    if 17 <= num <= 52:
        return False
    upper = name.upper()
    return upper in ("TOP", "BOTTOM") or "ROUTE" in upper or "INNER" in upper


def copper_rank(num: int) -> int:
    if num == 1:
        return 0
    if 2 <= num <= 15:
        return num
    if num == 16:
        return 200
    if num == 63:
        return 100
    if num == 64:
        return 101
    if 257 <= num <= 303:
        return 250 + (num - 257)
    if num == 304:
        return 400
    return 50 + num


def extract_base_name(fullpath: str) -> str:
    """Design name from a path — the ULP's rules: strip dir, extension, a
    trailing Fusion ' v<digits>' suffix, and map spaces to underscores."""
    base = _file_stem(fullpath)     # a "/" in a bare name is not a folder
    known = fullpath.strip().lower().endswith((".sch", ".brd", ".fsch", ".fbrd"))
    if not known and "." in base[1:]:
        base = base.rsplit(".", 1)[0]
    parts = base.rsplit(" v", 1)
    if len(parts) == 2 and parts[1].isdigit() and parts[0]:
        base = parts[0]
    return base.replace(" ", "_")


# Editor-specific suffixes Fusion designs often carry ("comet sch" /
# "comet brd", "Pendant 2 I/O Schematic" / "... Board"). Stripping them gives
# one folder name for both halves of a design.
_EDITOR_SUFFIXES = ("schematic", "sch", "board", "brd", "pcb")


def design_key(name: str) -> str:
    """Folder name for a design: its base name minus a trailing editor suffix.

    Other characters become "_" here but not in file names ("Motor (Left/2)":
    folder ``Motor__Left_2_``, files ``Motor_(Left_2)…``). Don't change that
    rule: it would give existing designs a second folder. ``run_history``
    matches the two.
    """
    base = sanitize(extract_base_name(name))
    low = base.lower()
    for suf in _EDITOR_SUFFIXES:
        for sep in ("_", "-"):
            tail = sep + suf
            if low.endswith(tail) and len(base) > len(tail):
                return base[: -len(tail)]
    return base or "design"


# Run history (issue #24): exports/<design>/ holds the latest run and
# history/<stamp>/ a copy of every run (not the datasheets) — see tools/run_history.py.
# A capture copies the previous run there before replacing its files, and
# copies itself there when done; gen_report.py adds the findings and report.


PREVIEW_MAX_PX = 2000


def make_previews(images: list[Path], out: Path, max_px: int = PREVIEW_MAX_PX) -> list[Path]:
    """Write reviewer-sized copies of the renders into ``out/preview/``.

    Full-size renders (often tens of MB) are too big for an agent to view, and
    without these it makes its own copies — outside the project, which trips
    Claude Code's outside-read prompt. Needs Pillow; without it, skip.
    """
    try:
        from PIL import Image
    except ImportError:
        print("note: Pillow not installed — no preview images "
              "(python -m pip install -r requirements.txt)", file=sys.stderr)
        return []
    Image.MAX_IMAGE_PIXELS = None  # our own renders; 1200-DPI boards are huge
    pdir = out / "preview"
    pdir.mkdir(parents=True, exist_ok=True)
    made = []
    for src in images:
        dst = pdir / src.name
        try:
            with Image.open(src) as im:
                im.thumbnail((max_px, max_px))
                im.save(dst, optimize=True)
        except (MemoryError, OSError) as exc:
            print(f"note: no preview for {src.name}: {exc}", file=sys.stderr)
            continue
        made.append(dst)
    return made


def r4(v: float) -> float:
    return round(v + 0.0, 4)


# Fusion returns geometry in the design's *grid* unit and names it in each
# response's ``coordinate_unit`` (verified live: GRID MM/MIL/INCH/MIC ->
# "mm"/"mil"/"inch"/"mic"). Every ``_mm`` field this tool writes depends on
# normalising here — a mil-grid design otherwise exports mils labelled mm.
UNIT_TO_MM = {"mm": 1.0, "mil": 0.0254, "inch": 25.4, "mic": 0.001}

# Row keys that carry a length. Angles, layers, ids and counts are left alone.
LENGTH_KEYS = frozenset({
    "x", "y", "x1", "y1", "x2", "y2", "xc", "yc",
    "width", "radius", "drill", "diameter", "isolate",
    "dx", "dy", "length", "spacing", "thermal_width",
    # 2707.1.23 row fields
    "clearance", "total_length", "slot_length",
    "start_point_x", "start_point_y", "end_point_x", "end_point_y",
})


# -- wire-on-pad clipping (issue #36) ----------------------------------------
# A wire drawn on top of a pad of its own signal is pad copper, not trace: it
# must not add to the net's trace length, nor set its minimum width (a short
# neck-down onto a pad narrower than the trace, or a link between extra
# thermal pads that a footprint cannot connect itself).

def _clip_interval(p0, p1, t_lo=0.0, t_hi=1.0, box=None):
    """Liang-Barsky: the [t0, t1] part of p0->p1 inside the axis-aligned
    ``box`` = (xmin, ymin, xmax, ymax), or None."""
    (x0, y0), (x1, y1) = p0, p1
    dx, dy = x1 - x0, y1 - y0
    xmin, ymin, xmax, ymax = box
    for pk, qk in ((-dx, x0 - xmin), (dx, xmax - x0), (-dy, y0 - ymin), (dy, ymax - y0)):
        if pk == 0:
            if qk < 0:
                return None
            continue
        t = qk / pk
        if pk < 0:
            t_lo = max(t_lo, t)
        else:
            t_hi = min(t_hi, t)
        if t_lo > t_hi:
            return None
    return (t_lo, t_hi)


def segment_interval_in_rect(p0, p1, cx, cy, dx, dy, angle_deg):
    """[t0, t1] of segment p0->p1 inside a dx x dy rectangle centred on
    (cx, cy) and rotated by ``angle_deg`` (an SMD pad), or None."""
    a = math.radians(-angle_deg)
    ca, sa = math.cos(a), math.sin(a)

    def local(pt):
        x, y = pt[0] - cx, pt[1] - cy
        return (x * ca - y * sa, x * sa + y * ca)
    return _clip_interval(local(p0), local(p1), box=(-dx / 2, -dy / 2, dx / 2, dy / 2))


def segment_interval_in_circle(p0, p1, cx, cy, r):
    """[t0, t1] of segment p0->p1 inside a circle (a through-hole pad), or None."""
    (x0, y0), (x1, y1) = p0, p1
    dx, dy = x1 - x0, y1 - y0
    fx, fy = x0 - cx, y0 - cy
    a = dx * dx + dy * dy
    c = fx * fx + fy * fy - r * r
    if a == 0:
        return (0.0, 1.0) if c <= 0 else None
    b = 2 * (fx * dx + fy * dy)
    disc = b * b - 4 * a * c
    if disc < 0:
        return None
    sq = math.sqrt(disc)
    t0, t1 = max(0.0, (-b - sq) / (2 * a)), min(1.0, (-b + sq) / (2 * a))
    return (t0, t1) if t0 < t1 else None


def on_pad_fraction(p0, p1, shapes) -> float:
    """Fraction of segment p0->p1 inside the union of pad ``shapes``:
    ("rect", cx, cy, dx, dy, angle) or ("circle", cx, cy, r)."""
    spans = []
    for sh in shapes:
        iv = (segment_interval_in_rect(p0, p1, *sh[1:]) if sh[0] == "rect"
              else segment_interval_in_circle(p0, p1, *sh[1:]))
        if iv:
            spans.append(iv)
    spans.sort()
    covered, end = 0.0, 0.0
    for t0, t1 in spans:
        t0 = max(t0, end)
        if t1 > t0:
            covered += t1 - t0
            end = t1
    return min(covered, 1.0)


def chain_outline(segments: list[tuple]) -> list[list[float]]:
    """Order a polygon's outline wires ((x1, y1, x2, y2) each) into one
    vertex list. Fusion returns them in drawing order as a rule; this also
    copes with reversed or shuffled segments. If they don't form one chain,
    the vertices are given in read order."""
    if not segments:
        return []
    def same(a, b):
        return abs(a[0] - b[0]) < 1e-4 and abs(a[1] - b[1]) < 1e-4
    rest = list(segments[1:])
    first = segments[0]
    pts = [(first[0], first[1]), (first[2], first[3])]
    while rest:
        end = pts[-1]
        for i, (x1, y1, x2, y2) in enumerate(rest):
            if same((x1, y1), end):
                pts.append((x2, y2)); break
            if same((x2, y2), end):
                pts.append((x1, y1)); break
        else:
            return [[r4(x1), r4(y1)] for x1, y1, _x2, _y2 in segments]
        rest.pop(i)
    if len(pts) > 1 and same(pts[0], pts[-1]):
        pts.pop()                       # closed: don't repeat the start
    return [[r4(x), r4(y)] for x, y in pts]


def schematic_notes(texts: list[dict], sheets: list[dict]) -> list[dict]:
    """The free text drawn on the schematic sheets (designer notes such as a
    maximum load current), in sheet order (issue #43).

    ``texts`` are ``electronics.Text`` rows, lengths already in mm. Text that
    belongs to a symbol, package or the board is left out; the sheet number
    comes from the ``electronics.Sheet`` row (None if it isn't one of them).
    """
    number = {s["object_id"]: int(s["number"]) for s in sheets
              if s.get("object_id") is not None and s.get("number") is not None}
    notes = []
    for t in texts:
        value = str(t.get("value", "")).strip()
        if (not value or not t.get("sheet_object_id") or t.get("symbol_object_id")
                or t.get("package_object_id") or t.get("board_object_id")):
            continue
        notes.append({
            "sheet": number.get(t["sheet_object_id"]),
            "text": value,
            "layer": t.get("layer"),
            "x_mm": r4(t.get("x", 0.0)),
            "y_mm": r4(t.get("y", 0.0)),
        })
    notes.sort(key=lambda n: (n["sheet"] is None, n["sheet"] or 0, -n["y_mm"], n["x_mm"]))
    return notes


def rows_to_mm(rows: list[dict], unit: str | None) -> list[dict]:
    """Convert the length fields of ``rows`` from ``unit`` to millimetres, in place."""
    if unit is None or unit == "mm":
        return rows
    try:
        factor = UNIT_TO_MM[unit]
    except KeyError:
        raise CaptureError(
            f"Fusion reported coordinate_unit {unit!r}, which this tool does not "
            f"know how to convert to mm (known: {', '.join(UNIT_TO_MM)})"
        ) from None
    for row in rows:
        for key in LENGTH_KEYS & row.keys():
            v = row[key]
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                row[key] = v * factor
    return rows


# ---------------------------------------------------------------------------
# Supplement merge (pure functions: script output + export doc -> export doc)
# ---------------------------------------------------------------------------

def _file_stem(path: str) -> str:
    """'C:/…/my.design sch.sch' and 'my.design sch' both give 'my.design sch'.

    Only a known electronics extension is stripped: Fusion reports a drawing
    sometimes as its temp-file path and sometimes as the bare document name,
    and a design name may itself contain a dot, or a slash ("Widget
    (Rev/2)"), which Fusion writes as "_" in the file name. Characters a
    file name can't hold come back as "_", so both forms compare equal.
    """
    stem = (path or "").strip()
    ext = next((e for e in (".sch", ".brd", ".fsch", ".fbrd")
                if stem.lower().endswith(e) and len(stem) > len(e)), "")
    stem = stem[: len(stem) - len(ext)]
    if ext or re.match(r"(?:[A-Za-z]:)?[\\/]", stem):      # a path, not a bare name
        stem = stem.replace("\\", "/").rsplit("/", 1)[-1]
    return re.sub(r'[\\/:*?"<>|]', "_", stem).strip()


def _supplement_block(supp: dict, section: str, row_name: str) -> tuple[dict, dict | None]:
    """The export's ``supplement`` block and the script's section, if usable.

    The section is refused when the script read a different file than the row
    reads did (the wrong-design trap): better no supplement than another
    design's pins.
    """
    block: dict = {"available": False, "source": "fusion_scripts.SUPPLEMENT_SCRIPT"}
    if supp.get("fusion_build"):
        block["fusion_build"] = supp["fusion_build"]
    if not supp.get("available"):
        block["reason"] = supp.get("reason", "unknown")
        return block, None
    sec = supp.get(section)
    if not isinstance(sec, dict):
        block["reason"] = (supp.get(f"linked_{section}_error")
                           or f"no {section} reachable from the active document "
                              f"({supp.get('active_document')!r}); is its tab open?")
        return block, None
    want, got = _file_stem(row_name), _file_stem(str(sec.get("name", "")))
    if want and got and want.lower() != got.lower():
        block["reason"] = (f"the script read {got!r} but the row reads came from "
                           f"{want!r}; supplement discarded")
        return block, None
    block.update(available=True, missing=supp.get("missing", []),
                 errors=supp.get("errors", []))
    return block, sec


def apply_schematic_supplement(doc: dict, supp: dict, row_name: str = "") -> dict:
    """Merge the supplement's schematic section into a ``-sch.json`` document.

    Adds ``components[].pin_map`` (pin name -> pad numbers, the link to the
    board export's pad names), ``components[].variants``,
    ``analysis.unconnected_pins`` (pins on no net at all, which never appear
    in ``nets[].pins``; ``marked_intentional`` is the designer's no-connect
    mark) and fills ``clearance_mm`` where the rows could not. Always writes
    a ``supplement`` block saying what was available.
    """
    block, sec = _supplement_block(supp, "schematic", row_name)
    doc["supplement"] = block
    if sec is None:
        return doc
    block["erc_checked"] = sec.get("checked")
    block["erc_error_count"] = sec.get("error_count")
    comp = {c["ref"]: c for c in doc.get("components", [])}

    clearance = {c.get("name"): c.get("clearance_mm") for c in sec.get("classes", [])}
    for net in doc.get("nets", []):
        cls = net.get("class", {})
        if cls.get("clearance_mm") is None and clearance.get(cls.get("name")) is not None:
            cls["clearance_mm"] = r4(clearance[cls.get("name")])

    for ref, rows in (sec.get("part_variants") or {}).items():
        if ref in comp:
            comp[ref]["variants"] = rows

    cols = sec.get("pin_columns") or []
    pins = [dict(zip(cols, row)) for row in sec.get("pins", [])]
    by_gate: dict[str, dict[str, dict[str, list]]] = {}
    unconnected = []
    for pin in pins:
        ref, name, pads = pin.get("part", ""), pin.get("pin", ""), list(pin.get("pads") or [])
        c = comp.get(ref) if not pin.get("module") else None
        if c is not None:
            by_gate.setdefault(ref, {}).setdefault(pin.get("gate") or "", {})[name] = pads
        # A pin with no pads is a supply symbol or an unmapped pin: nothing on
        # the board can be open because of it.
        if pin.get("net") is None and pads:
            entry = {"part": ref, "pin": name, "pads": pads,
                     "direction": PIN_DIRECTION.get(pin.get("direction"), "UNK"),
                     "marked_intentional": bool(pin.get("unconnect_marked")),
                     "sheet": pin.get("sheet")}
            if pin.get("module"):
                entry["module"] = pin["module"]
            if c is not None and not c.get("populate", True):
                entry["part_populated"] = False
            unconnected.append(entry)
    for ref, gates in by_gate.items():
        merged: dict[str, list] = {}
        clash = False
        for gate_pins in gates.values():
            for name, pads in gate_pins.items():
                clash = clash or name in merged
                merged.setdefault(name, [])
                merged[name] += [p for p in pads if p not in merged[name]]
        comp[ref]["pin_map"] = merged
        if clash:
            # The same pin name in two gates (e.g. a dual op-amp's "OUT"):
            # pin_map merges their pads, this keeps them apart.
            comp[ref]["pin_map_by_gate"] = gates
    doc.setdefault("analysis", {})["unconnected_pins"] = unconnected
    block["pins"] = len(pins)
    block["unconnected_pins"] = len(unconnected)
    block["unconnect_marks"] = sec.get("unconnect_mark_count")
    return doc


def apply_board_supplement(doc: dict, supp: dict, row_name: str = "") -> dict:
    """Merge the supplement's board section into a ``-brd.json`` document.

    Adds ``analysis.airwires`` — every unrouted connection with its signal,
    both end pads (null when an end is on a via, trace or pour) and length —
    fills ``signals[].airwire_count`` / ``components[].populate`` where the
    rows could not, and names each pad's schematic pin (``pads[].pin``,
    ``decoupling_proximity[].ic_pin_name``).
    """
    block, sec = _supplement_block(supp, "board", row_name)
    doc["supplement"] = block
    if sec is None:
        return doc
    block["drc_checked"] = sec.get("checked")

    def end(c):
        return {"ref": c.get("ref", ""), "pad": c.get("pad", "")} if c else None

    airwires = [{"signal": a.get("signal", ""), "from": end(a.get("from")),
                 "to": end(a.get("to")), "length_mm": r4(a.get("length_mm") or 0.0),
                 "x1_mm": a.get("x1_mm"), "y1_mm": a.get("y1_mm"),
                 "x2_mm": a.get("x2_mm"), "y2_mm": a.get("y2_mm")}
                for a in sec.get("airwires", [])]
    doc.setdefault("analysis", {})["airwires"] = airwires
    block["airwires"] = len(airwires)
    sig = sec.get("signals") or {}
    for s in doc.get("signals", []):
        extra = sig.get(s.get("name"), {})
        if "airwire_count" not in s and extra.get("airwire_count") is not None:
            s["airwire_count"] = extra["airwire_count"]
    els = sec.get("elements") or {}
    for c in doc.get("components", []):
        state = els.get(c.get("ref"))
        if state and "populate" not in c:
            c["populate"], c["locked"] = bool(state[0]), bool(state[1])

    # Schematic pin names on the board's pads. The script read the linked
    # schematic in the same pass, so "is C5 near U1's VCAP pad" needs only
    # this file: pads[].pin, and ic_pin_name on the decoupling entries.
    ssec = supp.get("schematic") or {}
    cols = ssec.get("pin_columns") or []
    pin_of: dict[tuple[str, str], str] = {}
    for row in ssec.get("pins", []):
        pin = dict(zip(cols, row))
        if pin.get("module"):
            continue
        for pad in pin.get("pads") or []:
            pin_of[(pin.get("part", ""), str(pad))] = pin.get("pin", "")
    if pin_of:
        named = 0
        for c in doc.get("components", []):
            for pad in c.get("pads", []):
                name = pin_of.get((c.get("ref", ""), str(pad.get("name", ""))))
                if name is not None:
                    pad["pin"] = name
                    named += 1
        for d in doc.get("analysis", {}).get("decoupling_proximity", []):
            name = pin_of.get((d.get("ic_ref", ""), str(d.get("ic_pin", ""))))
            if name is not None:
                d["ic_pin_name"] = name
        block["pads_with_pin_names"] = named
    return doc


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------

class CaptureError(RuntimeError):
    pass


# Runs inside Fusion: the active document's identity and save state. Prints one
# marked line; the bridge returns stdout as the result message.
DOC_INFO_SCRIPT = '''import adsk.core, json
def run(_context):
    app = adsk.core.Application.get()
    d = app.activeDocument
    out = {"name": d.name, "unsaved_changes": bool(d.isModified)}
    df = d.dataFile
    if df:
        out.update(version=df.versionNumber, latest_version=df.latestVersionNumber,
                   saved_at=df.dateModified,
                   saved_by=(df.lastUpdatedBy.displayName if df.lastUpdatedBy else None),
                   file_id=df.id, version_id=df.versionId,
                   project=(df.parentProject.name if df.parentProject else None))
        # The Electronics Design that holds this schematic / board is a
        # separate file with its own versions; it references this one.
        try:
            parents = list(df.parentReferences)
        except Exception:
            parents = []
        if parents:
            p = parents[0]
            out["design"] = {
                "name": p.name, "version": p.versionNumber,
                "latest_version": p.latestVersionNumber, "saved_at": p.dateModified,
                "saved_by": (p.lastUpdatedBy.displayName if p.lastUpdatedBy else None),
                "file_id": p.id, "version_id": p.versionId}
    print("THOMSONLINT_DOC " + json.dumps(out))
'''


def parse_doc_info(message: str) -> dict | None:
    """Pull the DOC_INFO_SCRIPT payload out of a script result message."""
    for line in (message or "").splitlines():
        if line.startswith("THOMSONLINT_DOC "):
            info = json.loads(line[len("THOMSONLINT_DOC "):])
            for d in (info, info.get("design")):
                ts = d.get("saved_at") if isinstance(d, dict) else None
                if isinstance(ts, (int, float)) and ts > 0:
                    d["saved_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))
            return info
    return None


# Runs inside Fusion: if the active tab is an Electronics Design (the .fprj that
# holds the schematic and board), switch to its schematic. EAGLE commands fail
# there with "Not an Electron document". Activating a document does not modify
# it (live-verified 2026-11-30).
LEAVE_DESIGN_SCRIPT = '''import adsk.core
def run(_context):
    app = adsk.core.Application.get()
    a = app.activeDocument
    if a is None or a.objectType != "adsk::electron::EcadDesignDocument":
        print("THOMSONLINT_DESIGN not-a-design")
        return
    kids = [k for k in a.dataFile.childReferences if k.fileExtension == "fsch"]
    if not kids:
        print("THOMSONLINT_DESIGN no-schematic")
        return
    for d in app.documents:
        if d.dataFile and d.dataFile.id == kids[0].id:
            d.activate()
            print("THOMSONLINT_DESIGN activated " + d.name)
            return
    d = app.documents.open(kids[0], True)
    print("THOMSONLINT_DESIGN opened " + d.name)
'''


# Runs inside Fusion: does the active document's Electronics Design hold a
# board? "EDIT .brd" on a design without one CREATES an empty board (issue
# #26, same Fusion behaviour as EDIT .S<n> creating sheets), so ensure_board()
# asks first. The design is the .fprj itself or the parent of the active
# .fsch / .fbrd; its childReferences list the .fbrd if there is one. Do not use
# the document's designDataFile: on a schematic it returns the schematic's own
# file, which never lists a board (live-verified 2026-12-07).
HAS_BOARD_SCRIPT = '''import adsk.core
def run(_context):
    app = adsk.core.Application.get()
    a = app.activeDocument
    df = a.dataFile if a else None
    if df is None:
        print("THOMSONLINT_BOARD unknown no-datafile")
        return
    if df.fileExtension == "fbrd":
        print("THOMSONLINT_BOARD yes")
        return
    design = df
    if df.fileExtension != "fprj":
        parents = [p for p in df.parentReferences if p.fileExtension == "fprj"]
        if not parents:
            print("THOMSONLINT_BOARD unknown no-design")
            return
        design = parents[0]
    kids = [k.fileExtension for k in design.childReferences]
    print("THOMSONLINT_BOARD " + ("yes" if "fbrd" in kids else "no"))
'''


class NoBoardError(RuntimeError):
    """The design has no board; the board pass is skipped, not an error."""


LATCH_HINT = (
    "Fusion's execute channel is latched ('command dialog is open' — usually "
    "nothing is visible). Press Escape once in the Fusion window and re-run."
)


class Exporter:
    def __init__(self, bridge: FusionBridge, share: str | None = None,
                 use_supplement: bool = True):
        self.bridge = bridge
        self._has_board: bool | None = None
        self.share = share
        self.use_supplement = use_supplement
        self.attribute_entity: str | None = None
        self._supp: dict | None = None

    # -- plumbing ----------------------------------------------------------

    def _read(self, entity: str, obj: dict | None = None, page: int = 1000) -> list[dict]:
        """Read every row of an entity, with lengths normalised to mm.

        Paginates like ``FusionBridge.read_all`` but keeps each batch's
        ``coordinate_unit`` (which follows the design's grid setting).
        """
        items: list[dict] = []
        offset = 0
        for _ in range(MAX_PAGES):  # runaway guard; never a partial result
            o = dict(obj or {})
            o["pagination"] = {"limit": page, "offset": offset}
            resp = self.bridge.read(entity, o)
            batch = resp.get("items", [])
            if not batch:
                return items
            items.extend(rows_to_mm(batch, resp.get("coordinate_unit")))
            offset += len(batch)
        raise truncated_read(entity, len(items))

    def _dispatch(self, command: str) -> None:
        result = self.bridge.run_eagle(command)
        if not result.get("success", True):
            err = result.get("error") or result.get("message") or result
            raise CaptureError(f"dispatch refused: {command!r} -> {err}\n{LATCH_HINT}")

    def wait_channel(self, timeout: float = 120.0) -> None:
        """Block until the execute channel accepts dispatches.

        The dialog latch (a known Fusion bug — nothing visible on screen) can
        arm after a dispatch batch; only a keypress in the Fusion window
        clears it. Reads keep working, so we poll a no-op script and tell the
        user exactly what to do.
        """
        deadline = time.time() + timeout
        prompted = False
        while True:
            result = self.bridge.execute_script("def run(_context):\n    pass\n")
            if result.get("success", True):
                return
            if not prompted:
                print("Fusion's execute channel is latched (invisible dialog — "
                      "known Fusion bug). Press Escape once in the Fusion "
                      "window; waiting...", file=sys.stderr)
                prompted = True
            if time.time() > deadline:
                raise CaptureError("execute channel stayed latched. " + LATCH_HINT)
            time.sleep(2.0)

    def document_info(self) -> dict:
        """Version / save time / saver / unsaved flag of the active document.

        Uses a Python script in Fusion (the electronics read API has no
        document entity). If the execute channel refuses — e.g. the latch is
        armed — the capture carries on and records why the info is missing.
        """
        result = self.bridge.execute_script(DOC_INFO_SCRIPT)
        info = parse_doc_info(result.get("message", "")) if result.get("success", True) else None
        if info is None:
            reason = result.get("error") or result.get("message") or "no result"
            return {"available": False, "reason": str(reason)[:200]}
        info["available"] = True
        return info

    def leave_design_document(self) -> None:
        """If the active tab is an Electronics Design, switch to its schematic.

        EAGLE command dispatch refuses the design document ("Not an Electron
        document", issue #18), so every image pass and editor switch would
        fail. Reads still work there, which is why ping looks healthy.
        """
        result = self.bridge.execute_script(LEAVE_DESIGN_SCRIPT)
        msg = result.get("message", "") if result.get("success", True) else ""
        for line in msg.splitlines():
            if line.startswith("THOMSONLINT_DESIGN "):
                status = line[len("THOMSONLINT_DESIGN "):]
                if status.startswith(("activated ", "opened ")):
                    print(f"active tab was the Electronics Design; {status} "
                          "to capture it", file=sys.stderr)
                elif status == "no-schematic":
                    raise CaptureError("the active Electronics Design has no "
                                       "schematic to capture")
                return
        if not result.get("success", True):
            err = result.get("error") or result.get("message") or result
            raise CaptureError(f"could not check the active document: {err}\n{LATCH_HINT}")

    def unsaved_by_document(self) -> dict[str, bool]:
        """Every open document's unsaved flag, by name — a plain read, so it
        works even when the execute channel is latched."""
        resp = self.bridge.call_tool("fusion_mcp_read",
                                     {"queryType": "document", "operation": "open"})
        return {d["name"]: bool(d.get("isModified"))
                for d in resp.get("results", []) if "name" in d}

    # Part attributes moved between builds: 2707.1.23 removed
    # ``electronics.Attribute`` from the read tool (the call fails validation)
    # and serves the same data as ``electronics.PartAttribute``; 2707.0.73 and
    # 2707.1.13 only know the old name. Try the new one first.
    ATTRIBUTE_ENTITIES = ("electronics.PartAttribute", "electronics.Attribute")

    def _read_part_attributes(self, parts: list[dict]) -> list[dict]:
        """Rows with ``part_object_id`` / ``name`` / ``value`` for every part."""
        last_exc: Exception | None = None
        for entity in self.ATTRIBUTE_ENTITIES:
            try:
                attrs = self._read(entity)
                if not attrs and parts:
                    # Some servers only surface attributes under a part
                    # filter. Ask for every part: probing only the first one
                    # missed a DNP on a later part when the first had no
                    # attributes.
                    for p in parts:
                        attrs.extend(self._read(entity, {"filters": [{
                            "property": "part_object_id", "op": "eq",
                            "value": p["object_id"]}]}))
            except (BridgeError, ValueError, KeyError, TypeError) as exc:
                last_exc = exc      # entity unknown on this build
                continue
            self.attribute_entity = entity
            return attrs
        print(f"WARNING: part attributes are unreadable on this Fusion build "
              f"({last_exc}); DNP/DNI attributes and LCSC/MPN are missing from "
              "the export", file=sys.stderr)
        self.attribute_entity = None
        return []

    def _read_optional(self, entity: str) -> list[dict] | None:
        """Rows of an entity that older builds may not have; None if refused."""
        try:
            return self._read(entity)
        except (BridgeError, ValueError, KeyError, TypeError):
            return None

    def _script_file(self, name: str) -> str | None:
        """Where an in-Fusion script may write a result too big for stdout, as
        Fusion sees the path; None without a usable share directory."""
        if not self.share:
            return None
        try:
            d = Path(self.share).expanduser() / "exports"
            d.mkdir(parents=True, exist_ok=True)
            return to_fusion_path(str(d / f"thomsonlint-{name}.json")).replace("\\", "/")
        except (OSError, BridgeError):
            return None

    def supplement(self, need: str | None = None) -> dict:
        """The read-only supplement (``fusion_scripts.SUPPLEMENT_SCRIPT``).

        One script reads both editors from whichever tab is active. It is
        cached for the run and fetched again only if ``need`` ("schematic" /
        "board") is missing — e.g. the board tab was closed the first time.
        If the execute channel refuses (latch) or the build lacks the API the
        result is ``{"available": False, "reason": ...}`` and the capture
        carries on with what the row reads give.
        """
        if not self.use_supplement:
            return {"available": False, "reason": "disabled (--no-supplement)"}
        if self._supp is not None and (need is None or need in self._supp
                                       or not self._supp.get("available")):
            return self._supp
        self._supp = fusion_scripts.run_script(
            self.bridge, fusion_scripts.supplement_script(self._script_file("supplement")),
            fusion_scripts.MARK_SUPP)
        return self._supp

    def ensure_schematic(self) -> None:
        if self._read("electronics.Sheet", {"pagination": {"limit": 1, "offset": 0}}):
            return
        self.wait_channel()
        self._dispatch("EDIT .S1;")
        for _ in range(20):
            if self._read("electronics.Sheet", {"pagination": {"limit": 1, "offset": 0}}):
                return
            time.sleep(0.5)
        raise CaptureError("schematic editor did not become active after EDIT .S1; "
                           "is an Electronics design open?")

    def design_has_board(self) -> bool | None:
        """True / False if the design's files say whether a board exists,
        None if that can't be determined (unsaved design, script refused)."""
        if self._has_board is not None:
            return self._has_board
        for attempt in range(10):
            if attempt:
                time.sleep(1.0)
            result = self.bridge.execute_script(HAS_BOARD_SCRIPT)
            msg = result.get("message", "") if result.get("success", True) else ""
            status = next((line[len("THOMSONLINT_BOARD "):] for line in msg.splitlines()
                           if line.startswith("THOMSONLINT_BOARD ")), None)
            if status in ("yes", "no"):
                self._has_board = status == "yes"
                return self._has_board
            if status != "unknown no-design":
                break
            # parentReferences can read empty for a few seconds after a save
        return None

    def back_to_schematic(self) -> None:
        """After a failure, leave the session where a capture ends. Best
        effort: the failure itself is what the user must hear about."""
        try:
            # Only from the board: EDIT .S1 on the schematic may be a no-op,
            # which arms the dialog latch.
            if self._read("electronics.Board", {"pagination": {"limit": 1, "offset": 0}}):
                self._dispatch("EDIT .S1;")
        except (BridgeError, CaptureError):
            pass

    def ensure_board(self) -> None:
        if self._read("electronics.Board", {"pagination": {"limit": 1, "offset": 0}}):
            self._has_board = True
            return
        self.wait_channel()
        has = self.design_has_board()
        if has is False:
            # EDIT .brd would create an empty board in the user's design.
            raise NoBoardError("this design has no board")
        if has is None:
            # EDIT .brd on a design without a board creates one; when Fusion
            # can't say, don't risk it.
            raise CaptureError(
                "could not tell whether this design has a board (Fusion did not "
                "report the design's files); not switching to the board, since "
                "that would create one if there is none. Open the board tab and "
                "capture again, or capture the schematic only (--no-board).")
        self._dispatch("EDIT .brd;")
        for _ in range(20):
            if self._read("electronics.Board", {"pagination": {"limit": 1, "offset": 0}}):
                return
            time.sleep(0.5)
        raise CaptureError("board editor did not become active after EDIT .brd; "
                           "does this design have a board?")

    @staticmethod
    def _by_id(rows: list[dict], key: str = "object_id") -> dict[int, dict]:
        return {row[key]: row for row in rows}

    @staticmethod
    def _now() -> str:
        return now_export_date()

    # -- schematic ---------------------------------------------------------

    def gather_schematic(self) -> dict:
        self.ensure_schematic()
        sch_rows = self._read("electronics.Schematic")
        if not sch_rows:
            raise CaptureError("no schematic readable")
        sheets = self._read("electronics.Sheet")
        parts = self._read("electronics.Part")
        devices = self._by_id(self._read("electronics.Device"))
        devicesets = self._by_id(self._read("electronics.DeviceSet"))
        packages = self._by_id(self._read("electronics.Package"))
        nets = self._read("electronics.Net")
        classes = {c["number"]: c for c in self._read("electronics.NetClass")}
        pinrefs = self._read("electronics.PinRef")
        pins = self._by_id(self._read("electronics.Pin"))
        part_by_id = self._by_id(parts)
        variantdefs = self._read("electronics.VariantDef")
        try:
            notes = schematic_notes(self._read("electronics.Text"), sheets)
        except (BridgeError, ValueError, KeyError):
            notes = None    # a build without the entity: no notes, not an empty list

        variant_rows = self._read_optional("electronics.Variant") if variantdefs else []

        attrs = self._read_part_attributes(parts)

        # -- assembly variants (2707.1.23: VariantDef.active, Variant rows) --
        # A part is left out of the active variant when it has a Variant row
        # for that variant with populate false.
        variants_known = all("active" in v for v in variantdefs)
        active_def = next((v for v in variantdefs if v.get("active")), None)
        unpopulated_in_variant: set[int] = set()
        if active_def and variant_rows:
            for v in variant_rows:
                if (v.get("variant_def_object_id") == active_def["object_id"]
                        and v.get("populate") is False):
                    unpopulated_in_variant.add(v.get("part_object_id"))
        attrs_by_part: dict[int, dict[str, str]] = {}
        for a in attrs:
            pid = a.get("part_object_id", 0)
            if pid:
                attrs_by_part.setdefault(pid, {})[a["name"]] = a.get("value", "")

        # -- components --
        components = []
        for p in parts:
            dev = devices.get(p.get("device_object_id", 0), {})
            if not dev or not dev.get("package_object_id"):
                continue  # ULP: skip parts without a package (supply symbols)
            ds = devicesets.get(p.get("deviceset_object_id", 0), {})
            pkg = packages.get(dev.get("package_object_id", 0), {})
            p_attrs = attrs_by_part.get(p["object_id"], {})
            value = p.get("value", "")
            why = []
            if value.startswith("FID") or value.startswith("DNP"):
                why.append("value prefix")
            if p_attrs.get("DNI") == "1" or p_attrs.get("DNP") == "1":
                why.append("DNI/DNP attribute")
            if p["object_id"] in unpopulated_in_variant:
                why.append(f"variant {active_def['name']}")
            skip = bool(why)
            description = component_description(p_attrs, dev.get("headline", ""))
            components.append({
                "ref": p["name"],
                "value": value,
                "package": pkg.get("name", ""),
                "device": ds.get("name", "") + dev.get("name", ""),
                "description": description,
                "populate": not skip,
                "type": component_type(p["name"], description, dev.get("headline", "")),
                "attributes": p_attrs,
            })
            if why:
                components[-1]["not_populated_because"] = why

        # -- nets + analysis --
        # EAGLE's N.pinrefs omits supply-symbol stamps (GND1, +3V2, ...);
        # the MCP PinRef table includes them. Filter parts with no package —
        # the same rule that excludes them from components — for parity.
        packaged = {p["object_id"] for p in parts
                    if devices.get(p.get("device_object_id", 0), {}).get("package_object_id")}
        prefs_by_net: dict[int, list[dict]] = {}
        for pr in pinrefs:
            if pr.get("part_object_id") not in packaged:
                continue
            prefs_by_net.setdefault(pr.get("net_object_id", 0), []).append(pr)

        net_entries = []
        power_nets, ground_nets, clock_nets = [], [], []
        diff_pairs, floating, single_pin = [], [], []
        for n in nets:
            name = n["name"]
            cls = classes.get(n.get("net_class_number", 0), {})
            member = diff_pair_member(name)
            partner = diff_partner(name)
            pins_out = []
            has_driver = has_input = has_power = False
            input_pins = []
            for pr in prefs_by_net.get(n["object_id"], []):
                part = part_by_id.get(pr.get("part_object_id", 0), {})
                pin = pins.get(pr.get("pin_object_id", 0), {})
                direction = pin.get("direction", -1)
                pins_out.append({
                    "part": part.get("name", ""),
                    "pin": pin.get("name", ""),
                    "direction": PIN_DIRECTION.get(direction, "UNK"),
                })
                if direction in (2, 3):
                    has_driver = True
                if direction in (5, 8):
                    has_power = True
                if direction == 1:
                    has_input = True
                    input_pins.append((part.get("name", ""), pin.get("name", "")))
            pwr, gnd = is_power_net(name), is_ground_net(name)
            net_entries.append({
                "name": name,
                "class": {
                    "name": cls.get("name", ""),
                    "width_mm": r4(cls.get("width", 0)),
                    # NetClass.clearance: a row field since 2707.1.23;
                    # null on builds without it (feasibility gap 1).
                    "clearance_mm": (r4(cls["clearance"])
                                     if isinstance(cls.get("clearance"), (int, float))
                                     else None),
                },
                "is_power": pwr,
                "is_ground": gnd,
                "is_clock": is_clock_net(name),
                "is_differential": member != 0,
                "diff_pair_partner": partner if member != 0 else None,
                "voltage_guess": guess_voltage(name),
                "pins": pins_out,
            })
            if pwr:
                power_nets.append(name)
            if gnd:
                ground_nets.append(name)
            if is_clock_net(name):
                clock_nets.append(name)
            if member == 1:
                diff_pairs.append({"positive": name, "negative": partner,
                                   "interface": guess_diff_interface(name)})
            if len(pins_out) == 1:
                single_pin.append(name)
            if has_input and not has_driver and not has_power and not pwr and not gnd:
                floating.extend({"part": pn, "pin": pin} for pn, pin in input_pins)

        doc = {
            "thomsonlint_version": VERSION,
            "export_date": self._now(),
            "mode": "schematic",
            "project": {
                "name": sch_rows[0].get("name", ""),
                # variant(): Fusion returns literally "''" with no variants
                # defined (kept for parity). With variants: the active one's
                # name (VariantDef.active, 2707.1.23), "''" when the default
                # assembly is active, null on builds that cannot say (gap 5).
                "variant": (active_def["name"] if active_def else
                            "''" if (not variantdefs or variants_known) else None),
                "variants": [{"name": v.get("name", ""),
                              "active": v.get("active") if "active" in v else None}
                             for v in variantdefs],
                "sheets": len(sheets),
            },
            "components": components,
            "nets": net_entries,
            "notes": notes,
            "analysis": {
                "power_nets": power_nets,
                "ground_nets": ground_nets,
                "differential_pairs": diff_pairs,
                "clock_nets": clock_nets,
                "floating_inputs": floating,
                "single_pin_nets": single_pin,
            },
        }
        return apply_schematic_supplement(doc, self.supplement("schematic"),
                                          sch_rows[0].get("name", ""))

    # -- board -------------------------------------------------------------

    @staticmethod
    def _element_transform(el: dict, lx: float, ly: float,
                           mirror_first: bool = True) -> tuple[float, float]:
        """Package-local contact -> absolute board position.

        A mirrored (bottom-side) element flips X and rotates CCW. The two
        orders agree at 0 and 180 degrees but are point reflections of each
        other at 90 and 270 (issue #42), so ``place_pads`` picks the order
        that matches Fusion's own pad positions.
        """
        a = math.radians(el.get("angle", 0.0))
        ca, sa = math.cos(a), math.sin(a)
        if el.get("mirror") and mirror_first:
            lx = -lx
        dx, dy = lx * ca - ly * sa, lx * sa + ly * ca
        if el.get("mirror") and not mirror_first:
            dx = -dx
        return (el["x"] + dx, el["y"] + dy)

    @classmethod
    def place_pads(cls, el: dict, contacts: list[dict],
                   known: dict[str, tuple[float, float]]) -> tuple[list[dict], float, bool]:
        """Board positions of an element's pads: (pads, max deviation, order).

        ``known`` maps pad names to Fusion's own global positions (the
        Smd/Pad rows of connected pads). For a mirrored element both
        transform orders are tried and the one closer to ``known`` wins;
        the returned bool is True for mirror-then-rotate.
        """
        best = None
        for mirror_first in ((True, False) if el.get("mirror") else (True,)):
            pads = []
            for c in contacts:
                gx, gy = cls._element_transform(el, c.get("x", 0), c.get("y", 0),
                                                mirror_first)
                pads.append({"name": c["name"], "x_mm": r4(gx), "y_mm": r4(gy)})
            dev = max((math.hypot(p["x_mm"] - known[p["name"]][0],
                                  p["y_mm"] - known[p["name"]][1])
                       for p in pads if p["name"] in known), default=0.0)
            if best is None or dev < best[1] - 1e-9:
                best = (pads, dev, mirror_first)
        return best

    def gather_board(self) -> tuple[dict, dict]:
        """Returns (brd_export, stack_export) — one editor pass for both."""
        self.ensure_board()
        board_rows = self._read("electronics.Board")
        if not board_rows:
            raise CaptureError("no board readable")
        board = board_rows[0]
        elements = self._read("electronics.Element")
        packages = self._by_id(self._read("electronics.Package"))
        contacts = self._read("electronics.Contact")
        contactrefs = self._read("electronics.ContactRef")
        smds = self._read("electronics.Smd")
        tht_pads = self._read("electronics.Pad")
        signals = self._read("electronics.Signal")
        wires = self._read("electronics.Wire")
        vias = self._read("electronics.Via")
        pours = self._read("electronics.PolyPour")
        layers = self._read("electronics.Layer")
        holes = self._read("electronics.Hole")

        layer_by_num = {l["number"]: l for l in layers}

        def copper(num: int) -> bool:
            return is_copper_layer(num, layer_by_num.get(num, {}).get("name", ""))

        # -- pad instances (global coords, resolved signal) --
        inst_pads = {}
        for row in smds:
            inst_pads[row["object_id"]] = row
        for row in tht_pads:
            inst_pads[row["object_id"]] = row

        contacts_by_pkg: dict[int, list[dict]] = {}
        for c in contacts:
            contacts_by_pkg.setdefault(c.get("package_object_id", 0), []).append(c)

        crefs_by_element: dict[int, list[dict]] = {}
        for cr in contactrefs:
            crefs_by_element.setdefault(cr.get("element_object_id", 0), []).append(cr)

        # -- components with pads --
        # Canonical pad list = the package's contacts transformed by the
        # element placement (covers unconnected pads — gap 6). Where the pad
        # is connected, cross-check against the Smd/Pad global row.
        components = []
        max_pad_dev = 0.0
        rotate_first = []
        for el in elements:
            pkg = packages.get(el.get("package_object_id", 0), {})
            known = {}
            for cr in crefs_by_element.get(el["object_id"], []):
                ref_pad = inst_pads.get(cr.get("contact_object_id", 0))
                if ref_pad and ref_pad.get("name"):
                    known[ref_pad["name"]] = (ref_pad["x"], ref_pad["y"])
            pads_out, dev, mirror_first = self.place_pads(
                el, contacts_by_pkg.get(el.get("package_object_id", 0), []), known)
            max_pad_dev = max(max_pad_dev, dev)
            if not mirror_first:
                rotate_first.append(el["name"])
            components.append({
                "ref": el["name"],
                "package": pkg.get("name", ""),
                "value": el.get("value", ""),
                "x_mm": r4(el["x"]),
                "y_mm": r4(el["y"]),
                "rotation": round(el.get("angle", 0.0), 1),
                "side": "bottom" if el.get("mirror") else "top",
                "pads": pads_out,
            })
            # Element.populate follows the active assembly variant; locked
            # parts refuse moves (row fields since 2707.1.23).
            if "populate" in el:
                components[-1]["populate"] = bool(el["populate"])
            if "locked" in el:
                components[-1]["locked"] = bool(el["locked"])
        if rotate_first:
            print(f"note: pads of {len(rotate_first)} bottom-side part(s) "
                  f"({', '.join(rotate_first[:8])}{', ...' if len(rotate_first) > 8 else ''}) "
                  "placed rotate-then-mirror, which matches Fusion's own pad "
                  "positions (issue #42)", file=sys.stderr)
        if max_pad_dev > 0.01:
            print(f"WARNING: pad transform deviates from Smd/Pad global rows by "
                  f"up to {max_pad_dev:.4f} mm — investigate before trusting pads",
                  file=sys.stderr)

        # -- board geometry --
        # The outline is layer-20 board-parented geometry: wires for
        # rectangular boards, circles for round ones (comet is a circle).
        circles = self._read("electronics.Circle")
        xs, ys = [], []
        for w in wires:
            if w.get("layer") == 20 and w.get("board_object_id"):
                xs += [w["x1"], w["x2"]]
                ys += [w["y1"], w["y2"]]
        for c in circles:
            if c.get("layer") == 20 and c.get("board_object_id"):
                r = c.get("radius", 0)
                xs += [c["x"] - r, c["x"] + r]
                ys += [c["y"] - r, c["y"] + r]
        if xs:
            x1, y1, x2, y2 = min(xs), min(ys), max(xs), max(ys)
        else:
            x1 = y1 = x2 = y2 = 0.0
            print("WARNING: no layer-20 board outline geometry found — "
                  "board.area is zeroed and edge distances are meaningless",
                  file=sys.stderr)
        area = {"width_mm": r4(x2 - x1), "height_mm": r4(y2 - y1),
                "x1_mm": r4(x1), "y1_mm": r4(y1), "x2_mm": r4(x2), "y2_mm": r4(y2)}

        signal_by_id = self._by_id(signals)
        layers_used = [{"number": l["number"], "name": l["name"]}
                       for l in layers if l.get("used")]
        layer_count = sum(1 for l in layers
                          if l.get("used") and is_copper_layer(l["number"], l["name"]))

        # B.holes() in the ULP sees board-parented holes only; the MCP read
        # also returns footprint-definition holes in package space — exclude.
        holes_out = [{"x_mm": r4(h["x"]), "y_mm": r4(h["y"]),
                      "drill_mm": r4(h.get("drill", 0))}
                     for h in holes if h.get("board_object_id")]

        # Pours, with every setting Fusion returns and the outline as drawn
        # (issue #37). The poured fill itself is not readable: it is computed
        # by Fusion's ratsnest, and only shown in the renders when
        # fill_visible is true.
        outline_by_pour: dict[int, list[tuple]] = {}
        for w in wires:
            if w.get("poly_pour_object_id"):
                outline_by_pour.setdefault(w["poly_pour_object_id"], []).append(
                    (w["x1"], w["y1"], w["x2"], w["y2"]))
        polygons = []
        for pp in pours:
            if not pp.get("signal_object_id") or not copper(pp.get("layer", 0)):
                continue
            polygons.append({
                "signal": signal_by_id.get(pp["signal_object_id"], {}).get("name", ""),
                "layer": pp["layer"],
                "thermals": bool(pp.get("thermals")),
                "isolate_mm": r4(pp.get("isolate", 0)),
                "rank": pp.get("rank", 0),
                "width_mm": r4(pp.get("width", 0)),
                "spacing_mm": r4(pp.get("spacing", 0)),
                "thermal_width_mm": r4(pp.get("thermal_width", 0)),
                "orphans": bool(pp.get("orphans")),
                "hatched": bool(pp.get("hatched")),
                "fill_style": pp.get("fill_style"),
                "connection_style": pp.get("connection_style"),
                "fill_visible": bool(pp.get("fill_visible")),
                "outline_mm": chain_outline(outline_by_pour.get(pp.get("object_id"), [])),
            })

        # Every via: where it is, its net, size and layer span (issue #37).
        # diameter 0 means "from the design rules" (restring), not known here.
        vias_out = [{
            "signal": signal_by_id.get(v.get("signal_object_id", 0), {}).get("name", ""),
            "x_mm": r4(v["x"]), "y_mm": r4(v["y"]),
            "drill_mm": r4(v.get("drill", 0)),
            "diameter_mm": r4(v["diameter"]) if v.get("diameter") else None,
            "start_layer": v.get("start_layer"),
            "end_layer": v.get("end_layer"),
        } for v in vias]

        # -- signals with trace aggregates --
        wires_by_signal: dict[int, list[dict]] = {}
        for w in wires:
            sid = w.get("signal_object_id", 0)
            if sid:
                wires_by_signal.setdefault(sid, []).append(w)
        via_count_by_signal: dict[int, int] = {}
        for v in vias:
            sid = v.get("signal_object_id", 0)
            via_count_by_signal[sid] = via_count_by_signal.get(sid, 0) + 1

        # Pad copper per signal name and layer (None = every copper layer,
        # through-hole), to keep wire lying on its own pads out of the trace
        # aggregates (issue #36). An SMD's layer is 1 (top) or 16 (bottom);
        # Fusion's bottom copper may be numbered 304, so map 16 to the
        # bottom-most used copper layer.
        used_cu = sorted((l["number"] for l in layers
                          if l.get("used") and is_copper_layer(l["number"], l["name"])),
                         key=copper_rank)
        bottom_cu = used_cu[-1] if used_cu else 16
        pads_by_signal: dict[str, list[tuple]] = {}
        for row in smds:
            if row.get("signal") and row.get("dx") and row.get("dy"):
                lay = row.get("layer", 1)
                lay = bottom_cu if lay == 16 and 16 not in used_cu else lay
                pads_by_signal.setdefault(row["signal"], []).append(
                    (lay, ("rect", row["x"], row["y"], row["dx"], row["dy"],
                           row.get("angle", 0.0))))
        for row in tht_pads:
            if row.get("signal") and row.get("diameter"):
                pads_by_signal.setdefault(row["signal"], []).append(
                    (None, ("circle", row["x"], row["y"], row["diameter"] / 2)))

        signals_out = []
        for s in signals:
            name = s["name"]
            total = on_pad = 0.0
            min_w, max_w, seg_count = 99999.0, 0.0, 0
            min_all = 99999.0
            segs = []
            pad_shapes = pads_by_signal.get(name, [])
            for w in wires_by_signal.get(s["object_id"], []):
                if not copper(w.get("layer", 0)):
                    continue
                p0, p1 = (w["x1"], w["y1"]), (w["x2"], w["y2"])
                # Fusion's own length is right for arcs too; the chord is the
                # fallback. The on-pad share is taken along the chord.
                seg_len = w.get("length") or math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                frac = on_pad_fraction(p0, p1, [sh for lay, sh in pad_shapes
                                                if lay is None or lay == w["layer"]])
                total += seg_len * (1 - frac)
                on_pad += seg_len * frac
                width = w.get("width", 0)
                min_all = min(min_all, width)
                if frac < 0.999:          # some of it is trace, not pad
                    min_w = min(min_w, width)
                max_w = max(max_w, width)
                seg_count += 1
                seg = {"layer": w["layer"],
                       "x1_mm": r4(w["x1"]), "y1_mm": r4(w["y1"]),
                       "x2_mm": r4(w["x2"]), "y2_mm": r4(w["y2"]),
                       "width_mm": r4(width), "length_mm": r4(seg_len)}
                if frac > 0:
                    seg["on_pad_mm"] = r4(seg_len * frac)
                segs.append(seg)
            if seg_count == 0:
                min_w = 0.0
            elif min_w == 99999.0:        # every wire lies on pads
                min_w = min_all
            entry = {
                "name": name,
                "is_power": is_power_net(name),
                "is_ground": is_ground_net(name),
                "is_clock": is_clock_net(name),
                "trace_length_mm": r4(total),
                "on_pad_length_mm": r4(on_pad),
                "min_width_mm": r4(min_w),
                "max_width_mm": r4(max_w),
                "via_count": via_count_by_signal.get(s["object_id"], 0),
                "segment_count": seg_count,
            }
            # 2707.1.23 row fields. trace_length_mm above already follows arcs
            # (Wire.length) with the on-pad share removed (#36); the vias are
            # in board.vias[] (#37). fusion_total_length_mm is
            # Signal.totalLength: every wire of the signal plus the board
            # thickness per via.
            if isinstance(s.get("total_length"), (int, float)):
                entry["fusion_total_length_mm"] = r4(s["total_length"])
            if "air_wire_count" in s:
                entry["airwire_count"] = s["air_wire_count"]
            # Every net's copper segments (layer, ends, width, length): a
            # review checking where a power trace narrows needs them, not
            # only the min/max (clock, diff-pair and high-speed nets used to
            # be the only ones exported, so reviews read Fusion live).
            entry["trace_segments"] = segs
            signals_out.append(entry)

        # -- analysis --
        edge = []
        for el in elements:
            d = min(el["x"] - x1, x2 - el["x"], el["y"] - y1, y2 - el["y"])
            if d < 3.0:
                edge.append({"ref": el["name"], "min_distance_mm": r4(d)})

        element_by_id = self._by_id(elements)
        decap = []
        for s in signals:
            name = s["name"]
            if not is_power_net(name) or is_ground_net(name):
                continue
            ic_pins, cap_pins = [], []
            for cr in contactrefs:
                if cr.get("signal_object_id") != s["object_id"]:
                    continue
                el = element_by_id.get(cr.get("element_object_id", 0), {})
                pad = inst_pads.get(cr.get("contact_object_id", 0))
                ref = el.get("name", "")
                if not ref or pad is None:
                    continue
                row = (ref, pad.get("name", ""), pad["x"], pad["y"])
                kind = classify_component(ref, "")
                if kind == "IC":
                    ic_pins.append(row)
                elif kind == "capacitor":
                    cap_pins.append(row)
            for ic in ic_pins:
                best, best_d = None, 99999.0
                for cp in cap_pins:
                    d = math.hypot(ic[2] - cp[2], ic[3] - cp[3])
                    if d < best_d:
                        best, best_d = cp, d
                if best:
                    decap.append({
                        "ic_ref": ic[0], "ic_pin": ic[1],
                        "ic_pin_x_mm": r4(ic[2]), "ic_pin_y_mm": r4(ic[3]),
                        "cap_ref": best[0], "cap_pin": best[1],
                        "cap_pin_x_mm": r4(best[2]), "cap_pin_y_mm": r4(best[3]),
                        "distance_mm": round(best_d, 2), "net": name,
                    })

        ground_planes = [p["layer"] for p in polygons if is_ground_net(p["signal"])]

        brd = {
            "thomsonlint_version": VERSION,
            "export_date": self._now(),
            "mode": "board",
            "components": components,
            "board": {"area": area, "layers_used": layers_used,
                      "layer_count": layer_count, "holes": holes_out,
                      "polygons": polygons, "vias": vias_out},
            "signals": signals_out,
            "analysis": {
                "component_edge_distances": edge,
                "decoupling_proximity": decap,
                "ground_plane_layers": ground_planes,
            },
        }

        # -- stackup (same editor pass) --
        all_layers = [{"number": l["number"], "name": l["name"],
                       "used": bool(l.get("used")),
                       "is_copper": is_copper_layer(l["number"], l["name"]),
                       "visible": bool(l.get("visible"))} for l in layers]
        used_copper = sorted(
            (l for l in layers
             if l.get("used") and is_copper_layer(l["number"], l["name"])),
            key=lambda l: copper_rank(l["number"]))
        copper_stack = []
        for i, l in enumerate(used_copper):
            position = ("top" if i == 0 else
                        "bottom" if i == len(used_copper) - 1 else "inner")
            copper_stack.append({"index": i, "position": position,
                                 "layer_number": l["number"],
                                 "layer_name": l["name"]})
        stack = {
            "thomsonlint_version": VERSION,
            "export_date": self._now(),
            "mode": "stackup",
            "project": {
                "name": board.get("name", ""),
                "variant": "''",
            },
            "all_layers": all_layers,
            "copper_stack": copper_stack,
            "copper_layer_count": len(used_copper),
            "board_description": board.get("description", ""),
            "design_rule_note": ("Per-layer copper thickness and dielectric "
                                 "material are not exposed by the Fusion API "
                                 "(nor to ULPs: they live in the design rules). "
                                 "Copper weight can be given in copper.json in "
                                 "the export folder, or in exports/_shared/ for "
                                 "every design; see copper_weight_source."),
        }
        apply_board_supplement(brd, self.supplement("board"), board.get("name", ""))
        return brd, stack

    def gather_drc(self) -> dict | None:
        """Fusion's DRC results for the board, or None if this build can't say.

        Reads ``electronics.Error`` (board editor active). Rows reflect the
        last DRC run in Fusion — an empty list may just mean DRC wasn't run.
        Approved errors are kept (``state: "approved"``) so the reviewer can see
        what the designer already waived.
        """
        self.ensure_board()
        try:
            rows = self._read("electronics.Error")
        except (BridgeError, ValueError, KeyError):
            return None
        return self._drc_doc(rows)

    def _drc_doc(self, rows: list[dict], ran_at_capture: bool = False) -> dict:
        errors = [{
            "code": r.get("code"),
            "description": r.get("description", ""),
            "type": drc_type_name(r),
            "state": DRC_STATE.get(r.get("state"), r.get("state")),
            "layer": r.get("layer"),
            "x_mm": r4(r.get("x", 0.0)),
            "y_mm": r4(r.get("y", 0.0)),
            "signature": r.get("signature", ""),
        } for r in rows]
        # Board.checked (row field since 2707.1.23): false when the board is
        # opened and after any edit, true only right after a DRC run. Airwires
        # and most copper errors are live either way; the checks live DRC
        # skips (e.g. wire stubs) are only present when this is true.
        board = self._read("electronics.Board")
        checked = board[0].get("checked") if board and "checked" in board[0] else None
        now = self._now()   # read once: the two keys must never differ
        return {
            "version": VERSION,
            "export_date": now,
            "generated": now,   # pre-#25 name of export_date; kept for old readers
            "source": ("fusion electronics.Error (DRC run by this capture)"
                       if ran_at_capture else
                       "fusion electronics.Error (last DRC run in Fusion)"),
            "ran_at_capture": ran_at_capture,
            "results_current": checked,
            "error_count": len(errors),
            "active_count": sum(e["state"] == "active" for e in errors),
            "airwire_count": sum(e["type"] == "airwire" for e in errors),
            "errors": errors,
        }

    def run_drc(self) -> dict:
        """Run a full DRC in Fusion (opt-in, ``--run-drc``); returns what happened.

        ``Board.runDrc()`` with **no rules file** — a rules file would replace
        the board's own rules. Measured on 2707.1.23 (probe, eight runs, up to
        246 parts): 0.02-0.24 s, no dialog, ``isModified`` stays false,
        approved errors stay approved, pours are not refilled. The result
        records ``modified_by_drc`` so a build that behaves differently shows.
        """
        return fusion_scripts.run_script(
            self.bridge, fusion_scripts.run_drc_script(self._script_file("drc")),
            fusion_scripts.MARK_DRC)

    def gather_drc_fresh(self) -> dict | None:
        """``--run-drc``: run the DRC, then export the results it left.

        If the run is refused (latch, older build) the export falls back to
        the existing results and says so in ``drc_run``.
        """
        run = self.run_drc()
        ran = bool(run.get("available") and run.get("ran"))
        if not ran:
            print(f"warning: --run-drc did not run ({run.get('reason', 'unknown')}); "
                  "exporting Fusion's existing DRC results, if it has any", file=sys.stderr)
        self.ensure_board()
        try:
            rows = self._read("electronics.Error")
        except (BridgeError, ValueError, KeyError):
            return None
        doc = self._drc_doc(rows, ran_at_capture=ran)
        info = {"ran": ran}
        for key in ("reason", "seconds", "checked_before", "checked_after",
                    "error_count_before", "modified_by_drc", "pours",
                    "pours_unfilled", "fusion_build"):
            if key in run:
                info[key] = run[key]
        if run.get("modified_by_drc"):
            print("warning: running DRC marked these documents modified: "
                  + ", ".join(run["modified_by_drc"]), file=sys.stderr)
        doc["drc_run"] = info
        return doc

    def gather_erc(self, run: bool = False) -> dict | None:
        """Fusion's ERC results for the schematic, or None if unavailable.

        Reads ``Schematic.errors`` through a script (works from any tab of the
        design). ``run=True`` (``--run-erc``) first dispatches ``ERC;`` through
        ``executeCommands`` — there is no ``runErc()`` in the API. Without it
        the list is whatever the last ERC in Fusion left; ``results_current``
        (``Schematic.checked``) says whether that is still current.
        """
        res = fusion_scripts.run_script(
            self.bridge, fusion_scripts.erc_script(run, self._script_file("erc")),
            fusion_scripts.MARK_ERC)
        if not res.get("available") or "errors" not in res:
            if run:
                print(f"warning: --run-erc did not run "
                      f"({res.get('reason', 'unknown')})", file=sys.stderr)
            return None
        if run and not res.get("ran"):
            print(f"warning: --run-erc did not run ({res.get('reason', 'unknown')}); "
                  "exporting Fusion's existing ERC results", file=sys.stderr)
        if res.get("modified_by_erc"):
            print("warning: running ERC marked these documents modified: "
                  + ", ".join(res["modified_by_erc"]), file=sys.stderr)
        errors = [{
            "code": e.get("code"),
            "description": e.get("description", ""),
            "type": drc_type_name({"description": e.get("description", ""),
                                   "type": e.get("type")}),
            "state": DRC_STATE.get(e.get("state"), e.get("state")),
            "sheet": e.get("sheet"),
            "x_mm": r4(e.get("x_mm") or 0.0),
            "y_mm": r4(e.get("y_mm") or 0.0),
            # The message parameters (part, pin, net ... in an order that
            # depends on the error code). DRC errors have none.
            "details": [x for x in (e.get("s") or []) if x],
            "signature": e.get("signature", ""),
        } for e in res["errors"]]
        now = self._now()   # read once: the two keys must never differ
        doc = {
            "version": VERSION,
            "export_date": now,
            "generated": now,   # pre-#25 name of export_date; kept for old readers
            "source": ("fusion Schematic.errors (ERC run by this capture)"
                       if res.get("ran") else
                       "fusion Schematic.errors (last ERC run in Fusion)"),
            "ran_at_capture": bool(res.get("ran")),
            "results_current": res.get("checked_after"),
            "error_count": len(errors),
            "active_count": sum(e["state"] == "active" for e in errors),
            "errors": errors,
        }
        if run:
            doc["erc_run"] = {k: res[k] for k in ("ran", "reason", "seconds",
                                                  "checked_before", "modified_by_erc",
                                                  "command_status") if k in res}
        return doc

    # -- images ------------------------------------------------------------

    def images_schematic(self, prefix_local: str, dpi: int) -> list[str]:
        """Per-sheet PNGs. ``prefix_local`` is this process's path to the
        share; under WSL it must live under /mnt/<drive>."""
        self.ensure_schematic()
        sheets = self._read("electronics.Sheet")
        prefix_fusion = to_fusion_path(prefix_local).replace("\\", "/")
        # A no-op EDIT (opening the sheet that is already open) arms the
        # dialog latch; a real switch does not (isolated live 2026-08-28:
        # EDIT .S1 from the board -> clean; EDIT .S1 again -> latched).
        # 1-sheet designs therefore get no EDIT at all. For multi-sheet
        # designs the open sheet is unknowable (no activeSheet for electronics),
        # so if the user left sheet 2 open, "EDIT .S2" would be a no-op and
        # latch (PR #16 report). Hop to the board first: from there every
        # EDIT .S<n> is a real switch. Sheet 1 goes last so the session ends
        # on it.
        # Only the design's own sheets: rows with a module_object_id belong to
        # module (hierarchical block) definitions. Counting those made us
        # "EDIT .S2" / ".S3" on a 1-sheet design, which CREATES blank sheets and
        # marks the Design + Schematic as modified (issue #19; live-verified:
        # EDIT .S<n+1> adds a sheet and flips exactly those two documents).
        numbers = sorted({int(s["number"]) for s in sheets
                          if not s.get("module_object_id") and s.get("number")}) or [1]
        n = len(numbers)
        if n > 1:
            try:
                self.ensure_board()
            except (CaptureError, NoBoardError):
                pass  # schematic-only design: fall back to the old order
        order = [numbers[0]] if n == 1 else numbers[1:] + [numbers[0]]
        targets, cmds = [], []
        for i in order:
            local = f"{prefix_local}-img-sch-p{i}.png"
            targets.append(local)
            if os.path.exists(local):
                os.remove(local)  # steinmetz pattern: no overwrite prompt possible
            edit = "" if n == 1 else f"EDIT .S{i}; "
            cmds.append(f"{edit}WINDOW FIT; "
                        f"EXPORT IMAGE '{prefix_fusion}-img-sch-p{i}.png' {dpi};")
        self.wait_channel()
        self._dispatch(" ".join(cmds))
        return self._collect(targets)

    def images_board(self, prefix_local: str, dpi: int) -> list[str]:
        """Silk top/bottom + one PNG per in-use copper layer."""
        self.ensure_board()
        layers = self._read("electronics.Layer")
        wires = self._read("electronics.Wire")
        pours = self._read("electronics.PolyPour")
        smds = self._read("electronics.Smd")
        has_obj: set[int] = set()
        for w in wires:
            if w.get("signal_object_id"):
                has_obj.add(w["layer"])
        for p in pours:
            if p.get("signal_object_id"):
                has_obj.add(p["layer"])
        for s in smds:
            has_obj.add(s.get("layer", 0))

        prefix_fusion = to_fusion_path(prefix_local).replace("\\", "/")
        plan = [("-img-silk-top.png", "DISPLAY NONE 20 21 25 51;"),
                ("-img-silk-bot.png", "DISPLAY NONE 20 22 26 52;")]
        for l in layers:
            if not is_copper_layer(l["number"], l["name"]):
                continue
            if not (l.get("used") or l["number"] in has_obj):
                continue
            plan.append((f"-img-cu-L{l['number']}-{sanitize(l['name'])}.png",
                         f"DISPLAY NONE 20 17 18 19 21 22 39 40 41 42 {l['number']};"))

        targets, cmds = [], ["RATSNEST;"]
        for suffix, display in plan:
            local = prefix_local + suffix
            targets.append(local)
            if os.path.exists(local):
                os.remove(local)
            cmds.append(f"{display} WINDOW FIT; "
                        f"EXPORT IMAGE '{prefix_fusion}{suffix}' {dpi};")
        cmds.append("DISPLAY ALL;")
        self.wait_channel()
        self._dispatch(" ".join(cmds))
        return self._collect(targets)

    @staticmethod
    def _collect(targets: list[str], timeout: float = 60.0) -> list[str]:
        """Wait for the dispatched EXPORT IMAGEs to land; error on any miss."""
        deadline = time.time() + timeout
        pending = list(targets)
        while pending and time.time() < deadline:
            pending = [t for t in pending if not os.path.exists(t)]
            if pending:
                time.sleep(1.0)
        if pending:
            raise CaptureError(f"image(s) never appeared: {pending} — a mid-chain "
                               f"error modal may have eaten the rest of the chain")
        return targets


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def _write_json(doc: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2)
        f.write("\n")
    print(f"exported {path}")


def _design_name(exp: Exporter, board_side: bool) -> str:
    rows = exp._read("electronics.Board" if board_side else "electronics.Schematic",
                     {"pagination": {"limit": 1, "offset": 0}})
    if not rows:
        raise CaptureError("cannot determine design name — no design readable")
    return extract_base_name(rows[0].get("name", "design"))


def _out_dir(exp: Exporter, args, board_side: bool) -> Path:
    """Resolve the output folder once per run and archive the last run there.

    Default: ``exports/<design>/`` (one folder per design, so reviews of
    different designs never mix). ``--out`` overrides it verbatim.
    """
    if getattr(args, "_resolved_out", None) is None:
        name = _design_name(exp, board_side)
        key = args.design or design_key(name)
        out = Path(args.out) if args.out else Path(args.exports_root) / key
        out.mkdir(parents=True, exist_ok=True)
        if "brd" in args.archive_kinds and not getattr(args, "no_board", False):
            copper_configs(out)     # a bad copper.json stops here (#39)
        # The folder may hold another design with the same folder name; the
        # export about to be written says which one this is.
        writes = f"{name}-thomson-export-{'brd' if board_side else 'sch'}.json"
        others = lookalikes(out, key, writes)
        if others:
            print(f"warning: {_repo_rel(out) or out} also holds exports of "
                  f"{', '.join(sorted(others))}, which has the same folder name as this "
                  "design (or is its name from before it was renamed). They are left as "
                  "they are; move them to a folder of their own.", file=sys.stderr)
            unclear = keep_unclear(out, key, writes)
            if unclear:
                print("note: the findings and report in the folder may be either design's: "
                      f"copied to {_repo_rel(unclear) or unclear}, not cleared. If they are the other's, move "
                      "them along with its exports.", file=sys.stderr)
        kept = snapshot_run(out, key, require_exports=False, writes=writes)
        cleared = clear_generated(out, key, args.archive_kinds, writes)
        if kept and cleared:
            print(f"previous run kept in {_repo_rel(Path(kept).resolve()) or kept}; cleared {len(cleared)} of its "
                  "file(s) from the export folder")
        args._resolved_out = out
        args._key = key
        args._writes = writes
        args._written = []
    return args._resolved_out


def _record(args, path: Path, doc: dict, info_holder: dict) -> None:
    _write_json(doc, path)
    args._written.append((path, doc, info_holder))


def finalize_documents(exp: Exporter, args) -> None:
    """After the whole capture, record whether each document now has unsaved
    changes, rewrite the JSONs with it, and warn if the capture caused any."""
    written = getattr(args, "_written", [])
    if not written:
        return
    try:
        now = exp.unsaved_by_document()
    except BridgeError:
        return
    for path, doc, info in written:
        if not info.get("available"):
            continue
        after = now.get(info.get("name"))
        info["unsaved_changes_at_end"] = after
        if after and not info.get("unsaved_changes"):
            print(f"warning: '{info['name']}' had no unsaved changes before the "
                  "capture and has some now", file=sys.stderr)
        _write_json(doc, path)


def check_read_source(info: dict, row_name: str) -> None:
    """Warn when the rows being read are not the active document's.

    Fusion 2707.1.23: with an Electronics Design (.fprj) tab active and several
    designs open, ``fusion_mcp_electronics_read`` silently returns another
    open design's schematic. ``leave_design_document`` avoids the known case;
    this catches any other by comparing the active document's name ("comet
    sch") with the file the rows come from (".../comet sch.sch"). The result
    is recorded in the export as ``read_source_matches``.
    """
    if not info.get("available") or not info.get("name") or not row_name:
        return
    stem = _file_stem(row_name)
    info["read_source"] = stem
    info["read_source_matches"] = stem.lower() == _file_stem(info["name"]).lower()
    if not info["read_source_matches"]:
        print(f"WARNING: the active document is '{info['name']}' but Fusion's "
              f"read tool is returning '{stem}'. With several designs open and "
              "a design tab active, reads can come from the wrong design — "
              "activate this design's schematic tab and capture again.",
              file=sys.stderr)


def _note_build(info: dict, doc: dict) -> None:
    """Record the Fusion build in the document block (preview API: fields
    come and go between builds, so every export says which one wrote it)."""
    build = doc.get("supplement", {}).get("fusion_build")
    if build:
        info["fusion_build"] = build


def cmd_sch(exp: Exporter, args) -> None:
    exp.ensure_schematic()
    out = _out_dir(exp, args, board_side=False)
    info = exp.document_info()
    check_read_source(info, (exp._read("electronics.Schematic") or [{}])[0].get("name", ""))
    # ERC first, so the supplement's erc_checked describes this capture's run
    # (read afterwards, it said "not checked" beside an ERC export that had
    # just run: live 2026-12-02).
    erc = exp.gather_erc(run=getattr(args, "run_erc", False)) if exp.use_supplement else None
    doc = exp.gather_schematic()
    _note_build(info, doc)
    doc["project"]["document"] = info
    name = _design_name(exp, board_side=False)
    _record(args, out / f"{name}-thomson-export-sch.json", doc, info)
    if getattr(args, "run_erc", False) and not exp.use_supplement:
        print("warning: --run-erc does nothing with --no-supplement", file=sys.stderr)
    if erc is not None:
        _write_json(erc, out / f"{name}-thomson-export-erc.json")
        report_checks("ERC", erc)


COPPER_FILE = "copper.json"


def _strip_trailing_commas(text: str) -> tuple[str, list[int]]:
    """Remove commas that directly precede ``}`` or ``]`` (outside strings).
    Returns the new text and the 1-based line of each comma removed."""
    out, lines, i, n = [], [], 0, len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
            out.append(ch)
        elif ch == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                lines.append(text.count("\n", 0, i) + 1)
            else:
                out.append(ch)
        else:
            out.append(ch)
        i += 1
    return "".join(out), lines


def load_copper_config(folder: Path) -> dict | None:
    """Read and check the designer's ``copper.json`` (issues #36, #39).

    None when there is no file. A file that is not valid raises CaptureError
    naming the line and column, so the capture stops before anything is
    reviewed: a bad file used to be ignored with a warning nobody saw, and
    the review then assumed 1 oz. Trailing commas are accepted with a note.
    """
    path = folder / COPPER_FILE
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise CaptureError(f"{path}: not UTF-8 text ({exc}). Fix or remove it, "
                           "then capture again.") from exc
    try:
        cfg = json.loads(text)
    except json.JSONDecodeError as exc:
        relaxed, commas = _strip_trailing_commas(text)
        try:
            cfg = json.loads(relaxed) if commas else None
        except json.JSONDecodeError:
            cfg = None
        if cfg is None:
            raise CaptureError(
                f"{path} is not valid JSON: {exc.msg} at line {exc.lineno}, "
                f"column {exc.colno}. Expected e.g. "
                '{"default_oz": 1, "layers": {"Top": 2, "Bottom": 2}}. '
                "Fix it, then capture again.") from exc
        print(f"note: {path}: accepted trailing comma(s) on line(s) "
              f"{', '.join(map(str, commas))}", file=sys.stderr)
    problems = []
    if not isinstance(cfg, dict):
        problems.append("the top level must be an object { ... }")
    else:
        default = cfg.get("default_oz")
        if default is not None and not _is_oz(default):
            problems.append(f"default_oz must be a positive number, not {default!r}")
        layers = cfg.get("layers", {})
        if not isinstance(layers, dict):
            problems.append('"layers" must be an object, e.g. {"Top": 2}')
        else:
            problems += [f"layer {k!r}: copper weight must be a positive number, "
                         f"not {v!r}" for k, v in layers.items() if not _is_oz(v)]
    if problems:
        raise CaptureError(f"{path}: " + "; ".join(problems)
                           + ". Fix it, then capture again.")
    return cfg


def copper_configs(folder: Path) -> list[tuple[Path, dict]]:
    """The ``copper.json`` files that apply to an export folder, the design's
    own first, then ``exports/_shared/copper.json`` (issue #47)."""
    shared = shared_dir(folder)
    found = []
    for where in (folder, shared):
        cfg = load_copper_config(where) if where is not None else None
        if cfg is not None:
            found.append((where / COPPER_FILE, cfg))
    return found


def _copper_oz(cfg: dict, entry: dict):
    """A layer's weight in one ``copper.json``: by name, number, or default."""
    layers = cfg.get("layers") or {}
    return layers.get(entry["layer_name"],
                      layers.get(str(entry["layer_number"]), cfg.get("default_oz")))


def _is_oz(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0


def apply_copper_weights(stack: dict, folder: Path) -> None:
    """Give each copper_stack entry a ``copper_oz`` (issue #36).

    Fusion's API does not expose layer copper thickness, so it comes from a
    file the designer writes, ``copper.json``:
    ``{"default_oz": 1, "layers": {"Bottom": 2}}`` (layers by name or number).
    ``exports/_shared/copper.json`` serves every design; one in the export
    folder overrides it layer by layer (issue #47). The design's own file is
    asked first, its ``default_oz`` included; layers it says nothing about
    come from the shared one.
    Without it ``copper_oz`` is null and ``copper_weight_source`` says why.
    An invalid file raises CaptureError (``load_copper_config``).
    """
    configs = copper_configs(folder)
    own = folder / COPPER_FILE
    shared = shared_dir(folder)
    # A shared file may name layers only some boards have: no warning for it.
    layers_cfg = next((cfg.get("layers") or {} for path, cfg in configs if path == own), {})
    known = {e["layer_name"] for e in stack.get("copper_stack", [])} | {
        str(e["layer_number"]) for e in stack.get("copper_stack", [])}
    for name in layers_cfg:
        if name not in known:
            print(f"warning: {COPPER_FILE}: layer {name!r} is not a copper layer of "
                  f"this board (copper layers: {', '.join(sorted(known))})",
                  file=sys.stderr)
    used = []
    for entry in stack.get("copper_stack", []):
        entry["copper_oz"] = None
        for path, cfg in configs:
            oz = _copper_oz(cfg, entry)
            if oz is not None:
                entry["copper_oz"] = oz
                if path not in used:
                    used.append(path)
                break
    unset = [e["layer_name"] for e in stack.get("copper_stack", []) if e["copper_oz"] is None]
    for path, cfg in configs:
        stray = [k for k in cfg.get("layers") or {} if k not in known]
        if path != own and stray and unset:
            print(f"warning: {path}: no copper layer named {', '.join(map(repr, stray))} on "
                  f"this board, and no weight for {', '.join(unset)}", file=sys.stderr)
    names = {own: f"{COPPER_FILE} in the export folder"}
    sources = [names.get(path, f"exports/{SHARED}/{COPPER_FILE}")
               for path, _ in configs if path in used]
    if sources:
        stack["copper_weight_source"] = (
            " over ".join(sources) + " (designer-supplied)")
    elif configs:
        stack["copper_weight_source"] = (
            f"unknown: {COPPER_FILE} gives no weight for this board's copper layers")
    else:
        stack["copper_weight_source"] = (
            "unknown: the Fusion API does not expose layer copper thickness; "
            f"write {COPPER_FILE} in the export folder, "
            + (f"or exports/{SHARED}/{COPPER_FILE} for every design, " if shared else "")
            + 'e.g. {"default_oz": 1, "layers": {"Bottom": 2}}')


def cmd_brd(exp: Exporter, args) -> None:
    exp.ensure_board()
    out = _out_dir(exp, args, board_side=True)
    info = exp.document_info()
    check_read_source(info, (exp._read("electronics.Board") or [{}])[0].get("name", ""))
    # DRC first, for the same reason as ERC in cmd_sch: Board.checked turns
    # true only after the run, and the supplement reads it.
    drc = exp.gather_drc_fresh() if getattr(args, "run_drc", False) else exp.gather_drc()
    brd, stack = exp.gather_board()
    apply_copper_weights(stack, out)
    _note_build(info, brd)
    brd["document"] = info
    name = _design_name(exp, board_side=True)
    _record(args, out / f"{name}-thomson-export-brd.json", brd, info)
    _write_json(stack, out / f"{name}-thomson-export-stack.json")
    if drc is not None:
        _write_json(drc, out / f"{name}-thomson-export-drc.json")
        report_checks("DRC", drc)


def _image_prefix(exp: Exporter, args, board_side: bool) -> str:
    share = Path(args.share).expanduser() / "exports"
    share.mkdir(parents=True, exist_ok=True)
    return str(share / _design_name(exp, board_side))


def _copy_images(produced: list[str], out: Path) -> list[Path]:
    copied = []
    for src in produced:
        dst = out / Path(src).name
        if Path(src).resolve() != dst.resolve():
            dst.write_bytes(Path(src).read_bytes())
        print(f"image {dst} ({dst.stat().st_size} bytes)")
        copied.append(dst)
    previews = make_previews(copied, out)
    if previews:
        print(f"exported {len(previews)} preview image(s) to {out / 'preview'}")
    return copied


SKIPPED_BOARD = ("design has no board — board pass skipped (no board JSON, "
                 "stackup, DRC or board images); not creating one")


def cmd_images(exp: Exporter, args) -> None:
    exp.ensure_schematic()
    out = _out_dir(exp, args, board_side=False)
    produced = exp.images_schematic(_image_prefix(exp, args, False), args.sch_dpi)
    try:
        exp.ensure_board()
    except NoBoardError:
        print(SKIPPED_BOARD)
    else:
        produced += exp.images_board(_image_prefix(exp, args, True), args.brd_dpi)
    _copy_images(produced, out)


def cmd_all(exp: Exporter, args) -> None:
    cmd_sch(exp, args)
    if getattr(args, "no_board", False):
        # Schematic-only review (issue #30): no board pass, no board images.
        # The previous run's board files were archived and cleared like any
        # others, so a stale board can't be mistaken for this run's.
        out = _out_dir(exp, args, board_side=False)
        if not args.skip_images:
            exp.ensure_schematic()
            _copy_images(exp.images_schematic(_image_prefix(exp, args, False),
                                              args.sch_dpi), out)
        print("board pass skipped (--no-board)")
        return
    out = _out_dir(exp, args, board_side=False)
    if not args.skip_images:
        exp.ensure_schematic()
        sch_imgs = exp.images_schematic(_image_prefix(exp, args, False), args.sch_dpi)
    else:
        sch_imgs = []
    try:
        cmd_brd(exp, args)
        if not args.skip_images:
            brd_imgs = exp.images_board(_image_prefix(exp, args, True), args.brd_dpi)
            _copy_images(sch_imgs + brd_imgs, out)
    except NoBoardError:
        # Never left the schematic, so no EDIT .S1 at the end: a no-op EDIT
        # arms the dialog latch.
        print(SKIPPED_BOARD)
        if not args.skip_images:
            _copy_images(sch_imgs, out)
        return
    except (BridgeError, CaptureError):
        exp.back_to_schematic()
        raise
    exp.wait_channel()
    exp._dispatch("EDIT .S1;")  # leave the session on the schematic tab


ARCHIVE_KINDS = {
    "sch": ("sch", "review"),
    "brd": ("brd", "review"),
    "images": ("images", "review"),
    "all": ("sch", "brd", "images", "review"),
}


def build_args(argv: list[str] | None = None) -> argparse.Namespace:
    repo = Path(__file__).resolve().parent.parent
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--fusion-host", default=None)
    p.add_argument("--out", default=None,
                   help="directory for JSON files and copied images "
                        "(default: exports/<design>/)")
    p.add_argument("--design", default=None,
                   help="export folder name under exports/ (default: derived "
                        "from the design's name, minus a trailing sch/brd)")
    p.add_argument("--share", default=os.environ.get("THOMSONLINT_FUSION_SHARE",
                                                     DEFAULT_SHARE),
                   help="directory Fusion writes PNGs into (under WSL: a path "
                        f"under /mnt/<drive>; default: {DEFAULT_SHARE})")
    p.add_argument("--sch-dpi", type=int, default=300)
    p.add_argument("--brd-dpi", type=int, default=1200)
    p.add_argument("--skip-images", action="store_true",
                   help="'all' verb: JSON only")
    p.add_argument("--no-board", action="store_true",
                   help="'all' verb: schematic only, for a schematic review "
                        "(the previous board files are archived and cleared)")
    p.add_argument("--run-drc", action="store_true",
                   help="run a full DRC in Fusion (Board.runDrc(), never with a "
                        "rules file) before exporting its results; without "
                        "this the DRC export is whatever Fusion already has")
    p.add_argument("--run-erc", action="store_true",
                   help="run ERC in Fusion (the ERC; command) before exporting "
                        "its results")
    p.add_argument("--no-supplement", action="store_true",
                   help="row reads only: skip the read-only in-Fusion script "
                        "that adds pin maps, unconnected pins and airwire "
                        "end pads (Fusion 2707.1.23+)")
    p.add_argument("verb", choices=["sch", "brd", "images", "all"])
    args = p.parse_args(argv)
    args.exports_root = str(repo / "exports")
    kinds = ARCHIVE_KINDS[args.verb]
    if args.verb == "all" and args.skip_images:
        kinds = tuple(k for k in kinds if k != "images")
    args.archive_kinds = kinds
    return args


def run(args: argparse.Namespace) -> int:
    """Run a capture from ``build_args``. On success ``args._resolved_out`` is
    the export folder it wrote (``run_review.py`` reviews that folder)."""
    exp = Exporter(FusionBridge(host=args.fusion_host), share=args.share,
                   use_supplement=not args.no_supplement)
    try:
        exp.leave_design_document()
        {"sch": cmd_sch, "brd": cmd_brd, "images": cmd_images,
         "all": cmd_all}[args.verb](exp, args)
        finalize_documents(exp, args)
        out = getattr(args, "_resolved_out", None)
        if out is not None:
            kept = snapshot_run(out, args._key, writes=args._writes)
            if kept:
                print(f"copied this run to {_repo_rel(Path(kept).resolve()) or kept}")
    except NoBoardError:
        # brd verb on a schematic-only design
        print(SKIPPED_BOARD, file=sys.stderr)
        return 2
    except (BridgeError, CaptureError) as exc:
        print(exc, file=sys.stderr)
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    return run(build_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
