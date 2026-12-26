# Handoff schema

Use one slug per video and destination, plain local files, UTF-8 JSON objects without duplicate keys, finite numeric **seconds** (not strings), and unique string scene IDs. Keep inputs and generated reports separate. A complete handoff looks like this:

```text
channel/
  shared/{mistake_log.json,custom_checks.json}             # permanent channel registry
  <video_slug>/
    01_brief/{brief.json,seo_package.json,kqe_manager_report.json}
    02_script/{script.json,claims_blind.json,factcheck_report.json,kqe_script_report.json}
    02_script/{research_notes.json,kqe_factcheck_report.json}     # optional notes; standalone validation report
    03_visuals/{asset_manifest.json,images/,thumbnails/,kqe_visual_report.json}
    04_edit/{final_video.mp4,captions.srt,edit_manifest.json,kqe_video_report.json}
    05_approval/approval_packet.md
    shared/{mistake_log.json,custom_checks.json,kqe_state.json}
    shared/custom_rule_reviews.json                         # only for reviewer rules
```

KQE manages `kqe_*`, registry copies, lock/journal files, and approval packets. Keep files in the same persistent workspace. Do not use symlinks. A new stage report supersedes the existing packet, moving it to `superseded_packet.md`. An old approval never covers changed work. Never attach this whole folder to the blind reviewer.

## Agent 1 · brief and exact SEO metadata

`brief.json` requires `platform` (`shorts`, `reels` or `long_form`; also accepts consistent Agent 1/2 aliases `primary_format` or `format`) and positive `target_duration` (also accepts consistent aliases `duration_sec` or `target_duration_sec`). Default fractional `tolerance` is 0.10. Allowed runtime is target × (1 ± tolerance); 0 ≤ tolerance < 1. Optional `banned_openings` replaces the defaults. `visual_checks` and `video_checks` are optional objects.

```json
{"platform":"shorts","target_duration":8,"tolerance":0.1,"video_checks":{"lufs_min":-16,"lufs_max":-13,"true_peak_max":-1}}
```

`seo_package.json` for YouTube requires `title`, `description` and `tags` (array of nonempty strings; may be empty). Measure title characters including spaces: 71–100 triggers a warning, >100 fails. Joined tags including commas must be ≤500 characters. Long-form requires chapter lines starting at `00:00`, in strictly increasing order, `MM:SS Title` or `HH:MM:SS Title`. Chapters are optional in Shorts, but must be valid if supplied. For Reels require `caption` and a nonempty `hashtags` array, e.g. `{"caption":"Kitchen mein kya lene aaye?","hashtags":["#Memory"]}`. Optional `platform` must match the brief. Include every additional intended publish field in this JSON; the packet reproduces it, without sending it anywhere.

```json
{"title":"Kitchen mein kya lene aaye?","description":"A memory puzzle.","tags":["memory","Hinglish"]}
```

## Agent 2 · timed script and independent review

```json
{
  "schema_version":"2.0",
  "platform":"shorts",
  "core_question_resolved":true,
  "share_psychology_test":{"who":"Students","to_whom":"Forgetful friends","why":"Relatable doorway memory science"},
  "scenes":[
    {"scene_id":"s1","start":0,"end":2.5,"voiceover":"Kitchen mein aaye… par kya lene?","on_screen_text":"Kya lene aaye?","visual_direction":"POV through doorway","animation_style_hint":"POV dolly push","sfx_cue":"Door creak","psychology_trigger":"curiosity_gap","claims":[]},
    {"scene_id":"s2","start":2.5,"end":8,"voiceover":"Kuch experiments mein, kamra badalne ke baad logon ko yaad karne mein dikkat hui.","on_screen_text":"Doorway effect","visual_direction":"Cut to room comparison","animation_style_hint":"Split-screen diagram fade","sfx_cue":"Soft click","psychology_trigger":"aha_payoff","claims":["c1"]}
  ],
  "claims":[{"claim_id":"c1","scene_id":"s2","claim_text":"Some experiments found reduced recall after changing rooms.","claim_type":"scientific"}],
  "sources":[]
}
```

