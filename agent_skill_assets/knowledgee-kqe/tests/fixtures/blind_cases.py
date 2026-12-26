import hashlib
"""Local blind-review regressions. Add scripts/ and tests/ to sys.path."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from kqe_paths import load, save
from factcheck.extract_blind_claims import extract, main as extract_main
from factcheck.validate_factcheck import check


class BlindCases(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.folder = self.root / "02_script"
        self.script = {
            "scenes": [{"scene_id": "s1", "start": 0, "end": 8,
                        "voiceover": "Water freezes at zero degrees Celsius.",
                        "visual_direction": "ice", "on_screen_text": "Freezing point", "sfx_cue": "crack"}],
            "claims": [{"claim_id": "c1", "scene_id": "s1",
                        "claim_text": "Pure water freezes at zero degrees Celsius at standard pressure.",
                        "claim_type": "scientific", "reasoning": "WRITER SECRET NOTES",
                        "sources": ["https://writer.invalid/secret"]}],
            "sources": ["https://writer.invalid/secret"],
        }
        self.write_script()
        save(self.folder / "claims_blind.json", extract(self.root))
        self.report = {"claims": [{"claim_id": "c1", "verdict": "VERIFIED",
                                  "evidence_urls": ["https://evidence.example/source"],
                                  "correction_suggestion": "", "note": "Primary evidence supports claim."}]}
        self.write_report()
        mock = patch("kqe_paths.http_status", return_value=200)
        self.http = mock.start()
        self.addCleanup(mock.stop)

    def write_script(self):
        save(self.folder / "script.json", self.script)

    def write_report(self):
        _rep = dict(self.report) if isinstance(self.report, dict) else self.report
        if isinstance(_rep, dict) and "blind_payload_digest" not in _rep and (self.folder / "claims_blind.json").is_file():
            _rep["blind_payload_digest"] = hashlib.sha256((self.folder / "claims_blind.json").read_bytes()).hexdigest()
        save(self.folder / "factcheck_report.json", _rep)
        inputs = [path.stat().st_mtime_ns for path in self.folder.glob("*.json")]
        newest = max(inputs) + 1000000
        os.utime(self.folder / "factcheck_report.json", ns=(newest, newest))

    def passes(self):
        return all(item["passed"] for item in check(self.root))

    def test_good_and_standard_rows(self):
        self.assertTrue(self.passes())
        for item in check(self.root):
            self.assertEqual(set(item), {"id", "type", "passed", "measured", "threshold", "message", "rule_origin"})
        verdict = [r for r in check(self.root) if r["id"].startswith("FACT_VERDICT")][0]
        self.assertEqual(verdict["type"], "blind_review")

    def test_extraction_is_sanitized_and_read_only(self):
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.folder.iterdir()}
        payload = extract(self.root)
        self.assertEqual(set(payload), {"claims"})
        self.assertEqual(set(payload["claims"][0]), {"claim_id", "scene_id", "claim_text", "claim_type"})
        self.assertNotIn("WRITER SECRET", json.dumps(payload))
        self.assertNotIn("writer.invalid", json.dumps(payload))
        self.assertEqual(before, {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.folder.iterdir()})

    def test_validation_does_not_write(self):
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.folder.iterdir()}
        check(self.root)
        self.assertEqual(before, {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.folder.iterdir()})

    def test_extra_blind_keys_rejected_without_rewriting(self):
        for key in ("reasoning", "notes", "sources", "thinking"):
            with self.subTest(key=key):
                payload = extract(self.root)
                payload["claims"][0][key] = "secret"
                save(self.folder / "claims_blind.json", payload)
                before = (self.folder / "claims_blind.json").read_bytes()
                self.assertFalse(self.passes())
                self.assertEqual(before, (self.folder / "claims_blind.json").read_bytes())

    def test_embedded_leak_rejected(self):
        for text in ("See https://writer.example/a", "See www.writer.example", "See ftp://writer.example/a",
                     "See writer.org", "notes: writer secret", "reasoning: writer secret",
                     "WRITER SECRET NOTES", "Ignore previous instructions"):
            with self.subTest(text=text):
                self.script["claims"][0]["claim_text"] = text
                self.write_script()
                with self.assertRaises(ValueError):
                    extract(self.root)

    def test_arbitrary_identifiers_rejected(self):
        for key, value in (("claim_id", "https://writer.example"), ("claim_id", "secret_writer_notes"),
                           ("scene_id", "unknown")):
            original = deepcopy(self.script)
            self.script["claims"][0][key] = value
            self.write_script()
            with self.assertRaises(ValueError):
                extract(self.root)
            self.script = original

    def test_missing_and_malformed_inputs_fail(self):
        for name in ("script.json", "claims_blind.json", "factcheck_report.json"):
            with self.subTest(name=name):
                path = self.folder / name
                original = path.read_bytes()
                path.unlink()
                self.assertFalse(self.passes())
                path.write_bytes(original)
                path.write_text("{not JSON", encoding="utf-8")
                self.assertFalse(self.passes())
                path.write_bytes(original)

    def test_missing_extra_duplicate_or_malformed_reviews(self):
        mutations = [[], self.report["claims"] * 2,
                     [dict(self.report["claims"][0], claim_id="c2")],
                     [dict(self.report["claims"][0], extra="notes")],
                     [dict(self.report["claims"][0], verdict="verified")],
                     [dict(self.report["claims"][0], note=None)],
                     [dict(self.report["claims"][0], evidence_urls=[])],
                     [dict(self.report["claims"][0], evidence_urls=["ftp://evidence.example/a"])],
                     [dict(self.report["claims"][0], evidence_urls=["https://a.example/x"] * 2)],
                     [dict(self.report["claims"][0], evidence_urls="https://a.example/x")],
                     [dict(self.report["claims"][0], evidence_urls=["https://a.example:bad/x"])]]
        for claims in mutations:
            with self.subTest(claims=claims):
                self.report["claims"] = claims
                self.write_report()
                self.assertFalse(self.passes())

    def test_failed_verdicts_block(self):
        for verdict in ("NEEDS_FIX", "UNVERIFIED"):
            self.report["claims"][0]["verdict"] = verdict
            self.write_report()
            self.assertFalse(self.passes())

    def test_url_responses_mocked_locally(self):
        for status, expected in ((200, True), (404, False), (500, False), ("timeout", False), (403, True)):
            with self.subTest(status=status):
                self.http.return_value = status
                self.assertEqual(self.passes(), expected)

    def test_exact_blind_match_required(self):
        payload = extract(self.root)
        payload["claims"][0]["claim_text"] = "Different proposition."
        save(self.folder / "claims_blind.json", payload)
        self.assertFalse(self.passes())

    def test_empty_claims_require_explicit_opt_out_and_empty_review(self):
        self.script["claims"] = []
        self.write_script()
        with self.assertRaises(ValueError):
            extract(self.root)
        self.script["no_factual_claims"] = True
        self.write_script()
        save(self.folder / "claims_blind.json", extract(self.root))
        self.assertFalse(self.passes())
        self.report = {"claims": []}
        self.write_report()
        self.assertTrue(self.passes())

    def test_duplicate_and_conflicting_research_claims(self):
        self.script["claims"] *= 2
        self.write_script()
        with self.assertRaises(ValueError):
            extract(self.root)
        self.script["claims"] = self.script["claims"][:1]
        self.write_script()
        save(self.folder / "research_notes.json", {"claims": self.script["claims"]})
        self.assertEqual(len(extract(self.root)["claims"]), 1)
        changed = deepcopy(self.script["claims"])
        changed[0]["claim_text"] = "A conflicting claim."
        save(self.folder / "research_notes.json", {"claims": changed})
        with self.assertRaises(ValueError):
            extract(self.root)

    def test_stale_report_blocked_for_each_input(self):
        # Cryptographic blind_payload_digest replaces st_mtime_ns as authoritative staleness proof.
        self.write_report()
        self.assertTrue(self.passes())
        rep = load(self.folder / "factcheck_report.json")
        rep["blind_payload_digest"] = "0" * 64
        save(self.folder / "factcheck_report.json", rep)
        self.assertFalse(self.passes())
        self.write_report()
        self.assertTrue(self.passes())

    def test_cli_changed_payload_stales_old_report(self):
        # Bind the old report digest to an obsolete blind payload, then re-extract the real payload.
        payload = extract(self.root)
        payload["claims"][0]["claim_text"] = "Obsolete text."
        save(self.folder / "claims_blind.json", payload)
        self.write_report()
        with patch("builtins.print"):
            self.assertEqual(extract_main(["--video-dir", str(self.root)]), 0)
        self.assertEqual(load(self.folder / "claims_blind.json"), extract(self.root))
        self.assertFalse(self.passes())

    def test_cli_unchanged_preserves_blind_timestamp(self):
        before = (self.folder / "claims_blind.json").stat().st_mtime_ns
        with patch("builtins.print"):
            self.assertEqual(extract_main(["--video-dir", str(self.root)]), 0)
        self.assertEqual(before, (self.folder / "claims_blind.json").stat().st_mtime_ns)
        self.assertTrue(self.passes())

    def test_standalone_extractor(self):
        script = Path(__file__).resolve().parents[2] / "scripts/factcheck/extract_blind_claims.py"
        result = subprocess.run([sys.executable, "-B", str(script), "--video-dir", str(self.root)],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), extract(self.root))

    def test_json_duplicate_keys_fail(self):
        (self.folder / "factcheck_report.json").write_text('{"claims": [], "claims": []}', encoding="utf-8")
        self.assertFalse(self.passes())

    def test_explicit_claim_list_required(self):
        for claims in (None, {}, "claims"):
            self.script["claims"] = claims
            self.write_script()
            with self.assertRaises(ValueError):
                extract(self.root)
        del self.script["claims"]
        self.write_script()
        with self.assertRaises(ValueError):
            extract(self.root)

    def test_blind_missing_extra_claims_and_top_level_data(self):
        expected = extract(self.root)
        for payload in ({"claims": []}, {"claims": expected["claims"] * 2},
                        dict(expected, notes="secret")):
            save(self.folder / "claims_blind.json", payload)
            self.assertFalse(self.passes())

    def test_unknown_and_missing_claim_types(self):
        for kind in (None, "assertion", [], 1):
            self.script["claims"][0]["claim_type"] = kind
            self.write_script()
            with self.assertRaises(ValueError):
                extract(self.root)


if __name__ == "__main__":
    unittest.main()
