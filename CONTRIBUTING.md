# Contributing to the AI Hardware Design Review Knowledge Base

Thanks for your interest in improving this project!

This repository is intended to be a **living knowledge base and ontology** for AI-assisted hardware design review. Contributions from experienced hardware engineers, EDA tool builders, and ML practitioners are welcome.

---

## Ways to Contribute

1. **Add or refine rules**
   - Propose new rules for domains like:
     - Power electronics
     - RF / microwave
     - Automotive / aerospace
     - Safety-critical systems
   - Improve descriptions, failure modes, or recommended actions.

2. **Extend the ontology**
   - Add more detailed fields to `ontology/ontology.json`.
   - Introduce new domains, component classes, or condition patterns.

3. **Add more examples**
   - Contribute real-world or synthesized examples to `examples/examples.json`.
   - Each example should:
     - Describe the pattern.
     - List triggered rules.
     - Include the expected AI issue output.

4. **Improve documentation**
   - Expand the main knowledge base in `docs/AI_Hardware_Design_Review_KnowledgeBase.md`.
   - Add domain-specific appendices or diagrams.

---

## Guidelines

- **Clarity first:** Rules and descriptions should be unambiguous and grounded in sound engineering practice.
- **No proprietary info:** Do not add confidential or NDA-bound material.
- **Keep it tool-neutral:** Avoid tying rules to any single EDA tool or vendor.
- **Maintain machine-friendliness:** When editing the ontology or examples, ensure JSON remains valid and schemas are preserved.
- **Don't hard-code what will age:** a fixed model name, limit, budget or path will be questioned in review. Prefer an alias, a setting or a derived value, or explain why it must be fixed.
- **Acknowledge your sources:** Content providers supply valuable knowledge to this project, and their efforts deserve credit. Any knowledge-base addition derived from external material (video, article, checklist, book, or another person's work) must include a `**Source:**` attribution line near the top of the relevant section in `docs/AI_Hardware_Design_Review_KnowledgeBase.md`, in the form `**Source:** <author>, <publication or channel>, <URL>`. See Appendix J (Hans Rosenberg, hans-rosenberg.com) and Appendix I.4 (John Teel, Predictable Designs, https://www.youtube.com/@PredictableDesigns) for the expected style.

---

## Process

1. Fork the repository.
2. Create a feature branch.
3. Make your changes:
   - Update relevant files (`docs/`, `ontology/`, `examples/`).
4. Run `python validate_json.py` and, if you changed code, the tests (`python -m pytest -q tests`).
5. Commit, then run a ThomsonLint review with your branch on a real design.
6. Open a pull request with:
   - A clear description of your changes.
   - Rationale and references, if applicable.
   - The review proof (below). If a review can't exercise the change (docs, tests or CI only, for example), say so instead.

### The review proof

Every finished review writes `exports/<design>/thomsonlint-proof.json` next to its report. Drag that file into the pull request. It says which ThomsonLint commit ran, when, with which models (if known; a name not in the form of Anthropic's is given as `other`), which checks ran and whether they passed, whether the export came from a Fusion or a KiCad capture, and gives a SHA-256 hash of the design export. It holds no design or file names, part names, nets, findings, counts or ERC / DRC results; every field is listed in [tests/review_proof_schema.json](./tests/review_proof_schema.json). It is short, so read it before you attach it. **Never attach the exports, images, findings or report themselves.**

- It records what happened: a check that failed says `failed`, a run that stopped early says `completed: false`, and what isn't known is `null` or `unknown`. `/design-review` doesn't tell ThomsonLint the model, so `models` is `null` there.
- No new file is written if the run ends without a report (a file already there is from an earlier run: look at its `date`), if `gen_report.py --output` writes the report elsewhere, if there are no exports beside the findings, or if you make an old review's report again with another ThomsonLint commit. Making a report again otherwise makes the proof again, with today's `date`, the exports now in the folder and, after `run_review.py`, without the models and `completed`; the review's own date is `review.date`.
- The hash lets you show later which export it was, if you keep the export: `python tools/review_proof.py exports/<design>` prints it again (for a folder with one design). It is SHA-256 over the `*-thomson-export-*.json` files in order of file name, taking for each the name, a zero byte and the contents. Someone who already has the same files can recognise them by it; nobody can get the design out of it.
- It is self-reported and could be forged. It is a record of good faith, not cryptographic proof.

---

## Code of Conduct

Be respectful, technically constructive, and open to feedback. The goal is to build a robust, high-quality shared knowledge base.


