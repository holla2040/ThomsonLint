"""Offline replay of Fusion electronics reads, including complete export assembly."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import fusion_export as fx
import gen_report
import run_history
import run_review

DATA = Path(__file__).parent / "fixtures" / "fusion"


def load(name):
    return json.loads((DATA / name).read_bytes())


def saved(kind):
    return load(next(DATA.glob(f"temp_*-export-{kind}.json")).name)


class Replay:
    def __init__(self, side="schematic"):
        self.side = side
        self.pages = {s: load(s + "-pages.json") for s in ("schematic", "board")}
        self.commands = []
        self.has_board = True
        self.refused = set()

    def set_rows(self, key, rows):
        pages = {"0": {"items": rows, "coordinate_unit": "mm"}}
        if rows:
            pages[str(len(rows))] = {"items": []}
        self.pages[self.side][key] = pages

    def read(self, entity, obj):
        key = entity.removeprefix("electronics.")
        if key in self.refused:
            raise fx.BridgeError("refused " + entity)
        if key == "Board" and self.side != "board":
            return {"items": []}
        page = obj["pagination"]
        assert page["limit"] == 1000
        return self.pages[self.side][key][str(page["offset"])]

    def execute_script(self, src):
        if src == fx.HAS_BOARD_SCRIPT:
            return {"message": "THOMSONLINT_BOARD " + ("yes" if self.has_board else "no")}
        if src == fx.DOC_INFO_SCRIPT:
            entity = "Schematic" if self.side == "schematic" else "Board"
            name = self.pages[self.side][entity]["0"]["items"][0]["name"].rsplit(".", 1)[0]
            return {"message": "THOMSONLINT_DOC " + json.dumps({"name": name, "unsaved_changes": False})}
        return {"success": True}

    def call_tool(self, name, args):
        assert name == "fusion_mcp_read" and args["operation"] == "open"
        return {"results": [{"name": n, "isModified": False} for n in ("temp sch", "temp brd")]}

    def run_eagle(self, command):
        self.commands.append(command)
        assert command in ("EDIT .brd;", "EDIT .S1;")
        self.side = "board" if command == "EDIT .brd;" else "schematic"
        return {"success": True}


def test_gather_schematic_from_fusion():
    doc = fx.Exporter(Replay()).gather_schematic()
    expected = saved("sch")
    for field in ("components", "nets", "analysis", "notes"):
        assert doc[field] == expected[field]
    assert doc["project"] == {"name": "temp sch.sch", "sheets": 2, "variant": "''", "variants": []}
    parts = {p["ref"]: p for p in doc["components"]}
    assert len(parts) == 33 and parts["U1"]["attributes"]["LCSC"] == "C52717"
    gnd = next(n for n in doc["nets"] if n["name"] == "GND")
    assert {"part": "U1", "pin": "VSS", "direction": "PWR"} in gnd["pins"]
    assert all(pin["part"] in parts for net in doc["nets"] for pin in net["pins"])
    assert doc["analysis"]["floating_inputs"] == [{"part": "U2", "pin": "FB"}]


def test_gather_board_stack_and_waivers_from_fusion(tmp_path):
    exp = fx.Exporter(Replay("board"))
    doc, stack = exp.gather_board()
    expected = saved("brd")
    for field in ("components", "board", "signals", "analysis"):
        assert doc[field] == expected[field]
    fx.apply_copper_weights(stack, tmp_path)
    for field in ("copper_stack", "all_layers", "copper_layer_count"):
        assert stack[field] == saved("stack")[field]
    assert [c["layer_number"] for c in stack["copper_stack"]] == [1, 2, 303, 304]
    assert doc["board"]["area"]["width_mm"] == 29.6
    via = doc["board"]["vias"][0]
    assert (via["signal"], via["start_layer"], via["end_layer"]) == ("GND", 1, 304)
    assert doc["board"]["polygons"][0]["outline_mm"][0] == [-14.605, 1.27]
    cap = doc["analysis"]["decoupling_proximity"][0]
    assert (cap["ic_ref"], cap["ic_pin"], cap["cap_ref"], cap["distance_mm"]) == ("U1", "9", "C3", 2.27)
    drc = exp.gather_drc()
    assert drc["errors"] == saved("drc")["errors"]
    assert (drc["error_count"], drc["active_count"]) == (2, 0)


def test_legacy_export_parity():
    legacy = load("legacy-fields.json")
    sch = fx.Exporter(Replay()).gather_schematic()
    brd, _ = fx.Exporter(Replay("board")).gather_board()
    for doc, field, packages in [(sch, "nets", "sch_packages"), (brd, "signals", "brd_packages")]:
        assert {row["name"]: {k: row[k] for k in ("is_ground", "is_power", "is_clock")}
                for row in doc[field]} == legacy[field]
        assert {part["ref"]: part["package"] for part in doc["components"]} == legacy[packages]


def test_extra_schematic_cases():
    bridge = Replay()
    pages = bridge.pages["schematic"]
    pages["PartAttribute"]["0"]["items"].append({"part_object_id": 2653, "name": "DNP", "value": "1"})
    pages["Net"]["0"]["items"].extend([
        {"object_id": -1, "name": "USB_P", "net_class_number": 7},
        {"object_id": -2, "name": "USB_N"}])
    pages["NetClass"]["0"]["items"].append({"number": 7, "name": "fast", "width": 0.2})
    pages["Pin"]["0"]["items"].append({"object_id": -3, "name": "TX", "direction": 2})
    pages["PinRef"]["0"]["items"].append({"part_object_id": 2653, "net_object_id": -1, "pin_object_id": -3})
    # Edited batches have new terminal offsets.
    for key in ("Net", "NetClass", "Pin", "PinRef", "PartAttribute"):
        bridge.set_rows(key, pages[key]["0"]["items"])
    doc = fx.Exporter(bridge).gather_schematic()
    assert not next(p for p in doc["components"] if p["ref"] == "U1")["populate"]
    pos, neg = doc["nets"][-2:]
    assert pos["class"]["width_mm"] == 0.2 and pos["class"]["name"] == "fast"
    assert (pos["diff_pair_partner"], neg["diff_pair_partner"]) == ("USB_N", "USB_P")
    assert doc["analysis"]["single_pin_nets"] == ["USB_P"]
    assert doc["analysis"]["differential_pairs"][0]["positive"] == "USB_P"


def test_only_later_part_has_dnp():
    bridge = Replay()
    read = bridge.read

    def filtered(entity, obj):
        if entity != "electronics.PartAttribute":
            return read(entity, obj)
        target = [{"property": "part_object_id", "op": "eq", "value": 2653}]
        if obj.get("filters") == target and not obj["pagination"]["offset"]:
            return {"items": [{"part_object_id": 2653, "name": "DNP", "value": "1"}]}
        return {"items": []}

    bridge.read = filtered
    bridge.pages["schematic"]["Part"]["0"]["items"].reverse()
    doc = fx.Exporter(bridge).gather_schematic()
    assert not next(p for p in doc["components"] if p["ref"] == "U1")["populate"]


@pytest.mark.parametrize("side, key, field", [("board", "Error", "errors"), ("schematic", "Text", "notes")])
def test_unavailable_is_distinct_from_empty(side, key, field):
    bridge = Replay(side)
    bridge.pages[side][key]["0"]["items"] = []
    exp = fx.Exporter(bridge)
    gather = exp.gather_drc if side == "board" else exp.gather_schematic
    assert gather()[field] == []
    bridge.refused.add(key)
    result = gather()
    assert (result if side == "board" else result[field]) is None


def test_bottom_pad_and_signal_isolation():
    bridge = Replay("board")
    # Asymmetric package, one connected pad, one unconnected. Only one mm
    # of the bottom segment lies on its own pad. Top and other-net pads overlap.
    data = {
        "Element": [dict(object_id=1, name="U1", package_object_id=2, x=10, y=20, angle=90, mirror=True)],
        "Package": [dict(object_id=2, name="P")],
        "Contact": [dict(name="1", package_object_id=2, x=-1, y=0.5),
                    dict(name="2", package_object_id=2, x=0, y=-2)],
        "ContactRef": [dict(element_object_id=1, contact_object_id=3, signal_object_id=4)],
        "Smd": [dict(object_id=3, name="1", x=10.5, y=19, layer=16, signal="VCC", dx=2, dy=1),
                dict(object_id=5, x=8.5, y=19, layer=1, signal="VCC", dx=2, dy=1),
                dict(object_id=6, x=8.5, y=19, layer=16, signal="OTHER", dx=2, dy=1)],
        "Signal": [dict(object_id=4, name="VCC")],
        "Wire": [dict(signal_object_id=4, layer=304, x1=7.5, y1=19, x2=10.5, y2=19, width=0.2)],
        "Pad": [], "Via": [], "PolyPour": [],
    }
    for key, items in data.items():
        bridge.set_rows(key, items)
    board, _ = fx.Exporter(bridge).gather_board()
    part, = board["components"]
    assert part["side"] == "bottom"
    assert part["pads"] == [{"name": "1", "x_mm": 10.5, "y_mm": 19},
                            {"name": "2", "x_mm": 8, "y_mm": 20}]
    signal, = board["signals"]
    assert (signal["trace_length_mm"], signal["on_pad_length_mm"]) == (2, 1)


# Design name -> (its folder, how its files spell it). Fusion writes "/" as "_".
PUNCTUATED = {
    "Power [AB]": ("Power__AB_", "Power_[AB]"),
    "Power {A}": ("Power__A_", "Power_{A}"),
    "Motor (Left/2)": ("Motor__Left_2_", "Motor_(Left_2)"),
    "Motor +5V": ("Motor__5V", "Motor_+5V"),
    "R&D Board A": ("R_D_Board_A", "R&D_Board_A"),
    "Rev 1,2": ("Rev_1_2", "Rev_1,2"),
    "A~B": ("A_B", "A~B"),
    "Caf\u00e9 #2": ("Caf\u00e9__2", "Caf\u00e9_#2"),
    "my.design": ("my", "my.design"),
    "temp": ("temp", "temp"),
}
OLD = b'{"export_date":"1/1/2001 1:00 PM"}'


def open_design(monkeypatch, sch, brd):
    """Fusion with these two documents open."""
    bridge = Replay()
    for side, entity, name in [("schematic", "Schematic", f"{sch}.sch"), ("board", "Board", f"{brd}.brd")]:
        bridge.pages[side][entity]["0"]["items"][0]["name"] = "C:/Temp/" + name.replace("/", "_")
    monkeypatch.setattr(fx, "FusionBridge", lambda host: bridge)


def capture(root, *options):
    args = fx.build_args(["all", "--skip-images", *options])
    args.exports_root = str(root)       # the default output path, but not the real exports/
    assert fx.run(args) == 0
    return args._resolved_out


def exports_of(sch, brd):
    return {f"{sch}-thomson-export-sch.json"} | {
        f"{brd}-thomson-export-{kind}.json" for kind in ("brd", "stack", "drc")}


def contents(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*")
            if p.is_file() and "history" not in p.relative_to(folder).parts}


def findings_for(name):
    doc = json.loads((DATA.parents[1] / "sample_findings.json").read_text(encoding="utf-8"))
    doc["project_name"] = name
    return json.dumps(doc)


def write_report(monkeypatch, findings):
    monkeypatch.setattr(sys, "argv", ["gen_report.py", str(findings)])
    gen_report.main()


@pytest.mark.parametrize("name", PUNCTUATED)
def test_a_capture_keeps_the_last_run_of_an_existing_folder(tmp_path, monkeypatch, name):
    """Folder names have "_" where file names keep the character."""
    folder, base = PUNCTUATED[name]
    root = tmp_path / "exports"
    out = root / folder
    (out / "preview").mkdir(parents=True)
    exports = exports_of(f"{base}_sch", f"{base}_brd")
    for file in exports:
        (out / file).write_bytes(OLD)
    (out / "preview" / f"{base}_sch-img-sch-p1.png").write_bytes(b"small")
    (out / f"{folder}-findings.json").write_text(findings_for(folder), encoding="utf-8")
    (out / f"{folder}-review.html").write_text("report", encoding="utf-8")
    (out / "copper.json").write_text('{"default_oz": 2}', encoding="utf-8")
    open_design(monkeypatch, f"{name} sch", f"{name} brd")

    assert capture(root) == out
    assert [p.name for p in root.iterdir()] == [folder]         # no second folder
    previous = out / "history" / "20010101-130000"
    assert all((previous / file).read_bytes() == OLD for file in exports)
    assert (previous / "preview" / f"{base}_sch-img-sch-p1.png").read_bytes() == b"small"
    assert (previous / f"{folder}-findings.json").is_file()
    assert (previous / f"{folder}-review.html").is_file()
    assert {p.name for p in out.iterdir() if p.is_file()} == exports | {"copper.json"}
    current, = [d for d in (out / "history").iterdir() if d != previous]
    # A JSON-only capture leaves the images, so they belong to this run, too.
    assert contents(current) == {f: data for f, data in contents(out).items() if f != "copper.json"}

    # The folder can be reviewed by its name, and the report joins the same run.
    assert run_review.detect_project(root, None)[0] == folder
    assert run_review.detect_project(root, folder)[2] is not None
    findings = out / f"{folder}-findings.json"
    findings.write_text(findings_for(folder), encoding="utf-8")
    write_report(monkeypatch, findings)
    assert {p.name for p in current.iterdir() if p.is_file()} == exports | {
        findings.name, f"{folder}-review.html", run_history.PROOF_NAME}
    assert len(list((out / "history").iterdir())) == 2


def test_report_archives_a_run_that_was_never_copied(tmp_path, monkeypatch):
    """A folder from before: gen_report knows only the folder's name."""
    out = tmp_path / "exports" / "Motor__Left_2_"
    out.mkdir(parents=True)
    exports = exports_of("Motor_(Left_2)_sch", "Motor_(Left_2)_brd")
    for file in exports:
        (out / file).write_bytes(OLD)
    findings = out / "Motor__Left_2_-findings.json"
    findings.write_text(findings_for("Motor__Left_2_"), encoding="utf-8")
    write_report(monkeypatch, findings)
    kept = out / "history" / "20010101-130000"
    assert {p.name for p in kept.iterdir()} == exports | {
        findings.name, "Motor__Left_2_-review.html", run_history.PROOF_NAME}


