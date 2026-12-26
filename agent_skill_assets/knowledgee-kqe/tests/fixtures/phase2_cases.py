import hashlib
"""Phase 2 (Steps 4-7) tests: CM-01, W08, W14, KQE-07/08/11, V02/V06/V08/V10, E01-E03/E10/E11/E15."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(BASE / 'scripts'), str(BASE / 'tests')]

import kqe_engine
from approval import approval_gate
from checks import manager_check, script_check, video_check, visual_check
from factcheck.extract_blind_claims import extract
from fixtures.video_cases import make_good as make_clip
from fixtures.visual_cases import make_good as make_images
from kqe_paths import load, report_path, save


def _setup_video(root: Path, platform: str = 'shorts', duration: float = 8.0):
    save(root / '01_brief/brief.json', {
        'platform': platform,
        'primary_format': platform,
        'account_id': 'acct-test',
        'video_slug': root.name,
        'target_duration': duration,
        'duration_sec': duration,
        'visual_promise': 'Doorway memory wipe macro',
    })
    if platform == 'reels':
        seo = {'platform': 'reels', 'caption': 'Kitchen mein kya lene aaye?', 'hashtags': ['#Memory']}
    elif platform == 'long_form':
        seo = {'platform': 'long_form', 'title': 'Doorway Effect Explained',
               'description': '00:00 Intro\n00:04 Science', 'tags': ['memory']}
    else:
        seo = {'platform': 'shorts', 'title': 'Kitchen mein kya lene aaye?',
               'description': 'Memory puzzle.', 'tags': ['memory']}
    save(root / '01_brief/seo_package.json', seo)
    save(root / '02_script/script.json', {
        'platform': platform,
        'scenes': [{
            'scene_id': 's1', 'start': 0, 'end': duration,
            'voiceover': 'Kitchen mein aaye… par kya lene?',
            'on_screen_text': 'Room cross = wipe?',
            'visual_direction': 'POV doorway walk',
            'sfx_cue': 'Door creak',
            'animation_style_hint': 'dolly push',
            'psychology_trigger': 'curiosity_gap',
        }],
        'claims': [], 'no_factual_claims': True,
        'core_question_resolved': True,
        'share_psychology_test': {'who': 'Students', 'to_whom': 'Friends', 'why': 'Relatable science'},
    })
    save(root / '02_script/claims_blind.json', extract(root))
    save(root / '02_script/factcheck_report.json', {'blind_payload_digest': hashlib.sha256((Path(root / '02_script/factcheck_report.json').parent/'claims_blind.json').read_bytes()).hexdigest() if (Path(root / '02_script/factcheck_report.json').parent/'claims_blind.json').exists() else '', 'claims': []})


class Phase2Cases(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='kqe-p2-')
        self.addCleanup(tmp.cleanup)
        self.channel = Path(tmp.name)
        self.root = self.channel / 'ep_p2'
        _setup_video(self.root)

    def _cli(self, *args, expected=0, root=None):
        env = {**os.environ, 'KQE_OFFLINE': '1'}
        p = subprocess.run(
            [sys.executable, '-B', str(BASE / 'scripts/kqe_engine.py'), *args,
             '--video-dir', str(root or self.root)],
            capture_output=True, text=True, timeout=120, env=env,
        )
        self.assertEqual(p.returncode, expected, p.stdout + p.stderr)
        return p

    def test_cm01_live_learning_context_rejects_forged_or_stale_snapshot(self):
        """CM-01: manager_check recomputes learning_context.json live and rejects forged/stale history."""
        save(self.channel / 'shared/mistake_log.json', {'mistakes': []})
        save(self.channel / 'shared/custom_checks.json', {'rules': []})
        live = manager_check.compute_learning_context(self.root, 'shorts', 'acct-test')
        save(self.root / '01_brief/learning_context.json', live)
        brief = load(self.root / '01_brief/brief.json')
        brief['learning_constraints'] = []
        save(self.root / '01_brief/brief.json', brief)
        rows, _ = manager_check.check(self.root, check_urls=False)
        learning_ids = {'CHK_LEARNING_CONTEXT', 'CHK_LEARNING_APPLIED'}
        self.assertEqual([], [r for r in rows if r['id'] in learning_ids and not r['passed']])

        # Forge/mutate learning_context history_digest -> must fail CHK_LEARNING_CONTEXT
        forged = dict(live)
        forged['history_digest'] = '0' * 64
        save(self.root / '01_brief/learning_context.json', forged)
        rows, _ = manager_check.check(self.root, check_urls=False)
        failed = {r['id'] for r in rows if not r['passed']}
        self.assertIn('CHK_LEARNING_CONTEXT', failed)

        # Add a live channel mistake after snapshot -> stale snapshot must fail
        save(self.root / '01_brief/learning_context.json', live)
        self._cli('mistake', '--add', '--stage', 'manager', '--target_agent', '1',
                  '--category', 'production', '--format', 'shorts',
                  '--title', 'Missing payoff cue', '--description', 'Include concrete payoff',
                  '--enforce', 'reviewer', expected=0)
        rows, _ = manager_check.check(self.root, check_urls=False)
        failed = {r['id'] for r in rows if not r['passed']}
        self.assertIn('CHK_LEARNING_CONTEXT', failed)
        self.assertIn('CHK_LEARNING_APPLIED', failed)

    def test_w08_independent_coverage_review_and_pending_review_no_budget_burn(self):
        """W08 + KQE-08: Missing/stale coverage_review returns PENDING_REVIEW without spending repair budget."""
        brief = load(self.root / '01_brief/brief.json')
        brief['require_coverage_review'] = True
        save(self.root / '01_brief/brief.json', brief)

        # Run twice without coverage_review.json -> PENDING_REVIEW, attempt stays 0 (never burns budget!)
        self._cli('run', '--stage', 'script', '--skip-http', expected=4)
        rep1 = load(report_path(self.root, 'script'))
        self.assertEqual(rep1['status'], 'PENDING_REVIEW')
        self.assertEqual(rep1['attempt'], 0)
        self._cli('retry', '--stage', 'script', '--skip-http', expected=4)
        rep2 = load(report_path(self.root, 'script'))
        self.assertEqual(rep2['status'], 'PENDING_REVIEW')
        self.assertEqual(rep2['attempt'], 0)

        # Provide valid bound coverage_review.json -> PASS
        script_doc = load(self.root / '02_script/script.json')
        cov_digest = script_check.coverage_input_digest(self.root, script_doc)
        cov = {
            'script_digest': cov_digest,
            'reviewer': 'independent-coverage-bot',
            'surfaces': {
                'vo': {'status': 'PASS', 'evidence': 'Checked every VO line'},
                'on_screen_text': {'status': 'PASS', 'evidence': 'Checked every overlay'},
                'practical_advice': {'status': 'PASS', 'evidence': 'No unverified claims'},
                'absolutes_and_qualifiers': {'status': 'PASS', 'evidence': 'Properly qualified'},
            },
            'unregistered_claims': [],
            'overclaims': [],
        }
        save(self.root / '02_script/coverage_review.json', cov)
        self._cli('run', '--stage', 'script', '--skip-http', expected=0)

        # Rejected surface -> FAIL (not PENDING_REVIEW)
        cov['overclaims'] = ['S01 exaggerated memory wipe']
        save(self.root / '02_script/coverage_review.json', cov)
        self._cli('run', '--stage', 'script', '--skip-http', expected=1)
        rep3 = load(report_path(self.root, 'script'))
        self.assertEqual(rep3['status'], 'FAIL')
        self.assertIn('CHK_COVERAGE_VERDICT', {c['id'] for c in rep3['failed_checks']})

    def test_w14_http_403_manual_source_review_in_metrics_and_approval_packet(self):
        """W14: HTTP 403 sources appear in metrics.manual_source_reviews and approval_packet.md."""
        save(self.root / '02_script/research_notes.json', {
            'claims': [], 'sources': ['https://example.org/bot-blocked-paper'],
        })
        # The source addition invalidates the prior fact-check freshness marker;
        # this fixture models a fresh empty independent review for the no-claim script.
        save(self.root / '02_script/factcheck_report.json', {'blind_payload_digest': hashlib.sha256((Path(self.root / '02_script/factcheck_report.json').parent/'claims_blind.json').read_bytes()).hexdigest() if (Path(self.root / '02_script/factcheck_report.json').parent/'claims_blind.json').exists() else '', 'claims': []})
        with patch('kqe_paths.http_status', return_value=403), redirect_stdout(StringIO()):
            rc = kqe_engine.run(self.root, 'script')
        self.assertEqual(rc, 0)
        rep = load(report_path(self.root, 'script'))
        self.assertEqual(len(rep['metrics'].get('manual_source_reviews', [])), 1)
        self.assertEqual(rep['metrics']['manual_source_reviews'][0]['url'], 'https://example.org/bot-blocked-paper')
        body, _ = approval_gate.build(self.root)
        self.assertIn('## Manual source verification required (HTTP 403)', body)
        self.assertIn('https://example.org/bot-blocked-paper', body)

    def test_kqe08_missing_prerequisite_is_blocked_without_burning_budget(self):
        """KQE-08: Missing upstream prerequisite returns BLOCKED (exit 3) without spending repair attempts."""
        (self.root / '01_brief/brief.json').unlink()
        self._cli('run', '--stage', 'manager', '--skip-http', expected=3)
        rep = load(report_path(self.root, 'manager'))
        self.assertEqual(rep['status'], 'BLOCKED')
        self.assertEqual(rep['attempt'], 0)
        # Re-running retry while still BLOCKED must still not burn attempts
        self._cli('retry', '--stage', 'manager', '--skip-http', expected=3)
        rep2 = load(report_path(self.root, 'manager'))
        self.assertEqual(rep2['status'], 'BLOCKED')
        self.assertEqual(rep2['attempt'], 0)

    def test_kqe11_scoped_hook_word_limit_skips_long_form_and_long_beats(self):
        """KQE-11: Inferred hook word-limit rule with 2.5s applies to short-form <=2.5s beats, not long_form or 8s beats."""
        self._cli('mistake', '--add', '--stage', 'script', '--target_agent', '2',
                  '--title', 'Hook > 7 words in 2.5s', '--category', 'timing',
                  '--description', 'Spoken hook outran 2.5s beat', '--enforce', 'code', expected=0)
        rules = load(self.channel / 'shared/custom_checks.json')['rules']
        self.assertEqual(rules[0]['applies_to']['formats'], ['reels', 'shorts'])
        self.assertEqual(rules[0]['applies_to']['max_beat_duration_sec'], 2.5)

        # Long-form 10-word beat at 0..8s should NOT trigger the scoped rule
        lf = self.channel / 'lf_ep'
        _setup_video(lf, platform='long_form', duration=12.0)
        s = load(lf / '02_script/script.json')
        s['scenes'][0]['voiceover'] = 'one two three four five six seven eight nine ten'
        save(lf / '02_script/script.json', s)
        save(lf / '02_script/claims_blind.json', extract(lf))
        save(lf / '02_script/factcheck_report.json', {'blind_payload_digest': hashlib.sha256((Path(lf / '02_script/factcheck_report.json').parent/'claims_blind.json').read_bytes()).hexdigest() if (Path(lf / '02_script/factcheck_report.json').parent/'claims_blind.json').exists() else '', 'claims': []})
        self._cli('run', '--stage', 'script', '--skip-http', root=lf, expected=0)

        # Shorts 2.5s beat with 8 words (exceeds 7 words AND <= 2.5s) MUST trigger custom rule
        sh = self.channel / 'sh_ep'
        _setup_video(sh, platform='shorts', duration=2.5)
        s2 = load(sh / '02_script/script.json')
        s2['scenes'][0]['voiceover'] = 'one two three four five six seven eight'
        save(sh / '02_script/script.json', s2)
        save(sh / '02_script/claims_blind.json', extract(sh))
        save(sh / '02_script/factcheck_report.json', {'blind_payload_digest': hashlib.sha256((Path(sh / '02_script/factcheck_report.json').parent/'claims_blind.json').read_bytes()).hexdigest() if (Path(sh / '02_script/factcheck_report.json').parent/'claims_blind.json').exists() else '', 'claims': []})
        self._cli('run', '--stage', 'script', '--skip-http', root=sh, expected=1)
        failed = {c['id'] for c in load(report_path(sh, 'script'))['failed_checks']}
        self.assertIn(rules[0]['rule_id'], failed)

    def test_v06_v08_v10_visual_duration_badge_density_and_brand_bound_audit(self):
        """V06/V08/V10: duration_badge_edge_density metric + snapshot-bound visual_audit invalidates on shared/brand change."""
        make_images(self.root)
        brief = load(self.root / '01_brief/brief.json')
        brief['require_visual_audit'] = True
        save(self.root / '01_brief/brief.json', brief)
        (self.channel / 'shared/brand').mkdir(parents=True, exist_ok=True)
        (self.channel / 'shared/brand/palette.txt').write_text('navy=#0a1424\n', encoding='utf-8')

        # Missing visual_audit.json -> PENDING_REVIEW without spending budget
        self._cli('run', '--stage', 'visual', expected=4)
        rep = load(report_path(self.root, 'visual'))
        self.assertEqual(rep['status'], 'PENDING_REVIEW')
        self.assertEqual(rep['attempt'], 0)
        # V08: renamed metric present
        thumb_metrics = rep['metrics']['thumbnails']
        self.assertTrue(thumb_metrics)
        self.assertIn('duration_badge_edge_density', next(iter(thumb_metrics.values())))

        # Fill review_template.json -> PASS
        tpl = load(self.root / '03_visuals/review_template.json')
        tpl['reviewer'] = 'independent-art-reviewer'
        tpl['opening_proof'] = 'Frame 1 matches doorway promise'
        for st in tpl['states'].values():
            for k, v in list(st.items()):
                if v is None:
                    st[k] = True
            st['evidence'] = 'Verified pixel framing'
        for cv in tpl['covers'].values():
            for k, v in list(cv.items()):
                if v is None:
                    cv[k] = True
            cv['evidence'] = 'Verified mobile legibility'
        save(self.root / '03_visuals/visual_audit.json', tpl)
        self._cli('run', '--stage', 'visual', expected=0)

        # V10: Modifying shared/brand/ invalidates snapshot -> PENDING_REVIEW
        (self.channel / 'shared/brand/palette.txt').write_text('navy=#112233\n', encoding='utf-8')
        self._cli('run', '--stage', 'visual', expected=4)
        rep_stale = load(report_path(self.root, 'visual'))
        self.assertEqual(rep_stale['status'], 'PENDING_REVIEW')

        # Missing snapshot key when require_visual_audit=True MUST fail closed (no bypass)
        no_snap = dict(tpl)
        no_snap.pop('snapshot', None)
        save(self.root / '03_visuals/visual_audit.json', no_snap)
        self._cli('run', '--stage', 'visual', expected=4)
        rep_missing_snap = load(report_path(self.root, 'visual'))
        self.assertEqual(rep_missing_snap['status'], 'PENDING_REVIEW')
        self.assertTrue(any(
            c['id'] == 'VIS_AUDIT_REVIEW' and c['measured'] == 'STALE_SNAPSHOT'
            for c in rep_missing_snap['failed_checks']
        ))

    def test_e01_e11_e15_video_brief_sync_and_candidate_bound_edit_review(self):
        """E01/E11/E15: brief sync + asset_usage/map_records + 6-field candidate-bound edit_review.json."""
        make_clip(self.root)
        manifest = load(self.root / '04_edit/edit_manifest.json')
        manifest['format'] = 'long_form'  # mismatches brief.platform='shorts'
        manifest['require_edit_review'] = True
        manifest['editor'] = 'agent4-editor'
        manifest['asset_usage'] = [{
            'asset_id': 'a1', 'scene_id': 's1', 'factual_or_illustrative': 'factual',
            'evidence': 'Doorway clip 0-2.5s', 'source_in': 0.0, 'source_out': 2.5,
        }]
        manifest['map_records'] = [{
            'source_version': 'NaturalEarth-5.1', 'projection_or_scale': 'Mercator 1:10M',
            'disputed_boundary_treatment': 'Survey of India standard',
        }]
        save(self.root / '04_edit/edit_manifest.json', manifest)
        self._cli('run', '--stage', 'video', expected=1)
        rep = load(report_path(self.root, 'video'))
        failed = {c['id'] for c in rep['failed_checks']}
        self.assertIn('CHK_VIDEO_BRIEF_SYNC', failed)
        self.assertIn('CHK_VIDEO_EDIT_REVIEW', failed)
        self.assertIn('detector_profile', rep['metrics'])

        # Fix format mismatch and provide valid 6-field edit_review.json -> PASS
        manifest['format'] = 'shorts'
        save(self.root / '04_edit/edit_manifest.json', manifest)
        self._cli('retry', '--stage', 'video', expected=4)  # generates fresh template with new candidate_digest
        tpl = load(self.root / '04_edit/edit_review_template.json')
        tpl['reviewer'] = 'independent-edit-reviewer'
        for k in video_check.EDIT_REVIEW_FIELDS:
            tpl[k] = {'status': 'PASS', 'evidence': f'Verified {k}'}
        save(self.root / '04_edit/edit_review.json', tpl)
        self._cli('retry', '--stage', 'video', expected=0)
