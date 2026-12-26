"""Deterministic contract tests for strict, distinct Website Builder model teams."""
import asyncio
import json
import os

import pytest

import site_builder as sb


@pytest.fixture(autouse=True)
def _sites_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SITES_DIR", str(tmp_path / "sites"))


def _install_team(monkeypatch, mode):
    import config
    labels = ("kimi-k3.1-pro", "laguna-xs-2.1", "glm-5.3-flash", "nemotron-ultra")
    if mode == "3d":
        labels += ("nemotron-super-vl", "nemotron-lightning", "nemotron-nano-omni")
    monkeypatch.setattr(config, "WEBSITE_TEAMS", {"2d": labels[:4], "3d": labels if mode == "3d" else labels + (
        "nemotron-super-vl", "nemotron-lightning", "nemotron-nano-omni")}, raising=False)
    # The validation tests registry identity, not credentials; these fake specs never reach a provider.
    registry = {label: config.ModelSpec(label=label, provider="test-provider", model=label,
                                        role="website_builder", fallbacks=())
                for label in labels}
    monkeypatch.setattr(config, "REGISTRY", registry)
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset())
    monkeypatch.setattr(config, "DISABLED_SUBSTITUTES", {})
    return labels


def _team_responder(monkeypatch, *, review_findings=False):
    import config
    calls = []
    labels_by_mode = config.WEBSITE_TEAMS

    async def respond(model_label, messages, stage, **kwargs):
        calls.append((model_label, stage, messages, kwargs))
        if stage == "site:team:architect":
            return json.dumps({"direction": "Clear editorial layout", "pages": ["Home"],
                               "components": ["Accessible header", "Project cards"],
                               "acceptance": ["Navigation works", "Mobile layout is readable"]})
        if stage == "site:team:media-requirements":
            return json.dumps({"analysis": "Text-only brief; no visual media was inspected.",
                               "requirements": ["Use procedural local geometry"], "unknowns": ["Exact reference image is unavailable"]})
        if stage == "site:team:frontend-guidance":
            return json.dumps({"component_guidance": ["Use a semantic header, main landmark, and labelled navigation."]})
        if stage in {"site:team:visual-source-review", "site:team:review", "site:team:review:final"}:
            findings = []
            if review_findings:
                findings = [{"path": "index.html", "issue": "The heading needs a visible focus treatment.",
                             "action": "Add a clear keyboard focus style without external resources."}]
            return json.dumps({"findings": findings})
        if stage == "site:team:fixer":
            return json.dumps({"files": []})
        if stage in {"site:generate:manifest", "site:revise:manifest"}:
            assert model_label == labels_by_mode["2d"][1] or model_label == labels_by_mode["3d"][1]
            if stage == "site:generate:manifest":
                assert "component_guidance" in messages[-1]["content"]
                assert "semantic header" in messages[-1]["content"]
                return json.dumps({"title": "Studio Site", "summary": "A focused studio website.",
                                   "design": "Editorial", "files": [{"path": "index.html", "purpose": "Homepage"}]})
            return json.dumps({"title": "", "summary": "", "design": "", "files": [
                {"path": "index.html", "purpose": "Update homepage"}], "delete": []})
        if stage == "site:file":
            user = messages[-1]["content"]
            marker = user.rsplit("The exact completion marker to place on the final line is:\n", 1)[1].splitlines()[0]
            return '<!doctype html><html><head><title>Studio</title></head><body><main><h1>Studio</h1></main></body></html>\n' + marker
        raise AssertionError(f"Unexpected model stage: {stage}")

    monkeypatch.setattr(sb, "_ask_team_model", respond)
    return calls


def run(coro):
    return asyncio.run(coro)


def test_2d_team_uses_four_distinct_models_and_frontend_guidance_influences_engineer(monkeypatch):
    labels = _install_team(monkeypatch, "2d")
    calls = _team_responder(monkeypatch)

    project = run(sb.generate({"brief": "A thoughtful design studio website", "site_mode": "2d",
                               "language": "fr-CA", "team_enabled": True}))

    assert {label for label, *_ in calls} == set(labels[:4])
    assert len(set(labels[:4])) == 4
    assert project["site_mode"] == "2d" and project["language"] == "fr-CA" and project["team_enabled"] is True
    source = sb.read_file(project["id"], "index.html")["content"]
    assert '<html lang="fr-CA" dir="ltr">' in source
    assert '<meta charset="utf-8">' in source
    assert any(stage == "site:team:review" for _, stage, *_ in calls)
    assert any(stage == "site:generate:manifest" for _, stage, *_ in calls)


