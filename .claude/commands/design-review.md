---
description: Run a ThomsonLint hardware design review on the design's folder under exports/ (add "sch" or "brd" for a schematic-only or layout-only review)
argument-hint: "[sch|brd]"
---
Read docs/REVIEWER_INSTRUCTIONS.md and follow it to review my design. Each design has its own folder, exports/<design>/ (a legacy flat exports/ also works). First follow its "Step 0 — Live Fusion Capture": ping Fusion and capture the design open there, even if its folder already has exports. If Fusion does not answer, stop and tell me; do not review older exports instead. Skip the capture only when the environment variable THOMSONLINT_NO_CAPTURE is 1 (exports I made by hand). Review scope: "$ARGUMENTS" — empty means a full review; "sch" means a schematic review and "brd" a board (layout-only) review, as described in its "Review scope" section. Keep every working file inside the repository. Please begin the review.
