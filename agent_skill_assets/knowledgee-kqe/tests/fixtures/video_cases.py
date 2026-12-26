"""Synthetic FFmpeg fixtures. No network, real media, or third-party libraries.

make_good(root) writes ONLY 04_edit inputs, not brief or other stage folders.
Integration callers provide brief {platform:'shorts',target_duration:8,
tolerance:0.1}; fixture is H.264/AAC 1080x1920 30fps, moving test pattern,
8 seconds, sine audio around -15 LUFS, well below -1 dBTP, one scene s1.
"""
from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from checks import video_check


def _ffmpeg(args):
    subprocess.run(['ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
                    '-threads', '1', *args], check=True, capture_output=True, timeout=120)


def _json(path, value):
    path.write_text(json.dumps(value, indent=2) + '\n', encoding='utf-8')


def make_good(root):
    root = Path(root)
    edit = root / '04_edit'
    edit.mkdir(parents=True, exist_ok=True)
    _ffmpeg(['-f', 'lavfi', '-i', 'testsrc2=size=1080x1920:rate=30:duration=8',
             '-f', 'lavfi', '-i', 'sine=frequency=1000:sample_rate=48000:duration=8',
             '-af', 'volume=2', '-c:v', 'libx264', '-threads', '1', '-preset', 'ultrafast',
             '-crf', '28', '-pix_fmt', 'yuv420p', '-c:a', 'aac', '-b:a', '192k',
             '-t', '8', '-movflags', '+faststart', str(edit / 'final_video.mp4')])
    (edit / 'captions.srt').write_text('1\n00:00:00,000 --> 00:00:03,000\nKitchen mein aaye, par kya lene?\n\n2\n00:00:03,000 --> 00:00:07,500\nYeh doorway effect hai.\n', encoding='utf-8')
    _json(edit / 'edit_manifest.json', {'scenes': [{'scene_id': 's1', 'start': 0, 'end': 8}]})


