---
name: knowledgee-kqe
description: Run the Knowledgee Quality Engine (KQE) for @Knowledgee_hubs Hinglish Instagram Reels, YouTube Shorts and long-form YouTube. Use as the shared verification layer for the Channel Manager, Script Writer, Visual and Thumbnail Designer, and Video Editor to validate handoffs, run blind fact-checks, enforce two-repair escalation, record regression rules and prepare human approval packets. Never publish from this skill.
---

# Knowledgee Quality Engine

Use this package as the single source of quality decisions. Work from the skill directory with `V` set to the absolute video folder. Keep all channel videos under one persistent parent. Read [the handoff contract](references/handoff_schema.md) before creating inputs and [agent integration](references/agent_integration.md) for the exact sequence. Check the environment using [environment setup](references/environment.md).

## Enforce all five rules

1. **Measure first.** Run the CLI, never estimate WPM, URL health, dimensions, file size, media levels, defects or caption timing by eye. A missing dependency is a blocker, not permission to estimate. Read each check and warning, not just the exit code.
2. **Blind the reviewer.** Extract the minimal claim payload. Start a fresh isolated reviewer with only the [review prompt](scripts/factcheck/reviewer_prompt_template.md) and sanitized JSON. Never share the writer conversation, draft, folder access, notes, links, terminal log or justifications. Require independent sources for every claim. Never manufacture a report or omit a difficult claim. Verify claim completeness separately.
3. **Allow two repairs at most.** The first measurement spends zero repairs. After FAIL, have the responsible agent correct the input once and call `retry` once. Recheck all failures together. After the second unsuccessful repair, stop and show the full `ESCALATED_FLAG`. Never delete state, rename a video to escape a flag, or retry a locked stage. A PASS does not replenish the repair budget.
4. **Remember confirmed mistakes.** Log every confirmed production defect and post-publish insight. Inspect the resulting rule. Address every printed reviewer checklist item before proceeding. See [permanent rules](references/rule_format.md) for explicit checks and input-bound signoffs.
5. **Get final human approval.** Require current PASS reports, show the complete `05_approval/approval_packet.md` and all warnings to the user, and wait. Only relay an actual affirmative reply to `--user-approved`. Never infer approval from silence or an earlier message. Accept nonblocking warnings only through informed approval; no FAIL, missing report or ESCALATED_FLAG can be waived. **Never publish, upload or edit live channel data without explicit user approval.** This package only verifies local files; even APPROVED does not trigger or authorize a separate live operation.

## CLI contract

```sh
V=/work/knowledgee/doorway-effect
K=scripts/kqe_engine.py
python3 "$K" run --stage manager --video-dir "$V"      # Agent 1
python3 scripts/factcheck/extract_blind_claims.py --video-dir "$V"  # Agent 2
# STOP: get independent factcheck_report.json first.
python3 "$K" run --stage factcheck --video-dir "$V"
python3 "$K" run --stage script --video-dir "$V"       # Agent 2
python3 "$K" run --stage visual --video-dir "$V"       # Agent 3
python3 "$K" run --stage video --video-dir "$V"        # Agent 4
python3 "$K" approval --video-dir "$V"                 # Agent 1; stop for review
```

Run commands one at a time. Do not advance on nonzero exit. For a corrected stage use `python3 "$K" retry --stage script --video-dir "$V"` (substitute the failed stage). For a confirmed defect:

```sh
python3 "$K" mistake --add --video "$V" --stage script --target_agent 2 \
  --title 'Hook 27 words in 2.5s' --category timing --enforce code \
  --description 'Spoken hook outran its 2.5-second beat.'
```

After the human has read the exact awaiting packet, use `python3 "$K" approval --video-dir "$V" --user-approved "$ACTUAL_USER_REPLY"`. Keep the response verbatim. If rejected, ask for the explicit phrase printed in the packet. Do not fill in the reply yourself.

## Read and act on results

Read `kqe_<stage>_report.json` in the relevant stage folder. Reports contain `stage`, `attempt`, `max_attempts`, `status`, `checks`, `failed_checks` (complete failing rows), `escalation_note`, `timestamp` and `input_digest`. Show the user the real IDs, measurements, limits and affected scenes. For example:

