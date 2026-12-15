"""Issues the reviewer must not raise (#43, #44, #46), the description order and
test-pad type (#44), and the ERC / DRC counts (#37).

The rejected wordings are copied from real reviews of the Power design that
broke the written rules."""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import fusion_export as fx
import run_review
import validate_findings as vf

F1 = {"ref": "F1", "value": "3588-20", "attributes": {
    "MANUFACTURER_PART_NUMBER": "3588-20", "FUSE_INCLUDED_PN": "BP-ATM-15-RP",
    "FUSE_RATING": "15A/32V/FAST"}}
R18 = {"ref": "R18", "value": "0R", "attributes": {
    "MANUFACTURER_PART_NUMBER": "RC2512FK-070RL"}}
C5 = {"ref": "C5", "value": "10uF", "attributes": {}}


def errors(tmp_path, summary, refs=(), description="", actions=(), evidence=()):
    (tmp_path / "Power-thomson-export-sch.json").write_text(
        json.dumps({"components": [F1, R18, C5]}), encoding="utf-8")
    out = []
    vf.check_part_data_rules({"issues": [{
        "rule_id": "X", "summary": summary, "description": description,
        "component_id": list(refs), "recommended_actions": list(actions),
        "evidence": list(evidence)}]}, tmp_path, out)
    return out


@pytest.mark.parametrize("summary", [
    "Q1/Q2 are placed as CSD18504Q5A but no CSD18504Q5A datasheet is present in "
    "exports/Power/ — only a CSD17577Q3A sheet.",
    "C20 and C23 are placed as Panasonic EEH-ZU1H221V (220 µF / 50 V hybrid polymer) but no "
    "EEH-ZU series datasheet is present — only ZA / ZL / ZT family PDFs.",
    "D3 library description is empty; value '5.0SMDJ60A' differs from the available datasheet "
    "filename (5.0SMDJ64A) — both are the same Littelfuse family but different VRWM parts.",
    "Ten datasheet PDFs in exports/Power/ do not correspond to any placed component — likely "
    "leftover candidates; keep for history but flag so the BOM-vs-exports folder does not drift.",
    "Datasheet for Q3 could not be downloaded",
    "Missing datasheet for U4",
    "Datasheet for AP62300 is not in the folder",
    "AP62300 datasheet not included in exports/Power/",
    "No datasheet was supplied for U3",
    "U3 lacks a datasheet",
])
def test_issue_about_a_datasheet_file_is_rejected(tmp_path, summary):
    assert any("datasheet file" in e for e in errors(tmp_path, summary))


@pytest.mark.parametrize("summary", [
    "AP62300 input ceramic C8 is 4.7 uF; datasheet recommends >=10 uF low-ESR.",
    "No thermal vias under U1, datasheet requires 9",
    "No thermal vias while datasheet requires 9 for full current",
    "Missing input capacitor datasheet calls for at VIN",
    "U3 footprint does not match the datasheet land pattern",
    "Datasheet-required bulk capacitor is missing on VIN",
    "U2 pinout in the symbol does not match its datasheet",
])
def test_design_issue_that_quotes_a_datasheet_passes(tmp_path, summary):
    assert errors(tmp_path, summary, actions=[
        "Add a 10 uF capacitor, as the datasheet shows on p.18",
        "Re-check R5 against the datasheet limit"]) == []


@pytest.mark.parametrize("action", [
    "Download the TI CSD18504Q5A datasheet and save it as 'exports/Power/x.pdf'",
    "Rename or add the actual 5.0SMDJ60A datasheet in exports/Power/",
    "Add the CSD18504Q5A datasheet to exports/Power/",
    "1. Please download the Q1 datasheet",
])
def test_asking_the_designer_for_a_datasheet_is_rejected(tmp_path, action):
    assert errors(tmp_path, "Q1 SOA is marginal", actions=[action])


@pytest.mark.parametrize("summary", [
    "F1 is specified only as a fuse holder (Keystone 3588-20); no fuse element rating is "
    "captured in schematic value, attributes or notes.",
    "F1 fuse element value is not annotated on the schematic (only the 3588-20 holder is "
    "specified).",
])
@pytest.mark.parametrize("refs", [["F1"], []])
def test_fuse_rating_held_in_attributes_is_not_missing(tmp_path, summary, refs):
    found = errors(tmp_path, summary, refs, actions=[
        "Add a FUSE_RATING attribute to F1 (e.g. 'FUSE_RATING=10A/250V time-lag')"])
    assert len(found) == 1 and "FUSE_RATING=15A/32V/FAST" in found[0]


