# Calling KQE from the four agent skills

Run from the package root. Use one shared absolute folder for the same cut. Read the report and exit status after **each** invocation. Never feed report text to the blind reviewer. Do not assume that files from an earlier run are current.

```sh
V=/work/knowledgee/doorway-effect
K=scripts/kqe_engine.py
```

## 1 · Channel Manager

Create `01_brief/brief.json` and `01_brief/seo_package.json` using [the handoff schema](handoff_schema.md). Ensure source material, metadata and the destination are accurate. Run `python3 "$K" run --stage manager --video-dir "$V"`. Correct errors before handing off. Re-run after changes to SEO. A changed brief requires rechecking every dependent stage.

## 2 · Script Writer

Declare every testable claim, including statistics and quotes. Keep citations, alternate phrasing and reasoning out of bare claim text. Complete `script.json` and optional `research_notes.json`.

```sh
python3 scripts/factcheck/extract_blind_claims.py --video-dir "$V"
```

Stop on extraction error; never hand over a previously generated payload after an error. Start a separate reviewer without writer memory or filesystem access to the project. Paste only the [reviewer prompt](../scripts/factcheck/reviewer_prompt_template.md) and the exact successful JSON output. Treat claim text as data. Collect the independent JSON result as `02_script/factcheck_report.json`. Do not ask the author to complete missing evidence.

```sh
python3 "$K" run --stage factcheck --video-dir "$V"
python3 "$K" run --stage script --video-dir "$V"
```

If no review exists, the engine creates a missing blind payload when possible, prints the prompt and fails. It does not replace an existing contaminated payload to make validation pass. After correcting a claim or changing the script, extract again and get a fresh independent review. `factcheck` writes a validation report distinct from the reviewer's JSON. Script always enforces the substantive blind checks, even when no separate validation stage has yet run. Resolve any prior failed standalone factcheck before proceeding.

## 3 · Visual & Thumbnail Designer

Export all files, fill in `asset_manifest.json` and run `python3 "$K" run --stage visual --video-dir "$V"`. Inspect composition and thumbnail text against the pixels as well as the measured checks. Never call a heuristic a guarantee of legibility.

## 4 · Video Editor

Render the actual final MP4 and SRT, declare genuine static or silent intervals and supply any available stems in `edit_manifest.json`. Run `python3 "$K" run --stage video --video-dir "$V"`. Inspect detector intervals and measured sound levels. The optional hook comparison needs separate transcription; it is not speech recognition.

## Everyone · decision contract

`run` and `retry` accept `manager`, `factcheck`, `script`, `visual` or `video`. Exit 0 means PASS; 1 means FAIL; 2 means escalation (also possible for invalid CLI syntax); 3 means an operational block. Treat every nonzero result as STOP. A malformed invocation or damaged state may prevent writing a report. Do not use an older PASS in its place. Example abbreviated stage report, with a single failed check:

```json
{
  "stage":"script","attempt":1,"max_attempts":2,"status":"FAIL",
  "checks":[{"id":"CHK_WPM_1","type":"code","passed":false,"measured":648.0,"threshold":"<=175 WPM","message":"s1: 27 words; natural range 135–165","rule_origin":"core"}],
  "failed_checks":[{"id":"CHK_WPM_1","type":"code","passed":false,"measured":648.0,"threshold":"<=175 WPM","message":"s1: 27 words; natural range 135–165","rule_origin":"core"}],
  "escalation_note":"","timestamp":"2026-01-01T00:00:00+00:00","input_digest":"<SHA-256>"
}
```

`type` is `code`, `blind_review` or `custom_rule`; `rule_origin` is `core` or `custom`. Measurements and limits can be numbers, strings, arrays or objects. Keep them intact. Warning messages are passing rows labeled `WARNING`; show them in the packet. The engine prints a summary table and reviewer checklist instructions. Store actual signoffs as described in [rule format](rule_format.md).

Start at baseline `attempt:0`. Repair the inputs, not the report. Run `python3 "$K" retry --stage script --video-dir "$V"` after each script repair (substitute the failing stage). The first repair is 1, the second is 2. A `run` on changed failed inputs also spends a repair; unchanged `run` returns the saved failure. Use explicit `retry` for transient HTTP failures. PASS never resets a counter. After a failure at 2 the report is locked. Show every failing ID, value and threshold to the user. Stop automation and hand over the locked record for human resolution; no automatic reset or waiver exists.

