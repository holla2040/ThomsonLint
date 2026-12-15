import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import fusion_export as fx
import run_history as history


FAMILY = ("temp", "temperature", "temp_sensor", "temp-v2", "comet")


@pytest.mark.parametrize("key", FAMILY)
@pytest.mark.parametrize("operation", ["snapshot", "cleanup"])
def test_flat_folder_never_touches_related_designs(tmp_path, operation, key):
    files = {}
    for name in FAMILY:
        for side in ("sch", "brd"):
            path = tmp_path / f"{name}_{side}-thomson-export-{side}.json"
            path.write_bytes(json.dumps({"design": name}).encode())
            files[path] = path.read_bytes()
    mine = {f"{key}_{side}-thomson-export-{side}.json" for side in ("sch", "brd")}
    if operation == "snapshot":
        dest = history.snapshot_run(tmp_path, key)
        assert {p.name: p.read_bytes() for p in dest.iterdir()} == {
            p.name: data for p, data in files.items() if p.name in mine}
    else:
        assert {p.name for p in history.clear_generated(tmp_path, key, ("sch", "brd"))} == mine
        files = {p: data for p, data in files.items() if p.name not in mine}
    assert {p: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()} == files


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


def test_both_versions_survive_with_the_same_size_and_time(tmp_path):
    """Neither the size nor the time tells them apart, only the bytes."""
    path = tmp_path / "d-thomson-export-sch.json"
    versions = [json.dumps({"export_date": "1/1/2026 1:00 AM", "sheets": n}).encode() for n in (1, 2)]
    folders = []
    for data in versions:
        path.write_bytes(data)
        os.utime(path, (1000000000, 1000000000))
        folders.append(history.snapshot_run(tmp_path, "d"))
    assert [f.relative_to(tmp_path / "history").as_posix() for f in folders] == [
        "20260101-010000", "20260101-010000-2"]
    assert [(f / path.name).read_bytes() for f in folders] == versions
    # Copied again, the same run goes to its own folder.
    assert history.snapshot_run(tmp_path, "d") == folders[1]


def test_archive_io_failure_preserves_previous_run(tmp_path, monkeypatch):
    path = tmp_path / "d-thomson-export-sch.json"
    path.write_bytes(b"previous")

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(history.shutil, "copy2", fail)
    monkeypatch.setattr(fx, "_design_name", lambda exp, board_side: "d")
    args = SimpleNamespace(design="d", out=str(tmp_path), archive_kinds=("sch",))
    with pytest.raises(OSError, match="disk full"):
        fx._out_dir(None, args, False)
    assert path.read_bytes() == b"previous"


def test_many_schema_problems_are_counted_not_all_printed(tmp_path):
    doc = sample()
    doc["issues"] = [{} for _ in range(30)]
    shown = [r for r in rejections(validate(tmp_path, doc)) if r.startswith("Schema")]
    assert len(shown) == 21 and "40 more problem(s)" in shown[-1]


def validate(tmp_path, doc, name="sample", *flags):
    """The validator as a reviewer runs it. ``doc`` may be raw bytes."""
    path = tmp_path / f"{name}-findings.json"
    path.write_bytes(doc if isinstance(doc, bytes) else json.dumps(doc).encode("utf-8"))
    return subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "tools/validate_findings.py"),
                           str(path), *flags], capture_output=True, encoding="utf-8")


def rejections(result):
    return [line[4:] for line in result.stdout.splitlines() if line.startswith("  X ")]


def warned(result):
    return [line[4:] for line in result.stdout.splitlines() if line.startswith("  ! ")]


def put_issue(doc, **fields):
    doc["issues"][0].update(fields)


def put_evidence(doc, **fields):
    doc["issues"][0]["evidence"][0].update(fields)


DENIED = b"<html><title>Access Denied</title></html>"
FUSE = {"components": [{"ref": "F1", "value": "holder", "attributes": {"FUSE_RATING": "15A/32V"}}]}

