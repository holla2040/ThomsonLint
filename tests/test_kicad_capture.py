"""tools/kicad_capture.py: the KiCad capture, with a fake kicad-cli (and, where
KiCad is installed, the real one)."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import kicad_capture as kc  # noqa: E402
import review_proof  # noqa: E402
import run_review  # noqa: E402
import validate_findings  # noqa: E402
from capture_common import CaptureError  # noqa: E402

STACKUP = """
  (setup
    (stackup
      (layer "F.SilkS" (type "Top Silk Screen"))
      (layer "F.Mask" (type "Top Solder Mask") (thickness 0.01))
      (layer "F.Cu" (type "copper") (thickness 0.07))
      (layer "dielectric 1" (type "core") (thickness 1.4) (material "FR4") (epsilon_r 4.5)
        (loss_tangent 0.02)
        addsublayer (thickness 0.1) (material "PP") (epsilon_r 3.9))
      (layer "B.Cu" (type "copper") (thickness 0.035))
      (copper_finish "ENIG")
      (dielectric_constraints no)
    )
  )"""

# KiCad 9's file format (9.0 is the oldest KiCad the capture supports, and
# KiCad 10 reads it): the CI job runs the real kicad-cli test on both.
PCB = """(kicad_pcb
  (version 20241229) (generator "pcbnew") (generator_version "9.0")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (2 "B.Cu" signal)
    (5 "F.SilkS" user "F.Silkscreen")
    (25 "Edge.Cuts" user)
  )%s
  (net 0 "")
  (net 1 "VCC")
  (net 2 "GND")
  (footprint "R_0603"
    (layer "F.Cu") (at 10 10 0)
    (property "Reference" "R1") (property "Value" "10k")
    (pad "1" smd roundrect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 1 "VCC"))
    (pad "2" smd roundrect (at 0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 2 "GND"))
  )
  (segment (start 10 10) (end 20 10) (width 0.25) (layer "F.Cu") (net 1))
  (gr_rect (start 0 0) (end 40 30) (layer "Edge.Cuts") (stroke (width 0.1)))
)
"""

SCH = """(kicad_sch (version 20250114) (generator "eeschema")
  (uuid "11111111-1111-1111-1111-111111111111")
  (paper "A4")
  (title_block (title "Demo board") (rev "B"))
  (lib_symbols)
  (sheet (at 10 10) (size 20 10)
    (uuid "22222222-2222-2222-2222-222222222222")
    (property "Sheetname" "Power" (at 10 9 0))
    (property "Sheetfile" "power.kicad_sch" (at 10 21 0))
    (instances (project "Demo Board"
      (path "/11111111-1111-1111-1111-111111111111" (page "2")))))
  (sheet_instances (path "/" (page "1")))
)
"""

SUB_SCH = """(kicad_sch (version 20250114) (generator "eeschema")
  (uuid "33333333-3333-3333-3333-333333333333")
  (paper "A4")
  (lib_symbols)
)
"""

PRO = {"board": {"design_settings": {"rules": {"min_clearance": 0.15, "min_track_width": 0.2}}},
       "net_settings": {"classes": [{"name": "Default"}]}}

ERC = {"$schema": "https://schemas.kicad.org/erc.v1.json", "coordinate_units": "mm",
       "kicad_version": "10.0.9", "ignored_checks": [{"key": "simulation_model_issue"}],
       "sheets": [{"path": "/", "violations": [
           {"type": "pin_not_connected", "severity": "error", "description": "Pin not connected",
            "items": [{"description": "Symbol R1 Pin 1", "pos": {"x": 10.0, "y": 20.0},
                       "uuid": "u1"}]},
           {"type": "lib_symbol_mismatch", "severity": "warning", "excluded": True,
            "comment": "checked", "description": "Symbol doesn't match copy in library",
            "items": [{"description": "Symbol R1", "pos": {"x": 1, "y": 2}}]}]}]}

DRC = {"coordinate_units": "mm", "kicad_version": "10.0.9", "ignored_checks": [],
       "violations": [{"type": "clearance", "severity": "error", "description": "Clearance",
                       "items": [{"description": "Via [GND] on F.Cu - B.Cu",
                                  "pos": {"x": 1.5, "y": 2.5}},
                                 {"description": "Zone [+12V] on In2.Cu",
                                  "pos": {"x": 3, "y": 4}}]}],
       "unconnected_items": [{"type": "unconnected_items", "severity": "error",
                              "description": "Missing connection",
                              "items": [{"description": "Pad 1 [VCC] of R1",
                                         "pos": {"x": 9.2, "y": 10}}]}],
       "schematic_parity": [{"type": "extra_footprint", "severity": "warning",
                             "description": "Footprint not in schematic",
                             "items": [{"description": "R9", "pos": {"x": 0, "y": 0}}]}]}

# The schematic's own netlist (kicad-cli sch export netlist --format kicadxml).
# Its names differ from the board's on purpose: the schematic export must take
# the schematic's, whatever the board says.
NETLIST = """<?xml version="1.0" encoding="utf-8"?>
<export version="E">
  <components>
    <comp ref="R1"><value>10k</value><libsource lib="Device" part="R" description=""/></comp>
    <comp ref="U1"><value>MCU</value><libsource lib="MCU" part="STM32" description=""/></comp>
  </components>
  <nets>
    <net code="1" name="+3V3" class="Default">
      <node ref="R1" pin="1" pintype="passive"/>
      <node ref="U1" pin="1" pinfunction="VDD" pintype="power_in"/>
    </net>
    <net code="2" name="/EN" class="Default">
      <node ref="R1" pin="2" pintype="passive"/>
      <node ref="U1" pin="2" pinfunction="EN" pintype="input"/>
    </net>
    <net code="3" name="unconnected-(U1-NC-Pad3)" class="Default">
      <node ref="U1" pin="3" pinfunction="NC" pintype="output+no_connect"/>
    </net>
  </nets>
