import asyncio
import json

import pytest

import config
import phone_agent


class FakeClient:
    async def aclose(self):
        return None


class WireNative:
    """A fake Chaquopy Function<String,String> using the real native wire shapes."""

    def __init__(self, spec, *, screenshots=True, startup_failures=0, change_before_action=False,
                 deactivate_after_model=False):
        self.spec = spec
        self.screenshots = screenshots
        self.startup_failures = startup_failures
        self.change_before_action = change_before_action
        self.deactivate_after_model = deactivate_after_model
        self.snapshot = "s1"
        self.node_text = "Timeline"
        self.calls = []
        self.model_status_checks = 0
        self._observe_count = 0
        self._after_action = False
        self._model_response_started = False

    def _observation(self):
        return {
            "ok": True,
            "op": "observe",
            "snapshot_id": self.snapshot,
            "width": 1080,
            "height": 2400,
            "bounds_unit": "px",
            "package": "com.lemon.lvoverseas",
            "nodes": [{
                "node_id": "n0", "text": self.node_text, "description": "",
                "view_id": "timeline", "class": "android.view.View",
                "bounds": {"left": 0, "top": 100, "right": 900, "bottom": 500},
                "clickable": True, "editable": False, "scrollable": True,
            }],
        }

    def __call__(self, serialized):
        assert isinstance(serialized, str)
        request = json.loads(serialized)
        assert isinstance(request, dict)
        self.calls.append(request)
        op = request.get("op")
        if op == "status":
            self.model_status_checks += 1
            active = True
            if self.deactivate_after_model and self._model_response_started and self.model_status_checks >= 3:
                active = False
            return json.dumps({
                "ok": active, "active": active, "connected": active,
                "editor": "capcut", "model": self.spec.label,
                "provider": self.spec.provider, "screenshots": self.screenshots,
            })
        if op == "open_app":
            return json.dumps({"ok": True, "op": "open_app", "package": "com.lemon.lvoverseas"})
        if op == "wait":
            return json.dumps({"ok": True, "op": "wait"})
        if op == "observe":
            self._observe_count += 1
            if self.startup_failures and self._observe_count <= self.startup_failures:
                return json.dumps({"ok": False, "code": "tree_unavailable", "error": "not ready"})
            if self.change_before_action and self._model_response_started and not self._after_action:
                self.node_text = "Changed timeline"
            if self._after_action:
                self.snapshot = "s" + str(int(self.snapshot[1:]) + 1)
                self._after_action = False
            return json.dumps(self._observation())
        if op == "screenshot":
            return json.dumps({"ok": True, "op": "screenshot", "image": {"data_url": "data:image/jpeg;base64,AA", "width": 2, "height": 2}})
        if op in {"tap", "long_press", "set_text", "scroll", "gesture", "back", "open_app"}:
            self._after_action = True
            return json.dumps({"ok": True, "op": op})
        return json.dumps({"ok": False, "code": "unsupported_operation"})


@pytest.fixture
def selected(monkeypatch):
    spec = config.ModelSpec("test-main", "test-provider", "wire-model-id", extra={}, fallbacks=())
    monkeypatch.setattr(phone_agent.main_models, "resolve", lambda alias: spec)
    monkeypatch.setattr(phone_agent.llm, "make_client", lambda: FakeClient())
    monkeypatch.setattr(phone_agent.health, "start_trace", lambda enabled: None)
    return spec


def run(coro):
    return asyncio.run(coro)


def body(max_steps=12, model="test-main"):
    return {"main_model": model, "phone_control": {"task": "edit the timeline", "editor": "capcut", "max_steps": max_steps}}


def action_for(native, op):
    if op in {"tap", "long_press", "set_text", "scroll"}:
        action = {"op": op, "snapshot_id": native.snapshot, "node_id": "n0"}
        if op == "set_text":
            action["text"] = "hello"
        if op == "scroll":
            action["direction"] = "forward"
        return action
    if op == "gesture":
        return {"op": "gesture", "snapshot_id": native.snapshot, "x": 0.2, "y": 0.3, "end_x": 0.8, "end_y": 0.3, "duration_ms": 100}
    return {"op": op}


