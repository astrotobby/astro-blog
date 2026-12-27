"""Offline tests for the tool registry and optional WhisperX adapter."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import video_toolchain  # noqa: E402


EXPECTED_REPOSITORIES = {
    "heygen-com/hyperframes", "remotion-dev/remotion", "remotion-dev/skills",
    "Remocn/remocn", "kelano86/desktop-kit", "mirage-hq/Tesseract",
    "storytold/artcraft", "storytold/craft-anything", "Forward-Future/scarlet",
    "FFmpeg/FFmpeg", "SYSTRAN/faster-whisper", "m-bain/whisperX",
    "cth9191/animate", "ahujasid/mcp-for-blender", "yt-dlp/yt-dlp",
    "Panniantong/Agent-Reach", "JuneYaooo/rea-video", "morluto/rea",
    "obsproject/obs-studio", "pingdotgg/t3code", "anomalyco/opencode",
    "trycua/cua", "WyattBlue/auto-editor", "ggml-org/whisper.cpp",
    "Breakthrough/PySceneDetect", "vvigot/demucs", "OHF-Voice/piper1-gpl",
    "kajisho5/ffmpeg-skill", "jub0t/Concat", "groq/groq-python",
    "ContentStudio API", "VEED API", "Experiential Labs OpenAI-compatible API",
}


class VideoToolRegistryTests(unittest.TestCase):
    def test_every_requested_repository_is_registered_once(self):
        registry = video_toolchain.load_registry()
        repositories = [row["repository"] for row in registry["tools"]]
        self.assertEqual(len(repositories), 33)
        self.assertEqual(set(repositories), EXPECTED_REPOSITORIES)
        self.assertEqual(len(repositories), len(set(repositories)))

    def test_ffmpeg_fallback_and_optional_alignment_routes(self):
        registry = video_toolchain.load_registry()
        by_id = {row["id"]: row for row in registry["tools"]}
        self.assertEqual(by_id["ffmpeg"]["route"], "required_core")
        self.assertEqual(by_id["faster-whisper"]["route"], "required_fallback")
        self.assertEqual(by_id["whisperx"]["route"], "optional_quality_upgrade")

    def test_strict_longform_rejects_graphic_placeholders(self):
        registry = video_toolchain.load_registry()
        by_id = {row["id"]: row for row in registry["tools"]}
        self.assertEqual(by_id["hyperframes"]["longform_usage"], "prohibited_as_visual_asset")
        self.assertEqual(by_id["remotion"]["longform_usage"], "only_when_format_explicitly_allows_code_animation")
        self.assertEqual(by_id["blender-mcp"]["longform_usage"], "synthetic_assets_only_when_explicitly_allowed")
        self.assertIn("unique, licensed, visibly moving real-world video footage",
                      registry["policy"]["strict_longform_visuals"])

    def test_new_media_and_provider_tools_are_registered_with_expected_routes(self):
        registry = video_toolchain.load_registry()
        by_id = {row["id"]: row for row in registry["tools"]}
        self.assertEqual(by_id["groq"]["route"], "optional_text_provider_fallback")
        self.assertEqual(by_id["experiential-labs"]["route"], "optional_free_text_provider_fallback")
        self.assertEqual(by_id["contentstudio"]["route"], "optional_mcp_text_provider_and_external_api")
        self.assertIn("CONTENTSTUDIO_AI_TEXT_ENABLED=true", by_id["contentstudio"]["decision"])
        self.assertEqual(by_id["veed"]["route"], "optional_credit_metered_api")
        self.assertEqual(by_id["auto-editor"]["longform_usage"], "excluded_from_strict_longform")
        self.assertEqual(by_id["pyscenedetect"]["longform_usage"], "read_only_scene_analysis")
        self.assertEqual(by_id["piper"]["longform_usage"], "excluded_from_strict_longform_voice")

    def test_env_probe_reports_only_presence_not_secret_value(self):
        with patch.dict("os.environ", {"TOOL_API_KEY_TEST": "configured-secret"}, clear=False):
            self.assertTrue(video_toolchain._probe({"id": "test", "probe": "env:TOOL_API_KEY_TEST"}))
        with patch.dict("os.environ", {"TOOL_API_KEY_TEST": ""}, clear=False):
            self.assertFalse(video_toolchain._probe({"id": "test", "probe": "env:TOOL_API_KEY_TEST"}))

    def test_strict_longform_includes_safe_optional_tools_but_excludes_editors_and_voice_substitutes(self):
        plan = video_toolchain.build_production_plan("strict-longform")
        selected = {row["id"] for row in plan["selected_tools"]}
        for tool_id in {"groq", "experiential-labs", "veed", "contentstudio", "pyscenedetect", "whisper-cpp", "ffmpeg-skill"}:
            self.assertIn(tool_id, selected)
        for tool_id in {"auto-editor", "demucs", "piper", "concat"}:
            self.assertNotIn(tool_id, selected)

    def test_shortform_plan_contains_optional_media_utilities(self):
        plan = video_toolchain.build_production_plan("shortform")
        selected = {row["id"] for row in plan["selected_tools"]}
        for tool_id in {"auto-editor", "demucs", "piper", "concat", "groq", "experiential-labs", "contentstudio", "veed", "whisper-cpp", "pyscenedetect"}:
            self.assertIn(tool_id, selected)

    def test_core_preflight_requires_ffmpeg_and_ffprobe_only(self):
        with patch.object(video_toolchain.shutil, "which",
                           side_effect=lambda name: "C:/tools/" + name if name in {"ffmpeg", "ffprobe"} else None):
            report = video_toolchain.runtime_report()
        self.assertTrue(report["core_ready"])
        self.assertEqual(report["missing_core"], [])


    def test_strict_longform_plan_excludes_synthetic_visual_tools(self):
        with patch.dict("os.environ", {"WHISPERX_ENABLED": "false"}, clear=False):
            plan = video_toolchain.build_production_plan("strict-longform")
        selected = {row["id"] for row in plan["selected_tools"]}
        self.assertTrue(plan["strict_real_footage_only"])
        self.assertIn("ffmpeg", selected)
        self.assertIn("faster-whisper", selected)
        self.assertNotIn("whisperx", selected)
        for tool_id in {"hyperframes", "remotion", "desktop-kit", "artcraft", "animate", "blender-mcp"}:
            self.assertNotIn(tool_id, selected)
        self.assertIn("hyperframes", plan["excluded_synthetic_visual_tools"])

    def test_shortform_plan_routes_optional_motion_tools(self):
        plan = video_toolchain.build_production_plan("shortform")
        selected = {row["id"] for row in plan["selected_tools"]}
        self.assertFalse(plan["strict_real_footage_only"])
        self.assertIn("ffmpeg", selected)
        self.assertIn("hyperframes", selected)
        self.assertIn("remotion", selected)
        self.assertIn("artcraft", selected)

    def test_whisperx_only_enters_plan_when_explicitly_enabled(self):
        with patch.dict("os.environ", {"WHISPERX_ENABLED": "true"}, clear=False):
            plan = video_toolchain.build_production_plan("strict-longform")
        selected = {row["id"] for row in plan["selected_tools"]}
        self.assertIn("whisperx", selected)
        self.assertEqual(plan["word_timing_order"],
                         ["native_tts_alignment", "whisperx", "faster-whisper"])


class WhisperXAdapterTests(unittest.TestCase):
    def test_aligned_words_are_normalized_and_punctuation_is_joined(self):
        fake_model = SimpleNamespace(
            transcribe=lambda audio, batch_size, language: {
                "language": "en",
                "segments": [{"text": "Hello, world."}],
            }
        )
        fake_whisperx = SimpleNamespace(
            load_audio=lambda path: "audio-data",
            load_model=lambda name, device, compute_type: fake_model,
            load_align_model=lambda language_code, device: ("align-model", {"language": language_code}),
            align=lambda segments, align_model, metadata, audio, device, return_char_alignments: {
                "segments": [{
                    "words": [
                        {"word": "Hello", "start": 0.1, "end": 0.4},
                        {"word": ",", "start": 0.41, "end": 0.43},
                        {"word": "world", "start": 0.5, "end": 0.8},
                        {"word": ".", "start": 0.81, "end": 0.82},
                        {"word": "bad", "start": None, "end": None},
                    ]
                }]
            },
        )
        with patch.dict(sys.modules, {"whisperx": fake_whisperx}):
            with patch.dict("os.environ", {
                "WHISPERX_DEVICE": "cpu",
                "WHISPERX_MODEL": "base",
                "WHISPERX_LANGUAGE": "en",
                "WHISPERX_BATCH_SIZE": "2",
            }, clear=False):
                words = video_toolchain.transcribe_with_whisperx("voice.wav")
        self.assertEqual(words, [
            {"text": "Hello,", "start": 0.1, "end": 0.43},
            {"text": "world.", "start": 0.5, "end": 0.82},
        ])

    def test_invalid_batch_size_fails_before_model_loading(self):
        fake_whisperx = SimpleNamespace()
        with patch.dict(sys.modules, {"whisperx": fake_whisperx}):
            with patch.dict("os.environ", {"WHISPERX_BATCH_SIZE": "99"}, clear=False):
                with self.assertRaisesRegex(ValueError, "between 1 and 32"):
                    video_toolchain.transcribe_with_whisperx("voice.wav")


if __name__ == "__main__":
    unittest.main()
