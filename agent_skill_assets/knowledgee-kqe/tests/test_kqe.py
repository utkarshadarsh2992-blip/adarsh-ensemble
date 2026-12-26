"""Run from any directory: python3 tests/test_kqe.py -v. Fixtures use disposable folders."""
from pathlib import Path
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(BASE/'scripts'),str(BASE/'tests')]
from kqe_paths import save,load,report_path,url_rows,words
from checks import manager_check,script_check
from factcheck.extract_blind_claims import extract
from fixtures.blind_cases import BlindCases
from fixtures.rule_cases import RuleCases
from fixtures.visual_cases import VisualCases,make_good as images
from fixtures.video_cases import VideoCases,make_good as clip
from fixtures.phase2_cases import Phase2Cases
from fixtures.phase3_cases import Phase3Cases

ORIGINAL = ('Kamre se kitchen mein gaye… aur wahan khade hoke blank ho gaye ki aaye kyun the? '
            'Yeh weak memory nahi — tumhara brain file close kar raha hai!')
REWRITE = 'Kitchen mein aaye… par kya lene?'
GOOD = 'https://example.com/'
DEAD = 'https://example.com/does-not-exist-404'


def inputs(root,duration=8):
    save(root/'01_brief/brief.json',{'platform':'shorts','target_duration':duration})
    save(root/'01_brief/seo_package.json',{'title':'Kitchen mein kya lene aaye?', 'description':'A memory puzzle.', 'tags':['memory','Hinglish']})
    scene = {'scene_id':'s1','start':0,'end':duration,'voiceover':REWRITE,
             'on_screen_text':'Room cross = memory wipe?', 'visual_direction':'Camera through doorway','sfx_cue':'Creak',
             'animation_style_hint':'smooth dolly push through doorframe','psychology_trigger':'relatable_curiosity_gap'}
    save(root/'02_script/script.json',{
        'scenes':[scene],'claims':[],'no_factual_claims':True,
        'core_question_resolved':True,
        'share_psychology_test':{'who':'Students and busy adults','to_whom':'Friends who walk into rooms and forget why','why':'Relatable brain science explanation'},
    })
    save(root/'02_script/claims_blind.json',extract(root))
    _bsha = hashlib.sha256((root/'02_script/claims_blind.json').read_bytes()).hexdigest()
    save(root/'02_script/factcheck_report.json',{'claims':[], 'blind_payload_digest': _bsha})


