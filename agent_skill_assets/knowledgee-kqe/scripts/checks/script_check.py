"""Mechanical & psychology/craft script QA; the engine also requires independent fact-check rows."""
import difflib
import re
import unicodedata
from kqe_paths import (
    PILLAR_TAXONOMY, bounds, digest, load, normalize_platform, number, platform_of,
    row, text, url_rows, url_shape_rows, words,
)

COVERAGE_SURFACES = ('vo', 'on_screen_text', 'practical_advice', 'absolutes_and_qualifiers')


def coverage_input_digest(root, script: dict) -> str:
    blind_path = root / '02_script/claims_blind.json'
    blind = load(blind_path) if blind_path.exists() else None
    return digest({'script': script, 'claims_blind': blind})


def _validate_coverage_review(root, script: dict, required: bool) -> list[dict]:
    """Independent full-script coverage pass (W08): VO, on-screen text, advice, absolutes."""
    cov_path = root / '02_script/coverage_review.json'
    expected_digest = coverage_input_digest(root, script)
    if not cov_path.exists():
        if not required:
            return []
        return [row(
            'CHK_COVERAGE_REVIEW', False, 'PENDING_REVIEW',
            f'independent 02_script/coverage_review.json bound to script_digest={expected_digest}',
            'Run a fresh independent coverage reviewer over VO, on_screen_text, practical_advice, and absolutes_and_qualifiers.',
            kind='reviewer', origin='core',
        )]
    try:
        cov = load(cov_path)
        if not isinstance(cov, dict):
            raise ValueError('coverage_review.json must be a JSON object')
    except (OSError, ValueError, TypeError) as exc:
        return [row('CHK_COVERAGE_REVIEW', False, str(exc), 'valid 02_script/coverage_review.json',
                    'Coverage review file is unreadable or malformed.', kind='reviewer', origin='core')]

    if cov.get('script_digest') != expected_digest:
        return [row('CHK_COVERAGE_REVIEW', False, 'STALE_REVIEW',
                    f'script_digest={expected_digest}',
                    'coverage_review.json is stale after script/claims change; obtain a fresh independent coverage review.',
                    kind='reviewer', origin='core')]
    if not text(cov.get('reviewer')):
        return [row('CHK_COVERAGE_REVIEW', False, 'MISSING_REVIEWER', 'nonempty reviewer identifier',
                    'Specify the independent reviewer in coverage_review.json.', kind='reviewer', origin='core')]
    surfaces = cov.get('surfaces')
    if not isinstance(surfaces, dict) or set(surfaces) != set(COVERAGE_SURFACES):
        return [row('CHK_COVERAGE_REVIEW', False, sorted(surfaces.keys()) if isinstance(surfaces, dict) else surfaces,
                    sorted(COVERAGE_SURFACES),
                    'coverage_review.json must inspect all four surfaces: vo, on_screen_text, practical_advice, absolutes_and_qualifiers.',
                    kind='reviewer', origin='core')]
    failed_surfaces = []
    for sname in COVERAGE_SURFACES:
        entry = surfaces[sname]
        if (not isinstance(entry, dict) or entry.get('status') not in ('PASS', 'FAIL')
                or not text(entry.get('evidence'))):
            return [row('CHK_COVERAGE_REVIEW', False, f'INCOMPLETE:{sname}',
                        'status PASS|FAIL with nonempty evidence',
                        f'Complete coverage_review.json surface {sname}.', kind='reviewer', origin='core')]
        if entry['status'] == 'FAIL':
            failed_surfaces.append(f"{sname}: {entry['evidence']}")
    unreg = cov.get('unregistered_claims', [])
    overclaims = cov.get('overclaims', [])
    if not isinstance(unreg, list) or not isinstance(overclaims, list):
        return [row('CHK_COVERAGE_REVIEW', False, 'INVALID_LISTS',
                    'unregistered_claims and overclaims must be arrays',
                    'Fix malformed lists in coverage_review.json.', kind='reviewer', origin='core')]
    rows = [row('CHK_COVERAGE_REVIEW', True, cov['reviewer'], f'script_digest={expected_digest}',
                'Independent full-script coverage pass bound to current script and blind claims.',
                kind='reviewer', origin='core')]
    defects = list(failed_surfaces) + [f'unregistered: {x}' for x in unreg] + [f'overclaim: {x}' for x in overclaims]
    rows.append(row('CHK_COVERAGE_VERDICT', not defects,
                    defects if defects else 'all 4 surfaces passed',
                    'zero failed surfaces, zero unregistered claims, zero overclaims',
                    'Fix every unregistered claim, unverified practical advice, or absolute overclaim before retrying.',
                    kind='reviewer', origin='core'))
    return rows

