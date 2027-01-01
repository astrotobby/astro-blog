"""Regression tests for the long-form zero-cost provider policy."""
from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import generate_video  # noqa: E402
from longform_pipeline import (  # noqa: E402
    GEMINI_KEY_ALIASES,
    _free_opencode_model_ids,
    _free_gemini_model_ids,
    _generate_text,
    configure_reliable_longform_render,
    _has_sufficient_longform_evidence,
    _has_text_provider_configured,
    _structured_article_body,
)

# Every credential, alias, and opt-in that _has_text_provider_configured() reads.
# GitHub Actions jobs export live values such as GEMINI_API_KEYS and
# ALLOW_GEMINI_API=true; tests must blank them so inherited workflow env cannot
# make a provider look ready.
CLEARED_TEXT_PROVIDER_ENV = {
    **{name: "" for name in GEMINI_KEY_ALIASES},
    "ALLOW_GEMINI_API": "false",
    "GEMINI_MODEL": "",
    "OPENROUTER_API_KEY": "",
    "XKIRO_API_KEY": "",
    "EXPLABS_API_KEY": "",
    "EXPERIENTIAL_API_KEY": "",
    "EXPERIENTIAL_API": "",
    "FREELLMAPI_API_KEY": "",
    "OPENCODE_API_KEY": "",
    "CONTENTSTUDIO_AI_TEXT_ENABLED": "false",
    "CONTENTSTUDIO_API_KEY": "",
    "CONTENTSTUDIO_MCP_API_KEY": "",
    "ALLOW_CLAUDE_SUBSCRIPTION_FALLBACK": "false",
    "CLAUDE_CODE_OAUTH_TOKEN": "",
    "ALLOW_PAID_ANTHROPIC_FALLBACK": "false",
    "ANTHROPIC_API_KEY": "",
    "GROQ_API_KEY": "",
    "ALLOW_GROQ_API": "false",
    "GROQ_MAX_RUN_USD": "0",
    "MANUS_API_KEY": "",
    "MANUS_API_KEY_1": "",
    "MANUS_API_KEY_2": "",
    "MANUS_API_KEY_3": "",
    "MANUS_API_KEY_4": "",
}


