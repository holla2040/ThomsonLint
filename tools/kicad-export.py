#!/usr/bin/env python3
"""Export KiCad 9 / 10 schematic and board data for ThomsonLint AI design review.

Produces JSON files equivalent to the Fusion Electronics ULP export, but by
parsing KiCad S-expression files directly. No KiCad installation required.
Only uses Python standard library.

Usage:
    python tools/kicad-export.py <path-to-.kicad_pro> [--output <dir>]
"""

import argparse
import fnmatch
import json
import math
import os
import re
import sys
from collections import defaultdict
import time

VERSION = "1.0"


def export_date():
    """Local time in the format every export's ``export_date`` uses (issue #25;
    ``run_history.EXPORT_DATE_FMT``), e.g. ``11/30/2026 9:47 PM``."""
    return time.strftime("%m/%d/%Y %I:%M %p").lstrip("0").replace("/0", "/")

# ============================================================================
# S-Expression Parser
# ============================================================================

def tokenize(text):
    """Tokenize KiCad S-expression text into a flat list."""
    tokens = []
    i = 0
    n = len(text)
    while i < n:
        c = text[i]
        if c in ' \t\n\r':
            i += 1
        elif c == '(':
            tokens.append('(')
            i += 1
        elif c == ')':
            tokens.append(')')
            i += 1
        elif c == '"':
            # Quoted string
            j = i + 1
            parts = []
            while j < n:
                ch = text[j]
                if ch == '\\' and j + 1 < n:
                    parts.append(text[j + 1])
                    j += 2
                elif ch == '"':
                    break
                else:
                    parts.append(ch)
                    j += 1
            tokens.append(''.join(parts))
            i = j + 1
        else:
            # Unquoted atom
            j = i
            while j < n and text[j] not in ' \t\n\r()':
                j += 1
            tokens.append(text[i:j])
            i = j
    return tokens


def parse_sexpr(text):
    """Parse KiCad S-expression text into nested Python lists."""
    tokens = tokenize(text)
    idx = [0]

    def _parse():
        if idx[0] >= len(tokens):
            return None
        tok = tokens[idx[0]]
        if tok == '(':
            idx[0] += 1
            lst = []
            while idx[0] < len(tokens) and tokens[idx[0]] != ')':
                child = _parse()
                if child is not None:
                    lst.append(child)
            idx[0] += 1  # consume ')'
            return lst
        else:
            idx[0] += 1
            return tok

    results = []
    while idx[0] < len(tokens):
        r = _parse()
        if r is not None:
            results.append(r)
    return results[0] if len(results) == 1 else results


def find_all(node, tag):
    """Find all child lists whose first element equals tag."""
    if not isinstance(node, list):
        return []
    return [child for child in node if isinstance(child, list) and len(child) > 0 and child[0] == tag]


def find_one(node, tag):
    """Find the first child list whose first element equals tag."""
    if not isinstance(node, list):
        return None
    for child in node:
        if isinstance(child, list) and len(child) > 0 and child[0] == tag:
            return child
    return None


def get_property(node, name):
    """Get value of a (property "name" "value" ...) child."""
    for child in node:
        if isinstance(child, list) and len(child) >= 3 and child[0] == 'property' and child[1] == name:
            return child[2]
    return ""


def get_at(node):
    """Extract (at x y [rotation]) as (x, y, rotation) floats."""
    at = find_one(node, 'at')
    if at is None:
        return (0.0, 0.0, 0.0)
    x = _to_float(at[1]) if len(at) > 1 else 0.0
    y = _to_float(at[2]) if len(at) > 2 else 0.0
    rot = _to_float(at[3]) if len(at) > 3 else 0.0
    return (x, y, rot)


def get_start(node):
    """Extract (start x y) as (x, y) floats."""
    s = find_one(node, 'start')
    if s and len(s) >= 3:
        return (_to_float(s[1]), _to_float(s[2]))
    return None


def get_end(node):
    """Extract (end x y) as (x, y) floats."""
    e = find_one(node, 'end')
    if e and len(e) >= 3:
        return (_to_float(e[1]), _to_float(e[2]))
    return None


def _to_float(val):
    """Convert a string or numeric value to float safely."""
    try:
        return float(val)
    except (ValueError, TypeError):
        return 0.0


def _to_int(val):
    """Convert a string or numeric value to int safely."""
    try:
        return int(val)
    except (ValueError, TypeError):
        try:
            return int(float(val))
        except (ValueError, TypeError):
            return 0


def _is_int_token(tok):
    """True if tok is a bare integer literal like '0', '185', '-1'.

    Used to tell a KiCad 9 net ordinal (an integer) apart from a KiCad 10
    net name (an arbitrary string) inside a two-element (net ...) reference.
    Every S-expression atom reaches us as a string, so this is a syntactic
    check, not an isinstance check.
    """
    if not isinstance(tok, str) or not tok:
        return False
    body = tok[1:] if tok[0] in '+-' else tok
    return body.isdigit()


def _get_scalar(node, tag):
    """Get first scalar value after tag in a child list: (tag value) -> value."""
    child = find_one(node, tag)
    if child and len(child) >= 2:
        return child[1]
    return None


# ============================================================================
# Signal Classification Helpers (ported from fusion-electronics-export.ulp)
# ============================================================================

# Net names driven by schematic power symbols (#PWR...), filled by
# parse_schematic().  A power symbol makes a net a supply whatever its name.
POWER_SYMBOL_NETS = set()

# Rail names that encode the voltage with P as decimal point (V3P3, V1P8).
_RAIL_P_RE = re.compile(r'(^|[^A-Z0-9])V\d+P\d+')


def is_power_net(name):
    upper = name.upper()
    if name in POWER_SYMBOL_NETS or name.lstrip('/') in POWER_SYMBOL_NETS:
        return not is_ground_net(name)
    if _RAIL_P_RE.search(upper):
        return True
    # Substring patterns (matches inside larger names like VIN_RAW, +12V_OUT).
    for pat in ('VCC', 'VDD', 'VBUS', 'VIN', 'VOUT', 'VBAT', 'VSYS',
                'VPLUS', 'VAUX', 'VPP', 'VANALOG',
                '+3V', '+5V', '+12V', '+24V', '+14V', '+15V', '+28V', '+48V',
                '-5V', '-12V', '-15V',
                '3V3', '5V0', '1V8', '1V2', '2V5', '14V0', '48V0', 'POE', 'PWR'):
        if pat in upper:
            return True
    return False


def is_ground_net(name):
    upper = name.upper()
    if upper in ('GND', 'AGND', 'DGND', 'PGND', 'SGND'):
        return True
    if 'VSS' in upper or 'GND' in upper:
        return True
    return False


def is_clock_net(name):
    upper = name.upper()
    for pat in ('CLK', 'XTAL', 'SCK', 'SCLK', 'MCLK', 'BCLK', 'LRCK', 'OSC'):
        if pat in upper:
            return True
    return False


def is_diff_pair_member(name):
    """Returns 1 if positive, -1 if negative, 0 if not differential."""
    upper = name.upper()
    n = len(upper)
    if n >= 2:
        last2 = upper[-2:]
        if last2 == '_P': return 1
        if last2 == '_N': return -1
        if last2 == 'DP': return 1
        if last2 == 'DN': return -1
        if last2 == 'D+': return 1
        if last2 == 'D-': return -1
    if n >= 3:
        last3 = upper[-3:]
        if last3 == '_DP': return 1
        if last3 == '_DN': return -1
    return 0


def find_diff_partner(name):
    n = len(name)
    if n < 2:
        return ""
    last2 = name[-2:]
    ul2 = last2.upper()
    base = name[:-2]
    pairs = {'_P': '_N', '_N': '_P', 'DP': 'DN', 'DN': 'DP', 'D+': 'D-', 'D-': 'D+'}
    if ul2 in pairs:
        # Preserve original case pattern
        return base + pairs[ul2]
    return ""


def guess_voltage(name):
    """Best-effort voltage inference from net name.

    Only encodes voltages whose value is unambiguous from the name itself.
    Generic supply names (VCC, VDD, VPLUS, VIN_RAW, VAUX, etc.) intentionally
    return "" because their voltage depends on board context that the
    schematic doesn't carry -- callers should treat empty-string as
    "voltage not inferrable from net name" rather than "not a power net."
    """
    upper = name.upper()
    # Negative rails first (so '-5V' isn't shadowed by '5V' substring later).
    if '-5V' in upper: return "-5V"
    if '-12V' in upper: return "-12V"
    if '-15V' in upper: return "-15V"
    if _RAIL_P_RE.search(upper):
        m = re.search(r'V(\d+)P(\d+)', upper)
        return f"{int(m.group(1))}.{m.group(2)}V"
    # Numeric-encoded positive rails. Higher voltages are tested before lower
    # ones so that e.g. '+15V' isn't shadowed by the '5V' substring check.
    if '48V' in upper or 'POE' in upper: return "48V"
    if '28V' in upper: return "28V"   # aircraft 28V bus
    if '24V' in upper: return "24V"
    if '15V' in upper: return "15V"
    if '14V' in upper: return "14V"   # aircraft / 12V-nominal automotive bus
    if '12V' in upper: return "12V"
    if '3V3' in upper or '3.3' in upper or '+3V3' in upper: return "3.3V"
    if '5V0' in upper or '+5V' in upper or '5V' in upper: return "5V"
    if '1V8' in upper or '1.8' in upper: return "1.8V"
    if '1V2' in upper or '1.2' in upper: return "1.2V"
    if '2V5' in upper or '2.5' in upper: return "2.5V"
    # Standardized USB / battery rails.
    if 'VBUS' in upper: return "5V"
    if 'VBAT' in upper: return "3.7V"
    return ""


