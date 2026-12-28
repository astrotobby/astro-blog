"""Offline tests for optional media-provider integrations."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import external_providers as providers  # noqa: E402


class _Response:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.headers = {}

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            response = requests.Response()
            response.status_code = self.status_code
            raise requests.HTTPError(f"HTTP {self.status_code}", response=response)

    def json(self):
        return self._payload


class GroqProviderTests(unittest.TestCase):
    def setUp(self):
        with providers._GROQ_USAGE_LOCK:
            providers._GROQ_USAGE.update({
                "spent_usd": 0.0,
                "reserved_usd": 0.0,
                "calls": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
            })

    def test_groq_is_skipped_without_key(self):
        with patch.dict(os.environ, {"GROQ_API_KEY": ""}, clear=False):
            with patch.object(providers.requests, "post") as post:
                self.assertEqual(providers.generate_with_groq("prompt", "system"), "")
                post.assert_not_called()

    def test_groq_chat_completion_returns_text(self):
        response = _Response({
            "model": "openai/gpt-oss-120b",
            "choices": [{"finish_reason": "stop", "message": {"content": "A grounded script."}}],
            "usage": {"total_tokens": 42},
        })
        with patch.dict(os.environ, {
            "GROQ_API_KEY": "test-key",
            "ALLOW_GROQ_API": "true",
            "GROQ_MODEL": "openai/gpt-oss-120b",
        }, clear=False):
            with patch.object(providers.requests, "post", return_value=response) as post:
                output = providers.generate_with_groq("write a script", "only supplied facts")
        self.assertEqual(output, "A grounded script.")
        self.assertIn("/chat/completions", post.call_args.args[0])
        self.assertEqual(post.call_args.kwargs["json"]["model"], "openai/gpt-oss-120b")

    def test_groq_healthcheck_accepts_any_nonempty_smoke_text(self):
        response = _Response({
            "model": "openai/gpt-oss-120b",
            "choices": [{
                "finish_reason": "stop",
                "message": {"content": "READY — the route is responding."},
            }],
        })
        with patch.dict(os.environ, {
            "GROQ_API_KEY": "test-key",
            "GROQ_MODEL": "openai/gpt-oss-120b",
        }, clear=False):
            with patch.object(providers.requests, "post", return_value=response):
                result = providers.groq_healthcheck()
        self.assertTrue(result["configured"])
        self.assertTrue(result["ready"])
        self.assertEqual(result["reason"], "")

    def test_groq_healthcheck_rejects_an_empty_completion(self):
        response = _Response({
            "choices": [{"finish_reason": "stop", "message": {"content": ""}}],
        })
        with patch.dict(os.environ, {
            "GROQ_API_KEY": "test-key",
            "GROQ_MODEL": "openai/gpt-oss-120b",
        }, clear=False):
            with patch.object(providers.requests, "post", return_value=response):
                result = providers.groq_healthcheck()
        self.assertTrue(result["configured"])
        self.assertFalse(result["ready"])
        self.assertIn("empty", result["reason"].casefold())

    def test_groq_paid_route_is_disabled_by_default(self):
        with patch.dict(os.environ, {"GROQ_API_KEY": "test-key", "ALLOW_GROQ_API": "false"}, clear=False):
            with patch.object(providers.requests, "post") as post:
                self.assertEqual(providers.generate_with_groq("prompt"), "")
                post.assert_not_called()

    def test_groq_run_budget_blocks_request_before_submission(self):
        with patch.dict(os.environ, {
            "GROQ_API_KEY": "test-key",
            "ALLOW_GROQ_API": "true",
            "GROQ_MAX_RUN_USD": "0.00001",
            "GROQ_MAX_OUTPUT_TOKENS": "512",
        }, clear=False):
            with patch.object(providers.requests, "post") as post:
                self.assertEqual(providers.generate_with_groq("write"), "")
                post.assert_not_called()
        self.assertEqual(providers.groq_usage_snapshot()["calls"], 0)

    def test_groq_actual_token_spend_limits_further_requests(self):
        response = _Response({
            "model": "openai/gpt-oss-120b",
            "choices": [{"finish_reason": "stop", "message": {"content": "Grounded output."}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 512, "total_tokens": 1512},
        })
        with patch.dict(os.environ, {
            "GROQ_API_KEY": "test-key",
            "ALLOW_GROQ_API": "true",
            "GROQ_MAX_RUN_USD": "0.001",
            "GROQ_MAX_OUTPUT_TOKENS": "512",
        }, clear=False):
            with patch.object(providers.requests, "post", return_value=response) as post:
                self.assertEqual(providers.generate_with_groq("prompt"), "Grounded output.")
                self.assertEqual(providers.generate_with_groq("prompt"), "")
        self.assertEqual(post.call_count, 1)
        usage = providers.groq_usage_snapshot()
        self.assertEqual(usage["calls"], 1)
        self.assertGreater(usage["spent_usd"], 0)
        self.assertEqual(usage["reserved_usd"], 0)

    def test_groq_truncated_response_is_rejected(self):
        response = _Response({
            "choices": [{"finish_reason": "length", "message": {"content": "Incomplete"}}]
        })
        with patch.dict(os.environ, {"GROQ_API_KEY": "test-key", "ALLOW_GROQ_API": "true"}, clear=False):
            with patch.object(providers.requests, "post", return_value=response):
                self.assertEqual(providers.generate_with_groq("prompt"), "")


class ContentStudioTests(unittest.TestCase):
    def test_ai_video_requires_positive_credit_ceiling(self):
        with patch.dict(os.environ, {
            "CONTENTSTUDIO_API_KEY": "test-key",
            "CONTENTSTUDIO_WORKSPACE_ID": "workspace",
            "CONTENTSTUDIO_AI_VIDEO_ENABLED": "true",
            "CONTENTSTUDIO_AI_VIDEO_MAX_CREDITS": "0",
            "CONTENTSTUDIO_VIDEO_MODEL": "model-x",
        }, clear=False):
            with patch.object(providers, "contentstudio_request") as request:
                with self.assertRaisesRegex(RuntimeError, "positive per-job ceiling"):
                    providers.contentstudio_generate_video("test scene")
                request.assert_not_called()

    def test_ai_video_estimates_cost_before_submitting(self):
        estimate = {"data": {"estimated_credits": 3}}
        submitted = {"data": {"job_id": "job-123", "status": "queued"}}
        with patch.dict(os.environ, {
            "CONTENTSTUDIO_API_KEY": "test-key",
            "CONTENTSTUDIO_WORKSPACE_ID": "workspace",
            "CONTENTSTUDIO_AI_VIDEO_ENABLED": "true",
            "CONTENTSTUDIO_AI_VIDEO_MAX_CREDITS": "5",
            "CONTENTSTUDIO_VIDEO_MODEL": "model-x",
        }, clear=False):
            with patch.object(providers, "contentstudio_request", side_effect=[estimate, submitted]) as request:
                result = providers.contentstudio_generate_video("a person walking", duration_seconds=5)
        self.assertEqual(result["job_id"], "job-123")
        self.assertEqual(result["estimated_credits"], 3)
        self.assertEqual(request.call_count, 2)
        self.assertTrue(request.call_args_list[0].args[0] == "POST")
        self.assertIn("/estimate", request.call_args_list[0].args[1])

    def test_ai_video_refuses_submission_when_estimate_has_no_credit_value(self):
        with patch.dict(os.environ, {
            "CONTENTSTUDIO_API_KEY": "test-key",
            "CONTENTSTUDIO_WORKSPACE_ID": "workspace",
            "CONTENTSTUDIO_AI_VIDEO_ENABLED": "true",
            "CONTENTSTUDIO_AI_VIDEO_MAX_CREDITS": "20",
            "CONTENTSTUDIO_VIDEO_MODEL": "model-x",
        }, clear=False):
            with patch.object(providers, "contentstudio_request", return_value={"data": {"estimated_seconds": 10}}) as request:
                with self.assertRaisesRegex(RuntimeError, "no credit amount"):
                    providers.contentstudio_generate_video("test scene")
        self.assertEqual(request.call_count, 1)
        self.assertIn("/estimate", request.call_args.args[1])

    def test_social_post_is_created_as_draft_only(self):
        with patch.dict(os.environ, {
            "CONTENTSTUDIO_DRAFTS_ENABLED": "true",
            "CONTENTSTUDIO_API_KEY": "test-key",
            "CONTENTSTUDIO_WORKSPACE_ID": "workspace",
            "CONTENTSTUDIO_ACCOUNT_IDS_ASTRO_TOBBY": "account-1,account-2",
        }, clear=False):
            with patch.object(providers, "contentstudio_request", return_value={"data": {"id": "post-123"}}) as request:
                result = providers.contentstudio_create_draft(
                    "astrotobby",
                    {"title": "Test title", "description": "Test description"},
                    "https://youtu.be/video123",
                )
        self.assertEqual(result["post_id"], "post-123")
        body = request.call_args.kwargs["json_body"]
        self.assertEqual(body["scheduling"]["publish_type"], "draft")
        self.assertEqual(body["accounts"], ["account-1", "account-2"])


class VeedProviderTests(unittest.TestCase):
    def test_reframe_estimated_cost_is_checked_before_paid_submission(self):
        with patch.dict(os.environ, {
            "VEED_API_KEY": "test-key",
            "VEED_REFRAME_ENABLED": "true",
            "VEED_REFRAME_MAX_USD": "0.50",
        }, clear=False):
            with patch.object(providers.requests, "post") as post:
                with self.assertRaisesRegex(RuntimeError, "exceeds configured ceiling"):
                    providers.veed_reframe_from_url(
                        "https://cdn.example/video.mp4",
                        "unused.mp4",
                        source_duration_seconds=61,
                    )
                post.assert_not_called()

    def test_reframe_downloads_completed_vertical_video_without_burning_captions(self):
        class DownloadResponse:
            def __init__(self, payload=None, content=b"v" * 12000):
                self._payload = payload
                self.content = content
            def raise_for_status(self):
                return None
            def json(self):
                return self._payload

        with tempfile.TemporaryDirectory() as directory:
            output_path = Path(directory) / "short_vertical.mp4"
            status = DownloadResponse({
                "data": {
                    "job_id": "job-456",
                    "status": "COMPLETED",
                    "result": {"video": {"url": "https://cdn.example/vertical.mp4"}},
                    "credits_charged": 50,
                }
            })
            download = DownloadResponse()
            with patch.dict(os.environ, {
                "VEED_API_KEY": "test-key",
                "VEED_REFRAME_ENABLED": "true",
                "VEED_REFRAME_MAX_USD": "0.50",
                "VEED_POLL_SECONDS": "3",
            }, clear=False):
                with patch.object(providers.requests, "post", return_value=DownloadResponse({
                    "data": {"job_id": "job-456", "status": "PROCESSING", "credits_estimated": 50}
                })) as post:
                    with patch.object(providers.requests, "get", side_effect=[status, download]):
                        with patch.object(providers.time, "sleep"):
                            with patch.object(providers.shutil, "which", return_value=None):
                                result = providers.veed_reframe_from_url(
                                    "https://cdn.example/source.mp4",
                                    output_path,
                                    source_duration_seconds=58,
                                )
            self.assertEqual(result["status"], "COMPLETED")
            self.assertEqual(result["estimated_usd"], 0.50)
            self.assertTrue(output_path.is_file())
            self.assertEqual(post.call_args.kwargs["json"]["captions"], "none")

    def test_veed_clean_audio_respects_cost_ceiling_before_upload(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "voice.wav"
            source.write_bytes(b"audio-data" * 2048)
            with patch.dict(os.environ, {
                "VEED_API_KEY": "test-key",
                "VEED_CLEAN_AUDIO_ENABLED": "true",
                "VEED_CLEAN_AUDIO_MAX_USD": "0.10",
                "CONTENTSTUDIO_API_KEY": "test-key",
                "CONTENTSTUDIO_WORKSPACE_ID": "workspace",
            }, clear=False):
                with patch.object(providers.shutil, "which", return_value="ffprobe"):
                    with patch.object(
                        providers.subprocess, "run",
                        return_value=Mock(stdout="900", returncode=0),
                    ):
                        with patch.object(providers, "contentstudio_upload_media") as upload:
                            result = providers.clean_audio_with_veed(source)
            self.assertIsNone(result)
            upload.assert_not_called()

    def test_veed_clean_audio_requires_a_positive_cost_ceiling(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "voice.wav"
            source.write_bytes(b"audio-data" * 2048)
            with patch.dict(os.environ, {
                "VEED_API_KEY": "test-key",
                "VEED_CLEAN_AUDIO_ENABLED": "true",
                "VEED_CLEAN_AUDIO_MAX_USD": "0",
                "CONTENTSTUDIO_API_KEY": "test-key",
                "CONTENTSTUDIO_WORKSPACE_ID": "workspace",
            }, clear=False):
                with patch.object(providers.shutil, "which", return_value="ffprobe"):
                    with patch.object(
                        providers.subprocess, "run",
                        return_value=Mock(stdout="60", returncode=0),
                    ):
                        with patch.object(providers, "contentstudio_upload_media") as upload:
                            result = providers.clean_audio_with_veed(source)
            self.assertIsNone(result)
            upload.assert_not_called()

    def test_veed_cleaning_is_disabled_by_default(self):
        env = dict(os.environ)
        env.pop("VEED_CLEAN_AUDIO_ENABLED", None)
        env.pop("VEED_API_KEY", None)
        with patch.dict(os.environ, env, clear=True):
            with patch.object(providers, "contentstudio_upload_media") as upload:
                self.assertIsNone(providers.clean_audio_with_veed("missing.wav"))
                upload.assert_not_called()


class ContentStudioMCPTextTests(unittest.TestCase):
    def setUp(self):
        self.tool = {
            "name": "ai_studio_chat",
            "description": "Chat with AI Studio to generate and refine long-form text content",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "prompt": {"type": "string"},
                    "system_prompt": {"type": "string"},
                    "max_words": {"type": "integer"},
                },
                "required": ["prompt"],
            },
        }

    def test_disabled_contentstudio_ai_text_route_does_not_call_mcp(self):
        with patch.dict(os.environ, {
            "CONTENTSTUDIO_AI_TEXT_ENABLED": "false",
            "CONTENTSTUDIO_API_KEY": "test-key",
        }, clear=False):
            with patch.object(providers, "_contentstudio_mcp_tools") as discover:
                self.assertEqual(
                    providers.generate_with_contentstudio_ai_text("script prompt", "system"),
                    "",
                )
                discover.assert_not_called()

    def test_healthcheck_only_accepts_discovered_text_writing_tools(self):
        with patch.dict(os.environ, {
            "CONTENTSTUDIO_AI_TEXT_ENABLED": "true",
            "CONTENTSTUDIO_API_KEY": "test-key",
        }, clear=False):
            with patch.object(providers, "_contentstudio_mcp_tools", return_value=[
                {"name": "images_generate", "description": "Generate an image from a prompt",
                 "inputSchema": {"type": "object", "properties": {"prompt": {"type": "string"}}}},
                self.tool,
            ]):
                result = providers.contentstudio_ai_text_healthcheck()
        self.assertTrue(result["ready"])
        self.assertEqual(result["tool"], "ai_studio_chat")

    def test_generation_uses_discovered_mcp_schema_and_enforces_word_ceiling(self):
        generated = " ".join(["supported"] * 80)
        response = {
            "result": {
                "content": [{"type": "text", "text": generated}],
            }
        }
        with patch.dict(os.environ, {
            "CONTENTSTUDIO_AI_TEXT_ENABLED": "true",
            "CONTENTSTUDIO_API_KEY": "test-key",
            "CONTENTSTUDIO_AI_TEXT_MAX_WORDS": "100",
        }, clear=False):
            with patch.object(providers, "_contentstudio_mcp_tools", return_value=[self.tool]):
                with patch.object(
                    providers, "_contentstudio_mcp_request",
                    side_effect=[
                        ({"result": {}}, "session-test"),
                        ({}, "session-test"),
                        (response, "session-test"),
                    ],
                ) as call:
                    output = providers.generate_with_contentstudio_ai_text(
                        "Write a 1,500-word source-grounded script.",
                        "Use the documentary style.",
                        purpose="test script",
                    )
        self.assertEqual(output, generated)
        self.assertEqual(call.call_args_list[2].args[0], "tools/call")
        args = call.call_args_list[2].args[1]
        self.assertEqual(args["name"], "ai_studio_chat")
        self.assertEqual(args["arguments"]["prompt"], "Write a 1,500-word source-grounded script.")
        self.assertEqual(args["arguments"]["system_prompt"], "Use the documentary style.")
        self.assertEqual(args["arguments"]["max_words"], 100)

    def test_over_limit_contentstudio_output_is_discarded(self):
        generated = " ".join(["word"] * 101)
        with patch.dict(os.environ, {
            "CONTENTSTUDIO_AI_TEXT_ENABLED": "true",
            "CONTENTSTUDIO_API_KEY": "test-key",
            "CONTENTSTUDIO_AI_TEXT_MAX_WORDS": "100",
        }, clear=False):
            with patch.object(providers, "_contentstudio_mcp_tools", return_value=[self.tool]):
                with patch.object(
                    providers, "_contentstudio_mcp_request",
                    side_effect=[
                        ({"result": {}}, "session-test"),
                        ({}, "session-test"),
                        ({"result": {"content": [{"type": "text", "text": generated}]}}, "session-test"),
                    ],
                ):
                    self.assertEqual(
                        providers.generate_with_contentstudio_ai_text("prompt", "system"),
                        "",
                    )


if __name__ == "__main__":
    unittest.main()
