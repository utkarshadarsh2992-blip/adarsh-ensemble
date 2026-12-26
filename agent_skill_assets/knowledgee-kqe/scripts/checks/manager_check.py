"""Preflight for one destination per handoff (CM-01, CM-06)."""
from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
from kqe_paths import (
    PILLAR_TAXONOMY, bounds, dimensions, load, normalize_platform,
    platform_of, row, target_duration_of, text, url_rows, url_shape_rows,
)

EDITORIAL_TEXT_FIELDS = (
    'video_slug', 'channel', 'account_id', 'topic', 'audience',
    'promise', 'payoff', 'format_reason', 'research_notes', 'short_adaptation',
)

_FORMATS = {'reels': 'reel', 'shorts': 'short', 'long_form': 'long'}
_AGENTS = ('agent1', 'agent2', 'agent3', 'agent4')
_STAGE_TO_AGENT = {'manager': 'agent1', 'script': 'agent2', 'visual': 'agent3', 'video': 'agent4'}
_AGENT_TO_STAGE = {v: k for k, v in _STAGE_TO_AGENT.items()}
_DIP_RE = re.compile(r'\b(?:dip|drop(?:[- ]off)?|decline|gira|giri|girawat)\b', re.IGNORECASE)
_STAMP_RE = re.compile(
    r'^(?:(\d{1,3}):([0-5]\d)|(\d+)\s*(?:s|sec|seconds?))(?=\s|[-–—]|$)', re.IGNORECASE
)


def _mgr_digest(data) -> str:
    return hashlib.sha256(
        json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False).encode('utf-8')
    ).hexdigest()


def _agent_from_record(rec: dict) -> str:
    st = str(rec.get('stage') or '').strip().lower()
    if st in _STAGE_TO_AGENT:
        return _STAGE_TO_AGENT[st]
    ta = rec.get('target_agent')
    if isinstance(ta, int) and 1 <= ta <= 4:
        return f'agent{ta}'
    if isinstance(ta, str):
        s = ta.strip().lower()
        if s in ('1', '2', '3', '4'):
            return f'agent{s}'
        if s in _AGENTS:
            return s
        if s in _STAGE_TO_AGENT:
            return _STAGE_TO_AGENT[s]
    return 'agent1'


