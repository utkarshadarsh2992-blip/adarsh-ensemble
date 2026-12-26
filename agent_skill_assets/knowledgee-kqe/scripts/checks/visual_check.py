"""Deterministic image checks & unified visual contract (V01-V07).

Optional brief.visual_checks overrides: min_stddev (3), near_black_mean (8),
near_black_fraction (.98), black_pixel_max (12), safe_zone_width (.26),
safe_zone_height (.20), edge_delta (30), max_edge_fraction (.18).
The bottom-right crop uses adjacent grayscale pixel differences at native
resolution. It flags dense texture, not reliably text or object placement.
Cover/thumbnail dimensions, text limit and strict decimal 2 MB cap are hard limits.
"""
from pathlib import Path
import hashlib
import io
import json
import math
import re
import subprocess
import time
import warnings

from PIL import Image, ImageChops, ImageStat
from kqe_paths import (
    SubprocessTimeoutError, digest, dimensions, load, local, platform_of,
    row, run_bounded_subprocess, save, text, words,
)

AUDIT_SCENE_KEYS = ('script_match', 'continuity', 'anatomy_and_artifacts', 'exact_text',
                    'safe_zones', 'composition_and_accuracy', 'rights')
AUDIT_COVER_KEYS = ('title_match', 'scene_one_frames_1_3', 'continuity_and_anatomy',
                    'exact_text', 'mobile_readability', 'safe_zones', 'rights')


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def compute_visual_snapshot(root: Path, manifest: dict) -> str:
    """Bind visual audit to brief, SEO, script, manifest, every asset file, and shared/brand/ (V10)."""
    hashes = {}
    for rel in ('01_brief/brief.json', '01_brief/seo_package.json',
                '02_script/script.json', '03_visuals/asset_manifest.json'):
        p = root / rel
        if p.is_file() and not p.is_symlink():
            hashes[rel] = _file_sha256(p)
    vis_dir = root / '03_visuals'
    if vis_dir.is_dir():
        for p in sorted(vis_dir.rglob('*')):
            if (p.is_file() and not p.is_symlink()
                    and p.name not in ('visual_audit.json', 'review_template.json', 'kqe_visual_report.json')):
                hashes[str(p.relative_to(root))] = _file_sha256(p)
    for prefix, bdir in (('channel_brand', root.parent / 'shared/brand'), ('video_brand', root / 'shared/brand')):
        if bdir.is_dir() and not bdir.is_symlink():
            for bp in sorted(bdir.rglob('*')):
                if bp.is_file() and not bp.is_symlink():
                    hashes[f'{prefix}/{bp.relative_to(bdir)}'] = _file_sha256(bp)
    return digest(hashes)

CLIP_EXTS = {'.mp4', '.mov', '.webm', '.mkv', '.m4v'}
VALID_DECISIONS = {'reuse', 'adapt', 'generate', 'diagram'}
PLACEHOLDER_RE = re.compile(
    r'^\s*(?:replace\s+with|todo|tbd|placeholder|insert\s+|fill\s+in|sample\s+only|\.\.\.|n/?a)\b',
    re.I,
)

DEFAULTS = {
    'min_stddev': 3.0, 'near_black_mean': 8.0, 'max_mean': 251.0,
    'near_black_fraction': .98, 'black_pixel_max': 12,
    'safe_zone_width': .26, 'safe_zone_height': .20,
    'edge_delta': 30, 'max_edge_fraction': .18,
}


def is_placeholder(val) -> bool:
    if isinstance(val, str):
        s = val.strip()
        return (not s) or bool(PLACEHOLDER_RE.search(s))
    if isinstance(val, list):
        return (not val) or any(is_placeholder(x) for x in val)
    if isinstance(val, dict):
        return (not val) or any(is_placeholder(v) for v in val.values())
    return True


