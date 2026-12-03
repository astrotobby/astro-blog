"""Static safety tests for the manual-only, quota-aware MuseTalk preview workflow."""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "musetalk-kaggle-preview.yml"


class MuseTalkPreviewWorkflowGuardTests(unittest.TestCase):
    def setUp(self):
        self.source = WORKFLOW.read_text(encoding="utf-8")

    def test_gpu_preview_is_manual_only(self):
        trigger_block = self.source.split("on:", 1)[1].split("\npermissions:", 1)[0]
        self.assertRegex(trigger_block, r"(?m)^\s{2}workflow_dispatch:")
        self.assertNotRegex(trigger_block, r"(?m)^\s{2}push:")
        self.assertNotRegex(trigger_block, r"(?m)^\s{2}schedule:")

    def test_weekly_quota_rejection_stops_before_retry_or_sleep(self):
        start = self.source.index('PUSH_LOG="$RUNNER_TEMP/kaggle-kernel-push.log"')
        end = self.source.index('if [[ "$pushed" -ne 1 ]]; then', start)
        submit_loop = self.source[start:end]
        self.assertIn("maximum weekly GPU quota", submit_loop.lower())
        self.assertIn("weekly GPU quota", submit_loop)
        self.assertRegex(submit_loop, r"(?s)if grep .*weekly GPU quota.*?exit 1\s+fi")
        self.assertLess(
            submit_loop.index('exit 1'),
            submit_loop.index('sleep 60'),
            "quota exhaustion must exit before any retry delay",
        )

    def test_retry_logging_does_not_echo_raw_kaggle_response(self):
        start = self.source.index('PUSH_LOG="$RUNNER_TEMP/kaggle-kernel-push.log"')
        end = self.source.index('if [[ "$pushed" -ne 1 ]]; then', start)
        submit_loop = self.source[start:end]
        self.assertIn('>"$PUSH_LOG" 2>&1', submit_loop)
        self.assertNotRegex(submit_loop, r"(?m)^\s*(cat|tail)\s+.*PUSH_LOG")


if __name__ == "__main__":
    unittest.main()