BRACKETS, TWIN = "Motor_(Left_2)", "Motor__Left_2_"


@pytest.mark.parametrize("name, other", [(BRACKETS, TWIN), (TWIN, BRACKETS), (BRACKETS, "Motor_[Left_2]"),
                                         ("my.design", "my"), ("my", "my.design"), ("my.design", "my.other"),
                                         ("temp", "temp_sensor"), ("temp_sensor", "temp")])
@pytest.mark.parametrize("had_run", [True, False])
def test_a_flat_folder_capture_leaves_the_other_design_alone(tmp_path, monkeypatch, capsys,
                                                             name, other, had_run):
    for base in [other] + [name] * had_run:
        for file in exports_of(f"{base}_sch", f"{base}_brd"):
            (tmp_path / file).write_bytes(OLD)
        (tmp_path / f"{base}-findings.json").write_text(findings_for(base), encoding="utf-8")
    theirs = {f: data for f, data in contents(tmp_path).items()
              if f in exports_of(f"{other}_sch", f"{other}_brd") | {f"{other}-findings.json"}}
    open_design(monkeypatch, f"{name} sch", f"{name} brd")
    capture(tmp_path, "--out", str(tmp_path))

    now = contents(tmp_path)
    assert {f: now.get(f) for f in theirs} == theirs
    history = tmp_path / "history"
    assert not [p for p in history.rglob("*") if p.name in theirs]
    ours = exports_of(f"{name}_sch", f"{name}_brd")
    runs = [{p.name for p in d.iterdir()} for d in history.iterdir()]
    assert len(runs) == 1 + had_run and all(ours <= run for run in runs)
    assert ("also holds exports of " + other in capsys.readouterr().err) == (not name.startswith("temp"))


