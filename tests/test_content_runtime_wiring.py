import asyncio
import json
import threading

import pytest

import agent_runtime
import config
import content_agent
import independent_reviews
import kqe_runtime
import llm
import main_models
import social_accounts
import standard_agent

IDS = {"channel_slug": "channel", "project_slug": "clip"}
ALIAS = "kimi-k3.1-pro"


def draft(path, content):
    return {**IDS, "path": path, "content": content}


@pytest.fixture
def workspace(monkeypatch, tmp_path):
    monkeypatch.setenv("ADARSH_AGENT_WORKSPACE", str(tmp_path))
    monkeypatch.delenv("ADARSH_YOUTUBE_ACCESS_TOKEN", raising=False)
    monkeypatch.delenv("ADARSH_INSTAGRAM_ACCESS_TOKEN", raising=False)
    return tmp_path


def test_combined_tools_expose_quality_and_read_draft_not_approval():
    names = {t["function"]["name"] for t in agent_runtime.tool_definitions()}
    assert {"save_content_draft", "run_quality_check", "run_independent_review", "social_account_status", "prepare_social_post"} <= names
    assert not {"publish_social_action", "confirm_and_publish", "approve_current_packet", "set_social_token"} & names
    post = next(t for t in agent_runtime.tool_definitions() if t["function"]["name"] == "prepare_social_post")
    assert {"channel_slug", "project_slug"} <= set(post["function"]["parameters"]["required"])


def test_real_content_loop_saves_managed_draft_and_returns_actual_kqe_status(workspace, monkeypatch):
    calls = []
    steps = [
        {"text": "", "tool_calls": [
            {"id": "a", "type": "function", "function": {"name": "save_content_draft", "arguments": json.dumps(draft("01_brief/brief.json", {"platform": "shorts"}))}},
            {"id": "b", "type": "function", "function": {"name": "save_content_draft", "arguments": json.dumps(draft("01_brief/seo_package.json", {"title": "test", "description": "", "tags": []}))}},
        ]},
        {"text": "", "tool_calls": [{"id": "c", "type": "function", "function": {"name": "run_quality_check", "arguments": json.dumps({**IDS, "stage": "manager", "offline": True})}}]},
        {"text": "Brief is incomplete; quality check failed."},
    ]
    async def model(client, spec, messages, **kwargs):
        calls.append([dict(m) for m in messages])
        return steps.pop(0)
    monkeypatch.setattr(llm, "chat_single", model)
    out = asyncio.run(content_agent.answer(config.REGISTRY[ALIAS], [{"role": "user", "content": "Prepare a channel brief."}], tools=True, web=False, temperature=0.1, budget=0.0001, source_pool=None, public_question="Prepare a channel brief."))
    assert out["agent"]["quality_status"] == "FAIL"
    assert out["agent"]["kqe_execution_available"] is True
    assert (workspace / "channel/clip/01_brief/brief.json").is_file()
    report = json.loads((workspace / "channel/clip/01_brief/kqe_manager_report.json").read_text())
    assert report["status"] == "FAIL" and report["failed_checks"]
    assert any('"status": "FAIL"' in m.get("content", "") for m in calls[-1] if m["role"] == "tool")


