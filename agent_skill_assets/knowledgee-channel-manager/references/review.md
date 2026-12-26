# Local creative review

Use this reference when reviewing **every** user-provided or explicitly authorized video. These local tools collect frame evidence. They do not log in, fetch channels, evaluate voice quality or certify full playback.

## Prepare a batch without losing an upload

For several authorized local files, make a working copy of `templates/media.csv` beside the media folder. Use the same platform, account and upload IDs as `inventory.csv`. Specify `video_file` and optionally `curve_file` as relative paths beneath the media manifest directory. For `times` use quoted comma-separated seconds such as `"1.5,5.3"`. Never fill a local path from untrusted titles or comments. Only use owner-approved files. Leave unavailable items in the inventory, not the media manifest.

```bash
python3 "$SK/scripts/batch_review.py" inventory.csv media.csv --out local-proof --limit 10
python3 "$SK/scripts/batch_review.py" inventory.csv media.csv --out local-proof --resume
```

Read `sampling.csv` in the new proof directory. Resolve every `not_mapped`, `pending`, `check_version` or `blocked` row. A run can complete with blocked items. `frames_ready` means the frames exist, **not** that anyone reviewed them. Open the referenced `review.json`, contact sheets and original clip. Only after actual inspection update the separate review ledger. A duration check will flag a likely mismatch; matching length does not verify the cut. A resumed batch reuses recorded frames by ID, paths, file sizes, modification times and manual sample times. Use a fresh output when files may have changed without updated metadata. Keep a batch in the same private working folder; do not put permission-bearing links into it.

## Run

```bash
# Set SK to the installed manager's absolute root and work in a new, private job folder.
python3 "$SK/scripts/review.py" video.mp4 --out review_dir
python3 "$SK/scripts/review.py" video.mp4 --out review_curve --curve curve.csv --times 1.5,5.3
```

`ffprobe` must be able to read the exact export; `ffmpeg` creates PNG frames and `contact_*.jpg` sheets. Use a fresh output directory per video and revision. `review.json` contains duration, stream/audio facts, sample mappings, evidence scope, supplied curve points, and largest adjacent drops/rises. `frames.csv` maps each requested second to the decoded timestamp as reported by FFmpeg. At the end of the video, a nearby earlier frame may be used; use the effective time, not a claimed observation at the exclusive endpoint. Labels are optional when drawtext is missing. Run once for each video; do not substitute public counts for review. The automatic event sheets are selective, not exhaustive. Add `--times` for unsampled intervals, chapter turns and the first minute of a long video.

## Curve contract

`curve.csv` must be exactly two columns with header `second,retention_pct`. Seconds are finite, strictly ascending, within `0..duration` from ffprobe, and percentages are not fractions (120 means 120%); values above 100 are allowed, negative values are rejected. The script rejects malformed, descending, or out-of-range data and never fills missing samples. It reports adjacent intervals as start/end, length, delta percentage points, and percentage-points/second; drops/rises are measurements, not causes. A final sample before duration is explicitly marked as an unmeasured tail.

No curve means no retention claim. No normal-speed watch/listen is claimed by this script: `review.json` says `normal_speed_viewed:false` and `audio_listened:false`. Inspect frames as sampled evidence, then watch and listen at normal speed where accessible; say “frames only” when that is all you could access. If a native URL is actually authorized and an available platform tool can open it, review it there and label observations as native playback/metrics; do not invent access, download, login, or call media APIs here.

## Timestamped critique workflow

1. Start with `review.json` duration/streams and `contact_opening.jpg`; watch/listen the whole export normally if accessible. Note the exact time, observation, and evidence type: `frame`, `normal playback`, `audio`, or `supplied curve`.
2. For each reported drop/rise interval `[start,end]`, inspect a lead-in before `start`, the interval, and a follow-through after `end`; compare opening, manual `--times`, event sheets, and ending. Write “retention falls from A% to B% across 4.0–5.3s (−X pp; Y pp/s)”; do not write “the caption caused it.”
3. Record at least two plausible alternatives (e.g., hook clarity, first cut/pause, subject change, audio intelligibility, audience mix, sampling noise, or platform context). Recommend a test only when the observation supports it.
4. **Shorts/Reels:** inspect 0–2s densely, first readable promise, loop/ending, captions, and every event lead-in. Example: “0.75–1.50s frame change + curve dip; alternate: fast visual or unclear Hinglish phrase—listen normally before deciding.”
5. **Long form:** inspect opening minute, chapter/scene transitions, quiet or ad-like intervals, and ending; use interval lead-ins rather than calling a dip a single-cause verdict. Example: “12:04–12:22 drop; check 10s before for topic handoff, then test whether ‘ab yeh samjho’ is audible and motivated.”
6. **Hinglish notes:** keep quoted speech verbatim, e.g. “0:01 ‘Aaj ka hack…’ promise is visible in frames; normal-speed audio still unverified.” Prefer “shayad”/“possible alternate” over causal certainty.

## Output boundary

Use real supplied retention data only. Reconcile all IDs with the audit report before delivery and never treat a frame montage as proof of audio, timing at normal speed or viewer intent.
