"""Unit tests for the approved F5-TTS YouTube master voice."""
from __future__ import annotations

import hashlib
import json
import sys
import unittest
import wave
from array import array
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import generate_video  # noqa: E402
import longform_pipeline  # noqa: E402
import repair_longform_visuals  # noqa: E402
import tts_f5  # noqa: E402


def _write_tone(path: Path, *, rate: int = 24000, seconds: float = 0.4, value: int = 1200) -> None:
    n = int(rate * seconds)
    samples = array("h", [value] * n)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(samples.tobytes())


class MasterVoiceConfigTests(unittest.TestCase):
    def test_committed_reference_wav_is_untouched_slice(self):
        path = tts_f5.reference_audio_path()
        self.assertTrue(path.is_file())
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertEqual(digest, tts_f5.REF_AUDIO_SHA256)
        with wave.open(str(path), "rb") as wav:
            self.assertEqual(wav.getnchannels(), 2)
            self.assertEqual(wav.getsampwidth(), 2)
            self.assertEqual(wav.getframerate(), 48000)
            self.assertEqual(wav.getnframes(), 492000)
            self.assertAlmostEqual(wav.getnframes() / wav.getframerate(), 10.25, places=2)

    def test_approved_settings_match_master_voice_config(self):
        cfg = json.loads(tts_f5.master_config_path().read_text(encoding="utf-8"))
        settings = tts_f5.approved_settings()
        self.assertEqual(cfg["engine"], "f5-tts")
        self.assertEqual(cfg["model"], "F5TTS_v1_Base")
        self.assertEqual(settings["model"], "F5TTS_v1_Base")
        self.assertEqual(settings["ref_text"], cfg["ref_text"])
        self.assertEqual(
            settings["ref_text"],
            "I want it to be as charismatic as I am right now, as the way you can hear it. "
            "This voice is so confident and so charismatic. So I want you to use this voice.",
        )
        self.assertEqual(settings["speed"], 1.12)
        self.assertEqual(settings["nfe_step"], 48)
        self.assertEqual(settings["cfg_strength"], 2.5)
        self.assertEqual(settings["seed"], 42)
        self.assertIs(settings["remove_silence"], True)
        self.assertEqual(cfg["params"]["remove_silence"], True)
        self.assertEqual(cfg["params"]["speed"], 1.12)
        self.assertEqual(cfg["audio_filters"], "none")
        self.assertEqual(settings["crossfade_seconds"], 0.015)
        self.assertEqual(settings["max_internal_pause_seconds"], 0.16)
        self.assertEqual(cfg["pacing"]["crossfade_seconds"], 0.015)
        self.assertEqual(cfg["pacing"]["max_internal_pause_seconds"], 0.16)
        self.assertEqual(tts_f5.CROSSFADE_SECONDS, 0.015)
        self.assertEqual(tts_f5.MAX_INTERNAL_PAUSE_SECONDS, 0.16)
        self.assertEqual(tts_f5.DEFAULT_MAX_CHARS, 280)
        self.assertEqual(cfg["source_sha256"], tts_f5.SOURCE_SHA256)
        self.assertEqual(settings["ref_audio"], tts_f5.reference_audio_path())