def test_a_flat_folder_report_copies_no_exports_it_cannot_place(tmp_path, monkeypatch, capsys):
    """"Motor__Left_2_" may be either of these; "Motor_(Left_2)" is one of them."""
    for base in (BRACKETS, "Motor_[Left_2]"):
        for file in exports_of(f"{base}_sch", f"{base}_brd"):
            (tmp_path / file).write_bytes(OLD)
    for base in (TWIN, BRACKETS):
        (tmp_path / f"{base}-findings.json").write_text(findings_for(base), encoding="utf-8")
    before = contents(tmp_path)
    assert run_history.clear_generated(tmp_path, TWIN, run_history.ALL_KINDS) == []
    assert contents(tmp_path) == before
    write_report(monkeypatch, tmp_path / f"{TWIN}-findings.json")
    review, = (tmp_path / "history").iterdir()
    assert {p.name for p in review.iterdir()} == {f"{TWIN}-findings.json", f"{TWIN}-review.html"}
    assert "only the findings and report were copied" in capsys.readouterr().err
    assert gen_report.collect_design_info(str(tmp_path / f"{TWIN}-findings.json"), TWIN)["files"] == []

    write_report(monkeypatch, tmp_path / f"{BRACKETS}-findings.json")
    kept, = [d for d in (tmp_path / "history").iterdir() if d != review]
    assert {p.name for p in kept.iterdir()} == exports_of(f"{BRACKETS}_sch", f"{BRACKETS}_brd") | {
        f"{BRACKETS}-findings.json", f"{BRACKETS}-review.html"}


