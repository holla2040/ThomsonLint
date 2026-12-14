"""Per-design export folders, run history (#24), date keys (#25), previews, document version info and the
multi-sheet latch fix (PR #16 / issues #17-#20 feedback).

Nothing here talks to Fusion: the bridge is faked.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

import fusion_export as fx  # noqa: E402
import run_history as rh  # noqa: E402
import gen_report  # noqa: E402
import run_review  # noqa: E402


# ---------------------------------------------------------------------------
# Export folder name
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
# History (#24): the folder is the latest run; history/<stamp>/ a copy of every
# run, except the datasheet PDFs, which stay only in the export folder
# ---------------------------------------------------------------------------

def _touch(p: Path, text="x"):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _export(date="11/30/2026 9:47 PM"):
    return json.dumps({"export_date": date})


RUN_FILES = ["comet_sch-thomson-export-sch.json", "comet_brd-thomson-export-brd.json",
             "comet_brd-thomson-export-stack.json", "comet_brd-thomson-export-drc.json",
             "comet_sch-img-sch-p1.png", "comet_brd-img-silk-top.png"]
PDF = "Boost - MT3608 - SOT23-6 - C84817.pdf"


def _run(out: Path, date="11/30/2026 9:47 PM"):
    for n in RUN_FILES:
        _touch(out / n, _export(date) if n.endswith(".json") else "png")
    _touch(out / "preview" / "comet_sch-img-sch-p1.png", "small")
    _touch(out / PDF, "pdf")


def test_snapshot_copies_the_whole_run_and_leaves_the_folder_as_is(tmp_path):
    out = tmp_path / "exports" / "comet"
    _run(out)
    _touch(out / "comet-review.html", "<html>")   # a report without findings
    before = sorted(p.relative_to(out) for p in out.rglob("*"))

    dest = rh.snapshot_run(out, "comet")

    assert dest == out / "history" / "20261130-214700"
    for n in RUN_FILES + ["comet-review.html"]:
        assert (dest / n).is_file(), n
    assert not list(dest.rglob("*.pdf"))            # one copy, in the export folder
    assert (dest / "preview" / "comet_sch-img-sch-p1.png").is_file()
    after = sorted(p.relative_to(out) for p in out.rglob("*") if "history" not in p.parts)
    assert after == before                          # copied, not moved


def test_snapshot_needs_an_export_unless_the_capture_asks(tmp_path):
    out = tmp_path / "d"
    _touch(out / "d-findings.json", "{}")
    assert rh.snapshot_run(out, "d") is None
    assert rh.snapshot_run(tmp_path / "missing", "d") is None
    f = out / "d-findings.json"
    t = 1764567000
    os.utime(f, (t, t))
    import time as _t
    dest = rh.snapshot_run(out, "d", require_exports=False)
    assert dest.name == _t.strftime("%Y%m%d-%H%M%S", _t.localtime(t))


def test_stamp_is_the_runs_latest_export_date(tmp_path):
    out = tmp_path / "d"
    _touch(out / "d-thomson-export-brd.json", _export("11/30/2026 9:47 PM"))
    _touch(out / "d-thomson-export-sch.json", _export("11/30/2026 9:48 PM"))
    assert rh.snapshot_run(out, "d").name == "20261130-214800"


def test_same_run_refreshes_its_folder_and_a_new_run_gets_its_own(tmp_path):
    out = tmp_path / "d"
    _touch(out / "d-thomson-export-brd.json", _export())
    first = rh.snapshot_run(out, "d")
    _touch(out / "d-findings.json", "{}")
    _touch(out / "d-review.html")
    assert rh.snapshot_run(out, "d") == first      # no -2 suffix
    assert (first / "d-review.html").is_file()
    _touch(out / "d-thomson-export-brd.json", _export("12/1/2026 7:14 PM"))
    second = rh.snapshot_run(out, "d")
    assert second.name == "20261201-191400"
    assert json.loads((first / "d-thomson-export-brd.json").read_text())[
        "export_date"] == "11/30/2026 9:47 PM"   # the earlier copy is untouched


def test_clear_only_the_kinds_this_verb_rewrites(tmp_path):
    out = tmp_path / "d"
    sch = _touch(out / "d_sch-thomson-export-sch.json")
    brd = _touch(out / "d_brd-thomson-export-brd.json")
    rep = _touch(out / "d-review.html")
    pdf = _touch(out / PDF)
    rh.clear_generated(out, "d", fx.ARCHIVE_KINDS["brd"])
    assert sch.is_file() and pdf.is_file() and not brd.exists() and not rep.exists()


def test_flat_folder_never_touches_other_designs(tmp_path):
    flat = tmp_path / "exports"
    mine = _touch(flat / "temp_sch-thomson-export-sch.json", _export())
    other = _touch(flat / "temperature-thomson-export-sch.json", _export())
    other2 = _touch(flat / "comet_sch-thomson-export-sch.json", _export())
    dest = rh.snapshot_run(flat, "temp")
    assert sorted(p.name for p in dest.iterdir()) == [mine.name]
    assert rh.clear_generated(flat, "temp", ("sch",)) == [mine]
    assert other.is_file() and other2.is_file()


def test_history_report_points_at_its_own_run(tmp_path):
    out = tmp_path / "exports" / "comet"
    _run(out)
    doc = _sample("comet")
    doc["source_documents"] = [
        {"path": "exports/comet/comet_sch-img-sch-p1.png", "kind": "image"},
        {"path": f"exports/comet/{PDF}", "kind": "datasheet"},
        {"path": "exports/comet/history/20200101-000000/old.png", "kind": "image"},
    ]
    findings = out / "comet-findings.json"
    findings.write_text(json.dumps(doc), encoding="utf-8")
    gen_report.render_report(str(findings))

    dest = rh.snapshot_run(out, "comet")

    paths = [s["path"] for s in json.loads(
        (dest / "comet-findings.json").read_text(encoding="utf-8"))["source_documents"]]
    assert paths == ["exports/comet/history/20261130-214700/comet_sch-img-sch-p1.png",
                     f"exports/comet/{PDF}",        # shared, not copied
                     "exports/comet/history/20200101-000000/old.png"]
    html = (dest / "comet-review.html").read_text(encoding="utf-8")
    assert 'const REPORT_DIR = "exports/comet/history/20261130-214700";' in html
    assert "history/20261130-214700/comet_sch-img-sch-p1.png" in html
    top = (out / "comet-review.html").read_text(encoding="utf-8")
    assert 'const REPORT_DIR = "exports/comet";' in top
    # Own triage statuses per history copy (issue #32)
    assert 'const RUN_STAMP = "20261130-214700";' in html
    assert "const RUN_STAMP = null;" in top
    # the original findings are unchanged
    assert json.loads(findings.read_text(encoding="utf-8"))["source_documents"][0][
        "path"] == "exports/comet/comet_sch-img-sch-p1.png"


def test_report_href_resolves_inside_the_reports_folder(tmp_path):
    node = __import__("shutil").which("node")
    if not node:
        pytest.skip("node not installed")
    src = gen_report.HTML_TEMPLATE
    fn = src[src.index("function imageHrefFromSource"):src.index("function renderImageThumb")]
    script = ("const REPORT_DIR = %s;\n" + fn + "\nconsole.log(JSON.stringify(%s.map(imageHrefFromSource)));")
    cases = ["exports/comet/history/20261130-214700/comet-img-sch-p1.png",
             "exports/comet/history/20261130-214700/preview/comet-img-sch-p1.png",
             "exports/comet/comet-img-sch-p1.png"]
    js = tmp_path / "t.js"
    js.write_text(script % (json.dumps("exports/comet/history/20261130-214700"),
                            json.dumps(cases)), encoding="utf-8")
    got = json.loads(subprocess.run([node, str(js)], capture_output=True, text=True,
                                    check=True).stdout)
    assert got[:2] == ["comet-img-sch-p1.png", "preview/comet-img-sch-p1.png"]


def test_history_report_keeps_its_own_statuses(tmp_path):
    """Issue #32: a history copy never writes the live report's statuses; on
    first open it starts from them only if it is a copy of the same run."""
    node = __import__("shutil").which("node")
    if not node:
        pytest.skip("node not installed")
    src = gen_report.HTML_TEMPLATE
    code = src[src.index("const liveKey"):src.index("let statuses = loadStatuses();")]
    script = """