</export>
"""

# What kicad-cli 10's --help lists of the options the capture looks for.
KICAD10_OPTIONS = ("--refill-zones", "--save-board", "--check-zones")

SVG = ('<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100" viewBox="0 0 200 100">'
       '<rect width="200" height="100" fill="#fff"/><text x="5" y="50">%s</text></svg>')


def make_project(root: Path, name="Demo Board", stackup=True, board=True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / f"{name}.kicad_pro").write_text(json.dumps(PRO), encoding="utf-8")
    (root / f"{name}.kicad_sch").write_text(SCH, encoding="utf-8")
    (root / "power.kicad_sch").write_text(SUB_SCH, encoding="utf-8")
    if board:
        (root / f"{name}.kicad_pcb").write_text(PCB % (STACKUP if stackup else ""),
                                                encoding="utf-8")
    return root / f"{name}.kicad_pro"


REAL_SVG_TO_PNG = kc.svg_to_png


@pytest.fixture(autouse=True)
def readable_renders(monkeypatch):
    """The fake kicad-cli's SVGs say what was drawn; this stand-in for
    PyMuPDF keeps that text in the "PNG", so tests can read it.
    ``test_renders_are_png_at_the_requested_dpi`` runs the real one."""
    monkeypatch.setattr(kc, "svg_to_png", lambda src, dst, dpi: dst.write_bytes(src.read_bytes()))


class FakeCli:
    """Writes what kicad-cli would for each command; records the commands."""

    def __init__(self, fail=None, sheets=("Demo Board", "Demo Board-Power"),
                 version="10.0.9", report=None, options=KICAD10_OPTIONS):
        self.calls = []
        self.options = options    # what --help lists (KiCad 9: none of them)
        self.fail = fail
        self.sheets = sheets
        self.version = version
        self.report = report      # text written as the ERC / DRC report instead

    def __call__(self, cmd, **kw):
        args = cmd[1:]
        self.calls.append(args)
        if self.fail and self.fail in " ".join(args):
            return SimpleNamespace(returncode=1, stdout="", stderr="Fontconfig warning: x\nboom")
        out = Path(args[args.index("-o") + 1]) if "-o" in args else None
        if args[0] == "version":
            return SimpleNamespace(returncode=0, stdout=self.version + "\n", stderr="")
        if args[-1] == "--help":
            return SimpleNamespace(returncode=0, stdout="Usage: " + " ".join(
                f"[{o}]" for o in self.options) + " [--refill-zones-not]\n", stderr="")
        if args[:2] in (["sch", "erc"], ["pcb", "drc"]) and self.report is not None:
            out.write_text(self.report, encoding="utf-8")
        elif args[:2] == ["sch", "erc"]:
            out.write_text(json.dumps(ERC), encoding="utf-8")
        elif args[:2] == ["pcb", "drc"]:
            out.write_text(json.dumps(DRC), encoding="utf-8")
        elif args[:3] == ["sch", "export", "netlist"]:
            out.write_text(NETLIST, encoding="utf-8")
        elif args[:3] == ["sch", "export", "svg"]:
            # KiCad's printed numbering ("Id:") contradicts the hierarchy's page
            # numbers here, as when KiCad renumbers repeated pages: KiCad's wins.
            for page, stem in zip((2, 1), self.sheets):
                (out / f"{stem}.svg").write_text(SVG % f"{stem} Id: {page}/2", encoding="utf-8")
        elif args[:3] == ["pcb", "export", "svg"]:
            out.write_text(SVG % args[args.index("--layers") + 1], encoding="utf-8")
        elif args[:2] == ["pcb", "render"]:
            out.write_bytes(_png())
        return SimpleNamespace(returncode=0, stdout="", stderr="")


def _png() -> bytes:
    try:
        from PIL import Image
    except ImportError:
        return b"\x89PNG not really"
    import io
    buf = io.BytesIO()
    Image.new("RGB", (40, 30), "green").save(buf, format="PNG")
    return buf.getvalue()


def capture(tmp_path, pro, runner, *argv, verb="all"):
    cli = tmp_path / "kicad-cli"
    cli.write_text("")
    args = kc.build_args([verb, str(pro), "--kicad-cli", str(cli), *argv])
    args.exports_root = str(tmp_path / "exports")
    rc = kc.run(args, runner=runner)
    return rc, getattr(args, "_resolved_out", None)


# ---------------------------------------------------------------------------
# kicad-cli and the project
# ---------------------------------------------------------------------------

def test_kicad_cli_comes_from_the_option_the_environment_or_path(tmp_path, monkeypatch):
    cli = tmp_path / "kicad-cli"
    cli.write_text("")
    assert kc.find_kicad_cli(str(cli)) == str(cli)
    monkeypatch.setenv("KICAD_CLI", str(cli))
    assert kc.find_kicad_cli() == str(cli)
    monkeypatch.setenv("KICAD_CLI", str(tmp_path / "nowhere"))
    with pytest.raises(CaptureError, match="not found at"):
        kc.find_kicad_cli()
    monkeypatch.delenv("KICAD_CLI")
    monkeypatch.setattr(kc.shutil, "which", lambda name: None)
    monkeypatch.setattr(kc, "CLI_CANDIDATES", {})
    with pytest.raises(CaptureError, match="Install KiCad"):
        kc.find_kicad_cli()


def test_the_project_is_a_file_a_folder_or_the_environment(tmp_path, monkeypatch):
    pro = make_project(tmp_path / "p")
    assert kc.find_project(str(pro)) == pro.resolve()
    assert kc.find_project(str(pro.parent)) == pro.resolve()
    monkeypatch.setenv("THOMSONLINT_KICAD_PROJECT", str(pro.parent))
    assert kc.find_project(None) == pro.resolve()
    (pro.parent / "Other.kicad_pro").write_text("{}")
    with pytest.raises(CaptureError, match="2 .kicad_pro"):
        kc.find_project(str(pro.parent))


def test_folder_names_are_the_project_name_made_safe():
    import run_history
    # No editor suffix comes off: a KiCad project has one name for both.
    for name, key in (("Motor Controller", "Motor_Controller"),
                      ("Motor (Left/2)", "Motor__Left_2_"), ("Demo Board", "Demo_Board"),
                      ("power-pcb", "power-pcb")):
        assert kc.design_key(name) == kc.kx.design_key(name) == run_history.safe_name(name) == key



def test_a_folder_made_under_the_old_rule_is_kept(tmp_path, capsys):
    (tmp_path / "Board_v1.2").mkdir()
    assert kc.export_folder(tmp_path, "Board v1.2") == tmp_path / "Board_v1.2"
    assert "earlier kicad-export.py" in capsys.readouterr().err
    (tmp_path / "Board_v1_2").mkdir()
    assert kc.export_folder(tmp_path, "Board v1.2") == tmp_path / "Board_v1_2"


# ---------------------------------------------------------------------------
# Stackup and copper weight
# ---------------------------------------------------------------------------

def test_copper_weight_comes_from_the_board_stackup(tmp_path):
    pro = make_project(tmp_path / "p")
    stack = kc.build_stack(pro.with_suffix(".kicad_pcb"), pro, tmp_path / "out", "Demo Board")
    cu = {e["layer_name"]: e for e in stack["copper_stack"]}
    assert [e["layer_name"] for e in stack["copper_stack"]] == ["F.Cu", "B.Cu"]
    assert cu["F.Cu"]["copper_oz"] == 2.0 and cu["F.Cu"]["thickness_mm"] == 0.07
    assert cu["F.Cu"]["copper_oz_nominal"] == 2
    assert cu["B.Cu"]["copper_oz"] == 1.0 and cu["B.Cu"]["position"] == "bottom"
    assert stack["copper_weight_source"] == "board stackup (Demo Board.kicad_pcb)"
    assert stack["copper_finish"] == "ENIG" and stack["board_thickness_mm"] == 1.6
    assert stack["design_rules"] == {"min_clearance": 0.15, "min_track_width": 0.2}
    diel = [e for e in stack["stackup"] if e["name"].startswith("dielectric")]
    assert [(e["thickness_mm"], e["material"], e["epsilon_r"]) for e in diel] == [
        (1.4, "FR4", 4.5), (0.1, "PP", 3.9)]


def test_a_copper_json_that_disagrees_with_the_stackup_is_named(tmp_path, capsys):
    pro = make_project(tmp_path / "p")
    out = tmp_path / "out"
    out.mkdir()
    (out / "copper.json").write_text('{"layers": {"F.Cu": 1, "B.Cu": 1}}')
    stack = kc.build_stack(pro.with_suffix(".kicad_pcb"), pro, out, "Demo Board")
    assert stack["copper_stack"][0]["copper_oz"] == 2.0
    err = capsys.readouterr().err
    assert "F.Cu is 1 oz there but 2.0 oz" in err and "B.Cu" not in err


def test_a_board_without_a_stackup_gets_kicads_default_flagged(tmp_path, capsys):
    """KiCad uses 0.035 mm on every layer of a board whose stackup was never
    set: recorded as that, and as never set, with the stackup as the fix."""
    pro = make_project(tmp_path / "p", stackup=False)
    out = tmp_path / "out"
    stack = kc.build_stack(pro.with_suffix(".kicad_pcb"), pro, out, "Demo Board")
    assert [(e["copper_oz"], e["copper_oz_nominal"], e["copper_oz_source"], e["thickness_mm"])
            for e in stack["copper_stack"]] == [(1.0, 1, "kicad_default", 0.035)] * 2
    assert stack["copper_weight_set_in_kicad"] is False
    assert "KiCad's default 0.035 mm (1 oz) for F.Cu, B.Cu" in stack["copper_weight_source"]
    assert "Physical Stackup" in capsys.readouterr().err


def test_copper_json_still_serves_a_design_you_cant_edit(tmp_path):
    pro = make_project(tmp_path / "p", stackup=False)
    out = tmp_path / "out"
    out.mkdir()
    (out / "copper.json").write_text('{"layers": {"B.Cu": 2}}')
    stack = kc.build_stack(pro.with_suffix(".kicad_pcb"), pro, out, "Demo Board")
    cu = {e["layer_name"]: e for e in stack["copper_stack"]}
    assert (cu["B.Cu"]["copper_oz"], cu["B.Cu"]["copper_oz_source"]) == (2, "copper.json")
    assert cu["F.Cu"]["copper_oz_source"] == "kicad_default"
    assert "copper.json in the export folder" in stack["copper_weight_source"]
    assert stack["copper_weight_set_in_kicad"] is False


# ---------------------------------------------------------------------------
# ERC / DRC
# ---------------------------------------------------------------------------

def test_erc_and_drc_take_the_fusion_exports_shape():
    erc = kc.erc_doc(ERC)
    assert erc["ran_at_capture"] is True and erc["results_current"] is True
    assert erc["error_count"] == 2 and erc["active_count"] == 1
    first, waived = erc["errors"]
    assert first["code"] == "pin_not_connected" and first["type"] == "failure"
    assert first["sheet"] == "/" and (first["x_mm"], first["y_mm"]) == (10.0, 20.0)
    assert waived["state"] == "approved" and waived["comment"] == "checked"
    drc = kc.drc_doc(DRC)
    assert [e["type"] for e in drc["errors"]] == ["failure", "airwire", "consistency"]
    assert drc["airwire_count"] == 1
    assert drc["errors"][0]["details"] == ["Via [GND] on F.Cu - B.Cu", "Zone [+12V] on In2.Cu"]
    assert "layer" not in drc["errors"][0]      # two items, no one layer
    inches = kc.drc_doc(dict(DRC, coordinate_units="in"))
    assert inches["errors"][0]["x_mm"] == round(1.5 * 25.4, 4)


# ---------------------------------------------------------------------------
# The capture
# ---------------------------------------------------------------------------

def test_capture_writes_the_fusion_contracts_and_png_renders(tmp_path):
    pro = make_project(tmp_path / "proj")
    fake = FakeCli()
    rc, out = capture(tmp_path, pro, fake)
    assert rc == 0 and out == tmp_path / "exports" / "Demo_Board"
    names = sorted(p.name for p in out.iterdir() if p.is_file())
    assert names == sorted([
        "Demo Board-thomson-export-sch.json", "Demo Board-thomson-export-erc.json",
        "Demo Board-thomson-export-brd.json", "Demo Board-thomson-export-stack.json",
        "Demo Board-thomson-export-drc.json",
        "Demo Board-img-sch-p1.png", "Demo Board-img-sch-p2.png",
        "Demo Board-img-cu-L1-F_Cu.png", "Demo Board-img-cu-L2-B_Cu.png",
        "Demo Board-img-silk-top.png", "Demo Board-img-silk-bot.png",
        "Demo Board-img-3d-top.png", "Demo Board-img-3d-bottom.png"])
    # Page order comes from the drawing sheet: the sub-sheet is page 1 here.
    # No SVG is kept.
    assert "Demo Board-Power Id: 1/2" in (out / "Demo Board-img-sch-p1.png").read_text()
    assert "Demo Board Id: 2/2" in (out / "Demo Board-img-sch-p2.png").read_text()
    assert "F.Cu,Edge.Cuts" in (out / "Demo Board-img-cu-L1-F_Cu.png").read_text()
    sch = json.loads((out / "Demo Board-thomson-export-sch.json").read_text())
    doc = sch["project"]["document"]
    assert doc["available"] and doc["tool"] == "kicad" and doc["version"] == "B"
    assert doc["name"] == "Demo Board.kicad_sch" and doc["open_in_kicad"] is False
    assert sch["export_date"].endswith(("AM", "PM"))
    # kicad-cli only ever reads the project: zones are refilled in memory only.
    assert all("--save-board" not in c for c in fake.calls)
    assert any(c[:2] == ["pcb", "drc"] and "--schematic-parity" in c for c in fake.calls)
    history = list((out / "history").iterdir())
    assert len(history) == 1 and (history[0] / "Demo Board-img-sch-p1.png").is_file()


def test_renders_are_png_at_the_requested_dpi(tmp_path, monkeypatch):
    """The real PyMuPDF: full-size PNGs at the Fusion capture's resolutions,
    with previews, and no SVG left anywhere."""
    pytest.importorskip("PIL.Image")
    from PIL import Image
    monkeypatch.setattr(kc, "svg_to_png", REAL_SVG_TO_PNG)
    rc, out = capture(tmp_path, make_project(tmp_path / "proj"), FakeCli(),
                      "--sch-dpi", "144", "--brd-dpi", "288")
    assert rc == 0
    with Image.open(out / "Demo Board-img-sch-p1.png") as im:
        assert im.size == (400, 200)        # the fake SVG is 200 x 100 px = 2.78 in wide
    with Image.open(out / "Demo Board-img-cu-L1-F_Cu.png") as im:
        assert im.size == (800, 400)
    previews = sorted(p.name for p in (out / "preview").iterdir())
    assert "Demo Board-img-sch-p1.png" in previews and "Demo Board-img-3d-top.png" in previews
    assert not list(out.rglob("*.svg"))
    assert kc.build_args(["all"]).sch_dpi == 300 and kc.build_args(["all"]).brd_dpi == 1200


def test_a_render_that_cant_be_rasterized_stops_the_capture(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(kc, "svg_to_png", REAL_SVG_TO_PNG)
    class Broken(FakeCli):
        def __call__(self, cmd, **kw):
            res = super().__call__(cmd, **kw)
            if cmd[1:4] == ["pcb", "export", "svg"] and "-o" in cmd:
                Path(cmd[cmd.index("-o") + 1]).write_text("not an svg")
            return res
    rc, _ = capture(tmp_path, make_project(tmp_path / "proj"), Broken())
    assert rc == 2 and "could not turn" in capsys.readouterr().err


def test_a_second_capture_keeps_the_first_and_replaces_its_files(tmp_path):
    pro = make_project(tmp_path / "proj")
    rc, out = capture(tmp_path, pro, FakeCli())
    stale = out / "Demo Board-img-sch-p2.png"
    assert stale.is_file()
    (out / "history").rename(tmp_path / "first-history")     # a different stamp
    rc, out = capture(tmp_path, pro, FakeCli(sheets=("Demo Board",)))
    assert rc == 0 and not stale.exists()                    # one sheet now
    kept = list((out / "history").iterdir())
    assert any((h / "Demo Board-img-sch-p2.png").is_file() for h in kept)


def test_a_failed_capture_leaves_the_previous_run(tmp_path, capsys):
    pro = make_project(tmp_path / "proj")
    rc, out = capture(tmp_path, pro, FakeCli())
    before = {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()}
    rc, _ = capture(tmp_path, pro, FakeCli(fail="pcb drc"))
    assert rc == 2
    err = capsys.readouterr().err
    assert "kicad-cli failed (DRC" in err and "boom" in err and "Fontconfig" not in err
    assert {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()} == before


def test_no_board_captures_the_schematic_and_clears_the_board(tmp_path):
    pro = make_project(tmp_path / "proj")
    rc, out = capture(tmp_path, pro, FakeCli())
    rc, out = capture(tmp_path, pro, FakeCli(), "--no-board")
    names = {p.name for p in out.iterdir() if p.is_file()}
    assert "Demo Board-thomson-export-sch.json" in names
    assert not any("-brd" in n or "-stack" in n or "-drc" in n or "-img-cu-" in n
                   or "-img-3d-" in n for n in names)


def test_a_project_without_a_board(tmp_path, capsys):
    pro = make_project(tmp_path / "proj", board=False)
    fake = FakeCli()
    rc, out = capture(tmp_path, pro, fake)
    assert rc == 0 and "no board" in capsys.readouterr().out
    assert not any(c[0] == "pcb" for c in fake.calls)
    assert (out / "Demo Board-thomson-export-sch.json").is_file()
    # The nets come from the schematic: no board does not mean no nets (#53).
    sch = json.loads((out / "Demo Board-thomson-export-sch.json").read_text())
    assert [n["name"] for n in sch["nets"]] == ["+3V3", "/EN", "unconnected-(U1-NC-Pad3)"]
    assert sch["analysis"]["power_nets"] == ["+3V3"]


@pytest.mark.parametrize("argv", [(), ("--no-board",)])
def test_schematic_nets_come_from_the_schematic_not_the_board(tmp_path, argv):
    """The board says VCC / GND; the schematic, renamed since, says +3V3 / /EN:
    the schematic export follows the schematic, with the pins' own types."""
    pro = make_project(tmp_path / "proj")
    fake = FakeCli()
    rc, out = capture(tmp_path, pro, fake, *argv)
    assert rc == 0
    assert any(c[:4] == ["sch", "export", "netlist", "--format"] and "kicadxml" in c
               for c in fake.calls)
    sch = json.loads((out / "Demo Board-thomson-export-sch.json").read_text())
    assert sch["nets_source"] == kc.kx.NETS_FROM_SCHEMATIC
    nets = {n["name"]: n for n in sch["nets"]}
    assert set(nets) == {"+3V3", "/EN", "unconnected-(U1-NC-Pad3)"}
    assert nets["/EN"]["pins"] == [{"part": "R1", "pin": "2", "direction": "PAS"},
                                   {"part": "U1", "pin": "2", "direction": "IN"}]
    assert nets["+3V3"]["pins"][1]["direction"] == "PWR"
    assert nets["unconnected-(U1-NC-Pad3)"]["pins"][0]["direction"] == "OUT"
    assert sch["analysis"]["single_pin_nets"] == []     # KiCad's unconnected-( nets


