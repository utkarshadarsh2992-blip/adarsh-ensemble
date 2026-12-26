"""Phone control only gains authority from a request-scoped native callback."""
import asyncio
import json
import sys
import types
from pathlib import Path

import android_entry
import chat_adapter

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "android/app/src/main/java/app/adarsh/ensemble"


def test_android_phone_route_denies_missing_native_callback():
    result = json.loads(android_entry.handle(json.dumps({"phone_control": {"task": "edit", "editor": "capcut"}})))
    assert result["ok"] is False
    assert result["status"] == "local_only"


def test_http_route_cannot_control_phone():
    result = asyncio.run(chat_adapter.handle({"phone_control": {"task": "edit", "editor": "capcut"}}))
    assert result["ok"] is False
    assert result["status"] == "local_only"


def test_native_callback_is_per_request_and_uses_java_apply(monkeypatch):
    seen = []

    class JavaBridge:
        def apply(self, payload):
            seen.append(json.loads(payload))
            return '{"ok":true}'

    async def fake_handle(body, bridge, on_progress):
        assert body["main_model"] == "chosen"
        assert json.loads(bridge('{"op":"status"}'))["ok"] is True
        on_progress("Step 1 · observe")
        return {"ok": True, "type": "text", "text": "Test only"}

    progress = []
    class Progress:
        def accept(self, value):
            progress.append(value)

    monkeypatch.setitem(sys.modules, "phone_agent", types.SimpleNamespace(handle=fake_handle))
    result = json.loads(android_entry.handle(json.dumps({"phone_control": {}, "main_model": "chosen"}), Progress(), "phone-test", JavaBridge()))
    assert result["ok"] is True
    assert seen == [{"op": "status"}]
    assert progress == ["Step 1 · observe"]
    # The preceding request never leaves a callback registered globally.
    assert json.loads(android_entry.handle('{"phone_control":{}}'))["status"] == "local_only"


def test_phone_route_timeout_is_hard_bounded(monkeypatch):
    captured = []
    monkeypatch.setitem(sys.modules, "phone_agent", types.SimpleNamespace(handle=lambda *args: None))
    def run(make_coro, timeout, request_id):
        captured.append(timeout)
        raise asyncio.TimeoutError
    monkeypatch.setattr(android_entry, "_run_cancellable", run)
    monkeypatch.setattr("config.mode_timeout", lambda mode: 10000)
    result = json.loads(android_entry.handle('{"phone_control":{}}', phone_bridge=lambda value: value))
    assert result["status"] == "timeout"
    assert captured == [301.0]


def test_phone_route_cancellation_is_explicit(monkeypatch):
    monkeypatch.setitem(sys.modules, "phone_agent", types.SimpleNamespace(handle=lambda *args: None))
    monkeypatch.setattr(android_entry, "_run_cancellable", lambda *args: (_ for _ in ()).throw(asyncio.CancelledError()))
    result = json.loads(android_entry.handle('{"phone_control":{}}', phone_bridge=lambda value: value))
    assert result["status"] == "cancelled"


def test_webview_user_controls_are_trusted_and_not_model_tools():
    bridge = (NATIVE / "AdarshBridge.kt").read_text()
    for method in ("phoneControlStatus", "phoneControlSettings", "phoneControlStart", "phoneControlStop"):
        section = bridge.split("fun " + method, 1)[1].split("@JavascriptInterface", 1)[0]
        assert "ok()" in section
    assert "fun phoneControlExecute" not in bridge
    activity = (NATIVE / "MainActivity.kt").read_text()
    start = activity.split("fun phoneControlStart", 1)[1].split("// These are user UI controls", 1)[0]
    assert "!a.resumed || !pageTrusted()" in start
    assert "PhoneControl.confirmSession(a, json)" in start


def test_engine_invalidates_lease_before_async_python_cancellation():
    source = (NATIVE / "Engine.kt").read_text()
    cancel = source.split("fun cancel(id: String)", 1)[1].split("private const val", 1)[0]
    assert cancel.index("PhoneControl.cancelRequest(id)") < cancel.index("pool.execute")
    submit = source.split("fun submit(", 1)[1].split("fun cancel(id: String)", 1)[0]
    assert "PhoneControl.beginRequest" in submit
    assert "PhoneControl.execute(lease, action)" in submit
    assert "PhoneControl.finishRequest(it)" in submit
    assert 'e.callAttr("handle", requestJson, progress, id, nativeTool)' in submit
    assert "else if (phoneLease != null)" in submit
    assert '"status":"cancelled"' in submit


def test_android_entry_runs_real_phone_agent_through_java_json_bridge(monkeypatch):
    import config
    import phone_agent

    spec = config.ModelSpec("selected-alias", "gemini", "gemini-3.8-flash", fallbacks=())
    monkeypatch.setattr(phone_agent.main_models, "resolve", lambda alias: spec)

    class Client:
        async def aclose(self):
            pass
    monkeypatch.setattr(phone_agent.llm, "make_client", Client)

    class JavaBridge:
        def __init__(self):
            self.snapshot = 0
            self.writes = []

        def apply(self, serialized):
            assert isinstance(serialized, str)
            action = json.loads(serialized)
            if action["op"] == "status":
                return json.dumps({"ok": True, "active": True, "connected": True, "editor": "capcut",
                                   "model": spec.label, "provider": spec.provider, "screenshots": False})
            if action["op"] == "observe":
                self.snapshot += 1
                return json.dumps({"ok": True, "snapshot_id": f"s{self.snapshot}", "width": 1080, "height": 2400,
                                   "package": "com.lemon.lvoverseas", "nodes": [{"node_id": "n0.1", "text": "Timeline",
                                   "description": "", "view_id": "timeline", "class": "android.view.View",
                                   "bounds": {"left": 20, "top": 200, "right": 700, "bottom": 500},
                                   "clickable": True, "editable": False, "scrollable": True}]})
            if action["op"] == "tap":
                assert action["snapshot_id"] == f"s{self.snapshot}"
                assert action["node_id"] == "n0.1"
                self.writes.append(action)
            return json.dumps({"ok": True, "op": action["op"]})

    native = JavaBridge()
    model_calls = []
    async def model(client, selected, messages, **kwargs):
        assert selected.label == spec.label and selected.fallbacks == ()
        assert "PRIVATE-HISTORY" not in json.dumps(messages)
        model_calls.append(messages)
        if len(model_calls) == 1:
            assert "n0.1" in json.dumps(messages)
            return json.dumps({"action": {"op": "tap", "snapshot_id": f"s{native.snapshot}", "node_id": "n0.1"},
                               "reason": "Select timeline"})
        return json.dumps({"done": True, "summary": "Action plan finished; inspect the editor output."})
    monkeypatch.setattr(phone_agent.llm, "chat_single", model)
    progress = []
    class Progress:
        def accept(self, message):
            assert isinstance(message, str)
            progress.append(message)

    result = json.loads(android_entry.handle(json.dumps({"phone_control": {"task": "Select timeline", "editor": "capcut"},
                 "main_model": spec.label, "history": [{"text": "PRIVATE-HISTORY"}]}), Progress(), "phone-real-loop-test", native))
    assert result["status"] == "completed"
    assert len(native.writes) == 1
    assert result["review"]["export_verified"] is False
    assert any("tap" in event for event in progress)
