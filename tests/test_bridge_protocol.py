"""Exercise both readers with a fake HTTP endpoint, never a live server."""
import io
import json
import re
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import fusion_bridge as fb
import fusion_export as fx


def endpoint(monkeypatch, pages, session=True):
    calls = []

    def respond(req, timeout):
        payload = json.loads(req.data)
        calls.append(payload)
        sid = req.get_header("Mcp-session-id")
        if payload["method"] == "initialize":
            assert sid is None
            reply = io.BytesIO(b"{}")
            reply.headers = {"mcp-session-id": "test-session"} if session else {}
            return reply
        assert sid == "test-session"
        if payload["method"] == "notifications/initialized":
            return io.BytesIO()
        assert payload["method"] == "tools/call"
        assert payload["params"]["name"] == "fusion_mcp_electronics_read"
        args = payload["params"]["arguments"]
        assert args["entity_type"] == "electronics.Wire"
        offset = args["object"]["pagination"]["offset"]
        page = pages[offset]
        if isinstance(page, bytes):
            return io.BytesIO(page)
        body = {"result": {"content": [{"type": "text", "text": json.dumps(page)}]}}
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(fb.urllib.request, "urlopen", respond)
    return fb.FusionBridge(host="127.0.0.1"), calls


@pytest.mark.parametrize("normalize", [False, True])
def test_session_filters_short_pages_and_units(monkeypatch, normalize):
    bridge, calls = endpoint(monkeypatch, {
        0: {"coordinate_unit": "mil", "items": [{"x": 1000, "width": 10}]},
        1: {"coordinate_unit": "inch", "items": [{"x": 2, "width": 0.02}]},
        2: {"items": []},
    })
    filters = [{"property": "layer", "op": "eq", "value": 1}]
    read = fx.Exporter(bridge)._read if normalize else bridge.read_all
    rows = read("electronics.Wire", {"filters": filters}, page=50)
    assert [c["method"] for c in calls] == ["initialize", "notifications/initialized"] + ["tools/call"] * 3
    assert [c["params"]["arguments"]["object"] for c in calls[2:]] == [
        {"pagination": {"limit": 50, "offset": i}, "filters": filters} for i in range(3)]
    assert [r["x"] for r in rows] == pytest.approx([25.4, 50.8] if normalize else [1000, 2])
    assert [r["width"] for r in rows] == pytest.approx([0.254, 0.508] if normalize else [10, 0.02])


@pytest.mark.parametrize("normalize", [False, True])
def test_second_page_refused(monkeypatch, normalize):
    bridge, _ = endpoint(monkeypatch, {0: {"items": [{"x": 1}]}, 1: {"error": "invalid filter"}})
    read = fx.Exporter(bridge)._read if normalize else bridge.read_all
    with pytest.raises(fb.BridgeError, match="invalid filter"):
        read("electronics.Wire")


@pytest.mark.parametrize("normalize", [False, True])
def test_runaway_guard_rejects_partial_results(monkeypatch, normalize):
    """100 pages are read; a read that has not ended by then is refused."""
    def reader(count):
        pages = {i: {"items": [{"x": i}]} for i in range(count)}
        pages[count] = {"items": []}
        bridge, calls = endpoint(monkeypatch, pages)
        return (fx.Exporter(bridge)._read if normalize else bridge.read_all), calls

    def offsets(calls):
        return [c["params"]["arguments"]["object"]["pagination"]["offset"]
                for c in calls if c["method"] == "tools/call"]
    # 99 pages of rows and the empty one that ends them: complete.
    read, calls = reader(fb.MAX_PAGES - 1)
    assert [r["x"] for r in read("electronics.Wire", page=1)] == list(range(99))
    assert offsets(calls) == list(range(100))
    read, calls = reader(fb.MAX_PAGES)
    with pytest.raises((fb.BridgeError, fx.CaptureError),
                       match=r"electronics\.Wire did not end after 100 pages \(100 rows\)"):
        read("electronics.Wire", page=1)
    assert offsets(calls) == list(range(100))


def test_missing_session_and_invalid_replies(monkeypatch):
    bridge, calls = endpoint(monkeypatch, {}, session=False)
    with pytest.raises(fb.BridgeError, match="Session-Id"):
        bridge.read_all("electronics.Wire")
    assert len(calls) == 1
    for body, error in [(b'{"error":"offline"}', fb.BridgeError),
                        (b'{', json.JSONDecodeError),
                        (b'{"result":{"content":[{"text":"{"}]}}', json.JSONDecodeError)]:
        bridge, _ = endpoint(monkeypatch, {0: body})
        with pytest.raises(error):
            bridge.read_all("electronics.Wire")


