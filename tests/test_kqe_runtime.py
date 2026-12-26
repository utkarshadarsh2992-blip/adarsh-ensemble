import asyncio
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import kqe_runtime as runtime


class KQERuntimeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="adarsh-kqe-runtime-")
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name) / "app-private"
        self.workspace.mkdir()
        self.old_workspace = os.environ.get("ADARSH_AGENT_WORKSPACE")
        os.environ["ADARSH_AGENT_WORKSPACE"] = str(self.workspace)
        self.args = {"channel_slug": "channel-a", "project_slug": "project-1"}
        self.addCleanup(self._restore_env)

    def _restore_env(self):
        if self.old_workspace is None:
            os.environ.pop("ADARSH_AGENT_WORKSPACE", None)
        else:
            os.environ["ADARSH_AGENT_WORKSPACE"] = self.old_workspace

    def call(self, name, args=None, alias=runtime.KIMI_ALIAS):
        return asyncio.run(runtime.execute_tool(name, args or self.args, alias))

    def save(self, path, content, alias=runtime.KIMI_ALIAS):
        return self.call("save_content_draft", {**self.args, "path": path, "content": content}, alias)

    def test_workspace_is_fail_closed_without_absolute_root(self):
        os.environ.pop("ADARSH_AGENT_WORKSPACE", None)
        result = self.call("quality_status", self.args)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "KQE_RUNTIME_BLOCKED")
        os.environ["ADARSH_AGENT_WORKSPACE"] = "relative-workspace"
        result = self.call("quality_status", self.args)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "KQE_RUNTIME_BLOCKED")

    def test_only_allowlisted_drafts_are_model_writable(self):
        good = self.save("01_brief/brief.json", {"platform": "shorts", "target_duration": 8})
        self.assertTrue(good["ok"])
        self.assertTrue((self.workspace / "channel-a/project-1/01_brief/brief.json").is_file())
        for path in (
            "02_script/factcheck_report.json",
            "shared/kqe_state.json",
            "05_approval/approval_packet.md",
            "../../outside.json",
            "/tmp/arbitrary.json",
            "02_script/custom_checks.json",
        ):
            result = self.save(path, {})
            self.assertFalse(result["ok"], path)
            self.assertIn(result["error_code"], {"INVALID_ARGUMENT", "KQE_RUNTIME_BLOCKED"})

    def test_slug_and_symlink_guards(self):
        result = self.save("01_brief/brief.json", {"x": "ok"})
        self.assertTrue(result["ok"])
        project = self.workspace / "channel-a/project-1"
        target = project / "01_brief/seo_package.json"
        outside = Path(self.temp.name) / "outside.json"
        outside.write_text("{}", encoding="utf-8")
        target.symlink_to(outside)
        result = self.save("01_brief/seo_package.json", {})
        self.assertFalse(result["ok"])
        self.assertIn(result["error_code"], {"KQE_RUNTIME_BLOCKED", "KQE_RUNTIME_ERROR"})
        result = self.call("quality_status", {"channel_slug": "../escape", "project_slug": "x"})
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "INVALID_ARGUMENT")

    def test_manager_malformed_failure_and_persistent_two_repair_escalation(self):
        self.save("01_brief/brief.json", {"platform": "shorts"})
        self.save("01_brief/seo_package.json", {"title": "x", "description": "d", "tags": []})
        baseline = self.call("run_quality_check", {**self.args, "stage": "manager", "offline": True})
        self.assertEqual((baseline["status"], baseline["exit_code"]), ("FAIL", 1))
        self.assertTrue(baseline["failed_checks"])
        first = self.call("run_quality_check", {**self.args, "stage": "manager", "offline": True, "retry": True})
        self.assertEqual(first["report"]["attempt"], 1)
        second = self.call("run_quality_check", {**self.args, "stage": "manager", "offline": True, "retry": True})
        self.assertEqual((second["status"], second["exit_code"]), ("ESCALATED_FLAG", 2))
        self.assertEqual(second["report"]["attempt"], 2)
        again = self.call("run_quality_check", {**self.args, "stage": "manager", "offline": True, "retry": True})
        self.assertEqual((again["status"], again["report"]["attempt"]), ("ESCALATED_FLAG", 2))
        state = json.loads((self.workspace / "channel-a/project-1/shared/kqe_state.json").read_text())
        self.assertEqual(state["manager"]["status"], "ESCALATED_FLAG")

    def test_script_missing_independent_review_is_real_pending(self):
        self.save("01_brief/brief.json", {"platform": "shorts", "target_duration": 8})
        self.save("02_script/script.json", {
            "platform": "shorts",
            "scenes": [{
                "scene_id": "s1", "start": 0, "end": 8,
                "voiceover": "Kitchen mein aaye… par kya lene?",
                "on_screen_text": "Room cross = wipe?",
                "visual_direction": "POV doorway walk", "sfx_cue": "Door creak",
                "animation_style_hint": "dolly push", "psychology_trigger": "curiosity_gap",
            }],
            "claims": [], "no_factual_claims": True,
            "core_question_resolved": True,
            "share_psychology_test": {"who": "Students", "to_whom": "Friends", "why": "Relatable science"},
        })
        result = self.call("run_quality_check", {**self.args, "stage": "script", "offline": True})
        self.assertEqual(result["status"], "PENDING_REVIEW")
        self.assertEqual(result["exit_code"], 4)
        self.assertTrue(result.get("reviewer_prompt_required"))
        self.assertTrue((self.workspace / "channel-a/project-1/02_script/claims_blind.json").is_file())
        self.assertEqual(result["report"]["attempt"], 0)

    def test_host_blind_review_callback_receives_only_sanitized_input_and_saves_real_factcheck(self):
        self.save("01_brief/brief.json", {"platform": "shorts", "target_duration": 8})
        self.save("02_script/script.json", {
            "platform": "shorts",
            "scenes": [{
                "scene_id": "s1", "start": 0, "end": 8,
                "voiceover": "Kitchen mein aaye… par kya lene?",
                "on_screen_text": "Room cross = wipe?", "visual_direction": "POV",
                "sfx_cue": "Door", "animation_style_hint": "dolly", "psychology_trigger": "curiosity_gap",
            }],
            "claims": [], "no_factual_claims": True,
            "core_question_resolved": True,
            "share_psychology_test": {"who": "Students", "to_whom": "Friends", "why": "Relatable science"},
            "writer_notes": "must never reach reviewer",
        })
        seen = {}

        async def reviewer(payload, prompt):
            seen["payload"] = payload
            seen["prompt"] = prompt
            return {"claims": []}  # runtime injects the mandatory digest

        result = asyncio.run(runtime.independent_review(self.args, runtime.KIMI_ALIAS, reviewer, offline=True))
        self.assertEqual(result["status"], "PASS")
        self.assertNotIn("writer_notes", json.dumps(seen["payload"]))
        self.assertNotIn("writer_notes", seen["prompt"])
        report = json.loads((self.workspace / "channel-a/project-1/02_script/factcheck_report.json").read_text())
        self.assertEqual(set(report), {"claims", "blind_payload_digest"})
        self.assertEqual(report["claims"], [])

    def test_blind_review_snapshot_tamper_is_rejected(self):
        self.save("02_script/script.json", {"scenes": [], "claims": [], "no_factual_claims": True})
        snapshot = runtime.get_blind_review_input(self.args)
        self.save("02_script/script.json", {"scenes": [], "claims": [], "no_factual_claims": True, "changed": True})
        with self.assertRaises(runtime.RuntimeBlocked):
            runtime.save_independent_review(self.args, snapshot, {"claims": []})

    def test_stored_report_input_tamper_is_not_returned_as_current(self):
        self.save("01_brief/brief.json", {"platform": "shorts"})
        self.save("01_brief/seo_package.json", {"title": "x", "description": "d", "tags": []})
        self.call("run_quality_check", {**self.args, "stage": "manager", "offline": True})
        self.save("01_brief/brief.json", {"platform": "reels", "target_duration": 8})
        result = self.call("read_quality_report", {**self.args, "stage": "manager"})
        self.assertEqual(result["status"], "STALE")
        self.assertFalse(result["ok"])

    def test_media_dependency_or_input_blocker_is_not_fake_pass(self):
        # No edit inputs are supplied. The real video checker must report a
        # non-PASS operational/missing-input outcome, never a fabricated QA pass.
        self.save("01_brief/brief.json", {"platform": "shorts", "target_duration": 8})
        result = self.call("run_quality_check", {**self.args, "stage": "video", "offline": True})
        self.assertIn(result["status"], {"FAIL", "BLOCKED", "PENDING_REVIEW"})
        self.assertNotEqual(result["status"], "PASS")
        self.assertTrue(result["failed_checks"])

    def test_report_and_tool_surfaces_are_bounded_and_approval_is_not_a_model_tool(self):
        names = {tool["function"]["name"] for tool in runtime.KQE_TOOLS}
        self.assertIn("run_independent_review", names)
        self.assertNotIn("approve_current_packet", names)
        self.assertNotIn("save_independent_review", names)
        denied = self.call("run_independent_review", self.args)
        self.assertEqual(denied["error_code"], "HOST_ONLY_DELEGATE")


if __name__ == "__main__":
    unittest.main()
