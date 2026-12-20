# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

ThomsonLint is a knowledge and rule framework for AI-assisted hardware design review. It provides structured, machine-readable resources that enable AI models to analyze and identify potential issues in hardware designs (schematics and PCB layouts). The tested driver is Claude Code; a single-file-upload bundle exists for web AIs (e.g., Gemini, Claude.ai, ChatGPT) but that workflow has not been validated.

The framework is named after J.J. Thomson, discoverer of the electron, reflecting its goal of uncovering fundamental issues in hardware designs.

## Core Components

- **`ontology/ontology.json`** - Machine-readable JSON defining rules, domains, severity levels, and failure modes for hardware design review
- **`examples/examples.json`** - Practical examples (good and bad) that map to ontology rules, used for training/testing AI understanding
- **`docs/AI_Hardware_Design_Review_KnowledgeBase.md`** - Human-readable explanations and context for the ontology rules
- **`docs/Multi_Agent_Reasoning_Spec.md`** - Specification for multi-agent architecture (Power/SMPS, High-Speed SI, Analog, EMC/ESD, Thermal/Mechanical agents)

## Commands

The tools run natively on Windows (PowerShell) and macOS with identical commands — Python 3.10+, a venv at `.venv`, `python -m pip install -r requirements.txt` (README "Prerequisites"). WSL2 is a legacy fallback (README §7 "Running under WSL2 (legacy)"; the `wsl-final` tag is the last WSL-only version). `gen_context.sh` remains for bash users; the Python port below is the primary path.

### Validate JSON files
```bash
python -m pip install -r requirements.txt  # if not installed
python validate_json.py
```
Exits non-zero if any file fails validation. Prints one `Validating <file>: SUCCESS|FAILURE` line per file. `--only <findings.json>...` checks the ontology, the examples and just those findings files (what `run_review.py` uses), instead of every design's under `exports/` plus the sample.

### Generate review instructions file
```bash
python tools/gen_context.py -o review_instructions.txt
```
Byte-identical to `./gen_context.sh > review_instructions.txt`. Use `-o`, not `>`, in Windows PowerShell 5.1 (its redirection writes UTF-16).

### KiCad capture
```bash
python tools/kicad_capture.py all path/to/Project.kicad_pro [--no-board]
```
The KiCad counterpart of the Fusion capture (section "KiCad Capture" below). Needs `kicad-cli` (KiCad 9 / 10).