def _signals(image, config):
    rgb = image.convert('RGB')
    sample = rgb.copy()
    sample.thumbnail((256, 256))
    gray = sample.convert('L')
    histogram = gray.histogram()
    stat = ImageStat.Stat(sample)
    dark_fraction = sum(histogram[:int(config['black_pixel_max']) + 1]) / sum(histogram)
    return {
        'stddev': round(max(stat.stddev), 4),
        'mean_luma': round(ImageStat.Stat(gray).mean[0], 4),
        'black_fraction': round(dark_fraction, 6),
    }


def _clutter(image, config):
    w, h = image.size
    box = image.convert('L').crop((int(w * (1 - config['safe_zone_width'])),
                                   int(h * (1 - config['safe_zone_height'])), w, h))
    cw, ch = box.size
    if cw < 2 or ch < 2:
        return 0.0
    inner = box.crop((0, 0, cw - 1, ch - 1))
    dx = ImageChops.difference(inner, box.crop((1, 0, cw, ch - 1)))
    dy = ImageChops.difference(inner, box.crop((0, 1, cw - 1, ch)))
    edges = ImageChops.lighter(dx, dy)
    delta = config['edge_delta']
    return round(sum(v > delta for v in edges.tobytes()) / ((cw - 1) * (ch - 1)), 6)


def _scene_files(entry):
    if not isinstance(entry, dict):
        return None
    if 'file' in entry:
        f = entry.get('file')
        if not isinstance(f, str) or not f.strip():
            return None
        extra = entry.get('files')
        if extra is not None:
            if not isinstance(extra, list) or not extra or extra[0] != f:
                return None
            if not all(isinstance(x, str) and x.strip() for x in extra):
                return None
            return extra
        return [f]
    if 'files' in entry:
        fs = entry.get('files')
        if isinstance(fs, list) and bool(fs) and all(isinstance(x, str) and bool(x.strip()) for x in fs):
            return fs
        return None
    return None


def _cover_file(entry):
    if not isinstance(entry, dict):
        return None
    if 'file' in entry:
        return entry.get('file')
    return entry.get('path')