def test_the_netlist_is_read_with_libraries_and_pin_types():
    got = kc.parse_netlist(NETLIST)
    assert got["nets"] == {1: "+3V3", 2: "/EN", 3: "unconnected-(U1-NC-Pad3)"}
    assert got["net_pins"][1] == [("R1", "1", "Device:R", "PAS"), ("U1", "1", "MCU:STM32", "PWR")]
    with pytest.raises(Exception):
        kc.parse_netlist("<export><nets>")


def test_an_unreadable_netlist_stops_the_capture_cleanly(tmp_path, capsys):
    class Bad(FakeCli):
        def __call__(self, cmd, **kw):
            res = super().__call__(cmd, **kw)
            if cmd[1:4] == ["sch", "export", "netlist"]:
                Path(cmd[cmd.index("-o") + 1]).write_text("<export><nets>")
            return res
    rc, _ = capture(tmp_path, make_project(tmp_path / "proj"), Bad())
    assert rc == 2 and "no readable netlist" in capsys.readouterr().err


def test_the_drc_and_copper_renders_refill_zones_in_memory(tmp_path, capsys):
    pro = make_project(tmp_path / "proj")
    fake = FakeCli()
    rc, out = capture(tmp_path, pro, fake)
    assert rc == 0
    drc = next(c for c in fake.calls if c[:2] == ["pcb", "drc"] and "-o" in c)
    assert "--refill-zones" in drc and "--save-board" not in drc
    svgs = [c for c in fake.calls if c[:3] == ["pcb", "export", "svg"] and "-o" in c]
    assert svgs and all("--check-zones" in c for c in svgs)
    assert json.loads((out / "Demo Board-thomson-export-drc.json").read_text())["zones_refilled"]
    assert "no --refill-zones" not in capsys.readouterr().err