# One violation each, through the executable: (change, files beside the
# findings, what it must say). The unchanged sample with the same files, minus
# the violation, must pass.
VIOLATIONS = {
    "blank description": (lambda d: put_issue(d, description=" \n\t"), {}, "missing description"),
    "no severity": (lambda d: d["issues"][0].pop("severity"), {}, "missing severity"),
    "no scope": (lambda d: d["issues"][0].pop("scope"), {}, "missing scope"),
    "no actions": (lambda d: put_issue(d, recommended_actions=[]), {}, "missing recommended_actions"),
    "blank source": (lambda d: put_evidence(d, source=" "), {}, "issues[0] (DFM_LIB_002).evidence[0]: missing source"),
    "blank source in a check": (lambda d: d["verified_checks"][0]["evidence"][0].update(source=" "),
                                {}, "verified_checks[0]"),
    "uncited input": (lambda d: None, {"part.pdf": b"%PDF"}, "not cited in any evidence.source: part.pdf."),
    "web page as evidence": (lambda d: put_evidence(d, source="bad.pdf p.2", verdict="ok"),
                             {"bad.pdf": DENIED}, "bad.pdf is a web page saved by a failed download"),
    "issue about a datasheet": (lambda d: put_issue(d, summary="No AON7544 datasheet is present"),
                                {}, "is about a datasheet file"),
    "designer sent for a datasheet": (
        lambda d: put_issue(d, recommended_actions=["Download the AON7544 datasheet"]),
        {}, "asks the designer to handle a datasheet file"),
    "rating is in the attributes": (
        lambda d: (put_issue(d, summary="F1 fuse rating is not specified", component_id=["F1"]),
                   put_evidence(d, source="sample-thomson-export-sch.json")),
        {"sample-thomson-export-sch.json": json.dumps(FUSE).encode()}, "F1 FUSE_RATING=15A/32V"),
    "not the schema's": (lambda d: put_evidence(d, verdict="fine"), {},
                         "$.issues[0].evidence[0].verdict: 'fine' is not one of"),
}


def sample():
    return json.loads((ROOT / "tests/sample_findings.json").read_bytes())


@pytest.mark.parametrize("name", VIOLATIONS)
def test_each_violation_alone_is_rejected(tmp_path, name):
    change, files, says = VIOLATIONS[name]
    doc = sample()
    change(doc)
    for file, data in files.items():
        (tmp_path / file).write_bytes(data)
    result = validate(tmp_path, doc)
    assert result.returncode == 1 and "Result: FAIL" in result.stdout, result.stdout
    assert len(rejections(result)) == 1 and says in rejections(result)[0]
    assert result.stderr == ""


@pytest.mark.parametrize("change, files", [
    (lambda d: None, {}),
    (lambda d: put_evidence(d, source="part.pdf p.1"), {"part.pdf": b"%PDF"}),
    (lambda d: put_evidence(d, source="bad.pdf", verdict="unverified"), {"bad.pdf": DENIED}),
    (lambda d: put_evidence(d, source="bad.pdf", verdict="ok"), {"bad.pdf": b"%PDF-1.4 <html>"}),
    (lambda d: (put_issue(d, summary="F1 has no spare", component_id=["F1"]),
                put_evidence(d, source="sample-thomson-export-sch.json")),
     {"sample-thomson-export-sch.json": json.dumps(FUSE).encode()}),
])
def test_the_valid_counterparts_pass(tmp_path, change, files):
    doc = sample()
    change(doc)
    for file, data in files.items():
        (tmp_path / file).write_bytes(data)
    result = validate(tmp_path, doc)
    assert result.returncode == 0 and "Result: PASS" in result.stdout, result.stdout


@pytest.mark.parametrize("data", [b"{", b"", b'{"project_name": "\xff"}', b"\xff\xfe{\x00}\x00"])
def test_a_file_that_is_not_json_is_said(tmp_path, data):
    result = validate(tmp_path, data)
    # Not the exit code of a rejected review.
    assert result.returncode == 2 and "is not valid JSON" in result.stderr
    assert "Traceback" not in result.stderr and "PASS" not in result.stdout


def _set(doc, *path, value):
    for key in path[:-1]:
        doc = doc[key]
    doc[path[-1]] = value


