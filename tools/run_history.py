"""Run history for an export folder (issue #24).

``exports/<design>/`` always holds the latest run. ``history/<stamp>/`` holds a
copy of every run: exports, images, previews, the findings file, the HTML
report and the review proof (except in a flat folder of several designs), usable without touching any other run's files. Datasheet PDFs are not
copied: the one copy, in ``exports/_shared/datasheets/`` or the export folder,
serves every run, nothing here deletes it, and the copied findings keep
pointing at it. The capture (``fusion_export.py`` or ``kicad_capture.py``) takes the
copy at its start (to keep the previous run) and its end; ``gen_report.py``
takes it again once the report is written, so the run's copy is complete.

Findings whose design can't be told (two designs in one folder) get a copy
of their own, ``history/<stamp>-review/``, without exports (``keep_unclear``).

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


def file_name(text: str) -> str:
    """``text`` as it appears in a file name: only spaces and characters a file
    name can't hold are replaced, so it keeps more of the name than a folder."""
    return re.sub(r'[ /\\:*?"<>|]', "_", text)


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


def match_design(designs, wanted: str) -> set[str]:
    """The ones of ``designs`` that ``wanted`` (a findings file's or project's
    name) means: the same name, else the same without an editor suffix. Case
    and characters a folder name can't hold don't matter. For reading only:
    what may be archived or cleared is decided by ``_claims``."""
    def bare(name):
        return _strip(name, _EDITOR_SUFFIXES)
    forms = [lambda n: n, lambda n: safe_name(n).casefold()]
    for form in forms + [lambda n, f=f: f(bare(n)) for f in forms]:
        hits = {d for d in designs if form(d) == form(wanted)}
        if hits:
            return hits
    return set()


def _folder_names(design: str) -> set[str]:
    """Names the folder of ``design`` may have: ``fusion_export.design_key``
    also drops what follows a dot ("my.design" goes to ``my``)."""
    return {safe_name(n) for n in (design, design[:1] + design[1:].rsplit(".", 1)[0]) if n}


def _claims(out: Path, names: set[str], key: str,
            writes: str | None) -> tuple[dict[str, str], set[str], set[str], set[str]]:
    """Whose files are in ``out``: (file name -> design, the designs that are
    this one, the captured designs that only look like it, the findings and
    reports that may be either's; those have no design in the first).

    File names keep characters that a folder name turns into "_": the run of
    "Motor (Left/2)" is ``Motor_(Left_2)_sch-thomson-export-sch.json`` and,
    named after its folder, ``Motor__Left_2_-findings.json``. Both are claimed.
    But in a flat folder another design may really be called "Motor__Left_2_".
    So when several captured designs have the same folder name, only the one
    with exactly this design's name is claimed, and none if that can't be told.
    Findings and reports in the design's own folder are named after the folder,
    so beside two such designs (or one that was renamed) even an exact match
    doesn't say whose they are: ``keep_unclear`` copies them, nothing clears them.

    ``writes`` is an export the capture is about to write: it gives the
    design's real name, where ``key`` is only its folder's.
    """
    owner = designs_of(names | ({writes} if writes else set()))
    name = owner[writes] if writes else None
    if writes not in names:
        owner.pop(writes, None)
    captured = {d for f, d in owner.items() if any(m in f for m in _NAME_MARKERS)}
    wanted = {safe_name(key)} | (_folder_names(name) if name else set())
    same = {d for d in owner.values() if _folder_names(d) & wanted}
    runs = same & captured
    own_folder = out.name == key

    if name is None and not runs and (own_folder or not same):
        # Two documents both called "power-board" go to the folder "power".
        runs = match_design(captured, key) if len(captured) == 1 else set()
        same |= runs
    # As in validate_findings.other_designs, one schematic and one board are one
    # design whatever they are called, if they share the design's own folder.
    files = {f for f, d in owner.items() if d in runs} | ({writes} if writes else set())
    if own_folder and all(sum(f.endswith(f"-thomson-export-{side}.json") for f in files) < 2
                          for side in ("sch", "brd")):
        rivals = set()
    else:
        if name is None:
            if own_folder:      # the key is only the folder's name
                fits = list(runs)
            else:
                fits = ([d for d in runs if d == key]
                        or [d for d in runs if file_name(d) == file_name(key)]
                        or (list(runs) if key == safe_name(key) else []))
            name = fits[0] if len(fits) == 1 else None if runs else key
        rivals = runs - {name}
    unclear = set()
    if rivals and (own_folder or file_name(key) not in {file_name(d) for d in captured}):
        unclear = {f for f, d in owner.items()
                   if f.endswith(_NAME_TAILS) and file_name(d) == file_name(key)}
        owner = {f: d for f, d in owner.items() if f not in unclear}
    if rivals:
        mine = {d for d in same - rivals if name in captured and file_name(d) == file_name(name)}
    else:
        # Not a findings file with another design's full name, e.g. the only
        # trace of "Motor (Left/2)" beside the exports of "Motor__Left_2_".
        mine = runs | {d for d in same if d in (key, name, safe_name(d))}
    return owner, mine, rivals, unclear


