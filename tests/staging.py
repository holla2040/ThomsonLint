"""Helpers for tests that run the real review pipeline in a temporary project."""
import json
import shutil
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]

# Everything a review run executes or reads (the capture modules are left out:
# run_review imports them only to capture, and these tests replace the capture). A module missing here makes the
# pipeline skip that step with a warning, so tests must also assert that no
# "could not check" warning was printed.
PIPELINE_FILES = (
    "validate_json.py", "ontology/ontology.json", "examples/examples.json",
    "tests/ontology_schema.json", "tests/examples_schema.json",
    "tests/findings_schema.json", "tests/sample_findings.json",
    "tools/gen_report.py", "tools/run_history.py", "tools/gen_context.py",
    "tools/run_review.py", "tools/validate_findings.py", "tools/shared_files.py",
    "tools/review_proof.py",
    "gen_context.sh",
    "docs/REVIEWER_INSTRUCTIONS.md", "docs/AI_Hardware_Design_Review_KnowledgeBase.md",
)


def stage_repo(dst: Path) -> None:
    for rel in PIPELINE_FILES:
        (dst / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(REPO / rel, dst / rel)
    (dst / "exports").mkdir()


def stage_design(dst: Path, project: str = "demo") -> None:
    """The flat exports of one design."""
    for kind in ("sch", "brd"):
        (dst / "exports" / f"{project}-thomson-export-{kind}.json").write_text(
            "{}", encoding="utf-8")


def sample_findings(project: str = "demo", summary: str | None = None) -> dict:
    """The worked sample, citing ``project``'s own exports: a review of
    ``stage_design`` that every validator accepts."""
    text = (REPO / "tests" / "sample_findings.json").read_text(encoding="utf-8")
    text = text.replace("sample_sch-", f"{project}-").replace("sample_brd-", f"{project}-")
    doc = json.loads(text)
    doc["project_name"] = project
    if summary:
        doc["issues"][0]["summary"] = summary
    return doc


# Ways a review can fail: what claude does, the exit code, what is
# said, and which files end up set aside. No report is made, and findings that
# were there before are put back byte for byte.
_NOT_OURS = {k: v for k, v in sample_findings().items() if k != "project_name"}
_HALF = '{"half": '
_ODD = {"project_name": "demo", "issues": [{"domain": "x", "summary": "y", "evidence": 5}]}
_DEEP = "[" * 100000 + "]" * 100000
_UNUSABLE = "the reviewer's findings can't be used"
FAILURES = {
    "stopped with nothing": (dict(rc=3), 3, "gave no reason in its output", []),
    "stopped halfway": (dict(rc=3, writes=_HALF), 3, "left no usable findings", [_HALF]),
    "stopped, not the schema's": (dict(rc=3, writes=_NOT_OURS), 3, "left no usable findings", [_NOT_OURS]),
    "envelope is not JSON": (dict(envelope="{bad"), 1, "not valid JSON", []),
    "envelope is empty": (dict(envelope=""), 1, "not valid JSON", []),
    "envelope is not UTF-8": (dict(envelope=b"\xff{}"), 1, "can't be read", []),
    "envelope is a list": (dict(envelope=[1]), 1, "produced no findings", []),
    "nothing written": (dict(), 1, "produced no findings", []),
    "structured output is a list": (dict(envelope={"structured_output": [1]}), 1, "produced no findings", []),
    "structured output is null": (dict(envelope={"structured_output": None}), 1, "produced no findings", []),
    "empty file": (dict(writes=""), 1, _UNUSABLE, []),
    "half a file": (dict(writes=_HALF), 1, _UNUSABLE, [_HALF]),
    "file is null": (dict(writes="null"), 1, _UNUSABLE, ["null"]),
    "file is not the schema's": (dict(writes=_NOT_OURS), 1, _UNUSABLE, [_NOT_OURS]),
    "structured output is not the schema's": (
        dict(envelope={"structured_output": _NOT_OURS}), 1, _UNUSABLE, [_NOT_OURS]),
    "issues is a number": (dict(writes={"project_name": "demo", "issues": 5}), 1, _UNUSABLE,
                           [{"project_name": "demo", "issues": 5}]),
    "evidence is a number": (dict(writes=_ODD), 1, _UNUSABLE, [_ODD]),
    "nested too deeply": (dict(writes=_DEEP), 1, _UNUSABLE, [_DEEP]),
    "neither is usable": (
        dict(writes=_HALF, envelope={"structured_output": _NOT_OURS}), 1, _UNUSABLE, [_HALF, _NOT_OURS]),
}
EARLIER = json.dumps(sample_findings(summary="Last valid review"), indent=3).encode()


def as_bytes(value) -> bytes:
    if isinstance(value, bytes):
        return value
    return (value if isinstance(value, str) else json.dumps(value)).encode("utf-8")


def check_failure(exports: Path, had_earlier: bool, rejected: list, project: str = "demo") -> None:
    """What every failure in FAILURES must leave behind."""
    findings = exports / f"{project}-findings.json"
    assert not list(exports.glob("*-review.html"))
    if had_earlier:
        assert findings.read_bytes() == EARLIER
    else:
        assert not findings.exists()
    left = sorted(p.name for p in exports.iterdir() if p.name.startswith(findings.name + "."))
    names = [findings.name + ".rejected" + (f"-{i}" if i else "") for i in (None, 2, 3)]
    assert left == names[:len(rejected)]
    for name, value in zip(names, rejected):
        kept = (exports / name).read_bytes()
        assert kept == as_bytes(value) or json.loads(kept) == value
