"""Unit tests for Chatterbox-Turbo voice-clone integration and Edge TTS fallback."""
from __future__ import annotations

import base64
import os
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import chatterbox_cli  # noqa: E402
import generate_video  # noqa: E402
import longform_pipeline  # noqa: E402
import voice_clone  # noqa: E402


class NarratorModeResolutionTests(unittest.TestCase):
    def _clean_env(self):
        return {
            "NARRATOR": "",
            "NARRATOR_ASTROTOBBY": "",
            "NARRATOR_DIGITAL_NOMAD": "",
            "VOICE_CLONE_REF_B64": "",
            "VOICE_CLONE_REF_B64_1": "",
            "VOICE_CLONE_REF_B64_2": "",
            "VOICE_CLONE_REF_B64_ASTROTOBBY": "",
            "VOICE_CLONE_REF_B64_DIGITAL_NOMAD": "",
            "VOICE_CLONE_REFERENCE_PATH": "",
            "VOICE_CLONE_REFERENCE_PATH_ASTROTOBBY": "",
            "VOICE_CLONE_REFERENCE_PATH_DIGITAL_NOMAD": "",
        }

    def test_auto_defaults_to_edge_when_no_reference(self):
        with patch.dict(os.environ, self._clean_env(), clear=False):
            mode, _reason = voice_clone.resolve_narrator_mode("astrotobby", {"voice": {}})
        self.assertEqual(mode, "edge")

    def test_auto_activates_voice_clone_when_b64_secret_present(self):
        env_map = self._clean_env()
        env_map["VOICE_CLONE_REF_B64"] = base64.b64encode(b"x" * 2048).decode("ascii")
        with patch.dict(os.environ, env_map, clear=False):
            mode_a, _ = voice_clone.resolve_narrator_mode("astrotobby", {"voice": {}})
            mode_d, _ = voice_clone.resolve_narrator_mode("digital_nomad", {"voice": {}})
        self.assertEqual(mode_a, "voice_clone")
        self.assertEqual(mode_d, "voice_clone")

    def test_per_channel_override_beats_global_narrator(self):
        env_map = self._clean_env()
        env_map["NARRATOR"] = "voice_clone"
        env_map["NARRATOR_DIGITAL_NOMAD"] = "edge"
        with patch.dict(os.environ, env_map, clear=False):
            mode_a, _ = voice_clone.resolve_narrator_mode("astrotobby", {"voice": {}})
            mode_d, _ = voice_clone.resolve_narrator_mode("digital_nomad", {"voice": {}})
        self.assertEqual(mode_a, "voice_clone")
        self.assertEqual(mode_d, "edge")

    def test_configure_reliable_longform_render_enables_clone_when_secret_present(self):
        env_map = self._clean_env()
        env_map["VOICE_CLONE_REF_B64"] = base64.b64encode(b"x" * 2048).decode("ascii")
        cfg = {"voice": {}, "video": {}, "influencer": {}}
        with patch.dict(os.environ, env_map, clear=False):
            out = longform_pipeline.configure_reliable_longform_render(cfg, channel="digital_nomad")
        self.assertEqual(out["voice"]["provider"], "chatterbox")
        self.assertTrue(out["voice"]["clone"])
        self.assertFalse(out["voice"]["clone_required"])
        self.assertEqual(out["voice"]["name"], "en-US-AndrewNeural")
        self.assertEqual(out["voice"]["channel"], "digital_nomad")
        self.assertTrue(out["video"]["require_male_voice"])


class ChunkingTests(unittest.TestCase):
    def test_split_narration_chunks_preserves_all_words_and_pauses(self):
        text = (
            "First sentence has enough words to matter. Second sentence keeps the pace moving! "
            "Third sentence asks a direct question?\n\n"
            "New paragraph starts cleanly and continues with a long explanation that includes "
            "multiple clauses, clear cause and effect, and concrete numbers for viewers."
        )
        chunks = chatterbox_cli.split_narration_chunks(text, max_chars=90)
        self.assertGreaterEqual(len(chunks), 3)
        rejoined = " ".join(c[0] for c in chunks)
        self.assertEqual(rejoined.split(), text.split())
        self.assertEqual(chunks[-1][1], 0.0)
        self.assertTrue(any(pause == 0.30 for _t, pause in chunks[:-1]))


