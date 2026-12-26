"""Permanent declarative checks. No eval, imports from rules, or shell execution."""
from __future__ import annotations

import contextlib
import hashlib
import math
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kqe_paths import (
    DEFAULT_LOCK_TIMEOUT, acquire_lock, load, save, row, now, words, digest,
    normalize_platform, platform_of,
)

STAGES = {"script", "visual", "video", "manager"}
FILES = ("mistake_log.json", "custom_checks.json")
KINDS = {"metric_threshold", "banned_phrase", "required_field", "regex", "word_limit"}
OPS = {"<", "<=", ">", ">=", "==", "!=", "regex_match", "max_words"}


def _items(value, key):
    result = value if isinstance(value, list) else value.get(key) if isinstance(value, dict) else None
    if not isinstance(result, list) or not all(isinstance(x, dict) for x in result):
        raise ValueError(f"Invalid {key} registry: expected an array of objects")
    return result


def _merge(groups, identity):
    merged = {}
    for group in groups:
        for item in group:
            key = item.get(identity)
            if not isinstance(key, str) or not key:
                raise ValueError(f"Missing {identity}")
            if key in merged and merged[key] != item:
                raise ValueError(f"Conflicting permanent record {key}; refusing overwrite")
            merged[key] = item
    return list(merged.values())


VALID_RULE_STATUSES = {'active', 'inactive'}


def _validate_format_value(fmt):
    if fmt is None:
        return
    if not isinstance(fmt, str) or not fmt.strip():
        raise ValueError(f'Invalid rule format: {fmt!r}')
    low = fmt.strip().lower()
    if low == 'all':
        return
    try:
        normalize_platform(low)
    except (KeyError, ValueError, TypeError) as exc:
        raise ValueError(f'Unknown rule format: {fmt!r}') from exc


def _validate_pair(log, rules):
    by_m = {m['mistake_id']: m for m in log}
    by_r = {r['rule_id']: r for r in rules}
    for m in log:
        m_status = m.get('status', 'active')
        if m_status not in VALID_RULE_STATUSES:
            raise ValueError(f"Invalid mistake status: {m_status!r}")
        if m.get('stage') not in STAGES or m.get('rule_id') not in by_r:
            raise ValueError(f"Mistake {m['mistake_id']} lacks its permanent rule")
        if 'format' in m:
            _validate_format_value(m['format'])
        if by_r[m['rule_id']].get('mistake_id') != m['mistake_id']:
            raise ValueError("Mistake/rule linkage mismatch")
    for r in rules:
        r_status = r.get('status', 'active')
        if r_status not in VALID_RULE_STATUSES:
            raise ValueError(f"Invalid rule status: {r_status!r}")
        if r.get('stage') not in STAGES or r.get('enforce') not in {'code', 'reviewer'}:
            raise ValueError("Invalid rule stage/enforcement")
        if 'format' in r:
            _validate_format_value(r['format'])
        if isinstance(r.get('check'), dict) and 'format' in r['check']:
            _validate_format_value(r['check']['format'])
        scope = r.get('applies_to') if 'applies_to' in r else (r['check'].get('applies_to') if isinstance(r.get('check'), dict) else None)
        if isinstance(scope, dict) and 'formats' in scope:
            if not isinstance(scope['formats'], list):
                raise ValueError('applies_to.formats must be a list')
            for f in scope['formats']:
                _validate_format_value(f)
        if r_status == 'inactive' and r.get('mistake_id') not in by_m:
            continue
        if r.get('mistake_id') not in by_m or by_m[r['mistake_id']].get('rule_id') != r['rule_id']:
            raise ValueError("Orphan permanent rule")


@contextlib.contextmanager
def registry_lock(root, timeout=DEFAULT_LOCK_TIMEOUT):
    root = Path(root).resolve()
    channel = root.parent / 'shared'
    if root.name == 'shared':
        raise ValueError('Video root cannot be the channel shared directory')
    channel.mkdir(parents=True, exist_ok=True)
    with acquire_lock(channel / '.mistakes.lock', timeout=timeout):
        yield root, channel


