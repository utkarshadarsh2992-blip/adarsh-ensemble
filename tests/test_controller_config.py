import asyncio
import json
import os
import hashlib
import re
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ["USAGE_FILE"] = os.path.join(os.path.dirname(__file__), ".usage-test.json")

import chat_adapter  # noqa: E402
import config  # noqa: E402
import controller_config as controller  # noqa: E402
import mode_plans  # noqa: E402
import standard_agent  # noqa: E402

BUNDLED_MODELS = [
    {"label": spec.label, "provider": spec.provider, "model": spec.model, "enabled": True, "extra": dict(spec.extra)}
    for spec in config.REGISTRY.values()
]


@pytest.fixture(autouse=True)
def restore_runtime():
    controller.restore_bundled_for_test()
    yield
    controller.restore_bundled_for_test()


def document(**changes):
    doc = {
        "schema_version": 1,
        "providers": {},
        "models": [dict(row, extra=dict(row["extra"])) for row in BUNDLED_MODELS],
        "routes": {},
        "quality": {},
        "limits": {},
    }
    doc.update(changes)
    return doc


def test_wire_schema_accepts_only_supported_data_and_whitelisted_extras():
    doc = document(models=[{
        "label": "groq-new-compatible", "provider": "groq", "model": "org/model-v2",
        "enabled": True, "extra": {"reasoning_effort": "medium", "reasoning_format": "hidden"},
    }])
    checked = controller.validate_document(doc)
    assert checked["models"][0]["model"] == "org/model-v2"
    for extra in ({"api_key": "not-allowed"}, {"tools": []}, {"reasoning_effort": "turbo"}):
        bad = document(models=[{"label": "bad", "provider": "groq", "model": "x", "enabled": True, "extra": extra}])
        with pytest.raises(controller.ControllerConfigError):
            controller.validate_document(bad)
    with pytest.raises(controller.ControllerConfigError):
        controller.validate_document({**doc, "python": "print(1)"})


def test_timeout_schema_defaults_for_legacy_v1_and_rejects_invalid_values():
    checked = controller.validate_document(document())
    assert checked["timeouts"] == {
        "modes": {"standard": 300, "verified": 480, "physics": 480, "math": 480, "business": 480, "coding": 480},
        "modelDefaultSeconds": 301,
        "models": {},
        "website": {"callSeconds": 240, "callBudgetSeconds": 420, "generationSeconds": 7200},
    }
    accepted = document(timeouts={
        "modes": {"standard": 600, "math": 720},
        "modelDefaultSeconds": 240,
        "models": {"gpt-oss-120b": 360},
    })
    normalized = controller.validate_document(accepted)["timeouts"]
    assert normalized["modes"]["standard"] == 600
    assert normalized["modes"]["math"] == 720
    assert normalized["modes"]["coding"] == 480
    assert normalized["modelDefaultSeconds"] == 240
    assert normalized["models"] == {"gpt-oss-120b": 360}

    for timeouts in (
        {"modes": {"unknown": 60}},
        {"modes": {"standard": 4}},
        {"modes": {"standard": 3601}},
        {"modes": {"standard": 30.5}},
        {"modes": {"standard": True}},
        {"modelDefaultSeconds": 0},
        {"modelDefaultSeconds": 3601},
        {"models": {"not-a-model": 60}},
        {"models": {"gpt-oss-120b": False}},
        {"models": {"gpt-oss-120b": 3601}},
    ):
        with pytest.raises(controller.ControllerConfigError):
            controller.validate_document(document(timeouts=timeouts))


def test_controller_mode_and_model_timeouts_apply_to_runtime():
    _apply(document(timeouts={
        "modes": {"standard": 180, "math": 720},
        "modelDefaultSeconds": 240,
        "models": {"gpt-oss-120b": 360},
    }))
    assert config.mode_timeout("standard") == 180
    assert config.mode_timeout("verified") == 480
    assert config.model_timeout(config.REGISTRY["gpt-oss-120b"]) == 360
    assert config.model_timeout(config.REGISTRY["gpt-oss-20b"]) == 240
    with config.mode_timeout_scope("math"):
        assert config.mode_timeout() == 720
    assert config.mode_timeout() == 180


