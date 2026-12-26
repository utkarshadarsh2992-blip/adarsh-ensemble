"""Deterministic video QA; Python 3.10+, ffmpeg and ffprobe, no network (E01-E04).

Inputs: 01_brief/brief.json; 04_edit/{final_video.mp4,captions.srt,
edit_manifest.json}. Manifest scenes require unique scene_id/start/end and must
cover the whole video without gaps/overlaps (within timeline_epsilon seconds).
A scene's intentional_static_illusion=true exempts black/freeze ONLY for its
entire interval. intentional_silence=true exempts silence ONLY for that scene;
intentional_silences=[{start,end},...] adds explicit silence exemptions.
Exemptions are unioned: an entire detected interval must be covered.

Optional brief.video_checks defaults:
min_fps=30, lufs_min=-16, lufs_max=-13, true_peak_max=-1,
max_silence=2.5, black_min_duration=0.1, black_pixel_threshold=0.10,
black_picture_threshold=0.98, freeze_min_duration=1.0, freeze_noise=0.001,
max_caption_cps=20, max_caption_lines=2, timeline_epsilon=0.05,
stream_align_sec=0.08, max_bgm_relative_db=-10,
require_hook_transcript=false, hook_similarity_min=0.8.
"""
from __future__ import annotations

import array
import difflib
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import unicodedata

from checks import av_review
from kqe_paths import (
    SubprocessTimeoutError, bounds, digest, dimensions, duration_timeout,
    load, local, normalize_platform, platform_of, row, run_bounded_subprocess,
    save, text,
)

EDIT_REVIEW_FIELDS = (
    'style', 'subtitles_vs_script', 'mobile_safe_area',
    'sound_and_sync', 'evidence_and_holds', 'rig_cleanliness',
)
FACTUAL_TAGS = {'factual', 'illustrative', 'reconstruction', 'schematic'}


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def compute_edit_candidate_digest(root: Path) -> str:
    hashes = {}
    for rel in ('01_brief/brief.json', '02_script/script.json', '03_visuals/asset_manifest.json',
                '04_edit/edit_manifest.json', '04_edit/final_video.mp4', '04_edit/captions.srt'):
        p = root / rel
        if p.is_file() and not p.is_symlink():
            hashes[rel] = _sha256_file(p)
    return digest(hashes)

def _load_safe_zones():
    fallback = {
        'reels': (65, 270, 1015, 1248),
        'shorts': (48, 288, 888, 1248),
        'long_form': (96, 54, 1824, 1026),
    }
    sz_path = Path(__file__).resolve().parents[2] / 'shared' / 'safe_zones.json'
    try:
        if sz_path.is_file():
            raw = json.loads(sz_path.read_text(encoding='utf-8'))
            return {
                k: (int(v['left']), int(v['top']), int(v['right']), int(v['bottom']))
                for k, v in raw.items()
                if isinstance(v, dict) and all(c in v for c in ('left', 'top', 'right', 'bottom'))
            }
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return fallback


SAFE_ZONES = _load_safe_zones()
DUCKING_WINDOW_SEC = 0.25

DETECTOR_PROFILE = {
    'black_min_duration': 0.1,
    'black_pixel_threshold': 0.10,
    'black_picture_threshold': 0.98,
    'freeze_min_duration': 1.0,
    'freeze_noise': 0.001,
    'silence_noise_db': -40.0,
    'max_silence': 2.5,
    'max_caption_cps': 20.0,
    'max_kinetic_cps': 24.0,
    'kinetic_window_sec': 1.0,
    'ducking_window_s': DUCKING_WINDOW_SEC,
}


def check_caption_cps(cues, *, max_sustained=20.0, max_kinetic=24.0, kinetic_window=1.0):
    """Unified CPS evaluation: <1.0s cues at 20-24 CPS warn; >24 CPS or >=1.0s >20 CPS fail."""
    max_cps = 0.0
    max_sustained_cps = 0.0
    warnings_list = []
    failures = []
    for idx, cue in enumerate(cues, 1):
        start, end = float(cue[0]), float(cue[1])
        chars = cue[2] if isinstance(cue[2], int) else visible_chars(str(cue[2]))
        dur = max(1e-6, end - start)
        cps = chars / dur
        max_cps = max(max_cps, cps)
        if dur < kinetic_window:
            if cps > max_kinetic:
                failures.append(f'cue {idx} ({dur:.2f}s): {cps:.1f} CPS > {max_kinetic:g} kinetic limit')
            elif cps > max_sustained:
                warnings_list.append(f'cue {idx} ({dur:.2f}s): {cps:.1f} CPS kinetic burst (20-24 warning)')
        else:
            max_sustained_cps = max(max_sustained_cps, cps)
            if cps > max_sustained:
                failures.append(f'cue {idx} ({dur:.2f}s): {cps:.1f} CPS > {max_sustained:g} sustained limit')
    return {
        'passed': not failures,
        'max_cps': round(max_cps, 4),
        'max_sustained_cps': round(max_sustained_cps, 4),
        'warnings': warnings_list,
        'failures': failures,
    }


DEFAULTS = dict(min_fps=30, lufs_min=-16, lufs_max=-13, true_peak_max=-1,
                max_silence=2.5, black_min_duration=0.1,
                black_pixel_threshold=0.10, black_picture_threshold=0.98,
                freeze_min_duration=1.0, freeze_noise=0.001,
                max_caption_cps=20, max_caption_lines=2,
                timeline_epsilon=0.05, stream_align_sec=0.08,
                max_bgm_relative_db=-10, require_hook_transcript=False,
                hook_similarity_min=0.8)
NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+|inf)"


def _run(args, timeout=120.0):
    result = run_bounded_subprocess(args, timeout=timeout, capture_output=True, text=True)
    if result.returncode:
        raise ValueError(result.stderr[-2000:] or 'FFmpeg command failed')
    return result


def _number(value):
    result = float(value)
    return result if math.isfinite(result) else None


def _audio_metrics(log):
    # Only use the final summary, never the running 100ms measurements.
    summary = log.rsplit('Summary:', 1)[-1]
    loud = re.search(r'Integrated loudness:\s*I:\s*(' + NUMBER + r')\s*LUFS', summary)
    peak = re.search(r'True peak:\s*Peak:\s*(' + NUMBER + r')\s*dBFS', summary)
    return (_number(loud[1]) if loud else None,
            _number(peak[1]) if peak else None)


def _pcm_window_db(path: Path, sr: int = 16000, win_sec: float = DUCKING_WINDOW_SEC, speech_band: bool = True, timeout: float = 120.0) -> list[float]:
    """Decode audio (optionally 300-4000 Hz speech-band filtered) to 16kHz mono s16le and compute per-window (0.25s) RMS dBFS (E02)."""
    af = ['-af', 'highpass=f=300,lowpass=f=4000'] if speech_band else []
    proc = run_bounded_subprocess(
        ['ffmpeg', '-hide_banner', '-nostdin', '-v', 'error', '-i', str(path),
         '-vn', *af, '-ac', '1', '-ar', str(sr), '-f', 's16le', 'pipe:1'],
        timeout=timeout, capture_output=True, text=False,
    )
    if proc.returncode != 0:
        raise ValueError(proc.stderr.decode('utf-8', 'replace')[-500:] or 'PCM decode failed')
    samples = array.array('h')
    samples.frombytes(proc.stdout[:len(proc.stdout) - (len(proc.stdout) % 2)])
    win = max(1, int(sr * win_sec))
    out = []
    for i in range(0, len(samples), win):
        chunk = samples[i:i + win]
        if len(chunk) < win // 2:
            break
        mean_sq = sum(x * x for x in chunk) / len(chunk)
        rms = math.sqrt(mean_sq) / 32768.0
        db = 20.0 * math.log10(rms) if rms > 1e-9 else -120.0
        out.append(round(db, 3))
    return out


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * pct
    lo = int(math.floor(pos))
    hi = min(len(sorted_vals) - 1, int(math.ceil(pos)))
    return round(sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo), 3)


def check_vo_ducking_windows(
    vo_path: Path,
    bgm_path: Path,
    min_advantage_db: float = 10.0,
    timeout: float = 120.0,
    intentional_swells=None,
    transient_tolerance: float = 0.02,
) -> dict:
    """Measure speech-band (300-4000 Hz) VO-active advantage over BGM across 0.25s windows with 2% transient tolerance."""
    win_s = DUCKING_WINDOW_SEC
    swells = []
    for iv in (intentional_swells or []):
        if isinstance(iv, dict) and 'start' in iv and 'end' in iv:
            swells.append((float(iv['start']), float(iv['end'])))
        elif isinstance(iv, (list, tuple)) and len(iv) == 2:
            swells.append((float(iv[0]), float(iv[1])))
    vo_w = _pcm_window_db(vo_path, win_sec=win_s, speech_band=True, timeout=timeout)
    bgm_w = _pcm_window_db(bgm_path, win_sec=win_s, speech_band=True, timeout=timeout)
    if len(vo_w) != len(bgm_w):
        raise ValueError(f'Stem window counts differ ({len(vo_w)} vs {len(bgm_w)}); realign before measuring')
    n = len(vo_w)
    if n == 0:
        raise ValueError('No measurable audio windows in VO/BGM stems')
    if max(bgm_w) <= -90.0:
        raise ValueError('BGM stem is silent (max <= -90 dBFS). Verify routing rather than claiming ducking.')
    max_vo = max(vo_w[:n])
    gate = max(-50.0, max_vo - 24.0)
    active = []
    bad = []
    margins = []
    for idx in range(n):
        t0, t1 = idx * win_s, (idx + 1) * win_s
        if any(s0 <= t0 and t1 <= s1 for s0, s1 in swells):
            continue
        vdb, bdb = vo_w[idx], bgm_w[idx]
        if vdb >= gate:
            active.append((idx, vdb, bdb))
            margin = round(vdb - bdb, 3)
            margins.append(margin)
            if (vdb - bdb) < min_advantage_db - 1e-6:
                bad.append({'window': idx, 'start_s': round(t0, 3), 'vo_db': vdb, 'bgm_db': bdb, 'margin_db': margin})
    if not active:
        raise ValueError('VO stem contains no measurable narration above active gate')
    sorted_m = sorted(margins)
    median_duck = _percentile(sorted_m, 0.50)
    p90_duck = _percentile(sorted_m, 0.90)
    p10_duck = _percentile(sorted_m, 0.10)
    allowed_bad = int(math.floor(len(active) * max(0.0, float(transient_tolerance))))
    passed = (median_duck is not None and median_duck >= min_advantage_db - 1e-6 and len(bad) <= allowed_bad)
    return {
        'window_s': win_s,
        'speech_band_hz': [300, 4000],
        'active_gate_dbfs': round(gate, 3),
        'windows': n,
        'active_windows': len(active),
        'min_duck_db': min(margins) if margins else None,
        'median_duck_db': median_duck,
        'p90_duck_db': p90_duck,
        'p10_duck_db': p10_duck,
        'bad_windows': bad,
        'min_advantage_db': min_advantage_db,
        'passed': passed,
    }


