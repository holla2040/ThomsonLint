#!/usr/bin/env python3
"""Files shared by every design under ``exports/`` (issue #47).

``exports/_shared/datasheets/`` holds one copy of each datasheet, named as the
reviewer names them: ``<DeviceType> - <PartNumber> - <Package> - <LCSC>.pdf``.
The part number (the second field) is the key; two LCSC numbers for one part
number are two parts. ``exports/_shared/copper.json`` holds copper weights for
every design. The same datasheet, or a ``copper.json``, in a design's own
folder takes precedence.

Run as a script, it moves the datasheets already in the design folders into
the shared one:

    python tools/shared_files.py            # say what would move
    python tools/shared_files.py --apply    # move them

Only PDFs named as above move; a stackup or pinout PDF belongs to its design
and stays. Nothing is overwritten: an identical copy is removed, and a
different file for a datasheet that is already shared stays where it is
(there it overrides the shared one for that design).
"""

from __future__ import annotations

import argparse
import filecmp
import re
import shutil
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SHARED = "_shared"
DATASHEETS = "datasheets"
SHARED_DATASHEETS = f"exports/{SHARED}/{DATASHEETS}"     # as findings cite it

# Attribute values that mean "nothing here" (the ULP's IsPlaceholder() has the same).
PLACEHOLDERS = {"", "none", "null", "n/a", "na", "tbd", "tbc", "?", "-", "unknown"}

_DESIGN_DOC = re.compile(r"\b(?:stack-?up|pin-?out|drawing|diagram|overlay|schematic|layout"
                         r"|mechanical|fab|assembly|bom|report|cable|harness|wiring|spec)\b", re.I)
# Another document about a part than its datasheet.
_OTHER_DOC = re.compile(r"\b(?:app(?:lication)?[- ]?note|errata|(?:user|reference|hardware|design)"
                        r"[- ](?:guide|manual))\b", re.I)
_LCSC = re.compile(r"C\d{4,}", re.I)
# Attributes that hold a manufacturer part number or an LCSC number.
_PN_ATTRS = re.compile(r"(?:MPN|MP|MANUFACTURER_PART(?:_NUMBER)?|MFR_PART(?:_NUMBER)?"
                       r"|MFG_PART(?:_NUMBER)?|PARTNO|PART_NUMBER)", re.I)
_LCSC_ATTRS = re.compile(r"(?:LCSC|JLCPCB|JLC)(?:_PN|_PART(?:_NUMBER)?)?", re.I)


def shared_dir(export_folder: Path) -> Path | None:
    """``exports/_shared`` for ``exports/<design>`` (or a flat ``exports/``);
    None for a folder elsewhere, which shares nothing."""
    folder = Path(export_folder).resolve()
    for root in (folder, folder.parent):
        if root.name == "exports":
            return root / SHARED
    return None


def _fields(filename: str) -> list[str] | None:
    """The name's fields if it is a datasheet's, else None (see ``part_number``)."""
    path = Path(filename)
    fields = [f.strip() for f in path.stem.split(" - ")]
    if (path.suffix.lower() != ".pdf" or len(fields) < 2 or not all(fields)
            or _DESIGN_DOC.search(fields[0]) or not re.search(r"\d", fields[1])):
        return None
    # "<DeviceType> - <PartNumber>.pdf": only if that can be a part number.
    if len(fields) == 2 and not re.fullmatch(r"(?!\d{4}-\d\d-\d\d)\S{4,}", fields[1]):
        return None
    return fields


def part_number(filename: str) -> str | None:
    """The part number in a datasheet's file name, or None if it is not named
    ``<DeviceType> - <PartNumber>[ - <Package>[ - <LCSC>...]].pdf``. Design
    documents ("Stackup - ...") are not datasheets."""
    fields = _fields(filename)
    return fields[1] if fields else None


def _norm(text) -> str:
    """For comparing part numbers: letters and digits, and a decimal point
    (SMAJ5.0A is not SMAJ50A)."""
    return re.sub(r"(?<!\d)\.|\.(?!\d)|[^a-z0-9.]", "", str(text or "").lower())


def _identity(filename: str) -> tuple[str, str, tuple] | None:
    """(part number, LCSC number or "", what follows, e.g. ("um",)): a user
    manual is another document than the datasheet."""
    fields = _fields(filename)
    if not fields:
        return None
    rest = fields[3:]
    lcsc = next((f.upper() for f in rest if _LCSC.fullmatch(f)), "")
    kind = _OTHER_DOC.search(fields[0])
    extra = ((_norm(kind.group()),) if kind else ()) + tuple(_norm(f) for f in rest if not _LCSC.fullmatch(f) and _norm(f) != "na")
    return _norm(fields[1]), lcsc, extra


def same_datasheet(a: str, b: str) -> bool:
    """Whether two file names are the same document for the same part. Two
    different LCSC numbers are two parts (another maker or package)."""
    ia, ib = _identity(a), _identity(b)
    return bool(ia and ib and ia[0] == ib[0] and ia[2] == ib[2]
                and (not ia[1] or not ib[1] or ia[1] == ib[1]))