# Same table as fusion_export.py and fusion-electronics-export.ulp, plus the
# KiCad-only prefixes: change all three.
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
    "MH": "mounting_hole", "ANT": "antenna", "AE": "antenna",
    "LED": "LED", "TVS": "TVS", "FID": "fiducial",
}


def classify_component(ref, desc=""):
    """Type from the whole letter prefix of the reference (TP1 is no
    transformer, DBGSER no diode)."""
    if not ref:
        return "unknown"
    prefix = re.match(r"[A-Za-z]*", ref).group().upper()
    # Prefixes a description can't overrule
    if prefix in ("FB", "TP", "SW", "BT", "MH", "ANT", "AE", "FID"):
        return REF_TYPES[prefix]
    upper = desc.upper() if desc else ""
    for kw in ('MCU', 'MICROCONTROLLER', 'MODULE', 'FPGA', 'TRANSCEIVER'):
        if kw in upper:
            return "IC"
    if prefix == 'H' and ref[1:].isdigit(): return "mounting_hole"
    if prefix in REF_TYPES:
        return REF_TYPES[prefix]
    if prefix == 'DIODE' or (prefix[:1] == 'D' and len(prefix) <= 2):
        if 'LED' in upper: return "LED"
        if 'TVS' in upper or 'ESD' in upper: return "TVS"
        if 'ZENER' in upper: return "zener"
        return "diode"
    if len(prefix) == 2 and prefix[0] != 'S':       # SP1, SH1: no switch
        return REF_TYPES.get(prefix[0], "other")
    return "other"


def guess_diff_interface(name):
    upper = name.upper()
    for pat, iface in (('USB', 'USB'), ('ETH', 'Ethernet'), ('MDIO', 'Ethernet'),
                       ('HDMI', 'HDMI'), ('LVDS', 'LVDS'), ('CAN', 'CAN'),
                       ('RS485', 'RS-485'), ('RS-485', 'RS-485'),
                       ('PCIE', 'PCIe'), ('PCI', 'PCIe'),
                       ('SATA', 'SATA'), ('MIPI', 'MIPI')):
        if pat in upper:
            return iface
    return "unknown"


# KiCad pin electrical type string mapping
PIN_DIR_MAP = {
    'input': 'IN', 'output': 'OUT', 'bidirectional': 'IO',
    'tri_state': 'HIZ', 'passive': 'PAS', 'free': 'PAS',
    'unspecified': 'UNK', 'power_in': 'PWR', 'power_out': 'SUP',
    'open_collector': 'OC', 'open_emitter': 'OC', 'no_connect': 'NC',
}


# ============================================================================
# Project File Reader
# ============================================================================

NET_CLASS_PATTERNS = []  # [(pattern, class_name)] from the .kicad_pro


def net_class_for(net_name, net_class_map):
    """Net class of a net: explicit assignment first, then the first matching
    wildcard pattern (KiCad matches local nets with and without the leading
    sheet path '/'), else Default."""
    for key in (net_name, '/' + net_name):
        if key in net_class_map:
            return net_class_map[key]
    for pattern, cls in NET_CLASS_PATTERNS:
        if fnmatch.fnmatchcase(net_name, pattern) or fnmatch.fnmatchcase('/' + net_name, pattern):
            return cls
    return 'Default'


def read_kicad_project(pro_path):
    """Read .kicad_pro JSON file. Returns (net_class_map, net_classes, project_meta)."""
    with open(pro_path, 'r', encoding='utf-8') as f:
        data = json.load(f)

    net_settings = data.get('net_settings', {})

    # net class definitions
    net_classes = {}
    for cls in net_settings.get('classes', []):
        net_classes[cls['name']] = cls

    # net -> class name mapping
    net_class_map = {}
    for net_name, class_list in (net_settings.get('netclass_assignments') or {}).items():
        if class_list:
            net_class_map[net_name] = class_list[0]

    # Wildcard patterns (KiCad 7+): [{"netclass": ..., "pattern": ...}]
    NET_CLASS_PATTERNS.clear()
    for entry in net_settings.get('netclass_patterns') or []:
        if entry.get('netclass') and entry.get('pattern'):
            NET_CLASS_PATTERNS.append((entry['pattern'], entry['netclass']))

    # project metadata from text_variables
    meta = {}
    for key in ('text_variables',):
        if key in data:
            meta.update(data[key])

    return net_class_map, net_classes, meta


# ============================================================================
# Schematic Parser
# ============================================================================

def parse_schematic(sch_path, project_dir=None, project_name=""):
    """Parse KiCad schematic and all sub-sheets. Returns (components, lib_pin_types, sheet_count)."""
    components = []
    lib_pin_types = {}  # lib_id -> {pin_number: direction_string}
    visited_files = set()
    sheet_uuids = []  # All sheet UUIDs for counting

    def _parse_sheet(path, parent_uuid_path):
        norm = os.path.normcase(os.path.abspath(path))
        is_first_visit = norm not in visited_files
        visited_files.add(norm)

        if not os.path.isfile(path):
            print(f"  Warning: schematic file not found: {path}", file=sys.stderr)
            return

        print(f"  Parsing: {os.path.basename(path)}", file=sys.stderr)
        with open(path, 'r', encoding='utf-8') as f:
            text = f.read()
        sexpr = parse_sexpr(text)
        if not isinstance(sexpr, list) or not sexpr:
            return

        # Extract lib_symbols pin types (only on first visit of this file)
        if is_first_visit:
            lib_syms = find_one(sexpr, 'lib_symbols')
            if lib_syms:
                for sym in find_all(lib_syms, 'symbol'):
                    if len(sym) < 2:
                        continue
                    lib_id = sym[1]
                    if lib_id in lib_pin_types:
                        continue
                    pin_map = {}
                    _collect_pins(sym, pin_map)
                    if pin_map:
                        lib_pin_types[lib_id] = pin_map

        # Extract symbols (components) -- top-level (symbol ...) nodes, not inside lib_symbols
        for node in sexpr:
            if not isinstance(node, list) or not node or node[0] != 'symbol':
                continue
            lib_id_node = find_one(node, 'lib_id')
            if not lib_id_node or len(lib_id_node) < 2:
                continue
            lib_id = lib_id_node[1]

            on_board = _get_scalar(node, 'on_board')
            dnp = _get_scalar(node, 'dnp')

            # Get instances for reference designator resolution
            instances_node = find_one(node, 'instances')
            if instances_node:
                for proj in find_all(instances_node, 'project'):
                    if len(proj) < 2:
                        continue
                    pname = proj[1]
                    if project_name and pname != project_name:
                        continue
                    for path_node in find_all(proj, 'path'):
                        if len(path_node) < 2:
                            continue
                        ref_node = find_one(path_node, 'reference')
                        if not ref_node or len(ref_node) < 2:
                            continue
                        ref = ref_node[1]

                        # Skip power symbols, but remember the nets they drive
                        if ref.startswith('#'):
                            if ref.startswith('#PWR'):
                                pval = get_property(node, 'Value')
                                if pval:
                                    POWER_SYMBOL_NETS.add(pval)
                            continue
                        if on_board == 'no':
                            continue

                        # Avoid duplicate refs
                        unit_node = find_one(path_node, 'unit')
                        unit = _to_int(unit_node[1]) if unit_node and len(unit_node) > 1 else 1
                        if unit > 1:
                            continue  # Only emit unit 1 for multi-unit symbols

                        value = get_property(node, 'Value')
                        footprint = get_property(node, 'Footprint')
                        # Per symbol in KiCad, so always the placed part's own: no
                        # DESC_VAR or library headline to choose from (cf. Fusion).
                        description = get_property(node, 'Description')
                        populate = True
                        if dnp == 'yes':
                            populate = False

                        # Gather custom attributes
                        attrs = {}
                        standard_props = {'Reference', 'Value', 'Footprint', 'Datasheet',
                                          'Description', 'ki_keywords', 'ki_fp_filters'}
                        for child in node:
                            if isinstance(child, list) and len(child) >= 3 and child[0] == 'property':
                                pname_attr = child[1]
                                if pname_attr not in standard_props and not pname_attr.startswith('ki_'):
                                    pval = child[2]
                                    if pval:
                                        attrs[pname_attr] = pval

                        comp_type = classify_component(ref, description)
                        # Extract package from footprint or Package property
                        package = get_property(node, 'Package') or ""
                        if not package and footprint:
                            # e.g. "w_Passive:C_0603" -> "C_0603"
                            package = footprint.split(':')[-1] if ':' in footprint else footprint

                        components.append({
                            'ref': ref,
                            'value': value,
                            'package': package,
                            'device': lib_id.split(':')[-1] if ':' in lib_id else lib_id,
                            # Full library:symbol identifier so downstream
                            # code can look up pin electrical types in
                            # lib_pin_types (which is keyed by full lib_id).
                            'lib_id': lib_id,
                            'description': description,
                            'populate': populate,
                            'type': comp_type,
                            'attributes': attrs,
                        })

        # Discover and recurse into sub-sheets
        for sheet_node in find_all(sexpr, 'sheet'):
            sheet_file = get_property(sheet_node, 'Sheetfile')
            sheet_uuid_node = find_one(sheet_node, 'uuid')
            sheet_uuid = sheet_uuid_node[1] if sheet_uuid_node and len(sheet_uuid_node) > 1 else ""
            sheet_uuids.append(sheet_uuid)

            if sheet_file:
                sheet_path = os.path.join(os.path.dirname(path), sheet_file)
                new_path = parent_uuid_path + "/" + sheet_uuid
                _parse_sheet(sheet_path, new_path)

    # Get root UUID
    with open(sch_path, 'r', encoding='utf-8') as f:
        root_text = f.read()
    root_sexpr = parse_sexpr(root_text)
    root_uuid_node = find_one(root_sexpr, 'uuid') if isinstance(root_sexpr, list) else None
    root_uuid = root_uuid_node[1] if root_uuid_node and len(root_uuid_node) > 1 else ""

    _parse_sheet(sch_path, "/" + root_uuid)

    # Deduplicate by ref (multi-unit symbols may generate duplicates)
    seen_refs = set()
    unique_components = []
    for comp in components:
        if comp['ref'] not in seen_refs:
            seen_refs.add(comp['ref'])
            unique_components.append(comp)

    # Refine the reference-based class with the symbol's pin count: designs
    # outside the U-for-IC convention (e.g. D1 for a radio module) otherwise
    # miss every IC rule, and pinless symbols (PCB, logo) are not parts.
    for comp in unique_components:
        npins = len(lib_pin_types.get(comp['lib_id']) or {})
        if npins == 0 and comp['type'] in ('other', 'unknown', 'inductor', 'diode'):
            comp['type'] = 'non_electrical'
        elif npins >= 10 and comp['type'] in ('diode', 'inductor', 'other', 'unknown'):
            comp['type'] = 'IC'

    # Count sheets: root + sub-sheets
    sheet_count = 1 + len(sheet_uuids)

    return unique_components, lib_pin_types, sheet_count