def check(root: Path) -> tuple[list[dict], dict]:
    root = Path(root)
    brief = load(root / '01_brief/brief.json')
    script = load(root / '02_script/script.json')
    manifest = load(root / '03_visuals/asset_manifest.json')
    seo_path = root / '01_brief/seo_package.json'
    seo = load(seo_path) if seo_path.exists() else None

    checks = []
    metrics = {'scenes': {}, 'thumbnails': {}, 'reels_cover': {}, 'state_review_items': []}
    context = {**manifest, 'brief': brief, 'metrics': metrics}
    config = dict(DEFAULTS)
    overrides = brief.get('visual_checks', {})
    valid_config = isinstance(overrides, dict) and not (set(overrides) - set(DEFAULTS))
    if valid_config:
        config.update(overrides)
        valid_config = all(isinstance(v, (int, float)) and not isinstance(v, bool)
                           and math.isfinite(v) and v >= 0 for v in config.values())
        valid_config = valid_config and all(0 < config[k] <= 1 for k in
                                            ('safe_zone_width', 'safe_zone_height'))
        valid_config = valid_config and all(config[k] <= 1 for k in
                                            ('near_black_fraction', 'max_edge_fraction'))
        valid_config = valid_config and config['black_pixel_max'] <= 255 and config['near_black_mean'] < config['max_mean'] <= 255
    checks.append(row('VIS_CONFIG', bool(valid_config), overrides, 'valid visual_checks configuration'))
    if not valid_config:
        config = dict(DEFAULTS)
    metrics['config'] = config

    try:
        platform = platform_of(brief)
        platform_ok = True
    except (KeyError, ValueError, TypeError):
        platform = brief.get('platform', brief.get('primary_format', brief.get('format')))
        platform_ok = False
    checks.append(row('VIS_PLATFORM', platform_ok, platform, 'shorts|reels|long_form'))
    expected = dimensions(brief) if platform_ok else (1080, 1920)

    # V04: Title-free Reels via approved visual_promise + caption/hashtags; YouTube requires title.
    if platform_ok:
        if seo is None or not isinstance(seo, dict):
            checks.append(row('VIS_SEO_PACKAGE', False, 'missing',
                              'valid 01_brief/seo_package.json required for visual QA'))
        elif platform == 'reels':
            vp = brief.get('visual_promise') or brief.get('promise') or seo.get('visual_promise')
            cap_ok = text(seo.get('caption'))
            ht = seo.get('hashtags')
            ht_ok = isinstance(ht, list) and bool(ht) and all(text(t) and re.fullmatch(r'#[^#\s]+', str(t).strip()) for t in ht)
            checks.append(row('VIS_REELS_PROMISE_SEO', text(vp) and cap_ok and ht_ok,
                              {'visual_promise': bool(text(vp)), 'caption': cap_ok, 'hashtags': ht_ok},
                              'Reels requires visual_promise/promise + nonempty caption + #hashtags (title cannot bypass)'))
        else:
            checks.append(row('VIS_YT_TITLE', text(seo.get('title')),
                              seo.get('title') if text(seo.get('title')) else 'missing',
                              'nonempty YouTube title in seo_package.json'))

    scenes = script.get('scenes', [])
    assets = manifest.get('scenes', [])
    scene_schema = isinstance(scenes, list) and bool(scenes) and all(
        isinstance(s, dict) and isinstance(s.get('scene_id'), str) and bool(s['scene_id'].strip())
        for s in scenes)
    asset_schema = isinstance(assets, list) and all(
        isinstance(a, dict) and isinstance(a.get('scene_id'), str) and bool(a['scene_id'].strip())
        and _scene_files(a) is not None for a in assets)
    checks.append(row('VIS_SCENE_SCHEMA', scene_schema and asset_schema,
                      {'script_valid': scene_schema, 'manifest_valid': asset_schema},
                      'nonempty script scenes and valid scene_id/file mappings'))

    def inspect(rel_path, key, size, thumbnail=False, media_type=None):
        result = {}
        try:
            target = local(root / '03_visuals', rel_path or '')
            exists = target.is_file()
        except (ValueError, OSError, TypeError):
            exists = False
            target = None
        checks.append(row(key + '_FILE', exists, rel_path, 'existing safe local file'))
        if not exists:
            return result
        try:
            byte_size = target.stat().st_size
            result['bytes'] = byte_size
            if thumbnail:
                checks.append(row(key + '_BYTES', byte_size < 2_000_000,
                                  byte_size, '< 2000000 bytes'))
            actual_type = 'video' if not thumbnail and target.suffix.lower() in CLIP_EXTS else 'image'
            if media_type is not None:
                checks.append(row(key + '_MEDIA_TYPE', media_type == actual_type,
                                  {'declared': media_type, 'detected': actual_type},
                                  'media_type matches decoded scene media'))
            if actual_type == 'video':
                deadline = time.monotonic() + 40
                probe = run_bounded_subprocess(
                    ['ffprobe', '-v', 'error', '-protocol_whitelist', 'file,pipe',
                     '-show_entries', 'format=format_name:stream=codec_type:stream_disposition=attached_pic',
                     '-of', 'json', str(target)],
                    timeout=40, capture_output=True, text=True, check=True)
                metadata = json.loads(probe.stdout)
                containers = set(metadata.get('format', {}).get('format_name', '').split(','))
                if not containers.intersection({'mov', 'mp4', 'matroska', 'webm'}) or not any(
                        s.get('codec_type') == 'video' and not s.get('disposition', {}).get('attached_pic')
                        for s in metadata.get('streams', [])):
                    raise ValueError('Expected a real video container with a video stream, not a renamed still')
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise SubprocessTimeoutError('Video probe exhausted its 40s budget')
                clip_dur = 0.0
                try:
                    clip_dur = float(metadata.get('format', {}).get('duration') or 0.0)
                except (TypeError, ValueError):
                    clip_dur = 0.0
                sample_fracs = (0.10, 0.50, 0.90) if clip_dur >= 0.3 else (0.0,)
                sampled_frames = []
                for frac in sample_fracs:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise SubprocessTimeoutError('Video probe exhausted its 40s budget')
                    seek_args = ['-ss', f'{clip_dur * frac:.3f}'] if frac > 0 else []
                    proc = run_bounded_subprocess(
                        ['ffmpeg', '-nostdin', '-v', 'error', '-protocol_whitelist', 'file,pipe',
                         *seek_args, '-i', str(target), '-frames:v', '1', '-f', 'image2pipe', '-vcodec', 'png', '-'],
                        timeout=rem, capture_output=True, text=False, check=True)
                    if proc.stdout:
                        with Image.open(io.BytesIO(proc.stdout)) as frame:
                            sampled_frames.append(frame.convert('RGB'))
                if not sampled_frames:
                    raise ValueError('Failed to decode sample frames from video clip')
                # Pick representative frame (lowest stddev catches mid/tail blank/flat frames)
                image = min(sampled_frames, key=lambda im: _signals(im, config)['stddev'])
                fmt_label = f'clip_{len(sampled_frames)}frames_10_50_90'
            else:
                with warnings.catch_warnings():
                    warnings.simplefilter('error', Image.DecompressionBombWarning)
                    with Image.open(target) as opened:
                        opened.verify()
                    with Image.open(target) as opened:
                        opened.load()
                        image = opened.convert('RGB')
                fmt_label = image.format or 'decoded'
            result['media_type'] = actual_type
            checks.append(row(key + '_DECODE', True, fmt_label, 'verified and fully decoded'))
        except SubprocessTimeoutError:
            raise
        except FileNotFoundError as exc:
            if getattr(exc, 'filename', None) in ('ffmpeg', 'ffprobe', 'fc-match'):
                checks.append(row(key + '_DECODE', False, f'OperationalError: missing binary ({exc.filename})', 'verified and fully decoded'))
            else:
                checks.append(row(key + '_DECODE', False, str(exc), 'verified and fully decoded'))
            return result
        except (OSError, ValueError, SyntaxError, subprocess.SubprocessError,
                Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            checks.append(row(key + '_DECODE', False, str(exc), 'verified and fully decoded'))
            return result
        result['width'], result['height'] = image.size
        checks.append(row(key + '_DIMENSIONS', image.size == tuple(size),
                          list(image.size), list(size)))
        signals = _signals(image, config)
        result.update(signals)
        checks.append(row(key + '_LOW_CONTRAST', signals['stddev'] >= config['min_stddev'],
                          signals['stddev'], {'min_stddev': config['min_stddev']},
                          'Maximum RGB channel standard deviation on a <=256px sample.'))
        dark = (signals['mean_luma'] <= config['near_black_mean'] or
                signals['black_fraction'] >= config['near_black_fraction'])
        checks.append(row(key + '_NONBLACK', not dark,
                          {'mean_luma': signals['mean_luma'], 'black_fraction': signals['black_fraction']},
                          {'mean_luma_gt': config['near_black_mean'],
                           'black_fraction_lt': config['near_black_fraction']}))
        checks.append(row(key + '_NONWHITE', signals['mean_luma'] <= config['max_mean'],
                          signals['mean_luma'], {'max_mean': config['max_mean']},
                          'Rejects blown-out near-white blank frames (mean_luma > max_mean).'))
        if thumbnail:
            result['pixel_sha256'] = hashlib.sha256(image.tobytes()).hexdigest()
            density = _clutter(image, config)
            result['duration_badge_edge_density'] = density
            checks.append(row(key + '_SAFE_ZONE', density <= config['max_edge_fraction'],
                              density, {'max_edge_fraction': config['max_edge_fraction']},
                              'Bottom-right duration_badge_edge_density heuristic only; human layout review still required.'))
        return result

    if scene_schema and asset_schema:
        script_ids = [s['scene_id'] for s in scenes]
        asset_ids = [a['scene_id'] for a in assets]
        checks.append(row('VIS_UNIQUE_SCENES', len(set(script_ids)) == len(script_ids)
                          and len(set(asset_ids)) == len(asset_ids),
                          {'script': script_ids, 'manifest': asset_ids}, 'unique scene IDs'))
        checks.append(row('VIS_NO_EXTRA_SCENES', set(asset_ids) <= set(script_ids),
                          sorted(set(asset_ids) - set(script_ids)), 'no unmapped extra scene IDs'))
        # V05: Exact ordered scene_id sequence
        checks.append(row('VIS_SCENE_ORDER', asset_ids == script_ids,
                          asset_ids, script_ids, 'manifest scenes must appear in exact script scene_id order'))

        # V05: Explicit opening_asset pointing to Scene 1's first file
        first_scene_files = _scene_files(assets[0]) if assets else None
        expected_opening = first_scene_files[0] if first_scene_files else None
        opening_asset = manifest.get('opening_asset')
        checks.append(row('VIS_OPENING_ASSET',
                          text(opening_asset) and expected_opening is not None and opening_asset == expected_opening,
                          opening_asset, expected_opening,
                          'manifest.opening_asset must explicitly equal Scene 1 first file'))

        for index, scene_id in enumerate(script_ids, 1):
            matching = [a for a in assets if a['scene_id'] == scene_id]
            key = f'VIS_SCENE_{index}'
            checks.append(row(key + '_MAPPING', len(matching) == 1, len(matching),
                              'exactly one asset for ' + scene_id))
            if len(matching) == 1:
                entry = matching[0]
                file_list = _scene_files(entry) or []
                # V07: Required non-placeholder provenance fields on every scene
                dec = entry.get('decision')
                prov_errors = []
                if dec not in VALID_DECISIONS:
                    prov_errors.append(f'decision={dec!r} not in {sorted(VALID_DECISIONS)}')
                for pf in ('lookup', 'source', 'handoff'):
                    if pf not in entry or is_placeholder(entry.get(pf)):
                        prov_errors.append(f'{pf} missing or placeholder')
                checks.append(row(key + '_PROVENANCE', not prov_errors,
                                  prov_errors if prov_errors else 'valid',
                                  'decision in reuse|adapt|generate|diagram + non-placeholder lookup, source, handoff'))

                declared_type = entry.get('media_type')
                if 'media_type' in entry:
                    checks.append(row(key + '_MEDIA_SCHEMA', declared_type in ('video', 'image'),
                                      declared_type, 'optional media_type: video|image'))
                first_result = inspect(file_list[0], key, expected, media_type=declared_type)
                metrics['state_review_items'].append({'scene_id': scene_id, 'state_index': 1, 'file': file_list[0]})
                results = [first_result]
                if len(file_list) > 1:
                    extra_results = []
                    for sub, fp in enumerate(file_list[1:], 2):
                        extra_results.append(inspect(fp, f'{key}_{sub}', expected, media_type=declared_type))
                        metrics['state_review_items'].append({'scene_id': scene_id, 'state_index': sub, 'file': fp})
                    first_result['additional_files'] = extra_results
                    results.extend(extra_results)
                roles = (entry.get('scene_role'), scenes[index - 1].get('scene_role'))
                if any(role in ('hook', 'payoff') for role in roles) and entry.get('allow_static_hook') is not True:
                    static_files = [fp for fp, res in zip(file_list, results) if res.get('media_type') == 'image']
                    if static_files:
                        checks.append(row(key + '_STATIC_CRAFT', True, static_files,
                                          'craft warning only; prefer moving footage for hook (0–4s) and payoff',
                                          'WARNING: Static hook/payoff; use real footage or explicitly set allow_static_hook: true.'))
                metrics['scenes'][scene_id] = first_result

    # V01: Separate portrait reels_cover (1080x1920, 2-3 variants) from YouTube thumbnails (1280x720)
    cover_word_counts = []
    reels_covers = manifest.get('reels_cover', [])
    rc_schema = isinstance(reels_covers, list) and all(
        isinstance(c, dict) and text(_cover_file(c)) and isinstance(c.get('text', ''), str)
        for c in reels_covers)
    if platform == 'reels':
        checks.append(row('VIS_REELS_COVER_SCHEMA', rc_schema, len(reels_covers) if isinstance(reels_covers, list) else reels_covers,
                          'list of 2-3 portrait cover objects with id, file/path, text, direction, source'))
        checks.append(row('VIS_REELS_COVER_REQUIRED', rc_schema and 2 <= len(reels_covers) <= 3,
                          len(reels_covers) if isinstance(reels_covers, list) else None,
                          '2-3 distinct portrait 1080x1920 reels_cover variants'))
        if rc_schema:
            cover_paths = [_cover_file(c) for c in reels_covers]
            rc_ids = [c.get('id') for c in reels_covers]
            rc_ids_ok = all(text(x) for x in rc_ids) and len(set(x.strip() for x in rc_ids if text(x))) == len(rc_ids)
            checks.append(row('VIS_REELS_COVER_VARIANT_IDS', rc_ids_ok, rc_ids,
                              'unique nonempty id on every reels_cover variant'))
            rc_hashes = []
            for index, cover in enumerate(reels_covers, 1):
                key = f'VIS_REELS_COVER_{index}'
                wc = words(cover.get('text', ''))
                cover_word_counts.append(wc)
                checks.append(row(key + '_TEXT', wc <= 5, wc, '<= 5 words'))
                c_prov_err = [f for f in ('direction', 'source') if f not in cover or is_placeholder(cover.get(f))]
                checks.append(row(key + '_PROVENANCE', not c_prov_err,
                                  c_prov_err if c_prov_err else 'valid',
                                  'non-placeholder direction and source'))
                res = inspect(_cover_file(cover), key, (1080, 1920), True)
                res['text_words'] = wc
                if 'pixel_sha256' in res:
                    rc_hashes.append(res['pixel_sha256'])
                metrics['reels_cover'][str(index)] = res
            paths_distinct = len(set(cover_paths)) == len(cover_paths)
            pixels_distinct = len(set(rc_hashes)) == len(rc_hashes)
            checks.append(row('VIS_REELS_COVER_DISTINCT', paths_distinct and pixels_distinct,
                              {'paths_distinct': paths_distinct, 'pixels_distinct': pixels_distinct},
                              'distinct file paths and decoded pixels across reels_cover variants'))

    thumbnails = manifest.get('thumbnails', [])
    thumb_schema = isinstance(thumbnails, list) and all(
        isinstance(t, dict) and text(_cover_file(t)) and isinstance(t.get('text', ''), str)
        for t in thumbnails)
    checks.append(row('VIS_THUMBNAIL_SCHEMA', thumb_schema, thumbnails,
                      'list of id/file/text objects'))
    yt_required = platform in ('shorts', 'long_form')
    checks.append(row('VIS_THUMBNAIL_REQUIRED',
                      thumb_schema and (not yt_required or 2 <= len(thumbnails) <= 3),
                      len(thumbnails) if isinstance(thumbnails, list) else None,
                      '2-3 variants for shorts/long_form (1280x720); optional for reels'))
    if thumb_schema and thumbnails:
        t_paths = [_cover_file(t) for t in thumbnails]
        t_ids = [t.get('id') for t in thumbnails]
        t_ids_ok = all(text(x) for x in t_ids) and len(set(x.strip() for x in t_ids if text(x))) == len(t_ids)
        checks.append(row('VIS_THUMBNAIL_VARIANT_IDS', t_ids_ok, t_ids,
                          'unique nonempty id on every thumbnail variant'))
        t_hashes = []
        for index, thumbnail in enumerate(thumbnails, 1):
            key = f'VIS_THUMBNAIL_{index}'
            wc = words(thumbnail.get('text', ''))
            cover_word_counts.append(wc)
            checks.append(row(key + '_TEXT', wc <= 5, wc, '<= 5 words'))
            t_prov_err = [f for f in ('direction', 'source') if f not in thumbnail or is_placeholder(thumbnail.get(f))]
            checks.append(row(key + '_PROVENANCE', not t_prov_err,
                              t_prov_err if t_prov_err else 'valid',
                              'non-placeholder direction and source'))
            res = inspect(_cover_file(thumbnail), key, (1280, 720), True)
            res['text_words'] = wc
            if 'pixel_sha256' in res:
                t_hashes.append(res['pixel_sha256'])
            metrics['thumbnails'][str(index)] = res
        paths_distinct = len(set(t_paths)) == len(t_paths)
        pixels_distinct = len(set(t_hashes)) == len(t_hashes)
        checks.append(row('VIS_THUMBNAIL_DISTINCT', paths_distinct and pixels_distinct,
                          {'paths_distinct': paths_distinct, 'pixels_distinct': pixels_distinct},
                          'distinct file paths and decoded pixels across thumbnail variants'))
    metrics['max_cover_text_words'] = max(cover_word_counts) if cover_word_counts else 0

    # V02 / V06 / V10: Snapshot-bound per-file/state visual_audit.json validation (binding brief + brand)
    snapshot = compute_visual_snapshot(root, manifest)
    metrics['visual_snapshot'] = snapshot
    audit_path = root / '03_visuals/visual_audit.json'
    require_audit = bool(brief.get('require_visual_audit') or manifest.get('require_visual_audit'))
    if require_audit or audit_path.exists():
        # Build per-file/state review template for V06 (including diagram/map fields where applicable)
        state_slots = {}
        for entry in (assets if isinstance(assets, list) else []):
            if not isinstance(entry, dict):
                continue
            sid = entry.get('scene_id', '')
            flist = _scene_files(entry) or []
            is_diag = entry.get('decision') == 'diagram' or bool(entry.get('is_diagram'))
            is_map = bool(entry.get('is_map'))
            for fpath in flist:
                slot = {k: None for k in AUDIT_SCENE_KEYS}
                slot['evidence'] = ''
                if is_diag:
                    slot.update({'represented_values': '', 'units': '', 'scale_reference': ''})
                if is_map:
                    slot.update({'map_source_version': '', 'disputed_boundary_note': ''})
                state_slots[f'{sid}::{fpath}'] = slot
        cover_slots = {}
        for c in (reels_covers if platform == 'reels' and isinstance(reels_covers, list) else []):
            if isinstance(c, dict) and text(c.get('id')):
                cover_slots[c['id']] = {**{k: None for k in AUDIT_COVER_KEYS}, 'evidence': ''}
        for t in (thumbnails if isinstance(thumbnails, list) else []):
            if isinstance(t, dict) and text(t.get('id')):
                cover_slots[t['id']] = {**{k: None for k in AUDIT_COVER_KEYS}, 'evidence': ''}
        template_doc = {
            'snapshot': snapshot,
            'reviewer': '',
            'opening_asset': manifest.get('opening_asset', ''),
            'opening_proof': '',
            'states': state_slots,
            'covers': cover_slots,
        }
        try:
            save(root / '03_visuals/review_template.json', template_doc)
        except OSError:
            pass

    if require_audit and not audit_path.exists():
        checks.append(row('VIS_AUDIT_REVIEW', False, 'PENDING_REVIEW',
                          f'03_visuals/visual_audit.json bound to snapshot={snapshot}',
                          'Complete independent visual review from 03_visuals/review_template.json.',
                          kind='reviewer', origin='core'))
    elif audit_path.exists():
        try:
            audit = load(audit_path)
            if not isinstance(audit, dict):
                raise ValueError('visual_audit.json must be a JSON object')
            if (require_audit or 'snapshot' in audit) and audit.get('snapshot') != snapshot:
                checks.append(row('VIS_AUDIT_REVIEW', False, 'STALE_SNAPSHOT',
                                  f'snapshot={snapshot}',
                                  'visual_audit.json snapshot is missing or stale (brief, brand, script, manifest, or asset changed).',
                                  kind='reviewer', origin='core'))
            failed_verdicts = []
            missing_fields = []
            for section in ('scenes', 'states', 'thumbnails', 'reels_cover', 'covers'):
                block = audit.get(section)
                if isinstance(block, dict):
                    for item_id, verdicts in block.items():
                        if isinstance(verdicts, dict):
                            for vk, vv in verdicts.items():
                                if vv is False:
                                    failed_verdicts.append(f'{section}.{item_id}.{vk}')
            if require_audit:
                if not text(audit.get('reviewer')) or not text(audit.get('opening_proof')):
                    missing_fields.append('reviewer/opening_proof')
                obs_states = audit.get('states')
                if obs_states is None and isinstance(audit.get('scenes'), dict):
                    sids = [skey.split('::', 1)[0] for skey in state_slots]
                    if len(sids) == len(set(sids)) and set(audit['scenes']) == set(sids):
                        obs_states = {skey: audit['scenes'][skey.split('::', 1)[0]] for skey in state_slots}
                if not isinstance(obs_states, dict) or set(obs_states) != set(state_slots):
                    missing_fields.append('states per-file coverage')
                else:
                    for skey, req_slot in state_slots.items():
                        entry_v = obs_states.get(skey)
                        if not isinstance(entry_v, dict) or not text(entry_v.get('evidence')):
                            missing_fields.append(f'states.{skey}.evidence')
                            continue
                        for rk, rv in req_slot.items():
                            if rk == 'evidence':
                                continue
                            if rv is None and entry_v.get(rk) not in (True, False):
                                missing_fields.append(f'states.{skey}.{rk}')
                            elif isinstance(rv, str) and not text(entry_v.get(rk)):
                                missing_fields.append(f'states.{skey}.{rk}')
                obs_covers = audit.get('covers') or audit.get('thumbnails') or audit.get('reels_cover')
                if cover_slots and (not isinstance(obs_covers, dict) or not set(cover_slots) <= set(obs_covers)):
                    missing_fields.append('covers coverage')
                elif cover_slots:
                    for ckey, req_cslot in cover_slots.items():
                        cv = obs_covers.get(ckey)
                        if not isinstance(cv, dict) or not text(cv.get('evidence')):
                            missing_fields.append(f'covers.{ckey}.evidence')
                            continue
                        for rk, rv in req_cslot.items():
                            if rk == 'evidence':
                                continue
                            if rv is None and cv.get(rk) not in (True, False):
                                missing_fields.append(f'covers.{ckey}.{rk}')
            if missing_fields:
                checks.append(row('VIS_AUDIT_REVIEW', False, missing_fields,
                                  'complete per-file/state visual_audit.json',
                                  'Incomplete visual_audit.json fields.', kind='reviewer', origin='core'))
            checks.append(row('VIS_AUDIT_VERDICTS', not failed_verdicts,
                              failed_verdicts if failed_verdicts else 'all passed',
                              'no rejected verdicts in 03_visuals/visual_audit.json',
                              kind='reviewer', origin='core'))
        except Exception as exc:
            checks.append(row('VIS_AUDIT_VERDICTS', False, str(exc),
                              'valid 03_visuals/visual_audit.json', kind='reviewer', origin='core'))

    return checks, context
