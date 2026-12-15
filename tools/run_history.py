"""Run history for an export folder (issue #24).

``exports/<design>/`` always holds the latest run. ``history/<stamp>/`` holds a
copy of every run: exports, images, previews, the findings file, the HTML
report and the review proof (except in a flat folder of several designs), usable without touching any other run's files. Datasheet PDFs are not
copied: the one copy, in ``exports/_shared/datasheets/`` or the export folder,
serves every run, nothing here deletes it, and the copied findings keep
pointing at it. The capture (``fusion_export.py``) takes the
copy at its start (to keep the previous run) and its end; ``gen_report.py``
takes it again once the report is written, so the run's copy is complete.

``<stamp>`` is the run's capture time: the latest ``export_date`` in its
export JSONs (minute resolution, local time), or the newest file time when
no export JSON can be read.
"""

from __future__ import annotations

import filecmp
import json
import re
import shutil
import time
from pathlib import Path

# Files a capture or review generates, by the capture verb that rewrites them.
GENERATED_PATTERNS = {
    "sch": ("*-thomson-export-sch.json", "*-thomson-export-erc.json"),
    "brd": ("*-thomson-export-brd.json", "*-thomson-export-stack.json",
            "*-thomson-export-drc.json"),
    "images": ("*-img-*.png",),
    "review": ("*-findings.json", "*-review.html"),
}
ALL_KINDS = tuple(GENERATED_PATTERNS)
# Written with the report by review_proof.py. The name never holds the design's.
PROOF_NAME = "thomsonlint-proof.json"

# Format of every export's ``export_date`` (fusion_export's Exporter._now()).
EXPORT_DATE_FMT = "%m/%d/%Y %I:%M %p"


def write_json(path: Path, doc) -> None:
    """Write readable JSON, whole or not at all: the text is made before the
    file is opened. Half a surrogate pair, which UTF-8 can't hold, stays the
    \\ud83d escape it was."""
    text = json.dumps(doc, indent=2, ensure_ascii=False) + "\n"
    path.write_bytes(text.encode("utf-8", "backslashreplace"))


def now_export_date() -> str:
    """Current local time as ``export_date``, e.g. ``11/30/2026 9:47 PM``."""
    return time.strftime(EXPORT_DATE_FMT).lstrip("0").replace("/0", "/")


# What follows the design part of a generated file's name.
_NAME_MARKERS = ("-thomson-export-", "-img-")
_NAME_TAILS = ("-findings.json", "-review.html")
# Editor suffixes a capture adds after the design name (temp_sch, comet-brd);
# the same list as fusion_export.design_key.
_EDITOR_SUFFIXES = ("schematic", "sch", "board", "brd", "pcb")


def _file_design(name: str) -> str | None:
    """The design part of a generated file's name, or None."""
    for marker in _NAME_MARKERS:
        if marker in name:
            return name[:name.index(marker)]
    for tail in _NAME_TAILS:
        if name.endswith(tail):
            return name[:-len(tail)]
    return None


def safe_name(text: str) -> str:
    """``text`` as it appears in a folder name: the same rule everywhere, so
    "Widget (Rev/2)", its files and its folder can be told to belong together."""
    return "".join(c if (c.isalnum() or c in "-_") else "_" for c in text)


# Editor suffixes by the kind of file they belong on.
_SIDE_SUFFIXES = {"sch": ("schematic", "sch"), "brd": ("board", "brd", "pcb")}
_SIDES = (("-thomson-export-sch", "sch"), ("-thomson-export-erc", "sch"), ("-img-sch-", "sch"),
          ("-thomson-export-", "brd"), ("-img-", "brd"))


def _strip(base: str, suffixes) -> str:
    for suf in suffixes:
        for sep in ("_", "-"):
            if base.lower().endswith(sep + suf) and len(base) > len(sep + suf):
                return base[: -len(sep + suf)]
    return base