const store = %s;
const localStorage = {getItem: k => k in store ? store[k] : null,
                      setItem: (k, v) => { store[k] = String(v); }};
const FINDINGS_DATA = {project_name: "Power"};
const RUN_STAMP = %s;
const DESIGN_INFO = {fingerprint: %s};
const EMBEDDED = %s;
""" + code + """
const got = loadStatuses();
saveStatuses(Object.assign(got, {"X:9": "Ignored"}));
console.log(JSON.stringify({got: loadStatuses(), store}));
"""
    live = {"thomsonlint-review-Power": '{"A:0": "Accepted"}',
            "thomsonlint-review-Power:fingerprint": "sha256:aaa"}

    def run(store, stamp, fp, embedded=None):
        js = tmp_path / "t.js"
        js.write_text(script % (json.dumps(store), json.dumps(stamp), json.dumps(fp),
                                json.dumps(embedded)), encoding="utf-8")
        return json.loads(subprocess.run([node, str(js)], capture_output=True,
                                         text=True, check=True).stdout)

    # copy of the same run: starts from the live statuses, saves to its own key
    r = run(live, "20261208-212800", "sha256:aaa")
    assert r["got"] == {"A:0": "Accepted", "X:9": "Ignored"}
    assert r["store"]["thomsonlint-review-Power"] == '{"A:0": "Accepted"}'
    assert "thomsonlint-review-Power@20261208-212800" in r["store"]
    # an older run: starts empty
    r = run(live, "20261207-211700", "sha256:old")
    assert r["got"] == {"X:9": "Ignored"}
    assert r["store"]["thomsonlint-review-Power"] == '{"A:0": "Accepted"}'
    # the live report: original key, records its fingerprint
    r = run(live, None, "sha256:new")
    assert r["store"]["thomsonlint-review-Power:fingerprint"] == "sha256:new"
    assert json.loads(r["store"]["thomsonlint-review-Power"]) == {
        "A:0": "Accepted", "X:9": "Ignored"}
    # an exported file (#31): starts from its embedded statuses, saves to its
    # own key, never touches the live key or the live fingerprint
    emb = {"exported_at": "2026-12-10T01:04:11Z", "statuses": {"B:1": "Ignored"}}
    r = run(live, None, "sha256:new", emb)
    assert r["got"] == {"B:1": "Ignored", "X:9": "Ignored"}
    assert r["store"]["thomsonlint-review-Power"] == '{"A:0": "Accepted"}'
    assert r["store"]["thomsonlint-review-Power:fingerprint"] == "sha256:aaa"
    assert "thomsonlint-review-Power!exported-2026-12-10T01:04:11Z" in r["store"]


def test_export_file_marker_is_the_first_script_line():
    """#31: exportFile rewrites the first line matching its pattern, which must
    be the EMBEDDED line, ahead of the findings data."""
    html = gen_report.HTML_TEMPLATE
    body = html[html.index("<script>") + len("<script>"):]
    assert body.lstrip("\n").startswith("const EMBEDDED = null;\n")
    assert re.search(r"^const EMBEDDED = .*;$", body, re.M).group(0) == "const EMBEDDED = null;"
    assert 'id="btnExportFile"' in html


def test_gen_report_stamps_export_date_and_copies_the_run(tmp_path):
    out = tmp_path / "exports" / "comet"
    _run(out)
    doc = _sample("comet")
    doc["review_date"] = "2026-11-30"
    findings = out / "comet-findings.json"
    findings.write_text(json.dumps(doc), encoding="utf-8")
    r = subprocess.run([sys.executable, str(REPO / "tools" / "gen_report.py"), str(findings)],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    written = json.loads(findings.read_text(encoding="utf-8"))
    assert re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4} \d{1,2}:\d{2} (AM|PM)", written["export_date"])
    keys = list(written)
    assert keys[keys.index("review_date") + 1] == "export_date"
    dest = out / "history" / "20261130-214700"
    assert (dest / "comet-review.html").is_file() and (dest / "comet-findings.json").is_file()
    assert "Run copied to" in r.stdout
    assert (out / PDF).is_file() and not list(dest.rglob("*.pdf"))


def test_drc_export_uses_export_date():
    class B:
        def read(self, entity, obj=None):
            return {"coordinate_unit": "mm", "items": []}
    exp = fx.Exporter(B())
    exp.ensure_board = lambda: None
    exp._read = lambda *a, **k: []
    doc = exp.gather_drc()
    assert doc["export_date"] == doc["generated"]


# ---------------------------------------------------------------------------
# Previews
# ---------------------------------------------------------------------------

def test_previews_are_small_copies_inside_the_export_folder(tmp_path):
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
# Does the design have a board? (#26)
# ---------------------------------------------------------------------------

class BoardCheckBridge:
    """Runs HAS_BOARD_SCRIPT against a fake Fusion with a schematic active.

    As in Fusion, the schematic's designDataFile is its own file, not the
    design's. The parent reads empty for the first ``lag`` calls (after a save).
    """

    def __init__(self, design_files, lag=0):
        sch = SimpleNamespace(fileExtension="fsch", childReferences=[])
        design = SimpleNamespace(
            fileExtension="fprj",
            childReferences=[SimpleNamespace(fileExtension=e) for e in design_files])
        self.sch, self.design, self.lag, self.calls = sch, design, lag, 0
        self.commands: list[str] = []

    def read(self, entity, obj=None):
        return {"items": []}

    def run_eagle(self, command):
        self.commands.append(command)
        return {"success": True}

    def execute_script(self, src):
        if "THOMSONLINT_BOARD" not in src:
            return {"success": True}
        self.calls += 1
        self.sch.parentReferences = [] if self.calls <= self.lag else [self.design]
        doc = SimpleNamespace(dataFile=self.sch, designDataFile=self.sch)
        app = SimpleNamespace(activeDocument=doc)
        core = SimpleNamespace(Application=SimpleNamespace(get=lambda: app))
        lines: list[str] = []
        ns = {"adsk": SimpleNamespace(core=core), "print": lines.append}
        exec(src.replace("import adsk.core\n", "", 1), ns)
        ns["run"](None)
        return {"success": True, "message": "\n".join(lines)}


@pytest.mark.parametrize("lag", [0, 2])
@pytest.mark.parametrize("files, expected", [(["fsch", "fbrd"], True), (["fsch"], False)])
def test_board_check_from_the_schematic(monkeypatch, files, expected, lag):
    monkeypatch.setattr(fx.time, "sleep", lambda _s: None)
    bridge = BoardCheckBridge(files, lag)
    assert fx.Exporter(bridge).design_has_board() is expected
    assert bridge.calls == lag + 1


def test_schematic_only_design_gets_no_board_created():
    bridge = BoardCheckBridge(["fsch"])
    with pytest.raises(fx.NoBoardError):
        fx.Exporter(bridge).ensure_board()
    assert bridge.commands == []


# ---------------------------------------------------------------------------
# Validator: only the export folder itself counts, not history/ or preview/
# ---------------------------------------------------------------------------

def test_validator_ignores_history_and_preview(tmp_path):
    import validate_findings as vf
    d = tmp_path / "exports" / "d"
    _touch(d / "d_sch-thomson-export-sch.json")
    _touch(d / "history" / "s" / "old-thomson-export-sch.json")
    _touch(d / "preview" / "d_sch-img-sch-p1.png")
    names = [p.name for p in vf.list_design_inputs(d)]
    assert names == ["d_sch-thomson-export-sch.json"]


def test_validator_partial_review_scope(tmp_path):
    """#30: a partial review need not cite the inputs outside its scope."""
    import validate_findings as vf
    d = tmp_path / "exports" / "d"
    files = ["d_sch-thomson-export-sch.json", "d_sch-img-sch-p1.png",
             "d_brd-thomson-export-brd.json", "d_brd-thomson-export-stack.json",
             "d_brd-thomson-export-drc.json", "d_brd-img-cu-L1-Top.png",
             "d_brd-img-silk-top.png", "Part - X - C1.pdf"]
    for f in files:
        _touch(d / f)

    def run(scope, cited):
        doc = {"project_name": "d", "issues": [],
               "verified_checks": [{"domain": "x", "summary": "y",
                                    "evidence": [{"note": "n", "source": c} for c in cited]}]}
        if scope:
            doc["review_scope"] = scope
        errors, warnings = [], []
        vf.check_input_coverage(doc, d, errors, warnings)
        return errors, warnings

    sch_inputs = ["d_sch-thomson-export-sch.json", "d_sch-img-sch-p1.png", "Part - X - C1.pdf"]
    errors, warnings = run("schematic", sch_inputs)
    assert not errors and "outside this schematic review" in warnings[0]
    assert run(None, sch_inputs)[0]            # a full review must cite the board
    brd_inputs = ["d_sch-thomson-export-sch.json", "d_brd-thomson-export-brd.json",
                  "d_brd-thomson-export-stack.json", "d_brd-thomson-export-drc.json",
                  "d_brd-img-cu-L1-Top.png", "d_brd-img-silk-top.png"]
    assert not run("board", brd_inputs)[0]
    # a board review still has to cite the schematic export
    assert run("board", brd_inputs[1:])[0]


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