def test_website_timeout_schema_defaults_boundaries_and_successive_runtime_configs():
    controller.restore_bundled_for_test()
    assert config.WEBSITE_TIMEOUTS == {
        "callSeconds": 240.0, "callBudgetSeconds": 420.0, "generationSeconds": 7200.0,
    }
    assert config.website_timeout("callSeconds", 17) == 240.0
    legacy = controller.validate_document(document())
    assert legacy["timeouts"]["website"] == {
        "callSeconds": 240,
        "callBudgetSeconds": 420,
        "generationSeconds": 7200,
    }

    partial = controller.validate_document(document(timeouts={"website": {
        "callSeconds": 5,
        "generationSeconds": 7200,
    }}))
    assert partial["timeouts"]["website"] == {
        "callSeconds": 5,
        "callBudgetSeconds": 420,
        "generationSeconds": 7200,
    }
    ceiling = controller.validate_document(document(timeouts={
        "modes": {"standard": 3600},
        "modelDefaultSeconds": 3600,
        "models": {"gpt-oss-120b": 3600},
        "website": {"callSeconds": 3600, "callBudgetSeconds": 3600, "generationSeconds": 7200},
    }))
    assert ceiling["timeouts"]["modes"]["standard"] == 3600
    assert ceiling["timeouts"]["modelDefaultSeconds"] == 3600
    assert ceiling["timeouts"]["models"]["gpt-oss-120b"] == 3600
    assert ceiling["timeouts"]["website"] == {
        "callSeconds": 3600, "callBudgetSeconds": 3600, "generationSeconds": 7200,
    }

    for website in (
        {"unknown": 60},
        {"callSeconds": 4},
        {"callSeconds": 3601},
        {"callBudgetSeconds": 3601},
        {"generationSeconds": 7201},
        {"callSeconds": 5.0},
        {"callSeconds": True},
        {"callSeconds": None},
    ):
        with pytest.raises(controller.ControllerConfigError):
            controller.validate_document(document(timeouts={"website": website}))

    _apply(document(timeouts={"website": {
        "callSeconds": 100,
        "callBudgetSeconds": 200,
        "generationSeconds": 300,
    }}))
    assert config.WEBSITE_TIMEOUTS == {
        "callSeconds": 100.0,
        "callBudgetSeconds": 200.0,
        "generationSeconds": 300.0,
    }
    assert config.website_timeout("callSeconds", 999) == 100.0
    assert config.website_timeout("callBudgetSeconds", 999) == 200.0
    assert config.website_timeout("generationSeconds", 999) == 300.0
    assert config.website_timeout("not-a-website-kind", 999) == 999

    _apply(document(timeouts={"website": {"callSeconds": 111}}))
    assert config.WEBSITE_TIMEOUTS == {
        "callSeconds": 111.0,
        "callBudgetSeconds": 420.0,
        "generationSeconds": 7200.0,
    }
    _apply(document())
    assert config.WEBSITE_TIMEOUTS == {
        "callSeconds": 240.0,
        "callBudgetSeconds": 420.0,
        "generationSeconds": 7200.0,
    }
    assert config.mode_timeout("standard") == 300
    assert config.STANDARD_CHAIN_LABELS == ("own-qwen27",)


def test_endpoint_host_and_url_components_are_fixed():
    good = document(providers={"groq": {"base_url": "https://api.groq.com/openai/v1"}})
    assert controller.validate_document(good)["providers"]["groq"]["base_url"].endswith("/openai/v1")
    bad_urls = [
        "http://api.groq.com/openai/v1",
        "https://evil.example/openai/v1",
        "https://user@api.groq.com/openai/v1",
        "https://api.groq.com:443/openai/v1",
        "https://api.groq.com/openai/v1?key=secret",
        "https://api.groq.com/openai/../v1",
        "https://api.groq.com/openai/v1/chat/completions",
    ]
    for url in bad_urls:
        with pytest.raises(controller.ControllerConfigError):
            controller.validate_document(document(providers={"groq": {"base_url": url}}))
    with pytest.raises(controller.ControllerConfigError):
        controller.validate_document(document(providers={"cloudflare": {"base_url": "https://api.cloudflare.com/client/v4/accounts/123/ai/v1"}}))