def test_a_kicad_cli_that_cant_refill_zones_says_so(tmp_path, capsys):
    """KiCad 9: no --refill-zones or --check-zones. Read from --help, not
    from the version number; "--refill-zones-not" in the help is no match."""
    pro = make_project(tmp_path / "proj")
    fake = FakeCli(version="9.0.7", options=("--save-board",))
    rc, out = capture(tmp_path, pro, fake)
    assert rc == 0
    assert not any("--refill-zones" in c or "--check-zones" in c for c in fake.calls)
    doc = json.loads((out / "Demo Board-thomson-export-drc.json").read_text())
    assert doc["zones_refilled"] is False and doc["results_current"] is True
    assert "no --refill-zones" in capsys.readouterr().err


def test_a_failing_help_means_no_refill_and_the_capture_goes_on(tmp_path, capsys):
    class NoHelp(FakeCli):
        def __call__(self, cmd, **kw):
            if cmd[-1] == "--help":
                self.calls.append(cmd[1:])
                return SimpleNamespace(returncode=1, stdout="", stderr="unknown option")
            return super().__call__(cmd, **kw)
    rc, out = capture(tmp_path, make_project(tmp_path / "proj"), NoHelp())
    assert rc == 0
    assert json.loads((out / "Demo Board-thomson-export-drc.json").read_text())[
        "zones_refilled"] is False


