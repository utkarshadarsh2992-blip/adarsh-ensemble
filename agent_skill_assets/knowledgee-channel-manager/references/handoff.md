# Agent 1 | Private production contract v3

> **Canonical schemas:** All JSON schemas (`brief.json`, `approval_packet.md`, `custom_checks.json`, `mistake_log.json`, stage reports) are defined once in `knowledgee-kqe/references/handoff_schema.md`. Exit codes: `0=PASS`, `1=FAIL`, `2=ESCALATED`, `3=BLOCKED`, `4=PENDING_REVIEW`.

Use Python 3.10+ on Linux or macOS (standard library, POSIX locks). The original media review tools also need FFmpeg/ffprobe. Use one private workspace per channel identity and one lowercase slug per destination cut. Keep it outside the installed skill. Do not store credentials. Set `SK` to the absolute skill root, `W` to the authorized workspace and `V="$W/<video_slug>"` using the actual slug. Never place shared history inside a video. Run tools sequentially; don't edit files during a check.

```text
W/
  shared/
    mistake_log.json                  # canonical v2.0 {"mistakes":[...]} synced with knowledgee-kqe
    custom_checks.json                # canonical v2.0 {"rules":[...]} paired by mistake_id/rule_id
    audits/<run-id>/audit.json        # v2 outputs; keep distinct runs
  <video_slug>/
    01_brief/
      learning_context.json
      brief.json
      seo_package.json
      kqe_manager_report.json         # latest gate, plus attempt snapshots
    02_script/
      kqe_script_report.json
      factcheck_report.json
    03_visuals/
      kqe_visual_report.json
      thumbnail.json                  # thumbnail or selected cover-frame manifest
    04_edit/kqe_video_report.json
    05_approval/approval_packet.md
```

### 1. Read history before writing

Find prior performance records first. Copy authorized v2 `audit.json` files under unique dated run directories, keeping raw source files separate. For newly generated audits choose `--out "$W/shared/audits/<unique-run-id>"` with a fresh directory, not an existing result. Preserve separate checkpoints and avoid overlap in interpretation. Normalize supported findings from other formats to `videos[]` objects only with source evidence. Example, not real channel data:

```json
{"videos":[{"account_id":"demo-youtube-id","video_id":"short-a","format":"short","review":{"reference":"Studio curve, 72h, organic","interval":"00:08–00:10","observation":"Retention dip at example transition","drop_second":8,"one_change":"Move one proof earlier","success_metric":"8s retention"}}]}
```

```bash
python3 "$SK/scripts/prepare_learning.py" "$V" --format shorts --account-id "$ACCOUNT_ID"
```

Read the resulting context, not just its count. It scans `shared/audits/**/audit.json` by `account_id` and format (`reel/short/long` map to `reels/shorts/long_form`). It includes matched review evidence and active format/all rules. A sourced `review.drop_second` integer or a dip/drop observation with a leading `00:08` or `8s` interval groups distinct video IDs at the same second. Two or more trigger an inspection/test constraint; duplicate checkpoints for one ID do not. Use explicit `drop_second` only for verified curve observations. Check comparable duration, traffic, recuts and windows manually. Inspect nearby but nonidentical dips and other patterns yourself; add a precise test when justified. Correct erroneous source annotations and refresh, never hand-edit the snapshot. No history means “cold start” only if no records are available; report missing access, not zero prior mistakes. Never create empty logs to replace lost ones.

### 2. Write the two handoffs

Use `templates/brief.json` and `templates/seo_package.json` as filled examples, not defaults. Replace every sample detail. All illustrated fields are required; additional fields may carry evidence. Both files must be UTF-8 JSON objects, no duplicate keys. Blank or whitespace-only required text is invalid.