class Integration(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='kqe-integration-')
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)/'doorway'
        inputs(self.root)
        self.script = self.root/'02_script/script.json'
        self.brief = self.root/'01_brief/brief.json'
        self.seo = self.root/'01_brief/seo_package.json'
        self.review = self.root/'02_script/factcheck_report.json'
        self.packet = self.root/'05_approval/approval_packet.md'

    def cli(self,*args,code=0,exe='kqe_engine.py',root=None):
        cmd = [sys.executable,'-B',str(BASE/'scripts'/exe),*args,'--video-dir',str(root or self.root)]
        output = subprocess.run(cmd,capture_output=True,text=True,timeout=180)
        self.assertEqual(output.returncode,code,output.stdout+output.stderr)
        return output.stdout

    def stage(self,stage,code=0,action='run'):
        self.cli(action,'--stage',stage,code=code)
        return load(report_path(self.root,stage))

    def test_doorway_pdf_25_and_rewrite(self):
        inputs(self.root,2.5)
        doc = load(self.script)
        for line,rate,ok in ((ORIGINAL,648,False),(REWRITE,144,True)):
            doc['scenes'][0]['voiceover'] = line
            save(self.script,doc)
            save(self.review,{'claims':[], 'blind_payload_digest': hashlib.sha256((self.root/'02_script/claims_blind.json').read_bytes()).hexdigest()})
            report = self.stage('script',code=0 if ok else 1)
            rows = {r['id']:r for r in report['checks']}
            self.assertEqual(rows['CHK_WPM_1']['measured'],rate)
            self.assertEqual(rows['CHK_WPM_1']['passed'],ok)
            self.assertEqual(rows['CHK_WORDS_1']['measured'],6 if ok else 27)

    def test_script_timeline_cues_generic_and_duration(self):
        doc = load(self.script)
        s = doc['scenes'][0]
        s.update(voiceover='HEY, Guys! suno',on_screen_text='one two three four five six seven eight',sfx_cue='',visual_direction='  ')
        doc['scenes'].append({**s,'start':7,'end':12})
        save(self.script,doc)
        rows,_ = script_check.check(self.root)
        failed = {r['id'] for r in rows if not r['passed']}
        self.assertTrue({'CHK_TIMELINE_2','CHK_OPENING','CHK_SCREEN_1','CHK_SCRIPT_DURATION','CHK_SCENE_ID_2','CHK_VISUAL_DIRECTION_1'}<=failed)
        save(self.brief,{'platform':'shorts','target_duration':10,'tolerance':0.2,'banned_openings':['nope']})
        rows,_ = script_check.check(self.root)
        self.assertTrue(all(r['passed'] for r in rows if r['id'] in ('CHK_SCRIPT_DURATION','CHK_OPENING')))

    @unittest.skipIf(os.environ.get('KQE_OFFLINE')=='1','live HTTP disabled explicitly')
    def test_live_404_and_reachable_source(self):
        save(self.root/'02_script/research_notes.json',{'claims':[],'sources':[DEAD,GOOD]})
        rows,_ = script_check.check(self.root)
        self.assertEqual([(r['passed'],r['measured']) for r in rows if r['id'].startswith('CHK_SOURCE')],[(False,404),(True,200)])

    def test_url_policy(self):
        with patch('kqe_paths.http_status',side_effect=[403,500,'timed out',404,200]):
            rows = url_rows([GOOD]*5,'F')
        self.assertEqual([r['passed'] for r in rows],[True,False,False,False,True])
        self.assertIn('WARNING',rows[0]['message'])
        for url in ('file:///etc/passwd','http://127.0.0.1/'):
            self.assertFalse(url_rows([url],'F')[0]['passed'])

    def test_blind_missing_and_leaked(self):
        self.review.unlink()
        (self.review.parent/'claims_blind.json').unlink()
        out = self.cli('run','--stage','factcheck',code=4)
        self.assertIn('VERIFIED',out)
        self.assertTrue((self.review.parent/'claims_blind.json').is_file())
        for key in ('reasoning','notes','sources'):
            save(self.review.parent/'claims_blind.json',{'claims':[],key:'private'})
            save(self.review,{'claims':[], 'blind_payload_digest': hashlib.sha256((self.root/'02_script/claims_blind.json').read_bytes()).hexdigest()})
            from factcheck.validate_factcheck import check
            self.assertFalse(check(self.root)[0]['passed'])

    def test_unverified_even_with_reachable_evidence(self):
        from contextlib import redirect_stdout
        from io import StringIO
        import kqe_engine
        s = load(self.script)
        s.pop('no_factual_claims')
        s['claims']=[{'claim_id':'c1','scene_id':'s1','claim_type':'scientific','claim_text':'Changing rooms can affect recall.','reasoning':'private author notes'}]
        save(self.script,s)
        out = self.cli(exe='factcheck/extract_blind_claims.py')
        self.assertNotIn('private',out)
        for verdict in ['UNVERIFIED','VERIFIED']:
            save(self.review,{'claims':[dict(claim_id='c1',verdict=verdict,evidence_urls=[GOOD],correction_suggestion='',note='test') ], 'blind_payload_digest': hashlib.sha256((self.root/'02_script/claims_blind.json').read_bytes()).hexdigest()})
            with patch('kqe_paths.http_status',return_value=200),redirect_stdout(StringIO()):
                rc = kqe_engine.run(self.root,'script')
            self.assertEqual(rc, int(verdict!='VERIFIED'))
            failed = load(report_path(self.root,'script'))['failed_checks']
            self.assertEqual([r['id'] for r in failed],[] if rc==0 else ['FACT_VERDICT_c1'])

    def test_manager_platform_chapters_and_lengths(self):
        doc = load(self.seo)
        save(self.brief,{'platform':'long_form','target_duration':600})
        for valid,description in [(False,'title'),(False,'00:01 Intro'),(False,'00:00 Intro\n00:90 Invalid'),(False,'00:00 Intro\n00:00 Again'),(True,'00:00 Intro\n01:00 Next\n00:02:00 Last')]:
            save(self.seo,{**doc,'description':description})
            rows,_ = manager_check.check(self.root)
            self.assertEqual(all(r['passed'] for r in rows),valid)
        save(self.seo,{**doc,'title':'a'*101,'tags':['t'*501]})
        rows,_ = manager_check.check(self.root)
        self.assertTrue({'CHK_TAGS','CHK_TITLE_LENGTH'}<={r['id'] for r in rows if not r['passed']})
        save(self.brief,{'platform':'reels','target_duration':10})
        self.assertFalse(all(r['passed'] for r in manager_check.check(self.root)[0]))
        save(self.seo,{'caption':'Kitchen?','hashtags':['#memory']})
        self.assertTrue(all(r['passed'] for r in manager_check.check(self.root)[0]))

    def test_two_fixes_no_reset_after_pass_no_third(self):
        good = load(self.seo)
        save(self.seo,{**good,'title':'x'*101})
        self.assertEqual(self.stage('manager',1)['attempt'],0)
        save(self.seo,good)
        self.assertEqual(self.stage('manager',0,'retry')['attempt'],1)
        save(self.seo,{**good,'title':'x'*102})
        self.assertEqual(self.stage('manager',1)['attempt'],1)
        stopped = self.stage('manager',2,'retry')
        self.assertEqual((stopped['attempt'],stopped['status']),(2,'ESCALATED_FLAG'))
        self.assertEqual(stopped['failed_checks'][0]['measured'],102)
        self.assertIn('100',stopped['failed_checks'][0]['threshold'])
        save(self.seo,good)
        self.assertEqual(self.stage('manager',2,'retry'),stopped)
        self.assertEqual(self.stage('manager',2),stopped)
        self.cli('approval','--user-approved','Approved',code=1)
        self.assertIn('ESCALATED_FLAG',self.packet.read_text())

    def test_no_bypass_via_changed_run(self):
        for n,expected in [(101,1),(102,1),(103,2)]:
            save(self.seo,{'title':'x'*n,'description':'desc','tags':[]})
            self.assertEqual(self.stage('manager',expected)['attempt'],n-101)

    def test_mistake_becomes_custom_in_next_video(self):
        self.cli('mistake','--add','--stage','script','--title','hook > 7 words','--category','timing','--description','Too dense','--target_agent','2','--enforce','code')
        other = self.root.parent/'future'
        inputs(other)
        script = load(other/'02_script/script.json')
        script['scenes'][0]['voiceover']='one two three four five six seven eight nine'
        save(other/'02_script/script.json',script)
        save(other/'02_script/factcheck_report.json',{'claims':[], 'blind_payload_digest': hashlib.sha256((other/'02_script/claims_blind.json').read_bytes()).hexdigest()})
        self.cli('run','--stage','script',root=other,code=1)
        failed = load(report_path(other,'script'))['failed_checks']
        self.assertEqual([(r['type'],r['rule_origin'],r['measured']) for r in failed],[('custom_rule','custom',9)])

    def test_reviewer_item_cli_and_stale_signoff(self):
        import re
        self.cli('mistake','--add','--stage','script','--title','Payoff felt vague',
                 '--category','retention','--description','Ensure question answered',
                 '--target_agent','2','--enforce','reviewer')
        stdout = self.cli('run','--stage','script',code=1)
        self.assertIn('UNADDRESSED',stdout)
        review = {key:re.search(key+r'=([A-Za-z0-9_]+)',stdout)[1]
                  for key in ('rule_id','input_digest','rule_digest')}
        review.update(stage='script',approved=True,reviewer='Fixture reviewer',note='Test only')
        save(self.root/'shared/custom_rule_reviews.json',{'reviews':[review]})
        self.stage('script',0,'retry')
        save(self.seo,{**load(self.seo),'title':'New title'})
        stale = self.stage('script',1)
        self.assertEqual(stale['failed_checks'][0]['measured'],'UNADDRESSED')

    def test_missing_retry_state_never_resets(self):
        save(self.seo,{})
        self.stage('manager',1)
        self.stage('manager',1,'retry')
        (self.root/'shared/kqe_state.json').unlink()
        self.cli('run','--stage','manager',code=3)
        self.assertEqual(load(report_path(self.root,'manager'))['attempt'],1)

    def test_gate_cli_full_workflow_and_stale_inputs(self):
        self.cli('approval',code=1)
        self.assertIn('BLOCKED',self.packet.read_text())
        images(self.root)
        clip(self.root)
        for stage in ('factcheck','script','visual','video'):
            self.stage(stage)
        good = load(self.seo)
        save(self.seo,{})
        self.stage('manager',1)
        self.cli('approval','--user-approved','Approved',code=1)
        self.assertIn('manager: FAIL',self.packet.read_text())
        save(self.seo,good)
        self.stage('manager',0,'retry')
        self.cli('approval','--user-approved','I approve this packet',code=4)
        self.cli('approval',code=4)
        self.assertIn('AWAITING_USER_APPROVAL',self.packet.read_text())
        self.assertIn('CHK_VIDEO_LOUDNESS',self.packet.read_text())
        self.cli('approval','--user-approved','not approved',code=4)
        self.cli('--user-approved','I approve this packet',exe='approval/approval_gate.py')
        self.assertIn('Status: APPROVED',self.packet.read_text())
        save(self.seo,{**good,'title':'different'})
        self.cli('approval','--user-approved','Approved',code=1)
        self.assertIn('input changed',self.packet.read_text())
        save(self.seo,good)
        altered = load(report_path(self.root,'video'))
        altered['checks'][0]['measured']='manually edited'
        save(report_path(self.root,'video'),altered)
        self.cli('approval',code=1)
        self.assertIn('BLOCKED',self.packet.read_text())




