"""Website Builder: parsing, validation, storage, routing, export, bounded retries. No network, no real model."""
import asyncio
import base64
import io
import json
import os
import zipfile

import pytest

import site_builder as sb


@pytest.fixture(autouse=True)
def _sites_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("SITES_DIR", str(tmp_path / "sites"))
    yield


@pytest.fixture
def entry(monkeypatch):
    """android_entry.init() writes process-wide env vars (USAGE_FILE ...). Record them first so monkeypatch restores
    them after the test; otherwise later tests that reload `health` would read a stale temp usage file."""
    for name in ("USAGE_FILE", "LESSONS_FILE", "TTS_DIR", "GENERATED_MEDIA_DIR", "SITES_DIR", "CHAT_MODE", "CONTROLLER_CONFIG_FILE"):
        if name in os.environ:
            monkeypatch.setenv(name, os.environ[name])
        else:
            monkeypatch.delenv(name, raising=False)
            monkeypatch.setenv(name, "")
            monkeypatch.delenv(name)
    import android_entry
    monkeypatch.setattr(android_entry, "_ready", android_entry._ready)
    monkeypatch.setattr(android_entry, "_controller_state", dict(android_entry._controller_state))
    return android_entry


def good(extra=None, title="Robot Portfolio"):
    files = [{"path": "index.html", "content": "<!doctype html><title>x</title><link rel=stylesheet href=css/site.css><h1>Hi</h1>"},
             {"path": "css/site.css", "content": "body{margin:0}"}]
    files += extra or []
    return json.dumps({"title": title, "summary": "A portfolio.", "files": files})


def run(coro):
    return asyncio.run(coro)


class Script:
    """Replaces the model call. Records every request; answers from a list (last answer repeats never: it raises)."""

    def __init__(self, monkeypatch, answers):
        self.answers, self.calls, self.pending_files = list(answers), [], {}
        monkeypatch.setattr(sb, "_ask_model", self._ask)

    async def _ask(self, messages, stage, *, temperature=0.3, **kwargs):
        self.calls.append((stage, messages))
        if stage == "site:file":
            return _script_file(self.pending_files, messages)
        if not self.answers:
            raise AssertionError("model called more often than the bounded retry allows")
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        if stage.startswith(("site:generate:manifest", "site:revise:manifest")):
            a = _script_manifest(a, self.pending_files)
        return a


def _script_manifest(answer, pending_files):
    """Translate legacy whole-site fixtures into the production manifest/file protocol."""
    try:
        data = json.loads(answer)
    except (TypeError, ValueError):
        return answer
    if not isinstance(data, dict) or not isinstance(data.get("files"), list):
        return answer
    files = data["files"]
    if any(not isinstance(item, dict) or not isinstance(item.get("content"), str) for item in files):
        return answer
    pending_files.clear()
    pending_files.update({item["path"]: item["content"] for item in files if isinstance(item.get("path"), str)})
    return json.dumps({"title": data.get("title", "Robot Portfolio"), "summary": data.get("summary", "A portfolio."),
                       "design": "test design", "files": [{"path": item["path"], "purpose": "test file"}
                                                              for item in files],
                       "delete": data.get("delete", [])})


def _script_file(pending_files, messages):
    request = messages[-1]["content"]
    path = request.split("Create this one file: ", 1)[1].split("\n", 1)[0]
    marker = request.rsplit("The exact completion marker to place on the final line is:\n", 1)[1].splitlines()[0]
    if path not in pending_files:
        raise AssertionError(f"No scripted file content for {path}")
    return pending_files[path] + "\n" + marker


# ----------------------------------------------------------------------------- parsing / schema
def test_parse_plain_and_fenced_json():
    assert sb.parse_model_output(good()).files["index.html"].startswith("<!doctype")
    assert sb.parse_model_output("Here you go:\n```json\n" + good() + "\n```\nEnjoy").title == "Robot Portfolio"
    assert sb.parse_model_output("blah " + good() + " blah").summary == "A portfolio."


def test_manifest_rich_design_brief_is_bounded_and_legacy_design_stays_compatible():
    manifest = json.dumps({
        "title": "Studio", "summary": "A focused site.", "design": "quiet editorial",
        "designBrief": {"typography": "display plus readable sans", "palette": "ink and coral",
                         "spacing": "8px rhythm", "sections": [{"name": "Intro"}, "Work"],
                         "interactionContract": "nav links scroll to real sections", "responsive": "stack at 720px"},
        "files": [{"path": "index.html", "purpose": "Homepage"}],
    })
    parsed = sb._parse_manifest_output(manifest)
    assert parsed["design"] == "quiet editorial"
    assert parsed["designBrief"]["sections"] == ["Intro", "Work"]
    assert parsed["designBrief"]["interaction_contract"].startswith("nav links")


@pytest.mark.parametrize("raw", ["", "not json", "[]", '{"title":"t","files":[]}', '{"files":[{"path":"index.html","content":"x"}]}',
                                 '{"title":"t","files":[{"path":"index.html"}]}', '{"title":"t","files":"x"}',
                                 '{"title":"t","files":[{"path":"index.html","content":5}]}'])
def test_parse_rejects_malformed(raw):
    with pytest.raises(sb.SiteError):
        sb.parse_model_output(raw)


def test_missing_index_rejected():
    with pytest.raises(sb.SiteError) as e:
        sb.validate_files([{"path": "about.html", "content": "x"}])
    assert e.value.code == "no_index"


# ----------------------------------------------------------------------------- paths and limits
@pytest.mark.parametrize("path", ["/etc/passwd", "../x.html", "a/../b.html", "a/./b.html", "C:/x.html", "c:\\x.html", "a\\b.html",
                                  "", ".hidden.html", "a//b.html", "a/.git/x.html", "x.html.", "\x00.html", "é.html",
                                  "a/b/c/d/e.html", "x" * 200 + ".html", "~root/x.html", "a b.html", None, 5])