def _intervals(log, name, duration):
    events = re.finditer(name + r'_(start|end):\s*(' + NUMBER + ')', log)
    result, opened = [], {}
    for event in events:
        prefix = log[log.rfind('\n', 0, event.start()) + 1:event.start()]
        label = re.search(r'\[([^\]]+)\]', prefix)
        key = label[1] if label else ''
        value = float(event[2])
        if event[1] == 'start':
            opened[key] = value
        elif key in opened:
            result.append([max(0.0, opened.pop(key)), min(duration, value)])
    for start in opened.values():
        result.append([max(0.0, start), duration])
    return result


def _covered(interval, allowances, epsilon):
    cursor, end = interval
    for start, stop in sorted(allowances):
        if stop < cursor:
            continue
        if start > cursor + epsilon:
            return False
        cursor = max(cursor, stop)
        if cursor >= end - epsilon:
            return True
    return cursor >= end - epsilon


def _timestamp(value):
    h, m, s, ms = (int(x) for x in re.split('[:,]', value))
    if m >= 60 or s >= 60:
        raise ValueError('SRT minutes and seconds must be < 60')
    return h * 3600 + m * 60 + s + ms / 1000


def visible_chars(text: str) -> int:
    """Count NFC visible characters excluding combining (M*) and control (C*) marks (E04)."""
    return sum(unicodedata.category(c)[0] not in ('M', 'C') for c in unicodedata.normalize('NFC', text))


def _captions(path, duration, config):
    raw = path.read_text(encoding='utf-8-sig').replace('\r\n', '\n').replace('\r', '\n').strip()
    if not raw:
        raise ValueError('SRT is empty')
    cues = []
    pattern = re.compile(r'^(\d{2,}:[0-5]\d:[0-5]\d,\d{3}) --> (\d{2,}:[0-5]\d:[0-5]\d,\d{3})$')
    for index, block in enumerate(re.split(r'\n\s*\n', raw), 1):
        lines = block.splitlines()
        if len(lines) < 3 or lines[0] != str(index):
            raise ValueError('SRT needs sequential positive cue numbers and text')
        match = pattern.fullmatch(lines[1])
        if not match:
            raise ValueError('Invalid SRT timestamp syntax')
        start, end = map(_timestamp, match.groups())
        if any('-->' in line for line in lines[2:]):
            raise ValueError('Unexpected timestamp within cue; separate cues by a blank line')
        body_lines = [re.sub(r'<[^>]+>', '', line).strip() for line in lines[2:]]
        nonempty_lines = [l for l in body_lines if l]
        plain = ' '.join(nonempty_lines).strip()
        if end <= start or not plain:
            raise ValueError('SRT cue must have positive duration and nonempty text')
        chars = visible_chars(plain)
        cues.append(dict(
            start=start, end=end, text=plain, lines=len(nonempty_lines),
            chars=chars, cps=round(chars / (end - start), 4),
        ))
    return cues


