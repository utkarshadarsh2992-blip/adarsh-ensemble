import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NEWS_WORKFLOW = ROOT / ".github/workflows/news-backend.yml"
ANDROID_WORKFLOW = ROOT / ".github/workflows/android-apk.yml"
SECURITY_LEDGER = ROOT / "docs/SECURITY_AUDIT_FIXES.md"


def _deploy_job() -> str:
    source = NEWS_WORKFLOW.read_text(encoding="utf-8")
    match = re.search(r"(?ms)^  deploy:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", source)
    assert match is not None, "deployment job must remain present"
    return match.group(1)


def _step(job: str, name: str) -> str:
    steps = job.split("    steps:\n", 1)[1]
    for block in re.split(r"(?m)^      - name: ", steps)[1:]:
        if block.startswith(name + "\n"):
            return block.split("\n      - ", 1)[0]
    raise AssertionError(f"workflow step not found: {name}")


def test_audit_v2_supply_remote_deployment_is_main_only():
    job = _deploy_job()
    condition = re.search(r"(?m)^    if: (.+)$", job)
    assert condition is not None
    assert "github.event_name == 'workflow_dispatch'" in condition.group(1)
    assert "github.ref == 'refs/heads/main'" in condition.group(1)
    assert "inputs.deploy_functions || inputs.apply_migrations" in condition.group(1)
    assert "supabase db push --yes --remote=\"$SUPABASE_PROJECT_REF\"" in job
    assert "supabase functions deploy --yes --remote=\"$SUPABASE_PROJECT_REF\"" in job


def test_audit_v2_supply_access_token_is_not_job_wide_or_given_to_setup_action():
    job = _deploy_job()
    job_environment = job.split("    steps:\n", 1)[0]
    assert "SUPABASE_ACCESS_TOKEN" not in job_environment
    setup_cli = _step(job, "Set up Supabase CLI")
    assert "SUPABASE_ACCESS_TOKEN" not in setup_cli

    for step_name in (
        "Validate deployment credentials",
        "Show remote migration history",
        "Apply pending database migrations",
        "Deploy Edge Functions",
    ):
        assert "SUPABASE_ACCESS_TOKEN: ${{ secrets.SUPABASE_ACCESS_TOKEN }}" in _step(job, step_name)


def test_audit_v2_supply_signing_ledger_matches_fail_closed_ci_policy():
    ledger = SECURITY_LEDGER.read_text(encoding="utf-8")
    h1 = next(line for line in ledger.splitlines() if line.startswith("| H1 |"))
    assert "CI refuses to sign unless all four secrets exist" in h1
    assert "no unsigned or legacy-key fallback" in h1
    assert "otherwise it warns and keeps the legacy key" not in h1


def test_audit_v2_supply_android_signing_job_uses_release_approval_environment():
    source = ANDROID_WORKFLOW.read_text(encoding="utf-8")
    build = re.search(r"(?ms)^  build:\n(.*?)(?=^  [A-Za-z0-9_-]+:\n|\Z)", source)
    assert build is not None
    assert "environment: ${{ github.event_name == 'pull_request' && 'ci' || 'release' }}" in build.group(1)
    assert "if: github.event_name != 'pull_request'" in build.group(1)
    assert "environment: release" in source


def test_audit_v2_supply_deploy_requires_read_only_schema_preflight():
    job = _deploy_job()
    step_name = "Verify News schema compatibility without database writes"
    preflight = _step(job, step_name)
    assert "if: ${{ inputs.deploy_functions }}" in preflight
    assert "SUPABASE_ACCESS_TOKEN: ${{ secrets.SUPABASE_ACCESS_TOKEN }}" in preflight
    assert 'supabase db query --remote="$SUPABASE_PROJECT_REF" --read-only --file supabase/scripts/check_news_release_schema.sql' in preflight
    assert job.index(step_name) < job.index("- name: Deploy Edge Functions")
    assert job.index("- name: Apply pending database migrations") < job.index(step_name)
    assert "db push" not in preflight
    assert "migration repair" not in preflight


def test_audit_v2_supply_schema_preflight_is_select_only_and_fail_closed():
    source = (ROOT / "supabase/scripts/check_news_release_schema.sql").read_text(encoding="utf-8")
    sql = re.sub(r"--[^\n]*", "", source)
    assert not re.search(r"\b(create|alter|insert|update|delete|drop|truncate|grant|revoke)\b", re.sub(r"'(?:''|[^'])*'", "''", sql), re.I)
    for signature in (
        "public.claim_news_alert_with_cap(uuid,date,integer)",
        "public.list_news_alert_retries(integer)",
        "public.claim_news_groq_budget(uuid,date,integer,integer,integer)",
        "public.release_news_groq_budget(uuid)",
    ):
        assert signature in sql
    assert "to_regclass('public.news_groq_reservations')" in sql
    assert "relrowsecurity" in sql
    assert "has_table_privilege('service_role', 'public.seen_news', 'DELETE')" in sql
    assert "has_function_privilege('anon'" in sql
    assert "has_function_privilege('authenticated'" in sql
    assert "NEWS_SCHEMA_NOT_READY" in sql
    assert "::integer" in sql
