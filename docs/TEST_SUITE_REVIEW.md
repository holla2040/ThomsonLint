# ThomsonLint test suite review

> **Later audit (15 December 2026).** A review of the suite at f65cf32 ran eleven mutations; eight passed unnoticed. They are caught now, except the one in `run_review.sh`, which has since been removed, and so are the faults it found in the code itself: text like `</script>` emptied the HTML report, malformed findings crashed the validator, and a flat folder charged one design with another's files. New since then: `tests/staging.py` (the files the review pipeline needs, and a table of ways a run can fail), `tests/test_gen_context.py` (both generators compared on changed inputs), the KiCad pin join, every validator rule through the executable, and `.github/workflows/tests.yml`, which runs on Windows and macOS and fails if a tool the tests need is missing. Two strict xfails remain: on a multi-sheet design whose board can't be opened, the capture may reopen the sheet that is already open, because Fusion doesn't say which one that is.

## Implementation follow-up, 14 December 2026

The review below records the original suite. The follow-up on main at `974ff0e` changes tests and fixtures only. **163 cases collected, 149 passed, 14 strict expected failures, none skipped** on Windows. Run `python -m pytest -q -rx` for the list or `python -m pytest -m xfail --runxfail` to see the underlying failures. Browser checks use installed Chromium, Chrome or Edge with disposable profiles and skip if unavailable.

The new [Fusion fixtures](../tests/fixtures/fusion/README.md) include recorded entity pages and saved exports. The suite now exercises schematic, board, stack, DRC and capture orchestration, both pagination paths, archive recovery, validator and KiCad CLIs, and a generated HTML report in a browser. The original recommendations and collection numbers below refer to the pre-change tests.

Four deliberate faults were each applied in a separate Python process. All four were detected. Removing description precedence failed #8, a null clock failed #33, reversed mirror order failed all four #80–83 cases, and ignoring the no-capture environment variable failed #114.

### Open defects

Each row had a strict expected failure. Ten of the eleven are fixed in production code and their markers removed (14 December 2026). The sheet-switching row remains open: with no board to hop to, Fusion gives no way to read which sheet is open, so any first `EDIT .S<n>` may be a no-op and arm the dialog latch; changing the order would only move the problem. The editor cases observe commands in a simulated session and do not modify a live design.

| Area | Reproduced behavior | Cases | Status |
|---|---|---:|---|
| Attributes | Filter-only servers lose DNP on a later part when the first has no attributes. | 1 | Fixed: every part is queried |
| Flat folders | Snapshot and cleanup include other designs whose names extend the key with a hyphen or underscore. | 2 | Fixed: exact design-name match |
| Archive refresh | Changed bytes are ignored when size and integer modification time match. | 1 | Fixed: copies compare bytes |
| Archive retention | Two distinct captures in one minute overwrite the earlier copy. | 1 | Fixed: `<stamp>-2`, `-3` ... |
| Input citations | Citing a longer filename satisfies a shorter filename by substring. | 1 | Fixed: whole-name match |
| Pagination | Both readers silently truncate a 101-page result at 100 pages. | 2 | Fixed: the guard raises |
| Sheet switching | Missing board and failed switch both trigger a no-op edit on sheet 2. | 2 | **Open** (see above) |
| Unknown board | Exhausted parent lookup still dispatches a command that can create a board. | 1 | Fixed: the board pass stops |
| DRC dates | Compatibility timestamps can differ when capture crosses a minute. | 1 | Fixed: one clock read (DRC and ERC) |
| Review freshness | Old findings override fresh structured output in no-capture mode. | 1 | Fixed: only a file this run wrote counts |
| Report triage | Reordering issues with the same rule ID assigns acceptance to the wrong issue. | 1 | Fixed: rule + summary keys; old keys migrate |

## Original review

14 December 2026 · Windows · working tree based on `e2b8963` · pytest 9.2.0

**127 passed, 0 skipped. Recommendations for 127 collected cases across 107 functions**

| Keep | Fix | Merge | Delete |
|---:|---:|---:|---:|
|90|31|5|1|

**The most important gap is Fusion export correctness.** The suite can pass if schematic or board assembly is broken. Prioritize tests that capture real relationships between parts, pins, nets, pads and layers before adding more helper examples. Preserve the strong filesystem, error-path, geometry and CLI checks.

## Evidence and scope

