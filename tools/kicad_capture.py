#!/usr/bin/env python3
"""ThomsonLint KiCad capture: everything a Fusion capture writes, for a KiCad 9 / 10 project.

Reads the project's saved files with ``tools/kicad-export.py``'s parser and
drives ``kicad-cli`` for what only KiCad can do: a fresh ERC and DRC, the
schematic and board renders, the 3D views. Writes the same contracts as
``tools/fusion_export.py`` into the same export folder, ``exports/<design>/``,
with the same run history (``tools/run_history.py``):

    <name>-thomson-export-sch.json     schematic (kicad-export.py's), with the nets
                                       from the schematic's own netlist
    <name>-thomson-export-erc.json     ERC, run by this capture
    <name>-thomson-export-brd.json     board (kicad-export.py's)
    <name>-thomson-export-stack.json   stackup from the board's own physical
                                       stackup: copper thickness and weight,
                                       dielectrics, finish, design rules
    <name>-thomson-export-drc.json     DRC (with schematic parity), run by this capture
    <name>-img-sch-p<n>.png            one per sheet, in page order (300 dpi)
    <name>-img-cu-L<n>-<layer>.png     each copper layer, top to bottom, with the outline (1200 dpi)
    <name>-img-silk-top/bot.png        silkscreen with the outline, black on white
    <name>-img-3d-top/bottom.png       3D renders (kicad-cli pcb render)
    preview/                           reviewer-sized PNGs of all of them

kicad-cli draws the schematic and layers as SVG; PyMuPDF turns each into a PNG
at the Fusion capture's resolution, and the SVG is not kept. Where kicad-cli
can (KiCad 10), the DRC and the copper renders refill the zones in memory
first (``--refill-zones``, ``--check-zones``; the board is never saved), so they
don't rest on fills saved before the last edit.

Usage:

    python tools/kicad_capture.py all path/to/Project.kicad_pro
    python tools/kicad_capture.py all                 # THOMSONLINT_KICAD_PROJECT, or the
                                                      # one .kicad_pro in the current folder
    python tools/kicad_capture.py all --no-board ...  # schematic review
    python tools/kicad_capture.py sch|brd|images ...  # one side's JSON and checks, or
                                                      # the renders only (as fusion_export)

``kicad-cli`` comes from ``--kicad-cli``, ``KICAD_CLI``, PATH or the standard
install folders, in that order. It reads the **saved** files: edits not saved
in an open KiCad are not captured (the capture says when KiCad has the project
open). Nothing here writes to the project. Each kicad-cli call may take
``--timeout`` seconds (``THOMSONLINT_KICAD_TIMEOUT``, default 600).
"""

from __future__ import annotations

import argparse
import contextlib
import glob
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from capture_common import COPPER_FILE, CaptureError, load_copper_config, make_previews
from run_history import (_repo_rel, clear_generated, keep_unclear, lookalikes, now_export_date,
                         safe_name, snapshot_run)

REPO = Path(__file__).resolve().parent.parent
ENV_CLI = "KICAD_CLI"
ENV_PROJECT = "THOMSONLINT_KICAD_PROJECT"
# 1 oz/ft² of copper is 34.8 µm; boards and fabs call 0.035 mm "1 oz", and
# KiCad's stackup presets use it, so that is the unit here.
MM_PER_OZ = 0.035
# The copper thickness KiCad uses for every layer of a board whose stackup was
# never set (checked with the Gerber job file of such a board, KiCad 10).
KICAD_DEFAULT_MM = 0.035
# Weights fabs sell, for ``copper_oz_nominal``: KiCad's presets write "0.5 oz"
# inner copper as 0.0152 mm (0.43 oz), which reads like a thin layer.
NOMINAL_OZ = (0.5, 1, 2, 3, 4)
NOMINAL_SLACK_OZ = 0.1      # within this of a nominal weight -> that weight
# A copper.json further than this from the stackup is warned about.
DISAGREE_OZ = 0.1
# kicad-cli JSON reports, SVG layer export and `pcb render` need KiCad 9.
MIN_KICAD_MAJOR = 9
ENV_TIMEOUT = "THOMSONLINT_KICAD_TIMEOUT"
# Seconds one kicad-cli call may take (a DRC or render of a big board is
# slow; a hung one must not hang an unattended review). THOMSONLINT_KICAD_TIMEOUT
# or --timeout change it.
DEFAULT_TIMEOUT_S = 600
# Renders use KiCad's built-in colours, not the designer's editor theme (a
# dark theme would give dark renders): every capture looks the same.
THEME = "_builtin_default"
# Render resolution, the Fusion capture's defaults (fusion_export --sch-dpi /
# --brd-dpi): a 1200-dpi board shows trace necks and slivers. --sch-dpi /
# --brd-dpi change them.
SCH_DPI = 300
BRD_DPI = 1200
# 3D views (kicad-cli pcb render): pixels, 4:3. A view of the whole board to
# place parts by, not to measure on, so a fixed size well past the 2000-px
# preview; --render-width / --render-height change it.
RENDER_SIZE = (2400, 1800)

# Where kicad-cli lives when it is not on PATH. Globs, newest version first.
CLI_CANDIDATES = {
    "darwin": ["/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli",
               "/Applications/KiCad*/KiCad.app/Contents/MacOS/kicad-cli"],
    "win32": [r"C:\Program Files\KiCad\*\bin\kicad-cli.exe",
              r"C:\Program Files (x86)\KiCad\*\bin\kicad-cli.exe"],
    # Linux is not a supported platform (Fusion), but CI's kicad job runs here.
    # A Flatpak or Snap KiCad has no kicad-cli file to find: use KICAD_CLI.
    "linux": ["/usr/bin/kicad-cli", "/usr/local/bin/kicad-cli"],
}

ARCHIVE_KINDS = {
    "sch": ("sch", "review"),
    "brd": ("brd", "review"),
    "images": ("images", "review"),
    "all": ("sch", "brd", "images", "review"),
}


