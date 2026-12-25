---
paths:
  - "tools/run_review.py"
  - "tools/validate_findings.py"
  - "tools/gen_report.py"
  - "tools/review_proof.py"
  - "tools/gen_context.py"
  - "tests/test_gen_context.py"
  - "gen_context.sh"
  - "validate_json.py"
  - "tests/review_proof_schema.json"
  - "tests/ontology_schema.json"
  - "tests/examples_schema.json"
  - "tests/test_review_proof.py"
  - "tests/test_report_browser.py"
  - "tests/test_native_platform.py"
  - "tests/test_archive_and_validation.py"
  - "tests/test_part_data_rules.py"
  - "tests/test_schematic_notes.py"
  - "tests/staging.py"
  - ".claude/commands/design-review.md"
  - "CONTRIBUTING.md"
  - ".github/pull_request_template.md"
---
# Review pipeline: working on it

Loaded when working on the review tools. The reviewer's own instructions are `docs/REVIEWER_INSTRUCTIONS.md`; this is how the tools behind it work.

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

- **Web AI with single-file upload (Gemini, Claude.ai, ChatGPT, etc.) — untested.** The `review_instructions.txt` bundle is produced by `tools/gen_context.py` (or `gen_context.sh`), which concatenates `docs/REVIEWER_INSTRUCTIONS.md` with the three knowledge base files. The maintainers have not validated this path; treat as experimental.

The reviewer-facing flow (inputs, outputs, prompts) is documented in README.md §5 "Running a Review".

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