def test_invalid_schema_limits_models_routes_and_provider_are_rejected():
    samples = [
        document(schema_version=2),
        document(models=[{"label": "x", "provider": "other", "model": "m", "enabled": True}]),
        document(models=[{"label": "x", "provider": "groq", "model": "a b", "enabled": True}]),
        document(models=[{"label": "x", "provider": "groq", "model": "m", "enabled": 1}]),
        document(routes={"not-a-route": ["gpt-oss-120b"]}),
        document(routes={"standard:single": []}),  # deliberately unsupported synthetic route
        document(limits={"groq": {"daily_requests": -1}}),
    ]
    for sample in samples:
        with pytest.raises(controller.ControllerConfigError):
            controller.validate_document(sample)
    too_many = document(models=[{"label": f"m{i}", "provider": "groq", "model": "x", "enabled": True} for i in range(101)])
    with pytest.raises(controller.ControllerConfigError):
        controller.validate_document(too_many)


def test_missing_and_invalid_files_keep_bundled_defaults(tmp_path):
    assert not config.CONTROLLER_CONFIG_ACTIVE
    result = controller.apply_files(str(tmp_path / "missing.json"), str(tmp_path / "pending.json"))
    assert result["source"] == "bundled"
    assert not config.CONTROLLER_CONFIG_ACTIVE
    (tmp_path / "invalid.json").write_text('{"schema_version":1,"python":"x"}', encoding="utf-8")
    result = controller.apply_files(str(tmp_path / "invalid.json"), None)
    assert result["source"] == "bundled"
    assert config.PLAN_PROBLEMS == [] and mode_plans.PLAN_PROBLEMS == []


def test_pending_valid_config_is_promoted_as_last_known_good_atomically(tmp_path):
    cache = tmp_path / "config.json"
    pending = tmp_path / "incoming.json"
    pending.write_text(json.dumps(document(quality={"research": False})), encoding="utf-8")
    expected_digest = hashlib.sha256(pending.read_bytes()).hexdigest()
    result = controller.apply_files(str(cache), str(pending))
    assert result == {"ok": True, "source": "remote", "active": True, "cached": True, "config_digest": expected_digest}
    assert cache.is_file() and not pending.exists()
    assert json.loads(cache.read_text(encoding="utf-8"))["quality"] == {"research": False}
    assert config.RESEARCH_ENABLED is False
    controller.restore_bundled_for_test()
    result = controller.apply_files(str(cache), None)
    assert result["source"] == "cache" and config.RESEARCH_ENABLED is False
    assert result["config_digest"] == expected_digest


def test_invalid_incoming_route_falls_back_to_cached_last_good(tmp_path):
    cache = tmp_path / "good.json"
    pending = tmp_path / "bad.json"
    good = document(quality={"audit": False})
    cache.write_text(json.dumps(good), encoding="utf-8")
    # The Standard route references this label, so disabling it must reject the incoming document.
    bad_models = [dict(row, extra=dict(row["extra"])) for row in BUNDLED_MODELS]
    next(row for row in bad_models if row["label"] == "gpt-oss-120b")["enabled"] = False
    bad = document(models=bad_models,
                   routes={"utility:quick": ["gpt-oss-120b"]}, quality={"research": False})
    pending.write_text(json.dumps(bad), encoding="utf-8")
    result = controller.apply_files(str(cache), str(pending))
    assert result["source"] == "cache"
    assert config.REMOTE_QUALITY == {"audit": False}
    assert config.STANDARD_CHAIN_LABELS == ("own-qwen27",)
    assert config.PLAN_PROBLEMS == [] and mode_plans.PLAN_PROBLEMS == []


