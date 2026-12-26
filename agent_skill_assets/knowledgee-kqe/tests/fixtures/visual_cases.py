"""Synthetic Pillow fixtures and visual-stage regression cases; no network."""
import json
from pathlib import Path
import tempfile
import unittest

from PIL import Image, ImageDraw
from checks import visual_check


def _write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


def _signal(size):
    return Image.linear_gradient('L').resize(size).convert('RGB')


def make_good(root):
    """Write only valid 03_visuals inputs for vertical scene s1 and 2 thumbnails."""
    base = Path(root) / '03_visuals'
    (base / 'images').mkdir(parents=True, exist_ok=True)
    (base / 'thumbnails').mkdir(parents=True, exist_ok=True)
    _signal((1080, 1920)).save(base / 'images/s1.png')
    _signal((1280, 720)).save(base / 'thumbnails/main.jpg', quality=90)
    _signal((1280, 720)).transpose(Image.Transpose.FLIP_TOP_BOTTOM).save(base / 'thumbnails/alt.jpg', quality=90)
    _write_json(base / 'asset_manifest.json', {
        'opening_asset': 'images/s1.png',
        'scenes': [{
            'scene_id': 's1', 'file': 'images/s1.png',
            'decision': 'generate',
            'lookup': 'Checked local archive for doorway memory visual; none matched vertical framing.',
            'source': 'Generated studio still (original prompt, commercial rights).',
            'handoff': 'Open on doorway frame 1 with clear silhouette.',
        }],
        'thumbnails': [
            {
                'id': 'A', 'file': 'thumbnails/main.jpg', 'text': 'Where did memory go?',
                'direction': 'Doorway threshold silhouette with glowing question cue',
                'source': 'Generated studio thumbnail A (original prompt).',
            },
            {
                'id': 'B', 'file': 'thumbnails/alt.jpg', 'text': 'Doorway wipes memory',
                'direction': 'Split-room brain file-close visual cue',
                'source': 'Generated studio thumbnail B (original prompt).',
            },
        ],
    })