### Non-interactive review pipeline
```bash
python tools/run_review.py [--no-capture] [--kicad <project.kicad_pro>] [project]
```
Captures the design open in Fusion first (`fusion_bridge.main(["ping"])`, then `fusion_export.run`, in-process) and reviews the folder that capture wrote; stops before calling `claude` if Fusion does not answer, and errors if a named project is not the one open (issues #34, #35). `--kicad` / `THOMSONLINT_KICAD_PROJECT` captures that KiCad project with `kicad_capture` instead of Fusion. `--no-capture` / `THOMSONLINT_NO_CAPTURE=1` reviews existing exports instead. Needs `claude` on PATH; validate/report steps run under the same interpreter. If `claude` stops early, `stop_reason()` prints why from the envelope (issue #48); login and API errors come with `subtype: "success"`, so read `is_error` and `terminal_reason` too. `resolve_model()` asks the CLI what a model alias stands for with the Agent SDK's `initialize` request, which holds no prompt and costs nothing; if that fails, the models in `modelUsage` are printed after the run. Findings that can't be used (no whole JSON, or not the schema's) are set aside as `<project>-findings.json.rejected`, and those that were in the folder before are put back (a capture has already moved them to `history/`); `tests/staging.py` holds the table of failures this is tested with.

### Validate findings coverage (mandatory before report)
```bash
python tools/validate_findings.py exports/<design>/<project_name>-findings.json
```
Mechanical coverage gate. Schema-validates the findings file, lists every PDF / schematic / board export directly in the findings file's directory (subfolders such as `history/` and `preview/` are ignored), and every shared datasheet (`exports/_shared/datasheets/`) for a part the design places, that is not cited in any `evidence[].source`, and reports issues missing required fields. It also rejects issues about a datasheet file and issues claiming a fuse rating or part number is missing when the part's attributes hold it (#43, #44, #46). Exit code is non-zero if uncited inputs, missing fields or such issues are present; `run_review.py` runs it again after the reviewer and prints what is left. **Run this before generating the HTML report.** This is the gate that prevents the agent from silently dropping datasheet analysis (every PDF the agent opens must end up in the findings file).

### Generate HTML review report
```bash
python tools/gen_report.py exports/<design>/<project_name>-findings.json [--output DIR]
```
Takes a findings JSON file (see `tests/findings_schema.json` for the schema; `tests/sample_findings.json` for a worked example) and generates a self-contained HTML report beside it (`exports/<design>/<project_name>-review.html`; `--output` overrides). The header shows the design version from the capture's export JSONs plus an export-file fingerprint. The report renders three sections: `issues` (interactive Open/Accept/Ignore triage with localStorage persistence: key `thomsonlint-review-<project>` for the live report, `…@<history stamp>` for a history copy, seeded once from the live key when the export fingerprints match — issue #32; **Export File** saves the page as generated with the statuses written into its first script line, `const EMBEDDED = …;`, and such a copy uses its own `…!exported-<time>` key — issue #31), `verified_checks` (read-only — analyses confirmed OK), and `cross_checks` (read-only — design-wide multi-rule analyses).

It then writes the **review proof**, `exports/<design>/thomsonlint-proof.json` (`tools/review_proof.py`, schema `tests/review_proof_schema.json`), which contributors attach to pull requests. Both review paths end in `gen_report.py`, so neither misses it; `run_review.py` passes Claude's envelope and exit code (`--run-output`, `--run-exit`) for the models and whether the run completed. **It must never hold anything from the design**: each value is a fixed word, a yes/no or matched against a pattern in full, never copied, and the file name is fixed. Don't add free text, names, counts, error messages, branch names or ERC / DRC results; a new field needs the schema and the planted-string test in `tests/test_review_proof.py`. It re-runs the validator itself and records `failed` or `not_run` as such. What is and isn't written when: `CONTRIBUTING.md` "The review proof".

## Reviewer Paths

Claude Code is the tested reviewer driver. A second path exists for single-file-upload web AIs but has not been validated. Both paths consume one source of truth: `docs/REVIEWER_INSTRUCTIONS.md`.

- **Claude Code (CLI, in this repo) — tested.** The user prompts the agent to read `docs/REVIEWER_INSTRUCTIONS.md` and follow it. Step 1 of that file then directs the agent to load the framework knowledge base from:
  - `ontology/ontology.json`
  - `examples/examples.json`
  - `docs/AI_Hardware_Design_Review_KnowledgeBase.md`

  The project ships a `/design-review` skill at `.claude/commands/design-review.md` — type `/design-review` at the Claude Code prompt instead of pasting the full prompt manually. Step 0 always captures afresh and stops if Fusion does not answer; `THOMSONLINT_NO_CAPTURE=1` skips it for hand-made exports (issue #29). `/design-review path/to/Project.kicad_pro` (or `THOMSONLINT_KICAD_PROJECT`) runs "Step 0 — KiCad Capture" instead. `/design-review sch|brd` (`run_review.py --scope sch|brd`) is a schematic-only or layout-only review: findings carry `review_scope`, the capture runs `all --no-board` for `sch`, and `validate_findings.py` does not require out-of-scope inputs to be cited (issue #30).

  Do **not** read `review_instructions.txt` from Claude Code. The bundle (~260KB / 5700 lines) is intended for single-file upload to a web AI and exceeds Claude Code's per-file `Read` limit. The source files are the truth; the bundle is a concatenation of them.

- **Web AI with single-file upload (Gemini, Claude.ai, ChatGPT, etc.) — untested.** The `review_instructions.txt` bundle is produced by `tools/gen_context.py` (or `gen_context.sh`), which concatenates `docs/REVIEWER_INSTRUCTIONS.md` with the three knowledge base files. The maintainers have not validated this path; treat as experimental.

The reviewer-facing flow (inputs, outputs, prompts) is documented in README.md §5 "Running a Review".

## Live Fusion Capture (`tools/fusion_bridge.py`)

The bridge is the HTTP transport to a running Fusion Electronics session over Autodesk's "Fusion MCP Server" endpoint (`ping` / `eagle` / `read` / `stage-ulps` verbs). Step 0 of `docs/REVIEWER_INSTRUCTIONS.md` now runs on `tools/fusion_export.py` (next section), which imports this bridge; driving the ULPs over the bridge (`stage-ulps` + `RUN` dispatches) remains only as a fallback pattern. The ULP-over-bridge path was verified end-to-end 2026-08-28 against a live 1-sheet design before being superseded.

Platform: natively (Windows / macOS) the bridge talks to `127.0.0.1:27182` and Fusion's share directory (`C:\Users\Public\thomsonlint` / `~/.thomsonlint`, override `THOMSONLINT_FUSION_SHARE`) is the same path on both sides. Only under WSL (legacy) does it fall back to the default gateway (NAT mode) and translate `/mnt/<drive>/...` paths to `C:\...` (`to_fusion_path()` in `fusion_bridge.py`).

Non-obvious operational facts (learned the hard way — do not rediscover):

- **Dialog latch (known Fusion issue).** Two triggers are confirmed: any dispatch whose EAGLE command contains `RUN`, and any **no-op `EDIT`** (opening the sheet/editor that is already open — isolated by A/B test 2026-08-28). The add-in then refuses further scripts with "Cannot perform 'script' while a command dialog is open" — **no dialog is actually visible**; only a keypress (Escape) in the Fusion window clears it. Detect the clear by polling a no-op `execute_script`. Real editor switches, `RATSNEST`, `DISPLAY`, `WINDOW FIT`, and `EXPORT IMAGE` do not latch. `run_eagle()` auto-prefixes every command with `SET CONFIRM YES;`, which prevents the same latch after confirmation prompts and auto-answers ULP overwrite prompts — but prevents neither trigger above.
- ULP-fallback only: the schematic and board ULP passes **cannot merge into a single dispatch** — the images ULP terminates via `exit()`, which also ends the rest of the chained command line.
- **Export folders.** Captures write to `exports/<design>/` (name = design minus a trailing `sch`/`brd`); the folder holds the latest run and `history/<timestamp>/` a copy of every run except the datasheet PDFs (`tools/run_history.py`, issue #24): the capture copies the previous run there (if not already) before clearing the files it rewrites, and copies itself at the end; `gen_report.py` copies again after writing the report. In the copy, findings paths to copied files are pointed at the copy and the report is regenerated from them. The timestamp is the run's latest `export_date` (fallback: newest file mtime); a second copy of the same run refreshes the same folder, and a different capture with the same stamp (two in one minute) gets `<stamp>-2`, `-3` … (runs are compared by their export bytes). A design owns the files named after it, minus the editor suffix, so a flat `exports/` never mixes `temp` with `temp_sensor`. Folder names turn everything but letters, digits, `-` and `_` into `_`, while file names keep it ("Motor (Left/2)": folder `Motor__Left_2_`, exports `Motor_(Left_2)_sch-…`, findings `Motor__Left_2_-findings.json`). Don't change the folder rule (`design_key`): existing designs would get a second folder. `run_history._claims` matches the two spellings instead. When several captured designs have the same folder name, only the one with exactly the design's name is archived or cleared (a capture passes the export it is about to write as `writes`, which holds the real name); if that can't be told, none is, and the tool says so. A renamed design looks the same ("Motor (L)" → "Motor [L]"). Findings and reports in such a folder are named after the folder, so they could be either design's: they are never cleared, but `keep_unclear` copies them, without exports, to `history/<timestamp>-review/` before the next review overwrites them. Captures also write reviewer-sized renders to `preview/` (Pillow). `validate_findings.py` and the validator glob only the folder itself, so `history/` and `preview/` never count as inputs. A flat `exports/` still works.
- **Shared files (issue #47, `tools/shared_files.py`).** `exports/_shared/datasheets/` holds one copy of each datasheet for all designs, keyed by part number (second field of the file name; two LCSC numbers are two parts); `exports/_shared/copper.json` holds copper weights for all designs. The design's own folder wins: the same datasheet, and `copper.json` layer by layer (own layer, own `default_oz`, shared layer, shared `default_oz`). The validator requires a shared PDF to be cited only if its part number or LCSC number matches a placed component. `shared_files.py --apply` moves existing datasheets there.
- **Component types go by the whole reference prefix** (`REF_TYPES` in `fusion_export.py` and `kicad-export.py`, `PrefixType()` in `fusion-electronics-export.ulp`; keep the three alike). By first letter, `IC` parts were "other", ferrite beads fuses and test pads transformers.
- **`EDIT .S<n>` for a sheet that does not exist CREATES it** and marks the Design and Schematic documents modified (not the board) — live-verified 2026-11-30. `electronics.Sheet` also returns module (hierarchical block) sheets, flagged by a non-zero `module_object_id`; counting those made the image pass create blank sheets on a module-based design (issue #19 — the blank renders are a fixed 8,540,790 bytes). Only top-level sheets (`module_object_id == 0`) may be `EDIT`ed. Multi-sheet image passes hop to the board first because the open sheet is unreadable (no `activeSheet` on electronics schematics).
- **Document version info comes from a Python script, not the electronics read API**: `app.activeDocument.dataFile` gives `versionNumber`, `dateModified`, `lastUpdatedBy`; `isModified` gives the unsaved flag. `fusion_mcp_read {queryType: document, operation: open}` lists every open document's `isModified` without a script (latch-safe). None of the capture's dispatches (`EDIT` switches, `WINDOW FIT`, `EXPORT IMAGE`, `RATSNEST`, `DISPLAY`) set `isModified` — verified per step 2026-11-30.
- **The Electronics Design tab refuses EAGLE commands.** The `.fprj` document that holds the schematic and board (`adsk::electron::EcadDesignDocument`) fails every `Electron.run` with "Not an Electron document", yet reads still return the schematic, so `ping` looks healthy (issue #18). `fusion_export.py` first activates the design's schematic (`dataFile.childReferences`, `.fsch`; `Document.activate()` does not set `isModified`) — live-verified 2026-11-30. The schematic's `dataFile.parentReferences` gives that design file, whose version the export records.
- **Reads follow the active editor** and are never latch-blocked. With the board tab active, `electronics.Schematic`/`Sheet`/`Part` read empty — that means "wrong editor", not "no design open" (`ping` detects and reports this case). On any other tab (Electronics Design, 3D) with several designs open, reads return one of them regardless of which is selected (issue #28, live-verified 2026-12-07), so `ping` asks a script for the selected tab instead.
- Fusion's screenshot query returns "No active graphics view" for the 2D electronics editors — you cannot remotely see what is on screen.
- **Read geometry comes back in the editor's grid unit, not mm.** Each `electronics_read` response names it in `coordinate_unit` (`mm` / `mil` / `inch` / `mic`), and the schematic and board keep separate grids. `fusion_export.py` normalizes every length to mm per batch (`rows_to_mm`); any new read path must do the same or a mil-grid design exports mils labelled `_mm`. There is no request parameter to choose the unit, and switching `GRID` from a script modifies the user's design.
- **Export/stackup JSONs are Latin-1, not UTF-8** (e.g. the German layer name "gesam-Maß"). Python's `json.load` raises `UnicodeDecodeError`; decode with `latin-1` first. This is a pre-existing trait of the ULP output (the committed comet stack file has the same byte), not a bridge bug.
- ULP PNG renders are fixed-size per canvas: every board PNG of a design is **byte-identical in size** (checksums differ — they are not duplicate renders), and board PNGs can exceed 150MB.
- `run_eagle()` embeds the command into the generated Python via `repr()` **deliberately** — single quotes and Windows backslash paths (`RUN 'C:\...'`) survive. Do not "simplify" it to an f-string.
- **The dialog latch is not only post-`RUN`: a no-op `EDIT` (opening the sheet/editor that is already open) also arms it** — isolated by A/B test 2026-08-28 (real switch → clean; same `EDIT .S1;` repeated → latched). Real switches, `RATSNEST`, `DISPLAY`, `WINDOW FIT`, and `EXPORT IMAGE` do not latch.

## Direct Capture (`tools/fusion_export.py`) — the Step 0 path

ULP-free capture: emits the same `-thomson-export-{sch,brd,stack}.json` contracts from `electronics_read` queries and renders the review PNGs via dispatched `EXPORT IMAGE` chains (verbs `sch` / `brd` / `images` / `all`). Verified against a same-day ULP capture of `series-shunt`: exact parity except documented deltas (`clearance_mm` null — MCP exposes no NetClass clearance; `layers_used` over-reporting; the stackup is *more* correct — the ULP's "ROUTE" name fallback put layer 19 Unrouted in the copper stack). Zero Escapes for 1-sheet designs; its `wait_channel()` prompts and waits if the latch arms. **The comet (routed + poured, round-outline) parity diff passed 2026-08-28** — every delta accounted for, several in the direct path's favor (the ULP was numerically blind to routing and pours on Fusion inner copper 303, and its edge-distance check measured against the drawing extent instead of the board outline). **Step 0 of `docs/REVIEWER_INSTRUCTIONS.md` now runs on this tool** (`python tools/fusion_export.py all --run-erc --run-drc`); the ULPs stay in `tools/` solely for the manual fallback path. Details and the intentional deltas: `docs/Direct_Read_Feasibility.md`.

**Fusion 2707.1.23 (preview API) — facts that bit, measured 2026-12-01; details in `docs/Direct_Read_Feasibility.md` "Fusion 2707.1.23":**

- **A refused read is `{"error": "Validation failed …"}` with no `items`, not an exception from the server.** `FusionBridge.read` raises `BridgeError` for it. Before that, the removal of `electronics.Attribute` (now `electronics.PartAttribute`) made captures succeed with every part's attributes silently missing.
- **All `adsk.electron` calls live in `tools/fusion_scripts.py`.** The capture is still row reads first; `SUPPLEMENT_SCRIPT` (read-only, 0.05 s, works from the schematic, board or design tab) adds pin maps, unconnected pins and airwire end pads. Its section is discarded if it read a different file than the rows did. `--no-supplement` skips it.
- **Object-model lengths are integers in internal units (320,000 per mm); rows are in the grid unit.** Scripts convert with `Units.u2mm`; rows go through `rows_to_mm()`. A new row length field must be added to `LENGTH_KEYS`.
- **Bottom copper is layer 304 on boards made by this build**, inner layers 2, 3, … 303; layer 16 is `Route16` and not copper there. Read the layer table, never hard-code 16.
- **Wrong-design reads:** with an Electronics Design tab active and several designs open, reads return another open design's schematic. `check_read_source()` records `read_source_matches` in each export.
- **DRC `type` numbers are the documented enum plus one** (1 warning, 2 failure, 4 airwire). `Board.checked` is true only right after a full DRC; airwires and most copper errors are live regardless.
- **Fresh checks are opt-in on the tool, always on in a review** (`run_review.py` and Step 0 pass them, issue #37; unapproved errors warn, never stop, because Fusion can leave pours unfilled and report their pads as airwires): `--run-drc` calls `Board.runDrc()` (never with a rules file — that would replace the board's rules) and `--run-erc` dispatches `ERC;` through `executeCommands` (there is no `runErc()`). `sch` also writes `-thomson-export-erc.json` from `Schematic.errors`. Both exports carry `results_current` / `ran_at_capture`.
- **CAM export reads the saved file**, not the session. Never compare its output with a capture of a board that has unsaved changes.
- **Never walk Fusion's Python call stack from a script.** A diagnostic that did `sys._getframe()` and `repr()` of the frame locals crashed Fusion (2026-12-01). After a crash, reopening a design can raise a modal "Open recovery document instead?" dialog that blocks every call until a person answers it.
- **Script output is cut off far below the documented 1 MiB, and the limit shrinks over a session.** On 2026-12-15, 5,000 characters came through and 10,000 did not (`[output truncated: exceeded 1 MiB]`, or an empty message), so a large design silently lost its supplement. The scripts write results over 2,000 characters to a file in the share directory (`_tl_emit`); never print more.
- **A design name may contain `/`**; Fusion writes it as `_` in file names. Compare names with `_file_stem()`, or the design's own data is taken for another design's.
- **A script can "succeed" with an empty `message`.** On 2026-12-01, after a new design / new schematic / switch-to-board sequence (`commandDefinitions…execute()`) that was polled with `fusion_mcp_execute` every 0.5 s, `sys.stdout` inside Fusion became a growing chain of the server's `_NsSanitizedWriter` wrappers and every later script returned `success: true` with no output until Fusion was restarted. The cause is suspected (scripts overlapping a document command), not reproduced: the same sequence had worked twice in the probe. `fusion_scripts.run_script` treats a missing marked line as "unavailable", never as "no data". Prefer polling with `fusion_mcp_read {queryType: document, operation: open}`.

**DRC export (Fusion Insider 2707.0.73+, preview API).** `brd` also writes `-thomson-export-drc.json` from `electronics.Error` — Fusion's own results from the last DRC run (code, description, type, state incl. `approved` waivers, layer, x/y in mm). Skipped on builds without the entity. `validate_findings.py` counts it as a design input, so it must be cited if present. The same build adds `EcadDrawing.executeCommands` (per-command status for EAGLE command batches); the capture still dispatches through `Electron.run` because `EDIT` / `EXPORT IMAGE` haven't been verified through the new API.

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

## Tests

```bash
python -m pytest -q tests
```
Needs `pytest`. Tests that need bash (`gen_context.sh`), Node, a browser, Pillow or `kicad-cli` skip without them (PyMuPDF is required: `pip install -r requirements.txt`); set `THOMSONLINT_REQUIRE_TOOLS=1` to make such a skip a failure. Tests marked `kicad_cli` still may skip then (only CI's `kicad` job installs KiCad) unless `THOMSONLINT_REQUIRE_KICAD=1` is set too. `tests/staging.py` lists every file the review pipeline runs (`PIPELINE_FILES`): a new module it imports must be added there, or the pipeline tests fail with "could not check". The capture modules (`fusion_export`, `fusion_bridge`, `kicad_capture`, `capture_common`, `kicad-export.py`) are deliberately not in it: `run_review.py` imports them only to capture, and the pipeline tests replace the capture. A test of a step must run that step through its real entry point; a helper test alone does not show that `main()` calls it.

CI (`.github/workflows/tests.yml`) runs the suite on Windows and macOS only: Fusion doesn't run on Linux, and the path handling there assumes WSL. A second job, `kicad`, runs just the KiCad tests on Ubuntu with the real `kicad-cli` of every supported KiCad series (9.0 and 10.0, from KiCad's PPAs, without the libraries), so a kicad-cli change shows up there; add a series to its matrix when KiCad releases one. The test project is in KiCad 9's file format so both read it.

## Standing Rule: Apply Every Change Project-Wide

**Every requested change is applied to the whole project, not just the file it was noticed in.** Before calling a change done:

1. Search the whole repo (code, `gen_context.sh` and its `.py` port, the ULPs and the KiCad exporter, docs, README, tests, configs) for every other place the same value, default or pattern appears, and change those too. The pairs that drift: `gen_context.py` / `gen_context.sh`, `fusion_export.py` / `fusion-electronics-export.ulp` / `kicad-export.py`, and code / `docs/REVIEWER_INSTRUCTIONS.md` / README. If a place deliberately stays different, say so.
2. **Before every commit, a fresh subagent that has not seen the work reviews it.** It, and every other subagent that reviews work in this project, runs on the current Opus (Agent tool, `model: "opus"`: the alias, never a pinned version). Give it the original request in the user's words, and have it check that request against the **whole repo, not just the diff**, and list every place still not updated. Fix what it finds before committing.

## Standing Rule: Small Jobs Go to Background Subagents

Hand small, self-contained jobs (a single commit, a removal, an issue reply) to a background subagent, so the main session stays free to talk and to plan. The job isn't done until its result has been read and reported. The fresh pre-commit review above still applies, by a different subagent.

## Standing Rule: Question Hard-Coded Values in Contributions

**Any contributed change, from anyone (Turbo included), that hard-codes a model, limit, budget or path is flagged and questioned before it is merged or ported.** Name each such value, ask why it is fixed and what happens when it ages, and prefer an alias, a setting or a derived value. Porting counts: `claude-opus-4-7` came in with the original shell script (since removed) in May 2026, was copied unquestioned into `run_review.py`, and ran every scripted review on an old model until December.

## Pre-Commit Requirement

**Before every commit**, regenerate the `review_instructions.txt` file:
```bash
python tools/gen_context.py -o review_instructions.txt
```
(`./gen_context.sh > review_instructions.txt` in bash is equivalent.)

This ensures `review_instructions.txt` is always up-to-date in the repository, allowing users to immediately use it with their design files without needing to run any scripts.

## File Modification Guidelines (from TODO.md)

When modifying files in this repo:

1. **JSON files must contain pure JSON only** - no Markdown headings, commentary, or code fences
2. **Output full file contents** when updating, not diffs
3. **Preserve valid syntax** - ontology.json and examples.json must remain valid JSON
4. **Be explicit** about which file you are updating
5. **Stay conservative about deleting** - prefer appending/expanding over removing unless explicitly told to refactor

## Extending the Framework

When adding new rules or examples:
1. Add entries to `ontology/ontology.json` or `examples/examples.json` following existing structure
2. Update `docs/AI_Hardware_Design_Review_KnowledgeBase.md` if context is needed for new rules
3. Run `python validate_json.py` to validate changes

### Source Attribution (mandatory)

Content providers supply valuable knowledge to this project, and their efforts must be acknowledged. Every knowledge-base addition derived from external material (a video, article, checklist, book, or a person's contribution) MUST include a `**Source:**` attribution line near the top of the new or updated KB section in `docs/AI_Hardware_Design_Review_KnowledgeBase.md`:

```
**Source:** <author/contributor>, <publication or channel>, <URL> — optionally followed by the specific video/article title and link.
```

Existing examples to follow:
- Appendix J: `**Source:** Hans Rosenberg, hans-rosenberg.com`
- Appendix I.4: `**Source:** John Teel, Predictable Designs, https://www.youtube.com/@PredictableDesigns — video "9 Voltage Regulators You Should NEVER Use in Your Product" (youtu.be/KM8I2idEsF4).`

Prefer the author's main channel/site URL so readers can find their broader body of work; add the specific item for traceability. Content distilled from general engineering practice with no single identifiable source does not need an attribution line.

### Ingesting YouTube Content (transcript + creator attribution)

When asked to pull a transcript from a YouTube video (typically as raw material for a KB addition), use the helper script:

```bash
python tools/yt-transcript.py <youtube-url> [--output <dir>]
```

It downloads the video's English captions via yt-dlp, cleans the rolling-caption duplicates into timestamped paragraphs, and writes `<video-id>-transcript.txt` with a header containing the title, creator name, creator homepage URL, video URL, upload date, and duration. Output goes to `/tmp` by default — transcripts are working material for KB distillation and must not be committed to the repo.

Notes:
- **yt-dlp must be current** — YouTube routinely breaks old versions. If the system `yt-dlp` fails with extraction errors, install the latest into a venv and pass it explicitly:
  ```bash
  python3 -m venv /tmp/ytdlp-venv && /tmp/ytdlp-venv/bin/pip install -U yt-dlp
  python tools/yt-transcript.py <url> --yt-dlp /tmp/ytdlp-venv/bin/yt-dlp
  ```
- **Mandatory follow-up — creator homepage.** After pulling the transcript, go to the creator's YouTube homepage (the "Creator homepage" URL in the transcript header, e.g. `https://www.youtube.com/@PredictableDesigns`) and gather the creator's information: creator/host name, channel name, channel description, and any external website or business links they list. This information is what populates the `**Source:**` attribution line (see "Source Attribution" above) when the transcript becomes a KB addition. Do not write the KB section without it.

### Ontology Rule Structure
Each rule includes: `id`, `name`, `domain`, `description`, `applies_to`, `conditions`, `default_severity`, `failure_modes`, `recommended_actions`, `kb_references`

### Example Structure
Each example includes: `id`, `title`, `description`, `triggered_rules`, `expected_issue`

### Findings File Structure (output of a review)
Top-level fields: `project_name`, `review_date`, `review_scope` (`full` / `schematic` / `board`; absent means full; `validate_findings.py` does not require out-of-scope inputs to be cited, and the report header names a partial review — issue #30), `export_date` (same key and format as the exports, issue #25; `gen_report.py` fills it in), `thomsonlint_source` (`branch` / `commit` / `release` of the ThomsonLint checkout, filled in once by `gen_report.py` from git so history copies keep it; the report header shows it only when the review did not come from `main` or a release tag — issue #40), `source_documents`, `issues`, `verified_checks`, `cross_checks`. The three findings arrays share one entry shape — see `tests/findings_schema.json` and `tests/sample_findings.json`.

- **`issues[]`** — problems requiring designer triage. Severity, `scope`, description, recommended_actions all required. `scope` is `"Schematic"` or `"Board"`, where the designer makes the fix (issue #41). `validate_findings.py` requires it; the schema keeps it optional so older findings files stay valid. The report shows it as a tag on the card and a "Scope" row at the top of the details. One problem per issue, with `summary` as a very short title and every detail in `description`; small mistakes of the same kind are listed one per line in `description` (wording rules: `docs/REVIEWER_INSTRUCTIONS.md`, "What to Record Where").
- **`verified_checks[]`** — analyses the agent performed where the result was OK. Read-only in the report. Crucial: do NOT omit a verification because nothing was wrong; the verification itself is a deliverable.
- **`cross_checks[]`** — design-wide analyses spanning multiple ontology rules (e.g., MT3608 layout cross-check covering PWR_BUCK_001/002/003/004 plus thermal). `rule_id` may be an array.
- **Per-entry `evidence[]`** — typed rows. Either parameter comparisons (`label/datasheet/design/margin/verdict/source`) or free-form notes (`note/source`). Every row must cite a `source`. The validator cross-references these against design inputs in the findings directory.

## JSON Schemas

- `tests/ontology_schema.json` - Schema for validating ontology.json
- `tests/examples_schema.json` - Schema for validating examples.json
- `tests/findings_schema.json` - Schema for validating findings JSON files
- `tests/review_proof_schema.json` - Every field of the review proof (`thomsonlint-proof.json`)
- `tests/sample_findings.json` - Worked example showing all three sections plus evidence rows

## Hardware Domain Coverage

The ontology covers these domains:
- **Power/SMPS** - Decoupling, buck converter layout, component ratings, compensation networks
- **High-Speed Digital (SI)** - DDR rules, differential pairs, impedance control, clock nets
- **Analog/Mixed-Signal** - Op-amp stability, ADC drivers, sensor front-ends
- **EMC/ESD** - External connector protection, EMI filtering, return paths, ground stitching
- **Thermal/Mechanical** - Power density, thermal vias, connector reinforcement
- **DFT/DFM** - Test points, silkscreen, fiducials