@pytest.mark.parametrize("shape, where", [
    (lambda d: _set(d, "issues", 0, value=None), "$.issues[0]"),
    (lambda d: _set(d, "issues", 0, value="text"), "$.issues[0]"),
    (lambda d: _set(d, "issues", value={"a": 1}), "$.issues"),
    (lambda d: _set(d, "verified_checks", value=None), "$.verified_checks"),
    (lambda d: _set(d, "issues", 0, "evidence", 0, value=None), "$.issues[0].evidence[0]"),
    (lambda d: _set(d, "issues", 0, "evidence", value="x"), "$.issues[0].evidence"),
    (lambda d: _set(d, "issues", 0, "evidence", 0, "source", value=5), "$.issues[0].evidence[0].source"),
    (lambda d: _set(d, "issues", 0, "summary", value=["a"]), "$.issues[0].summary"),
    (lambda d: _set(d, "issues", 0, "description", value=7), "$.issues[0].description"),
    (lambda d: _set(d, "issues", 0, "component_id", value=[None, ["F1"]]), "$.issues[0].component_id[0]"),
    (lambda d: _set(d, "issues", 0, "recommended_actions", value=[{"do": 1}]),
     "$.issues[0].recommended_actions[0]"),
    (lambda d: _set(d, "issues", 0, "rule_id", value=[1]), "$.issues[0].rule_id"),
    (lambda d: _set(d, "source_documents", value=[None, {"path": 3}]), "$.source_documents[0]"),
    (lambda d: _set(d, "project_name", value=None), "$.project_name"),
])
def test_malformed_findings_get_a_diagnostic(tmp_path, shape, where):
    doc = sample()
    shape(doc)
    # A real fault elsewhere is still found in the same run.
    doc["cross_checks"][0]["evidence"][0]["source"] = " "
    result = validate(tmp_path, doc)
    assert result.returncode == 1 and "Result: FAIL" in result.stdout
    assert result.stderr == ""
    found = rejections(result)
    assert any(line.startswith(f"Schema validation failed: {where}") for line in found), found
    assert any("cross_checks[0]" in line and "missing source" in line for line in found)


@pytest.mark.parametrize("data", [b"null", b"[]", b'"text"', b"{}"])
def test_findings_that_are_not_findings(tmp_path, data):
    result = validate(tmp_path, data)
    assert result.returncode == 1 and result.stderr == ""
    assert rejections(result)[0].startswith("Schema validation failed: $")


def flat_folder(tmp_path):
    """Two designs in one folder, both with an R1 and an F1."""
    for name, rating, part in (("Alpha", "15A/32V", "MT3608"), ("Zulu", "", "AON7544")):
        (tmp_path / f"{name}_sch-thomson-export-sch.json").write_text(json.dumps({"components": [
            {"ref": "F1", "value": "holder", "attributes": {"FUSE_RATING": rating}},
            {"ref": "U1", "value": part}]}), encoding="utf-8")
        (tmp_path / f"{name}_brd-thomson-export-brd.json").write_text("{}", encoding="utf-8")
        (tmp_path / f"{name}_sch-img-sch-p1.png").write_bytes(b"png")
    (tmp_path / "Boost - MT3608 - SOT23-6 - C84817.pdf").write_bytes(b"%PDF")
    (tmp_path / "FET-N - AON7544 - DFN3x3 - C315567.pdf").write_bytes(b"%PDF")


def flat_findings(name, *, project=None, claim="F1 has no spare", cite=()):
    doc = sample()
    doc["project_name"] = project or name
    put_issue(doc, summary=claim, component_id=["F1"])
    doc["issues"][0]["evidence"] = [{"note": "n", "source": s} for s in (
        f"{name}_sch-thomson-export-sch.json", f"{name}_brd-thomson-export-brd.json",
        f"{name}_sch-img-sch-p1.png", *cite)]
    for section in ("verified_checks", "cross_checks"):
        doc[section] = []
    doc["issues"] = doc["issues"][:1]
    return doc


BOOST, FET = "Boost - MT3608 - SOT23-6 - C84817.pdf", "FET-N - AON7544 - DFN3x3 - C315567.pdf"


def test_a_flat_folder_charges_each_design_with_its_own_files(tmp_path):
    flat_folder(tmp_path)
    alpha = validate(tmp_path, flat_findings("Alpha", cite=[BOOST]), "Alpha")
    assert alpha.returncode == 0, alpha.stdout
    said, = [w for w in warned(alpha) if "not known to be this design's" in w]     # not charged
    assert FET in said and BOOST not in said
    zulu = validate(tmp_path, flat_findings("Zulu"), "Zulu")
    assert zulu.returncode == 1
    assert len(rejections(zulu)) == 1 and FET in rejections(zulu)[0]
    assert BOOST not in rejections(zulu)[0] and "Alpha" not in rejections(zulu)[0]