def test_missing_selection_does_not_touch_native(monkeypatch):
    calls = []
    monkeypatch.setattr(phone_agent.main_models, "resolve", lambda alias: (_ for _ in ()).throw(ValueError("bad")))
    result = run(phone_agent.handle(body(), lambda value: calls.append(value)))
    assert result["status"] == "unavailable"
    assert calls == []


def test_real_json_wire_alias_and_progress_for_tap_scroll_gesture(monkeypatch, selected):
    native = WireNative(selected)
    answers = iter(["tap", "scroll", "gesture", "done"])
    progress = []

    async def model(client, spec, messages, **kwargs):
        kind = next(answers)
        if kind == "done":
            return json.dumps({"done": True, "summary": "edited"})
        native._model_response_started = True
        return json.dumps({"action": action_for(native, kind), "reason": kind})

    monkeypatch.setattr(phone_agent.llm, "chat_single", model)
    result = run(phone_agent.handle(body(4), native, progress.append))
    assert result["status"] == "completed"
    assert result["model"] == selected.label
    assert selected.model != selected.label
    writes = [call for call in native.calls if call["op"] in {"tap", "scroll", "gesture"}]
    assert [call["op"] for call in writes] == ["tap", "scroll", "gesture"]
    assert all(isinstance(call, dict) for call in writes)
    assert writes[0].keys() == {"op", "snapshot_id", "node_id"}
    assert writes[1].keys() == {"op", "snapshot_id", "node_id", "direction"}
    assert writes[2].keys() == {"op", "snapshot_id", "x", "y", "end_x", "end_y", "duration_ms"}
    assert progress[:2] == ["Step 0 · open_app", "Step 1 · tap"]
    assert all(isinstance(item, str) for item in progress)


def test_startup_observation_retries_only_read_with_native_wait(monkeypatch, selected):
    native = WireNative(selected, startup_failures=2)
    async def model(*args, **kwargs):
        return '{"done":true,"summary":"ready"}'
    monkeypatch.setattr(phone_agent.llm, "chat_single", model)
    result = run(phone_agent.handle(body(), native))
    assert result["status"] == "completed"
    ops = [call["op"] for call in native.calls]
    assert ops[:6] == ["status", "open_app", "observe", "wait", "observe", "wait"]
    assert ops.count("wait") == 2


def test_cancelled_status_after_model_prevents_write(monkeypatch, selected):
    native = WireNative(selected, deactivate_after_model=True)
    native._model_response_started = False

    async def model(*args, **kwargs):
        native._model_response_started = True
        return json.dumps({"action": action_for(native, "tap"), "reason": "select"})

    monkeypatch.setattr(phone_agent.llm, "chat_single", model)
    result = run(phone_agent.handle(body(1), native))
    assert result["status"] == "manual_required"
    assert not any(call["op"] == "tap" for call in native.calls)


def test_slow_decision_rebinds_stable_fresh_snapshot(monkeypatch, selected):
    native = WireNative(selected)
    prompts = []

    async def model(client, spec, messages, **kwargs):
        prompts.append(messages)
        if len(prompts) == 1:
            await asyncio.sleep(0.02)
            return json.dumps({"action": {"op": "tap", "snapshot_id": "s1", "node_id": "n0"}, "reason": "select"})
        return '{"done":true,"summary":"selected"}'

    monkeypatch.setattr(phone_agent.llm, "chat_single", model)
    result = run(phone_agent.handle(body(2), native))
    assert result["status"] == "completed"
    tap = next(call for call in native.calls if call["op"] == "tap")
    assert tap["snapshot_id"] == "s1"