def is_web_page(path: Path) -> bool:
    """Whether a ".pdf" is really a saved web page, as a refused download
    leaves ("Access Denied"). Such a file is no datasheet."""
    try:
        with open(path, "rb") as f:
            head = f.read(1024)
    except OSError:
        return False
    return (b"%PDF" not in head
            and re.match(rb"(?:\xef\xbb\xbf)?\s*(?:<!doctype|<html|<head|<\?xml|<!--|\{)",
                         head, re.I) is not None)


def _pdfs(folder: Path) -> list[Path]:
    """The folder's PDFs, leaving out saved web pages."""
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir()
                  if p.is_file() and p.suffix.lower() == ".pdf" and not is_web_page(p))


def match_quality(filename: str, component: dict) -> int:
    """How surely a datasheet's file name is for this component: 2 the same
    LCSC or part number, 1 a part number that extends the other
    (``MT3608-TR``, ``VREG-MT3608``, ``DRV8874`` / ``DRV8874PWPR``), 0 not."""
    ident = _identity(filename)
    if not ident:
        return 0
    pn, lcsc, _ = ident
    attrs = component.get("attributes")
    attrs = attrs if isinstance(attrs, dict) else {}
    names, own = [component.get("value"), component.get("device")], []
    for key, value in attrs.items():
        key = re.sub(r"[\s\-#.]+", "_", str(key)).strip("_")
        value = str(value or "").strip()
        if lcsc and _LCSC_ATTRS.fullmatch(key) and _LCSC.fullmatch(value):
            return 2 if value.upper() == lcsc else 0
        if _PN_ATTRS.fullmatch(key) and value.lower() not in PLACEHOLDERS:
            own.append(value)
    names, own = names + own, [n for n in map(_norm, own) if n]
    names = [n for n in map(_norm, names) if n]
    if pn in names:
        return 2
    for name in names:
        if len(pn) >= 5 and pn in name:
            return 1
        # A part that names its MPN is not looked up by value or package code.
        if (name in own or not own) and len(name) >= 5 and re.search(r"[a-z].*\d", name) and pn.startswith(name):
            return 1
    return 0


def shared_datasheets(export_folder: Path, components) -> list[Path]:
    """The shared datasheets this design uses: for each placed part the ones
    that match it best, unless the design's own folder has that datasheet."""
    shared = shared_dir(export_folder)
    if shared is None:
        return []
    own = _pdfs(Path(export_folder))
    pdfs = _pdfs(shared / DATASHEETS)
    used = set()
    for c in components:
        if c.get("populate") is False:
            continue
        best = max((match_quality(p.name, c) for p in own + pdfs), default=0)
        if best:
            used |= {p for p in pdfs if match_quality(p.name, c) == best}
    return sorted(p for p in used if not any(same_datasheet(o.name, p.name) for o in own))


def collect(exports: Path, apply: bool = False) -> list[str]:
    """Move the design folders' datasheets to the shared folder; returns one
    line per file. Without ``apply`` nothing is touched."""
    target = exports / SHARED / DATASHEETS
    lines = []
    taken = _pdfs(target)
    folders = [exports] + sorted(p for p in exports.iterdir()
                                 if p.is_dir() and p.name != SHARED) if exports.is_dir() else []
    for folder in folders:
        for pdf in _pdfs(folder):
            where = pdf.relative_to(exports).as_posix()
            if not part_number(pdf.name):
                lines.append(f"stays:   {where} (not named as a datasheet)")
                continue
            have = [p for p in taken if same_datasheet(p.name, pdf.name)
                    or p.name.lower() == pdf.name.lower()]
            try:
                same = next((p for p in have if filecmp.cmp(pdf, p, shallow=False)), None)
                if same is not None:
                    if apply:
                        pdf.unlink()
                    lines.append(f"{'removed' if apply else 'removes'}: {where} "
                                 f"(same file as {same.name})")
                elif have:
                    lines.append(f"stays:   {where} (differs from the shared {have[0].name}; "
                                 "used for this design only)")
                else:
                    dest = pdf
                    if apply:
                        target.mkdir(parents=True, exist_ok=True)
                        dest = target / pdf.name
                        shutil.move(str(pdf), str(dest))
                    taken.append(dest)
                    lines.append(f"{'moved' if apply else 'moves'}:   {where}")
            except OSError as exc:      # e.g. open in a viewer on Windows
                lines.append(f"failed:  {where} ({exc.strerror or exc}); run this again")
    return lines


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description="Move the datasheets in exports/<design>/ to "
                    f"exports/{SHARED}/{DATASHEETS}/, one copy per part number.")
    p.add_argument("--apply", action="store_true",
                   help="move the files (default: only say what would move)")
    args = p.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="backslashreplace")
    lines = collect(REPO_ROOT / "exports", args.apply)
    print("\n".join(lines) or "No datasheets in the design folders.")
    if not args.apply and any(ln.startswith(("moves", "removes")) for ln in lines):
        print("\nNothing was changed. Run again with --apply to move them.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