def test_part_number_held_in_attributes_is_not_missing(tmp_path):
    found = errors(tmp_path, "R18 carries the full input return current", ["R18"],
                   "Jumpers are rated 5-6 A. The chosen part number is not named, so the "
                   "actual rating is unknown.")
    assert len(found) == 1 and "RC2512FK-070RL" in found[0]


# True findings a first version of these rules rejected (found in review).
BOARD = [("C5",{"VOLTAGE":"25V","TOLERANCE":"±10%","MPN":"GRM188"}),("C6",{}),("C7",{}),
         ("L1",{"CURRENT":"3A","MPN":"SLO0630"}),("F1",{"MANUFACTURER_PART_NUMBER":"3588-20"}),
         ("F2",{"MPN":"3588-20","FUSE_RATING":"15A/32V/FAST"}),("J1",{"MPN":"HC-FPC-1.0-6P","CURRENT":"1A"}),
         ("R1",{"TOLERANCE":"1%","MPN":"RC0603"}),("R2",{"TOLERANCE":"1%","MPN":"RC0603"}),("U3",{"VOLTAGE":"60V","MPN":"AP62300"}),
         ("U4",{"OUTPUT_VOLTAGE":"3.3V","QUIESCENT_CURRENT":"2uA"}),("D1",{"REVERSE_VOLTAGE":"40V","FORWARD_CURRENT":"3A"}),("C8",{"VOLTAGE":"25VDC"}),("Q1",{"MPN":"AON7544","VOLTAGE":"30V"})]


# One per rule, about the parts in BOARD.
FALSE_CLAIMS = [
    {"summary": "F2 fuse rating is not specified", "component_id": ["F2"]},
    {"summary": "Q1 part number is not specified", "component_id": ["Q1"]},
    {"summary": "No AON7544 datasheet is present"},
    {"summary": "Q1 is hot", "recommended_actions": ["Download the AON7544 datasheet"]}]


def only_the_false_claims(out):
    assert [re.match(r"issues\[(\d+)\]", e).group(1) for e in out] == ["1", "2", "3", "4"], out
    for text, reason in zip(out, ("FUSE_RATING=15A/32V/FAST", "MPN=AON7544",
                                  "is about a datasheet file", "asks the designer")):
        assert reason in text


@pytest.mark.parametrize("case", [
    ("Input capacitor required by the U3 datasheet is missing",),
    ("Bootstrap capacitor recommended in the datasheet is not present on U3",),
    ("The 100 nF BST cap shown in the AP62300 datasheet is missing",),
    ("Missing bootstrap capacitor per datasheet.",),
    ("Missing thermal vias per datasheet",),
    ("Missing VCC decoupling (per datasheet)",),
    ("Missing pull-up on RESET per datasheet - U3 may not start",),
    ("No bulk capacitor as required by datasheet for U3",),
    ("No EN pull-up per datasheet for automatic start-up",),
    ("No input capacitor per datasheet is present at VIN",),
    ("No RC snubber from the datasheet is provided on SW",),
    ("U3 exposed pad vias called for in the datasheet are not provided",),
    ("Output inductor value in datasheet not available as E12 part; 22 uH used",),
    ("Feed-forward capacitor in datasheet for 12 V output is absent",),
    ("Pinouts in the symbol and datasheets do not match",),
    ("Stale datasheet limit used",),
    ("No margin to the datasheet for VIN abs max",),
    ("U3 absolute-maximum rating in the datasheet is not given for transients above 40 V",),
    ("Feature marked 'reserved' in datasheet is unavailable in this variant",),
    ("C6 voltage rating is not specified",["C6","C5"]),
    ("C6 voltage rating is not specified; it sits on the U3 input",["C6","U3"]),
    ("C5, C6 and C7: voltage rating not specified for C6 and C7",["C5","C6","C7"]),
    ("L1 saturation current rating is not specified",["L1"]),
    ("J1 mating connector part number is not specified",["J1"]),
    ("F1 is a holder only: the fuse element part number is not specified",["F1"]),
    ("R1/R2 divider has no tolerance budget for the 3.3 V rail",["R1","R2"]),
    ("R1/R2 set Vout with no tolerance analysis against the load limit",["R1","R2"]),
    ("C5 has no margin on its voltage rating",["C5"]),
    ("C5 has no derating margin: voltage rating equals the rail",["C5"]),
    ("No voltage rating margin on C8: 25 V part on a 24 V rail",["C8"]),
    ("U4 input voltage rating is not specified",["U4"]),
    ("D1 surge current rating is not specified",["D1"]),
    ("F2 voltage rating is not stated for the holder",["F2"]),
    ("Q1 gate voltage rating is not documented for the 20 V drive",["Q1"]),
    ("R1 tolerance of 1% not shown on silkscreen",["R1"]),
    ("Assembly drawing has no part number for the heatsink on Q1",["Q1"]),
    ("No test point on U3 output", ["U3"]),
    ("PCB has no part number or revision on silkscreen near J1",),
    ("Board silkscreen: no board part number; J1 pin 1 not marked",["J1"]),
    ("No fuse element between J1 and U3 input", ["J1","U3"]),
    ("SOA marginal",[],"",["Rename net N$12 to EN to match the datasheet pin name"]),
    ("SOA marginal",[],"",["Obtain the saturation current from the L1 datasheet and re-check at 6 A"]),
    ("SOA marginal",[],"",["Fetch configuration at boot per the MCU datasheet section 5"]),
    ("SOA marginal",[],"",["Rename U2 pin 4 from NC to EN, as in the datasheet"]),
    ("Fuse missing",["F2"],"Fuse rating 15 A is too high. The wire gauge is not specified."),
    ("Current rating of J1 pins is exceeded; load current is not stated",["J1"]),
    ("J1 current rating is exceeded when the load is not limited as specified",["J1"]),
    ("Voltage rating of C5 is too low for the rail and this is not documented",["C5"]),
    ("The current rating of L1 is lower than the limit and is not given headroom",["L1"]),
])
def test_true_findings_are_never_rejected(tmp_path, case):
    """Beside a false claim, which must be the only one rejected: a check that
    did nothing would fail here."""
    summary, refs, desc, actions = (list(case) + [[], "", []][len(case) - 1:])
    (tmp_path / "a-thomson-export-sch.json").write_text(json.dumps(
        {"components": [{"ref": r, "attributes": a} for r, a in BOARD]}), encoding="utf-8")
    out = []
    vf.check_part_data_rules({"issues": [
        {"summary": summary, "component_id": refs, "description": desc,
         "recommended_actions": actions}, *FALSE_CLAIMS]}, tmp_path, out)
    only_the_false_claims(out)


