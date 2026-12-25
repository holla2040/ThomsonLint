"""What the Fusion and KiCad captures share: the capture error, reviewer-sized
previews of the renders, and the designer's ``copper.json`` (issues #36, #39,
#47). ``fusion_export`` and ``kicad_capture`` both import from here."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from shared_files import SHARED, shared_dir


class CaptureError(RuntimeError):
    """A capture problem the user must fix; the capture stops."""


# Reviewer-sized previews

PREVIEW_MAX_PX = 2000


def make_previews(images: list[Path], out: Path, max_px: int = PREVIEW_MAX_PX) -> list[Path]:
    """Write reviewer-sized copies of the renders into ``out/preview/``.

    Full-size renders (often tens of MB) are too big for an agent to view, and
    without these it makes its own copies — outside the project, which trips
    Claude Code's outside-read prompt. Needs Pillow; without it, skip.
    """
    try:
        from PIL import Image
    except ImportError:
        print("note: Pillow not installed — no preview images "
              "(python -m pip install -r requirements.txt)", file=sys.stderr)
        return []
    Image.MAX_IMAGE_PIXELS = None  # our own renders; 1200-DPI boards are huge
    pdir = out / "preview"
    pdir.mkdir(parents=True, exist_ok=True)
    made = []
    for src in images:
        dst = pdir / src.name
        try:
            with Image.open(src) as im:
                im.thumbnail((max_px, max_px))
                im.save(dst, optimize=True)
        except (MemoryError, OSError) as exc:
            print(f"note: no preview for {src.name}: {exc}", file=sys.stderr)
            continue
        made.append(dst)
    return made


# copper.json

COPPER_FILE = "copper.json"


def _strip_trailing_commas(text: str) -> tuple[str, list[int]]:
    """Remove commas that directly precede ``}`` or ``]`` (outside strings).
    Returns the new text and the 1-based line of each comma removed."""
    out, lines, i, n = [], [], 0, len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 1
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
            out.append(ch)
        elif ch == ",":
            j = i + 1
            while j < n and text[j] in " \t\r\n":
                j += 1
            if j < n and text[j] in "}]":
                lines.append(text.count("\n", 0, i) + 1)
            else:
                out.append(ch)
        else:
            out.append(ch)
        i += 1
    return "".join(out), lines


def load_copper_config(folder: Path) -> dict | None:
    """Read and check the designer's ``copper.json`` (issues #36, #39).

    None when there is no file. A file that is not valid raises CaptureError
    naming the line and column, so the capture stops before anything is
    reviewed: a bad file used to be ignored with a warning nobody saw, and
    the review then assumed 1 oz. Trailing commas are accepted with a note.
    """
    path = folder / COPPER_FILE
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise CaptureError(f"{path}: not UTF-8 text ({exc}). Fix or remove it, "
                           "then capture again.") from exc
    try:
        cfg = json.loads(text)
    except json.JSONDecodeError as exc:
        relaxed, commas = _strip_trailing_commas(text)
        try:
            cfg = json.loads(relaxed) if commas else None
        except json.JSONDecodeError:
            cfg = None
        if cfg is None:
            raise CaptureError(
                f"{path} is not valid JSON: {exc.msg} at line {exc.lineno}, "
                f"column {exc.colno}. Expected e.g. "
                '{"default_oz": 1, "layers": {"Top": 2, "Bottom": 2}}. '
                "Fix it, then capture again.") from exc
        print(f"note: {path}: accepted trailing comma(s) on line(s) "
              f"{', '.join(map(str, commas))}", file=sys.stderr)
    problems = []
    if not isinstance(cfg, dict):
        problems.append("the top level must be an object { ... }")
    else:
        default = cfg.get("default_oz")
        if default is not None and not _is_oz(default):
            problems.append(f"default_oz must be a positive number, not {default!r}")
        layers = cfg.get("layers", {})
        if not isinstance(layers, dict):
            problems.append('"layers" must be an object, e.g. {"Top": 2}')
        else:
            problems += [f"layer {k!r}: copper weight must be a positive number, "
                         f"not {v!r}" for k, v in layers.items() if not _is_oz(v)]
    if problems:
        raise CaptureError(f"{path}: " + "; ".join(problems)
                           + ". Fix it, then capture again.")
    return cfg


def copper_configs(folder: Path) -> list[tuple[Path, dict]]:
    """The ``copper.json`` files that apply to an export folder, the design's
    own first, then ``exports/_shared/copper.json`` (issue #47)."""
    shared = shared_dir(folder)
    found = []
    for where in (folder, shared):
        cfg = load_copper_config(where) if where is not None else None
        if cfg is not None:
            found.append((where / COPPER_FILE, cfg))
    return found


def _copper_oz(cfg: dict, entry: dict):
    """A layer's weight in one ``copper.json``: by name, the name the designer
    gave the layer (KiCad's ``user_name``), number, or default."""
    layers = cfg.get("layers") or {}
    for key in (entry["layer_name"], entry.get("user_name"), str(entry["layer_number"])):
        if key and key in layers:
            return layers[key]
    return cfg.get("default_oz")


def _is_oz(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0


def apply_copper_weights(stack: dict, folder: Path) -> None:
    """Give each copper_stack entry a ``copper_oz`` (issue #36).

    Fusion's API does not expose layer copper thickness, so it comes from a
    file the designer writes, ``copper.json`` (the KiCad capture reads it only
    for layers the board's stackup gives no thickness for):
    ``{"default_oz": 1, "layers": {"Bottom": 2}}`` (layers by name, number or,
    on a KiCad board, the name given in Board Setup).
    ``exports/_shared/copper.json`` serves every design; one in the export
    folder overrides it layer by layer (issue #47). The design's own file is
    asked first, its ``default_oz`` included; layers it says nothing about
    come from the shared one.
    Without it ``copper_oz`` is null and ``copper_weight_source`` says why.
    An invalid file raises CaptureError (``load_copper_config``).
    """
    configs = copper_configs(folder)
    own = folder / COPPER_FILE
    shared = shared_dir(folder)
    # A shared file may name layers only some boards have: no warning for it.
    layers_cfg = next((cfg.get("layers") or {} for path, cfg in configs if path == own), {})
    known = {e["layer_name"] for e in stack.get("copper_stack", [])} | {
        str(e["layer_number"]) for e in stack.get("copper_stack", [])} | {
        e["user_name"] for e in stack.get("copper_stack", []) if e.get("user_name")}
    for name in layers_cfg:
        if name not in known:
            print(f"warning: {COPPER_FILE}: layer {name!r} is not a copper layer of "
                  f"this board (copper layers: {', '.join(sorted(known))})",
                  file=sys.stderr)
    used = []
    for entry in stack.get("copper_stack", []):
        entry["copper_oz"] = None
        for path, cfg in configs:
            oz = _copper_oz(cfg, entry)
            if oz is not None:
                entry["copper_oz"] = oz
                if path not in used:
                    used.append(path)
                break
    unset = [e["layer_name"] for e in stack.get("copper_stack", []) if e["copper_oz"] is None]
    for path, cfg in configs:
        stray = [k for k in cfg.get("layers") or {} if k not in known]
        if path != own and stray and unset:
            print(f"warning: {path}: no copper layer named {', '.join(map(repr, stray))} on "
                  f"this board, and no weight for {', '.join(unset)}", file=sys.stderr)
    names = {own: f"{COPPER_FILE} in the export folder"}
    sources = [names.get(path, f"exports/{SHARED}/{COPPER_FILE}")
               for path, _ in configs if path in used]
    if sources:
        stack["copper_weight_source"] = (
            " over ".join(sources) + " (designer-supplied)")
    elif configs:
        stack["copper_weight_source"] = (
            f"unknown: {COPPER_FILE} gives no weight for this board's copper layers")
    else:
        stack["copper_weight_source"] = (
            "unknown: the Fusion API does not expose layer copper thickness; "
            f"write {COPPER_FILE} in the export folder, "
            + (f"or exports/{SHARED}/{COPPER_FILE} for every design, " if shared else "")
            + 'e.g. {"default_oz": 1, "layers": {"Bottom": 2}}')