def test_a_part_left_out_does_not_claim_a_datasheet(tmp_path):
    flat_folder(tmp_path)
    path = tmp_path / "Zulu_sch-thomson-export-sch.json"
    doc = json.loads(path.read_text(encoding="utf-8"))
    doc["components"][1]["populate"] = False
    path.write_text(json.dumps(doc), encoding="utf-8")
    assert validate(tmp_path, flat_findings("Zulu"), "Zulu").returncode == 0


def test_a_file_that_is_nobodys_datasheet_is_only_mentioned(tmp_path):
    flat_folder(tmp_path)
    (tmp_path / "stackup.pdf").write_bytes(b"%PDF")
    alpha = validate(tmp_path, flat_findings("Alpha", cite=[BOOST, "stackup.pdf"]), "Alpha")
    assert alpha.returncode == 0 and not any("stackup.pdf" in w for w in warned(alpha))


# Project names that end like an editor suffix, both files under one name
# (KiCad, the ULPs), beside names of separate documents (Fusion).
ODD_NAMES = {
    "power-board": ("power-board", "power-board"), "main_pcb": ("main_pcb", "main_pcb"),
    "power": ("power_sch", "power_brd"), "Deck": ("Deck_Schematic", "Deck_Board")}


def odd_folder(tmp_path):
    for sch, brd in ODD_NAMES.values():
        (tmp_path / f"{sch}-thomson-export-sch.json").write_text("{}", encoding="utf-8")
        (tmp_path / f"{brd}-thomson-export-brd.json").write_text("{}", encoding="utf-8")
        (tmp_path / f"{brd}-img-silk-top.png").write_bytes(b"png")


@pytest.mark.parametrize("name", ODD_NAMES)
def test_suffixes_in_project_names(tmp_path, name):
    odd_folder(tmp_path)
    sch, brd = ODD_NAMES[name]
    own = {f"{sch}-thomson-export-sch.json", f"{brd}-thomson-export-brd.json", f"{brd}-img-silk-top.png"}
    doc = flat_findings("x")
    doc["project_name"] = name
    doc["issues"][0]["evidence"] = []
    missing = rejections(validate(tmp_path, doc, name))
    assert len(missing) == 1 and all(f in missing[0] for f in own)
    assert "3 design input(s)" in missing[0]
    # The archive and the report's header follow the same rule.
    assert {p.name for p in history.generated_files(tmp_path, name, ("sch", "brd", "images"))} == own
    import gen_report
    info = gen_report.collect_design_info(str(tmp_path / f"{name}-findings.json"), name)
    assert set(info["files"]) == {f for f in own if f.endswith(".json")}


@pytest.mark.parametrize("wanted", ["deck", "DECK", "Deck_sch", "deck-board"])
def test_a_findings_name_need_not_match_to_the_letter(wanted):
    assert history.match_design({"Deck", "power"}, wanted) == {"Deck"}
    assert history.match_design({"Deck", "deck"}, "deck") == {"deck"}


def test_one_capture_that_lost_its_suffix_is_still_archived(tmp_path):
    """Fusion documents both called "power-board" go to the folder "power"."""
    for side in ("sch", "brd"):
        (tmp_path / f"power-board-thomson-export-{side}.json").write_text("{}", encoding="utf-8")
    assert len(history.generated_files(tmp_path, "power", ("sch", "brd"))) == 2


def test_the_second_run_in_a_minute_points_at_its_own_copy(tmp_path):
    out = tmp_path / "exports" / "d"
    out.mkdir(parents=True)
    for n in (1, 2):
        (out / "d-thomson-export-sch.json").write_text(json.dumps(
            {"export_date": "1/1/2026 1:00 AM", "sheets": n}), encoding="utf-8")
        doc = sample()
        doc["source_documents"] = [{"path": "exports/d/d-thomson-export-sch.json",
                                    "kind": "schematic_export"}]
        (out / "d-findings.json").write_text(json.dumps(doc), encoding="utf-8")
        kept = history.snapshot_run(out, "d")
        path = json.loads((kept / "d-findings.json").read_text(encoding="utf-8"))[
            "source_documents"][0]["path"]
        assert path == f"exports/d/history/{kept.name}/d-thomson-export-sch.json"
    assert kept.name.endswith("-2")


