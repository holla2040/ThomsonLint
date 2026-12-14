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


def test_schematic_tab_uses_reads(monkeypatch, capsys):
    code, io = ping(monkeypatch, capsys, {"name": "Power sch", "type": "fsch"})
    assert code == 0 and "design 'Other', 2 sheet(s)" in io.out and io.err == ""


@pytest.mark.parametrize("tab", [None, {"name": "Power 3D", "type": "f3d"}])
def test_warns_when_the_selected_design_is_uncertain(monkeypatch, capsys, tab):
    code, io = ping(monkeypatch, capsys, tab)
    assert code == 0 and "may not be" in io.err and "design 'Other'" in io.out
    assert ("Power 3D" if tab else "could not check") in io.err
