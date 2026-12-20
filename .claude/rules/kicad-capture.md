---
paths:
  - "tools/kicad_capture.py"
  - "tools/kicad-export.py"
  - "tools/capture_common.py"
  - "tools/run_review.py"
  - "tools/review_proof.py"
  - "tools/gen_report.py"
  - "tests/test_kicad_*.py"
  - "docs/KiCad_Review_Guide.md"
---
# KiCad capture: working on it

## Command
```bash
python tools/kicad_capture.py all path/to/Project.kicad_pro [--no-board]
```
The KiCad counterpart of the Fusion capture (section "KiCad Capture" below). Needs `kicad-cli` (KiCad 9 / 10).

## KiCad Capture (`tools/kicad_capture.py`)

Writes the Fusion capture's contracts for a KiCad 9 / 10 project, into the same `exports/<design>/` with the same `run_history` archiving, from two sources: `tools/kicad-export.py`'s parser (`build_exports()`, loaded with importlib because of the hyphen) for the schematic and board JSON, and `kicad-cli` for the ERC, DRC (`--schematic-parity`), schematic / layer drawings (`sch export svg`, `pcb export svg --mode-single`, turned into PNG) and 3D PNGs (`pcb render`, KiCad 9+). Verified 2026-12-20 on KiCad 10.0.9 against a real project and KiCad's demo projects. Facts that are not obvious:

- **Everything is made in a temp folder before the previous run is archived and cleared**, so a failed `kicad-cli` call leaves the folder as it was. A bad `copper.json` stops it before anything runs.
- **`kicad-cli` reads the saved files only.** KiCad's lock files (`~<file>.lck`) say the project is open; the capture warns and records `open_in_kicad`, since unsaved edits can't be detected. Never pass `--save-board` or `--refill-zones` to `pcb drc`: the capture must not change the project.
- **Folder rule:** `run_history.safe_name(project)`, no editor-suffix stripping (one name for schematic and board; `Demo Board` must not become `Demo/`). `kicad-export.py` has its own copy of the rule.
- **File names keep the project's spaces** (`Motor Controller-thomson-export-sch.json`), unlike Fusion's (`run_history.file_name()`); the validator's `cites()` and the report's image links handle that.
- **Shared with the Fusion capture:** `tools/capture_common.py` holds the preview, `copper.json` and `CaptureError` code both captures use (moved out of `fusion_export.py`, which re-exports the names its tests use).
- **Schematic page order:** `sch export svg` names files after the sheet names (`<root>-<sheet>-<subsheet>.svg`), not pages. The default drawing sheet prints each sheet's page number (`Id: 23/15` is page 23 of 15 sheets: the designer's numbers, not an index); when every render shows a different one, that order is used, since KiCad renumbers repeated page numbers by rules of its own (verified on the `cm5_minima` and `vme-wren` demos). Otherwise (a custom drawing sheet) `sheet_pages()` reads the hierarchy's page numbers and says when they repeat.
- **Tested beyond one design:** every rule here was checked against KiCad's demo projects (the `demos/` folder of KiCad's source: 2 to 10 copper layers, reused sheets, 73-sheet hierarchies, renamed layers, boards without a stackup or schematic, files from a newer KiCad). Don't build on what one project happens to do.
- **Renders use KiCad's built-in theme** (`THEME = "_builtin_default"`), not the designer's editor theme. A board without a schematic runs DRC without `--schematic-parity` (`schematic_parity_checked: false`). Title-block `${VARS}` are filled from the project's `text_variables`. Files saved by a newer KiCad than `kicad-cli` (`generator_version`) are warned about, and named in any `kicad-cli` failure.
- **Copper weight** is the stackup's copper `thickness / 0.035 mm` (`copper_weight_source: "board stackup …"`), with `copper_oz_nominal` the fab weight it rounds to (KiCad's "0.5 oz" inner preset is 0.0152 mm = 0.43 oz). KiCad users are pointed to the stackup, never to `copper.json`. A layer without a thickness takes an entry in the export folder's own `copper.json` only if one exists (for reviewing a design you can't edit; by KiCad name or Board Setup name, `user_name`, never by number, since KiCad's B.Cu is number 2; the shared `exports/_shared/copper.json` is for Fusion and never read), else KiCad's own default 0.035 mm (`KICAD_DEFAULT_MM`, confirmed from the Gerber job file of a board without a stackup, inner layers too), marked `copper_oz_source: "kicad_default"` and `copper_weight_set_in_kicad: false`. Disagreement over 0.1 oz (`DISAGREE_OZ`) is warned about and the stackup wins. The rest of the stackup (dielectric sublayers after `addsublayer`, finish, board thickness) and the `.kicad_pro`'s `board.design_settings.rules` go into the stack export.
- **Renders are PNG, as Fusion's are:** kicad-cli draws SVG, `svg_to_png()` rasterizes it with PyMuPDF (a required dependency) at Fusion's resolutions (`--sch-dpi` 300, `--brd-dpi` 1200), and the SVG is not kept; previews come from the PNGs as for Fusion. Silk views are `--black-and-white` (KiCad's silk yellow is invisible on white). The image set matches Fusion's (no fab-layer view; adding one means adding it to both captures).
- **ERC / DRC** are converted to the Fusion export shape: `code` = KiCad's `type`, `type` from severity (`failure` / `warning`), unconnected items `airwire`, parity `consistency`, `excluded` → `state: "approved"`. Items carry their own layer names; there is no single `layer`.
- The document block has `tool: "kicad"`; `review_proof.py` gives `source: "kicad_capture"` for it, and the report header shows the title-block revision ("rev"), git commit and `open_in_kicad`.
- Some systems' fontconfig prints dozens of warnings on every `kicad-cli` call; `_quiet()` drops them from error messages.
- **Verbs:** as in `fusion_export`, only `images` and `all` render (and clear the old renders); `sch` / `brd` write JSON and checks only. `--no-board` and `--skip-images` go with `all` only. kicad-cli older than 9 is refused up front. `--kicad-cli` / `KICAD_CLI` wins, then PATH, then the standard install folders, where the highest version folder wins (by number: 10.0 after 9.0). Each call has a timeout (`--timeout`, `THOMSONLINT_KICAD_TIMEOUT`, default 600 s).
- **Folder rule change:** `kicad-export.py` used to turn only spaces into `_`; both tools now use `safe_name`, but keep using a folder made under the old rule when only that one exists (`export_folder`).
