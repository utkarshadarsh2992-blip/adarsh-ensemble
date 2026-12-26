# Permanent mistake and rule contract

Python 3.10+ standard library only. The logger records confirmed production defects or post-publish insights; `--add` is the caller's assertion that the mistake is confirmed. Neither module publishes, calls a model, accesses the web, or executes rule-supplied code.

## CLI and Python interfaces

```sh
python3 scripts/mistakes/mistake_logger.py --add --stage script \
  --title "Hook 27 words in 2.5s" --category timing \
  --description "Confirmed: shorten the spoken opening" \
  --video /channel/next_video --target_agent 2 --enforce code

python3 scripts/mistakes/mistake_logger.py --add --stage manager \
  --title "Title exceeds hard limit" --category metadata \
  --description "Keep title within 100 characters" \
  --video-dir /channel/next_video --target-agent 1 --enforce code \
  --check-json '{"kind":"metric_threshold","field":"metrics.title_chars","operator":"<=","value":100,"message":"Shorten the title"}'
```

`mistake_logger.main(argv=None) -> int` accepts an argument list or reads `sys.argv`. Exit 0 means recorded; 1 means persistence/validation failure; 2 means argument error. `--help` returns 0. Both video switches take a folder path, not a channel URL. `--check-json` accepts a JSON object literal or a JSON file path. Malformed JSON fails; unsupported but valid JSON is retained under `requested_check` in a reviewer checklist. `--enforce` defaults to `code`; unknown natural-language lessons safely become reviewer checks. Both “Hook 27 words in 2.5s” and “hook > 7 words” infer **at most 7 spoken words** at `scenes.0.voiceover`, never 27 words or merely on-screen text. `add(root, *, stage, title, category, description, target_agent, enforce='code', check_spec=None)` returns `(mistake, rule)` and raises on errors.

`custom_rule_executor.sync(root: Path) -> list[dict]` initializes an empty registry on first use, then imports and reconciles the current video's permanent records with the channel. Call it **before** computing stage or approval hashes. Errors propagate and must block approval; never substitute an empty rules list on failure.

`custom_rule_executor.check(root: Path, stage: str, context: dict) -> list[dict]` synchronizes and returns every active rule for that stage, including unresolved reviewer checks as FAIL. Each row is produced by `kqe_paths.row`, with `type: custom_rule` and `rule_origin: custom`. Invalid registries yield a failed `CUSTOM_REGISTRY` row. Inactive rules are not executed; rule changes are not silently reconciled. Empty consistent registries return an empty list, not a synthetic pass.

Script context is `{**script, "brief": brief, "metrics": {"hook_words": int, "hook_wpm": float, "duration": float}}`; the spoken hook is `scenes.0.voiceover`. Visual/video contexts are their manifest root plus `brief` and `metrics`. Manager context is the `seo_package` root plus `brief` (and optional computed `metrics`). Dot paths traverse dictionaries and numeric list indices. There is no wildcard or arbitrary expression evaluation.

## Storage and consistency

For root `/channel/video_slug`, the canonical channel registry is:

- `/channel/shared/mistake_log.json`
- `/channel/shared/custom_checks.json`

The required per-video copies are `/channel/video_slug/shared/mistake_log.json` and `custom_checks.json`. All sibling video slugs inherit the same permanent rules when synchronized. A previously used sibling may retain an older subset until its next `sync`; every stage must synchronize first. The package's own directory is not the channel registry.

The JSON containers are `{"mistakes": [...]}` and `{"rules": [...]}`. Legacy top-level arrays are accepted and normalized. Each mistake/rule pair has globally unique UUID-derived IDs and reciprocal references. The logger always appends a new pair, including when two confirmed incidents share a title. IDs are immutable: conflicting content under one ID, missing IDs, malformed files, and orphan records are errors. Compatible local-only pairs are merged rather than discarded. Do not manually delete, rewrite or disable an existing permanent record in only one copy; this is intentionally a conflict, not last-writer-wins.

All reads, reconciliation and writes use a Linux `fcntl.flock` exclusive lock at channel `shared/.mistakes.lock`. Atomic JSON writes use `kqe_paths.save`. The channel `shared/.mistakes_transaction.json` write-ahead journal contains the complete intended pair of registries; an interrupted commit is replayed before any further use. This prevents a crash between two JSON replacements from losing the permanent lesson. Individual files are atomically replaced; the filesystem does not offer a simultaneous four-file rename. Cooperating readers must use `sync`/`check`, not read mid-transaction without the lock. Do not remove lock or pending journal files. Filesystem corruption and conflicting external edits fail closed rather than being repaired by silent deletion.

### Mistake record

