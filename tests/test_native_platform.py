"""Native Windows / macOS (and WSL fallback) behaviour of the Python tools.

Run with pytest from the repo root:

    python -m pytest tests/test_native_platform.py

Nothing here talks to Fusion or runs the ``claude`` CLI: the bridge's network
calls, Fusion's file writes and the claude invocation are all faked.
"""

from __future__ import annotations

import datetime
import io
import json
import os
import shutil
import subprocess
import sys
import urllib.error
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "tests"))

import fusion_bridge as fb  # noqa: E402
import fusion_export as fx  # noqa: E402
import gen_context  # noqa: E402
import run_review  # noqa: E402
from staging import (EARLIER, FAILURES, as_bytes, check_failure, sample_findings,  # noqa: E402
                     stage_design, stage_repo)  # noqa: E402


# ---------------------------------------------------------------------------
# Host selection
# ---------------------------------------------------------------------------

def _refuse(*_a, **_k):
    raise ConnectionRefusedError("refused")


def test_native_host_never_runs_ip_route(monkeypatch):
    monkeypatch.setattr(fb.socket, "create_connection", _refuse)
    monkeypatch.setattr(fb, "_default_gateway",
                        lambda: pytest.fail("gateway probed on a native platform"))
    for plat in ("windows", "macos"):
        assert fb._default_host(plat=plat) == "127.0.0.1"


def test_wsl_host_falls_back_to_gateway(monkeypatch):
    monkeypatch.setattr(fb.socket, "create_connection", _refuse)
    monkeypatch.setattr(fb, "_default_gateway", lambda: "172.20.0.1")
    assert fb._default_host(plat="wsl") == "172.20.0.1"
    monkeypatch.setattr(fb, "_default_gateway", lambda: None)
    assert fb._default_host(plat="wsl") == "127.0.0.1"


def test_gateway_lookup_without_ip_binary(monkeypatch):
    def missing(*_a, **_k):
        raise FileNotFoundError("ip")
    monkeypatch.setattr(fb.subprocess, "check_output", missing)
    assert fb._default_gateway() is None


def test_unreachable_fusion_raises_bridge_error_with_hint(monkeypatch):
    def down(*_a, **_k):
        raise urllib.error.URLError(ConnectionRefusedError("refused"))
    monkeypatch.setattr(fb.urllib.request, "urlopen", down)
    bridge = fb.FusionBridge(host="127.0.0.1")
    with pytest.raises(fb.BridgeError) as exc:
        bridge.read_all("electronics.Sheet")
    assert "Fusion MCP Server" in str(exc.value)


def test_setup_hint_fits_platform():
    for plat in ("windows", "macos"):
        hint = fb._setup_hint(plat)
        assert "portproxy" not in hint and "check.sh" not in hint
        assert "127.0.0.1:27182" in hint
    assert "portproxy" in fb._setup_hint("wsl")
    if sys.platform == "win32":
        assert fb.host_platform() == "windows"


# ---------------------------------------------------------------------------
# Share directory and Fusion-side paths
# ---------------------------------------------------------------------------

def test_default_share_dir(monkeypatch):
    monkeypatch.setenv("PUBLIC", r"D:\Users\Public")
    assert fb.default_share_dir("windows") == r"D:\Users\Public\thomsonlint"
    monkeypatch.delenv("PUBLIC")
    assert fb.default_share_dir("windows") == r"C:\Users\Public\thomsonlint"
    monkeypatch.setenv("HOME", "/Users/me")
    assert fb.default_share_dir("macos") == "/Users/me/.thomsonlint"
    assert fb.default_share_dir("wsl") == "/mnt/c/Users/Public/thomsonlint"


def test_to_fusion_path():
    assert (fb.to_fusion_path("/mnt/c/Users/Public/thomsonlint/exports/x", "wsl")
            == "C:\\Users\\Public\\thomsonlint\\exports\\x")
    with pytest.raises(fb.BridgeError):
        fb.to_fusion_path("/home/me/share", "wsl")
    assert (fb.to_fusion_path("/Users/me/.thomsonlint/exports/x", "macos")
            == "/Users/me/.thomsonlint/exports/x")
    if sys.platform == "win32":
        assert (fb.to_fusion_path(r"C:\Users\Public\thomsonlint\exports\x", "windows")
                == r"C:\Users\Public\thomsonlint\exports\x")
    with pytest.raises(fb.BridgeError):
        fb.to_fusion_path("/Users/o'brien/share", "macos")


class FakeBridge:
    """Answers reads from canned rows; 'renders' EXPORT IMAGE targets locally."""

    def __init__(self, rows: dict[str, list[dict]], to_local):
        self.rows = rows
        self.to_local = to_local  # Fusion path -> local path
        self.commands: list[str] = []
        self.present_at_dispatch: list[bool] = []

    def read_all(self, entity, obj=None):
        return self.rows.get(entity, [])

    def read(self, entity, obj=None):
        # One page of canned rows (in mm), then empty — as Fusion paginates.
        offset = ((obj or {}).get("pagination") or {}).get("offset", 0)
        items = self.rows.get(entity, []) if offset == 0 else []
        return {"coordinate_unit": "mm", "items": items}

    def execute_script(self, _src):
        return {"success": True}

    def run_eagle(self, command):
        if '"' in command:
            raise ValueError("double quote in EAGLE command")
        self.commands.append(command)
        for part in command.split("EXPORT IMAGE '")[1:]:
            local = self.to_local(part.split("'", 1)[0])
            self.present_at_dispatch.append(os.path.exists(local))
            Path(local).write_bytes(b"png")
        return {"success": True}