def designs_of(names) -> dict[str, str]:
    """Which design each generated file in a folder belongs to (file name ->
    design). Other files are left out.

    ``temp_sch-…`` and ``temp_brd-…`` are both ``temp``. But a design may itself
    be called ``power-board``: its schematic and board files then share that
    whole name, or the suffix is on the wrong side, and it is kept.
    """
    parsed = {}
    for name in names:
        base = _file_design(name)
        if base is not None:
            parsed[name] = (base, next((s for marker, s in _SIDES if marker in name), None))
    sides: dict[str, set] = {}
    for base, side in parsed.values():
        sides.setdefault(base, set()).add(side)
    return {name: base if side is None or {"sch", "brd"} <= sides[base]
            else _strip(base, _SIDE_SUFFIXES[side])
            for name, (base, side) in parsed.items()}


def match_design(designs, wanted: str, loose: bool = True) -> set[str]:
    """The ones of ``designs`` that ``wanted`` (a findings file's or project's
    name) means: the same name, else the same without an editor suffix. With
    ``loose``, case and characters a folder name can't hold don't matter."""
    def bare(name):
        return _strip(name, _EDITOR_SUFFIXES)
    forms = [lambda n: n]
    if loose:
        forms.append(lambda n: safe_name(n).casefold())
    for form in forms + [lambda n, f=f: f(bare(n)) for f in forms]:
        hits = {d for d in designs if form(d) == form(wanted)}
        if hits:
            return hits
    return set()


def generated_files(out: Path, key: str, kinds=ALL_KINDS) -> list[Path]:
    """This design's generated files directly in ``out`` (plus ``preview/``).

    In a shared (legacy flat) folder another design's files are never
    touched: ``temp`` claims neither ``temp_sensor_sch-…`` nor ``temp-v2_brd-…``.
    """
    if not out.is_dir():
        return []
    files = [p for p in out.iterdir() if p.is_file()]
    preview = [p for p in (out / "preview").iterdir() if p.is_file()] if (
        "images" in kinds and (out / "preview").is_dir()) else []
    owner = designs_of({p.name for p in files + preview})
    mine = match_design(set(owner.values()), key, loose=False)
    patterns = [pat for kind in kinds for pat in GENERATED_PATTERNS[kind]]
    # The proof doesn't say whose it is: not taken where several designs share
    # a folder (a schematic and a board with different names are one design).
    shared = any(sum(p.name.endswith(f"-thomson-export-{k}.json") for p in files) > 1
                 for k in ("sch", "brd"))
    proof = [p for p in files if p.name == PROOF_NAME and "review" in kinds
             and mine and not shared]
    return sorted({p for p in files if owner.get(p.name) in mine
                   and any(p.match(pat) for pat in patterns)}
                  | {p for p in preview if owner.get(p.name) in mine} | set(proof))


def run_stamp(files: list[Path]) -> str:
    """History folder name for a run: when it was captured (see module doc)."""
    dates = []
    for f in files:
        if not f.name.endswith(".json") or "-thomson-export-" not in f.name:
            continue
        try:
            # ULP exports are Latin-1; export_date is ASCII either way.
            doc = json.loads(f.read_bytes().decode("latin-1"))
            dates.append(time.strptime(doc["export_date"], EXPORT_DATE_FMT))
        except (OSError, ValueError, KeyError, TypeError):
            continue
    if dates:
        return time.strftime("%Y%m%d-%H%M00", max(dates, key=time.mktime))
    return time.strftime("%Y%m%d-%H%M%S",
                         time.localtime(max(f.stat().st_mtime for f in files)))


def _repo_rel(folder: Path) -> str | None:
    """``folder`` as the repo-root-relative path findings use
    (``exports/<design>``), or None when it is not under an ``exports/``."""
    folder = folder.resolve()
    for anc in (folder, *folder.parents):
        if anc.name == "exports":
            return folder.relative_to(anc.parent).as_posix()
    return None