def test_a_twin_in_the_designs_own_folder_is_not_cleared(tmp_path, monkeypatch, capsys):
    """Both designs go to exports/Motor__Left_2_/, so this one's capture finds
    the other's exports there, and findings that must be theirs."""
    out = tmp_path / TWIN
    out.mkdir()
    for file in exports_of(f"{BRACKETS}_sch", f"{BRACKETS}_brd"):
        (out / file).write_bytes(OLD)
    (out / f"{TWIN}-findings.json").write_text(findings_for(TWIN), encoding="utf-8")
    before = contents(out)
    open_design(monkeypatch, f"{TWIN} sch", f"{TWIN} brd")
    assert capture(tmp_path) == out
    now = contents(out)
    assert {f: now.get(f) for f in before} == before
    assert "also holds exports of " + BRACKETS in capsys.readouterr().err


@pytest.mark.parametrize("old, new, folder", [
    ("Bd rev1.2", "Bd rev1.3", "Bd_rev1"), ("Motor (L)", "Motor [L]", "Motor__L_"),
    ("Motor__L_", "Motor (L)", "Motor__L_"), ("Motor (L)", "Motor__L_", "Motor__L_")])
def test_no_review_is_lost_when_a_rename_keeps_the_folder(tmp_path, monkeypatch, old, new, folder):
    root = tmp_path / "exports"
    out = root / folder
    out.mkdir(parents=True)
    findings, report = out / f"{folder}-findings.json", out / f"{folder}-review.html"
    names = {n: exports_of(*(f"{n.replace(' ', '_')}_{side}" for side in ("sch", "brd")))
             for n in (old, new)}

    def review(text):
        doc = json.loads(findings_for(folder))
        doc["issues"][0]["description"] = text
        findings.write_text(json.dumps(doc), encoding="utf-8")

    for file in names[old]:
        (out / file).write_bytes(OLD)
    review("review 0")                  # before there was a history
    report.write_text("review 0", encoding="utf-8")
    open_design(monkeypatch, f"{new} sch", f"{new} brd")
    for n in (1, 2):
        before = findings.read_bytes()
        assert capture(root) == out
        assert findings.read_bytes() == before and report.is_file()      # not cleared
        assert all((out / file).read_bytes() == OLD for file in names[old])
        review(f"review {n}")
        write_report(monkeypatch, findings)

    copies = {}
    for d in (out / "history").iterdir():
        files = {p.name for p in d.iterdir()}
        if findings.name in files:
            text = (d / findings.name).read_text(encoding="utf-8")
            copies[json.loads(text)["issues"][0]["description"]] = d
            # Findings and report only: no exports to pass off as theirs.
            assert files == {findings.name, report.name} and "-review" in d.name
            assert '"documents": []' in (d / report.name).read_text(encoding="utf-8")
        else:
            assert files == names[new]
    assert set(copies) == {"review 0", "review 1", "review 2"}
    assert len([d for d in (out / "history").iterdir() if "-review" in d.name]) == 3