class Phase1ParityAndW03Tests(unittest.TestCase):
    """Phase 1 regression tests: W03 psychology/craft gates, Step 2 migration, and Step 3 Reels/Shorts/Long-Form parity."""

    WORK_ROOT = BASE.parent
    MGR_CLI = WORK_ROOT / 'knowledgee-channel-manager/scripts/kqe_manager_check.py'
    WRITER_CLI = WORK_ROOT / 'knowledgee-script-writer/scripts/kqe_script_check.py'
    EXTRACT_CLI = WORK_ROOT / 'knowledgee-script-writer/scripts/extract_blind_claims.py'
    VIS_CLI = WORK_ROOT / 'knowledgee-visual-thumbnail/scripts/kqe_visual_check.py'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='kqe-phase1-')
        self.addCleanup(tmp.cleanup)
        self.channel = Path(tmp.name)
        self.root = self.channel / 'episode_01'
        inputs(self.root)

    def _run_cmd(self, cmd, expected=None):
        env = {**os.environ, 'KQE_ROOT': str(BASE), 'KQE_OFFLINE': '1'}
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)
        if expected is not None:
            self.assertEqual(p.returncode, expected, p.stdout + p.stderr)
        return p

    def test_w03_missing_psychology_craft_fields_fail_shared_and_local(self):
        """W03: Missing any deterministic psychology/craft field MUST fail in BOTH shared and local modes."""
        cases = [
            ('duplicate_3layer_hook', lambda d: d['scenes'][0].update(on_screen_text=d['scenes'][0]['voiceover']), 'CHK_HOOK_3LAYER'),
            ('missing_core_question_resolved', lambda d: d.pop('core_question_resolved', None), 'CHK_CORE_QUESTION_RESOLVED'),
            ('missing_share_psychology_test', lambda d: d.pop('share_psychology_test', None), 'CHK_SHARE_PSYCHOLOGY_TEST'),
            ('missing_animation_hint', lambda d: d['scenes'][0].pop('animation_style_hint', None), 'CHK_ANIMATION_HINT_1'),
            ('engagement_bait', lambda d: d['scenes'][0].update(voiceover='Kitchen mein aaye? Like share subscribe kar do!'), 'CHK_ENGAGEMENT_BAIT'),
            ('alias_conflict_vo', lambda d: d['scenes'][0].update(vo_text='Different line'), 'CHK_ALIAS_CONFLICT_1'),
            ('inline_scene_claim_dict', lambda d: d['scenes'][0].update(claims=[{'claim_id': 'c1', 'claim_text': 'Inline'}]), 'CHK_SCENE_CLAIMS_REF_1'),
        ]
        for label, mutator, expected_check in cases:
            with self.subTest(case=label):
                v_shared = self.channel / f'sh_{label}'
                v_local = self.channel / f'lo_{label}'
                for v in (v_shared, v_local):
                    inputs(v)
                    doc = load(v / '02_script/script.json')
                    mutator(doc)
                    save(v / '02_script/script.json', doc)
                # Shared mode
                self._run_cmd([sys.executable, '-B', str(BASE / 'scripts/kqe_engine.py'),
                               'run', '--stage', 'script', '--video-dir', str(v_shared)], expected=1)
                rep_s = load(report_path(v_shared, 'script'))
                failed_s = {c['id'] for c in rep_s['failed_checks']}
                self.assertIn(expected_check, failed_s, rep_s)
                # Local adapter mode
                self._run_cmd([sys.executable, '-B', str(self.WRITER_CLI),
                               '--video-dir', str(v_local), '--skip-http'], expected=1)
                rep_l = load(report_path(v_local, 'script'))
                failed_l = {c['id'] for c in rep_l['failed_checks']}
                self.assertIn(expected_check, failed_l, rep_l)
                self.assertEqual(rep_l['stage'], 'script')
                self.assertEqual(rep_l['schema_version'], '2.0')

    def test_step2_archival_migration_preserves_attempts_and_unknown_rules(self):
        """Step 2: Migrate legacy manager/writer/visual registries & reports without resetting attempts or skipping rules."""
        chan = self.channel / 'legacy_ws'
        vid = chan / 'ep_legacy'
        inputs(vid)
        # Legacy manager registry at channel/shared
        save(chan / 'shared/mistake_log.json', [
            {'id': 'M-001', 'rule_id': 'R-001', 'target_agent': 'agent2', 'summary': 'Old hook error', 'prevent': 'Never open with generic greeting', 'confirmed': True, 'category': 'production', 'format': 'all', 'evidence': 'ep0'}
        ])
        save(chan / 'shared/custom_checks.json', [
            {'id': 'R-001', 'mistake_id': 'M-001', 'target_agent': 'agent2', 'enforcement': 'code', 'operator': 'report_check', 'value': 'CHK_OPENING', 'instruction': 'Never open with generic greeting', 'format': 'all'}
        ])
        # Legacy visual rules at video/shared
        save(vid / 'shared/custom_checks.json', {
            'checks': [{'id': 'vis-no-crop', 'scope': 'visual', 'active': True, 'key': 'manual', 'value': 'Do not crop subject'}]
        })
        # Legacy standalone script report with attempt=1 FAIL (must NOT reset to 0!)
        save(vid / '02_script/kqe_script_report.json', {
            'agent': 'agent_2_knowledgee_script_writer',
            'attempt': 1,
            'status': 'FAIL',
            'checks': [{'check_id': 'S.WPM', 'status': 'FAIL', 'details': 'Too fast'}],
            'failing_checks': ['S.WPM'],
            'escalation_reason': '',
        })
        out = self._run_cmd([sys.executable, '-B', str(BASE / 'scripts/kqe_engine.py'),
                             'migrate', '--video-dir', str(vid)], expected=0)
        summary = json.loads(out.stdout)
        self.assertEqual(summary['status'], 'MIGRATED')
        self.assertGreaterEqual(summary['migrated_rules'], 2)
        self.assertIn('script', summary['migrated_reports'])
        # Archive created
        self.assertTrue(any((vid / 'shared/legacy_archive').rglob('*.json')))
        # State preserved attempt == 1 (never reset!)
        state = load(vid / 'shared/kqe_state.json')
        self.assertEqual(state['script']['attempt'], 1)
        self.assertEqual(state['script']['status'], 'FAIL')
        # Canonical rules synced to both channel and video shared/ and unknown rule preserved as reviewer
        chan_rules = load(chan / 'shared/custom_checks.json')['rules']
        vid_rules = load(vid / 'shared/custom_checks.json')['rules']
        self.assertEqual(chan_rules, vid_rules)
        r_ids = {r['rule_id']: r for r in chan_rules}
        self.assertIn('R-001', r_ids)
        self.assertIn('vis-no-crop', r_ids)
        self.assertEqual(r_ids['vis-no-crop']['enforce'], 'reviewer')

        # Verify CM-02 lossless manager_core.logs() view
        sys.path.insert(0, str(self.WORK_ROOT / 'knowledgee-channel-manager/scripts'))
        import manager_core
        m_view, r_view = manager_core.logs(chan / 'shared')
        by_rid = {r['id']: r for r in r_view}
        self.assertEqual(by_rid['R-001']['target_agent'], 'agent2')
        self.assertIn('generic greeting', by_rid['R-001']['instruction'])

    def test_step3_shared_vs_local_parity_reels_shorts_longform(self):
        """Step 3: End-to-end 01_brief -> 03_visuals parity across Reels (title-free), Shorts, and Long-Form."""
        from PIL import Image
        def grad(size, flip=False):
            im = Image.linear_gradient('L').resize(size).convert('RGB')
            return im.transpose(Image.Transpose.FLIP_TOP_BOTTOM) if flip else im

        configs = [
            ('reels', (1080, 1920), (1080, 1920), 10, True),
            ('shorts', (1080, 1920), (1280, 720), 10, False),
            ('long_form', (1920, 1080), (1280, 720), 10, False),
        ]
        for plat, scene_sz, cover_sz, dur, is_reels in configs:
            with self.subTest(platform=plat):
                v_sh = self.channel / f'par_sh_{plat}'
                v_lo = self.channel / f'par_lo_{plat}'
                for v in (v_sh, v_lo):
                    brief = {'platform': plat, 'target_duration': dur, 'tolerance': 0.1, 'pillar_id': 7,
                             'visual_promise': 'Visible airplane cabin window bleed hole'}
                    if is_reels:
                        seo = {'platform': 'reels', 'caption': 'Plane window mein chhota hole kyun hota hai?',
                               'hashtags': ['#Engineering', '#Science']}
                    elif plat == 'shorts':
                        seo = {'platform': 'shorts', 'title': 'Plane window hole secret',
                               'description': 'Why cabin windows have a tiny bleed hole.', 'tags': ['aviation', 'science']}
                    else:
                        seo = {'platform': 'long_form', 'title': 'Why Airplane Windows Have a Tiny Hole',
                               'description': '00:00 The hidden hole\n00:05 Cabin pressure math', 'tags': ['aviation', 'engineering']}
                    save(v / '01_brief/brief.json', brief)
                    save(v / '01_brief/seo_package.json', seo)
                    script = {
                        'platform': plat, 'pillar_id': 7,
                        'core_question_resolved': True,
                        'share_psychology_test': {'who': 'Frequent flyers', 'to_whom': 'Travel friends', 'why': 'Instant flight safety relief'},
                        'claims': [{'claim_id': 'c1', 'scene_id': 's1', 'claim_type': 'historical',
                                    'claim_text': 'Pressurized cabins use multi-pane acrylic windows with a bleed hole.'}],
                        'scenes': [{
                            'scene_id': 's1', 'start': 0, 'end': dur,
                            'voiceover': 'Plane ki window mein yeh chhota hole aapki jaan bachata hai.',
                            'on_screen_text': 'Tiny hole = cabin safety',
                            'visual_direction': 'Macro shot of airplane window bleed hole',
                            'sfx_cue': 'Cabin hum + soft click',
                            'animation_style_hint': 'zoom circle highlight on bleed hole',
                            'psychology_trigger': 'safety_curiosity_gap',
                            'claims': ['c1'],
                        }],
                    }
                    save(v / '02_script/script.json', script)
                    # Extract blind claims & verify historical -> factual normalization
                    self._run_cmd([sys.executable, '-B', str(self.EXTRACT_CLI), '--video-dir', str(v)], expected=0)
                    blind = load(v / '02_script/claims_blind.json')
                    self.assertEqual(blind['claims'][0]['claim_type'], 'factual')
                    # Switch to explicit fact-free opt-out for offline subprocess parity run
                    script['claims'] = []
                    script['no_factual_claims'] = True
                    script['scenes'][0]['claims'] = []
                    save(v / '02_script/script.json', script)
                    self._run_cmd([sys.executable, '-B', str(self.EXTRACT_CLI), '--video-dir', str(v)], expected=0)
                    save(v / '02_script/factcheck_report.json', {'claims': [], 'blind_payload_digest': hashlib.sha256((v / '02_script/claims_blind.json').read_bytes()).hexdigest()})
                    # Visuals: ordered scene_id, explicit opening_asset, non-placeholder provenance, 2 covers
                    (v / '03_visuals/images').mkdir(parents=True, exist_ok=True)
                    (v / '03_visuals/thumbnails').mkdir(parents=True, exist_ok=True)
                    grad(scene_sz).save(v / '03_visuals/images/s1.png')
                    grad(cover_sz, False).save(v / '03_visuals/thumbnails/c1.jpg', quality=90)
                    grad(cover_sz, True).save(v / '03_visuals/thumbnails/c2.jpg', quality=90)
                    cover_items = [
                        {'id': 'A', 'path': 'thumbnails/c1.jpg', 'text': 'TINY HOLE SAVES YOU',
                         'promise': 'Bleed hole equalizes cabin pressure', 'direction': 'Window macro A', 'source': 'Studio render A'},
                        {'id': 'B', 'path': 'thumbnails/c2.jpg', 'text': 'CABIN SAFETY SECRET',
                         'promise': 'Three panes protect passengers', 'direction': 'Cross-section B', 'source': 'Studio diagram B'},
                    ]
                    manifest = {
                        'opening_asset': 'images/s1.png',
                        'scenes': [{
                            'scene_id': 's1', 'files': ['images/s1.png'],
                            'decision': 'generate', 'lookup': 'Checked stock archive; generated clean macro.',
                            'source': 'Original studio render (commercial rights).',
                            'handoff': 'Open on frame 1 showing bleed hole uncropped.',
                        }],
                        ('reels_cover' if is_reels else 'thumbnails'): cover_items,
                    }
                    save(v / '03_visuals/asset_manifest.json', manifest)

                # Shared core PASS across manager, script, visual
                for stg in ('manager', 'script', 'visual'):
                    self._run_cmd([sys.executable, '-B', str(BASE / 'scripts/kqe_engine.py'),
                                   'run', '--stage', stg, '--video-dir', str(v_sh)], expected=0)
                # Local adapters PASS (manager, script) & visual deterministic PASS (REVIEW_REQUIRED exit 4)
                self._run_cmd([sys.executable, '-B', str(self.MGR_CLI), '--video-dir', str(v_lo), '--skip-http'], expected=0)
                self._run_cmd([sys.executable, '-B', str(self.WRITER_CLI), '--video-dir', str(v_lo), '--skip-http'], expected=0)
                vp = self._run_cmd([sys.executable, '-B', str(self.VIS_CLI), '--project', str(v_lo)], expected=4)
                vrep = json.loads(vp.stdout)
                self.assertEqual(vrep['deterministic'], 'PASS')
                self.assertEqual(vrep['stage'], 'visual')
                self.assertEqual(vrep['schema_version'], '2.0')


