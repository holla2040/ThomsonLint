#!/usr/bin/env python3
"""ThomsonLint non-interactive review pipeline (Windows, macOS, Linux).

Usage:
    python tools/run_review.py                    # capture the design open in Fusion, review it
    python tools/run_review.py MySpecialProject   # same, and check Fusion has that design open
    python tools/run_review.py --no-capture [MySpecialProject]
                                                  # review existing exports, no Fusion
    python tools/run_review.py --scope sch        # schematic findings only (no board capture)
    python tools/run_review.py --scope brd        # layout findings only
    python tools/run_review.py --kicad path/to/Project.kicad_pro
                                                  # capture a KiCad project instead of Fusion

Environment:
    THOMSONLINT_MODEL       Claude model to use (default: opus, Claude Code's
                            alias for the current Opus). The model an alias
                            stands for is printed before the run if the CLI
                            tells, else the models used are printed after it
    THOMSONLINT_BUDGET      Max spend in USD per run (default: 10 [dollars])
    THOMSONLINT_NO_CAPTURE  1 = same as --no-capture (exports you made yourself)
    THOMSONLINT_KICAD_PROJECT  a .kicad_pro (or its folder): same as --kicad
    KICAD_CLI               kicad-cli to use (default: PATH, then the standard
                            install folders)

Requirements: the ``claude`` (Claude Code CLI) on PATH. The CLI's JSON
envelope is parsed here. The validate and report steps run under the same
Python interpreter as this script (``sys.executable``), so a venv just works.

What it does, in order:

1. Captures the design open in Fusion (issue #34): ``fusion_bridge.py ping``,
   then ``fusion_export.py all --run-erc --run-drc`` (issue #37); the review is of the folder that capture
   wrote. If Fusion does not answer, it stops before anything is spent.
   With --kicad (or THOMSONLINT_KICAD_PROJECT) it captures that KiCad project
   with ``kicad_capture.py all`` instead (ERC and DRC always run there).
   With --no-capture it instead finds the design under exports/: its folder
   exports/<design>/, or a legacy flat exports/*-thomson-export-sch.json
2. Regenerates review_instructions.txt (tools/gen_context.py)
3. ``claude --print`` with --allowedTools, --model, --output-format json,
   --json-schema <tests/findings_schema.json>, --no-session-persistence and
   --max-budget-usd; the envelope is saved to <export folder>/.claude.output
   The reviewer may run ``python tools/validate_findings.py`` on its own
   findings file and fix what it reports (issue #38); this interpreter's
   directory is put first on its PATH so ``python`` is the one running here.
4. Prints Claude's closing message (never the findings JSON or the raw
   envelope, issue #33) and the cost. Takes the findings file Claude wrote, or
   else the envelope's ``structured_output``; repairs evidence verdicts outside
   the schema's list, e.g. "ok (see minor finding)" becomes verdict "ok" with
   the rest kept in the row's note (#38); then validate_json.py --only. If
   claude stopped early, the reason is printed (issue #48), e.g. that the
   budget ran out. Usable findings it left are still reported, with a warning;
   the exit code is claude's. Unusable ones are
   set aside as <name>.rejected, and the findings that were in the folder
   before (a --no-capture run; a capture has moved them to history/) are put
   back, also after Ctrl-C.
5. Runs tools/validate_findings.py and prints what the reviewer left unfixed,
   without discarding the review; then tools/gen_report.py, which also writes
   thomsonlint-proof.json (tools/review_proof.py), a record of the run without
   design data, for pull requests

Example with overrides (PowerShell):
    $env:THOMSONLINT_MODEL = "sonnet"; $env:THOMSONLINT_BUDGET = "15"
    python tools/run_review.py
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import gen_context  # noqa: E402
import run_history  # noqa: E402
import shared_files  # noqa: E402

DEFAULT_MODEL = "opus"     # an alias, so it follows new Opus releases
DEFAULT_BUDGET = "10"
MODEL_LOOKUP_TIMEOUT_S = 20     # it takes about 1 s; a hung one only loses the name
# The validator commands let the reviewer check and fix its own findings, as
# /design-review does (issue #38). Both spellings: macOS has no ``python``
# outside a venv.
VALIDATOR = "tools/validate_findings.py"
ALLOWED_TOOLS = ("Read,Write,WebSearch,WebFetch,Bash(curl:*),Bash(wget:*),"
                 f"Bash(python {VALIDATOR}:*),Bash(python3 {VALIDATOR}:*)")
SCH_SUFFIX = "-thomson-export-sch.json"


class PipelineError(RuntimeError):
    """A fatal pipeline condition; the message is printed as ``ERROR: ...``."""


BRD_SUFFIX = "-thomson-export-brd.json"


def _board_for(sch: Path) -> Path:
    """The board export beside ``sch``: same prefix, else the folder's only one
    (a direct capture names them e.g. comet_sch-... / comet_brd-...)."""
    prefix = sch.name[: -len(SCH_SUFFIX)]
    exact = sch.parent / f"{prefix}{BRD_SUFFIX}"
    if exact.is_file():
        return exact
    boards = sorted(sch.parent.glob(f"*{BRD_SUFFIX}"))
    return boards[0] if len(boards) == 1 else exact


def detect_project(exports: Path, project: str | None) -> tuple[str, Path, Path | None]:
    """(project, sch, brd). Each design has its own folder exports/<design>/;
    a legacy flat exports/ still works. The argument names the export folder
    or the file prefix; without it there must be exactly one design.
    ``brd`` is None for a schematic-only design."""
    def folder_sch(folder: Path) -> list[Path]:
        return sorted(folder.glob(f"*{SCH_SUFFIX}")) if folder.is_dir() else []

    if project:
        in_folder = folder_sch(exports / project)
        if len(in_folder) == 1:
            sch, name = in_folder[0], project
        else:
            sch, name = exports / f"{project}{SCH_SUFFIX}", project
    else:
        found = [(s, s.name[: -len(SCH_SUFFIX)]) for s in folder_sch(exports)]
        for sub in sorted(p for p in exports.iterdir() if p.is_dir()) if exports.is_dir() else []:
            subs = folder_sch(sub)
            if len(subs) == 1:
                found.append((subs[0], sub.name))
        if not found:
            raise PipelineError(f"No *{SCH_SUFFIX} found in exports/ or exports/<design>/")
        if len(found) > 1:
            raise PipelineError(
                "Multiple designs in exports/ ("
                + ", ".join(n for _, n in found)
                + "). Pass the design name as the first argument.")
        sch, name = found[0]
    if not sch.is_file():
        raise PipelineError(f"Schematic not found: {_rel(sch)}")
    brd = _board_for(sch)
    return name, sch, (brd if brd.is_file() else None)


SCOPES = {"full": "full", "sch": "schematic", "brd": "board"}


def partial_review_note(scope: str) -> str | None:
    """The line printed before anything happens on a partial review (#30)."""
    return {"sch": "NOTE: partial review: schematic (no board capture, schematic "
                   "findings only)",
            "brd": "NOTE: partial review: board (layout findings only; the "
                   "schematic is read for context)"}.get(scope)


class _HelpFormatter(argparse.HelpFormatter):
    """Keep the line breaks written in a help text; wrap each line."""

    def _split_lines(self, text, width):
        return [line for part in text.splitlines()
                for line in (textwrap.wrap(part, width) or [""])]


def capture_from_fusion(project: str | None, scope: str = "full") -> tuple[str, Path, Path | None]:
    """Ping Fusion, capture the design open there, return detect_project's
    tuple for the folder the capture wrote. Raises PipelineError, before any
    money is spent, if Fusion does not answer or the capture fails."""
    import fusion_bridge  # late: --no-capture needs neither module
    import fusion_export

    if fusion_bridge.main(["ping"]) != 0:
        raise PipelineError(
            "Fusion did not answer, so nothing was captured or reviewed. Check that "
            "Fusion is running with the 'Fusion MCP Server' enabled and the design "
            "open, or use --no-capture (THOMSONLINT_NO_CAPTURE=1) to review the "
            "exports already in exports/.")
    # Fresh ERC / DRC before every review (issue #37). Unapproved errors are
    # printed as a warning; they don't stop the review.
    args = fusion_export.build_args(
        ["all", "--run-erc"] + (["--no-board"] if scope == "sch" else ["--run-drc"]))
    if fusion_export.run(args) != 0:
        raise PipelineError("The Fusion capture failed (see above); nothing was reviewed.")
    folder = getattr(args, "_resolved_out", None)
    if folder is None:
        raise PipelineError("The Fusion capture wrote no export folder; nothing was reviewed.")
    folder = Path(folder)
    if project and project != folder.name:
        raise PipelineError(
            f"You asked for '{project}', but the design open in Fusion is "
            f"'{folder.name}' (captured to {_rel(folder)}). Select the right design "
            "in Fusion, or leave out the name.")
    return detect_project(folder.parent, folder.name)


def capture_from_kicad(kicad: str, project: str | None,
                       scope: str = "full") -> tuple[str, Path, Path | None]:
    """Capture a KiCad project (``kicad_capture.py all``), return detect_project's
    tuple for the folder it wrote. Raises PipelineError, before any money is
    spent, if kicad-cli is missing or the capture fails."""
    import kicad_capture  # late: only a KiCad review needs it

    args = kicad_capture.build_args(
        ["all", kicad] + (["--no-board"] if scope == "sch" else []))
    if kicad_capture.run(args) != 0:
        raise PipelineError("The KiCad capture failed (see above); nothing was reviewed.")
    folder = Path(args._resolved_out)
    if project and project != folder.name:
        raise PipelineError(
            f"You asked for '{project}', but {kicad} is captured to {_rel(folder)}. "
            "Leave out the name, or name that folder.")
    return detect_project(folder.parent, folder.name)


def find_claude() -> str:
    """The ``claude`` executable on PATH (PATHEXT-aware on Windows)."""
    claude = shutil.which("claude")
    if not claude:
        raise PipelineError("Missing command 'claude'. Please install and try again.")
    if os.name == "nt" and claude.lower().endswith((".cmd", ".bat")):
        # cmd.exe re-parses the arguments; the JSON schema's quotes and
        # metacharacters would not survive it.
        raise PipelineError(
            f"'claude' resolves to a batch shim ({claude}); its arguments go through "
            "cmd.exe, which mangles the JSON schema. Install the native Claude Code "
            "(claude.exe) or put it first on PATH.")
    return claude


def build_prompt(project: str, review_date: str, sch: str | None = None,
                 brd: str | None = None, captured: str | None = None,
                 scope: str = "full") -> str:
    """``captured``: what captured the exports just now ("Fusion" or "KiCad"),
    or None when the review reads exports already in the folder."""
    if sch is None:   # legacy flat exports/
        sch = f"exports/{project}-thomson-export-sch.json"
        brd = brd or f"exports/{project}-thomson-export-brd.json"
    folder = sch.rsplit("/", 1)[0] if "/" in sch else "exports"
    if scope == "sch":
        brd = None
    inputs = f"Read and analyse {sch} and {brd}. " if brd else (
        f"Read and analyse {sch}; review the schematic only"
        + (" (a schematic-only review was asked for). " if scope == "sch"
           else ", because the design has no board. "))
    scope_text = {
        "sch": "Review scope: schematic (see 'Review scope' in the instructions); "
               "set review_scope to 'schematic'. ",
        "brd": "Review scope: board (see 'Review scope' in the instructions): "
               "report layout findings only, reading the schematic for context; "
               "set review_scope to 'board'. ",
    }.get(scope, "")
    step0 = (f"The exports were captured from {captured} just before this run: skip "
             "Step 0 (Live Fusion Capture / KiCad Capture) and do not try to reach "
             "Fusion or run kicad-cli. "
             if captured else
             "Skip Step 0 (Live Fusion Capture / KiCad Capture): review the exports "
             "already in the export folder and do not try to reach Fusion or run "
             "kicad-cli. ")
    return (
        "Follow the instructions in review_instructions.txt exactly. "
        f"The export folder is {folder}/: write every working file there and "
        "nowhere outside the repository, except datasheets, which go in "
        f"{shared_files.SHARED_DATASHEETS}/. "
        + step0 + inputs + scope_text +
        f"Write the findings to {folder}/{project}-findings.json and run "
        f"'python {VALIDATOR} {folder}/{project}-findings.json'; fix every "
        "problem it reports and re-run it until it passes. Every evidence "
        "verdict must be exactly one of the schema's values; put any "
        "qualifier in the row's note. Do not run tools/gen_report.py: this "
        "script does that after you finish. "
        "Output a JSON object matching tests/findings_schema.json. "
        f"Set project_name to '{project}' and review_date to '{review_date}'."
    )


def _verdicts(schema_path: Path) -> list[str]:
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    return schema["definitions"]["evidenceRow"]["properties"]["verdict"]["enum"]


def repair_verdicts(doc: dict, allowed: list[str]) -> list[str]:
    """Bring evidence verdicts outside ``allowed`` back into it (issue #38).

    A verdict that starts with an allowed value ("ok (see minor finding on
    V_RWM)", "Marginal - tight") keeps that value; anything else becomes
    "unverified". The original text is kept in the row's note, so nothing the
    reviewer wrote is lost. Returns one line per repaired row.
    """
    import re
    changes = []
    if not isinstance(doc, dict):
        return changes
    by_len = sorted(allowed, key=len, reverse=True)
    for section in ("issues", "verified_checks", "cross_checks"):
        entries = doc.get(section)
        for i, entry in enumerate(entries if isinstance(entries, list) else []):
            if not isinstance(entry, dict):
                continue
            rows = entry.get("evidence")
            for j, row in enumerate(rows if isinstance(rows, list) else []):
                if not isinstance(row, dict) or "verdict" not in row:
                    continue
                v = row["verdict"]
                if v in allowed:
                    continue
                text = str(v).strip()
                new = next((a for a in by_len
                            if re.match(re.escape(a) + r"(?![\w/])", text, re.I)),
                           "unverified")
                kept = f"verdict: {text}"
                row["note"] = f"{row['note']} ({kept})" if row.get("note") else kept
                row["verdict"] = new
                changes.append(f"{section}[{i}].evidence[{j}]: {text!r} -> {new!r}")
    return changes


def build_claude_cmd(claude: str, prompt: str, model: str, budget: str,
                     schema_text: str) -> list[str]:
    return [
        claude, "--print", prompt,
        "--allowedTools", ALLOWED_TOOLS,
        "--model", model,
        "--output-format", "json",
        "--json-schema", schema_text,
        "--no-session-persistence",
        "--max-budget-usd", budget,
    ]


def resolve_model(claude: str, model: str) -> str | None:
    """The model ID ``model`` stands for, as the installed CLI says, or None.

    Sends the Agent SDK's ``initialize`` request, whose answer lists the models
    with their ``resolvedModel`` (Claude Code 2.1.197+). It holds no prompt, so
    no model is called and nothing is spent. --safe-mode keeps hooks, plugins
    and MCP servers from starting, but leaves model settings in force. Any
    failure means None: this must never stop a review.
    """
    request = {"type": "control_request", "request_id": "models",
               "request": {"subtype": "initialize"}}
    try:
        out = subprocess.run(
            [claude, "--print", "--safe-mode", "--model", model, "--verbose",
             "--input-format", "stream-json", "--output-format", "stream-json",
             "--no-session-persistence"],
            input=json.dumps(request) + "\n", capture_output=True, cwd=REPO_ROOT,
            encoding="utf-8", errors="replace", timeout=MODEL_LOOKUP_TIMEOUT_S).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        try:
            message = json.loads(line)
            if message["type"] != "control_response":
                continue
            for entry in message["response"]["response"]["models"]:
                if entry["value"] == model:
                    resolved = entry.get("resolvedModel")
                    return resolved if isinstance(resolved, str) and resolved else None
        except (ValueError, KeyError, TypeError, AttributeError):
            continue
    return None


def _is_json_text(text: str) -> bool:
    t = text.strip()
    if not t.startswith(("{", "[")):
        return False
    try:
        json.loads(t)
    except json.JSONDecodeError:
        return False
    return True


def _stop_code(doc: dict) -> str | None:
    """The envelope's own code for an early stop; None if claude finished.
    API and login errors come with subtype "success", so that says nothing."""
    subtype, terminal = doc.get("subtype"), doc.get("terminal_reason")
    if isinstance(subtype, str) and subtype.startswith("error"):
        return subtype
    if isinstance(terminal, str) and terminal and terminal != "completed":
        return terminal
    return "unknown error" if doc.get("is_error") else None


def stop_reason(doc: object, budget: str) -> str | None:
    """Why claude stopped early, in plain words (issue #48), or None if the
    envelope gives no reason."""
    code = _stop_code(doc) if isinstance(doc, dict) else None
    if code is None:
        return None
    if (doc.get("subtype") == "error_max_budget_usd"
            or doc.get("terminal_reason") == "budget_exhausted"):
        return (f"the review's budget of ${budget} ran out ({code}). To allow more, set "
                "THOMSONLINT_BUDGET to a higher amount in dollars")
    errors = doc.get("errors")
    said = [e for e in (errors if isinstance(errors, list) else []) if isinstance(e, str)]
    if not said and doc.get("is_error") and isinstance(doc.get("result"), str) \
            and not _is_json_text(doc["result"]):
        said = [doc["result"]]
    text = textwrap.shorten("; ".join(said), 500, placeholder=" ...").rstrip(".")
    return f"{text} ({code})" if text else code


def _models_used(doc: dict) -> str | None:
    """Every model in ``modelUsage`` with its cost. Claude Code also uses small
    models for side jobs, so with several, none is called the reviewer."""
    usage = doc.get("modelUsage")
    if not isinstance(usage, dict) or not usage:
        return None
    return ", ".join(
        f"{name} (${u['costUSD']:.2f})"
        if isinstance(u, dict) and isinstance(u.get("costUSD"), (int, float)) else name
        for name, u in usage.items())


def read_envelope(envelope_text: str) -> object:
    try:
        return json.loads(envelope_text)
    except json.JSONDecodeError as exc:
        raise PipelineError(f".claude.output is not valid JSON: {exc}") from exc


def summarize(doc: object, list_models: bool = False) -> tuple[str, object]:
    """(console summary, structured_output) from the CLI's JSON envelope.

    The summary is Claude's closing message plus one line of run stats, and
    with ``list_models`` the models used. It is never the raw envelope or the
    findings JSON (issue #33): those are pages long, and both are on disk
    (.claude.output, the findings file). An error's text is left to
    ``stop_reason``.
    """
    if not isinstance(doc, dict):
        return "", None
    lines = []
    result = doc.get("result")
    if isinstance(result, str) and result.strip() and not doc.get("is_error") \
            and not _is_json_text(result):
        lines.append(result.strip())
    stats = []
    if isinstance(doc.get("total_cost_usd"), (int, float)):
        stats.append(f"cost ${doc['total_cost_usd']:.2f}")
    if isinstance(doc.get("num_turns"), int):
        stats.append(f"{doc['num_turns']} turns")
    if isinstance(doc.get("duration_ms"), (int, float)):
        stats.append(f"{doc['duration_ms'] / 60000:.1f} min")
    if doc.get("is_error"):
        stats.append("stopped early")
    if stats:
        lines.append("      Claude   : " + ", ".join(stats))
    used = _models_used(doc) if list_models else None
    if used:
        lines.append(f"      Models   : {used}")
    return "\n".join(lines), doc.get("structured_output")


def _rel(path: Path) -> str:
    try:
        return Path(path).relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return str(path)


def _run_step(cmd: list[str]) -> None:
    rc = subprocess.run(cmd, cwd=REPO_ROOT).returncode
    if rc != 0:
        raise SystemExit(rc)


def repair_file(findings: Path) -> list[str]:
    """``repair_verdicts`` on a findings file; rewrites it if needed."""
    try:
        doc = json.loads(findings.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []       # validate_json reports it
    fixed = repair_verdicts(doc, _verdicts(REPO_ROOT / "tests" / "findings_schema.json"))
    if fixed:
        run_history.write_json(findings, doc)
    return fixed


def preflight() -> str | None:
    """Why a finished review could not be checked or reported here, or None.
    Asked before anything is spent: a missing package or a broken ontology
    must not be taken for bad findings afterwards."""
    r = subprocess.run([sys.executable, "-X", "utf8", "validate_json.py", "--only"],
                       cwd=REPO_ROOT, capture_output=True, encoding="utf-8", errors="replace")
    if r.returncode == 0:
        return None
    if "No module named" in r.stderr:
        return (f"{r.stderr.strip().splitlines()[-1]} (python: {sys.executable}). Activate the "
                "venv, or run: python -m pip install -r requirements.txt")
    return (r.stdout + r.stderr).strip() + "\nThomsonLint's own files don't validate; fix them first."


# While a review runs, the findings of the last one wait in <name>.previous, so
# they can't pass for the new run's. They are dropped only when the new ones are
# known to be usable; however else a run ends, they are put back unchanged, and
# what the run wrote is set aside as <name>.rejected. An empty .previous means
# there were none before; none at all, that no run is under way, so ending a run
# twice does no harm.

def _previous(findings: Path) -> Path:
    return findings.with_name(findings.name + ".previous")


def _set_aside(findings: Path) -> None:
    if not findings.exists():
        return
    if not findings.read_bytes().strip():
        findings.unlink()
        return
    n, rejected = 1, findings.with_name(findings.name + ".rejected")
    while rejected.exists():        # an earlier one was paid for, too
        n += 1
        rejected = findings.with_name(f"{findings.name}.rejected-{n}")
    os.replace(findings, rejected)
    print(f"      Set aside as {_rel(rejected)}")


def abandon(findings: Path) -> None:
    """End a run without usable findings."""
    previous = _previous(findings)
    if not previous.exists():
        return
    _set_aside(findings)
    if previous.stat().st_size:
        os.replace(previous, findings)
    else:
        previous.unlink()


def start(findings: Path) -> None:
    """Make way for a run's findings."""
    abandon(findings)       # the last run, if it was killed outright
    if findings.exists():
        os.replace(findings, _previous(findings))
    else:
        _previous(findings).touch()


def _usable(findings: Path) -> bool:
    try:
        fixed = repair_file(findings)
    except Exception as exc:        # e.g. JSON nested too deeply to walk
        print(f"      {_rel(findings)} can't be read: {type(exc).__name__}: {exc}")
        return False
    if fixed:
        print(f"      Repaired {len(fixed)} evidence verdict(s) outside the "
              "schema (original text kept in the note):")
        for line in fixed:
            print(f"        {line}")
    sys.stdout.flush()
    return subprocess.run([sys.executable, "validate_json.py", "--only", _rel(findings)],
                          cwd=REPO_ROOT).returncode == 0


def settle(findings: Path, envelope: Path, rc: int, budget: str,
           list_models: bool = False) -> int:
    """After claude ended with ``rc``: keep the findings it wrote to its file,
    else those in its structured output (its closing steps may have been
    blocked). Returns 0, or the exit code if neither can be used."""
    summary, structured, trouble, reason = "", None, None, None
    try:
        doc = read_envelope(envelope.read_text(encoding="utf-8"))
        summary, structured = summarize(doc, list_models)
        reason = stop_reason(doc, budget)
    except (PipelineError, UnicodeDecodeError, OSError, RecursionError) as exc:
        trouble = f"{_rel(envelope)} can't be read: {exc}"
    if summary:
        print(summary)
    if rc != 0:
        if not reason and trouble and envelope.is_file() and envelope.stat().st_size:
            reason = trouble
        elif not reason:    # e.g. a bad option: only claude's stderr says why
            reason = "it gave no reason in its output; see any message from it above"
        stopped = f"claude stopped early: {reason}. "
        see = f" Details: {_rel(envelope)} (exit code {rc})."
    unusable = False
    for source in ("file", "structured output"):
        if source == "structured output":
            if not isinstance(structured, dict):
                break
            run_history.write_json(findings, structured)
        if not findings.exists():
            continue
        if _usable(findings):
            _previous(findings).unlink(missing_ok=True)
            if unusable:
                print("      WARNING: the findings file can't be used; using the reviewer's "
                      "structured output instead.")
            if rc != 0:
                print(f"      WARNING: {stopped}It had written its findings; "
                      f"reporting those. They may be incomplete.{see}")
            elif trouble:
                print(f"      WARNING: {trouble}; using the findings file.")
            elif reason:
                print(f"      WARNING: claude stopped early: {reason}. Reporting the "
                      "findings it left; they may be incomplete.")
            print(f"      Findings : {_rel(findings)}")
            return 0
        unusable = True
        _set_aside(findings)
    abandon(findings)
    if rc != 0:
        print(f"ERROR: {stopped}It left no usable findings; nothing was reported.{see}")
        return rc
    if unusable:
        why = "the reviewer's findings can't be used (see above)"
    else:
        why = trouble or "the reviewer produced no findings"
    if reason:
        why += f"; claude stopped early: {reason}"
    print(f"ERROR: {why}; nothing was reported.")
    return 1


def coverage_problems(findings: Path) -> list[str]:
    """Lines to print if the finished findings still fail the validator."""
    r = subprocess.run([sys.executable, "-X", "utf8", VALIDATOR, _rel(findings)],
                       cwd=REPO_ROOT, capture_output=True, encoding="utf-8",
                       errors="replace")
    if r.returncode == 0:
        return []
    errors = [ln.strip()[2:] for ln in r.stdout.splitlines() if ln.startswith("  X ")]
    if not errors:
        return [f"      WARNING: {VALIDATOR} could not check the findings: "
                + (r.stderr.strip().splitlines() or ["no output"])[-1]]
    return ([f"      WARNING: the reviewer left {len(errors)} problem(s) that "
             f"{VALIDATOR} rejects; treat these findings with care:"]
            + [f"        - {e}" for e in errors])


def main(argv: list[str] | None = None, runner=subprocess.run) -> int:
    p = argparse.ArgumentParser(description="ThomsonLint non-interactive review pipeline.",
                                formatter_class=_HelpFormatter)
    p.add_argument("project", nargs="?", default=None,
                   help="design name (default: the design open in Fusion; with "
                        "--no-capture, the one design under exports/)")
    p.add_argument("--scope", choices=["full", "sch", "brd"], default="full",
                   metavar="<full|sch|brd>",
                   help="sch:  schematic findings only, no board capture\n"
                        "brd:  layout findings only\n"
                        "full: everything (default)")
    p.add_argument("--kicad", default=os.environ.get("THOMSONLINT_KICAD_PROJECT") or None,
                   metavar="<project.kicad_pro>",
                   help="capture this KiCad project (or the folder holding it) with\n"
                        "kicad-cli instead of Fusion (also THOMSONLINT_KICAD_PROJECT)")
    p.add_argument("--no-capture", action="store_true",
                   help="don't capture from Fusion; review the existing exports "
                        "(also THOMSONLINT_NO_CAPTURE=1)")
    args = p.parse_args(argv)
    no_capture = args.no_capture or os.environ.get(
        "THOMSONLINT_NO_CAPTURE", "").strip().lower() in ("1", "true", "yes")
    # Claude's summary may hold characters the Windows console/pipe code page
    # cannot encode; degrade them instead of crashing after a paid run.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")

    note = partial_review_note(args.scope)
    if note:
        print(note, flush=True)

    os.chdir(REPO_ROOT)
    exports = REPO_ROOT / "exports"
    model = os.environ.get("THOMSONLINT_MODEL") or DEFAULT_MODEL
    budget = os.environ.get("THOMSONLINT_BUDGET") or DEFAULT_BUDGET

    try:
        # Checked first: a capture is pointless if the review can't run.
        claude = find_claude()
        problem = preflight()
        if problem:
            raise PipelineError(f"{problem}\nNothing was captured or reviewed.")

        # -- 1. Capture from Fusion, or find existing exports -------------
        if no_capture:
            project, sch, brd = detect_project(exports, args.project)
            print(f"[1/6] Using existing exports in {_rel(sch.parent)}/ (no capture)",
                  flush=True)
            if args.kicad:
                print(f"note: {args.kicad} is not captured: no capture was asked for "
                      "(--no-capture / THOMSONLINT_NO_CAPTURE)", file=sys.stderr)
        elif args.kicad:
            print(f"[1/6] Capturing the KiCad project {args.kicad}...", flush=True)
            project, sch, brd = capture_from_kicad(args.kicad, args.project, args.scope)
        else:
            print("[1/6] Capturing the design open in Fusion...", flush=True)
            project, sch, brd = capture_from_fusion(args.project, args.scope)
        folder = sch.parent
        if brd is None and args.scope == "brd":
            raise PipelineError(
                f"--scope brd, but there is no board export in {_rel(folder)}/ "
                "(does the design have a board?); nothing was reviewed.")
        if brd is None and args.scope != "sch":
            print(f"      No board export in {_rel(folder)}/: schematic-only review")

        # -- 2. Regenerate review instructions ----------------------------
        print("[2/6] Regenerating review_instructions.txt...", flush=True)
        gen_context.write_bundle(REPO_ROOT / "review_instructions.txt", REPO_ROOT)

        review_date = datetime.date.today().isoformat()
        findings = folder / f"{project}-findings.json"
        print(f"[3/6] Project : {project}")
        print(f"      Scope   : {SCOPES[args.scope]}")
        print(f"      Date    : {review_date}")
        resolved = resolve_model(claude, model)
        alias = f" (alias to {resolved})" if resolved and resolved != model else ""
        print(f"      Model   : {model}{alias}")
        print(f"      Budget  : ${budget}")

        # -- 3. Run AI review ----------------------------------------------
        print("[4/6] Running AI review (this may take a few minutes)...", flush=True)
        schema_text = (REPO_ROOT / "tests" / "findings_schema.json").read_text(encoding="utf-8")
        cmd = build_claude_cmd(claude, build_prompt(project, review_date,
                                                    _rel(sch),
                                                    _rel(brd) if brd else None,
                                                    captured=(None if no_capture else
                                                              "KiCad" if args.kicad else "Fusion"),
                                                    scope=args.scope),
                               model, budget, schema_text)
        envelope_path = folder / ".claude.output"
        # ``python`` in the reviewer's validator calls must be this
        # interpreter (a venv has jsonschema; the system python may not).
        env = dict(os.environ)
        env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent),
                                       env.get("PATH", "")])
        start(findings)
        try:
            with open(envelope_path, "wb") as out:
                rc = runner(cmd, cwd=REPO_ROOT, stdout=out, env=env).returncode
            # -- 4. Validate this design's findings (not every design's, #33)
            print("[5/6] Validate findings report...", flush=True)
            failed = settle(findings, envelope_path, rc, budget,
                            list_models=resolved is None)
        except BaseException:       # also Ctrl-C
            abandon(findings)
            raise
        if failed:
            return failed
    except PipelineError as exc:
        print(f"ERROR: {exc}")
        return 1

    # The reviewer runs the coverage gate itself, but may stop (or hit its
    # budget) with problems left. Say so; don't discard a paid-for review.
    for line in coverage_problems(findings):
        print(line)

    # -- 5. Generate HTML report -------------------------------------------
    print("[6/6] Generating HTML report...", flush=True)
    _run_step([sys.executable, "tools/gen_report.py", _rel(findings),
               "--output", _rel(folder) + "/",
               "--run-output", _rel(envelope_path), "--run-exit", str(rc)])

    # gen_report names the file after the findings' project_name, made safe.
    import gen_report
    name = json.loads(findings.read_text(encoding="utf-8"))["project_name"]
    report = folder / f"{gen_report.safe_project_name(name)}-review.html"
    print("")
    print(f"Done — open '{_rel(report)}' in a browser to triage findings.")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
