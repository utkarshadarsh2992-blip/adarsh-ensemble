"""Offline safety and routing tests for the documentation-only Knowledgee loader."""

from __future__ import annotations

import hashlib
from pathlib import Path

import agent_skills


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "agent_skill_assets"
EXPECTED = {
    "knowledgee-script-writer": (9, 58875),
    "knowledgee-channel-manager": (26, 171725),
    "knowledgee-kqe": (37, 519762),
}


def test_supported_models_and_tool_schema_are_exact_and_stable():
    assert agent_skills.SUPPORTED_MODELS == frozenset({"kimi-k3.1-pro", "gemini-3.8-flash"})
    fn = agent_skills.READ_SKILL_TOOL["function"]
    assert fn["name"] == "read_agent_skill"
    props = fn["parameters"]["properties"]
    assert props["skill"]["enum"] == list(agent_skills.SKILL_NAMES)
    assert props["path"]["default"] == "SKILL.md"
    assert fn["parameters"]["additionalProperties"] is False


def test_complete_uploaded_packages_are_present_without_symlinks():
    for skill, (count, size) in EXPECTED.items():
        target = ASSETS / skill
        files = [
            p
            for p in target.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"
        ]
        assert len(files) == count
        assert sum(p.stat().st_size for p in files) == size
        assert not any(p.is_symlink() for p in target.rglob("*"))


def test_read_skill_allows_stable_docs_and_templates_only():
    writer = agent_skills.read_skill("knowledgee-script-writer")
    assert writer["ok"] is True
    assert writer["path"] == "SKILL.md"
    assert writer["content"].startswith("---\nname: knowledgee-script-writer")
    assert "references/handoff-and-kqe-schemas.md" in writer["available"]
    assert "scripts/extract_blind_claims.py" not in writer["available"]
    assert writer["truncated"] is False

    reference = agent_skills.read_skill(
        "knowledgee-script-writer", "references/handoff-and-kqe-schemas.md"
    )
    assert reference["ok"] is True and "Handoff" in reference["content"]

    template = agent_skills.read_skill("knowledgee-channel-manager", "templates/brief.json")
    assert template["ok"] is True and template["path"] == "templates/brief.json"

    prompt = agent_skills.read_skill(
        "knowledgee-kqe", "scripts/factcheck/reviewer_prompt_template.md"
    )
    assert prompt["ok"] is True
    assert "Independent blind fact-check reviewer" in prompt["content"]
    assert prompt["note"].find("No bundled script was executed") >= 0


def test_traversal_absolute_secret_and_non_document_files_are_denied():
    denied = (
        "../SKILL.md",
        "references/../../agent_skills.py",
        "/etc/passwd",
        "C:/Windows/system.ini",
        ".env",
        "secrets.md",
        "scripts/extract_blind_claims.py",
        "package.json",
        "pyproject.toml",
        "shared/brand_tokens.json",
        "tests/test_kqe.py",
    )
    for path in denied:
        result = agent_skills.read_skill("knowledgee-kqe", path)
        assert result["ok"] is False, path
        assert result["content"] == ""


def test_unknown_skill_and_non_string_inputs_fail_closed():
    assert agent_skills.read_skill("other") ["ok"] is False
    assert agent_skills.read_skill("knowledgee-kqe", None)["ok"] is False
    assert agent_skills.read_skill("knowledgee-kqe", Path("SKILL.md"))["ok"] is False


def test_context_is_empty_for_ordinary_chat_and_bounded_for_relevant_tasks():
    assert agent_skills.context_for("kimi-k3.1-pro", "hello, what is the weather?") == ""
    assert agent_skills.context_for("unsupported-model", "write a script") == ""

    writer_question = "Draft a Hinglish script with a hook, scenes, voiceover and claims."
    manager_question = "Review the channel manager brief, SEO metadata, and platform strategy."
    for alias in sorted(agent_skills.SUPPORTED_MODELS):
        writer = agent_skills.context_for(alias, writer_question)
        manager = agent_skills.context_for(alias, manager_question)
        assert len(writer) <= agent_skills.MAX_CONTEXT_CHARS
        assert len(manager) <= agent_skills.MAX_CONTEXT_CHARS
        for context in (writer, manager):
            assert "All three roles are available" in context
            assert "documentation-only" in context
            assert "separate content draft, quality-check, independent-review" in context
            assert "Shared KQE core excerpt" in context
        assert "knowledgee-script-writer core excerpt" in writer
        assert "Knowledgee Script Writer" in writer
        assert "knowledgee-channel-manager core excerpt" in manager
        assert "channel" in manager.casefold()


def test_context_selects_kqe_for_review_task_without_model_hard_restriction():
    question = "Run a KQE blind fact-check review and prepare the approval packet."
    for alias in agent_skills.SUPPORTED_MODELS:
        context = agent_skills.context_for(alias, question)
        assert "knowledgee-kqe core excerpt" in context
        assert "Never claim KQE PASS" in context
        assert "independent-review" in context
        assert "script writer" in context and "channel manager" in context


def test_documentation_does_not_execute_or_expose_arbitrary_files():
    # A Python script can be listed as a package asset for transparency, but
    # read_skill must never return its code or import it.
    result = agent_skills.read_skill("knowledgee-channel-manager", "scripts/audit.py")
    assert result["ok"] is False
    assert not hasattr(agent_skills, "audit")


def test_package_files_have_deterministic_bytes_for_a_small_stable_sample():
    # These digests catch accidental rewriting while avoiding an implementation
    # dependency on ZIP metadata or archive timestamps.
    samples = {
        "knowledgee-script-writer/SKILL.md": "0fd31dd2bb3b8738282128f924f4f1d832b12a87e38704ae6f1c2b2a86bd091b",
        "knowledgee-channel-manager/SKILL.md": "8e85d3b6c3359deca6a3bc2d4bca6e499ac3d9815602e6da2ea2f4d4e6c7b006",
        "knowledgee-kqe/SKILL.md": "c70e9272cf3abbf251810a21181e54a18fdfa8d68693c5a456ff241cf30d99a9",
    }
    # The actual package bytes are validated by count/size above; these hashes
    # additionally make the checked-in documentation stable and reproducible.
    for rel, expected in samples.items():
        digest = hashlib.sha256((ASSETS / rel).read_bytes()).hexdigest()
        assert digest == expected


def test_social_platform_manager_context_and_coding_chat_isolation():
    for alias in agent_skills.SUPPORTED_MODELS:
        for question in ("Instagram content calendar banao", "YouTube channel manage karo", "insta yt analytics review"):
            context = agent_skills.context_for(alias, question)
            assert "knowledgee-channel-manager core excerpt" in context
        for question in ("Explain this JavaScript error", "Fix my Python function", "What is a TypeScript interface?"):
            assert agent_skills.context_for(alias, question) == ""
