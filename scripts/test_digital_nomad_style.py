"""Regression tests for the DIJITOL NOMAD animated tech-explainer profile."""
from __future__ import annotations

import sys
import tempfile
import unittest
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import digital_nomad_style  # noqa: E402


class DigitalNomadStyleTests(unittest.TestCase):
    def test_profile_yaml_loads_and_preserves_channel_contract(self):
        profile = digital_nomad_style.load_profile()
        self.assertEqual(profile["profile_id"], "dijitol_nomad_animated_tech_explainer")
        self.assertIn("AI tools", profile["channel_niche"])
        self.assertIn("AI agents", profile["channel_niche"])
        self.assertIn("automation workflows", profile["channel_niche"])
        self.assertIn("digital business", profile["channel_niche"])
        self.assertEqual(profile["video_format"]["minimum_duration_seconds"], 300)
        self.assertEqual(profile["video_format"]["maximum_duration_seconds"], 600)
        self.assertTrue(any("en-US-AndrewNeural" in item for item in profile["visual_style"]["audio"]))
        self.assertIn("full-frame, licensed, genuinely moving real-world video footage",
                      profile["visual_style"]["base_visual_requirement"])

    def test_editorial_directive_preserves_ai_technology_niche(self):
        directive = digital_nomad_style.editorial_directive()
        self.assertIn("DIJITOL NOMAD", directive)
        self.assertIn("AI", directive)
        self.assertIn("never invent", directive.lower())
        self.assertIn("mini-payoff", directive)
        self.assertIn("15-second curiosity", directive)
        self.assertIn("90 seconds", directive)
        self.assertIn("5–10", directive)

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
            self.assertTrue(any("0xFFFDF7" in item for item in filters))

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is not installed")
    def test_generated_doodle_callouts_render_in_a_real_ffmpeg_filter_graph(self):
        prompt = "scene_type:HOOK|kb:punch|dur:1.0|beat:An AI agent controls a verified developer workflow"
        with tempfile.TemporaryDirectory() as directory:
            filters = digital_nomad_style.build_overlay_filters(
                [prompt], [(0, 7)], 640, 360, directory, enabled=True, max_overlays=1
            )
            self.assertEqual(len(filters), 4)
            output = Path(directory) / "dijitol-style-smoke.mp4"
            command = [
                shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                "-f", "lavfi", "-i", "color=c=0x243244:s=640x360:r=25:d=7",
                "-vf", ",".join(filters + ["format=yuv420p"]),
                "-an", "-c:v", "libx264", "-preset", "ultrafast",
                "-pix_fmt", "yuv420p", "-t", "7", str(output),
            ]
            subprocess.run(
                command, cwd=directory, check=True, capture_output=True,
                text=True, timeout=60,
            )
            self.assertTrue(output.is_file())
            self.assertGreater(output.stat().st_size, 10_000)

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