I reviewed all nine collected modules, fixtures and corresponding production paths, including staged, unstaged and untracked tests present locally (including `test_eseries_kb.py`). I used `.venv\Scripts\python.exe -B -m pytest -q -p no:cacheprovider` and the same command with `--collect-only`. A second clean run with Python call profiling also passed. The profile covers the pytest process. I separately inspected what the subprocess tests launch.

- **0 of 127 loads a complete real Fusion export or drives a live Fusion session.** Six use observed examples or measurements from test comments (#8–9, #65–68). Their provenance was not independently verified. The refusal payload in #1 is a canned error. No test replays a complete recorded MCP exchange.
- **Zero calls** to `gather_schematic`, `gather_board`, `cmd_sch`, `cmd_brd`, `cmd_all` or the Fusion exporter entry point in the profile. The only `gather_drc` call replaces the reader with an empty list. By comparison, `_element_transform` ran 75 times, including calls to generate test answers.
- Tests named after Comet often create files containing only a date, dummy text or empty JSON. Pipeline tests use sample findings and fake the reviewer. Real filesystem and CLI effects still count as behavior. The KiCad parser tests exercise a different implementation.
- Local `exports/` contains design data, but only `.gitkeep` is tracked there. I inspected local file structure and used temporary synthetic inputs for probes. No local design files were copied into this report or changed.
- Node-backed tests can skip without Node, preview tests without Pillow, #98 off Windows and #60 if Git discovery fails. Simulated macOS/WSL inputs do not verify those hosts. No live Fusion or paid reviewer was invoked.

## Highest-priority findings

### A. Later parts can silently lose attributes

In [fusion_export.py](../tools/fusion_export.py#L729), an empty bulk read triggers a probe of the first part. The loop over all parts runs only if that probe finds data. With #5’s filtered-only bridge and just the second part’s attribute remaining, the exporter returned an empty list. Require the second part’s DNP value to survive into the component export. Also test refusal separately from a supported entity with genuinely empty data.

### B. Flat-folder selection can include another design

In [run_history.py](../tools/run_history.py#L43), the ownership check accepts either delimiter after a key. In a temporary folder, selecting schematic files for `temp` returned stems `temp_sch`, `temp_sensor_sch` and `temp-v2_sch`, excluding `temperature_sch`. #27 checks only the easier collision. The same selection feeds cleanup. I tested selection only for this probe. Define how to handle ambiguous names and require unrelated files to survive both snapshot and cleanup.

### C. No-board fallback can issue a no-op edit

With #40’s editor fake starting on sheet 2 of 3 and board access explicitly raising `NoBoardError`, [images_schematic](../tools/fusion_export.py#L1380) dispatched `EDIT .S2` while already there. All three current starts have a board. Assert safe behavior for a missing board and a failed board switch separately. This reproduces the command sequence in a fake, without establishing how a live Fusion build reacts.

### D. Four deliberate faults survived together

I applied the following substitutions in one isolated Python process and reran the entire suite. **All 127 still passed.** These are targeted counterexamples, not a mutation score or four independent runs. No source files were edited.

| Cases | In-memory change | Why it escaped |
|---|---|---|
| #8–10 | Removed the description override and used only the numeric DRC map | The only Air Wire description also carries the correct number. |
| #33 | Made the exporter clock return `None` | The test compares two fields to each other. The real code reads the clock twice, so a minute boundary can also cause a false failure. |
| #80–84 | Inverted the requested transform order for mirrored elements | The test generates both the simulated Fusion observations and expected positions with the same production helper. Order selection can still fail independently. |
| #114 | Made review capture selection honor only the CLI flag | The pipeline helper always supplies that flag, even when testing the environment. |

I found **no wholly unconditional passing test**. Some assertions cannot detect the regression named by the test. #31’s second regex check follows from its first assertion on the same text, #51 finds a literal already in the template, and #105 builds much of its own answer from the command under test. #118 can fail on an edit to prose but cannot observe execution. The KiCad `check` helper really raises under pytest.

## Missing behavior and proposed tests, in priority order

| Priority | Uncovered behavior | First useful acceptance check |
|---|---|---|
| P0 | [Schematic assembly](../tools/fusion_export.py#L817) | Replay sanitized entity pages through the exporter. Check component attributes and population, pin-to-net joins, classes, differential pairs, floating and single-pin nets, and absent versus empty notes. Verify one known connection by hand. |
| P0 | [Board and stack assembly](../tools/fusion_export.py#L1008) | Use an asymmetric bottom part, unconnected pad, via, pour and multilayer stack. Check absolute positions, net and layer ownership, via span/count, outline, copper order, trace length and on-pad length. Include overlapping geometry on another net or layer that must contribute zero. |
| P0 | [Capture orchestration](../tools/fusion_export.py#L1755) | Run full, no-board, schematic-only and interrupted captures into temporary folders with old artifacts. Assert exact outputs, recoverable prior run, correct editor at each image, and no board command when skipped. Exercise unknown board status after exhausted retries, where ensure_board currently attempts a switch. |
| P0 | [Findings freshness](../tools/run_review.py#L420) | Seed stale findings, then return distinct structured output without writing a file. Require fresh content or an explicit stop. Current fallback checks existence. Also cover a genuinely new reviewer-written file, missing output and malformed envelopes. |
| P1 | [Bridge protocol](../tools/fusion_bridge.py#L246) and pagination | Replay initialization, session header, tool content, malformed replies, second-page refusal and short pages. Verify requested offsets and preserved filters in both pagination loops. Exercise the 100-page guard and require visible handling of incomplete results. |
| P1 | [DRC](../tools/fusion_export.py#L1345) | Distinguish unavailable, empty and populated reads. Check active, processed, approved and unknown states, counts, coordinates, signatures and retained waivers. A local DRC file has two approved errors and zero active, a useful shape to reproduce. |
| P1 | [History](../tools/run_history.py#L65) | Exercise changed content in the same capture minute, same size and integer mtime, malformed dates, legacy encoding and copy failure. Define when two captures may share a folder and ensure a failed archive cannot silently destroy the last good run. |
| P1 | [Report UI](../tools/gen_report.py#L207) | Open generated HTML, change a status, filter, export, reopen and check evidence links, escaped user text, summary counts and isolation between runs. Reorder issues sharing a rule ID and check for status reassignment. |
| P1 | [Findings validator](../tools/validate_findings.py#L118) | Run the actual validator CLI on cited, uncited and misleading substring matches, inconsistent source documents, missing evidence and bad rule references. Verify warnings versus exit failures and ontology totals. Pipeline schema validation alone cannot establish evidence coverage. |
| P2 | Remaining integration paths | Cover active board ping with empty schematic reads, channel timeout and missing PNGs, model/budget overrides, KiCad schematic parsing and CLI output, and parity of supported ULP and Python export fields. Staging ULP files never runs them. |

**Fixture plan.** Use two independent layers. First, add a small permission-cleared, sanitized set of actual schematic, board, stack and DRC JSON for downstream consumers, plus a schematic-only run. Second, record corresponding raw MCP pages with units, filters and page boundaries for exporter replay. Final JSON alone cannot test the joins that produced it. Preserve IDs consistently, remove private metadata, record Fusion build and grid, and check selected facts against the design independently of the exporter. Keep timestamps and machine paths out of comparisons.

## Case-by-case decisions

Numbers follow collection order. Combine the module heading, `::` and the exact case name to select a test. **Keep** preserves a useful check even when an extension is suggested. **Fix** retains intent but changes the setup or assertion. **Merge** preserves a case inside a related test. **Delete** removes a low-value check.

The input column explicitly tracks the absence of full Fusion data. **F** means fabricated Fusion inputs or helper arguments, **O** observed fragments or measurements, **S** synthetic files, sample findings or simulated report state, **P** platform, CLI or policy checks, **D** repository documents or schemas, and **K** synthetic KiCad input. These describe the principal evidence in each case. Real Fusion data is unnecessary for many of the latter categories.

### [tests/test_api_2707_1_23.py](../tests/test_api_2707_1_23.py)

| # | Case | Input | Decision | What it detects or misses |
|---:|---|:---:|---|---|
| 1 | `test_refused_read_raises_instead_of_reading_empty` | F | Keep | Refused envelope must raise on both read paths. Detects silent data loss. |
| 2 | `test_empty_read_is_still_empty` | F | Keep | Valid empty page is the necessary negative control for #1. A blanket exception fails. |
| 3 | `test_attributes_come_from_part_attribute_on_1_23` | F | Keep | Checks part/name pairs and rejects unnecessary legacy reads. Does not prove value propagation to JSON. |
| 4 | `test_attributes_fall_back_to_the_old_entity_on_older_builds` | F | Fix | Two rows can be duplicates. Assert distinct owners, names and values after the new entity is refused. |
| 5 | `test_attributes_under_a_part_filter_only` | F | Fix | Count alone misses repeated R1. Validate filter property and operator, then try an attribute only on R2. See finding A. |
| 6 | `test_no_attribute_entity_warns_and_carries_on` | F | Keep | Both entities refused must warn and yield an explicit unavailable state. |
| 7 | `test_read_source_check_flags_the_wrong_design` | F | Keep | Same, different and unavailable documents have distinct flags and warnings. Protects path handling. |

### [tests/test_drc_type.py](../tests/test_drc_type.py)

| # | Case | Input | Decision | What it detects or misses |
|---:|---|:---:|---|---|
| 8 | `test_live_airwire_row_is_named_airwire` | O | Fix | Both clues mean airwire. Use a conflicting type and mixed-case padded description to isolate the override. |
| 9 | `test_other_rows_use_the_measured_numbers` | O | Keep | Pins measured numbers and fallback without the airwire phrase. The two type-2 examples are redundant within the case. |
| 10 | `test_unknown_type_passes_through` | F | Keep | Unknown integer must survive unchanged. Catches a generic fallback label. |

### [tests/test_eseries_kb.py](../tests/test_eseries_kb.py)

| # | Case | Input | Decision | What it detects or misses |
|---:|---|:---:|---|---|
| 11 | `test_every_series_is_complete_and_standard` | D | Fix | Counts and subsets miss wrong odd-index E24 entries such as changing 2.0 at index 7. Compare the entire table to an independent reference and bound the parser to Appendix Q. |
| 12 | `test_the_values_from_issue_43` | D | Merge | Fold the issue examples into #11 as diagnostics. Complete reference lists already imply membership and exclusion. |

### [tests/test_export_folders.py](../tests/test_export_folders.py)

| # | Case | Input | Decision | What it detects or misses |
|---:|---|:---:|---|---|
| 13 | `test_design_key[comet sch-comet]` | F | Keep | Common short schematic suffix must disappear after space normalization. |
| 14 | `test_design_key[comet brd.brd-comet]` | F | Keep | Exercises extension removal followed by editor suffix removal. |
| 15 | `test_design_key[Actuator_Controller-Actuator_Controller]` | F | Keep | An existing underscore must survive. Protects already normalized project keys. |
| 16 | `test_design_key[Actuator Controller v12-Actuator_Controller]` | F | Keep | Version stripping plus internal whitespace normalization is distinct from #15. |
| 17 | `test_design_key[Pendant 2 IO Schematic-Pendant_2_IO]` | F | Keep | Long schematic suffix and mixed case must resolve to the shared design key. |
| 18 | `test_design_key[Pendant 2 IO Board-Pendant_2_IO]` | F | Keep | Board half must match #17. Dropping the Board alias breaks only this half. |
| 19 | `test_design_key[my-pcb-my]` | F | Keep | Hyphen separator and pcb alias both matter. |
| 20 | `test_design_key[sch-sch]` | F | Keep | A suffix alone must retain a usable name. This lacks the separator and does not exercise the length guard on _sch. |
| 21 | `test_design_key[batch-batch]` | F | Fix | batch does not end in sch. Replace with autosch to catch indiscriminate suffix stripping. |
| 22 | `test_snapshot_copies_the_whole_run_and_leaves_the_folder_as_is` | S | Keep | Real filesystem copy, preview inclusion, PDF exclusion and source inventory. Does not check byte fidelity. |
| 23 | `test_snapshot_needs_an_export_unless_the_capture_asks` | S | Keep | Missing folder and findings-only guard plus explicit mtime fallback. Local time conversion mirrors policy but uses a controlled timestamp. |
| 24 | `test_stamp_is_the_runs_latest_export_date` | S | Keep | Later of two conflicting export dates wins. Catches choosing the first file. |
| 25 | `test_same_run_refreshes_its_folder_and_a_new_run_gets_its_own` | S | Keep | Refresh adds a report and a later run preserves the earlier JSON. Separate from date selection. |
| 26 | `test_clear_only_the_kinds_this_verb_rewrites` | S | Keep | Board-only cleanup must spare schematic and PDF while invalidating the report. |
| 27 | `test_flat_folder_never_touches_other_designs` | S | Fix | Protects temperature but misses delimiter collisions. Exercise temp_sensor and temp-v2 before trusting cleanup. See B. |
| 28 | `test_history_report_points_at_its_own_run` | S | Keep | Reads archived findings and HTML, verifies live paths and shared PDF stay intact. Constants alone do not prove browser navigation. |
| 29 | `test_report_href_resolves_inside_the_reports_folder` | S | Fix | Executes the resolver but ignores the third result via got[:2]. Assert the live-path fallback and resolve each against the archive URL. |
| 30 | `test_history_report_keeps_its_own_statuses` | S | Keep | Executes real status logic against fake storage. Different fingerprints, history, embedded and live writes provide independent controls. |
| 31 | `test_export_file_marker_is_the_first_script_line` | S | Fix | Static marker and button can survive a dead handler. Regex repeats the prefix check. Export, reopen and verify embedded triage with marker-like user text. |
| 32 | `test_gen_report_stamps_export_date_and_copies_the_run` | S | Keep | Real CLI stamps findings and archives both outputs. Key order is cosmetic unless explicitly required. |
| 33 | `test_drc_export_uses_export_date` | F | Fix | Two nulls pass and two clock reads can straddle a minute. Supply a controlled time, require a valid literal on both fields and include nonempty DRC. |
| 34 | `test_previews_are_small_copies_inside_the_export_folder` | S | Fix | Actual resize is useful. A nonempty source can still be overwritten. Compare source bytes or original dimensions. |
| 35 | `test_previews_skip_unreadable_images` | S | Keep | Invalid bytes must skip output and warn. Complements successful resize. |
| 36 | `test_parse_doc_info` | F | Keep | Marker amid noise, known UTC instant and absent marker all discriminate parser errors. |
| 37 | `test_document_info_records_why_when_unavailable` | F | Keep | Distinguishes script refusal with reason from successful modified document. Script itself is stubbed. |
| 38 | `test_finalize_records_end_state_and_warns` | S | Keep | Reopens both output shapes and checks changed versus clean state and warning. |
| 39 | `test_multisheet_capture_never_reopens_the_open_sheet[1]` | F | Keep | Starting on 1 catches reopening the first sheet before switching. Also record active sheet at every image write. |
| 40 | `test_multisheet_capture_never_reopens_the_open_sheet[2]` | F | Keep | Starting on 2 is the critical first-target collision. Detects removal of the board hop when a board exists. |
| 41 | `test_multisheet_capture_never_reopens_the_open_sheet[3]` | F | Merge | Consolidate with #39 as another non-first-target start. Retain 3 as a loop input if desired and verify image contents correspond to names. |
| 42 | `test_module_sheets_are_not_captured_or_created` | F | Keep | Module rows with overlapping numbers must produce one image without any EDIT. Protects against sheet creation. |
| 43 | `test_one_sheet_capture_dispatches_no_edit` | F | Merge | Fold ordinary single-sheet command checking into #98 or parameterize #42 with and without module rows. Negative assertion alone allows no capture. |
| 44 | `test_board_check_from_the_schematic[files0-True-0]` | F | Keep | Executes the actual board script with an immediately visible board. Detects false absence. |
| 45 | `test_board_check_from_the_schematic[files0-True-2]` | F | Keep | Delayed parent must eventually yield a board. Catches premature negative result. |
| 46 | `test_board_check_from_the_schematic[files1-False-0]` | F | Keep | Visible parent with only a schematic must produce definite absence. |
| 47 | `test_board_check_from_the_schematic[files1-False-2]` | F | Keep | Delayed negative distinguishes unresolved references from confirmed absence. Exact retry count is secondary. |
| 48 | `test_schematic_only_design_gets_no_board_created` | F | Keep | Confirms no board-creating command is sent after absence. Stronger than checking a boolean. |
| 49 | `test_validator_ignores_history_and_preview` | S | Keep | Top-level inventory excludes both archived JSON and preview images. |
| 50 | `test_validator_partial_review_scope` | S | Keep | Opposing scopes with identical inputs distinguish required citations from permitted omissions. Check filenames on errors too. |
| 51 | `test_report_shows_design_version_and_lands_beside_findings` | S | Fix | Output location and metadata are real. HAD UNSAVED CHANGES is unconditional script text. Execute renderDesignVersion for clean, dirty and unavailable documents. |
| 52 | `test_report_fingerprint_changes_with_the_exports` | S | Keep | Same path with changed bytes must alter fingerprint. Add stability under unchanged content and mtime-only edits. |
| 53 | `test_report_in_flat_folder_only_counts_its_own_exports` | S | Keep | File list must omit a second design. Distinct consumer from history cleanup. |
| 54 | `test_run_review_finds_export_folder_and_mismatched_board_name` | S | Fix | Board pairing is meaningful but both discovery calls could pick history. Assert exact live schematic and board paths. |
| 55 | `test_run_review_rejects_ambiguity_and_keeps_flat_layout` | S | Keep | Multiple designs must require selection. Also checks explicit choice and legacy flat discovery. |
| 56 | `test_prompt_names_the_export_folder` | S | Merge | Combine folder and repository wording with #106 using one non-default directory. Prompt wording cannot enforce access boundaries. |
| 57 | `test_parse_doc_info_includes_parent_design` | F | Keep | Nested parent has its own timestamp conversion. Dropping recursive conversion passes #36. |
| 58 | `test_report_lists_parent_design_once` | S | Keep | Two child documents referencing one parent must yield one design entry with the correct version. |
| 59 | `test_leave_design_document` | F | Keep | Verifies handling of activation, no-op, missing schematic and script error. Does not execute the activation script. |
| 60 | `test_git_source_and_stamp` | S | Fix | A broken git_source returning None skips even stamp_source. Use a controlled repository and run write-once checks independently. |
| 61 | `test_header_names_the_branch_only_off_main` | S | Keep | Runs header logic for feature, detached, main, tagged and absent metadata. Exact wording is brittle but suppression matters. |
| 62 | `test_issue_card_shows_scope` | S | Fix | Tests scopeTag directly and greps its caller. Render a card and details for valid, absent and invalid scope. |
| 63 | `test_scope_is_in_the_schema_and_required_by_the_validator` | D | Keep | Real schema compatibility versus stricter validator behavior. Avoid tying error identity to the sample issue number. |
| 64 | `test_description_paragraphs` | S | Keep | Actual paragraph splitting and line breaks are exercised. Stubbed escaping proves delegation only. |

### [tests/test_fusion_units.py](../tests/test_fusion_units.py)

| # | Case | Input | Decision | What it detects or misses |
|---:|---|:---:|---|---|
| 65 | `test_every_grid_unit_lands_on_the_same_mm[mm]` | O | Keep | Identity control catches accidental double conversion and changes to IDs, layer or angle. |
| 66 | `test_every_grid_unit_lands_on_the_same_mm[mil]` | O | Keep | Observed mil wire anchors the scale against mm, including fractional width. |
| 67 | `test_every_grid_unit_lands_on_the_same_mm[inch]` | O | Keep | Independent inch values catch a missing factor of 1,000 versus mil. |
| 68 | `test_every_grid_unit_lands_on_the_same_mm[mic]` | O | Keep | Micron input protects the small-unit scale on representative fields. |
| 69 | `test_missing_unit_is_left_as_is` | F | Keep | Missing unit must preserve the row. Distinct from explicit mm and unknown units. |
| 70 | `test_unknown_unit_refuses_instead_of_guessing` | F | Keep | Unsupported unit must fail loudly and identify the offending value. |
| 71 | `test_exporter_read_normalises_every_page` | F | Fix | Queue ignores entity and offset. Reusing page one or the first unit can pass. Key responses by offset and mix units. |
| 72 | `test_wire_on_its_own_pad_is_not_trace` | F | Keep | Independent fractions cover clipping, rotation, overlap union, misses and circles. Does not test signal or layer selection. |
| 73 | `test_copper_weights_from_the_export_folder` | S | Keep | Checks absent config, named override over default and numeric layer key on a fabricated stack. |
| 74 | `test_chain_outline_orders_and_closes` | F | Keep | Fixed vertices check reordering and fallback. Add a disconnected chain with more than two segments to make ordering defects obvious. |
| 75 | `test_thermal_width_is_converted_from_mil` | F | Merge | Add thermal_width to #66 with a known expected value. Preserve this field-specific regression. |
| 76 | `test_invalid_copper_json_names_line_and_column` | S | Keep | Invalid syntax must identify location and propagate through weight application. |
| 77 | `test_trailing_commas_are_accepted_with_a_note` | S | Fix | Correct weights and line warnings matter. The note is ignored, so assert the parsed string still contains its comma. |
| 78 | `test_copper_json_values_are_checked` | S | Keep | Invalid shape, bool, zero, unknown layer and missing file distinguish errors from warnings. |
| 79 | `test_bad_copper_json_stops_the_capture_before_the_last_run_is_cleared` | S | Fix | Existing file can be altered or archived and still exist. Compare bytes and history inventory before the schematic-only step. |
| 80 | `test_bottom_side_r90_pads_follow_fusions_own_positions[True-90.0]` | F | Fix | Mirror first at 90 uses the same transform for inputs and answers. Pin pad 1 at (9.5,21) and omitted pad 3 at (12,20). |
| 81 | `test_bottom_side_r90_pads_follow_fusions_own_positions[True-270.0]` | F | Fix | Mirror first at 270 shares the circular oracle. Pin pad 1 at (10.5,19) and pad 3 at (8,20). |
| 82 | `test_bottom_side_r90_pads_follow_fusions_own_positions[False-90.0]` | F | Fix | Rotate first at 90 shares the circular oracle. Pin pad 1 at (10.5,19) and pad 3 at (8,20). |
| 83 | `test_bottom_side_r90_pads_follow_fusions_own_positions[False-270.0]` | F | Fix | Rotate first at 270 shares the circular oracle. Pin pad 1 at (9.5,21) and pad 3 at (12,20). |
| 84 | `test_orders_agree_at_0_and_180_and_top_parts_have_one` | F | Fix | Top coordinate is independent. Both bottom orders can agree while wrong. Pin pad 1 at (1,0.5) and (-1,-0.5) respectively. |

### [tests/test_kicad_export.py](../tests/test_kicad_export.py)

| # | Case | Input | Decision | What it detects or misses |
|---:|---|:---:|---|---|
| 85 | `test_kicad9` | K | Keep | Ordinal references must yield exact pad, segment, via and zone identities plus 20 mm and one via. |
| 86 | `test_kicad10` | K | Fix | Real parser and totals, but zone is unchecked and nonzero pad IDs can be swapped. Resolve every ID back to its expected name. |
| 87 | `test_pad_transform` | K | Keep | Independent coordinates catch reversed screen rotation and a second backside flip. |
| 88 | `test_classification_and_nets` | K | Fix | Explicit GND matches no pattern, so precedence is untested. Override a matching USART net and restore globals even on failure. |
| 89 | `test_geometry` | K | Keep | Notch distance, intersection, holes and keepout results are concrete. Split by failure domain for diagnosis. |
| 90 | `test_arcs_pad_layers_vias_in_pads` | K | Keep | Analytic arc length and positive and negative via intersections across layers and rotations check exported JSON. |

### [tests/test_native_platform.py](../tests/test_native_platform.py)

| # | Case | Input | Decision | What it detects or misses |
|---:|---|:---:|---|---|
| 91 | `test_native_host_never_runs_ip_route` | P | Keep | Native loopback with a fail-on-probe sentinel catches unwanted gateway discovery. |
| 92 | `test_wsl_host_falls_back_to_gateway` | P | Keep | Refusal triggers gateway when present and loopback otherwise. Add successful loopback control. |
| 93 | `test_gateway_lookup_without_ip_binary` | P | Keep | Missing executable must degrade gracefully. Distinct from mocking the gateway result in #92. |
| 94 | `test_unreachable_fusion_raises_bridge_error_with_hint` | P | Keep | Refused HTTP request goes through bridge error translation and verifies actionable guidance. |
| 95 | `test_setup_hint_fits_platform` | P | Keep | Native versus WSL troubleshooting is a user-facing distinction. Avoid locking incidental phrasing. |
| 96 | `test_default_share_dir` | P | Keep | Environment override and platform-specific fallbacks have independent expected paths. |
| 97 | `test_to_fusion_path` | P | Keep | Tests drive conversion, invalid share location and unsafe quoting plus native paths. |
| 98 | `test_image_commands_native_windows` | F | Keep | Windows-only dispatch checks stale-file removal, spaces, separators and used layers. Fake PNGs cannot prove Fusion rendering. |
| 99 | `test_stage_ulps_native` | P | Fix | Same glob on both sides can be empty. Require known entry points and compare staged bytes to sources. |
| 100 | `test_validate_json_exit_codes` | P | Keep | Real subprocess checks success, schema failure and malformed JSON. Name the required key instead of relying on insertion order. |
| 101 | `test_gen_context_matches_committed_bundle` | D | Keep | Byte equality detects stale generated material in the working tree. Does not validate bundle meaning or committed HEAD. |
| 102 | `test_find_claude_rejects_batch_shim` | P | Keep | Distinct missing executable and Windows batch-shim refusal paths. |
| 103 | `test_summarize_never_dumps_json` | P | Keep | Checks suppression of null, nested JSON and empty results plus cost formatting and structured output. |
| 104 | `test_validate_json_one_line_and_only` | P | Fix | Invalid sibling is useful only if default discovery sees it. Show default failure then targeted success and verify actual line count. |
| 105 | `test_run_review_pipeline` | S | Fix | Real validation and report creation are valuable. Expected prompt and permissions reuse production values, date comes from actual command. Freeze date and check independent arguments and report content. |
| 106 | `test_reviewer_may_run_the_validator` | P | Keep | Explicit validator permissions and command path catch policy drift. Does not demonstrate that a reviewer ran the validator. |
| 107 | `test_repair_verdicts` | P | Keep | Fixed examples distinguish valid, repairable, unknown and absent verdicts and preserve notes. |
| 108 | `test_run_review_repairs_a_bad_verdict_and_still_reports` | S | Keep | Verifies repair is wired before validation and persists to disk. Complements unit-level #107. |
| 109 | `test_run_review_stops_on_invalid_findings` | S | Keep | Invalid schema must stop report generation. Assert validation diagnostics to exclude unrelated subprocess failure. |
| 110 | `test_run_review_claude_failure_and_detection` | S | Keep | Preserves runner exit status and prevents invocation for missing design. Separate these failure paths for clarity. |
| 111 | `test_run_review_captures_the_fusion_design` | S | Fix | Exercises selection after fake capture, but calls capture_from_fusion directly. Drive main without flags to prove default capture and inspect exact paths. |
| 112 | `test_run_review_stops_before_spending_when_fusion_is_down` | P | Keep | Failed ping must stop before paid runner. Assert capture was also skipped. |
| 113 | `test_run_review_rejects_a_name_fusion_does_not_have_open` | S | Keep | Explicit project differing from fake active design must abort. |
| 114 | `test_run_review_no_capture_env` | P | Fix | Helper forces --no-capture, masking the environment variable. Invoke main without that flag and compare against an unset control. |
| 115 | `test_run_review_scope_sch_skips_the_board_capture` | S | Fix | Verifies arguments only. Fake writes a board unconditionally. Run cmd_all with spies that fail on any board work and check stale files. |
| 116 | `test_run_review_scope_prompts` | P | Keep | Separate prompt contracts for schematic, board and full review. Does not prove actual capture scope. |
| 117 | `test_partial_review_note_comes_first_and_help_lists_scopes` | P | Keep | First output before an induced failure is meaningful. Relax exact help spacing and issue-number checks. |
| 118 | `test_design_review_command_prints_the_note_first` | D | Delete | Substrings in Markdown cannot establish execution order. #117 covers CLI behavior. If command instructions need a contract, check section order separately. |
| 119 | `test_run_review_scope_brd_needs_a_board` | S | Keep | Board-only request without board must fail before invoking the runner. |

### [tests/test_ping_active_design.py](../tests/test_ping_active_design.py)

| # | Case | Input | Decision | What it detects or misses |
|---:|---|:---:|---|---|
| 120 | `test_design_tab_names_its_own_schematic` | F | Keep | Deliberate disagreement between selected project and reads catches wrong-design selection. |
| 121 | `test_design_tab_without_schematic_is_not_ok` | F | Keep | Project without schematic must return failure and no success text. |
| 122 | `test_schematic_tab_uses_reads` | F | Fix | Both names say Other and every entity returns one item. Use conflicting names, entity-specific rows and a nontrivial count. |
| 123 | `test_warns_when_the_selected_design_is_uncertain[None]` | F | Keep | Script failure must warn but allow fallback. Check recovered design as well. |
| 124 | `test_warns_when_the_selected_design_is_uncertain[tab1]` | F | Keep | Known unsupported tab must also warn. Require tab-specific guidance to distinguish it from script failure. |

### [tests/test_schematic_notes.py](../tests/test_schematic_notes.py)

| # | Case | Input | Decision | What it detects or misses |
|---:|---|:---:|---|---|
| 125 | `test_free_text_kept_with_its_sheet_number` | F | Keep | Nonmatching sheet ID and number prove the join. Output fields are explicit. |
| 126 | `test_symbol_package_board_and_empty_text_left_out` | F | Keep | Mixed owners with a positive survivor catch both overfiltering and leaked labels. |
| 127 | `test_sorted_by_sheet_then_top_to_bottom` | F | Keep | Interleaved sheets and heights plus unknown sheet test ordering and fallback. Add an equal-height tie. |