class VisualCases(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        _write_json(self.root / '01_brief/brief.json', {'platform': 'shorts', 'target_duration': 8})
        _write_json(self.root / '01_brief/seo_package.json', {'title': 'Doorway memory puzzle', 'description': 'Why rooms reset recall.', 'tags': ['memory']})
        _write_json(self.root / '02_script/script.json', {'scenes': [{'scene_id': 's1'}]})
        make_good(self.root)
        self.base = self.root / '03_visuals'
        self.thumb = self.base / 'thumbnails/main.jpg'
        self.scene = self.base / 'images/s1.png'

    def change_manifest(self, change):
        path = self.base / 'asset_manifest.json'
        data = json.loads(path.read_text())
        change(data)
        _write_json(path, data)

    def platform(self, platform):
        brief = {'platform': platform, 'target_duration': 8}
        if platform == 'reels':
            brief['visual_promise'] = 'Doorway silhouette showing memory reset cue'
            _write_json(self.root / '01_brief/seo_package.json', {
                'platform': 'reels', 'caption': 'Doorway cross karte hi dimaag blank kyun?',
                'hashtags': ['#Memory', '#BrainScience'],
            })
        else:
            _write_json(self.root / '01_brief/seo_package.json', {
                'platform': platform, 'title': 'Doorway memory puzzle',
                'description': '00:00 Intro\n00:04 Payoff', 'tags': ['memory'],
            })
        _write_json(self.root / '01_brief/brief.json', brief)

    def rows(self):
        return visual_check.check(self.root)[0]

    def assert_failure(self, check_id):
        rows = {r['id']: r for r in self.rows()}
        self.assertIn(check_id, rows)
        self.assertFalse(rows[check_id]['passed'], rows[check_id])

    def assert_pass(self):
        failures = [r for r in self.rows() if not r['passed']]
        self.assertEqual([], failures)

    def test_valid_thumbnail_under_2mb(self):
        self.assertLess(self.thumb.stat().st_size, 2_000_000)
        self.assert_pass()
        checks, context = visual_check.check(self.root)
        self.assertIn('brief', context)
        self.assertEqual(1280, context['metrics']['thumbnails']['1']['width'])
        self.assertEqual('s1', context['scenes'][0]['scene_id'])
        self.assertTrue(all(r['type'] == 'code' for r in checks))

    def test_wrong_thumbnail_resolution(self):
        _signal((1920, 1080)).save(self.thumb)
        self.assert_failure('VIS_THUMBNAIL_1_DIMENSIONS')

    def test_over_2mb_thumbnail(self):
        self.thumb.write_bytes(self.thumb.read_bytes() + b'\0' * 2_000_000)
        self.assert_failure('VIS_THUMBNAIL_1_BYTES')

    def test_exactly_2mb_thumbnail_fails(self):
        data = self.thumb.read_bytes()
        self.thumb.write_bytes(data + b'\0' * (2_000_000 - len(data)))
        self.assert_failure('VIS_THUMBNAIL_1_BYTES')

    def test_just_below_2mb_thumbnail_passes(self):
        data = self.thumb.read_bytes()
        self.thumb.write_bytes(data + b'\0' * (1_999_999 - len(data)))
        self.assert_pass()

    def test_solid_color_scene(self):
        Image.new('RGB', (1080, 1920), 'red').save(self.scene)
        self.assert_failure('VIS_SCENE_1_LOW_CONTRAST')

    def test_solid_color_thumbnail(self):
        Image.new('RGB', (1280, 720), 'white').save(self.thumb)
        self.assert_failure('VIS_THUMBNAIL_1_LOW_CONTRAST')

    def test_near_black_nonsolid_scene(self):
        image = Image.new('RGB', (1080, 1920), (0, 0, 0))
        ImageDraw.Draw(image).rectangle((0, 0, 1079, 959), fill=(16, 16, 16))
        image.save(self.scene)
        self.assert_failure('VIS_SCENE_1_NONBLACK')

    def test_missing_scene_file(self):
        self.scene.unlink()
        self.assert_failure('VIS_SCENE_1_FILE')

    def test_missing_mapping(self):
        self.change_manifest(lambda m: m.update(scenes=[]))
        self.assert_failure('VIS_SCENE_1_MAPPING')

    def test_duplicate_mapping(self):
        self.change_manifest(lambda m: m['scenes'].append(dict(m['scenes'][0])))
        self.assert_failure('VIS_UNIQUE_SCENES')
        self.assert_failure('VIS_SCENE_1_MAPPING')

    def test_wrong_scene_resolution(self):
        _signal((1920, 1080)).save(self.scene)
        self.assert_failure('VIS_SCENE_1_DIMENSIONS')

    def test_corrupt_scene(self):
        self.scene.write_bytes(b'not an image')
        self.assert_failure('VIS_SCENE_1_DECODE')

    def test_corrupt_thumbnail(self):
        self.thumb.write_bytes(b'not an image')
        self.assert_failure('VIS_THUMBNAIL_1_DECODE')

    def test_truncated_thumbnail(self):
        data = self.thumb.read_bytes()
        self.thumb.write_bytes(data[:len(data) // 2])
        self.assert_failure('VIS_THUMBNAIL_1_DECODE')

    def test_thumbnail_text_six_words(self):
        self.change_manifest(lambda m: m['thumbnails'][0].update(text='one two three four five six'))
        self.assert_failure('VIS_THUMBNAIL_1_TEXT')

    def test_thumbnail_text_five_words(self):
        self.change_manifest(lambda m: m['thumbnails'][0].update(text='one two three four five'))
        self.assert_pass()

    def test_thumbnail_required_shorts(self):
        self.change_manifest(lambda m: m.update(thumbnails=[]))
        self.assert_failure('VIS_THUMBNAIL_REQUIRED')

    def test_thumbnail_required_long_form(self):
        self.platform('long_form')
        _signal((1920, 1080)).save(self.scene)
        self.change_manifest(lambda m: m.update(thumbnails=[]))
        self.assert_failure('VIS_THUMBNAIL_REQUIRED')

    def test_long_form_valid(self):
        self.platform('long_form')
        _signal((1920, 1080)).save(self.scene)
        self.assert_pass()

    def test_reels_covers_valid(self):
        self.platform('reels')
        _signal((1080, 1920)).save(self.base / 'thumbnails/cover_a.jpg', quality=90)
        _signal((1080, 1920)).transpose(Image.Transpose.FLIP_TOP_BOTTOM).save(self.base / 'thumbnails/cover_b.jpg', quality=90)
        def _to_reels(m):
            m.pop('thumbnails', None)
            m['reels_cover'] = [
                {'id': 'A', 'file': 'thumbnails/cover_a.jpg', 'text': 'Doorway wipes memory', 'direction': 'Portrait doorway hook', 'source': 'Studio cover A'},
                {'id': 'B', 'file': 'thumbnails/cover_b.jpg', 'text': 'Brain closes tab', 'direction': 'Portrait brain tab cue', 'source': 'Studio cover B'},
            ]
        self.change_manifest(_to_reels)
        self.assert_pass()

    def test_reels_no_cover_rejected(self):
        self.platform('reels')
        self.change_manifest(lambda m: (m.pop('thumbnails', None), m.pop('reels_cover', None)))
        self.assert_failure('VIS_REELS_COVER_REQUIRED')

    def test_cover_missing_variant_id_rejected(self):
        self.change_manifest(lambda m: m['thumbnails'][0].pop('id', None))
        self.assert_failure('VIS_THUMBNAIL_VARIANT_IDS')
        self.platform('reels')
        _signal((1080, 1920)).save(self.base / 'thumbnails/cover_a.jpg', quality=90)
        _signal((1080, 1920)).transpose(Image.Transpose.FLIP_TOP_BOTTOM).save(self.base / 'thumbnails/cover_b.jpg', quality=90)
        def _missing_rc_id(m):
            m.pop('thumbnails', None)
            m['reels_cover'] = [
                {'file': 'thumbnails/cover_a.jpg', 'text': 'Doorway wipes memory', 'direction': 'Portrait hook', 'source': 'Studio A'},
                {'id': 'B', 'file': 'thumbnails/cover_b.jpg', 'text': 'Brain closes tab', 'direction': 'Portrait cue', 'source': 'Studio B'},
            ]
        self.change_manifest(_missing_rc_id)
        self.assert_failure('VIS_REELS_COVER_VARIANT_IDS')

    def test_reels_missing_seo_and_title_bypass_rejected(self):
        self.platform('reels')
        (self.root / '01_brief/seo_package.json').unlink()
        self.assert_failure('VIS_SEO_PACKAGE')
        _write_json(self.root / '01_brief/seo_package.json', {'platform': 'reels', 'title': 'Title cannot bypass Reels SEO'})
        self.assert_failure('VIS_REELS_PROMISE_SEO')

    def test_identical_cover_pixels_rejected(self):
        _signal((1280, 720)).save(self.base / 'thumbnails/alt.jpg', quality=90)
        self.assert_failure('VIS_THUMBNAIL_DISTINCT')

    def test_reels_present_thumbnail_checked(self):
        self.platform('reels')
        _signal((1920, 1080)).save(self.thumb)
        self.assert_failure('VIS_THUMBNAIL_1_DIMENSIONS')

    def test_dense_duration_badge_safe_zone(self):
        image = _signal((1280, 720))
        draw = ImageDraw.Draw(image)
        for x in range(1024, 1280):
            draw.line((x, 612, x, 719), fill='white' if x % 2 else 'black')
        image.save(self.thumb, quality=100, subsampling=0)
        self.assert_failure('VIS_THUMBNAIL_1_SAFE_ZONE')

    def test_parent_traversal_refused(self):
        self.change_manifest(lambda m: m['scenes'][0].update(file='../01_brief/brief.json'))
        self.assert_failure('VIS_SCENE_1_FILE')

    def test_symlink_escape_refused(self):
        self.scene.unlink()
        self.scene.symlink_to(self.root / '01_brief/brief.json')
        self.assert_failure('VIS_SCENE_1_FILE')

    def test_invalid_manifest_shape(self):
        self.change_manifest(lambda m: m.update(scenes='bad', thumbnails='bad'))
        self.assert_failure('VIS_SCENE_SCHEMA')
        self.assert_failure('VIS_THUMBNAIL_SCHEMA')

    def test_invalid_configuration_fails_closed(self):
        _write_json(self.root / '01_brief/brief.json', {
            'platform': 'shorts', 'target_duration': 8,
            'visual_checks': {'safe_zone_width': 0},
        })
        self.assert_failure('VIS_CONFIG')

    def test_fixture_only_creates_visual_inputs(self):
        with tempfile.TemporaryDirectory() as directory:
            make_good(Path(directory))
            self.assertEqual(['03_visuals'], [p.name for p in Path(directory).iterdir()])


if __name__ == '__main__':
    unittest.main()