class VideoCases(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('ffmpeg') or not shutil.which('ffprobe'):
            raise unittest.SkipTest('FFmpeg/ffprobe required')
        cls.master_temp = tempfile.TemporaryDirectory(prefix='kqe-video-master-')
        cls.master = Path(cls.master_temp.name)
        make_good(cls.master)

    @classmethod
    def tearDownClass(cls):
        cls.master_temp.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='kqe-video-test-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        shutil.copytree(self.master / '04_edit', self.root / '04_edit')
        (self.root / '01_brief').mkdir()
        self.brief = {'platform': 'shorts', 'target_duration': 8, 'tolerance': 0.1}
        self.write_brief()
        self.edit = self.root / '04_edit'

    def write_brief(self):
        _json(self.root / '01_brief/brief.json', self.brief)

    def manifest(self, value):
        _json(self.root / '04_edit/edit_manifest.json', value)

    def result(self):
        rows, context = video_check.check(self.root)
        self.rows = {r['id']: r for r in rows}
        return rows, context

    def failed(self, name):
        self.result()
        self.assertFalse(self.rows['CHK_VIDEO_' + name]['passed'], self.rows)

    def assert_good(self):
        rows, context = self.result()
        self.assertTrue(all(r['passed'] for r in rows), [r for r in rows if not r['passed']])
        return context

    def audio(self, filter):
        target = self.edit / 'changed.mp4'
        _ffmpeg(['-i', str(self.edit / 'final_video.mp4'), '-f', 'lavfi', '-i',
                 'sine=frequency=1000:sample_rate=48000:duration=8', '-map', '0:v:0',
                 '-map', '1:a:0', '-c:v', 'copy', '-af', filter, '-c:a', 'aac', '-b:a', '192k',
                 '-t', '8', str(target)])
        target.replace(self.edit / 'final_video.mp4')

    def black(self):
        target = self.edit / 'changed.mp4'
        _ffmpeg(['-f', 'lavfi', '-i', 'color=black:size=1080x1920:rate=30:duration=8',
                 '-i', str(self.edit / 'final_video.mp4'), '-map', '0:v:0', '-map', '1:a:0',
                 '-c:v', 'libx264', '-threads', '1', '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
                 '-c:a', 'copy', '-t', '8', str(target)])
        target.replace(self.edit / 'final_video.mp4')

    def test_good_video_and_clean_srt(self):
        context = self.assert_good()
        self.assertEqual(context['metrics']['width'], 1080)
        self.assertEqual(context['scenes'][0]['scene_id'], 's1')
        self.assertLessEqual(context['metrics']['true_peak_dbtp'], -1)

    def test_make_good_writes_only_edit(self):
        self.assertEqual(sorted(p.name for p in self.master.iterdir()), ['04_edit'])

    def test_rotated_display_does_not_pass_portrait_dimensions(self):
        target = self.edit / 'rotated.mp4'
        try:
            _ffmpeg(['-display_rotation:v:0','90','-i',str(self.edit/'final_video.mp4'),'-c','copy',str(target)])
        except subprocess.CalledProcessError:
            _ffmpeg(['-i',str(self.edit/'final_video.mp4'),'-c','copy','-metadata:s:v:0','rotate=90',str(target)])
        target.replace(self.edit/'final_video.mp4')
        self.failed('ASPECT')
        self.assertEqual(abs(self.rows['CHK_VIDEO_ASPECT']['measured']['rotation']),90)

    def test_captions_one_millisecond_beyond_end(self):
        (self.edit/'captions.srt').write_text('1\n00:00:05,000 --> 00:00:08,001\nHi\n')
        self.failed('SRT_BOUNDS')

    def test_caption_missing_separator(self):
        (self.edit/'captions.srt').write_text('1\n00:00:00,000 --> 00:00:03,000\nHi\n2\n00:00:01,000 --> 00:00:03,000\nHello\n')
        self.failed('SRT_SYNTAX')

    def test_hard_limits_cannot_be_relaxed(self):
        for opt in ({'min_fps':24},{'true_peak_max':0},{'max_silence':99}):
            self.brief['video_checks'] = opt
            self.write_brief()
            self.failed('INPUTS')

    def test_wrong_resolution(self):
        target = self.edit / 'changed.mp4'
        _ffmpeg(['-i', str(self.edit / 'final_video.mp4'), '-vf', 'scale=320:568',
                 '-c:v', 'libx264', '-threads', '1', '-preset', 'ultrafast', '-c:a', 'copy', str(target)])
        target.replace(self.edit / 'final_video.mp4')
        self.failed('RESOLUTION')

    def test_clipped_true_peak(self):
        self.audio('volume=12')
        self.failed('TRUE_PEAK')

    def test_black_clip(self):
        self.black()
        self.failed('BLACK')

    def test_intentional_static_black_passes(self):
        self.black()
        self.manifest({'scenes': [{'scene_id': 's1', 'start': 0, 'end': 8, 'intentional_static_illusion': True}]})
        self.assert_good()

    def test_five_second_silence(self):
        self.audio("volume=2,volume=0:enable='between(t,1,6)'")
        self.failed('SILENCE')

    def test_intentional_silence_passes(self):
        self.audio("volume=2,volume=0:enable='between(t,1,6)'")
        self.manifest({'scenes': [{'scene_id': 's1', 'start': 0, 'end': 8}],
                       'intentional_silences': [{'start': 0.95, 'end': 6.1}]})
        self.assert_good()

    def test_partial_silence_exemption_does_not_hide_interval(self):
        self.audio("volume=2,volume=0:enable='between(t,1,6)'")
        self.manifest({'scenes': [{'scene_id': 's1', 'start': 0, 'end': 8}],
                       'intentional_silences': [{'start': 1, 'end': 3}]})
        self.failed('SILENCE')

    def test_trailing_freeze(self):
        target = self.edit / 'changed.mp4'
        _ffmpeg(['-i', str(self.edit / 'final_video.mp4'), '-vf', 'trim=duration=3,tpad=stop_mode=clone:stop_duration=5',
                 '-c:v', 'libx264', '-threads', '1', '-preset', 'ultrafast', '-c:a', 'copy', '-t', '8', str(target)])
        target.replace(self.edit / 'final_video.mp4')
        self.failed('FREEZE')
        self.assertAlmostEqual(self.rows['CHK_VIDEO_FREEZE']['measured']['detected'][-1][1], 8, places=1)

    def test_scene_gap_and_missing_tail(self):
        for scenes in ([{'scene_id': 's1', 'start': 0, 'end': 3}, {'scene_id': 's2', 'start': 4, 'end': 8}],
                       [{'scene_id': 's1', 'start': 0, 'end': 7}]):
            with self.subTest(scenes=scenes):
                self.manifest({'scenes': scenes})
                self.failed('TIMELINE')

    def test_srt_overlap(self):
        (self.edit / 'captions.srt').write_text('1\n00:00:00,000 --> 00:00:04,000\nOne\n\n2\n00:00:03,000 --> 00:00:07,000\nTwo\n')
        self.failed('SRT_OVERLAP')

    def test_srt_malformed_empty_and_reversed(self):
        for text in ('', '1\n00:00:00.000 --> 00:00:03.000\nHi', '1\n00:00:03,000 --> 00:00:02,000\nHi'):
            with self.subTest(text=text):
                (self.edit / 'captions.srt').write_text(text)
                self.failed('SRT_SYNTAX')

    def test_srt_bounds_and_cps(self):
        (self.edit / 'captions.srt').write_text('1\n00:00:07,900 --> 00:00:09,000\n' + 'x' * 100 + '\n')
        self.result()
        self.assertFalse(self.rows['CHK_VIDEO_SRT_BOUNDS']['passed'])
        self.assertFalse(self.rows['CHK_VIDEO_SRT_CPS']['passed'])

    def test_missing_video(self):
        (self.edit / 'final_video.mp4').unlink()
        self.failed('INPUTS')

    def test_hook_transcript_optional_comparison(self):
        self.manifest({'scenes': [{'scene_id': 's1', 'start': 0, 'end': 8}],
                       'hook_transcript': {'expected': 'Kitchen mein aaye', 'observed': 'KITCHEN mein aaye!'}})
        self.assert_good()
        self.manifest({'scenes': [{'scene_id': 's1', 'start': 0, 'end': 8}],
                       'hook_transcript': {'expected': 'Kitchen mein aaye', 'observed': 'Completely different line'}})
        self.failed('HOOK_TRANSCRIPT')

    def test_required_hook_missing(self):
        self.brief['video_checks'] = {'require_hook_transcript': True}
        self.write_brief()
        self.failed('HOOK_TRANSCRIPT')

    def test_stems_balance_and_path_safety(self):
        for name, volume in (('voice', 2), ('bgm', 0.3)):
            _ffmpeg(['-f', 'lavfi', '-i', 'sine=frequency=1000:sample_rate=48000:duration=8',
                     '-af', f'volume={volume}', str(self.edit / (name + '.wav'))])
        manifest = {'scenes': [{'scene_id': 's1', 'start': 0, 'end': 8}],
                    'audio_manifest': {'voice': 'voice.wav', 'bgm': 'bgm.wav'}}
        self.manifest(manifest)
        self.assert_good()
        manifest['audio_manifest']['bgm'] = 'voice.wav'
        self.manifest(manifest)
        self.failed('AUDIO_BALANCE')
        manifest['audio_manifest']['bgm'] = '../01_brief/brief.json'
        self.manifest(manifest)
        self.failed('AUDIO_BALANCE')

    def test_interval_union_full_coverage(self):
        self.assertTrue(video_check._covered([1, 6], [[1, 3], [3, 6]], 0.05))
        self.assertFalse(video_check._covered([1, 6], [[1, 3], [4, 6]], 0.05))
        self.assertFalse(video_check._covered([1, 6], [[1, 3]], 0.05))

    def test_low_fps(self):
        target = self.edit / 'changed.mp4'
        _ffmpeg(['-i', str(self.edit / 'final_video.mp4'), '-vf', 'fps=24',
                 '-c:v', 'libx264', '-threads', '1', '-preset', 'ultrafast', '-c:a', 'copy', str(target)])
        target.replace(self.edit / 'final_video.mp4')
        self.failed('FPS')

    def test_wrong_codec(self):
        target = self.edit / 'changed.mp4'
        _ffmpeg(['-i', str(self.edit / 'final_video.mp4'), '-vf', 'scale=320:568',
                 '-c:v', 'mpeg4', '-q:v', '5', '-c:a', 'copy', str(target)])
        target.replace(self.edit / 'final_video.mp4')
        self.failed('CODECS')

    def test_wrong_duration(self):
        self.brief['target_duration'] = 12
        self.write_brief()
        self.failed('DURATION')

    def test_invalid_manifest_and_missing_captions(self):
        for value in ([], {'scenes': []}):
            with self.subTest(value=value):
                self.manifest(value)
                self.failed('INPUTS' if isinstance(value, list) else 'TIMELINE')
        self.manifest({'scenes': [{'scene_id': 's1', 'start': 0, 'end': 8}]})
        (self.edit / 'captions.srt').unlink()
        self.failed('SRT_SYNTAX')

    def test_detector_eof_and_independent_streams(self):
        log = ('[silencedetect @ a] silence_start: 1\n'
               '[silencedetect @ b] silence_start: 2\n'
               '[silencedetect @ a] silence_end: 4 | silence_duration: 3\n')
        self.assertEqual(video_check._intervals(log, 'silence', 8), [[1, 4], [2, 8]])


if __name__ == '__main__':
    unittest.main()