@pytest.mark.parametrize("ref, attrs, text, actions", [
    ("F1", {"FUSE_RATING": "TBD"}, "F1 fuse rating is not specified", []),
    ("F1", {"FUSE": "YES"}, "F1 fuse rating is not specified", []),
    ("U2", {"MPN": "None"}, "U2 part number is not specified", []),
    ("F1", {"FUSE_RATING": "15A"}, "F1 fuse rating is not specified at 60 C ambient", []),
    ("U1", {"MPN": "X1"}, "U1 needs external flash; its part number is not specified", []),
    ("U3", {"MPN": "X1"}, "U3's external inductor has no part number", []),
    ("J1", {"CURRENT": "1A"}, "J1 drives a fan. Its current rating is not specified", []),
    ("U3", {}, "U3 symbol and datasheet PDFs do not match: EN and FB swapped", []),
    ("Q1", {}, "No AON7544 datasheet for Q1 permits VGS = 24 V", []),
    ("U3", {}, "x", ["Provide PDF and Gerber outputs with the stackup",
                     "Add a PDF for the assembly drawing"]),
])
def test_true_findings_from_the_second_review(tmp_path, ref, attrs, text, actions):
    (tmp_path / "a-thomson-export-sch.json").write_text(json.dumps(
        {"components": [{"ref": ref, "attributes": attrs}, {"ref": "-"},
                        {"ref": "F2", "attributes": {"FUSE_RATING": "15A/32V/FAST"}},
                        *([] if ref == "Q1" else [{"ref": "Q1", "attributes": {"MPN": "AON7544"}}])]}),
        encoding="utf-8")
    out = []
    vf.check_part_data_rules({"issues": [
        {"summary": text, "description": text, "component_id": [ref],
         "recommended_actions": actions},
        *(FALSE_CLAIMS if ref != "Q1" else [])]}, tmp_path, out)
    only_the_false_claims(out) if ref != "Q1" else None
    assert not any(e.startswith("issues[0]") for e in out)