@pytest.mark.parametrize("sch, brd, folder", [
    ("Rev 1,2 sch", "Rev 1_2 brd", "Rev_1_2"),          # spelled differently
    ("power-board", "power-board", "power")])           # both end like a suffix
def test_one_design_under_two_names_is_archived_whole(tmp_path, monkeypatch, sch, brd, folder):
    out = tmp_path / folder
    out.mkdir()
    exports = exports_of(sch.replace(" ", "_"), brd.replace(" ", "_"))
    for file in exports:
        (out / file).write_bytes(OLD)
    (out / f"{folder}-findings.json").write_text(findings_for(folder), encoding="utf-8")
    open_design(monkeypatch, sch, brd)
    assert capture(tmp_path) == out
    previous = out / "history" / "20010101-130000"
    assert exports | {f"{folder}-findings.json"} <= {p.name for p in previous.iterdir()}
    current, = [d for d in (out / "history").iterdir() if d != previous]
    assert {p.name for p in current.iterdir()} == exports


@pytest.mark.parametrize("mode", ["full", "no-board", "absent", "interrupted"])
def test_capture_and_recovery(mode, tmp_path, monkeypatch):
    bridge = Replay()
    bridge.has_board = mode != "absent"
    if mode == "interrupted":
        bridge.refused.add("Wire")
    monkeypatch.setattr(fx, "FusionBridge", lambda host: bridge)
    out = tmp_path / "exports" / "temp"
    out.mkdir(parents=True)
    old = out / "temp_brd-thomson-export-brd.json"
    old.write_bytes(b'{"export_date":"1/1/2001 1:00 PM"}')
    args = fx.build_args(["all", "--out", str(out), "--skip-images"] +
                         (["--no-board"] if mode == "no-board" else []))
    assert fx.run(args) == (2 if mode == "interrupted" else 0)
    assert (out / "history" / "20010101-130000" / old.name).read_bytes() == b'{"export_date":"1/1/2001 1:00 PM"}'
    expected = {"temp_sch-thomson-export-sch.json"}
    if mode == "full":
        expected.update(p.name for p in DATA.glob("temp_brd-*.json"))
        assert bridge.commands == ["EDIT .brd;", "EDIT .S1;"]
    elif mode != "interrupted":
        assert not bridge.commands
    assert {p.name for p in out.glob("*.json")} == expected
    assert bridge.side == "schematic"       # also after an interruption
    if mode == "interrupted":
        assert bridge.commands == ["EDIT .brd;", "EDIT .S1;"]
    else:
        _, sch, brd = run_review.detect_project(out.parent, "temp")
        assert (brd is not None) == (mode == "full")
        assert json.loads(sch.read_bytes())["project"]["document"]["unsaved_changes_at_end"] is False
        info = gen_report.collect_design_info(str(out / "temp-findings.json"), "temp")
        assert set(info["files"]) == expected