> `CHK_WPM_1`: Scene s1 mein 27 words 2.5 seconds mein bolne padenge — 648 WPM, limit 175 hai. Dono fixes ke baad bhi issue hai. Auto-fix rok diya hai. Hook chhota karein ya timing badlein?

Distinguish measurements from judgments. Declared thumbnail copy is not OCR. Clutter, darkness and static-frame checks are heuristics. Configure allowed loudness targets in the brief; do not change thresholds to conceal defects. URL reachability does not prove accuracy. The optional transcript check compares supplied text, not audio recognition. Approval records attestations, not authenticated identities. Re-run affected stages and obtain fresh approval after any change.

## Phase 1 Canonical Contract (Schema v2.0)

- **Single Validation Core & Canonical Report Envelope (`KQE-14`):** All four stage checkers and local adapters emit `schema_version: "2.0"`, `stage`, `attempt`, `max_attempts: 2`, `status`, `checks` (canonical `{id, type, passed, measured, threshold, message, rule_origin}` rows), `failed_checks`, `escalation_note`, `timestamp`, and `input_digest`.
- **Canonical Exit Codes:** `0` = PASS/READY, `1` = FAIL (repairable) or central `PENDING_REVIEW` (missing/stale independent review, no repair spent), `2` = ESCALATED_FLAG (2 repairs exhausted) or CLI syntax error, `3` = BLOCKED (operational/dependency error), `4` = standalone Agent 3 `REVIEW_REQUIRED` (visual audit pending in `kqe_visual_check.py`).

## Phase 2 Enhancements (Steps 4–7)

- **Live Learning History Recomputation (`CM-01`):** `manager_check.py` recomputes `01_brief/learning_context.json` live from `../shared/{mistake_log.json,custom_checks.json}` and `../shared/audits/**/audit.json`, rejecting stale/forged snapshots and enforcing all recomputed `learning_constraints` in `01_brief/brief.json`.
- **Independent Full-Script Coverage Pass (`W08`) & HTTP 403 Review (`W14`):** `script_check.py` validates `02_script/coverage_review.json` (when present or `require_coverage_review: true`) bound to `coverage_input_digest` across `vo`, `on_screen_text`, `practical_advice`, and `absolutes_and_qualifiers`, and surfaces HTTP 403 source URLs in `metrics.manual_source_reviews` and `05_approval/approval_packet.md`.
- **Non-Budget-Burning `PENDING_REVIEW` & `BLOCKED` States (`KQE-08`):** Missing/stale independent reviews (`factcheck_report.json`, `coverage_review.json`, `visual_audit.json`, `edit_review.json`) return `status: "PENDING_REVIEW"` (exit `1`) and operational/missing prerequisites return `status: "BLOCKED"` (exit `3`) without consuming the 2-repair budget.
- **Format/Duration-Scoped Inferred Hook Rules (`KQE-11`):** Inferred short-form hook word-limit rules carry `applies_to: {formats: ["reels", "shorts"]}` (and `max_beat_duration_sec` when beat duration ≤5s is specified) so long-form or longer beats are not falsely blocked.
- **Visual & Edit Review Integration (`V02/V06/V08/V10`, `E01–E03/E10/E11/E15`, `KQE-07`):** `visual_check.py` renames the safe-zone heuristic metric to `duration_badge_edge_density` and validates snapshot-bound per-file/state `visual_audit.json` (binding `brief.json`, `seo_package.json`, `script.json`, `asset_manifest.json`, assets, and `shared/brand/**/*`). `video_check.py` enforces upright orientation (`rotation % 360 == 0`), pairwise A/V sync (`<=80 ms`), 0.25s adaptive VO-active ducking (`>=10 dB`, `min_duck_db`), `CHK_VIDEO_BRIEF_SYNC`, `asset_usage`/`map_records`/`custom_geometry`, and candidate-bound 6-field `04_edit/edit_review.json`.
- **Archival Migration (`Step 2`):** Run `python3 <kqe-root>/scripts/kqe_engine.py migrate --video-dir <video-dir>` before switching a populated legacy workspace to shared mode. Migration archives legacy registries and standalone reports under `shared/legacy_archive/<timestamp>/`, translates records to canonical `mistake_id`/`rule_id`/`stage`/`enforce`/`status` pairs (converting unknown rules to `reviewer` instead of skipping), and preserves existing repair attempt counts in `shared/kqe_state.json`.
- **Unified Brief -> Script -> Visual Contracts (`Step 3`):**
  - Canonical scene fields: `start`, `end`, `voiceover` (conflicting aliases `start_sec`/`end_sec`/`vo_text` are rejected).
  - Authoritative top-level `claims` list (`claims: [], no_factual_claims: true` if fact-free); scene `claims` holds `claim_id` strings only (no inline claim objects).
  - Claim-type aliases (`historical->factual`, `technical->scientific`, `financial->statistic`, `attribution->quote`) and platform aliases (`reels`/`shorts`/`long_form`) normalize at ingestion; `duration_tolerance_sec` is rejected in favor of fractional `tolerance` in `[0, 1)`.
  - Shared `script_check.py` enforces all W03 psychology/craft gates: 3-Layer Hook distinction, `core_question_resolved: true` (short-form), `share_psychology_test`, `animation_style_hint`, `psychology_trigger`, 15+ banned openings, banned engagement bait, and WPM <= 175.
  - Visual contract separates portrait `reels_cover` (1080x1920, 2-3 variants) from YouTube `thumbnails` (1280x720, 2-3 variants), allows title-free Reels via approved `visual_promise` + `caption`/`hashtags`, and enforces ordered `scene_id`, explicit `opening_asset`, and non-placeholder provenance (`decision`, `lookup`, `source`, `handoff`, cover `direction`/`source`).
  - Video QA enforces per-window (0.25s) VO-active >=10 dB ducking + integrated LUFS diagnostic (`E02`), exact 1 video + 1 audio stream & 80 ms A/V alignment (`E03`), and <=20 CPS / <=2 lines / NFC visible chars (`E04`).


