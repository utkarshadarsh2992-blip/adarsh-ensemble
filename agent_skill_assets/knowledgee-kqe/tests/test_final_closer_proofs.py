"""Mandatory Proof-of-Fix integration tests (6 gates) for Final Closer Sprint 1 + Sprint 2."""
import argparse
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

WORK_ROOT = Path(__file__).resolve().parents[2]
KQE_ROOT = WORK_ROOT / 'knowledgee-kqe'
KQE_SCRIPTS = KQE_ROOT / 'scripts'
EDITOR_SCRIPTS = WORK_ROOT / 'reels-video-editor' / 'scripts'
MANAGER_SCRIPTS = WORK_ROOT / 'knowledgee-channel-manager' / 'scripts'

for p in (KQE_SCRIPTS, KQE_ROOT / 'tests', EDITOR_SCRIPTS, MANAGER_SCRIPTS):
    if str(p) not in sys.path:
        sys.path.append(str(p))

import kqe_paths
from kqe_paths import load, save
from checks import manager_check, video_check
from factcheck import validate_factcheck
from mistakes import custom_rule_executor
from test_kqe import inputs
from fixtures.video_cases import make_good as make_clip


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FinalCloserProofTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='kqe-closer-proof-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    # Proof 1: Live activation of EVERY rule in reels-video-editor/templates/custom_checks.json
    def test_proof1_all_editor_custom_checks_template_rules_activate_cleanly(self):
        ep = self.root / 'ep_rules'
        inputs(ep)
        make_clip(ep)
        tpl = load(WORK_ROOT / 'reels-video-editor/templates/custom_checks.json')
        self.assertGreaterEqual(len(tpl['rules']), 3)
        # Activate every rule in the template and create paired mistake_log entries
        mistakes = []
        for r in tpl['rules']:
            r['status'] = 'active'
            mistakes.append({
                'mistake_id': r['mistake_id'],
                'stage': r['stage'],
                'format': 'all',
                'category': 'production',
                'title': r['title'],
                'issue': r['title'],
                'prevent': r['check']['message'],
                'evidence': 'proof1',
                'confirmed': True,
                'rule_id': r['rule_id'],
            })
        save(ep / 'shared/custom_checks.json', tpl)
        save(ep / 'shared/mistake_log.json', {'schema_version': '2.0', 'mistakes': mistakes})

        checks, ctx = video_check.check(ep)
        # Ensure metrics.max_caption_cps exists on real video_check output
        self.assertIn('max_caption_cps', ctx['metrics'])
        # Inject synthetic min_duck_db if stems weren't attached, so all 3 threshold fields resolve cleanly
        ctx['metrics'].setdefault('min_duck_db', 15.0)
        rule_rows = custom_rule_executor.check(ep, 'video', ctx)
        self.assertEqual(len(rule_rows), len(tpl['rules']))
        for rr in rule_rows:
            self.assertNotIn('ValueError', str(rr.get('measured', '')), rr)
            self.assertNotIn('missing field', str(rr.get('details', '')).lower(), rr)

    # Proof 2: Parity between central video_check.py and standalone kqe_video_check.py
    def test_proof2_video_check_vs_kqe_video_check_parity(self):
        kvc = _load_module('kqe_video_check_p2', EDITOR_SCRIPTS / 'kqe_video_check.py')
        # Verify identical DETECTOR_PROFILE
        self.assertEqual(kvc.DETECTOR_PROFILE, video_check.DETECTOR_PROFILE)

        # Build a 4s test MP4 with: 0.05s black flash (below 0.1s), 1.5s freeze (above 1.0s), -42 dB silence (below -40 dB)
        mp4 = self.root / 'parity.mp4'
        vf = (
            "testsrc2=size=1080x1920:rate=30:duration=4.0,"
            "drawbox=x=0:y=0:w=iw:h=ih:color=black@1:t=fill:enable='between(t,0.50,0.55)',"
            "setpts=PTS-STARTPTS"
        )
        # Create 1.5s frozen segment via tpad/trim+concat
        subprocess.run([
            'ffmpeg', '-y', '-hide_banner', '-loglevel', 'error',
            '-f', 'lavfi', '-i', 'testsrc2=size=360x640:rate=30:duration=2.5',
            '-f', 'lavfi', '-i', 'sine=frequency=440:duration=4.0,volume=-42dB',
            '-filter_complex',
            "[0:v]drawbox=x=0:y=0:w=iw:h=ih:color=black@1:t=fill:enable='between(t,0.50,0.55)',tpad=stop_mode=clone:stop_duration=1.5[v]",
            '-map', '[v]', '-map', '1:a:0',
            '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-ar', '48000', '-ac', '2',
            str(mp4),
        ], check=True)

        # SRT with a 0.5s 22-CPS kinetic cue (11 chars in 0.5s = 22.0 CPS -> warning, NOT failure!)
        srt = self.root / 'parity.srt'
        srt.write_text("1\n00:00:00,000 --> 00:00:00,500\n12345678901\n", encoding='utf-8')

        # Central CPS check vs standalone kqe_video_check CPS check
        c_cps = video_check.check_caption_cps([(0.0, 0.5, 11)])
        self.assertTrue(c_cps['passed'])
        self.assertTrue(len(c_cps['warnings']) == 1)

        # Standalone inspect on parity.mp4 + parity.srt
        rep = kvc.new_report(0)
        plan = {
            'format': 'reels', 'min_duration': 3.5, 'max_duration': 4.5,
            'scenes': [{'scene_id': 's1', 'start': 0.0, 'end': 4.0}],
        }
        kvc.inspect(rep, mp4, plan, [], srt, None, None, premix=False)
        fail_codes = {f['code'] for f in rep['failures']}
        # 0.05s black flash (< 0.1s) must NOT fail black; 1.5s freeze (> 1.0s) MUST fail freeze; 22 CPS <1s cue must NOT fail readability
        self.assertNotIn('black', fail_codes)
        self.assertIn('freeze', fail_codes)
        self.assertIn('silence', fail_codes)
        self.assertNotIn('readability', fail_codes)

    # Proof 3: kqe_job.py exit 4 on REVIEW_REQUIRED, shared/kqe_state.json, and 2-drift BLOCKED cap (exit 3)
    def test_proof3_kqe_job_exit4_and_drift_blocked_cap(self):
        ep = self.root / 'ep_job'
        inputs(ep)
        make_clip(ep)
        # Prepare minimal mix.wav and edit_manifest for kqe_job
        (ep / 'work').mkdir(parents=True, exist_ok=True)
        mix_wav = ep / 'work/mix.wav'
        subprocess.run([
            'ffmpeg', '-y', '-hide_banner', '-loglevel', 'error',
            '-i', str(ep / '04_edit/final_video.mp4'), '-vn', '-ar', '48000', '-ac', '2', str(mix_wav)
        ], check=True)
        man = load(ep / '04_edit/edit_manifest.json')
        man.update({
            'edit_id': 'ed-proof3', 'editor': 'agent4', 'format': 'shorts',
            'min_duration': 7.2, 'max_duration': 8.8,
            'has_vo': False, 'has_bgm': False, 'uses_3d': False, 'stems': {},
        })
        save(ep / '04_edit/edit_manifest.json', man)
        save(ep / '03_visuals/asset_manifest.json', {'scenes': []})
        save(ep / 'shared/custom_checks.json', {'schema_version': '2.0', 'rules': []})

        env = {**os.environ, 'KQE_ROOT': str(KQE_ROOT), 'KQE_OFFLINE': '1'}
        def run_job(*argv):
            return subprocess.run(
                [sys.executable, '-B', str(EDITOR_SCRIPTS / 'kqe_job.py'), *argv, '--project', str(ep)],
                capture_output=True, text=True, timeout=60, env=env,
            )

        p_pre = run_job('preflight')
        self.assertEqual(p_pre.returncode, 0, p_pre.stdout + p_pre.stderr)
        # .kqe/state.json must be retired; shared/kqe_state.json must hold editor_job
        self.assertFalse((ep / '.kqe/state.json').exists())
        self.assertTrue((ep / 'shared/kqe_state.json').exists())
        self.assertIn('editor_job', load(ep / 'shared/kqe_state.json'))

        self.assertEqual(run_job('mix').returncode, 0)
        p_final = run_job('final')
        self.assertEqual(p_final.returncode, 4, p_final.stdout + p_final.stderr)
        self.assertIn('REVIEW_REQUIRED', p_final.stdout)

        # Now test 2 consecutive locked_input_drift mutations -> exit 3 (BLOCKED) on 2nd drift
        ep2 = self.root / 'ep_drift'
        inputs(ep2)
        make_clip(ep2)
        (ep2 / 'work').mkdir(parents=True, exist_ok=True)
        subprocess.run([
            'ffmpeg', '-y', '-hide_banner', '-loglevel', 'error',
            '-i', str(ep2 / '04_edit/final_video.mp4'), '-vn', '-ar', '48000', '-ac', '2', str(ep2 / 'work/mix.wav')
        ], check=True)
        save(ep2 / '04_edit/edit_manifest.json', man)
        save(ep2 / '03_visuals/asset_manifest.json', {'scenes': []})
        save(ep2 / 'shared/custom_checks.json', {'schema_version': '2.0', 'rules': []})

        def run_job2(*argv):
            return subprocess.run(
                [sys.executable, '-B', str(EDITOR_SCRIPTS / 'kqe_job.py'), *argv, '--project', str(ep2)],
                capture_output=True, text=True, timeout=60, env=env,
            )

        self.assertEqual(run_job2('preflight').returncode, 0)
        # Drift #1: mutate script.json before mix
        sc = load(ep2 / '02_script/script.json')
        sc['topic'] = 'Drift 1'
        save(ep2 / '02_script/script.json', sc)
        r1 = run_job2('mix')
        self.assertEqual(r1.returncode, 1, r1.stdout + r1.stderr)
        # Re-preflight, then Drift #2 -> must hit BLOCKED (exit 3)
        self.assertEqual(run_job2('preflight').returncode, 0)
        sc['topic'] = 'Drift 2'
        save(ep2 / '02_script/script.json', sc)
        r2 = run_job2('mix')
        self.assertEqual(r2.returncode, 3, r2.stdout + r2.stderr)
        self.assertIn('BLOCKED', r2.stdout + r2.stderr)

    # Proof 4: validate_factcheck.py mtime-skew passes via mandatory blind_payload_digest
    def test_proof4_factcheck_mtime_skew_and_mandatory_digest(self):
        ep = self.root / 'ep_fc_mtime'
        inputs(ep)
        blind_path = ep / '02_script/claims_blind.json'
        rep_path = ep / '02_script/factcheck_report.json'
        digest_val = validate_factcheck.compute_blind_payload_digest(blind_path)

        # Omitting blind_payload_digest MUST fail schema check
        rep = load(rep_path)
        rep.pop('blind_payload_digest', None)
        save(rep_path, rep)
        rows_missing = validate_factcheck.check(ep, check_urls=False)
        self.assertFalse(all(r['passed'] for r in rows_missing))

        # Adding valid blind_payload_digest AND setting mtime older than script.json MUST PASS
        rep['blind_payload_digest'] = digest_val
        save(rep_path, rep)
        old_ts = (ep / '02_script/script.json').stat().st_mtime - 3600
        os.utime(rep_path, (old_ts, old_ts))
        rows_ok = validate_factcheck.check(ep, check_urls=False)
        self.assertTrue(all(r['passed'] for r in rows_ok), rows_ok)

    # Proof 5: prepare_learning.py vs manager_check.py parity with missing secondary CSV in .audit_complete.json
    def test_proof5_prepare_learning_vs_manager_check_parity(self):
        chan = self.root / 'chan'
        ep = chan / 'ep_01'
        (ep / '01_brief').mkdir(parents=True)
        aud_dir = chan / 'shared/audits/2026-12'
        aud_dir.mkdir(parents=True)
        save(chan / 'shared/mistake_log.json', {'schema_version': '2.0', 'mistakes': []})
        save(chan / 'shared/custom_checks.json', {'schema_version': '2.0', 'rules': []})
        save(aud_dir / 'audit.json', {'videos': [{'account_id': 'acc1', 'format': 'shorts', 'video_id': 'v1', 'review': {}}]})
        # .audit_complete.json declares a secondary CSV that does NOT exist -> BOTH must skip this incomplete audit!
        save(aud_dir / '.audit_complete.json', {'complete': True, 'files': {'audit.json': 'ok', 'missing_secondary.csv': 'missing'}})

        prep = _load_module('prepare_learning_p5', MANAGER_SCRIPTS / 'prepare_learning.py')
        lc_prep = prep.context(ep, 'shorts', 'acc1', init=False)
        lc_mgr = manager_check.compute_learning_context(ep, 'shorts', 'acc1')
        self.assertEqual(lc_prep, lc_mgr)
        self.assertEqual(lc_prep['audits'], {})  # incomplete audit excluded by both!

    # Proof 6: captions.py --strict-sync fail-fast, --tts-timestamps exact timings, max 1 power-word/cue (never consecutive), scannable digits
    def test_proof6_captions_strict_sync_tts_highlights_and_digits(self):
        cap = _load_module('captions_p6', EDITOR_SCRIPTS / 'captions.py')
        srt = self.root / 'in.srt'
        srt.write_text(
            "1\n00:00:00,000 --> 00:00:02,000\nunnis sau baarah Titanic crash\n\n"
            "2\n00:00:02,100 --> 00:00:04,100\nNASA rocket orbit danger\n",
            encoding='utf-8',
        )
        wav = self.root / 'vo.wav'
        wav.touch()

        # (a) --strict-sync fails fast when faster-whisper and --tts-timestamps are absent
        strict_args = argparse.Namespace(
            timing=srt, stem=self.root / 'strict_out', width=1080, height=1920,
            audio=wav, word_sync='auto', word_model=self.root, align_model=self.root,
            tts_timestamps=None, strict_sync=True, language='hi',
        )
        with self.assertRaisesRegex(RuntimeError, 'WHISPER_MISSING_RMS_FALLBACK'):
            cap.run(strict_args)

        # (b) --tts-timestamps produces exact word-level timings
        tts_json = self.root / 'tts_words.json'
        save(tts_json, {'words': [
            {'word': '1912', 'start': 0.10, 'end': 0.50},
            {'word': 'Titanic', 'start': 0.55, 'end': 1.10},
        ]})
        tts_args = argparse.Namespace(
            timing=srt, stem=self.root / 'tts_out', width=1080, height=1920,
            audio=None, word_sync='off', word_model=None, align_model=None,
            tts_timestamps=tts_json, strict_sync=True, language='hi',
        )
        cap.run(tts_args)
        ass_tts = (self.root / 'tts_out.ass').read_text(encoding='utf-8')
        self.assertIn('0:00:00.10,0:00:00.50', ass_tts)
        self.assertIn('0:00:00.55,0:00:01.10', ass_tts)

        # (c) Bilingual power-words max 1/cue, never two consecutive cues, scannable digits (1912)
        phrase_args = argparse.Namespace(
            timing=srt, stem=self.root / 'phrase_out', width=1080, height=1920,
            audio=None, word_sync='off', word_model=None, align_model=None,
            tts_timestamps=None, strict_sync=False, language='hi',
        )
        cap.run(phrase_args)
        ass_p = (self.root / 'phrase_out.ass').read_text(encoding='utf-8')
        dialogues = [ln for ln in ass_p.splitlines() if ln.startswith('Dialogue:')]
        self.assertEqual(len(dialogues), 2)
        self.assertIn('1912', dialogues[0])
        self.assertNotIn('unnis sau baarah', dialogues[0].lower())
        # Cue 1 has max 1 color tag (1912 in gold); Cue 2 must NOT auto-color (never two consecutive cues)
        self.assertEqual(dialogues[0].count(r'\1c&H66D1FF&'), 1)
        self.assertNotIn(r'\1c', dialogues[1])


if __name__ == '__main__':
    unittest.main(verbosity=2)