def test_a_failure_on_the_schematic_sends_no_edit(tmp_path):
    """EDIT .S1 while sheet 1 is open arms the dialog latch."""
    bridge = Replay()
    fx.Exporter(bridge).back_to_schematic()
    assert bridge.commands == []
    bridge.side = "board"
    fx.Exporter(bridge).back_to_schematic()
    assert bridge.commands == ["EDIT .S1;"] and bridge.side == "schematic"


def test_a_full_capture_renders_both_editors(tmp_path, monkeypatch):
    bridge, exp = Replay(), None
    exp = fx.Exporter(bridge)

    def render(side, tail):
        def image(prefix, dpi):
            assert bridge.side == side
            path = Path(prefix + tail)
            path.write_bytes(side.encode())
            return [str(path)]
        return image
    monkeypatch.setattr(exp, "images_schematic", render("schematic", "-img-sch-p1.png"))
    monkeypatch.setattr(exp, "images_board", render("board", "-img-silk-top.png"))
    out = tmp_path / "exports/temp"
    fx.cmd_all(exp, fx.build_args(["all", "--out", str(out), "--share", str(tmp_path / "share")]))
    assert {p.name: p.read_bytes() for p in out.glob("*.png")} == {
        "temp_sch-img-sch-p1.png": b"schematic", "temp_brd-img-silk-top.png": b"board"}
    assert bridge.side == "schematic"


