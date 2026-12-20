---
paths:
  - "tools/fusion_bridge.py"
  - "tools/fusion_export.py"
  - "tools/fusion_scripts.py"
  - "tools/run_review.py"
  - "tools/*.ulp"
  - "tests/test_fusion_*.py"
  - "tests/test_bridge_protocol.py"
  - "tests/test_api_2707_1_23.py"
  - "tests/test_drc_type.py"
  - "tests/test_ping_active_design.py"
  - "docs/Direct_Read_Feasibility.md"
  - "tests/fixtures/fusion/**"
---
# Fusion capture: working on it

Loaded when working on the Fusion capture. Export folders, shared files and component types are in `exports-and-history.md`.

## Live Fusion Capture (`tools/fusion_bridge.py`)

The bridge is the HTTP transport to a running Fusion Electronics session over Autodesk's "Fusion MCP Server" endpoint (`ping` / `eagle` / `read` / `stage-ulps` verbs). Step 0 of `docs/REVIEWER_INSTRUCTIONS.md` now runs on `tools/fusion_export.py` (next section), which imports this bridge; driving the ULPs over the bridge (`stage-ulps` + `RUN` dispatches) remains only as a fallback pattern. The ULP-over-bridge path was verified end-to-end 2026-08-28 against a live 1-sheet design before being superseded.

Platform: natively (Windows / macOS) the bridge talks to `127.0.0.1:27182` and Fusion's share directory (`C:\Users\Public\thomsonlint` / `~/.thomsonlint`, override `THOMSONLINT_FUSION_SHARE`) is the same path on both sides. Only under WSL (legacy) does it fall back to the default gateway (NAT mode) and translate `/mnt/<drive>/...` paths to `C:\...` (`to_fusion_path()` in `fusion_bridge.py`).

Non-obvious operational facts (learned the hard way — do not rediscover):

- **Dialog latch (known Fusion issue).** Two triggers are confirmed: any dispatch whose EAGLE command contains `RUN`, and any **no-op `EDIT`** (opening the sheet/editor that is already open — isolated by A/B test 2026-08-28: real switch → clean; same `EDIT .S1;` repeated → latched). The add-in then refuses further scripts with "Cannot perform 'script' while a command dialog is open" — **no dialog is actually visible**; only a keypress (Escape) in the Fusion window clears it. Detect the clear by polling a no-op `execute_script`. Real editor switches, `RATSNEST`, `DISPLAY`, `WINDOW FIT`, and `EXPORT IMAGE` do not latch. `run_eagle()` auto-prefixes every command with `SET CONFIRM YES;`, which prevents the same latch after confirmation prompts and auto-answers ULP overwrite prompts — but prevents neither trigger above.
- ULP-fallback only: the schematic and board ULP passes **cannot merge into a single dispatch** — the images ULP terminates via `exit()`, which also ends the rest of the chained command line.
- **`EDIT .S<n>` for a sheet that does not exist CREATES it** and marks the Design and Schematic documents modified (not the board) — live-verified 2026-11-30. `electronics.Sheet` also returns module (hierarchical block) sheets, flagged by a non-zero `module_object_id`; counting those made the image pass create blank sheets on a module-based design (issue #19 — the blank renders are a fixed 8,540,790 bytes). Only top-level sheets (`module_object_id == 0`) may be `EDIT`ed. Multi-sheet image passes hop to the board first because the open sheet is unreadable (no `activeSheet` on electronics schematics).
- **Document version info comes from a Python script, not the electronics read API**: `app.activeDocument.dataFile` gives `versionNumber`, `dateModified`, `lastUpdatedBy`; `isModified` gives the unsaved flag. `fusion_mcp_read {queryType: document, operation: open}` lists every open document's `isModified` without a script (latch-safe). None of the capture's dispatches (`EDIT` switches, `WINDOW FIT`, `EXPORT IMAGE`, `RATSNEST`, `DISPLAY`) set `isModified` — verified per step 2026-11-30.
- **The Electronics Design tab refuses EAGLE commands.** The `.fprj` document that holds the schematic and board (`adsk::electron::EcadDesignDocument`) fails every `Electron.run` with "Not an Electron document", yet reads still return the schematic, so `ping` looks healthy (issue #18). `fusion_export.py` first activates the design's schematic (`dataFile.childReferences`, `.fsch`; `Document.activate()` does not set `isModified`) — live-verified 2026-11-30. The schematic's `dataFile.parentReferences` gives that design file, whose version the export records.
- **Reads follow the active editor** and are never latch-blocked. With the board tab active, `electronics.Schematic`/`Sheet`/`Part` read empty — that means "wrong editor", not "no design open" (`ping` detects and reports this case). On any other tab (Electronics Design, 3D) with several designs open, reads return one of them regardless of which is selected (issue #28, live-verified 2026-12-07), so `ping` asks a script for the selected tab instead.
- Fusion's screenshot query returns "No active graphics view" for the 2D electronics editors — you cannot remotely see what is on screen.
- **Read geometry comes back in the editor's grid unit, not mm.** Each `electronics_read` response names it in `coordinate_unit` (`mm` / `mil` / `inch` / `mic`), and the schematic and board keep separate grids. `fusion_export.py` normalizes every length to mm per batch (`rows_to_mm`); any new read path must do the same or a mil-grid design exports mils labelled `_mm`. There is no request parameter to choose the unit, and switching `GRID` from a script modifies the user's design.
- **Export/stackup JSONs are Latin-1, not UTF-8** (e.g. the German layer name "gesam-Maß"). Python's `json.load` raises `UnicodeDecodeError`; decode with `latin-1` first. This is a pre-existing trait of the ULP output (the committed comet stack file has the same byte), not a bridge bug.
- ULP PNG renders are fixed-size per canvas: every board PNG of a design is **byte-identical in size** (checksums differ — they are not duplicate renders), and board PNGs can exceed 150MB.
- `run_eagle()` embeds the command into the generated Python via `repr()` **deliberately** — single quotes and Windows backslash paths (`RUN 'C:\...'`) survive. Do not "simplify" it to an f-string.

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