class ChunkingAndCrossfadeTests(unittest.TestCase):
    def test_sentence_chunking_preserves_every_word(self):
        text = (
            "First sentence opens the story. Second sentence keeps the pace moving! "
            "Third sentence asks a direct question?\n\n"
            "New paragraph starts cleanly and continues with a long explanation that includes "
            "multiple clauses, clear cause and effect, and concrete numbers for viewers."
        )
        chunks = tts_f5.split_narration_chunks(text, max_chars=90)
        self.assertGreaterEqual(len(chunks), 3)
        self.assertEqual(" ".join(chunks).split(), text.split())
        self.assertTrue(all(chunk.strip() for chunk in chunks))

    def test_long_form_script_chunks_on_sentence_boundaries(self):
        sentence = (
            "This long-form narration sentence keeps going with several clauses, more detail, "
            "and extra context so the chunker has to split it carefully before synthesis."
        )
        text = " ".join([sentence] * 40)
        chunks = tts_f5.split_narration_chunks(text, max_chars=220)
        self.assertGreater(len(chunks), 8)
        self.assertTrue(all(len(chunk) <= 220 or " " not in chunk for chunk in chunks))
        self.assertEqual(" ".join(chunks).split(), text.split())
        self.assertTrue(all(chunk.endswith(".") for chunk in chunks))

    def test_default_chunk_size_reduces_cpu_invocations_without_dropping_words(self):
        sentence = (
            "This narration sentence is long enough that two copies overflow a "
            "220-character budget but still pack together at 280 characters."
        )
        text = " ".join([sentence] * 40)
        compact = tts_f5.split_narration_chunks(text, max_chars=220)
        widened = tts_f5.split_narration_chunks(text, max_chars=tts_f5.DEFAULT_MAX_CHARS)
        self.assertLess(len(widened), len(compact))
        self.assertEqual(" ".join(widened).split(), text.split())
        self.assertTrue(all(len(chunk) <= tts_f5.DEFAULT_MAX_CHARS or " " not in chunk for chunk in widened))

    def test_crossfade_joins_chunks_without_dropping_duration_abruptly(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            first = tmp_path / "a.wav"
            second = tmp_path / "b.wav"
            out = tmp_path / "joined.wav"
            _write_tone(first, seconds=0.50, value=2000)
            _write_tone(second, seconds=0.50, value=1000)
            tts_f5.crossfade_wavs([first, second], out, fade_seconds=0.015)
            with wave.open(str(out), "rb") as wav:
                duration = wav.getnframes() / wav.getframerate()
            # Two 0.50s clips with a 0.015s overlap should land near 0.985s.
            self.assertGreater(duration, 0.97)
            self.assertLess(duration, 1.00)

    def test_internal_dead_air_is_capped_at_160ms_without_voice_filters(self):
        rate = 24000
        speech = array("h", [1800] * int(rate * 0.20))
        silence = array("h", [0] * int(rate * 0.50))
        samples = array("h")
        samples.extend(speech)
        samples.extend(silence)
        samples.extend(speech)
        compressed = tts_f5.cap_internal_pauses(samples, rate)
        duration = len(compressed) / rate
        # 0.20 + 0.16 + 0.20 = 0.56s after compressing the 0.50s internal pause,
        # minus the 15ms joins on either side of the kept pause.
        self.assertGreater(duration, 0.50)
        self.assertLess(duration, 0.58)
        source = Path(tts_f5.__file__).read_text(encoding="utf-8")
        cli_source = (ROOT / "scripts" / "f5_tts_cli.py").read_text(encoding="utf-8")
        for blob in (source, cli_source):
            lowered = blob.lower()
            self.assertNotIn("rubberband=", lowered)
            self.assertNotIn("asetrate=", lowered)
            self.assertNotIn("atempo=", lowered)
            self.assertNotIn("equalizer=", lowered)
            self.assertNotIn("highpass=", lowered)
            self.assertNotIn("af=", lowered)
        self.assertIn("FORBIDDEN_VOICE_FILTERS", source)
        self.assertEqual(tts_f5.approved_settings()["audio_filters"], "none")


class F5CliRemoveSilenceTests(unittest.TestCase):
    def test_cli_passes_remove_silence_through_to_engine_infer(self):
        import f5_tts_cli

        captured = {}

        class FakeEngine:
            def infer(self, **kwargs):
                captured.update(kwargs)
                path = Path(kwargs["file_wave"])
                _write_tone(path, seconds=0.3)
                return [0], 24000, None

        fake_api = type(sys)("f5_tts.api")
        fake_api.F5TTS = lambda model: FakeEngine()
        fake_pkg = type(sys)("f5_tts")
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            ref = tmp_path / "ref.wav"
            _write_tone(ref, seconds=0.3)
            with patch.dict(sys.modules, {"f5_tts": fake_pkg, "f5_tts.api": fake_api}):
                written = f5_tts_cli.synthesize_chunks(
                    ["A complete sentence for the master voice."],
                    ref,
                    tts_f5.APPROVED_REF_TEXT,
                    tmp_path / "out",
                    model="F5TTS_v1_Base",
                    speed=1.12,
                    nfe_step=48,
                    cfg_strength=2.5,
                    seed=42,
                    remove_silence=True,
                )
        self.assertEqual(len(written), 1)
        self.assertTrue(captured["remove_silence"])
        self.assertEqual(captured["speed"], 1.12)
        self.assertEqual(captured["nfe_step"], 48)
        self.assertEqual(captured["cfg_strength"], 2.5)

    def test_cli_rejects_remove_silence_false(self):
        import f5_tts_cli

        with TemporaryDirectory() as tmp:
            ref = Path(tmp) / "ref.wav"
            _write_tone(ref, seconds=0.3)
            with self.assertRaisesRegex(RuntimeError, "remove_silence=True"):
                f5_tts_cli.synthesize_chunks(
                    ["A complete sentence for the master voice."],
                    ref,
                    tts_f5.APPROVED_REF_TEXT,
                    Path(tmp) / "out",
                    model="F5TTS_v1_Base",
                    speed=1.12,
                    nfe_step=48,
                    cfg_strength=2.5,
                    seed=42,
                    remove_silence=False,
                )


class NoFallbackGuaranteeTests(unittest.TestCase):
    def test_make_voice_uses_f5_and_never_calls_edge_or_chatterbox(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = {
                "voice": {
                    "provider": "edge",
                    "name": "en-US-AndrewNeural",
                    "rate": "+0%",
                    "pitch": "+0Hz",
                    "clone": True,
                    "clone_required": True,
                    "kokoro": {"enabled": True},
                    "voicestudio": {"enabled": True},
                },
                "video": {"require_male_voice": True},
            }

            def fake_synth(text, out_path, _cfg=None, channel=None, **_kwargs):
                self.assertIn("master voice", text)
                path = Path(out_path)
                _write_tone(path, seconds=0.6)
                return path

            async def forbidden_edge(*_args, **_kwargs):
                raise AssertionError("Edge TTS must never run for YouTube narration")

            with (
                patch.object(generate_video, "OUT", tmp_path),
                patch.object(tts_f5, "synthesize", side_effect=fake_synth),
                patch.object(generate_video, "_tts", new=forbidden_edge),
                patch.object(generate_video, "_make_voice_fallback") as fallback,
                patch("voice_clone.synthesize") as chatterbox,
                patch.object(generate_video, "ffprobe_duration", return_value=8.4),
            ):
                audio, duration, timings, provider = generate_video.make_voice(
                    "Hello from the approved master voice.", cfg
                )
            self.assertEqual(provider, "f5-tts")
            self.assertEqual(duration, 8.4)
            self.assertIsNone(timings)
            self.assertTrue(Path(audio).is_file())
            fallback.assert_not_called()
            chatterbox.assert_not_called()

    def test_make_voice_raises_when_f5_fails_instead_of_substituting(self):
        cfg = {
            "voice": {
                "provider": "f5-tts",
                "name": "en-US-AndrewNeural",
                "clone": True,
                "clone_required": True,
            },
            "video": {"require_male_voice": True},
        }

        async def forbidden_edge(*_args, **_kwargs):
            raise AssertionError("Edge TTS must never run after an F5-TTS failure")

        with (
            patch.object(tts_f5, "synthesize", side_effect=tts_f5.F5TTSNarrationError("gpu oom")),
            patch.object(generate_video, "_tts", new=forbidden_edge),
            patch.object(generate_video, "_make_voice_fallback") as fallback,
            patch("voice_clone.synthesize") as chatterbox,
        ):
            with self.assertRaisesRegex(RuntimeError, "refusing every substitute voice"):
                generate_video.make_voice("F5 failure must stop the render.", cfg)
        fallback.assert_not_called()
        chatterbox.assert_not_called()

    def test_missing_runtime_raises_clear_error(self):
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "out.wav"
            with patch.object(tts_f5, "_f5_python", return_value=None):
                with self.assertRaisesRegex(tts_f5.F5TTSNarrationError, "Refusing every substitute voice"):
                    tts_f5.synthesize("A complete sentence for the master voice.", out)

    def test_forbidden_provider_names_are_rejected(self):
        for provider in ("edge-tts", "chatterbox", "Microsoft David", "kokoro", "gTTS"):
            with self.assertRaisesRegex(tts_f5.F5TTSNarrationError, "F5-TTS master voice"):
                tts_f5.assert_no_fallback_provider(provider)
        self.assertEqual(tts_f5.assert_no_fallback_provider("f5-tts"), "f5-tts")

    def test_synthesize_assembles_mocked_chunks(self):
        text = "First sentence is here. Second sentence follows. Third sentence closes."
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "voice.wav"

            def fake_writer(chunks, settings, work_dir):
                self.assertEqual(settings["seed"], 42)
                self.assertEqual(settings["nfe_step"], 48)
                self.assertTrue(settings["remove_silence"])
                self.assertEqual(settings["speed"], 1.12)
                self.assertEqual(settings["crossfade_seconds"], 0.015)
                paths = []
                for index, _chunk in enumerate(chunks, start=1):
                    path = Path(work_dir) / f"chunk_{index:04d}.wav"
                    _write_tone(path, seconds=0.35)
                    paths.append(path)
                return paths

            result = tts_f5.synthesize(text, out, chunk_writer=fake_writer)
            self.assertTrue(result.is_file())
            with wave.open(str(result), "rb") as wav:
                self.assertGreater(wav.getnframes(), 1000)


class LongformYouTubeVoiceRoutingTests(unittest.TestCase):
    def test_longform_render_locks_f5_master_voice(self):
        cfg = {
            "voice": {
                "provider": "elevenlabs",
                "name": "not-the-approved-narrator",
                "clone": True,
                "kokoro": {"enabled": True},
                "voicestudio": {"enabled": True},
            },
            "video": {},
            "influencer": {},
        }
        result = longform_pipeline.configure_reliable_longform_render(cfg, channel="digital_nomad")
        self.assertEqual(result["voice"]["provider"], "f5-tts")
        self.assertTrue(result["voice"]["clone_required"])
        self.assertEqual(result["voice"]["channel"], "digital_nomad")
        self.assertFalse(result["voice"]["kokoro"]["enabled"])
        self.assertFalse(result["voice"]["voicestudio"]["enabled"])

    def test_repair_accepts_only_f5_when_master_voice_is_required(self):
        cfg = {"voice": {"clone": True, "clone_required": True, "provider": "f5-tts"}}
        self.assertEqual(
            repair_longform_visuals.validate_repair_voice_provider(cfg, "f5-tts"),
            "f5-tts",
        )
        with self.assertRaisesRegex(RuntimeError, "F5-TTS"):
            repair_longform_visuals.validate_repair_voice_provider(cfg, "edge-tts")
        with self.assertRaisesRegex(RuntimeError, "F5-TTS"):
            repair_longform_visuals.validate_repair_voice_provider(cfg, "chatterbox")


if __name__ == "__main__":
    unittest.main()