OPENINGS = [
    'hey guys', 'hey everyone', 'hi guys', 'hi everyone',
    'hello guys', 'hello everyone', 'hello friends', 'hello dosto', 'hello doston',
    'namaste dosto', 'namaste doston', 'namaskar dosto', 'namaskar doston',
    'welcome back', 'welcome to my channel', 'welcome to our channel', 'welcome to the channel',
    'aaj hum jaanenge', 'aaj hum jaanne wale', 'aaj hum baat karenge', 'aaj hum baat karne wale',
    'aaj ki video mein', 'aaj ke video mein', 'aaj ki is video mein', 'aaj ke is video mein',
    'aaj main aapko bataunga', 'aaj main aapko bataungi', 'aaj main tumhe bataunga', 'aaj main tumhe bataungi',
    'swagat hai', 'in this video we will', 'in this video we are going to',
    'today we are going to talk about', 'today we will talk about',
    'have you ever wondered',
]

OPENING_PATTERNS = (
    ('hey_hi_hello_greeting', re.compile(r'\b(?:hey|hi|hello)\s+(?:guys|everyone|friends|dosto|doston)\b')),
    ('namaste_namaskar_dosto', re.compile(r'\b(?:namaste|namaskar)\s+doston?\b')),
    ('welcome_back', re.compile(r'\bwelcome\s+back\b')),
    ('welcome_to_channel', re.compile(r'\bwelcome\s+to\s+(?:my|our|the)\s+channel\b')),
    ('swagat_hai', re.compile(r'\bswagat\s+hai\b')),
    ('aaj_hum_jaanenge_baat', re.compile(r'\baaj\s+hum\s+(?:jaanenge|jaanne\s+wale|(?:baat\s+)?(?:karenge|karne\s+wale))\b')),
    ('aaj_ki_video_mein', re.compile(r'\baaj\s+k[ei]\s+(?:is\s+)?video\s+mein\b')),
    ('aaj_main_bataunga', re.compile(r'\baaj\s+main\s+(?:aapko|tumhe)\s+bataung[ai]\b')),
    ('in_this_video_we', re.compile(r'\bin\s+this\s+video\s+we\s+(?:will|are\s+going\s+to)\b')),
    ('today_we_talk_about', re.compile(r'\btoday\s+we\s+(?:are\s+going\s+to|will)\s+talk\s+about\b')),
    ('have_you_ever_wondered', re.compile(r'\bhave\s+you\s+ever\s+wondered\b')),
)

ENGAGEMENT_BAIT_PATTERNS = (
    ('like_share_subscribe', re.compile(r'\blike\b.{0,25}\bshare\b.{0,25}\bsubscribe\b', re.I)),
    ('like_and_subscribe', re.compile(r'\blike\s+(?:and|&|aur)\s+subscribe\b', re.I)),
    ('subscribe_kar_do', re.compile(r'\bsubscribe\s+kar\s*(?:do|lo|dena|lena|kijiye|lijiye)\b', re.I)),
    ('channel_ko_subscribe', re.compile(r'\bchannel\s+ko\s+subscribe\b', re.I)),
    ('bell_icon', re.compile(r'\bbell\s+icon\b', re.I)),
)


def normalized(s):
    s = unicodedata.normalize('NFKC', s).casefold()
    return ' '.join(''.join(' ' if unicodedata.category(c)[0] in 'PS' else c for c in s).split())


def sources(obj, field=''):
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from sources(v, k.casefold())
    elif isinstance(obj, list):
        for v in obj:
            yield from sources(v, field)
    elif field in ('url', 'urls', 'source', 'sources', 'source_url', 'source_urls',
                   'evidence_urls', 'research_urls', 'research_sources', 'link', 'links'):
        yield obj
    elif isinstance(obj, str):
        for url in re.findall(r'https?://[^\s<>"\]]+', obj, re.I):
            yield url.rstrip('.,;!?)')