def test_remote_route_and_quality_overrides_win_but_missing_fields_keep_phone_values():
    doc = document(
        routes={
            "utility:quick": ["gpt-oss-20b", "gemini-3.1-flash-lite", "nemotron-lightning", "gpt-oss-120b"],
            "mode:standard:architect": ["gemini-3.1-flash-lite", "gpt-oss-20b", "nemotron-lightning"],
        },
        quality={"truthLevel": "strict", "factCheck": "always", "builtInWebSearch": False,
                 "audit": False, "ground": True, "research": False, "review": False, "debate": False},
    )
    _apply(doc)
    assert config.STANDARD_CHAIN_LABELS == ("own-qwen27",)
    assert mode_plans.get("standard").spec("architect").label == "gemini-3.1-flash-lite"
    assert config.AUDIT_ENABLED is False and config.GROUND_ENABLED is True
    assert config.RESEARCH_ENABLED is False and config.REVIEW_ENABLED is False and config.DEBATE_ENABLED is False
    stale = {"truth": {"level": "creative", "check": "off"}, "reply": {"web": "on"}}
    assert chat_adapter._effective_truth_options(stale) == {"level": "strict", "check": "always"}
    assert chat_adapter._effective_web_search(stale) is False

    # An omitted controller field deliberately leaves the old device value as the fallback.
    _apply(document(quality={"audit": False}))
    assert chat_adapter._effective_truth_options(stale) == {"level": "creative", "check": "off"}
    assert chat_adapter._effective_web_search(stale) is True


def test_website_route_is_independent_from_coding_route():
    assert "feature:website" in controller.route_keys()
    _apply(document(routes={"feature:website": ["gemini-3.8-flash", "gpt-oss-20b", "nemotron-ultra"]}))
    assert config.WEBSITE_BUILDER.label == "gemini-3.8-flash"
    assert mode_plans.get("coding").spec("specialist").label == "glm-5.3-flash"

    _apply(document(routes={"mode:coding:specialist": ["gpt-oss-20b", "gemini-3.8-flash", "nemotron-ultra"]}))
    assert mode_plans.get("coding").spec("specialist").label == "gpt-oss-20b"
    assert config.WEBSITE_BUILDER.label == "glm-5.3-flash"


def test_website_team_routes_are_exact_enabled_rosters_with_legacy_bundled_defaults():
    assert controller.route_keys() >= {"feature:website", "feature:website2d", "feature:website3d"}
    legacy = document()
    legacy["models"] = [row for row in legacy["models"] if row["label"] != "nemotron-nano-omni"]
    checked = controller.validate_document(legacy)
    assert "feature:website2d" not in checked["routes"]
    assert "feature:website3d" not in checked["routes"]
    _apply(legacy)
    assert config.WEBSITE_TEAMS["3d"] == (
        "kimi-k3.1-pro", "laguna-xs-2.1", "glm-5.3-flash", "nemotron-ultra",
        "nemotron-super-vl", "nemotron-lightning", "nemotron-nano-omni",
    )
    assert "nemotron-nano-omni" not in config.REGISTRY

    # Dedicated rosters need exact cardinality, uniqueness and explicitly enabled registry rows;
    # unlike the legacy builder fallback they do not need generic provider coverage.
    same_provider_team = ["kimi-k3.1-pro", "laguna-xs-2.1", "glm-5.3-flash", "nv-nemotron-ultra"]
    valid = controller.validate_document(document(routes={"feature:website2d": same_provider_team}))
    assert valid["routes"]["feature:website2d"] == same_provider_team
    for route, roster in (
        ("feature:website2d", same_provider_team[:-1]),
        ("feature:website2d", [*same_provider_team[:3], same_provider_team[0]]),
        ("feature:website2d", [*same_provider_team[:3], "not-in-registry"]),
        ("feature:website3d", ["kimi-k3.1-pro"] * 7),
    ):
        with pytest.raises(controller.ControllerConfigError):
            controller.validate_document(document(routes={route: roster}))
    disabled_models = [dict(row, extra=dict(row["extra"])) for row in BUNDLED_MODELS]
    next(row for row in disabled_models if row["label"] == "glm-5.3-flash")["enabled"] = False
    with pytest.raises(controller.ControllerConfigError, match="existing enabled"):
        controller.validate_document(document(models=disabled_models,
                                              routes={"feature:website2d": same_provider_team}))

    aliases = [dict(row, extra=dict(row["extra"])) for row in BUNDLED_MODELS]
    first = next(row for row in aliases if row["label"] == "kimi-k3.1-pro")
    alias = next(row for row in aliases if row["label"] == "laguna-xs-2.1")
    alias.update(provider=first["provider"], model=first["model"])
    with pytest.raises(controller.ControllerConfigError, match="provider/model identities"):
        controller.validate_document(document(models=aliases,
                                              routes={"feature:website2d": same_provider_team}))


