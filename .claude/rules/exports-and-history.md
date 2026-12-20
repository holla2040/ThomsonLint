---
paths:
  - "tools/run_history.py"
  - "tools/shared_files.py"
  - "tools/capture_common.py"
  - "tools/fusion_export.py"
  - "tools/kicad_capture.py"
  - "tools/kicad-export.py"
  - "tools/*.ulp"
  - "tools/validate_findings.py"
  - "tools/gen_report.py"
  - "tools/run_review.py"
  - "tests/test_export_folders.py"
  - "tests/test_archive_and_validation.py"
  - "tests/test_shared_files.py"
---
# Export folders, run history and shared files

Facts both captures (`fusion_export.py`, `kicad_capture.py`) and `run_history.py` share.

- **Export folders.** Captures write to `exports/<design>/` (name = design minus a trailing `sch`/`brd`); the folder holds the latest run and `history/<timestamp>/` a copy of every run except the datasheet PDFs (`tools/run_history.py`, issue #24): the capture copies the previous run there (if not already) before clearing the files it rewrites, and copies itself at the end; `gen_report.py` copies again after writing the report. In the copy, findings paths to copied files are pointed at the copy and the report is regenerated from them. The timestamp is the run's latest `export_date` (fallback: newest file mtime); a second copy of the same run refreshes the same folder, and a different capture with the same stamp (two in one minute) gets `<stamp>-2`, `-3` … (runs are compared by their export bytes). A design owns the files named after it, minus the editor suffix, so a flat `exports/` never mixes `temp` with `temp_sensor`. Folder names turn everything but letters, digits, `-` and `_` into `_`, while file names keep it ("Motor (Left/2)": folder `Motor__Left_2_`, exports `Motor_(Left_2)_sch-…`, findings `Motor__Left_2_-findings.json`). Don't change the folder rule (`design_key`): existing designs would get a second folder. `run_history._claims` matches the two spellings instead. When several captured designs have the same folder name, only the one with exactly the design's name is archived or cleared (a capture passes the export it is about to write as `writes`, which holds the real name); if that can't be told, none is, and the tool says so. A renamed design looks the same ("Motor (L)" → "Motor [L]"). Findings and reports in such a folder are named after the folder, so they could be either design's: they are never cleared, but `keep_unclear` copies them, without exports, to `history/<timestamp>-review/` before the next review overwrites them. Captures also write reviewer-sized renders to `preview/` (Pillow). `validate_findings.py` and the validator glob only the folder itself, so `history/` and `preview/` never count as inputs. A flat `exports/` still works.
- **Shared files (issue #47, `tools/shared_files.py`).** `exports/_shared/datasheets/` holds one copy of each datasheet for all designs, keyed by part number (second field of the file name; two LCSC numbers are two parts); `exports/_shared/copper.json` holds copper weights for all designs. The design's own folder wins: the same datasheet, and `copper.json` layer by layer (own layer, own `default_oz`, shared layer, shared `default_oz`). The validator requires a shared PDF to be cited only if its part number or LCSC number matches a placed component. `shared_files.py --apply` moves existing datasheets there.
- **Component types go by the whole reference prefix** (`REF_TYPES` in `fusion_export.py` and `kicad-export.py`, `PrefixType()` in `fusion-electronics-export.ulp`; keep the three alike). By first letter, `IC` parts were "other", ferrite beads fuses and test pads transformers.