class RecordingFusion:
    """Fusion's end of the wire: runs each script it is sent against a fake
    ``adsk`` and records the text commands that reach the interpreter."""

    def __init__(self, monkeypatch, refuse=()):
        self.commands, self.methods, self.refuse = [], [], list(refuse)
        monkeypatch.setattr(fb.urllib.request, "urlopen", self.respond)

    def respond(self, req, timeout):
        payload = json.loads(req.data)
        self.methods.append(payload["method"])
        if payload["method"] != "tools/call":
            reply = io.BytesIO(b"{}")
            reply.headers = {"mcp-session-id": "s"}
            return reply
        call = payload["params"]
        assert call["name"] == "fusion_mcp_execute"
        assert call["arguments"]["featureType"] == "script"
        answer = self.execute(call["arguments"]["object"]["script"])
        return io.BytesIO(json.dumps({"result": {"content": [
            {"type": "text", "text": json.dumps(answer)}]}}).encode())

    def execute(self, source):
        if self.refuse:
            return {"success": False, "error": self.refuse.pop(0)}
        app = SimpleNamespace(executeTextCommand=self.commands.append)
        adsk = types.ModuleType("adsk")
        adsk.core = types.ModuleType("adsk.core")
        adsk.core.Application = SimpleNamespace(get=lambda: app)
        saved = {k: sys.modules.get(k) for k in ("adsk", "adsk.core")}
        sys.modules.update({"adsk": adsk, "adsk.core": adsk.core})
        try:
            space = {}
            exec(compile(source, "<sent>", "exec"), space)
            space["run"](None)
        finally:
            for k, v in saved.items():
                sys.modules.pop(k) if v is None else sys.modules.__setitem__(k, v)
        return {"success": True, "message": ""}


LATCHED = "Cannot perform 'script' while a command dialog is open"


@pytest.mark.parametrize("command", [
    "EDIT .brd;",
    r"RUN 'C:\Users\Public\thomson lint\new\export.ulp' 'C:\out dir\';",
    "RUN '/Users/me/.thomson lint/x.ulp';",
    "DISPLAY NONE; DISPLAY 1 17 'gesam-Maß';",
])
def test_an_eagle_command_reaches_fusion_unchanged(monkeypatch, command):
    fusion = RecordingFusion(monkeypatch)
    bridge = fb.FusionBridge(host="127.0.0.1")
    assert bridge.run_eagle(command) == {"success": True, "message": ""}
    assert fusion.commands == [f'Electron.run "SET CONFIRM YES; {command}"']
    assert fusion.methods == ["initialize", "notifications/initialized", "tools/call"]


def test_a_command_that_would_break_the_quoting_is_not_sent(monkeypatch):
    fusion = RecordingFusion(monkeypatch)
    with pytest.raises(ValueError, match="double quotes"):
        fb.FusionBridge(host="127.0.0.1").run_eagle('RUN "x.ulp";')
    assert fusion.methods == []


def test_the_capture_dispatches_through_the_real_bridge(monkeypatch):
    fusion = RecordingFusion(monkeypatch)
    exporter = fx.Exporter(fb.FusionBridge(host="127.0.0.1"))
    exporter._dispatch("EDIT .S1;")
    assert fusion.commands == ['Electron.run "SET CONFIRM YES; EDIT .S1;"']
    # A refusal is not taken for a sent command.
    fusion.refuse = [LATCHED] * 50
    with pytest.raises((fb.BridgeError, fx.CaptureError), match="command dialog|latched"):
        exporter._dispatch("EDIT .brd;")
    assert len(fusion.commands) == 1


def test_bridge_cli_eagle_and_read(monkeypatch, capsys):
    fusion = RecordingFusion(monkeypatch)
    assert fb.main(["--fusion-host", "127.0.0.1", "eagle", "WINDOW FIT;"]) == 0
    assert fusion.commands == ['Electron.run "SET CONFIRM YES; WINDOW FIT;"']
    capsys.readouterr()
    fusion.refuse = [LATCHED]
    assert fb.main(["--fusion-host", "127.0.0.1", "eagle", "WINDOW FIT;"]) == 4
    said = capsys.readouterr()
    assert "command dialog" in said.err and "dispatched" not in said.out