def test_no_board_capture_with_images(tmp_path, monkeypatch):
    bridge = Replay()

    def image(prefix, dpi):
        assert bridge.side == "schematic"
        path = Path(prefix + "-img-sch-p1.png")
        path.write_bytes(b"new")
        return [str(path)]

    exp = fx.Exporter(bridge)
    monkeypatch.setattr(exp, "images_schematic", image)
    monkeypatch.setattr(exp, "ensure_board", lambda: pytest.fail("board requested"))
    monkeypatch.setattr(exp, "images_board", lambda *a: pytest.fail("board images requested"))
    out = tmp_path / "exports/temp"
    out.mkdir(parents=True)
    stale = out / "temp_brd-img-silk-top.png"
    stale.write_bytes(b"stale")
    args = fx.build_args(["all", "--no-board", "--out", str(out), "--share", str(tmp_path / "share")])
    fx.cmd_all(exp, args)
    assert not stale.exists() and not bridge.commands
    assert (out / "temp_sch-img-sch-p1.png").read_bytes() == b"new"
    assert next((out / "history").glob("*/" + stale.name)).read_bytes() == b"stale"


def test_real_schematic_only_export(tmp_path):
    source = next(DATA.glob("*noboard*json"))
    path = tmp_path / source.name
    path.write_bytes(source.read_bytes())
    name, sch, brd = run_review.detect_project(tmp_path, None)
    assert sch == path and brd is None
    info = gen_report.collect_design_info(str(tmp_path / "findings.json"), name)
    assert [d["role"] for d in info["documents"] if d["role"] != "Design"] == ["Schematic"]


def test_every_copper_wire_is_exported_once():
    """Against Fusion's own rows: totals still agree if a wire is lost from
    both the segments and the sums."""
    replay = Replay("board")
    doc, _ = fx.Exporter(replay).gather_board()
    rows = lambda key: [r for page in replay.pages["board"][key].values() for r in page["items"]]
    signals = {s["object_id"]: s["name"] for s in rows("Signal")}
    copper = {1, 2, 303, 304}       # this board's layers, read off its stackup

    def ends(x1, y1, x2, y2):
        return tuple(sorted([(round(x1, 4), round(y1, 4)), (round(x2, 4), round(y2, 4))]))
    want = sorted((signals[w["signal_object_id"]], w["layer"], round(w["width"], 4),
                   ends(w["x1"], w["y1"], w["x2"], w["y2"]))
                  for w in rows("Wire") if w["signal_object_id"] in signals
                  and w["layer"] in copper and not w["poly_pour_object_id"])
    got = sorted((s["name"], g["layer"], round(g["width_mm"], 4),
                  ends(g["x1_mm"], g["y1_mm"], g["x2_mm"], g["y2_mm"]))
                 for s in doc["signals"] for g in s["trace_segments"])
    assert len(want) > 200 and got == want


def test_every_net_exports_its_trace_segments():
    """Per-segment width and layer for every net, not only clock and
    high-speed ones: Codex's review had to read the motor rail's segment
    widths from Fusion because the export lacked them."""
    doc, _ = fx.Exporter(Replay("board")).gather_board()
    for s in doc["signals"]:
        segs = s["trace_segments"]
        assert len(segs) == s["segment_count"]
        assert all({"layer", "x1_mm", "y1_mm", "x2_mm", "y2_mm", "width_mm", "length_mm"} <= set(g) for g in segs)
        if segs:
            assert min(g["width_mm"] for g in segs) <= s["min_width_mm"] <= s["max_width_mm"]
            assert max(g["width_mm"] for g in segs) == s["max_width_mm"]
            # the on-pad share comes off the segment lengths to give the trace length
            assert sum(g["length_mm"] - g.get("on_pad_mm", 0) for g in segs) == pytest.approx(
                s["trace_length_mm"], abs=1e-3)
    nine = next(s for s in doc["signals"] if s["name"] == "9V0")
    widths = {g["width_mm"] for g in nine["trace_segments"]}
    assert {0.254, 1.651} <= widths          # a 1.651 mm rail with 0.254 mm necks


def test_decoupling_finds_ics_by_their_whole_prefix():
    """Parts named IC1... had no decoupling rows, and CN1 could pass for a capacitor."""
    replay = Replay("board")
    pages = replay.pages["board"]["Element"]
    for page in pages.values():
        for row in page["items"]:
            # C3 is U1's nearest capacitor, so a connector there must be noticed.
            row["name"] = {"U1": "IC1", "C3": "CN1"}.get(row["name"], row["name"])
    doc, _ = fx.Exporter(replay).gather_board()
    rows = doc["analysis"]["decoupling_proximity"]
    before = saved("brd")["analysis"]["decoupling_proximity"]
    assert {r["ic_ref"] for r in rows} == {r["ic_ref"].replace("U1", "IC1") for r in before}
    assert "CN1" not in {r["cap_ref"] for r in rows}
    pin9, = [r for r in rows if (r["ic_ref"], r["ic_pin"]) == ("IC1", "9")]
    assert (pin9["cap_ref"], pin9["distance_mm"]) == ("C2", 13.49)      # not CN1 at 2.27


