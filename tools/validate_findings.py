#!/usr/bin/env python3
"""Mechanical coverage validator for ThomsonLint findings JSON.

Runs after the agent writes findings.json and before the HTML report is generated.
Removes "agent forgot" as a failure mode by checking, mechanically, that every
input the reviewer consumed is cited in the findings.

Checks performed:

1. Schema validation against tests/findings_schema.json.
2. Source-document coverage: every PDF, schematic/board/stackup JSON export, and
   layer-image / silkscreen / schematic-sheet PNG (or JPG) in the findings
   file's directory must be cited in at least one finding's evidence[].source.
   Uncited inputs are reported as gaps. So is a shared datasheet
   (exports/_shared/datasheets/, issue #47) for a part this design places.
3. source_documents[] consistency: every declared source_documents entry must
   appear in some evidence.source; every evidence.source that names a file
   should appear in source_documents (warning, not hard failure).
4. Field completeness: issues must have severity, description, and at least
   one recommended_action; every evidence row must have a non-empty source.
5. Part-data rules the reviewer has broken in practice (issues #43, #44, #46):
   no issue about a datasheet file (missing, left over, or named after another
   part), and no issue saying a rating or part number is missing when the
   schematic export has it in the part's attributes.
6. Ontology rule citation summary: which ontology rule_ids are cited and which
   are not. Advisory only — many rules legitimately won't apply to any given
   design.

In a flat folder that holds several designs, only the files of the design the
findings file names count.

Exit code 0 if all hard checks pass, 1 if the findings are rejected, 2 if they
could not be checked (no such file, not JSON). Soft warnings do not fail.
"""

import argparse
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_history  # noqa: E402
import shared_files  # noqa: E402
from shared_files import PLACEHOLDERS  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = REPO_ROOT / "tests" / "findings_schema.json"
ONTOLOGY_PATH = REPO_ROOT / "ontology" / "ontology.json"

DESIGN_INPUT_SUFFIXES = (
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    "-thomson-export-sch.json",
    "-thomson-export-brd.json",
    "-thomson-export-stack.json",
    "-thomson-export-drc.json",
    "-thomson-export-erc.json",
)


