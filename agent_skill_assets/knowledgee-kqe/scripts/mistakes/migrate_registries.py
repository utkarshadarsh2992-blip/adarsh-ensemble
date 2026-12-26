"""Archival migration for legacy manager/writer/visual/editor registries & standalone reports (Step 2)."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import shutil
import sys
import uuid

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from kqe_paths import (
    FOLDERS, SCHEMA_VERSION, canonical_report, digest, load, normalize_platform,
    now, report_path, row, save,
)
import retry_controller as rc
from mistakes import custom_rule_executor as cre

AGENT_TO_STAGE = {
    '1': 'manager', 'agent1': 'manager', 'agent_1': 'manager', 'manager': 'manager',
    'agent_1_knowledgee_channel_manager': 'manager', 'strategy': 'manager',
    'seo': 'manager', 'analytics': 'manager',
    '2': 'script', 'agent2': 'script', 'agent_2': 'script', 'script': 'script',
    'agent_2_knowledgee_script_writer': 'script', 'writer': 'script', 'research': 'script',
    '3': 'visual', 'agent3': 'visual', 'agent_3': 'visual', 'visual': 'visual',
    'visuals': 'visual', 'thumbnail': 'visual', 'image': 'visual',
    'agent_3_knowledgee_visual_thumbnail': 'visual',
    '4': 'video', 'agent4': 'video', 'agent_4': 'video', 'video': 'video',
    'editor': 'video', 'audio': 'video', 'subtitles': 'video', 'reels_video_editor': 'video',
}

RULE_CONTAINER_KEYS = ('rules', 'checks', 'visual', 'visual_rules', 'custom_checks')
RULE_META_KEYS = ('schema_version', 'version', 'notes', 'description', 'updated_at', 'channel')
MISTAKE_CONTAINER_KEYS = ('mistakes', 'entries', 'items')
MISTAKE_META_KEYS = ('schema_version', 'version', 'notes', 'description', 'updated_at', 'channel')
VALID_RULE_STATUSES = {'active', 'inactive', 'retired'}
VALID_MISTAKE_STATUSES = {'active', 'inactive', 'retired', 'confirmed_logged'}
VALID_REPORT_STATUSES = {'PASS', 'FAIL', 'ESCALATE', 'ESCALATED', 'ESCALATED_FLAG', 'STOP', 'REVIEW_REQUIRED'}


def _strip_internal(rec: dict) -> dict:
    return {k: v for k, v in rec.items() if not k.startswith('_')}


def _parse_format(rec: dict) -> str:
    raw = rec.get('format')
    if raw is None and isinstance(rec.get('check'), dict):
        raw = rec['check'].get('format')
    if raw is None:
        return 'all'
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f'Invalid format value: {raw!r}')
    val = raw.strip().lower()
    if val == 'all':
        return 'all'
    return normalize_platform(val)


def _parse_status(rec: dict, *, allow_confirmed_logged: bool = False) -> str:
    if 'status' in rec and rec['status'] is not None:
        st = rec['status']
        if not isinstance(st, str):
            raise ValueError(f'Invalid status type: {st!r}')
        norm = st.strip().lower()
        allowed = VALID_MISTAKE_STATUSES if allow_confirmed_logged else VALID_RULE_STATUSES
        if norm not in allowed:
            raise ValueError(f'Invalid status value: {st!r}')
        return 'active' if norm == 'confirmed_logged' else norm
    for bkey in ('active', 'enabled'):
        if bkey in rec and rec[bkey] is not None:
            if type(rec[bkey]) is not bool:
                raise ValueError(f'Invalid boolean {bkey}: {rec[bkey]!r}')
            return 'active' if rec[bkey] else 'inactive'
    return 'active'


def _stage_from_record(rec: dict, *, allow_default_from_container: bool = True) -> str:
    if 'stage' in rec and rec['stage'] is not None:
        st = rec['stage']
        if not isinstance(st, str) or st.strip().lower() not in cre.STAGES:
            raise ValueError(f'Unsupported stage value: {st!r}')
        return st.strip().lower()
    for k in ('target_agent', 'agent', 'owner'):
        if k in rec and rec[k] is not None:
            v = rec[k]
            if isinstance(v, int) and not isinstance(v, bool):
                v = str(v)
            if not isinstance(v, str) or v.strip().lower() not in AGENT_TO_STAGE:
                raise ValueError(f'Unresolved {k} owner: {rec[k]!r}')
            return AGENT_TO_STAGE[v.strip().lower()]
    if 'scope' in rec and rec['scope'] is not None:
        sc = rec['scope']
        if not isinstance(sc, str) or sc.strip().lower() not in AGENT_TO_STAGE:
            raise ValueError(f'Unresolved scope: {sc!r}')
        return AGENT_TO_STAGE[sc.strip().lower()]
    if allow_default_from_container and rec.get('_container') in ('visual', 'visual_rules'):
        return 'visual'
    if 'category' in rec and isinstance(rec['category'], str):
        cat = rec['category'].strip().lower()
        if cat in AGENT_TO_STAGE:
            return AGENT_TO_STAGE[cat]
    raise ValueError(f'Cannot resolve stage/owner for record: {_strip_internal(rec)}')


def _stable_id(prefix: str, seed: str) -> str:
    return f"{prefix}_{hashlib.sha256(seed.encode('utf-8')).hexdigest()[:10]}"


def _normalize_rule_spec(raw: dict) -> tuple[str, dict]:
    """Translate legacy rule syntax into canonical KQE check spec or reviewer fallback without narrowing scope."""
    clean = _strip_internal(raw)
    if isinstance(clean.get('check'), dict) and clean.get('enforce') in ('code', 'reviewer'):
        if clean['enforce'] == 'code':
            try:
                cre.validate_check(clean['check'])
                return 'code', dict(clean['check'])
            except (ValueError, TypeError):
                pass
        return 'reviewer', {
            **clean['check'],
            'kind': 'reviewer_checklist',
            'message': clean['check'].get('message') or clean.get('title') or 'Review legacy rule',
        }

    msg = str(
        clean.get('instruction') or clean.get('description') or clean.get('message')
        or clean.get('title') or clean.get('prevent') or clean.get('prevention')
        or (f"Visual rule {clean['key']}={clean['value']}" if 'key' in clean and 'value' in clean else 'Migrated legacy rule')
    )
    rtype = str(clean.get('type') or clean.get('check_type') or '').strip().lower()
    target = clean.get('target')

    # Legacy banned_phrase: NEVER narrow all_text / unspecified scope to scenes.0.voiceover!
    if rtype == 'banned_phrase':
        phrase = clean.get('phrase') if isinstance(clean.get('phrase'), str) else (
            clean.get('value') if isinstance(clean.get('value'), str) else None
        )
        if phrase and phrase.strip() and not clean.get('patterns'):
            val = phrase.strip()
            if target in (None, '', 'all_text'):
                return 'code', {
                    'kind': 'banned_phrase',
                    'field': 'all_text',
                    'operator': '!=',
                    'value': val,
                    'message': msg,
                }
            if target in ('scenes.0.voiceover', 'hook_vo'):
                return 'code', {
                    'kind': 'banned_phrase',
                    'field': 'scenes.0.voiceover',
                    'operator': '!=',
                    'value': val,
                    'message': msg,
                }
        # Regex pattern lists or broader/unknown targets become explicit reviewer items preserving full scope.
        return 'reviewer', {
            'kind': 'reviewer_checklist',
            'field': '',
            'operator': '',
            'value': None,
            'message': f'{msg} (full scope={target or "all_text"}; independently verify across all beats)',
            'legacy_rule': {k: v for k, v in clean.items() if k not in ('mistake_id', 'rule_id')},
        }

    # Legacy max_wpm: NEVER narrow all-beat max_wpm to metrics.hook_wpm!
    if rtype == 'max_wpm':
        val = clean.get('value')
        if type(val) in (int, float) and math.isfinite(val):
            if target in ('hook', 'hook_wpm', 'metrics.hook_wpm'):
                return 'code', {
                    'kind': 'metric_threshold',
                    'field': 'metrics.hook_wpm',
                    'operator': '<=',
                    'value': val,
                    'message': msg,
                }
            if target in (None, '', 'all_beats', 'beats', 'metrics.max_beat_wpm'):
                return 'code', {
                    'kind': 'metric_threshold',
                    'field': 'metrics.max_beat_wpm',
                    'operator': '<=',
                    'value': val,
                    'message': msg,
                }

    # Legacy flat visual rule: e.g. {"key": "max_words", "value": 4}
    if clean.get('key') == 'max_words' and type(clean.get('value')) is int and 0 <= clean['value'] <= 5:
        return 'code', {
            'kind': 'metric_threshold',
            'field': 'metrics.max_cover_text_words',
            'operator': '<=',
            'value': clean['value'],
            'message': msg,
        }

    # Legacy manager title_max
    if clean.get('operator') == 'title_max' and type(clean.get('value')) is int and 1 <= clean['value'] <= 100:
        return 'code', {
            'kind': 'metric_threshold',
            'field': 'metrics.title_chars',
            'operator': '<=',
            'value': clean['value'],
            'message': msg,
        }

    # Any other legacy rule -> explicit reviewer checklist preserving complete legacy payload
    return 'reviewer', {
        'kind': 'reviewer_checklist',
        'field': '',
        'operator': '',
        'value': None,
        'message': msg,
        'legacy_rule': {k: v for k, v in clean.items() if k not in ('mistake_id', 'rule_id')},
    }


def _extract_raw_rules(data, source: str = 'custom_checks.json') -> list[dict]:
    if isinstance(data, list):
        for i, x in enumerate(data):
            if not isinstance(x, dict):
                raise ValueError(f'{source}[{i}]: expected object, got {type(x).__name__}')
        return [dict(x, _container='list') for x in data]
    if isinstance(data, dict):
        if not data:
            return []
        unknown = set(data) - set(RULE_CONTAINER_KEYS) - set(RULE_META_KEYS)
        present = [k for k in RULE_CONTAINER_KEYS if k in data]
        if unknown or not present:
            raise ValueError(f'{source}: unsupported custom_checks container keys: {sorted(data.keys())}')
        out: list[dict] = []
        for k in present:
            v = data[k]
            if k in ('visual', 'visual_rules') and isinstance(v, dict):
                for fk, fv in v.items():
                    if not isinstance(fk, str) or not fk.strip():
                        raise ValueError(f'{source}.{k}: invalid rule key {fk!r}')
                    out.append({'key': fk, 'value': fv, 'stage': 'visual', '_container': k})
            elif isinstance(v, list):
                for i, item in enumerate(v):
                    if not isinstance(item, dict):
                        raise ValueError(f'{source}.{k}[{i}]: expected object, got {type(item).__name__}')
                    out.append(dict(item, _container=k))
            else:
                raise ValueError(f'{source}.{k}: expected array' + (' or flat object' if k in ('visual', 'visual_rules') else ''))
        return out
    raise ValueError(f'{source}: expected array or object, got {type(data).__name__}')


def _extract_raw_mistakes(data, source: str = 'mistake_log.json') -> list[dict]:
    if isinstance(data, list):
        for i, x in enumerate(data):
            if not isinstance(x, dict):
                raise ValueError(f'{source}[{i}]: expected object, got {type(x).__name__}')
        return [dict(x) for x in data]
    if isinstance(data, dict):
        if not data:
            return []
        unknown = set(data) - set(MISTAKE_CONTAINER_KEYS) - set(MISTAKE_META_KEYS)
        present = [k for k in MISTAKE_CONTAINER_KEYS if k in data]
        if unknown or len(present) != 1:
            raise ValueError(f'{source}: unsupported mistake_log container keys: {sorted(data.keys())}')
        arr = data[present[0]]
        if not isinstance(arr, list):
            raise ValueError(f'{source}.{present[0]}: expected array')
        for i, item in enumerate(arr):
            if not isinstance(item, dict):
                raise ValueError(f'{source}.{present[0]}[{i}]: expected object, got {type(item).__name__}')
        return [dict(x) for x in arr]
    raise ValueError(f'{source}: expected array or object, got {type(data).__name__}')


def _archive(path: Path, archive_root: Path, base_dir: Path, archived: list[str]):
    if not path.exists():
        return
    try:
        rel = path.relative_to(base_dir)
    except ValueError:
        rel = Path(path.parent.name) / path.name
    dest = archive_root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dest)
    archived.append(str(dest))


def _migrate_report(stage: str, raw: dict) -> tuple[str, dict | None]:
    """Validate and convert a legacy stage report into canonical v2.0.

    Returns ('SKIP_PENDING', {'attempt': attempt}) for REVIEW_REQUIRED or standalone
    technical-only reports (production_review_complete=False, standalone_technical_only,
    next=REVIEW_REQUIRED, or stage in encoded/technical/mix) so they are NEVER promoted
    to canonical PASS while still preserving their repair attempt in shared/kqe_state.json.
    """
    if not isinstance(raw, dict):
        raise ValueError(f'{stage} report must be a JSON object')
    raw_status = str(raw.get('status') or '').strip().upper()
    if raw_status not in VALID_REPORT_STATUSES:
        raise ValueError(f'{stage} report has unsupported status: {raw.get("status")!r}')

    attempt = raw.get('attempt', 0)
    if type(attempt) is not int or attempt < 0:
        raise ValueError(f'{stage} report has invalid attempt: {attempt!r}')

    raw_stage = str(raw.get('stage') or '').strip().lower()
    raw_mode = str(raw.get('mode') or '').strip().lower()
    raw_next = str(raw.get('next') or '').strip().upper()
    is_technical_only = (
        raw.get('production_review_complete') is False
        or raw_mode == 'standalone_technical_only'
        or raw_next == 'REVIEW_REQUIRED'
        or raw_stage in ('encoded', 'technical', 'mix')
    )
    if raw_status == 'REVIEW_REQUIRED' or is_technical_only:
        if attempt > 2:
            raise ValueError(f'{stage} pending/technical report has attempt > 2: {attempt}')
        return 'SKIP_PENDING', {'attempt': attempt}

    if raw_status in ('ESCALATE', 'ESCALATED', 'ESCALATED_FLAG', 'STOP'):
        status = 'ESCALATED_FLAG'
        attempt = 2
    elif raw_status == 'PASS':
        status = 'PASS'
        if attempt > 2:
            raise ValueError(f'{stage} PASS report has attempt > 2: {attempt}')
    else:
        status = 'ESCALATED_FLAG' if attempt >= 2 else 'FAIL'
        attempt = min(attempt, 2)

    if (raw.get('stage') == stage and isinstance(raw.get('checks'), list) and raw['checks']
            and all(isinstance(c, dict) and isinstance(c.get('id'), str) and isinstance(c.get('passed'), bool) for c in raw['checks'])):
        out = dict(raw)
        out['schema_version'] = SCHEMA_VERSION
        out['stage'] = stage
        out['attempt'] = attempt
        out['max_attempts'] = 2
        out['status'] = status
        out['failed_checks'] = [c for c in out['checks'] if c.get('passed') is not True]
        if status == 'PASS' and out['failed_checks']:
            raise ValueError(f'{stage} PASS report contains failed checks')
        if status != 'PASS' and not out['failed_checks']:
            raise ValueError(f'{stage} {status} report contains no failed checks')
        out.setdefault('escalation_note', '')
        out.setdefault('input_digest', '')
        out.setdefault('timestamp', now())
        return 'MIGRATED', out

    checks = []
    if 'checks' in raw:
        if not isinstance(raw['checks'], list):
            raise ValueError(f'{stage} report checks must be an array')
        for item in raw['checks']:
            if not isinstance(item, dict):
                raise ValueError(f'{stage} report check entry must be an object')
            cid = str(item.get('id') or item.get('check_id') or 'MIGRATED_CHECK')
            passed = item['passed'] if isinstance(item.get('passed'), bool) else (
                str(item.get('status', '')).upper() in ('PASS', 'WARN', 'WARNING')
            )
            checks.append(row(
                cid,
                passed,
                item.get('measured', item.get('actual', item.get('status'))),
                item.get('threshold', item.get('expected', 'migrated')),
                str(item.get('message') or item.get('details') or item.get('detail') or ''),
                kind=str(item.get('type') or 'code'),
                origin=str(item.get('rule_origin') or 'migrated'),
            ))
    if 'failures' in raw:
        if not isinstance(raw['failures'], list):
            raise ValueError(f'{stage} report failures must be an array')
        for fail in raw['failures']:
            if not isinstance(fail, dict):
                raise ValueError(f'{stage} report failure entry must be an object')
            checks.append(row(
                str(fail.get('code') or 'LEGACY_FAILURE'),
                False,
                fail.get('measured', fail.get('diagnostic', fail.get('detail', 'failed'))),
                fail.get('threshold', 'pass'),
                str(fail.get('diagnostic') or fail.get('detail') or fail.get('message') or ''),
                origin='migrated',
            ))
    if not checks:
        checks.append(row(f'MIGRATED_{stage.upper()}_STATUS', status == 'PASS', raw_status, 'PASS',
                          'Migrated from legacy standalone report', origin='migrated'))

    failed = [c for c in checks if c['passed'] is not True]
    if status == 'PASS' and failed:
        raise ValueError(f'{stage} legacy PASS report contains failed checks')
    if status != 'PASS' and not failed:
        checks.append(row(f'MIGRATED_{stage.upper()}_FAILURE', False, raw_status, 'PASS',
                          'Legacy report status was ' + raw_status, origin='migrated'))

    note = str(raw.get('escalation_note') or raw.get('escalation_reason') or '')
    return 'MIGRATED', canonical_report(
        stage=stage,
        attempt=attempt,
        status=status,
        checks=checks,
        escalation_note=note,
        input_digest=str(raw.get('input_digest') or ''),
        max_attempts=2,
        extra={'migrated_from': raw.get('schema') or raw.get('agent') or 'legacy'},
    )


def _replay_journal(root: Path, channel_shared: Path):
    journal = root / 'shared' / '.migrate_transaction.json'
    if not journal.exists():
        return
    pending = load(journal)
    for rel, payload in pending.get('reports', {}).items():
        save(root / rel, payload)
    for rel, pending_rel in pending.get('relocate_pending', []):
        src = root / rel
        dst = root / pending_rel
        if src.exists():
            shutil.copy2(src, dst)
            src.unlink()
    if pending.get('state'):
        save(root / 'shared' / 'kqe_state.json', pending['state'])
    if pending.get('mistakes') is not None and pending.get('rules') is not None:
        if pending['mistakes'] or pending['rules']:
            cre._commit(root, channel_shared, pending['mistakes'], pending['rules'])
    for legacy_path in pending.get('retire_legacy_files', []):
        Path(legacy_path).unlink(missing_ok=True)
    journal.unlink(missing_ok=True)


def _unique_archive_root(video_shared: Path) -> Path:
    base = video_shared / 'legacy_archive'
    for _ in range(16):
        stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%fZ') + '_' + uuid.uuid4().hex[:6]
        candidate = base / stamp
        if not candidate.exists():
            return candidate
    raise RuntimeError('Unable to allocate unique legacy archive directory')


def migrate(video_dir: Path, channel_dir: Path | None = None, dry_run: bool = False) -> dict:
    """Archive and migrate legacy registries and standalone reports to canonical KQE v2.0 (fail-closed)."""
    root = Path(video_dir).resolve()
    channel_shared = (Path(channel_dir).resolve() / 'shared') if channel_dir else (root.parent / 'shared')
    video_shared = root / 'shared'

    with rc.locked(root), cre.registry_lock(root) as (locked_root, locked_channel):
        target_channel = channel_shared if channel_dir else locked_channel
        if not dry_run:
            _replay_journal(locked_root, target_channel)

        archive_root = _unique_archive_root(video_shared)
        archived: list[str] = []

        raw_mistakes: list[dict] = []
        raw_rules: list[dict] = []
        source_files: list[tuple[Path, Path]] = []
        legacy_retire_paths: list[Path] = []

        # Collect from both channel shared/ and video shared/ (including legacy mistakes.json filename)
        seen_bases = []
        for base in (target_channel, video_shared):
            if base not in seen_bases:
                seen_bases.append(base)
        for base in seen_bases:
            for mname in ('mistake_log.json', 'mistakes.json'):
                mp = base / mname
                if mp.exists():
                    raw_mistakes.extend(_extract_raw_mistakes(load(mp), str(mp)))
                    source_files.append((mp, locked_root.parent))
                    if mname == 'mistakes.json':
                        legacy_retire_paths.append(mp)
            rp = base / 'custom_checks.json'
            if rp.exists():
                raw_rules.extend(_extract_raw_rules(load(rp), str(rp)))
                source_files.append((rp, locked_root.parent))

        # Index rules by explicit rule_id/id; reject conflicting duplicate IDs (identical mirrors allowed)
        rules_by_any_id: dict[str, dict] = {}
        dedup_raw_rules: list[dict] = []
        seen_anon_rules: set[str] = set()
        for r in raw_rules:
            rid_raw = r.get('rule_id') if 'rule_id' in r else r.get('id')
            clean_r = _strip_internal(r)
            if rid_raw is not None:
                if not isinstance(rid_raw, str) or not rid_raw.strip():
                    raise ValueError(f'Invalid rule ID: {rid_raw!r}')
                rid = rid_raw.strip()
                if rid in rules_by_any_id:
                    if _strip_internal(rules_by_any_id[rid]) != clean_r:
                        raise ValueError(f'Conflicting duplicate rule ID: {rid}')
                    continue
                rules_by_any_id[rid] = r
                dedup_raw_rules.append(r)
            else:
                fp = digest(clean_r)
                if fp in seen_anon_rules:
                    continue
                seen_anon_rules.add(fp)
                dedup_raw_rules.append(r)

        # Index mistakes by explicit mistake_id/id; reject conflicting duplicate IDs
        mistakes_by_any_id: dict[str, dict] = {}
        dedup_raw_mistakes: list[dict] = []
        seen_anon_mistakes: set[str] = set()
        for m in raw_mistakes:
            mid_raw = m.get('mistake_id') if 'mistake_id' in m else m.get('id')
            clean_m = _strip_internal(m)
            if mid_raw is not None:
                if not isinstance(mid_raw, str) or not mid_raw.strip():
                    raise ValueError(f'Invalid mistake ID: {mid_raw!r}')
                mid = mid_raw.strip()
                if mid in mistakes_by_any_id:
                    if _strip_internal(mistakes_by_any_id[mid]) != clean_m:
                        raise ValueError(f'Conflicting duplicate mistake ID: {mid}')
                    continue
                mistakes_by_any_id[mid] = m
                dedup_raw_mistakes.append(m)
            else:
                fp = digest(clean_m)
                if fp in seen_anon_mistakes:
                    continue
                seen_anon_mistakes.add(fp)
                dedup_raw_mistakes.append(m)

        # Validate explicit rule -> mistake links exist before writing anything
        for r in dedup_raw_rules:
            r_mid = r.get('mistake_id')
            if r_mid is not None:
                if not isinstance(r_mid, str) or not r_mid.strip():
                    raise ValueError(f'Rule has invalid mistake_id: {r_mid!r}')
                if r_mid.strip() not in mistakes_by_any_id:
                    raise ValueError(f'Rule {r.get("rule_id") or r.get("id")} references missing mistake_id: {r_mid}')

        canon_m: dict[str, dict] = {}
        canon_r: dict[str, dict] = {}

        for m in dedup_raw_mistakes:
            mid = str(m.get('mistake_id') or m.get('id') or _stable_id('M', json.dumps(_strip_internal(m), sort_keys=True)))
            stage = _stage_from_record(m)
            m_status = _parse_status(m, allow_confirmed_logged=True)
            m_fmt = _parse_format(m)

            linked_rid = m.get('rule_id') if m.get('rule_id') is not None else m.get('linked_custom_rule_id')
            if linked_rid is not None:
                if not isinstance(linked_rid, str) or not linked_rid.strip():
                    raise ValueError(f'Mistake {mid} has invalid rule_id: {linked_rid!r}')
                linked_rid = linked_rid.strip()
                if linked_rid not in rules_by_any_id:
                    raise ValueError(f'Mistake {mid} references missing rule_id: {linked_rid}')
                matched_rule = rules_by_any_id[linked_rid]
                rid = linked_rid
            else:
                matched_rule = None
                rid = _stable_id('R', mid)

            prevention = (
                m.get('prevention') or m.get('prevent') or m.get('fix_applied')
                or m.get('root_cause') or m.get('description') or m.get('mistake')
            )
            if matched_rule is not None:
                r_stage = _stage_from_record(matched_rule)
                if r_stage != stage:
                    raise ValueError(f'Stage mismatch between mistake {mid} ({stage}) and rule {rid} ({r_stage})')
                enforce, spec = _normalize_rule_spec(matched_rule)
                r_status = _parse_status(matched_rule, allow_confirmed_logged=False)
                r_fmt = _parse_format(matched_rule)
                if r_fmt == 'all' and m_fmt != 'all':
                    r_fmt = m_fmt
                elif m_fmt == 'all' and r_fmt != 'all':
                    m_fmt = r_fmt
                title = str(
                    matched_rule.get('title') or matched_rule.get('instruction')
                    or prevention or m.get('summary') or m.get('mistake') or rid
                )
            else:
                enforce = 'reviewer'
                prevent_text = str(prevention or 'Verify fix for migrated mistake')
                spec = {'kind': 'reviewer_checklist', 'field': '', 'operator': '', 'value': None, 'message': prevent_text}
                r_status = m_status
                r_fmt = m_fmt
                title = str(m.get('title') or m.get('summary') or m.get('issue') or m.get('description') or m.get('mistake') or rid)

            m_record = {
                'mistake_id': mid,
                'rule_id': rid,
                'video_slug': str(m.get('video_slug') or m.get('script_id') or locked_root.name),
                'stage': stage,
                'title': str(m.get('title') or title),
                'category': str(m.get('category') or 'production'),
                'format': m_fmt,
                'description': str(m.get('description') or m.get('summary') or m.get('issue') or m.get('mistake') or title),
                'target_agent': str(m.get('target_agent') or m.get('agent') or stage),
                'enforce': enforce,
                'status': m_status,
                'timestamp': str(m.get('timestamp') or m.get('timestamp_utc') or m.get('date') or now()),
            }
            if isinstance(m.get('evidence'), str) and m['evidence'].strip():
                m_record['evidence'] = m['evidence'].strip()
            if isinstance(m.get('issue'), str) and m['issue'].strip():
                m_record['issue'] = m['issue'].strip()
            if isinstance(prevention, str) and prevention.strip():
                m_record['prevention'] = prevention.strip()
            if isinstance(m.get('root_cause'), str) and m['root_cause'].strip():
                m_record['root_cause'] = m['root_cause'].strip()

            r_record = {
                'rule_id': rid,
                'mistake_id': mid,
                'stage': stage,
                'title': title,
                'format': r_fmt,
                'enforce': enforce,
                'check': spec,
                'status': r_status,
            }

            if mid in canon_m and canon_m[mid] != m_record:
                raise ValueError(f'Conflicting canonical mistake ID: {mid}')
            if rid in canon_r and canon_r[rid] != r_record:
                raise ValueError(f'Conflicting canonical rule ID: {rid}')
            canon_m[mid] = m_record
            canon_r[rid] = r_record

        # Any orphan legacy rules (explicitly having NO mistake_id, e.g. visual templates/custom_checks.json)
        for r in dedup_raw_rules:
            rid = str(r.get('rule_id') or r.get('id') or _stable_id('R', json.dumps(_strip_internal(r), sort_keys=True)))
            if rid in canon_r:
                continue
            stage = _stage_from_record(r)
            r_status = _parse_status(r, allow_confirmed_logged=False)
            r_fmt = _parse_format(r)
            mid = _stable_id('M', rid)
            enforce, spec = _normalize_rule_spec(r)
            title = str(r.get('title') or r.get('instruction') or r.get('description') or spec.get('message') or rid)
            m_record = {
                'mistake_id': mid,
                'rule_id': rid,
                'video_slug': locked_root.name,
                'stage': stage,
                'title': title,
                'category': str(r.get('category') or 'production'),
                'format': r_fmt,
                'description': title,
                'target_agent': stage,
                'enforce': enforce,
                'status': r_status,
                'timestamp': now(),
            }
            r_record = {
                'rule_id': rid,
                'mistake_id': mid,
                'stage': stage,
                'title': title,
                'format': r_fmt,
                'enforce': enforce,
                'check': spec,
                'status': r_status,
            }
            if mid in canon_m and canon_m[mid] != m_record:
                raise ValueError(f'Conflicting generated mistake ID: {mid}')
            canon_m[mid] = m_record
            canon_r[rid] = r_record

        log_list = list(canon_m.values())
        rule_list = list(canon_r.values())
        cre._validate_pair(log_list, rule_list)

        # Validate and plan legacy standalone stage report migrations (never write REVIEW_REQUIRED to kqe_state.json!)
        state_path = video_shared / 'kqe_state.json'
        state = rc.ledger(locked_root) if state_path.exists() else {}
        migrated_reports: list[str] = []
        pending_reports: list[str] = []
        planned_reports: dict[str, dict] = {}
        relocate_pending: list[list[str]] = []
        report_archive_paths: list[tuple[Path, Path]] = []

        for stage in FOLDERS:
            rp = report_path(locked_root, stage)
            if not rp.exists():
                continue
            raw = load(rp)
            if stage in state and state[stage].get('digest') == digest(raw):
                continue
            outcome, canon = _migrate_report(stage, raw)
            if outcome == 'SKIP_PENDING':
                pending_reports.append(stage)
                pending_copy = rp.with_suffix('.pending_review.json')
                pending_rel = str(pending_copy.relative_to(locked_root))
                relocate_pending.append([str(rp.relative_to(locked_root)), pending_rel])
                report_archive_paths.append((rp, locked_root))
                state[stage] = {
                    'attempt': canon['attempt'],
                    'status': rc.PENDING,
                    'digest': digest(raw),
                    'pending_report': pending_rel,
                }
                continue
            migrated_reports.append(stage)
            planned_reports[str(rp.relative_to(locked_root))] = canon
            report_archive_paths.append((rp, locked_root))
            state[stage] = {
                'attempt': canon['attempt'],
                'status': canon['status'],
                'digest': digest(canon),
            }

        if not dry_run:
            # Archive all touched inputs into an immutable unique folder first
            for src, base in source_files + report_archive_paths:
                _archive(src, archive_root, base, archived)
            # Write-ahead journal for atomic replayable commit of reports, state, and registries
            journal_path = video_shared / '.migrate_transaction.json'
            journal_payload = {
                'reports': planned_reports,
                'relocate_pending': relocate_pending,
                'state': state if state else None,
                'mistakes': log_list,
                'rules': rule_list,
                'retire_legacy_files': [str(p) for p in legacy_retire_paths],
            }
            save(journal_path, journal_payload)
            _replay_journal(locked_root, target_channel)

        return {
            'status': 'DRY_RUN' if dry_run else 'MIGRATED',
            'migrated_mistakes': len(log_list),
            'migrated_rules': len(rule_list),
            'migrated_reports': migrated_reports,
            'pending_reports': pending_reports,
            'archived_files': archived,
        }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--video-dir', required=True, type=Path)
    parser.add_argument('--channel-dir', type=Path, default=None)
    parser.add_argument('--dry-run', action='store_true')
    args = parser.parse_args(argv)
    try:
        result = migrate(args.video_dir, args.channel_dir, dry_run=args.dry_run)
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    except (ValueError, OSError, TypeError, KeyError, RuntimeError) as exc:
        print(f'Migration blocked: {exc}', file=sys.stderr)
        return 3


if __name__ == '__main__':
    raise SystemExit(main())