def test_colliding_references_are_the_own_designs(tmp_path):
    flat_folder(tmp_path)
    claim = "F1 fuse rating is not specified"
    alpha = validate(tmp_path, flat_findings("Alpha", claim=claim, cite=[BOOST]), "Alpha")
    assert ["FUSE_RATING=15A/32V" in r for r in rejections(alpha)] == [True]
    # Zulu's F1 really has none.
    zulu = validate(tmp_path, flat_findings("Zulu", claim=claim, cite=[FET]), "Zulu")
    assert zulu.returncode == 0, zulu.stdout


def test_a_flat_folder_needs_to_know_the_design(tmp_path):
    flat_folder(tmp_path)
    unknown = validate(tmp_path, flat_findings("Alpha", project="Other", cite=[BOOST]), "review")
    assert unknown.returncode == 1 and len(rejections(unknown)) == 1
    assert "exports of 2 designs (Alpha, Zulu)" in rejections(unknown)[0]
    # Two names, two designs: which one is meant?
    both = validate(tmp_path, flat_findings("Alpha", project="Zulu", cite=[BOOST]), "Alpha")
    assert len(rejections(both)) == 1 and "name more than one" in rejections(both)[0]
    # The project name is enough.
    assert validate(tmp_path, flat_findings("Alpha", cite=[BOOST]), "review").returncode == 0


def test_one_design_with_two_names_is_still_one(tmp_path):
    for n in ("Main sheet-thomson-export-sch.json", "Panel-thomson-export-brd.json"):
        (tmp_path / n).write_text("{}", encoding="utf-8")
    result = validate(tmp_path, sample())
    assert len(rejections(result)) == 1
    assert "Main sheet-thomson" in rejections(result)[0] and "Panel-thomson" in rejections(result)[0]


@pytest.mark.parametrize("declared, cited, warns", [
    ("part.pdf", "different-part.pdf", True),
    ("exports/d/part.pdf", "exports/d/part.pdf.bak", True),
    ("exports/d/part.pdf", "part.pdf p.3", False),
    (r"exports\d\part.pdf", "see exports/d/part.pdf, p.3", False),
])
def test_a_declared_document_is_cited_by_its_whole_name(tmp_path, declared, cited, warns):
    doc = sample()
    doc["source_documents"].append({"path": declared, "kind": "datasheet"})
    put_evidence(doc, source=cited)
    result = validate(tmp_path, doc)        # advisory either way
    assert result.returncode == 0
    said = [w for w in warned(result) if w.startswith("Declared in source_documents")]
    assert any(declared in w for w in said) is warns


def test_validator_cli_summary_and_warnings(tmp_path):
    doc = sample()
    put_issue(doc, rule_id="UNKNOWN_RULE_999")
    doc["verified_checks"][0]["evidence"] = []
    result = validate(tmp_path, doc, "sample", "--show-uncited-rules")
    assert result.returncode == 0, result.stdout + result.stderr
    assert any(w.startswith("verified_checks[0]") and "no evidence" in w for w in warned(result))
    rules = {r["id"] for r in json.loads((ROOT / "ontology/ontology.json").read_bytes())["rules"]}
    # By hand from the sample: an unknown id counts for nothing.
    used = set(re.findall(r'"([A-Z]+_[A-Z]+_\d{3})"', json.dumps(
        [f["rule_id"] for s in ("issues", "verified_checks", "cross_checks") for f in doc[s]
         if "rule_id" in f]))) & rules
    listed = {line[4:] for line in result.stdout.splitlines() if line.startswith("  - ")}
    assert used and listed == rules - used
    assert f"{len(used)}/{len(rules)} rules cited" in result.stdout


def test_citing_other_filename_does_not_cover_input(tmp_path):
    (tmp_path / "part.pdf").touch()
    doc = sample()
    put_evidence(doc, source="different-part.pdf")
    result = validate(tmp_path, doc)
    assert result.returncode == 1 and len(rejections(result)) == 1
    assert "evidence.source: part.pdf." in rejections(result)[0]