@pytest.mark.platform_only
@pytest.mark.skipif(sys.platform != "win32", reason="native Windows path check")
def test_image_commands_native_windows(tmp_path):
    share = tmp_path / "Share Dir" / "exports"
    share.mkdir(parents=True)
    prefix = str(share / "comet_sch")
    stale = Path(prefix + "-img-sch-p1.png")
    stale.write_bytes(b"old")
    rows = {
        "electronics.Sheet": [{"number": 1}],
        "electronics.Board": [{"name": "comet brd.brd"}],
        "electronics.Layer": [{"number": 1, "name": "Top", "used": True},
                              {"number": 16, "name": "Bottom", "used": False}],
    }
    bridge = FakeBridge(rows, to_local=lambda p: p.replace("/", "\\"))
    exp = fx.Exporter(bridge)

    out = exp.images_schematic(prefix, 300)
    assert out == [prefix + "-img-sch-p1.png"]
    fusion_prefix = prefix.replace("\\", "/")
    assert bridge.commands[-1] == (
        f"WINDOW FIT; EXPORT IMAGE '{fusion_prefix}-img-sch-p1.png' 300;")
    assert bridge.present_at_dispatch == [False]  # stale PNG pre-deleted

    out = exp.images_board(str(share / "comet_brd"), 1200)
    assert [Path(p).name for p in out] == [
        "comet_brd-img-silk-top.png", "comet_brd-img-silk-bot.png",
        "comet_brd-img-cu-L1-Top.png"]
    assert "\\" not in bridge.commands[-1]
    assert all(Path(p).exists() for p in out)


def test_stage_ulps_native(tmp_path, capsys):
    args = SimpleNamespace(dir=str(tmp_path / "share"))
    assert fb.cmd_stage_ulps(args) == 0
    cap = capsys.readouterr()
    tools = tmp_path / "share" / "tools"
    sources = list((REPO / "tools").glob("fusion-electronics-*.ulp"))
    assert {"fusion-electronics-all.ulp", "fusion-electronics-export.ulp",
            "fusion-electronics-images.ulp", "fusion-electronics-stackup.ulp"} <= {p.name for p in sources}
    assert {p.name: p.read_bytes() for p in tools.glob("*.ulp")} == {
        p.name: p.read_bytes() for p in sources}
    assert (tmp_path / "share" / "exports").is_dir()
    if sys.platform == "win32":
        assert cap.out.strip() == str(tools)
        assert "Copy-Item" in cap.err
    assert "cp " in fb._copy_back_hint(Path("/Users/me/.thomsonlint/exports"), "macos")


# ---------------------------------------------------------------------------
# validate_json.py / gen_context.py
# ---------------------------------------------------------------------------

_copy_repo_subset = stage_repo
_sample_findings = sample_findings