def _commit(root, channel, log, rules):
    """Write-ahead journal makes interrupted multi-file commits recoverable."""
    _validate_pair(log, rules)
    journal = channel / '.mistakes_transaction.json'
    payload = {'mistakes': log, 'rules': rules}
    save(journal, payload)
    for directory in (channel, root / 'shared'):
        directory.mkdir(parents=True, exist_ok=True)
        save(directory / FILES[0], {'mistakes': log})
        save(directory / FILES[1], {'rules': rules})
    journal.unlink()


def _sync_locked(root, channel):
    journal = channel / '.mistakes_transaction.json'
    if journal.exists():
        pending = load(journal)
        _commit(root, channel, _items(pending, 'mistakes'), _items(pending, 'rules'))
    logs, rules = [], []
    for directory in (channel, root / 'shared'):
        lp, rp = directory / FILES[0], directory / FILES[1]
        logs.append(_items(load(lp), 'mistakes') if lp.exists() else [])
        rules.append(_items(load(rp), 'rules') if rp.exists() else [])
    log = _merge(logs, 'mistake_id')
    checks = _merge(rules, 'rule_id')
    _validate_pair(log, checks)
    # Do not rewrite unchanged files (stable fingerprints and mtimes).
    expected = ({'mistakes': log}, {'rules': checks})
    if any(not (d / f).exists() or load(d / f) != obj
           for d in (channel, root / 'shared') for f, obj in zip(FILES, expected)):
        _commit(root, channel, log, checks)
    return log, checks


def sync(root: Path):
    """Initialize/merge channel registry and current video's copies; return rules.

    Raises on malformed JSON, conflicting IDs, or broken links; never resets data.
    Call before stage fingerprints and approval fingerprinting.
    """
    with registry_lock(root) as (root, channel):
        return _sync_locked(root, channel)[1]


def fingerprint_paths(root: Path, stage: str | None = None):
    """Files that callers must fingerprint, including reviewer checklist."""
    root = Path(root).resolve()
    return [root.parent / 'shared' / f for f in FILES] + [
        root / 'shared' / f for f in (*FILES, 'custom_rule_reviews.json')]


def _field(context, path):
    current = context
    for key in path.split('.'):
        if isinstance(current, dict) and key in current:
            current = current[key]
        elif isinstance(current, list) and key.isdecimal() and int(key) < len(current):
            current = current[int(key)]
        else:
            raise ValueError(f'Missing field: {path}')
    return current


def validate_check(check):
    if not isinstance(check, dict) or check.get('kind') not in KINDS:
        raise ValueError('Unsupported check kind; independent reviewer required')
    if not isinstance(check.get('field'), str) or not re.fullmatch(r'[A-Za-z0-9_]+(?:\.[A-Za-z0-9_]+)*', check['field']):
        raise ValueError('Invalid dot-path field')
    kind, op, value = check['kind'], check.get('operator'), check.get('value')
    if op not in OPS:
        raise ValueError('Unsupported operator')
    if kind == 'metric_threshold':
        if op not in {'<', '<=', '>', '>=', '==', '!='} or type(value) not in (int, float) or not math.isfinite(value):
            raise ValueError('Metric threshold requires a finite number and comparison')
    elif kind == 'word_limit':
        if op not in {'max_words', '<='} or type(value) is not int or value < 0:
            raise ValueError('Word limit requires nonnegative integer')
    elif kind == 'banned_phrase':
        if op != '!=' or not isinstance(value, str) or not value.strip():
            raise ValueError('Banned phrase requires != and nonempty phrase')
    elif kind == 'required_field':
        if op != '!=' or value not in ('', None):
            raise ValueError('Required field must compare != empty or null')
    elif kind == 'regex':
        # Deliberately small regex subset: no groups/backreferences or counted repeats.
        if op != 'regex_match' or not isinstance(value, str) or len(value) > 256 or any(c in value for c in '(){}') or re.search(r'\\[1-9]', value) or len(re.findall(r'(?<!\\)[*+?]', value)) > 1:
            raise ValueError('Regex outside safe subset; independent reviewer required')
        re.compile(value)
    return check


