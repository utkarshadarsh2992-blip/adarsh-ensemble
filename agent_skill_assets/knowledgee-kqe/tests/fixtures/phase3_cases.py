"""Phase 3 (Roadmap Steps 8-10) regression tests."""
from pathlib import Path
import fcntl
import json
import tempfile
import unittest
from unittest.mock import patch

from kqe_engine import _classify_non_defect_status
from kqe_paths import EXIT_BLOCKED, LockTimeoutError, acquire_lock, duration_timeout
from approval import approval_gate
from mistakes import custom_rule_executor
from retry_controller import archive_packet


class Phase3Cases(unittest.TestCase):
    def test_bounded_lock_and_duration_timeout(self):
        with tempfile.TemporaryDirectory() as td:
            lock = Path(td) / 'shared.lock'
            with lock.open('a+') as held:
                fcntl.flock(held, fcntl.LOCK_EX)
                with self.assertRaises(LockTimeoutError):
                    with acquire_lock(lock, timeout=0.01):
                        pass
        self.assertEqual(duration_timeout(0, floor=60, factor=3, ceiling=100), 60)
        self.assertEqual(duration_timeout(100, floor=60, factor=3, ceiling=100), 100)

    def test_operational_blockers_do_not_become_content_repairs(self):
        checks = [{'id': 'CHK_VIDEO_INPUT', 'passed': False,
                   'measured': 'FileNotFoundError: missing media', 'message': 'missing'}]
        self.assertEqual(_classify_non_defect_status(checks, False), 'BLOCKED')
        checks = [{'id': 'CHK_HTTP', 'passed': False,
                   'measured': 'TRANSIENT_HTTP: 503', 'message': 'service unavailable'}]
        self.assertEqual(_classify_non_defect_status(checks, False), 'BLOCKED')

    def test_registry_journal_replay_is_idempotent(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'episode'
            root.mkdir()
            shared = root.parent / 'shared'
            shared.mkdir()
            payload = {'mistakes': [{'mistake_id': 'M1', 'rule_id': 'R1', 'stage': 'script'}],
                       'rules': [{'rule_id': 'R1', 'mistake_id': 'M1', 'stage': 'script', 'enforce': 'reviewer'}]}
            (shared / '.mistakes_transaction.json').write_text(json.dumps(payload))
            custom_rule_executor.sync(root)
            custom_rule_executor.sync(root)
            self.assertFalse((shared / '.mistakes_transaction.json').exists())
            self.assertEqual(json.loads((shared / 'mistake_log.json').read_text())['mistakes'][0]['mistake_id'], 'M1')

    def test_immutable_packet_archive_has_digest_id(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / 'approval_packet.md'
            p.write_text('old packet')
            archived = archive_packet(p, remove_source=False)
            self.assertTrue(archived.exists())
            self.assertNotEqual(archived, p)
            self.assertIn('packet_', archived.name)
            self.assertEqual(p.read_text(), 'old packet')

    def test_caption_description_conflict_is_blocked(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / '01_brief').mkdir()
            (root / '01_brief/seo_package.json').write_text(json.dumps({'caption': 'A', 'description': 'B'}))
            with patch.object(approval_gate.custom_rule_executor, 'sync', return_value=[]), \
                 patch.object(approval_gate.rc, 'ledger', return_value={}):
                body, blocks = approval_gate.build(root)
            self.assertTrue(any('conflicting' in str(x) for x in blocks))
            self.assertIn('Locked deliverable identity', body)


if __name__ == '__main__':
    unittest.main()