class Phase1BRegressionTests(unittest.TestCase):
    """Phase-1B blocker regression tests (CM-01..04, W03, W06-07, V01, V03-04, V07, W10, E09)."""

    WORK_ROOT = BASE.parent
    MGR_CLI = WORK_ROOT / 'knowledgee-channel-manager/scripts/kqe_manager_check.py'
    MGR_LOG_CLI = WORK_ROOT / 'knowledgee-channel-manager/scripts/mistake_log_manager.py'
    PREP_CLI = WORK_ROOT / 'knowledgee-channel-manager/scripts/prepare_learning.py'
    PKT_CLI = WORK_ROOT / 'knowledgee-channel-manager/scripts/build_approval_packet.py'
    WRITER_CLI = WORK_ROOT / 'knowledgee-script-writer/scripts/kqe_script_check.py'
    WRITER_LOG_CLI = WORK_ROOT / 'knowledgee-script-writer/scripts/log_mistake.py'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='kqe-p1b-')
        self.addCleanup(tmp.cleanup)
        self.channel = Path(tmp.name)

    def _run_cmd(self, cmd, expected=None):
        env = {**os.environ, 'KQE_ROOT': str(BASE), 'KQE_OFFLINE': '1'}
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)
        if expected is not None:
            self.assertEqual(p.returncode, expected, p.stdout + p.stderr)
        return p

    def test_all_6_restored_w03_craft_checks_shared_and_local(self):
        """Blocker 2: All 6 regressed W03 craft checks fail in BOTH shared and local modes."""
        def two_scene_base(v):
            inputs(v, duration=10)
            doc = load(v / '02_script/script.json')
            doc['scenes'] = [
                {
                    'scene_id': 's1', 'start': 0, 'end': 4,
                    'voiceover': 'Kitchen mein aaye par kya lene?',
                    'on_screen_text': 'Room cross = wipe?',
                    'visual_direction': 'Doorway shot', 'sfx_cue': 'Creak',
                    'animation_style_hint': 'dolly push', 'psychology_trigger': 'curiosity_gap',
                },
                {
                    'scene_id': 's2', 'start': 4, 'end': 10,
                    'voiceover': 'Brain naya event boundary bana kar purana file close karta hai.',
                    'on_screen_text': 'Event boundary effect',
                    'visual_direction': 'Brain folder icon closing', 'sfx_cue': 'Soft click',
                    'animation_style_hint': 'folder slide shut', 'psychology_trigger': 'aha_payoff',
                },
            ]
            save(v / '02_script/script.json', doc)

        cases = [
            ('on_screen_welcome_back', lambda d: d['scenes'][0].update(on_screen_text='Welcome back to the show'), 'CHK_OPENING'),
            ('scene2_at_4s_hey_guys', lambda d: d['scenes'][1].update(voiceover='Hey guys see this clock working now'), 'CHK_OPENING'),
            ('vo_hello_friends', lambda d: d['scenes'][0].update(voiceover='Hello friends kitchen mein aaye?'), 'CHK_OPENING'),
            ('vo_namaste_dosto', lambda d: d['scenes'][0].update(voiceover='Namaste dosto kitchen mein aaye?'), 'CHK_OPENING'),
            ('vo_aaj_hum_jaanenge', lambda d: d['scenes'][0].update(voiceover='Aaj hum jaanenge memory reset kyun hota hai'), 'CHK_OPENING'),
            ('vo_welcome_our_channel', lambda d: d['scenes'][0].update(voiceover='Welcome to our channel today'), 'CHK_OPENING'),
            ('vo_subscribe_kar_lijiye', lambda d: d['scenes'][1].update(voiceover='Aur aise facts ke liye subscribe kar lijiye'), 'CHK_ENGAGEMENT_BAIT'),
            ('scene2_hook_role_8words', lambda d: d['scenes'][1].update(scene_role='hook', on_screen_text='one two three four five six seven eight'), 'CHK_SCREEN_2'),
            ('scene2_hook_framing_8words', lambda d: d['scenes'][1].update(is_hook_framing=True, on_screen_text='one two three four five six seven eight'), 'CHK_SCREEN_2'),
        ]
        for label, mutator, expected_id in cases:
            with self.subTest(case=label):
                v_sh = self.channel / f'w03_sh_{label}'
                v_lo = self.channel / f'w03_lo_{label}'
                for v in (v_sh, v_lo):
                    two_scene_base(v)
                    doc = load(v / '02_script/script.json')
                    mutator(doc)
                    save(v / '02_script/script.json', doc)
                self._run_cmd([sys.executable, '-B', str(BASE / 'scripts/kqe_engine.py'),
                               'run', '--stage', 'script', '--skip-http', '--video-dir', str(v_sh)], expected=1)
                rep_s = load(report_path(v_sh, 'script'))
                self.assertIn(expected_id, {c['id'] for c in rep_s['failed_checks']}, rep_s)
                # Structured metrics retained in canonical report
                self.assertIn('metrics', rep_s)
                self.assertEqual(len(rep_s['metrics']['beats']), 2)

                self._run_cmd([sys.executable, '-B', str(self.WRITER_CLI),
                               '--video-dir', str(v_lo), '--skip-http'], expected=1)
                rep_l = load(report_path(v_lo, 'script'))
                self.assertIn(expected_id, {c['id'] for c in rep_l['failed_checks']}, rep_l)
                self.assertIn('metrics', rep_l)

    def test_both_mistake_logger_delegates_cli(self):
        """Blocker 1: Both manager mistake_log_manager.py and writer log_mistake.py succeed end-to-end."""
        vid = self.channel / 'ep_mistakes'
        inputs(vid)
        # Manager delegate requires --confirm and forwards --add + --category + --format
        self._run_cmd([
            sys.executable, '-B', str(self.MGR_LOG_CLI),
            '--video-dir', str(vid), '--category', 'analytics', '--format', 'reels',
            '--target-agent', 'agent1', '--evidence', 'ep0 retention drop at 3s',
            '--issue', 'Title too vague for Reels hook', '--prevent', 'State concrete visual payoff in Reels promise',
            '--confirm',
        ], expected=0)
        # Writer delegate forwards --add + --category + --format
        self._run_cmd([
            sys.executable, '-B', str(self.WRITER_LOG_CLI),
            '--video-dir', str(vid), '--category', 'craft', '--format', 'shorts',
            '--mistake', 'Used generic intro greeting on scene 2',
            '--prevention', 'Keep first 5 seconds free of channel greetings',
            '--confirm',
        ], expected=0)
        mistakes = load(self.channel / 'shared/mistake_log.json')['mistakes']
        rules = load(self.channel / 'shared/custom_checks.json')['rules']
        self.assertEqual(len(mistakes), 2)
        self.assertEqual(len(rules), 2)
        self.assertEqual(mistakes[0]['category'], 'analytics')
        self.assertEqual(mistakes[0]['format'], 'reels')
        self.assertEqual(rules[0]['format'], 'reels')
        self.assertEqual(mistakes[1]['category'], 'craft')
        self.assertEqual(mistakes[1]['format'], 'shorts')
        self.assertEqual(rules[1]['format'], 'shorts')

    def test_populated_channel_learning_constraints_and_offline_url_gates(self):
        """Blocker 1 & 3: manager_check reads producer's learning_constraints key, enforces full gates & offline URL shape, and manager_core hides all-inactive mistakes."""
        ws = self.channel / 'pop_ws'
        vid = ws / 'gps-clock'
        vid.mkdir(parents=True)
        # Log an active manager mistake first
        self._run_cmd([
            sys.executable, '-B', str(self.MGR_LOG_CLI),
            '--video-dir', str(vid), '--category', 'production', '--format', 'long_form',
            '--target-agent', 'agent1', '--evidence', 'prior ep0',
            '--issue', 'Missing worked example in promise', '--prevent', 'Include concrete worked example in brief promise',
            '--confirm',
        ], expected=0)
        # Generate learning_context.json using actual producer prepare_learning.py
        self._run_cmd([
            sys.executable, '-B', str(self.PREP_CLI),
            str(vid), '--format', 'long_form', '--account-id', 'demo-youtube-id',
        ], expected=0)
        lc = load(vid / '01_brief/learning_context.json')
        self.assertTrue(lc['learning_constraints'])
        brief = load(self.WORK_ROOT / 'knowledgee-channel-manager/templates/brief.json')
        seo = load(self.WORK_ROOT / 'knowledgee-channel-manager/templates/seo_package.json')
        brief['learning_constraints'] = []  # deliberately omit required learning constraints
        brief['reference_links'] = ['not a URL']  # invalid URL must fail even with --skip-http
        save(vid / '01_brief/brief.json', brief)
        save(vid / '01_brief/seo_package.json', seo)
        # Must FAIL CHK_LEARNING_APPLIED and CHK_MANAGER_SOURCE_1 in local adapter with --skip-http
        self._run_cmd([sys.executable, '-B', str(self.MGR_CLI), '--video-dir', str(vid), '--skip-http'], expected=1)
        rep = load(report_path(vid, 'manager'))
        failed = {c['id'] for c in rep['failed_checks']}
        self.assertIn('CHK_LEARNING_APPLIED', failed, rep)
        self.assertIn('CHK_MANAGER_SOURCE_1', failed, rep)
        # Fix learning_constraints + reference_links -> must PASS on retry (and include reviewer signoff for active rule)
        brief['learning_constraints'] = list(lc['learning_constraints'])
        brief['reference_links'] = ['https://www.gps.gov/']
        save(vid / '01_brief/brief.json', brief)
        rows, _ = manager_check.check(vid, check_urls=False)
        self.assertEqual([], [r for r in rows if not r['passed']])

        # Blocker 3: Mark all rules inactive -> manager_core.logs() must NOT re-expose inactive mistakes
        rules_doc = load(ws / 'shared/custom_checks.json')
        for r in rules_doc['rules']:
            r['status'] = 'inactive'
        save(ws / 'shared/custom_checks.json', rules_doc)
        sys.path.insert(0, str(self.WORK_ROOT / 'knowledgee-channel-manager/scripts'))
        import manager_core
        m_view, r_view = manager_core.logs(ws / 'shared')
        self.assertEqual(m_view, [])
        self.assertEqual(r_view, [])

    def test_migration_fail_closed_and_lossless_scope(self):
        """Blocker 3: Reject malformed/conflicting inputs, support flat visual dict, preserve full all_text/max_wpm scope, never write REVIEW_REQUIRED to kqe_state."""
        from mistakes import migrate_registries
        # 1. Conflicting duplicate IDs rejected
        v1 = self.channel / 'mig_conflict/ep1'
        inputs(v1)
        save(v1.parent / 'shared/custom_checks.json', [
            {'id': 'R1', 'stage': 'script', 'title': 'A'},
            {'id': 'R1', 'stage': 'script', 'title': 'B'},
        ])
        with self.assertRaises(ValueError):
            migrate_registries.migrate(v1)

        # 2. Invalid status rejected
        v2 = self.channel / 'mig_status/ep1'
        inputs(v2)
        save(v2.parent / 'shared/custom_checks.json', {'rules': [{'rule_id': 'R1', 'stage': 'script', 'status': 'bogus'}]})
        with self.assertRaises(ValueError):
            migrate_registries.migrate(v2)

        # 3. Missing linked rule rejected
        v3 = self.channel / 'mig_missing_link/ep1'
        inputs(v3)
        save(v3.parent / 'shared/mistake_log.json', [{'id': 'M1', 'rule_id': 'R_ABSENT', 'stage': 'script', 'description': 'x'}])
        save(v3.parent / 'shared/custom_checks.json', [])
        with self.assertRaises(ValueError):
            migrate_registries.migrate(v3)

        # 4. Flat visual dict, non-narrowed all_text & max_wpm, and REVIEW_REQUIRED skipped from kqe_state
        v4 = self.channel / 'mig_good/ep1'
        inputs(v4, duration=10)
        save(v4.parent / 'shared/custom_checks.json', {
            'visual': {'max_words': 4},
            'rules': [
                {'id': 'R_BAN', 'stage': 'script', 'type': 'banned_phrase', 'target': 'all_text', 'phrase': 'secret_word'},
                {'id': 'R_WPM', 'stage': 'script', 'type': 'max_wpm', 'value': 120},
            ],
        })
        save(v4 / '03_visuals/kqe_visual_report.json', {
            'schema_version': '2.0', 'stage': 'visual', 'attempt': 0, 'max_attempts': 2,
            'status': 'REVIEW_REQUIRED', 'checks': [{'id': 'VIS_AUDIT_REVIEW', 'passed': False}],
            'failed_checks': [{'id': 'VIS_AUDIT_REVIEW', 'passed': False}],
        })
        res = migrate_registries.migrate(v4)
        self.assertIn('visual', res['pending_reports'])
        state_p = v4 / 'shared/kqe_state.json'
        state = load(state_p) if state_p.exists() else {}
        self.assertEqual(state['visual']['status'], 'PENDING_REVIEW')
        self.assertEqual(state['visual']['attempt'], 0)
        self.assertNotEqual(state['visual']['status'], 'REVIEW_REQUIRED')
        rules = {r['rule_id']: r for r in load(v4 / 'shared/custom_checks.json')['rules']}
        # Flat visual rule routed to stage='visual'
        vis_rules = [r for r in rules.values() if r['stage'] == 'visual']
        self.assertEqual(len(vis_rules), 1)
        self.assertEqual(vis_rules[0]['check']['field'], 'metrics.max_cover_text_words')
        # all_text and max_wpm NOT narrowed to scene 0 / hook_wpm
        self.assertEqual(rules['R_BAN']['check']['field'], 'all_text')
        self.assertEqual(rules['R_WPM']['check']['field'], 'metrics.max_beat_wpm')
        # Verify R_BAN catches phrase in scene 2 and R_WPM catches fast scene 2!
        doc = load(v4 / '02_script/script.json')
        doc['scenes'] = [
            {'scene_id': 's1', 'start': 0, 'end': 5, 'voiceover': 'Slow clean hook line.', 'on_screen_text': 'Clean hook',
             'visual_direction': 'Door', 'sfx_cue': 'Click', 'animation_style_hint': 'push', 'psychology_trigger': 'curiosity'},
            {'scene_id': 's2', 'start': 5, 'end': 10, 'voiceover': 'Now secret_word one two three four five six seven eight nine ten eleven twelve',
             'on_screen_text': 'Payoff', 'visual_direction': 'Room', 'sfx_cue': 'Whoosh', 'animation_style_hint': 'fade', 'psychology_trigger': 'payoff'},
        ]
        save(v4 / '02_script/script.json', doc)
        self._run_cmd([sys.executable, '-B', str(BASE / 'scripts/kqe_engine.py'),
                       'run', '--stage', 'script', '--skip-http', '--video-dir', str(v4)], expected=1)
        failed = {c['id'] for c in load(report_path(v4, 'script'))['failed_checks']}
        self.assertIn('R_BAN', failed)
        self.assertIn('R_WPM', failed)

    def test_reels_cover_packet_wiring_and_video_helper_envelope(self):
        """Blocker 4: approval_gate & build_approval_packet wire reels_cover; video helper envelope exports passing custom checks and never fakes completed video PASS."""
        from approval import approval_gate
        v = self.channel / 'reels_pkt'
        inputs(v)
        save(v / '01_brief/brief.json', {'platform': 'reels', 'target_duration': 8, 'visual_promise': 'Doorway reset'})
        save(v / '01_brief/seo_package.json', {'platform': 'reels', 'caption': 'Doorway wipe?', 'hashtags': ['#Brain']})
        (v / '03_visuals/thumbnails').mkdir(parents=True, exist_ok=True)
        save(v / '03_visuals/asset_manifest.json', {
            'opening_asset': 'images/s1.png',
            'scenes': [{'scene_id': 's1', 'file': 'images/s1.png'}],
            'reels_cover': [{'id': 'A', 'file': 'thumbnails/cover_a.jpg', 'text': 'DOORWAY WIPE'}],
        })
        body, _ = approval_gate.build(v)
        self.assertIn('Reels Cover (A)', body)
        self.assertIn('thumbnails/cover_a.jpg', body)

        # Video helper envelope test
        sys.path.insert(0, str(self.WORK_ROOT / 'reels-video-editor/scripts'))
        import kqe_video_check as kvc
        rep = kvc.new_report(0)
        rep['custom_checks'].append({'id': 'require30', 'scope': 'video', 'metric': 'fps', 'op': '>=', 'value': 30, 'actual': 30.0, 'passed': True})
        rc = kvc.finish(rep)
        self.assertEqual(rc, 0)
        self.assertNotEqual(rep['stage'], 'video')
        self.assertFalse(rep['production_review_complete'])
        by_id = {c['id']: c for c in rep['checks']}
        self.assertIn('require30', by_id)
        self.assertTrue(by_id['require30']['passed'])
        self.assertEqual(by_id['require30']['rule_origin'], 'custom')

    def test_p0_1_audit_py_live_valid_csv_and_atomic_staging(self):
        """P0-1: audit.py succeeds on a valid inventory CSV, stages atomically, and rejects pre-existing --out."""
        audit_cli = self.WORK_ROOT / 'knowledgee-channel-manager/scripts/audit.py'
        ws = self.channel / 'audit_p0_1'
        ws.mkdir(parents=True)
        inv = ws / 'inventory.csv'
        inv.write_text(
            'platform,account_id,video_id,format,title,published_at,duration_sec,creative_id,topic,url\n'
            'youtube,acct-1,vid-1,short,Window Hole,2026-01-01T00:00:00Z,30,cr-1,aviation,https://youtu.be/vid-1\n',
            encoding='utf-8',
        )
        out_dir = ws / 'out_run1'
        proc = self._run_cmd([sys.executable, '-B', str(audit_cli), str(inv), '--out', str(out_dir)], expected=0)
        self.assertEqual(json.loads(proc.stdout)['inventory'], 1)
        for fname in ('audit.json', 'coverage.csv', 'scorecards.csv', 'review_queue.csv', 'working-review.md', '.audit_complete.json'):
            self.assertTrue((out_dir / fname).is_file(), f'missing {fname}')
        self.assertEqual(list(ws.glob('.staging-*')), [])
        # Reusing an existing --out directory must fail closed
        self._run_cmd([sys.executable, '-B', str(audit_cli), str(inv), '--out', str(out_dir)], expected=1)

    def test_p0_2_cross_package_mistake_journal_replay(self):
        """P0-2: manager_core.replay_mistake_journal() replays central custom_rule_executor list-format journals and legacy dict journals."""
        sys.path.insert(0, str(self.WORK_ROOT / 'knowledgee-channel-manager/scripts'))
        import manager_core
        sh = self.channel / 'journal_p0_2/shared'
        sh.mkdir(parents=True)
        m_rec = {
            'mistake_id': 'MST_J1', 'stage': 'manager', 'title': 'Hook too vague',
            'category': 'analytics', 'description': '3s drop', 'target_agent': 'agent1',
            'enforce': 'reviewer', 'rule_id': 'CUSTOM_J1', 'format': 'reels', 'status': 'active',
        }
        r_rec = {
            'rule_id': 'CUSTOM_J1', 'mistake_id': 'MST_J1', 'stage': 'manager', 'title': 'Hook too vague',
            'format': 'reels', 'enforce': 'reviewer', 'check': {'kind': 'reviewer_checklist', 'message': 'Tighten hook'}, 'status': 'active',
        }
        # Exact payload written by custom_rule_executor._commit()
        save(sh / '.mistakes_transaction.json', {'mistakes': [m_rec], 'rules': [r_rec]})
        m_view, r_view = manager_core.logs(sh)
        self.assertFalse((sh / '.mistakes_transaction.json').exists())
        self.assertEqual(len(m_view), 1)
        self.assertEqual(len(r_view), 1)
        self.assertEqual(load(sh / 'mistake_log.json'), {'mistakes': [m_rec]})
        self.assertEqual(load(sh / 'custom_checks.json'), {'rules': [r_rec]})
        # Legacy dict-wrapped journal remains supported
        save(sh / '.mistakes_transaction.json', {'mistakes': {'mistakes': [m_rec]}, 'rules': {'rules': [r_rec]}})
        self.assertTrue(manager_core.replay_mistake_journal(sh))
        self.assertFalse((sh / '.mistakes_transaction.json').exists())
        # Corrupt journal still fails closed
        save(sh / '.mistakes_transaction.json', {'mistakes': 'bad', 'rules': 123})
        with self.assertRaises(ValueError):
            manager_core.replay_mistake_journal(sh)

    def test_p0_3_clean_reels_technical_only_never_promoted_by_migrate(self):
        """P0-3: migrate_registries NEVER promotes standalone technical-only video reports (clean_reels) into canonical video: PASS."""
        from mistakes import migrate_registries
        for stg_tag in ('technical', 'encoded', 'mix'):
            v = self.channel / f'mig_tech_{stg_tag}/ep1'
            inputs(v)
            save(v / '04_edit/kqe_video_report.json', {
                'schema': 'reels-video-editor/kqe-v3',
                'schema_version': '2.0',
                'stage': stg_tag,
                'mode': 'standalone_technical_only',
                'attempt': 0,
                'max_attempts': 2,
                'status': 'PASS',
                'production_review_complete': False,
                'next': 'REVIEW_REQUIRED',
                'checks': [{'id': 'CHK_VIDEO_TECHNICAL', 'passed': True}],
                'failed_checks': [],
            })
            res = migrate_registries.migrate(v)
            self.assertIn('video', res['pending_reports'])
            self.assertNotIn('video', res['migrated_reports'])
            self.assertFalse((v / '04_edit/kqe_video_report.json').exists())
            self.assertTrue((v / '04_edit/kqe_video_report.pending_review.json').exists())
            state = load(v / 'shared/kqe_state.json')
            self.assertEqual(state['video']['status'], 'PENDING_REVIEW')
            self.assertEqual(state['video']['attempt'], 0)

    def test_p1_4_n1_pending_review_attempt_preserved_across_migration(self):
        """P1-4 (N1): Migrating a REVIEW_REQUIRED report preserves its attempt count in kqe_state.json and retry_controller."""
        from mistakes import migrate_registries
        import retry_controller as rc
        v = self.channel / 'mig_n1/ep1'
        inputs(v)
        save(v / '03_visuals/kqe_visual_report.json', {
            'schema_version': '2.0', 'stage': 'visual', 'attempt': 1, 'max_attempts': 2,
            'status': 'REVIEW_REQUIRED',
            'checks': [{'id': 'VIS_AUDIT_REVIEW', 'passed': False}],
            'failed_checks': [{'id': 'VIS_AUDIT_REVIEW', 'passed': False}],
        })
        migrate_registries.migrate(v)
        state = rc.ledger(v)
        self.assertEqual(state['visual']['status'], 'PENDING_REVIEW')
        self.assertEqual(state['visual']['attempt'], 1)
        prev = rc.previous(v, 'visual', state)
        self.assertEqual(rc.start(prev, False, 'new-sig'), 1)

    def test_p1_5_n2_idempotent_second_migration_with_legacy_mistakes_json(self):
        """P1-5 (N2): Migrating legacy mistakes.json retires it after commit so a second migration exits cleanly."""
        from mistakes import migrate_registries
        v = self.channel / 'mig_n2/ep1'
        inputs(v)
        save(v.parent / 'shared/mistakes.json', [
            {'id': 'M-OLD-1', 'stage': 'script', 'description': 'Old hook issue', 'prevention': 'Tighten hook', 'rule_id': 'R-OLD-1'},
        ])
        save(v.parent / 'shared/custom_checks.json', [
            {'id': 'R-OLD-1', 'mistake_id': 'M-OLD-1', 'stage': 'script', 'title': 'Tighten hook', 'enforce': 'reviewer'},
        ])
        res1 = migrate_registries.migrate(v)
        self.assertEqual(res1['migrated_mistakes'], 1)
        self.assertFalse((v.parent / 'shared/mistakes.json').exists())
        res2 = migrate_registries.migrate(v)
        self.assertEqual(res2['migrated_mistakes'], 1)
        self.assertEqual(res2['migrated_rules'], 1)

    def test_p1_6_n3_central_array_duplicate_ids_and_category_fidelity(self):
        """P1-6 (N3): Both manager_core and manager_check reject duplicate central IDs and preserve non-production categories."""
        sys.path.insert(0, str(self.WORK_ROOT / 'knowledgee-channel-manager/scripts'))
        import manager_core
        sh_ok = self.channel / 'n3_ok/shared'
        sh_ok.mkdir(parents=True)
        save(sh_ok / 'mistake_log.json', {'mistakes': [
            {'mistake_id': 'M1', 'rule_id': 'R1', 'stage': 'script', 'category': 'craft', 'description': 'd1', 'status': 'active'},
            {'mistake_id': 'M2', 'rule_id': 'R2', 'stage': 'script', 'category': 'timing', 'description': 'd2', 'status': 'active'},
        ]})
        save(sh_ok / 'custom_checks.json', {'rules': [
            {'rule_id': 'R1', 'mistake_id': 'M1', 'stage': 'script', 'enforce': 'reviewer', 'status': 'active', 'check': {'message': 'p1'}},
            {'rule_id': 'R2', 'mistake_id': 'M2', 'stage': 'script', 'enforce': 'reviewer', 'status': 'active', 'check': {'message': 'p2'}},
        ]})
        mc_m, _ = manager_core.logs(sh_ok)
        chk_m, _ = manager_check._load_channel_logs(sh_ok)
        self.assertEqual([x['category'] for x in mc_m], ['craft', 'timing'])
        self.assertEqual([x['category'] for x in chk_m], ['craft', 'timing'])

        sh_dup_m = self.channel / 'n3_dup_m/shared'
        sh_dup_m.mkdir(parents=True)
        save(sh_dup_m / 'mistake_log.json', {'mistakes': [
            {'mistake_id': 'M1', 'rule_id': 'R1', 'stage': 'script', 'category': 'craft', 'status': 'active'},
            {'mistake_id': 'M1', 'rule_id': 'R1', 'stage': 'script', 'category': 'timing', 'status': 'active'},
        ]})
        save(sh_dup_m / 'custom_checks.json', {'rules': [
            {'rule_id': 'R1', 'mistake_id': 'M1', 'stage': 'script', 'enforce': 'reviewer', 'status': 'active'},
        ]})
        with self.assertRaises(ValueError):
            manager_core.logs(sh_dup_m)
        with self.assertRaises(ValueError):
            manager_check._load_channel_logs(sh_dup_m)

        sh_dup_r = self.channel / 'n3_dup_r/shared'
        sh_dup_r.mkdir(parents=True)
        save(sh_dup_r / 'mistake_log.json', {'mistakes': [
            {'mistake_id': 'M1', 'rule_id': 'R1', 'stage': 'script', 'category': 'craft', 'status': 'active'},
        ]})
        save(sh_dup_r / 'custom_checks.json', {'rules': [
            {'rule_id': 'R1', 'mistake_id': 'M1', 'stage': 'script', 'enforce': 'reviewer', 'status': 'active'},
            {'rule_id': 'R1', 'mistake_id': 'M1', 'stage': 'script', 'enforce': 'reviewer', 'status': 'active'},
        ]})
        with self.assertRaises(ValueError):
            manager_core.logs(sh_dup_r)
        with self.assertRaises(ValueError):
            manager_check._load_channel_logs(sh_dup_r)

    def test_p1_7_n4_writer_log_mistake_confirm_and_target_agent(self):
        """P1-7 (N4): log_mistake.py enforces --confirm and validates --target-agent; mistake_logger rejects invalid target_agent."""
        from mistakes import mistake_logger
        v = self.channel / 'n4_ep'
        inputs(v)
        # Missing --confirm must fail without writing
        self._run_cmd([
            sys.executable, '-B', str(self.WRITER_LOG_CLI),
            '--video-dir', str(v), '--category', 'craft', '--format', 'reels',
            '--target-agent', 'script_writer', '--mistake', 'Bad hook', '--prevention', 'Fix hook',
        ], expected=3)
        self.assertFalse((self.channel / 'shared/mistake_log.json').exists())
        # Invalid --target-agent must fail without writing
        proc = subprocess.run([
            sys.executable, '-B', str(self.WRITER_LOG_CLI),
            '--video-dir', str(v), '--category', 'craft', '--format', 'reels',
            '--target-agent', 'bogus_agent_999', '--mistake', 'Bad hook', '--prevention', 'Fix hook', '--confirm',
        ], capture_output=True, text=True)
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse((self.channel / 'shared/mistake_log.json').exists())
        # Central mistake_logger.add also rejects invalid target_agent
        with self.assertRaises(ValueError):
            mistake_logger.add(v, stage='script', title='Fix hook', category='craft',
                               description='Bad hook', target_agent='bogus_agent_999', enforce='reviewer')
        # Valid canonical target-agent + --confirm succeeds
        self._run_cmd([
            sys.executable, '-B', str(self.WRITER_LOG_CLI),
            '--video-dir', str(v), '--category', 'craft', '--format', 'reels',
            '--target-agent', 'script_writer', '--mistake', 'Bad hook', '--prevention', 'Fix hook', '--confirm',
        ], expected=0)
        logged = load(self.channel / 'shared/mistake_log.json')['mistakes']
        self.assertEqual(len(logged), 1)
        self.assertEqual(logged[0]['target_agent'], 'script_writer')

    def test_p1_9_n6_badge_clutter_parity_and_reels_caption_selection(self):
        """P1-9 (N6): central _clutter and local badge_score match exactly on 0.74/0.80 & v>30 without border artifacts, and build_approval_packet selects Reels caption first."""
        from PIL import Image
        from checks import visual_check
        import importlib.util
        vis_path = self.WORK_ROOT / 'knowledgee-visual-thumbnail/scripts/kqe_visual_check.py'
        spec = importlib.util.spec_from_file_location('kqe_vis_n6', vis_path)
        kqe_vis = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(kqe_vis)

        # 1. Uniform gray must produce exact 0.0 (no AFFINE border artifact)
        solid = Image.new('L', (1000, 1000), 128)
        self.assertEqual(kqe_vis.badge_score(solid), 0.0)
        self.assertEqual(visual_check._clutter(solid, visual_check.DEFAULTS), 0.0)

        # 2. Vertical strip in [0.74..0.775] with delta=31 (>30) must be detected identically by both
        strip31 = Image.new('L', (1000, 1000), 100)
        px = strip31.load()
        for y in range(800, 1000):
            for x in range(740, 776):
                px[x, y] = 131 if (x % 2 == 0) else 100
        local_s = round(kqe_vis.badge_score(strip31), 6)
        central_s = visual_check._clutter(strip31, visual_check.DEFAULTS)
        self.assertGreater(local_s, 0.0)
        self.assertEqual(local_s, central_s)

        # 3. delta=30 (not >30) must produce exact 0.0 in both
        strip30 = Image.new('L', (1000, 1000), 100)
        px30 = strip30.load()
        for y in range(800, 1000):
            for x in range(740, 776):
                px30[x, y] = 130 if (x % 2 == 0) else 100
        self.assertEqual(kqe_vis.badge_score(strip30), 0.0)
        self.assertEqual(visual_check._clutter(strip30, visual_check.DEFAULTS), 0.0)

        # 4. build_approval_packet selects caption first when primary_format == 'reels'
        pkt_cli = self.WORK_ROOT / 'knowledgee-channel-manager/scripts/build_approval_packet.py'
        vp = self.channel / 'p1_9_reels_cap'
        inputs(vp)
        save(vp / '01_brief/brief.json', {'video_slug': 'p1_9_reels_cap', 'primary_format': 'reels', 'platform': 'reels', 'duration_sec': 8, 'target_duration': 8})
        save(vp / '01_brief/seo_package.json', {'platform': 'reels', 'caption': 'REELS_CAPTION_PRIMARY', 'description': 'DESC_SECONDARY', 'hashtags': ['#science']})
        subprocess.run([sys.executable, '-B', str(pkt_cli), str(vp)], capture_output=True, text=True)
        pkt_md = (vp / '05_approval/approval_packet.md').read_text(encoding='utf-8')
        idx = pkt_md.index('### Description / caption')
        snippet = pkt_md[idx:idx + 120]
        self.assertIn('REELS_CAPTION_PRIMARY', snippet)
        self.assertNotIn('DESC_SECONDARY', snippet)


if __name__=='__main__':
    unittest.main(verbosity=2)