This is a schema example, not a verified scientific endorsement. Declare every fact. Scene IDs use `s` or `scene` and claim IDs `c` or `claim`, an optional `_` or `-`, then 1–9 digits. Start at 0, give beats positive lengths and use contiguous ends/starts. Scene timing/copy fields use canonical `start`/`end`/`voiceover` (Agent 2 aliases `start_sec`/`end_sec`/`vo_text` and `research_sources` are also accepted). Every beat needs spoken words, `on_screen_text` (empty allowed after scene 1), a nonempty direction and SFX cue. WPM = 60 × spoken words / beat seconds. Count alphanumeric tokens separated by whitespace or common punctuation, ignoring standalone dashes. A numeral is one token, not its expanded pronunciation. Cap each beat at 175 WPM, and first on-screen copy at 1–7 words. Duration is the continuous timeline's end, not an estimate from a fixed reading speed. Use the actual audio and a human read-through for delivery.

Optional `02_script/research_notes.json` is `{"claims":[],"sources":[],"notes":"private writer context"}`. Each source should be a public HTTP(S) string or object with a `url`. URLs are checked with HEAD, falling back to GET for 405/501. Final 2xx passes; 403 is a manual review warning, other errors and timeouts fail. Don't place source URLs, notes or instructions in `claim_text`. Exact duplicates across the two claim lists merge; conflicting claims fail. If there truly are no claims, explicitly set `"claims":[],"no_factual_claims":true` in the script and still obtain an empty review.

`claims_blind.json` contains only `{"claims":[{"claim_id":"c1","scene_id":"s2","claim_text":"Bare proposition.","claim_type":"scientific"}]}`. Allowed types: `factual`, `statistic`, `scientific`, `geopolitical`, `quote`, `other`. Supply only the extracted file and [review prompt](../scripts/factcheck/reviewer_prompt_template.md) to the isolated reviewer.

`factcheck_report.json` contains exactly `{"blind_payload_digest":"<sha256-of-claims_blind.json>","claims":[{"claim_id":"c1","verdict":"UNVERIFIED","evidence_urls":[],"correction_suggestion":"","note":"No reliable evidence found."}]}`. This example deliberately blocks. Require `blind_payload_digest` (mandatory SHA-256 of `claims_blind.json` — cryptographic freshness proof; `st_mtime_ns` is not authoritative), one exact record per ID, only `VERIFIED`, `NEEDS_FIX`, or `UNVERIFIED`, and at least one independently found public HTTP(S) URL in `evidence_urls` for every `VERIFIED` claim (`UNVERIFIED`/`NEEDS_FIX` may leave `evidence_urls` empty `[]`). All claims must be `VERIFIED` for PASS. This cannot prove who performed a review.

## Agent 3 · visual assets

`asset_manifest.json` maps every script scene in exact `script.json` `scene_id` order to a decodable local image (or cleared stock clip) under `03_visuals` via `file` or Agent 3's `files` array, declares `opening_asset` equal to Scene 1's first file, includes non-placeholder scene provenance (`decision` in `reuse|adapt|generate|diagram`, `lookup`, `source`, `handoff`), and provides 2–3 distinct cover/thumbnail variants with unique `id`, `file`/`path`, `text`, `direction`, and `source`. Example for the two-scene Shorts script:

```json
{
  "opening_asset": "images/door.jpg",
  "scenes": [
    {"scene_id": "s1", "file": "images/door.jpg", "decision": "generate", "lookup": "Checked local archive; none matched vertical framing.", "source": "Original studio render (commercial rights).", "handoff": "Open on frame 1 doorway silhouette."},
    {"scene_id": "s2", "file": "images/rooms.png", "decision": "diagram", "lookup": "No existing room-comparison diagram in archive.", "source": "Original vector diagram.", "handoff": "Hold 1.5s on split-room comparison."}
  ],
  "thumbnails": [
    {"id": "A", "file": "thumbnails/main.jpg", "text": "Kya lene aaye?", "direction": "Doorway silhouette with question cue", "source": "Studio thumbnail A"},
    {"id": "B", "file": "thumbnails/alt.jpg", "text": "Doorway wipes memory", "direction": "Split-room brain tab close visual", "source": "Studio thumbnail B"}
  ]
}
```

Shorts/Reels scenes are 1080×1920 (9:16), long-form scenes 1920×1080 (16:9). Shorts and Long-Form require 2–3 distinct YouTube `thumbnails` (1280×720). Reels require 2–3 distinct portrait `reels_cover` variants (1080×1920) plus approved `visual_promise` + `caption` + `#hashtags` (optional YouTube `thumbnails` on Reels must be 1280×720; legacy portrait `thumbnails` without `reels_cover` are rejected). Each cover/thumbnail must be strictly smaller than 2,000,000 bytes, have unique decoded pixels and variant `id`, and ≤5 declared words. Pillow verifies and decodes images; the first frame is assessed. Text checks do not read pixels.

