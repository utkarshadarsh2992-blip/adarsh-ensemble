"""Append confirmed mistakes and their permanent rules in one recoverable transaction."""
from __future__ import annotations

import argparse
import json
import re
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kqe_paths import load, save, row, now, words, digest, normalize_platform
from mistakes import custom_rule_executor as executor

CANONICAL_TARGET_AGENTS = (
    'manager', 'script_writer', 'fact_checker',
    'visual_thumbnail', 'video_editor', 'all',
)
VALID_TARGET_AGENTS = set(CANONICAL_TARGET_AGENTS) | {
    'agent1', 'agent2', 'agent3', 'agent4', '1', '2', '3', '4',
}


def _validate_target_agent(target_agent: str | int) -> str | int:
    if isinstance(target_agent, bool):
        raise ValueError(f'Invalid target_agent: {target_agent!r}')
    if isinstance(target_agent, int):
        if target_agent in (1, 2, 3, 4):
            return target_agent
        raise ValueError(f'Invalid target_agent: {target_agent!r}; allowed: {", ".join(CANONICAL_TARGET_AGENTS)}')
    if isinstance(target_agent, str):
        norm = target_agent.strip().lower()
        if norm in VALID_TARGET_AGENTS:
            return norm
    raise ValueError(f'Invalid target_agent: {target_agent!r}; allowed: {", ".join(CANONICAL_TARGET_AGENTS)}')


def _normalize_format(fmt: str) -> str:
    if fmt is None:
        return 'all'
    raw = str(fmt).strip().lower()
    if raw in ('', 'all'):
        return 'all'
    return normalize_platform(raw)


def infer_check(stage, title, description):
    """Only infer unambiguous built-in lessons; unknown prose requires review."""
    text = f'{title} {description}'.casefold()
    explicit_words = re.search(r'(?:\d+\s+(?:spoken\s+)?words?\b|words?\s*[<>]=?\s*\d+)', text)
    if stage == 'script' and 'hook' in text and explicit_words:
        # A production timing defect (27 words/2.5s) is NOT a 27-word allowance.
        applies_to = {'formats': ['reels', 'shorts']}
        dur_match = re.search(r'\b(\d+(?:\.\d+)?)\s*(?:s|sec|seconds?)\b', text)
        if dur_match:
            beat_s = float(dur_match.group(1))
            if 0 < beat_s <= 5.0:
                # The scope is the observed defect's beat duration, not a relaxed
                # multiplier. This keeps a 2.5s hook rule from leaking to 4s+ beats.
                applies_to['max_beat_duration_sec'] = round(beat_s, 2)
        return {'kind': 'word_limit', 'field': 'scenes.0.voiceover',
                'operator': 'max_words', 'value': 7,
                'applies_to': applies_to,
                'message': 'Keep the first spoken hook to at most 7 words; shorten or split the hook.'}
    return None


