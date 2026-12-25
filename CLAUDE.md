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

## Running a review

Run `/design-review [sch|brd] [path/to/Project.kicad_pro]` (`.claude/commands/design-review.md`) or `python tools/run_review.py`, and follow `docs/REVIEWER_INSTRUCTIONS.md`: it holds everything a review needs. Nothing below this section is needed to run one.

Do **not** read `review_instructions.txt` from Claude Code. The bundle (~260KB / 5700 lines) is intended for single-file upload to a web AI and exceeds Claude Code's per-file `Read` limit. The source files are the truth; the bundle is a concatenation of them.

## Working on the framework

Details load on their own when you touch the files they cover (`.claude/rules/`, path-scoped; a review only runs those tools, so it doesn't load them):

- `.claude/rules/fusion-capture.md` — the Fusion bridge and direct capture: Fusion's quirks, learned the hard way.
- `.claude/rules/kicad-capture.md` — `kicad_capture.py` / `kicad-export.py` and kicad-cli.
- `.claude/rules/exports-and-history.md` — export folder and file names, `history/`, `exports/_shared/`, component types.
- `.claude/rules/review-pipeline.md` — `run_review.py`, `validate_findings.py`, `gen_report.py`, the review proof, the reviewer paths, the findings file structure, the JSON schemas.
- `.claude/rules/tests-ci.md` — the test suite, `tests/staging.py`, CI.
- The `add-kb-content` skill (`.claude/skills/add-kb-content/`) — new ontology rules, examples and KB sections, YouTube transcripts. **Every KB addition from external material needs a `**Source:**` attribution line**; the skill says how.

Read a rule file yourself when a change reaches its area without touching its files.

**Keep the rules' `paths:` up to date.** A rule only loads for the files its `paths:` names, so:

- **A new file** (tool, test, fixture, schema, doc, command, workflow) goes into the `paths:` of every rule whose area it belongs to, in the same change; a test goes into its area's rule too, not just `tests-ci.md`. A new area gets its own rule file, listed above. A knowledge-base tool or test (as `tools/yt-transcript.py`) belongs to the `add-kb-content` skill instead: name it there and in the test's `IN_THE_SKILL`.
- **A renamed or removed file** is renamed or removed there too.
- **New facts** go in the rule for their area, not back into this file, unless every session needs them.
- **Never let `paths:` match a file a review reads:** (read a pattern without `/`, such as `requirements.txt`, as matching that name in any folder: the stricter reading) `docs/REVIEWER_INSTRUCTIONS.md`, `ontology/`, `examples/`, the KB markdown, `tests/findings_schema.json`, `tests/sample_findings.json`, `exports/`. A review would then load framework detail it doesn't need. Running a tool doesn't load its rule; reading the file does.

`tests/test_rules_paths.py` checks the first, second and last of these: every tool, root script, test, fixture, schema, doc, slash command and workflow is named by a rule, the skill or its list of exceptions; no glob is stale; no rule matches a file a review reads. It reads globs that stricter way.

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

### Tests
```bash
python -m pytest -q tests
```

## Standing Rule: Apply Every Change Project-Wide

**Every requested change is applied to the whole project, not just the file it was noticed in.** Before calling a change done:

1. Search the whole repo (code, `gen_context.sh` and its `.py` port, the ULPs and the KiCad exporter, docs, README, tests, configs, and the guidance in `.claude/rules/` and `.claude/skills/`) for every other place the same value, default or pattern appears, and change those too. The pairs that drift: `gen_context.py` / `gen_context.sh`, `fusion_export.py` / `fusion-electronics-export.ulp` / `kicad-export.py`, and code / `docs/REVIEWER_INSTRUCTIONS.md` / README. If a place deliberately stays different, say so.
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