`visual_checks` defaults: `min_stddev:3`, `near_black_mean:8`, `black_pixel_max:12`, `near_black_fraction:0.98`, `safe_zone_width:0.26`, `safe_zone_height:0.20`, `edge_delta:30`, `max_edge_fraction:0.18`. Low variation and very dark sampled images fail. Dense adjacent luminance changes in the bottom-right badge area indicate possible clutter; a dark design may be intentional, and a smooth object or word can escape detection. Review the actual composition.

## Agent 4 · rendered edit

`edit_manifest.json` contains ordered, contiguous scene intervals (`scene_id` or Agent 4 alias `id`) covering the actual export. Mark only genuinely intentional effects. Optional `intentional_silences` is an array of `{start,end}` ranges. An entire detected interval must be covered; a partial exemption is insufficient.

```json
{"scenes":[{"scene_id":"s1","start":0,"end":2.5},{"scene_id":"s2","start":2.5,"end":8,"intentional_static_illusion":false,"intentional_silence":false}],"intentional_silences":[]}
```

Use H.264 + AAC MP4 at the scene dimensions, average ≥30 FPS. `video_checks` defaults include `min_fps:30`, `lufs_min:-16`, `lufs_max:-13`, `true_peak_max:-1`, `max_silence:2.5`, `black_min_duration:0.1`, `black_pixel_threshold:0.10`, `black_picture_threshold:0.98`, `freeze_min_duration:1`, `freeze_noise:0.001`, `timeline_epsilon:0.05`, `max_caption_cps:20`, `max_caption_lines:2`, `stream_align_sec:0.08`, `max_bgm_relative_db:-10`, `require_hook_transcript:false`, `hook_similarity_min:0.8`. Black/freeze heuristics analyze frames scaled to 320 pixels wide. Silence detection uses −40 dB. FFmpeg `ebur128` summary values are rounded to its reported precision. Replay flagged spans manually.

Optional `audio_manifest` (or Agent 4 alias `stems` with `vo`/`voice` and `bgm` relative to `04_edit`) is an object `{"voice":"voice.wav","bgm":"music.wav","max_bgm_relative_db":-10}` or a JSON path relative to `04_edit`. Supply full-duration, level-matched stems. Compare integrated BGM LUFS minus voice LUFS, not moment-by-moment masking. Without stems this check is unavailable. `hook_transcript` optionally supplies `{"expected":"Kitchen mein aaye… par kya lene?","observed":"Kitchen mein aaye par kya lene"}`. Use the verbatim script and an independently transcribed first line. No built-in recognizer or audio upload.

KQE checks square pixels and displayed aspect ratio, including quarter-turn rotation metadata. Keep `min_fps` ≥30, `true_peak_max` ≤−1 dBTP, `max_silence` ≤2.5 s and `timeline_epsilon` ≤0.1 s. Configuration may tighten, not relax, those hard limits. Unknown video settings fail validation.

Use `captions.srt` encoded in UTF-8. Number sequentially from 1, use `HH:MM:SS,mmm --> HH:MM:SS,mmm`, nonempty text and a blank line between cues. No overlaps, out-of-bounds ends or excessive characters per second. No timeline epsilon applies to caption ends.

## Phase 1 Canonical Contract (Schema v2.0)

