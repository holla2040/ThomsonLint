---
paths:
  - "tests/**/*.py"
  - ".github/**"
  - "requirements.txt"
  - "tests/conftest.py"
  - "tests/test_conftest.py"
  - "tests/test_rules_paths.py"
  - "docs/TEST_SUITE_REVIEW.md"
---
# Tests and CI

## Tests

```bash
python -m pytest -q tests
```
Needs `pytest`. Tests that need bash (`gen_context.sh`), Node, a browser, Pillow or `kicad-cli` skip without them (PyMuPDF is required: `pip install -r requirements.txt`); set `THOMSONLINT_REQUIRE_TOOLS=1` to make such a skip a failure. Tests marked `kicad_cli` still may skip then (only CI's `kicad` job installs KiCad) unless `THOMSONLINT_REQUIRE_KICAD=1` is set too. `tests/staging.py` lists every file the review pipeline runs (`PIPELINE_FILES`): a new module it imports must be added there, or the pipeline tests fail with "could not check". The capture modules (`fusion_export`, `fusion_bridge`, `kicad_capture`, `capture_common`, `kicad-export.py`) are deliberately not in it: `run_review.py` imports them only to capture, and the pipeline tests replace the capture. A test of a step must run that step through its real entry point; a helper test alone does not show that `main()` calls it.

CI (`.github/workflows/tests.yml`) runs the suite on Windows and macOS only: Fusion doesn't run on Linux, and the path handling there assumes WSL. A second job, `kicad`, runs just the KiCad tests on Ubuntu with the real `kicad-cli` of every supported KiCad series (9.0 and 10.0, from KiCad's PPAs, without the libraries), so a kicad-cli change shows up there; add a series to its matrix when KiCad releases one. The test project is in KiCad 9's file format so both read it.
