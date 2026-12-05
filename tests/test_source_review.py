from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

import source_review



def _configure(tmp_path: Path, rows: list[dict]) -> None:
    source_review.configure(str(tmp_path))
    path = tmp_path / "engine" / "app-source-reference.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": 1, "readOnly": True, "files": rows}), encoding="utf-8")


def _row(path: str, content: str) -> dict:
    return {"path": path, "content": content}


def run(coro):
    return asyncio.run(coro)


def test_fixed_index_path_safety_and_redaction(tmp_path):
    _configure(tmp_path, [_row("chat_adapter.py", 'Bearer SUPER_SECRET_TOKEN\nAPI_KEY = "TOP_SECRET"\npin: 123456\nneedle = "safe"')])
    result = run(source_review.handle({"op": "sources", "query": "needle"}))
    assert result["status"] == "found"
    dumped = json.dumps(result)
    for secret in ("SUPER_SECRET_TOKEN", "TOP_SECRET", "123456"):
        assert secret not in dumped

    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"files": [_row("x.py", "PRIVATE_SENTINEL")]}), encoding="utf-8")
    index = tmp_path / "engine" / "app-source-reference.json"
    index.unlink()
    index.symlink_to(outside)
    unavailable = run(source_review.handle({"op": "status"}))
    assert unavailable["status"] == "unavailable"
    assert "PRIVATE_SENTINEL" not in json.dumps(unavailable)


def test_runtime_redaction_catches_short_provider_and_env_fixture_values_without_hiding_structure(tmp_path):
    _configure(tmp_path, [_row(
        "config.py",
        "provider = 'gsk_test_123456'\n"
        "setenv('GROQ_API_KEY', 'arbitrary-fixture-secret')\n"
        "os.environ[\"OTHER_API_KEY\"] = \"another-fixture-secret\"\n"
        "runtime_key = os.getenv('GROQ_API_KEY')\n"
        "needle = 'safe source'",
    )])
    index, error = source_review._load_index()
    assert error == ""
    content = index["files"][0]["content"]
    for value in ("gsk_test_123456", "arbitrary-fixture-secret", "another-fixture-secret"):
        assert value not in content
    assert "GROQ_API_KEY" in content and "OTHER_API_KEY" in content
    assert "os.getenv('GROQ_API_KEY')" in content
    assert "safe source" in content


def test_invalid_relative_paths_are_rejected(tmp_path):
    _configure(tmp_path, [_row("../escape.py", "PRIVATE_SENTINEL")])
    result = run(source_review.handle({"op": "status"}))
    assert result["status"] == "unavailable"
    assert "PRIVATE_SENTINEL" not in json.dumps(result)


def test_grounded_findings_require_exact_chunk_file_line_and_evidence(tmp_path):
    _configure(tmp_path, [_row("chat_adapter.py", "first = 1\nunsafe = True\nthird = 3")])
    chunk = source_review._chunks(source_review._load_index()[0])[0]
    raw = {"findings": [
        {"severity": "high", "confidence": 0.9, "file": "chat_adapter.py", "line": 2,
         "evidence": "unsafe = True", "proposal": "Add a guarded path."},
        {"severity": "critical", "confidence": 1, "file": "other.py", "line": 2,
         "evidence": "unsafe = True", "proposal": "Must not survive."},
        {"severity": "high", "confidence": 1, "file": "chat_adapter.py", "line": 1,
         "evidence": "unsafe = True", "proposal": "Wrong cited line."},
        {"severity": "high", "confidence": 1, "file": "chat_adapter.py", "line": 2,
         "evidence": "hallucinated source", "proposal": "Must be rejected."},
    ]}
    findings = source_review._ground_findings(raw, "own-qwen27", chunk)
    assert len(findings) == 1
    assert findings[0]["file"] == "chat_adapter.py"
    assert findings[0]["line"] == 2
    assert findings[0]["modelProposed"] is True
    assert findings[0]["untested"] is True


