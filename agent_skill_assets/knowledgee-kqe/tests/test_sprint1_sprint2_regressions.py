"""Regression tests for Sprint 1 (Stabilizers & SSoT) and Sprint 2 (Audio/Motion/QA Craft)."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

WORK_ROOT = Path(__file__).resolve().parents[2]
KQE_ROOT = WORK_ROOT / 'knowledgee-kqe'
KQE_SCRIPTS = KQE_ROOT / 'scripts'
EDITOR_SCRIPTS = WORK_ROOT / 'reels-video-editor' / 'scripts'
VISUAL_SCRIPTS = WORK_ROOT / 'knowledgee-visual-thumbnail' / 'scripts'
MANAGER_SCRIPTS = WORK_ROOT / 'knowledgee-channel-manager' / 'scripts'

for p in (KQE_SCRIPTS, KQE_ROOT / 'tests'):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import kqe_paths
from kqe_paths import load, save
from checks import av_review, script_check, video_check, visual_check
from factcheck import validate_factcheck
from test_kqe import inputs


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Sprint1And2RegressionTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='kqe-sprint-reg-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    # 1. Cross-validator parity (packet builder, visual max_mean=251.0, video av_review/ducking)
    def test_cross_validator_parity_and_deleted_duplicates(self):
        self.assertFalse((MANAGER_SCRIPTS / 'reference_http.py').exists())
        self.assertFalse((EDITOR_SCRIPTS / 'av_review.py').exists())

        from PIL import Image
        white_img = self.root / 'nearly_white.png'
        Image.new('RGB', (1280, 720), (252, 252, 252)).save(white_img)
        self.assertEqual(visual_check.DEFAULTS['max_mean'], 251.0)
        with Image.open(white_img) as _im:
            central_info = visual_check._signals(_im, visual_check.DEFAULTS)
        self.assertGreater(central_info['mean_luma'], 251.0)

        vis_adapter = _load_module('kqe_visual_check_reg', VISUAL_SCRIPTS / 'kqe_visual_check.py')
        self.assertIsNotNone(vis_adapter._KQE_DIR)
        im_ad, _fmt, _trans = vis_adapter.still(white_img)
        self.assertAlmostEqual(visual_check._signals(im_ad, visual_check.DEFAULTS)['mean_luma'], central_info['mean_luma'], places=2)

        if str(EDITOR_SCRIPTS) not in sys.path:
            sys.path.append(str(EDITOR_SCRIPTS))
        kqe_vid = _load_module('kqe_video_check_reg', EDITOR_SCRIPTS / 'kqe_video_check.py')
        self.assertEqual(Path(kqe_vid.av_review.__file__).resolve(), Path(av_review.__file__).resolve())

        if str(MANAGER_SCRIPTS) not in sys.path:
            sys.path.append(str(MANAGER_SCRIPTS))
        pkt_adapter = _load_module('build_approval_packet_reg', MANAGER_SCRIPTS / 'build_approval_packet.py')
        self.assertTrue(hasattr(pkt_adapter, 'build_approval_packet') or hasattr(pkt_adapter, 'main'))

    # 2. EXIT_REVIEW_REQUIRED = 4
    def test_exit_review_required_is_4(self):
        self.assertEqual(kqe_paths.EXIT_REVIEW_REQUIRED, 4)
        ep = self.root / 'ep_pending'
        inputs(ep)
        (ep / '02_script/factcheck_report.json').unlink()
        p = subprocess.run(
            [sys.executable, '-B', str(KQE_SCRIPTS / 'kqe_engine.py'),
             'run', '--stage', 'factcheck', '--video-dir', str(ep)],
            capture_output=True, text=True, timeout=60,
            env={'PATH': '/usr/bin:/bin', 'KQE_ROOT': str(KQE_ROOT), 'KQE_OFFLINE': '1'},
        )
        self.assertEqual(p.returncode, 4, p.stdout + p.stderr)
        self.assertIn('PENDING_REVIEW', p.stdout + p.stderr)

    # 3. blind_payload_digest staleness detection
    def test_blind_payload_digest_staleness(self):
        ep = self.root / 'ep_digest'
        inputs(ep)
        blind_path = ep / '02_script/claims_blind.json'
        report_file = ep / '02_script/factcheck_report.json'
        digest = validate_factcheck.compute_blind_payload_digest(blind_path)
        self.assertEqual(len(digest), 64)

        rep = load(report_file)
        rep['blind_payload_digest'] = '0' * 64
        save(report_file, rep)
        checks = validate_factcheck.check(ep, check_urls=False)
        by_id = {c['id']: c for c in checks}
        self.assertIn('FACT_BLIND_DIGEST', by_id)
        self.assertFalse(by_id['FACT_BLIND_DIGEST']['passed'])

        rep['blind_payload_digest'] = digest
        save(report_file, rep)
        checks2 = validate_factcheck.check(ep, check_urls=False)
        by_id2 = {c['id']: c for c in checks2}
        self.assertTrue(by_id2['FACT_BLIND_DIGEST']['passed'])

    # 4. alimiter -1.5 dBFS (0.841) and 5. un-ducked SFX bus
    def test_mix_alimiter_and_unducked_sfx_bus(self):
        if str(EDITOR_SCRIPTS) not in sys.path:
            sys.path.insert(0, str(EDITOR_SCRIPTS))
        mix = _load_module('mix_reg', EDITOR_SCRIPTS / 'mix.py')

        mix_src = (EDITOR_SCRIPTS / 'mix.py').read_text(encoding='utf-8')
        self.assertIn('alimiter=limit=0.841:level=disabled', mix_src)
        self.assertNotIn('lowpass=f=11200', mix_src)

        def _mk_wav(path, freq=440, dur=2.0):
            subprocess.run(
                ['ffmpeg', '-y', '-f', 'lavfi', '-i', f'sine=frequency={freq}:duration={dur}',
                 '-ar', '48000', '-ac', '2', str(path)],
                check=True, capture_output=True,
            )

        vo = self.root / 'vo.wav'
        bgm = self.root / 'bgm.wav'
        amb = self.root / 'amb.wav'
        sfx = self.root / 'sfx.wav'
        _mk_wav(vo, 440, 2.0)
        _mk_wav(bgm, 220, 2.0)
        _mk_wav(amb, 110, 2.0)
        _mk_wav(sfx, 880, 0.3)

        cfg = self.root / 'mix.json'
        save(cfg, {
            'duration': 2.0,
            'vo': str(vo),
            'music': {'path': str(bgm), 'gain_db': -18},
            'ambience': [{'path': str(amb), 'at': 0.0, 'gain_db': -24}],
            'sfx': [{'path': str(sfx), 'at': 0.5, 'gain_db': -6}],
        })
        dur, events, _warnings = mix.parse_config(cfg)
        _inputs, fg, _meta = mix.build_filter_graph(dur, events, 'alimiter=limit=0.841:level=disabled')

        self.assertIn('alimiter=limit=0.841:level=disabled', fg)
        self.assertIn('[sfx_bus]', fg)
        self.assertIn('sidechaincompress', fg)
        for seg in fg.split(';'):
            if 'sidechaincompress' in seg:
                self.assertNotIn('[sfx_bus]', seg)
        self.assertIn('highpass=f=80', fg)
        self.assertIn('equalizer=f=2200', fg)

    # 6. intentional_blackout_intervals (including velocity.collect_blackout_intervals)
    def test_intentional_blackout_intervals_and_velocity_helper(self):
        if str(EDITOR_SCRIPTS) not in sys.path:
            sys.path.insert(0, str(EDITOR_SCRIPTS))
        vel = _load_module('velocity_reg', EDITOR_SCRIPTS / 'velocity.py')
        iv = vel.pre_drop_blackout_interval(3.0, blackout_dur=0.36, shot_offset=1.0)
        self.assertAlmostEqual(iv['start'], 3.64, places=3)
        self.assertAlmostEqual(iv['end'], 4.0, places=3)

        shots = [
            {'duration': 3.0, 'velocity_ops': {'pre_drop_blackout': {'drop_time': 3.0, 'blackout_dur': 0.36}}},
            {'duration': 3.0},
        ]
        intervals = vel.collect_blackout_intervals(shots)
        self.assertEqual(len(intervals), 1)
        self.assertAlmostEqual(intervals[0]['start'], 2.64, places=3)
        self.assertAlmostEqual(intervals[0]['end'], 3.0, places=3)

        self.assertTrue(video_check._covered([2.64, 3.0], [[2.64, 3.0]], 0.05))
        self.assertFalse(video_check._covered([1.0, 1.3], [[2.64, 3.0]], 0.05))

    # 7. n == 0 silent beat support in script_check.py (plus optional sfx_cue/psychology_trigger)
    def test_silent_beat_n_equals_zero_allowed(self):
        ep = self.root / 'ep_silent'
        inputs(ep)
        doc = load(ep / '02_script/script.json')
        doc['scenes'] = [
            {
                'scene_id': 's1', 'start': 0, 'end': 6,
                'voiceover': 'Kitchen mein aaye par kya lene?',
                'on_screen_text': 'Room cross = memory wipe?',
                'visual_direction': 'Camera through doorway',
                'animation_style_hint': 'smooth dolly push through doorframe',
            },
            {
                'scene_id': 's2', 'start': 6, 'end': 8,
                'voiceover': '',
                'on_screen_text': 'Look closely.',
                'visual_direction': 'Silent visual reveal of doorway threshold',
                'animation_style_hint': 'slow hold on doorway frame',
            },
        ]
        save(ep / '02_script/script.json', doc)
        checks, _ = script_check.check(ep, check_urls=False)
        by_id = {c['id']: c for c in checks}
        self.assertTrue(by_id['CHK_WORDS_2']['passed'], by_id['CHK_WORDS_2'])
        self.assertEqual(by_id['CHK_WORDS_2']['measured'], 0)
        self.assertNotIn('CHK_SFX_CUE_2', by_id)
        self.assertNotIn('CHK_PSYCHOLOGY_TRIGGER_2', by_id)
        self.assertTrue(by_id['CHK_SCRIPT_AVG_WPM']['passed'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