- Both: `video_slug` matches the folder (`[a-z0-9][a-z0-9_-]*`); `primary_format` (and matching canonical `platform`) is `reels`, `shorts` or `long_form`; `reference_links` is a list of public HTTP(S) URLs, empty only if there are none. Include all research links used. HTTP checking also finds inline URLs in both handoffs. Never include signed, private or authenticated URLs; use private evidence IDs instead. Only public destinations on ports 80/443 are allowed. Redirects are rechecked. An HTTP error or timeout is unverified and blocks handoff; do not claim a dead link without checking. Reachable is not factual verification.
- Brief: string fields `channel`, `account_id`, `topic`, `audience`, `promise`, `payoff`, `format_reason`, `research_notes`, `short_adaptation`; positive integer `duration_sec` (and matching canonical `target_duration`); integer `pillar_id` 1–10; `experiment` with `change`, `baseline`, `kpi`, `guardrail`, `window`; `handoffs` with specific `agent2`, `agent3`, `agent4` instructions. Copy all generated `learning_constraints` strings verbatim into the required array, then add grounded observations/tests if needed. Route rules with their IDs to the appropriate agents. The checker recomputes history and rejects omissions or stale snapshots.
- SEO: `title`, `main_keyword`, `description`, `pinned_comment` are text. For `reels`, also include nonempty `caption` and a nonempty `hashtags` array of `#hashtag` strings so central `knowledgee-kqe` passes Reels preflight. `related_keywords` holds three distinct nonblank phrases. The main phrase must appear in line one; include all related phrases naturally. Supply two nonempty opening lines. `tags` is a unique string array (may be empty for Reels). `chapters` is an array of exact `MM:SS Title` or `H:MM:SS Title` lines matching the description; first line starts `00:00 `. Use `[]` for Reels and usually Shorts. For long-form provide at least three chapters. Never invent final timestamps. During planning use labeled provisional timings supported by the beat plan, or defer the full SEO gate until a timeline exists. Check final duration and replace estimates before approval.

### 3. Gate and repair

Both `kqe_engine.py` and the delegating adapter `scripts/kqe_manager_check.py` execute the exact same central `knowledgee-kqe` validation engine, ledger (`shared/kqe_state.json`), and paired custom-rule registry. Use `--skip-http` only for offline syntax-only URL validation:

```bash
# Initial inspection (attempt 0):
python3 "$SK/scripts/kqe_manager_check.py" --video-dir "$V" [--skip-http]
# Equivalent central command:
python3 "<kqe-root>/scripts/kqe_engine.py" run --stage manager --video-dir "$V" [--skip-http]

# After targeted fixes on FAIL (repair 1, then at most repair 2):
python3 "$SK/scripts/kqe_manager_check.py" --video-dir "$V" --retry [--skip-http]
python3 "<kqe-root>/scripts/kqe_engine.py" retry --stage manager --video-dir "$V" [--skip-http]
```

Inspection = 0. Repairs = 1 then 2 (`max_attempts: 2`). Attempts are tracked in `shared/kqe_state.json`; never delete or edit `kqe_state.json` to reset attempts, and never rename the slug to evade escalation. Never shorten claims, invent missing facts or edit live content. A normal recheck after PASS does not replenish the budget. If any failures remain on repair 2, emit `ESCALATED_FLAG`, show exact IDs and stop. Require an explicit human resolution and a separately archived new revision before restarting. Preserve the failed packet and prior inputs. For legacy workspaces created before schema v2.0, run `python3 "<kqe-root>/scripts/kqe_engine.py" migrate --video-dir "$V"` first.

Exit codes: `0` = PASS (review warnings); `1` = FAIL (repairable); `2` = ESCALATED_FLAG (2 repairs exhausted) or CLI syntax error; `3` = BLOCKED (operational/dependency/state error); `4` = REVIEW_REQUIRED (Agent 3 visual audit pending). All agents return canonical `schema_version: "2.0"` reports with exact stage names `manager`, `script`, `factcheck`, `visual`, `video`:

```json
{
  "schema_version": "2.0",
  "stage": "script",
  "attempt": 2,
  "max_attempts": 2,
  "status": "ESCALATED_FLAG",
  "checks": [
    {"id": "FACT_VERDICT_c2", "type": "blind_review", "passed": false, "measured": "UNVERIFIED", "threshold": "VERIFIED", "message": "Missing independent source for claim 2", "rule_origin": "core"}
  ],
  "failed_checks": [
    {"id": "FACT_VERDICT_c2", "type": "blind_review", "passed": false, "measured": "UNVERIFIED", "threshold": "VERIFIED", "message": "Missing independent source for claim 2", "rule_origin": "core"}
  ],
  "escalation_note": "STOP: two repairs exhausted. Human review required. FACT_VERDICT_c2: UNVERIFIED vs VERIFIED",
  "timestamp": "2026-12-25T05:30:00+00:00",
  "input_digest": "<sha256>"
}
```

