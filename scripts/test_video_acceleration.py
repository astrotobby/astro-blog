"""Offline regression tests for FFmpeg hardware encoder selection."""
from __future__ import annotations

import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import generate_video  # noqa: E402


class FFmpegAccelerationTests(unittest.TestCase):
    def setUp(self):
        generate_video._VIDEO_ENCODER_CACHE.clear()

    def tearDown(self):
        generate_video._VIDEO_ENCODER_CACHE.clear()

    def test_auto_mode_uses_working_hardware_encoder(self):
        calls = []
        def fake_run(command, **kwargs):
            calls.append(command)
            if "h264_nvenc" in command:
                return SimpleNamespace(returncode=0, stderr=b"")
            return SimpleNamespace(returncode=1, stderr=b"not supported")
        with patch.dict("os.environ", {"VIDEO_ENCODER": "auto"}, clear=False):
            with patch.object(generate_video.subprocess, "run", side_effect=fake_run):
                selected = generate_video._select_video_encoder()
        self.assertEqual(selected, "h264_nvenc")
        self.assertEqual(len(calls), 1)

    def test_requested_hardware_encoder_falls_back_to_cpu_when_probe_fails(self):
        def fake_run(command, **kwargs):
            return SimpleNamespace(returncode=1, stderr=b"no gpu device")
        with patch.dict("os.environ", {"VIDEO_ENCODER": "nvidia"}, clear=False):
            with patch.object(generate_video.subprocess, "run", side_effect=fake_run):
                selected = generate_video._select_video_encoder()
        self.assertEqual(selected, "libx264")

    def test_cpu_mode_skips_hardware_probe(self):
        with patch.dict("os.environ", {"VIDEO_ENCODER": "cpu"}, clear=False):
            with patch.object(generate_video.subprocess, "run") as run:
                selected = generate_video._select_video_encoder()
        self.assertEqual(selected, "libx264")
        run.assert_not_called()

    def test_quality_arguments_are_encoder_specific(self):
        nvenc = generate_video._encoder_quality_args("h264_nvenc", "final")
        qsv = generate_video._encoder_quality_args("h264_qsv", "final")
        cpu = generate_video._encoder_quality_args("libx264", "final")
        self.assertIn("h264_nvenc", nvenc)
        self.assertIn("h264_qsv", qsv)
        self.assertIn("libx264", cpu)
        self.assertIn("slow", cpu)


if __name__ == "__main__":
    unittest.main()
