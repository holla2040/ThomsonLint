"""The review proof (tools/review_proof.py): true about the run, silent about
the design. Runs go through gen_report.py or run_review.py, as in real use."""
import hashlib
import json
import re
import subprocess
import sys

import jsonschema
import pytest

from staging import REPO, sample_findings, stage_design, stage_repo

sys.path.insert(0, str(REPO / "tools"))
import review_proof  # noqa: E402
import run_history  # noqa: E402
import run_review  # noqa: E402
import validate_findings  # noqa: E402

NAME = "thomsonlint-proof.json"
SCHEMA = json.loads((REPO / "tests" / "review_proof_schema.json").read_text(encoding="utf-8"))
SECRET = "Zq7Falcon"
COMMIT = "a" * 40


@pytest.fixture
def root(tmp_path):
    stage_repo(tmp_path)
    return tmp_path


def _design(root, name="demo", doc=None, sch=None, brd=None, extra=()):
    """A design in its own folder, with findings that pass every check."""
    folder = root / "exports" / name
    folder.mkdir(parents=True)
    for kind, data in (("sch", sch or {}), ("brd", brd or {}), *extra):
        (folder / f"{name}-thomson-export-{kind}.json").write_text(json.dumps(data), encoding="utf-8")
    findings = folder / f"{name}-findings.json"
    findings.write_text(json.dumps(doc or sample_findings(name)), encoding="utf-8")
    return findings


def _report(root, findings, *args):
    r = subprocess.run([sys.executable, "-X", "utf8", "tools/gen_report.py", str(findings), *args],
                       cwd=root, capture_output=True, encoding="utf-8")
    assert r.returncode == 0, r.stdout + r.stderr
    path = findings.parent / NAME
    if not path.exists():
        return None, r.stdout
    proof = json.loads(path.read_text(encoding="utf-8"))
    jsonschema.validate(proof, SCHEMA)
    return proof, r.stdout


def _envelope(root, doc):
    path = root / "envelope"
    path.write_text(doc if isinstance(doc, str) else json.dumps(doc), encoding="utf-8")
    return path


def _objects(schema):
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            yield schema
        for value in schema.values():
            yield from _objects(value)


def test_the_schema_leaves_no_room_for_free_text():
    objects = list(_objects(SCHEMA))
    assert len(objects) == 5
    for obj in objects:
        assert obj["additionalProperties"] is False and set(obj["required"]) == set(obj["properties"])
        for field in obj["properties"].values():
            if "string" in (field.get("type") or ""):
                assert field["pattern"].startswith("^") and field["pattern"].endswith("$")


def test_the_schema_has_the_codes_patterns():
    props = SCHEMA["properties"]
    lint, export = props["thomsonlint"]["properties"], props["design_export"]["properties"]
    assert lint["release"]["pattern"] == f"^{review_proof.RELEASE.pattern}$"
    assert lint["commit"]["pattern"] == f"^({review_proof.COMMIT.pattern})$"
    assert export["fusion_build"]["pattern"] == f"^{review_proof.BUILD.pattern}$"
    assert (props["review"]["properties"]["models"]["items"]["pattern"]
            == f"^(other|{review_proof.MODEL.pattern})$")


def test_a_review_inside_claude_code_claims_only_what_is_known(root):
    findings = _design(root)
    proof, out = _report(root, findings)
    assert f"exports/demo/{NAME}" in out
    assert proof["thomsonlint"] == {"release": None, "commit": None, "uncommitted_changes": None}
    assert proof["review"] == {"date": "2026-05-06", "run_by": "unknown", "completed": None, "models": None, "scope": "full"}
    assert proof["checks"] == {"findings_schema": "passed", "validate_findings": "passed",
                               "erc_run_by_capture": None, "drc_run_by_capture": None}
    assert proof["design_export"]["source"] == "unknown"
    assert proof["design_export"]["fusion_build"] is None
    # Not an input to cite, though it is there now.
    assert validate_findings.main([str(findings)]) == 0