def test_help_printed_to_stderr_still_counts():
    def runner(cmd, **kw):
        return SimpleNamespace(returncode=0, stdout="", stderr="Usage: [--refill-zones]")
    assert kc.KiCadCli("kicad-cli", runner).has_option("--refill-zones", "pcb", "drc")


def test_zones_are_not_asked_about_when_nothing_uses_them(tmp_path, capsys):
    fake = FakeCli(options=())
    rc, _ = capture(tmp_path, make_project(tmp_path / "proj"), fake, "--skip-checks",
                    verb="brd")
    assert rc == 0 and not any(c[-1] == "--help" for c in fake.calls)
    assert "no --refill-zones" not in capsys.readouterr().err


def test_silkscreen_views_leave_out_the_drill_holes():
    plan = {suffix: extra for suffix, _, extra in kc.board_plan(["F.Cu", "B.Cu"])}
    for side in ("top", "bot"):
        extra = plan[f"-img-silk-{side}.png"]
        assert extra[extra.index("--drill-shape-opt") + 1] == "0"
    assert plan["-img-cu-L1-F_Cu.png"] == []


def _hier(root: Path, sheets: dict, root_page="1"):
    """A hierarchy: ``sheets`` maps file -> [(sheet name, child file, pages by parent path)]."""
    root.mkdir(parents=True, exist_ok=True)
    uuids = {}
    def uuid(key):
        return uuids.setdefault(key, f"{len(uuids):08d}-0000-0000-0000-000000000000")
    for fname in sheets:
        uuid(fname)          # files first: the root is 00000000-…
    for fname, children in sheets.items():
        body = "".join(
            f'(sheet (uuid "{uuid((fname, name))}") (property "Sheetname" "{name}") '
            f'(property "Sheetfile" "{child}") (instances (project "P" '
            + "".join(f'(path "{path}" (page "{page}"))' for path, page in pages(uuid).items())
            + ")))" for name, child, pages in children)
        tail = f'(sheet_instances (path "/" (page "{root_page}")))' if fname == "P.kicad_sch" else ""
        (root / fname).write_text(f'(kicad_sch (uuid "{uuid(fname)}") {body} {tail})')
    return root / "P.kicad_sch", uuid