def test_run_is_one_chunk_per_call_resumable_and_idempotent(tmp_path, monkeypatch):
    _configure(tmp_path, [
        _row("a.py", "a = 1\nneedle_a = True"),
        _row("b.py", "b = 2\nneedle_b = True"),
    ])
    calls = []

    async def fake_review(alias, provider, query, chunk):
        calls.append((alias, chunk["path"]))
        return ([{"severity": "low", "confidence": 0.8, "file": chunk["path"], "line": chunk["start"],
                  "evidence": chunk["content"].splitlines()[0], "proposal": "Verify this path."}], "")

    monkeypatch.setattr(source_review, "_review_model", fake_review)
    first = run(source_review.handle({"op": "run", "query": "find grounded bugs"}))
    assert first["ok"] is True
    assert first["reviewed"] == 1
    assert first["total"] == 2
    assert len(calls) == 2  # both owner Qwens, same first chunk

    second = run(source_review.handle({"op": "run", "query": "find grounded bugs"}))
    assert second["reviewed"] == 2
    assert len(calls) == 4  # exactly one additional chunk, independently reviewed

    complete = run(source_review.handle({"op": "status"}))
    assert complete["auditComplete"] is True
    before = len(calls)
    again = run(source_review.handle({"op": "run", "query": "find grounded bugs"}))
    assert again["status"] == "complete"
    assert len(calls) == before  # idempotent for the snapshot

    results = json.loads((tmp_path / "source-review-results.json").read_text(encoding="utf-8"))
    assert len(results["findings"]) == 4
    assert all(item["untested"] and item["modelProposed"] for item in results["findings"])


def test_cancel_propagates_and_does_not_claim_complete(tmp_path, monkeypatch):
    _configure(tmp_path, [_row("a.py", "needle = True")])

    async def cancelled(*args):
        raise asyncio.CancelledError()

    monkeypatch.setattr(source_review, "_review_model", cancelled)
    with pytest.raises(asyncio.CancelledError):
        run(source_review.handle({"op": "run", "query": "review code"}))
    status = run(source_review.handle({"op": "status"}))
    assert status["status"] == "partial"
    assert status["auditComplete"] is False
    assert "cancelled" in status["error"].lower()


def test_full_review_builder_includes_implementation_and_tests_but_not_runtime(tmp_path):
    import importlib.util

    script = Path(__file__).resolve().parents[1] / "scripts" / "build_offline_reference.py"
    spec = importlib.util.spec_from_file_location("review_builder", script)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    for path, text in {
        "config.py": "REGISTRY = {}",
        "controller_config.py": "def apply_files(): pass",
        "main.py": "print('engine')",
        "tests/test_review.py": "assert True",
        "android/app/src/main/java/app/adarsh/ensemble/SecureKeys.kt": "class SecureKeys",
        ".env": "SECRET_ENV_SENTINEL",
        "runtime/cache.py": "RUNTIME_SENTINEL",
    }.items():
        target = tmp_path / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    index = module.build_review_index(tmp_path)
    paths = {row["path"] for row in index["files"]}
    assert {"config.py", "controller_config.py", "main.py", "tests/test_review.py",
            "android/app/src/main/java/app/adarsh/ensemble/SecureKeys.kt"} <= paths
    assert ".env" not in paths
    assert "runtime/cache.py" not in paths
    assert index["coverage"]["kind"] == "full-safe-tracked-source"


def test_adapter_source_review_dispatch(monkeypatch):
    import chat_adapter

    async def fake(request):
        assert request == {"op": "status"}
        return {"ok": True, "status": "ready"}

    monkeypatch.setattr(chat_adapter.source_review, "handle", fake)
    result = run(chat_adapter.handle({"source_review": {"op": "status"}}))
    assert result == {"ok": True, "status": "ready"}