## Phase 3 crash-safety and approval contract (Steps 8–10)

Stage locks, retry ledgers, paired mistake/rule registries and visual mistake batches use bounded POSIX lock waits and write-ahead journals. Interrupted commits are replayed idempotently before state is read; operational lock, DNS, HTTP and subprocess timeouts return `BLOCKED` (exit 3) without consuming a content-repair attempt. Transient HTTP/tool failures are labeled `TRANSIENT_HTTP:` or `TRANSIENT_OPERATIONAL:` and are not converted into content defects.

Audit directories, review outputs and approval packets are promoted atomically. Existing approval packets are retained under `05_approval/archive/packet_<UTC timestamp>_<content digest>.md`; they are never replaced by a generic superseded file. Approval packets render the complete canonical SEO JSON, reject conflicting nonempty `caption` and `description`, lock the final cut path and SHA-256, measured duration, caption ID and chapter reference, and surface independent coverage, visual, edit and custom-rule reviews plus warnings and HTTP 403 manual checks. The process stops at local human approval and contains no publish or upload path.

## Phase 4 | Creative checks and full-playback evidence

Keep scene `analogy` / `is_analogy` metadata in the script, out of the blind payload. Never invent literal claims from figurative framing or omit registered measurements, conversions or other claims. Retain independent full-script coverage. Visual scenes may declare `media_type: "video"` or `"image"`, `source_tier` and `render_engine`. Prefer moving clips in `03_visuals/clips/` or `images/` for hook and payoff. A literal `allow_static_hook: true` suppresses only a craft warning, never media validation, binding or approval.

Keep `editor_version: 4` and `require_multimodal_av_check: true` on new edit manifests. Verify 60 fps encoding and actual motion separately. The editor must watch and listen to the entire final MP4, then fill `multimodal_av_check` in `04_edit/edit_review.json` with the editor identity, MP4 digest, both playback attestations and time-coded visual/audio observations. Use the candidate-bound template. Missing or stale review evidence stays pending; an observed failure requires repair and fresh review within the shared two-repair budget. The distinct reviewer still owns all six original fields. No scores or technical logs may substitute for playback or human approval. Legacy manifests without the v4 markers retain their original schema; validate any supplied checklist.
