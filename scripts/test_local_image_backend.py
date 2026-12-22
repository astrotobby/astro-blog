"""Contract tests for the opt-in local sd.cpp media backend.

Run from the repository root:
    python scripts/test_local_image_backend.py
"""
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from PIL import Image
import local_image_backend as backend


class LocalImageBackendTests(unittest.TestCase):
    def test_backend_is_disabled_without_pipeline_flag(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(backend.pipeline_from_environment())

    def test_shortform_requires_both_shortform_marker_and_own_enable_flag(self):
        with patch.dict(os.environ, {
            "BLOG2VIDEO_SHORTFORM_ONLY": "true",
            "AI_GEMS_LONGFORM_SDCPP_ENABLED": "true",
        }, clear=True):
            self.assertIsNone(backend.pipeline_from_environment())
        with patch.dict(os.environ, {
            "BLOG2VIDEO_SHORTFORM_ONLY": "true",
            "BLOG2VIDEO_SDCPP_ENABLED": "true",
            "AI_GEMS_LONGFORM_SDCPP_ENABLED": "true",
        }, clear=True):
            self.assertEqual(backend.pipeline_from_environment(), "blog2video")

    def test_longform_uses_its_own_flag(self):
        with patch.dict(os.environ, {
            "AI_GEMS_LONGFORM_SDCPP_ENABLED": "true",
        }, clear=True):
            self.assertEqual(backend.pipeline_from_environment(), "ai_gems_longform")

    def test_dimensions_preserve_portrait_and_landscape_orientation(self):
        self.assertEqual(backend.generation_dimensions(1080, 1920, 768), (448, 768))
        landscape = backend.generation_dimensions(1920, 1080, 768)
        self.assertGreater(landscape[0], landscape[1])
        self.assertLessEqual(max(landscape), 768)
        self.assertEqual(landscape[0] % 64, 0)
        self.assertEqual(landscape[1] % 64, 0)

    def test_sd_cli_receives_model_prompt_dimensions_seed_and_writes_verified_png(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            binary = root / "sd-cli"
            model = root / "dreamshaper.safetensors"
            binary.write_bytes(b"mock executable")
            model.write_bytes(b"mock model")
            output_base = root / "scene.jpg"
            observed = {}

            def fake_run(command, **kwargs):
                observed["command"] = command
                observed["kwargs"] = kwargs
                png_path = Path(command[command.index("-o") + 1])
                Image.new("RGB", (448, 768), (90, 110, 130)).save(png_path, format="PNG")
                return subprocess.CompletedProcess(command, 0, "generated", "")

            env = {
                "BLOG2VIDEO_SHORTFORM_ONLY": "true",
                "BLOG2VIDEO_SDCPP_ENABLED": "true",
                "BLOG2VIDEO_SDCPP_BINARY": str(binary),
                "BLOG2VIDEO_SDCPP_MODEL": str(model),
                "BLOG2VIDEO_SDCPP_STEPS": "12",
                "BLOG2VIDEO_SDCPP_MAX_DIMENSION": "768",
                "BLOG2VIDEO_SDCPP_SAMPLING_METHOD": "lcm",
                "BLOG2VIDEO_SDCPP_SCHEDULER": "lcm",
            }
            with patch.dict(os.environ, env, clear=True), patch.object(
                backend.subprocess, "run", side_effect=fake_run
            ):
                result = backend.generate_scene_image(
                    " A cinematic scene   with a laptop ", output_base,
                    1080, 1920, 12345, "blog2video",
                )

            self.assertIsNotNone(result)
            image_path, source = result
            self.assertEqual(image_path.suffix, ".png")
            self.assertTrue(image_path.is_file())
            self.assertEqual(source["provider"], "sd.cpp-local")
            self.assertEqual(source["pipeline"], "blog2video")
            command = observed["command"]
            self.assertEqual(command[command.index("-m") + 1], str(model.resolve()))
            self.assertEqual(command[command.index("-p") + 1], "A cinematic scene with a laptop")
            self.assertIn("-n", command)
            self.assertIn("watermark", command[command.index("-n") + 1])
            self.assertIn("repeated template", command[command.index("-n") + 1])
            self.assertEqual(command[command.index("-o") + 1], str(image_path.resolve()))
            self.assertEqual(command[command.index("--steps") + 1], "12")
            self.assertEqual(command[command.index("-H") + 1], "768")
            self.assertEqual(command[command.index("-W") + 1], "448")
            self.assertEqual(command[command.index("--seed") + 1], "12345")
            self.assertEqual(command[command.index("--sampling-method") + 1], "lcm")
            self.assertEqual(command[command.index("--scheduler") + 1], "lcm")
            self.assertFalse(observed["kwargs"].get("shell", False))

    def test_prepare_script_expands_prefix_and_environment_variables(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            binary = root / "sd-cli"
            model = root / "model.gguf"
            output = root / "github-output.txt"
            binary.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
            binary.chmod(0o755)
            model.write_bytes(b"test-model")
            environment = os.environ.copy()
            environment.update({
                "AI_GEMS_LONGFORM_SDCPP_BINARY": str(binary),
                "AI_GEMS_LONGFORM_SDCPP_MODEL": str(model),
                "SDCPP_CACHE_DIR": str(root / "cache"),
                "GITHUB_OUTPUT": str(output),
            })
            script = ROOT / "scripts" / "prepare_local_image_backend.sh"
            result = subprocess.run(
                ["bash", str(script), "AI_GEMS_LONGFORM"],
                cwd=ROOT,
                env=environment,
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            values = dict(
                line.split("=", 1)
                for line in output.read_text(encoding="utf-8").splitlines()
            )
            self.assertEqual(values["binary"], str(binary.resolve()))
            self.assertEqual(values["model"], str(model.resolve()))
            self.assertIn("sd.cpp backend prepared for AI_GEMS_LONGFORM", result.stdout)

    def test_enabled_backend_fails_closed_when_binary_or_model_are_missing(self):
        with patch.dict(os.environ, {
            "BLOG2VIDEO_SHORTFORM_ONLY": "true",
            "BLOG2VIDEO_SDCPP_ENABLED": "true",
            "BLOG2VIDEO_SDCPP_BINARY": "/definitely/missing/sd-cli",
            "BLOG2VIDEO_SDCPP_MODEL": "/definitely/missing/model.safetensors",
        }, clear=True):
            with self.assertRaisesRegex(FileNotFoundError, "executable"):
                backend.generate_scene_image("test", "/tmp/backend-test.jpg", 512, 768, 1, "blog2video")


if __name__ == "__main__":
    unittest.main()