- **Single Validation Core & Canonical Report Envelope (`KQE-14`):** All four stage checkers and local adapters emit `schema_version: "2.0"`, `stage`, `attempt`, `max_attempts: 2`, `status`, `checks` (canonical `{id, type, passed, measured, threshold, message, rule_origin}` rows), `failed_checks`, `escalation_note`, `timestamp`, and `input_digest`.
- **Canonical Exit Codes:** `0` = PASS/APPROVED, `1` = FAIL (repairable) or `BLOCKED` approval gate, `2` = ESCALATED_FLAG (2 repairs exhausted) or CLI syntax error, `3` = BLOCKED (operational/dependency error), `4` = `REVIEW_REQUIRED` / `PENDING_REVIEW` / `AWAITING_USER_APPROVAL` (human or independent review pending; no repair spent).
- **Archival Migration (`Step 2`):** Run `python3 <kqe-root>/scripts/kqe_engine.py migrate --video-dir <video-dir>` before switching a populated legacy workspace to shared mode. Migration archives legacy registries and standalone reports under `shared/legacy_archive/<timestamp>/`, translates records to canonical `mistake_id`/`rule_id`/`stage`/`enforce`/`status` pairs (converting unknown rules to `reviewer` instead of skipping), and preserves existing repair attempt counts in `shared/kqe_state.json`.
- **Unified Brief -> Script -> Visual Contracts (`Step 3`):**
  - Canonical scene fields: `start`, `end`, `voiceover` (conflicting aliases `start_sec`/`end_sec`/`vo_text` are rejected).
  - Authoritative top-level `claims` list (`claims: [], no_factual_claims: true` if fact-free); scene `claims` holds `claim_id` strings only (no inline claim objects).
  - Claim-type aliases (`historical->factual`, `technical->scientific`, `financial->statistic`, `attribution->quote`) and platform aliases (`reels`/`shorts`/`long_form`) normalize at ingestion; `duration_tolerance_sec` is rejected in favor of fractional `tolerance` in `[0, 1)`.
  - Shared `script_check.py` enforces all W03 psychology/craft gates: 3-Layer Hook distinction, `core_question_resolved: true` (short-form), `share_psychology_test`, `animation_style_hint`, `psychology_trigger`, 15+ banned openings, banned engagement bait, and WPM <= 175.
  - Visual contract separates portrait `reels_cover` (1080x1920, 2-3 variants) from YouTube `thumbnails` (1280x720, 2-3 variants), allows title-free Reels via approved `visual_promise` + `caption`/`hashtags`, and enforces ordered `scene_id`, explicit `opening_asset`, and non-placeholder provenance (`decision`, `lookup`, `source`, `handoff`, cover `direction`/`source`).
  - Video QA enforces per-window (0.25s) VO-active >=10 dB ducking + integrated LUFS diagnostic (`E02`), exact 1 video + 1 audio stream & 80 ms A/V alignment (`E03`), and <=20 CPS / <=2 lines / NFC visible chars (`E04`).

## Phase 2 Contract Additions (Steps 4–7)

- **Statuses without spending repair budget (`KQE-08`):** `PENDING_REVIEW` / `AWAITING_USER_APPROVAL` (missing/stale independent review or awaiting human approval, exit `4`) and `BLOCKED` (missing prerequisite or tool failure, exit `3`) do not increment `shared/kqe_state.json` repair attempts.
- **Live learning recomputation (`CM-01`):** `01_brief/learning_context.json` is verified against live `../shared/{mistake_log.json,custom_checks.json,audits/**/audit.json}` inside `manager_check.py`.
- **Full-script coverage review (`W08`):** Optional/required `02_script/coverage_review.json` binds `script_digest` (`coverage_input_digest`) and independent PASS/FAIL + evidence across `vo`, `on_screen_text`, `practical_advice`, and `absolutes_and_qualifiers`. HTTP 403 source URLs (`W14`) are logged in `metrics.manual_source_reviews` and rendered in `05_approval/approval_packet.md`.
- **Scoped inferred rules (`KQE-11`):** Inferred short-form hook word limits emit `applies_to: {"formats": ["reels", "shorts"]}` (plus optional `max_beat_duration_sec`).
- **Visual & Video Phase 2 checks:** `visual_check.py` records `duration_badge_edge_density` (`V08`) and validates snapshot-bound per-file `03_visuals/visual_audit.json` (`states` keyed by `scene_id::file`, binding `brief.json` + `shared/brand/**/*`). `video_check.py` enforces `rotation % 360 == 0` (`KQE-07`), pairwise A/V alignment (`<=80 ms`), 0.25s adaptive VO-active ducking (`>=10 dB`, `min_duck_db`), `CHK_VIDEO_BRIEF_SYNC` (`E15`), `asset_usage`/`map_records`/`custom_geometry`, and candidate-bound 6-field `04_edit/edit_review.json` (`E01/E11`).

## Script Pacing & Fact-Check Digest Standards
- Pacing: `175 avg WPM` full-script ceiling, `205 burst WPM` per-beat ceiling (`175–205` warns), `n >= 0` spoken words per beat (silent visual reveal beats allowed).
- Fact-check: `blind_payload_digest` (SHA-256 of `claims_blind.json`) is mandatory in `02_script/factcheck_report.json` (`st_mtime_ns` is not authoritative).