def _load_channel_logs(folder: Path):
    m_path, r_path = folder / 'mistake_log.json', folder / 'custom_checks.json'
    if not m_path.exists() and not r_path.exists():
        return [], []
    if not m_path.exists() or not r_path.exists():
        raise ValueError('incomplete channel mistake_log.json / custom_checks.json pair')
    raw_m = load(m_path)
    raw_r = load(r_path)
    is_central_list = (
        isinstance(raw_m, list) and isinstance(raw_r, list)
        and (any(isinstance(m, dict) and 'mistake_id' in m for m in raw_m)
             or any(isinstance(r, dict) and 'rule_id' in r for r in raw_r))
    )
    if isinstance(raw_m, dict) or isinstance(raw_r, dict) or is_central_list:
        m_list = raw_m.get('mistakes', []) if isinstance(raw_m, dict) else raw_m
        r_list = raw_r.get('rules', []) if isinstance(raw_r, dict) else raw_r
        if not isinstance(m_list, list) or not isinstance(r_list, list):
            raise ValueError('invalid central KQE mistake/rule store')
        rules_by_id = {}
        for r in r_list:
            if not isinstance(r, dict):
                raise ValueError('invalid central KQE rule record')
            rid = str(r.get('rule_id') or r.get('id') or '').strip()
            if not rid:
                raise ValueError('missing rule_id in central KQE store')
            if rid in rules_by_id:
                raise ValueError(f'duplicate rule_id: {rid}')
            rules_by_id[rid] = r
        active_rule_ids = {rid for rid, r in rules_by_id.items() if r.get('status', 'active') == 'active'}
        norm_m, norm_r = [], []
        seen_mids = set()
        for m in m_list:
            if not isinstance(m, dict):
                raise ValueError('invalid central KQE mistake record')
            mid = str(m.get('mistake_id') or m.get('id') or '').strip()
            if not mid:
                raise ValueError('missing mistake_id in central KQE store')
            if mid in seen_mids:
                raise ValueError(f'duplicate mistake_id: {mid}')
            seen_mids.add(mid)
            if m.get('status', 'active') != 'active':
                continue
            rid = str(m.get('rule_id') or '')
            if rid and rid not in active_rule_ids:
                continue
            linked_rule = rules_by_id.get(rid, {})
            linked_spec = linked_rule.get('check') if isinstance(linked_rule.get('check'), dict) else {}
            agent = _agent_from_record(m)
            raw_cat = m.get('category')
            cat = raw_cat.strip().lower() if isinstance(raw_cat, str) and raw_cat.strip() else 'production'
            fmt = str(m.get('format') or linked_rule.get('format') or linked_spec.get('format') or 'all').strip().lower()
            if fmt not in (*_FORMATS, 'all'):
                fmt = 'all'
            prevent_val = (
                m.get('prevention') or m.get('prevent') or linked_spec.get('message')
                or linked_rule.get('title') or m.get('title') or m.get('description') or ''
            )
            norm_m.append({
                'id': mid, 'mistake_id': mid, 'stage': m.get('stage') or _AGENT_TO_STAGE[agent],
                'evidence': str(m.get('evidence') or linked_spec.get('evidence') or m.get('video_slug') or m.get('video') or 'central-kqe'),
                'issue': str(m.get('issue') or m.get('description') or m.get('title') or ''),
                'prevent': str(prevent_val), 'rule_id': rid, 'confirmed': True,
                'category': cat, 'format': fmt, 'target_agent': agent,
            })
        for r in r_list:
            if not isinstance(r, dict) or r.get('status', 'active') != 'active':
                continue
            agent = _agent_from_record(r)
            enf = 'code' if (r.get('enforce') or r.get('enforcement') or 'reviewer') == 'code' else 'reviewer'
            rid = str(r.get('rule_id') or r.get('id') or '')
            spec = r.get('check') if isinstance(r.get('check'), dict) else {}
            instruction = str(spec.get('message') or r.get('instruction') or r.get('description') or r.get('title') or rid)
            fmt = str(r.get('format') or spec.get('format') or 'all').strip().lower()
            if fmt not in (*_FORMATS, 'all'):
                fmt = 'all'
            rc_target = spec.get('report_check') if isinstance(spec.get('report_check'), str) and spec.get('report_check').strip() else rid
            entry = {
                'id': rid, 'rule_id': rid, 'mistake_id': str(r.get('mistake_id') or ''),
                'stage': r.get('stage') or _AGENT_TO_STAGE[agent], 'status': 'active',
                'instruction': instruction, 'target_agent': agent, 'format': fmt,
                'enforcement': enf, 'check': spec,
                'operator': 'report_check' if enf == 'code' else None,
                'value': rc_target if enf == 'code' else None,
            }
            if isinstance(r.get('applies_to'), dict):
                entry['applies_to'] = r['applies_to']
            norm_r.append(entry)
        return norm_m, norm_r
    return raw_m, raw_r


def _item_matches_format(item: dict, fmt: str) -> bool:
    if item.get('format') not in ('all', fmt):
        return False
    scope = item.get('applies_to')
    if scope is None and isinstance(item.get('check'), dict):
        scope = item['check'].get('applies_to')
    if isinstance(scope, dict) and isinstance(scope.get('formats'), list) and scope['formats']:
        fmts = {str(f).strip().lower() for f in scope['formats']}
        if 'all' not in fmts and fmt not in fmts:
            return False
    return True