def _collect_pins(sym_node, pin_map):
    """Recursively collect pin electrical types from a lib_symbol definition."""
    for child in sym_node:
        if not isinstance(child, list) or not child:
            continue
        if child[0] == 'pin' and len(child) >= 3:
            # (pin passive line (at ...) (length ...) (name "~" ...) (number "1" ...))
            elec_type = child[1]  # e.g. "passive", "input", "output", "power_in"
            num_node = find_one(child, 'number')
            if num_node and len(num_node) >= 2:
                pin_num = num_node[1]
                pin_map[pin_num] = PIN_DIR_MAP.get(elec_type, 'UNK')
        elif child[0] == 'symbol':
            # Sub-symbol (unit)
            _collect_pins(child, pin_map)


# ============================================================================
# Board Parser
# ============================================================================

def parse_board(pcb_path):
    """Parse KiCad PCB file. Returns dict with all board data."""
    print(f"  Parsing: {os.path.basename(pcb_path)}", file=sys.stderr)
    with open(pcb_path, 'r', encoding='utf-8') as f:
        text = f.read()
    sexpr = parse_sexpr(text)
    if not isinstance(sexpr, list) or not sexpr:
        return None

    nets, name_to_id = _extract_nets(sexpr)
    layers = _extract_layers(sexpr)
    result = {
        'layers': layers,
        'nets': nets,
        'footprints': _extract_footprints(sexpr, name_to_id, _copper_stack(layers)),
        'segments': _extract_segments(sexpr, name_to_id),
        'vias': _extract_vias(sexpr, name_to_id),
        'zones': _extract_zones(sexpr, name_to_id),
        'board_outline': _extract_board_outline(sexpr),
        'properties': _extract_board_properties(sexpr),
    }
    return result


def _extract_layers(sexpr):
    """Extract copper layers from (layers ...) block."""
    layers_node = find_one(sexpr, 'layers')
    if not layers_node:
        return []
    copper_layers = []
    for child in layers_node:
        if isinstance(child, list) and len(child) >= 3:
            layer_id = _to_int(child[0])
            layer_name = child[1]
            layer_type = child[2]
            if layer_type in ('signal', 'power', 'mixed'):
                copper_layers.append({'number': layer_id, 'name': layer_name, 'type': layer_type})
    return copper_layers


def _copper_stack(layers):
    """Copper layer names from top to bottom: F.Cu, In1.Cu ... InN.Cu, B.Cu.
    (KiCad 9+ numbers B.Cu 2, so the layer number is not the stack order.)"""
    names = [l['name'] for l in layers or []] or ['F.Cu', 'B.Cu']
    inner = sorted((n for n in names if re.fullmatch(r'In\d+\.Cu', n)), key=lambda n: int(n[2:-3]))
    return [n for n in ('F.Cu',) if n in names] + inner + [n for n in ('B.Cu',) if n in names]


def _expand_layers(names, copper):
    """Expand KiCad layer wildcards against the copper stack: '*.Cu' -> every
    copper layer, '*In.Cu' -> the inner ones, 'F&B.Cu' -> F.Cu and B.Cu,
    '*.Mask'/'*.Paste' -> front and back.  Copper layers come first, top to
    bottom, then the technical layers in file order."""
    cu, other = set(), []
    for n in names:
        if n == '*.Cu':
            cu.update(copper)
        elif n == '*In.Cu':
            cu.update(c for c in copper if c not in ('F.Cu', 'B.Cu'))
        elif n == 'F&B.Cu':
            cu.update(c for c in ('F.Cu', 'B.Cu') if c in copper)
        elif n.endswith('.Cu'):
            cu.add(n)
        elif n.startswith('*.') or n.startswith('F&B.'):
            suffix = n.split('.', 1)[1]
            other += ['F.' + suffix, 'B.' + suffix]
        else:
            other.append(n)
    return [c for c in copper if c in cu] + sorted(cu - set(copper)) + \
        [o for i, o in enumerate(other) if o not in other[:i]]


def _via_copper(via, copper):
    """Copper layers a via spans: every layer between its two end layers."""
    ends = [copper.index(l) for l in via['layers'] if l in copper]
    if not ends:
        return set(copper) if '*.Cu' in via['layers'] else set()
    return set(copper[min(ends):max(ends) + 1])


# KiCad's escapes in a .kicad_pcb's net names (EscapeString): "/VPP/MCLR" is
# saved as "/VPP{slash}MCLR". The schematic's netlist, the ERC / DRC text and
# the project's net-class patterns use the plain name, so the board export
# does too. An unknown {token} stays as it is.
_NET_ESCAPES = {'slash': '/', 'backslash': '\\', 'lt': '<', 'gt': '>', 'colon': ':',
                'dblquote': '"', 'quote': "'", 'tab': '\t', 'return': '\n'}


def unescape_net(name):
    """A board-file net name as KiCad shows it: ``{slash}`` -> ``/`` etc."""
    if not name or '{' not in name:
        return name
    return re.sub(r'\{(\w+)\}', lambda m: _NET_ESCAPES.get(m.group(1), m.group(0)), name)


def _resolve_net(net_node, name_to_id):
    """Return (net_id, net_name) handling KiCad 9 and KiCad 10 formats.

    KiCad 9: pads carry (net N "Name") -- explicit integer ordinal + name;
        tracks, vias and zones carry the ordinal alone as (net N).
    KiCad 10: pads/tracks/vias/zones all carry (net "Name") only -- the
        integer ordinal is gone, so we look the id up in the synthesized
        name_to_id map produced by _extract_nets.
    """
    if not net_node or len(net_node) < 2:
        return 0, ""
    # KiCad 9 pad: 3 elements (net id "name") with int id and string name.
    if len(net_node) >= 3 and isinstance(net_node[2], str):
        net_id = _to_int(net_node[1])
        if net_id is not None:
            return net_id, unescape_net(net_node[2])
    # KiCad 9 track/via/zone: 2 elements (net <ordinal>) -- a bare integer id.
    # This MUST be checked before the KiCad 10 name branch: every S-expression
    # atom reaches us as a string, so an ordinal like "185" would otherwise be
    # mistaken for a net *name*, miss the name_to_id lookup, and collapse to
    # net_id 0 -- zeroing every per-net trace statistic on KiCad 9 boards.
    if _is_int_token(net_node[1]):
        return _to_int(net_node[1]), ""
    # KiCad 10: 2 elements (net "name").
    if isinstance(net_node[1], str):
        name = unescape_net(net_node[1])
        return name_to_id.get(name, 0), name
    return 0, ""


