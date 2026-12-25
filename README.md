# AI Hardware Design Review Framework

## TL;DR

```bash
git clone git@github.com:holla2040/ThomsonLint.git
cd ThomsonLint
```

**Fusion Electronics:**

> **Live capture:** with the design open in Fusion, Claude Code can pull the export data itself (all sheets, board, stackup, images) — no manual ULP run. Enable it once via [Reading from Fusion Electronics](#reading-from-fusion-electronics), then just `/design-review`. The manual steps below remain available as the fallback.

1. Open your circuit design in Fusion Electronics.
2. From **both** the schematic editor and the board editor, run:
   ```
   RUN fusion-electronics-all.ulp
   ```
   One command per editor produces the JSON connectivity export, layer stackup JSON (board only), and high-resolution image renders. To customise output paths or DPI, run the three underlying ULPs ([fusion-electronics-export.ulp](./tools/fusion-electronics-export.ulp), [fusion-electronics-stackup.ulp](./tools/fusion-electronics-stackup.ulp), and [fusion-electronics-images.ulp](./tools/fusion-electronics-images.ulp)) directly — see [Reading from Fusion Electronics](#reading-from-fusion-electronics).

**KiCad 9 / 10:**

> With KiCad installed, Claude Code captures the project itself (exports, a fresh ERC and DRC, the stackup with copper weights, schematic, layer and 3D renders) through `kicad-cli`: type `/design-review path/to/MyProject.kicad_pro`. See [Step 1 (Alternative)](#step-1-alternative-export-design-data-from-kicad-9--10).

1. Or capture it yourself: `python tools/kicad_capture.py all path/to/MyProject.kicad_pro` (without KiCad installed, `python tools/kicad-export.py path/to/MyProject.kicad_pro` writes the two JSON exports only)

**Then** [run Claude Code](#step-3-start-a-claude-code-review-session) from the repo root and type `/design-review` at the prompt:

**`/design-review`**

(Fallback if the skill is unavailable: Read [REVIEWER_INSTRUCTIONS.md](./docs/REVIEWER_INSTRUCTIONS.md) and follow it to review my design in exports/. Please begin the review.)

(A pre-generated [review_instructions.txt](./review_instructions.txt) bundle is also produced for single-file upload to web AIs like Gemini, but that workflow has not been tested — see [Running a Review](#5-running-a-review).)

---

## Prerequisites

The tools run natively wherever Fusion runs — **Windows** (PowerShell) and **macOS** — with the same commands on both. No WSL is needed (see [Running under WSL2](#running-under-wsl2-legacy) if you still use it).

- **Python 3.10+**
- **KiCad 9 or 10** for KiCad reviews — its `kicad-cli` is found on PATH, in the standard install folder, or through `KICAD_CLI`
- **jsonschema** (validation and report generation), **Pillow** (preview images) and **PyMuPDF** (KiCad renders) — install into a virtual environment from the repo root:
  ```powershell
  # Windows (PowerShell)
  py -m venv .venv
  .venv\Scripts\Activate.ps1
  python -m pip install -r requirements.txt
  ```
  ```bash
  # macOS
  python3 -m venv .venv
  source .venv/bin/activate
  python -m pip install -r requirements.txt
  ```
  With the venv active, `python` below means the venv's interpreter on either platform. `pytest` is only needed to run the tests in `tests/`.

### Automated run script

[run_review.py](./tools/run_review.py) runs the whole review non-interactively. It first captures the design open in Fusion (`fusion_bridge.py ping`, then `fusion_export.py all --run-erc --run-drc`) and reviews the folder that capture wrote; if Fusion does not answer, it stops before anything is spent:
   ```bash
   python tools/run_review.py
   ```

Naming the design makes it check that Fusion has that design open:
   ```bash
   python tools/run_review.py MySpecialProject
   ```

For a KiCad project, `--kicad` (or `THOMSONLINT_KICAD_PROJECT`) captures that project with `kicad_capture.py all` instead of Fusion; it stops before anything is spent if `kicad-cli` is missing or fails:
   ```bash
   python tools/run_review.py --kicad path/to/MyProject.kicad_pro
   ```

To review exports you made yourself (the manual ULP path), skip the capture with `--no-capture` or `THOMSONLINT_NO_CAPTURE=1`; the design then comes from `exports/`, and must be named if there is more than one:
   ```bash
   python tools/run_review.py --no-capture MySpecialProject
   ```

It needs the `claude` command (Claude Code CLI) on your PATH. The model and spend cap come from `THOMSONLINT_MODEL` / `THOMSONLINT_BUDGET` (US dollars). If the model is an alias such as `opus`, the model it stands for is shown next to it when your Claude Code can tell (2.1.197 or later); otherwise the models the run used are listed afterwards. If Claude stops early, the script prints why; when the budget ran out, set `THOMSONLINT_BUDGET` higher. If a run's findings can't be used, they are set aside as `<project>-findings.json.rejected` and the ones that were in the folder before are put back (with a capture, those are in `history/`).

## 1. Project Overview

This repository hosts a knowledge and rule framework designed to empower AI models with the specialized expertise required for comprehensive hardware design reviews. The goal is to provide a structured, machine-readable, and human-readable set of resources that enable an AI to analyze and identify potential issues in hardware designs, including schematics and PCB layouts.

The framework is built upon three core components:

1.  **[Ontology](./ontology/ontology.json):** A machine-readable JSON file that defines a rich set of rules, domains, severity levels, and failure modes for hardware design. This forms the core of the AI's knowledge base.
2.  **[Knowledge Base](./docs/AI_Hardware_Design_Review_KnowledgeBase.md):** A human-readable Markdown file that provides detailed explanations, appendices, and context for the rules defined in the ontology.
3.  **[Examples](./examples/examples.json):** A collection of practical examples, both good and bad, that map to the rules in the ontology. These can be used for training, testing, and validating the AI's understanding of the rules.

## 2. Why "ThomsonLint"?

The name pays homage to **J.J. Thomson**, who discovered the electron in 1897 through his experiments with cathode rays at the Cavendish Laboratory in Cambridge, England. He demonstrated that cathode rays were composed of negatively charged particles much smaller than atoms, which he called "corpuscles" (later renamed electrons). He won the Nobel Prize in Physics in 1906 for this discovery.

Just as Thomson revealed the fundamental building blocks of electrical circuits, this project aims to uncover the fundamental issues in hardware designs—catching the small problems that can have big consequences.

## 3. Project Status

The initial development phase of this project is complete. All tasks outlined in the [TODO.md](./TODO.md) file have been implemented, resulting in a comprehensive and well-structured framework for AI-assisted hardware design review.

## 4. Repository Contents

The repository is organized as follows:

-   [README.md](./README.md): This file, providing an overview of the project.
-   [LICENSE](./LICENSE): The project's license.
-   [CONTRIBUTING.md](./CONTRIBUTING.md): Guidelines for contributing to the project.
-   [TODO.md](./TODO.md): The completed task list for the initial development phase.
-   [ontology/ontology.json](./ontology/ontology.json): The core machine-readable ontology of hardware design rules.
-   [examples/examples.json](./examples/examples.json): A set of example hardware design scenarios for training and testing.
-   [docs/REVIEWER_INSTRUCTIONS.md](./docs/REVIEWER_INSTRUCTIONS.md): The single source of truth for how a review is conducted; consumed by both Claude Code and the bundled web-AI workflow.
-   [docs/AI_Hardware_Design_Review_KnowledgeBase.md](./docs/AI_Hardware_Design_Review_KnowledgeBase.md): A detailed, human-readable knowledge base.
-   [docs/KiCad_Review_Guide.md](./docs/KiCad_Review_Guide.md): Usage guide for the KiCad 9 / 10 export workflow.
-   [docs/Multi_Agent_Reasoning_Spec.md](./docs/Multi_Agent_Reasoning_Spec.md): A specification for a conceptual multi-agent reasoning architecture.
-   [tests/ontology_schema.json](./tests/ontology_schema.json): A JSON schema for validating [ontology.json](./ontology/ontology.json).
-   [tests/examples_schema.json](./tests/examples_schema.json): A JSON schema for validating [examples.json](./examples/examples.json).
-   [tests/findings_schema.json](./tests/findings_schema.json): A JSON schema for validating findings JSON files produced by a review.
-   [tests/review_proof_schema.json](./tests/review_proof_schema.json): Every field the review proof may hold.
-   [tests/sample_findings.json](./tests/sample_findings.json): A worked example demonstrating issues, verified_checks, cross_checks, and image / stackup evidence rows.
-   [tools/fusion-electronics-all.ulp](./tools/fusion-electronics-all.ulp): Wrapper ULP — recommended entry point. Chains the three exporters below in the right order based on the current editor, so the user runs only one command per editor.
-   [tools/fusion-electronics-export.ulp](./tools/fusion-electronics-export.ulp): ULP that exports schematic and board connectivity/placement to JSON. Run from each editor.
-   [tools/fusion-electronics-stackup.ulp](./tools/fusion-electronics-stackup.ulp): ULP that exports the layer stack (copper ordering, used-vs-unused layers) to JSON. Run from the board editor.
-   [tools/fusion-electronics-images.ulp](./tools/fusion-electronics-images.ulp): ULP that renders the schematic sheets and per-layer board images as high-resolution PNGs (300 DPI schematic / 1200 DPI board defaults). Run from each editor.
-   [tools/kicad_capture.py](./tools/kicad_capture.py): KiCad 9 / 10 capture through `kicad-cli`: the same exports, ERC / DRC, stackup (copper weight from the board's own stackup), renders and run history as the Fusion capture.
-   [tools/kicad-export.py](./tools/kicad-export.py): Standalone Python script (no KiCad install needed) that writes the schematic and board JSON of a KiCad 9 / 10 project; `kicad_capture.py` uses its parser.
-   [tools/yt-transcript.py](./tools/yt-transcript.py): Pulls a YouTube video transcript (via yt-dlp) with creator metadata in the header, as raw material for knowledge-base additions. See the `add-kb-content` skill ([.claude/skills/add-kb-content/SKILL.md](./.claude/skills/add-kb-content/SKILL.md)), "Ingesting YouTube Content" — KB additions derived from a video must credit the creator (their homepage info feeds the `**Source:**` line).
-   [tools/validate_findings.py](./tools/validate_findings.py): Coverage validator — schema-checks the findings JSON, lists every input in the design's folder, and every shared datasheet for a part it places, not cited in any `evidence[].source`, flags missing required fields, and rejects issues about a datasheet file or claiming a fuse rating or part number is missing when the part's attributes hold it. Mandatory gate before generating the HTML report.
-   [tools/gen_report.py](./tools/gen_report.py): Generates the self-contained HTML review report from findings JSON; embeds image evidence as inline thumbnails.
-   [tools/review_proof.py](./tools/review_proof.py): Writes the review proof for pull requests (run by `gen_report.py`); on its own, prints the hash of an export folder.
-   [tools/fusion_bridge.py](./tools/fusion_bridge.py) / [tools/fusion_export.py](./tools/fusion_export.py): Live capture from a running Fusion session (see [Reading from Fusion Electronics](#reading-from-fusion-electronics)).
-   [tools/run_review.py](./tools/run_review.py): Non-interactive review pipeline.
-   [validate_json.py](./validate_json.py): A Python script for validating the JSON files against their schemas; exits non-zero if any file fails.
-   [tools/gen_context.py](./tools/gen_context.py): Generates the review instructions file ([gen_context.sh](./gen_context.sh) is the original bash version; both produce identical output).
-   [requirements.txt](./requirements.txt): Python dependencies (`jsonschema`).
-   [review_instructions.txt](./review_instructions.txt): Pre-generated file containing the complete knowledge base and AI instructions. Ready to use immediately.

## 5. Running a Review

This section is for the person reviewing a board. It lists the exact inputs the AI needs and the exact outputs a complete review produces. Claude Code is the only driver path that has been tested end-to-end; a single-file-upload bundle is provided for web AIs but that workflow has not been validated.

### Inputs

Reviewer procedure (read by the AI):

-   [docs/REVIEWER_INSTRUCTIONS.md](./docs/REVIEWER_INSTRUCTIONS.md) — the single source of truth for how a review is conducted. Step 1 of this file directs the AI to read the framework knowledge base.

Framework knowledge (loaded by the AI per Step 1 of [REVIEWER_INSTRUCTIONS.md](./docs/REVIEWER_INSTRUCTIONS.md)):

-   [ontology/ontology.json](./ontology/ontology.json) — rule definitions
-   [examples/examples.json](./examples/examples.json) — worked examples mapped to rules
-   [docs/AI_Hardware_Design_Review_KnowledgeBase.md](./docs/AI_Hardware_Design_Review_KnowledgeBase.md) — explanations and appendices

Design data lives in **one folder per design**, `exports/<design>/`. Live capture (`tools/fusion_export.py`), the KiCad capture (`tools/kicad_capture.py`) and `tools/kicad-export.py` create it, named after the Fusion design minus a trailing `sch` / `brd` (`comet sch` + `comet brd` → `exports/comet/`) or after the KiCad project (`Motor Controller.kicad_pro` → `exports/Motor_Controller/`), so reviews of different designs never mix and nothing needs deleting between them. The export folder always holds the **latest run**. `exports/<design>/history/<timestamp>/` holds a **copy of each run** — exports, images, previews, findings, report and review proof: its report shows that run's images and version, never another run's. Datasheet PDFs are not copied into it. The capture copies its files there when it finishes and `tools/gen_report.py` adds the findings, report and review proof; a new capture also re-checks that the previous run is copied before replacing its files (datasheets you added stay put). `<timestamp>` is when the run was captured: the latest `export_date` in its export JSONs (`YYYYMMDD-HHMM00`). Every export JSON and the findings file carry that `export_date` key in the same format (the DRC export's older `generated` and the findings' `review_date` remain for existing readers). Reviewer-sized copies of the renders go to `exports/<design>/preview/`. A legacy flat `exports/` (e.g. from the manual ULP path) still works.

A live capture's folder name has `_` for every character that isn't a letter, digit, `-` or `_`; its export files keep most of them (a design called `Motor (Left/2)` has the folder `exports/Motor__Left_2_/` and files like `Motor_(Left_2)_sch-thomson-export-sch.json`). Two designs whose names differ only in such characters share a folder name. So does one design before and after such a rename. A capture then leaves the other name's exports alone and warns you; move them to a folder of their own, with the findings and report if those are theirs. Until you do, findings and reports are copied to `history/<timestamp>-review/` without exports, because the folder can't say which design they describe.

**Files shared by all designs** live in `exports/_shared/`:

-   `datasheets/` — one copy of each datasheet, keyed by the part number in its name (`<DeviceType> - <PartNumber> - <Package> - <LCSC>.pdf`). Reviews look here first and save what they fetch here. Two LCSC numbers for one part number count as two parts. The same datasheet in a design's own folder takes precedence for that design. To move datasheets you already have: `python tools/shared_files.py` lists what would move, `--apply` moves it. Nothing is overwritten, and other PDFs (stackups, pinouts) stay with their design. Older findings files still name the old location, and where two designs had the same file under different names, one of the names; re-validating such a file may ask for the citation again.
-   `copper.json` — copper weights for live Fusion captures (the manual ULPs and `kicad-export.py` don't read it; `kicad_capture.py` takes them from the board's stackup), e.g. `{"default_oz": 1, "layers": {"Top": 2, "Route2": 4}}`. A `copper.json` in a design's own folder overrides it layer by layer. Each layer takes the first weight found: the design's layer entry, the design's `default_oz`, the shared layer entry, the shared `default_oz`. So leave `default_oz` out of a design's file if the other layers should come from the shared one.

Design data (in the export folder):

-   `<project>-thomson-export-sch.json` — schematic export (Fusion capture or ULP, `tools/kicad_capture.py` or `tools/kicad-export.py`)
-   `<project>-thomson-export-brd.json` — board export (same source as above)
-   `<project>-thomson-export-stack.json` — layer stack (Fusion capture or `fusion-electronics-stackup.ulp`; `tools/kicad_capture.py`); copper ordering + used-vs-unused layers, and from KiCad the whole physical stackup with copper thickness, dielectrics and design rules
-   `<project>-thomson-export-erc.json`, `<project>-thomson-export-drc.json` — ERC and DRC results (Fusion capture, or a fresh `kicad-cli` run)
-   `<project>-img-sch-p<N>.png` — one PNG per schematic sheet at 300 DPI (Fusion `fusion-electronics-images.ulp`)
-   `<project>-img-silk-top.png`, `<project>-img-silk-bot.png` — silkscreen renders at 1200 DPI
-   `<project>-img-cu-L<num>-<name>.png` — per-copper-layer renders at 1200 DPI (traces + filled pours + airwires + restrict zones)
-   From KiCad, the same PNG renders (`-img-sch-p<N>.png`, `-img-silk-top/bot.png`, `-img-cu-L<N>-<layer>.png` with layers numbered top to bottom), plus `-img-3d-top/bottom.png` (3D views); `preview/` holds a reviewer-sized copy of each
-   `*.pdf` / `*.PDF` — stackup or pinout PDFs for this design, and any datasheet that should override the shared one

Every input above is hard-gated by [validate_findings.py](./tools/validate_findings.py): any file present but not cited in some `evidence[].source` causes review failure, and so does an uncited shared datasheet for a part the design places. The case-insensitive match also catches uppercase `.PDF` / `.PNG`.

### Driver path (tested)

**Claude Code (CLI, in this repo)** — read the reviewer instructions directly. From the repo root run `claude` and type:

> `/design-review`

(Fallback: `Read docs/REVIEWER_INSTRUCTIONS.md and follow it to review my design in exports/. Please begin the review.`)

See [Using with Claude Code](#7-using-with-claude-code) for the full step-by-step.

### Driver path (untested)

**Single-file upload to a web AI (e.g., Gemini, Claude.ai, ChatGPT)** — the repo also produces [review_instructions.txt](./review_instructions.txt), a single concatenation of ontology + examples + KB. Uploading this file along with the design exports to a web AI is *possible* but has not been tested by the maintainers; treat as experimental. See [Quick start for web-based AI reviewers](#61-for-web-based-ai-reviewers--untested) for the quick-start. Do **not** point Claude Code at this bundle — it exceeds the per-file `Read` limit, and Claude Code should read the source files directly anyway.

### Outputs

A complete review writes to the export folder `exports/<design>/`:

-   `<project>-findings.json` — structured findings, schema in `tests/findings_schema.json`
-   `<project>-review.html` — interactive Open / Accept / Ignore checklist generated by:
    ```bash
    python tools/gen_report.py exports/<design>/<project>-findings.json
    ```

    The report is written beside the findings file. Its header shows which saved version of the design was reviewed (version, save time, who saved it, and whether there were unsaved changes) plus a fingerprint of the export files. Triage status is persisted in browser localStorage. Each copy under `history/` keeps its own statuses, so opening an old run never changes the latest one; the copy of the run the latest report shows starts from that report's statuses. To share your triage, **Export File** saves a copy of the report with its statuses built in (`<project>-review-shared-<date>.html`); whoever opens it sees your statuses, and their changes stay in their own browser. Images are linked, not embedded, so send the export folder's PNGs along if they matter.

-   `thomsonlint-proof.json` — written along with the report: a short record that the review was run, without anything from the design, to attach to a pull request (see [CONTRIBUTING.md](./CONTRIBUTING.md#the-review-proof))

The findings JSON and HTML report sit alongside the schematic/board exports so the review trail stays with the design.

---

## 6. How to Use

This framework serves two types of users:
- **Design Reviewers**: Engineers who want to review their circuit designs using AI
- **Contributors**: Developers who want to extend the knowledge base with new rules

---

### 6.1. For Web-Based AI Reviewers — Untested

> **Status: experimental.** This path has not been validated by the maintainers. The tested workflow is [Claude Code](#7-using-with-claude-code). The instructions below are provided as a starting point if you want to try a web AI.

If you want to try reviewing a hardware design with a web AI that takes a single file upload, you don't need to clone or run anything:

1.  **Download [review_instructions.txt](./review_instructions.txt)** from this repository (it's pre-generated and always up-to-date).
2.  **Open an AI assistant with file upload support.**
3.  **Upload two things:**
    -   The [review_instructions.txt](./review_instructions.txt) file
    -   Your design files (schematic images, PCB layout screenshots, etc.)
4.  **Type:** `Please begin the review.`

The AI should perform a pre-review assessment, ask for any missing information (datasheets, component values, stackup details), and then attempt a review with rule references. Output quality, completeness, and the ability to produce the structured findings JSON / HTML report have not been verified on this path.

---

### 6.2. For Contributors

If you want to extend the knowledge base or customize the rules:

#### Clone the Repository
```bash
git clone <repository-url>
cd ThomsonLint
```

#### Validate JSON Files
If not installed (see [Prerequisites](#prerequisites))
```bash
python -m pip install -r requirements.txt
python validate_json.py
```

#### Extend the Framework

1.  **Modify the JSON files:** Add new entries to [ontology.json](./ontology/ontology.json) or [examples.json](./examples/examples.json) following the existing structure.
2.  **Update the knowledge base:** If necessary, add new sections to [AI_Hardware_Design_Review_KnowledgeBase.md](./docs/AI_Hardware_Design_Review_KnowledgeBase.md).
3.  **Credit your sources:** If the content is derived from external material (a video, article, checklist, or another person's work), add a `**Source:** <author>, <publication or channel>, <URL>` line near the top of the new KB section. Content providers supply valuable knowledge to this project and their efforts are acknowledged in the knowledge base itself — see Appendix J and Appendix I.4 for the expected style, and [CONTRIBUTING.md](./CONTRIBUTING.md) for details.
4.  **Validate your changes:** Run `python validate_json.py`.
5.  **Regenerate the review file:**
    ```bash
    python tools/gen_context.py -o review_instructions.txt
    ```
    (Use `-o` rather than `>` in Windows PowerShell 5.1, whose redirection re-encodes the file as UTF-16. `./gen_context.sh > review_instructions.txt` is equivalent in bash.)
6.  **Open a pull request with the review proof:** run a review with your branch on a real Fusion design and attach the `exports/<design>/thomsonlint-proof.json` it writes, never the exports, findings or report. See [CONTRIBUTING.md](./CONTRIBUTING.md#the-review-proof).

---

## 7. Using with Claude Code

Claude Code is the tested driver for this framework. It reads the exported design data and the framework's source files ([ontology.json](./ontology/ontology.json), [examples.json](./examples/examples.json), [AI_Hardware_Design_Review_KnowledgeBase.md](./docs/AI_Hardware_Design_Review_KnowledgeBase.md)) directly from the repository — no file uploads, no [review_instructions.txt](./review_instructions.txt) (the bundle exists for the experimental web-AI path in [For Web-Based AI Reviewers](#61-for-web-based-ai-reviewers--untested), and exceeds Claude Code's per-file `Read` limit).

### Prerequisites

- Claude Code CLI installed and authenticated - check by running `claude auth status`.
- ThomsonLint repository cloned locally
- Design exported from Fusion Electronics or KiCad 9 / 10 — or, for live capture, the design simply **open in Fusion** with the bridge configured (see [Reading from Fusion Electronics](#reading-from-fusion-electronics) below), or a KiCad project with KiCad installed

### Reading from Fusion Electronics

Live capture (Step 1 below) talks to a **running** Fusion instance over a local HTTP endpoint Fusion itself publishes — no file uploads, no manual ULP runs. One-time setup:

1.  **Enable Fusion's API server.** In Fusion: **<Your user, upper right corner> ▸ Preferences ▸ General ▸ API ▸ enable "Fusion MCP Server"**. This publishes a local endpoint on `127.0.0.1` port **27182**. Keep an Electronics design open and **no modal dialog** open (an open dialog blocks command dispatch; reads still work).  
    NOTE: When enabled, Fusion360 needs to be restarted for this to take effect.
2.  **Verify.** From the repo root, on the same machine as Fusion (Windows PowerShell or macOS Terminal — no port forwarding):
    ```bash
    python tools/fusion_bridge.py ping
    ```
    Success prints the open design's name and sheet count (or notes that the board editor is active — that's fine too). Override the host with `--fusion-host <ip>` or the `THOMSONLINT_FUSION_HOST` environment variable.

Fusion writes the rendered PNGs into a share directory it can write, then the tools copy them into `exports/`: `C:\Users\Public\thomsonlint` on Windows, `~/.thomsonlint` on macOS. Override with `--share` (or `THOMSONLINT_FUSION_SHARE`); the path may not contain quote characters.

**During capture you'll be asked to press Escape once.** After running a ULP, Fusion's MCP add-in latches into a "command dialog is open" state with **no dialog visible** — a known Fusion issue — and refuses further commands until a key is pressed in the Fusion window. The capture flow batches everything into one dispatch per editor (schematic, then board), so the reviewer will prompt you for a single Escape between the two passes. Nothing is wrong when that happens.

This mirrors the setup proven by the companion `hendley` project; see its `docs/fusion-notes.md` for the deep dive and troubleshooting.

#### Running under WSL2 (legacy)

The tools were originally developed under WSL2; that still works as a fallback. The `wsl-final` git tag marks the last WSL-only version. Under WSL the share directory defaults to `/mnt/c/Users/Public/thomsonlint` (it must be under `/mnt/<drive>`) and paths are translated to `C:\...` for Fusion.

-   **(NAT-mode WSL2 only) Bridge the port into WSL.** Check the mode with `wslinfo --networking-mode`. **Mirrored** mode shares the Windows loopback — skip this step entirely, and make sure *no* portproxy rule exists on 27182 (a leftover `0.0.0.0` rule steals Fusion's bind). In **NAT** mode the Windows loopback is unreachable from WSL2; from an elevated **Windows** PowerShell, forward the WSL gateway IP to Fusion's loopback:
    ```powershell
    netsh interface portproxy add v4tov4 listenaddress=<WSL-gateway-IP> listenport=27182 connectaddress=127.0.0.1 connectport=27182
    ```
    Use the **gateway IP** — from WSL, `ip route | grep default | awk '{print $3}'` — **not** `0.0.0.0` (that hijacks Fusion's own loopback). Turn Tailscale off if it claims the route; you may also need a firewall allow-rule and `Restart-Service iphlpsvc`.
-   **Verify** with `python tools/fusion_bridge.py ping` from the repo root in WSL. The bridge probes loopback first (mirrored WSL) and falls back to the gateway (NAT WSL) automatically. If it can't connect, run `~/claude-code-fusion-mcp-check/check.sh` — it diagnoses the link layer by layer and prints the exact fix — or override the host with `--fusion-host <ip>` / `$THOMSONLINT_FUSION_HOST`.

### Step 1: Export Design Data from Fusion Electronics

You can get the design data into `exports/` two ways:

**Live capture (preferred).** If the design is open in Fusion Electronics, Claude Code pulls everything itself — every schematic sheet, the board, stackup, and image renders — by reading the running Fusion session over HTTP with [fusion_export.py](./tools/fusion_export.py); no ULPs are involved. Start the review with the design open and the bridge configured (see [Reading from Fusion Electronics](#reading-from-fusion-electronics) above), and the reviewer follows [Step 0 — Live Fusion Capture](./docs/REVIEWER_INSTRUCTIONS.md#step-0--live-fusion-capture-when-the-design-is-open-in-fusion-electronics). Every review (`/design-review` and `tools/run_review.py`) captures afresh first, so it always describes the design as it is now; if Fusion does not answer, the review stops before anything is spent instead of reviewing older exports. The manual ULP export below remains available: set `THOMSONLINT_NO_CAPTURE=1` so the review uses your exports instead of capturing.

**Partial review.** `/design-review sch` reviews the schematic only (the board is not captured — handy while it is unrouted or out of date); `/design-review brd` reports layout findings only, reading the schematic for context. `tools/run_review.py --scope sch|brd` does the same. The report header says when a review was partial.

**Manual ULP export (fallback).** The simplest by-hand path is the wrapper ULP — one command per editor, no flags:

1.  **Open your design in Fusion Electronics.**
2.  **From the Schematic Editor**, run:
    ```
    RUN fusion-electronics-all.ulp
    ```
    This chains: [fusion-electronics-export.ulp](./tools/fusion-electronics-export.ulp) → [fusion-electronics-images.ulp](./tools/fusion-electronics-images.ulp). Produces `exports/<design>-thomson-export-sch.json` and one `exports/<design>-img-sch-p<N>.png` per sheet (300 DPI).
3.  **Switch to the Board Editor** (PCB) and run the same command:
    ```
    RUN fusion-electronics-all.ulp
    ```
    This chains: [fusion-electronics-export.ulp](./tools/fusion-electronics-export.ulp) → [fusion-electronics-stackup.ulp](./tools/fusion-electronics-stackup.ulp) → [fusion-electronics-images.ulp](./tools/fusion-electronics-images.ulp). Produces `exports/<design>-thomson-export-brd.json`, `exports/<design>-thomson-export-stack.json`, `exports/<design>-img-silk-top.png`, `exports/<design>-img-silk-bot.png`, and one `exports/<design>-img-cu-L<num>-<name>.png` per used copper layer (1200 DPI).

The wrapper detects which editor it's in and runs the right chain. All four ULPs (wrapper plus three children) live under `tools/` and write to `<repo>/exports/` automatically (path derived from `argv[0]`). The wrapper uses each child ULP's default output path and DPI; for granular control, run the children directly — see [Individual ULPs](#individual-ulps-advanced) below.

The schematic JSON export contains components, nets, pin connectivity, and signal analysis. The board JSON contains placement coordinates, trace routing, board geometry, and layout analysis. The stackup JSON contains the physical copper-layer ordering plus the full layer table. The image PNGs are visual evidence — qualitative inputs only; never derive distances or trace widths from them (the reviewer instructions enforce this rule).

#### Individual ULPs (advanced)

If you need to override the output path, use a file-save dialog, or change the image DPI, run the children directly. Each child shares the same flag set:

| Flag | Description |
|------|-------------|
| `-d` | Opens a file-save dialog so you can choose the output location interactively |
| `-o <prefix>` | Writes the output(s) using the specified prefix directly |
| `-r <dpi>` | Image ULP only: override per-mode DPI (50–2400). Default is 300 (schematic) / 1200 (board). Use e.g. `-r 600` if you want smaller board PNGs for a coarse-pitch design. |

Examples:
```
RUN fusion-electronics-export.ulp -d
RUN fusion-electronics-export.ulp -o C:\Users\me\Desktop\my-export.json
RUN fusion-electronics-images.ulp -r 600          # smaller board PNGs
```

To replicate what `fusion-electronics-all.ulp` does manually, run from the schematic editor:

```
RUN fusion-electronics-export.ulp                 # connectivity / placement JSON
RUN fusion-electronics-images.ulp                 # PNG renders
```

…and from the board editor:

```
RUN fusion-electronics-export.ulp                 # connectivity / placement JSON
RUN fusion-electronics-stackup.ulp                # layer stack JSON
RUN fusion-electronics-images.ulp                 # PNG renders (run last — it terminates the chain)
```

### Step 1 (Alternative): Export Design Data from KiCad 9 / 10

If your design is in KiCad 9 or KiCad 10, `/design-review path/to/MyProject.kicad_pro` captures it before the review. To capture it yourself:

```bash
python tools/kicad_capture.py all path/to/MyProject.kicad_pro
```

It writes everything a Fusion capture does to `exports/<project>/`, keeping the previous run in `history/`: the schematic JSON, with its nets from the schematic's own netlist (so an unrouted, outdated or missing board doesn't matter), and the board JSON; a fresh ERC and DRC (with schematic parity when there is a schematic) from `kicad-cli` (after refilling the zones in memory where `kicad-cli` can; the board is never saved); the stackup from the board's own physical stackup, so copper weight needs no `copper.json`; one PNG per schematic sheet (300 dpi), copper layer (1200 dpi) and silkscreen side, 3D views of both sides, and PNG previews of all of them, in KiCad's built-in colours whatever your editor's theme. It needs `kicad-cli` (on PATH, in the standard install folder, or `KICAD_CLI` / `--kicad-cli`) and reads the saved files only: save in KiCad first. `--no-board` captures the schematic only; `--skip-images` and `--skip-checks` leave out the renders or the ERC / DRC; `--timeout` (or `THOMSONLINT_KICAD_TIMEOUT`) limits each `kicad-cli` call, 600 s by default. Set `THOMSONLINT_KICAD_PROJECT` to the project to leave out the path, here, in `/design-review` and in `run_review.py`.

Without KiCad installed, the standalone exporter writes the two JSON exports only (no ERC / DRC, stackup, renders or history):

```bash
python tools/kicad-export.py path/to/MyProject.kicad_pro
```

It writes `exports/<project>/<project>-thomson-export-sch.json` and `-brd.json`; use `--output <dir>` for a different folder. Without `kicad-cli` the schematic's nets come from the board file (`nets_source`), so they lag a schematic edited since, and a project without a board gets none. It parses KiCad S-expression files directly — Python 3.6+ standard library only, and the capture uses the same parser. It auto-detects the board net format (KiCad 9's top-level net table vs. KiCad 10's name-only inline references), handles hierarchical multi-sheet schematics, reads net classes from the project file, and classifies signals (power, ground, clock, differential pairs with interface detection for USB, CAN, Ethernet, HDMI, LVDS, PCIe, SATA, MIPI).

See [KiCad_Review_Guide.md](docs/KiCad_Review_Guide.md) for full details on the KiCad export format.

### Step 2: Add Datasheets and Supporting Files

Put datasheets in `exports/_shared/datasheets/`, where every design finds them, named `<DeviceType> - <PartNumber> - <Package> - <LCSC>.pdf` (e.g. `Buck - TPS54302 - SOT-23-6 - NA.pdf`; `NA` if you have no LCSC number). Reviews also fetch missing ones there. Other reference documents, such as a stackup or a connector pinout, go in the design's folder alongside the exports (`exports/<design>/` for live capture and KiCad; the flat `exports/` for the manual ULP path, as in this example):

```
exports/
  Pendant_2_I_O_Schematic-thomson-export-sch.json
  Pendant_2_I_O_Board-thomson-export-brd.json
  Pendant_2_I_O_Board-thomson-export-stack.json
  Pendant_2_I_O_Schematic-img-sch-p1.png
  Pendant_2_I_O_Board-img-silk-top.png
  Pendant_2_I_O_Board-img-silk-bot.png
  Pendant_2_I_O_Board-img-cu-L1-Top.png
  Pendant_2_I_O_Board-img-cu-L2-GND.png
  Pendant_2_I_O_Board-img-cu-L303-POWER.png
  Pendant_2_I_O_Board-img-cu-L304-Bottom.png
  connector_pinout.pdf
```

Claude Code can read PDFs and PNGs directly. Providing datasheets for critical ICs (power converters, MCUs, transceivers) up front saves back-and-forth and produces a more thorough review. The stackup JSON and per-layer PNGs let the reviewer make layer-aware claims (return-path adjacency, plane-split crossing, pour integrity) without having to ask you for stackup specs.

### Step 3: Start a Claude Code Review Session

Open a terminal in the ThomsonLint directory and start Claude Code:

```bash
cd ThomsonLint
claude
```

Then start the review using the project skill:

**`/design-review`**

(Fallback if the skill is unavailable: Read [REVIEWER_INSTRUCTIONS.md](./docs/REVIEWER_INSTRUCTIONS.md) and follow it to review my design in exports/. Please begin the review.)

Claude Code will:
1. Read [REVIEWER_INSTRUCTIONS.md](./docs/REVIEWER_INSTRUCTIONS.md) (the reviewer procedure) and, per its Step 1, the framework knowledge base — [ontology.json](./ontology/ontology.json), [examples.json](./examples/examples.json), and [AI_Hardware_Design_Review_KnowledgeBase.md](./docs/AI_Hardware_Design_Review_KnowledgeBase.md).
2. Read the `-sch.json`, `-brd.json`, and `-stack.json` exports, the layer/silk/schematic renders (their `preview/` PNGs), plus the datasheet PDFs
3. Perform a pre-review assessment and ask for any missing information (datasheets, stackup details, etc.)
4. Run through all applicable rules and report issues with specific `rule_id` citations, recording datasheet verifications in `verified_checks[]` and design-wide analyses in `cross_checks[]`
5. Write findings to `exports/<project>-findings.json`, run [validate_findings.py](./tools/validate_findings.py) (mandatory coverage gate), and produce `exports/<project>-review.html` via [gen_report.py](./tools/gen_report.py) (see [Outputs](#outputs))

It is also possible to run this whole process automatically (Windows, macOS, or Linux)
with the [run_review.py](./tools/run_review.py) script:

```bash
cd ThomsonLint
python tools/run_review.py
```

#### In case of design run errors

If you see this message in the Claude CLI history:
```
⏺ Background command "Wait for the Fusion latch to clear" failed with exit code 1
```

This is a known bug with Fusion. There should be no visible dialog anywhere, but
double check that there isn't, click into the Fusion window and press Escape once,
then reply `done` in the Claude CLI. Claude will then continue with the review.


If leaving Fusion running for quite some time, it seems that the MCP server stops
responding:
```
⏺ I stopped at Step 0 because I couldn't capture the design from Fusion. exports/ is empty apart from .gitkeep, so there's nothing to review yet.

  What I found:
  - Fusion (PID 75064) is listening on 127.0.0.1:27182, so the MCP server is turned on.
  - It drops every request without answering. fusion_bridge.py ping failed with "Remote end closed connection without response", and with "Connection reset by peer" when run outside the sandbox. A plain curl to the endpoint got an empty reply too.
  - So the sandbox isn't the cause: Fusion's MCP server accepts the connection and then closes it. This usually means it's in a bad state or busy.

  Ways forward, pick one:
  1. Fix the Fusion endpoint, then I'll capture.
     - Make sure the design is open in an Electronics editor and nothing modal is open; press Escape in the Fusion window once.
     - Turn off and back on Preferences → General → API → "Fusion MCP Server", or restart Fusion.
     - Tell me when that's done and I'll run python3 tools/fusion_export.py all.
  2. Export by hand (ULP). In each editor (schematic, then board) run RUN fusion-electronics-all.ulp and put the outputs in exports/<design>/. A flat exports/ also works.
  3. Use an earlier capture. There's an untracked exports_OLD/ with folders OLD01–OLD17. If one of them holds a current capture of this design, tell me which and I'll copy it into exports/<design>/ and review that.

  One more thing: there's no .venv in the repo, so I'm using the system Python (3.14.7 at /usr/local/bin/python3). If you'd rather I run from a venv, say so and I'll create one with requirements.txt before the capture.
```

Double check that the MCP server is enabled, then shutdown Fusion, restart it and
load your design. THEN run the `ping ` from [Reading from Fusion Electronics](#reading-from-fusion-electronics).

### Step 4: Provide Additional Context (if asked)

Claude may ask for:
- Datasheets for critical ICs (it will try to web-search first)
- Component ratings not captured in the schematic attributes
- PCB stackup and manufacturing specs
- Functional descriptions for non-obvious signals or connectors

Answer these in the chat and Claude will proceed with the full review.

### What the Export Files Contain

**Schematic export** (`*-thomson-export-sch.json`):
- Project info (name, variant, sheet count)
- Components with ref, value, package, type classification, attributes
- Net connectivity with pin directions and net classes
- Signal classification (power, ground, clock, differential pairs)
- Analysis: floating inputs, single-pin nets, voltage guesses

**Board export** (`*-thomson-export-brd.json`):
- Component placement (X/Y coordinates, rotation, top/bottom side)
- Board geometry (dimensions, layer count, holes)
- Signal routing (trace lengths, widths, via counts, segment counts)
- Full trace segments for high-speed/clock/differential nets
- Copper pours and ground plane layers
- Components near board edges

**Added with Fusion 2707.1.23 (direct capture, export version 1.1).** All of these are additive; on an older Fusion build, or from the ULP, they are absent or `null`, and each export's `supplement` block says what was available.

| Field | File | Meaning |
|---|---|---|
| `components[].pin_map` | sch | pin name → pad numbers; the pad numbers are the `pads[].name` values of the same part in the board export |
| `components[].pads[].pin`, `analysis.decoupling_proximity[].ic_pin_name` | brd | the schematic pin name of each pad |
| `analysis.unconnected_pins[]` | sch | pins on no net at all, with `marked_intentional` for the designer's no-connect marks |
| `project.variant`, `project.variants[]` | sch | the active assembly variant |
| `components[].populate`, `not_populated_because`, `variants[]` | sch | populate state, now including the active variant |
| `nets[].class.clearance_mm` | sch | the net class's clearance (was always `null`) |
| `analysis.airwires[]`, `signals[].airwire_count` | brd | each unrouted connection with both end pads and its length |
| `signals[].fusion_total_length_mm` | brd | Fusion's own total (adds the board thickness per via); `trace_length_mm` is arc-true and via spans are in `board.vias[]` |
| `components[].populate`, `locked` | brd | populate state and placement lock from the board side |
| `signals[].trace_segments[]` | brd | every net's copper segments: layer, end points, `width_mm`, `length_mm`, `on_pad_mm` (was clock, diff-pair and high-speed nets only) |
| `results_current`, `ran_at_capture`, `airwire_count` | drc | whether a full DRC ran since the last edit |
| `supplement`, `document.fusion_build` | sch, brd | which Fusion build wrote the export and which optional data it could provide |
| `*-thomson-export-erc.json` | new file | Fusion's ERC results for the schematic, with `results_current` |

`python tools/fusion_export.py all --run-drc --run-erc` makes Fusion run a full DRC (with the board's own rules) and the ERC before exporting; without the flags the exports carry the results Fusion already has. `/design-review` and `run_review.py` always use them. Each capture prints the active and approved counts and warns about unapproved errors, without stopping.

The pin map, unconnected pins and airwire end pads come from a read-only script that runs inside Fusion (`tools/fusion_scripts.py`); `--no-supplement` turns it off.

---

## 8. Development Setup

Clone the repository on the machine that runs Fusion (Windows or macOS) and set up the venv as in [Prerequisites](#prerequisites); Claude Code and the tools run there natively.

**Legacy (WSL / remote Linux host):** development originally ran on an **Ubuntu 24.04** host. The repository can be mounted into **Windows 11 WSL** via SSHFS so that Fusion Electronics (running on Windows) can execute the ULP exporter directly:

```bash
sshfs -o allow_other,default_permissions host:/home/user/ThomsonLint ThomsonLint/
```

The ULP auto-detects its own location and writes exports to `<repo>/exports/`, so no path configuration is needed regardless of where the repository is cloned.

## 9. Future Work

While the initial development is complete, the framework is designed for continuous improvement. Future work could include:

-   Expanding the ontology with even more specialized rules.
-   Adding more complex and nuanced examples.
-   Integrating the framework with actual AI models and hardware design tools.