def test_nothing_from_the_design_gets_in(root):
    """A distinctive string in every input: names, keys, values, the model,
    the checkout's record in the findings, even where a fixed word belongs."""
    name = f"{SECRET}Board"
    document = {"available": True, "name": SECRET, "saved_by": SECRET, "fusion_build": f"2707.1 {SECRET}",
                "project": SECRET, "read_source": SECRET, "file_id": SECRET,
                # kicad_capture.py's fields (only "tool" is read, as a fixed word)
                "tool": SECRET, "title": SECRET, "version": SECRET, "git_commit": SECRET,
                "git_uncommitted_changes": SECRET, "open_in_kicad": SECRET,
                "kicad_cli_version": SECRET}
    common = {SECRET: SECRET, "components": [{"ref": SECRET, "attributes": {SECRET: SECRET}}],
              "nets": [{"name": SECRET}], "supplement": {"available": SECRET, "reason": SECRET}}
    doc = sample_findings(name)
    doc["thomsonlint_source"] = {"branch": SECRET, "commit": SECRET, "release": SECRET}
    for section in ("issues", "verified_checks", "cross_checks"):
        for entry in doc[section]:
            entry.update(summary=SECRET, rule_id=SECRET, component_id=[SECRET], net_id=[SECRET])
            for row in entry.get("evidence", []):
                row["note"] = SECRET
    findings = _design(root, name, doc, {**common, "project": {"name": SECRET, "document": document}},
                       {**common, "document": document},
                       [("erc", {"ran_at_capture": SECRET, "errors": [SECRET]}),
                        ("drc", {"ran_at_capture": SECRET, "errors": [SECRET]}), (SECRET, {})])
    (findings.parent / f"{SECRET}.pdf").write_bytes(b"%PDF-1.4 " + SECRET.encode())
    envelope = _envelope(root, {"result": SECRET, "subtype": SECRET, "terminal_reason": SECRET,
                                "session_id": SECRET, "errors": [SECRET],
                                "modelUsage": {SECRET: {}, f"claude-{SECRET}-1": {}, "claude-opus-4-7": {},
                                               f"claude-opus-4-7\n{SECRET}": {}}})
    proof, _ = _report(root, findings, "--run-output", str(envelope), "--run-exit", "0")
    raw = (findings.parent / NAME).read_text(encoding="utf-8")
    assert "falcon" not in raw.lower() and str(root.name).lower() not in raw.lower()
    assert not re.search(r"board|[\\/]", raw.lower())
    assert proof["review"]["models"] == ["claude-opus-4-7", "other"]
    assert proof["review"]["completed"] is False
    assert proof["checks"]["validate_findings"] == "failed"       # the PDF is not cited
    assert proof["checks"]["erc_run_by_capture"] is None
    assert proof["design_export"]["fusion_build"] is None
    # A KiCad capture's document block, every value planted.
    kicad = dict(document, tool="kicad")
    findings = _design(root, "k" + name, sample_findings("k" + name),
                       {**common, "project": {"name": SECRET, "document": kicad}},
                       {**common, "document": kicad})
    proof, _ = _report(root, findings)
    raw = (findings.parent / NAME).read_text(encoding="utf-8")
    assert SECRET.lower() not in raw.lower() and not re.search(r"board|[\\/]", raw.lower())
    assert proof["design_export"]["source"] == "kicad_capture"


def test_nothing_from_git_names_gets_in(monkeypatch):
    answers = {"--show-prefix": "", "--points-at": f"{SECRET}\nv1.2\nv1-{SECRET}",
               "--porcelain": f" M {SECRET}.py", "HEAD": COMMIT}

    def git(cmd, **kw):
        assert "GIT_DIR" not in kw["env"]
        key = next(k for k in answers if k in cmd)
        return subprocess.CompletedProcess(cmd, 0, answers[key] + "\n", "")
    monkeypatch.setattr(review_proof.subprocess, "run", git)
    assert review_proof.checkout() == {"release": "v1.2", "commit": COMMIT, "uncommitted_changes": True}
    answers["--porcelain"] = ""
    assert review_proof.checkout()["uncommitted_changes"] is False
    # An unpacked copy inside another repository: that commit is not ours.
    monkeypatch.setenv("GIT_DIR", "elsewhere")
    assert review_proof.checkout()["commit"] == COMMIT
    answers["--show-prefix"] = "vendor/ThomsonLint/"
    assert set(review_proof.checkout().values()) == {None}