class VoiceCloneSynthesisAndFallbackTests(unittest.TestCase):
    def test_make_voice_uses_chatterbox_when_enabled_even_with_require_male_voice(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = {
                "voice": {
                    "provider": "chatterbox",
                    "name": "en-US-AndrewNeural",
                    "rate": "+0%",
                    "pitch": "+0Hz",
                    "clone": True,
                    "clone_required": False,
                    "channel": "astrotobby",
                    "kokoro": {"enabled": False},
                    "voicestudio": {"enabled": False},
                },
                "video": {"require_male_voice": True},
            }

            def fake_synth(_text, out_path, _cfg, channel=None):
                self.assertEqual(channel, "astrotobby")
                p = Path(out_path)
                p.write_bytes(b"RIFF" + b"0" * 4096)
                return p

            with (
                patch.object(generate_video, "OUT", tmp_path),
                patch.object(voice_clone, "synthesize", side_effect=fake_synth),
                patch.object(generate_video, "ffprobe_duration", return_value=14.2),
            ):
                audio, duration, timings, provider = generate_video.make_voice(
                    "Hello from the cloned narrator.", cfg
                )
            self.assertEqual(provider, "chatterbox")
            self.assertEqual(duration, 14.2)
            self.assertIsNone(timings)
            self.assertTrue(Path(audio).is_file())

    def test_make_voice_falls_back_to_edge_when_chatterbox_fails(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = {
                "voice": {
                    "provider": "chatterbox",
                    "name": "en-US-AndrewNeural",
                    "rate": "+0%",
                    "pitch": "+0Hz",
                    "clone": True,
                    "clone_required": False,
                    "kokoro": {"enabled": False},
                    "voicestudio": {"enabled": False},
                },
                "video": {"require_male_voice": True},
            }

            async def fake_edge(_text, voice_name, _rate, _pitch, out_path):
                self.assertEqual(voice_name, "en-US-AndrewNeural")
                Path(out_path).write_bytes(b"edge-audio" * 300)
                return [{"text": "Fallback", "start": 0.0, "end": 0.5}]

            with (
                patch.object(generate_video, "OUT", tmp_path),
                patch.object(voice_clone, "synthesize", return_value=None),
                patch.object(generate_video, "_tts", new=fake_edge),
                patch.object(generate_video, "ffprobe_duration", return_value=9.5),
            ):
                audio, duration, timings, provider = generate_video.make_voice(
                    "Fallback narration test.", cfg
                )
            self.assertEqual(provider, "edge-tts")
            self.assertEqual(duration, 9.5)
            self.assertEqual(len(timings), 1)
            self.assertTrue(Path(audio).is_file())

    def test_split_b64_secret_decodes_and_cleans_up_temp_dir(self):
        payload = base64.b64encode(b"OggS" + b"A" * 2048).decode("ascii")
        mid = len(payload) // 2
        with TemporaryDirectory() as tmp:
            out_wav = Path(tmp) / "out.wav"
            seen_work_dirs: list[Path] = []

            def fake_run(cmd, **_kwargs):
                if "ffmpeg" in str(cmd[0]):
                    ref_out = Path(cmd[-1])
                    ref_out.write_bytes(b"RIFF" + b"1" * 4096)
                    seen_work_dirs.append(ref_out.parent)
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                # chatterbox_cli invocation
                out_arg = Path(cmd[4])
                out_arg.write_bytes(b"RIFF" + b"2" * 4096)
                return SimpleNamespace(returncode=0, stdout="", stderr="[chatterbox] ok\n")

            with (
                patch.dict(
                    os.environ,
                    {
                        "VOICE_CLONE_REF_B64": "",
                        "VOICE_CLONE_REF_B64_1": payload[:mid],
                        "VOICE_CLONE_REF_B64_2": payload[mid:],
                    },
                    clear=False,
                ),
                patch.object(voice_clone, "_chatterbox_python", return_value=Path(sys.executable)),
                patch.object(voice_clone.shutil, "which", return_value="/usr/bin/ffmpeg"),
                patch.object(voice_clone.subprocess, "run", side_effect=fake_run),
            ):
                res = voice_clone.synthesize("Test split secret.", out_wav, {"voice": {}})

            self.assertEqual(res, out_wav)
            self.assertTrue(out_wav.is_file())
            self.assertEqual(len(seen_work_dirs), 1)
            self.assertFalse(seen_work_dirs[0].exists())


if __name__ == "__main__":
    unittest.main()