For PASS use at least one actual passing check, optional warning notes, `failed_checks: []`, `escalation_note: ""`. FAIL requires the exact failed check rows in `failed_checks`. Agent 2 includes claim-level verdicts and independent evidence URLs in `02_script/factcheck_report.json` (and optional `kqe_factcheck_report.json`). Agent 4 supplies the exact duration, locked cut, and completed candidate-bound independent review (`stage: "video"`, `next: "DONE"` when produced by `kqe_job.py`). Agent 3 supplies `03_visuals/asset_manifest.json` (`reels_cover` 1080×1920 array for Reels; `thumbnails` 1280×720 array for YouTube Shorts/Long-Form) or `03_visuals/thumbnail.json`. Use a real nonempty local asset inside the video directory.

### 4. Turn confirmed mistakes into rules

Record only confirmed production errors or analytical mistakes, not uncertain causes. Example commands below are illustrations, not standing channel rules.

```bash
python3 "$SK/scripts/mistake_log_manager.py" --video-dir "$V" --confirm --category analytics --format shorts --target-agent agent1 --issue 'Compared public starts with engaged views' --evidence 'Audit 17, row B, Studio definitions' --prevent 'Separate public plays and engaged-view trends.' --enforcement reviewer
python3 "$SK/scripts/mistake_log_manager.py" --video-dir "$V" --confirm --category production --format long_form --target-agent agent1 --issue 'Title exceeded 65 characters' --evidence 'Audit 18 mobile truncation check' --prevent 'Keep long-form titles <= 65 chars.' --enforcement code --title-max 65
```

The shared registries (`shared/mistake_log.json` and `shared/custom_checks.json`, mirrored between channel `shared/` and `$V/shared/`) are atomically linked by `mistake_id` and `rule_id`. Use `--format all` for genuinely cross-format rules only. `reviewer` adds an input-bound human checklist item (`shared/custom_rule_reviews.json`). `code` accepts a stricter `--title-max N` for `agent1` (`metrics.title_chars <= N`) only when explicitly adopted; optional `--report-check ID` records a target check ID for downstream packet review. Never turn a PDF percentage or a single weak upload into a code rule. Rerun `prepare_learning.py` after logs or audits change.

### 5. Present the decision

```bash
python3 "$SK/scripts/build_approval_packet.py" "$V"
```

Run even for blocked work. Exit 1 writes a BLOCKED packet; resolve named issues with the correct agent. Exit 4 means AWAITING_USER_APPROVAL (pending explicit human confirmation); exit 0 is returned only after explicit `--user-approved` confirmation (APPROVED). Review the exact media manually: the builder checks report structure, current manager inputs, rule evidence and cover presence, not the truth of a claim or actual playback. Verify the cut matches the reports and timestamps. Provide the owner with the packet, cut/version, cover, destination, exact proposed actions, visibility and timing. Ask what to revise or hold, or request explicit approval of those specifics. Rebuild and renew consent after any change. No script has a publish path.

`manager_core.py` reads central `shared/mistake_log.json` and `shared/custom_checks.json` losslessly (mapping `stage` -> `agent1..agent4`, preserving `mistake_id`/`rule_id`/`category`/`format`/`evidence`/`prevent`/`check.message`, and excluding inactive/retired entries).


### Phase 3 durability and packet identity

All manager registry, audit, learning, review and packet writes are bounded and crash-safe. Registry and mistake-log updates acquire a finite lock; paired writes use a journal that is replayed before reading state. Audit runs are written to `.staging-*`, fsynced, marked with `.audit_complete.json` hashes, and promoted only after completion; learning preparation ignores staging and incomplete audit directories. Review media probes use bounded, duration-aware subprocesses with process-group cleanup, and transient HTTP/tool failures remain operational blockers rather than repairable content defects.

`build_approval_packet.py` renders the full canonical `seo_package.json` (including Reels `caption` and `hashtags`), rejects conflicting nonempty `caption`/`description`, and records a locked packet identity: final cut path, SHA-256, measured duration, captions SHA-256/caption ID and chapter reference. Prior packets are archived as timestamped digest-named files. The packet includes all independent reviews, warnings and HTTP 403 manual checks and stops at local human approval; no publishing path is available.
