"""Datasheets and copper.json shared by every design (issue #47)."""
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import fusion_export as fx
import run_review
import shared_files as sf
import validate_findings as vf

FUSE = "Fuse-Holder - 696103101002 - SMD - NA.pdf"
BOOST = "Boost - MT3608 - SOT23-6 - C84817.pdf"


@pytest.fixture
def exports(tmp_path):
    folder = tmp_path / "exports"
    (folder / "Power").mkdir(parents=True)
    (folder / "Actuator").mkdir()
    return folder


def put(path, data=b"x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_shared_dir_only_beside_design_folders(exports, tmp_path):
    assert sf.shared_dir(exports / "Power") == exports.resolve() / "_shared"
    assert sf.shared_dir(exports) == exports.resolve() / "_shared"      # legacy flat
    assert sf.shared_dir(tmp_path / "elsewhere") is None


@pytest.mark.parametrize("name, pn", [
    (FUSE, "696103101002"),
    ("MCU - STM8S003F3P6 - TSSOP20 - C52717 - UM.pdf", "STM8S003F3P6"),
    ("Inductor 22uH - SMMS0630-220M - 0630 - C128694.PDF", "SMMS0630-220M"),
    ("Motor-Driver - DRV8874 - HTSSOP-16.pdf", "DRV8874"),     # no LCSC number
    ("Stackup - JLC7628 - 4 layer.pdf", None),
    ("Fuse-Holder - 696103101002.pdf", "696103101002"),
    ("MCU - RP2350 Hardware Design Guide.pdf", None),
    ("Overlay HG26-302 Rev A0.pdf", None),
    ("connector_pinout.pdf", None),
    ("Connector Pinout - J3 - Rev A.pdf", None), ("PCB Stackup - JLC7628 - 4 layer.pdf", None),
    ("Wiring Diagram - Widget2 - Rev 2.pdf", None), ("BOM - Power - v3.pdf", None),
    ("Report - 2026-12-15.pdf", None), ("Notes - 2026-12-15.pdf", None),
    ("a - b - c - d.txt", None),
])
def test_part_number_is_the_key(name, pn):
    assert sf.part_number(name) == pn


@pytest.mark.parametrize("component, expected", [
    ({"value": "MT3608"}, True),
    ({"value": "x", "device": "VREG-MT3608"}, True),
    ({"value": "x", "attributes": {"MANUFACTURER_PART_NUMBER": "MT3608-TR"}}, True),
    ({"value": "x", "attributes": {"LCSC_PART_NUMBER": "c84817"}}, True),
    ({"value": "x", "attributes": {"LCSC Part #": "C84817"}}, True),
    ({"value": "x", "attributes": {"JLCPCB Part #": "C84817"}}, True),
    ({"value": "10k", "attributes": {"LCSC": "C8481"}}, False),
    ({"value": "MT3608", "attributes": {"LCSC": "C99999"}}, False),     # another maker
    ({"value": "", "device": None, "attributes": None}, False),
])
def test_datasheet_matches_the_placed_part(component, expected):
    assert bool(sf.match_quality(BOOST, component)) is expected


def _check(folder, components, cited):
    (folder / "p-thomson-export-sch.json").write_text(
        json.dumps({"components": components}), encoding="utf-8")
    errors = []
    vf.check_input_coverage(
        {"issues": [], "verified_checks": [{"evidence": [
            {"source": s} for s in ["p-thomson-export-sch.json", *cited]]}]},
        folder, errors, [])
    return errors


def test_validator_wants_only_shared_datasheets_this_design_uses(exports):
    put(exports / "_shared/datasheets" / BOOST)
    put(exports / "_shared/datasheets" / FUSE)
    u2 = {"ref": "U2", "value": "MT3608"}
    errors = _check(exports / "Power", [u2], [])
    assert len(errors) == 1 and BOOST in errors[0] and FUSE not in errors[0]
    assert _check(exports / "Power", [u2], [f"exports/_shared/datasheets/{BOOST} p.3"]) == []
    # Left out of the assembly: its datasheet need not be read.
    assert _check(exports / "Power", [dict(u2, populate=False)], []) == []


def test_a_design_datasheet_overrides_the_shared_one(exports):
    put(exports / "_shared/datasheets" / BOOST)
    own = "Boost - MT3608 - SOT-23 - NA.pdf"
    put(exports / "Power" / own)
    u2 = {"ref": "U2", "value": "MT3608"}
    assert _check(exports / "Power", [u2], [own]) == []
    assert sf.shared_datasheets(exports / "Actuator", [u2])


def test_matching_keeps_like_parts_apart(exports):
    tvs = "TVS - SMAJ5.0A - SMA - NA.pdf"
    assert sf.match_quality(tvs, {"value": "SMAJ5.0A"}) == 2
    assert sf.match_quality(tvs, {"value": "SMAJ50A"}) == 0
    assert sf.match_quality("Motor-Driver - DRV8874PWPR - HTSSOP-16 - NA.pdf",
                            {"value": "DRV8874"}) == 1
    assert sf.match_quality("Capacitor - 100NF50V - 0603 - NA.pdf", {"value": "100nF"}) == 0
    assert sf.match_quality("Driver - DRV8874PWPR - HTSSOP - NA.pdf",
                            {"value": "DRV8874", "attributes": {"MPN": "TBD"}}) == 1
    # With its own MPN, a part is not looked up by its package code.
    assert sf.match_quality("Capacitor - C0603C104K5RACTU - 0603 - NA.pdf",
                            {"device": "C0603", "attributes": {"MPN": "GRM188R61A106ME69D"}}) == 0
    # The exact sheet beats the one for a relative.
    put(exports / "_shared/datasheets/FET-N - BSS138 - SOT-23 - NA.pdf")
    dual = put(exports / "_shared/datasheets/MOSFET-Array - BSS138DWQ-13 - SOT-363 - NA.pdf")
    assert [p.name for p in sf.shared_datasheets(
        exports / "Power", [{"value": "BSS138DWQ-13"}])] == [dual.name]


def test_an_own_sheet_hides_only_the_same_document(exports):
    """temp's SS34 in two packages, from two makers: both are required."""
    shared = put(exports / "_shared/datasheets/Schottky - SS34 - DO-214AC - C2837271.pdf")
    put(exports / "Power/Schottky - SS34 - SOD-123 - C5380710.pdf")
    d3 = {"ref": "D3", "value": "SS34", "attributes": {"LCSC": "C2837271"}}
    assert [p.name for p in sf.shared_datasheets(exports / "Power", [d3])] == [shared.name]
    # A user manual is not the datasheet.
    assert not sf.same_datasheet("MCU - X1234 - Q - C52717 - UM.pdf", "MCU - X1234 - Q - C52717.pdf")
    assert not sf.same_datasheet("App-Note - RP2350 - QFN-80.pdf", "MCU - RP2350 - QFN-80.pdf")
    assert sf.same_datasheet("Fuse-Holder - 696103101002.pdf", FUSE)


def test_a_locked_file_does_not_stop_the_move(exports, monkeypatch):
    put(exports / "Power" / FUSE)
    put(exports / "Actuator" / BOOST)
    real = sf.shutil.move

    def move(src, dst):
        if FUSE in src:
            raise PermissionError(13, "in use")
        return real(src, dst)
    monkeypatch.setattr(sf.shutil, "move", move)
    lines = sf.collect(exports, apply=True)
    assert any(ln.startswith("failed:") and "in use" in ln for ln in lines)
    assert any(ln.startswith("moved:") for ln in lines) and (exports / "Power" / FUSE).is_file()


def stack():
    return {"copper_stack": [
        {"layer_number": 1, "layer_name": "Top"}, {"layer_number": 2, "layer_name": "Route2"},
        {"layer_number": 303, "layer_name": "Route63"},
        {"layer_number": 304, "layer_name": "Bottom"}]}


def weights(exports, shared, own):
    for folder, cfg in (("_shared", shared), ("Power", own)):
        if cfg is not None:
            put(exports / folder / "copper.json", json.dumps(cfg).encode())
    s = stack()
    fx.apply_copper_weights(s, exports / "Power")
    return [e["copper_oz"] for e in s["copper_stack"]], s["copper_weight_source"]


ALL = {"layers": {"Top": 2, "Route2": 4, "Route63": 4, "Bottom": 2}}


@pytest.mark.parametrize("shared, own, expected", [
    (ALL, None, [2, 4, 4, 2]),
    # Turbo's example: the design redefines two layers, the rest stay shared.
    (ALL, {"layers": {"Route2": 1, "Route63": 0.5}}, [2, 1, 0.5, 2]),
    # A layer may be named in one file and numbered in the other.
    (ALL, {"layers": {"304": 3}}, [2, 4, 4, 3]),
    # The design's default covers the layers it doesn't list.
    (ALL, {"default_oz": 1, "layers": {"Top": 3}}, [3, 1, 1, 1]),
    ({"default_oz": 1, "layers": {"Top": 2}}, {"layers": {"Bottom": 3}}, [2, 1, 1, 3]),
    (None, {"layers": {"Top": 2}}, [2, None, None, None]),
])
def test_copper_weights_layer_by_layer(exports, shared, own, expected):
    assert weights(exports, shared, own)[0] == expected


def test_copper_source_names_the_files_used(exports):
    assert weights(exports, None, None)[1].startswith("unknown")
    assert weights(exports, ALL, None)[1] == (
        "exports/_shared/copper.json (designer-supplied)")
    assert weights(exports, ALL, {"layers": {"Top": 1}})[1] == (
        "copper.json in the export folder over exports/_shared/copper.json (designer-supplied)")


def test_shared_layers_this_board_lacks_are_not_a_mistake(exports, capsys):
    weights(exports, {"layers": {"Route3": 1}}, {"layers": {"Botom": 1}})
    err = capsys.readouterr().err
    assert "Botom" in err and "Route3" in err       # weights are missing: say both
    weights(exports, {"default_oz": 1, "layers": {"Route3": 1}}, {"layers": {"Top": 1}})
    assert "Route3" not in capsys.readouterr().err


def test_a_bad_shared_copper_json_stops_the_capture(exports):
    put(exports / "_shared/copper.json", b'{"layers": {"Top": 0}}')
    with pytest.raises(fx.CaptureError, match=r"_shared.copper\.json.*layer 'Top'"):
        fx.copper_configs(exports / "Power")


def test_collect_moves_without_losing_anything(exports):
    put(exports / "Power" / FUSE, b"fuse")
    put(exports / "Actuator" / FUSE, b"fuse")
    put(exports / "Power" / BOOST, b"rev B")
    put(exports / "Actuator" / BOOST, b"rev A")
    put(exports / "Power" / "stackup.pdf")
    put(exports / "Power/history/s" / FUSE, b"old")
    before = sorted(p for p in exports.rglob("*") if p.is_file())
    planned = sf.collect(exports)
    assert sorted(p for p in exports.rglob("*") if p.is_file()) == before     # dry run
    done = sf.collect(exports, apply=True)
    assert [ln.split()[1:2] for ln in planned] == [ln.split()[1:2] for ln in done]
    shared = exports / "_shared/datasheets"
    assert (shared / FUSE).read_bytes() == b"fuse"
    assert not (exports / "Power" / FUSE).exists() and not (exports / "Actuator" / FUSE).exists()
    # Two revisions: the second stays with its design and overrides there.
    assert {(shared / BOOST).read_bytes(), (exports / "Power" / BOOST).read_bytes()} == {
        b"rev A", b"rev B"}
    assert (exports / "Power/stackup.pdf").is_file()
    assert (exports / "Power/history/s" / FUSE).read_bytes() == b"old"
    assert all(ln.startswith("stays") for ln in sf.collect(exports, apply=True))


DENIED = b"<HTML><HEAD>\n<TITLE>Access Denied</TITLE>\n</HEAD>"


def test_a_saved_error_page_is_not_a_datasheet(exports):
    """Three of one real review's "PDFs" were refused downloads."""
    page = put(exports / "Power" / FUSE, DENIED)
    real = put(exports / "Power" / BOOST, b"%PDF-1.4\n<html>")
    assert sf.is_web_page(page) and not sf.is_web_page(real)
    assert [p.name for p in vf.list_design_inputs(exports / "Power")] == [BOOST]

    def check(verdict):
        errors, warnings = [], []
        vf.check_web_pages({"verified_checks": [{"evidence": [
            {"label": "x", "verdict": verdict, "source": FUSE}]}]},
            exports / "Power", errors, warnings)
        return errors, warnings
    assert "not a PDF" in check("ok")[0][0]
    assert not check("unverified")[0] and "not available" in check("unverified")[1][0]
    # A good copy of the same sheet in either folder is what a citation means.
    put(exports / "_shared/datasheets" / FUSE, b"%PDF")
    assert check("ok") == ([], [])
    (exports / "_shared/datasheets" / FUSE).unlink()
    # It never reaches the shared folder, nor hides a good copy there.
    assert not any(FUSE in ln for ln in sf.collect(exports))
    good = put(exports / "_shared/datasheets" / FUSE, b"%PDF")
    assert sf.shared_datasheets(exports / "Power", [{"value": "696103101002"}]) == [good]


def test_shared_folder_is_not_a_design(exports):
    put(exports / "Power/Power-thomson-export-sch.json", b"{}")
    put(exports / "_shared/datasheets" / BOOST)
    assert run_review.detect_project(exports, None)[0] == "Power"
    assert "except datasheets, which go in exports/_shared/datasheets/" in (
        run_review.build_prompt("Power", "2026-12-15", "exports/Power/x.json"))