def _load_kicad_export():
    """``tools/kicad-export.py`` (its name has a hyphen, so no plain import)."""
    path = Path(__file__).resolve().parent / "kicad-export.py"
    spec = importlib.util.spec_from_file_location("kicad_export", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


kx = _load_kicad_export()


def design_key(name: str) -> str:
    """Folder name for a design: the project's name made safe for a folder
    (``run_history.safe_name``, as in ``fusion_export.design_key``). Unlike a
    Fusion design, a KiCad project has one name for its schematic and board, so
    no editor suffix is taken off: "Demo Board" goes to ``Demo_Board/``."""
    return safe_name(name) or "design"


def export_folder(root: Path, name: str) -> Path:
    """``root/design_key(name)``, or the folder ``kicad-export.py`` made before
    it used that rule (spaces as "_", every other character kept), when only
    that one exists: a project such as "Board v1.2" keeps its history."""
    new = root / design_key(name)
    old = root / (name.replace(" ", "_") or "design")
    if old != new and old.is_dir() and not new.exists():
        print(f"note: using {old.name}/, the folder an earlier kicad-export.py made; "
              f"rename it to {new.name}/ to follow the current rule", file=sys.stderr)
        return old
    return new


# ---------------------------------------------------------------------------
# kicad-cli
# ---------------------------------------------------------------------------

def find_kicad_cli(explicit: str | None = None) -> str:
    """The kicad-cli to use: ``explicit``, ``$KICAD_CLI``, PATH, then the
    standard install folders. Raises CaptureError if there is none."""
    for given in (explicit, os.environ.get(ENV_CLI)):
        if given:
            found = given if Path(given).is_file() else shutil.which(given)
            if found:
                return found
            raise CaptureError(f"kicad-cli not found at {given}")
    on_path = shutil.which("kicad-cli")
    if on_path:
        return on_path
    plat = "linux" if sys.platform.startswith("linux") else sys.platform
    for pattern in CLI_CANDIDATES.get(plat, []):
        hits = sorted(glob.glob(pattern), key=_version_key, reverse=True)
        if hits:
            return hits[0]
    raise CaptureError(
        "kicad-cli not found. Install KiCad 9 or 10, or point --kicad-cli or "
        f"{ENV_CLI} at it (macOS: /Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli; "
        r"Windows: C:\Program Files\KiCad\<version>\bin\kicad-cli.exe).")


def _version_key(path: str) -> tuple:
    """Sort key for an install path by the version number in it: KiCad 10.0
    after 9.0 (as text, "9.0" sorts last)."""
    return tuple(int(n) for n in re.findall(r"\d+", path))


def _quiet(text: str) -> str:
    """kicad-cli output without the font-config noise some systems add."""
    return "\n".join(line for line in (text or "").splitlines()
                     if line.strip() and not line.startswith("Fontconfig "))


class KiCadCli:
    """Runs kicad-cli. ``runner`` is ``subprocess.run`` (tests pass a fake)."""

    def __init__(self, path: str, runner=subprocess.run, timeout: float = DEFAULT_TIMEOUT_S):
        self.path = path
        self.runner = runner
        self.timeout = timeout
        self._version = None
        self._options: dict[tuple[str, ...], str] = {}
        self.hint = ""          # added to every failure (e.g. files from a newer KiCad)

    def run(self, *args: str, what: str, with_stderr: bool = False) -> str:
        cmd = [self.path, *args]
        try:
            res = self.runner(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            raise CaptureError(f"kicad-cli took more than {self.timeout:g} s ({what}); "
                               f"raise --timeout or {ENV_TIMEOUT}") from exc
        except OSError as exc:
            raise CaptureError(f"could not run kicad-cli for {what}: {exc}") from exc
        if res.returncode != 0:
            detail = _quiet((res.stderr or "") + "\n" + (res.stdout or ""))
            raise CaptureError(f"kicad-cli failed ({what}, exit {res.returncode})"
                               + (f":\n{detail}" if detail else "") + self.hint)
        return (res.stdout or "") + ((res.stderr or "") if with_stderr else "")

    def has_option(self, option: str, *command: str) -> bool:
        """Whether ``kicad-cli <command>`` takes ``option``, from its --help
        (asked once per command): options come with KiCad versions, and a
        version number would have to be kept up to date by hand."""
        if command not in self._options:
            try:
                self._options[command] = self.run(*command, "--help", with_stderr=True,
                                                  what=f"{' '.join(command)} --help")
            except CaptureError:
                self._options[command] = ""
        return re.search(rf"(?<![\w-]){re.escape(option)}(?![\w-])",
                         self._options[command]) is not None

    def version(self) -> str:
        if self._version is None:
            self._version = _quiet(self.run("version", what="version")).strip() or "unknown"
        return self._version

    def major(self) -> int | None:
        m = re.match(r"(\d+)\.", self.version())
        return int(m.group(1)) if m else None

    def require_supported(self) -> None:
        """Stop with a clear message on a kicad-cli older than KiCad 9."""
        major = self.major()
        if major is not None and major < MIN_KICAD_MAJOR:
            raise CaptureError(f"kicad-cli {self.version()} ({self.path}) is too old: the "
                               f"capture needs KiCad {MIN_KICAD_MAJOR} or later. Point "
                               f"--kicad-cli or {ENV_CLI} at a newer one.")


# ---------------------------------------------------------------------------
# Project
# ---------------------------------------------------------------------------

def find_project(given: str | None) -> Path:
    """The ``.kicad_pro`` to capture: ``given`` (a file, or a folder holding
    one), else ``$THOMSONLINT_KICAD_PROJECT``, else the one in the current folder."""
    given = given or os.environ.get(ENV_PROJECT) or "."
    path = Path(given).expanduser()
    if path.is_dir():
        pros = sorted(path.glob("*.kicad_pro"))
        if len(pros) != 1:
            raise CaptureError(
                f"{path} holds {len(pros) or 'no'} .kicad_pro file(s)"
                + (f" ({', '.join(p.name for p in pros)})" if pros else "")
                + "; name the project file.")
        path = pros[0]
    if path.suffix != ".kicad_pro" or not path.is_file():
        raise CaptureError(f"not a KiCad project file: {path}")
    return path.resolve()


def _title_block(path: Path) -> dict:
    """title / date / rev / company of a .kicad_sch or .kicad_pcb, read from
    the head of the file (the title block comes before any big section)."""
    try:
        with open(path, encoding="utf-8") as f:
            head = f.read(64 * 1024)
    except OSError:
        return {}
    start = head.find("(title_block")
    if start < 0:
        return {}
    node = kx.parse_sexpr(_balanced(head, start))
    return {k: v for k in ("title", "date", "rev", "company")
            if isinstance(v := kx._get_scalar(node, k), str)}


def _balanced(text: str, start: int) -> str:
    """The S-expression that opens at ``text[start]`` (quotes respected)."""
    depth, i, quoted = 0, start, False
    while i < len(text):
        c = text[i]
        if quoted:
            if c == "\\":
                i += 1
            elif c == '"':
                quoted = False
        elif c == '"':
            quoted = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return text[start:i + 1]
        i += 1
    return text[start:]


def _numbers(text: str) -> tuple:
    return tuple(int(n) for n in re.findall(r"\d+", text or "")[:2])


def saved_by(path: Path) -> str | None:
    """The KiCad version that saved a .kicad_sch / .kicad_pcb (KiCad 8+ write
    ``generator_version``), or None."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            m = re.search(r'\(generator_version\s+"?([\d.]+)', f.read(4096))
    except OSError:
        return None
    return m.group(1) if m else None


def newer_files(files, cli: KiCadCli) -> list[str]:
    """Files saved by a newer KiCad than ``cli`` (major.minor), which it may
    not be able to read."""
    have = _numbers(cli.version())
    return [f"{f.name} (KiCad {v})" for f in files
            if f.is_file() and (v := saved_by(f)) and have and _numbers(v) > have]


def _expand_vars(text: str, pro: Path) -> str:
    """``${NAME}`` in a title block filled from the project's text variables
    (Schematic Setup > Text Variables); unknown ones are left as written."""
    if "${" not in text:
        return text
    try:
        variables = json.loads(pro.read_text(encoding="utf-8")).get("text_variables") or {}
    except (OSError, ValueError):
        variables = {}
    return re.sub(r"\$\{([^}]+)\}", lambda m: str(variables.get(m.group(1), m.group(0))), text)


def _git(cwd: Path, *args: str) -> str | None:
    try:
        res = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True,
                             timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def document_info(path: Path, cli: KiCadCli) -> dict:
    """What the report header shows about a source file: its name, the title
    block's revision, when it was saved, whether KiCad has it open (its edits
    there may not be saved), and its git commit when the project is in git."""
    if not path.is_file():
        return {"available": False, "reason": f"{path.name} not found"}
    st = path.stat()
    tb = {k: _expand_vars(v, path.with_suffix(".kicad_pro")) for k, v in _title_block(path).items()}
    info = {
        "available": True,
        "name": path.name,
        "tool": "kicad",
        "version": tb.get("rev") or None,
        "title": tb.get("title") or None,
        "saved_at": datetime.fromtimestamp(st.st_mtime, timezone.utc)
                            .strftime("%Y-%m-%dT%H:%M:%SZ"),
        # KiCad's lock file: the project is open, and kicad-cli reads only
        # what was saved. Whether anything is unsaved can't be told.
        "open_in_kicad": (path.parent / f"~{path.name}.lck").exists(),
        "kicad_cli_version": cli.version(),
    }
    commit = _git(path.parent, "log", "-1", "--format=%h", "--", path.name)
    if commit:
        info["git_commit"] = commit
        status = _git(path.parent, "status", "--porcelain", "--", path.name)
        info["git_uncommitted_changes"] = bool(status)
    return info


# ---------------------------------------------------------------------------
# Stackup
# ---------------------------------------------------------------------------

def _num(node, tag):
    v = kx._get_scalar(node, tag)
    try:
        return float(v) if v is not None else None
    except (TypeError, ValueError):
        return None


def parse_stackup(pcb_path: Path) -> dict:
    """The board's layer table, physical stackup and thickness, from the
    ``.kicad_pcb``. Returns {"layers": [(number, name, kind, user_name)],
    "stackup": [...], "thickness_mm", "copper_finish"}."""
    sexpr = kx.parse_sexpr(pcb_path.read_text(encoding="utf-8"))
    layers = []
    node = kx.find_one(sexpr, "layers")
    for child in node or []:
        if isinstance(child, list) and len(child) >= 3:
            layers.append((kx._to_int(child[0]), child[1], child[2],
                           child[3] if len(child) > 3 and isinstance(child[3], str) else None))
    general = kx.find_one(sexpr, "general")
    setup = kx.find_one(sexpr, "setup")
    stackup_node = kx.find_one(setup, "stackup") if setup else None
    stack, finish = [], None
    for child in stackup_node or []:
        if not isinstance(child, list) or not child:
            continue
        if child[0] == "copper_finish":
            finish = child[1] if len(child) > 1 else None
        if child[0] != "layer" or len(child) < 2:
            continue
        # A dielectric may have sublayers: "addsublayer" starts the next one.
        parts, cur = [], []
        for item in child[2:]:
            if item == "addsublayer":
                parts.append(cur)
                cur = []
            elif isinstance(item, list):
                cur.append(item)
        parts.append(cur)
        for i, part in enumerate(parts):
            entry = {"name": child[1] + (f" (sublayer {i + 1})" if len(parts) > 1 else ""),
                     "type": kx._get_scalar(["layer"] + part, "type")
                     or kx._get_scalar(child, "type")}
            node_ = ["layer"] + part
            for tag, key in (("thickness", "thickness_mm"), ("epsilon_r", "epsilon_r"),
                             ("loss_tangent", "loss_tangent")):
                val = _num(node_, tag)
                if val is not None:
                    entry[key] = val
            for tag in ("material", "color"):
                val = kx._get_scalar(node_, tag)
                if val is not None:
                    entry[tag] = val
            stack.append(entry)
    return {"layers": layers, "stackup": stack, "copper_finish": finish,
            "thickness_mm": _num(general, "thickness") if general else None}


def _design_rules(pro_path: Path) -> dict:
    """The board's minimum rules from the project file (Board Setup >
    Constraints), as KiCad stores them (mm)."""
    try:
        data = json.loads(pro_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    rules = ((data.get("board") or {}).get("design_settings") or {}).get("rules") or {}
    return {k: v for k, v in rules.items() if isinstance(v, (int, float, bool))}


def build_stack(pcb_path: Path, pro_path: Path, out: Path, name: str) -> dict:
    """``-thomson-export-stack.json`` for a KiCad board.

    Copper weight comes from the board's physical stackup (``copper_oz`` =
    thickness / 0.035 mm, and ``copper_oz_nominal``, the weight a fab sells
    that it rounds to): that is where a KiCad designer sets it. A layer without
    a thickness there takes an entry in the export folder's own ``copper.json``
    if there is one (for reviewing a design you can't edit; by layer name, and
    never the shared one, which is for Fusion), else KiCad's own default, 1 oz, marked
    ``copper_oz_source: "kicad_default"`` and ``copper_weight_set_in_kicad:
    false`` so the review can say it was never set. A ``copper.json`` that
    disagrees with the stackup gets a warning, and the stackup wins.
    """
    parsed = parse_stackup(pcb_path)
    copper_names = kx._copper_stack([{"name": n} for _, n, kind, _ in parsed["layers"]
                                     if kind in ("signal", "power", "mixed", "jumper")])
    numbers = {n: num for num, n, _, _ in parsed["layers"]}
    # The designer's own name for a layer ("GND"), which copper.json may use.
    users = {n: user for _, n, _, user in parsed["layers"] if user and user != n}
    thickness = {e["name"]: e.get("thickness_mm") for e in parsed["stackup"]
                 if e.get("type") == "copper"}
    copper_stack = []
    for i, lname in enumerate(copper_names):
        position = "top" if i == 0 else "bottom" if i == len(copper_names) - 1 else "inner"
        t = thickness.get(lname)
        copper_stack.append({
            "index": i, "position": position,
            "layer_number": numbers.get(lname), "layer_name": lname,
            **({"user_name": users[lname]} if lname in users else {}),
            "thickness_mm": t,
            "copper_oz": round(t / MM_PER_OZ, 2) if t else None,
            "copper_oz_nominal": nominal_oz(t / MM_PER_OZ) if t else None,
        })
    all_layers = [{"number": num, "name": n, "user_name": user,
                   "kind": kind, "used": True,
                   "is_copper": n in copper_names} for num, n, kind, user in parsed["layers"]]
    stack = {
        "thomsonlint_version": kx.VERSION,
        "export_date": now_export_date(),
        "mode": "stackup",
        "project": {"name": name, "variant": ""},
        "all_layers": all_layers,
        "copper_stack": copper_stack,
        "copper_layer_count": len(copper_stack),
        "board_thickness_mm": parsed["thickness_mm"],
        "copper_finish": parsed["copper_finish"],
        "stackup": parsed["stackup"],
        "design_rules": _design_rules(pro_path),
        "design_rule_note": ("From the board's physical stackup (Board Setup > "
                             "Physical Stackup) and the project's constraints; "
                             f"copper_oz is thickness_mm / {MM_PER_OZ}."),
    }
    from_stackup = {e["layer_name"]: e["copper_oz"] for e in copper_stack if e["copper_oz"]}
    # Only the design's own copper.json, and by layer name only: the shared
    # exports/_shared/copper.json is written for Fusion boards, whose layer
    # names and numbers mean other layers here (KiCad's B.Cu is number 2).
    own = load_copper_config(out) or {}     # a bad file stops the capture here
    layers = own.get("layers") or {}
    names = {e["layer_name"] for e in copper_stack} | {
        e["user_name"] for e in copper_stack if e.get("user_name")}
    for key in layers:
        if key not in names:
            print(f"warning: {out / COPPER_FILE}: {key!r} is not a copper layer of this "
                  f"board (KiCad names such as In1.Cu, or the names given in Board Setup: "
                  f"{', '.join(sorted(names))})", file=sys.stderr)

    def from_json(e):
        for key in (e["layer_name"], e.get("user_name")):
            if key and key in layers:
                return layers[key]
        return own.get("default_oz")

    for e in copper_stack:
        oz = from_json(e)
        if oz is not None and e["copper_oz"] and abs(oz - e["copper_oz"]) > DISAGREE_OZ:
            print(f"warning: {out / COPPER_FILE}: {e['layer_name']} is {oz} oz there but "
                  f"{e['copper_oz']} oz ({e['thickness_mm']} mm) in the board's "
                  "stackup, which this capture uses. Fix the stackup in KiCad, "
                  f"or delete the {COPPER_FILE} entry.", file=sys.stderr)
    source = f"board stackup ({pcb_path.name})"
    for e in copper_stack:
        e["copper_oz_source"] = "stackup" if e["copper_oz"] else None
    if copper_stack and len(from_stackup) == len(copper_stack):
        stack["copper_weight_source"] = source
        stack["copper_weight_set_in_kicad"] = True
        return stack
    parts = [f"{source} for {', '.join(from_stackup)}"] if from_stackup else []
    # Layers without a thickness: the design's copper.json, for a design the
    # reviewer can't edit; else what KiCad itself uses, flagged as never set.
    json_layers = []
    for e in copper_stack:
        oz = None if e["copper_oz_source"] else from_json(e)
        if oz is not None:
            e.update(copper_oz=oz, copper_oz_nominal=nominal_oz(oz), copper_oz_source="copper.json")
            json_layers.append(e["layer_name"])
    if json_layers:
        parts.append(f"{COPPER_FILE} in the export folder (designer-supplied) for "
                     + ", ".join(json_layers))
    for e in copper_stack:
        if e["layer_name"] in from_stackup:
            e["copper_oz"] = from_stackup[e["layer_name"]]
    unset = [e for e in copper_stack if not e["copper_oz_source"]]
    for e in unset:
        e.update(thickness_mm=KICAD_DEFAULT_MM, copper_oz=round(KICAD_DEFAULT_MM / MM_PER_OZ, 2),
                 copper_oz_nominal=nominal_oz(KICAD_DEFAULT_MM / MM_PER_OZ),
                 copper_oz_source="kicad_default")
    if unset:
        names = ", ".join(e["layer_name"] for e in unset)
        parts.append(f"KiCad's default {KICAD_DEFAULT_MM} mm (1 oz) for {names}: no copper "
                     "thickness is set in the board's physical stackup (Board Setup > "
                     "Physical Stackup), so the fab weight is not known")
        print(f"note: no copper thickness set for {names} in {pcb_path.name}; using KiCad's "
              f"default {KICAD_DEFAULT_MM} mm (1 oz). Set the real one in Board Setup > "
              "Physical Stackup.", file=sys.stderr)
    stack["copper_weight_source"] = "; ".join(parts)
    stack["copper_weight_set_in_kicad"] = False
    return stack


def nominal_oz(oz: float) -> float | None:
    """The copper weight a fab sells that ``oz`` is meant to be (0.43 -> 0.5),
    or None when it is near none of them."""
    best = min(NOMINAL_OZ, key=lambda n: abs(n - oz))
    return best if abs(best - oz) <= NOMINAL_SLACK_OZ else None


# ---------------------------------------------------------------------------
# ERC / DRC
# ---------------------------------------------------------------------------

_UNIT_MM = {"mm": 1.0, "in": 25.4, "mils": 0.0254, "mil": 0.0254}


def _violation(v: dict, scale: float, kind: str | None = None, sheet: str | None = None) -> dict:
    items = v.get("items") or []
    pos = (items[0].get("pos") if items else None) or {}
    severity = v.get("severity", "")
    row = {
        "code": v.get("type", ""),
        "description": v.get("description", ""),
        "type": kind or {"error": "failure", "warning": "warning"}.get(severity, severity),
        "severity": severity,
        "state": "approved" if v.get("excluded") else "active",
        "x_mm": round(float(pos.get("x", 0.0)) * scale, 4),
        "y_mm": round(float(pos.get("y", 0.0)) * scale, 4),
        "details": [i.get("description", "") for i in items if i.get("description")],
        "items": [{"description": i.get("description", ""),
                   "x_mm": round(float((i.get("pos") or {}).get("x", 0.0)) * scale, 4),
                   "y_mm": round(float((i.get("pos") or {}).get("y", 0.0)) * scale, 4),
                   "uuid": i.get("uuid", "")} for i in items],
    }
    # The layers are in each item's description ("Via [GND] on F.Cu - B.Cu");
    # a violation between two items has no one layer.
    if sheet is not None:
        row["sheet"] = sheet
    if v.get("comment"):
        row["comment"] = v["comment"]
    return row


def _check_doc(report: dict, source: str, errors: list[dict]) -> dict:
    now = now_export_date()
    return {
        "version": kx.VERSION,
        "export_date": now,
        "generated": now,   # Fusion's pre-#25 name of export_date, for the same readers
        "source": source,
        "ran_at_capture": True,
        "results_current": True,
        "kicad_version": report.get("kicad_version"),
        "ignored_checks": [c.get("key") for c in report.get("ignored_checks") or []],
        "error_count": len(errors),
        "active_count": sum(e["state"] == "active" for e in errors),
        "errors": errors,
    }


def erc_doc(report: dict) -> dict:
    """kicad-cli's ERC JSON in the shape of Fusion's ``-thomson-export-erc.json``."""
    scale = _UNIT_MM.get(report.get("coordinate_units", "mm"), 1.0)
    errors = [_violation(v, scale, sheet=s.get("path"))
              for s in report.get("sheets") or [] for v in s.get("violations") or []]
    return _check_doc(report, "kicad-cli sch erc (run by this capture)", errors)


def drc_doc(report: dict, parity: bool = True, zones_refilled: bool = True) -> dict:
    """kicad-cli's DRC JSON in the shape of Fusion's ``-thomson-export-drc.json``:
    violations, unconnected items (``type: airwire``) and schematic parity
    (``type: consistency``). ``zones_refilled`` is False when kicad-cli could
    not refill the zones first: errors around a zone may then come from fills
    saved before the last edit."""
    scale = _UNIT_MM.get(report.get("coordinate_units", "mm"), 1.0)
    errors = ([_violation(v, scale) for v in report.get("violations") or []]
              + [_violation(v, scale, "airwire") for v in report.get("unconnected_items") or []]
              + [_violation(v, scale, "consistency") for v in report.get("schematic_parity") or []])
    doc = _check_doc(report, "kicad-cli pcb drc" + (" --schematic-parity" if parity else "")
                     + " (run by this capture)", errors)
    doc["airwire_count"] = sum(e["type"] == "airwire" for e in errors)
    # False for a board without a schematic: no parity items means not checked.
    doc["schematic_parity_checked"] = parity
    doc["zones_refilled"] = zones_refilled
    return doc


def check_summary(label: str, doc: dict) -> tuple[str, str | None]:
    """One line with the counts and, as ``fusion_export.check_summary`` does,
    a warning when anything is neither fixed nor excluded. A warning, never a
    stop: the review looks at them."""
    active = [e for e in doc["errors"] if e["state"] == "active"]
    approved = doc["error_count"] - len(active)
    failures = sum(e["severity"] == "error" for e in active)
    air = sum(e["type"] == "airwire" for e in active)
    airwires = f", {air} unconnected" if air else ""
    line = (f"{label}: {len(active)} active ({failures} error(s){airwires}), "
            f"{approved} excluded in KiCad; run by this capture")
    if not active:
        return line, None
    return line, (f"WARNING: {label} has {len(active)} unexcluded item(s) ({failures} "
                  f"error(s){airwires}); fix or exclude them in KiCad. Continuing.")


def report_checks(label: str, doc: dict) -> None:
    line, warning = check_summary(label, doc)
    print(line, flush=True)
    if warning:
        print(warning, file=sys.stderr)


def refills_zones(cli: KiCadCli) -> bool:
    """Whether this kicad-cli can refill the zones for the DRC and the copper
    renders. Both refill in memory only: the board is saved only with
    ``--save-board``, which is never passed (verified on KiCad 10.0.9: the
    project's files are byte-identical after a capture). KiCad 9 has neither."""
    return (cli.has_option("--refill-zones", "pcb", "drc")
            and cli.has_option("--check-zones", "pcb", "export", "svg"))


def run_check(cli: KiCadCli, kind: str, source: Path, tmp: Path,
              refill: bool = False) -> dict:
    report = tmp / f"{kind}.json"
    if kind == "erc":
        cli.run("sch", "erc", "--format", "json", "--severity-all", "--units", "mm",
                "-o", str(report), str(source), what="ERC")
    else:
        # Parity needs the schematic; a board-only project has none to compare.
        parity = ["--schematic-parity"] if source.with_suffix(".kicad_sch").is_file() else []
        cli.run("pcb", "drc", "--format", "json", "--severity-all", "--units", "mm",
                *parity, *(["--refill-zones"] if refill else []),
                "-o", str(report), str(source), what="DRC")
    try:
        return json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:    # ValueError: bad JSON or UTF-8
        raise CaptureError(f"kicad-cli wrote no readable {kind.upper()} report: {exc}") from exc


# ---------------------------------------------------------------------------
# Schematic nets
# ---------------------------------------------------------------------------

def parse_netlist(xml_text: str) -> dict:
    """KiCad's XML netlist (``sch export netlist --format kicadxml``) as
    ``kicad-export.py``'s ``build_schematic_json`` takes nets:
    ``{'nets': {code: name}, 'net_pins': {code: [(ref, pin, lib_id, direction)]}}``.
    The direction is the pin's electrical type (``input``, ``power_in`` …;
    ``+no_connect`` marks a pin with a no-connect flag)."""
    root = ET.fromstring(xml_text)
    libs = {}
    for comp in root.iter("comp"):
        src = comp.find("libsource")
        if src is not None and src.get("lib") and src.get("part"):
            libs[comp.get("ref")] = f"{src.get('lib')}:{src.get('part')}"
    nets, net_pins = {}, {}
    for i, net in enumerate(root.iter("net"), 1):
        code = kx._to_int(net.get("code")) or i
        nets[code] = net.get("name") or ""
        net_pins[code] = [
            (n.get("ref"), n.get("pin"), libs.get(n.get("ref"), ""),
             kx.PIN_DIR_MAP.get((n.get("pintype") or "").split("+")[0], "UNK"))
            for n in net.iter("node")]
    return {"nets": nets, "net_pins": net_pins}


def schematic_nets(cli: KiCadCli, sch: Path) -> dict:
    """The schematic's own nets, from kicad-cli's netlist: what the schematic
    says, whatever state the board is in (unrouted, out of date, missing)."""
    with tempfile.TemporaryDirectory(prefix="thomsonlint-kicad-net-") as tmpname:
        out = Path(tmpname) / "netlist.xml"
        cli.run("sch", "export", "netlist", "--format", "kicadxml", "-o", str(out), str(sch),
                what="schematic netlist")
        try:
            return parse_netlist(out.read_text(encoding="utf-8"))
        except (OSError, ValueError, ET.ParseError) as exc:
            raise CaptureError(f"kicad-cli wrote no readable netlist: {exc}") from exc


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

def _sheet_prop(node, *names):
    for prop in kx.find_all(node, "property"):
        if len(prop) > 2 and prop[1] in names:
            return prop[2]
    return None


def _natural(page: str) -> tuple:
    """Page numbers in KiCad's order: "10" after "9", "2a" after "2"."""
    return tuple((0, int(s), "") if s.isdigit() else (1, 0, s.lower())
                 for s in re.findall(r"\d+|\D+", page or ""))


def sheet_pages(sch: Path) -> list[tuple[str, tuple[str, ...]]]:
    """Every sheet of the hierarchy as (page number, sheet names from the
    root), in page order. Page numbers are what the designer set (Page
    Settings or the hierarchy navigator), held in each sheet symbol's
    ``instances``; a sheet used twice has a page per use. Raises ValueError
    when the hierarchy can't be read."""
    def parse(path: Path):
        return kx.parse_sexpr(path.read_text(encoding="utf-8"))

    root = parse(sch)
    root_page = "1"
    for path_node in kx.find_all(kx.find_one(root, "sheet_instances") or [], "path"):
        if len(path_node) > 1 and path_node[1] == "/":
            root_page = kx._get_scalar(path_node, "page") or root_page
    pages = [(root_page, ())]
    seen = set()

    def walk(node, folder: Path, uuid_path: str, names: tuple):
        for sheet in kx.find_all(node, "sheet"):
            name = _sheet_prop(sheet, "Sheetname", "Sheet name") or ""
            fname = _sheet_prop(sheet, "Sheetfile", "Sheet file") or ""
            uuid = kx._get_scalar(sheet, "uuid") or ""
            page = None
            for proj in kx.find_all(kx.find_one(sheet, "instances") or [], "project"):
                for path_node in kx.find_all(proj, "path"):
                    if len(path_node) > 1 and path_node[1] == uuid_path:
                        page = page or kx._get_scalar(path_node, "page")
            child_path = f"{uuid_path}/{uuid}"
            pages.append((page or "", names + (name,)))
            child = next((c for c in (folder / fname, sch.parent / fname) if c.is_file()), None)
            if child is None or child_path in seen:
                continue
            seen.add(child_path)
            walk(parse(child), child.parent, child_path, names + (name,))

    walk(root, sch.parent, "/" + (kx._get_scalar(root, "uuid") or ""), ())
    order = sorted(range(len(pages)), key=lambda i: (pages[i][0] == "", _natural(pages[i][0]), i))
    return [pages[i] for i in order]


def _file_key(text: str) -> str:
    return re.sub(r"[^0-9a-z]+", "_", text.lower())


def _page_id(svg: Path) -> str | None:
    """The page number the default drawing sheet prints on a sheet ("Id: 23/15":
    page 23 of 15 sheets; page numbers are the designer's, after KiCad has
    renumbered repeated ones), or None: a custom drawing sheet may not show it."""
    try:
        m = re.search(r"Id: ([^/<\s]+)/\d+", svg.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    return m.group(1) if m else None


def _hierarchy_order(sch: Path, svgs: list[Path]) -> list[Path]:
    try:
        hierarchy = sheet_pages(sch)
    except (OSError, ValueError, IndexError) as exc:
        print(f"note: could not read the sheet hierarchy ({exc}); schematic renders "
              "are in name order", file=sys.stderr)
        return sorted(svgs, key=lambda p: p.name)
    pages = [page for page, _ in hierarchy]
    if "" in pages or len(set(pages)) != len(pages):
        print("note: the schematic has repeated or missing page numbers, which KiCad "
              "renumbers; the renders' page order may differ from KiCad's", file=sys.stderr)
    by_key = {_file_key(p.stem): p for p in svgs}
    order = [svg for _, names in hierarchy
             if (svg := by_key.pop(_file_key("-".join((sch.stem,) + names)), None))]
    if by_key:
        print(f"note: {len(by_key)} schematic render(s) match no sheet of the hierarchy; "
              "they follow the others", file=sys.stderr)
    return order + sorted(by_key.values(), key=lambda p: p.name)


def svg_to_png(src: Path, dst: Path, dpi: int) -> None:
    """A full-size PNG of one of kicad-cli's SVGs (PyMuPDF): the renders are
    PNG, as Fusion's are, so the reviewer, the report and the previews handle
    one kind of image. The SVG itself is not kept."""
    import pymupdf      # requirements.txt; imported here so the JSON-only verbs don't need it
    try:
        # From memory: opened by path, PyMuPDF holds a broken file open for as
        # long as the exception lives, and on Windows the temporary folder
        # then can't be removed ("WinError 32" instead of this message).
        with pymupdf.open(stream=src.read_bytes(), filetype="svg") as doc:
            doc[0].get_pixmap(dpi=dpi, alpha=False).save(dst)
    except Exception as exc:    # PyMuPDF raises its own types; MemoryError on a huge board
        raise CaptureError(f"could not turn {src.name} into a PNG at {dpi} dpi: {exc}; "
                           "try a lower --sch-dpi / --brd-dpi") from exc


def images_schematic(cli: KiCadCli, sch: Path, name: str, tmp: Path,
                     dpi: int = SCH_DPI) -> list[Path]:
    """One PNG per sheet, named ``-img-sch-p<n>.png`` in page order.

    KiCad's own numbering wins: the default drawing sheet prints each sheet's
    page number ("Id: 3/8"), after KiCad has renumbered repeated ones. When the renders don't all show it (a custom drawing sheet), the
    order comes from the hierarchy's page numbers (``sheet_pages``), matching
    kicad-cli's file names (``<root>-<sheet>-<subsheet>.svg``); SVGs that
    match no sheet follow, by name."""
    raw = tmp / "sch"
    raw.mkdir()
    cli.run("sch", "export", "svg", "--theme", THEME, "-o", str(raw), str(sch),
            what="schematic SVG export")
    svgs = sorted(raw.glob("*.svg"))
    ids = {p: _page_id(p) for p in svgs}
    if all(ids.values()) and len(set(ids.values())) == len(svgs):
        order = sorted(svgs, key=lambda p: _natural(ids[p]))
    else:
        order = _hierarchy_order(sch, svgs)
    made = []
    for i, src in enumerate(order, 1):
        dst = tmp / f"{name}-img-sch-p{i}.png"
        svg_to_png(src, dst, dpi)
        made.append(dst)
    return made


def board_plan(copper: list[str]) -> list[tuple[str, list[str], list[str]]]:
    """(file suffix, layers, extra options) for each board image. Copper layers
    are numbered by their place in the stack, top first (Fusion's are by layer
    number), in KiCad's built-in colours (``THEME``). The silkscreen views are
    black on white (KiCad's silk yellow is barely visible on white), without
    drill holes, which black-and-white would fill like ink. The same
    set as the Fusion capture: no fab-layer view, which would need adding to
    both."""
    plan = [(f"-img-cu-L{i}-{safe_name(layer)}.png", [layer, "Edge.Cuts"], [])
            for i, layer in enumerate(copper, 1)]
    silk = ["--black-and-white", "--drill-shape-opt", "0"]
    plan += [("-img-silk-top.png", ["F.Silkscreen", "Edge.Cuts"], silk),
             ("-img-silk-bot.png", ["B.Silkscreen", "Edge.Cuts"], silk)]
    return plan


def images_board(cli: KiCadCli, pcb: Path, name: str, copper: list[str], tmp: Path,
                 render_size: tuple[int, int], dpi: int = BRD_DPI,
                 refill: bool = False) -> list[Path]:
    """``refill``: refill the zones in memory first (``--check-zones``)."""
    made = []
    for suffix, layers, extra in board_plan(copper):
        dst = tmp / f"{name}{suffix}"
        svg = dst.with_suffix(".svg")
        cli.run("pcb", "export", "svg", "--mode-single", "--layers", ",".join(layers),
                "--page-size-mode", "2", "--exclude-drawing-sheet", "--theme", THEME, *extra,
                *(["--check-zones"] if refill else []),
                "-o", str(svg), str(pcb), what=f"board SVG export of {', '.join(layers)}")
        svg_to_png(svg, dst, dpi)
        svg.unlink()
        made.append(dst)
    for side, label in (("top", "top"), ("bottom", "bottom")):
        dst = tmp / f"{name}-img-3d-{label}.png"
        try:
            cli.run("pcb", "render", "--side", side, "--width", str(render_size[0]),
                    "--height", str(render_size[1]), "--background", "opaque",
                    "-o", str(dst), str(pcb), what=f"3D render ({side})")
        except CaptureError as exc:     # a render is a nicety, not the review's basis
            print(f"warning: no 3D {side} view: {exc}", file=sys.stderr)
            continue
        made.append(dst)
    return made


# ---------------------------------------------------------------------------
# Capture
# ---------------------------------------------------------------------------

def _write_json(doc: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2, ensure_ascii=False)
        f.write("\n")


def capture(args: argparse.Namespace, cli: KiCadCli) -> Path:
    """Make every file of the run in a temporary folder, then archive and
    clear the previous run and move the new one in: a failed capture leaves
    the previous run as it was. Returns the export folder."""
    pro = find_project(args.project)
    name = pro.stem
    sch = pro.with_suffix(".kicad_sch")
    pcb = pro.with_suffix(".kicad_pcb")
    want_sch = args.verb in ("sch", "all", "images")
    want_brd = args.verb in ("brd", "all", "images") and not args.no_board
    if not sch.is_file() and not pcb.is_file():
        raise CaptureError(f"{pro.name}: no {sch.name} or {pcb.name} beside it")
    if args.verb == "brd" and not pcb.is_file():
        raise CaptureError(f"{pro.name} has no board ({pcb.name}); nothing to capture")
    if args.out:
        out = Path(args.out)
        key = args.design or design_key(name)
    elif args.design:
        key = args.design
        out = Path(args.exports_root) / key
    else:
        out = export_folder(Path(args.exports_root), name)
        key = out.name
    print(f"KiCad project: {pro}")
    print(f"kicad-cli {cli.version()} ({cli.path})", flush=True)   # above any warning
    cli.require_supported()
    newer = newer_files((sch, pcb), cli)
    if newer:
        cli.hint = (f"\n{', '.join(newer)} saved by a newer KiCad than kicad-cli "
                    f"{cli.version()}; install that KiCad (or point --kicad-cli at it).")
        print(f"warning: {', '.join(newer)} saved by a newer KiCad than kicad-cli "
              f"{cli.version()}; it may not be able to read them.", file=sys.stderr)
    if any((pro.parent / f"~{f.name}.lck").exists() for f in (sch, pcb, pro)):
        print("note: KiCad has this project open. kicad-cli reads the saved files, so "
              "edits not saved there are not in this capture.", file=sys.stderr)

    # The schematic's nets come from its own netlist, not the board's (#53).
    sch_nets = (schematic_nets(cli, sch)
                if want_sch and args.verb != "images" and sch.is_file() else None)
    print(f"Reading {name} ...", flush=True)
    with contextlib.redirect_stderr(io.StringIO()):    # the parser's progress lines
        built = kx.build_exports(str(pro), log=io.StringIO(), sch_nets=sch_nets)
    has_board = built["brd"] is not None
    if want_brd and not has_board:
        print("design has no board — board pass skipped (no board JSON, stackup, "
              "DRC or board images)")
        want_brd = False

    # Only when the DRC or the copper renders will run.
    zones_used = want_brd and (
        (args.verb != "images" and not args.skip_checks)
        or (args.verb in ("images", "all") and not args.skip_images))
    refill = zones_used and refills_zones(cli)
    if zones_used and not refill:
        print(f"note: kicad-cli {cli.version()} has no --refill-zones / --check-zones, so "
              "the DRC and the copper renders use the zone fills last saved in KiCad. "
              "Refill them there (B) and save before capturing, or use a newer KiCad.",
              file=sys.stderr)

    out.mkdir(parents=True, exist_ok=True)
    # Before anything is made: a bad copper.json stops the capture here.
    stack = build_stack(pcb, pro, out, name) if want_brd else None
    with tempfile.TemporaryDirectory(prefix="thomsonlint-kicad-") as tmpname:
        tmp = Path(tmpname)
        files: list[tuple[Path, object]] = []     # (name in out, doc or source file)
        images: list[Path] = []
        if want_sch and args.verb != "images" and built["sch"] is not None:
            doc = built["sch"]
            doc["export_date"] = now_export_date()
            doc["project"]["document"] = document_info(sch, cli)
            files.append((Path(f"{name}-thomson-export-sch.json"), doc))
            if not args.skip_checks:
                erc = erc_doc(run_check(cli, "erc", sch, tmp))
                files.append((Path(f"{name}-thomson-export-erc.json"), erc))
                report_checks("ERC", erc)
        if want_brd and args.verb != "images":
            doc = built["brd"]
            doc["export_date"] = now_export_date()
            doc["document"] = document_info(pcb, cli)
            files += [(Path(f"{name}-thomson-export-brd.json"), doc),
                      (Path(f"{name}-thomson-export-stack.json"), stack)]
            if not args.skip_checks:
                drc = drc_doc(run_check(cli, "drc", pcb, tmp, refill=refill),
                              parity=sch.is_file(), zones_refilled=refill)
                files.append((Path(f"{name}-thomson-export-drc.json"), drc))
                report_checks("DRC", drc)
        # Renders only with 'images' and 'all', as in fusion_export: those verbs
        # also clear the previous run's renders, so a deleted sheet or layer
        # can't leave its old render behind.
        if args.verb in ("images", "all") and not args.skip_images:
            if want_sch and sch.is_file():
                images += images_schematic(cli, sch, name, tmp, args.sch_dpi)
            if want_brd:
                copper = [e["layer_name"] for e in stack["copper_stack"]]
                images += images_board(cli, pcb, name, copper, tmp,
                                       (args.render_width, args.render_height), args.brd_dpi,
                                       refill=refill)

        # Everything is made: now replace the previous run.
        writes = f"{name}-thomson-export-{'sch' if sch.is_file() else 'brd'}.json"
        others = lookalikes(out, key, writes)
        if others:
            print(f"warning: {_repo_rel(out) or out} also holds exports of "
                  f"{', '.join(sorted(others))}, which has the same folder name as this "
                  "design (or is its name from before it was renamed). They are left as "
                  "they are; move them to a folder of their own.", file=sys.stderr)
            unclear = keep_unclear(out, key, writes)
            if unclear:
                print("note: the findings and report in the folder may be either design's: "
                      f"copied to {_repo_rel(unclear) or unclear}, not cleared.",
                      file=sys.stderr)
        kinds = ARCHIVE_KINDS[args.verb]
        if args.skip_images:
            kinds = tuple(k for k in kinds if k != "images")
        kept = snapshot_run(out, key, require_exports=False, writes=writes)
        cleared = clear_generated(out, key, kinds, writes)
        if kept and cleared:
            print(f"previous run kept in {_repo_rel(Path(kept).resolve()) or kept}; cleared "
                  f"{len(cleared)} of its file(s) from the export folder")
        for rel, doc in files:
            _write_json(doc, out / rel)
            print(f"exported {out / rel}")
        moved = []
        for src in images:
            dst = out / src.name
            shutil.move(str(src), dst)
            print(f"image {dst} ({dst.stat().st_size} bytes)")
            moved.append(dst)
    if moved:
        previews = make_previews(moved, out)
        if previews:
            print(f"exported {len(previews)} preview image(s) to {out / 'preview'}")
    if args.no_board:
        print("board pass skipped (--no-board)")
    kept = snapshot_run(out, key, writes=writes)
    if kept:
        print(f"copied this run to {_repo_rel(Path(kept).resolve()) or kept}")
    return out


def build_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("verb", choices=["sch", "brd", "images", "all"])
    p.add_argument("project", nargs="?", default=None,
                   help=f"the .kicad_pro, or a folder holding one (default: ${ENV_PROJECT}, "
                        "else the one in the current folder)")
    p.add_argument("--kicad-cli", default=None,
                   help=f"kicad-cli to use (default: ${ENV_CLI}, PATH, then the "
                        "standard install folders)")
    p.add_argument("--out", default=None,
                   help="directory for the exports and images (default: exports/<design>/)")
    p.add_argument("--design", default=None,
                   help="export folder name under exports/ (default: the project's name)")
    p.add_argument("--skip-images", action="store_true", help="JSON only")
    p.add_argument("--skip-checks", action="store_true",
                   help="no ERC / DRC (they run by default: kicad-cli changes nothing)")
    p.add_argument("--no-board", action="store_true",
                   help="'all' verb: schematic only, for a schematic review "
                        "(the previous board files are archived and cleared)")
    p.add_argument("--render-width", type=int, default=RENDER_SIZE[0],
                   help=f"3D render width in pixels (default {RENDER_SIZE[0]})")
    p.add_argument("--render-height", type=int, default=RENDER_SIZE[1],
                   help=f"3D render height in pixels (default {RENDER_SIZE[1]})")
    p.add_argument("--sch-dpi", type=int, default=SCH_DPI,
                   help=f"schematic render resolution (default {SCH_DPI}, as fusion_export)")
    p.add_argument("--brd-dpi", type=int, default=BRD_DPI,
                   help=f"board layer render resolution (default {BRD_DPI}, as fusion_export)")
    p.add_argument("--timeout", type=float,
                   default=float(os.environ.get(ENV_TIMEOUT) or DEFAULT_TIMEOUT_S),
                   help=f"seconds one kicad-cli call may take (default: ${ENV_TIMEOUT}, "
                        f"else {DEFAULT_TIMEOUT_S})")
    args = p.parse_args(argv)
    if args.no_board and args.verb != "all":
        p.error("--no-board goes with the 'all' verb (a schematic capture)")
    if args.skip_images and args.verb != "all":
        p.error("--skip-images goes with the 'all' verb ('sch' and 'brd' render nothing)")
    args.exports_root = str(REPO / "exports")
    return args


def run(args: argparse.Namespace, runner=subprocess.run) -> int:
    """Run a capture from ``build_args``. On success ``args._resolved_out`` is
    the export folder it wrote (``run_review.py`` reviews that folder)."""
    try:
        cli = KiCadCli(find_kicad_cli(args.kicad_cli), runner, args.timeout)
        args._resolved_out = capture(args, cli)
    except CaptureError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:      # e.g. a file that could not be written or moved
        print(f"error: the KiCad capture could not write its files: {exc}", file=sys.stderr)
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    return run(build_args(argv))


if __name__ == "__main__":
    raise SystemExit(main())
