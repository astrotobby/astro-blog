"""Unit tests for the LTX-2.5 hardware readiness classifier."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ltx25_preflight import assess_hardware


class Ltx25PreflightTests(unittest.TestCase):
    def test_single_32_gib_gpu_meets_official_minimum_with_ram_and_disk(self):
        result = assess_hardware([40.0], 64.0, 200.0)
        self.assertEqual(result["classification"], "official_minimum_met")
        self.assertTrue(result["official_minimum_met"])
        self.assertFalse(result["community_dual_gpu_trial_candidate"])

    def test_two_t4_class_gpus_are_only_a_manual_community_candidate(self):
        result = assess_hardware([15.0, 15.0], 40.0, 120.0)
        self.assertEqual(result["classification"], "community_dual_gpu_trial_candidate")
        self.assertFalse(result["official_minimum_met"])
        self.assertTrue(result["community_dual_gpu_trial_candidate"])
        self.assertFalse(result["production_enabled"])
        self.assertFalse(result["publishing_enabled"])

    def test_t4_without_second_gpu_is_not_ready(self):
        result = assess_hardware([15.0], 40.0, 120.0)
        self.assertEqual(result["classification"], "not_ready")

    def test_gpu_alone_does_not_override_low_ram_or_disk(self):
        result = assess_hardware([40.0], 16.0, 40.0)
        self.assertEqual(result["classification"], "not_ready")
        self.assertFalse(result["official_minimum_met"])
        self.assertEqual(len(result["blockers"]), 2)

    def test_no_gpu_fails_closed(self):
        result = assess_hardware([], 64.0, 200.0)
        self.assertEqual(result["classification"], "not_ready")
        self.assertIn("No NVIDIA CUDA GPU is visible.", result["blockers"])


if __name__ == "__main__":
    unittest.main()