def compute_learning_context(root: Path, fmt: str, account: str) -> dict:
    """Recompute channel learning context live from shared registries & audits (CM-01)."""
    if fmt not in _FORMATS or not text(account):
        raise ValueError('invalid format/account for learning_context')
    folder = Path(root).resolve().parent / 'shared'
    mistakes, rules = _load_channel_logs(folder)
    relevant = [r for r in rules if _item_matches_format(r, fmt)]
    relevant_rids = {r.get('id') for r in relevant}
    constraints = [f"{r['id']} · {r['target_agent']}: {r['instruction']}" for r in relevant]
    audits = {}
    evidence = []
    dips = defaultdict(set)
    ids = set()
    audits_dir = folder / 'audits'
    if audits_dir.is_dir():
        for file in sorted(audits_dir.rglob('audit.json')):
            if any(part.startswith('.staging-') for part in file.relative_to(audits_dir).parts):
                continue
            marker = file.parent / '.audit_complete.json'
            if marker.exists():
                try:
                    mdata = load(marker)
                    if (
                        not isinstance(mdata, dict)
                        or mdata.get('complete') is not True
                        or not isinstance(mdata.get('files'), dict)
                        or not all((file.parent / name).is_file() for name in mdata['files'])
                    ):
                        continue
                except (OSError, ValueError, TypeError):
                    continue
            report = load(file)
            rel = str(file.relative_to(folder))
            audits[rel] = _mgr_digest(report)
            vids_list = report.get('videos')
            if not isinstance(vids_list, list):
                raise ValueError(f'{rel}: videos[] required')
            for item in vids_list:
                if not isinstance(item, dict):
                    raise ValueError(f'{rel}: invalid video')
                if item.get('account_id') != account or item.get('format') not in (fmt, _FORMATS[fmt]):
                    continue
                vid = item.get('video_id')
                review = item.get('review', {})
                if not text(vid) or not isinstance(review, dict):
                    raise ValueError(f'{rel}: invalid video_id or review')
                ids.add(vid)
                note = {k: review.get(k, '') for k in ('reference', 'interval', 'observation', 'one_change', 'success_metric')}
                if not all(isinstance(v, str) for v in note.values()):
                    raise ValueError(f'{rel}: expected review text')
                evidence.append({'audit': rel, 'video_id': vid, 'status': item.get('status'),
                                 'check_next': item.get('check_next'), **note})
                if not text(note['reference']) or not text(note['observation']):
                    continue
                second = review.get('drop_second')
                if (second is None and _DIP_RE.search(note['observation'])
                        and not re.search(r'\b(no|not|without|nahi|possible|maybe|suspected)\b',
                                          note['observation'], re.IGNORECASE)):
                    m = _STAMP_RE.match(note['interval'].strip())
                    if m:
                        second = int(m[3]) if m[3] else int(m[1]) * 60 + int(m[2])
                if second is not None:
                    if type(second) is not int or second < 0:
                        raise ValueError(f'{rel}: invalid drop_second')
                    dips[second].add(vid)
    for sec, vids in sorted(dips.items()):
        if len(vids) >= 2:
            constraints.append(
                f"Retention dip near {sec}s ({', '.join(sorted(vids))}). Inspect lead-in and test one earlier proof before this beat; compare matched curves. Cause unconfirmed."
            )
    return {
        'account_id': account,
        'primary_format': fmt,
        'audits': audits,
        'history_digest': _mgr_digest([mistakes, rules, audits]),
        'matched_uploads': len(ids),
        'evidence': evidence,
        'mistakes': [m for m in mistakes if m['format'] in ('all', fmt) and (not m.get('rule_id') or m['rule_id'] in relevant_rids)],
        'rules': relevant,
        'learning_constraints': constraints,
    }


def chapters(description, required):
    lines = [l.strip() for l in description.splitlines() if re.match(r'^\s*\d+\s*:', l)]
    times = []
    for line in lines:
        match = re.fullmatch(r'(?:(\d{2}):)?(\d{2}):([0-5]\d)\s+\S.*', line)
        if not match:
            return False, line
        h, m, s = match.groups()
        if h and int(m) > 59:
            return False, line
        times.append(int(h or 0) * 3600 + int(m) * 60 + int(s))
    return (bool(times) and times[0] == 0 and all(x < y for x, y in zip(times, times[1:]))) or (not required and not lines), times


def _extract_urls(obj):
    found = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k in ('reference_links', 'research_sources', 'sources') and isinstance(v, list):
                for item in v:
                    if isinstance(item, str) and item.strip():
                        found.append(item.strip())
                    elif isinstance(item, dict) and isinstance(item.get('url'), str):
                        found.append(item['url'].strip())
            else:
                found.extend(_extract_urls(v))
    elif isinstance(obj, list):
        for item in obj:
            found.extend(_extract_urls(item))
    return list(dict.fromkeys(found))