def test_run_review_finds_export_folder_and_mismatched_board_name(tmp_path, monkeypatch):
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


def test_prompt_names_the_export_folder():
    p = run_review.build_prompt("comet", "2026-11-30",
                                "exports/comet/comet_sch-thomson-export-sch.json",
                                "exports/comet/comet_brd-thomson-export-brd.json")
    assert "export folder is exports/comet/" in p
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


# ---------------------------------------------------------------------------
# Report: ThomsonLint branch/commit (issue #40), per-issue scope (issue #41)
# ---------------------------------------------------------------------------

def test_git_source_and_stamp(tmp_path):
    src = gen_report.git_source(REPO)
    if src is None:
        pytest.skip("not a git checkout")
    assert re.fullmatch(r"[0-9a-f]{7,}", src["commit"])
    assert set(src) == {"branch", "commit", "release"}
    assert gen_report.git_source(tmp_path) is None          # not a checkout

    f = tmp_path / "x-findings.json"
    f.write_text(json.dumps({"project_name": "x", "issues": []}), encoding="utf-8")
    gen_report.stamp_source(str(f), {"branch": "feat", "commit": "abc1234", "release": None})
    gen_report.stamp_source(str(f), {"branch": "main", "commit": "fff0000", "release": None})
    doc = json.loads(f.read_text(encoding="utf-8"))
    assert doc["thomsonlint_source"] == {"branch": "feat", "commit": "abc1234", "release": None}
    gen_report.stamp_source(str(f), None)                    # no git: unchanged
    assert json.loads(f.read_text(encoding="utf-8")) == doc


