"""Contract checks for the two independently distributable review gates."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
EDITOR = ROOT/'reels-video-editor'
sys.path[:0] = [str(ROOT/'knowledgee-kqe/scripts'),str(EDITOR/'scripts')]
from checks import video_check
from checks import av_review as central
import kqe_video_check
import inspect_cut
import kqe_job
editor_av = kqe_video_check.av_review
from kqe_paths import load, save


def filled(digest):
    result = central.checklist(digest)
    result.update(watched_full_mp4=True, listened_full_mp4=True, checked_by='Agent 4')
    for group, fields in central.FIELDS.items():
        for field in fields:
            result[group][field] = dict(status='PASS', evidence=f'Synthetic fixture 0:00 to end: {field}')
    return result


def independent():
    return {name:dict(status='PASS',evidence=f'Test fixture: {name}') for name in video_check.EDIT_REVIEW_FIELDS}


class ReviewContract(unittest.TestCase):
    def setUp(self):
        self.plan = load(EDITOR/'templates/edit_manifest.json')
        self.report = dict(kqe_video_check.new_report(0), candidate='candidate', mp4_sha256='b'*64)
        self.record = dict(independent(),reviewer='other',candidate='candidate',multimodal_av_check=filled('b'*64))

    def test_same_contract_in_both_packages_and_template(self):
        self.assertFalse((Path(kqe_video_check.__file__).parent / 'av_review.py').exists(), 'shadow-copied av_review.py must be deleted')
        self.assertEqual(Path(central.__file__).resolve(), Path(editor_av.__file__).resolve())
        self.assertEqual(central.checklist(),load(EDITOR/'templates/edit_review.json')['multimodal_av_check'])
        self.assertTrue(central.required(self.plan))
        self.assertTrue(central.required(dict(self.plan, require_multimodal_av_check=False)))
        self.assertEqual(self.plan['scenes'][0]['source_tier'],1)
        self.assertIn('render_engine',self.plan['scenes'][0])
        kqe_video_check.validate_plan(self.plan)

    def test_metrics_or_one_sense_alone_are_not_playback(self):
        for field,invalid in [('watched_full_mp4',False),('listened_full_mp4',False),('watched_full_mp4',1),
                              ('checked_by','other'),('mp4_sha256','c'*64),('watch',{}),('listen',{})]:
            rec = copy.deepcopy(self.record)
            rec['multimodal_av_check'][field] = invalid
            with self.subTest(field=field), self.assertRaises(ValueError):
                kqe_job.review(self.report,self.plan,rec)
        self.assertNotIn('independent_review',self.report)

    def test_missing_evidence_or_whole_checklist_is_pending(self):
        for block in (None,central.checklist('b'*64),{'status':'PASS'},filled('a'*64)):
            with self.assertRaises(ValueError):
                kqe_job.review(self.report,self.plan,dict(self.record,multimodal_av_check=block))
        self.record['multimodal_av_check']['watch']['maps_3d_crisp']['evidence'] = '  '
        with self.assertRaises(ValueError):
            kqe_job.review(self.report,self.plan,self.record)

    def test_reviewer_and_candidate_gates_are_not_replaced(self):
        for update in ({'candidate':'old'},{'reviewer':'Agent 4'},{'style':None}):
            with self.assertRaises(ValueError):
                kqe_job.review(self.report,self.plan,dict(self.record,**update))
        kqe_job.review(self.report,self.plan,self.record)
        self.assertEqual(self.report['independent_review'],self.record)
        self.assertFalse(self.report['failures'])

    def test_listen_defect_is_a_real_repair_not_a_pending_pass(self):
        self.record['multimodal_av_check']['listen']['ui_cut_sfx_on_beat'].update(status='FAIL',evidence='1.1s: late hit')
        kqe_job.review(self.report,self.plan,self.record)
        self.assertEqual(self.report['failures'][0]['code'],'review:multimodal_av_check')
        self.assertEqual(kqe_video_check.finish(self.report),1)

    def test_old_schema_still_requires_original_six_checks(self):
        legacy = {'editor':'Agent 4','uses_3d':False}
        self.record.pop('multimodal_av_check')
        kqe_job.review(self.report,legacy,self.record)
        self.assertFalse(self.report['failures'])
        with self.assertRaises(ValueError):
            kqe_job.review(self.report,legacy,dict(self.record, sound_and_sync=None))

    def test_inspect_cut_never_prechecks_playback(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/'dummy.mp4'
            path.write_bytes(b'not video')
            with patch.object(inspect_cut,'ffprobe_media',return_value=(None,'invalid media')):
                report, code = inspect_cut.build_report(path,Path(temp),None,[])
            self.assertNotEqual(code,0)
            self.assertEqual(report['multimodal_av_check'],central.checklist(video_check._sha256_file(path)))
            self.assertFalse(report['multimodal_av_check']['listened_full_mp4'])


class UnifiedGate(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        cls.edit = cls.root/'04_edit'
        cls.edit.mkdir()
        save(cls.root/'01_brief/brief.json',dict(platform='shorts',target_duration=1,tolerance=.1))
        save(cls.edit/'edit_manifest.json',{'editor_version':4,'editor':'Agent 4','format':'shorts',
             'scenes':[{'scene_id':'s1','start':0,'end':1,'source_tier':3,'render_engine':'threejs'}]})
        (cls.edit/'captions.srt').write_text('1\n00:00:00,000 --> 00:00:00,900\nA test.\n')
        subprocess.run(['ffmpeg','-v','error','-nostdin','-f','lavfi','-i','testsrc2=size=1080x1920:rate=60:duration=1',
            '-f','lavfi','-i','sine=frequency=1000:sample_rate=48000:duration=1','-af','volume=2','-c:v','libx264',
            '-threads','2','-preset','ultrafast','-crf','26','-pix_fmt','yuv420p','-c:a','aac','-b:a','192k',
            '-t','1',str(cls.edit/'final_video.mp4')],check=True,timeout=90)
        cls.sha = video_check._sha256_file(cls.edit/'final_video.mp4')

    def rows(self, block=None):
        record = dict(independent(),reviewer='different reviewer',candidate_digest=video_check.compute_edit_candidate_digest(self.root))
        if block is not None:
            record['multimodal_av_check'] = block
        save(self.edit/'edit_review.json',record)
        rows, context = video_check.check(self.root)
        return {r['id']:r for r in rows},context['metrics']

    def test_new_job_cannot_omit_or_replay_playback(self):
        for block in (None,filled('e'*64)):
            rows, metrics = self.rows(block)
            self.assertFalse(rows['CHK_VIDEO_EDIT_REVIEW']['passed'])
            self.assertEqual(metrics['multimodal_av_check'],'PENDING')
            tpl = load(self.edit/'edit_review_template.json')
            self.assertEqual(tpl['multimodal_av_check'],central.checklist(self.sha))

    def test_new_job_full_checklist_with_independent_review(self):
        rows, metrics = self.rows(filled(self.sha))
        self.assertTrue(rows['CHK_VIDEO_V4_CADENCE']['passed'])
        self.assertTrue(rows['CHK_VIDEO_EDIT_REVIEW']['passed'])
        self.assertTrue(rows['CHK_VIDEO_EDIT_REVIEW_VERDICT']['passed'])
        self.assertEqual(metrics['multimodal_av_check'],'COMPLETE')

    def test_visual_defect_blocks_the_unified_verdict(self):
        block = filled(self.sha)
        block['watch']['captions_hud_safe_no_overlap'].update(status='FAIL',evidence='0.5s: HUD overlaps caption')
        rows, metrics = self.rows(block)
        self.assertFalse(rows['CHK_VIDEO_EDIT_REVIEW_VERDICT']['passed'])
        self.assertEqual(metrics['multimodal_av_check'],'FAIL')

    def test_one_edit_review_candidate_digest_passes_both_kqe_job_and_central_video_check(self):
        central_digest = video_check.compute_edit_candidate_digest(self.root)
        job_digest = kqe_job.compute_edit_candidate_digest(self.root)
        self.assertEqual(job_digest, central_digest)

        tpl = load(EDITOR/'templates/edit_review.json')
        self.assertIn('candidate_digest', tpl)
        self.assertNotIn('candidate', tpl)

        unified_review = dict(independent(), reviewer='independent reviewer',
                              candidate_digest=central_digest, multimodal_av_check=filled(self.sha))
        save(self.edit/'edit_review.json', unified_review)
        rows, _ = video_check.check(self.root)
        by_id = {r['id']: r for r in rows}
        self.assertTrue(by_id['CHK_VIDEO_EDIT_REVIEW']['passed'])
        self.assertTrue(by_id['CHK_VIDEO_EDIT_REVIEW_VERDICT']['passed'])

        # Same single edit_review.json record passes kqe_job.review()
        rep = dict(kqe_video_check.new_report(0), candidate_digest=job_digest, candidate=job_digest, mp4_sha256=self.sha)
        plan = load(self.edit/'edit_manifest.json')
        plan.setdefault('uses_3d', False)
        kqe_job.review(rep, plan, unified_review)
        self.assertFalse(rep['failures'])

        # Legacy 'candidate' key also accepted in central video_check and kqe_job, while mismatch fails closed
        legacy_review = dict(independent(), reviewer='independent reviewer',
                             candidate=central_digest, multimodal_av_check=filled(self.sha))
        save(self.edit/'edit_review.json', legacy_review)
        rows_legacy, _ = video_check.check(self.root)
        self.assertTrue({r['id']: r for r in rows_legacy}['CHK_VIDEO_EDIT_REVIEW']['passed'])
        rep_legacy = dict(kqe_video_check.new_report(0), candidate_digest=job_digest, mp4_sha256=self.sha)
        kqe_job.review(rep_legacy, plan, legacy_review)
        self.assertFalse(rep_legacy['failures'])

        conflict_review = dict(unified_review, candidate='0'*64)
        save(self.edit/'edit_review.json', conflict_review)
        rows_conflict, _ = video_check.check(self.root)
        self.assertFalse({r['id']: r for r in rows_conflict}['CHK_VIDEO_EDIT_REVIEW']['passed'])
        with self.assertRaises(ValueError):
            kqe_job.review(dict(rep_legacy), plan, conflict_review)


if __name__ == '__main__':
    unittest.main(verbosity=2)