def test_changed_node_is_not_dispatched_and_screen_changed_is_bounded(monkeypatch, selected):
    native = WireNative(selected, change_before_action=True)
    answers = iter(["tap", "done"])

    async def model(*args, **kwargs):
        kind = next(answers)
        if kind == "done":
            return '{"done":true,"summary":"review"}'
        native._model_response_started = True
        return json.dumps({"action": {"op": "tap", "snapshot_id": "s1", "node_id": "n0"}, "reason": "select"})

    monkeypatch.setattr(phone_agent.llm, "chat_single", model)
    result = run(phone_agent.handle(body(2), native))
    assert result["status"] == "completed"
    assert not any(call["op"] == "tap" for call in native.calls)
    assert result["steps"] == [{"step": 1, "op": "screen_changed", "completed": False, "error": "tap"}]


def test_strict_action_shapes_reject_old_coordinate_points_and_scroll_fields():
    with pytest.raises(phone_agent._ProtocolError):
        phone_agent._validate_action({"action": {"op": "tap", "snapshot_id": "s1", "x": 0.2, "y": 0.3}, "reason": "x"}, "s1", "capcut")
    with pytest.raises(phone_agent._ProtocolError):
        phone_agent._validate_action({"action": {"op": "scroll", "snapshot_id": "s1", "node_id": "n0", "direction": "down", "amount": 1}, "reason": "x"}, "s1", "capcut")
    with pytest.raises(phone_agent._ProtocolError):
        phone_agent._validate_action({"action": {"op": "gesture", "snapshot_id": "s1", "points": [], "duration_ms": 1}, "reason": "x"}, "s1", "capcut")


def test_observation_budget_and_exact_safe_node_keys():
    response = {
        "ok": True, "snapshot_id": "s1", "width": 100, "height": 200, "bounds_unit": "px", "package": "pkg",
        "nodes": [{"node_id": f"n{i}", "text": "x" * 400, "description": "d", "view_id": "v", "class": "C",
                   "bounds": {"left": 0, "top": 0, "right": 10, "bottom": 10}, "clickable": True,
                   "editable": False, "scrollable": False, "ignored_instruction": "secret"} for i in range(200)],
        "ignored_instruction": "do not send",
    }
    clean, snapshot = phone_agent._screen_observation(response)
    assert snapshot == "s1"
    assert len(phone_agent._observation_json(clean)) <= phone_agent._MAX_OBSERVATION
    assert "ignored_instruction" not in phone_agent._observation_json(clean)
    assert all("node_id" in node for node in clean["nodes"])


def test_gemini_verified_vision_fallback_and_explicit_false(monkeypatch):
    gemini = config.ModelSpec("gemini-alias", "gemini", "gemini-3.8-flash", extra={}, fallbacks=())
    assert phone_agent._vision_capable(gemini)
    assert not phone_agent._vision_capable(config.ModelSpec("x", "other", "gemini-3.8-flash", extra={}, fallbacks=()))
    assert not phone_agent._vision_capable(config.ModelSpec("gemini-alias", "gemini", "gemini-3.8-flash", extra={"vision": False}, fallbacks=()))


def test_timeout_preserves_completed_and_attempted_review_counts(monkeypatch, selected):
    native = WireNative(selected)
    calls = 0

    async def model(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return json.dumps({"action": {"op": "tap", "snapshot_id": "s1", "node_id": "n0"}, "reason": "select"})
        raise asyncio.TimeoutError()

    monkeypatch.setattr(phone_agent.llm, "chat_single", model)
    result = run(phone_agent.handle(body(2), native))
    assert result["status"] == "timeout"
    assert result["review"]["actions_attempted"] == 1
    assert result["review"]["actions_completed"] == 1
    assert result["review"]["export_verified"] is False


def test_private_request_fields_never_enter_prompt(monkeypatch, selected):
    native = WireNative(selected)
    prompts = []

    async def model(client, spec, messages, **kwargs):
        prompts.append(messages)
        return '{"done":true,"summary":"done"}'

    monkeypatch.setattr(phone_agent.llm, "chat_single", model)
    request = {**body(), "history": "PRIVATE", "attachments": ["SECRET"], "private_context": "API-KEY-SHOULD-NOT-LEAK"}
    result = run(phone_agent.handle(request, native))
    assert result["status"] == "completed"
    blob = json.dumps(prompts)
    assert all(value not in blob for value in ("PRIVATE", "SECRET", "API-KEY-SHOULD-NOT-LEAK"))