def test_page_order_comes_from_the_hierarchy_not_the_names(tmp_path):
    r = "/00000000-0000-0000-0000-000000000000"
    sch, _ = _hier(tmp_path, {
        "P.kicad_sch": [("Zeta", "z.kicad_sch", lambda u: {r: "2"}),
                        ("Alpha", "a.kicad_sch", lambda u: {r: "10"}),
                        ("Amp L", "amp.kicad_sch", lambda u: {r: "3"}),
                        ("Amp R", "amp.kicad_sch", lambda u: {r: "9"})],
        "z.kicad_sch": [], "a.kicad_sch": [], "amp.kicad_sch": [],
    })
    assert [(p, n) for p, n in kc.sheet_pages(sch)] == [
        ("1", ()), ("2", ("Zeta",)), ("3", ("Amp L",)), ("9", ("Amp R",)), ("10", ("Alpha",))]


def test_a_reused_sheet_gets_a_page_per_use_down_the_tree(tmp_path):
    r = "/00000000-0000-0000-0000-000000000000"
    sch, uuid = _hier(tmp_path, {
        "P.kicad_sch": [("Ch1", "ch.kicad_sch", lambda u: {r: "2"}),
                        ("Ch2", "ch.kicad_sch", lambda u: {r: "4"})],
        "ch.kicad_sch": [("Filter", "f.kicad_sch",
                          lambda u: {f"{r}/{u(('P.kicad_sch', 'Ch1'))}": "3",
                                     f"{r}/{u(('P.kicad_sch', 'Ch2'))}": "5"})],
        "f.kicad_sch": [],
    })
    assert [n for _, n in kc.sheet_pages(sch)] == [
        (), ("Ch1",), ("Ch1", "Filter"), ("Ch2",), ("Ch2", "Filter")]


def test_a_custom_drawing_sheet_without_page_numbers_keeps_the_order(tmp_path):
    """No "Id: n/m" in the renders (a custom drawing sheet): the hierarchy decides."""
    pro = make_project(tmp_path / "proj")
    class NoId(FakeCli):
        def __call__(self, cmd, **kw):
            res = super().__call__(cmd, **kw)
            if cmd[1:4] == ["sch", "export", "svg"]:
                raw = Path(cmd[cmd.index("-o") + 1])
                for f in raw.glob("*.svg"):
                    f.write_text(SVG % f.stem)
            return res
    rc, out = capture(tmp_path, pro, NoId(sheets=("Demo Board-Power", "Demo Board")))
    assert rc == 0
    assert "Demo Board-Power" not in (out / "Demo Board-img-sch-p1.png").read_text()
    assert "Demo Board-Power" in (out / "Demo Board-img-sch-p2.png").read_text()


def test_printed_page_numbers_need_not_run_from_one(tmp_path):
    """Pages 1, 3, 10 (the designer's numbers, printed "Id: 10/3"): sorted as numbers."""
    for stem, page in (("P", "1"), ("P-B", "10"), ("P-A", "3")):
        (tmp_path / f"{stem}.svg").write_text(SVG % f"Id: {page}/3")
    class Cli:
        def run(self, *args, what):
            out = Path(args[args.index("-o") + 1])
            for f in tmp_path.glob("*.svg"):
                (out / f.name).write_text(f.read_text())
    (tmp_path / "t").mkdir()
    made = kc.images_schematic(Cli(), tmp_path / "P.kicad_sch", "P", tmp_path / "t")
    assert [m.read_text().split("Id: ")[1][:2] for m in made] == ["1/", "3/", "10"]


def test_renders_use_kicads_own_colours_not_the_designers_theme(tmp_path):
    fake = FakeCli()
    rc, _ = capture(tmp_path, make_project(tmp_path / "proj"), fake)
    exports = [c for c in fake.calls if "export" in c and "svg" in c and "--help" not in c]
    assert exports and all(c[c.index("--theme") + 1] == "_builtin_default" for c in exports)


def test_a_board_without_a_schematic_skips_the_parity_check(tmp_path):
    pro = make_project(tmp_path / "proj")
    pro.with_suffix(".kicad_sch").unlink()
    fake = FakeCli()
    rc, out = capture(tmp_path, pro, fake)
    assert rc == 0
    drc = next(c for c in fake.calls if c[:2] == ["pcb", "drc"] and "-o" in c)
    assert "--schematic-parity" not in drc
    doc = json.loads((out / "Demo Board-thomson-export-drc.json").read_text())
    assert doc["schematic_parity_checked"] is False


def test_a_shared_fusion_copper_json_never_sets_a_kicad_boards_weight(tmp_path, capsys):
    """exports/_shared/copper.json is for Fusion boards: its "Top" and layer
    numbers ("2" is a Fusion inner layer, KiCad's B.Cu) must not apply."""
    pro = make_project(tmp_path / "p", stackup=False)
    shared = tmp_path / "exports" / "_shared"
    shared.mkdir(parents=True)
    (shared / "copper.json").write_text('{"default_oz": 2, "layers": {"Top": 3, "2": 0.5}}')
    out = tmp_path / "exports" / "Demo_Board"
    out.mkdir()
    stack = kc.build_stack(pro.with_suffix(".kicad_pcb"), pro, out, "Demo Board")
    assert [(e["copper_oz"], e["copper_oz_source"]) for e in stack["copper_stack"]] == [
        (1.0, "kicad_default")] * 2
    (out / "copper.json").write_text('{"layers": {"2": 0.5, "B.Cu": 2}}')
    stack = kc.build_stack(pro.with_suffix(".kicad_pcb"), pro, out, "Demo Board")
    cu = {e["layer_name"]: e for e in stack["copper_stack"]}
    assert (cu["B.Cu"]["copper_oz"], cu["F.Cu"]["copper_oz_source"]) == (2, "kicad_default")
    assert "'2' is not a copper layer of this board" in capsys.readouterr().err


def test_copper_json_may_use_the_designers_layer_names(tmp_path):
    pro = make_project(tmp_path / "p", stackup=False)
    pcb = pro.with_suffix(".kicad_pcb")
    pcb.write_text(pcb.read_text().replace('(2 "B.Cu" signal)', '(2 "B.Cu" signal "GND")'))
    out = tmp_path / "out"
    out.mkdir()
    (out / "copper.json").write_text('{"default_oz": 1, "layers": {"GND": 2}}')
    stack = kc.build_stack(pcb, pro, out, "Demo Board")
    cu = {e["layer_name"]: e for e in stack["copper_stack"]}
    assert cu["B.Cu"]["user_name"] == "GND" and cu["B.Cu"]["copper_oz"] == 2
    assert cu["F.Cu"]["copper_oz"] == 1


