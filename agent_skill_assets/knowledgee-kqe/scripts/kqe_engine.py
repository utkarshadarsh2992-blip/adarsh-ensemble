#!/usr/bin/env python3
"""Single entry point used by the four production agents."""
import argparse
import json
from pathlib import Path
import sys
from kqe_paths import EXIT_BLOCKED, EXIT_ESCALATED, EXIT_FAIL, EXIT_PASS, EXIT_REVIEW_REQUIRED, FOLDERS, load, row, save
import retry_controller as rc
from checks import script_check, visual_check, manager_check, video_check
from factcheck import extract_blind_claims, validate_factcheck
from mistakes import custom_rule_executor, mistake_logger, migrate_registries
from approval import approval_gate

MODULES = dict(manager=manager_check, script=script_check, visual=visual_check, video=video_check)


def display(report):
    print(f"{report['stage']}  {report['status']}  |  fixes {report['attempt']}/{report['max_attempts']}")
    print('RESULT  CHECK ID                 MEASURED  |  THRESHOLD  |  DETAILS')
    for c in report['checks']:
        flag = 'WARN' if 'WARNING' in c['message'] and c['passed'] else 'PASS' if c['passed'] else 'FAIL'
        print(f"{flag:6}  {c['id']:<23}  {c['measured']}  |  {c['threshold']}  |  {c['message']}")
    if report['escalation_note']:
        print(report['escalation_note'])
    return {
        'PASS': EXIT_PASS,
        'FAIL': EXIT_FAIL,
        rc.PENDING: EXIT_REVIEW_REQUIRED,
        rc.STOP: EXIT_ESCALATED,
        rc.BLOCKED: EXIT_BLOCKED,
    }[report['status']]


_PENDING_REVIEW_IDS = {
    'CHK_COVERAGE_REVIEW',
    'VIS_AUDIT_REVIEW',
    'CHK_VIDEO_EDIT_REVIEW',
}


_OPERATIONAL_PREFIXES = (
    'FileNotFoundError:',
    'LockTimeoutError:',
    'SubprocessTimeoutError:',
    'OperationalError:',
    'TimeoutError:',
    'TRANSIENT_HTTP:',
)


_EXTERNAL_BINARIES = ('ffmpeg', 'ffprobe', 'fc-match')


def _is_missing_binary_text(text_val):
    if not isinstance(text_val, str):
        return False
    low = text_val.lower()
    if 'missing binary' in low:
        return True
    if 'no such file or directory' in low or 'not found' in low or 'filenotfounderror' in low:
        return any(f"'{b}'" in low or f'"{b}"' in low or f' {b} ' in low or low.endswith(f' {b}') or f':{b}' in low for b in _EXTERNAL_BINARIES)
    return False


def _is_operational_blocker(check):
    measured = check.get('measured')
    message = check.get('message')
    if isinstance(message, str) and 'TRANSIENT_OPERATIONAL:' in message:
        return True
    if _is_missing_binary_text(measured) or _is_missing_binary_text(message):
        return True
    if isinstance(measured, str) and measured.startswith(_OPERATIONAL_PREFIXES):
        if measured.startswith('FileNotFoundError:'):
            return check['id'].startswith('CHK_') and check['id'].endswith('_INPUT')
        return True
    return False


def _classify_non_defect_status(checks, missing_factcheck):
    failed = [c for c in checks if c.get('passed') is not True]
    if not failed:
        return None
    if all(_is_operational_blocker(c) for c in failed):
        return rc.BLOCKED
    pending_ids = set(_PENDING_REVIEW_IDS)
    if missing_factcheck and any(c['id'] == 'FACT_BLIND_PAYLOAD' and c.get('passed') is True for c in checks):
        pending_ids.add('FACT_REPORT_SCHEMA')
    if all(c['id'] in pending_ids for c in failed):
        return rc.PENDING
    return None


def failure(code, exc):
    return row(code, False, f'{type(exc).__name__}: {exc}', 'valid input and successful check',
               'Correct the input or dependency; never skip this check.')