def rewrite_paths(doc, mapping: dict[str, str]):
    """Return ``doc`` with every occurrence of a ``mapping`` key replaced in
    its strings (longest key first, each spot replaced once)."""
    if not mapping:
        return doc
    pat = re.compile("|".join(re.escape(k) for k in sorted(mapping, key=len, reverse=True)))

    def walk(v):
        if isinstance(v, str):
            return pat.sub(lambda m: mapping[m.group(0)], v)
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        return v
    return walk(doc)


def _same_bytes(a: Path, b: Path) -> bool:
    return (b.is_file() and a.stat().st_size == b.stat().st_size
            and filecmp.cmp(a, b, shallow=False))


def _copy(src: Path, dst: Path) -> bool:
    """Copy unless ``dst`` already holds the same bytes. Size and mtime are
    not enough: a rewritten export can keep both."""
    if _same_bytes(src, dst):
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return True


def _history_folder(out: Path, stamp: str, files: list[Path]) -> Path:
    """``history/<stamp>/`` for this run. A later copy of the same run
    refreshes that folder; a different capture with the same stamp (two in
    one minute) gets ``<stamp>-2``, ``-3`` ... so neither is overwritten. A
    run is the same when its export JSONs are byte-identical to the copy."""
    exports = [f for f in files if "-thomson-export-" in f.name]
    n = 1
    while True:
        dest = out / "history" / (stamp if n == 1 else f"{stamp}-{n}")
        if not dest.exists() or all(
                not (dest / f.relative_to(out)).exists()
                or _same_bytes(f, dest / f.relative_to(out)) for f in exports):
            return dest
        n += 1


def snapshot_run(out: Path, key: str, require_exports: bool = True) -> Path | None:
    """Copy the run in ``out`` to ``out/history/<stamp>/`` and return that folder.

    With ``require_exports`` it needs at least one export JSON (a findings
    file alone, e.g. a sample, is not a run); a capture passes False so
    nothing it is about to replace goes unkept. Files
    already copied are skipped; a later call for the same run (same stamp)
    adds what is new, e.g. the findings and report. In the copy, findings
    paths to copied files are pointed at the copy and the HTML report
    is regenerated from them, so its links, images and header all describe
    that run.
    """
    files = generated_files(out, key)
    if not files or (require_exports
                     and not any("-thomson-export-" in f.name for f in files)):
        return None
    stamp = run_stamp(files)
    dest = _history_folder(out, stamp, files)
    findings, reports = [], []
    for src in files:
        rel = src.relative_to(out)
        if src.name.endswith("-findings.json"):
            findings.append(src)
        elif src.name.endswith("-review.html"):
            reports.append(src)
        else:
            _copy(src, dest / rel)

    base = _repo_rel(out)
    mapping = {}
    if base is not None:
        for src in files:
            rel = src.relative_to(out).as_posix()
            mapping[f"{base}/{rel}"] = f"{base}/history/{dest.name}/{rel}"
    for src in findings:
        target = dest / src.name
        try:
            doc = json.loads(src.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            _copy(src, target)                   # not JSON: keep it as it is
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        write_json(target, rewrite_paths(doc, mapping))
    rendered = set()
    if findings:
        import gen_report   # late: gen_report imports this module
        for f in findings:
            try:
                rendered.add(Path(gen_report.render_report(str(dest / f.name),
                                                           str(dest))).name)
            except gen_report.ReportError as exc:   # keep the run's own report
                print(f"note: history report not regenerated: {exc}")
    for src in reports:   # a report without findings: keep it as it is
        if src.name not in rendered:
            _copy(src, dest / src.name)
    return dest


def clear_generated(out: Path, key: str, kinds) -> list[Path]:
    """Delete this design's generated files of ``kinds`` from ``out`` (call
    ``snapshot_run`` first so the run they belong to is kept)."""
    gone = generated_files(out, key, kinds)
    for p in gone:
        p.unlink()
    return gone
