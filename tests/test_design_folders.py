"""Per-design folders, run history, previews, document version info and the
multi-sheet latch fix (PR #16 / issues #17-#20 feedback).

Nothing here talks to Fusion: the bridge is faked.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import fusion_export as fx  # noqa: E402
import gen_report  # noqa: E402
import run_review  # noqa: E402


# ---------------------------------------------------------------------------
# Design folder name
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("name, key", [
    ("comet sch", "comet"),
    ("comet brd.brd", "comet"),
    ("Actuator_Controller", "Actuator_Controller"),
    ("Actuator Controller v12", "Actuator_Controller"),
    ("Pendant 2 IO Schematic", "Pendant_2_IO"),
    ("Pendant 2 IO Board", "Pendant_2_IO"),
    ("my-pcb", "my"),
    ("sch", "sch"),            # nothing left to strip
    ("batch", "batch"),        # 'sch' must be a separate word
])
def test_design_key(name, key):
    assert fx.design_key(name) == key


# ---------------------------------------------------------------------------
# History: the previous run moves aside, datasheets stay
# ---------------------------------------------------------------------------

def _touch(p: Path, text="x"):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_archive_moves_previous_run_and_keeps_datasheets(tmp_path):
    out = tmp_path / "exports" / "comet"
    for n in ["comet_sch-thomson-export-sch.json", "comet_brd-thomson-export-brd.json",
              "comet_brd-thomson-export-stack.json", "comet_brd-thomson-export-drc.json",
              "comet_sch-img-sch-p3.png", "comet_brd-img-silk-top.png",
              "comet-findings.json", "comet-review.html"]:
        _touch(out / n)
    _touch(out / "preview" / "comet_sch-img-sch-p3.png")
    pdf = _touch(out / "Boost - MT3608 - SOT23-6 - C84817.pdf")

    moved = fx.archive_previous(out, "comet", fx.ARCHIVE_KINDS["all"], "20261130-120000")

    hist = out / "history" / "20261130-120000"
    assert len(moved) == 9
    assert (hist / "comet_sch-img-sch-p3.png").is_file()          # stale sheet 3
    assert (hist / "comet_brd-thomson-export-drc.json").is_file()  # stale DRC
    assert (hist / "preview" / "comet_sch-img-sch-p3.png").is_file()
    assert (hist / "comet-findings.json").is_file()
    assert pdf.is_file()                                           # datasheet stays
    assert sorted(p.name for p in out.iterdir()) == sorted([pdf.name, "history", "preview"])


def test_archive_never_touches_other_designs_in_a_flat_folder(tmp_path):
    flat = tmp_path / "exports"
    mine = _touch(flat / "temp_sch-thomson-export-sch.json")
    other = _touch(flat / "temperature-thomson-export-sch.json")
    other2 = _touch(flat / "comet_sch-thomson-export-sch.json")
    moved = fx.archive_previous(flat, "temp", ("sch",), "s")
    assert moved == [flat / "history" / "s" / mine.name]
    assert other.is_file() and other2.is_file()


def test_archive_only_the_kinds_this_verb_rewrites(tmp_path):
    out = tmp_path / "d"
    sch = _touch(out / "d_sch-thomson-export-sch.json")
    brd = _touch(out / "d_brd-thomson-export-brd.json")
    fx.archive_previous(out, "d", fx.ARCHIVE_KINDS["brd"], "s")
    assert sch.is_file() and not brd.exists()


def test_history_folder_is_named_after_the_archived_run(tmp_path):
    # Issue #24: the folder used to carry the time of the move, so the
    # previous run looked like today's.
    out = tmp_path / "d"
    _touch(out / "d-thomson-export-brd.json",
           json.dumps({"export_date": "11/30/2026 9:47 PM"}))
    _touch(out / "d-thomson-export-sch.json",
           json.dumps({"export_date": "11/30/2026 9:48 PM"}))
    _touch(out / "d-findings.json")
    moved = fx.archive_previous(out, "d", fx.ARCHIVE_KINDS["all"])
    assert {p.parent.name for p in moved} == {"20261130-214700"}


def test_history_folder_falls_back_to_file_time(tmp_path):
    out = tmp_path / "d"
    f = _touch(out / "d-findings.json")
    t = 1764567000  # fixed mtime
    os.utime(f, (t, t))
    moved = fx.archive_previous(out, "d", fx.ARCHIVE_KINDS["all"])
    import time as _t
    assert moved[0].parent.name == _t.strftime("%Y%m%d-%H%M%S", _t.localtime(t))


def test_history_folder_never_merges_into_an_existing_one(tmp_path):
    out = tmp_path / "d"
    doc = json.dumps({"export_date": "11/30/2026 9:47 PM"})
    _touch(out / "d-thomson-export-brd.json", doc)
    fx.archive_previous(out, "d", fx.ARCHIVE_KINDS["brd"])
    _touch(out / "d-thomson-export-brd.json", doc)
    moved = fx.archive_previous(out, "d", fx.ARCHIVE_KINDS["brd"])
    assert moved[0].parent.name == "20261130-214700-2"
    assert (out / "history" / "20261130-214700" / "d-thomson-export-brd.json").is_file()


def test_archive_on_empty_or_missing_folder(tmp_path):
    assert fx.archive_previous(tmp_path / "nope", "d", ("sch",), "s") == []
    (tmp_path / "e").mkdir()
    assert fx.archive_previous(tmp_path / "e", "d", ("sch",), "s") == []
    assert not (tmp_path / "e" / "history").exists()


# ---------------------------------------------------------------------------
# Previews
# ---------------------------------------------------------------------------

def test_previews_are_small_copies_inside_the_design_folder(tmp_path):
    Image = pytest.importorskip("PIL.Image")
    src = tmp_path / "comet_sch-img-sch-p1.png"
    Image.new("RGB", (6000, 3000), "white").save(src)
    made = fx.make_previews([src], tmp_path, max_px=2000)
    assert made == [tmp_path / "preview" / src.name]
    with Image.open(made[0]) as im:
        assert im.size == (2000, 1000)
    assert src.stat().st_size > 0  # original untouched


def test_previews_skip_unreadable_images(tmp_path, capsys):
    pytest.importorskip("PIL.Image")
    bad = tmp_path / "x-img-sch-p1.png"
    bad.write_bytes(b"not a png")
    assert fx.make_previews([bad], tmp_path) == []
    assert "no preview" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Document version info (#17) and unsaved-changes tracking (#19)
# ---------------------------------------------------------------------------

def test_parse_doc_info():
    msg = ('noise\nTHOMSONLINT_DOC {"name": "comet sch", "unsaved_changes": false, '
           '"version": 7, "latest_version": 7, "saved_at": 1793417050, '
           '"saved_by": "A User"}\n')
    info = fx.parse_doc_info(msg)
    assert info["version"] == 7 and info["saved_by"] == "A User"
    assert info["saved_at"] == "2026-10-31T03:24:10Z"
    assert fx.parse_doc_info("nothing here") is None


class DocBridge:
    def __init__(self, script_result, open_docs=()):
        self.script_result = script_result
        self.open_docs = list(open_docs)

    def execute_script(self, _src):
        return self.script_result

    def call_tool(self, name, args):
        assert name == "fusion_mcp_read" and args["operation"] == "open"
        return {"results": self.open_docs}


def test_document_info_records_why_when_unavailable():
    exp = fx.Exporter(DocBridge({"success": False, "error": "command dialog is open"}))
    assert exp.document_info() == {"available": False, "reason": "command dialog is open"}
    ok = fx.Exporter(DocBridge({"success": True, "message":
                                'THOMSONLINT_DOC {"name": "a", "unsaved_changes": true}'}))
    assert ok.document_info() == {"name": "a", "unsaved_changes": True, "available": True}


def test_finalize_records_end_state_and_warns(tmp_path, capsys):
    bridge = DocBridge(None, open_docs=[{"name": "d sch", "isModified": True},
                                        {"name": "d brd", "isModified": False}])
    exp = fx.Exporter(bridge)
    sch_info = {"available": True, "name": "d sch", "unsaved_changes": False}
    brd_info = {"available": True, "name": "d brd", "unsaved_changes": False}
    sch_doc = {"project": {"document": sch_info}}
    brd_doc = {"document": brd_info}
    args = SimpleNamespace(_written=[(tmp_path / "s.json", sch_doc, sch_info),
                                     (tmp_path / "b.json", brd_doc, brd_info)])
    fx.finalize_documents(exp, args)
    assert json.loads((tmp_path / "s.json").read_text())["project"]["document"][
        "unsaved_changes_at_end"] is True
    assert json.loads((tmp_path / "b.json").read_text())["document"][
        "unsaved_changes_at_end"] is False
    assert "'d sch' had no unsaved changes before the capture" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Multi-sheet latch fix (#18): never re-open the sheet that is already open
# ---------------------------------------------------------------------------

class EditorBridge:
    """Tracks the active editor/sheet; flags any EDIT that is a no-op."""

    def __init__(self, sheets: int, start_sheet: int, has_board=True):
        self.sheets = sheets
        self.active = ("sch", start_sheet)
        self.has_board = has_board
        self.noop_edits: list[str] = []
        self.commands: list[str] = []

    def read(self, entity, obj=None):
        offset = ((obj or {}).get("pagination") or {}).get("offset", 0)
        items = []
        if offset == 0:
            if entity == "electronics.Sheet" and self.active[0] == "sch":
                items = [{"number": i} for i in range(1, self.sheets + 1)]
            elif entity == "electronics.Board" and self.active[0] == "brd":
                items = [{"name": "d brd"}]
        return {"coordinate_unit": "mm", "items": items}

    def execute_script(self, _src):
        return {"success": True}

    def run_eagle(self, command):
        self.commands.append(command)
        for part in command.split(";"):
            part = part.strip()
            if part.startswith("SET CONFIRM"):
                continue
            if part.startswith("EDIT .S"):
                target = ("sch", int(part[len("EDIT .S"):]))
            elif part == "EDIT .brd":
                if not self.has_board:
                    continue
                target = ("brd", 0)
            else:
                if part.startswith("EXPORT IMAGE '"):
                    Path(part.split("'")[1]).write_bytes(b"png")
                continue
            if target == self.active:
                self.noop_edits.append(part)
            self.active = target
        return {"success": True}


@pytest.mark.parametrize("start", [1, 2, 3])
def test_multisheet_capture_never_reopens_the_open_sheet(tmp_path, start):
    bridge = EditorBridge(sheets=3, start_sheet=start)
    exp = fx.Exporter(bridge)
    out = exp.images_schematic(str(tmp_path / "d_sch"), 300)
    assert [Path(p).name for p in out] == [
        "d_sch-img-sch-p2.png", "d_sch-img-sch-p3.png", "d_sch-img-sch-p1.png"]
    assert bridge.noop_edits == []
    assert bridge.active == ("sch", 1)   # session ends on sheet 1


def test_module_sheets_are_not_captured_or_created(tmp_path):
    """A 1-sheet design using a module: Fusion also returns the module's sheets.
    Counting them made the capture EDIT .S2/.S3 — creating blank sheets and
    marking the design modified (issue #19)."""
    bridge = EditorBridge(sheets=1, start_sheet=1)
    real_read = bridge.read

    def read(entity, obj=None):
        resp = real_read(entity, obj)
        if entity == "electronics.Sheet" and resp["items"]:
            resp["items"] += [{"number": 1, "module_object_id": 77},
                              {"number": 2, "module_object_id": 77}]
        return resp
    bridge.read = read
    out = fx.Exporter(bridge).images_schematic(str(tmp_path / "d_sch"), 300)
    assert [Path(p).name for p in out] == ["d_sch-img-sch-p1.png"]
    assert not any("EDIT" in c for c in bridge.commands)


def test_one_sheet_capture_dispatches_no_edit(tmp_path):
    bridge = EditorBridge(sheets=1, start_sheet=1)
    fx.Exporter(bridge).images_schematic(str(tmp_path / "d_sch"), 300)
    assert not any("EDIT" in c for c in bridge.commands)


# ---------------------------------------------------------------------------
# Validator: only the design folder itself counts, not history/ or preview/
# ---------------------------------------------------------------------------

def test_validator_ignores_history_and_preview(tmp_path):
    import validate_findings as vf
    d = tmp_path / "exports" / "d"
    _touch(d / "d_sch-thomson-export-sch.json")
    _touch(d / "history" / "s" / "old-thomson-export-sch.json")
    _touch(d / "preview" / "d_sch-img-sch-p1.png")
    names = [p.name for p in vf.list_design_inputs(d)]
    assert names == ["d_sch-thomson-export-sch.json"]


# ---------------------------------------------------------------------------
# Report: design version header, fingerprint, folder-relative output
# ---------------------------------------------------------------------------

def _sample(project):
    doc = json.loads((REPO / "tests" / "sample_findings.json").read_text(encoding="utf-8"))
    doc["project_name"] = project
    return doc


def test_report_shows_design_version_and_lands_beside_findings(tmp_path):
    d = tmp_path / "exports" / "comet"
    d.mkdir(parents=True)
    (d / "comet_sch-thomson-export-sch.json").write_text(json.dumps({"project": {"document": {
        "available": True, "name": "comet sch", "version": 7, "latest_version": 9,
        "saved_at": "2026-11-28T10:00:00Z", "saved_by": "A User",
        "unsaved_changes": True}}}), encoding="utf-8")
    (d / "comet_brd-thomson-export-brd.json").write_text(json.dumps({"document": {
        "available": False, "reason": "latched"}}), encoding="utf-8")
    findings = d / "comet-findings.json"
    findings.write_text(json.dumps(_sample("comet")), encoding="utf-8")

    info = gen_report.collect_design_info(str(findings), "comet")
    assert [x["role"] for x in info["documents"]] == ["Schematic", "Board"]
    assert info["fingerprint"].startswith("sha256:") and len(info["files"]) == 2

    subprocess.run([sys.executable, str(REPO / "tools" / "gen_report.py"), str(findings)],
                   check=True, capture_output=True)
    html = (d / "comet-review.html").read_text(encoding="utf-8")   # no --output needed
    assert '"version": 7' in html and "sha256:" in html
    assert "HAD UNSAVED CHANGES" in html


def test_report_fingerprint_changes_with_the_exports(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    f = d / "d-findings.json"
    f.write_text("{}", encoding="utf-8")
    (d / "d-thomson-export-sch.json").write_text('{"a": 1}', encoding="utf-8")
    one = gen_report.collect_design_info(str(f), "d")["fingerprint"]
    (d / "d-thomson-export-sch.json").write_text('{"a": 2}', encoding="utf-8")
    assert gen_report.collect_design_info(str(f), "d")["fingerprint"] != one


def test_report_in_flat_folder_only_counts_its_own_exports(tmp_path):
    flat = tmp_path / "exports"
    flat.mkdir()
    for n in ["comet_sch-thomson-export-sch.json", "other-thomson-export-sch.json"]:
        (flat / n).write_text("{}", encoding="utf-8")
    f = flat / "comet-findings.json"
    f.write_text("{}", encoding="utf-8")
    assert gen_report.collect_design_info(str(f), "comet")["files"] == [
        "comet_sch-thomson-export-sch.json"]


# ---------------------------------------------------------------------------
# run_review.py: finding the design
# ---------------------------------------------------------------------------

def test_run_review_finds_design_folder_and_mismatched_board_name(tmp_path, monkeypatch):
    monkeypatch.setattr(run_review, "REPO_ROOT", tmp_path)
    ex = tmp_path / "exports"
    _touch(ex / "comet" / "comet_sch-thomson-export-sch.json")
    _touch(ex / "comet" / "comet_brd-thomson-export-brd.json")
    _touch(ex / "comet" / "history" / "s" / "comet_sch-thomson-export-sch.json")
    name, sch, brd = run_review.detect_project(ex, None)
    assert name == "comet"
    assert brd.name == "comet_brd-thomson-export-brd.json"
    assert run_review.detect_project(ex, "comet")[1] == sch


def test_run_review_rejects_ambiguity_and_keeps_flat_layout(tmp_path, monkeypatch):
    monkeypatch.setattr(run_review, "REPO_ROOT", tmp_path)
    ex = tmp_path / "exports"
    _touch(ex / "a" / "a-thomson-export-sch.json")
    _touch(ex / "a" / "a-thomson-export-brd.json")
    _touch(ex / "b" / "b-thomson-export-sch.json")
    with pytest.raises(run_review.PipelineError, match=r"Multiple designs.*a, b"):
        run_review.detect_project(ex, None)
    assert run_review.detect_project(ex, "a")[0] == "a"

    flat = tmp_path / "flat" / "exports"
    _touch(flat / "demo-thomson-export-sch.json")
    _touch(flat / "demo-thomson-export-brd.json")
    assert run_review.detect_project(flat, None)[0] == "demo"


def test_prompt_names_the_design_folder():
    p = run_review.build_prompt("comet", "2026-11-30",
                                "exports/comet/comet_sch-thomson-export-sch.json",
                                "exports/comet/comet_brd-thomson-export-brd.json")
    assert "design folder is exports/comet/" in p
    assert "nowhere outside the repository" in p


def test_parse_doc_info_includes_parent_design():
    msg = ('THOMSONLINT_DOC {"name": "comet sch", "unsaved_changes": false, "version": 7, '
           '"design": {"name": "comet", "version": 2, "saved_at": 1793417050, '
           '"saved_by": "A User", "file_id": "f1"}}\n')
    info = fx.parse_doc_info(msg)
    assert info["design"]["version"] == 2
    assert info["design"]["saved_at"] == "2026-10-31T03:24:10Z"


def test_report_lists_parent_design_once(tmp_path):
    d = tmp_path / "exports" / "comet"
    d.mkdir(parents=True)
    design = {"name": "comet", "version": 2, "file_id": "f1"}
    (d / "comet_sch-thomson-export-sch.json").write_text(json.dumps({"project": {"document": {
        "available": True, "name": "comet sch", "version": 7, "design": design}}}),
        encoding="utf-8")
    (d / "comet_brd-thomson-export-brd.json").write_text(json.dumps({"document": {
        "available": True, "name": "comet brd", "version": 5, "design": design}}),
        encoding="utf-8")
    findings = d / "comet-findings.json"
    findings.write_text(json.dumps(_sample("comet")), encoding="utf-8")
    docs = gen_report.collect_design_info(str(findings), "comet")["documents"]
    assert [x["role"] for x in docs] == ["Design", "Schematic", "Board"]
    assert docs[0]["version"] == 2 and "design" not in docs[1]


def test_leave_design_document(capsys):
    # Active tab is the Electronics Design: the script switches to its schematic.
    fx.Exporter(DocBridge({"success": True, "message":
                           "THOMSONLINT_DESIGN activated temp sch\n"})).leave_design_document()
    assert "activated temp sch" in capsys.readouterr().err
    # Already on the schematic or board: nothing to do, nothing printed.
    fx.Exporter(DocBridge({"success": True, "message":
                           "THOMSONLINT_DESIGN not-a-design\n"})).leave_design_document()
    assert capsys.readouterr().err == ""
    with pytest.raises(fx.CaptureError, match="no schematic"):
        fx.Exporter(DocBridge({"success": True, "message":
                               "THOMSONLINT_DESIGN no-schematic\n"})).leave_design_document()
    with pytest.raises(fx.CaptureError, match="could not check"):
        fx.Exporter(DocBridge({"success": False, "error": "dialog"})).leave_design_document()