def run(root, stage, retry=False, skip_http=False):
    with rc.locked(root):
        state = rc.ledger(root)
        old = rc.previous(root, stage, state)
        if old and old['status'] == rc.STOP:
            print('REFUSED: no further automated attempts.')
            return display(old)
        if retry and (not old or old['status'] not in ('FAIL', rc.PENDING, rc.BLOCKED)):
            raise ValueError('retry requires an existing FAIL')
        checks = []
        try:
            custom_rule_executor.sync(root)
        except Exception as e:
            checks.append(failure('CHK_REGISTRY', e))
        blind = root / '02_script/claims_blind.json'
        report_file = root / '02_script/factcheck_report.json'
        needs_review = stage in ('script', 'factcheck') and not report_file.exists()
        if stage in ('script', 'factcheck') and not blind.exists():
            try:
                save(blind, extract_blind_claims.extract(root))
            except Exception as e:
                checks.append(failure('CHK_BLIND_EXTRACTION', e))
        try:
            signature = rc.fingerprint(root, stage)
        except Exception as e:
            signature = 'invalid inputs'
            checks.append(failure('CHK_INPUT_DIGEST', e))
        attempt = rc.start(old, retry, signature, operational_retries=int((state.get(stage) or {}).get('operational_retries', 0)))
        if attempt is None:
            print(f"Unchanged {old['status']}. Repair inputs or use retry for a fresh check.")
            if needs_review and any(c['id'] == 'FACT_BLIND_PAYLOAD' and c['passed'] for c in old['checks']):
                prompt()
            return display(old)
        report_metrics = None
        if stage in MODULES:
            try:
                if stage in ('manager', 'script'):
                    results, context = MODULES[stage].check(root, check_urls=not skip_http)
                else:
                    results, context = MODULES[stage].check(root)
                checks.extend(results)
                if isinstance(context, dict) and isinstance(context.get('metrics'), dict):
                    report_metrics = context['metrics']
            except Exception as e:
                checks.append(failure('CHK_' + stage.upper() + '_INPUT', e))
            else:
                try:
                    checks.extend(custom_rule_executor.check(root, stage, context))
                except Exception as e:
                    checks.append(failure('CHK_CUSTOM_RULES', e))
        if stage in ('script', 'factcheck'):
            try:
                checks.extend(validate_factcheck.check(root, check_urls=not skip_http))
            except Exception as e:
                checks.append(failure('CHK_BLIND_REVIEW', e))
            if stage == 'script' and 'factcheck' in state and state['factcheck']['status'] != 'PASS':
                checks.append(row('CHK_REVIEW_STAGE', False, state['factcheck']['status'], 'PASS',
                                  'Resolve the independent review stage first.', 'blind_review'))
            if needs_review and any(c['id'] == 'FACT_BLIND_PAYLOAD' and c['passed'] for c in checks):
                prompt()
        if signature != 'invalid inputs':
            try:
                if signature != rc.fingerprint(root, stage):
                    checks.append(row('CHK_CHANGED', False, 'inputs changed', 'stable files',
                                      'Do not edit during a run.'))
            except Exception as exc:
                checks.append(failure('CHK_INPUT_DIGEST', exc))
        for i, item in enumerate(checks):
            try:
                json.dumps(item, allow_nan=False)
            except (ValueError, TypeError, OverflowError) as exc:
                checks[i] = failure(item['id'], exc)
        if report_metrics is not None:
            try:
                json.dumps(report_metrics, allow_nan=False)
            except (ValueError, TypeError, OverflowError) as exc:
                checks.append(failure('CHK_METRICS_FINITE', exc))
                report_metrics = None
        status_override = _classify_non_defect_status(checks, needs_review)
        result = rc.finish(root, stage, state, attempt, checks, signature,
                           metrics=report_metrics, status_override=status_override)
        return display(result)


def prompt():
    print('Give a NEW isolated reviewer only this prompt and the validated blind payload. Do not send this terminal log.')
    print((Path(__file__).parent / 'factcheck/reviewer_prompt_template.md').read_text(encoding='utf-8'))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    try:
        if argv and argv[0] == 'mistake':
            return mistake_logger.main(argv[1:])
        if argv and argv[0] == 'approval':
            return approval_gate.main(argv[1:])
        if argv and argv[0] == 'migrate':
            return migrate_registries.main(argv[1:])
        parser = argparse.ArgumentParser(description=__doc__,
                                         epilog='Also: mistake --help | approval --help | migrate --help')
        parser.add_argument('action', choices=['run', 'retry'])
        parser.add_argument('--stage', required=True, choices=list(FOLDERS))
        parser.add_argument('--video-dir', required=True, type=Path)
        parser.add_argument('--skip-http', action='store_true',
                            help='Validate URL syntax offline without live HTTP requests')
        args = parser.parse_args(argv)
        return run(args.video_dir.resolve(), args.stage, args.action == 'retry', skip_http=args.skip_http)
    except Exception as exc:
        print(f'KQE BLOCKED: {exc}', file=sys.stderr)
        return EXIT_BLOCKED


if __name__ == '__main__':
    sys.exit(main())
