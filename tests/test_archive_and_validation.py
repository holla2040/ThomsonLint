import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import fusion_export as fx
import run_history as history


@pytest.mark.parametrize("operation", ["snapshot", "cleanup"])
@pytest.mark.xfail(strict=True, raises=AssertionError, reason="Prefix matching includes other designs after - or _")
def test_flat_folder_with_related_designs(tmp_path, operation):
    for key in ("temp", "temp_sensor", "temp-v2"):
        for side in ("sch", "brd"):
            (tmp_path / f"{key}_{side}-thomson-export-{side}.json").write_bytes(b"{}")
    names = {f"temp_{side}-thomson-export-{side}.json" for side in ("sch", "brd")}
    if operation == "snapshot":
        dest = history.snapshot_run(tmp_path, "temp")
        assert {p.name for p in dest.iterdir()} == names
    else:
        before = set(tmp_path.iterdir())
        history.clear_generated(tmp_path, "temp", ("sch", "brd"))
        assert {p.name for p in before - set(tmp_path.iterdir())} == names


def test_legacy_and_malformed_dates(tmp_path):
    sch = tmp_path / "d-thomson-export-sch.json"
    sch.write_bytes('{"export_date":"2/3/2026 4:05 PM","name":"µ"}'.encode("latin-1"))
    bad = tmp_path / "d-thomson-export-brd.json"
    bad.write_bytes(b'{"export_date":"broken"}')
    assert history.run_stamp([bad, sch]) == "20260203-160500"
    os.utime(bad, (1000000000, 1000000000))
    first = history.run_stamp([bad])
    os.utime(bad, (1000000060, 1000000060))
    assert history.run_stamp([bad]) != first


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="Equal file size and integer mtime mask changed export bytes")
def test_archive_refresh_uses_current_content(tmp_path):
    path = tmp_path / "d-thomson-export-sch.json"
    for n in [1, 2]:
        path.write_text(json.dumps({"export_date": "1/1/2026 1:00 AM", "sheets": n}))
        os.utime(path, (1000000000, 1000000000))
        dest = history.snapshot_run(tmp_path, "d")
    assert (dest / path.name).read_bytes() == path.read_bytes()


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="Different captures in the same minute overwrite history")
def test_distinct_same_minute_captures_remain_recoverable(tmp_path):
    path = tmp_path / "d-thomson-export-sch.json"
    for sheets in (1, 12):
        path.write_text(json.dumps({"export_date": "1/1/2026 1:00 AM", "sheets": sheets}))
        history.snapshot_run(tmp_path, "d")
    copies = (tmp_path / "history").rglob(path.name)
    assert {json.loads(p.read_bytes())["sheets"] for p in copies} == {1, 12}


def test_archive_io_failure_preserves_previous_run(tmp_path, monkeypatch):
    path = tmp_path / "d-thomson-export-sch.json"
    path.write_bytes(b"previous")

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(history.shutil, "copy2", fail)
    args = SimpleNamespace(design="d", out=str(tmp_path), archive_kinds=("sch",))
    with pytest.raises(OSError, match="disk full"):
        fx._out_dir(None, args, False)
    assert path.read_bytes() == b"previous"


def validate(tmp_path, doc):
    path = tmp_path / "sample-findings.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    return subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "tools/validate_findings.py"),
                           str(path), "--show-uncited-rules"], capture_output=True, encoding="utf-8")


def test_validator_cli_input_rules_and_warnings(tmp_path):
    doc = json.loads((ROOT / "tests/sample_findings.json").read_bytes())
    doc["source_documents"].append({"path": "unused.pdf", "kind": "datasheet"})
    issue = doc["issues"][0]
    issue["rule_id"] = "UNKNOWN_RULE_999"
    doc["verified_checks"][0]["evidence"] = []
    (tmp_path / "sample_sch-thomson-export-sch.json").write_bytes(b"{}")
    result = validate(tmp_path, doc)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "unused.pdf" in result.stdout and "no evidence" in result.stdout
    rules = {r["id"] for r in json.loads((ROOT / "ontology/ontology.json").read_bytes())["rules"]}
    used = set()
    for row in doc["issues"] + doc["verified_checks"] + doc["cross_checks"]:
        ids = row.get("rule_id", [])
        used.update([ids] if isinstance(ids, str) else ids)
    assert f"{len(used & rules)}/{len(rules)} rules cited" in result.stdout
    (tmp_path / "missing.pdf").touch()
    issue["evidence"][0]["source"] = " "
    result = validate(tmp_path, doc)
    assert result.returncode == 1
    assert "missing.pdf" in result.stdout and "missing source" in result.stdout


@pytest.mark.xfail(strict=True, raises=AssertionError, reason="Substring of another filename counts as a citation")
def test_citing_other_filename_does_not_cover_input(tmp_path):
    doc = json.loads((ROOT / "tests/sample_findings.json").read_bytes())
    (tmp_path / "part.pdf").touch()
    doc["issues"][0]["evidence"][0]["source"] = "different-part.pdf"
    result = validate(tmp_path, doc)
    assert result.returncode == 1 and "part.pdf" in result.stdout
