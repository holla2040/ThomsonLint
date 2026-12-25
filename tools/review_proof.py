#!/usr/bin/env python3
"""The review proof: a small file that says a ThomsonLint review was run, and
holds nothing from the design, so it can be attached to a public pull request.

``gen_report.py``, the step every review ends with, writes it to the export
folder as ``thomsonlint-proof.json``. Every value is a date, a yes/no, a word
from a fixed list, or text that must match a pattern below; nothing is copied
from the findings or the exports as it stands. ``tests/review_proof_schema.json``
lists every field.

It is self-reported: anyone can write such a file by hand.

The design hash is SHA-256 over the design's ``*-thomson-export-*.json`` files
in order of file name; for each, the name (UTF-8), a zero byte, the contents.
To compute it again from an export folder (or a run's history/ folder):

    python tools/review_proof.py exports/<design>
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import gen_report  # noqa: E402
import run_history  # noqa: E402
import run_review  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
RELEASE = re.compile(r"v?[0-9]{1,4}(\.[0-9]{1,4}){1,3}")
BUILD = re.compile(r"[0-9]{1,5}(\.[0-9]{1,5}){1,3}")
# The shape of Anthropic's model IDs, not a list of models. Anything else (a
# gateway's or a company's own name for one) is recorded as "other".
MODEL = re.compile(r"claude-([a-z]{1,10}-[0-9]{1,2}(-[0-9]{1,2})?|[0-9](-[0-9])?-[a-z]{1,10})"
                   r"([-@][0-9]{8})?(\[1m\])?")
SCOPES = ("full", "schematic", "board")


def _matching(pattern: re.Pattern, value) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def checkout() -> dict:
    """Release, commit and state of the ThomsonLint checkout. No branch or
    other tag name: those are free text and may name a design."""
    # Inside a git hook these point at the repository being committed to.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}

    def git(*args):
        try:
            r = subprocess.run(["git", "-C", str(REPO_ROOT), *args], capture_output=True,
                               encoding="utf-8", errors="replace", timeout=10, env=env)
        except (OSError, subprocess.SubprocessError):
            return None
        return r.stdout.strip() if r.returncode == 0 else None

    # A prefix means ThomsonLint is an unpacked copy inside another repository.
    commit = _matching(COMMIT, git("rev-parse", "HEAD")) if git(
        "rev-parse", "--show-prefix") == "" else None
    if commit is None:
        return {"release": None, "commit": None, "uncommitted_changes": None}
    tags = [t for t in (git("tag", "--points-at", "HEAD") or "").split() if _matching(RELEASE, t)]
    changed = git("status", "--porcelain", "--untracked-files=no")
    return {"release": tags[0] if tags else None, "commit": commit,
            "uncommitted_changes": None if changed is None else bool(changed)}


def reviewer_run(envelope: Path | None, exit_code: int | None) -> dict:
    """What run_review.py's call of Claude says about itself. Without one (a
    review inside Claude Code) nothing here can be known."""
    run = {"run_by": "unknown", "completed": None, "models": None}
    if envelope is None:
        return run
    run["run_by"] = "run_review"
    if exit_code != 0:
        run["completed"] = False
    try:
        doc = json.loads(Path(envelope).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return run
    if not isinstance(doc, dict):
        return run
    if exit_code == 0:
        if run_review._stop_code(doc):
            run["completed"] = False
        elif doc.get("subtype") == "success":
            run["completed"] = True
    usage = doc.get("modelUsage")
    if isinstance(usage, dict) and usage:
        run["models"] = sorted({_matching(MODEL, name) or "other" for name in usage})
    return run


def check_results(findings_path: Path, findings: dict) -> dict:
    """Run both checks on the findings now; nobody's word is taken for them."""
    try:
        import jsonschema  # noqa: F401
        import validate_findings
        errors: list[str] = []
        validate_findings.schema_validate(findings, errors)
        schema = "failed" if errors else "passed"
    except Exception:
        return {"findings_schema": "not_run", "validate_findings": "not_run"}
    try:
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = validate_findings.main([str(findings_path)])
    except Exception:
        code = None
    return {"findings_schema": schema,
            "validate_findings": {0: "passed", 1: "failed"}.get(code, "not_run")}


