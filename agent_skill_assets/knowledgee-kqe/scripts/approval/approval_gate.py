#!/usr/bin/env python3
"""Generate a local decision record. Never publish or contact a channel API."""
import argparse
import hashlib
from html import escape
import json
from pathlib import Path
import re
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from kqe_paths import (
    STAGES, atomic_text, digest, load, now, platform_of, report_path,
    run_bounded_subprocess, target_duration_of, text,
)
import retry_controller as rc
from mistakes import custom_rule_executor


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def _probe_duration(path: Path):
    try:
        res = run_bounded_subprocess(
            ['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'json', str(path)],
            timeout=30.0, capture_output=True, text=True,
        )
        if res.returncode == 0:
            val = float(json.loads(res.stdout)['format']['duration'])
            if val > 0:
                return val
    except Exception:
        pass
    return None


def _chapter_ref(seo: dict, plat_disp) -> str:
    ch = seo.get('chapters')
    lines = []
    if isinstance(ch, list) and ch and all(isinstance(x, str) and x.strip() for x in ch):
        lines = [x.strip() for x in ch]
    elif isinstance(seo.get('description'), str):
        lines = [l.strip() for l in seo['description'].splitlines() if re.match(r'^\s*\d+\s*:', l)]
    if lines:
        ch_hash = digest(lines)[:12]
        return f'{len(lines)} chapters ({lines[0]} .. {lines[-1]}) · sha256:{ch_hash}'
    if plat_disp == 'reels':
        return 'none (Reels)'
    return 'none'


def cell(value):
    if not isinstance(value,str):
        value = json.dumps(value,ensure_ascii=False)
    return escape(value,quote=False).replace('|','&#124;').replace('\n','<br>').replace('\r','')


def table(head,rows):
    return ['| '+' | '.join(head)+' |','|'+'---|'*len(head)]+[
        '| '+' | '.join(map(cell,r))+' |' for r in rows]


def confirmed(value):
    if not isinstance(value,str):
        return False
    return bool(re.fullmatch(r'(?:(?:yes|haan)[, ]+)?(?:i (?:explicitly )?approve(?: (?:this|the))?(?: (?:approval )?packet)?|approved(?: for (?:publishing|publication))?|approve|manzoor hai|meri manzoori hai)[.! ]*',value.strip(),re.I))


def build(root):
    blocks, warnings, manual_403 = [], [], []
    try:
        custom_rule_executor.sync(root)
        state = rc.ledger(root)
    except Exception as exc:
        blocks.append(f'Registry / state: {exc}')
        state = {}
    reports = {}
    for stage in (*STAGES,'factcheck'):
        if stage=='factcheck' and stage not in state and not report_path(root,stage).exists():
            continue  # script already includes the mandatory blind validation
        try:
            report = load(report_path(root,stage))
            reports[stage] = report
            if report['status']!='PASS':
                blocks.append(f"{stage}: {report['status']}")
            for check in report['checks']:
                if check['passed'] is not True:
                    blocks.append(f"{stage} {check['id']}: {check['measured']} vs {check['threshold']}")
                elif 'WARNING' in check['message']:
                    warnings.append(f"{stage} {check['id']}: {check['message']}")
                if check.get('measured') == 403:
                    url_part = str(check.get('message', '')).split('. ', 1)[-1]
                    manual_403.append([stage, check.get('id'), 403, url_part])
            if (not report['checks'] or report['failed_checks'] or report['stage']!=stage or
                    rc.previous(root,stage,state)!=report or state[stage]['status']!='PASS'):
                blocks.append(stage+': inconsistent or untrusted report')
            if report['input_digest']!=rc.fingerprint(root,stage):
                blocks.append(stage+': input changed; run again')
        except Exception as exc:
            blocks.append(f'{stage}: missing, malformed or stale report ({exc})')
    def read(name):
        try:
            obj = load(root/name)
            if not isinstance(obj,dict):
                raise ValueError('expected object')
            return obj
        except Exception as e:
            blocks.append(f'{name}: {e}')
            return {}
    script = read('02_script/script.json')
    brief = read('01_brief/brief.json')
    seo = read('01_brief/seo_package.json')
    blind = read('02_script/claims_blind.json')
    facts = read('02_script/factcheck_report.json')
    visuals = read('03_visuals/asset_manifest.json')
    def entries(obj,key):
        data = obj.get(key,[])
        return [v for v in data if isinstance(v,dict)] if isinstance(data,list) else []
    # CM-05/11: Reject conflicting nonempty caption and description in seo_package.json
    cap_val = seo.get('caption') if isinstance(seo, dict) else None
    desc_val = seo.get('description') if isinstance(seo, dict) else None
    if text(cap_val) and text(desc_val) and cap_val.strip() != desc_val.strip():
        blocks.append('seo_package.json: conflicting nonempty caption and description fields')

    try:
        plat_disp = platform_of(brief)
    except (KeyError, ValueError, TypeError):
        plat_disp = brief.get('platform', brief.get('primary_format', brief.get('format')))
    try:
        dur_disp = target_duration_of(brief)
    except (KeyError, ValueError, TypeError):
        dur_disp = brief.get('target_duration', brief.get('duration_sec', brief.get('target_duration_sec')))

    # E09/KQE-13: Lock final deliverable identity (cut path, SHA-256, measured duration, caption ID, chapter ref)
    video_rel = '04_edit/final_video.mp4'
    srt_rel = '04_edit/captions.srt'
    video_path = root / video_rel
    srt_path = root / srt_rel
    video_sha = None
    srt_sha = None
    measured_duration = None
    if video_path.is_symlink() or not video_path.is_file():
        blocks.append(f'{video_rel}: missing or symlink final cut')
    else:
        try:
            video_sha = _file_sha256(video_path)
        except OSError as exc:
            blocks.append(f'{video_rel}: unreadable ({exc})')
        vid_rep = reports.get('video')
        if isinstance(vid_rep, dict) and isinstance(vid_rep.get('metrics'), dict):
            d_val = vid_rep['metrics'].get('duration')
            if isinstance(d_val, (int, float)) and not isinstance(d_val, bool) and d_val > 0:
                measured_duration = round(float(d_val), 3)
        if measured_duration is None:
            probed = _probe_duration(video_path)
            if probed is not None:
                measured_duration = round(probed, 3)
        if measured_duration is None:
            blocks.append(f'{video_rel}: missing measured duration')
    if srt_path.is_symlink() or not srt_path.is_file():
        blocks.append(f'{srt_rel}: missing or symlink captions file')
    else:
        try:
            srt_sha = _file_sha256(srt_path)
        except OSError as exc:
            blocks.append(f'{srt_rel}: unreadable ({exc})')
    chap_ref = _chapter_ref(seo, plat_disp)
    if plat_disp == 'long_form' and chap_ref == 'none':
        blocks.append('seo_package.json: long_form requires chapters reference')
    packet_identity = {
        'video_slug': root.name,
        'final_cut': video_rel,
        'final_cut_sha256': video_sha,
        'measured_duration_sec': measured_duration,
        'captions': srt_rel,
        'caption_id': srt_sha,
        'chapter_ref': chap_ref,
        'seo_digest': digest(seo),
        'visual_manifest_digest': digest(visuals),
        'stage_report_digests': {st: digest(r) for st, r in sorted(reports.items()) if isinstance(r, dict)},
    }
    packet_id = digest(packet_identity)

    claims = {str(c.get('claim_id')):c for c in entries(blind,'claims')}
    verdicts = entries(facts,'claims')
    if (len(verdicts)!=len(claims) or {str(v.get('claim_id')) for v in verdicts}!=set(claims) or
        any(v.get('verdict')!='VERIFIED' for v in verdicts)):
        blocks.append('Independent verdicts incomplete or not verified')
    cap_txt = cap_val.strip() if isinstance(cap_val, str) and cap_val.strip() else ''
    desc_txt = desc_val.strip() if isinstance(desc_val, str) and desc_val.strip() else ''
    plat_norm = None
    try:
        from kqe_paths import normalize_platform
        if isinstance(plat_disp, str) and plat_disp.strip():
            plat_norm = normalize_platform(plat_disp)
    except Exception:
        plat_norm = None
    primary_copy = (cap_txt or desc_txt) if plat_norm == 'reels' else (desc_txt or cap_txt)
    pinned_val = seo.get('pinned_comment', '') if isinstance(seo, dict) else ''
    body = [
        f'# @Knowledgee_hubs · {cell(root.name)}',
        '',
        '## Locked deliverable identity',
        '',
    ]
    body += table(
        ['Field', 'Locked Value'],
        [
            ['Packet ID', f'`{packet_id}`'],
            ['Final cut path', f'`{video_rel}`'],
            ['Final cut SHA-256', f'`{video_sha or "MISSING"}`'],
            ['Measured duration (s)', measured_duration if measured_duration is not None else 'MISSING'],
            ['Captions path', f'`{srt_rel}`'],
            ['Caption ID (SHA-256)', f'`{srt_sha or "MISSING"}`'],
            ['Chapter reference', chap_ref],
        ],
    )
    body += ['', '## Open flags']
    body += [f'- BLOCK: {cell(b)}' for b in blocks] + [f'- {cell(w)}' for w in warnings] or ['None.']
    if manual_403:
        body += [
            '',
            '## Manual source verification required (HTTP 403)',
            '',
            'The following source URLs returned HTTP 403 (possible bot blocking) and were NOT verified by automated HTTP fetch. Open and verify each source manually before approving:',
            '',
        ]
        body += table(['Stage', 'Check ID', 'HTTP Status', 'URL'], manual_403)
    body += ['', '## Script summary',f"Platform: {cell(plat_disp)} · target: {cell(dur_disp)} s",'']
    body += table(['Scene','Start','End','Voiceover','On-screen text'],(
        [s.get('scene_id'),
         s.get('start') if 'start' in s else s.get('start_sec'),
         s.get('end') if 'end' in s else s.get('end_sec'),
         s.get('voiceover') if 'voiceover' in s else s.get('vo_text'),
         s.get('on_screen_text')] for s in entries(script,'scenes')))
    body += ['', '## Blind fact-check','']
    body += table(['Claim ID','Claim','Verdict','Evidence','Correction','Note'],(
        [v.get('claim_id'),claims.get(str(v.get('claim_id')),{}).get('claim_text'),v.get('verdict'),
         v.get('evidence_urls'),v.get('correction_suggestion'),v.get('note')] for v in verdicts))
    # Surface all optional/required independent reviews and custom rule signoffs
    review_rows = []
    cov_path = root / '02_script/coverage_review.json'
    if cov_path.is_file() and not cov_path.is_symlink():
        try:
            cov = load(cov_path)
            review_rows.append(['Full-script coverage review', cov.get('reviewer', ''), 'RECORDED',
                                f"script_digest={cov.get('script_digest', '')}"])
        except Exception as exc:
            review_rows.append(['Full-script coverage review', '', 'UNREADABLE', str(exc)])
    vis_rev_path = root / '03_visuals/visual_audit.json'
    if vis_rev_path.is_file() and not vis_rev_path.is_symlink():
        try:
            vr = load(vis_rev_path)
            review_rows.append(['Independent visual audit', vr.get('reviewer', ''), 'RECORDED',
                                f"snapshot={vr.get('snapshot', '')}"])
        except Exception as exc:
            review_rows.append(['Independent visual audit', '', 'UNREADABLE', str(exc)])
    edit_rev_path = root / '04_edit/edit_review.json'
    if edit_rev_path.is_file() and not edit_rev_path.is_symlink():
        try:
            er = load(edit_rev_path)
            er_digest = er.get('candidate_digest') if er.get('candidate_digest') is not None else er.get('candidate', '')
            review_rows.append(['Independent 6-field edit review', er.get('reviewer', ''), 'RECORDED',
                                f"candidate_digest={er_digest}"])
        except Exception as exc:
            review_rows.append(['Independent 6-field edit review', '', 'UNREADABLE', str(exc)])
    crr_path = root / 'shared/custom_rule_reviews.json'
    if crr_path.is_file() and not crr_path.is_symlink():
        try:
            crr = load(crr_path)
            items = crr.get('reviews', crr) if isinstance(crr, dict) else crr
            if isinstance(items, list):
                for it in items:
                    if isinstance(it, dict):
                        review_rows.append([
                            f"Custom rule signoff ({it.get('rule_id', '')})",
                            it.get('reviewer', ''),
                            'APPROVED' if it.get('approved') is True else 'PENDING',
                            f"stage={it.get('stage', '')} · {it.get('note', '')}",
                        ])
        except Exception as exc:
            review_rows.append(['Custom rule signoffs', '', 'UNREADABLE', str(exc)])
    if review_rows:
        body += ['', '## Independent reviews & signoffs', '']
        body += table(['Review', 'Reviewer', 'Status', 'Binding / Notes'], review_rows)
    visual_rows = (
        [[a.get('scene_id', 'Scene'),
          a.get('file') if 'file' in a else (a.get('files') if 'files' in a else a.get('path')),
          a.get('text', '')] for a in entries(visuals, 'scenes')]
        + [[f"Reels Cover ({a.get('id', i)})",
            a.get('file') if 'file' in a else a.get('path'),
            a.get('text', '')] for i, a in enumerate(entries(visuals, 'reels_cover'), 1)]
        + [[f"Thumbnail ({a.get('id', i)})" if a.get('id') else 'Thumbnail',
            a.get('file') if 'file' in a else a.get('path'),
            a.get('text', '')] for i, a in enumerate(entries(visuals, 'thumbnails'), 1)]
    )
    body += ['', '## Visuals, covers and thumbnails', '']
    body += table(['Asset', 'File', 'Cover / thumbnail text'], visual_rows)
    body += [
        '', '## Exact publish metadata (SEO)',
        '', '### Description / caption', '',
        '<pre>' + escape(str(primary_copy), quote=False) + '</pre>',
        '', '### Pinned comment', '',
        '<pre>' + escape(str(pinned_val or ''), quote=False) + '</pre>',
        '', '<pre>' + escape(json.dumps(seo, ensure_ascii=False, indent=2), quote=False) + '</pre>',
             '',
             f'Media: `{video_rel}` (SHA-256 `{video_sha or "MISSING"}`, {measured_duration if measured_duration is not None else "?"} s) · `{srt_rel}` (Caption ID `{srt_sha or "MISSING"}`)',
             '', '## Code reports and video specs']
    for stage,r in reports.items():
        if not isinstance(r,dict):
            continue
        body += ['',f"### {stage} · {cell(r.get('status'))} · fixes {cell(r.get('attempt'))}/2",'',
                 f"Checked {cell(r.get('timestamp'))} · report ID `{digest(r)}`",'']
        body += table(['Check','Result','Measured','Threshold','Message'],(
            [c.get('id'),'PASS' if c.get('passed') else 'FAIL',c.get('measured'),c.get('threshold'),c.get('message')]
            for c in entries(r,'checks')))
    body += ['', 'Review the exact metadata and media, including all nonblocking warnings. To accept, reply “I approve this packet”.',
             'Local approval only: this gate never publishes, never uploads, and never contacts any channel API. Re-run this gate after any change.','']
    return '\n'.join(body),blocks


def gate(root,approval=None):
    with rc.locked(root):
        path = root/'05_approval/approval_packet.md'
        body,blocks = build(root)
        status = 'BLOCKED' if blocks else 'AWAITING_USER_APPROVAL'
        rendered = f'**Status: {status}**\n\n'+body
        if not blocks and approval is not None:
            if not confirmed(approval):
                print('Not an unambiguous approval. Ask the user for the phrase shown in the packet.')
            elif not path.is_file() or path.read_text(encoding='utf-8')!=rendered:
                print('Present the fresh awaiting packet to the user first; previous approval cannot be reused.')
            else:
                status = 'APPROVED'
                rendered = f'**Status: APPROVED**\n\n{body}\nUser confirmation ({now()}): {cell(approval)}\n'
        if path.is_file() and not path.is_symlink():
            try:
                existing = path.read_text(encoding='utf-8')
            except OSError:
                existing = None
            if existing != rendered:
                rc.archive_packet(path, remove_source=False)
        atomic_text(path,rendered)
        print(status,'—',path)
        for b in blocks:
            print('BLOCK:',b)
        return 0 if status=='APPROVED' else (4 if status=='AWAITING_USER_APPROVAL' else 1)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--video-dir',type=Path,required=True)
    ap.add_argument('--user-approved',metavar='USER_CONFIRMATION_TEXT')
    args = ap.parse_args(argv)
    try:
        return gate(args.video_dir.resolve(),args.user_approved)
    except Exception as exc:
        print('BLOCKED:',exc,file=sys.stderr)
        return 3


if __name__=='__main__':
    sys.exit(main())