def _run_js(tmp_path, script):
    node = __import__("shutil").which("node")
    if not node:
        pytest.skip("node not installed")
    js = tmp_path / "t.js"
    js.write_text(script, encoding="utf-8")
    return json.loads(subprocess.run([node, str(js)], capture_output=True, text=True,
                                     check=True).stdout)


def test_header_names_the_branch_only_off_main(tmp_path):
    src = gen_report.HTML_TEMPLATE
    fn = src[src.index("function renderDesignVersion"):src.index("function imageHrefFromSource")]
    script = """
const esc = s => String(s);
const el = {style: {}};
const document = {getElementById: () => el};
const DESIGN_INFO = {documents: []};
const EMBEDDED = null;
let FINDINGS_DATA;
""" + fn + """
const out = %s.map(s => { FINDINGS_DATA = {thomsonlint_source: s}; el.innerHTML = "";
                          renderDesignVersion(); return el.innerHTML; });
console.log(JSON.stringify(out));
"""
    cases = [{"branch": "board-export-vias-pours", "commit": "d14c879", "release": None},
             {"branch": None, "commit": "d14c879", "release": None},
             {"branch": "main", "commit": "1df71ad", "release": None},
             {"branch": "feat", "commit": "1df71ad", "release": "v1.0"},
             None]
    got = _run_js(tmp_path, script % json.dumps(cases))
    assert got[0] == "ThomsonLint: branch board-export-vias-pours, commit d14c879"
    assert got[1] == "ThomsonLint: detached HEAD, commit d14c879"
    assert got[2:] == ["", "", ""]