def review_input_digest(root: Path, stage: str, context: dict):
    """Bind signoff to context AND input bytes, not report/approval output files."""
    root = Path(root).resolve()
    directories = {'script': ['01_brief', '02_script'], 'visual': ['01_brief', '02_script', '03_visuals'],
                   'video': ['01_brief', '02_script', '03_visuals', '04_edit'], 'manager': ['01_brief']}
    inputs = []
    for name in directories.get(stage, []):
        directory = root / name
        if directory.exists():
            for p in sorted(directory.rglob('*')):
                if p.is_file() and not p.name.startswith('kqe_'):
                    h = hashlib.sha256()
                    with p.open('rb') as stream:
                        for block in iter(lambda: stream.read(1024 * 1024), b''):
                            h.update(block)
                    inputs.append([str(p.relative_to(root)), h.hexdigest()])
    return digest({'stage': stage, 'context': context, 'files': inputs})


def _execute(spec, context):
    validate_check(spec)
    actual = _field(context, spec['field'])
    kind, op, target = spec['kind'], spec['operator'], spec.get('value')
    if kind == 'word_limit':
        if not isinstance(actual, str):
            raise ValueError('Spoken word field must be text')
        measured = words(actual)
        return measured <= target, measured
    if kind == 'banned_phrase':
        if not isinstance(actual, str):
            raise ValueError('Phrase field must be text')
        return target.casefold() not in actual.casefold(), actual
    if kind == 'required_field':
        return actual is not None and actual != '' and actual != [] and actual != {}, actual
    if kind == 'regex':
        if not isinstance(actual, str) or len(actual) > 4096:
            raise ValueError('Regex input must be text of at most 4096 characters')
        return re.search(target, actual) is not None, actual
    if type(actual) not in (int, float) or not math.isfinite(actual):
        raise ValueError('Metric must be a finite number (not bool)')
    operations = {'<': lambda: actual < target, '<=': lambda: actual <= target,
                  '>': lambda: actual > target, '>=': lambda: actual >= target,
                  '==': lambda: actual == target, '!=': lambda: actual != target}
    return operations[op](), actual


def _context_platform(context: dict):
    brief = context.get('brief') if isinstance(context.get('brief'), dict) else None
    if brief:
        try:
            return platform_of(brief)
        except (KeyError, ValueError, TypeError):
            pass
    metrics = context.get('metrics') if isinstance(context.get('metrics'), dict) else None
    if metrics and isinstance(metrics.get('platform'), str):
        try:
            return normalize_platform(metrics['platform'])
        except (KeyError, ValueError, TypeError):
            pass
    for key in ('platform', 'primary_format', 'format'):
        if isinstance(context.get(key), str):
            try:
                return normalize_platform(context[key])
            except (KeyError, ValueError, TypeError):
                pass
    return None


def _rule_matches_format(rule: dict, ctx_platform: str | None) -> bool:
    rfmt = rule.get('format')
    if rfmt is None and isinstance(rule.get('check'), dict):
        rfmt = rule['check'].get('format')
    if rfmt is None:
        return True
    _validate_format_value(rfmt)
    if str(rfmt).strip().lower() == 'all':
        return True
    if ctx_platform is None:
        return True  # fail-closed when context platform cannot be determined
    return normalize_platform(str(rfmt)) == ctx_platform


def _first_beat_duration(context: dict) -> float | None:
    scenes = context.get('scenes')
    if isinstance(scenes, list) and scenes and isinstance(scenes[0], dict):
        s0 = scenes[0]
        start = s0.get('start') if 'start' in s0 else s0.get('start_sec')
        end = s0.get('end') if 'end' in s0 else s0.get('end_sec')
        if (type(start) in (int, float) and type(end) in (int, float)
                and math.isfinite(start) and math.isfinite(end) and end > start):
            return float(end) - float(start)
    return None