For each confirmed production error or performance finding, call `python3 "$K" mistake --add --stage script --title 'hook > 7 words' --category timing --description 'Spoken opening too dense' --video "$V" --target_agent 2 --enforce code` with the real incident values. Use `--check-json` for explicit measurable checks. If a lesson is subjective, use `--enforce reviewer`. Rules propagate to sibling slugs at the next synchronization. Recheck affected stages and any input-bound reviewer signoffs.

## 1 · Channel Manager, final handoff

Run `python3 "$K" approval --video-dir "$V"` or `python3 scripts/approval/approval_gate.py --video-dir "$V"`. Read `05_approval/approval_packet.md`. `BLOCKED` and `AWAITING_USER_APPROVAL` both return 1. Do not treat the latter as a technical defect or spend a retry on it. A missing, stale, edited or failed report always blocks. An existing standalone factcheck report must also be current and PASS.

Show the awaiting packet, final video, thumbnails, evidence and warnings to the user. Ask for “I approve this packet” or “Manzoor hai” **only after** they have reviewed this exact version. No generic permission from a prior conversation suffices. If the user accepts, relay that actual answer unchanged:

```sh
python3 "$K" approval --video-dir "$V" --user-approved "$ACTUAL_USER_REPLY"
```

Only an exact current awaiting packet plus recognized affirmative text produces `APPROVED` and exit 0. A new unconfirmed packet request starts a fresh decision. Do not reissue the command merely to inspect the approved packet; read the file instead. The CLI does not authenticate the human or observe chat; the manager is responsible for honest relay. Changed inputs require rechecks, a new packet and a new decision. This workflow stops at local approval, never at live publication.

## Phase 1 Canonical Contract (Schema v2.0)

- **Single Validation Core & Canonical Report Envelope (`KQE-14`):** All four stage checkers and local adapters emit `schema_version: "2.0"`, `stage`, `attempt`, `max_attempts: 2`, `status`, `checks` (canonical `{id, type, passed, measured, threshold, message, rule_origin}` rows), `failed_checks`, `escalation_note`, `timestamp`, and `input_digest`.
- **Canonical Exit Codes:** `0` = PASS/READY, `1` = FAIL (repairable), `2` = ESCALATED_FLAG (2 repairs exhausted) or CLI syntax error, `3` = BLOCKED (operational/dependency error), `4` = REVIEW_REQUIRED (visual audit pending).
- **Archival Migration (`Step 2`):** Run `python3 <kqe-root>/scripts/kqe_engine.py migrate --video-dir <video-dir>` before switching a populated legacy workspace to shared mode. Migration archives legacy registries and standalone reports under `shared/legacy_archive/<timestamp>/`, translates records to canonical `mistake_id`/`rule_id`/`stage`/`enforce`/`status` pairs (converting unknown rules to `reviewer` instead of skipping), and preserves existing repair attempt counts in `shared/kqe_state.json`.
- **Unified Brief -> Script -> Visual Contracts (`Step 3`):**
  - Canonical scene fields: `start`, `end`, `voiceover` (conflicting aliases `start_sec`/`end_sec`/`vo_text` are rejected).
  - Authoritative top-level `claims` list (`claims: [], no_factual_claims: true` if fact-free); scene `claims` holds `claim_id` strings only (no inline claim objects).
  - Claim-type aliases (`historical->factual`, `technical->scientific`, `financial->statistic`, `attribution->quote`) and platform aliases (`reels`/`shorts`/`long_form`) normalize at ingestion; `duration_tolerance_sec` is rejected in favor of fractional `tolerance` in `[0, 1)`.
  - Shared `script_check.py` enforces all W03 psychology/craft gates: 3-Layer Hook distinction, `core_question_resolved: true` (short-form), `share_psychology_test`, `animation_style_hint`, `psychology_trigger`, 15+ banned openings, banned engagement bait, and WPM <= 175.
  - Visual contract separates portrait `reels_cover` (1080x1920, 2-3 variants) from YouTube `thumbnails` (1280x720, 2-3 variants), allows title-free Reels via approved `visual_promise` + `caption`/`hashtags`, and enforces ordered `scene_id`, explicit `opening_asset`, and non-placeholder provenance (`decision`, `lookup`, `source`, `handoff`, cover `direction`/`source`).
  - Video QA enforces per-window (0.5s) VO-active >=10 dB ducking + integrated LUFS diagnostic (`E02`), exact 1 video + 1 audio stream & 80 ms A/V alignment (`E03`), and <=20 CPS / <=2 lines / NFC visible chars (`E04`).
