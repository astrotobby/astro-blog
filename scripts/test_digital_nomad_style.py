"""Regression tests for the DIJITOL NOMAD animated tech-explainer profile."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import digital_nomad_style  # noqa: E402


class DigitalNomadStyleTests(unittest.TestCase):
    def test_profile_yaml_loads_and_preserves_channel_contract(self):
        profile = digital_nomad_style.load_profile()
        self.assertEqual(profile["profile_id"], "dijitol_nomad_animated_tech_explainer")
        self.assertIn("artificial intelligence", profile["channel_niche"])
        self.assertEqual(profile["video_format"]["minimum_duration_seconds"], 600)
        self.assertEqual(profile["video_format"]["maximum_duration_seconds"], 900)
        self.assertEqual(profile["visual_style"]["audio"]["narration_voice_locked"], "en-US-AndrewNeural")
        self.assertIn("full-frame, licensed, genuinely moving real-world video footage",
                      profile["visual_style"]["base_visual_requirement"])

    def test_editorial_directive_preserves_ai_technology_niche(self):
        directive = digital_nomad_style.editorial_directive()
        self.assertIn("DIJITOL NOMAD", directive)
        self.assertIn("AI", directive)
        self.assertIn("do not invent", directive.lower())
        self.assertIn("mini-payoff", directive)
        self.assertIn("10 minutes", directive)

    def test_overlays_are_sparse_and_created_only_for_usable_scenes(self):
        prompts = [
            "scene_type:HOOK|kb:punch|dur:1.0|beat:An agent takes control of a real developer workflow",
            "scene_type:EXPLAIN|kb:pan_left|dur:1.0|beat:An API connects the model to a code editor",
            "scene_type:DATA|kb:static|dur:1.0|stat:42 percent|beat:Measured result from the report",
            "scene_type:PAYOFF|kb:zoom|dur:1.0|beat:Developers keep approval over high impact actions",
        ]
        windows = [(0, 22), (22, 50), (50, 80), (80, 112)]
        with tempfile.TemporaryDirectory() as directory:
            filters = digital_nomad_style.build_overlay_filters(
                prompts, windows, 1920, 1080, directory, enabled=True, max_overlays=2
            )
            self.assertEqual(len(filters), 8)
            self.assertTrue(all("enable=" in item for item in filters))
            labels = sorted(Path(directory).glob("dn_explainer_callout_*.txt"))
            self.assertEqual(len(labels), 2)
            self.assertTrue(any("AGENT TAKES CONTROL" in item.read_text() for item in labels))
            self.assertTrue(any("42 PERCENT" in item.read_text() for item in labels))
            self.assertTrue(all("0xFFFDF7" in item for item in filters))

    def test_overlays_are_disabled_without_scene_data(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertEqual(
                digital_nomad_style.build_overlay_filters([], [], 1920, 1080, directory),
                [],
            )
            self.assertEqual(
                digital_nomad_style.build_overlay_filters(
                    ["scene_type:HOOK|beat:An agent is working"],
                    [(0, 20)], 1920, 1080, directory, enabled=False,
                ),
                [],
            )


if __name__ == "__main__":
    unittest.main()