def _rule_matches_scope(rule: dict, context: dict, ctx_platform: str | None) -> bool:
    if not _rule_matches_format(rule, ctx_platform):
        return False
    scope = rule.get('applies_to')
    if scope is None and isinstance(rule.get('check'), dict):
        scope = rule['check'].get('applies_to')
    if not isinstance(scope, dict):
        return True
    fmts = scope.get('formats')
    if isinstance(fmts, list) and fmts and ctx_platform is not None:
        norm_fmts = set()
        for f in fmts:
            if isinstance(f, str) and f.strip().lower() == 'all':
                norm_fmts = None
                break
            _validate_format_value(f)
            norm_fmts.add(normalize_platform(str(f)))
        if norm_fmts is not None and norm_fmts and ctx_platform not in norm_fmts:
            return False
    max_beat = scope.get('max_beat_duration_sec')
    if type(max_beat) in (int, float) and math.isfinite(max_beat) and max_beat > 0:
        beat_dur = _first_beat_duration(context)
        if beat_dur is not None and beat_dur > float(max_beat) + 1e-9:
            return False
    return True


def check(root: Path, stage: str, context: dict) -> list[dict]:
    """Return ALL active checks for the stage, including unsigned review failures."""
    try:
        rules = sync(root)
        if stage not in STAGES or not isinstance(context, dict):
            raise ValueError('Invalid stage or context')
        ctx_platform = _context_platform(context)
        applicable = [r for r in rules if r['stage'] == stage and r.get('status', 'active') == 'active'
                      and _rule_matches_scope(r, context, ctx_platform)]
        reviews_path = Path(root) / 'shared' / 'custom_rule_reviews.json'
        reviews = _items(load(reviews_path), 'reviews') if reviews_path.exists() else []
        binding = review_input_digest(root, stage, context) if applicable else ''
    except Exception as exc:
        return [row('CUSTOM_REGISTRY', False, str(exc), 'consistent permanent registry', str(exc), kind='custom_rule', origin='custom')]
    results = []
    for rule in applicable:
        spec = rule.get('check', {})
        message = spec.get('message', rule.get('description', rule.get('title', 'Review this mistake'))) if isinstance(spec, dict) else rule.get('title', '')
        review_reason = None
        try:
            if rule['enforce'] == 'reviewer':
                raise ValueError('Reviewer checklist item')
            validate_check(spec)
        except Exception as exc:
            review_reason = str(exc)
        if review_reason is not None:
            # Unsupported declarations become explicit, input-bound review items.
            rule_hash = digest(rule)
            approved = any(r.get('rule_id') == rule['rule_id'] and r.get('stage') == stage
                           and r.get('input_digest') == binding and r.get('rule_digest') == rule_hash
                           and r.get('approved') is True and isinstance(r.get('reviewer'), str) and r['reviewer'].strip()
                           and isinstance(r.get('note'), str) and r['note'].strip() for r in reviews)
            passed, actual = approved, 'reviewer signed off' if approved else 'UNADDRESSED'
            threshold = 'explicit input-bound reviewer signoff'
            message = (f'{message} | {review_reason}. Address in shared/custom_rule_reviews.json: '
                       f'rule_id={rule["rule_id"]}, stage={stage}, input_digest={binding}, '
                       f'rule_digest={rule_hash}, approved=true, reviewer=<name>, note=<evidence>.')
        else:
            threshold = {'operator': spec['operator'], 'value': spec.get('value')}
            try:
                passed, actual = _execute(spec, context)
            except Exception as exc:
                # Missing/invalid measurable inputs must be fixed, not approved away.
                passed, actual = False, str(exc)
                message = f'{message} | Deterministic input error: {exc}'
        results.append(row(rule['rule_id'], passed, actual, threshold, message, kind='custom_rule', origin='custom'))
    return results