def add(root: Path, *, stage: str, title: str, category: str, description: str,
        target_agent: str | int, enforce: str = 'code', check_spec=None,
        fmt: str = 'all', evidence: str | None = None, prevention: str | None = None,
        issue: str | None = None, root_cause: str | None = None,
        applies_to: dict | None = None):
    if stage not in executor.STAGES or enforce not in {'code', 'reviewer'}:
        raise ValueError('Invalid stage/enforce')
    if not all(isinstance(v, str) and v.strip() for v in (title, category, description)):
        raise ValueError('Title, category and description must be nonempty')
    target_agent = _validate_target_agent(target_agent)
    norm_fmt = _normalize_format(fmt)
    spec = check_spec if check_spec is not None else infer_check(stage, title, description)
    rule_scope = None
    if isinstance(applies_to, dict):
        rule_scope = dict(applies_to)
    elif isinstance(spec, dict) and isinstance(spec.get('applies_to'), dict):
        rule_scope = dict(spec['applies_to'])
    if rule_scope is not None:
        if norm_fmt != 'all':
            rule_scope['formats'] = [norm_fmt]
        elif 'formats' in rule_scope and isinstance(rule_scope['formats'], list):
            rule_scope['formats'] = [normalize_platform(f) for f in rule_scope['formats']]
        if 'max_beat_duration_sec' in rule_scope:
            val = rule_scope['max_beat_duration_sec']
            if isinstance(val, bool) or not isinstance(val, (int, float)) or val <= 0:
                raise ValueError('applies_to.max_beat_duration_sec must be a positive number')
    reason = ''
    if enforce == 'code':
        try:
            executor.validate_check(spec)
        except (ValueError, TypeError, re.error) as exc:
            enforce, reason = 'reviewer', str(exc)
    if enforce == 'reviewer':
        base_msg = (prevention.strip() if isinstance(prevention, str) and prevention.strip()
                    else f'{title}: {description}')
        spec = {'kind': 'reviewer_checklist', 'field': '', 'operator': '', 'value': None,
                'message': f'{base_msg}. Independently verify the correction before signing off.'
                           + (f' Automatic inference unavailable: {reason}.' if reason else '')}
        if isinstance(check_spec, dict) and check_spec.get('report_check'):
            spec['report_check'] = check_spec['report_check']
        if check_spec is not None:
            spec['requested_check'] = check_spec
    else:
        spec = dict(spec)
        spec.setdefault('message', prevention.strip() if isinstance(prevention, str) and prevention.strip() else f'{title}: {description}')
    identifier = uuid.uuid4().hex
    mistake_id, rule_id = f'MST_{identifier}', f'CUSTOM_{identifier}'
    with executor.registry_lock(root) as (root, channel):
        log, rules = executor._sync_locked(root, channel)
        mistake = {'mistake_id': mistake_id, 'timestamp': now(), 'video_slug': root.name,
                   'stage': stage, 'title': title, 'category': category, 'description': description,
                   'target_agent': target_agent, 'enforce': enforce, 'rule_id': rule_id,
                   'format': norm_fmt, 'status': 'active'}
        if isinstance(evidence, str) and evidence.strip():
            mistake['evidence'] = evidence.strip()
        if isinstance(prevention, str) and prevention.strip():
            mistake['prevention'] = prevention.strip()
        if isinstance(issue, str) and issue.strip():
            mistake['issue'] = issue.strip()
        if isinstance(root_cause, str) and root_cause.strip():
            mistake['root_cause'] = root_cause.strip()
        rule = {'rule_id': rule_id, 'mistake_id': mistake_id, 'stage': stage, 'title': title,
                'format': norm_fmt, 'enforce': enforce, 'check': spec, 'status': 'active'}
        if rule_scope is not None:
            rule['applies_to'] = rule_scope
        executor._commit(root, channel, log + [mistake], rules + [rule])
    return mistake, rule


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--add', action='store_true', required=True, help='Record a confirmed mistake')
    roots = parser.add_mutually_exclusive_group(required=True)
    roots.add_argument('--video', type=Path, help='Video folder path (not channel URL)')
    roots.add_argument('--video-dir', type=Path, help='Alias for --video')
    parser.add_argument('--stage', choices=sorted(executor.STAGES), required=True)
    parser.add_argument('--title', required=True)
    parser.add_argument('--category', required=True)
    parser.add_argument('--description', required=True)
    parser.add_argument('--target_agent', '--target-agent', dest='target_agent', required=True)
    parser.add_argument('--enforce', choices=['code', 'reviewer'], default='code')
    parser.add_argument('--check-json', help='Declarative check JSON literal or path to a JSON file')
    parser.add_argument('--format', dest='fmt', default='all', help='Applicable format: all | reels | shorts | long_form')
    parser.add_argument('--evidence', default=None, help='Concrete supporting evidence for the mistake')
    parser.add_argument('--prevent', '--prevention', dest='prevention', default=None, help='Corrective prevention instruction')
    parser.add_argument('--issue', default=None, help='Short issue summary')
    parser.add_argument('--root-cause', dest='root_cause', default=None, help='Optional root cause note')
    parser.add_argument('--max-beat-duration', dest='max_beat_duration', type=float, default=None,
                        help='Optional maximum beat-0 duration in seconds for scoped rules')
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    try:
        spec = None
        if args.check_json is not None:
            raw = args.check_json.strip()
            spec = json.loads(raw) if raw.startswith(('{', '[')) else load(Path(raw))
        scope = None
        if args.max_beat_duration is not None:
            scope = {'max_beat_duration_sec': args.max_beat_duration}
            if args.fmt and args.fmt != 'all':
                scope['formats'] = [_normalize_format(args.fmt)]
        mistake, rule = add(args.video or args.video_dir, stage=args.stage, title=args.title,
                            category=args.category, description=args.description,
                            target_agent=args.target_agent, enforce=args.enforce, check_spec=spec,
                            fmt=args.fmt, evidence=args.evidence, prevention=args.prevention,
                            issue=args.issue, root_cause=args.root_cause, applies_to=scope)
        print(json.dumps({'mistake': mistake, 'rule': rule}, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, TypeError, KeyError) as exc:
        print(f'Mistake logging failed (nothing silently discarded): {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