def check(root, check_urls=True):
    root = Path(root)
    brief = load(root / '01_brief/brief.json')
    seo = load(root / '01_brief/seo_package.json')
    checks = []
    try:
        dimensions(brief)
        lo, hi = bounds(brief)
        ok = True
        err_msg = ''
    except (KeyError, ValueError, TypeError) as exc:
        ok = False
        lo, hi = None, None
        err_msg = str(exc)
    try:
        platform = platform_of(brief)
    except (KeyError, ValueError, TypeError):
        platform = brief.get('platform', brief.get('primary_format', brief.get('format')))
    try:
        target_dur = target_duration_of(brief)
    except (KeyError, ValueError, TypeError):
        target_dur = brief.get('target_duration', brief.get('duration_sec', brief.get('target_duration_sec')))
    checks.append(row('CHK_BRIEF', ok, [platform, target_dur, brief.get('tolerance', 0.1)],
                      'reels | shorts | long_form, positive seconds, fractional tolerance [0,1)', err_msg))

    reels = platform == 'reels'
    fields = ('caption',) if reels else ('title', 'description')
    for key in fields:
        checks.append(row('CHK_SEO_' + key.upper(), text(seo.get(key)),
                          key if text(seo.get(key)) else 'missing', 'nonempty ' + key))
    cap_val = seo.get('caption')
    desc_val = seo.get('description')
    if text(cap_val) and text(desc_val) and cap_val.strip() != desc_val.strip():
        checks.append(row(
            'CHK_CAPTION_DESCRIPTION_CONFLICT', False,
            {'caption': cap_val.strip()[:120], 'description': desc_val.strip()[:120]},
            'single unambiguous copy (caption and description must not conflict)',
            'Conflicting nonempty caption and description in seo_package.json; resolve before handoff.',
        ))
    lc_path = root / '01_brief/learning_context.json'
    is_full_manager = lc_path.exists() or any(k in brief for k in ('account_id', 'handoffs', 'learning_constraints'))
    if reels:
        tags = seo.get('hashtags')
        checks.append(row('CHK_HASHTAGS',
                          isinstance(tags, list) and bool(tags) and all(text(t) and re.fullmatch(r'#[^#\s]+', t) for t in tags),
                          tags, 'nonempty array of #hashtags'))
        vp = brief.get('visual_promise') if 'visual_promise' in brief else brief.get('promise')
        if is_full_manager or 'visual_promise' in brief or 'promise' in brief:
            checks.append(row('CHK_VISUAL_PROMISE', text(vp), vp if text(vp) else 'missing',
                              'nonempty visual_promise or promise for Reels cover/opening'))
    if not reels or 'title' in seo:
        title = seo.get('title', '')
        n = len(title) if isinstance(title, str) else 0
        checks.append(row('CHK_TITLE_LENGTH', 0 < n <= 100, n, '<=100 characters',
                          'WARNING: prefer <=70 characters' if 70 < n <= 100 else ''))
    if not reels or 'tags' in seo:
        tags = seo.get('tags')
        ok_tags = isinstance(tags, list) and all(text(t) for t in tags)
        n = len(','.join(tags)) if ok_tags else None
        checks.append(row('CHK_TAGS', ok_tags and n <= 500, n, 'array; <=500 characters including commas'))
        if ok_tags:
            norm_tags = [t.strip().casefold() for t in tags]
            checks.append(row('CHK_TAGS_UNIQUE', len(norm_tags) == len(set(norm_tags)),
                              len(norm_tags) - len(set(norm_tags)), '0 duplicate tags'))
    if not reels:
        valid, times = chapters(seo.get('description') or '', platform == 'long_form')
        checks.append(row('CHK_CHAPTERS', valid, times,
                          '00:00 first, ascending MM:SS or HH:MM:SS + title; optional for Shorts'))

    seo_dest_keys = [k for k in ('platform', 'primary_format', 'format') if k in seo and seo[k] is not None]
    if seo_dest_keys:
        dest_vals = []
        dest_ok = True
        for k in seo_dest_keys:
            try:
                dest_vals.append(normalize_platform(seo[k]))
            except (KeyError, ValueError, TypeError):
                dest_vals.append(seo[k])
                dest_ok = False
        agree = dest_ok and len(set(dest_vals)) == 1 and dest_vals[0] == platform
        checks.append(row('CHK_DESTINATION', agree, dest_vals[0] if len(set(dest_vals)) == 1 else dest_vals, platform))

    # Extended manager brief validation (CM-01): enforce whenever manager brief fields or learning_context.json exist.
    if is_full_manager or 'video_slug' in brief or 'video_slug' in seo:
        bslug = brief.get('video_slug')
        sslug = seo.get('video_slug')
        slug_re = re.compile(r'^[a-z0-9][a-z0-9_-]*$')
        slug_ok = (text(bslug) and bool(slug_re.fullmatch(bslug.strip()))
                   and bslug.strip() == root.name
                   and (sslug is None and not is_full_manager or sslug == bslug))
        checks.append(row('CHK_VIDEO_SLUG', slug_ok,
                          {'brief': bslug, 'seo': sslug, 'folder': root.name},
                          'matching lowercase slug equal to video folder name'))
    if is_full_manager or 'pillar_id' in brief:
        pid = brief.get('pillar_id')
        pid_ok = type(pid) is int and pid in PILLAR_TAXONOMY
        checks.append(row('CHK_PILLAR_ID', pid_ok, pid, 'integer pillar_id 1..10'))
    if 'handoffs' in brief or is_full_manager:
        handoffs = brief.get('handoffs')
        h_ok = isinstance(handoffs, dict) and all(text(handoffs.get(k)) for k in ('agent2', 'agent3', 'agent4'))
        checks.append(row('CHK_HANDOFFS', h_ok, sorted(handoffs.keys()) if isinstance(handoffs, dict) else handoffs,
                          'dict with nonempty agent2, agent3, agent4'))
    if is_full_manager or 'experiment' in brief:
        exp = brief.get('experiment')
        e_ok = isinstance(exp, dict) and all(text(exp.get(k)) for k in ('change', 'baseline', 'kpi', 'guardrail', 'window'))
        checks.append(row('CHK_EXPERIMENT', e_ok, sorted(exp.keys()) if isinstance(exp, dict) else exp,
                          'dict with nonempty change, baseline, kpi, guardrail, window'))
    desc = seo.get('description') if isinstance(seo.get('description'), str) else ''
    desc_lines = [l.strip() for l in desc.splitlines() if l.strip()]
    if is_full_manager or 'main_keyword' in seo:
        mk = seo.get('main_keyword')
        mk_ok = text(mk)
        if mk_ok and not reels:
            mk_ok = bool(desc_lines) and mk.strip().casefold() in desc_lines[0].casefold()
        checks.append(row('CHK_SEO_MAIN_KEYWORD', mk_ok, mk,
                          'nonempty main_keyword present in description line 1 (YouTube)'))
    if is_full_manager or 'related_keywords' in seo:
        rk = seo.get('related_keywords')
        rk_ok = (isinstance(rk, list) and len(rk) >= 3 and all(text(k) for k in rk)
                 and len({k.strip().casefold() for k in rk}) == len(rk))
        if rk_ok and not reels:
            desc_cf = desc.casefold()
            rk_ok = all(k.strip().casefold() in desc_cf for k in rk)
        checks.append(row('CHK_SEO_RELATED_KEYWORDS', rk_ok, rk,
                          '>=3 distinct nonempty related_keywords present in description (YouTube)'))
    if is_full_manager or 'pinned_comment' in seo:
        pc = seo.get('pinned_comment')
        checks.append(row('CHK_SEO_PINNED_COMMENT', text(pc),
                          'present' if text(pc) else 'missing', 'nonempty pinned_comment'))
    if not reels and is_full_manager:
        opening_lines = [l for l in desc_lines if not re.match(r'^\d+\s*:', l)]
        checks.append(row('CHK_SEO_OPENING_LINES', len(opening_lines) >= 2, len(opening_lines),
                          '>=2 nonempty opening lines before chapters'))
    if is_full_manager or 'chapters' in seo:
        ch = seo.get('chapters')
        if reels:
            ch_ok = (ch is None) or (isinstance(ch, list) and len(ch) == 0)
            checks.append(row('CHK_CHAPTERS_ARRAY', ch_ok, ch, 'empty or omitted for Reels'))
        else:
            ch_list_ok = isinstance(ch, list) and all(text(c) for c in ch)
            desc_ch_lines = [l.strip() for l in desc.splitlines() if re.match(r'^\s*\d+\s*:', l)]
            if ch_list_ok:
                ch_valid, ch_times = chapters('\n'.join(ch), platform == 'long_form')
                min_ok = (len(ch) >= 3) if platform == 'long_form' else True
                match_desc = [c.strip() for c in ch] == desc_ch_lines
                ch_ok = ch_valid and min_ok and match_desc
            else:
                ch_ok = False
            checks.append(row('CHK_CHAPTERS_ARRAY', ch_ok, ch,
                              'chapters list matching description (>=3 starting 00:00 for long_form)'))
    if is_full_manager:
        missing_ed = [f for f in EDITORIAL_TEXT_FIELDS if not text(brief.get(f))]
        checks.append(row('CHK_EDITORIAL_BRIEF', not missing_ed, missing_ed,
                          'all required editorial brief text fields nonempty'))
        if not lc_path.exists():
            checks.append(row('CHK_LEARNING_CONTEXT', False, 'missing',
                              '01_brief/learning_context.json required for manager handoff'))
        else:
            try:
                lc = load(lc_path)
                lc_fmt_raw = lc.get('format') or lc.get('platform') or lc.get('primary_format')
                lc_fmt = normalize_platform(lc_fmt_raw) if isinstance(lc_fmt_raw, str) else None
                has_lc_list = isinstance(lc, dict) and isinstance(lc.get('learning_constraints'), list) and all(text(c) for c in lc['learning_constraints'])
                lc_ok = isinstance(lc, dict) and has_lc_list and (lc_fmt is None or lc_fmt == platform)
                if 'account_id' in lc and 'account_id' in brief:
                    lc_ok = lc_ok and lc.get('account_id') == brief.get('account_id')
                # CM-01: Live recomputation against channel shared/ registries & audits rejects stale or forged snapshots.
                live_constraints = lc.get('learning_constraints') if has_lc_list else []
                lc_detail = ''
                if isinstance(lc, dict) and platform in _FORMATS:
                    acct = brief.get('account_id') if text(brief.get('account_id')) else lc.get('account_id')
                    if text(acct):
                        expected_lc = compute_learning_context(root, platform, acct)
                        if lc != expected_lc:
                            lc_ok = False
                            lc_detail = (
                                f"Stale or forged learning_context.json: observed history_digest={lc.get('history_digest')} "
                                f"vs live history_digest={expected_lc['history_digest']}; re-run prepare_learning.py."
                            )
                        live_constraints = expected_lc['learning_constraints']
                checks.append(row('CHK_LEARNING_CONTEXT', lc_ok,
                                  {'account_id': lc.get('account_id'), 'format': lc_fmt_raw,
                                   'history_digest': lc.get('history_digest') if isinstance(lc, dict) else None,
                                   'learning_constraints_type': type(lc.get('learning_constraints')).__name__ if isinstance(lc, dict) else None},
                                  {'account_id': brief.get('account_id'), 'format': platform, 'learning_constraints': 'list[str]'},
                                  lc_detail))
                req_constraints = live_constraints
                applied = brief.get('learning_constraints')
                applied_ok = has_lc_list and isinstance(applied, list) and all(c in applied for c in req_constraints)
                checks.append(row('CHK_LEARNING_APPLIED', applied_ok,
                                  len(applied) if isinstance(applied, list) else applied,
                                  f'all {len(req_constraints)} required learning_constraints copied into brief.json'))
            except Exception as exc:
                checks.append(row('CHK_LEARNING_CONTEXT', False, str(exc), 'valid 01_brief/learning_context.json'))

    urls = _extract_urls([brief, seo])
    if check_urls:
        url_results = url_rows(urls, 'CHK_MANAGER_SOURCE')
    else:
        url_results = url_shape_rows(urls, 'CHK_MANAGER_SOURCE')
    checks.extend(url_results)

    metrics = {k: c['measured'] for k, tag in [('title_chars', 'CHK_TITLE_LENGTH'), ('tag_chars', 'CHK_TAGS')]
               for c in checks if c['id'] == tag}
    if lo is not None and hi is not None:
        metrics['duration_bounds'] = [lo, hi]
    manual_403 = [
        {'check_id': r['id'], 'status': 403, 'url': r['message'].split('. ', 1)[-1]}
        for r in url_results if r['measured'] == 403
    ]
    if manual_403:
        metrics['manual_source_reviews'] = manual_403
    return checks, {**seo, 'brief': brief, 'metrics': metrics}
