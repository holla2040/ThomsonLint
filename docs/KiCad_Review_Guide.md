# KiCad Design Review with ThomsonLint

## Prerequisites

- Python 3.10+ with `requirements.txt` installed (PyMuPDF turns kicad-cli's drawings into PNG; Pillow makes the preview images)
- KiCad 9.0 or 10.0 installed, for its `kicad-cli` (the capture finds it on PATH, in `/Applications/KiCad/KiCad.app/Contents/MacOS/` or `C:\Program Files\KiCad\<version>\bin\`, or through `KICAD_CLI` / `--kicad-cli`)
- The project's files (`.kicad_pro`, `.kicad_sch`, `.kicad_pcb`), **saved**: `kicad-cli` reads what is on disk, not what is open in KiCad

Without KiCad installed, `tools/kicad-export.py` still writes the schematic and board JSON (see [Without KiCad](#without-kicad-kicad-exportpy)).

## Quick Start

In Claude Code, from the repository root:

```
/design-review path/to/MyProject.kicad_pro
```

It captures the project (below) and reviews it, as a Fusion review captures the open design. `/design-review sch path/to/MyProject.kicad_pro` is a schematic review, `brd` a layout review. Setting `THOMSONLINT_KICAD_PROJECT` to the project lets you leave out the path. The scripted equivalent is `python tools/run_review.py --kicad path/to/MyProject.kicad_pro`.

### Capture

```bash
python tools/kicad_capture.py all path/to/MyProject.kicad_pro
```

writes to `exports/<project>/` (the project's name with everything but letters, digits, `-` and `_` turned into `_`; `Motor Controller` → `exports/Motor_Controller/`), after copying the previous run to its `history/<timestamp>/`:

| File | Contents |
|------|----------|
| `<project>-thomson-export-sch.json` | schematic (below), with its nets from the schematic's own netlist (`kicad-cli sch export netlist`), whatever state the board is in |
| `<project>-thomson-export-erc.json` | ERC run by the capture (`kicad-cli sch erc`) |
| `<project>-thomson-export-brd.json` | board (below) |
| `<project>-thomson-export-stack.json` | the board's physical stackup (below) |
| `<project>-thomson-export-drc.json` | DRC run by the capture, with schematic parity (`kicad-cli pcb drc --schematic-parity`) |
| `<project>-img-sch-p<N>.png` | one per sheet, in page order (KiCad's page numbers; reused sheets once per use), 300 dpi |
| `<project>-img-cu-L<N>-<layer>.png` | each copper layer with the board outline, `L1` the top (`L1-F_Cu`, `L2-In1_Cu` … ), 1200 dpi |
| `<project>-img-silk-top.png`, `-silk-bot.png` | silkscreen and outline, black on white, without drill holes |
| `<project>-img-3d-top.png`, `-3d-bottom.png` | 3D views (`kicad-cli pcb render`) |
| `preview/<name>.png` | a reviewer-sized copy of every render (findings cite the full-size file) |

Everything is made in a temporary folder first, so a failed capture leaves the previous run as it was. Nothing is written to the project: the board is never saved. Where `kicad-cli` can (KiCad 10), the DRC and the copper renders refill the zones first, in memory (`--refill-zones`, `--check-zones`), so a track added since the last refill shows as it will be poured, not as a clearance error against the old fill. A `kicad-cli` without those options (KiCad 9) can't; the capture then says so, the DRC export has `zones_refilled: false`, and the zones are as last saved: refill them in KiCad (B) and save before capturing. (Like KiCad itself, `kicad-cli` writes a `<project>.kicad_prl` of view settings when the project has none.)

Renders use KiCad's built-in colour theme, not the one set in your editor, so every capture looks alike.

Options: `sch` / `brd` write one side's JSON and checks without renders, `images` the renders only (as in `fusion_export.py`); `--no-board` (with `all`) is a schematic capture that also clears the previous run's board files; `--skip-images` (with `all`), `--skip-checks`; `--out`, `--design`; `--render-width` / `--render-height` (3D views, default 2400 × 1800); `--sch-dpi` / `--brd-dpi` (render resolution, default 300 / 1200 as in the Fusion capture); `--timeout` (seconds per `kicad-cli` call, default 600, or `THOMSONLINT_KICAD_TIMEOUT`). KiCad older than 9 is refused; the kicad-cli used is `--kicad-cli` / `KICAD_CLI`, else the one on PATH, else the newest in the standard install folders.

The folder rule was once "spaces become `_`" (`kicad-export.py`); a folder made that way is still used when the new-rule folder does not exist, with a note suggesting the rename.

The capture says when KiCad has the project open (its lock files are there): edits not saved there are not captured. It warns, too, when a file was saved by a newer KiCad than the `kicad-cli` it found, which may not read it. The report header shows each file's title-block revision (text variables such as `${REV}` filled in from the project), save time and, when the project is in git, its commit and whether it has uncommitted changes.

### Copper weight

The stackup export takes each copper layer's thickness from the board's physical stackup (Board Setup ▸ Physical Stackup) and gives it as `thickness_mm`, `copper_oz` (thickness / 0.035 mm) and `copper_oz_nominal` (the fab weight it rounds to: KiCad's "0.5 oz" inner preset is 0.0152 mm, 0.43 oz), with `copper_weight_source: "board stackup (<board>.kicad_pcb)"`. **Set your copper thickness there**: it is the one place KiCad, its impedance calculator, its fab outputs and the review all read. A layer whose thickness was never set gets KiCad's own default, 0.035 mm (1 oz, the thickness KiCad itself uses then), marked `copper_oz_source: "kicad_default"` and `copper_weight_set_in_kicad: false`; the capture prints a note and the review treats the weight as assumed.

Only when you are reviewing a design you can't edit (someone else's project) and know its copper weight from elsewhere, such as the fab order, write it in `copper.json` beside the exports (`{"layers": {"In1.Cu": 0.5}}`, by KiCad layer name or the name given in Board Setup): it fills layers the stackup leaves unset. Where the stackup has a thickness it wins, and a `copper.json` that disagrees by more than 0.1 oz gets a warning.

The export also holds the dielectrics (`stackup[]`: material, thickness, εr, loss tangent; sublayers separately), `board_thickness_mm`, `copper_finish` and `design_rules` (the project's minimum clearance, track width, annular ring, … in mm).

### ERC and DRC

Both run on every capture (`--skip-checks` turns them off) and are written in the shape of the Fusion capture's files: `errors[]` with `code` (KiCad's violation type), `description`, `severity`, `type` (`failure`, `warning`, `airwire` for unconnected items, `consistency` for schematic parity), `state` (`approved` when excluded in KiCad, with its `comment`), the first item's position, and `details[]` / `items[]` naming each item. `ignored_checks[]` lists the checks turned off in the project. The capture prints the counts and, like the Fusion capture, warns about every unexcluded item without stopping. A project with a board but no schematic has its DRC run without schematic parity (`schematic_parity_checked: false`). `zones_refilled` says whether the zones were refilled before the DRC (above).

### Without KiCad: kicad-export.py

```bash
python tools/kicad-export.py path/to/MyProject.kicad_pro
```

writes only `MyProject-thomson-export-sch.json` and `-brd.json` to `exports/<project>/` (`--output <dir>` for another folder), with no history, checks, stackup or renders. Without `kicad-cli` it can't read the schematic's netlist, so the schematic export takes its nets from the board (`nets_source: "board file"`): a net renamed in the schematic since the board was updated has the board's name, and without a board there are no nets at all (`nets_source` then starts with `none`, and it warns). Then review with `THOMSONLINT_NO_CAPTURE=1` set, so that `/design-review` uses those files instead of capturing.

### Generate the HTML report

`/design-review` and `run_review.py` do this. By hand:

```bash
python tools/gen_report.py exports/MyProject/MyProject-findings.json
```

writes `exports/MyProject/MyProject-review.html`, with triage capability (Open/Accept/Ignore per finding), and `exports/MyProject/thomsonlint-proof.json`, the [review proof](../CONTRIBUTING.md#the-review-proof) for pull requests (its `source` is `kicad_capture` for a capture by `kicad_capture.py`).

## What Gets Exported

### Schematic JSON

| Section | Contents |
|---------|----------|
| `components` | Reference, value, package, type classification, populate flag, custom attributes (Manufacturer, Partnumber, etc.) |
| `nets` | Net name, class (from project net classes), power/ground/clock/differential flags, voltage guess, pin list with directions (from each pin's electrical type) |
| `nets_source` | where `nets` came from: the schematic's own netlist (`kicad_capture.py`), `board file` (`kicad-export.py` alone), or `none: …` (no board and no `kicad-cli`: no nets, which says nothing about the design) |
| `analysis` | Power nets, ground nets, differential pairs, clock nets, floating inputs, single-pin nets |

### Board JSON

| Section | Contents |
|---------|----------|
| `components` | Reference, package, position (mm), rotation, side (top/bottom), pads with coordinates, type, shape, size, angle and drill. Each pad's `layers` lists its copper layers top to bottom (`*.Cu` of a THT pad expanded to the board's stack, none for a bare NPTH hole), then its mask and paste layers. `vias_in_pad` (only if any) lists the vias whose drill hole lies wholly or partly in the pad's copper on a shared copper layer, with position, drill and net (trapezoid and custom pads are tested as their size rectangle, which for a custom pad is the anchor only) |
| `board` | Outline dimensions, copper layers, `holes` (every via with net, size, drill and layers; every plated/non-plated pad hole), `polygons` (zones and rule areas with net, layers, name, defined outline, keepout rules, owning footprint). A via hole in a pad carries `in_pad`: the `ref` and `pad` it sits in |
| `signals` | Per-net trace length (straight segments and arcs, arcs measured along the curve), width range, via count, segment count (arcs included). Full trace segments for clock/differential/high-speed nets, each with `length_mm`; arcs also carry their mid point `mid_x_mm`/`mid_y_mm` |
| `analysis` | Decoupling proximity (IC power pin to nearest cap, pad-to-pad), component-to-edge distances (pad copper to the nearest Edge.Cuts segment, following notches and arcs), ground plane layers |

### Signal Classification

The export automatically classifies nets:
- **Power**: VCC, VDD, VBUS, +3V3, +5V, 3V3, 1V8, PWR, etc.
- **Ground**: GND, AGND, DGND, VSS, etc.
- **Clock**: CLK, XTAL, SCK, SCLK, OSC, etc.
- **Differential pairs**: `_P`/`_N`, `_DP`/`_DN`, `D+`/`D-` suffixes — with interface detection (USB, CAN, Ethernet, HDMI, LVDS, PCIe, SATA, MIPI)

Components are classified by reference designator prefix (U=IC, C=capacitor, R=resistor, D=diode/LED/TVS, J=connector, FB=ferrite bead, TP=test point, etc.).

## Features

- **Parser needs no KiCad** — the JSON exports come from parsing the S-expression files directly (`kicad-export.py`, which `kicad_capture.py` uses); only the checks and renders need `kicad-cli`
- **Hierarchical schematics** — recursively processes all sub-sheets with correct instance resolution
- **Net class support** — reads net class assignments from `.kicad_pro`
- **Pre-computed analysis** — decoupling proximity uses actual pad coordinates (not component centroids) for accurate distance measurements
- **No dependencies** — `kicad-export.py` is Python standard library only

## Supported Versions

Tested against real projects from both major releases:

| KiCad | PCB format | Schematic format | Board net references |
|-------|-----------|------------------|----------------------|
| 9.0   | `20241229` | `20250114` | Top-level net table `(net N "name")`; pads/tracks/vias/zones reference nets by integer ordinal |
| 10.0  | `20260206` | `20260306` | No net table; pads/tracks/vias/zones carry the name inline as `(net "name")` |

The exporter detects the format automatically. For KiCad 10 boards (which
dropped the net table and integer ordinals) it synthesizes sequential net
ordinals in discovery order so the JSON output shape is identical across
versions. Compatible with any KiCad 9.x or 10.x project.