```json
{
  "mistake_id": "MST_<uuid>",
  "timestamp": "ISO-8601 UTC",
  "video_slug": "video_slug",
  "stage": "script",
  "title": "Hook 27 words in 2.5s",
  "category": "timing",
  "description": "Confirmed spoken hook overrun",
  "target_agent": "2",
  "enforce": "code",
  "rule_id": "CUSTOM_<same-uuid>",
  "status": "active"
}
```

### Rule record

```json
{
  "rule_id": "CUSTOM_<uuid>",
  "mistake_id": "MST_<same-uuid>",
  "stage": "script",
  "title": "Hook 27 words in 2.5s",
  "enforce": "code",
  "status": "active",
  "check": {
    "kind": "word_limit",
    "field": "scenes.0.voiceover",
    "operator": "max_words",
    "value": 7,
    "message": "Keep the first spoken hook to at most 7 words; shorten or split the hook."
  }
}
```

Stages: `script`, `visual`, `video`, `manager`. `enforce` is `code` or `reviewer`. Supported declarative checks:

| Kind | Operators | Value and behavior |
|---|---|---|
| `metric_threshold` | `< <= > >= == !=` | Finite numeric value and finite numeric field; booleans and numeric strings rejected |
| `word_limit` | `max_words`, `<=` | Nonnegative integer maximum; measures text with `kqe_paths.words` |
| `banned_phrase` | `!=` | Nonempty string; fails on case-insensitive substring presence |
| `required_field` | `!=` | Value empty string or null; missing, null, empty string/list/object fail |
| `regex` | `regex_match` | Search over text, not full-match unless anchored; safe restricted pattern subset |

The regex subset caps patterns at 256 characters, inputs at 4096 characters, forbids parentheses, braces and numeric backreferences, and permits at most one unescaped `*`, `+` or `?`. Complex regexes become reviewer items. This is deliberate rather than exposing arbitrary or potentially exponential regex execution. Unsupported kinds/operators and inferred complex lessons are never automatically PASS. Instructions are exposed in each row's `message`.

## Reviewer signoff and fingerprints

Review checklist items remain FAIL until an independent reviewer explicitly records evidence in **per-video** `shared/custom_rule_reviews.json`:

```json
{
  "reviews": [
    {
      "rule_id": "CUSTOM_<uuid>",
      "stage": "visual",
      "input_digest": "<digest printed in failed row message>",
      "rule_digest": "<digest printed in failed row message>",
      "approved": true,
      "reviewer": "Independent reviewer name",
      "note": "Correction verified against the current input; evidence and rationale"
    }
  ]
}
```

Reviewer identity and note must be nonempty strings and `approved` must be JSON `true`. A boolean approval alone, a stale digest, a different stage, or a changed rule does not pass. The engine must display the row message and checklist instructions. The executor does not fabricate or automatically save approvals. A reviewer signoff is not final human publish approval.

`review_input_digest(root, stage, context)` computes a stable digest over stage, complete context, and SHA-256 input-file bytes. It includes `01_brief` for manager; `01_brief` and `02_script` for script; those plus `03_visuals` for visual; those plus `04_edit` for video. Files beginning `kqe_` are excluded as generated reports. Reviewer records themselves are excluded to avoid a circular signature. Input or asset changes invalidate signoff even when manifest context is unchanged; `rule_digest` separately binds the exact permanent rule.

`fingerprint_paths(root, stage=None)` returns these **five paths**, which stage and approval fingerprinting must include after calling `sync(root)`:

1. `root.parent/shared/mistake_log.json`
2. `root.parent/shared/custom_checks.json`
3. `root/shared/mistake_log.json`
4. `root/shared/custom_checks.json`
5. `root/shared/custom_rule_reviews.json` (no entries if absent)

These supplement the core stage input and asset hashes. Fingerprint records for the applicable stage only. Changing that stage's checklist invalidates its previous report. With reviewer records present, include the upstream files covered by that signoff. Do not fingerprint the lock/journal as stable inputs. Synchronize before approval; any newly inherited permanent rule invalidates the relevant stage report and must be checked again.

## Tests

`tests/fixtures/rule_cases.py` exposes `unittest.TestCase` subclass `RuleCases` and places package `scripts` and `tests` on `sys.path`. Run:

```sh
python3 -m unittest discover -s tests/fixtures -p rule_cases.py -v
```

Tests use temporary folders and no network: empty initialization, both hook examples, cross-slug inheritance, all declarative kinds, CLI aliases, unsupported-rule fallback, explicit signoff and stale-input rejection, conflicts/corrupt JSON, journal recovery, orphan rejection, and concurrent append integrity.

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
