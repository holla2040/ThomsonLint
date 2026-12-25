---
name: add-kb-content
description: "Add to or change ThomsonLint's knowledge base: a new ontology rule, example or KB section, or content distilled from a video, article, checklist, book or a person's contribution (including pulling a YouTube transcript). Use whenever ontology/ontology.json, examples/examples.json or docs/AI_Hardware_Design_Review_KnowledgeBase.md is to be edited."
---
# Adding knowledge-base content

Schemas: `tests/ontology_schema.json`, `tests/examples_schema.json`; `python validate_json.py` checks both. `docs/AI_Hardware_Design_Review_KnowledgeBase.md` is part of the review bundle: regenerate `review_instructions.txt` before committing (CLAUDE.md, Pre-Commit Requirement).

KB-side files that belong to this skill, not to a `.claude/rules/` file (`tests/test_rules_paths.py`, `IN_THE_SKILL`): `tools/yt-transcript.py`, and `tests/test_eseries_kb.py` (Appendix Q's E-series tables). A new one goes in this list and there.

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

## Hardware Domain Coverage

The ontology covers these domains:
- **Power/SMPS** - Decoupling, buck converter layout, component ratings, compensation networks
- **High-Speed Digital (SI)** - DDR rules, differential pairs, impedance control, clock nets
- **Analog/Mixed-Signal** - Op-amp stability, ADC drivers, sensor front-ends
- **EMC/ESD** - External connector protection, EMI filtering, return paths, ground stitching
- **Thermal/Mechanical** - Power density, thermal vias, connector reinforcement
- **DFT/DFM** - Test points, silkscreen, fiducials
