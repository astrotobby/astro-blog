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
            "VOICE_CLONE_REF_B64_3": "",
            "VOICE_CLONE_REF_B64_4": "",
            "VOICE_CLONE_REF_B64_5": "",
            "VOICE_CLONE_REF_B64_6": "",
            "VOICE_CLONE_REF_B64_7": "",
            "VOICE_CLONE_REF_B64_8": "",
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

    def test_clone_only_mode_rejects_missing_reference(self):
        env_map = self._clean_env()
        env_map["REQUIRE_CLONED_VOICE"] = "true"
        with patch.dict(os.environ, env_map, clear=False):
            with self.assertRaisesRegex(RuntimeError, "no owner voice reference"):
                voice_clone.resolve_narrator_mode("astrotobby", {"voice": {}})

    def test_clone_only_mode_rejects_explicit_edge_override(self):
        env_map = self._clean_env()
        env_map["REQUIRE_CLONED_VOICE"] = "true"
        env_map["NARRATOR_ASTROTOBBY"] = "edge"
        env_map["VOICE_CLONE_REF_B64_1"] = base64.b64encode(b"x" * 2048).decode("ascii")
        with patch.dict(os.environ, env_map, clear=False):
            with self.assertRaisesRegex(RuntimeError, "non-cloned provider"):
                voice_clone.resolve_narrator_mode("astrotobby", {"voice": {}})

    def test_voice_reference_fingerprint_is_short_and_non_secret(self):
        import hashlib

        payload = b"private cloned voice reference audio" * 80
        env_map = self._clean_env()
        env_map["VOICE_CLONE_REF_B64_1"] = base64.b64encode(payload).decode("ascii")
        with patch.dict(os.environ, env_map, clear=False):
            fingerprint = voice_clone.voice_reference_fingerprint({}, "digital_nomad")
        self.assertEqual(fingerprint, hashlib.sha256(payload).hexdigest()[:20])
        self.assertEqual(len(fingerprint), 20)
        self.assertNotIn(base64.b64encode(payload).decode("ascii"), fingerprint)

    def test_all_channels_use_one_shared_reference_even_with_legacy_channel_secrets(self):
        import hashlib

        shared = b"the one approved owner voice reference" * 80
        astro_legacy = b"old astro channel reference" * 80
        nomad_legacy = b"old nomad channel reference" * 80
        env_map = self._clean_env()
        env_map["VOICE_CLONE_REF_B64_1"] = base64.b64encode(shared).decode("ascii")
        env_map["VOICE_CLONE_REF_B64_ASTROTOBBY_1"] = base64.b64encode(astro_legacy).decode("ascii")
        env_map["VOICE_CLONE_REF_B64_DIGITAL_NOMAD_1"] = base64.b64encode(nomad_legacy).decode("ascii")
        env_map["REQUIRE_CLONED_VOICE"] = "true"
        with patch.dict(os.environ, env_map, clear=False):
            astro_ref = voice_clone._get_b64_secret("astrotobby")
            nomad_ref = voice_clone._get_b64_secret("digital_nomad")
            astro_fp = voice_clone.voice_reference_fingerprint({}, "astrotobby")
            nomad_fp = voice_clone.voice_reference_fingerprint({}, "digital_nomad")
        self.assertEqual(astro_ref, nomad_ref)
        self.assertEqual(astro_ref, base64.b64encode(shared).decode("ascii"))
        self.assertEqual(astro_fp, nomad_fp)
        self.assertEqual(astro_fp, hashlib.sha256(shared).hexdigest()[:20])

    def test_channel_specific_voice_secret_cannot_satisfy_clone_only_requirement(self):
        env_map = self._clean_env()
        env_map["REQUIRE_CLONED_VOICE"] = "true"
        env_map["VOICE_CLONE_REF_B64_ASTROTOBBY_1"] = base64.b64encode(b"astro" * 600).decode("ascii")
        env_map["VOICE_CLONE_REF_B64_DIGITAL_NOMAD_1"] = base64.b64encode(b"nomad" * 600).decode("ascii")
        with patch.dict(os.environ, env_map, clear=False):
            self.assertFalse(voice_clone.has_voice_reference({}, "astrotobby"))
            self.assertFalse(voice_clone.has_voice_reference({}, "digital_nomad"))
            with self.assertRaisesRegex(RuntimeError, "no owner voice reference"):
                voice_clone.resolve_narrator_mode("astrotobby", {"voice": {}})
            with self.assertRaisesRegex(RuntimeError, "no owner voice reference"):
                voice_clone.resolve_narrator_mode("digital_nomad", {"voice": {}})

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

    def test_configure_reliable_longform_render_requires_clone_when_enabled(self):
        env_map = self._clean_env()
        env_map["REQUIRE_CLONED_VOICE"] = "true"
        env_map["VOICE_CLONE_REF_B64_1"] = base64.b64encode(b"x" * 2048).decode("ascii")
        cfg = {"voice": {}, "video": {}, "influencer": {}}
        with patch.dict(os.environ, env_map, clear=False):
            out = longform_pipeline.configure_reliable_longform_render(cfg, channel="digital_nomad")
        self.assertEqual(out["voice"]["provider"], "chatterbox")
        self.assertTrue(out["voice"]["clone"])
        self.assertTrue(out["voice"]["clone_required"])
        self.assertEqual(out["voice"]["channel"], "digital_nomad")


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

    def test_environment_requirement_forces_clone_even_when_config_disables_it(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = {
                "voice": {
                    "provider": "edge",
                    "name": "en-US-AndrewNeural",
                    "rate": "+0%",
                    "pitch": "+0Hz",
                    "clone": False,
                    "clone_required": False,
                    "channel": "digital_nomad",
                    "kokoro": {"enabled": False},
                    "voicestudio": {"enabled": False},
                },
                "video": {"require_male_voice": True},
            }
            env_map = {
                "REQUIRE_CLONED_VOICE": "true",
                "VOICE_CLONE_REF_B64_DIGITAL_NOMAD": "",
                "VOICE_CLONE_REF_B64_DIGITAL_NOMAD_1": "",
                "VOICE_CLONE_REF_B64_DIGITAL_NOMAD_2": "",
                "VOICE_CLONE_REF_B64_DIGITAL_NOMAD_3": "",
            }
            with (
                patch.dict(os.environ, env_map, clear=False),
                patch.object(generate_video, "OUT", tmp_path),
                patch.object(voice_clone, "synthesize", return_value=None),
            ):
                with self.assertRaisesRegex(RuntimeError, "refusing stock-voice fallback"):
                    generate_video.make_voice("Required owner clone test.", cfg)

    def test_make_voice_refuses_edge_when_clone_is_required(self):
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = {
                "voice": {
                    "provider": "chatterbox",
                    "name": "owner-cloned-voice",
                    "rate": "+0%",
                    "pitch": "+0Hz",
                    "clone": True,
                    "clone_required": True,
                    "channel": "astrotobby",
                    "kokoro": {"enabled": False},
                    "voicestudio": {"enabled": False},
                },
                "video": {"require_male_voice": True},
            }
            async def forbidden_edge(*_args, **_kwargs):
                raise AssertionError("Edge TTS must never be called when clone-only mode is enabled")
            with (
                patch.object(generate_video, "OUT", tmp_path),
                patch.object(voice_clone, "synthesize", return_value=None),
                patch.object(generate_video, "_tts", new=forbidden_edge),
            ):
                with self.assertRaisesRegex(RuntimeError, "refusing stock-voice fallback"):
                    generate_video.make_voice("Clone-only narration test.", cfg)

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


class StandardChatterboxSettingsTests(unittest.TestCase):
    """Full-size Chatterbox 0.5B (standard) is the default narrator model."""

    ENV_KEYS = (
        "CHATTERBOX_MODEL",
        "CHATTERBOX_CFG_WEIGHT",
        "CHATTERBOX_EXAGGERATION",
        "CHATTERBOX_TEMPERATURE",
        "CHATTERBOX_MAX_CHARS",
        "CHATTERBOX_TIMEOUT",
    )

    def _env(self, **overrides):
        base = {k: "" for k in self.ENV_KEYS}
        base.update(overrides)
        return base

    def test_defaults_select_standard_model_with_approved_settings(self):
        cfg = {
            "voice": {
                "chatterbox": {
                    "model": "standard",
                    "temperature": 0.6,
                    "cfg_weight": 0.7,
                    "exaggeration": 0.4,
                }
            }
        }
        with patch.dict(os.environ, self._env(), clear=False):
            settings = voice_clone.resolve_chatterbox_settings(cfg)
            bare = voice_clone.resolve_chatterbox_settings({})
        for s in (settings, bare):
            self.assertEqual(s["model"], "standard")
            self.assertAlmostEqual(float(s["cfg_weight"]), 0.7)
            self.assertAlmostEqual(float(s["exaggeration"]), 0.4)
            self.assertAlmostEqual(float(s["temperature"]), 0.6)

    def test_repo_config_defaults_to_standard_model(self):
        from common import load_config

        with patch.dict(os.environ, self._env(), clear=False):
            settings = voice_clone.resolve_chatterbox_settings(load_config())
        self.assertEqual(settings["model"], "standard")
        self.assertAlmostEqual(float(settings["cfg_weight"]), 0.7)
        self.assertAlmostEqual(float(settings["exaggeration"]), 0.4)
        self.assertAlmostEqual(float(settings["temperature"]), 0.6)

    def test_env_overrides_take_precedence(self):
        env_map = self._env(
            CHATTERBOX_MODEL="turbo",
            CHATTERBOX_CFG_WEIGHT="0.55",
            CHATTERBOX_EXAGGERATION="0.35",
            CHATTERBOX_TEMPERATURE="0.65",
        )
        with patch.dict(os.environ, env_map, clear=False):
            settings = voice_clone.resolve_chatterbox_settings({"voice": {"chatterbox": {"model": "standard"}}})
        self.assertEqual(settings["model"], "turbo")
        self.assertAlmostEqual(float(settings["cfg_weight"]), 0.55)
        self.assertAlmostEqual(float(settings["exaggeration"]), 0.35)
        self.assertAlmostEqual(float(settings["temperature"]), 0.65)

    def test_invalid_env_values_fall_back_to_defaults(self):
        env_map = self._env(CHATTERBOX_MODEL="bogus", CHATTERBOX_CFG_WEIGHT="abc")
        with patch.dict(os.environ, env_map, clear=False):
            settings = voice_clone.resolve_chatterbox_settings({})
        self.assertEqual(settings["model"], "standard")
        self.assertAlmostEqual(float(settings["cfg_weight"]), 0.7)

    def test_synthesize_passes_standard_model_flags_to_cli(self):
        payload = base64.b64encode(b"OggS" + b"A" * 2048).decode("ascii")
        captured: list[list[str]] = []
        with TemporaryDirectory() as tmp:
            out_wav = Path(tmp) / "out.wav"

            def fake_run(cmd, **_kwargs):
                if "ffmpeg" in str(cmd[0]):
                    Path(cmd[-1]).write_bytes(b"RIFF" + b"1" * 4096)
                    return SimpleNamespace(returncode=0, stdout="", stderr="")
                captured.append([str(c) for c in cmd])
                Path(cmd[4]).write_bytes(b"RIFF" + b"2" * 4096)
                return SimpleNamespace(returncode=0, stdout="", stderr="")

            env_map = self._env()
            env_map.update(
                {
                    "VOICE_CLONE_REF_B64": payload,
                    "VOICE_CLONE_REF_B64_1": "",
                    "VOICE_CLONE_REF_B64_2": "",
                }
            )
            with (
                patch.dict(os.environ, env_map, clear=False),
                patch.object(voice_clone, "_chatterbox_python", return_value=Path(sys.executable)),
                patch.object(voice_clone.shutil, "which", return_value="/usr/bin/ffmpeg"),
                patch.object(voice_clone.subprocess, "run", side_effect=fake_run),
            ):
                res = voice_clone.synthesize("Standard model flag test.", out_wav, {"voice": {}})
        self.assertEqual(res, out_wav)
        self.assertEqual(len(captured), 1)
        cmd = captured[0]

        def flag(name):
            return cmd[cmd.index(name) + 1]

        self.assertEqual(flag("--model"), "standard")
        self.assertAlmostEqual(float(flag("--cfg-weight")), 0.7)
        self.assertAlmostEqual(float(flag("--exaggeration")), 0.4)
        self.assertAlmostEqual(float(flag("--temperature")), 0.6)

    def test_three_part_split_secret_is_concatenated_in_order(self):
        payload = base64.b64encode(b"OggS" + bytes(range(256)) * 12).decode("ascii")
        third = len(payload) // 3
        parts = [payload[:third], payload[third:2 * third], payload[2 * third:]]
        env_map = {f"VOICE_CLONE_REF_B64_{i}": p for i, p in enumerate(parts, 1)}
        env_map["VOICE_CLONE_REF_B64"] = ""
        with patch.dict(os.environ, env_map, clear=False):
            self.assertEqual(voice_clone._get_b64_secret(None), payload)
            self.assertTrue(voice_clone.has_voice_reference({}, None))
        env_map = {f"VOICE_CLONE_REF_B64_DIGITAL_NOMAD_{i}": p for i, p in enumerate(parts, 1)}
        env_map.update({"VOICE_CLONE_REF_B64": "", "VOICE_CLONE_REF_B64_1": "", "VOICE_CLONE_REF_B64_2": "", "VOICE_CLONE_REF_B64_3": ""})
        with patch.dict(os.environ, env_map, clear=False):
            self.assertEqual(voice_clone._get_b64_secret("digital_nomad"), "")
            self.assertFalse(voice_clone.has_voice_reference({}, "digital_nomad"))


class StandardChatterboxCliTests(unittest.TestCase):
    def test_cli_accepts_standard_model_and_sampling_flags(self):
        captured = {}

        def fake_synth(text_path, ref_wav, out_wav, **kwargs):
            captured.update(kwargs)
            return 1.0

        with patch.object(chatterbox_cli, "synthesize_file", side_effect=fake_synth):
            rc = chatterbox_cli.main(
                [
                    "t.txt",
                    "r.wav",
                    "o.wav",
                    "--model",
                    "standard",
                    "--cfg-weight",
                    "0.7",
                    "--exaggeration",
                    "0.4",
                    "--temperature",
                    "0.6",
                ]
            )
        self.assertEqual(rc, 0)
        self.assertEqual(captured["model_variant"], "standard")
        self.assertAlmostEqual(captured["cfg_weight"], 0.7)
        self.assertAlmostEqual(captured["exaggeration"], 0.4)
        self.assertAlmostEqual(captured["temperature"], 0.6)

    def test_cli_default_model_is_standard(self):
        captured = {}

        def fake_synth(text_path, ref_wav, out_wav, **kwargs):
            captured.update(kwargs)
            return 1.0

        with patch.object(chatterbox_cli, "synthesize_file", side_effect=fake_synth):
            chatterbox_cli.main(["t.txt", "r.wav", "o.wav"])
        self.assertEqual(captured["model_variant"], "standard")
        self.assertAlmostEqual(captured["cfg_weight"], 0.7)
        self.assertAlmostEqual(captured["exaggeration"], 0.4)

    def test_standard_chunks_stay_within_generation_limit(self):
        sentence = (
            "This long-form narration sentence keeps going with several clauses, more detail, "
            "and extra context so the chunker has to split it carefully before synthesis. "
        )
        text = (chr(10) * 2).join(sentence * 6 for _ in range(4))
        chunks = chatterbox_cli.split_narration_chunks(text, max_chars=chatterbox_cli.STANDARD_MAX_CHARS)
        self.assertGreater(len(chunks), 10)
        self.assertTrue(all(len(c) <= chatterbox_cli.STANDARD_MAX_CHARS for c, _p in chunks))
        self.assertEqual(" ".join(c for c, _p in chunks).split(), text.split())
        self.assertLessEqual(chatterbox_cli.STANDARD_MAX_CHARS, 240)

    def test_setup_script_precaches_standard_model(self):
        setup = (ROOT / "scripts" / "setup_chatterbox.sh").read_text(encoding="utf-8")
        self.assertIn("from chatterbox.tts import ChatterboxTTS", setup)


if __name__ == "__main__":
    unittest.main()