def check(root: Path) -> tuple[list[dict], dict]:
    """Return report rows and {**edit_manifest, metrics: {...}, brief: brief}."""
    root = Path(root)
    checks, metrics, brief, manifest = [], {}, {}, {}

    def add(name, passed, measured, threshold, message=''):
        checks.append(row('CHK_VIDEO_' + name, bool(passed), measured, threshold, message))

    try:
        brief = load(local(root, '01_brief/brief.json'))
        manifest = load(local(root, '04_edit/edit_manifest.json'))
        if not isinstance(brief, dict) or not isinstance(manifest, dict):
            raise ValueError('brief and edit manifest must be JSON objects')
        config = {**DEFAULTS, **brief.get('video_checks', {})}
        for key, default in DEFAULTS.items():
            if isinstance(default, bool):
                if not isinstance(config[key], bool):
                    raise ValueError(key + ' must be boolean')
            elif isinstance(config[key], bool) or not isinstance(config[key], (int, float)) or not math.isfinite(config[key]):
                raise ValueError(key + ' must be a finite number')
        if (set(config) != set(DEFAULTS) or config['lufs_min'] > config['lufs_max'] or config['min_fps'] < 30
                or config['true_peak_max'] > -1 or config['max_silence'] > 2.5 or config['timeline_epsilon'] > 0.1
                or any(config[k] < 0 for k in ('max_silence', 'black_min_duration', 'freeze_min_duration', 'freeze_noise', 'timeline_epsilon', 'stream_align_sec'))
                or config['max_caption_cps'] <= 0 or config['max_caption_lines'] < 1
                or any(not 0 <= config[k] <= 1 for k in ('black_pixel_threshold', 'black_picture_threshold', 'hook_similarity_min'))):
            raise ValueError('Invalid video_checks limits')
        width, height = dimensions(brief)
        minimum, maximum = bounds(brief)
        video = local(root, '04_edit/final_video.mp4')
        probe = json.loads(_run(['ffprobe', '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(video)], timeout=60.0).stdout)
        videos = [s for s in probe['streams'] if s['codec_type'] == 'video']
        audios = [s for s in probe['streams'] if s['codec_type'] == 'audio']
        if not videos:
            raise ValueError('Video stream is missing')
        v = videos[0]
        duration = float(probe['format']['duration'])
        if not math.isfinite(duration) or duration <= 0:
            raise ValueError('Video duration must be positive and finite')
        rate = v.get('avg_frame_rate', '0/1').split('/')
        fps = float(rate[0]) / float(rate[1]) if len(rate) == 2 and float(rate[1]) else 0
        metrics.update(width=v['width'], height=v['height'], fps=fps, duration=duration,
                       video_streams=len(videos), audio_streams=len(audios),
                       video_codec=v.get('codec_name'), audio_codec=audios[0].get('codec_name') if audios else None)
        add('INPUTS', True, 'decoded required JSON and probed video', 'valid files')
        add('RESOLUTION', (v['width'], v['height']) == (width, height), [v['width'], v['height']], [width, height])
        sar = v.get('sample_aspect_ratio', '1:1')
        rotation = next((float(s['rotation']) for s in v.get('side_data_list', []) if 'rotation' in s),
                        float(v.get('tags', {}).get('rotate', 0)))
        target_ratio = '9:16' if width < height else '16:9'
        dar = v.get('display_aspect_ratio', target_ratio)
        # KQE-07: require upright orientation (rotation % 360 == 0), rejecting 180-deg inverted exports.
        add('ASPECT', sar == '1:1' and dar == target_ratio and rotation % 360 == 0,
            {'sar': sar, 'dar': dar, 'rotation': rotation}, target_ratio + ' display, square pixels')
        add('FPS', fps >= config['min_fps'], fps, {'min': config['min_fps']})
        if av_review.required(manifest) or av_review.required(brief):
            add('V4_CADENCE', abs(fps-60) <= .061, fps, '60 fps (including 60000/1001); inspect real motion too')
        # E03: Exact 1 video + 1 audio stream and per-stream 80 ms start/duration alignment
        add('STREAMS', len(videos) == 1 and len(audios) == 1,
            {'video': len(videos), 'audio': len(audios)}, {'video': 1, 'audio': 1})
        add('CODECS', v.get('codec_name') == 'h264' and bool(audios) and all(a.get('codec_name') == 'aac' for a in audios),
            {'video': v.get('codec_name'), 'audio': [a.get('codec_name') for a in audios]}, {'video': 'h264', 'audio': 'aac'})
        align_tol = config['stream_align_sec']
        align_issues = []
        stream_timing = {}
        for label, s_obj in [('video', v)] + ([('audio', audios[0])] if audios else []):
            s_start = float(s_obj.get('start_time', 0.0) or 0.0)
            s_dur = float(s_obj.get('duration', duration) or duration)
            stream_timing[label] = (s_start, s_dur)
            if abs(s_start) > align_tol or abs(s_dur - duration) > align_tol:
                align_issues.append({'stream': label, 'start_time': s_start, 'duration': s_dur, 'container_duration': duration})
        if 'video' in stream_timing and 'audio' in stream_timing:
            vs, vd = stream_timing['video']
            as_, ad = stream_timing['audio']
            if abs(vs - as_) > align_tol or abs(vd - ad) > align_tol:
                align_issues.append({'pair': 'video_vs_audio', 'start_diff': round(abs(vs - as_), 6), 'duration_diff': round(abs(vd - ad), 6)})
        add('AV_ALIGNMENT', not align_issues, align_issues if align_issues else 'aligned',
            f'start_time and duration within {int(align_tol * 1000)} ms')
        add('DURATION', minimum <= duration <= maximum, duration, {'min': minimum, 'max': maximum})
        # E15: Enforce edit_manifest format and duration bounds consistency with 01_brief/brief.json
        brief_sync_errs = []
        brief_plat = platform_of(brief)
        if 'format' in manifest and manifest['format'] is not None:
            try:
                if normalize_platform(manifest['format']) != brief_plat:
                    brief_sync_errs.append(f"manifest.format={manifest['format']!r} != brief={brief_plat!r}")
            except (KeyError, ValueError, TypeError):
                brief_sync_errs.append(f"invalid manifest.format={manifest['format']!r}")
        if 'min_duration' in manifest and manifest['min_duration'] is not None:
            m_lo = manifest['min_duration']
            if isinstance(m_lo, bool) or not isinstance(m_lo, (int, float)) or not math.isfinite(m_lo) or m_lo < minimum - 1e-6:
                brief_sync_errs.append(f'manifest.min_duration={m_lo} loosens brief min={minimum}')
        if 'max_duration' in manifest and manifest['max_duration'] is not None:
            m_hi = manifest['max_duration']
            if isinstance(m_hi, bool) or not isinstance(m_hi, (int, float)) or not math.isfinite(m_hi) or m_hi > maximum + 1e-6:
                brief_sync_errs.append(f'manifest.max_duration={m_hi} exceeds brief max={maximum}')
        if brief_sync_errs or any(k in manifest for k in ('format', 'min_duration', 'max_duration')):
            add('BRIEF_SYNC', not brief_sync_errs, brief_sync_errs if brief_sync_errs else 'synced',
                {'platform': brief_plat, 'min_duration': minimum, 'max_duration': maximum})
    except SubprocessTimeoutError:
        raise
    except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError) as exc:
        add('INPUTS', False, str(exc), 'valid brief, edit manifest and decodable video')
        manifest = manifest if isinstance(manifest, dict) else {}
        brief = brief if isinstance(brief, dict) else {}
        return checks, {**manifest, 'metrics': metrics, 'brief': brief}

    decode_timeout = duration_timeout(duration, floor=90.0, factor=3.0, ceiling=1800.0)
    stem_timeout = duration_timeout(duration, floor=60.0, factor=2.0, ceiling=900.0)

    epsilon = config['timeline_epsilon']
    static, silence, blackouts, holds = [], [], [], []
    try:
        scenes = manifest['scenes']
        if not isinstance(scenes, list) or not scenes:
            raise ValueError('Nonempty scenes array required')
        ids, cursor = set(), 0.0
        for scene in scenes:
            sid = scene['scene_id'] if 'scene_id' in scene else scene['id']
            if not isinstance(sid, str) or not sid.strip() or sid in ids:
                raise ValueError('scene_id must be nonempty and unique')
            ids.add(sid)
            start, end = float(scene['start']), float(scene['end'])
            if not math.isfinite(start + end) or start < 0 or end <= start or abs(start - cursor) > epsilon or end > duration + epsilon:
                raise ValueError('Scenes must be ordered and fully cover video without gaps or overlaps')
            cursor = end
            for flag in ('intentional_static_illusion', 'intentional_silence', 'intentional_hold'):
                if flag in scene and not isinstance(scene[flag], bool):
                    raise ValueError(flag + ' must be boolean')
            if scene.get('intentional_static_illusion') is True:
                static.append([start, end])
            if scene.get('intentional_hold') is True:
                if (end - start) > 15.0 + epsilon:
                    raise ValueError(f'intentional_hold scene {sid} exceeds 15.0s cap ({end - start:.2f}s)')
                holds.append([start, end])
            if scene.get('intentional_silence') is True:
                silence.append([start, end])
        if abs(cursor - duration) > epsilon:
            raise ValueError('Scene timeline does not cover video tail')
        for interval in manifest.get('intentional_silences', []):
            start, end = float(interval['start']), float(interval['end'])
            if not math.isfinite(start + end) or not 0 <= start < end <= duration + epsilon:
                raise ValueError('Invalid intentional silence interval')
            silence.append([start, end])
        for interval in manifest.get('intentional_blackout_intervals', []):
            start, end = float(interval['start']), float(interval['end'])
            if not math.isfinite(start + end) or not 0 <= start < end <= duration + epsilon:
                raise ValueError('Invalid intentional blackout interval')
            blackouts.append([start, end])
        add('TIMELINE', True, scenes, 'continuous full-video coverage')
    except (ValueError, TypeError, KeyError) as exc:
        static, silence, blackouts, holds = [], [], [], []
        add('TIMELINE', False, str(exc), 'continuous full-video coverage; valid exemptions')

    try:
        vf = ('scale=320:-2,blackdetect=d={black_min_duration}:pix_th={black_pixel_threshold}:pic_th={black_picture_threshold},'
              'freezedetect=n={freeze_noise}:d={freeze_min_duration}').format(**config)
        command = ['ffmpeg', '-hide_banner', '-nostdin', '-xerror', '-threads', '1', '-i', str(video)]
        graph = ['[0:v:0]' + vf + '[v]']
        for i in range(len(audios)):
            graph.append(f'[0:a:{i}]ebur128=peak=true,silencedetect=noise=-40dB:d={config["max_silence"]}[a{i}]')
        command += ['-filter_complex_threads', '1', '-filter_complex', ';'.join(graph), '-map', '[v]']
        for i in range(len(audios)):
            command += ['-map', f'[a{i}]']
        log = _run(command + ['-f', 'null', '-'], timeout=decode_timeout).stderr
        black = [[float(a), float(b)] for a, b in re.findall(r'black_start:(' + NUMBER + r')\s+black_end:(' + NUMBER + ')', log)]
        freeze = _intervals(log, 'freeze', duration)
        silent = _intervals(log, 'silence', duration)
        pending = re.findall(r'black_start:(' + NUMBER + r')(?![\d.])', log)
        if pending and not any(abs(x[0] - float(pending[-1])) < epsilon for x in black):
            black.append([float(pending[-1]), duration])
        for name, intervals, allowed, min_length in (
                ('BLACK', black, static + blackouts, config['black_min_duration']),
                ('FREEZE', freeze, static + holds, config['freeze_min_duration']),
                ('SILENCE', silent, silence, config['max_silence'])):
            bad = [x for x in intervals if (x[1] - x[0] > min_length if name == 'SILENCE' else x[1] - x[0] >= min_length - 1e-6)
                   and not _covered(x, allowed, epsilon)]
            metrics[name.lower() + '_intervals'] = intervals
            add(name, not bad, {'detected': intervals, 'unintentional': bad}, {'min_duration': min_length, 'exemptions': allowed})
        summaries = [p for p in log.split('Summary:')[1:] if 'Integrated loudness:' in p]
        if len(summaries) > len(audios) and len(audios) > 0:
            summaries = summaries[-len(audios):]
        audio_values = [_audio_metrics('Summary:' + part) for part in summaries]
        loudnesses = [x[0] for x in audio_values]
        peaks = [x[1] for x in audio_values]
        metrics['integrated_lufs'] = loudnesses[0] if loudnesses else None
        metrics['true_peak_dbtp'] = peaks[0] if peaks else None
        if len(loudnesses) > 1:
            metrics['stream_integrated_lufs'] = loudnesses
            metrics['stream_true_peak_dbtp'] = peaks
        add('LOUDNESS', len(audio_values) == len(audios) and bool(audios) and all(x is not None and config['lufs_min'] <= x <= config['lufs_max'] for x in loudnesses),
            loudnesses, {'min': config['lufs_min'], 'max': config['lufs_max']})
        add('TRUE_PEAK', len(audio_values) == len(audios) and bool(audios) and all(x is not None and x <= config['true_peak_max'] for x in peaks),
            peaks, {'max_dbtp': config['true_peak_max']})
        add('DECODE', True, 'all frames/audio decoded', 'FFmpeg exit 0')
    except SubprocessTimeoutError:
        raise
    except FileNotFoundError as exc:
        if getattr(exc, 'filename', None) in ('ffmpeg', 'ffprobe', 'fc-match'):
            add('DECODE', False, f'OperationalError: missing binary ({exc.filename})', 'successful complete video/audio decode')
        else:
            add('DECODE', False, str(exc), 'successful complete video/audio decode')
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        add('DECODE', False, str(exc), 'successful complete video/audio decode')

    # E04: Unified SRT check (<=20 CPS default, <=2 lines, NFC visible chars)
    try:
        cues = _captions(local(root, '04_edit/captions.srt'), duration, config)
        metrics['caption_count'] = len(cues)
        metrics['max_caption_cps'] = max(c['cps'] for c in cues)
        metrics['max_caption_lines'] = max(c['lines'] for c in cues)
        add('SRT_SYNTAX', True, len(cues), 'valid nonempty UTF-8 SRT')
        add('SRT_OVERLAP', all(a['end'] <= b['start'] for a, b in zip(cues, cues[1:])),
            [[c['start'], c['end']] for c in cues], 'ordered, nonoverlapping cues')
        add('SRT_BOUNDS', all(c['end'] <= duration for c in cues), max(c['end'] for c in cues), {'max': duration})
        add('SRT_LINES', metrics['max_caption_lines'] <= config['max_caption_lines'],
            metrics['max_caption_lines'], {'max_lines': config['max_caption_lines']})
        cps_cap = float(config['max_caption_cps'])
        sustained_hard_cap = max(24.0, cps_cap + 4.0)
        hard_cps_bad = [c for c in cues if c['cps'] > sustained_hard_cap or ((c['end'] - c['start']) >= 1.0 and c['cps'] > cps_cap)]
        kinetic_cps_warn = [c for c in cues if (c['end'] - c['start']) < 1.0 and cps_cap < c['cps'] <= sustained_hard_cap]
        cps_msg = (
            f'WARNING: {len(kinetic_cps_warn)} short (<1.0s) kinetic cue(s) in {cps_cap:g}-{sustained_hard_cap:g} CPS range'
            if kinetic_cps_warn and not hard_cps_bad else ''
        )
        add('SRT_CPS', not hard_cps_bad,
            metrics['max_caption_cps'],
            {'max_sustained': cps_cap, 'max_kinetic_short_1s': sustained_hard_cap},
            cps_msg)
    except (ValueError, OSError, UnicodeError) as exc:
        add('SRT_SYNTAX', False, str(exc), 'valid nonempty UTF-8 SRT')

    # E02: Per-window VO-active ducking (>=10 dB) + integrated LUFS diagnostic
    has_stems = isinstance(manifest.get('stems'), dict) and bool(manifest.get('stems'))
    needs_pair = manifest.get('has_vo') is True and manifest.get('has_bgm') is True
    if 'audio_manifest' in manifest or has_stems or needs_pair:
        try:
            stems = manifest.get('audio_manifest') if 'audio_manifest' in manifest else manifest.get('stems')
            if isinstance(stems, str):
                stems = load(local(root / '04_edit', stems))
            if not isinstance(stems, dict):
                raise ValueError('VO and BGM declared without stem paths')
            values = {}
            stem_paths = {}
            for name, aliases in (('voice', ('voice', 'vo')), ('bgm', ('bgm',))):
                raw_stem = next((stems[k] for k in aliases if k in stems), None)
                if raw_stem is None:
                    raise KeyError(name)
                path = local(root / '04_edit', raw_stem)
                stem_paths[name] = path
                stem_probe = json.loads(_run(['ffprobe', '-v', 'error', '-show_format', '-show_streams', '-of', 'json', str(path)], timeout=60.0).stdout)
                stem_streams = [st for st in stem_probe.get('streams', []) if st.get('codec_type') == 'audio']
                stem_start = float((stem_streams[0] if stem_streams else stem_probe.get('format', {})).get('start_time', 0.0) or 0.0)
                if abs(stem_start) > 0.025:
                    raise ValueError(f'{name} stem must start at 0s (got start_time={stem_start}s)')
                if abs(float(stem_probe['format']['duration']) - duration) > epsilon:
                    raise ValueError(name + ' stem must cover whole video')
                values[name] = _audio_metrics(_run(['ffmpeg', '-nostdin', '-hide_banner', '-i', str(path), '-vn', '-af', 'ebur128=peak=true', '-f', 'null', '-'], timeout=stem_timeout).stderr)[0]
                if values[name] is None:
                    raise ValueError(name + ' stem has no finite integrated loudness')
            limit = float(stems.get('max_bgm_relative_db', config['max_bgm_relative_db']))
            if not math.isfinite(limit) or limit > 0:
                raise ValueError('max_bgm_relative_db must be finite and <= 0')
            relative = values['bgm'] - values['voice']
            ducking = check_vo_ducking_windows(stem_paths['voice'], stem_paths['bgm'], min_advantage_db=abs(limit), timeout=stem_timeout)
            metrics['bgm_relative_db'] = relative
            metrics['stem_lufs'] = values
            metrics['ducking'] = ducking
            metrics['min_duck_db'] = ducking['min_duck_db']
            passed_balance = (relative <= limit) and ducking['passed']
            add('AUDIO_BALANCE', passed_balance,
                {'integrated_relative_db': round(relative, 3), 'min_duck_db': ducking['min_duck_db'],
                 'ducking_bad_windows': len(ducking['bad_windows'])},
                {'max_bgm_relative_db': limit, 'min_vo_window_advantage_db': abs(limit)},
                f'Speech-band (300-4000 Hz, {DUCKING_WINDOW_SEC:g}s windows, median/p90) VO-active ducking + integrated stem LUFS diagnostic')
        except SubprocessTimeoutError:
            raise
        except FileNotFoundError as exc:
            if getattr(exc, 'filename', None) in ('ffmpeg', 'ffprobe', 'fc-match'):
                add('AUDIO_BALANCE', False, f'OperationalError: missing binary ({exc.filename})', 'valid, full-duration stems and BGM below voice')
            else:
                add('AUDIO_BALANCE', False, str(exc), 'valid, full-duration stems and BGM below voice')
        except (ValueError, TypeError, KeyError, OSError, subprocess.SubprocessError) as exc:
            add('AUDIO_BALANCE', False, str(exc), 'valid, full-duration stems and BGM below voice')

    if 'hook_transcript' in manifest or config['require_hook_transcript']:
        try:
            hook = manifest['hook_transcript']
            def normalize(s):
                if not isinstance(s, str) or not s.strip():
                    raise ValueError('expected and observed hook text must be nonempty strings')
                return re.findall(r'\w+', s.casefold())
            expected_toks, observed_toks = normalize(hook['expected']), normalize(hook['observed'])
            if not expected_toks or not observed_toks:
                raise ValueError('Hook transcript must contain words')
            similarity = difflib.SequenceMatcher(None, expected_toks, observed_toks, autojunk=False).ratio()
            metrics['hook_similarity'] = similarity
            add('HOOK_TRANSCRIPT', similarity >= config['hook_similarity_min'], similarity,
                {'min': config['hook_similarity_min']},
                'Comparison of supplied transcript only; NOT automatic speech recognition')
        except (ValueError, TypeError, KeyError) as exc:
            add('HOOK_TRANSCRIPT', False, str(exc), 'supplied expected/observed first-hook transcript')

    # E01 / E11: Validate per-asset stock intervals, map_records, and custom_geometry if declared
    if 'asset_usage' in manifest and manifest['asset_usage'] is not None:
        au = manifest['asset_usage']
        au_errs = []
        if not isinstance(au, list):
            au_errs.append('asset_usage must be a list')
        else:
            for idx, item in enumerate(au):
                if not isinstance(item, dict):
                    au_errs.append(f'asset_usage[{idx}] must be an object')
                    continue
                for req_k in ('asset_id', 'scene_id', 'evidence'):
                    if not text(item.get(req_k)):
                        au_errs.append(f'asset_usage[{idx}].{req_k} required')
                tag = item.get('factual_or_illustrative')
                if tag not in FACTUAL_TAGS:
                    au_errs.append(f'asset_usage[{idx}].factual_or_illustrative must be in {sorted(FACTUAL_TAGS)}')
                if 'source_in' in item or 'source_out' in item:
                    si, so = item.get('source_in'), item.get('source_out')
                    if (isinstance(si, bool) or isinstance(so, bool)
                            or not isinstance(si, (int, float)) or not isinstance(so, (int, float))
                            or not (math.isfinite(si) and math.isfinite(so) and 0 <= si < so)):
                        au_errs.append(f'asset_usage[{idx}] invalid source_in/source_out interval')
        add('ASSET_USAGE', not au_errs, au_errs if au_errs else len(au) if isinstance(au, list) else 0,
            'valid asset_usage items with asset_id, scene_id, factual_or_illustrative, evidence, and valid stock intervals')

    if 'map_records' in manifest and manifest['map_records']:
        mr = manifest['map_records']
        mr_errs = []
        if not isinstance(mr, list):
            mr_errs.append('map_records must be a list')
        else:
            for idx, item in enumerate(mr):
                if not isinstance(item, dict):
                    mr_errs.append(f'map_records[{idx}] must be an object')
                    continue
                for req_k in ('source_version', 'projection_or_scale', 'disputed_boundary_treatment'):
                    if not text(item.get(req_k)):
                        mr_errs.append(f'map_records[{idx}].{req_k} required')
        add('MAP_RECORDS', not mr_errs, mr_errs if mr_errs else len(mr) if isinstance(mr, list) else 0,
            'map_records require source_version, projection_or_scale, disputed_boundary_treatment')

    if 'custom_geometry' in manifest and manifest['custom_geometry']:
        cg = manifest['custom_geometry']
        cg_errs = []
        if not isinstance(cg, list):
            cg_errs.append('custom_geometry must be a list')
        else:
            for idx, item in enumerate(cg):
                if not isinstance(item, dict):
                    cg_errs.append(f'custom_geometry[{idx}] must be an object')
                    continue
                if not text(item.get('spec')):
                    cg_errs.append(f'custom_geometry[{idx}].spec required')
                pframes = item.get('proof_frames')
                if not isinstance(pframes, list) or not pframes:
                    cg_errs.append(f'custom_geometry[{idx}].proof_frames nonempty list required')
                else:
                    for pf in pframes:
                        try:
                            p = local(root / '04_edit', pf)
                            if not p.is_file():
                                cg_errs.append(f'custom_geometry[{idx}] missing proof frame {pf}')
                        except ValueError as exc:
                            cg_errs.append(f'custom_geometry[{idx}] invalid proof frame {pf}: {exc}')
        add('CUSTOM_GEOMETRY', not cg_errs, cg_errs if cg_errs else len(cg) if isinstance(cg, list) else 0,
            'custom_geometry requires spec and existing local proof_frames')

    # E01 / E11: Candidate-bound 6-field independent edit review (04_edit/edit_review.json)
    candidate_digest = compute_edit_candidate_digest(root)
    metrics['candidate_digest'] = candidate_digest
    review_path = root / '04_edit/edit_review.json'
    needs_av = av_review.required(manifest) or av_review.required(brief)
    require_review = bool(needs_av or brief.get('require_edit_review') or manifest.get('require_edit_review'))
    if require_review or review_path.exists():
        uses_3d = bool(manifest.get('uses_3d', False))
        template = {
            'candidate_digest': candidate_digest,
            'reviewer': '',
            **{k: {'status': None, 'evidence': ''} for k in EDIT_REVIEW_FIELDS},
        }
        if needs_av:
            template['multimodal_av_check'] = av_review.checklist(_sha256_file(video))
        try:
            save(root / '04_edit/edit_review_template.json', template)
        except OSError:
            pass
        if not review_path.exists():
            checks.append(row('CHK_VIDEO_EDIT_REVIEW', False, 'PENDING_REVIEW',
                              f'04_edit/edit_review.json bound to candidate_digest={candidate_digest}',
                              'Obtain independent 6-field edit review from 04_edit/edit_review_template.json.',
                              kind='reviewer', origin='core'))
        else:
            try:
                rev = load(review_path)
                if not isinstance(rev, dict):
                    raise ValueError('edit_review.json must be a JSON object')
                has_cd = 'candidate_digest' in rev
                has_legacy = 'candidate' in rev
                if has_cd and has_legacy and rev.get('candidate_digest') != rev.get('candidate'):
                    rev_candidate = None
                else:
                    rev_candidate = rev.get('candidate_digest') if has_cd else rev.get('candidate')
                if rev_candidate != candidate_digest:
                    checks.append(row('CHK_VIDEO_EDIT_REVIEW', False, 'STALE_CANDIDATE',
                                      f'candidate_digest={candidate_digest}',
                                      'edit_review.json does not match current candidate; re-review after changes.',
                                      kind='reviewer', origin='core'))
                else:
                    reviewer = rev.get('reviewer')
                    editor = manifest.get('editor', '')
                    pending_errs = []
                    failed_fields = []
                    if not text(reviewer) or (text(editor) and reviewer.strip().casefold() == editor.strip().casefold()):
                        pending_errs.append('reviewer must be nonempty and distinct from manifest.editor')
                    for fk in EDIT_REVIEW_FIELDS:
                        item = rev.get(fk)
                        allowed = ('PASS', 'FAIL') if (fk != 'rig_cleanliness' or uses_3d) else ('PASS', 'FAIL', 'NA')
                        if not isinstance(item, dict) or item.get('status') not in allowed or not text(item.get('evidence')):
                            pending_errs.append(f'{fk} incomplete')
                        elif item['status'] == 'FAIL':
                            failed_fields.append(f"{fk}: {item['evidence']}")
                    if needs_av or 'multimodal_av_check' in rev:
                        av_pending, av_failed = av_review.validate(
                            rev.get('multimodal_av_check'), _sha256_file(video), editor)
                        pending_errs.extend(av_pending)
                        failed_fields.extend(av_failed)
                        metrics['multimodal_av_check'] = ('PENDING' if av_pending else 'FAIL' if av_failed else 'COMPLETE')
                    if pending_errs:
                        checks.append(row('CHK_VIDEO_EDIT_REVIEW', False, pending_errs,
                                          'distinct reviewer + all 6 edit review fields with evidence',
                                          'Complete independent review and any required full MP4 watch/listen evidence.', kind='reviewer', origin='core'))
                    else:
                        checks.append(row('CHK_VIDEO_EDIT_REVIEW', True, reviewer, f'candidate_digest={candidate_digest}',
                                          'Candidate-bound 6-field independent edit review verified.',
                                          kind='reviewer', origin='core'))
                        checks.append(row('CHK_VIDEO_EDIT_REVIEW_VERDICT', not failed_fields,
                                          failed_fields if failed_fields else 'all 6 fields passed',
                                          'no FAIL verdicts in 04_edit/edit_review.json',
                                          'Repair rejected edit review items before retrying.',
                                          kind='reviewer', origin='core'))
            except (OSError, ValueError, TypeError) as exc:
                checks.append(row('CHK_VIDEO_EDIT_REVIEW', False, str(exc),
                                  'valid 04_edit/edit_review.json', kind='reviewer', origin='core'))

    metrics['detector_profile'] = {
        'blackdetect': {'d': config['black_min_duration'], 'pix_th': config['black_pixel_threshold'], 'pic_th': config['black_picture_threshold']},
        'freezedetect': {'n': config['freeze_noise'], 'd': config['freeze_min_duration']},
        'silencedetect': {'noise_db': -40, 'd': config['max_silence']},
        'ducking_window_s': DETECTOR_PROFILE['ducking_window_s'],
    }
    metrics['limits'] = config
    return checks, {**manifest, 'metrics': metrics, 'brief': brief}