def test_independent_runtime_uses_exact_author_alias_and_distinct_snapshot_bound_coverage(workspace, monkeypatch):
    script = {"scenes": [{"scene_id": "s1", "start": 0, "end": 8, "voiceover": "A quiet visual pause.", "on_screen_text": "Breathe", "claims": []}], "claims": [], "no_factual_claims": True, "writer_notes": "hidden author reasoning"}
    asyncio.run(agent_runtime.execute_tool("save_content_draft", draft("01_brief/brief.json", {"platform": "shorts", "target_duration": 8}), model_alias=ALIAS))
    asyncio.run(agent_runtime.execute_tool("save_content_draft", draft("02_script/script.json", script), model_alias=ALIAS))
    seen = []
    async def fact(prompt, payload, author):
        seen.append(("fact", payload, author))
        assert payload == {"claims": []}
        return {"claims": []}
    async def coverage(prompt, payload, author):
        seen.append(("coverage", payload, author))
        assert "hidden author reasoning" not in json.dumps(payload)
        return {"script_digest": payload["script_digest"], "reviewer": "gemini-3.8-flash", "surfaces": {s: {"status": "PASS", "evidence": "No factual wording found."} for s in ("vo", "on_screen_text", "practical_advice", "absolutes_and_qualifiers")}, "unregistered_claims": [], "overclaims": []}
    monkeypatch.setattr(independent_reviews, "review_claims", fact)
    monkeypatch.setattr(independent_reviews, "review_coverage", coverage)
    out = asyncio.run(agent_runtime.execute_tool("run_independent_review", IDS, model_alias=ALIAS))
    assert out["status"] == "PASS"
    assert [s[0] for s in seen] == ["fact", "coverage"]
    assert all(s[2] == ALIAS for s in seen)
    review = json.loads((workspace / "channel/clip/02_script/factcheck_report.json").read_text())
    assert len(review["blind_payload_digest"]) == 64
    assert (workspace / "channel/clip/02_script/coverage_review.json").is_file()


def test_private_review_never_calls_external_reviewer(workspace, monkeypatch):
    async def forbidden(*a, **k): raise AssertionError("private reviewer called")
    monkeypatch.setattr(independent_reviews, "review_claims", forbidden)
    out = asyncio.run(agent_runtime.execute_tool("run_independent_review", IDS, model_alias=ALIAS, private=True))
    assert out["status"] == "PENDING_REVIEW"


def test_native_host_ops_cannot_accept_model_approval(workspace):
    assert agent_runtime.host_account_op({"op": "publish", "human_approved": True})["ok"] is False
    assert agent_runtime.host_account_op({"op": "publish"})["ok"] is False
    out = agent_runtime.host_account_op({"op": "status"})
    assert out["ok"] is True and all(not x["connected"] for x in out["accounts"].values())


def test_missing_content_keys_only_pass_opt_in_readiness_not_disabled_policy(monkeypatch):
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    monkeypatch.delenv("NVIDIA_API_KEY_2", raising=False)
    monkeypatch.delenv("NVIDIA_API_KEY_3", raising=False)
    with pytest.raises(main_models.ModelSelectionError): main_models.resolve(ALIAS)
    assert main_models.resolve(ALIAS, allow_content_unkeyed=True).label == ALIAS
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset({ALIAS}))
    with pytest.raises(main_models.ModelSelectionError): main_models.resolve(ALIAS, allow_content_unkeyed=True)


def test_unlimited_android_runner_still_cancels_from_stop():
    import android_entry
    entered, cleaned = threading.Event(), threading.Event()
    async def wait():
        entered.set()
        try: await asyncio.Event().wait()
        finally: cleaned.set()
    result = []
    def run():
        try: android_entry._run_cancellable(wait, None, "unlimited-content-stop-test")
        except asyncio.CancelledError: result.append("cancelled")
    thread = threading.Thread(target=run)
    thread.start()
    assert entered.wait(2)
    assert android_entry.cancel("unlimited-content-stop-test") is True
    thread.join(2)
    assert not thread.is_alive() and cleaned.is_set() and result == ["cancelled"]


def test_android_outer_timeout_unlimited_only_for_content_selection(monkeypatch):
    import android_entry
    import chat_adapter
    monkeypatch.setenv("GEMINI_API_KEY", "test-gemini")
    monkeypatch.setattr(chat_adapter, "local_response", lambda body: None)
    seen = []
    def runner(make_coro, timeout, request_id):
        seen.append(timeout)
        return {"type": "text", "text": "ok"}
    monkeypatch.setattr(android_entry, "_run_cancellable", runner)
    for alias in ("kimi-k3.1-pro", "gemini-3.8-flash", "own-qwen27"):
        android_entry.handle(json.dumps({"text": "test", "mode": "standard", "main_model": alias}))
    assert seen[:2] == [None, None] and seen[2] == 10000