def _extract_nets(sexpr):
    """Extract net definitions.  Returns (nets_by_id, name_to_id).

    KiCad 9 (.kicad_pcb version 20241229): top-level (net N "name") blocks
        give the canonical id<->name map.
    KiCad 10 (version 20260206): no top-level (net N "name") -- net names
        only appear inline as (net "name") inside pads/segments/vias/zones.
        We synthesize sequential ids (starting at 1) by discovery order so
        downstream code keeps working unchanged.
    """
    nets = {}
    name_to_id = {}

    # KiCad 9 path -- look for top-level (net <int> "name").
    for child in sexpr:
        if (isinstance(child, list) and len(child) >= 3 and child[0] == 'net'
                and isinstance(child[2], str)):
            net_id = _to_int(child[1])
            if net_id is not None:
                net_name = unescape_net(child[2])
                nets[net_id] = net_name
                if net_name:
                    name_to_id[net_name] = net_id

    if nets:
        return nets, name_to_id

    # KiCad 10 path -- walk the tree for inline (net "name") refs.
    next_id = [1]   # box for closure mutation

    def _walk(node):
        if not isinstance(node, list):
            return
        if (len(node) == 2 and node[0] == 'net' and isinstance(node[1], str)):
            name = unescape_net(node[1])
            if name and name not in name_to_id:
                name_to_id[name] = next_id[0]
                nets[next_id[0]] = name
                next_id[0] += 1
            return
        for child in node:
            _walk(child)

    _walk(sexpr)
    # Match KiCad's convention: id 0 is the unconnected/no-net.
    if 0 not in nets:
        nets[0] = ""
    return nets, name_to_id


def _extract_footprints(sexpr, name_to_id=None, copper=None):
    """Extract footprint data including pad positions and layers.  copper is
    the board's copper stack (see _copper_stack) used to expand '*.Cu'."""
    copper = copper or ['F.Cu', 'B.Cu']
    footprints = []
    for node in sexpr:
        if not isinstance(node, list) or not node or node[0] != 'footprint':
            continue
        fp_lib = node[1] if len(node) > 1 else ""
        layer_node = find_one(node, 'layer')
        fp_layer = layer_node[1] if layer_node and len(layer_node) > 1 else "F.Cu"
        x, y, rot = get_at(node)

        ref = get_property(node, 'Reference')
        value = get_property(node, 'Value')
        desc = get_property(node, 'Description')

        # Determine side
        side = "bottom" if "B.Cu" in fp_layer else "top"

        # Extract pads
        pads = []
        for pad_node in find_all(node, 'pad'):
            if len(pad_node) < 4:
                continue
            pad_name = pad_node[1]
            pad_type = pad_node[2]  # smd, thru_hole, np_thru_hole, connect

            pad_shape = pad_node[3]  # rect, roundrect, circle, oval, trapezoid, custom
            # Pad angle in the file is absolute (footprint rotation included).
            pad_x, pad_y, pad_rot = get_at(pad_node)
            size_node = find_one(pad_node, 'size')
            pad_w = _to_float(size_node[1]) if size_node and len(size_node) > 2 else 0.0
            pad_h = _to_float(size_node[2]) if size_node and len(size_node) > 2 else 0.0

            # Get net assignment (handles both KiCad 9 and KiCad 10 formats).
            pad_net_node = find_one(pad_node, 'net')
            pad_net_id, pad_net_name = _resolve_net(pad_net_node, name_to_id or {})

            # Get drill size for THT pads: (drill 1) or (drill oval 1.2 0.8)
            drill = 0.0
            drill_node = find_one(pad_node, 'drill')
            if drill_node and len(drill_node) >= 2:
                drill = _to_float(drill_node[2] if drill_node[1] == 'oval' and len(drill_node) > 2
                                  else drill_node[1])

            # Compute absolute pad position
            abs_x, abs_y = _pad_absolute_position(x, y, rot, fp_layer, pad_x, pad_y)

            # Layers as stored (a flipped footprint's pads already say B.*);
            # wildcards such as '*.Cu' of a THT pad expanded to the stack.
            layers_node = find_one(pad_node, 'layers')
            pad_layers = _expand_layers(layers_node[1:] if layers_node else [], copper)
            # Bare NPTH hole: the pad is no larger than the drill in either
            # axis (a slot is (drill oval <x> <y>)), so it has no copper.
            drill_y = drill
            if (drill_node and len(drill_node) > 3 and drill_node[1] == 'oval'
                    and not isinstance(drill_node[3], list)):
                drill_y = _to_float(drill_node[3])
            if pad_type == 'np_thru_hole' and pad_w <= drill and pad_h <= drill_y:
                pad_layers = [l for l in pad_layers if not l.endswith('.Cu')]
            rratio = _get_scalar(pad_node, 'roundrect_rratio')

            pads.append({
                'name': pad_name,
                'type': pad_type,
                'x_mm': round(abs_x, 4),
                'y_mm': round(abs_y, 4),
                'net_id': pad_net_id,
                'net_name': pad_net_name,
                'drill': drill,
                'shape': pad_shape,
                'size_mm': [round(pad_w, 4), round(pad_h, 4)],
                'angle': round(pad_rot, 1),
                'layers': pad_layers,
                'rratio': _to_float(rratio) if rratio is not None else 0.25,
                'corners': _pad_corners(abs_x, abs_y, pad_w, pad_h, pad_rot),
            })

        # Package name from lib footprint
        package = fp_lib.split(':')[-1] if ':' in fp_lib else fp_lib

        footprints.append({
            'ref': ref,
            'package': package,
            'value': value,
            'description': desc,
            'x_mm': round(x, 4),
            'y_mm': round(y, 4),
            'rotation': round(rot, 1),
            'side': side,
            'pads': pads,
        })
    return footprints


def _pad_absolute_position(fp_x, fp_y, fp_rot, fp_layer, pad_rx, pad_ry):
    """Compute absolute board position of a pad given footprint transform.

    KiCad's board Y axis points down and footprint rotation is counter-
    clockwise as seen on screen, so the rotation matrix is the transpose of
    the usual Y-up form.  Back-side footprints need no extra mirroring:
    KiCad stores the pad offsets of a flipped footprint already mirrored.
    fp_layer is kept for API compatibility.
    """
    rad = math.radians(fp_rot)
    cos_r = math.cos(rad)
    sin_r = math.sin(rad)
    abs_x = fp_x + pad_rx * cos_r + pad_ry * sin_r
    abs_y = fp_y - pad_rx * sin_r + pad_ry * cos_r
    return abs_x, abs_y


def _pad_corners(cx, cy, w, h, angle):
    """Corners of the pad's bounding rectangle in board coordinates (same
    rotation sense as _pad_absolute_position).  Round and oval pads are
    treated as their rectangle -- conservative for edge distances."""
    rad = math.radians(angle)
    c, s = math.cos(rad), math.sin(rad)
    out = []
    for dx, dy in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2)):
        out.append((cx + dx * c + dy * s, cy - dx * s + dy * c))
    return out


def _segments_cross(p1, p2, q1, q2):
    """True if segments p1-p2 and q1-q2 intersect (touching counts)."""
    def orient(a, b, c):
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return 0 if abs(v) < 1e-12 else (1 if v > 0 else -1)

    def on_seg(a, b, c):
        return (min(a[0], b[0]) - 1e-12 <= c[0] <= max(a[0], b[0]) + 1e-12
                and min(a[1], b[1]) - 1e-12 <= c[1] <= max(a[1], b[1]) + 1e-12)
    o1, o2 = orient(p1, p2, q1), orient(p1, p2, q2)
    o3, o4 = orient(q1, q2, p1), orient(q1, q2, p2)
    if o1 != o2 and o3 != o4:
        return True
    return ((o1 == 0 and on_seg(p1, p2, q1)) or (o2 == 0 and on_seg(p1, p2, q2))
            or (o3 == 0 and on_seg(q1, q2, p1)) or (o4 == 0 and on_seg(q1, q2, p2)))


def _segment_touches_quad(a, b, quad):
    """True if segment a-b crosses or lies inside the convex quadrilateral."""
    if any(_segments_cross(a, b, quad[i], quad[(i + 1) % 4]) for i in range(4)):
        return True
    # Fully inside: a is on the same side of every edge.
    signs = {((quad[(i + 1) % 4][0] - quad[i][0]) * (a[1] - quad[i][1])
              - (quad[(i + 1) % 4][1] - quad[i][1]) * (a[0] - quad[i][0])) > 0 for i in range(4)}
    return len(signs) == 1


def _point_segment_distance(p, a, b):
    ax, ay = a
    bx, by = b
    dx, dy = bx - ax, by - ay
    ll = dx * dx + dy * dy
    t = 0.0 if ll == 0 else max(0.0, min(1.0, ((p[0] - ax) * dx + (p[1] - ay) * dy) / ll))
    return math.hypot(p[0] - (ax + t * dx), p[1] - (ay + t * dy))


