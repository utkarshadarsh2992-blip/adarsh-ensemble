"""Run: python3 -m unittest discover -s tests/fixtures -p rule_cases.py -v."""
import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PACKAGE / 'scripts'))
sys.path.insert(0, str(PACKAGE / 'tests'))
from kqe_paths import load, save, digest
from mistakes import mistake_logger as logger
from mistakes import custom_rule_executor as executor


class RuleCases(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'first'
        self.next = Path(self.temp.name) / 'second'

    def add(self, title='hook > 7 words', **kwargs):
        values = dict(stage='script', title=title, category='timing', description='Confirmed hook defect',
                      target_agent='2', enforce='code')
        values.update(kwargs)
        return logger.add(self.root, **values)

    def context(self, count):
        return {'scenes': [{'scene_id': 's1', 'voiceover': ' '.join(['word'] * count)}],
                'brief': {'platform': 'shorts'}, 'metrics': {'hook_words': count, 'hook_wpm': count * 24, 'duration': 30}}

    def test_initial_sync_and_fingerprint_paths(self):
        self.assertEqual(executor.sync(self.root), [])
        self.assertEqual(load(self.root.parent / 'shared/mistake_log.json'), {'mistakes': []})
        self.assertEqual(load(self.root / 'shared/custom_checks.json'), {'rules': []})
        self.assertIn(self.root / 'shared/custom_rule_reviews.json', executor.fingerprint_paths(self.root))
        self.assertEqual(executor.check(self.root, 'script', self.context(6)), [])

    def test_both_hook_examples_and_sibling_inheritance(self):
        for title in ('hook > 7 words', 'Hook 27 words in 2.5s'):
            _, rule = self.add(title)
            self.assertEqual(rule['enforce'], 'code')
            self.assertEqual(rule['check']['value'], 7)
        results = executor.check(self.next, 'script', self.context(9))
        self.assertEqual(len(results), 2)
        self.assertTrue(all(not r['passed'] and r['rule_origin'] == 'custom' for r in results))
        self.assertTrue(all(r['passed'] for r in executor.check(self.next, 'script', self.context(7))))
        self.assertEqual(load(self.root.parent / 'shared/custom_checks.json'), load(self.next / 'shared/custom_checks.json'))

    def test_main_aliases_and_json(self):
        common = ['--add', '--stage', 'manager', '--title', 'Title too long', '--category', 'metadata',
                  '--description', 'Limit title words', '--target_agent', '1', '--enforce', 'code']
        spec = {'kind': 'word_limit', 'field': 'title', 'operator': 'max_words', 'value': 2}
        for alias in ('--video', '--video-dir'):
            with contextlib.redirect_stdout(io.StringIO()):
                result = logger.main(common + [alias, str(self.root), '--check-json', json.dumps(spec)])
            self.assertEqual(result, 0)
        self.assertTrue(all(not r['passed'] for r in executor.check(self.root, 'manager', {'title': 'one two three', 'brief': {}})))
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertIsInstance(logger.main([]), int)

    def test_declarative_kinds(self):
        specs = [
            {'kind': 'metric_threshold', 'field': 'metrics.hook_words', 'operator': '<=', 'value': 7},
            {'kind': 'banned_phrase', 'field': 'scenes.0.voiceover', 'operator': '!=', 'value': 'word'},
            {'kind': 'required_field', 'field': 'brief.platform', 'operator': '!=', 'value': ''},
            {'kind': 'regex', 'field': 'brief.platform', 'operator': 'regex_match', 'value': '^shorts$'},
        ]
        for i, spec in enumerate(specs):
            self.add(f'Explicit {i}', check_spec=spec)
        rows = executor.check(self.root, 'script', self.context(9))
        self.assertEqual([r['passed'] for r in rows], [False, False, True, True])
        self.assertEqual(executor.check(self.root, 'visual', {}), [])

    def test_reviewer_needs_signoff_and_invalidates_on_input_or_rule_change(self):
        _, rule = self.add('Improve visual storytelling', stage='visual')
        self.assertEqual(rule['enforce'], 'reviewer')
        context = {'brief': {'platform': 'shorts'}, 'assets': []}
        first = executor.check(self.root, 'visual', context)[0]
        self.assertFalse(first['passed'])
        self.assertIn('Independently verify', first['message'])
        signoff = {'rule_id': rule['rule_id'], 'stage': 'visual', 'approved': True, 'reviewer': 'Independent reviewer',
                   'note': 'Inspected every asset', 'input_digest': executor.review_input_digest(self.root, 'visual', context),
                   'rule_digest': digest(rule)}
        path = self.root / 'shared/custom_rule_reviews.json'
        save(path, {'reviews': [signoff]})
        self.assertTrue(executor.check(self.root, 'visual', context)[0]['passed'])
        save(self.root / '03_visuals/images/input.bin', {'new': 'bytes'})
        self.assertFalse(executor.check(self.root, 'visual', context)[0]['passed'])
        signoff['input_digest'] = executor.review_input_digest(self.root, 'visual', context)
        signoff['rule_digest'] = 'wrong'
        save(path, {'reviews': [signoff]})
        self.assertFalse(executor.check(self.root, 'visual', context)[0]['passed'])

    def test_unsupported_json_and_unsafe_regex_fall_back(self):
        for spec in ({'kind': 'python', 'code': '__import__("os").system("false")'},
                     {'kind': 'regex', 'field': 'title', 'operator': 'regex_match', 'value': '(a+)+$'}):
            _, rule = self.add('Complex defect', check_spec=spec)
            self.assertEqual(rule['enforce'], 'reviewer')
        self.assertTrue(all(not r['passed'] for r in executor.check(self.root, 'script', self.context(6))))

    def test_conflict_and_corrupt_json_do_not_discard(self):
        self.add()
        path = self.root / 'shared/custom_checks.json'
        original = load(path)
        changed = json.loads(json.dumps(original))
        changed['rules'][0]['title'] = 'tampered'
        save(path, changed)
        with self.assertRaises(ValueError):
            executor.sync(self.root)
        self.assertEqual(load(path), changed)
        self.assertFalse(executor.check(self.root, 'script', self.context(6))[0]['passed'])
        path.write_text('{broken', encoding='utf-8')
        with self.assertRaises(ValueError):
            executor.sync(self.root)
        self.assertEqual(path.read_text(), '{broken')

    def test_partial_journal_recovery(self):
        mistake, rule = self.add()
        journal = self.root.parent / 'shared/.mistakes_transaction.json'
        save(journal, {'mistakes': [mistake], 'rules': [rule]})
        (self.root.parent / 'shared/custom_checks.json').unlink()
        executor.sync(self.next)
        self.assertFalse(journal.exists())
        self.assertEqual(load(self.next / 'shared/custom_checks.json')['rules'], [rule])

    def test_duplicate_ids_and_orphans_are_rejected(self):
        mistake, rule = self.add()
        bad = dict(rule, rule_id='orphan')
        save(self.root / 'shared/custom_checks.json', {'rules': [rule, bad]})
        with self.assertRaises(ValueError):
            executor.sync(self.root)

    def test_concurrent_logging_has_no_lost_entries(self):
        base = [sys.executable, str(PACKAGE / 'scripts/mistakes/mistake_logger.py'), '--add', '--stage', 'script',
                '--title', 'hook > 7 words', '--category', 'timing', '--description', 'Confirmed', '--target_agent', '2']
        jobs = [subprocess.Popen(base + ['--video', str(Path(self.temp.name) / f'video{i}')],
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for i in range(8)]
        for job in jobs:
            out, err = job.communicate(timeout=20)
            self.assertEqual(job.returncode, 0, err)
        executor.sync(self.root)
        self.assertEqual(len(load(self.root.parent / 'shared/mistake_log.json')['mistakes']), 8)
        self.assertEqual(len(executor.check(self.root, 'script', self.context(9))), 8)

    def test_missing_and_invalid_metric_fail_closed(self):
        self.add(check_spec={'kind': 'metric_threshold', 'field': 'metrics.hook_words', 'operator': '<=', 'value': 7})
        for context in ({}, {'metrics': {'hook_words': True}}, {'metrics': {'hook_words': '6'}}):
            self.assertFalse(executor.check(self.root, 'script', context)[0]['passed'])

    def test_signoff_cannot_override_measurable_failure(self):
        _, rule = self.add()
        context = self.context(9)
        save(self.root / 'shared/custom_rule_reviews.json', {'reviews': [{
            'rule_id': rule['rule_id'], 'stage': 'script', 'approved': True,
            'reviewer': 'Independent reviewer', 'note': 'Request override',
            'input_digest': executor.review_input_digest(self.root, 'script', context),
            'rule_digest': digest(rule)}]})
        self.assertFalse(executor.check(self.root, 'script', context)[0]['passed'])
        self.assertFalse(executor.check(self.root, 'script', {})[0]['passed'])

    def test_malformed_checklist_blocks_and_json_file_is_supported(self):
        path = Path(self.temp.name) / 'check.json'
        save(path, {'kind': 'word_limit', 'field': 'scenes.0.voiceover', 'operator': 'max_words', 'value': 7})
        args = ['--add', '--stage', 'script', '--title', 'Explicit hook check', '--category', 'timing',
                '--description', 'Confirmed defect', '--target_agent', '2', '--video-dir', str(self.root),
                '--check-json', str(path)]
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(logger.main(args), 0)
        (self.root / 'shared/custom_rule_reviews.json').write_text('{broken', encoding='utf-8')
        result = executor.check(self.root, 'script', self.context(6))
        self.assertFalse(result[0]['passed'])
        self.assertEqual(result[0]['id'], 'CUSTOM_REGISTRY')


if __name__ == '__main__':
    unittest.main()