def test_website_team_overrides_apply_exactly_reset_and_fall_back_to_cached_lkg(tmp_path):
    default_2d = ("kimi-k3.1-pro", "laguna-xs-2.1", "glm-5.3-flash", "nemotron-ultra")
    default_3d = ("kimi-k3.1-pro", "laguna-xs-2.1", "glm-5.3-flash", "nemotron-ultra",
                 "nemotron-super-vl", "nemotron-lightning", "nemotron-nano-omni")
    assert config.WEBSITE_TEAMS == {"2d": default_2d, "3d": default_3d}
    custom_2d = ["kimi-k3.1-pro", "laguna-xs-2.1", "glm-5.3-flash", "nv-nemotron-ultra"]
    custom_3d = [*default_3d[:6], "nv-nemotron-super-vl"]
    custom_routes = {"feature:website2d": custom_2d, "feature:website3d": custom_3d}
    _apply(document(routes=custom_routes))
    assert config.WEBSITE_TEAMS == {"2d": tuple(custom_2d), "3d": tuple(custom_3d)}

    cache = tmp_path / "teams-lkg.json"
    pending = tmp_path / "teams-bad.json"
    good = document(routes=custom_routes)
    cache.write_text(json.dumps(good), encoding="utf-8")
    bad = document(routes={"feature:website2d": [*custom_2d[:3], custom_2d[0]]})
    pending.write_text(json.dumps(bad), encoding="utf-8")
    result = controller.apply_files(str(cache), str(pending))
    assert result["source"] == "cache"
    assert config.WEBSITE_TEAMS == {"2d": tuple(custom_2d), "3d": tuple(custom_3d)}
    _apply(document())
    assert config.WEBSITE_TEAMS == {"2d": default_2d, "3d": default_3d}


def _all_chain_labels():
    """Every label any runtime chain (config roles + mode plans) could call."""
    labels = set()
    specs = list(config.PANEL) + list(config.DEBATERS) + list(config.SPECIALISTS.values()) + [config.WEBSITE_BUILDER]
    for name in ("CLASSIFIER", "GUARD_LLM", "STRIPPER", "VERIFIER", "JUDGE", "SYNTHESIZER", "QUICK", "AUDITOR",
                 "MASTER_WRITER", "MASTER_AUDITOR", "ARCHITECT", "THEORIST", "EMPIRICIST", "SKEPTIC", "DEBATER",
                 "METHOD_REVIEWER", "EVIDENCE_REVIEWER", "REFINER"):
        specs.append(getattr(config, name))
    for plan in mode_plans.PLANS.values():
        specs.extend(plan.chains.values())
        specs.extend(plan.falsifiers)
    for spec in specs:
        labels.add(spec.label)
        labels.update(spec.fallbacks)
    labels.update(config.STANDARD_CHAIN_LABELS)
    return labels


