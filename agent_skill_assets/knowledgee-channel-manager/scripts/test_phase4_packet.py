"""Caption precedence is display-only; unresolved metadata still blocks approval."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class PacketAliases(unittest.TestCase):
    def test_caption_first_for_reels_and_description_first_elsewhere(self):
        for fmt in ('reels','reel','ig_reels','instagram_reels','shorts','long_form'):
            with self.subTest(fmt=fmt), tempfile.TemporaryDirectory() as td:
                project = Path(td)/'episode'
                folder = project/'01_brief'
                folder.mkdir(parents=True)
                (folder/'brief.json').write_text(json.dumps({'primary_format':fmt}))
                (folder/'seo_package.json').write_text(json.dumps({'caption':'CAP-FIRST', 'description':'DESC-FIRST'}))
                proc = subprocess.run([sys.executable,'-B',str(Path(__file__).with_name('build_approval_packet.py')),
                                       str(project)], capture_output=True, text=True, timeout=30)
                packet = (project/'05_approval/approval_packet.md').read_text()
                body = packet.split('### Description / caption',1)[1].split('### Pinned comment',1)[0]
                self.assertIn('DESC-FIRST' if fmt in ('shorts','long_form') else 'CAP-FIRST', body)
                self.assertIn('conflicting nonempty caption and description', packet)
                self.assertEqual(proc.returncode,1)


    def test_approval_cli_exit_codes_0_4_and_1(self):
        """Prove build_approval_packet.py + approval_gate.py return 1 (BLOCKED), 4 (AWAITING_USER_APPROVAL), and 0 (APPROVED)."""
        import os
        work_root = Path(__file__).resolve().parents[2]
        kqe_root = work_root / 'knowledgee-kqe'
        kqe_scripts = kqe_root / 'scripts'
        kqe_tests = kqe_root / 'tests'
        for p in (kqe_scripts, kqe_tests):
            if str(p) not in sys.path:
                sys.path.insert(0, str(p))
        import test_kqe as tk
        from kqe_paths import load, save

        with tempfile.TemporaryDirectory() as td:
            ep = Path(td) / 'ep_gate'
            tk.inputs(ep)
            tk.images(ep)
            tk.clip(ep)
            env = {**os.environ, 'KQE_ROOT': str(kqe_root), 'KQE_OFFLINE': '1'}
            # Run all 4 stages so packet is clean and ready for approval
            for stage in ('manager', 'script', 'visual', 'video'):
                r = subprocess.run(
                    [sys.executable, '-B', str(kqe_scripts / 'kqe_engine.py'),
                     'run', '--stage', stage, '--skip-http', '--video-dir', str(ep)],
                    capture_output=True, text=True, timeout=60, env=env,
                )
                self.assertEqual(r.returncode, 0, f'{stage}: {r.stdout}{r.stderr}')

            bap = Path(__file__).with_name('build_approval_packet.py')
            ag = kqe_scripts / 'approval/approval_gate.py'

            # 1) AWAITING_USER_APPROVAL -> exit 4 on both CLIs
            r_await_bap = subprocess.run([sys.executable, '-B', str(bap), str(ep)],
                                         capture_output=True, text=True, timeout=30, env=env)
            self.assertEqual(r_await_bap.returncode, 4, r_await_bap.stdout + r_await_bap.stderr)
            self.assertIn('AWAITING_USER_APPROVAL', r_await_bap.stdout)

            r_await_ag = subprocess.run([sys.executable, '-B', str(ag), '--video-dir', str(ep)],
                                        capture_output=True, text=True, timeout=30, env=env)
            self.assertEqual(r_await_ag.returncode, 4, r_await_ag.stdout + r_await_ag.stderr)
            self.assertIn('AWAITING_USER_APPROVAL', r_await_ag.stdout)

            # 2) APPROVED via --approval <Path> (no raw Path passed to approval_gate.gate) -> exit 0
            app_json = Path(td) / 'approval.json'
            app_json.write_text(json.dumps({'confirmation': 'I approve this packet'}), encoding='utf-8')
            r_ok_file = subprocess.run([sys.executable, '-B', str(bap), str(ep), '--approval', str(app_json)],
                                       capture_output=True, text=True, timeout=30, env=env)
            self.assertEqual(r_ok_file.returncode, 0, r_ok_file.stdout + r_ok_file.stderr)
            self.assertIn('APPROVED', r_ok_file.stdout)

            # Re-prime fresh awaiting packet, then APPROVED via --user-approved <str> -> exit 0
            self.assertEqual(subprocess.run([sys.executable, '-B', str(bap), str(ep)],
                                            capture_output=True, text=True, timeout=30, env=env).returncode, 4)
            r_ok_str = subprocess.run([sys.executable, '-B', str(bap), str(ep), '--user-approved', 'I approve this packet'],
                                      capture_output=True, text=True, timeout=30, env=env)
            self.assertEqual(r_ok_str.returncode, 0, r_ok_str.stdout + r_ok_str.stderr)
            self.assertIn('APPROVED', r_ok_str.stdout)

            # 3) BLOCKED (tampered input after stage run) -> exit 1
            seo = load(ep / '01_brief/seo_package.json')
            seo['title'] = 'Mutated after check'
            save(ep / '01_brief/seo_package.json', seo)
            r_blk_bap = subprocess.run([sys.executable, '-B', str(bap), str(ep)],
                                       capture_output=True, text=True, timeout=30, env=env)
            self.assertEqual(r_blk_bap.returncode, 1, r_blk_bap.stdout + r_blk_bap.stderr)
            self.assertIn('BLOCKED', r_blk_bap.stdout)

if __name__ == '__main__':
    unittest.main(verbosity=2)