def _resolve_alias(scene, canonical, alias, numeric=False):
    has_c = canonical in scene and scene[canonical] is not None
    has_a = alias in scene and scene[alias] is not None
    if has_c and has_a:
        vc, va = scene[canonical], scene[alias]
        if numeric:
            if not (number(vc) and number(va) and abs(float(vc) - float(va)) < 1e-9):
                return vc, f'conflicting {canonical}={vc!r} vs {alias}={va!r}'
        else:
            if str(vc).strip() != str(va).strip():
                return vc, f'conflicting {canonical} vs {alias}'
        return vc, None
    return (scene[canonical] if has_c else scene.get(alias)), None


def check(root, check_urls=True):
    brief = load(root / '01_brief/brief.json')
    script = load(root / '02_script/script.json')
    if not isinstance(script, dict):
        raise ValueError('script.json must be a JSON object')
    scenes = script.get('scenes')
    if not isinstance(scenes, list) or not scenes:
        raise ValueError('non-empty scenes array required')
    platform = platform_of(brief)
    lo, hi = bounds(brief)
    custom_banned = 'banned_openings' in brief
    banned = brief.get('banned_openings', OPENINGS)
    if not isinstance(banned, list) or not all(text(b) for b in banned):
        raise ValueError('banned_openings must be an array of phrases')
    custom_opening_patterns = [
        (b, re.compile(r'(?<!\w)' + re.escape(normalized(b)) + r'(?!\w)'))
        for b in banned if normalized(b)
    ] if custom_banned else []

    checks = []

    # Platform & pillar intake consistency (W10, W15)
    script_plat_keys = [k for k in ('platform', 'primary_format', 'format') if k in script and script[k] is not None]
    if script_plat_keys:
        norm_sp = []
        sp_ok = True
        for k in script_plat_keys:
            try:
                norm_sp.append(normalize_platform(script[k]))
            except (KeyError, ValueError, TypeError):
                norm_sp.append(script[k])
                sp_ok = False
        checks.append(row('CHK_SCRIPT_PLATFORM', sp_ok and len(set(norm_sp)) == 1 and norm_sp[0] == platform,
                          norm_sp[0] if len(set(norm_sp)) == 1 else norm_sp, platform))

    if 'pillar_id' in brief:
        bpid = brief.get('pillar_id')
        spid = script.get('pillar_id')
        pid_ok = (type(bpid) is int and bpid in PILLAR_TAXONOMY and (spid is None or spid == bpid))
        checks.append(row('CHK_PILLAR_ID', pid_ok, {'brief': bpid, 'script': spid},
                          'matching integer pillar_id 1..10'))

    top_claims = script.get('claims')
    top_claim_ids = {c.get('claim_id') for c in top_claims if isinstance(c, dict) and isinstance(c.get('claim_id'), str)} if isinstance(top_claims, list) else set()

    previous = 0
    ids = set()
    total = 0
    metrics = {'beats': [], 'platform': platform, 'duration_bounds': [lo, hi]}
    norm_scenes = []
    opening_hits = []
    bait_hits = []
    all_text_parts = []

    for i, scene in enumerate(scenes, 1):
        if not isinstance(scene, dict):
            checks.append(row(f'CHK_SCENE_OBJECT_{i}', False, type(scene).__name__, 'JSON object'))
            previous = None
            continue
        sid = scene.get('scene_id')
        voice, vo_err = _resolve_alias(scene, 'voiceover', 'vo_text', numeric=False)
        start, st_err = _resolve_alias(scene, 'start', 'start_sec', numeric=True)
        end, en_err = _resolve_alias(scene, 'end', 'end_sec', numeric=True)
        anim, an_err = _resolve_alias(scene, 'animation_style_hint', 'animation_hint', numeric=False)
        alias_errs = [e for e in (vo_err, st_err, en_err, an_err) if e]
        if alias_errs:
            checks.append(row(f'CHK_ALIAS_CONFLICT_{i}', False, alias_errs, 'no conflicting alias values', str(sid)))

        # W01/W02: Scene-level claims may only be ID references to top-level claims, never duplicated dicts.
        if 'claims' in scene:
            sc = scene['claims']
            bad_sc = (not isinstance(sc, list) or
                      any(not isinstance(x, str) or (x not in top_claim_ids) for x in sc))
            if bad_sc:
                checks.append(row(f'CHK_SCENE_CLAIMS_REF_{i}', False, sc,
                                  'list of claim_id strings referencing top-level script.claims (no inline claim objects)', str(sid)))

        screen = scene.get('on_screen_text')
        psych = scene.get('psychology_trigger')
        norm_scenes.append({
            **scene,
            'voiceover': voice,
            'start': start,
            'end': end,
            'animation_style_hint': anim,
            'psychology_trigger': psych,
        })

        valid = number(start) and number(end) and 0 <= start < end
        unique = text(sid) and sid == sid.strip() and sid not in ids
        if unique:
            ids.add(sid)
        checks.append(row(f'CHK_SCENE_ID_{i}', unique, sid, 'unique nonempty string'))
        checks.append(row(f'CHK_TIMELINE_{i}', valid and previous is not None and abs(start - previous) < 1e-6,
                          [start, end], f'start={previous}, end>start', str(sid)))
        previous = end if valid else None

        checks.append(row(f'CHK_VISUAL_DIRECTION_{i}', text(scene.get('visual_direction')),
                          scene.get('visual_direction'), 'non-empty', str(sid)))
        checks.append(row(f'CHK_ANIMATION_HINT_{i}', text(anim), anim,
                          'non-empty animation_style_hint (or animation_hint)', str(sid)))

        n = words(voice) if isinstance(voice, str) else 0
        count = words(screen) if isinstance(screen, str) else None
        total += n
        rate = n * 60 / (end - start) if valid else None
        wpm = round(rate, 4) if rate is not None else None
        metrics['beats'].append({'scene_id': sid, 'words': n, 'wpm': wpm, 'on_screen_words': count})
        silent_ok = (n == 0) and isinstance(voice, str)
        checks.append(row(f'CHK_WORDS_{i}', n > 0 or silent_ok, n,
                          '>=0 spoken words (n==0 allowed for silent visual reveal/breath)',
                          f'{sid}: silent visual reveal/breath beat' if silent_ok else str(sid)))
        if valid and 175 < rate <= 205:
            wpm_warn = 'WARNING: 175–205 WPM (fast beat; verify full-script avg <=175); '
        elif valid and 165 < rate <= 175:
            wpm_warn = 'WARNING: 165–175 WPM (slightly fast); '
        else:
            wpm_warn = ''
        checks.append(row(f'CHK_WPM_{i}', valid and rate <= 205, wpm,
                          '<=205 WPM beat (warning 175–205; hard-fail avg >175)',
                          f'{wpm_warn}{sid}: {n} words; natural range 135–165'))

        role = str(scene.get('scene_role') or '').strip().lower()
        is_hook_beat = (i == 1) or (role == 'hook') or bool(scene.get('is_hook_framing'))
        screen_warn = 'WARNING: <3 words on-screen hook; ' if (is_hook_beat and count is not None and 1 <= count < 3) else ''
        checks.append(row(f'CHK_SCREEN_{i}', count is not None and (not is_hook_beat or 1 <= count <= 7), count,
                          '1–7 words' if is_hook_beat else 'string (word count recorded)', f'{screen_warn}{sid}'))

        combined = f'{voice or ""} {screen or ""}'
        norm_combined = normalized(combined)
        all_text_parts.append(combined)

        if i == 1:
            metrics.update(hook_words=n, hook_wpm=wpm)
            # W03: 3-Layer Hook check — on-screen hook text must be distinct from spoken voiceover
            norm_vo = normalized(voice or '')
            norm_sc = normalized(screen or '') if isinstance(screen, str) else ''
            vo_toks = set(norm_vo.split())
            sc_toks = set(norm_sc.split())
            jaccard = (len(vo_toks & sc_toks) / len(vo_toks | sc_toks)) if (vo_toks | sc_toks) else 1.0
            seq_ratio = difflib.SequenceMatcher(None, norm_vo, norm_sc).ratio() if (norm_vo and norm_sc) else 1.0
            distinct_hook = bool(norm_sc) and bool(norm_vo) and (norm_sc != norm_vo) and (jaccard < 0.6) and (seq_ratio < 0.7)
            checks.append(row('CHK_HOOK_3LAYER', distinct_hook,
                              {'voiceover': voice, 'on_screen_text': screen},
                              'non-empty on_screen_text distinct from spoken voiceover on Scene 1',
                              '3-layer hook: visual + on-screen text must complement, not duplicate, spoken VO'))

        # W03: Banned opening check across Scene 1 and any beat starting before 5.0s (VO + on-screen text)
        if i == 1 or (number(start) and float(start) < 5.0):
            if custom_banned:
                for phrase, pat in custom_opening_patterns:
                    if pat.search(norm_combined):
                        opening_hits.append(f'{sid}:{phrase}')
            else:
                for label, pat in OPENING_PATTERNS:
                    if pat.search(norm_combined):
                        opening_hits.append(f'{sid}:{label}')

        # Engagement bait check across voiceover and on_screen_text
        for bait_name, pat in ENGAGEMENT_BAIT_PATTERNS:
            if pat.search(combined) or pat.search(norm_combined):
                bait_hits.append(f'{sid}:{bait_name}')

    # W03: Consolidated banned-opening gate across early beats (idx==0 or start<5.0, VO + on-screen)
    checks.append(row('CHK_OPENING', not opening_hits, opening_hits,
                      'no banned opening in scene 1 or any beat starting before 5.0s (VO + on-screen)'))

    # W03: Engagement bait gate
    checks.append(row('CHK_ENGAGEMENT_BAIT', not bait_hits, bait_hits,
                      'no generic like/share/subscribe or bell-icon engagement bait'))

    # W03: core_question_resolved gate (required true on short-form; boolean if present on long_form)
    is_short = platform in ('reels', 'shorts')
    cqr = script.get('core_question_resolved')
    cqr_ok = (cqr is True) if is_short else (cqr is None or isinstance(cqr, bool))
    checks.append(row('CHK_CORE_QUESTION_RESOLVED', cqr_ok, cqr,
                      'core_question_resolved: true (required for short-form)' if is_short else 'boolean if present'))

    # W03: share_psychology_test gate (string >=10 chars OR dict with nonempty who/to_whom/why)
    spt = script.get('share_psychology_test')
    if isinstance(spt, str):
        spt_ok = len(spt.strip()) >= 10
    elif isinstance(spt, dict):
        spt_ok = all(text(spt.get(k)) for k in ('who', 'to_whom', 'why'))
    else:
        spt_ok = False
    checks.append(row('CHK_SHARE_PSYCHOLOGY_TEST', spt_ok, spt,
                      'string >=10 chars or {who, to_whom, why} with nonempty fields'))

    metrics.update(duration=previous, words=total)
    valid_wpms = [b['wpm'] for b in metrics['beats'] if b['wpm'] is not None]
    if valid_wpms:
        metrics['max_beat_wpm'] = max(valid_wpms)
    avg_wpm = round(total * 60.0 / previous, 4) if (previous is not None and previous > 0) else None
    metrics['avg_wpm'] = avg_wpm
    checks.append(row('CHK_SCRIPT_DURATION', previous is not None and lo <= previous <= hi, previous, [lo, hi],
                      f'{total} spoken words; seconds implied by timed beats'))
    checks.append(row('CHK_SCRIPT_AVG_WPM', total > 0 and avg_wpm is not None and avg_wpm <= 175.0,
                      avg_wpm, '<=175 WPM full-script average (and >0 total spoken words)',
                      f'{total} total spoken words over {previous}s'))

    urls = list(sources(script)) + list(sources(brief))
    notes = root / '02_script/research_notes.json'
    if notes.exists():
        urls.extend(sources(load(notes)))
    unique_urls = list(dict.fromkeys(urls))
    if check_urls:
        src_rows = url_rows(unique_urls, 'CHK_SOURCE')
    else:
        src_rows = url_shape_rows(unique_urls, 'CHK_SOURCE')
    checks.extend(src_rows)

    # W14: Surface HTTP 403 source warnings explicitly in structured metrics for approval packets
    manual_403 = [
        {'check_id': r['id'], 'status': 403, 'url': r['message'].split('. ', 1)[-1]}
        for r in src_rows if r['measured'] == 403
    ]
    if manual_403:
        metrics['manual_source_reviews'] = manual_403

    # W08: Independent full-script coverage review (VO, on-screen text, practical advice, absolutes)
    metrics['coverage_input_digest'] = coverage_input_digest(root, script)
    require_cov = bool(brief.get('require_coverage_review') or script.get('require_coverage_review'))
    checks.extend(_validate_coverage_review(root, script, required=require_cov))

    return checks, {**script, 'scenes': norm_scenes, 'brief': brief, 'metrics': metrics,
                    'all_text': ' '.join(all_text_parts)}
