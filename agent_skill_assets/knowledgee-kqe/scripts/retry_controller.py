"""A baseline check costs zero fixes. Any changed re-check after FAIL costs a fix."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
from kqe_paths import (
    DEFAULT_LOCK_TIMEOUT, FOLDERS, SCHEMA_VERSION, acquire_lock,
    atomic_text, digest, load, now, report_path, save,
)

MAX = 2
MAX_OPERATIONAL_RETRIES = 6
STOP = 'ESCALATED_FLAG'
PENDING = 'PENDING_REVIEW'
BLOCKED = 'BLOCKED'
VALID_STATUSES = ('PASS', 'FAIL', STOP, PENDING, BLOCKED)
TEMPLATE_FILES = {'review_template.json', 'edit_review_template.json'}
STAGE_JOURNAL = 'shared/.kqe_stage_journal.json'


@contextmanager
def locked(root, timeout=DEFAULT_LOCK_TIMEOUT):
    if not root.is_dir():
        raise ValueError('video directory does not exist')
    for part in (*FOLDERS.values(), '05_approval', 'shared'):
        if (root / part).is_symlink():
            raise ValueError(f'unsafe directory: {part}')
    (root / 'shared').mkdir(exist_ok=True)
    with acquire_lock(root / 'shared/.kqe.lock', timeout=timeout):
        yield


def archive_packet(packet_path, *, remove_source=True):
    """Archive an existing approval packet immutably under 05_approval/archive/."""
    packet_path = Path(packet_path)
    if not packet_path.is_file() or packet_path.is_symlink():
        return None
    raw = packet_path.read_bytes()
    h12 = hashlib.sha256(raw).hexdigest()[:12]
    ts = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    archive_dir = packet_path.parent / 'archive'
    archive_dir.mkdir(parents=True, exist_ok=True)
    dest = archive_dir / f'packet_{ts}_{h12}.md'
    counter = 1
    while dest.exists():
        if dest.read_bytes() == raw:
            if remove_source:
                packet_path.unlink(missing_ok=True)
            return dest
        dest = archive_dir / f'packet_{ts}_{h12}_{counter}.md'
        counter += 1
    atomic_text(dest, raw.decode('utf-8'))
    if remove_source:
        packet_path.unlink(missing_ok=True)
    return dest


def _commit_stage_payload(root, stage, report, state):
    save(report_path(root, stage), report)
    save(root / 'shared/kqe_state.json', state)
    packet = root / '05_approval/approval_packet.md'
    if packet.is_file():
        archive_packet(packet, remove_source=True)


def replay_stage_journal(root):
    """Replay an interrupted stage commit journal before validating report/ledger parity."""
    journal = Path(root) / STAGE_JOURNAL
    if not journal.exists():
        return False
    pending = load(journal)
    if (not isinstance(pending, dict) or pending.get('stage') not in FOLDERS
            or not isinstance(pending.get('report'), dict)
            or not isinstance(pending.get('state'), dict)):
        raise ValueError('corrupt stage commit journal; stop for human review')
    stage = pending['stage']
    report = pending['report']
    state = pending['state']
    rec = state.get(stage)
    if not isinstance(rec, dict) or rec.get('digest') != digest(report):
        raise ValueError('inconsistent stage commit journal; stop for human review')
    _commit_stage_payload(Path(root), stage, report, state)
    journal.unlink(missing_ok=True)
    return True


def fingerprint(root, stage):
    paths = {root / '01_brief/brief.json'}
    if stage == 'manager':
        paths.add(root / '01_brief/seo_package.json')
        paths.add(root / '01_brief/learning_context.json')
    if stage in ('factcheck', 'script', 'visual', 'video'):
        paths.add(root / '02_script/script.json')
    if stage in ('factcheck', 'script'):
        for name in ('claims_blind.json', 'research_notes.json', 'factcheck_report.json'):
            paths.add(root / '02_script' / name)
    if stage == 'script':
        paths.add(root / '02_script/coverage_review.json')
    if stage == 'visual':
        paths.add(root / '01_brief/seo_package.json')
    if stage in ('visual', 'video'):
        paths.update(p for p in (root / FOLDERS[stage]).rglob('*') if p.name not in TEMPLATE_FILES)
        paths.discard(report_path(root, stage))
    if stage == 'video':
        paths.add(root / '03_visuals/asset_manifest.json')
    hashes = {}
    for p in sorted(paths):
        if p.is_symlink():
            raise ValueError(f'symlink not allowed: {p.name}')
        if p.is_dir():
            continue
        key = str(p.relative_to(root))
        if not p.exists():
            hashes[key] = None
            continue
        h = hashlib.sha256()
        with p.open('rb') as f:
            for block in iter(lambda: f.read(1024 * 1024), b''):
                h.update(block)
        hashes[key] = h.hexdigest()
    if stage == 'manager':
        audits_dir = root.parent / 'shared/audits'
        if audits_dir.is_symlink():
            raise ValueError('symlink not allowed: shared/audits')
        if audits_dir.is_dir():
            for ap in sorted(audits_dir.rglob('audit.json')):
                if any(part.startswith('.staging-') for part in ap.relative_to(audits_dir).parts):
                    continue
                if ap.is_symlink():
                    raise ValueError(f'symlink not allowed: {ap.name}')
                if ap.is_file():
                    h = hashlib.sha256()
                    with ap.open('rb') as f:
                        for block in iter(lambda: f.read(1024 * 1024), b''):
                            h.update(block)
                    hashes['channel_audits/' + str(ap.relative_to(audits_dir))] = h.hexdigest()
    if stage == 'visual':
        for prefix, bdir in (('channel_brand', root.parent / 'shared/brand'), ('video_brand', root / 'shared/brand')):
            if bdir.is_symlink():
                raise ValueError(f'symlink not allowed: {prefix}')
            if bdir.is_dir():
                for bp in sorted(bdir.rglob('*')):
                    if bp.is_symlink():
                        raise ValueError(f'symlink not allowed: {bp.name}')
                    if bp.is_file():
                        h = hashlib.sha256()
                        with bp.open('rb') as f:
                            for block in iter(lambda: f.read(1024 * 1024), b''):
                                h.update(block)
                        hashes[f'{prefix}/{bp.relative_to(bdir)}'] = h.hexdigest()
    from mistakes.custom_rule_executor import fingerprint_paths
    for p in fingerprint_paths(root, stage):
        key = str(p.relative_to(root.parent))
        data = load(p) if p.exists() else []
        if isinstance(data, dict):
            data = data[{'custom_checks.json': 'rules', 'mistake_log.json': 'mistakes',
                         'custom_rule_reviews.json': 'reviews'}[p.name]]
        hashes[key] = [r for r in data if r.get('stage') == stage]
        if p.name == 'custom_rule_reviews.json' and hashes[key]:
            from mistakes.custom_rule_executor import review_input_digest
            hashes['review_sources'] = review_input_digest(root, stage, {})
    return digest(hashes)


def ledger(root):
    replay_stage_journal(root)
    path = root / 'shared/kqe_state.json'
    data = load(path) if path.exists() else {}
    if not isinstance(data, dict):
        raise ValueError('invalid retry state; stop for human review')
    for st in FOLDERS:
        if st not in data and report_path(root, st).exists():
            if st == 'video' and isinstance(data.get('editor_job'), dict):
                continue
            raise ValueError(f'{st} report without retry state; restore state, do not reset')
        if st in data:
            record = data[st]
            if (type(record['attempt']) is not int or not 0 <= record['attempt'] <= MAX or
                    record['status'] not in VALID_STATUSES or
                    (record['status'] == STOP and record['attempt'] != MAX) or
                    (record['status'] == 'FAIL' and record['attempt'] == MAX)):
                raise ValueError(f'invalid state for {st}; stop')
    return data


def previous(root, stage, state):
    if stage not in state:
        return None
    rp = report_path(root, stage)
    migrated_pending = (
        not rp.exists()
        and state[stage].get('status') == PENDING
        and isinstance(state[stage].get('pending_report'), str)
        and bool(state[stage]['pending_report'])
    )
    if migrated_pending:
        rp = root / state[stage]['pending_report']
    old = load(rp)
    if state[stage]['digest'] != digest(old):
        raise ValueError(f'{stage} report modified outside KQE; restore before proceeding')
    if migrated_pending:
        return {
            **old,
            'status': PENDING,
            'attempt': state[stage]['attempt'],
            'input_digest': '',
        }
    return old


def start(old, retry, signature, operational_retries=None):
    if old and old['status'] == STOP:
        return None
    if retry and (not old or old['status'] not in ('FAIL', PENDING, BLOCKED)):
        raise ValueError('retry requires an existing FAIL')
    if not old:
        return 0
    if old['status'] in (PENDING, BLOCKED):
        if not retry and old['input_digest'] == signature:
            return None
        ops = int(operational_retries if operational_retries is not None else old.get('operational_retries', 0))
        if ops >= MAX_OPERATIONAL_RETRIES:
            raise ValueError(f'operational retry cap ({MAX_OPERATIONAL_RETRIES}) exceeded; stop for human review')
        # Missing reviews and upstream prerequisites never spend the 2-repair budget (KQE-08).
        return old['attempt']
    if old['status'] == 'FAIL':
        if not retry and old['input_digest'] == signature:
            return None  # print cached failure; explicit retry also handles transient HTTP errors
        return old['attempt'] + 1
    return old['attempt']


def finish(root, stage, state, attempt, checks, signature, metrics=None, status_override=None):
    if not checks or not 0 <= attempt <= MAX:
        raise ValueError('invalid check result or retry count')
    failed = [c for c in checks if c['passed'] is not True]
    if not failed:
        status = 'PASS'
    elif status_override in (PENDING, BLOCKED):
        status = status_override
    else:
        status = STOP if attempt >= MAX else 'FAIL'
    note = ''
    if status == STOP:
        note = 'STOP: two repairs exhausted. Human review required. ' + '; '.join(
            f"{c['id']}: {c['measured']} vs {c['threshold']}" for c in failed)
    elif status == PENDING:
        note = 'PENDING_REVIEW: independent review required before stage can pass (repair budget unchanged).'
    elif status == BLOCKED:
        note = 'BLOCKED: missing upstream prerequisite or environment blocker (repair budget unchanged).'
    report = dict(schema_version=SCHEMA_VERSION, stage=stage, attempt=attempt, max_attempts=MAX,
                  status=status, checks=checks, failed_checks=failed, escalation_note=note,
                  timestamp=now(), input_digest=signature)
    if metrics is not None:
        report['metrics'] = metrics
    prev_ops = int((state.get(stage) or {}).get('operational_retries', 0))
    op_retries = (prev_ops + 1) if status in (PENDING, BLOCKED) else 0
    state[stage] = {'attempt': attempt, 'status': status, 'digest': digest(report), 'operational_retries': op_retries}
    # Write-ahead stage commit journal ensures interrupted multi-file commits recover cleanly.
    journal = root / STAGE_JOURNAL
    save(journal, {'stage': stage, 'report': report, 'state': state})
    _commit_stage_payload(root, stage, report, state)
    journal.unlink(missing_ok=True)
    return report


def read_editor_job(root):
    """Read unified Agent 4 job state from shared/kqe_state.json (replaces legacy .kqe/state.json)."""
    data = ledger(Path(root))
    job = data.get('editor_job')
    return dict(job) if isinstance(job, dict) else None


def write_editor_job(root, job_state):
    """Atomically persist Agent 4 job state into shared/kqe_state.json."""
    root = Path(root)
    data = ledger(root)
    data['editor_job'] = job_state
    save(root / 'shared/kqe_state.json', data)
    return data['editor_job']