def load_json(path: Path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def schema_validate(findings, hard_errors):
    try:
        import jsonschema
    except ImportError:
        hard_errors.append("jsonschema not installed; run: pip install jsonschema")
        return
    try:
        schema = load_json(SCHEMA_PATH)
        problems = sorted(jsonschema.validators.validator_for(schema)(schema).iter_errors(findings),
                          key=lambda e: [str(p) for p in e.absolute_path])
    except Exception as e:
        hard_errors.append(f"Schema validation failed: {e}")
        return
    for e in problems[:20]:
        hard_errors.append(f"Schema validation failed: {e.json_path}: {e.message[:300]}")
    if len(problems) > 20:
        hard_errors.append(f"Schema validation failed: {len(problems) - 20} more problem(s).")


def well_formed(findings) -> dict:
    """The part of a findings document the other checks can read, whatever its
    shape: a null issue or evidence row, or a number for a text, is left out
    (the schema check reports it). Entries keep their places, so
    ``issues[3]`` means the same in every message."""
    def texts(value):
        return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []

    def entry(value):
        value = value if isinstance(value, dict) else {}
        out = {k: v for k, v in value.items() if isinstance(v, str)}
        out.update({k: texts(value.get(k)) for k in (
            "component_id", "net_id", "recommended_actions", "kb_references") if k in value})
        if isinstance(value.get("rule_id"), list):
            out["rule_id"] = texts(value["rule_id"])
        rows = value.get("evidence")
        out["evidence"] = [
            {k: v for k, v in row.items() if isinstance(v, str)} if isinstance(row, dict) else {}
            for row in (rows if isinstance(rows, list) else [])]
        return out

    doc = findings if isinstance(findings, dict) else {}
    good = {k: v for k, v in doc.items() if isinstance(v, str)}
    for section in ("issues", "verified_checks", "cross_checks"):
        rows = doc.get(section)
        good[section] = [entry(row) for row in (rows if isinstance(rows, list) else [])]
    docs = doc.get("source_documents")
    good["source_documents"] = [d for d in (docs if isinstance(docs, list) else [])
                                if isinstance(d, dict) and isinstance(d.get("path"), str)]
    return good


def iter_findings(findings):
    """Yield (section_name, finding) for every finding across all three arrays."""
    for section in ("issues", "verified_checks", "cross_checks"):
        for f in findings.get(section, []) or []:
            yield section, f


def collect_evidence_sources(findings):
    """Return a set of every evidence.source string used anywhere."""
    sources = set()
    for _, f in iter_findings(findings):
        for ev in f.get("evidence", []) or []:
            src = (ev.get("source") or "").strip()
            if src:
                sources.add(src)
    return sources


def list_design_inputs(findings_dir: Path):
    """List candidate input files in the findings file's directory."""
    if not findings_dir.is_dir():
        return []
    inputs = []
    for child in sorted(findings_dir.iterdir()):
        if not child.is_file():
            continue
        name = child.name
        if name.lower().endswith(".pdf") and shared_files.is_web_page(child):
            continue        # check_web_pages reports it
        if any(name.lower().endswith(suf) for suf in DESIGN_INPUT_SUFFIXES):
            inputs.append(child)
    return inputs


def other_designs(findings, findings_path: Path, hard_errors) -> set[str]:
    """Designs in the folder that these findings are not about.

    A flat exports/ may hold several. The findings belong to the one their
    file (or ``project_name``) names; if that can't be told, say so rather
    than charge one design with another's files.
    """
    files = [p.name for p in findings_path.parent.iterdir()
             if p.is_file() and "-thomson-export-" in p.name]
    # A schematic and a board with different names are still one design.
    if all(sum(n.endswith(f"-thomson-export-{k}.json") for n in files) < 2 for k in ("sch", "brd")):
        return set()
    designs = set(run_history.designs_of(files).values())
    if len(designs) == 1:
        return set()
    mine = set()
    for name in (findings_path.name.removesuffix("-findings.json"), findings.get("project_name")):
        if name:
            mine |= run_history.match_design(designs, name)
    if len(mine) == 1:
        return designs - mine
    hard_errors.append(
        f"The folder holds the exports of {len(designs)} designs ({', '.join(sorted(designs))}) and "
        + ("these findings name more than one of them" if mine else "none of them is named like "
           f"{findings_path.name} or its project_name")
        + ". Name the findings file <design>-findings.json, or keep each design in its own "
        "exports/<design>/ folder.")
    return designs


BOARD_ONLY_INPUTS = ("-thomson-export-brd.json", "-thomson-export-stack.json",
                     "-thomson-export-drc.json")
BOARD_IMAGE_MARKERS = ("-img-cu-", "-img-silk-", "-img-3d-")


def out_of_scope(path: Path, scope: str) -> bool:
    """Inputs a partial review (issue #30) need not cite. A schematic review
    skips the board's exports and renders; a board review reads the schematic
    export for context but need not cite the schematic renders, the ERC
    export or every datasheet (only those its layout findings rely on)."""
    name = path.name.lower()
    if scope == "schematic":
        return name.endswith(BOARD_ONLY_INPUTS) or any(m in name for m in BOARD_IMAGE_MARKERS)
    if scope == "board":
        # The ERC export is schematic-only, like the sheet renders.
        return ("-img-sch-" in name or name.endswith(".pdf")
                or name.endswith("-thomson-export-erc.json"))
    return False


def cites(source: str, name: str) -> bool:
    """Whether ``source`` names the file ``name`` as a whole: at the start or
    after a path separator, space, quote, bracket or punctuation, and not
    followed by more of a file name. Names may contain spaces
    ("TVS - SMF5.0A - SOD-123FL - NA.pdf")."""
    pat = r"(?:^|(?<=[\s/\\'\"(\[,;:=]))" + re.escape(name) + r"(?![\w-]|\.\w)"
    return re.search(pat, source) is not None


def check_input_coverage(findings, findings_dir: Path, hard_errors, warnings, others=()):
    """Every PDF / sch / brd export in findings_dir must be cited, except, in a
    partial review, the inputs outside its ``review_scope``, and in a folder of
    several designs, the files of the ``others``."""
    components = list(load_components(findings_dir, others).values())
    inputs = list_design_inputs(findings_dir)
    owner = run_history.designs_of([p.name for p in inputs])
    inputs = [p for p in inputs if owner.get(p.name) not in others]
    if others:
        # A PDF or a photo doesn't say whose it is: ask for it only if it is
        # the datasheet of a part this design places.
        unclear = [p for p in inputs if p.name not in owner
                   and not any(shared_files.match_quality(p.name, c) for c in components
                               if c.get("populate") is not False)]
        inputs = [p for p in inputs if p not in unclear]
        sources = collect_evidence_sources(findings)
        unclear = [p.name for p in unclear if not any(cites(s, p.name) for s in sources)]
        if unclear:
            warnings.append("In a folder of several designs, not cited and not known to be "
                            "this design's: " + ", ".join(unclear))
    inputs += shared_files.shared_datasheets(findings_dir, components)
    if not inputs:
        warnings.append(f"No design inputs (PDF / sch+brd+stack JSON / layer images) found in {findings_dir} — nothing to cross-reference.")
        return [], []

    sources = collect_evidence_sources(findings)
    cited = []
    uncited = []
    for path in inputs:
        # Cited if the filename or path appears in an evidence.source as a
        # whole name: "different-part.pdf" does not cite "part.pdf".
        rel = os.path.relpath(path, REPO_ROOT)
        if any(cites(s, path.name) or cites(s, rel) or cites(s, rel.replace(os.sep, "/"))
               for s in sources):
            cited.append(path)
        else:
            uncited.append(path)

    scope = findings.get("review_scope") or "full"
    skipped = [p for p in uncited if out_of_scope(p, scope)]
    uncited = [p for p in uncited if p not in skipped]
    if skipped:
        warnings.append(
            f"{len(skipped)} input(s) outside this {scope} review's scope, not cited "
            "(allowed): " + ", ".join(p.name for p in skipped))
    if uncited:
        hard_errors.append(
            f"{len(uncited)} design input(s) present but not cited in any evidence.source: "
            + ", ".join(p.name for p in uncited)
            + ". Either add a finding/verified_check/cross_check that cites the file, or "
            "add an Informational verified_checks entry stating why it is not in scope."
        )
    return cited, uncited


def check_web_pages(findings, findings_dir: Path, hard_errors, warnings):
    """A ".pdf" that is a saved error page is not evidence for any figure."""
    shared = shared_files.shared_dir(findings_dir)
    real = {p.name.lower() for d in (findings_dir, shared / shared_files.DATASHEETS if shared
                                     else findings_dir) for p in shared_files._pdfs(d)}
    seen = set()
    folders = [findings_dir] + ([shared / shared_files.DATASHEETS] if shared else [])
    for path in (p for d in folders if d.is_dir() for p in sorted(d.iterdir())
                 if p.is_file() and p.suffix.lower() == ".pdf" and shared_files.is_web_page(p)):
        if path.name.lower() in seen:
            continue
        seen.add(path.name.lower())
        if path.name.lower() in real:
            continue        # the same datasheet, fetched properly, is in the other folder
        used = [ctx for ctx, f in iter_findings(findings) for ev in f.get("evidence") or []
                if cites(ev.get("source") or "", path.name)
                and ev.get("verdict") not in (None, "unverified")]
        text = (f"{path.name} is a web page saved by a failed download, not a PDF. Fetch it again "
                "from another source, over the same file")
        if used:
            hard_errors.append(f"{text}, or mark the {len(used)} evidence row(s) that cite it "
                               "'unverified'.")
        elif path.parent == findings_dir:
            warnings.append(f"{text}; it counts as a datasheet that is not available.")


def check_source_documents_consistency(findings, warnings):
    declared = {sd.get("path") for sd in (findings.get("source_documents") or []) if sd.get("path")}
    cited = collect_evidence_sources(findings)

    if not declared:
        warnings.append("source_documents[] is empty. Recommended: declare every input you consumed so coverage is explicit.")

    declared_uncited = []
    for d in sorted(declared):
        # A whole name, as in check_input_coverage: "different-part.pdf" does
        # not cite "part.pdf".
        if not any(cites(c, d) or cites(c, re.split(r"[\\/]", d)[-1]) for c in cited):
            declared_uncited.append(d)
    if declared_uncited:
        warnings.append(
            "Declared in source_documents[] but never cited in any evidence.source: "
            + ", ".join(declared_uncited)
        )


def check_field_completeness(findings, hard_errors, warnings):
    for i, issue in enumerate(findings.get("issues", []) or []):
        ctx = f"issues[{i}] ({issue.get('rule_id', '?')})"
        if not issue.get("severity"):
            hard_errors.append(f"{ctx}: missing severity.")
        if not issue.get("scope"):
            hard_errors.append(f"{ctx}: missing scope ('Schematic' or 'Board', issue #41).")
        if not (issue.get("description") or "").strip():
            hard_errors.append(f"{ctx}: missing description.")
        if not (issue.get("recommended_actions") or []):
            hard_errors.append(f"{ctx}: missing recommended_actions (issues must propose corrective action).")
        if not (issue.get("evidence") or []):
            warnings.append(f"{ctx}: no evidence[] rows. Issues backed by datasheet reads or measurements should cite evidence.")
        for j, ev in enumerate(issue.get("evidence", []) or []):
            if not (ev.get("source") or "").strip():
                hard_errors.append(f"{ctx}.evidence[{j}]: missing source.")

    for section in ("verified_checks", "cross_checks"):
        for i, entry in enumerate(findings.get(section, []) or []):
            ctx = f"{section}[{i}] ({entry.get('rule_id', '?')})"
            if not (entry.get("evidence") or []):
                warnings.append(f"{ctx}: no evidence[] rows — what was actually checked?")
            for j, ev in enumerate(entry.get("evidence", []) or []):
                if not (ev.get("source") or "").strip():
                    hard_errors.append(f"{ctx}.evidence[{j}]: missing source.")


# Issues whose subject is a datasheet *file*. Deliberately narrow: rejecting a
# true finding is worse than letting a bad one through, so the words before
# "datasheet" must read as its name (a part number, a maker, "series"), never
# as a design part ("the capacitor required by the datasheet is missing").
_DOC = r"(?i:datasheets?|data sheets?|pdfs?)"
_NAME = (r"(?:(?:[A-Z0-9][\w.\-/+']*|and|series|family|manufacturer(?:'s)?|matching"
         r"|actual|correct) ){0,5}")
_GONE = (r"(?:missing|unavailable|not (?:present|available|found|captured|provided|supplied"
         r"|on file|(?:included )?in (?:the )?(?:folder|exports?))"
         r"|(?:has|have) not been (?:captured|fetched|downloaded|found|provided)"
         r"|(?:could not|cannot|can't) be (?:fetched|downloaded|found|retrieved|obtained))")
# The complaint must open the summary (or follow "but" and name the part): a design problem may
# end with "; datasheet not available", as Part Data rule 2 asks.
DATASHEET_FILE_ISSUE = [re.compile(p) for p in (
    # "... but no CSD18504Q5A datasheet is present", "No datasheet for U3"
    rf"(?:^[Nn]o |\bbut no (?=[A-Z0-9])){_NAME}{_DOC} (?:(?:(?:is|are|was|were) )?"
    r"(?:present|available|found|captured|provided|supplied|on file)\b|for [A-Z][\w./\-]*(?=[.,;]| in\b|$)"
    r"|in (?:the )?exports?\b)",
    # "Datasheet for Q3 could not be downloaded", at the start
    rf"^(?:The )?{_NAME}{_DOC}(?: for [A-Z][\w.\-/]*)? "
    rf"(?:(?:is|are|was|were) )?{_GONE}\b",
    rf"^[Mm]issing {_NAME}{_DOC}(?= for [A-Z]| in (?:the )?exports?\b|[.,;:]|$)",
    rf"\b{_DOC} file ?names?\b",
    rf"^[A-Z]{{1,3}}\d+ (?:lacks a|has no) {_DOC}(?=[.,;:]|$)",
    r"\bPDFs(?: in \S+)? (?:do not|don't) (?:correspond|belong)\b",
    r"\b(?i:leftover|left-over|orphaned) (?:(?i:datasheet) )?(?:PDFs?|(?i:datasheets))\b",
)]
# The datasheet must be the object: not "Rename net N$12 to match the datasheet".
DATASHEET_FILE_ACTION = re.compile(
    r"^(?:\d+[.)] )?(?:[Pp]lease )?(?i:download|fetch|obtain|rename|add|save|provide)(?: or \w+)? "
    rf"(?:(?:the|a|an) )?{_NAME}(?i:datasheets?)(?= (?:and|for|from|in|as|so|to)\b|[.,;:]|$)")


_STATED = (r"(?:annotated|captured|specified|given|stated|documented|shown|listed"
           r"|named|identified|recorded|provided)")
# subject -> (words the claim is about, attribute names that answer it). Only
# the two claims reviews got wrong; a part's VOLTAGE or CURRENT attribute often
# doesn't answer the claim (surge current, gate voltage, at temperature).
# A part number must be the part's own: "the fuse element part number", "its
# part number" may be another part's.
ANNOTATION_SUBJECTS = {
    "fuse rating": (r"fuse (?:element |link )?(?:rating|value)",
                    r"FUSE(?:_RATING|_VALUE|_CURRENT)?"),
    "part number": (r"(?:(?<=^)|(?<=\bno )|(?<=\bchosen )|(?:\b[A-Z]{1,3}\d+ ))"
                    r"(?:manufacturer )?(?:part number|MPN)",
                    r"MPN|MANUFACTURER_PART(?:_NUMBER)?|MFR_PART(?:_NUMBER)?"
                    r"|MFG_PART(?:_NUMBER)?|PARTNO|PART_NUMBER"),
}
# A sentence about one of these is not about the part's own annotation.
_OTHER_TOPIC = re.compile(
    r"\b(?:margin|analysis|budget|stack-?up|derating|silk\w*|pcb|board|mating|label\w*"
    r"|external|off-board|load|motor|fan|battery|cable|harness|supply|heatsink)\b", re.I)
# The claim must end there, or go on to say where it was looked for: "not
# specified at 60 C" asks for something the attribute may not say.
_STOP = r"\s*(?:[.,;:()\u2013\u2014]|$)"
_PLACE = r"(?:schematic|symbol|attributes?|values?|notes?|design|exports?)"
_CLAIM_END = (rf"(?={_STOP}|\s(?:anywhere|(?:in|on) (?:the |its )?{_PLACE}(?: {_PLACE})?)"
              rf"(?:{_STOP}|\s(?:and|or)\b))")


def load_components(findings_dir: Path, others=()) -> dict[str, dict]:
    """ref -> component, from the schematic export(s) beside the findings,
    leaving out the ``others``' (two designs may both have an R1)."""
    comps = {}
    owner = run_history.designs_of([p.name for p in findings_dir.glob("*-thomson-export-*.json")])
    for path in sorted(findings_dir.glob("*-thomson-export-sch.json")):
        if owner.get(path.name) in others:
            continue
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("latin-1")    # written by the ULP
        try:
            doc = json.loads(text)
        except ValueError:
            continue
        rows = doc.get("components") if isinstance(doc, dict) else None
        for c in rows if isinstance(rows, list) else []:
            if isinstance(c, dict) and isinstance(c.get("ref"), str) and c["ref"]:
                comps[c["ref"]] = c
    return comps


def _claims_absent(sentence: str, words: str) -> bool:
    """Whether the sentence says the subject itself is not stated."""
    if _OTHER_TOPIC.search(sentence):
        return False
    pats = (rf"\bno {words} (?:(?:is|are) )?{_STATED}{_CLAIM_END}",
            rf"\bhas no {words}{_CLAIM_END}",
            rf"{words} (?:(?:is|are) )?(?:not|never) (?:\w+ )?{_STATED}{_CLAIM_END}",
            rf"{words} (?:(?:is|are) )?(?:missing|unspecified|undocumented){_CLAIM_END}")
    return any(re.search(p, sentence, re.I) for p in pats)


def _quotes(text: str, value: str) -> bool:
    """Whether ``text`` gives an attribute's value, or a figure from it
    ("15 A" for "15A/32V/FAST")."""
    def squash(s):
        return re.sub(r"(?<=\d)\s+(?=[a-zA-Z\u00b5\u03a9%])", "", s).lower()
    parts = [value] + [p for p in re.split(r"[/,;\s]+", value) if re.search(r"\d", p)]
    return any(re.search(r"(?<![\w.])" + re.escape(squash(p)) + r"(?!\w)", squash(text))
               for p in parts if len(p) > 1)


def check_part_data_rules(findings, findings_dir: Path, hard_errors, others=()):
    """Reject issues that break the reviewer's "Part Data" rules (issues #43,
    #44, #46); the written rules alone did not stop them. Expects findings
    that passed the schema, or went through ``well_formed``."""
    comps = load_components(findings_dir, others)

    def named(text):
        return [r for r in comps if re.search(r"\w", r) and re.search(rf"(?<!\w){re.escape(r)}(?!\w)", text)]

    for i, issue in enumerate(findings.get("issues") or []):
        ctx = f"issues[{i}] ({issue.get('rule_id', '?')})"
        summary = " ".join((issue.get("summary") or "").split())
        if any(p.search(summary) for p in DATASHEET_FILE_ISSUE):
            hard_errors.append(
                f"{ctx}: is about a datasheet file, not the design: \"{summary}\". Fetch the "
                "datasheet and do the check. If it can't be fetched, list it in the "
                "verified_checks entry 'Datasheets not available' instead; list leftover PDFs "
                "in 'Datasheets for parts not in this design' (Part Data rules 2 and 6). If "
                "the issue is a real design problem, keep it and say what is wrong in the "
                "design.")
        for action in issue.get("recommended_actions") or []:
            if DATASHEET_FILE_ACTION.search(action):
                hard_errors.append(
                    f"{ctx}: asks the designer to handle a datasheet file: \"{action}\". "
                    "Fetch it yourself and remove this action (Part Data rule 6).")

        claim = summary + "\n" + (issue.get("description") or "")
        quoted = claim + "\n" + "\n".join(
            str(v) for ev in issue.get("evidence") or [] for k, v in ev.items() if k != "source")
        about = issue.get("component_id") or named(summary) or named(issue.get("description") or "")
        reported = set()
        for sentence in re.split(r"(?<=[.!?;])\s+|\n+", claim):
            for subject, (words, attr_names) in ANNOTATION_SUBJECTS.items():
                if subject in reported or not _claims_absent(sentence, words):
                    continue
                refs = named(sentence) or about
                if subject == "fuse rating":
                    refs = [r for r in refs if re.match(r"F\d", r)]
                held = []
                for ref in refs:
                    attrs = (comps.get(ref) or {}).get("attributes")
                    for k, v in attrs.items() if isinstance(attrs, dict) else ():
                        value = str(v or "").strip()
                        if subject == "fuse rating" and not re.search(r"\d", value):
                            continue
                        if value.lower() not in PLACEHOLDERS and re.fullmatch(
                                attr_names, re.sub(r"[\s\-#.]+", "_", k).strip("_"), re.I):
                            held.append((ref, k, value))
                            break
                # Every part the sentence names must have it: in "C5 and C6:
                # rating not specified" the claim may be about C6 only.
                if not refs or len(held) < len(refs) or any(_quotes(quoted, v) for _, _, v in held):
                    continue
                reported.add(subject)
                hard_errors.append(
                    f"{ctx}: says the {subject} is missing, but the schematic export's "
                    "attributes have it: " + ", ".join(f"{r} {k}={v}" for r, k, v in held)
                    + ". Use that value and redo the check, or remove the issue "
                    "(Part Data rules 1 and 3).")


def collect_cited_rule_ids(findings):
    cited = set()
    for _, f in iter_findings(findings):
        rid = f.get("rule_id")
        if isinstance(rid, str):
            cited.add(rid)
        elif isinstance(rid, list):
            cited.update(rid)
    return cited


def ontology_coverage_summary(findings):
    """Advisory: report which ontology rules are cited vs. uncited."""
    if not ONTOLOGY_PATH.exists():
        return None
    try:
        ontology = load_json(ONTOLOGY_PATH)
    except Exception:
        return None
    all_rule_ids = {r.get("id") for r in (ontology.get("rules") or []) if r.get("id")}
    cited = collect_cited_rule_ids(findings) & all_rule_ids
    uncited = sorted(all_rule_ids - cited)
    return {
        "total_rules": len(all_rule_ids),
        "cited_rules": len(cited),
        "uncited_rules": uncited,
    }


def main(argv=None):
    p = argparse.ArgumentParser(description="Mechanical coverage validator for ThomsonLint findings.")
    p.add_argument("findings_path", help="Path to <project>-findings.json")
    p.add_argument("--show-uncited-rules", action="store_true",
                   help="Print the full list of ontology rules not cited (default: summary count only).")
    args = p.parse_args(argv)
    # Messages echo findings content; don't crash on a Windows code-page pipe.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")

    findings_path = Path(args.findings_path).resolve()
    if not findings_path.is_file():
        print(f"ERROR: findings file not found: {findings_path}", file=sys.stderr)
        return 2

    try:
        findings = load_json(findings_path)
    except (OSError, ValueError) as exc:        # bad JSON and bad UTF-8 are ValueErrors
        print(f"ERROR: {findings_path.name} is not valid JSON, so nothing was checked: {exc}",
              file=sys.stderr)
        return 2
    findings_dir = findings_path.parent

    hard_errors = []
    warnings = []

    schema_validate(findings, hard_errors)
    findings = well_formed(findings)
    others = other_designs(findings, findings_path, hard_errors)
    cited_inputs, uncited_inputs = check_input_coverage(
        findings, findings_dir, hard_errors, warnings, others)
    check_web_pages(findings, findings_dir, hard_errors, warnings)
    check_source_documents_consistency(findings, warnings)
    check_field_completeness(findings, hard_errors, warnings)
    check_part_data_rules(findings, findings_dir, hard_errors, others)

    print(f"\n=== ThomsonLint findings coverage report — {findings_path.name} ===\n")

    counts = {s: len(findings.get(s, []) or []) for s in ("issues", "verified_checks", "cross_checks")}
    print(f"Findings: {counts['issues']} issues, {counts['verified_checks']} verified_checks, {counts['cross_checks']} cross_checks")
    print(f"Scope: {findings.get('review_scope') or 'full'}")

    print(f"\nDesign-input citation:")
    print(f"  cited:   {len(cited_inputs)} file(s)")
    for p_ in cited_inputs:
        print(f"    + {p_.name}")
    print(f"  uncited: {len(uncited_inputs)} file(s)")
    for p_ in uncited_inputs:
        print(f"    - {p_.name}")

    coverage = ontology_coverage_summary(findings)
    if coverage:
        print(f"\nOntology rule citation: {coverage['cited_rules']}/{coverage['total_rules']} rules cited.")
        if args.show_uncited_rules and coverage["uncited_rules"]:
            print("Uncited rules:")
            for rid in coverage["uncited_rules"]:
                print(f"  - {rid}")

    if warnings:
        print(f"\nWarnings ({len(warnings)}):")
        for w in warnings:
            print(f"  ! {w}")

    if hard_errors:
        print(f"\nERRORS ({len(hard_errors)}):")
        for e in hard_errors:
            print(f"  X {e}")
        print("\nResult: FAIL — review is incomplete; address the errors above before generating the HTML report.")
        return 1

    print("\nResult: PASS — coverage checks satisfied.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