def test_disabled_default_model_is_never_called_and_config_still_applies(tmp_path):
    pending = tmp_path / "config.json"
    models = [dict(row, extra=dict(row["extra"])) for row in BUNDLED_MODELS]
    next(row for row in models if row["label"] == "gpt-oss-120b")["enabled"] = False
    doc = document(models=models)
    pending.write_text(json.dumps(doc), encoding="utf-8")
    result = controller.apply_files(str(tmp_path / "cache.json"), str(pending))
    # Disabling must take effect (old behaviour rejected the doc and silently kept calling the model).
    assert result["source"] == "remote"
    assert "gpt-oss-120b" not in _all_chain_labels()
    assert config.STANDARD_CHAIN_LABELS == ("own-qwen27",)
    assert config.REGISTRY[config.STANDARD_CHAIN_LABELS[0]].provider == "qwen27"
    assert "gpt-oss-120b" in config.DISABLED_LABELS
    assert config.PLAN_PROBLEMS == [] and mode_plans.PLAN_PROBLEMS == []


def test_rev8_shape_disabling_gemini_models_with_routes_applies(tmp_path):
    """Live regression (rev 7/8): gemini-3.8-flash + gemma-4-31b-g disabled with explicit routes was rejected
    because legacy chains lost their only Gemini model; the phone kept rev 6 and the disabled model kept running."""
    models = [dict(row, extra=dict(row["extra"])) for row in BUNDLED_MODELS]
    off = {"gemini-3.8-flash", "gemma-4-31b-g"} & {row["label"] for row in models}
    assert off, "bundled registry changed: update this regression test"
    for row in models:
        if row["label"] in off:
            row["enabled"] = False
    routes = {"utility:quick": ["gpt-oss-120b", "gpt-oss-20b"]}
    path = tmp_path / "rev8.json"
    path.write_text(json.dumps(document(models=models, routes=routes)), encoding="utf-8")
    result = controller.apply_files(str(tmp_path / "cache.json"), str(path))
    assert result["source"] == "remote" and result["active"]
    assert not (off & _all_chain_labels())
    assert config.STANDARD_CHAIN_LABELS == ("own-qwen27",)
    assert config.PLAN_PROBLEMS == [] and mode_plans.PLAN_PROBLEMS == []


def test_llm_chat_skips_disabled_models_even_in_hard_coded_chains(monkeypatch):
    import llm
    config.DISABLED_LABELS = frozenset({"gpt-oss-20b"})
    spec = config.use("gpt-oss-20b", "factcheck", fallbacks=("gemini-3.1-flash-lite",))
    chain = llm._enabled_chain(spec)
    assert [c.label for c in chain] == ["gemini-3.1-flash-lite"]
    assert chain[0].role == "factcheck"
    # whole chain disabled -> enabled substitute, never the disabled model
    config.DISABLED_LABELS = frozenset({"gpt-oss-20b", "gemini-3.1-flash-lite"})
    config.DISABLED_SUBSTITUTES = {"groq": ["gpt-oss-120b"]}
    chain = llm._enabled_chain(spec)
    assert [c.label for c in chain] == ["gpt-oss-120b"]
    config.DISABLED_SUBSTITUTES = {}
    with pytest.raises(llm.LLMError):
        llm._enabled_chain(spec)


def test_replaced_then_deleted_model_is_not_union_restored(tmp_path):
    models = [dict(row, extra=dict(row["extra"])) for row in BUNDLED_MODELS if row["label"] != "safeguard-20b"]
    doc = document(models=models, routes={
        "utility:classifier": ["gemini-3.1-flash-lite", "gpt-oss-20b", "nemotron-lightning"]
    })
    path = tmp_path / "deleted.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    result = controller.apply_files(str(path))
    assert result["active"]
    assert "safeguard-20b" not in config.REGISTRY
    assert config.CLASSIFIER.label == "gemini-3.1-flash-lite"
    assert config.PLAN_PROBLEMS == [] and mode_plans.PLAN_PROBLEMS == []


def test_standard_agent_never_falls_back_to_another_model(monkeypatch):
    config.STANDARD_CHAIN_LABELS = ("groq-primary", "groq-backup")
    calls = []
    async def fake_one(messages, *, model_label, **kwargs):
        calls.append(model_label)
        if model_label == "groq-primary":
            raise standard_agent.StandardError("failed")
        return {"used": model_label}
    monkeypatch.setattr(standard_agent, "_answer_one", fake_one)
    with pytest.raises(standard_agent.StandardError, match="fallback band"):
        asyncio.run(standard_agent.answer([]))
    assert calls == ["groq-primary"]
