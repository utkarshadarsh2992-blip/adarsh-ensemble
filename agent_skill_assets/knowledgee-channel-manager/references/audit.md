# Normalize and audit | Python 3.10+, standard library

The offline script joins evidence; it does not discover accounts, log in, read raw dashboards, watch footage or assign causality. Use the active session's authorized sources and the platform guide first. Work on a private copy outside the skill. Keep all IDs as strings. Choose a specific report time and preserve each original source. If a screenshot has approximate, rounded or partly hidden values, label that uncertainty; do not turn “1.2K” into an exact 1,200 or trace a chart by guessing numbers.

## 1. Prepare three small tables

Use the supplied header rows. Map source labels to these canonical **UTF-8, comma-separated** fields. Quote titles that contain commas, quotes or newlines. Normalize decimal points, percentages, elapsed times and localized separators first. No extra columns; keep raw notes, reporting start dates and unusual fields in a private source log. Blanks mean missing. Numeric zero means a measured zero, not a failed request. Do not add totals, averages, undated estimates or account-wide changes as individual video rows.

**inventory.csv — required.** One row per upload: `platform` (`youtube` or `instagram`), stable `account_id`, stable `video_id` and `format` (`short` or `long` for YouTube, `reel` for Instagram). Verify the native format, not just duration or aspect ratio. Include `title`, canonical `url`, `published_at`, `duration_sec`, `creative_id` and `topic` where known. Use an ISO 8601 timestamp with offset, e.g. `2026-01-10T18:00:00+05:30`. If only a date is known, do not invent midnight. Preserve known items with missing time or duration; comparisons will be withheld. Use the same `creative_id` only for genuinely matching crossposts or repeats. If IDs are inaccessible, record unresolved items in a separate gap list; avoid title-only joins. A missing ID cannot simply be dropped from the stated scope.

**snapshots.csv — optional.** Repeat the three ID fields. One row for each upload and exact reporting cut-off. `window_end` is the actual last covered instant with offset, not the download date. For a historical first-72-hour report use the end of that measured window. `window_type=lifetime` only for cumulative data starting at publication. Use `period` for a calendar range starting later or `unknown` if uncertain. Supply `visibility=owner` for owner reports or `public` for publicly observable counters. `traffic` is `organic`, `paid`, `mixed` or `unknown`; lack of ad information does **not** prove organic. Use `definition` for a consistent metric regime and surface, e.g. `yt-shorts-current-all-organic` or `ig-reels-instagram-only-v1`. Never mix a different definition just to increase the sample. Supply a `source` such as an export filename and tab or a dated screenshot reference, not a secret URL. Reconcile duplicate rows at the same instant. Keep separate scope series in separate runs. All metric columns are optional.

| Source | Canonical fields and units |
| --- | --- |
| Shared | `views`, `likes`, `comments`, `shares` are nonnegative integer counts. `avg_watch_sec` is seconds; `watch_hours` is total hours. Enter a public field only if actually visible. Only the four public counts are permitted with `visibility=public`. |
| YouTube Shorts | `engaged_views`, `shown_in_feed`, `stayed_pct`, `avg_viewed_pct`, `subscribers_gained`. Use the native engaged-view definitions, never views minus swipes. |
| YouTube long | `impressions`, `ctr_pct`, `intro30_pct`, `avg_viewed_pct`, `subscribers_gained`. AVD is `avg_watch_sec`. Keep registered impression CTR separate from all views. |
| Instagram Reels | `reach`, `viewers`, `skip3_pct`, `saves`, `follows`, `nonfollower_pct`, `avg_watch_sec`. Confirm whether exposure is reach or viewers; preserve both if both are actually given. Use attributed follows only. |

All `_pct` fields are percentage points on input: 63.5 means 63.5%, not 0.635. `avg_viewed_pct` and the Reel watch-depth proxy can exceed 100 with repeat viewing. Use counts only for the correct period and source. Check transcription and period alignment manually when view data and attention measures look incompatible. Do not fill skipped data with a zero. If the analytics panel supplies a native typical-range comparison, cite it separately with its own definition; do not fabricate eight peer rows to reproduce it.