def _arc_circle(start, mid, end):
    """Centre, radius, start angle and signed sweep (radians) of the arc from
    start through mid to end, or None if the three points are collinear."""
    (x1, y1), (x2, y2), (x3, y3) = start, mid, end
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-9:
        return None
    ux = ((x1 ** 2 + y1 ** 2) * (y2 - y3) + (x2 ** 2 + y2 ** 2) * (y3 - y1) + (x3 ** 2 + y3 ** 2) * (y1 - y2)) / d
    uy = ((x1 ** 2 + y1 ** 2) * (x3 - x2) + (x2 ** 2 + y2 ** 2) * (x1 - x3) + (x3 ** 2 + y3 ** 2) * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    a1, a2, a3 = (math.atan2(y - uy, x - ux) for x, y in (start, mid, end))
    # sweep from a1 to a3 through a2
    sweep = (a3 - a1) % (2 * math.pi)
    if (a2 - a1) % (2 * math.pi) > sweep:
        sweep -= 2 * math.pi
    return ux, uy, r, a1, sweep


def _arc_points(start, mid, end, steps=16):
    """Polyline through a three-point arc (falls back to the 3 points if
    they are collinear)."""
    circle = _arc_circle(start, mid, end)
    if circle is None:
        return [start, mid, end]
    ux, uy, r, a1, sweep = circle
    return [(ux + r * math.cos(a1 + sweep * i / steps), uy + r * math.sin(a1 + sweep * i / steps))
            for i in range(steps + 1)]


def _arc_length(start, mid, end):
    """Length of the three-point arc along the curve (straight path through
    mid if the points are collinear)."""
    circle = _arc_circle(start, mid, end)
    if circle is None:
        return (math.hypot(mid[0] - start[0], mid[1] - start[1])
                + math.hypot(end[0] - mid[0], end[1] - mid[1]))
    return circle[2] * abs(circle[4])


def _extract_segments(sexpr, name_to_id=None):
    """Extract trace segments: straight (segment ...) and curved (arc ...)
    tracks.  An arc's length is measured along the curve through its mid
    point; arcs keep that point as 'mid'."""
    segments = []
    for node in sexpr:
        if not isinstance(node, list) or not node or node[0] not in ('segment', 'arc'):
            continue
        start = get_start(node)
        end = get_end(node)
        if not start or not end:
            continue
        mid = None
        if node[0] == 'arc':
            mid_node = find_one(node, 'mid')
            if mid_node and len(mid_node) >= 3:
                mid = (_to_float(mid_node[1]), _to_float(mid_node[2]))
        width_node = find_one(node, 'width')
        width = _to_float(width_node[1]) if width_node and len(width_node) > 1 else 0.25
        layer_node = find_one(node, 'layer')
        layer = layer_node[1] if layer_node and len(layer_node) > 1 else ""
        net_node = find_one(node, 'net')
        net_id, _ = _resolve_net(net_node, name_to_id or {})

        if mid:
            length = _arc_length(start, mid, end)
        else:
            length = math.sqrt((end[0] - start[0]) ** 2 + (end[1] - start[1]) ** 2)

        seg = {
            'start': start,
            'end': end,
            'width': width,
            'layer': layer,
            'net_id': net_id,
            'length': length,
        }
        if mid:
            seg['mid'] = mid
        segments.append(seg)
    return segments


def _extract_vias(sexpr, name_to_id=None):
    """Extract vias."""
    id_to_name = {i: n for n, i in (name_to_id or {}).items()}
    vias = []
    for node in sexpr:
        if not isinstance(node, list) or not node or node[0] != 'via':
            continue
        x, y, _ = get_at(node)
        size_node = find_one(node, 'size')
        size = _to_float(size_node[1]) if size_node and len(size_node) > 1 else 0.5
        drill_node = find_one(node, 'drill')
        drill = _to_float(drill_node[1]) if drill_node and len(drill_node) > 1 else 0.25
        net_node = find_one(node, 'net')
        net_id, net_name = _resolve_net(net_node, name_to_id or {})
        # KiCad 9 vias carry the ordinal alone, (net N): look the name up.
        net_name = net_name or id_to_name.get(net_id, '')
        layers_node = find_one(node, 'layers')
        layers = [layers_node[i] for i in range(1, len(layers_node))] if layers_node else []

        vias.append({
            'x_mm': round(x, 4),
            'y_mm': round(y, 4),
            'size': size,
            'drill': drill,
            'net_id': net_id,
            'net_name': net_name,
            'layers': layers,
        })
    return vias


def _extract_zones(sexpr, name_to_id=None):
    """Extract copper zones and rule areas (keepouts), including those owned
    by footprints (e.g. an antenna's keepout).  The outline is the zone's
    defined polygon, not the filled copper; KiCad stores it in board
    coordinates even inside footprints."""
    zones = []
    nodes = []
    for node in sexpr:
        if isinstance(node, list) and node and node[0] == 'zone':
            nodes.append((node, None))
        elif isinstance(node, list) and node and node[0] == 'footprint':
            ref = get_property(node, 'Reference')
            nodes.extend((z, ref) for z in find_all(node, 'zone'))
    for node, owner in nodes:
        net_node = find_one(node, 'net')
        net_id, resolved_name = _resolve_net(net_node, name_to_id or {})
        net_name_node = find_one(node, 'net_name')
        net_name = (unescape_net(net_name_node[1]) if net_name_node and len(net_name_node) > 1
                    else resolved_name)

        # Layer(s) - can be single (layer "X") or multiple (layers "X" "Y" ...)
        layer_node = find_one(node, 'layer')
        layers_node = find_one(node, 'layers')
        zone_layers = []
        if layers_node:
            zone_layers = [layers_node[i] for i in range(1, len(layers_node))]
        elif layer_node and len(layer_node) > 1:
            zone_layers = [layer_node[1]]

        outline = []
        poly = find_one(node, 'polygon')
        pts_node = find_one(poly, 'pts') if poly else None
        for p in (pts_node or [])[1:]:
            if isinstance(p, list) and p and p[0] == 'xy' and len(p) >= 3:
                outline.append([round(_to_float(p[1]), 4), round(_to_float(p[2]), 4)])
            elif isinstance(p, list) and p and p[0] == 'arc':
                s, m, e = (find_one(p, k) for k in ('start', 'mid', 'end'))
                if s and m and e:
                    outline += [[round(x, 4), round(y, 4)] for x, y in _arc_points(
                        (_to_float(s[1]), _to_float(s[2])), (_to_float(m[1]), _to_float(m[2])),
                        (_to_float(e[1]), _to_float(e[2])), steps=8)]
        name_node = find_one(node, 'name')
        keepout_node = find_one(node, 'keepout')
        zone = {
            'net_id': net_id,
            'net_name': net_name,
            'layers': zone_layers,
            'name': name_node[1] if name_node and len(name_node) > 1 else '',
            'outline_mm': outline,
        }
        if keepout_node:
            zone['keepout'] = {k[0]: k[1] for k in keepout_node[1:] if isinstance(k, list) and len(k) > 1}
        if owner:
            zone['footprint'] = owner
        zones.append(zone)
    return zones


def _extract_board_outline(sexpr):
    """Extract board outline from Edge.Cuts graphic elements.

    Besides the bounding box, 'segments' holds the outline (and cut-outs) as
    straight segments -- arcs and circles approximated by polylines -- so
    edge distances follow notches and rounded corners.
    """
    vertices = []
    segments = []

    def polyline(pts, closed=False):
        for a, b in zip(pts, pts[1:] + (pts[:1] if closed else [])):
            segments.append((a, b))

    for node in sexpr:
        if not isinstance(node, list) or not node:
            continue
        tag = node[0]
        layer_node = find_one(node, 'layer')
        layer = layer_node[1] if layer_node and len(layer_node) > 1 else ""
        if layer != 'Edge.Cuts':
            continue

        if tag == 'gr_rect':
            start = get_start(node)
            end = get_end(node)
            if start and end:
                vertices.extend([start, end])
                polyline([start, (end[0], start[1]), end, (start[0], end[1])], closed=True)
        elif tag == 'gr_line':
            start = get_start(node)
            end = get_end(node)
            if start:
                vertices.append(start)
            if end:
                vertices.append(end)
            if start and end:
                segments.append((start, end))
        elif tag == 'gr_circle':
            center = find_one(node, 'center')
            end_pt = get_end(node)
            if center and len(center) >= 3 and end_pt:
                cx, cy = _to_float(center[1]), _to_float(center[2])
                ex, ey = end_pt
                r = math.sqrt((ex - cx) ** 2 + (ey - cy) ** 2)
                vertices.extend([(cx - r, cy - r), (cx + r, cy + r)])
                polyline([(cx + r * math.cos(2 * math.pi * i / 32), cy + r * math.sin(2 * math.pi * i / 32))
                          for i in range(32)], closed=True)
        elif tag == 'gr_arc':
            start = get_start(node)
            mid = find_one(node, 'mid')
            end_pt = get_end(node)
            if start:
                vertices.append(start)
            if mid and len(mid) >= 3:
                vertices.append((_to_float(mid[1]), _to_float(mid[2])))
            if end_pt:
                vertices.append(end_pt)
            if start and end_pt and mid and len(mid) >= 3:
                polyline(_arc_points(start, (_to_float(mid[1]), _to_float(mid[2])), end_pt))
        elif tag == 'gr_poly':
            pts_node = find_one(node, 'pts')
            pts = [(_to_float(p[1]), _to_float(p[2])) for p in (pts_node or [])[1:]
                   if isinstance(p, list) and p and p[0] == 'xy' and len(p) >= 3]
            vertices.extend(pts)
            if len(pts) > 1:
                polyline(pts, closed=True)

    if not vertices:
        return None

    xs = [v[0] for v in vertices]
    ys = [v[1] for v in vertices]
    return {
        'x1': min(xs), 'y1': min(ys),
        'x2': max(xs), 'y2': max(ys),
        'width_mm': round(max(xs) - min(xs), 4),
        'height_mm': round(max(ys) - min(ys), 4),
        'segments': segments,
    }


def _extract_board_properties(sexpr):
    """Extract board-level properties (ProjectTitle, etc.)."""
    props = {}
    for node in sexpr:
        if isinstance(node, list) and len(node) >= 3 and node[0] == 'property':
            props[node[1]] = node[2]
    return props


# ============================================================================
# Analysis Computations
# ============================================================================

def compute_decoupling_proximity(footprints, ic_refs=None):
    """Compute pad-to-pad distances from IC power pins to nearest decoupling cap.

    ic_refs: refs classified as IC in the schematic; without it, the
    reference prefix decides (U, IC).
    """
    results = []
    # Build net -> pads lookup from footprint data
    net_ic_pads = defaultdict(list)   # net_name -> [(ref, pad_name, x, y)]
    net_cap_pads = defaultdict(list)

    for fp in footprints:
        ref = fp['ref']
        for pad in fp['pads']:
            net_name = pad['net_name']
            if not net_name or not is_power_net(net_name) or is_ground_net(net_name):
                continue
            if ref and (ref in ic_refs if ic_refs is not None
                        else classify_component(ref) == 'IC'):
                net_ic_pads[net_name].append((ref, pad['name'], pad['x_mm'], pad['y_mm']))
            elif ref and classify_component(ref) == 'capacitor':
                net_cap_pads[net_name].append((ref, pad['name'], pad['x_mm'], pad['y_mm']))

    for net_name in net_ic_pads:
        cap_pads = net_cap_pads.get(net_name, [])
        if not cap_pads:
            continue
        for ic_ref, ic_pin, ic_x, ic_y in net_ic_pads[net_name]:
            best_dist = 99999.0
            best_cap = None
            for cap_ref, cap_pin, cap_x, cap_y in cap_pads:
                d = math.sqrt((ic_x - cap_x) ** 2 + (ic_y - cap_y) ** 2)
                if d < best_dist:
                    best_dist = d
                    best_cap = (cap_ref, cap_pin, cap_x, cap_y)
            if best_cap:
                results.append({
                    'ic_ref': ic_ref, 'ic_pin': ic_pin,
                    'ic_pin_x_mm': round(ic_x, 4), 'ic_pin_y_mm': round(ic_y, 4),
                    'cap_ref': best_cap[0], 'cap_pin': best_cap[1],
                    'cap_pin_x_mm': round(best_cap[2], 4), 'cap_pin_y_mm': round(best_cap[3], 4),
                    'distance_mm': round(best_dist, 2),
                    'net': net_name,
                })
    return results


def compute_edge_distances(footprints, outline):
    """Find components within 3mm of the board edge.

    Measured from the copper of each pad (its bounding rectangle) to the
    nearest Edge.Cuts segment, so notches, rounded corners and cut-outs
    count; footprints without pads fall back to their origin.  A pad that
    overlaps the edge reports 0.
    """
    if not outline:
        return []
    segs = outline.get('segments') or []
    if not segs:   # bounding box only
        x1, y1, x2, y2 = outline['x1'], outline['y1'], outline['x2'], outline['y2']
        segs = [((x1, y1), (x2, y1)), ((x2, y1), (x2, y2)), ((x2, y2), (x1, y2)), ((x1, y2), (x1, y1))]
    results = []
    for fp in footprints:
        best, best_pad = None, None
        for pad in fp['pads'] or [{'name': None, 'corners': [(fp['x_mm'], fp['y_mm'])]}]:
            corners = pad.get('corners') or [(pad['x_mm'], pad['y_mm'])]
            for a, b in segs:
                # nearest of: pad corners to the segment, segment ends to the pad
                d = min(_point_segment_distance(p, a, b) for p in corners)
                if len(corners) == 4:
                    if _segment_touches_quad(a, b, corners):
                        d = 0.0  # the edge runs through the pad (overhang)
                    for q in (a, b):
                        d = min(d, min(_point_segment_distance(q, corners[i], corners[(i + 1) % 4])
                                       for i in range(4)))
                if best is None or d < best:
                    best, best_pad = d, pad['name']
        if best is not None and best < 3.0:
            entry = {'ref': fp['ref'], 'min_distance_mm': round(best, 4)}
            if best_pad is not None:
                entry['nearest_pad'] = best_pad
            results.append(entry)
    return results


def _hole_in_pad(pad, x, y, r):
    """True if a hole of radius r at (x, y) cuts into the pad's copper.
    Rectangle, rounded rectangle, circle and oval are exact; trapezoid and
    custom pads count as their size rectangle (for a custom pad that is the
    anchor only, so a hole in its drawn copper outside the anchor is missed)."""
    w, h = pad['size_mm']
    ox, oy = x - pad['x_mm'], y - pad['y_mm']
    if math.hypot(ox, oy) >= math.hypot(w, h) / 2 + r:
        return False
    rad = math.radians(pad['angle'])
    c, s = math.cos(rad), math.sin(rad)
    lx, ly = ox * c - oy * s, ox * s + oy * c   # inverse of _pad_corners
    if pad['shape'] in ('circle', 'oval'):
        cr = min(w, h) / 2
    elif pad['shape'] == 'roundrect':
        cr = pad.get('rratio', 0.25) * min(w, h)
    else:
        cr = 0.0
    # distance from the hole centre to a rounded rectangle (negative inside)
    qx, qy = abs(lx) - (w / 2 - cr), abs(ly) - (h / 2 - cr)
    dist = math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - cr
    return dist < r - 1e-6


def compute_vias_in_pads(footprints, vias, copper):
    """Via-in-pad: (footprint, pad, via) for every via whose drill hole lies
    wholly or partly in a pad's copper on a copper layer both share.  Such a
    hole wicks solder away from the joint unless the via is filled and
    capped.  Non-plated holes have no copper and are skipped."""
    via_cu = [(via, _via_copper(via, copper)) for via in vias]
    found = []
    for fp in footprints:
        for pad in fp['pads']:
            if pad['type'] == 'np_thru_hole':
                continue
            pad_cu = set(pad.get('layers', ()))
            reach = math.hypot(*pad['size_mm']) / 2
            for via, cu in via_cu:
                r = via['drill'] / 2
                if (abs(via['x_mm'] - pad['x_mm']) < reach + r and abs(via['y_mm'] - pad['y_mm']) < reach + r
                        and cu & pad_cu and _hole_in_pad(pad, via['x_mm'], via['y_mm'], r)):
                    found.append((fp, pad, via))
    return found


def compute_ground_plane_layers(zones):
    """Identify layers with ground zone fills."""
    layers = []
    seen = set()
    for zone in zones:
        if is_ground_net(zone['net_name']):
            for layer in zone['layers']:
                if layer not in seen:
                    seen.add(layer)
                    layers.append(layer)
    return layers


def compute_signal_stats(segments, vias, nets):
    """Compute per-signal trace statistics."""
    # Group by net
    seg_by_net = defaultdict(list)
    for seg in segments:
        seg_by_net[seg['net_id']].append(seg)

    via_by_net = defaultdict(int)
    for via in vias:
        via_by_net[via['net_id']] += 1

    signals = []
    for net_id, net_name in sorted(nets.items()):
        if net_id == 0 or not net_name:
            continue  # Skip unconnected net

        segs = seg_by_net.get(net_id, [])
        total_length = sum(s['length'] for s in segs)
        widths = [s['width'] for s in segs]
        min_w = min(widths) if widths else 0.0
        max_w = max(widths) if widths else 0.0
        via_count = via_by_net.get(net_id, 0)

        sig = {
            'name': net_name,
            'is_power': is_power_net(net_name),
            'is_ground': is_ground_net(net_name),
            'is_clock': is_clock_net(net_name),
            'trace_length_mm': round(total_length, 4),
            'min_width_mm': round(min_w, 4),
            'max_width_mm': round(max_w, 4),
            'via_count': via_count,
            'segment_count': len(segs),
        }

        # Every net's segments, as the Fusion capture writes them.
        if segs:
            sig['trace_segments'] = [
                {
                    'layer': s['layer'],
                    'x1_mm': round(s['start'][0], 4), 'y1_mm': round(s['start'][1], 4),
                    'x2_mm': round(s['end'][0], 4), 'y2_mm': round(s['end'][1], 4),
                    'width_mm': round(s['width'], 4),
                    'length_mm': round(s['length'], 4),
                    **({'mid_x_mm': round(s['mid'][0], 4), 'mid_y_mm': round(s['mid'][1], 4)}
                       if 'mid' in s else {}),
                }
                for s in segs
            ]

        signals.append(sig)
    return signals


# ============================================================================
# JSON Output Builders
# ============================================================================

# Parts whose pins carry no logic level (KiCad's standard symbols give
# antennas and mounting holes an "input" pin).
NON_SIGNAL_TYPES = ('mounting_hole', 'antenna', 'test_point', 'fiducial', 'non_electrical')


# Where the schematic export's nets came from (its ``nets_source``).
NETS_FROM_SCHEMATIC = "schematic netlist (kicad-cli sch export netlist)"
NETS_FROM_BOARD = "board file"
NETS_NONE = "none: no board, and the schematic netlist needs kicad-cli (tools/kicad_capture.py)"


def build_schematic_json(project_name, components, lib_pin_types, net_class_map,
                         net_classes, sheet_count, pcb_nets_data=None, nets_source=None):
    """Build schematic JSON structure. ``pcb_nets_data`` is
    ``{'nets': {id: name}, 'net_pins': {id: [(ref, pin, lib_id[, direction])]}}``,
    from the board or from the schematic's own netlist; a pin's direction,
    when given, wins over the symbol library's."""
    data = {
        'thomsonlint_version': VERSION,
        'export_date': export_date(),
        'mode': 'schematic',
        'project': {
            'name': project_name,
            'variant': '',
            'sheets_count': sheet_count,
        },
        'components': components,
        'nets_source': nets_source or (NETS_FROM_BOARD if pcb_nets_data else NETS_NONE),
    }

    # Nets from the schematic's netlist (a capture) or the board (this script alone)
    nets_list = []
    analysis = {
        'power_nets': [],
        'ground_nets': [],
        'differential_pairs': [],
        'clock_nets': [],
        'floating_inputs': [],
        'single_pin_nets': [],
    }

    if pcb_nets_data:
        net_names = pcb_nets_data['nets']
        net_pins = pcb_nets_data.get('net_pins', {})
        ref_type = {c['ref']: c['type'] for c in components}

        diff_seen = set()

        for net_id, net_name in sorted(net_names.items()):
            if net_id == 0 or not net_name:
                continue

            is_pwr = is_power_net(net_name)
            is_gnd = is_ground_net(net_name)
            is_clk = is_clock_net(net_name)
            diff_member = is_diff_pair_member(net_name)
            is_diff = diff_member != 0
            diff_partner = find_diff_partner(net_name) if is_diff else None
            volt_guess = guess_voltage(net_name) or None

            # Net class
            cls_name = net_class_for(net_name, net_class_map)
            # cls_info available in net_classes[cls_name] if needed

            # Pins on this net
            pins = net_pins.get(net_id, [])
            pin_list = []
            has_driver = False
            has_input = False
            has_power = False
            has_passive = False

            for ref, pad_name, lib_id, *given in pins:
                direction = given[0] if given else 'UNK'
                if not given and lib_id in lib_pin_types and pad_name in lib_pin_types[lib_id]:
                    direction = lib_pin_types[lib_id][pad_name]
                pin_list.append({'part': ref, 'pin': pad_name, 'direction': direction})
                if direction in ('OUT', 'IO'):
                    has_driver = True
                if direction in ('PWR', 'SUP'):
                    has_power = True
                if direction in ('PAS', 'UNK', 'OC', 'HIZ'):
                    # A passive (pull resistor, divider) or unknown pin may
                    # well define the level -- not provably floating.
                    has_passive = True
                if direction == 'IN' and ref_type.get(ref) not in NON_SIGNAL_TYPES:
                    has_input = True

            net_entry = {
                'name': net_name,
                'class': cls_name,
                'is_power': is_pwr,
                'is_ground': is_gnd,
                'is_clock': is_clk,
                'is_differential': is_diff,
                'diff_pair_partner': diff_partner,
                'voltage_guess': volt_guess,
                'pins': pin_list,
            }
            nets_list.append(net_entry)

            # Analysis tracking
            if is_pwr:
                analysis['power_nets'].append(net_name)
            if is_gnd:
                analysis['ground_nets'].append(net_name)
            if is_clk:
                analysis['clock_nets'].append(net_name)
            if diff_member == 1 and net_name not in diff_seen:
                diff_seen.add(net_name)
                analysis['differential_pairs'].append({
                    'positive': net_name,
                    'negative': diff_partner or '',
                    'interface': guess_diff_interface(net_name),
                })
            if len(pin_list) == 1:
                # KiCad names every unconnected pad's net "unconnected-(REF-PadN)";
                # those are intentional, not dangling nets.
                if not net_name.startswith('unconnected-('):
                    analysis['single_pin_nets'].append(net_name)
            if (has_input and not has_driver and not has_power and not has_passive
                    and not is_pwr and not is_gnd):
                for p in pin_list:
                    if p['direction'] == 'IN' and ref_type.get(p['part']) not in NON_SIGNAL_TYPES:
                        analysis['floating_inputs'].append({'part': p['part'], 'pin': p['pin']})

    data['nets'] = nets_list
    data['analysis'] = analysis
    return data


def build_board_json(board_data, ic_refs=None):
    """Build board JSON structure."""
    footprints = board_data['footprints']
    nets = board_data['nets']
    outline = board_data['board_outline']
    layers = board_data['layers']
    segments = board_data['segments']
    vias = board_data['vias']
    zones = board_data['zones']

    # Vias in pads, looked up from both sides
    vias_of_pad = defaultdict(list)   # id(pad) -> [via]
    pads_of_via = defaultdict(list)   # id(via) -> [{'ref', 'pad'}]
    for fp, pad, via in compute_vias_in_pads(footprints, vias, _copper_stack(layers)):
        vias_of_pad[id(pad)].append(via)
        pads_of_via[id(via)].append({'ref': fp['ref'], 'pad': pad['name']})

    # Components
    components = []
    for fp in footprints:
        pad_list = [{'name': p['name'], 'x_mm': p['x_mm'], 'y_mm': p['y_mm'], 'type': p['type'],
                     'shape': p['shape'], 'size_mm': p['size_mm'], 'angle': p['angle'],
                     'layers': p.get('layers', []),
                     **({'drill_mm': p['drill']} if p['drill'] else {}),
                     **({'vias_in_pad': [{'x_mm': v['x_mm'], 'y_mm': v['y_mm'], 'drill_mm': v['drill'],
                                          'net': v.get('net_name', '')} for v in vias_of_pad[id(p)]]}
                        if id(p) in vias_of_pad else {})}
                    for p in fp['pads']]
        components.append({
            'ref': fp['ref'],
            'package': fp['package'],
            'value': fp['value'],
            'x_mm': fp['x_mm'],
            'y_mm': fp['y_mm'],
            'rotation': fp['rotation'],
            'side': fp['side'],
            'pads': pad_list,
        })

    # Board info
    board_info = {
        'area': {
            'width_mm': outline['width_mm'] if outline else 0,
            'height_mm': outline['height_mm'] if outline else 0,
            'x1_mm': round(outline['x1'], 4) if outline else 0,
            'y1_mm': round(outline['y1'], 4) if outline else 0,
            'x2_mm': round(outline['x2'], 4) if outline else 0,
            'y2_mm': round(outline['y2'], 4) if outline else 0,
        },
        'layers_used': [{'number': l['number'], 'name': l['name']} for l in layers],
        'layer_count': len(layers),
        # Every drilled hole: vias, then plated and non-plated pad holes.
        'holes': (
            [{'kind': 'via', 'x_mm': v['x_mm'], 'y_mm': v['y_mm'], 'drill_mm': v['drill'],
              'size_mm': v['size'], 'net': v.get('net_name', ''), 'layers': v['layers'],
              **({'in_pad': pads_of_via[id(v)]} if id(v) in pads_of_via else {})} for v in vias]
            + [{'kind': 'npth' if p['type'] == 'np_thru_hole' else 'pth', 'ref': fp['ref'], 'pad': p['name'],
                'x_mm': p['x_mm'], 'y_mm': p['y_mm'], 'drill_mm': p['drill'], 'net': p['net_name']}
               for fp in footprints for p in fp['pads'] if p['drill']]),
        'polygons': [
            {'signal': z['net_name'], 'layers': z['layers'], 'name': z.get('name', ''),
             'outline_mm': z.get('outline_mm', []),
             **({'keepout': z['keepout']} if 'keepout' in z else {}),
             **({'footprint': z['footprint']} if 'footprint' in z else {})}
            for z in zones
        ],
    }

    # Signals
    signals = compute_signal_stats(segments, vias, nets)

    # Analysis
    analysis = {
        'component_edge_distances': compute_edge_distances(footprints, outline),
        'decoupling_proximity': compute_decoupling_proximity(footprints, ic_refs),
        'ground_plane_layers': compute_ground_plane_layers(zones),
    }

    data = {
        'thomsonlint_version': VERSION,
        'export_date': export_date(),
        'mode': 'board',
        'components': components,
        'board': board_info,
        'signals': signals,
        'analysis': analysis,
    }
    return data


# ============================================================================
# Build PCB net-to-pin mapping for schematic enrichment
# ============================================================================

def build_net_pin_mapping(board_data, sch_components):
    """Build net_id -> [(ref, pad_name, lib_id)] from PCB footprint pads."""
    # Map ref -> full lib_id (e.g. "Local:TURRET") from schematic components
    # so the pin_direction lookup in build_schematic_json -- which keys
    # lib_pin_types by full lib_id -- actually hits.  Older builds passed
    # comp['device'] (the short name), which never matched lib_pin_types
    # and left every pin's direction stuck on UNK.
    ref_to_lib = {}
    for comp in sch_components:
        ref_to_lib[comp['ref']] = comp.get('lib_id', comp.get('device', ''))

    net_pins = defaultdict(list)
    for fp in board_data['footprints']:
        ref = fp['ref']
        lib_id = ref_to_lib.get(ref, '')
        for pad in fp['pads']:
            if pad['net_id'] and pad['net_name']:
                net_pins[pad['net_id']].append((ref, pad['name'], lib_id))
    return net_pins


# ============================================================================
# CLI Entry Point
# ============================================================================

def design_key(name):
    """Folder name for a design under exports/: kicad_capture.design_key's
    rule. Everything but letters, digits, '-' and '_' becomes '_'."""
    return "".join(c if (c.isalnum() or c in "-_") else "_" for c in name) or "design"


def build_exports(pro_path, log=sys.stderr, sch_nets=None):
    """Parse a project and build its exports. Returns a dict: ``base_name``
    (the .kicad_pro's stem), ``sch`` and ``brd`` (the JSON documents, or None
    when the project has no schematic / board), and ``board_data`` (the parsed
    board, for callers that need more of it, e.g. ``kicad_capture.py``).

    ``sch_nets`` (``build_schematic_json``'s ``pcb_nets_data`` shape) are the
    schematic's own nets, from its netlist (``kicad_capture.py`` has kicad-cli
    make one): when given, the schematic export takes its nets from them, not
    from the board, which may be unrouted, out of date or missing. Without
    them (this script on its own, standard library only) the board's are
    used, and a project without a board exports no nets, with a warning."""
    project_dir = os.path.dirname(pro_path)
    base_name = os.path.splitext(os.path.basename(pro_path))[0]

    sch_path = os.path.join(project_dir, base_name + '.kicad_sch')
    pcb_path = os.path.join(project_dir, base_name + '.kicad_pcb')
    has_sch = os.path.isfile(sch_path)
    has_pcb = os.path.isfile(pcb_path)
    result = {'base_name': base_name, 'sch': None, 'brd': None, 'board_data': None,
              'sch_path': sch_path if has_sch else None,
              'pcb_path': pcb_path if has_pcb else None}
    if not has_sch and not has_pcb:
        return result

    # Read project file
    print(f"Reading project: {base_name}", file=log)
    net_class_map, net_classes, project_meta = read_kicad_project(pro_path)
    project_name = project_meta.get('ProjectTitle', base_name)

    # Parse board first (provides authoritative netlist)
    board_data = None
    if has_pcb:
        print("Parsing board...", file=log)
        board_data = parse_board(pcb_path)
    result['board_data'] = board_data

    # Parse schematic
    sch_components = []
    lib_pin_types = {}
    sheet_count = 0
    if has_sch:
        print("Parsing schematic...", file=log)
        sch_components, lib_pin_types, sheet_count = parse_schematic(
            sch_path, project_dir, project_name=base_name)
        print(f"  Found {len(sch_components)} components across {sheet_count} sheets", file=log)

        pcb_nets_data, nets_source = None, NETS_NONE
        if sch_nets is not None:
            pcb_nets_data, nets_source = sch_nets, NETS_FROM_SCHEMATIC
        elif board_data:
            net_pins = build_net_pin_mapping(board_data, sch_components)
            pcb_nets_data = {'nets': board_data['nets'], 'net_pins': dict(net_pins)}
            nets_source = NETS_FROM_BOARD
            print("  Nets come from the board file: a net renamed in the schematic since the "
                  "board was updated has the board's name, and an unplaced part has none "
                  "(tools/kicad_capture.py takes them from the schematic).", file=log)
        else:
            print("WARNING: no board, so the schematic export has no nets: not because "
                  "the schematic has none. tools/kicad_capture.py takes them from the "
                  "schematic with kicad-cli.", file=log)
        result['sch'] = build_schematic_json(
            project_name, sch_components, lib_pin_types,
            net_class_map, net_classes, sheet_count, pcb_nets_data, nets_source)

    if has_pcb and board_data:
        ic_refs = ({c['ref'] for c in sch_components if c['type'] == 'IC'}
                   if sch_components else None)
        result['brd'] = build_board_json(board_data, ic_refs)
    result['sch_components'] = sch_components
    return result


def main():
    parser = argparse.ArgumentParser(
        description='Export KiCad 9 / 10 project data for ThomsonLint AI design review.')
    parser.add_argument('project_path', help='Path to .kicad_pro file')
    parser.add_argument('--output', '-o', default=None,
                        help='Output directory (default: exports/<project>/ in this repo)')
    args = parser.parse_args()

    pro_path = os.path.abspath(args.project_path)
    if not os.path.isfile(pro_path):
        print(f"Error: file not found: {pro_path}", file=sys.stderr)
        sys.exit(1)

    base_name = os.path.splitext(os.path.basename(pro_path))[0]
    project_dir = os.path.dirname(pro_path)
    if not (os.path.isfile(os.path.join(project_dir, base_name + '.kicad_sch'))
            or os.path.isfile(os.path.join(project_dir, base_name + '.kicad_pcb'))):
        print(f"Error: no .kicad_sch or .kicad_pcb found for {base_name}", file=sys.stderr)
        sys.exit(1)

    # Output directory: default to repo-root/exports/<project>/ — one folder
    # per design, so reviews of different designs never mix. The folder rule
    # is fusion_export.design_key's (run_history.safe_name); this script
    # keeps its own copy, standard library only.
    if args.output:
        out_dir = os.path.abspath(args.output)
    else:
        script_dir = os.path.dirname(os.path.abspath(__file__))
        repo_root = os.path.dirname(script_dir)  # tools/ -> repo root
        out_dir = os.path.join(repo_root, 'exports', design_key(base_name))
        # Before the shared rule, only spaces became '_': keep using such a
        # folder (kicad_capture.export_folder does the same).
        legacy = os.path.join(repo_root, 'exports', base_name.replace(' ', '_'))
        if legacy != out_dir and os.path.isdir(legacy) and not os.path.exists(out_dir):
            print(f"note: using {os.path.basename(legacy)}/, made by an earlier version; "
                  f"rename it to {os.path.basename(out_dir)}/ to follow the current rule",
                  file=sys.stderr)
            out_dir = legacy
    os.makedirs(out_dir, exist_ok=True)

    built = build_exports(pro_path)
    board_data = built['board_data']
    sch_components = built.get('sch_components') or []

    if built['sch'] is not None:
        sch_out = os.path.join(out_dir, f"{base_name}-thomson-export-sch.json")
        with open(sch_out, 'w', encoding='utf-8') as f:
            json.dump(built['sch'], f, indent=2, ensure_ascii=False)
        print(f"  Wrote: {sch_out}", file=sys.stderr)

    if built['brd'] is not None:
        brd_out = os.path.join(out_dir, f"{base_name}-thomson-export-brd.json")
        with open(brd_out, 'w', encoding='utf-8') as f:
            json.dump(built['brd'], f, indent=2, ensure_ascii=False)
        print(f"  Wrote: {brd_out}", file=sys.stderr)

    # Summary
    if built['sch'] is not None and board_data:
        n_nets = len([n for nid, n in board_data['nets'].items() if nid != 0 and n])
        n_segs = len(board_data['segments'])
        n_vias = len(board_data['vias'])
        n_layers = len(board_data['layers'])
        outline = board_data['board_outline']
        print(f"\nSummary:", file=sys.stderr)
        print(f"  Components: {len(sch_components)} (schematic), {len(board_data['footprints'])} (board)", file=sys.stderr)
        print(f"  Nets: {n_nets}", file=sys.stderr)
        print(f"  Copper layers: {n_layers}", file=sys.stderr)
        if outline:
            print(f"  Board size: {outline['width_mm']:.1f} x {outline['height_mm']:.1f} mm", file=sys.stderr)
        n_arcs = sum(1 for s in board_data['segments'] if 'mid' in s)
        print(f"  Segments: {n_segs} ({n_arcs} arcs), Vias: {n_vias}", file=sys.stderr)

    print("\nDone!", file=sys.stderr)


if __name__ == '__main__':
    main()