def design_export(exports: list[Path]) -> tuple[dict, dict]:
    """(the hash and where the exports came from, whether ERC and DRC ran)."""
    captured, builds, ran = [], set(), {"erc": None, "drc": None}
    tools = set()
    for path in exports:
        doc = gen_report._load_export(path)[0]
        doc = doc if isinstance(doc, dict) else {}
        kind = path.name.rsplit("-thomson-export-", 1)[1].removesuffix(".json")
        if kind in ran:
            value = doc.get("ran_at_capture")
            ran[kind] = value if isinstance(value, bool) else None
        elif kind in ("sch", "brd"):
            holder = doc.get("project") if kind == "sch" else doc
            info = holder.get("document") if isinstance(holder, dict) else None
            info = info if isinstance(info, dict) else {}
            extra = doc.get("supplement")
            extra = extra if isinstance(extra, dict) else {}
            # Only fusion_export.py, reading a running Fusion, and
            # kicad_capture.py (which marks its block "tool": "kicad") write these.
            captured.append(info.get("available") is True or extra.get("available") is True)
            tools.add("kicad" if info.get("tool") == "kicad" else "fusion")
            builds.add(_matching(BUILD, info.get("fusion_build")))
    live = bool(captured) and all(captured) and len(tools) == 1
    source = f"{tools.pop()}_capture" if live else "unknown"
    return ({"sha256": gen_report.export_digest(exports),
             "source": source,
             "fusion_build": (builds.pop() if source == "fusion_capture" and len(builds) == 1
                              else None)},
            {"erc_run_by_capture": ran["erc"], "drc_run_by_capture": ran["drc"]})


def _date(value) -> str | None:
    try:
        return datetime.date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        return None


def build(findings_path: Path, findings: dict, exports: list[Path], source: dict,
          envelope: Path | None = None, exit_code: int | None = None) -> dict:
    export, ran = design_export(exports)
    scope = findings.get("review_scope", "full")
    return {
        "proof_format": 1,
        "date": datetime.date.today().isoformat(),
        "thomsonlint": source,
        "review": {"date": _date(findings.get("review_date")),
                   **reviewer_run(envelope, exit_code),
                   "scope": scope if scope in SCOPES else None},
        "checks": {**check_results(findings_path, findings), **ran},
        "design_export": export,
    }


def write(findings_path: Path, reviewed_at: str | None, envelope: Path | None = None,
          exit_code: int | None = None) -> Path | None:
    """Write the proof beside the findings; say why if there is none.

    ``reviewed_at`` is the ThomsonLint commit the findings were already stamped
    with before this report. If it is another one, this is an old review's
    report made again: the proof must not credit it to this checkout.
    """
    folder = findings_path.parent
    source = checkout()
    if envelope is None and reviewed_at and source["commit"] and not (
            source["commit"].startswith(reviewed_at)):
        print("No new review proof: these findings were made with another ThomsonLint commit.")
        return None
    path = folder / run_history.PROOF_NAME
    path.unlink(missing_ok=True)    # whatever happens next, an old one can't pass for this run's
    findings = json.loads(findings_path.read_text(encoding="utf-8"))
    exports = gen_report.own_exports(findings_path, findings["project_name"])
    if not exports:
        print("No review proof: there are no design exports beside the findings.")
        return None
    proof = build(findings_path, findings, exports, source, envelope, exit_code)
    run_history.write_json(path, proof)
    return path


def main() -> int:
    p = argparse.ArgumentParser(description="Print the design hash of an export folder, "
                                            "as the review proof gives it.")
    p.add_argument("folder", type=Path, help="exports/<design> or one of its history/ folders")
    exports = gen_report.export_files(p.parse_args().folder)
    if not exports:
        print("No *-thomson-export-*.json there.", file=sys.stderr)
        return 1
    print(gen_report.export_digest(exports))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
