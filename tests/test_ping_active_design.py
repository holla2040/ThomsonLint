"""ping names the design of the selected tab, not whatever reads return (#28)."""

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import fusion_bridge as fb  # noqa: E402


class TabBridge:
    """Two designs open; electronics reads always return 'Other'."""

    host = "127.0.0.1"

    def __init__(self, tab):
        self.tab = tab

    def execute_script(self, _src):
        if self.tab is None:
            return {"success": False, "error": "command dialog is open"}
        return {"success": True, "message": "THOMSONLINT_TAB " + json.dumps(self.tab)}

    def design_name(self):
        return "Other"

    def read_all(self, entity):
        assert entity == "electronics.Sheet"
        return [{"number": 1}, {"number": 2}]


def ping(monkeypatch, capsys, tab):
    monkeypatch.setattr(fb, "_bridge", lambda _args: TabBridge(tab))
    code = fb.cmd_ping(SimpleNamespace())
    return code, capsys.readouterr()


def test_board_ping_with_no_readable_schematic(monkeypatch, capsys):
    monkeypatch.setattr(TabBridge, "design_name", lambda self: None)

    def boards(self, entity):
        assert entity == "electronics.Board"
        return [{"name": "C:/tmp/Power.brd"}]

    monkeypatch.setattr(TabBridge, "read_all", boards)
    code, io = ping(monkeypatch, capsys, {"name": "Power", "type": "fbrd"})
    assert code == 0 and "design 'Power'" in io.out and "board editor active" in io.out


def test_design_tab_names_its_own_schematic(monkeypatch, capsys):
    code, io = ping(monkeypatch, capsys,
                    {"name": "Power project", "type": "fprj", "schematics": ["Power sch"]})
    assert code == 0
    assert "design 'Power'" in io.out and "Other" not in io.out


def test_design_tab_without_schematic_is_not_ok(monkeypatch, capsys):
    code, io = ping(monkeypatch, capsys, {"name": "Empty", "type": "fprj", "schematics": []})
    assert code == 3 and "no schematic" in io.err and io.out == ""


@pytest.mark.parametrize("name", ["Other sch", "other", "Other sch v12", "Other"])
def test_schematic_tab_uses_reads(monkeypatch, capsys, name):
    code, io = ping(monkeypatch, capsys, {"name": name, "type": "fsch"})
    assert code == 0 and "design 'Other', 2 sheet(s)" in io.out and io.err == ""


def test_reads_of_another_design_are_said(monkeypatch, capsys):
    # The capture refuses to trust such reads too (read_source_matches).
    code, io = ping(monkeypatch, capsys, {"name": "Power sch", "type": "fsch"})
    assert code == 0 and "design 'Other'" in io.out
    assert "selected tab is 'Power sch'" in io.err and "return 'Other'" in io.err
    monkeypatch.setattr(TabBridge, "design_name", lambda self: None)
    monkeypatch.setattr(TabBridge, "read_all", lambda self, e: [{"name": "C:/tmp/Other brd.brd"}])
    code, io = ping(monkeypatch, capsys, {"name": "Power brd", "type": "fbrd"})
    assert code == 0 and "return 'Other brd'" in io.err
    code, io = ping(monkeypatch, capsys, {"name": "Other brd", "type": "fbrd"})
    assert code == 0 and io.err == ""


@pytest.mark.parametrize("tab, design, same", [
    ("Widget (Rev/2)", "Widget (Rev_2)", True),         # no file can be called that
    ("Power v2 sch v7", "Power v2", True), ("Power v2", "Power v2", True),
    ("Power v2 sch", "Power v2", True),
    ("Caf\u00e9 sch", "Cafe\u0301", True),               # macOS file names
    ("Power v2 sch", "Power v3", False), ("Power", "Power v2", False)])
def test_when_a_tab_and_the_reads_are_one_design(monkeypatch, capsys, tab, design, same):
    monkeypatch.setattr(TabBridge, "design_name", lambda self: design)
    code, io = ping(monkeypatch, capsys, {"name": tab, "type": "fsch"})
    assert code == 0 and (io.err == "") is same


class ScriptBridge(TabBridge):
    """Really runs the discovery script, against a fake Fusion."""

    def __init__(self, document):
        self.document = document

    def execute_script(self, src):
        import contextlib
        import io
        import types
        adsk, core = types.ModuleType("adsk"), types.ModuleType("adsk.core")
        core.Application = SimpleNamespace(get=lambda: SimpleNamespace(
            activeDocument=self.document))
        adsk.core = core
        out, saved = io.StringIO(), {k: sys.modules.get(k) for k in ("adsk", "adsk.core")}
        sys.modules.update({"adsk": adsk, "adsk.core": core})
        try:
            with contextlib.redirect_stdout(out):
                space = {}
                exec(compile(src, "<tab>", "exec"), space)
                space["run"](None)
        finally:
            for k, v in saved.items():
                sys.modules.pop(k) if v is None else sys.modules.__setitem__(k, v)
        return {"success": True, "message": "leaked line\n" + out.getvalue()}


def test_the_tab_is_found_by_running_the_script():
    kid = lambda name, ext: SimpleNamespace(name=name, fileExtension=ext)
    doc = lambda name, ext, kids=(): SimpleNamespace(name=name, dataFile=SimpleNamespace(
        fileExtension=ext, childReferences=list(kids)))
    tab = lambda d: fb.active_tab(ScriptBridge(d))
    assert tab(doc("P", "fprj", [kid("P brd", "fbrd"), kid("P sch", "fsch")])) == {
        "name": "P", "type": "fprj", "schematics": ["P sch"]}
    assert tab(doc("P sch", "fsch")) == {"name": "P sch", "type": "fsch"}
    assert tab(SimpleNamespace(name="Untitled", dataFile=None)) == {"name": "Untitled", "type": None}
    assert tab(None) == {"name": None, "type": None}


@pytest.mark.parametrize("message", [
    "THOMSONLINT_TAB {not json", "THOMSONLINT_TAB ", "THOMSONLINT_TAB [1]", "something else", ""])
def test_a_malformed_answer_is_an_unknown_tab(monkeypatch, capsys, message):
    monkeypatch.setattr(TabBridge, "execute_script",
                        lambda self, src: {"success": True, "message": message})
    code, io = ping(monkeypatch, capsys, None)
    assert code == 0 and "could not check" in io.err and "design 'Other'" in io.out


def test_unexpected_tab_fields_do_not_crash(monkeypatch, capsys):
    code, io = ping(monkeypatch, capsys, {"title": "x"})
    assert code == 0 and "may not be" in io.err
    code, io = ping(monkeypatch, capsys, {"name": "P", "type": "fprj"})
    assert code == 3 and "no schematic" in io.err


@pytest.mark.parametrize("tab", [None, {"name": "Power 3D", "type": "f3d"}])
def test_warns_when_the_selected_design_is_uncertain(monkeypatch, capsys, tab):
    code, io = ping(monkeypatch, capsys, tab)
    assert code == 0 and "may not be" in io.err and "design 'Other'" in io.out
    assert ("Power 3D" if tab else "could not check") in io.err