@pytest.mark.parametrize("summary", [
    "U3 input capacitor C5 is rated 16 V on a 24 V rail (no datasheet available for C5).",
    "C5 is a 16 V part on the 24 V rail. Datasheet could not be fetched.",
    "Q1 footprint pins do not match the TO-252 pinout; datasheet not available.",
    "R7 is a generic 0603 across 400 V; no manufacturer datasheet is provided for a "
    "voltage rating.",
    "L1 saturates at 3 A but the converter peaks at 4.2 A; datasheet is missing a derating "
    "curve at 85 C.",
    "R18 MPN is not listed as active; Yageo marks it NRND.",
    "R18 MPN is not listed in the Yageo catalogue; it is obsolete.",
    "R18 part number is not listed in the approved vendor list.",
    "R18 MPN is not specified as automotive grade.",
    "C5 is rated 16 V on the 24 V rail but no datasheet is available to check its surge rating",
    "C5 is rated 16 V on the 24 V rail and lacks a datasheet.",
    "C5 is 16 V on a 24 V rail; missing datasheet for C5.",
    "R18 MPN is not listed on the design BOM",
    "R18 MPN is not listed in the design's approved list",
    "R18 MPN is not shown in the schematic title block",
])
def test_true_findings_from_later_reviews(tmp_path, summary):
    assert errors(tmp_path, summary, ["R18"] if summary.startswith("R18") else []) == []


def test_the_part_comes_from_component_id_when_the_text_names_none(tmp_path):
    text = "The fuse rating is not specified"
    found = errors(tmp_path, text, ["F1"])
    assert len(found) == 1 and "F1 FUSE_RATING=15A/32V/FAST" in found[0]
    for other in (["R18"], ["C5"], [], ["F7"]):     # no fuse, or not on the board
        assert errors(tmp_path, text, other) == []


def test_each_guard_against_a_false_rejection(tmp_path):
    claim = "F1 fuse rating is not specified"
    assert errors(tmp_path, claim, ["F1"])
    # The finding gives the value itself, so it is not overlooking it.
    assert errors(tmp_path, claim, ["F1"], "The 15 A element has no I2t on record.") == []
    # Every part named must hold the value: C5 has no MPN.
    assert errors(tmp_path, "R18 part number is not specified", ["R18"])
    assert errors(tmp_path, "R18 and C5 part number is not specified", ["R18", "C5"]) == []
    # Only a fuse's own attributes answer a fuse claim; D9 is not a fuse.
    (tmp_path / "z-thomson-export-sch.json").write_text(json.dumps({"components": [
        {"ref": "D9", "attributes": {"FUSE_RATING": "5A"}}]}), encoding="utf-8")
    assert errors(tmp_path, "D9 fuse rating is not specified", ["D9"]) == []


def test_placeholder_lists_agree():
    assert fx.PLACEHOLDERS == vf.PLACEHOLDERS
    ulp = (ROOT / "tools" / "fusion-electronics-export.ulp").read_text(encoding="utf-8")
    body = ulp[ulp.index("int IsPlaceholder("):ulp.index("// Guess differential interface")]
    assert set(re.findall(r'v == "([^"]*)"', body)) == fx.PLACEHOLDERS


def test_malformed_findings_are_reported_not_crashed(tmp_path):
    doc = json.loads((ROOT / "tests/sample_findings.json").read_text(encoding="utf-8"))
    doc["issues"][0]["recommended_actions"] = [None]
    path = tmp_path / "p-findings.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    r = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "tools/validate_findings.py"),
                        str(path)], capture_output=True, encoding="utf-8")
    assert r.returncode == 1 and "Schema validation failed" in r.stdout and not r.stderr


def test_claims_that_may_be_true_pass(tmp_path):
    # No attribute answers it.
    assert errors(tmp_path, "C5 voltage rating is not specified", ["C5"]) == []
    assert errors(tmp_path, "R18 has no MPN", ["R18"])      # this one is false
    # The rating is known and used; something else is missing.
    assert errors(tmp_path, "F1: 15 A fuse rating has no melting I2t stated", ["F1"],
                  "The fuse rating is 15 A / 32 V; its I2t is not documented.") == []


def test_rules_tolerate_odd_exports(tmp_path):
    (tmp_path / "a-thomson-export-sch.json").write_bytes(b"not json")
    (tmp_path / "b-thomson-export-sch.json").write_bytes(b"{}")
    (tmp_path / "c-thomson-export-sch.json").write_bytes(
        '{"components": [{"ref": "R1", "description": "Maß"}]}'.encode("latin-1"))
    (tmp_path / "d-thomson-export-sch.json").write_bytes(
        b'\xef\xbb\xbf{"components": [{"ref": "R2"}, {"ref": ["x"]}]}')
    (tmp_path / "e-thomson-export-sch.json").write_bytes(b'{"components": 5}')
    assert list(vf.load_components(tmp_path)) == ["R1", "R2"]


