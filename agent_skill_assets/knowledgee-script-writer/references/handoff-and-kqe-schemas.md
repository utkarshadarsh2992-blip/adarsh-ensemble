# Handoff & KQE JSON Schemas (`@Knowledgee_hubs` — Agent 2)

> **Single Source of Truth:** All canonical JSON schemas (`brief.json`, `script.json`, `claims_blind.json`, `factcheck_report.json`, `kqe_script_report.json`, `custom_checks.json`, and `mistake_log.json`) live in `knowledgee-kqe/references/handoff_schema.md`. Do not duplicate full field tables here; consult the central schema for exact keys and types.

## Agent 2 Writer-Specific Rules & Deltas

- **Input (`01_brief/brief.json`)**: Read `target_duration_sec`, `platform`, `topic`, `target_fps`, and `channel_rules` from the central brief contract before drafting.
- **Script (`02_script/script.json`)**:
  - `scenes[].voiceover`: May be empty (`n == 0` spoken words) for intentional silent visual reveal/breath beats; full-script total spoken words must still be `> 0`.
  - **Pacing (WPM)**: Natural target is `135–165 WPM`; per-beat `175–205 WPM` emits a warning (not a hard fail), while any single beat `> 205 WPM` or full-script average `> 175 WPM` hard-fails.
  - **Optional per-scene craft hints**: `sfx_cue` and `psychology_trigger` are optional per scene (recommended on hook/twist/payoff beats rather than forced on every scene).
  - **3-layer hook & resolution**: Scene 1 `on_screen_text` must be non-empty and distinct from spoken `voiceover`; `core_question_resolved: true` and `share_psychology_test` remain required for short-form.
- **Blind Fact-Check (`02_script/claims_blind.json` -> `02_script/factcheck_report.json`)**:
  - Run `extract_blind_claims.py` to generate `claims_blind.json` before independent verification.
  - `factcheck_report.json` must record `blind_payload_digest` (SHA-256 of `claims_blind.json`) so stale reports are rejected automatically if `claims_blind.json` changes.
- **Exit Codes**: `0 = PASS`, `1 = FAIL`, `2 = ESCALATED`, `3 = BLOCKED` (missing binary / operational error), `4 = PENDING_REVIEW` (`EXIT_REVIEW_REQUIRED`, repair budget unchanged).
- **Custom Rules & Mistake Log**: Managed exclusively via central `knowledgee-kqe/scripts/mistakes/mistake_logger.py` and `custom_rule_executor.py`. See `knowledgee-kqe/references/handoff_schema.md`.