def test_issue_card_shows_scope(tmp_path):
    src = gen_report.HTML_TEMPLATE
    fn = src[src.index("function scopeTag"):src.index("function buildIssueCard")]
    got = _run_js(tmp_path, fn + """
console.log(JSON.stringify([{scope: "Schematic"}, {scope: "Board"}, {}, {scope: "<x>"}].map(scopeTag)));
""")
    assert got == ['<span class="scope-tag scope-Schematic">Schematic</span>',
                   '<span class="scope-tag scope-Board">Board</span>', "", ""]
    assert "<dt>Scope</dt>" in src and "${scopeTag(issue)}" in src


def test_scope_is_in_the_schema_and_required_by_the_validator(tmp_path):
    import jsonschema
    import validate_findings
    schema = json.loads((REPO / "tests" / "findings_schema.json").read_text(encoding="utf-8"))
    doc = json.loads((REPO / "tests" / "sample_findings.json").read_text(encoding="utf-8"))
    jsonschema.validate(doc, schema)
    doc["issues"][0]["scope"] = "Layout"
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(doc, schema)
    del doc["issues"][0]["scope"]
    jsonschema.validate(doc, schema)                 # optional for older files...
    errors = []
    validate_findings.check_field_completeness(doc, errors, [])
    assert errors == ["issues[0] (DFM_LIB_002): missing scope ('Schematic' or 'Board', issue #41)."]


def test_description_paragraphs(tmp_path):
    # Turbo's #44 request: one step per paragraph.
    src = gen_report.HTML_TEMPLATE
    fn = src[src.index("function paragraphs"):src.index("function buildDetails")]
    got = _run_js(tmp_path, "const esc = s => String(s).replace(/</g, '&lt;');\n" + fn + """
console.log(JSON.stringify([paragraphs("Intent.\\n\\nFacts: a<b\\nline two.\\n \\n\\nResult."),
                            paragraphs("One paragraph.")]));
""")
    assert got[0] == ('<p class="para">Intent.</p><p class="para">Facts: a&lt;b<br>line two.</p>'
                      '<p class="para">Result.</p>')
    assert got[1] == '<p class="para">One paragraph.</p>'