def test_pinned_role_uses_strict_chat_single_with_no_fallback(monkeypatch):
    labels = _install_team(monkeypatch, "2d")
    import llm
    seen = {}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    async def strict_call(client, spec, messages, **kwargs):
        seen.update(label=spec.label, provider=spec.provider, model=spec.model,
                    fallbacks=spec.fallbacks, messages=messages, options=kwargs)
        return "pinned response"

    monkeypatch.setattr(llm, "make_client", lambda: Client())
    monkeypatch.setattr(llm, "chat_single", strict_call)
    answer = run(sb._ask_team_model(labels[1], [{"role": "user", "content": "bounded task"}],
                                    "site:team:test", budget=2))
    assert answer == "pinned response"
    assert seen["label"] == labels[1] and seen["model"] == labels[1]
    assert seen["fallbacks"] == () and seen["options"]["respect_model_timeout"] is True
    assert seen["options"]["budget"] <= 2


def test_3d_team_uses_seven_models_and_produces_rtl_utf8_source(monkeypatch):
    labels = _install_team(monkeypatch, "3d")
    calls = _team_responder(monkeypatch)

    project = run(sb.generate({"brief": "A Persian-language procedural 3D art portfolio",
                               "site_mode": "3d", "language": "fa", "team_enabled": True}))

    assert {label for label, *_ in calls} == set(labels)
    assert len(set(labels)) == 7
    assert any(stage == "site:team:media-requirements" for _, stage, *_ in calls)
    assert any(stage == "site:team:visual-source-review" for _, stage, *_ in calls)
    assert any(label == labels[4] and stage == "site:team:visual-source-review" for label, stage, *_ in calls)
    assert any(label == labels[5] and stage == "site:team:fixer" for label, stage, *_ in calls)
    assert any(label == labels[6] and stage == "site:team:media-requirements" for label, stage, *_ in calls)
    assert any(stage == "site:team:review:final" for _, stage, *_ in calls)
    fixer_messages = next(messages for _, stage, messages, _ in calls if stage == "site:team:fixer")
    assert 'Return JSON only: {"files"' in fixer_messages[0]["content"]
    assert 'Return JSON only: {"findings"' not in fixer_messages[0]["content"]
    engineer_file_messages = next(messages for _, stage, messages, _ in calls if stage == "site:file")
    assert "device-pixel-ratio" in engineer_file_messages[0]["content"]
    assert "prefers-reduced-motion" in engineer_file_messages[0]["content"]
    source = sb.read_file(project["id"], "index.html")["content"]
    assert '<html lang="fa" dir="rtl">' in source
    assert '<meta charset="utf-8">' in source
    assert project["site_mode"] == "3d" and project["language"] == "fa"


def test_team_configuration_missing_disabled_or_aliased_fails_before_calls_or_saves(monkeypatch):
    labels = _install_team(monkeypatch, "2d")
    calls = _team_responder(monkeypatch)
    import config
    monkeypatch.setattr(config, "WEBSITE_TEAMS", {"2d": labels[:3], "3d": config.WEBSITE_TEAMS["3d"]})
    with pytest.raises(sb.SiteError) as missing:
        run(sb.generate({"brief": "A site with a clear purpose", "site_mode": "2d", "team_enabled": True}))
    assert missing.value.code == "team_unavailable" and calls == [] and sb.list_projects() == []

    monkeypatch.setattr(config, "WEBSITE_TEAMS", {"2d": labels[:4], "3d": config.WEBSITE_TEAMS["3d"]})
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset({labels[2]}))
    with pytest.raises(sb.SiteError) as disabled:
        run(sb.generate({"brief": "A site with a clear purpose", "site_mode": "2d", "team_enabled": True}))
    assert disabled.value.code == "team_unavailable" and calls == [] and sb.list_projects() == []

    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset())
    monkeypatch.setattr(config, "WEBSITE_TEAMS", {"2d": (labels[0], labels[1], labels[1], labels[3]),
                                                     "3d": config.WEBSITE_TEAMS["3d"]})
    with pytest.raises(sb.SiteError) as duplicate:
        run(sb.generate({"brief": "A site with a clear purpose", "site_mode": "2d", "team_enabled": True}))
    assert duplicate.value.code == "team_unavailable" and calls == [] and sb.list_projects() == []