def _folder_files(out: Path) -> tuple[list[Path], list[Path]]:
    """The files directly in ``out`` and in its ``preview/``."""
    return tuple([p for p in folder.iterdir() if p.is_file()] if folder.is_dir() else []
                 for folder in (out, out / "preview"))


def lookalikes(out: Path, key: str, writes: str | None = None) -> set[str]:
    """Other captured designs in ``out`` that this one can't be told from by
    folder name; their files are never archived or cleared as this one's. All
    of them, if ``key`` doesn't say which one is meant."""
    files, preview = _folder_files(out)
    return _claims(out, {p.name for p in files + preview}, key, writes)[2]


def generated_files(out: Path, key: str, kinds=ALL_KINDS, writes: str | None = None) -> list[Path]:
    """This design's generated files directly in ``out`` (plus ``preview/``).

    In a shared (legacy flat) folder another design's files are never
    touched: ``temp`` claims neither ``temp_sensor_sch-…`` nor ``temp-v2_brd-…``,
    and of two designs with the same folder name each claims only its own
    (``_claims``, which also explains ``writes``).
    """
    files, preview = _folder_files(out)
    owner, mine, _, _ = _claims(out, {p.name for p in files + preview}, key, writes)
    patterns = [pat for kind in kinds for pat in GENERATED_PATTERNS[kind]]
    # The proof doesn't say whose it is: not taken where several designs share
    # a folder (a schematic and a board with different names are one design).
    shared = any(sum(p.name.endswith(f"-thomson-export-{k}.json") for p in files) > 1
                 for k in ("sch", "brd"))
    proof = [p for p in files if p.name == PROOF_NAME and "review" in kinds
             and mine and not shared]
    return sorted({p for p in files if owner.get(p.name) in mine
                   and any(p.match(pat) for pat in patterns)}
                  | {p for p in preview if "images" in kinds and owner.get(p.name) in mine}
                  | set(proof))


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
    run is the same when ``files`` (its export JSONs) are byte-identical to
    the copy."""
    n = 1
    while True:
        dest = out / "history" / (stamp if n == 1 else f"{stamp}-{n}")
        if not dest.exists() or all(
                not (dest / f.relative_to(out)).exists()
                or _same_bytes(f, dest / f.relative_to(out)) for f in files):
            return dest
        n += 1


def snapshot_run(out: Path, key: str, require_exports: bool = True,
                 writes: str | None = None) -> Path | None:
    """Copy the run in ``out`` to ``out/history/<stamp>/`` and return that folder.

    With ``require_exports`` it needs at least one export JSON (a findings
    file alone, e.g. a sample, is not a run); a capture passes False so
    nothing it is about to replace goes unkept. Files
    already copied are skipped; a later call for the same run (same stamp)
    adds what is new, e.g. the findings and report. In the copy, findings
    paths to copied files are pointed at the copy and the HTML report
    is regenerated from them, so its links, images and header all describe
    that run. ``writes``: see ``_claims``.
    """
    files = generated_files(out, key, writes=writes)
    if not files or (require_exports
                     and not any("-thomson-export-" in f.name for f in files)):
        return None
    stamp = run_stamp(files)
    dest = _history_folder(out, stamp, [f for f in files if "-thomson-export-" in f.name])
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


def keep_unclear(out: Path, key: str, writes: str | None = None) -> Path | None:
    """Copy the findings and report that can't be given to one of the designs in
    ``out`` (see ``_claims``) to ``history/<stamp>-review/``: the next review
    overwrites them. No exports go with them, so the copy doesn't say whose they
    are, and its findings still point at the files in ``out``. ``<stamp>`` is when
    the findings were written; the same ones are copied only once."""
    names = _claims(out, {p.name for p in _folder_files(out)[0]}, key, writes)[3]
    files = [out / name for name in sorted(names)]
    if not files:
        return None
    findings = [f for f in files if f.name.endswith("-findings.json")]
    dest = _history_folder(out, run_stamp(findings or files) + "-review", findings or files)
    for f in files:
        _copy(f, dest / f.name)
    import gen_report   # late: gen_report imports this module
    for f in findings:
        try:            # again, so that it describes the copy
            gen_report.render_report(str(dest / f.name), str(dest))
        except gen_report.ReportError as exc:   # keep the report as it was
            print(f"note: history report not regenerated: {exc}")
    return dest


def clear_generated(out: Path, key: str, kinds, writes: str | None = None) -> list[Path]:
    """Delete this design's generated files of ``kinds`` from ``out`` (call
    ``snapshot_run`` first, with the same ``writes``, so the run they belong to
    is kept)."""
    gone = generated_files(out, key, kinds, writes)
    for p in gone:
        p.unlink()
    return gone