def test_title_block_variables_are_filled_from_the_project(tmp_path):
    pro = make_project(tmp_path / "p")
    pro.write_text(json.dumps(dict(PRO, text_variables={"REV": "C2"})))
    sch = pro.with_suffix(".kicad_sch")
    sch.write_text(sch.read_text().replace('(rev "B")', '(rev "${REV}")')
                   .replace('(title "Demo board")', '(title "${NOPE} board")'))
    info = kc.document_info(sch, kc.KiCadCli("kicad-cli", FakeCli()))
    assert info["version"] == "C2" and info["title"] == "${NOPE} board"


def test_files_from_a_newer_kicad_are_named_when_kicad_cli_fails(tmp_path, capsys):
    pro = make_project(tmp_path / "proj")
    sch = pro.with_suffix(".kicad_sch")
    sch.write_text(sch.read_text().replace('(generator "eeschema")',
                                           '(generator "eeschema") (generator_version "10.99")'))
    rc, _ = capture(tmp_path, pro, FakeCli(fail="erc"))
    err = capsys.readouterr().err
    assert rc == 2 and "Demo Board.kicad_sch (KiCad 10.99) saved by a newer KiCad" in err


def test_the_newest_installed_kicad_is_picked(tmp_path, monkeypatch):
    for v in ("9.0", "10.0", "8.0"):
        (tmp_path / v / "bin").mkdir(parents=True)
        (tmp_path / v / "bin" / "kicad-cli").write_text("")
    monkeypatch.delenv("KICAD_CLI", raising=False)
    monkeypatch.setattr(kc.shutil, "which", lambda name: None)
    plat = "linux" if sys.platform.startswith("linux") else sys.platform
    monkeypatch.setattr(kc, "CLI_CANDIDATES", {plat: [str(tmp_path / "*" / "bin" / "kicad-cli")]})
    assert Path(kc.find_kicad_cli()).parent.parent.name == "10.0"


def test_a_bare_command_name_is_looked_up_on_path(tmp_path, monkeypatch):
    monkeypatch.setattr(kc.shutil, "which", lambda name: "/opt/x/kicad-cli" if name == "kcli" else None)
    assert kc.find_kicad_cli("kcli") == "/opt/x/kicad-cli"


def test_an_old_kicad_cli_is_refused(tmp_path, capsys):
    rc, _ = capture(tmp_path, make_project(tmp_path / "proj"), FakeCli(version="8.0.5"))
    assert rc == 2 and "needs KiCad 9 or later" in capsys.readouterr().err
    assert not (tmp_path / "exports" / "Demo_Board").exists()


def test_a_hung_kicad_cli_times_out(tmp_path, capsys):
    def runner(cmd, **kw):
        if cmd[1] == "version":
            return SimpleNamespace(returncode=0, stdout="10.0.9", stderr="")
        assert kw["timeout"] == 5
        raise subprocess.TimeoutExpired(cmd, kw["timeout"])
    rc, _ = capture(tmp_path, make_project(tmp_path / "proj"), runner, "--timeout", "5")
    assert rc == 2 and "more than 5 s" in capsys.readouterr().err


def test_an_unreadable_check_report_stops_the_capture_cleanly(tmp_path, capsys):
    rc, _ = capture(tmp_path, make_project(tmp_path / "proj"), FakeCli(report="{half"))
    assert rc == 2 and "no readable ERC report" in capsys.readouterr().err


def test_sch_and_brd_verbs_render_nothing_and_keep_the_renders(tmp_path):
    pro = make_project(tmp_path / "proj")
    rc, out = capture(tmp_path, pro, FakeCli())
    renders = sorted(p.name for p in out.iterdir() if "-img-" in p.name)
    fake = FakeCli()
    rc, out = capture(tmp_path, pro, fake, verb="sch")
    assert rc == 0
    assert not any(c[1:3] == ["export", "svg"] or c[:2] == ["pcb", "render"] for c in fake.calls)
    assert sorted(p.name for p in out.iterdir() if "-img-" in p.name) == renders


def test_board_options_need_the_all_verb():
    for argv in (["brd", "--no-board"], ["images", "--no-board"], ["sch", "--skip-images"]):
        with pytest.raises(SystemExit):
            kc.build_args(argv)


def test_layers_without_a_thickness_take_copper_json(tmp_path):
    pro = make_project(tmp_path / "p")
    pcb = pro.with_suffix(".kicad_pcb")
    pcb.write_text(pcb.read_text().replace('(layer "B.Cu" (type "copper") (thickness 0.035))',
                                           '(layer "B.Cu" (type "copper"))'))
    out = tmp_path / "out"
    out.mkdir()
    (out / "copper.json").write_text('{"layers": {"B.Cu": 0.5}}')
    stack = kc.build_stack(pcb, pro, out, "Demo Board")
    cu = {e["layer_name"]: e for e in stack["copper_stack"]}
    assert cu["F.Cu"]["copper_oz"] == 2.0 and cu["B.Cu"]["copper_oz"] == 0.5
    assert stack["copper_weight_source"].startswith("board stackup (Demo Board.kicad_pcb) for F.Cu")
    assert "copper.json in the export folder" in stack["copper_weight_source"]
    assert [cu[n]["copper_oz_source"] for n in ("F.Cu", "B.Cu")] == ["stackup", "copper.json"]


def test_nominal_weights():
    assert kc.nominal_oz(0.0152 / kc.MM_PER_OZ) == 0.5
    assert kc.nominal_oz(1.0) == 1 and kc.nominal_oz(2.03) == 2
    assert kc.nominal_oz(1.5) is None


def test_the_check_summary_names_every_open_item():
    line, warning = kc.check_summary("DRC", kc.drc_doc(DRC))
    assert "3 active (2 error(s), 1 unconnected)" in line
    assert warning.startswith("WARNING: DRC has 3 unexcluded item(s)")
    only_waived = kc.erc_doc(dict(ERC, sheets=[{"path": "/", "violations": ERC["sheets"][0]["violations"][1:]}]))
    assert kc.check_summary("ERC", only_waived)[1] is None


# ---------------------------------------------------------------------------
# Review pipeline, validator, proof
# ---------------------------------------------------------------------------