def test_failed_and_crashed_checks_are_not_called_passed(root):
    findings = _design(root)
    (findings.parent / "uncited.pdf").write_bytes(b"%PDF-1.4")
    assert _report(root, findings)[0]["checks"]["validate_findings"] == "failed"
    tool = root / "tools" / "validate_findings.py"
    tool.write_text(tool.read_text(encoding="utf-8").replace(
        "    hard_errors = []\n    warnings = []\n", "    raise RuntimeError('x')\n"), encoding="utf-8")
    proof, _ = _report(root, findings)
    assert proof["checks"]["validate_findings"] == "not_run"
    tool.unlink()
    proof, _ = _report(root, findings)
    assert proof["checks"]["findings_schema"] == proof["checks"]["validate_findings"] == "not_run"


def test_a_proof_that_cannot_be_made_leaves_no_old_one(root):
    findings = _design(root)
    assert _report(root, findings)[0]
    (root / "tools" / "review_proof.py").write_text("raise OSError('x')\n", encoding="utf-8")
    none, out = _report(root, findings)
    assert none is None and "WARNING: no review proof: OSError" in out


@pytest.mark.parametrize("envelope, code, completed, models", [
    ({"subtype": "success", "terminal_reason": "completed", "is_error": False,
      "modelUsage": {"claude-opus-4-7": {}, "claude-haiku-4-5-20251001": {}}},
     0, True, ["claude-haiku-4-5-20251001", "claude-opus-4-7"]),
    ({"subtype": "error_max_budget_usd", "is_error": True, "modelUsage": {"claude-opus-5-5[1m]": {}}},
     1, False, ["claude-opus-5-5[1m]"]),
    ({"subtype": "success", "is_error": True, "modelUsage": {}}, 0, False, None),
    ({"subtype": "success", "terminal_reason": "hook_stopped"}, 0, False, None),
    ({}, 0, None, None), ("{bad", 0, None, None), ("{bad", 1, False, None), ([1], 0, None, None)])
def test_what_claude_says_about_the_run(tmp_path, envelope, code, completed, models):
    assert review_proof.reviewer_run(_envelope(tmp_path, envelope), code) == {
        "run_by": "run_review", "completed": completed, "models": models}


def test_fusion_is_named_only_when_every_export_shows_it(root):
    document = {"available": True, "fusion_build": "2707.1.23"}
    live = dict(sch={"project": {"document": document}}, brd={"document": document},
                extra=[("erc", {"ran_at_capture": True}), ("drc", {"ran_at_capture": False})])
    doc = sample_findings("live")
    doc["review_scope"] = "board"
    proof, _ = _report(root, _design(root, "live", doc, **live))
    assert proof["design_export"]["source"] == "fusion_capture"
    assert proof["design_export"]["fusion_build"] == "2707.1.23"
    assert proof["checks"]["erc_run_by_capture"] is True
    assert proof["checks"]["drc_run_by_capture"] is False
    assert proof["review"]["scope"] == "board"
    mixed, _ = _report(root, _design(root, "mixed", sch=live["sch"]))
    assert mixed["design_export"]["source"] == "unknown"
    assert mixed["design_export"]["fusion_build"] is None


def test_the_hash_can_be_computed_again(root):
    findings = _design(root)
    proof, _ = _report(root, findings)
    digest = hashlib.sha256()
    for kind in ("brd", "sch"):
        digest.update(f"demo-thomson-export-{kind}.json".encode() + b"\0" + b"{}")
    assert proof["design_export"]["sha256"] == digest.hexdigest()
    run = next((findings.parent / "history").iterdir())
    for folder in (findings.parent, run):
        r = subprocess.run([sys.executable, "tools/review_proof.py", str(folder)], cwd=root,
                           capture_output=True, text=True)
        assert r.stdout.strip() == digest.hexdigest()
    # The report's header shows the same hash, cut short.
    html = (findings.parent / "demo-review.html").read_text(encoding="utf-8")
    assert f'"sha256:{digest.hexdigest()[:16]}"' in html
    assert (run / NAME).read_bytes() == (findings.parent / NAME).read_bytes()