def test_bad_paths_rejected(path):
    with pytest.raises(sb.SiteError) as e:
        sb.validate_path(path)
    assert e.value.code in {"bad_path", "bad_type"}


@pytest.mark.parametrize("path", ["run.sh", "app.py", "a.exe", "x.php", "x.png", "noext", "a.html.sh", "x.HTML.bat"])
def test_disallowed_types(path):
    with pytest.raises(sb.SiteError) as e:
        sb.validate_path(path)
    assert e.value.code == "bad_type"


def test_duplicates_case_insensitive_and_file_folder_conflict():
    base = {"path": "index.html", "content": "x"}
    with pytest.raises(sb.SiteError) as e:
        sb.validate_files([base, {"path": "A.css", "content": ""}, {"path": "a.css", "content": ""}])
    assert e.value.code == "duplicate_path"
    with pytest.raises(sb.SiteError) as e:
        sb.validate_files([base, {"path": "js.json", "content": "{}"}, {"path": "js.json/x.css", "content": ""}])
    assert e.value.code == "path_conflict"


def test_size_and_count_limits():
    base = {"path": "index.html", "content": "x"}
    with pytest.raises(sb.SiteError) as e:
        sb.validate_files([base] + [{"path": f"p{i}.html", "content": ""} for i in range(sb.MAX_FILES)])
    assert e.value.code == "too_many_files"
    with pytest.raises(sb.SiteError) as e:
        sb.validate_files([{"path": "index.html", "content": "x" * (sb.MAX_FILE_BYTES + 1)}])
    assert e.value.code == "file_too_large"
    big = "x" * (sb.MAX_FILE_BYTES - 10)
    with pytest.raises(sb.SiteError) as e:
        sb.validate_files([{"path": f"f{i}.html", "content": big} for i in range(6)] + [base])
    assert e.value.code == "project_too_large"
    # bytes, not characters: multi-byte text counts for what it weighs
    with pytest.raises(sb.SiteError):
        sb.validate_files([{"path": "index.html", "content": "€" * (sb.MAX_FILE_BYTES // 3 + 1)}])


def test_secret_in_generated_file_rejected(monkeypatch):
    with pytest.raises(sb.SiteError) as e:
        sb.validate_files([{"path": "index.html", "content": "key=gsk_" + "a" * 30}])
    assert e.value.code == "secret_in_output"
    monkeypatch.setenv("GROQ_API_KEY", "supersecretvalue123")
    with pytest.raises(sb.SiteError):
        sb.validate_files([{"path": "index.html", "content": "<p>supersecretvalue123</p>"}])


def test_external_resource_warning():
    f = {"index.html": '<link href="https://cdn.x/y.css"><img src="a.svg">', "b.html": "<a href='page.html'>ok</a>"}
    assert sb.external_warnings(f) == ["index.html"]
    assert sb.external_warnings({"app.js": "fetch('/api/data'); new WebSocket('wss://example.test')"}) == ["app.js"]


# ----------------------------------------------------------------------------- storage and "last good project"
def test_generate_creates_project_and_state_is_generated_only(monkeypatch):
    Script(monkeypatch, [good()])
    p = run(sb.generate({"brief": "A clean robotics portfolio"}))
    assert p["state"] == "generated" and p["previewed_version"] is None and p["exported_version"] is None
    assert [f["path"] for f in p["files"]] == ["css/site.css", "index.html"]
    assert sb.read_file(p["id"], "index.html")["content"].startswith("<!doctype")


def test_failed_generation_writes_nothing(monkeypatch, tmp_path):
    Script(monkeypatch, ['{"title":"t","files":[{"path":"../evil.html","content":"x"}]}'] * 2)
    with pytest.raises(sb.SiteError):
        run(sb.generate({"brief": "A clean robotics portfolio"}))
    assert sb.list_projects() == []
    assert not [n for n in os.listdir(sb.sites_root())]


def test_failed_revision_keeps_last_good(monkeypatch):
    Script(monkeypatch, [good()])
    pid = run(sb.generate({"brief": "A clean robotics portfolio"}))["id"]
    before = sb.load_files(pid)
    Script(monkeypatch, ["garbage", "still garbage"])
    with pytest.raises(sb.SiteError):
        run(sb.revise({"project_id": pid, "instruction": "make header smaller"}))
    assert sb.load_files(pid) == before and sb._read_meta(pid)["current"] == 1
    Script(monkeypatch, [sb.SiteError("timeout", "slow")])
    with pytest.raises(sb.SiteError):
        run(sb.revise({"project_id": pid, "instruction": "make header smaller"}))
    assert sb.load_files(pid) == before


def test_revision_merges_changed_files_and_keeps_old_version(monkeypatch):
    Script(monkeypatch, [good()])
    pid = run(sb.generate({"brief": "A clean robotics portfolio"}))["id"]
    rev = json.dumps({"title": "Robot Portfolio", "summary": "s", "files": [{"path": "projects.html", "content": "<h1>P</h1>"}],
                      "delete": []})
    Script(monkeypatch, [rev])
    p = run(sb.revise({"project_id": pid, "instruction": "add a projects page"}))
    assert sorted(f["path"] for f in p["files"]) == ["css/site.css", "index.html", "projects.html"] and p["current"] == 2 and p["revisions"] == 1
    assert "css/site.css" in sb.load_files(pid, 1)  # the previous version is still there


def test_revision_refuses_oversized_target_without_modifying_project(monkeypatch):
    Script(monkeypatch, [good()])
    pid = run(sb.generate({"brief": "A clean robotics portfolio"}))["id"]
    sb.save_edit(pid, "index.html", "x" * (sb.MAX_REVISION_FILE_CHARS + 1))
    before = sb.load_files(pid)
    before_meta = sb._read_meta(pid)
    manifest = json.dumps({"title": "", "summary": "", "design": "", "files": [
        {"path": "index.html", "purpose": "Update the homepage"}], "delete": []})
    calls = Script(monkeypatch, [manifest])

    with pytest.raises(sb.SiteError) as error:
        run(sb.revise({"project_id": pid, "instruction": "refresh the homepage"}))

    assert error.value.code == "revision_file_too_large"
    assert [stage for stage, _ in calls.calls] == ["site:revise:manifest"]
    assert sb.load_files(pid) == before
    after_meta = sb._read_meta(pid)
    assert after_meta["current"] == before_meta["current"]
    assert after_meta["revisions"] == before_meta["revisions"]


def test_revision_context_is_valid_json_and_stays_within_budget():
    hostile = ('</file> "\\\n' + "x") * 12_000
    encoded = sb._context_block({"index.html": hostile, "assets/app.js": "y" * 12_000})

    assert len(encoded) <= sb.MAX_CONTEXT_CHARS
    rows = json.loads(encoded)
    assert [row["path"] for row in rows] == ["assets/app.js", "index.html"]
    assert all(row["truncated"] for row in rows)
    assert "</file>" in next(row["excerpt"] for row in rows if row["path"] == "index.html")


def test_revision_cannot_delete_index(monkeypatch):
    Script(monkeypatch, [good()])
    pid = run(sb.generate({"brief": "A clean robotics portfolio"}))["id"]
    Script(monkeypatch, [json.dumps({"files": [], "delete": ["index.html"]})] * 2)
    with pytest.raises(sb.SiteError):
        run(sb.revise({"project_id": pid, "instruction": "remove everything"}))
    assert "index.html" in sb.load_files(pid)


def test_overwrite_requires_confirmation(monkeypatch):
    Script(monkeypatch, [good()])
    pid = run(sb.generate({"brief": "A clean robotics portfolio"}))["id"]
    s = Script(monkeypatch, [good()])
    with pytest.raises(sb.SiteError) as e:
        run(sb.generate({"brief": "Another site", "project_id": pid}))
    assert e.value.code == "confirm_required" and s.calls == []
    run(sb.generate({"brief": "Another site", "project_id": pid, "confirm_replace": True}))
    assert sb._read_meta(pid)["current"] == 2


def test_versions_pruned_but_current_kept(monkeypatch):
    Script(monkeypatch, [good()])
    pid = run(sb.generate({"brief": "A clean robotics portfolio"}))["id"]
    for i in range(sb.MAX_VERSIONS_KEPT + 2):
        sb.save_edit(pid, "index.html", f"<h1>v{i}</h1>")
    vs = sorted(os.listdir(os.path.join(sb.sites_root(), pid, "versions")))
    assert len(vs) == sb.MAX_VERSIONS_KEPT and sb.load_files(pid)["index.html"] == f"<h1>v{sb.MAX_VERSIONS_KEPT + 1}</h1>"


def test_manual_edit_validated(monkeypatch):
    Script(monkeypatch, [good()])
    pid = run(sb.generate({"brief": "A clean robotics portfolio"}))["id"]
    with pytest.raises(sb.SiteError):
        sb.save_edit(pid, "../x.html", "x")
    with pytest.raises(sb.SiteError):
        sb.save_edit(pid, "run.sh", "x")
    assert sb.save_edit(pid, "about.html", "<h1>About</h1>")["current"] == 2


def test_project_id_traversal_rejected():
    for pid in ("../x", "a/b", "", None, "A" * 3, "x"):
        r = sb.handle_local({"op": "get", "project_id": pid})
        assert r["ok"] is False and r["code"] == "bad_project"


def test_delete_needs_confirm(monkeypatch):
    Script(monkeypatch, [good()])
    pid = run(sb.generate({"brief": "A clean robotics portfolio"}))["id"]
    assert sb.handle_local({"op": "delete", "project_id": pid})["code"] == "confirm_required"
    assert sb.handle_local({"op": "delete", "project_id": pid, "confirm": True})["ok"] is True
    assert sb.list_projects() == []


# ----------------------------------------------------------------------------- bounded retries / timeouts
def test_repair_is_attempted_once_then_stops(monkeypatch):
    s = Script(monkeypatch, ["not json", good()])
    p = run(sb.generate({"brief": "A clean robotics portfolio"}))
    assert p["state"] == "generated"
    assert [c[0] for c in s.calls] == ["site:generate:manifest", "site:generate:manifest:repair", "site:file", "site:file"]
    assert "rejected" in s.calls[1][1][-1]["content"]


def test_incomplete_file_is_regenerated_before_any_project_is_saved(monkeypatch):
    calls = []
    manifest = json.dumps({"title": "NEXORA AI", "summary": "AI tools.", "design": "dark cyan",
                           "files": [{"path": "index.html", "purpose": "Homepage"}]})

    async def respond(messages, stage, **kwargs):
        calls.append((stage, messages))
        if stage == "site:generate:manifest":
            return manifest
        request = messages[-1]["content"]
        marker = request.rsplit("The exact completion marker to place on the final line is:\n", 1)[1].splitlines()[0]
        if len([c for c in calls if c[0] == "site:file"]) == 1:
            return "<!doctype html><h1>NEXORA"  # truncated response: deliberately no completion marker
        return "<!doctype html><h1>NEXORA AI</h1>\n" + marker

    monkeypatch.setattr(sb, "_ask_model", respond)
    project = run(sb.generate({"brief": "A clean NEXORA AI website for developers"}))
    assert project["state"] == "generated"
    assert [stage for stage, _ in calls] == ["site:generate:manifest", "site:file", "site:file"]
    assert "previous response was incomplete" in calls[-1][1][-1]["content"].lower()
    assert sb.read_file(project["id"], "index.html")["content"] == "<!doctype html><h1>NEXORA AI</h1>"


def test_incomplete_file_after_retry_saves_nothing(monkeypatch):
    manifest = json.dumps({"title": "NEXORA AI", "summary": "AI tools.", "design": "dark cyan",
                           "files": [{"path": "index.html", "purpose": "Homepage"}]})

    async def respond(messages, stage, **kwargs):
        return manifest if stage == "site:generate:manifest" else "<!doctype html><h1>partial"

    monkeypatch.setattr(sb, "_ask_model", respond)
    with pytest.raises(sb.SiteError) as error:
        run(sb.generate({"brief": "A clean NEXORA AI website for developers"}))
    assert error.value.code == "incomplete_file" and "index.html" in error.value.message
    assert sb.list_projects() == [] and os.listdir(sb.sites_root()) == []


def test_source_quality_repair_is_targeted_and_reaudited_before_save(monkeypatch):
    manifest = json.dumps({"title": "NEXORA AI", "summary": "AI tools.", "design": "dark cyan",
                           "files": [{"path": "index.html", "purpose": "Homepage"}]})
    calls = []

    async def respond(messages, stage, **kwargs):
        calls.append((stage, messages))
        if stage == "site:generate:manifest":
            return manifest
        marker = messages[-1]["content"].rsplit("The exact completion marker to place on the final line is:\n", 1)[1].splitlines()[0]
        file_calls = len([item for item in calls if item[0] == "site:file"])
        if file_calls == 1:
            return '<!doctype html><a href="missing.html">Broken</a>\n' + marker
        assert "missing_local_reference" in messages[-1]["content"]
        return "<!doctype html><h1>NEXORA AI</h1>\n" + marker

    monkeypatch.setattr(sb, "_ask_model", respond)
    project = run(sb.generate({"brief": "A clean NEXORA AI website for developers"}))
    assert project["state"] == "generated"
    assert len([item for item in calls if item[0] == "site:file"]) == 2
    assert project["quality"]["blocking"] == 0


def test_no_third_call(monkeypatch):
    s = Script(monkeypatch, ["bad1", "bad2", good()])
    with pytest.raises(sb.SiteError) as e:
        run(sb.generate({"brief": "A clean robotics portfolio"}))
    assert len(s.calls) == 1 + sb.MAX_REPAIR_ATTEMPTS and len(s.answers) == 1
    assert "nothing was saved" in e.value.message


def test_model_error_is_not_repaired(monkeypatch):
    s = Script(monkeypatch, [sb.SiteError("timeout", "slow"), good()])
    with pytest.raises(sb.SiteError) as e:
        run(sb.generate({"brief": "A clean robotics portfolio"}))
    assert e.value.code == "timeout" and len(s.calls) == 1


def test_revision_limit(monkeypatch):
    Script(monkeypatch, [good()])
    pid = run(sb.generate({"brief": "A clean robotics portfolio"}))["id"]
    meta = sb._read_meta(pid)
    meta["revisions"] = sb.MAX_REVISIONS_PER_PROJECT
    sb._atomic_write(os.path.join(sb.sites_root(), pid, "meta.json"), json.dumps(meta))
    s = Script(monkeypatch, [])
    with pytest.raises(sb.SiteError) as e:
        run(sb.revise({"project_id": pid, "instruction": "more changes please"}))
    assert e.value.code == "revision_limit" and s.calls == []


def test_asyncio_timeout_becomes_clean_error(monkeypatch):
    import llm

    async def slow(*a, **k):
        raise asyncio.TimeoutError()

    monkeypatch.setattr(llm, "chat", slow)
    with pytest.raises(sb.SiteError) as e:
        run(sb._ask_model([{"role": "user", "content": "x"}], "site:generate"))
    assert e.value.code == "timeout"


# ----------------------------------------------------------------------------- routing and accounting (real llm.chat, fake transport)
def _fake_transport(monkeypatch, answer):
    import llm
    import health
    seen = []
    pending_files = {}

    async def fake_try(client, spec, messages, temperature, max_tokens, timeout, retries, boost=None,
                       require_complete=False):
        stage = health.stage()
        seen.append({"label": spec.label, "provider": spec.provider, "max_tokens": max_tokens, "timeout": timeout,
                     "require_complete": require_complete, "stage": stage})
        if stage.startswith(("site:generate:manifest", "site:revise:manifest")):
            return _script_manifest(answer, pending_files)
        if stage == "site:file":
            return _script_file(pending_files, messages)
        return answer

    monkeypatch.setattr(llm, "_try_model", fake_try)
    return seen


def test_uses_dedicated_website_route_not_coding_route_or_a_hardcoded_model(monkeypatch):
    import health
    import config
    import mode_plans
    website = config.use("gemini-3.8-flash", "website_builder", ["gpt-oss-20b", "nemotron-ultra"])
    monkeypatch.setattr(config, "WEBSITE_BUILDER", website)
    seen = _fake_transport(monkeypatch, good())
    p = run(sb.generate({"brief": "A clean robotics portfolio"}))
    coding = mode_plans.get("coding").spec("specialist")
    assert coding.label == "glm-5.3-flash"
    allowed = {website.label} | set(website.fallbacks)
    assert seen and all(s["label"].split("#")[0] in allowed or s["label"] in allowed for s in seen)
    assert seen[0]["label"] == "gemini-3.8-flash"
    assert seen[0]["max_tokens"] == sb.MANIFEST_MAX_TOKENS
    assert all(s["require_complete"] for s in seen if s["stage"] != "site:file")
    assert all(not s["require_complete"] for s in seen if s["stage"] == "site:file")
    assert all(s["max_tokens"] == sb.FILE_MAX_TOKENS for s in seen if s["stage"] == "site:file")
    assert seen[0]["timeout"] == sb.CALL_TIMEOUT_S
    assert p["state"] == "generated"


def test_stage_label_recorded_for_usage_trace(monkeypatch):
    import health
    _fake_transport(monkeypatch, good())
    seen_stage = []
    orig = health.trace_add

    def spy(*a, **k):
        seen_stage.append(health.stage())
        return orig(*a, **k)

    monkeypatch.setattr(health, "trace_add", spy)
    run(sb.generate({"brief": "A clean robotics portfolio"}))
    assert seen_stage == ["site:generate:manifest", "site:file", "site:file"]


def test_disabled_website_route_never_calls_provider(monkeypatch):
    import config
    seen = _fake_transport(monkeypatch, good())
    plan = config.WEBSITE_BUILDER
    labels = {config.base_label(plan.label)} | {config.base_label(f) for f in plan.fallbacks}
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset(labels))
    monkeypatch.setattr(config, "DISABLED_SUBSTITUTES", {})
    with pytest.raises(sb.SiteError) as e:
        run(sb.generate({"brief": "A clean robotics portfolio"}))
    assert e.value.code == "model_failed" and "disabled" in e.value.message and seen == []
    assert sb.list_projects() == []


def test_disabled_primary_uses_only_configured_enabled_fallback(monkeypatch):
    import config
    seen = _fake_transport(monkeypatch, good())
    plan = config.WEBSITE_BUILDER
    monkeypatch.setattr(config, "DISABLED_LABELS", frozenset({config.base_label(plan.label)}))
    run(sb.generate({"brief": "A clean robotics portfolio"}))
    assert seen and all(config.base_label(s["label"]) != config.base_label(plan.label) for s in seen)
    assert all(config.base_label(s["label"]) in config.REGISTRY or s["label"] in config.REGISTRY for s in seen)


def test_error_text_has_no_keys(monkeypatch):
    import llm

    async def boom(*a, **k):
        raise llm.LLMError("x: no model could answer: {'m': 'HTTP 401 Bearer abcdefghijklmnopqrstuvwx'}")

    monkeypatch.setattr(llm, "chat", boom)
    r = run(sb.handle_model({"op": "generate", "brief": "A clean robotics portfolio"}))
    assert r["ok"] is False and r["code"] == "model_failed"
    assert "abcdefghijklmnopqrstuvwx" not in r["error"]
    assert "Bearer" not in r["error"]


# ----------------------------------------------------------------------------- plan / questions
def test_plan_system_prompt_contains_valid_json_boolean_example():
    assert '"ready": true,' in sb.PLAN_SYSTEM
    assert '"ready": true|false' not in sb.PLAN_SYSTEM
    assert "JSON boolean: true or false" in sb.PLAN_SYSTEM


def test_plan_asks_bounded_questions(monkeypatch):
    qs = [{"id": f"Q {i}!", "question": f"q{i}", "options": ["a", "b", "c", "d", "e"]} for i in range(6)]
    Script(monkeypatch, [json.dumps({"ready": True, "questions": qs, "proposal": {"pages": ["Home"], "direction": "calm"}})])
    r = run(sb.plan({"brief": "A clean robotics portfolio"}))
    assert len(r["questions"]) == 3 and all(len(q["options"]) <= 4 for q in r["questions"]) and r["ready"] is True
    assert r["questions"][0]["id"] == "q0"


def test_plan_normalizes_ids_options_and_falls_back_without_an_extra_call(monkeypatch):
    scripted = Script(monkeypatch, [json.dumps({"ready": True, "questions": [
        {"id": "Audience!!", "question": "Who is this for?", "options": ["Clients", "clients", "", "Teams", "Extra"]},
        {"id": "Audience!!", "question": "What is the focus?", "options": "not an array"},
    ], "proposal": {}})])
    r = run(sb.plan({"brief": "A detailed robotics portfolio for a studio"}))
    assert [q["id"] for q in r["questions"]] == ["audience", "audience_2"]
    assert r["questions"][0]["options"] == ["Clients", "Teams", "Extra"]
    assert r["questions"][1]["options"] == []
    assert len(scripted.calls) == 1

    scripted = Script(monkeypatch, [json.dumps({"ready": True, "questions": [], "proposal": {}})])
    fallback = run(sb.plan({"brief": "A detailed robotics portfolio for a studio"}))
    assert 2 <= len(fallback["questions"]) <= 3
    assert all(q["options"] and 2 <= len(q["options"]) <= 4 for q in fallback["questions"])
    assert len(scripted.calls) == 1


def test_plan_retries_malformed_json_once(monkeypatch):
    malformed = '{"ready":true,"questions":[],"proposal":{"pages":["Home"],"direction":"calm" "unused"}}'
    valid = json.dumps({"ready": True, "questions": [],
                        "proposal": {"pages": ["Home", "Work"], "direction": "calm and technical"}})
    scripted = Script(monkeypatch, [malformed, valid])

    result = run(sb.plan({"brief": "A robotics studio portfolio"}))

    assert result["proposal"] == {"pages": ["Home", "Work"], "direction": "calm and technical"}
    assert len(scripted.calls) == 2
    assert scripted.calls[0][0] == "site:plan"
    assert scripted.calls[1][0] == "site:plan:repair"
    assert "complete corrected JSON object only" in scripted.calls[1][1][-1]["content"]


def test_plan_uses_editable_fallback_after_repair_still_returns_invalid_json(monkeypatch):
    scripted = Script(monkeypatch, ["not JSON", "still not JSON"])

    result = run(sb.plan({"brief": "A robotics studio portfolio"}))

    assert result["proposal"]["pages"] == ["Home", "About", "Contact"]
    assert result["questions"] == sb._FALLBACK_PLAN_QUESTIONS
    assert len(scripted.calls) == 2
    assert scripted.calls[1][0] == "site:plan:repair"


def test_generate_prompt_carries_confirmed_choices(monkeypatch):
    s = Script(monkeypatch, [good()])
    run(sb.generate({"brief": "A clean robotics portfolio", "answers": [{"question": "Audience?", "answer": "Recruiters"}],
                     "proposal": {"pages": ["Home", "Projects"], "direction": "dark and technical"}}))
    text = s.calls[0][1][1]["content"]
    assert "Recruiters" in text and "Projects" in text and "dark and technical" in text


# ----------------------------------------------------------------------------- export / ZIP Slip
def test_export_zip_contents_and_state(monkeypatch):
    Script(monkeypatch, [good()])
    pid = run(sb.generate({"brief": "A clean robotics portfolio"}))["id"]
    r = sb.handle_local({"op": "export", "project_id": pid})
    assert r["ok"] and r["name"].endswith("-v1.zip")
    zf = zipfile.ZipFile(io.BytesIO(base64.b64decode(r["base64"])))
    assert sorted(zf.namelist()) == ["css/site.css", "index.html"] and zf.testzip() is None
    assert zf.read("css/site.css") == b"body{margin:0}"
    assert all(i.external_attr >> 16 == 0o100644 for i in zf.infolist())
    p = sb.get_project(pid)
    assert p["exported_version"] is None and p["previewed_version"] is None   # preparing a ZIP is not exporting it
    assert sb.handle_local({"op": "mark", "project_id": pid, "what": "exported"})["project"]["exported_version"] == 1
    assert sb.get_project(pid)["previewed_version"] is None  # exported is not previewed, and nothing is "published"
    assert sb.handle_local({"op": "mark", "project_id": pid, "what": "bogus"})["code"] == "bad_op"
    assert "published" not in json.dumps(r).lower().replace("nothing was uploaded or published", "")


def test_zip_slip_names_refused():
    for bad in ("../evil.html", "/abs.html", "a/../../b.html", "..\\x.html"):
        with pytest.raises(sb.SiteError):
            sb.build_zip({"index.html": "x", bad: "y"})
    z = zipfile.ZipFile(io.BytesIO(sb.build_zip({"index.html": "x", "a/b.css": "y"})))
    for n in z.namelist():
        assert not n.startswith("/") and ".." not in n.split("/")


def test_symlink_in_version_is_not_exported(monkeypatch, tmp_path):
    Script(monkeypatch, [good()])
    pid = run(sb.generate({"brief": "A clean robotics portfolio"}))["id"]
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET")
    os.symlink(secret, os.path.join(sb.sites_root(), pid, "versions", "v0001", "leak.txt"))
    files = sb.load_files(pid)
    assert "leak.txt" not in files
    z = zipfile.ZipFile(io.BytesIO(base64.b64decode(sb.export_zip(pid)["base64"])))
    assert "leak.txt" not in z.namelist() and b"TOP SECRET" not in b"".join(z.read(n) for n in z.namelist())


def test_mark_previewed_only_on_request(monkeypatch):
    Script(monkeypatch, [good()])
    pid = run(sb.generate({"brief": "A clean robotics portfolio"}))["id"]
    assert sb.handle_local({"op": "mark", "project_id": pid, "what": "previewed"})["project"]["previewed_version"] == 1
    sb.save_edit(pid, "index.html", "<h1>new</h1>")
    assert sb.get_project(pid)["previewed_version"] is None  # a new version has not been previewed yet


# ----------------------------------------------------------------------------- entry points
def test_android_entry_site_local_ops_need_no_key(tmp_path, monkeypatch, entry):
    android_entry = entry
    android_entry.init(str(tmp_path / "engine"))
    assert os.environ["SITES_DIR"].endswith(os.path.join("engine", "sites"))
    out = json.loads(android_entry.handle(json.dumps({"site": {"op": "list"}})))
    assert out == {"ok": True, "projects": []}
    out = json.loads(android_entry.handle(json.dumps({"site": {"op": "nope"}})))
    assert out["ok"] is False and out["code"] == "bad_op"


def test_android_entry_model_op_without_keys_is_refused(tmp_path, monkeypatch, entry):
    android_entry = entry
    import config
    android_entry.init(str(tmp_path / "engine"))
    for p in config.PROVIDERS.values():
        monkeypatch.setattr(type(p), "api_key", property(lambda self: ""), raising=False) if False else None
    monkeypatch.setattr(config, "PROVIDERS", {k: type("P", (), {"api_key": ""})() for k in config.PROVIDERS})
    out = json.loads(android_entry.handle(json.dumps({"site": {"op": "generate", "brief": "A clean robotics portfolio"}})))
    assert out["ok"] is False and out["code"] == "no_keys"


def test_android_entry_generate_end_to_end(tmp_path, monkeypatch, entry):
    android_entry = entry
    import config
    android_entry.init(str(tmp_path / "engine"))
    monkeypatch.setattr(config, "PROVIDERS", {k: type("P", (), {"api_key": "k"})() for k in config.PROVIDERS})
    Script(monkeypatch, [good()])
    out = json.loads(android_entry.handle(json.dumps({"site": {"op": "generate", "brief": "A clean robotics portfolio"}}), None, "r1"))
    assert out["ok"] and out["project"]["state"] == "generated"


# ----------------------------------------------------------------------------- Controller Website timer integration

def test_website_attempt_timeout_respects_controller_model_override(monkeypatch):
    import config
    monkeypatch.setattr(config, "WEBSITE_TIMEOUTS", {"callSeconds": 600, "callBudgetSeconds": 900, "generationSeconds": 1800})
    monkeypatch.setattr(config, "WEBSITE_BUILDER", config.use("gemini-3.8-flash", "website_builder", ["gpt-oss-20b", "nemotron-ultra"]))
    monkeypatch.setattr(config, "REMOTE_MODEL_TIMEOUTS", {"gemini-3.8-flash": 45})
    seen = _fake_transport(monkeypatch, good())
    run(sb.generate({"brief": "A clean robotics portfolio"}))
    assert seen and all(item["timeout"] == 45 for item in seen)
    assert config.mode_timeout("standard") == 300


def test_website_stage_budget_cancels_slow_call_and_clears_stage(monkeypatch):
    import config
    import health
    import llm
    monkeypatch.setattr(config, "WEBSITE_TIMEOUTS", {"callBudgetSeconds": 0.01})
    cancelled = []

    async def slow(*args, **kwargs):
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    monkeypatch.setattr(llm, "chat", slow)
    with pytest.raises(sb.SiteError) as exc:
        run(sb._ask_model([{"role": "user", "content": "plan"}], "site:plan"))
    assert exc.value.code == "timeout"
    assert cancelled == [True]
    assert health.stage() == ""
    assert sb.list_projects() == []


def test_website_generation_deadline_uses_controller_total_not_stage_budget(monkeypatch):
    import config
    monkeypatch.setattr(config, "WEBSITE_TIMEOUTS", {"callSeconds": 600, "callBudgetSeconds": 900, "generationSeconds": 1800})
    deadlines = []
    original = sb._remaining_budget

    def observe(deadline):
        deadlines.append(deadline - sb.time.monotonic())
        return original(deadline)

    monkeypatch.setattr(sb, "_remaining_budget", observe)
    Script(monkeypatch, [good()])
    run(sb.generate({"brief": "A clean robotics portfolio"}))
    assert deadlines and all(1790 < value <= 1800 for value in deadlines)
    assert original(None) == 900


@pytest.mark.parametrize("op,expected", [("plan", 1230), ("generate", 1830), ("revise", 1830)])
def test_android_website_guard_accommodates_controller_budget(monkeypatch, entry, op, expected):
    import config
    monkeypatch.setattr(config, "PROVIDERS", {"fake": type("P", (), {"api_key": "fixture"})()})
    monkeypatch.setattr(config, "WEBSITE_TIMEOUTS", {"callBudgetSeconds": 1200, "generationSeconds": 1800})
    monkeypatch.setenv("ANDROID_SITE_TIMEOUT_S", "900")
    limits = []

    def fake_run(factory, limit, request_id):
        limits.append(limit)
        return {"ok": True}

    monkeypatch.setattr(entry, "_run_cancellable", fake_run)
    result = json.loads(entry.handle(json.dumps({"site": {"op": op, "brief": "A robotics portfolio"}})))
    assert result["ok"] and limits == [expected]


# ----------------------------------------------------------------------------- native-only workspace and contextual website progress

def _workspace(**overrides):
    value = {
        "schema": 1, "screen": "plan", "tab": "chat", "brief": "A robotics portfolio",
        "plan": {"ready": True, "questions": [{"id": "audience", "question": "Who is it for?",
                                                  "options": ["Clients", "Teams"]}],
                 "proposal": {"pages": ["Home", "Projects"], "direction": "calm and technical"}},
        "answers": {"audience": "Clients"}, "pagesText": "Home, Projects", "direction": "calm",
        "instruction": "Make the header clearer", "project_id": None,
        "log": [{"who": "you", "text": "Build it"}, {"who": "adarsh", "text": "Plan ready"}],
        "edit": None, "error": None, "job": None,
    }
    value.update(overrides)
    return value


def test_workspace_round_trip_is_fixed_and_not_a_project(tmp_path):
    saved = sb.handle_local({"op": "workspace_save", "workspace": _workspace()})
    assert saved["ok"] and saved["workspace"]["schema"] == 1
    assert os.path.isfile(os.path.join(sb.sites_root(), ".workspace.json"))
    assert sb.list_projects() == []
    got = sb.handle_local({"op": "workspace_get"})
    assert got == saved
    assert sb.handle_local({"op": "workspace_clear"}) == {"ok": True}
    assert sb.handle_local({"op": "workspace_get"}) == {"ok": True, "workspace": None}


@pytest.mark.parametrize("bad", [
    {"brief": "x" * (sb.MAX_BRIEF_CHARS + 1)},
    {"instruction": "x" * (sb.MAX_INSTRUCTION_CHARS + 1)},
    {"edit": {"path": "../escape.html", "text": "x", "orig": None}},
    {"brief": "Bearer " + "a" * 30},
    {"api_key": "gsk_" + "a" * 30},
])
def test_workspace_rejects_limits_secrets_and_dangerous_paths(bad):
    value = _workspace(**bad)
    result = sb.handle_local({"op": "workspace_save", "workspace": value})
    assert result["ok"] is False and result["code"] in {"workspace_limit", "workspace_secret", "bad_path"}
    assert sb.handle_local({"op": "workspace_get"})["workspace"] is None


def test_workspace_running_job_is_returned_as_interrupted_without_losing_choices():
    sb.handle_local({"op": "workspace_save", "workspace": _workspace(
        job={"op": "generate", "stage": "writing file 1/2", "startedAt": "123", "status": "running",
             "steps": [{"label": "Creating the design plan", "status": "completed", "at": 123},
                       {"label": "Writing index.html", "status": "running", "at": 456}]})})
    got = sb.handle_local({"op": "workspace_get"})
    workspace = got["workspace"]
    assert workspace["job"]["status"] == "failed"
    assert workspace["job"]["endedAt"]
    assert [step["status"] for step in workspace["job"]["steps"]] == ["completed", "failed"]
    assert workspace["job"]["steps"][0]["at"] == 123
    assert workspace["error"]["code"] == "interrupted"
    assert workspace["plan"]["proposal"]["pages"] == ["Home", "Projects"]
    assert workspace["answers"] == {"audience": "Clients"}


def test_progress_is_contextual_bounded_and_callback_failures_are_ignored(monkeypatch):
    Script(monkeypatch, ["not json", good()])
    seen = []

    def consume(message):
        seen.append(message)
        raise RuntimeError("UI callback is gone")

    result = run(sb.handle_model({"op": "generate", "brief": "A clean robotics portfolio"}, on_progress=consume))
    assert result["ok"]
    assert any("creating the file plan" in message for message in seen)
    assert any("repairing the file plan" in message for message in seen)
    assert any("writing file 1/2" in message for message in seen)
    assert any("validating files" in message for message in seen)
    assert any("saving the website" in message for message in seen)
    assert seen[-1].endswith("completed.")


def test_progress_reports_failure_and_file_output_limit_gets_one_recovery(monkeypatch):
    manifest = json.dumps({"title": "NEXORA", "summary": "site", "design": "clean",
                           "files": [{"path": "index.html", "purpose": "Homepage"}]})
    calls = []

    async def respond(messages, stage, **kwargs):
        calls.append((stage, kwargs))
        if stage == "site:generate:manifest":
            return manifest
        if len([item for item in calls if item[0] == "site:file"]) == 1:
            raise sb.SiteError("model_failed", "The Website model hit its output limit.")
        marker = messages[-1]["content"].rsplit("The exact completion marker to place on the final line is:\n", 1)[1].splitlines()[0]
        return "<!doctype html><h1>complete</h1>\n" + marker

    monkeypatch.setattr(sb, "_ask_model", respond)
    progress = []
    result = run(sb.handle_model({"op": "generate", "brief": "A clean NEXORA website"}, on_progress=progress.append))
    assert result["ok"] and len([item for item in calls if item[0] == "site:file"]) == 2
    assert calls[1][1]["require_complete"] is False
    assert any("repairing file 1/1" in message for message in progress)

    async def always_bad(messages, stage, **kwargs):
        if stage == "site:generate:manifest":
            return manifest
        raise sb.SiteError("model_failed", "The Website model hit its output limit.")

    monkeypatch.setattr(sb, "_ask_model", always_bad)
    failed_progress = []
    failed = run(sb.handle_model({"op": "generate", "brief": "Another clean website"}, on_progress=failed_progress.append))
    assert failed["ok"] is False and failed["code"] == "model_failed"
    assert any("failed" in message for message in failed_progress)


@pytest.mark.parametrize("timestamp", [1_795_000_123_456, "1795000123456"])
def test_workspace_accepts_mobile_millisecond_job_timestamps(timestamp):
    job = {"op": "generate", "stage": "Writing index.html", "startedAt": timestamp,
           "status": "completed", "endedAt": 1_795_000_124_000}
    result = sb.handle_local({"op": "workspace_save", "workspace": _workspace(job=job)})
    assert result["ok"], result
    assert result["workspace"]["job"]["startedAt"] == int(timestamp)
    assert result["workspace"]["job"]["endedAt"] == 1_795_000_124_000
    assert sb.handle_local({"op": "workspace_get"}) == result


@pytest.mark.parametrize("timestamp", [True, -1, "today", float("nan"), float("inf"), None])
def test_workspace_rejects_invalid_job_timestamps(timestamp):
    job = {"op": "generate", "stage": "Writing index.html", "startedAt": timestamp, "status": "running"}
    result = sb.handle_local({"op": "workspace_save", "workspace": _workspace(job=job)})
    assert not result["ok"] and result["code"] == "workspace_invalid"


@pytest.mark.parametrize("detail", ["HTTP 401 Bearer abcdefghijklmnopqrstuvwx", "HTTP 500 gsk_abcdefghijklmnopqrstuvwxyz1234", "own rate window full nvapi-abcdefghijklmnopqrstuvwxyz"])
def test_android_website_response_never_exposes_raw_provider_error(tmp_path, monkeypatch, entry, detail):
    import config
    import llm
    entry.init(str(tmp_path / "engine"))
    monkeypatch.setattr(config, "PROVIDERS", {"fake": type("P", (), {"api_key": "unit-test-only"})()})

    async def rejected(*args, **kwargs):
        raise llm.LLMError(detail)

    monkeypatch.setattr(llm, "chat", rejected)
    response = entry.handle(json.dumps({"site": {"op": "generate", "brief": "A robotics portfolio"}}), None, "safe-website-error")
    result = json.loads(response)
    assert not result["ok"] and result["code"] == "model_failed"
    assert detail not in response
    assert "abcdefghijklmnopqrstuvwxyz" not in response
    assert "abcdefghijklmnopqrstuvwx" not in response
    assert "Bearer" not in response


def test_source_repair_diagnostics_survive_a_max_length_user_instruction(monkeypatch):
    import time

    request = "R" * sb.MAX_INSTRUCTION_CHARS
    manifest = {"title": "Repair test", "summary": "", "design": "calm",
                "files": [{"path": "index.html", "purpose": "Homepage"}], "delete": []}
    calls = []

    async def respond(messages, stage, **kwargs):
        user = messages[-1]["content"]
        calls.append(user)
        assert request in user
        assert "Source-check repair requirements:" in user
        assert "missing_local_reference" in user
        assert "missing.html" in user
        marker = user.rsplit("The exact completion marker to place on the final line is:\n", 1)[1].splitlines()[0]
        return "<!doctype html><h1>Repaired</h1>\n" + marker

    monkeypatch.setattr(sb, "_ask_model", respond)
    files = run(sb._quality_check_and_repair(
        "A portfolio", manifest, {"index.html": '<a href="missing.html">Broken</a>'},
        base=None, instruction=request, deadline=time.monotonic() + 60))
    assert len(calls) == 1
    assert "Repaired" in files["index.html"]