def _validate(cwd: Path) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    return subprocess.run([sys.executable, "validate_json.py"], cwd=cwd, env=env,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace")


def test_validate_json_exit_codes(tmp_path):
    _copy_repo_subset(tmp_path)
    ok = _validate(tmp_path)
    assert ok.returncode == 0, ok.stdout + ok.stderr

    onto = tmp_path / "ontology" / "ontology.json"
    doc = json.loads(onto.read_text(encoding="utf-8"))
    doc.pop("rules")  # drop a required top-level key
    onto.write_text(json.dumps(doc), encoding="utf-8")
    bad = _validate(tmp_path)
    assert bad.returncode != 0 and "failed validation" in bad.stdout
    assert "$: 'rules' is a required property" in bad.stdout and "$schema" not in bad.stdout
    assert "Traceback" not in bad.stderr

    onto.write_text("{ not json", encoding="utf-8")
    assert _validate(tmp_path).returncode != 0


def test_gen_context_matches_committed_bundle():
    assert gen_context.build_bundle() == (REPO / "review_instructions.txt").read_bytes()


# ---------------------------------------------------------------------------
# run_review.py (everything except the real claude call)
# ---------------------------------------------------------------------------

def test_find_claude_rejects_batch_shim(monkeypatch):
    monkeypatch.setattr(run_review.shutil, "which", lambda _n: None)
    with pytest.raises(run_review.PipelineError, match="Missing command 'claude'"):
        run_review.find_claude()
    if os.name == "nt":
        monkeypatch.setattr(run_review.shutil, "which",
                            lambda _n: r"C:\npm\claude.CMD")
        with pytest.raises(run_review.PipelineError, match="batch shim"):
            run_review.find_claude()


def test_summarize_never_dumps_json():
    assert run_review.summarize({"result": "hi"})[0] == "hi"
    assert run_review.summarize({"result": "", "x": 1})[0] == ""
    # A null result used to print the whole envelope (issue #33).
    assert run_review.summarize({"result": None, "x": 1})[0] == ""
    # So did a result that is the findings JSON itself.
    assert run_review.summarize({"result": '{"issues": []}'})[0] == ""
    s = run_review.summarize({"result": "Review complete.", "total_cost_usd": 4.5,
                              "num_turns": 37, "duration_ms": 600000})[0]
    assert s == "Review complete.\n      Claude   : cost $4.50, 37 turns, 10.0 min"
    assert run_review.summarize({"structured_output": {"a": 1}})[1] == {"a": 1}


# Envelopes the CLI really wrote, cut to the fields that matter: the budget one
# is from issue #48, the other two from runs without a login and without network.
BUDGET_STOP = {
    "type": "result", "subtype": "error_max_budget_usd", "is_error": True,
    "terminal_reason": "budget_exhausted", "stop_reason": "tool_use",
    "errors": ["Reached maximum budget ($10)"], "total_cost_usd": 11.093664,
    "num_turns": 47, "duration_ms": 766530,
    "modelUsage": {"claude-opus-4-7": {"costUSD": 10.936059},
                   "claude-haiku-4-5-20251001": {"costUSD": 0.157605}}}
NO_LOGIN = {
    "type": "result", "subtype": "success", "is_error": True,
    "terminal_reason": "api_error", "api_error_status": None, "api_error": "no_credential",
    "result": "Not logged in \u00b7 Please run /login", "total_cost_usd": 0,
    "num_turns": 1, "duration_ms": 36, "modelUsage": {}}
NO_NETWORK = dict(NO_LOGIN, api_error="connection_failed",
                  result="API Error: Connection refused \u2014 a firewall or proxy may be "
                         "blocking it (ECONNREFUSED)")


@pytest.mark.parametrize("written", [True, False])
def test_a_budget_stop_says_so(tmp_path, monkeypatch, capsys, written):
    rc, _ = _run_pipeline(tmp_path, monkeypatch, BUDGET_STOP, rc=1,
                          write_findings=_sample_findings() if written else None,
                          overrides={"THOMSONLINT_BUDGET": "12"})
    out = capsys.readouterr().out
    assert rc == 1
    last = next(ln for ln in out.splitlines() if "claude stopped early" in ln)
    assert "the review's budget of $12 ran out (error_max_budget_usd)" in last
    assert "set THOMSONLINT_BUDGET to a higher amount" in last
    assert "exports/.claude.output (exit code 1)" in last
    assert ("reporting those" in last) is written
    assert ("nothing was reported" in last) is not written
    assert "cost $11.09, 47 turns, 12.8 min, stopped early" in out


@pytest.mark.parametrize("envelope", [NO_LOGIN, NO_NETWORK])
def test_an_api_error_is_said_once_in_its_own_words(tmp_path, monkeypatch, capsys, envelope):
    rc, _ = _run_pipeline(tmp_path, monkeypatch, envelope, rc=1)
    out = capsys.readouterr().out
    assert rc == 1 and out.count(envelope["result"]) == 1
    assert f"ERROR: claude stopped early: {envelope['result']} (api_error)." in out
    assert "BUDGET" not in out and "success" not in out


def test_stop_reason():
    def why(**doc):
        return run_review.stop_reason(doc, "10")
    assert why(subtype="success", is_error=False, terminal_reason="completed") is None
    assert why() is None and run_review.stop_reason([1], "10") is None
    # The subtype is missing or uninformative: the terminal reason still counts.
    assert "budget of $10 ran out" in why(terminal_reason="budget_exhausted")
    assert "THOMSONLINT_BUDGET" in why(subtype="error_during_execution",
                                       terminal_reason="budget_exhausted")
    assert why(subtype="success", terminal_reason="prompt_too_long") == "prompt_too_long"
    assert why(subtype="error_during_execution", is_error=True,
               errors=["first", "second\nline."]) == "first; second line (error_during_execution)"
    assert why(subtype="error_max_turns", errors=None) == "error_max_turns"
    assert why(is_error=True) == "unknown error"
    # Findings JSON is never printed (issue #33), nor a page of error text.
    assert why(is_error=True, result='{"issues": []}') == "unknown error"
    assert len(why(subtype="error_during_execution", errors=["x " * 5000])) < 600


def test_a_stop_claude_exits_0_on_is_still_said(tmp_path, monkeypatch, capsys):
    rc, _ = _run_pipeline(tmp_path, monkeypatch,
                          {"subtype": "success", "terminal_reason": "hook_stopped"})
    out = capsys.readouterr().out
    assert rc == 1 and "produced no findings; claude stopped early: hook_stopped;" in out
    rc, _ = _run_pipeline(tmp_path / "b", monkeypatch, NO_NETWORK,
                          write_findings=_sample_findings())
    out = capsys.readouterr().out
    assert rc == 0 and f"WARNING: claude stopped early: {NO_NETWORK['result']}" in out
    assert (tmp_path / "b/exports/demo-review.html").is_file()


def test_a_stop_without_an_envelope_points_to_the_output(tmp_path, monkeypatch, capsys):
    rc, _ = _run_pipeline(tmp_path, monkeypatch, "Segmentation fault", rc=3)
    out = capsys.readouterr().out
    assert rc == 3 and "not valid JSON" in out and "Details: exports/.claude.output" in out
    assert "gave no reason" not in out


def _fake_cli(monkeypatch, stdout="", error=None):
    calls = []

    def run(cmd, **kw):
        calls.append((cmd, kw))
        if error:
            raise error
        return SimpleNamespace(stdout=stdout, returncode=0)
    monkeypatch.setattr(run_review.subprocess, "run", run)
    return calls


def _initialized(models):
    return "\n".join(["not json", "[1]", '{"type": "system", "subtype": "hook_started"}',
                      json.dumps({"type": "control_response", "response": {
                          "subtype": "success", "request_id": "models",
                          "response": {"models": models}}})])


def test_resolve_model_asks_the_cli_without_a_prompt(monkeypatch):
    calls = _fake_cli(monkeypatch, _initialized([
        {"value": "default", "resolvedModel": "model-a"},
        {"value": "opus", "resolvedModel": "model-b"}, {"value": "old-cli"}]))
    assert run_review.resolve_model("claude", "opus") == "model-b"
    assert run_review.resolve_model("claude", "old-cli") is None
    assert run_review.resolve_model("claude", "not-listed") is None
    cmd, kw = calls[0]
    # Only the initialize request is sent: a user message would be a paid call.
    assert [json.loads(ln)["request"] for ln in kw["input"].splitlines()] == [
        {"subtype": "initialize"}]
    assert cmd[cmd.index("--print") + 1].startswith("--") and kw["timeout"]


@pytest.mark.parametrize("stdout, error", [
    ("", None), (_initialized(None), None), (_initialized([1]), None),
    ('{"type": "control_response", "response": {"subtype": "error"}}', None),
    ("", FileNotFoundError()), ("", subprocess.TimeoutExpired("claude", 1))])
def test_resolve_model_never_fails_a_review(monkeypatch, stdout, error):
    _fake_cli(monkeypatch, stdout, error)
    assert run_review.resolve_model("claude", "opus") is None


@pytest.mark.parametrize("model, resolved, banner, listed", [
    ("opus", "model-b", "opus (alias to model-b)", False),
    ("model-b", "model-b", "model-b", False),
    ("opus", None, "opus", True)])
def test_the_model_is_named_before_or_after_the_run(tmp_path, monkeypatch, capsys,
                                                    model, resolved, banner, listed):
    monkeypatch.setattr(run_review, "resolve_model", lambda _claude, _model: resolved)
    _run_pipeline(tmp_path, monkeypatch, BUDGET_STOP, rc=1,
                  overrides={"THOMSONLINT_MODEL": model})
    lines = capsys.readouterr().out.splitlines()
    assert f"      Model   : {banner}" in lines
    # Several models: all listed with their cost, none called the reviewer.
    assert ("      Models   : claude-opus-4-7 ($10.94), claude-haiku-4-5-20251001 ($0.16)"
            in lines) is listed


def test_validate_json_one_line_and_only(tmp_path):
    _copy_repo_subset(tmp_path)
    out = _validate(tmp_path).stdout
    assert "Validating ontology.json: SUCCESS" in out
    assert out.splitlines().count("Validating ontology.json: SUCCESS") == 1
    assert "against" not in out and "-----" not in out
    other = tmp_path / "exports" / "Other"
    other.mkdir(parents=True)
    (other / "Other-findings.json").write_text("{}", encoding="utf-8")
    all_files = _validate(tmp_path)
    assert all_files.returncode != 0 and "Other-findings" in all_files.stdout
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    r = subprocess.run([sys.executable, "validate_json.py", "--only",
                        "tests/sample_findings.json"], cwd=tmp_path, env=env,
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout
    assert "Other-findings" not in r.stdout
    assert "Validating sample_findings.json: SUCCESS" in r.stdout


def _run_pipeline(tmp_path, monkeypatch, envelope, rc: int = 0,
                  argv=None, write_findings=None, existing=None, overrides=None):
    _copy_repo_subset(tmp_path)
    stage_design(tmp_path)
    monkeypatch.setattr(run_review, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(run_review, "find_claude", lambda: "claude-fake")
    monkeypatch.delenv("THOMSONLINT_MODEL", raising=False)
    monkeypatch.delenv("THOMSONLINT_BUDGET", raising=False)
    for name, value in (overrides or {}).items():
        monkeypatch.setenv(name, value)
    path = tmp_path / "exports" / "demo-findings.json"
    if existing:
        path.write_bytes(as_bytes(existing))
    calls = []

    def runner(cmd, cwd, stdout, env):
        calls.append(cmd)
        # The reviewer's ``python`` is this interpreter (issue #38).
        assert env["PATH"].split(os.pathsep)[0] == str(Path(sys.executable).parent)
        assert not path.exists()        # an earlier review can't pass for this one
        stdout.write(as_bytes(envelope))
        if write_findings is not None:
            path.write_bytes(as_bytes(write_findings))
        if isinstance(rc, BaseException):
            raise rc
        return SimpleNamespace(returncode=rc)

    cwd = os.getcwd()
    try:
        result = run_review.main(["--no-capture"] if argv is None else argv, runner=runner)
    finally:
        os.chdir(cwd)
    return result, calls


def test_run_review_pipeline(tmp_path, monkeypatch, capsys):
    class FixedDay(datetime.date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 14)

    monkeypatch.setattr(run_review.datetime, "date", FixedDay)
    envelope = {"result": "Review done \u2713", "structured_output": _sample_findings()}
    rc, calls = _run_pipeline(tmp_path, monkeypatch, envelope)
    out = capsys.readouterr().out
    assert rc == 0, out
    cmd = calls[0]
    assert cmd[:2] == ["claude-fake", "--print"]
    for token in ("exports/demo-thomson-export-sch.json", "exports/demo-thomson-export-brd.json",
                  "exports/demo-findings.json", "review_date to '2026-12-14'", "project_name to 'demo'"):
        assert token in cmd[2]

    def flag(name):
        return cmd[cmd.index(name) + 1]
    flags = {f: flag(f) for f in ("--allowedTools", "--model", "--output-format",
                                  "--json-schema", "--max-budget-usd")}
    assert set(flags["--allowedTools"].split(",")) == {
        "Read", "Write", "WebSearch", "WebFetch", "Bash(curl:*)", "Bash(wget:*)",
        "Bash(python tools/validate_findings.py:*)", "Bash(python3 tools/validate_findings.py:*)"}
    assert flags["--model"] == "opus"
    assert flags["--output-format"] == "json"
    assert json.loads(flags["--json-schema"]) == json.loads(
        (REPO / "tests" / "findings_schema.json").read_text(encoding="utf-8"))
    assert flags["--max-budget-usd"] == "10"
    assert "--no-session-persistence" in cmd
    assert "Review done" in out
    # Every check really ran, and found nothing: a missing validator is only a
    # warning, so its absence must be asserted.
    assert "WARNING" not in out and "could not check" not in out
    # Findings recovered from structured_output, validated, report rendered.
    findings = json.loads((tmp_path / "exports" / "demo-findings.json")
                          .read_text(encoding="utf-8"))
    assert findings["project_name"] == "demo"
    html = (tmp_path / "exports" / "demo-review.html").read_text(encoding="utf-8")
    assert findings["issues"][0]["summary"] in html
    assert ((tmp_path / "review_instructions.txt").read_bytes()
            == (REPO / "review_instructions.txt").read_bytes())


def test_one_wrong_citation_is_named_and_still_reported(tmp_path, monkeypatch, capsys):
    doc = _sample_findings()
    hits = [ev for s in ("issues", "verified_checks", "cross_checks") for f in doc[s]
            for ev in f["evidence"] if "demo-thomson-export-brd.json" in ev["source"]]
    for ev in hits:
        ev["source"] = ev["source"].replace("demo-thomson-export-brd", "other-thomson-export-brd")
    assert hits
    rc, _ = _run_pipeline(tmp_path, monkeypatch, {"structured_output": doc})
    out = capsys.readouterr().out
    assert rc == 0 and "left 1 problem(s)" in out
    assert "not cited in any evidence.source: demo-thomson-export-brd.json." in out
    assert (tmp_path / "exports" / "demo-review.html").is_file()


def test_a_missing_validator_is_said_not_hidden(tmp_path, monkeypatch, capsys):
    """The intended fallback: the report is still made, with a warning."""
    real = run_review.coverage_problems

    def without(findings):
        (tmp_path / "tools" / "validate_findings.py").unlink()
        return real(findings)
    monkeypatch.setattr(run_review, "coverage_problems", without)
    rc, _ = _run_pipeline(tmp_path, monkeypatch, {"structured_output": _sample_findings()})
    assert rc == 0 and "could not check the findings" in capsys.readouterr().out
    assert (tmp_path / "exports" / "demo-review.html").is_file()


@pytest.mark.parametrize("had_earlier", [True, False])
@pytest.mark.parametrize("name", FAILURES)
def test_a_failed_run_keeps_the_last_valid_findings(tmp_path, monkeypatch, capsys, name, had_earlier):
    how, code, says, rejected = FAILURES[name]
    rc, _ = _run_pipeline(tmp_path, monkeypatch, how.get("envelope", {"result": "x"}),
                          rc=how.get("rc", 0), write_findings=how.get("writes"),
                          existing=EARLIER if had_earlier else None)
    out = capsys.readouterr().out
    assert rc == code and says in out and "nothing was reported" in out
    check_failure(tmp_path / "exports", had_earlier, rejected)


def test_ctrl_c_puts_the_last_valid_findings_back(tmp_path, monkeypatch):
    with pytest.raises(KeyboardInterrupt):
        _run_pipeline(tmp_path, monkeypatch, {}, rc=KeyboardInterrupt(), write_findings='{"half": ',
                      existing=EARLIER)
    check_failure(tmp_path / "exports", True, ['{"half": '])


def test_good_structured_output_replaces_a_bad_file(tmp_path, monkeypatch, capsys):
    rc, _ = _run_pipeline(tmp_path, monkeypatch, {
        "structured_output": _sample_findings(summary="In the envelope")}, write_findings='{"half": ')
    assert rc == 0 and "structured output instead" in capsys.readouterr().out
    assert "In the envelope" in (tmp_path / "exports/demo-review.html").read_text(encoding="utf-8")
    assert (tmp_path / "exports/demo-findings.json.rejected").is_file()


def test_half_a_surrogate_pair_is_kept_not_fatal(tmp_path, monkeypatch):
    """JSON can hold one, UTF-8 can't: writing it used to cut the file short."""
    doc = _sample_findings(summary="broken \ud83d emoji")
    rc, _ = _run_pipeline(tmp_path, monkeypatch, {"structured_output": doc})
    assert rc == 0
    saved = json.loads((tmp_path / "exports/demo-findings.json").read_text(encoding="utf-8"))
    assert saved["issues"][0]["summary"] == "broken \ud83d emoji"
    assert saved["verified_checks"] == doc["verified_checks"] and saved["export_date"]


def test_a_killed_run_is_recovered_by_the_next(tmp_path, monkeypatch):
    def killed_before(dst):
        stage_repo(dst)
        (dst / "exports/demo-findings.json.previous").write_bytes(EARLIER)
        (dst / "exports/demo-findings.json").write_text('{"half": ', encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "_copy_repo_subset", killed_before)
    rc, _ = _run_pipeline(tmp_path, monkeypatch, {}, rc=3)
    assert rc == 3
    check_failure(tmp_path / "exports", True, ['{"half": '])


def test_a_missing_package_is_named_before_anything_is_spent(tmp_path, monkeypatch, capsys):
    def without_jsonschema(dst):
        stage_repo(dst)
        (dst / "jsonschema.py").write_text(
            "raise ModuleNotFoundError(\"No module named 'jsonschema'\")\n", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "_copy_repo_subset", without_jsonschema)
    rc, calls = _run_pipeline(tmp_path, monkeypatch, {}, write_findings=_sample_findings())
    out = capsys.readouterr().out
    assert rc == 1 and not calls and "requirements.txt" in out and "jsonschema" in out


def test_another_designs_bad_findings_do_not_matter(tmp_path, monkeypatch, capfd):
    def with_other(dst):                                        # issue #33
        stage_repo(dst)
        (dst / "exports/Other").mkdir()
        (dst / "exports/Other/Other-findings.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "_copy_repo_subset", with_other)
    rc, _ = _run_pipeline(tmp_path, monkeypatch, {}, write_findings=_sample_findings())
    out = capfd.readouterr().out
    assert rc == 0 and "Validating demo-findings.json: SUCCESS" in out and "Other" not in out


def test_ending_a_run_twice_does_no_harm(tmp_path):
    findings = tmp_path / "d-findings.json"
    for earlier in (b"good", None):
        if earlier:
            findings.write_bytes(earlier)
        run_review.start(findings)
        findings.write_bytes(b"bad")
        for _ in range(2):
            run_review.abandon(findings)
            assert (findings.read_bytes() if findings.exists() else None) == earlier
        findings.unlink(missing_ok=True)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "d-findings.json.rejected", "d-findings.json.rejected-2"]


def test_every_problem_left_is_listed(tmp_path, monkeypatch, capsys):
    doc = _sample_findings()
    for issue in doc["issues"][:2]:
        issue["description"] = " "
    rc, _ = _run_pipeline(tmp_path, monkeypatch, {"structured_output": doc})
    out = capsys.readouterr().out
    assert rc == 0 and "left 2 problem(s)" in out
    assert "issues[0]" in out and "issues[1]" in out


def test_nothing_is_spent_if_the_review_could_not_be_checked(tmp_path, monkeypatch, capsys):
    def breaks(dst):
        stage_repo(dst)
        (dst / "examples/examples.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "_copy_repo_subset", breaks)
    rc, calls = _run_pipeline(tmp_path, monkeypatch, {}, existing=EARLIER)
    out = capsys.readouterr().out
    assert rc == 1 and not calls and "own files don't validate" in out
    assert (tmp_path / "exports/demo-findings.json").read_bytes() == EARLIER


def test_a_failed_report_is_not_a_success(tmp_path, monkeypatch):
    def breaks(dst):
        stage_repo(dst)
        (dst / "tools/gen_report.py").write_text("import sys; sys.exit(5)\n", encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "_copy_repo_subset", breaks)
    with pytest.raises(SystemExit) as stop:
        _run_pipeline(tmp_path, monkeypatch, {}, write_findings=_sample_findings(summary="New"),
                      existing=EARLIER)
    assert stop.value.code == 5
    assert b"New" in (tmp_path / "exports/demo-findings.json").read_bytes()


def test_findings_written_before_an_early_stop_are_reported(tmp_path, monkeypatch, capsys):
    # temp's review hit its budget just after writing its findings.
    rc, _ = _run_pipeline(tmp_path, monkeypatch, {"subtype": "error_max_budget_usd"}, rc=1,
                          write_findings=_sample_findings())
    assert rc == 1 and "stopped early" in capsys.readouterr().out
    assert (tmp_path / "exports" / "demo-review.html").is_file()
    # Findings from an earlier run are not this run's.
    old = _sample_findings()
    rc, _ = _run_pipeline(tmp_path / "b", monkeypatch, {}, rc=1, existing=old)
    assert rc == 1 and not (tmp_path / "b" / "exports" / "demo-review.html").exists()
    assert (tmp_path / "b/exports/demo-findings.json").read_bytes() == json.dumps(old).encode()


def test_the_report_named_at_the_end_exists(tmp_path, monkeypatch, capsys):
    # gen_report makes the name safe for a file; the closing line must follow.
    rc, _ = _run_pipeline(tmp_path, monkeypatch, {}, write_findings=dict(
        _sample_findings(), project_name="demo board/2"))
    named = capsys.readouterr().out.split("open '")[1].split("'")[0]
    assert rc == 0 and (tmp_path / named).is_file()


def test_a_bad_envelope_does_not_lose_written_findings(tmp_path, monkeypatch, capsys):
    rc, _ = _run_pipeline(tmp_path, monkeypatch, b"{bad", existing=_sample_findings(),
                          write_findings=_sample_findings(summary="Paid for"))
    out = capsys.readouterr().out
    assert rc == 0 and "using the findings file" in out
    assert "Paid for" in (tmp_path / "exports/demo-review.html").read_text(encoding="utf-8")


def test_reviewer_may_run_the_validator():
    # Issue #38: without these the headless reviewer can't check its findings.
    assert "Bash(python tools/validate_findings.py:*)" in run_review.ALLOWED_TOOLS
    assert "Bash(python3 tools/validate_findings.py:*)" in run_review.ALLOWED_TOOLS
    p = run_review.build_prompt("comet", "2026-12-10", "exports/comet/comet" + run_review.SCH_SUFFIX)
    assert "python tools/validate_findings.py exports/comet/comet-findings.json" in p
    assert "Do not run tools/gen_report.py" in p
    assert "export folder is exports/comet/" in p and "nowhere outside the repository" in p


def test_repair_verdicts():
    allowed = ["ok", "marginal", "fail", "n/a", "unverified"]
    doc = {"issues": [], "cross_checks": [{"evidence": [{"verdict": "OK", "source": "s"}]}],
           "verified_checks": [{"evidence": [
               {"verdict": "ok", "source": "s"},
               {"verdict": "ok (see minor finding on V_RWM)", "source": "s"},
               {"verdict": "Marginal - tight", "note": "at 85 C", "source": "s"},
               {"verdict": "n/a: no board", "source": "s"},
               {"verdict": "okay-ish", "source": "s"},
               {"note": "no verdict here", "source": "s"},
           ]}]}
    changes = run_review.repair_verdicts(doc, allowed)
    rows = doc["verified_checks"][0]["evidence"]
    assert [r.get("verdict") for r in rows] == ["ok", "ok", "marginal", "n/a", "unverified", None]
    assert rows[1]["note"] == "verdict: ok (see minor finding on V_RWM)"
    assert rows[2]["note"] == "at 85 C (verdict: Marginal - tight)"
    assert "verdict" not in rows[5] and rows[0] == {"verdict": "ok", "source": "s"}
    assert doc["cross_checks"][0]["evidence"][0]["verdict"] == "ok"
    assert len(changes) == 5
    assert run_review.repair_verdicts(None, allowed) == []


def test_run_review_repairs_a_bad_verdict_and_still_reports(tmp_path, monkeypatch, capsys):
    # Issue #38: Turbo's run lost its report over this one verdict.
    doc = _sample_findings()
    doc["verified_checks"][0]["evidence"][0]["verdict"] = "ok (see minor finding on V_RWM)"
    rc, _ = _run_pipeline(tmp_path, monkeypatch, {"result": "x", "structured_output": doc})
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "Repaired 1 evidence verdict(s)" in out
    assert "'ok (see minor finding on V_RWM)' -> 'ok'" in out
    fixed = json.loads((tmp_path / "exports" / "demo-findings.json").read_text(encoding="utf-8"))
    row = fixed["verified_checks"][0]["evidence"][0]
    assert row["verdict"] == "ok" and "ok (see minor finding on V_RWM)" in row["note"]
    assert (tmp_path / "exports" / "demo-review.html").is_file()


def test_run_review_stops_on_invalid_findings(tmp_path, monkeypatch, capsys):
    bad = _sample_findings()
    del bad["issues"]
    envelope = {"result": "x", "structured_output": bad}
    rc, _ = _run_pipeline(tmp_path, monkeypatch, envelope)
    assert rc != 0
    assert not (tmp_path / "exports" / "demo-review.html").exists()


def test_run_review_claude_failure_and_detection(tmp_path, monkeypatch, capsys):
    rc, _ = _run_pipeline(tmp_path, monkeypatch, {"result": "x"}, rc=7)
    assert rc == 7
    rc, calls = _run_pipeline(tmp_path / "b", monkeypatch, {}, argv=["--no-capture", "nope"])
    assert rc == 1 and not calls
    assert "Schematic not found: exports/nope-thomson-export-sch.json" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# run_review.py: capture from Fusion before reviewing (issues #34, #35)
# ---------------------------------------------------------------------------

def _fake_capture(monkeypatch, tmp_path, ping_rc=0, design="Power"):
    import fusion_bridge
    import fusion_export
    folder = tmp_path / "exports" / design
    seen = {}

    def run(args):
        seen["verb"] = args.verb
        seen["no_board"] = args.no_board
        seen["run_erc"], seen["run_drc"] = args.run_erc, args.run_drc
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{design}-thomson-export-sch.json").write_text("{}", encoding="utf-8")
        if not args.no_board:
            (folder / f"{design}-thomson-export-brd.json").write_text("{}", encoding="utf-8")
        args._resolved_out = folder
        return 0

    monkeypatch.setattr(fusion_bridge, "main", lambda argv: ping_rc)
    monkeypatch.setattr(fusion_export, "run", run)
    return seen


def test_run_review_captures_the_fusion_design(tmp_path, monkeypatch, capsys):
    _copy_repo_subset(tmp_path)
    # A stale second design must not matter: Fusion decides (issue #35).
    (tmp_path / "exports" / "Other").mkdir(parents=True)
    (tmp_path / "exports" / "Other" / "Other-thomson-export-sch.json").write_text("{}")
    seen = _fake_capture(monkeypatch, tmp_path)
    monkeypatch.setattr(run_review, "REPO_ROOT", tmp_path)
    monkeypatch.delenv("THOMSONLINT_NO_CAPTURE", raising=False)
    monkeypatch.setattr(run_review, "find_claude", lambda: "fake")
    monkeypatch.chdir(tmp_path)
    calls = []

    def runner(cmd, **kw):
        calls.append(cmd)
        return SimpleNamespace(returncode=7)

    assert run_review.main([], runner=runner) == 7
    assert seen == {"verb": "all", "no_board": False, "run_erc": True, "run_drc": True}
    prompt = calls[0][2]
    assert "captured from Fusion just before this run" in prompt
    assert "exports/Power/Power-thomson-export-sch.json" in prompt
    assert "exports/Power/Power-thomson-export-brd.json" in prompt
    assert "Other" not in prompt


def test_run_review_stops_before_spending_when_fusion_is_down(tmp_path, monkeypatch, capsys):
    _copy_repo_subset(tmp_path)
    seen = _fake_capture(monkeypatch, tmp_path, ping_rc=2)
    monkeypatch.setattr(run_review, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(run_review, "find_claude", lambda: "claude-fake")
    monkeypatch.delenv("THOMSONLINT_NO_CAPTURE", raising=False)
    calls = []
    cwd = os.getcwd()
    try:
        rc = run_review.main([], runner=lambda *a, **k: calls.append(a))
    finally:
        os.chdir(cwd)
    assert rc == 1 and not calls
    assert not seen
    assert "Fusion did not answer" in capsys.readouterr().out


def test_run_review_rejects_a_name_fusion_does_not_have_open(tmp_path, monkeypatch):
    _copy_repo_subset(tmp_path)
    _fake_capture(monkeypatch, tmp_path, design="Power")
    monkeypatch.setattr(run_review, "REPO_ROOT", tmp_path)
    with pytest.raises(run_review.PipelineError, match="open in Fusion is 'Power'"):
        run_review.capture_from_fusion("Actuator_Controller")


def test_run_review_no_capture_env(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("THOMSONLINT_NO_CAPTURE", "1")
    import fusion_bridge
    monkeypatch.setattr(fusion_bridge, "main", lambda argv: pytest.fail("pinged Fusion"))
    rc, calls = _run_pipeline(tmp_path, monkeypatch, {"result": "x"}, rc=7, argv=[])
    assert rc == 7 and calls
    assert "Skip Step 0" in calls[0][2]


# ---------------------------------------------------------------------------
# run_review.py --scope (issue #30)
# ---------------------------------------------------------------------------

def test_run_review_scope_sch_skips_the_board_capture(tmp_path, monkeypatch):
    _copy_repo_subset(tmp_path)
    seen = _fake_capture(monkeypatch, tmp_path)
    monkeypatch.setattr(run_review, "REPO_ROOT", tmp_path)
    name, sch, brd = run_review.capture_from_fusion(None, "sch")
    assert seen == {"verb": "all", "no_board": True, "run_erc": True, "run_drc": False}
    assert name == "Power" and sch.is_file() and brd is None


def test_run_review_scope_prompts():
    sch = "exports/p/p-thomson-export-sch.json"
    brd = "exports/p/p-thomson-export-brd.json"
    p = run_review.build_prompt("p", "2026-12-09", sch, brd, captured="Fusion", scope="sch")
    assert brd not in p and "review_scope to 'schematic'" in p
    p = run_review.build_prompt("p", "2026-12-09", sch, brd, captured="Fusion", scope="brd")
    assert brd in p and "layout findings only" in p and "review_scope to 'board'" in p
    assert "review_scope" not in run_review.build_prompt("p", "2026-12-09", sch, brd)


def test_partial_review_note_comes_first_and_help_lists_scopes(tmp_path, monkeypatch, capsys):
    # Turbo's #30 follow-ups: a clear note before anything else, and readable help.
    assert run_review.partial_review_note("full") is None
    assert run_review.partial_review_note("sch").startswith("NOTE: partial review: schematic")
    assert run_review.partial_review_note("brd").startswith("NOTE: partial review: board")
    monkeypatch.setattr(run_review, "find_claude", lambda: (_ for _ in ()).throw(
        run_review.PipelineError("stop here")))
    cwd = os.getcwd()
    try:
        assert run_review.main(["--scope", "sch"]) == 1
    finally:
        os.chdir(cwd)
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("NOTE: partial review: schematic") and "stop here" in out[1]

    with pytest.raises(SystemExit):
        run_review.main(["--help"])
    help_text = capsys.readouterr().out
    assert "[--scope <full|sch|brd>]" in help_text and "issue #30" not in help_text
    help_text = " ".join(help_text.split())
    for text in ("sch: schematic findings only, no board capture",
                 "brd: layout findings only", "full: everything (default)"):
        assert text in help_text


def test_new_reviewer_file_wins_and_overrides_reach_cli(tmp_path, monkeypatch):
    doc = _sample_findings()
    doc["issues"][0]["summary"] = "New reviewer file"
    rc, calls = _run_pipeline(tmp_path, monkeypatch, {"structured_output": _sample_findings()},
                              write_findings=doc, overrides={"THOMSONLINT_MODEL": "model-test",
                                                            "THOMSONLINT_BUDGET": "7"})
    assert rc == 0
    cmd = calls[0]
    assert cmd[cmd.index("--model") + 1] == "model-test"
    assert cmd[cmd.index("--max-budget-usd") + 1] == "7"
    assert "New reviewer file" in (tmp_path / "exports/demo-review.html").read_text(encoding="utf-8")


def test_no_capture_does_not_publish_stale_findings(tmp_path, monkeypatch):
    doc = _sample_findings()
    doc["issues"][0]["summary"] = "Fresh response"
    rc, _ = _run_pipeline(tmp_path, monkeypatch, {"structured_output": doc}, existing=_sample_findings())
    assert rc == 0
    saved = json.loads((tmp_path / "exports/demo-findings.json").read_text(encoding="utf-8"))
    assert saved["issues"][0]["summary"] == "Fresh response"
    assert "Fresh response" in (tmp_path / "exports/demo-review.html").read_text(encoding="utf-8")


def test_malformed_envelope_and_missing_output_stop(tmp_path, monkeypatch, capsys):
    rc, _ = _run_pipeline(tmp_path, monkeypatch, b"{bad")
    assert rc == 1 and "not valid JSON" in capsys.readouterr().out
    assert not (tmp_path / "exports/demo-review.html").exists()
    rc, _ = _run_pipeline(tmp_path / "missing", monkeypatch, {})
    assert rc == 1 and "produced no findings" in capsys.readouterr().out
    assert not (tmp_path / "missing/exports/demo-review.html").exists()
    assert not (tmp_path / "missing/exports/demo-findings.json").exists()


def test_run_review_scope_brd_needs_a_board(tmp_path, monkeypatch, capsys):
    _copy_repo_subset(tmp_path)
    (tmp_path / "exports" / "demo-thomson-export-sch.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(run_review, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(run_review, "find_claude", lambda: "claude-fake")
    calls = []
    cwd = os.getcwd()
    try:
        rc = run_review.main(["--no-capture", "--scope", "brd"],
                             runner=lambda *a, **k: calls.append(a))
    finally:
        os.chdir(cwd)
    assert rc == 1 and not calls
    assert "--scope brd, but there is no board export" in capsys.readouterr().out