**reviews.csv — optional.** Keep one primary observation per upload; longer timestamp notes go in a separate linked record. `mode` is `full_av` only for a verified full picture and sound review, `partial_av` for partial playback, `frames` for stills only, `transcript` for text only, `unavailable` for inaccessible and `pending` for not yet attempted. For any actual review record `reference`, observed `interval` and neutral `observation`. Use elapsed seconds or a bounded timestamp range, not a fabricated point. Complete `other_explanation`, `one_change` and `success_metric` when supported. For an unavailable upload, enter the reason as a review note. If multiple forms are partial, state that in the observation. The script trusts recorded modes; it cannot certify viewing. Use `templates/curve.csv` only with the correct local cut and `scripts/review.py`.

## 2. Run in a fresh folder

```bash
python3 "$SK/scripts/audit.py" inventory.csv --out queue
python3 "$SK/scripts/audit.py" inventory.csv --snapshots snapshots.csv --reviews reviews.csv --out latest
python3 "$SK/scripts/audit.py" inventory.csv --snapshots snapshots.csv --reviews reviews.csv --hours 72 --out at-72h
```

Use a different output directory per run. Default selects the latest row for each upload, even if it is incomplete. `--hours H` selects the nearest cumulative observation within ±10% of H, not an interpolated value. A missed checkpoint stays missing. When the exact same series has a prior cumulative observation, `movement` records net views and views per elapsed hour. A falling cumulative counter is flagged, not treated as negative attention. A first-24-hour historical snapshot remains early even if downloaded later. Never infer the first week of a year-old post by dividing lifetime counts by its age.

## 3. Understand the screening policy

These thresholds are editable **working heuristics**, not platform definitions, proof of virality or tests of statistical significance. Use the owner's stated outcome separately. For an eligible comparison require cumulative organic reporting with known metric regime, publish time, duration and actual age. Within the same platform, account, format, visibility and definition, select up to 20 recent distinct uploads published strictly earlier in the preceding 180 days. Duration must be 75%–133⅓% of the target, age within ±10% of the actual target; a requested checkpoint must also match. Do not use a peer observation after the target cut-off. Use one observation per upload and one per known creative; exclude repeats of the target. Topic, discovery surface, language and audience still require editorial checks. Separate material differences rather than attributing the outcome to the edit.

The default floor is 8 peers (`--min-peers` permits 5–20). A missing or mismatched snapshot, missing views, incomparable scope, fewer eligible uploads or median below 50 means **no reliable verdict**. Under 24 hours is early; with sufficient history 24 to under 48 hours is provisional. Allow for delayed reporting even later. For mature observations the comparison uses the median and linearly interpolated 90th percentile of matched view counts:

| Status | Interpretation |
| --- | --- |
| `breakout_candidate` | At least 3× the median **and** at or above the matched 90th percentile. `--breakout` adjusts the multiplier, not the percentile. Say “apne usual results se kaafi aage”, not “certified viral”. |
| `above_usual` | At least 1.5× the median without meeting both breakout criteria. |
| `usual` | At least 0.70× but under 1.5×. A normal result is not a failure. |
| `below_usual` | Less than 0.70×. Investigate volume, entry and depth before changing anything. |

For owner data only, the tool screens supporting metrics against their available peers. A low flag requires below the lower quartile and at least 3 percentage points below the median for percentages, or less than 80% of median for exposure and per-1,000 rates. Skip rate reverses the direction: above the upper quartile and at least 3 points higher. Rate screens require sufficient evidence for that metric; 100 is a conservative working floor for the relevant exposure field (registered impressions for CTR, feed entries for stayed, unique exposure for Reel intensities, otherwise views as a volume check). This is not a formal sample-size calculation. Check actual engaged denominators and rare counts manually. No flag does not prove a healthy rate.

Reel intensity = events × 1,000 divided by viewers if supplied, otherwise reach. Never pool different bases or divide by zero. Watch-depth proxy = mean watch seconds × 100 / duration, not completion. YouTube shares and subscribers gained per 1,000 use **views** and are descriptive ratios, not per-person probabilities. Do not compare directly to Instagram. The first flagged stage is a lead for investigation, not a mandate to edit.

## 4. Reconcile and deliver

Check `coverage.csv` by account and format against the actual source counts. `owner + public + no_match` should equal the listed inventory, as should the six viewing modes. Open `audit.json` for exact metric source, visibility, missing data, peers, comparison bands, movement and additional flags. `scorecards.csv` joins evidence and review notes; `review_queue.csv` lists everything without a recorded full review. `working-review.md` is a draft, not the final explanation. Use the decision guide and report template to complete the creator-facing review. CSV output prefixes formula-like text for spreadsheet safety; original IDs and titles remain in JSON. Keep raw inputs and private source references out of public deliverables.
