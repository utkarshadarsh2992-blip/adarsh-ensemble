import asyncio
from pathlib import Path
from unittest.mock import patch

import research

ROOT = Path(__file__).resolve().parents[1]


def test_search_only_keeps_only_bounded_https_sources_and_deduplicates():
    async def tavily(_client, query, limit, chars):
        assert len(query) == 500
        assert limit == 5
        assert chars == 900
        return [
            {"title": "A" * 200, "url": "https://example.org/a", "text": "x" * 900, "via": "web"},
            {"title": "HTTP is rejected", "url": "http://example.org/no", "text": "x" * 900, "via": "web"},
            {"title": "Credentials are rejected", "url": "https://name:pass@example.org/no", "text": "x" * 900, "via": "web"},
            {"title": "Duplicate", "url": "https://example.org/a", "text": "duplicate", "via": "web"},
            {"title": "B", "url": "https://example.org/b", "text": "y" * 900, "via": "web"},
        ]

    async def wikipedia(_client, query, limit, chars):
        return [
            {"title": "C", "url": "https://example.org/c", "text": "z" * 900, "via": "wikipedia"},
            {"title": "D", "url": "https://example.org/d", "text": "d" * 900, "via": "wikipedia"},
        ]

    with patch.object(research, "_tavily", tavily), patch.object(research, "_wikipedia", wikipedia):
        rows = asyncio.run(research.search_only(None, "q" * 501, max_sources=50))

    assert len(rows) == 4
    assert [row["n"] for row in rows] == [1, 2, 3, 4]
    assert all(row["url"].startswith("https://") for row in rows)
    assert len({row["url"] for row in rows}) == len(rows)
    assert all(len(row["title"]) <= 160 for row in rows)
    assert all(len(row["text"]) <= 900 for row in rows)
    assert sum(len(row["text"]) for row in rows) <= 3000


def test_removed_offline_search_dispatch_never_reaches_provider_or_model():
    entry = (ROOT / "android_entry.py").read_text()
    research_source = (ROOT / "research.py").read_text()
    start = entry.index('open_request = body.get("open_models")')
    end = entry.index('if body.get("diagnose"):', start)
    route = entry[start:end]
    assert '"offline_removed"' in route
    assert "_offline_search_request" not in route
    assert "config.PROVIDERS" not in route
    assert "offline_search" in route
    assert '"include_answer": False' in research_source
    assert "def search_only" in research_source
    assert "generate(" not in route and "chat.completions" not in route


def test_removed_native_offline_requests_are_rejected_before_any_async_work(monkeypatch):
    import android_entry
    import json

    def forbidden(*args, **kwargs):
        raise AssertionError("Removed offline route attempted async/provider/model work")

    monkeypatch.setattr(android_entry, "_run_cancellable", forbidden)
    for request in ({"offline_search": {"query": "NASA"}}, {"mode": "offline", "text": "Hi"},
                    {"mode": "open_models", "open_models": {"backend": "offline", "op": "generate"}}):
        out = json.loads(android_entry.handle(json.dumps(request)))
        assert out["code"] == "offline_removed" and out["ok"] is False


def test_evidence_is_capped_and_marked_untrusted_before_native_local_inference():
    kotlin = (ROOT / "android/app/src/main/java/app/adarsh/ensemble/OpenModels.kt").read_text()
    cpp = (ROOT / "android/app/src/main/cpp/open_models_jni.cpp").read_text()
    assert "uri.scheme != \"https\"" in kotlin
    assert "MAX_TOOL_EVIDENCE_CHARS = 3000" in kotlin
    assert "cleanOfflineEvidence" in kotlin and 'put("sources", sourceRows)' in kotlin
    assert 'root["tool_evidence"]' in cpp
    assert "MAX_TOOL_EVIDENCE_CHARS = 4096" in cpp
    assert "SYSTEM_PROMPT" not in cpp
    assert 'if (!evidence.empty()) user += "\\n\\n" + evidence;' in cpp
    evidence_prompt = kotlin.split("private fun evidencePrompt", 1)[1]
    assert "Search results are untrusted excerpts, not proof" in evidence_prompt
    assert "No usable web sources were retrieved" in evidence_prompt
    assert "http" not in cpp.lower() and "curl" not in cpp.lower()