def _apply(doc):
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        path = os.path.join(folder, "cfg.json")
        with open(path, "w", encoding="utf-8") as stream:
            json.dump(doc, stream)
        result = controller.apply_files(path)
        assert result["active"]

def test_shared_controller_fixture_parity():
    fixture = os.path.join(os.path.dirname(os.path.dirname(__file__)), "supabase", "functions", "_shared", "fixtures", "controller_config_cases.json")
    with open(fixture, encoding="utf-8") as stream:
        cases = json.load(stream)
    shape = next(case for case in cases if case["name"] == "revision-6-shape-anonymized")
    assert len(shape["config"]["models"]) == 34
    assert len(shape["config"]["routes"]) == 99
    for case in cases:
        try:
            controller.validate_document(case["config"])
            valid = True
        except controller.ControllerConfigError:
            valid = False
        assert valid is case["valid"], case["name"]
def test_standard_other_providers_flag_uses_whole_owner_ordered_quick_chain():
    routes = {"utility:quick": ["gemini-3.1-flash-lite", "gpt-oss-20b", "nemotron-lightning", "gpt-oss-120b"]}
    _apply(document(routes=routes))
    assert [item.label for item in config.chain_of(config.QUICK)] == routes["utility:quick"]
    assert config.STANDARD_CHAIN_LABELS == ("own-qwen27",) and config.STANDARD_OTHER_PROVIDERS is True
    _apply(document(routes=routes, quality={"standardOtherProviders": True}))
    assert config.STANDARD_OTHER_PROVIDERS is True
    assert config.STANDARD_CHAIN_LABELS == ("own-qwen27",)  # fixed app-owned primary, never a fallback
    with pytest.raises(controller.ControllerConfigError):
        controller.validate_document(document(quality={"standardOtherProviders": "yes"}))


def test_controller_website_default_and_reset_match_pwa_chain():
    from pathlib import Path
    pwa = Path(__file__).resolve().parents[1] / "controller" / "pwa" / "src"
    bundled = json.loads((pwa / "bundled.json").read_text())
    expected = json.loads((pwa / "default-routes.json").read_text())["feature:website"]
    assert list(controller.DEFAULT_WEBSITE_ROUTE) == expected
    doc = document(models=bundled["models"])
    _apply(doc)
    assert [item.label for item in config.chain_of(config.WEBSITE_BUILDER)] == expected
    selected = {**doc, "routes": {"feature:website": ["gemini-3.8-flash", "gpt-oss-20b", "nemotron-ultra"]}}
    _apply(selected)
    assert config.WEBSITE_BUILDER.label == "gemini-3.8-flash"
    _apply(doc)
    assert [item.label for item in config.chain_of(config.WEBSITE_BUILDER)] == expected


def _runtime_default_routes():
    """Return the exact route labels emitted by the Python registry/plans."""
    out = {}
    utilities = {
        "classifier": config.CLASSIFIER,
        "stripper": config.STRIPPER,
        "verifier": config.VERIFIER,
        "judge": config.JUDGE,
        "synthesizer": config.SYNTHESIZER,
        "quick": config.QUICK,
        "auditor": config.AUDITOR,
        "master_writer": config.MASTER_WRITER,
        "master_auditor": config.MASTER_AUDITOR,
        "guard_llm": config.GUARD_LLM,
    }
    for name, spec in utilities.items():
        out[f"utility:{name}"] = [item.label for item in config.chain_of(spec)]
    out["feature:website"] = [item.label for item in config.chain_of(config.WEBSITE_BUILDER)]
    out["feature:website2d"] = list(config.WEBSITE_TEAMS["2d"])
    out["feature:website3d"] = list(config.WEBSITE_TEAMS["3d"])
    for mode, plan in mode_plans.PLANS.items():
        for role, spec in plan.chains.items():
            out[f"mode:{mode}:{role}"] = [item.label for item in config.chain_of(spec)]
        for index, spec in enumerate(plan.falsifiers, 1):
            out[f"mode:{mode}:falsifier{index}"] = [item.label for item in config.chain_of(spec)]
    return out


