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
        return [{"number": 1}]


def ping(monkeypatch, capsys, tab):
    monkeypatch.setattr(fb, "_bridge", lambda _args: TabBridge(tab))
    code = fb.cmd_ping(SimpleNamespace())
    return code, capsys.readouterr()


def test_design_tab_names_its_own_schematic(monkeypatch, capsys):
    code, io = ping(monkeypatch, capsys,
                    {"name": "Power project", "type": "fprj", "schematics": ["Power sch"]})
    assert code == 0
    assert "design 'Power'" in io.out and "Other" not in io.out


def test_design_tab_without_schematic_is_not_ok(monkeypatch, capsys):
    code, io = ping(monkeypatch, capsys, {"name": "Empty", "type": "fprj", "schematics": []})
    assert code == 3 and "no schematic" in io.err and io.out == ""


def test_schematic_tab_uses_reads(monkeypatch, capsys):
    code, io = ping(monkeypatch, capsys, {"name": "Other sch", "type": "fsch"})
    assert code == 0 and "design 'Other', 1 sheet(s)" in io.out and io.err == ""


@pytest.mark.parametrize("tab", [None, {"name": "Power 3D", "type": "f3d"}])
def test_warns_when_the_selected_design_is_uncertain(monkeypatch, capsys, tab):
    code, io = ping(monkeypatch, capsys, tab)
    assert code == 0 and "may not be" in io.err
