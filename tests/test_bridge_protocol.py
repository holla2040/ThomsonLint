"""Exercise both readers with a fake HTTP endpoint, never a live server."""
import io
import json
import sys
from pathlib import Path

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
@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="100-page guard silently returns an incomplete export")
def test_runaway_guard_rejects_partial_results(monkeypatch, normalize):
    pages = {i: {"items": [{"x": i}]} for i in range(101)}
    pages[101] = {"items": []}
    bridge, _ = endpoint(monkeypatch, pages)
    read = fx.Exporter(bridge)._read if normalize else bridge.read_all
    try:
        rows = read("electronics.Wire", page=1)
    except (fb.BridgeError, fx.CaptureError):
        return
    assert len(rows) == 101, "returned partial data without reporting truncation"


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


def test_timeout_diagnostics(tmp_path, capsys):
    class Latched:
        def execute_script(self, src):
            return {"success": False}

    with pytest.raises(fx.CaptureError, match="stayed latched"):
        fx.Exporter(Latched()).wait_channel(timeout=-1)
    assert "Escape" in capsys.readouterr().err
    with pytest.raises(fx.CaptureError, match="missing.png"):
        fx.Exporter._collect([str(tmp_path / "missing.png")], timeout=0)