def test_run_review_captures_a_kicad_project(tmp_path, monkeypatch):
    from test_native_platform import _copy_repo_subset
    pro = make_project(tmp_path / "proj")
    repo = tmp_path / "repo"
    _copy_repo_subset(repo)
    (repo / "exports").mkdir(parents=True, exist_ok=True)
    seen = {}

    def fake_run(args, runner=None):
        seen["argv"] = (args.verb, args.project, args.no_board)
        folder = repo / "exports" / "Demo_Board"
        folder.mkdir()
        (folder / "Demo Board-thomson-export-sch.json").write_text("{}")
        (folder / "Demo Board-thomson-export-brd.json").write_text("{}")
        args._resolved_out = folder
        return 0

    monkeypatch.setattr(kc, "run", fake_run)
    monkeypatch.setattr(run_review, "REPO_ROOT", repo)
    monkeypatch.setattr(run_review, "find_claude", lambda: "fake")
    monkeypatch.setattr(run_review, "preflight", lambda: None)
    monkeypatch.setattr(run_review.gen_context, "write_bundle", lambda *a: None)
    monkeypatch.setattr(run_review, "resolve_model", lambda *a: None)
    monkeypatch.delenv("THOMSONLINT_NO_CAPTURE", raising=False)
    monkeypatch.chdir(repo)
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=7)

    cwd = os.getcwd()
    try:
        assert run_review.main(["--kicad", str(pro)], runner=runner) == 7
    finally:
        os.chdir(cwd)
    assert seen["argv"] == ("all", str(pro), False)
    prompt = calls[0][2]
    assert "captured from KiCad just before this run" in prompt
    assert "exports/Demo_Board/Demo Board-thomson-export-brd.json" in prompt


def test_a_schematic_review_captures_the_kicad_project_without_its_board(tmp_path, monkeypatch):
    seen = {}

    def fake_run(args, runner=None):
        seen["argv"] = (args.verb, args.no_board)
        args._resolved_out = tmp_path / "Demo_Board"
        return 2            # stop there: only the arguments matter
    monkeypatch.setattr(kc, "run", fake_run)
    with pytest.raises(run_review.PipelineError):
        run_review.capture_from_kicad(str(tmp_path), None, scope="sch")
    assert seen["argv"] == ("all", True)
    with pytest.raises(run_review.PipelineError):
        run_review.capture_from_kicad(str(tmp_path), None, scope="brd")
    assert seen["argv"] == ("all", False)


def test_run_review_stops_before_spending_when_kicad_cli_fails(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(kc, "run", lambda args, runner=None: 2)
    with pytest.raises(run_review.PipelineError, match="KiCad capture failed"):
        run_review.capture_from_kicad(str(tmp_path), None)


def test_board_only_renders_are_out_of_a_schematic_reviews_scope():
    for name in ("d-img-3d-top.png", "d-img-silk-top.png", "d-img-cu-L1-F_Cu.png"):
        assert validate_findings.out_of_scope(Path(name), "schematic")
    assert not validate_findings.out_of_scope(Path("d-img-sch-p1.png"), "schematic")


def test_the_proof_names_a_kicad_capture(tmp_path):
    doc = {"available": True, "tool": "kicad", "name": "secret.kicad_sch"}
    sch = tmp_path / "x-thomson-export-sch.json"
    brd = tmp_path / "x-thomson-export-brd.json"
    sch.write_text(json.dumps({"project": {"document": doc}}))
    brd.write_text(json.dumps({"document": doc}))
    export, _ = review_proof.design_export([brd, sch])
    assert export["source"] == "kicad_capture" and export["fusion_build"] is None
    brd.write_text(json.dumps({"document": {"available": True, "fusion_build": "2707.1.23"}}))
    export, _ = review_proof.design_export([brd, sch])
    assert export["source"] == "unknown"        # a mix says nothing


# ---------------------------------------------------------------------------
# The real kicad-cli, where KiCad is installed
# ---------------------------------------------------------------------------

def _real_cli():
    try:
        return kc.find_kicad_cli()
    except CaptureError:
        return None


@pytest.mark.kicad_cli
@pytest.mark.skipif(_real_cli() is None, reason="kicad-cli not installed")
def test_capture_with_the_real_kicad_cli(tmp_path):
    import hashlib
    pro = make_project(tmp_path / "proj")
    def hashes():
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                for p in pro.parent.iterdir() if p.is_file()}
    before = hashes()
    args = kc.build_args(["all", str(pro), "--render-width", "320", "--render-height", "240",
                          "--brd-dpi", "300"])
    args.exports_root = str(tmp_path / "exports")
    assert kc.run(args) == 0
    out = Path(args._resolved_out)
    for suffix in ("thomson-export-sch.json", "thomson-export-erc.json",
                   "thomson-export-brd.json", "thomson-export-stack.json",
                   "thomson-export-drc.json", "img-sch-p1.png", "img-cu-L1-F_Cu.png",
                   "img-cu-L2-B_Cu.png", "img-silk-top.png", "img-silk-bot.png"):
        assert (out / f"Demo Board-{suffix}").is_file(), suffix
    # The real drawing sheet prints the page numbers the order comes from.
    from PIL import Image  # noqa: F401  (the renders are real PNGs)
    assert [p.name for p in sorted(out.glob("*-img-sch-p*.png"))] == [
        "Demo Board-img-sch-p1.png", "Demo Board-img-sch-p2.png"]
    drc = json.loads((out / "Demo Board-thomson-export-drc.json").read_text())
    assert drc["kicad_version"] and drc["ran_at_capture"] is True
    # Zones are refilled where kicad-cli can, and only in memory.
    cli = kc.KiCadCli(_real_cli())
    assert drc["zones_refilled"] is kc.refills_zones(cli)
    # Every kicad-cli command writes a .kicad_prl (local view settings) when
    # there is none, as KiCad does on opening a project: not the capture's doing.
    after = hashes()
    assert {k: after[k] for k in before} == before and set(after) - set(before) <= {
        "Demo Board.kicad_prl"}
    sch = json.loads((out / "Demo Board-thomson-export-sch.json").read_text())
    assert sch["nets_source"] == kc.kx.NETS_FROM_SCHEMATIC
    assert sch["nets"] == []        # the test schematic has no symbols, whatever the board has