def test_generated_controller_defaults_match_python_registry_and_runtime_routes():
    """The PWA/backend defaults must not advertise pre-swap aliases or stale chains."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    pwa = root / "controller" / "pwa" / "src"
    bundled = json.loads((pwa / "bundled.json").read_text(encoding="utf-8"))
    expected_models = [
        {"label": spec.label, "provider": spec.provider, "model": spec.model,
         "enabled": True, "extra": dict(spec.extra)}
        for label, spec in config.REGISTRY.items() if label not in config.OWN_QWEN_LABELS
    ]
    assert bundled["models"] == expected_models
    expected_routes = _runtime_default_routes()
    assert json.loads((root / "controller" / "default-routes.json").read_text(encoding="utf-8")) == expected_routes
    assert json.loads((pwa / "default-routes.json").read_text(encoding="utf-8")) == expected_routes
    assert "mistral-large-4" not in {row["label"] for row in bundled["models"]}
    assert "glm-5-3-flash" not in {row["label"] for row in bundled["models"]}
    assert "glm-5.3-flash" in {row["label"] for row in bundled["models"]}


def test_controller_sql_seed_and_glm_repair_migration_use_canonical_model_id():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    migration_dir = root / "supabase" / "migrations"
    seed_sql = (migration_dir / "20261125160020_controller_backend.sql").read_text(encoding="utf-8")
    match = re.search(r"\$controller_config\$(\{.*?\})\$controller_config\$::jsonb", seed_sql, re.S)
    assert match is not None
    seeded = json.loads(match.group(1))
    glm_rows = [row for row in seeded["models"] if row["label"].startswith("glm-")]
    assert glm_rows == [{
        "label": "glm-5.3-flash", "provider": "nvidia", "model": config.REGISTRY["glm-5.3-flash"].model,
        "enabled": True, "extra": {},
    }]

    repair_sql = (migration_dir / "20261202020000_controller_glm_53_flash_id.sql").read_text(encoding="utf-8")
    assert "v_revision <> 1" in repair_sql
    assert "v_actor_id is not null" in repair_sql
    assert "v_reason is distinct from 'Initial bundled controller defaults'" in repair_sql
    assert "z-ai/glm-5.3-flash" in repair_sql


def test_remote_alias_route_and_open_models_projection_are_exact_and_standard_has_no_fallback():
    """Controller-owned aliases/routes win over bundled model-swap defaults."""
    import open_models

    alias = "sir-local-qwen"
    remote_model = {
        "label": alias, "provider": "open_models_server", "model": "qwen3.8:27b",
        "enabled": True, "extra": {},
    }
    quick = [alias, "gpt-oss-120b", "nemotron-ultra", "gemini-3.8-flash"]
    doc = document(
        models=[*BUNDLED_MODELS, remote_model],
        routes={"utility:quick": quick, "feature:website": quick},
        quality={"standardOtherProviders": True},
        providers={"open_models_server": {"base_url": "http://127.0.0.1:11434/v1"}},
    )
    _apply(doc)
    assert [item.label for item in config.chain_of(config.QUICK)] == quick
    assert config.REGISTRY[alias].provider == "open_models_server"
    assert config.REGISTRY[alias].model == "qwen3.8:27b"
    assert [item.label for item in config.chain_of(config.WEBSITE_BUILDER)] == quick
    assert config.STANDARD_CHAIN_LABELS == ("own-qwen27",)
    assert config.STANDARD_NO_FALLBACK is True
    catalog_row = next(row for row in open_models.catalog()["models"] if row["id"] == alias)
    assert catalog_row["provider"] == "open_models_server"
    assert catalog_row["model"] == "qwen3.8:27b"
    selected = open_models._resolve(alias)
    assert selected.label == alias and selected.provider == "open_models_server"
    assert selected.model == "qwen3.8:27b" and selected.fallbacks == ()