def test_kicad_decoupling_goes_by_prefix_too():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "kx", Path(__file__).resolve().parents[1] / "tools" / "kicad-export.py")
    kx = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(kx)
    parts = [{"ref": r, "pads": [{"name": "1", "net_name": "+5V", "x_mm": x, "y_mm": 0}]}
             for r, x in (("IC1", 0), ("CN1", 1), ("C1", 5))]
    rows = kx.compute_decoupling_proximity(parts)
    assert [(r["ic_ref"], r["cap_ref"], r["distance_mm"]) for r in rows] == [("IC1", "C1", 5.0)]


def test_a_capture_becomes_one_consistent_report(tmp_path, monkeypatch, capsys):
    """Offline, end to end: replayed capture, a fixed reviewer's answer, both
    validators, the visible report and the archive, all of the same run."""
    import shutil
    from staging import sample_findings, stage_repo
    from test_report_browser import run_page
    stage_repo(tmp_path)
    for f in ("fusion_export.py", "fusion_bridge.py", "fusion_scripts.py"):
        shutil.copy2(Path(fx.__file__).parent / f, tmp_path / "tools" / f)
    bridge = Replay()
    monkeypatch.setattr(fx, "FusionBridge", lambda host: bridge)
    import fusion_bridge
    monkeypatch.setattr(fusion_bridge, "main", lambda argv: 0)
    real = fx.build_args
    out = tmp_path / "exports" / "temp"
    monkeypatch.setattr(fx, "build_args", lambda argv: real(
        [a for a in argv if not a.startswith("--run-")] + ["--skip-images", "--out", str(out)]))
    monkeypatch.setattr(run_review, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(run_review, "find_claude", lambda: "claude")
    monkeypatch.setattr(run_review, "resolve_model", lambda _claude, _model: "model-x")
    monkeypatch.delenv("THOMSONLINT_NO_CAPTURE", raising=False)
    monkeypatch.chdir(tmp_path)

    def reviewer(cmd, cwd, stdout, env):
        doc = sample_findings("temp", summary="U1 pin 9 has C3 at 2.27 mm")
        doc["issues"], doc["cross_checks"] = doc["issues"][:1], []
        doc["issues"][0]["evidence"] = [{"note": "read", "source": f"exports/temp/{p.name}"}
                                        for p in sorted(out.glob("*-thomson-export-*.json"))]
        stdout.write(json.dumps({"result": "ok", "structured_output": doc}).encode())
        return __import__("types").SimpleNamespace(returncode=0)
    assert run_review.main([], runner=reviewer) == 0
    said = capsys.readouterr().out
    assert "could not check" not in said and "left" not in said.split("[5/6]")[1]

    report, findings = out / "temp-review.html", json.loads(
        (out / "temp-findings.json").read_text(encoding="utf-8"))
    runs = [d for d in (out / "history").iterdir()]
    assert len(runs) == 1
    exports = sorted(p.name for p in out.glob("*-thomson-export-*.json"))
    assert len(exports) == 4
    for name in exports:
        assert (runs[0] / name).read_bytes() == (out / name).read_bytes()
    look = """
return {summary: document.querySelector("#findings .card-summary").innerText,
        cards: document.querySelectorAll("#findings .card").length,
        version: document.querySelector("#designVersion").innerText,
        date: document.querySelector("#reviewDate").innerText};"""
    live = run_page(report, look)
    kept = run_page(runs[0] / report.name, look)
    assert live == kept and live["cards"] == 1
    assert live["summary"] == "U1 pin 9 has C3 at 2.27 mm"
    assert "temp sch" in live["version"] and "temp brd" in live["version"]
    info = gen_report.collect_design_info(str(out / "temp-findings.json"), "temp")
    assert info["fingerprint"] in live["version"] and "4 export files" in live["version"]
    assert live["date"] == findings["export_date"]