def test_run_review_reports_what_the_reviewer_left(tmp_path):
    doc = json.loads((ROOT / "tests/sample_findings.json").read_text(encoding="utf-8"))
    folder = tmp_path
    path = folder / "p-findings.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    orig, run_review._rel = run_review._rel, str
    try:
        assert run_review.coverage_problems(path) == []
        doc["issues"][0]["summary"] = "No U1 datasheet is present in exports/p/"
        path.write_text(json.dumps(doc), encoding="utf-8")
        lines = run_review.coverage_problems(path)
    finally:
        run_review._rel = orig
    assert "1 problem(s)" in lines[0] and "datasheet file" in lines[1]


@pytest.mark.parametrize("attrs, expected", [
    ({"DESCRIPTION": " 60 V TVS ", "DESC_VAR": "other"}, "60 V TVS"),
    ({"DESCRIPTION": "  ", "DESC_VAR": "variant text"}, "variant text"),
    ({"LCSC": "C1"}, "headline"),
    ({"DESCRIPTION": "None"}, "headline"),
])
def test_description_prefers_the_placed_variant(attrs, expected):
    assert fx.component_description(attrs, "headline") == expected


def test_diode_kind_survives_a_terse_description():
    assert fx.component_type("D3", "60V 5000W SMC", "TVS diode 5.0SMDJ series") == "TVS"
    assert fx.component_type("D3", "60 V TVS", "diode") == "TVS"
    assert fx.component_type("R1", "x", "LED") == "resistor"


def test_test_pads_are_not_transformers():
    assert fx.classify_component("TP1", "Test pad") == "test_point"
    assert fx.classify_component("T1", "") == "transformer"
    assert fx.classify_component("FB1", "") == "ferrite_bead"
    assert fx.classify_component("F1", "") == "fuse"


# Types a real export got wrong by first letter, and their like.
TYPES = {"IC3": "IC", "U1": "IC", "LED1": "LED", "FB2": "ferrite_bead", "TP9": "test_point",
         "CN1": "connector", "CON1": "connector", "TVS1": "TVS", "FID1": "fiducial",
         "S2": "switch", "SW1": "switch", "C_IN1": "capacitor", "RN1": "resistor",
         "JP1": "connector", "DBGSER": "other", "USB1": "other", "M+": "other", "-": "other",
         "XTAL1": "crystal", "JST1": "connector", "JTAG1": "connector", "CONN1": "connector",
         "RES1": "resistor", "CAP1": "capacitor", "COUT2": "capacitor", "RSENSE1": "resistor",
         "LOUT1": "inductor", "CVCC1": "capacitor", "RFB2": "resistor", "DIODE1": "diode", "SP1": "other", "SH1": "other",
         "D1": "diode", "ZD1": "other", "r5": "resistor"}


def test_every_exporter_types_by_the_whole_prefix():
    import importlib.util
    spec = importlib.util.spec_from_file_location("kx", ROOT / "tools" / "kicad-export.py")
    kx = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kx)
    for ref, kind in TYPES.items():
        assert fx.classify_component(ref, "") == kind, ref
        assert kx.classify_component(ref) == kind, ref
    # KiCad adds only its own prefixes; the ULP's table must list the same.
    assert {k: v for k, v in kx.REF_TYPES.items() if k not in ("MH", "ANT", "AE")} == fx.REF_TYPES
    ulp = (ROOT / "tools" / "fusion-electronics-export.ulp").read_text(encoding="utf-8")
    table = ulp[ulp.index("string PrefixType("):ulp.index("string ClassifyComponent(")]
    found = {}
    for cond, kind in re.findall(r'if \((.*?)\) return "(\w+)";', table):
        found.update({p: kind for p in re.findall(r'p == "(\w+)"', cond)})
    assert found == fx.REF_TYPES


def _drc(states, **over):
    errs = [{"state": s, "type": t} for s, t in states]
    doc = {"errors": errs, "active_count": sum(s == "active" for s, _ in states),
           "ran_at_capture": True, "results_current": True}
    doc.update(over)
    return doc


def test_check_counts_and_warning():
    line, warning = fx.check_summary("DRC", _drc(
        [("active", "airwire")] * 143 + [("approved", "failure")] * 5,
        drc_run={"pours_unfilled": 4}))
    assert line == "DRC: 143 active (143 airwires), 5 approved; run by this capture"
    assert "143 unapproved" in warning and "4 pour(s) are not filled" in warning
    line, warning = fx.check_summary("ERC", _drc([("approved", "warning")],
                                                 ran_at_capture=False, results_current=False))
    assert warning is None and "1 approved" in line and "may be out of date" in line