def test_team_deadline_and_role_failure_leave_no_project(monkeypatch):
    labels = _install_team(monkeypatch, "2d")
    import config
    monkeypatch.setattr(config, "WEBSITE_TIMEOUTS", {"generationSeconds": 0.01, "callBudgetSeconds": 5})
    calls = []

    async def slow(model_label, messages, stage, **kwargs):
        calls.append(stage)
        await asyncio.sleep(0.02)
        return json.dumps({"direction": "short", "pages": ["Home"], "components": ["Header"],
                           "acceptance": ["Accessible"]})

    monkeypatch.setattr(sb, "_ask_team_model", slow)
    with pytest.raises(sb.SiteError) as timeout:
        run(sb.generate({"brief": "A site with a clear purpose", "site_mode": "2d", "team_enabled": True}))
    assert timeout.value.code == "timeout" and len(calls) == 1 and sb.list_projects() == []

    monkeypatch.setattr(config, "WEBSITE_TIMEOUTS", {})

    async def failed(model_label, messages, stage, **kwargs):
        raise sb.SiteError("model_failed", "model unavailable")

    monkeypatch.setattr(sb, "_ask_team_model", failed)
    with pytest.raises(sb.SiteError) as failure:
        run(sb.generate({"brief": "A site with a clear purpose", "site_mode": "2d", "team_enabled": True}))
    assert failure.value.code == "model_failed" and sb.list_projects() == []


def test_unresolved_source_review_feedback_fails_without_atomic_save(monkeypatch):
    _install_team(monkeypatch, "2d")
    _team_responder(monkeypatch, review_findings=True)
    with pytest.raises(sb.SiteError) as failure:
        run(sb.generate({"brief": "A site with a clear purpose", "site_mode": "2d", "team_enabled": True}))
    assert failure.value.code == "quality_failed"
    assert sb.list_projects() == []
    assert os.listdir(sb.sites_root()) == []


def test_language_mode_and_team_preferences_survive_list_workspace_revision_and_plan(monkeypatch):
    labels = _install_team(monkeypatch, "2d")
    calls = _team_responder(monkeypatch)
    project = run(sb.generate({"brief": "A portfolio with a clear purpose", "site_mode": "2d",
                               "language": "ar", "team_enabled": True}))
    assert project["language"] == "ar" and project["site_mode"] == "2d"
    assert sb.list_projects()[0]["language"] == "ar"
    assert '<html lang="ar" dir="rtl">' in sb.read_file(project["id"], "index.html")["content"]

    revised = run(sb.revise({"project_id": project["id"], "instruction": "Refine the intro"}))
    assert revised["site_mode"] == "2d" and revised["language"] == "ar" and revised["team_enabled"] is True
    assert sb._read_meta(project["id"])["language"] == "ar"
    assert any(stage == "site:revise:manifest" for _, stage, *_ in calls)
    assert len({label for label, *_ in calls}) == 4 and set(labels[:4]) == {label for label, *_ in calls}

    workspace = {"schema": 1, "screen": "home", "tab": "chat", "brief": "A portfolio",
                 "site_mode": "3d", "language": "he-IL", "team_enabled": True}
    saved = sb.handle_local({"op": "workspace_save", "workspace": workspace})
    assert saved["ok"] and saved["workspace"]["site_mode"] == "3d"
    assert saved["workspace"]["language"] == "he-IL" and saved["workspace"]["team_enabled"] is True
    assert sb.handle_local({"op": "workspace_get"})["workspace"] == saved["workspace"]

    async def plan_answer(messages, stage, **kwargs):
        assert stage == "site:plan"
        assert "Japanese" in messages[0]["content"] or "ja" in messages[0]["content"]
        return json.dumps({"ready": True, "questions": [], "proposal": {"pages": ["Home"], "direction": "calm"}})

    monkeypatch.setattr(sb, "_ask_model", plan_answer)
    plan = run(sb.plan({"brief": "A Japanese portfolio", "site_mode": "2d", "language": "ja"}))
    assert plan["language"] == "ja" and plan["site_mode"] == "2d"


def test_legacy_request_still_uses_existing_website_route_without_team(monkeypatch):
    import json as json_module
    async def legacy(messages, stage, **kwargs):
        if stage == "site:generate:manifest":
            return json_module.dumps({"title": "Legacy", "summary": "Legacy.", "files": [
                {"path": "index.html", "purpose": "Home"}]})
        request = messages[-1]["content"]
        marker = request.rsplit("The exact completion marker to place on the final line is:\n", 1)[1].splitlines()[0]
        return "<!doctype html><h1>Legacy</h1>\n" + marker

    monkeypatch.setattr(sb, "_ask_model", legacy)
    project = run(sb.generate({"brief": "A legacy website request without preferences"}))
    assert project["state"] == "generated"
    assert project["site_mode"] == "2d" and project["language"] == "auto" and project["team_enabled"] is False
    # The backwards-compatible route preserves fragments instead of wrapping legacy HTML.
    assert sb.read_file(project["id"], "index.html")["content"] == "<!doctype html><h1>Legacy</h1>"
