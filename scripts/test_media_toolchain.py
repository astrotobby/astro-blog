"""Offline regression tests for optional local media utilities."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import media_toolchain  # noqa: E402


class MediaToolchainTests(unittest.TestCase):
    def test_optional_tool_report_does_not_require_tools_to_be_installed(self):
        with patch.object(media_toolchain, "_which", side_effect=lambda *names: None):
            report = media_toolchain.optional_tool_report()
        self.assertEqual(
            report,
            {
                "auto_editor": False,
                "whisper_cpp": False,
                "demucs": False,
                "piper": False,
                "concat": False,
            },
        )

    def test_auto_editor_writes_to_a_separate_output_and_preserves_input(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.mp4"
            output = Path(directory) / "edited.mp4"
            source.write_bytes(b"source-data")
            def fake_run(command, **kwargs):
                output.write_bytes(b"x" * 2048)
                return None
            with patch.object(media_toolchain, "_which", return_value="auto-editor"):
                with patch.object(media_toolchain.subprocess, "run", side_effect=fake_run) as run:
                    result = media_toolchain.auto_edit_silence(source, output)
            self.assertEqual(result, output.resolve())
            self.assertEqual(source.read_bytes(), b"source-data")
            self.assertTrue(output.is_file())
            self.assertIn("--output", run.call_args.args[0])

    def test_auto_editor_rejects_in_place_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "source.mp4"
            source.write_bytes(b"source")
            with patch.object(media_toolchain, "_which", return_value="auto-editor"):
                with self.assertRaisesRegex(ValueError, "separate file"):
                    media_toolchain.auto_edit_silence(source, source)


if __name__ == "__main__":
    unittest.main()