def test_a_capture_keeps_and_clears_the_proof_with_its_run(root):
    findings = _design(root)
    _report(root, findings)
    folder = findings.parent
    assert folder / NAME not in run_history.generated_files(folder, "other")
    assert folder / NAME not in run_history.generated_files(folder, "demo", ("sch",))
    assert folder / NAME in run_history.clear_generated(folder, "demo", ("sch", "review"))
    assert not (folder / NAME).exists() and list(folder.glob(f"history/*/{NAME}"))


def test_the_proof_goes_with_the_exports_not_the_findings_name(tmp_path):
    for name in ("comet_sch-thomson-export-sch.json", "other-thomson-export-brd.json",
                 "Comet_Rev_2-findings.json", NAME):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    assert tmp_path / NAME in run_history.generated_files(tmp_path, "comet")
    (tmp_path / "second-thomson-export-sch.json").write_text("{}", encoding="utf-8")
    assert tmp_path / NAME not in run_history.generated_files(tmp_path, "comet")


def test_a_proof_that_cannot_be_deleted_does_not_fail_the_review(root):
    findings = _design(root)
    (findings.parent / NAME).mkdir()
    r = subprocess.run([sys.executable, "tools/gen_report.py", str(findings)], cwd=root,
                       capture_output=True, text=True)
    assert r.returncode == 0 and "can't be deleted; don't use it" in r.stdout
    assert "Run copied to" in r.stdout


def test_no_proof_without_exports_or_elsewhere(root):
    findings = _design(root)
    other = root / "elsewhere"
    assert _report(root, findings, "--output", str(other))[0] is None and not (other / NAME).exists()
    for export in findings.parent.glob("*-thomson-export-*"):
        export.unlink()
    proof, out = _report(root, findings)
    assert proof is None and "no design exports" in out


def test_an_old_reviews_report_made_again_gets_no_new_proof(root, monkeypatch, capsys):
    findings = _design(root)
    monkeypatch.setattr(review_proof, "checkout", lambda: {
        "release": None, "commit": COMMIT, "uncommitted_changes": False})
    path = findings.parent / NAME
    path.write_text("the old one", encoding="utf-8")
    assert review_proof.write(findings, "bbbbbbb") is None
    assert path.read_text(encoding="utf-8") == "the old one"
    assert "another ThomsonLint commit" in capsys.readouterr().out
    assert review_proof.write(findings, "aaaaaaa") == path
    assert json.loads(path.read_text(encoding="utf-8"))["thomsonlint"]["commit"] == COMMIT


@pytest.mark.parametrize("code, finished", [(0, True), (1, False)])
def test_run_review_writes_it(root, monkeypatch, capsys, code, finished):
    stage_design(root)
    monkeypatch.setattr(run_review, "REPO_ROOT", root)
    monkeypatch.setattr(run_review, "find_claude", lambda: "claude-fake")
    if hasattr(run_review, "resolve_model"):
        monkeypatch.setattr(run_review, "resolve_model", lambda *a: None)
    monkeypatch.chdir(root)

    def runner(cmd, cwd, stdout, env):
        stdout.write(json.dumps({
            "structured_output": sample_findings(), "modelUsage": {"claude-opus-4-7": {}},
            "subtype": "success" if finished else "error_max_budget_usd",
            "is_error": not finished}).encode())
        return subprocess.CompletedProcess(cmd, code)
    assert run_review.main(["--no-capture"], runner=runner) == code
    proof = json.loads((root / "exports" / NAME).read_text(encoding="utf-8"))
    jsonschema.validate(proof, SCHEMA)
    assert proof["review"] == {"date": "2026-05-06", "run_by": "run_review", "completed": finished,
                               "models": ["claude-opus-4-7"], "scope": "full"}


def test_the_proof_is_git_ignored():
    for path in (NAME, f"exports/demo/{NAME}", f"captures/demo/{NAME}"):
        assert subprocess.run(["git", "check-ignore", "-q", path], cwd=REPO).returncode == 0
