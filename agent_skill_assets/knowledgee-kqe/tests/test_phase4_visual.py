"""Phase 4 visual regressions; all generated media/review fixtures stay in /tmp."""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
import warnings
from unittest.mock import patch

from PIL import Image

BASE = Path(__file__).resolve().parents[1]
ROOT = BASE.parent
sys.path.insert(0, str(BASE / 'scripts'))
from checks import visual_check as central
from kqe_paths import SubprocessTimeoutError

spec = importlib.util.spec_from_file_location(
    'phase4_standalone_visual', ROOT / 'knowledgee-visual-thumbnail/scripts/kqe_visual_check.py')
standalone = importlib.util.module_from_spec(spec)
spec.loader.exec_module(standalone)


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


class Phase4VisualTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Missing media tools must fail these real-media tests, not silently skip them.
        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            raise RuntimeError('Phase 4 real-media regressions require ffmpeg and ffprobe')
        cls.media = tempfile.TemporaryDirectory(prefix='phase4-video-', dir='/tmp')
        cls.addClassCleanup(cls.media.cleanup)
        cls.media_dir = Path(cls.media.name)
        for name, source, size in (
                ('moving.mp4', 'testsrc2', '1080x1920'),
                ('moving.mov', 'testsrc2', '1080x1920'),
                ('wrong.mp4', 'testsrc2', '320x240'),
                ('blank.mp4', 'color=c=black', '1080x1920')):
            source = source + (':s=' if '=' in source else '=s=') + size + ':r=8:d=0.5'
            subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i', source,
                            '-an', '-c:v', 'mpeg4', '-threads', '1', '-q:v', '3',
                            str(cls.media_dir / name)], check=True, capture_output=True, timeout=30)
        subprocess.run(['ffmpeg', '-nostdin', '-v', 'error', '-f', 'lavfi', '-i',
                        'sine=frequency=440:duration=0.2', '-c:a', 'aac',
                        str(cls.media_dir / 'audio.mp4')], check=True, capture_output=True, timeout=30)

    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix='phase4-visual-', dir='/tmp')
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.out = self.root / '03_visuals'
        for folder in ('images', 'clips', 'thumbnails'):
            (self.out / folder).mkdir(parents=True)
        image = Image.linear_gradient('L').resize((1080, 1920)).convert('RGB')
        image.save(self.out / 'images/scene.png')
        thumb = Image.linear_gradient('L').resize((1280, 720)).convert('RGB')
        thumb.save(self.out / 'thumbnails/a.png')
        thumb.transpose(Image.Transpose.FLIP_TOP_BOTTOM).save(self.out / 'thumbnails/b.png')
        self.script = {'format': 'shorts', 'scenes': [{'scene_id': 'S01'}]}
        self.manifest = {
            'opening_asset': 'images/scene.png',
            'scenes': [{'scene_id': 'S01', 'files': ['images/scene.png'],
                        'decision': 'reuse', 'lookup': 'Local cleared science archive searched.',
                        'source': 'Licensed footage with attribution recorded.',
                        'handoff': 'Keep opening subject visible and retain safe framing.'}],
            'thumbnails': [
                {'id': name, 'file': f'thumbnails/{name.lower()}.png', 'text': 'Science explained',
                 'promise': 'The mechanism is visible from the opening frame.',
                 'direction': 'Clear documentary mechanism framing.', 'source': 'Original studio art.'}
                for name in ('A', 'B')],
        }
        save(self.root / '01_brief/brief.json', {'platform': 'shorts', 'target_duration': 8})
        save(self.root / '01_brief/seo_package.json', {'title': 'Science explained'})

    @property
    def entry(self):
        return self.manifest['scenes'][0]

    def flush(self):
        save(self.root / '02_script/script.json', self.script)
        save(self.out / 'asset_manifest.json', self.manifest)

    def both(self):
        self.flush()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always', DeprecationWarning)
            rows, context = central.check(self.root)
            gate = standalone.Gate(self.root)
            gate.preflight()
            gate.assets()
        self.assertEqual([], [str(w.message) for w in caught if issubclass(w.category, DeprecationWarning)])
        return rows, context, gate

    def assert_clean(self):
        rows, context, gate = self.both()
        self.assertEqual([], [r for r in rows if not r['passed']])
        self.assertEqual([], gate.errors)
        return rows, context, gate

    def select_video(self, name='moving.mp4', folder='clips', declared=True):
        rel = f'{folder}/{name}'
        shutil.copyfile(self.media_dir / name, self.out / rel)
        self.entry['files'] = [rel]
        self.manifest['opening_asset'] = rel
        if declared:
            self.entry['media_type'] = 'video'
        return self.out / rel

    def assert_warning(self, rows, gate, expected=True):
        self.assertEqual(expected, any(r['id'].endswith('_STATIC_CRAFT') for r in rows))
        self.assertEqual(expected, any(w['code'] == 'STATIC_CRAFT' for w in gate.warnings))
        self.assertTrue(all(r['passed'] for r in rows if r['id'].endswith('_STATIC_CRAFT')))

    def test_legacy_manifest_without_new_fields(self):
        rows, _, gate = self.assert_clean()
        self.assert_warning(rows, gate, False)

    def test_optional_source_tiers_and_render_engines_are_accepted(self):
        routes = ((1, 'real_footage'), (2, 'builtin_ai_video'),
                  (2, 'builtin_ai_image'), (3, 'threejs_webgl'),
                  (3, 'html_css'), (4, 'blender_cycles_cpu'))
        for use_video in (False, True):
            if use_video:
                self.select_video()
            for tier, engine in routes:
                with self.subTest(video=use_video, tier=tier, engine=engine):
                    self.entry.update(source_tier=tier, render_engine=engine)
                    _, ctx, _ = self.assert_clean()
                    self.assertEqual(tier, ctx['scenes'][0]['source_tier'])
                    self.assertEqual(engine, ctx['scenes'][0]['render_engine'])

    def test_routing_metadata_does_not_bypass_real_media_checks(self):
        path = self.select_video()
        path.write_bytes(b'fake video despite renderer metadata')
        for tier, engine in ((1, 'real_footage'), (2, 'builtin_ai_video'),
                             (3, 'threejs_webgl'), (4, 'blender_cycles_cpu')):
            with self.subTest(tier=tier):
                self.entry.update(source_tier=tier, render_engine=engine)
                self.assert_decode_failure()

    def test_template_routes_preserve_legacy_paths_and_optional_fields(self):
        template = json.loads((ROOT / 'knowledgee-visual-thumbnail/templates/asset_manifest.json').read_text())
        scene = template['scenes'][0]
        self.assertEqual(2, scene['source_tier'])
        self.assertEqual('builtin_ai_image', scene['render_engine'])
        self.assertEqual('images/S01_01_window_hole_closeup.jpg', scene['files'][0])
        self.assertNotIn('media_type', scene)  # Legacy fixtures may replace this file with a real clip.
        self.entry.update({key: scene[key] for key in ('source_tier', 'render_engine')})
        self.assert_clean()

    def test_manifest_file_and_files_aliases(self):
        self.entry['file'] = self.entry.pop('files')[0]
        self.entry['media_type'] = 'image'
        self.assert_clean()
        self.entry['files'] = [self.entry['file']]
        self.assert_clean()

    def test_declared_mp4_and_mov_in_both_scene_folders(self):
        for folder in ('clips', 'images'):
            for name in ('moving.mp4', 'moving.mov'):
                with self.subTest(folder=folder, name=name):
                    self.select_video(name, folder)
                    self.entry['scene_role'] = 'hook'
                    rows, ctx, gate = self.assert_clean()
                    self.assertEqual('video', ctx['metrics']['scenes']['S01']['media_type'])
                    self.assertEqual('clip_first_frame', gate.metrics[0]['type'])
                    self.assert_warning(rows, gate, False)

    def test_legacy_video_inferred_in_clips_and_images(self):
        for folder in ('clips', 'images'):
            with self.subTest(folder=folder):
                self.select_video(folder=folder, declared=False)
                self.entry['scene_role'] = 'payoff'
                rows, _, gate = self.assert_clean()
                self.assert_warning(rows, gate, False)

    def test_static_hook_and_payoff_warn_from_manifest_or_script(self):
        for where in ('manifest', 'script'):
            for role in ('hook', 'payoff'):
                with self.subTest(where=where, role=role):
                    self.entry.pop('scene_role', None)
                    self.script['scenes'][0].pop('scene_role', None)
                    target = self.entry if where == 'manifest' else self.script['scenes'][0]
                    target['scene_role'] = role
                    self.entry['media_type'] = 'image'
                    rows, _, gate = self.assert_clean()
                    self.assert_warning(rows, gate)

    def test_static_exception_requires_literal_true(self):
        self.entry['scene_role'] = 'payoff'
        for allow in (True, False, 'true', 1, None):
            with self.subTest(allow=allow):
                self.entry['allow_static_hook'] = allow
                rows, _, gate = self.assert_clean()
                self.assert_warning(rows, gate, allow is not True)

    def test_middle_image_is_not_a_craft_warning(self):
        self.entry.update(scene_role='middle', media_type='image')
        rows, _, gate = self.assert_clean()
        self.assert_warning(rows, gate, False)

    def test_manifest_role_cannot_hide_script_hook(self):
        self.script['scenes'][0]['scene_role'] = 'hook'
        self.entry['scene_role'] = 'middle'
        rows, _, gate = self.assert_clean()
        self.assert_warning(rows, gate)

    def test_image_in_clips_is_supported_as_image_not_video(self):
        shutil.copyfile(self.out / 'images/scene.png', self.out / 'clips/scene.png')
        self.entry.update(files=['clips/scene.png'], media_type='image', scene_role='hook')
        self.manifest['opening_asset'] = 'clips/scene.png'
        rows, _, gate = self.assert_clean()
        self.assert_warning(rows, gate)

    def test_invalid_media_types_fail_without_crashing(self):
        for value in ('audio', '', None, True, [], {}):
            with self.subTest(value=value):
                self.entry['media_type'] = value
                rows, _, gate = self.both()
                self.assertTrue(any(not r['passed'] and r['id'].endswith('_MEDIA_SCHEMA') for r in rows))
                self.assertIn('MEDIA_SCHEMA', [e['code'] for e in gate.errors])

    def test_video_label_cannot_hide_static_image(self):
        self.entry.update(media_type='video', scene_role='hook')
        rows, _, gate = self.both()
        self.assertTrue(any(not r['passed'] and r['id'].endswith('_MEDIA_TYPE') for r in rows))
        self.assertIn('MEDIA_TYPE', [e['code'] for e in gate.errors])
        self.assert_warning(rows, gate)

    def test_image_label_cannot_hide_video(self):
        self.select_video()
        self.entry['media_type'] = 'image'
        rows, _, gate = self.both()
        self.assertTrue(any(not r['passed'] and r['id'].endswith('_MEDIA_TYPE') for r in rows))
        self.assertIn('MEDIA_TYPE', [e['code'] for e in gate.errors])

    def test_renamed_still_is_not_real_video(self):
        path = self.select_video()
        path.write_bytes((self.out / 'images/scene.png').read_bytes())
        self.assert_decode_failure()

    def test_corrupt_video_fails(self):
        path = self.select_video()
        path.write_bytes(b'not a real movie')
        self.assert_decode_failure()

    def test_audio_only_container_is_not_video(self):
        self.select_video('audio.mp4')
        self.assert_decode_failure()

    def assert_decode_failure(self):
        rows, _, gate = self.both()
        self.assertTrue(any(not r['passed'] and r['id'] == 'VIS_SCENE_1_DECODE' for r in rows), rows)
        self.assertIn('DECODE', [e['code'] for e in gate.errors])

    def test_wrong_video_dimensions_still_fail(self):
        self.select_video('wrong.mp4')
        rows, _, gate = self.both()
        self.assertTrue(any(not r['passed'] and r['id'] == 'VIS_SCENE_1_DIMENSIONS' for r in rows))
        self.assertIn('DIMENSIONS', [e['code'] for e in gate.errors])

    def test_blank_video_still_fails(self):
        self.select_video('blank.mp4')
        rows, _, gate = self.both()
        self.assertTrue(any(not r['passed'] and r['id'] == 'VIS_SCENE_1_LOW_CONTRAST' for r in rows))
        self.assertIn('LOW_CONTRAST', [e['code'] for e in gate.errors])

    def test_missing_video_still_fails(self):
        self.select_video().unlink()
        rows, _, gate = self.both()
        self.assertTrue(any(not r['passed'] and r['id'] == 'VIS_SCENE_1_FILE' for r in rows))
        self.assertIn('MISSING_PATH', [e['code'] for e in gate.errors])

    def test_progressive_static_state_warns_and_missing_state_fails(self):
        self.select_video(declared=False)
        self.entry.update(scene_role='payoff')
        self.entry['files'].append('images/scene.png')
        rows, _, gate = self.assert_clean()
        self.assert_warning(rows, gate)
        self.entry['files'].append('clips/missing.mp4')
        rows, _, gate = self.both()
        self.assertTrue(any(not r['passed'] and r['id'] == 'VIS_SCENE_1_3_FILE' for r in rows))
        self.assertIn('MISSING_PATH', [e['code'] for e in gate.errors])

    def test_declared_type_applies_to_every_progressive_state(self):
        self.select_video()
        self.entry['files'].append('images/scene.png')
        rows, _, gate = self.both()
        self.assertTrue(any(not r['passed'] and r['id'] == 'VIS_SCENE_1_2_MEDIA_TYPE' for r in rows))
        self.assertIn('MEDIA_TYPE', [e['code'] for e in gate.errors])

    def test_mixed_media_review_covers_each_progressive_file(self):
        self.select_video(declared=False)
        self.entry['files'].append('images/scene.png')
        self.manifest['require_visual_audit'] = True
        _, ctx, gate = self.both()
        expected = {f'S01::{path}' for path in self.entry['files']}
        template = json.loads((self.out / 'review_template.json').read_text())
        self.assertEqual(expected, set(template['states']))
        self.assertEqual(2, len(ctx['metrics']['state_review_items']))
        gate.audit(0)
        template = json.loads((self.out / 'review_template.json').read_text())
        self.assertEqual(expected, set(template['states']))

    def test_traversal_and_symlink_escape_remain_rejected(self):
        outside = self.root / 'outside.mp4'
        shutil.copyfile(self.media_dir / 'moving.mp4', outside)
        (self.out / 'clips/link.mp4').symlink_to(outside)
        for path in ('../outside.mp4', 'clips/link.mp4'):
            with self.subTest(path=path):
                self.entry.update(files=[path], media_type='video')
                self.manifest['opening_asset'] = path
                rows, _, gate = self.both()
                self.assertTrue(any(not r['passed'] and r['id'] == 'VIS_SCENE_1_FILE' for r in rows))
                self.assertIn('DECODE', [e['code'] for e in gate.errors])

    def test_video_does_not_bypass_provenance(self):
        self.select_video()
        self.entry['source'] = 'TODO'
        rows, _, gate = self.both()
        self.assertTrue(any(not r['passed'] and r['id'].endswith('_PROVENANCE') for r in rows))
        self.assertIn('PROVENANCE', [e['code'] for e in gate.errors])

    def test_video_keeps_opening_asset_gate(self):
        self.select_video()
        self.manifest['opening_asset'] = 'images/scene.png'
        rows, _, gate = self.both()
        self.assertTrue(any(not r['passed'] and r['id'] == 'VIS_OPENING_ASSET' for r in rows))
        self.assertIn('OPENING_ASSET', [e['code'] for e in gate.errors])

    def test_independent_review_stays_pending_and_video_bytes_bind_snapshot(self):
        path = self.select_video()
        self.manifest['require_visual_audit'] = True
        rows, ctx, gate = self.both()
        self.assertTrue(any(not r['passed'] and r['id'] == 'VIS_AUDIT_REVIEW' for r in rows))
        before, pending = gate.audit(0)
        self.assertTrue(pending)
        snapshot = ctx['metrics']['visual_snapshot']
        path.write_bytes(path.read_bytes() + b'phase4-change')
        _, ctx, new_gate = self.both()
        after, pending = new_gate.audit(0)
        self.assertTrue(pending)
        self.assertNotEqual(before, after)
        self.assertNotEqual(snapshot, ctx['metrics']['visual_snapshot'])

    def test_static_craft_warning_retains_standalone_review_slot(self):
        self.entry['scene_role'] = 'hook'
        _, _, gate = self.assert_clean()
        _, pending = gate.audit(0)
        self.assertTrue(pending)
        template = json.loads((self.out / 'review_template.json').read_text())
        self.assertTrue(template['warnings'])
        self.assertIsNone(template['warnings']['0']['accepted'])

    def test_probe_timeouts_propagate_not_pass(self):
        self.select_video()
        self.flush()
        with patch.object(central, 'run_bounded_subprocess', side_effect=SubprocessTimeoutError('timeout')):
            with self.assertRaises(SubprocessTimeoutError):
                central.check(self.root)
        gate = standalone.Gate(self.root)
        gate.preflight()
        with patch.object(standalone, '_clip_command', side_effect=standalone.VisualTimeoutError('timeout')):
            with self.assertRaises(standalone.VisualTimeoutError):
                gate.assets()

    def test_probe_and_decode_share_the_original_timeout_budget(self):
        path = self.select_video()
        metadata = json.dumps({'format': {'format_name': 'mov,mp4'},
                               'streams': [{'codec_type': 'video'}]})
        with patch.object(standalone, '_clip_command', return_value=metadata.encode()) as run:
            with patch.object(standalone.time, 'monotonic', side_effect=[0, 41]):
                with self.assertRaises(standalone.VisualTimeoutError):
                    standalone.clip(path)
        self.assertEqual(1, run.call_count)
        self.flush()
        probe = subprocess.CompletedProcess([], 0, metadata, '')
        with patch.object(central, 'run_bounded_subprocess', return_value=probe) as run:
            with patch.object(central.time, 'monotonic', side_effect=[0, 41]):
                with self.assertRaises(SubprocessTimeoutError):
                    central.check(self.root)
        self.assertEqual(1, run.call_count)

    def test_missing_media_tools_fail_closed(self):
        self.select_video()
        self.flush()
        with patch.object(central, 'run_bounded_subprocess', side_effect=FileNotFoundError('ffprobe unavailable')):
            rows, _ = central.check(self.root)
        self.assertTrue(any(not r['passed'] and r['id'] == 'VIS_SCENE_1_DECODE' for r in rows))
        gate = standalone.Gate(self.root)
        gate.preflight()
        with patch.object(standalone, '_clip_command', side_effect=FileNotFoundError('ffprobe unavailable')):
            gate.assets()
        self.assertIn('DECODE', [e['code'] for e in gate.errors])

    def test_pillow_edge_checks_emit_zero_deprecation_warnings(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter('always', DeprecationWarning)
            for delta, expected in ((0, False), (30, False), (31, True)):
                image = Image.new('L', (1000, 1000), 100)
                pixels = image.load()
                for y in range(800, 1000):
                    for x in range(740, 1000):
                        pixels[x, y] = 100 + (delta if x % 2 else 0)
                self.assertEqual(expected, central._clutter(image, central.DEFAULTS) > 0)
                self.assertEqual(expected, standalone.badge_score(image) > 0)
        self.assertEqual([], [str(w.message) for w in caught if issubclass(w.category, DeprecationWarning)])

    def test_unified_visual_audit_passes_central_and_standalone_and_rejects_missing_snapshot(self):
        """Single visual_audit.json passes BOTH central visual_check and standalone kqe_visual_check; missing snapshot fails closed."""
        self.manifest['require_visual_audit'] = True
        rows, ctx, gate = self.both()
        central_snap = ctx['metrics']['visual_snapshot']
        standalone_snap0, pending0 = gate.audit(0)
        standalone_snap1, _ = gate.audit(1)
        self.assertEqual(central_snap, standalone_snap0)
        self.assertEqual(central_snap, standalone_snap1)  # attempt excluded from snapshot
        self.assertTrue(pending0)

        # Direction 1: Fill central review_template.json -> passes BOTH central and standalone
        self.flush()
        central.check(self.root)
        tpl = json.loads((self.out / 'review_template.json').read_text(encoding='utf-8'))
        self.assertEqual(tpl['snapshot'], central_snap)
        tpl['reviewer'] = 'independent-reviewer'
        tpl['opening_proof'] = 'Frame 1 proves promise'
        for slot in tpl['states'].values():
            for k, v in list(slot.items()):
                if v is None:
                    slot[k] = True
            slot['evidence'] = 'Verified state framing'
        for slot in tpl['covers'].values():
            for k, v in list(slot.items()):
                if v is None:
                    slot[k] = True
            slot['evidence'] = 'Verified cover legibility'
        save(self.out / 'visual_audit.json', tpl)
        rows_c, _, gate_c = self.both()
        self.assertEqual([], [r for r in rows_c if not r['passed']])
        snap_c, pending_c = gate_c.audit(0)
        self.assertEqual(snap_c, central_snap)
        self.assertEqual(pending_c, '')
        self.assertEqual([], gate_c.errors)

        # Direction 2: Fill standalone review_template.json -> passes BOTH standalone and central
        (self.out / 'visual_audit.json').unlink()
        gate_s = standalone.Gate(self.root)
        gate_s.preflight()
        gate_s.assets()
        gate_s.audit(0)
        stpl = json.loads((self.out / 'review_template.json').read_text(encoding='utf-8'))
        self.assertEqual(stpl['snapshot'], central_snap)
        stpl['reviewer'] = 'independent-reviewer'
        stpl['opening_proof'] = 'Frame 1 proves promise'
        for grp in ('scenes', 'thumbnails', 'custom', 'warnings'):
            for row in stpl[grp].values():
                for k, v in list(row.items()):
                    if v is None:
                        row[k] = True
                row['evidence'] = 'Verified standalone review'
        save(self.out / 'visual_audit.json', stpl)
        rows_s, _, gate_s2 = self.both()
        self.assertEqual([], [r for r in rows_s if not r['passed']])
        _, pending_s = gate_s2.audit(0)
        self.assertEqual(pending_s, '')
        self.assertEqual([], gate_s2.errors)

        # Missing snapshot key MUST fail closed in BOTH central and standalone
        no_snap = dict(tpl)
        no_snap.pop('snapshot', None)
        save(self.out / 'visual_audit.json', no_snap)
        rows_m, _, gate_m = self.both()
        self.assertTrue(any(
            not r['passed'] and r['id'] == 'VIS_AUDIT_REVIEW' and r['measured'] == 'STALE_SNAPSHOT'
            for r in rows_m
        ))
        _, pending_m = gate_m.audit(0)
        self.assertIn('Stale review', pending_m)

    def test_visual_thresholds_synced_between_central_and_standalone(self):
        self.assertEqual(standalone.LIMITS['min_contrast'], central.DEFAULTS['min_stddev'])
        self.assertEqual(standalone.LIMITS['min_mean'], central.DEFAULTS['near_black_mean'])
        self.assertEqual(standalone.LIMITS['max_badge_edges'], central.DEFAULTS['max_edge_fraction'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