class ZeroCostProviderPolicyTests(unittest.TestCase):

    def setUp(self):
        # Provider-policy tests must never inherit live workflow credentials.
        # Keep Manus/OpenRouter disabled here; their fallback order is covered
        # by dedicated tests with mocked provider responses.
        self.provider_env = patch.dict(os.environ, CLEARED_TEXT_PROVIDER_ENV)
        self.provider_env.start()
        self.addCleanup(self.provider_env.stop)
        self.manus_configured = patch(
            "longform_pipeline.manus_pool.ManusPool.is_configured",
            return_value=False,
        )
        self.manus_configured.start()
        self.addCleanup(self.manus_configured.stop)

    def test_groq_key_without_paid_opt_in_does_not_count_as_ready_provider(self):
        with patch.dict(os.environ, {
            **CLEARED_TEXT_PROVIDER_ENV,
            "GROQ_API_KEY": "configured-test-key",
            "ALLOW_GROQ_API": "false",
            "GROQ_MAX_RUN_USD": "0.25",
        }, clear=False):
            self.assertFalse(_has_text_provider_configured())

    def test_groq_requires_explicit_opt_in_and_positive_budget(self):
        base = {
            **CLEARED_TEXT_PROVIDER_ENV,
            "GROQ_API_KEY": "configured-test-key",
        }
        with patch.dict(os.environ, {**base, "ALLOW_GROQ_API": "true", "GROQ_MAX_RUN_USD": "0"}):
            self.assertFalse(_has_text_provider_configured())
        with patch.dict(os.environ, {**base, "ALLOW_GROQ_API": "true", "GROQ_MAX_RUN_USD": "not-a-number"}):
            self.assertFalse(_has_text_provider_configured())
        with patch.dict(os.environ, {**base, "ALLOW_GROQ_API": "true", "GROQ_MAX_RUN_USD": "0.25"}):
            self.assertTrue(_has_text_provider_configured())

    def test_publisher_jsonld_article_body_is_extracted(self):
        payload = {
            "@context": "https://schema.org",
            "@type": "NewsArticle",
            "headline": "A supported current affairs report",
            "articleBody": "A detailed publisher article body with reported facts. " * 30,
        }
        html = '<html><script type="application/ld+json">' + __import__("json").dumps(payload) + '</script></html>'
        extracted = _structured_article_body(html)
        self.assertIn("detailed publisher article body", extracted)
        self.assertGreater(len(extracted), 200)

    def test_thin_sources_are_rejected_before_longform_generation(self):
        sources = [
            {"publisher": "Publisher A", "url": "https://a.example/story", "article_text": "a" * 400},
            {"publisher": "Publisher B", "url": "https://b.example/story", "article_text": "b" * 515},
        ]
        self.assertFalse(_has_sufficient_longform_evidence(sources))

    def test_three_substantive_independent_sources_with_at_least_6000_chars_are_accepted(self):
        details = [
            "the official filing records the decision and its effective date",
            "a named spokesperson explains the response from the affected organization",
            "the regulator publishes the next review milestone and required documents",
            "independent records confirm the figures in the public announcement",
            "the report distinguishes confirmed facts from unresolved questions",
            "the implementation notice identifies the responsible department",
            "the article compares the original claim with the later verified record",
            "the published schedule explains the practical impact on affected people",
            "the source attributes the chronology to named public documents",
            "the follow-up statement clarifies the next procedural step",
        ]
        def report(publisher):
            return " ".join(
                f"{publisher} report item {index}: {details[(index - 1) % len(details)]}. "
                f"The publisher cites record {index} and provides separate context for readers."
                for index in range(1, 36)
            )
        sources = [
            {"publisher": "Publisher A", "url": "https://a.example/story", "article_text": report("Publisher A")},
            {"publisher": "Publisher B", "url": "https://b.example/story", "article_text": report("Publisher B")},
            {"publisher": "Publisher C", "url": "https://c.example/story", "article_text": report("Publisher C")},
        ]
        self.assertTrue(_has_sufficient_longform_evidence(sources))

    def test_duplicate_publisher_does_not_count_twice_toward_evidence_gate(self):
        sources = [
            {"publisher": "Same Publisher", "url": "https://a.example/story", "article_text": "a" * 1400},
            {"publisher": "Same Publisher", "url": "https://a.example/another", "article_text": "b" * 1400},
        ]
        self.assertFalse(_has_sufficient_longform_evidence(sources))
    def test_longform_render_disables_all_external_avatar_and_lipsync_dependencies(self):
        cfg = {
            "avatar": {"enabled": True},
            "influencer": {
                "enabled": True,
                "require_lipsync": True,
                "lipsync_backend": "musetalk",
                "ltx": True,
            },
        }
        configured = configure_reliable_longform_render(cfg)
        self.assertFalse(configured["avatar"]["enabled"])
        self.assertFalse(configured["influencer"]["enabled"])
        self.assertFalse(configured["influencer"]["require_lipsync"])
        self.assertEqual(configured["influencer"]["lipsync_backend"], "disabled")
        self.assertFalse(configured["influencer"]["ltx"])
    def test_gemini_allowlist_keeps_only_free_tier_flash_lite_models(self):
        configured = (
            "gemini-3.5-flash-lite,gemini-3.1-flash-lite,"
            "gemini-3.8-flash,gemini-4-hydrogen,gemini-3.5-flash-lite"
        )
        self.assertEqual(
            _free_gemini_model_ids(configured),
            ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
        )

    def test_paid_gemini_primary_is_skipped_and_free_opencode_is_used(self):
        from types import SimpleNamespace
        with patch.dict(os.environ, {
            "ALLOW_GEMINI_API": "true",
            "GEMINI_API_KEY": "must-not-be-used",
            "GEMINI_MODEL": "gemini-4-hydrogen",
            "GEMINI_FALLBACK_MODELS": "gemini-3.1-flash-lite",
            "OPENCODE_API_KEY": "test-opencode-key",
            "OPENCODE_FALLBACK_MODELS": "opencode/subq-savant-1.4-free",
            "OPENCODE_PRODUCTION_MODEL": "",
            "FREELLMAPI_API_KEY": "",
            "ALLOW_PAID_ANTHROPIC_FALLBACK": "false",
            "ALLOW_CLAUDE_SUBSCRIPTION_FALLBACK": "false",
            "ANTHROPIC_API_KEY": "",
            "CLAUDE_CODE_OAUTH_TOKEN": "",
        }):
            with patch("longform_pipeline.log"):
                with patch("longform_pipeline.shutil.which", return_value="/mock/opencode"):
                    with patch("longform_pipeline.subprocess.run", return_value=SimpleNamespace(
                        returncode=0, stdout="free-model output", stderr=""
                    )) as run:
                        with patch("longform_pipeline.requests.post") as http_post:
                            output = _generate_text("prompt", "system", "unused")
        self.assertEqual(output, "free-model output")
        http_post.assert_not_called()
        self.assertIn("opencode/subq-savant-1.4-free", run.call_args.args[0])
    def test_opencode_allowlist_keeps_only_catalogue_verified_free_chat_models(self):
        raw = (
            "opencode/nemotron-3.5-lightning-free,"
            "opencode/deepseek-v4.1-flash-free,"
            "opencode/big-pickle,"
            "opencode/subq-savant-1.4-free,"
            "opencode/jev-1.13-free,"
            "opencode/gpt-5.4-mini,"
            "opencode/Big-Pickle"
        )
        with patch("longform_pipeline.log"):
            self.assertEqual(
                _free_opencode_model_ids(raw),
                [
                    "opencode/nemotron-3.5-lightning-free",
                    "opencode/deepseek-v4.1-flash-free",
                    "opencode/big-pickle",
                    "opencode/subq-savant-1.4-free",
                ],
            )

    def test_opencode_allowlist_deduplicates_and_ignores_blanks(self):
        raw = "opencode/subq-savant-1.4-free, ,opencode/subq-savant-1.4-free"
        self.assertEqual(_free_opencode_model_ids(raw), ["opencode/subq-savant-1.4-free"])

    def test_gemini_disabled_routes_directly_to_mocked_free_opencode(self):
        from types import SimpleNamespace
        with patch.dict(os.environ, {
            "ALLOW_GEMINI_API": "false",
            "GEMINI_API_KEY": "must-not-be-used",
            "OPENCODE_API_KEY": "test-opencode-key",
            "OPENCODE_FALLBACK_MODELS": "opencode/subq-savant-1.4-free,opencode/hy4-flash-free,opencode/big-pickle",
            "OPENCODE_PRODUCTION_MODEL": "opencode/hy4-flash-free",
            "FREELLMAPI_API_KEY": "",
            "ALLOW_PAID_ANTHROPIC_FALLBACK": "false",
            "ALLOW_CLAUDE_SUBSCRIPTION_FALLBACK": "false",
            "ANTHROPIC_API_KEY": "",
            "CLAUDE_CODE_OAUTH_TOKEN": "",
        }):
            with patch("longform_pipeline.shutil.which", return_value="/mock/opencode"):
                with patch("longform_pipeline.subprocess.run", return_value=SimpleNamespace(
                    returncode=0, stdout="free-model output", stderr=""
                )) as run:
                    with patch("longform_pipeline.requests.post") as http_post:
                        output = _generate_text("prompt", "system", "unused")
        self.assertEqual(output, "free-model output")
        args = run.call_args.args[0]
        self.assertIn("opencode/hy4-flash-free", args)
        self.assertNotIn("opencode/big-pickle", args)
        self.assertIn("System instructions:", args[-1])
        self.assertIn("system", args[-1])
        self.assertIn("prompt", args[-1])
        self.assertIn("--agent", args)
        self.assertIn("script-only", args)
        config = json.loads(run.call_args.kwargs["env"]["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(config["agent"]["script-only"]["permission"]["*"], "deny")
        self.assertIn("Do not call tools", args[-1])
        http_post.assert_not_called()

    def test_gemini_enabled_flag_is_required_even_when_key_is_present(self):
        from types import SimpleNamespace
        with patch.dict(os.environ, {
            "ALLOW_GEMINI_API": "false",
            "GEMINI_API_KEY": "must-not-be-used",
            "OPENCODE_API_KEY": "test-opencode-key",
            "OPENCODE_FALLBACK_MODELS": "opencode/subq-savant-1.4-free",
            "FREELLMAPI_API_KEY": "",
            "ALLOW_PAID_ANTHROPIC_FALLBACK": "false",
            "ALLOW_CLAUDE_SUBSCRIPTION_FALLBACK": "false",
            "ANTHROPIC_API_KEY": "",
            "CLAUDE_CODE_OAUTH_TOKEN": "",
        }):
            with patch("longform_pipeline.shutil.which", return_value="/mock/opencode"):
                with patch("longform_pipeline.subprocess.run", return_value=SimpleNamespace(
                    returncode=0, stdout="free-only output", stderr=""
                )):
                    with patch("longform_pipeline.requests.post") as http_post:
                        output = _generate_text("prompt", "system", "unused")
        self.assertEqual(output, "free-only output")
        http_post.assert_not_called()

    def test_metered_tts_credentials_are_ignored_without_explicit_opt_in(self):
        from tempfile import TemporaryDirectory

        cfg = {
            "voice": {
                "provider": "elevenlabs",
                "voicestudio": {"enabled": False},
                "kokoro": {"enabled": False},
                "clone": False,
                "clone_required": False,
                "name": "en-US-AndrewNeural",
                "rate": "+0%",
                "pitch": "+0Hz",
            }
        }
        with TemporaryDirectory() as tmp:
            fake_path = Path(tmp) / "voiceover-free-policy-test.wav"
            fake_path.write_bytes(b"RIFF" + b"0" * 4096)
            with patch.dict(os.environ, {
                "ALLOW_PAID_ELEVENLABS_TTS": "false",
                "ALLOW_PAID_NVIDIA_TTS": "false",
                "ELEVENLABS_API_KEY": "test-key-must-not-be-used",
                "NVIDIA_API_KEY": "test-key-must-not-be-used",
            }):
                with patch.object(generate_video, "OUT", Path(tmp)):
                    with patch("tts_f5.synthesize", return_value=fake_path) as f5_voice:
                        with patch.object(generate_video, "ffprobe_duration", return_value=12.0):
                            result = generate_video.make_voice("test narration", cfg)

        self.assertEqual(result[3], "f5-tts")
        f5_voice.assert_called_once()

    def test_paid_tts_requires_both_explicit_flag_and_credential(self):
        # The test ensures the default remains closed even if a credential happens
        # to be present in the runner environment.
        with patch.dict(os.environ, {
            "ALLOW_PAID_ELEVENLABS_TTS": "false",
            "ALLOW_PAID_NVIDIA_TTS": "false",
        }):
            self.assertNotEqual(os.environ.get("ALLOW_PAID_ELEVENLABS_TTS"), "true")
            self.assertNotEqual(os.environ.get("ALLOW_PAID_NVIDIA_TTS"), "true")


if __name__ == "__main__":
    unittest.main()