def test_malformed_model_response_is_rejected_not_treated_as_empty_findings(monkeypatch):
    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    async def fake_chat(*args, **kwargs):
        return "The source looks fine, but this is not JSON."

    class FakeSpec:
        label = "own-qwen27"
        provider = "qwen27"

    import llm

    monkeypatch.setattr(source_review, "_model_spec", lambda alias, provider: FakeSpec())
    monkeypatch.setattr(llm, "make_client", lambda: FakeClient())
    monkeypatch.setattr(llm, "chat_single", fake_chat)
    chunk = {"path": "main.py", "start": 1, "end": 1, "content": "value = 1"}

    findings, failure = run(source_review._review_model("own-qwen27", "qwen27", "review app source", chunk))
    assert findings == []
    assert failure == "invalid review response JSON"
    assert source_review._parse_model_json("not JSON") is None
    assert source_review._parse_model_json('{"findings": []}') == []


def test_source_review_answer_is_not_clipped_at_5000_characters(tmp_path, monkeypatch):
    _configure(tmp_path, [_row("main.py", "needle = True")])

    class FakeSpec:
        label = "own-qwen27"
        provider = "qwen27"

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    answer = "Detailed grounded answer. " * 249 + "Final sentence."

    async def fake_chat(*args, **kwargs):
        return answer

    import llm
    monkeypatch.setattr(llm, "make_client", lambda: FakeClient())
    monkeypatch.setattr(llm, "chat_single", fake_chat)
    result = run(source_review.answer_question("needle", FakeSpec()))
    assert result["text"] == answer


def test_pathological_long_line_has_unique_complete_chunks_and_real_ranges(tmp_path):
    long_line = "x" * (source_review.MAX_CHUNK_CHARS * 2 + 17)
    _configure(tmp_path, [_row("long.py", long_line)])
    index, error = source_review._load_index()
    assert error == ""
    chunks = source_review._chunks(index)

    assert len(chunks) == 3
    assert len({chunk["id"] for chunk in chunks}) == len(chunks)
    assert all(chunk["start"] == chunk["end"] == 1 for chunk in chunks)
    assert "1-0" not in " ".join(chunk["id"] for chunk in chunks)
    assert "".join(chunk["content"] for chunk in chunks) == long_line
    assert all(len(chunk["content"]) <= source_review.MAX_CHUNK_CHARS for chunk in chunks)


def test_status_exposes_bounded_findings_report_and_failure_count(tmp_path):
    _configure(tmp_path, [_row("main.py", "value = 1")])
    index, error = source_review._load_index()
    assert error == ""
    findings = [
        {"file": "main.py", "line": 1, "evidence": f"value = {i}", "model": "own-qwen27"}
        for i in range(source_review.MAX_STATUS_FINDINGS + 5)
    ]
    source_review._save_results({"version": 1, "snapshot": index["snapshot"],
                                "findings": findings, "failures": [{"error": "bad response"}]})

    status = run(source_review.handle({"op": "status"}))
    assert status["findings"] == source_review.MAX_STATUS_FINDINGS + 5
    assert status["failures"] == 1
    assert status["failuresCount"] == 1
    assert isinstance(status["reports"], list)
    assert len(status["reports"]) == source_review.MAX_STATUS_FINDINGS
    assert status["findingsList"] == status["reports"]
    assert all({"file", "line", "evidence", "model"} <= set(row) for row in status["reports"])


def test_code_question_requires_app_scope_or_known_app_file():
    assert not source_review.is_code_question("How do I fix a Python bug?")
    assert not source_review.is_code_question("Write a JavaScript function for a public website")
    assert source_review.is_code_question("Review the bug in chat_adapter.py")
    assert source_review.is_code_question("Please debug our app source")
    assert not source_review.is_code_question("What is Python?")
    assert not source_review.is_code_question("Find the source for latest news")
    assert source_review.is_code_question("Adarsh app ka code padho")
    assert source_review.is_code_question("Review the bug in Engine.kt")
