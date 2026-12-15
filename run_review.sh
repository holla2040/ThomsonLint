#!/usr/bin/env bash

# ThomsonLint non-interactive review pipeline
#
# Usage:
#   ./run_review.sh                    # auto-detect project from exports/
#   ./run_review.sh MySpecialProject   # explicit project name
#
# Environment:
#   THOMSONLINT_MODEL   Claude model to use (default: opus, the current Opus)
#   THOMSONLINT_BUDGET  Max spend in USD per run (default: 10 [dollars])
#
# Requirements: claude (Claude Code CLI), python3, jq
#
#  What the script does, in order:
#
#  1. Auto-detects project name from any exports/*-thomson-export-sch.json file
#  2. gen_context.sh > review_instructions.txt — regenerates the knowledge base prompt (as required by CLAUDE.md pre-commit rule)
#  3. claude --print in non-interactive mode, with:
#    - --allowedTools "Read,Write,WebSearch,WebFetch,Bash(curl:*),Bash(wget:*),Bash(python3 tools/validate_findings.py:*)" — Claude reads the schematic/board exports, writes findings to `exports/`, web-searches and fetches missing datasheets, uses curl/wget to save datasheet PDFs in exports/_shared/datasheets/, and runs the validator on its own findings.
#    - --output-format json — structured JSON envelope for reliable parsing
#    - --json-schema $(cat tests/findings_schema.json) — constrains output to exactly the findings schema
#    - --no-session-persistence — no session saved to disk (clean for automation)
#    - --max-budget-usd 10 — hard spend cap per run
#  4. jq -r '.result' — extracts Claude's response from the CLI JSON envelope
#  5. Repairs evidence verdicts outside the schema's list (run_review.py's repair_file), then
#     python3 validate_json.py --only <these findings> — validates against schema; then tools/validate_findings.py lists
#     what the reviewer left unfixed (a warning: the review is kept)
#  6. python3 tools/gen_report.py — generates the HTML report
#
#  Tunable via environment variables:
#
#  ┌────────────────────┬─────────────────┬────────────────────────────────────────┐
#  │      Variable      │     Default     │                Purpose                 │
#  ├────────────────────┼─────────────────┼────────────────────────────────────────┤
#  │ THOMSONLINT_MODEL  │ opus            │ Swap to sonnet for faster/cheaper runs │
#  ├────────────────────┼─────────────────┼────────────────────────────────────────┤
#  │ THOMSONLINT_BUDGET │ 10              │ Hard USD cap; run aborts if exceeded   │
#  └────────────────────┴─────────────────┴────────────────────────────────────────┘
#
#  Example with overrides:
#  THOMSONLINT_MODEL=sonnet THOMSONLINT_BUDGET=15 ./run_review.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "${SCRIPT_DIR}"

MODEL="${THOMSONLINT_MODEL:-opus}"
MAX_BUDGET="${THOMSONLINT_BUDGET:-10}"

# ── 1a. Detect project from exports/ ────────────────────────────────────────
if [[ -n "${1:-}" ]]; then
    PROJECT="${1}"
    SCH="exports/${PROJECT}-thomson-export-sch.json"
    BRD="exports/${PROJECT}-thomson-export-brd.json"