def test_bridge_cli_read(monkeypatch, capsys):
    _, calls = endpoint(monkeypatch, {0: {"items": [{"x": 7}]}, 1: {"items": []}})
    assert fb.main(["--fusion-host", "127.0.0.1", "read", "electronics.Wire"]) == 0
    assert '"x": 7' in capsys.readouterr().out and calls[-1]["method"] == "tools/call"


class Clock:
    """Time that passes only while the code sleeps."""

    def __init__(self, monkeypatch, on_sleep=lambda now: None):
        self.now, self.on_sleep = 0.0, on_sleep
        monkeypatch.setattr(fx.time, "time", lambda: self.now)
        monkeypatch.setattr(fx.time, "sleep", self.sleep)

    def sleep(self, seconds):
        self.now += seconds
        self.on_sleep(self.now)


def test_a_latch_that_clears_in_time_lets_the_capture_go_on(monkeypatch, capsys):
    fusion = RecordingFusion(monkeypatch, refuse=[LATCHED] * 3)
    clock = Clock(monkeypatch)
    exporter = fx.Exporter(fb.FusionBridge(host="127.0.0.1"))
    exporter.wait_channel(timeout=60)
    assert capsys.readouterr().err.count("Press Escape") == 1       # asked once
    assert not fusion.refuse and 0 < clock.now < 60
    # One that doesn't clear ends at the limit, not at once and not never.
    fusion.refuse, start = [LATCHED] * 1000, clock.now
    with pytest.raises(fx.CaptureError, match="stayed latched"):
        exporter.wait_channel(timeout=60)
    assert 60 < clock.now - start < 70


def test_an_image_that_arrives_late_is_collected(monkeypatch, tmp_path):
    path = tmp_path / "late.png"
    clock = Clock(monkeypatch, lambda now: path.write_bytes(b"png") if now > 5 and not path.exists()
                  else None)
    assert fx.Exporter._collect([str(path)], timeout=60) == [str(path)]
    assert 5 < clock.now < 60
    with pytest.raises(fx.CaptureError, match="never.png"):
        fx.Exporter._collect([str(path), str(tmp_path / "never.png")], timeout=10)
    assert clock.now < 30


def test_the_images_command_renders_through_the_real_bridge(monkeypatch, tmp_path):
    """The standalone verb, a one-sheet schematic without a board."""
    class Sheets(RecordingFusion):
        def respond(self, req, timeout):
            call = json.loads(req.data).get("params", {})
            if call.get("name") != "fusion_mcp_electronics_read":
                return super().respond(req, timeout)
            args = call["arguments"]
            rows = {"electronics.Sheet": [{"object_id": 1, "number": 1, "module_object_id": 0}],
                    "electronics.Schematic": [{"object_id": 2, "name": "C:/t/demo sch.sch"}]}
            first = not args.get("object", {}).get("pagination", {}).get("offset")
            page = {"coordinate_unit": "mm",
                    "items": rows.get(args["entity_type"], []) if first else []}
            return io.BytesIO(json.dumps({"result": {"content": [
                {"type": "text", "text": json.dumps(page)}]}}).encode())

        def execute(self, source):
            if source == fx.HAS_BOARD_SCRIPT:
                return {"success": True, "message": "THOMSONLINT_BOARD no"}
            if "EXPORT IMAGE" not in source and "Electron.run" not in source:
                return {"success": True, "message": ""}
            before = len(self.commands)
            answer = super().execute(source)
            for command in self.commands[before:]:
                for path in re.findall(r"EXPORT IMAGE '([^']+)' 120;", command):
                    Path(path).write_bytes(b"png")
            return answer

    fusion = Sheets(monkeypatch)
    out = tmp_path / "out"
    share = tmp_path / "share dir"
    assert fx.main(["--fusion-host", "127.0.0.1", "images", "--sch-dpi", "120", "--out", str(out),
                    "--share", str(share)]) == 0
    assert (out / "demo_sch-img-sch-p1.png").read_bytes() == b"png"
    command, = fusion.commands
    # One sheet: no EDIT, which would be a no-op and arm the latch.
    assert "WINDOW FIT; EXPORT IMAGE" in command and "share dir" in command and "EDIT" not in command


def test_timeout_diagnostics(tmp_path, capsys):
    class Latched:
        def execute_script(self, src):
            return {"success": False}

    with pytest.raises(fx.CaptureError, match="stayed latched"):
        fx.Exporter(Latched()).wait_channel(timeout=-1)
    assert "Escape" in capsys.readouterr().err
    with pytest.raises(fx.CaptureError, match="missing.png"):
        fx.Exporter._collect([str(tmp_path / "missing.png")], timeout=0)