else
    shopt -s nullglob
    sch_files=(exports/*-thomson-export-sch.json)
    shopt -u nullglob

    case ${#sch_files[@]} in
        0) echo "ERROR: No *-thomson-export-sch.json found in exports/"; exit 1 ;;
        1) SCH="${sch_files[0]}" ;;
        *) echo "ERROR: Multiple projects in exports/. Pass the project name as the first argument."; exit 1 ;;
    esac

    [[ -z "${SCH:-}" ]] && { echo "ERROR: No *-thomson-export-sch.json found in exports/"; exit 1; }
    BRD="${SCH/%-sch.json/-brd.json}"
    PROJECT=$(basename "${SCH}" -thomson-export-sch.json)
fi

[[ -f "${SCH}" ]] || { echo "ERROR: Schematic not found: ${SCH}"; exit 1; }
[[ -f "${BRD}" ]] || { echo "ERROR: Board file not found: ${BRD}"; exit 1; }

# ── 1b. Make sure that required commands is in the path ─────────────────────
missing_cmd=false
for cmd in jq claude; do
    if ! which "${cmd}" 2>&1 > /dev/null; then
        echo "ERROR: Missing command '${cmd}'. Please install and try again."
        missing_cmd=true
    fi
done
if "${missing_cmd}"; then
    exit 1
fi

# ── 2. Regenerate review instructions and output base information ───────────
echo "[1/5] Regenerating review_instructions.txt..."
./gen_context.sh > review_instructions.txt

REVIEW_DATE="$(date +%Y-%m-%d)"
FINDINGS="exports/${PROJECT}-findings.json"
REPORT="exports/${PROJECT}-review.html"

echo "[2/5] Project : ${PROJECT}"
echo "      Date    : ${REVIEW_DATE}"
echo "      Model   : ${MODEL}"
echo "      Budget  : \$${MAX_BUDGET}"

# ── 3. Run AI review ─────────────────────────────────────────────────────────
echo "[3/5] Running AI review (this may take a few minutes)..."

# Findings left from an earlier run must not pass for this run's. They are put
# back if this run writes none.
if [ -e "${FINDINGS}" ]; then mv -f "${FINDINGS}" "${FINDINGS}.previous"; fi

PROMPT="Follow the instructions in review_instructions.txt exactly. \
Read and analyse exports/${PROJECT}-thomson-export-sch.json \
and exports/${PROJECT}-thomson-export-brd.json. \
Save datasheets in exports/_shared/datasheets/. \
Write the findings to ${FINDINGS} and run 'python3 tools/validate_findings.py ${FINDINGS}'; \
fix every problem it reports and re-run it until it passes. \
Output a JSON object matching tests/findings_schema.json. \
Set project_name to '${PROJECT}' and review_date to '${REVIEW_DATE}'."

RC=0
claude --print "${PROMPT}" \
    --allowedTools "Read,Write,WebSearch,WebFetch,Bash(curl:*),Bash(wget:*),Bash(python3 tools/validate_findings.py:*)" \
    --model "${MODEL}" \
    --output-format json \
    --json-schema "$(cat tests/findings_schema.json)" \
    --no-session-persistence \
    --max-budget-usd "${MAX_BUDGET}" \
    > exports/.claude.output || RC=$?

if [ "${RC}" -ne 0 ]; then
    # E.g. the budget ran out. Keep findings that were already written.
    if ! jq -e 'type == "object"' "${FINDINGS}" > /dev/null 2>&1; then
        rm -f "${FINDINGS}"
        if [ -e "${FINDINGS}.previous" ]; then mv -f "${FINDINGS}.previous" "${FINDINGS}"; fi
        echo "ERROR: claude stopped (exit code ${RC}, see exports/.claude.output) without findings."
        exit "${RC}"
    fi
    echo "      WARNING: claude stopped early (exit code ${RC}, see exports/.claude.output), but had"
    echo "      written its findings; reporting those. They may be incomplete."
else
    # Generate a summary of findings on the console.
    jq -r 'if .result then .result else (. | tostring) end' exports/.claude.output
fi

# Sometimes Claude doesn't generate the output! So do it ourselves from the raw output
# Fix for:
# - HTML report: not generated (python tools/gen_report.py was blocked for approval;
#                run it manually with `python tools/gen_report.py exports/<project_name>-findings.json --output exports/`)
#       Findings : exports/Actuator_Controller-findings.json
# Not sure why it's blocked, or how to unblock it :(.
[ ! -e "${FINDINGS}" ] && \
    jq -r '.structured_output' < exports/.claude.output > "${FINDINGS}"

if ! jq -e 'type == "object"' "${FINDINGS}" > /dev/null 2>&1; then
    rm -f "${FINDINGS}"
    if [ -e "${FINDINGS}.previous" ]; then mv -f "${FINDINGS}.previous" "${FINDINGS}"; fi
    echo "ERROR: the reviewer produced no findings; nothing was reported."
    exit 1
fi
rm -f "${FINDINGS}.previous"
echo "      Findings : ${FINDINGS}"

# ── 4. Validate these findings (not every design's) ──────────────────────────
echo "[4/5] Validate findings report..."
# One non-standard verdict must not cost the whole report.
python3 -c 'import sys; sys.path.insert(0, "tools"); import run_review
for line in run_review.repair_file(run_review.Path(sys.argv[1])): print("      Repaired " + line)' "${FINDINGS}"
python3 validate_json.py --only "${FINDINGS}"
if ! COVERAGE="$(python3 tools/validate_findings.py "${FINDINGS}" 2>&1)"; then
    echo "      WARNING: the validator rejects these findings; treat them with care:"
    grep '^  X ' <<< "${COVERAGE}" || tail -n 1 <<< "${COVERAGE}"
fi

# ── 5. Generate HTML report ──────────────────────────────────────────────────
echo "[5/5] Generating HTML report..."
python3 tools/gen_report.py "${FINDINGS}" --output exports/

echo ""
echo "Done — open '${REPORT}' in a browser to triage findings."
exit "${RC}"
