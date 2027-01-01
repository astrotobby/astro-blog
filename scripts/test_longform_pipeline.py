"""Fast offline regression tests for the long-form scheduler and safety gates."""
import asyncio
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import longform_pipeline as pipeline


class LLMJsonParsingTests(unittest.TestCase):
    def test_strict_json_parses_without_repair(self):
        raw = '{"title":"AI watchdog","description":"A short summary","tags":["AI","technology"],"narration":"A supported account."}'
        data = pipeline.parse_model_json(raw)
        self.assertEqual(data["title"], "AI watchdog")
        self.assertEqual(data["tags"], ["AI", "technology"])

    def test_malformed_model_json_is_repaired(self):
        # Simulates an unescaped quote and a trailing comma in an LLM response.
        raw = '{"title":"AI watchdog","description":"A short summary","tags":["AI","technology",],"narration":"The report called the glasses "always listening" and raised concerns."'
        data = pipeline.parse_model_json(raw)
        self.assertEqual(data["title"], "AI watchdog")
        self.assertIn("always listening", data["narration"])
        self.assertEqual(data["tags"], ["AI", "technology"])

    def test_parse_model_json_extracts_fenced_payload_after_prose(self):
        narration = ("Verified source detail supports this spoken sentence. " * 180).strip() + "."
        payload = {
            "title": "Verified technology story",
            "description": "A sourced long-form report.",
            "tags": ["technology", "news", "analysis"],
            "narration": narration,
        }
        encoded = json.dumps(payload)
        wrapped = (
            "Here is the completed package after reviewing the source bundle.\n"
            "```json\n"
            + encoded
            + "\n```\n"
            "I kept every supported fact and closed the final sentence."
        )
        self.assertGreaterEqual(len(wrapped), 9000)
        parsed = pipeline.parse_model_json(wrapped)
        self.assertEqual(parsed["title"], payload["title"])
        self.assertEqual(parsed["narration"], payload["narration"])
        self.assertTrue(pipeline.valid_package_candidate(wrapped))

    def test_json_parse_failure_logs_a_short_safe_preview(self):
        raw = "Scorecard follows after this prose preamble. " + ("detail " * 40)
        logs = []
        with patch.object(pipeline, "log", side_effect=logs.append):
            with self.assertRaises(RuntimeError):
                pipeline.parse_model_json(raw)
        joined = "\n".join(logs)
        self.assertIn("JSON parse failed after wrapper extraction", joined)
        self.assertIn("preview=", joined)
        self.assertIn("output length", joined)
        self.assertLessEqual(len(pipeline._safe_output_preview(raw)), 123)


def _package_narration(word="verified", count=210):
    return " ".join([word] * count) + "."


def _valid_package_payload(**overrides):
    payload = {
        "title": "Verified technology story",
        "description": "A sourced long-form report.",
        "tags": ["technology", "news", "analysis"],
        "narration": _package_narration(),
    }
    payload.update(overrides)
    return payload


class PackageContractDiagnosticsTests(unittest.TestCase):
    def test_json_parse_error_reports_position_and_output_length(self):
        raw = "{not valid json"
        issues = pipeline.package_candidate_contract_issues(raw)
        self.assertTrue(any("JSON parse error at line" in item and "column" in item for item in issues))
        logs = []
        with patch.object(pipeline, "log", side_effect=logs.append):
            accepted = pipeline._accepted_provider_output(
                raw,
                pipeline.valid_package_candidate,
                "xKiro",
                pipeline.package_candidate_contract_issues,
            )
        self.assertEqual(accepted, "")
        joined = "\n".join(logs)
        self.assertIn("JSON parse error at line", joined)
        self.assertIn(f"output length {len(raw)} chars", joined)
        self.assertIn("preview=", joined)
        self.assertNotIn("AIzaSySecretPreviewToken", joined)

    def test_missing_keys_are_named_in_the_contract_rejection(self):
        raw = json.dumps({
            "description": "A sourced long-form report.",
            "narration": _package_narration(),
        })
        issues = pipeline.package_candidate_contract_issues(raw)
        self.assertIn("missing title", issues)
        self.assertIn("missing tags", issues)
        self.assertFalse(pipeline.valid_package_candidate(raw))
        logs = []
        with patch.object(pipeline, "log", side_effect=logs.append):
            accepted = pipeline._accepted_provider_output(
                raw,
                pipeline.valid_package_candidate,
                "Gemini gemini-3.5-flash-lite",
                pipeline.package_candidate_contract_issues,
            )
        self.assertEqual(accepted, "")
        joined = "\n".join(logs)
        self.assertIn("missing title", joined)
        self.assertIn("missing tags", joined)
        self.assertNotIn(_package_narration(), joined)

    def test_short_narration_reports_word_count_against_required_minimum(self):
        raw = json.dumps(_valid_package_payload(narration="Too short to pass."))
        issues = pipeline.package_candidate_contract_issues(raw)
        self.assertTrue(
            any(
                "narration word count" in item
                and "below the required 200" in item
                for item in issues
            )
        )
        self.assertFalse(pipeline.valid_package_candidate(raw))

    def test_integrity_issue_names_are_reported_without_narration_excerpts(self):
        narration = _package_narration() + " The result depends on several factors because."
        raw = json.dumps(_valid_package_payload(narration=narration))
        issues = pipeline.package_candidate_contract_issues(raw)
        self.assertTrue(
            any("incomplete sentence ending in 'because'" in item for item in issues)
        )
        logs = []
        with patch.object(pipeline, "log", side_effect=logs.append):
            accepted = pipeline._accepted_provider_output(
                raw,
                pipeline.valid_package_candidate,
                "xKiro",
                pipeline.package_candidate_contract_issues,
            )
        self.assertEqual(accepted, "")
        joined = "\n".join(logs)
        self.assertIn("incomplete sentence ending in 'because'", joined)
        self.assertNotIn("The result depends on several factors because.", joined)

    def test_fenced_and_prose_wrapped_json_is_repaired_and_accepted(self):
        payload = json.dumps(_valid_package_payload())
        fenced = (
            "Here is the package you asked for:\n```json\n"
            + payload
            + "\n```\nLet me know if you need edits."
        )
        repaired = pipeline.repair_provider_output_formatting(fenced)
        self.assertTrue(repaired.startswith("{"))
        self.assertNotIn("```", repaired)
        self.assertTrue(pipeline.valid_package_candidate(repaired))
        accepted = pipeline._accepted_provider_output(
            fenced,
            pipeline.valid_package_candidate,
            "Gemini gemini-3.1-flash-lite",
            pipeline.package_candidate_contract_issues,
        )
        self.assertTrue(pipeline.valid_package_candidate(accepted))
        self.assertEqual(json.loads(accepted)["title"], "Verified technology story")
        self.assertNotIn("Here is the package", accepted)

        prose = "Sure, here you go:\n" + payload + "\nHope that helps."
        accepted_prose = pipeline._accepted_provider_output(
            prose,
            pipeline.valid_package_candidate,
            "xKiro",
            pipeline.package_candidate_contract_issues,
        )
        self.assertTrue(pipeline.valid_package_candidate(accepted_prose))
        self.assertEqual(json.loads(accepted_prose)["description"], "A sourced long-form report.")

    def test_trailing_commas_are_repaired_without_changing_narration(self):
        payload = _valid_package_payload()
        raw = (
            '{"title":"Verified technology story","description":"A sourced long-form report.",'
            '"tags":["technology","news","analysis",],"narration":'
            + json.dumps(payload["narration"])
            + ",}"
        )
        repaired = pipeline.repair_provider_output_formatting(raw)
        self.assertTrue(pipeline.valid_package_candidate(repaired))
        self.assertEqual(json.loads(repaired)["narration"], payload["narration"])
        accepted = pipeline._accepted_provider_output(
            raw,
            pipeline.valid_package_candidate,
            "xKiro",
            pipeline.package_candidate_contract_issues,
        )
        self.assertEqual(json.loads(accepted)["narration"], payload["narration"])

    def test_invalid_content_is_still_rejected_after_formatting_repair(self):
        short = json.dumps(_valid_package_payload(narration="Too short to keep."))
        missing = json.dumps({
            "description": "A sourced long-form report.",
            "tags": ["technology"],
            "narration": _package_narration(),
        })
        broken = json.dumps(_valid_package_payload(
            narration=_package_narration() + " The result depends on several factors because."
        ))
        for raw in (short, missing, broken):
            wrapped = "```json\n" + raw + "\n```"
            repaired = pipeline.repair_provider_output_formatting(wrapped)
            self.assertFalse(pipeline.valid_package_candidate(wrapped))
            self.assertFalse(pipeline.valid_package_candidate(repaired))
            accepted = pipeline._accepted_provider_output(
                wrapped,
                pipeline.valid_package_candidate,
                "Gemini gemini-3.5-flash-lite",
                pipeline.package_candidate_contract_issues,
            )
            self.assertEqual(accepted, "")

    def test_exhausted_chain_error_includes_each_provider_contract_reason(self):
        short = json.dumps(_valid_package_payload(narration="Too short to keep."))
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODELS": "gemini-3.1-flash-lite",
            "GEMINI_FALLBACK_MODEL": "",
        }
        response = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"candidates": [{"content": {"parts": [{"text": short}]}}]},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", return_value=response) as gemini_post:
                with patch.object(pipeline, "_generate_with_manus_fallback", return_value=short) as manus:
                    with patch.object(pipeline, "_generate_with_experiential_labs", return_value=""):
                        with patch.object(pipeline, "_generate_with_xkiro", return_value=short) as xkiro:
                            with patch.object(pipeline, "_generate_with_openrouter", return_value=""):
                                with patch.object(pipeline, "_generate_with_free_opencode", return_value=""):
                                    with patch.object(pipeline, "_generate_with_freellmapi", return_value=""):
                                        with patch.object(pipeline, "_generate_with_claude_code_subscription", return_value=""):
                                            with patch.object(pipeline, "_generate_with_anthropic_api", return_value=""):
                                                with self.assertRaises(RuntimeError) as raised:
                                                    pipeline._generate_text(
                                                        "prompt",
                                                        "system",
                                                        "unused",
                                                        validator=pipeline.valid_package_candidate,
                                                        diagnoser=pipeline.package_candidate_contract_issues,
                                                    )
        message = str(raised.exception)
        self.assertIn("zero-cost policy", message)
        self.assertIn("narration word count", message)
        self.assertIn("below the required 200", message)
        self.assertIn("gemini-3.5-flash-lite:contract", message)
        self.assertIn("xKiro:invalid", message)
        self.assertIn("Manus:invalid", message)
        self.assertGreaterEqual(gemini_post.call_count, 1)
        manus.assert_called()
        xkiro.assert_called()


class LLMAuthenticationTests(unittest.TestCase):
    def setUp(self):
        pipeline._reset_gemini_key_pool_state()

    def test_invalid_gemini_output_falls_through_to_another_script_provider(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODELS": "",
            "GEMINI_FALLBACK_MODEL": "",
        }
        response = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"candidates": [{"content": {"parts": [{"text": "malformed package"}]}}]},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", return_value=response):
                with patch.object(pipeline, "_generate_with_manus_fallback", return_value=""):
                    with patch.object(pipeline, "_generate_with_experiential_labs", return_value="usable package") as experiential:
                        with patch.object(pipeline, "_generate_with_xkiro") as xkiro:
                            output = pipeline._generate_text(
                                "prompt",
                                "system",
                                "unused",
                                validator=lambda candidate: candidate == "usable package",
                            )
        self.assertEqual(output, "usable package")
        experiential.assert_called_once()
        xkiro.assert_not_called()

    def test_independent_editorial_stage_prefers_another_provider_before_gemini(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
        }
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline, "_generate_with_manus_fallback", return_value=""):
                with patch.object(pipeline, "_generate_with_openrouter", return_value="independent review") as openrouter:
                    with patch.object(pipeline.requests, "post") as gemini:
                        output = pipeline._generate_text(
                            "review prompt",
                            "system",
                            "unused",
                            validator=lambda candidate: candidate == "independent review",
                            prefer_fallback=True,
                            provider_order=("Manus", "OpenRouter"),
                        )
        self.assertEqual(output, "independent review")
        openrouter.assert_called_once()
        gemini.assert_not_called()

    def test_invalid_fallback_provider_output_does_not_block_next_provider(self):
        values = {
            "GEMINI_API_KEY": "",
            "ALLOW_GEMINI_API": "false",
        }
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline, "_generate_with_manus_fallback", return_value="not JSON"):
                with patch.object(pipeline, "_generate_with_openrouter", return_value="valid JSON") as openrouter:
                    output = pipeline._generate_text(
                        "prompt",
                        "system",
                        "unused",
                        validator=lambda candidate: candidate == "valid JSON",
                    )
        self.assertEqual(output, "valid JSON")
        openrouter.assert_called_once()

    def test_gemini_generate_content_uses_secret_header_and_extracts_model_text(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "CLAUDE_CODE_OAUTH_TOKEN": "must-not-be-used",
        }
        response = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"candidates": [{"content": {"parts": [{"text": "generated text"}]}}]},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", return_value=response) as post:
                output = pipeline._generate_text("prompt", "system", "unused-anthropic-model")
        self.assertEqual(output, "generated text")
        self.assertEqual(post.call_args.kwargs["headers"]["x-goog-api-key"], "test-gemini-key")
        self.assertEqual(
            post.call_args.args[0],
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
        )
        self.assertEqual(
            post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"],
            "prompt",
        )
        self.assertEqual(
            post.call_args.kwargs["json"]["systemInstruction"]["parts"][0]["text"],
            "system",
        )
        self.assertEqual(
            post.call_args.kwargs["json"]["generationConfig"]["maxOutputTokens"],
            pipeline.GEMINI_LONGFORM_MAX_OUTPUT_TOKENS,
        )
        self.assertGreaterEqual(pipeline.GEMINI_LONGFORM_MAX_OUTPUT_TOKENS, 8192)
        self.assertEqual(post.call_args.kwargs["timeout"], pipeline.GEMINI_REQUEST_TIMEOUT)

    def test_gemini_package_stage_requests_schema_constrained_json(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODELS": "",
            "GEMINI_FALLBACK_MODEL": "",
        }
        package_text = json.dumps(_valid_package_payload())
        response = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"candidates": [{"content": {"parts": [{"text": package_text}]}}]},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", return_value=response) as post:
                output = pipeline._generate_text(
                    "package prompt",
                    "package system",
                    "unused-model",
                    validator=pipeline.valid_package_candidate,
                    diagnoser=pipeline.package_candidate_contract_issues,
                    response_schema=pipeline.LONGFORM_PACKAGE_RESPONSE_SCHEMA,
                )
        self.assertTrue(pipeline.valid_package_candidate(output))
        generation = post.call_args.kwargs["json"]["generationConfig"]
        self.assertEqual(generation["responseMimeType"], "application/json")
        self.assertGreaterEqual(generation["maxOutputTokens"], 8192)
        self.assertEqual(
            generation["responseJsonSchema"],
            pipeline.LONGFORM_PACKAGE_RESPONSE_SCHEMA,
        )
        self.assertEqual(
            set(generation["responseJsonSchema"]["required"]),
            {"title", "description", "tags", "narration"},
        )
        self.assertEqual(post.call_args.kwargs["headers"]["x-goog-api-key"], "test-gemini-key")


    def test_gemini_retries_once_when_schema_valid_package_fails_integrity(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODELS": "",
            "GEMINI_FALLBACK_MODEL": "",
        }
        invalid_package = _valid_package_payload(
            narration=_package_narration()
            + " The final sentence is incomplete because."
        )
        rejected = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "candidates": [{
                    "content": {"parts": [{"text": json.dumps(invalid_package)}]}
                }]
            },
        )
        repaired_package = _valid_package_payload()
        repaired = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "candidates": [{
                    "content": {"parts": [{"text": json.dumps(repaired_package)}]}
                }]
            },
        )

        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=[rejected, repaired]) as post:
                output = pipeline._generate_text(
                    "original task and source evidence",
                    "use only supplied evidence",
                    "unused-model",
                    validator=pipeline.valid_package_candidate,
                    diagnoser=pipeline.package_candidate_contract_issues,
                    response_schema=pipeline.LONGFORM_PACKAGE_RESPONSE_SCHEMA,
                )

        self.assertTrue(pipeline.valid_package_candidate(output))
        self.assertEqual(json.loads(output)["narration"], repaired_package["narration"])
        self.assertEqual(post.call_count, 2)
        self.assertIn(
            "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent",
            post.call_args_list[0].args[0],
        )
        self.assertEqual(post.call_args_list[1].args[0], post.call_args_list[0].args[0])
        retry_prompt = post.call_args_list[1].kwargs["json"]["contents"][0]["parts"][0]["text"]
        self.assertIn("REPAIR THE PREVIOUS LONG-FORM JSON RESPONSE", retry_prompt)
        self.assertIn("ORIGINAL TASK AND SOURCE EVIDENCE", retry_prompt)
        self.assertIn("REJECTED RESPONSE", retry_prompt)
        self.assertIn("incomplete sentence endings", retry_prompt)
        self.assertEqual(
            post.call_args_list[1].kwargs["json"]["generationConfig"]["responseJsonSchema"],
            pipeline.LONGFORM_PACKAGE_RESPONSE_SCHEMA,
        )

    def test_gemini_contract_repair_remains_fail_closed_after_one_retry(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODELS": "",
            "GEMINI_FALLBACK_MODEL": "",
        }
        invalid = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "candidates": [{
                    "content": {"parts": [{"text": "This is not valid JSON."}]}
                }]
            },
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", return_value=invalid) as post:
                with patch.object(pipeline, "_generate_with_configured_fallbacks", return_value=""):
                    with self.assertRaises(RuntimeError) as raised:
                        pipeline._generate_text(
                            "original task and source evidence",
                            "use only supplied evidence",
                            "unused-model",
                            validator=pipeline.valid_package_candidate,
                            diagnoser=pipeline.package_candidate_contract_issues,
                            response_schema=pipeline.LONGFORM_PACKAGE_RESPONSE_SCHEMA,
                        )
        self.assertIn("failed the requested stage contract", str(raised.exception))
        self.assertEqual(post.call_count, 2)


    def test_gemini_retries_503_then_falls_back_to_supported_model(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODEL": "",
            "GEMINI_FALLBACK_MODELS": "gemini-3.1-flash-lite",
        }
        unavailable = pipeline.requests.Response()
        unavailable.status_code = 503
        unavailable.headers["Retry-After"] = "1"
        success = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"candidates": [{"content": {"parts": [{"text": "fallback text"}]}}]},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=[unavailable, unavailable, success]) as post:
                with patch.object(pipeline.time_module, "sleep") as sleep:
                    output = pipeline._generate_text("prompt", "system", "unused-model")
        self.assertEqual(output, "fallback text")
        self.assertEqual(post.call_count, 3)
        self.assertEqual(
            [
                call.args[0].split("/models/", 1)[1].split(":generateContent", 1)[0]
                for call in post.call_args_list
            ],
            ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
        )
        self.assertEqual(sleep.call_count, 1)

    def test_gemini_fallback_models_try_flash_lite_candidates_in_order(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODELS": "gemini-3.1-flash-lite,gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODEL": "",
        }
        unavailable = pipeline.requests.Response()
        unavailable.status_code = 503
        success = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"candidates": [{"content": {"parts": [{"text": "Flash-Lite fallback text"}]}}]},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=[unavailable, unavailable, success]) as post:
                with patch.object(pipeline.time_module, "sleep") as sleep:
                    output = pipeline._generate_text("prompt", "system", "unused-model")
        self.assertEqual(output, "Flash-Lite fallback text")
        self.assertEqual(
            [
                call.args[0].split("/models/", 1)[1].split(":generateContent", 1)[0]
                for call in post.call_args_list
            ],
            ["gemini-3.5-flash-lite", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"],
        )
        self.assertEqual(post.call_args_list[2].kwargs["timeout"], pipeline.GEMINI_REQUEST_TIMEOUT)
        self.assertEqual(sleep.call_count, 1)

    def test_claude_subscription_oauth_is_not_used_under_zero_cost_policy(self):
        values = {
            "CLAUDE_CODE_OAUTH_TOKEN": "test-oauth-token",
            "ANTHROPIC_API_KEY": "test-api-key-with-no-credit",
        }
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.shutil, "which", return_value="/usr/bin/claude") as which:
                with patch.object(pipeline.subprocess, "run") as run:
                    with self.assertRaisesRegex(RuntimeError, "zero-cost policy"):
                        pipeline._generate_text("prompt", "system prompt", "claude-sonnet-5")
        which.assert_not_called()
        run.assert_not_called()

    def test_configured_claude_oauth_without_explicit_paid_opt_in_is_ignored(self):
        with patch.object(
            pipeline, "env",
            side_effect=lambda name, default=None: "test-token" if name == "CLAUDE_CODE_OAUTH_TOKEN" else default,
        ), patch.object(pipeline.shutil, "which") as which:
            with self.assertRaisesRegex(RuntimeError, "zero-cost policy"):
                pipeline._generate_text("prompt", "system", "claude-sonnet-5")
        which.assert_not_called()


    def test_gemini_outage_uses_opencode_before_anthropic(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODEL": "",
            "GEMINI_FALLBACK_MODELS": "",
            "OPENCODE_API_KEY": "test-opencode-key",
            "OPENCODE_FALLBACK_MODELS": "opencode/nemotron-3.5-lightning-free,opencode/deepseek-v4.1-flash-free",
            "ANTHROPIC_API_KEY": "must-not-be-used",
        }
        unavailable = pipeline.requests.Response()
        unavailable.status_code = 503
        unavailable.headers["Retry-After"] = "1"
        result = SimpleNamespace(returncode=0, stdout='{"title":"OpenCode output"}', stderr="")
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=[unavailable] * 2):
                with patch.object(pipeline.time_module, "sleep"):
                    with patch.object(pipeline.shutil, "which", return_value="/usr/bin/opencode"):
                        with patch.object(pipeline.subprocess, "run", return_value=result) as run:
                            output = pipeline._generate_text("prompt", "system", "unused-model")
        self.assertEqual(output, '{"title":"OpenCode output"}')
        command = run.call_args.args[0]
        self.assertEqual(command[:7], [
            "/usr/bin/opencode", "run", "--standalone", "--agent", "script-only",
            "--model", "opencode/nemotron-3.5-lightning-free",
        ])
        child_env = run.call_args.kwargs["env"]
        self.assertEqual(child_env["OPENCODE_API_KEY"], "test-opencode-key")
        import json
        config = json.loads(child_env["OPENCODE_CONFIG_CONTENT"])
        self.assertEqual(config["agent"]["script-only"]["mode"], "primary")
        self.assertEqual(config["agent"]["script-only"]["permission"]["*"], "deny")
        self.assertIn("Do not call tools", command[-1])
        self.assertEqual(run.call_args.kwargs["timeout"], pipeline.OPENCODE_REQUEST_TIMEOUT)

    def test_openrouter_adapts_to_affordable_output_token_budget_after_http_402(self):
        values = {
            "OPENROUTER_API_KEY": "test-openrouter-key",
            "OPENROUTER_MODEL": "openrouter/auto",
            "OPENROUTER_FALLBACK_MODELS": "",
            "OPENROUTER_MAX_TOKENS": "4096",
        }
        error = pipeline.requests.Response()
        error.status_code = 402
        error._content = json.dumps({
            "error": {
                "message": (
                    "This request requires more credits, or fewer max_tokens. "
                    "You requested up to 11000 tokens, but can only afford 2232."
                )
            }
        }).encode("utf-8")
        success = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "model": "provider/model-version",
                "choices": [{"message": {"content": "Recovered text"}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 2000},
            },
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=[error, success]) as post:
                output = pipeline._generate_with_openrouter("user request", "system instructions")

        self.assertEqual(output, "Recovered text")
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0].kwargs["json"]["max_tokens"], 4096)
        self.assertEqual(post.call_args_list[1].kwargs["json"]["max_tokens"], 2232)
        self.assertEqual(
            pipeline._openrouter_affordable_output_tokens(
                "You requested 11,000 tokens, but can only afford 2,232."
            ),
            2232,
        )

    def test_openrouter_respects_configured_output_token_ceiling(self):
        values = {
            "OPENROUTER_API_KEY": "test-openrouter-key",
            "OPENROUTER_MODEL": "openrouter/auto",
            "OPENROUTER_FALLBACK_MODELS": "",
            "OPENROUTER_MAX_TOKENS": "2048",
        }
        response = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": "Bounded response"}, "finish_reason": "stop"}]},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", return_value=response) as post:
                output = pipeline._generate_with_openrouter("user request", "system instructions")
        self.assertEqual(output, "Bounded response")
        self.assertEqual(post.call_args.kwargs["json"]["max_tokens"], 2048)

    def test_manus_generic_fallback_normalizes_numbered_source_text_for_compaction(self):
        raw = (
            "ROLE: SCRIPT WRITER\n"
            + "\n".join(
                f"SOURCE {index}\nPublisher: Publisher {index}\n"
                f"Headline: Verified headline {index}\n"
                f"Text: " + (f"Evidence detail {index}. " * 260)
                for index in range(1, 7)
            )
        )
        normalized = pipeline._normalize_manus_fallback_source_labels(raw)
        compacted = pipeline.manus_pool.compact_manus_prompt(normalized)
        self.assertIn("SOURCE S1", compacted)
        self.assertIn("SOURCE S6", compacted)
        self.assertIn("Expanded report excerpt:", compacted)
        self.assertLess(len(compacted), len(normalized))
        self.assertLessEqual(len(compacted), pipeline.manus_pool.MAX_MANUS_PROMPT_CHARS)

    def test_openrouter_is_accepted_when_manus_pool_is_exhausted(self):
        narration = " ".join(["supported"] * 1000)
        response = json.dumps({
            "title": "A source-grounded technology story",
            "description": "A short, accurate report.",
            "tags": ["technology", "AI", "analysis", "software", "news", "research", "innovation", "explainer"],
            "narration": narration,
        })
        values = {
            "OPENROUTER_API_KEY": "test-openrouter-key",
            "LONGFORM_MODEL": "test-model",
        }

        class ExhaustedManusPool:
            def _eligible_accounts(self):
                raise pipeline.manus_pool.ManusPoolError(
                    "At least one idle Manus account with spendable credits is required; found 0."
                )
            def generate_longform_package(self, *args, **kwargs):
                raise pipeline.manus_pool.ManusPoolError(
                    "At least one idle Manus account with spendable credits is required; found 0."
                )

        passing_review = {
            "hook": 8.5, "story_arc": 8.5, "retention": 8.5, "pacing": 8.5,
            "specificity": 8.5, "payoff": 8.5, "clarity": 8.5, "overall": 8.5,
            # Non-blocking editorial notes must not overturn a passing numeric scorecard.
            "weaknesses": ["One optional transition could be tighter."],
        }
        lead = {
            "title": "A corroborated technology story",
            "url": "https://publisher.example/lead",
        }
        sources = [{
            "title": f"Independent report {number}",
            "publisher": f"Publisher {number}",
            "url": f"https://publisher{number}.example/story",
            "article_text": (
                "The publisher documents the same lead story with verifiable details. " * 100
            ),
            "summary": "Independent corroborating coverage.",
            "published_at": "2026-12-26T00:00:00Z",
        } for number in range(1, 4)]

        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.manus_pool.ManusPool, "is_configured", return_value=True):
                with patch.object(pipeline.manus_pool.ManusPool, "from_env", return_value=ExhaustedManusPool()):
                    with patch.object(pipeline, "_generate_text", return_value=response) as generate:
                        with patch.object(
                            pipeline, "review_narrative_engagement", return_value=passing_review
                        ):
                            package = pipeline.create_package("digital_nomad", lead, sources)

        self.assertEqual(package["word_count"], 1000)
        self.assertEqual(package["title"], "A source-grounded technology story")
        generate.assert_called_once()

    def test_free_gateway_honours_retry_after_on_http_429(self):
        rate_limited = pipeline.requests.Response()
        rate_limited.status_code = 429
        rate_limited.headers["Retry-After"] = "3"
        success = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "model": "qwen/qwen3.8-omni-flash:free",
                "choices": [{"message": {"content": "Recovered free response"}}],
                "usage": {"total_tokens": 120},
            },
        )
        with patch.object(pipeline.requests, "post", side_effect=[rate_limited, success]) as post:
            with patch.object(pipeline.time_module, "sleep") as sleep:
                output = pipeline._compatible_gateway_generate(
                    "xKiro",
                    "https://api.xkiro.com/v1",
                    "test-key",
                    ["qwen/qwen3.8-omni-flash:free"],
                    "prompt",
                    "system",
                )
        self.assertEqual(output, "Recovered free response")
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(3.0)

    def test_free_gateway_stops_after_provider_wide_rate_limit(self):
        first = pipeline.requests.Response()
        first.status_code = 429
        second = pipeline.requests.Response()
        second.status_code = 429
        with patch.object(pipeline.requests, "post", side_effect=[first, second]) as post:
            with patch.object(pipeline.time_module, "sleep") as sleep:
                output = pipeline._compatible_gateway_generate(
                    "xKiro",
                    "https://api.xkiro.com/v1",
                    "test-key",
                    ["model-a:free", "model-b:free", "model-c:free"],
                    "prompt",
                    "system",
                )
        self.assertEqual(output, "")
        self.assertEqual(post.call_count, 2)
        self.assertEqual(sleep.call_count, 1)
        self.assertEqual(sleep.call_args.args[0], 15.0)

    def test_openrouter_alone_satisfies_initial_text_provider_guard(self):
        values = {"OPENROUTER_API_KEY": "test-openrouter-key"}
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            self.assertTrue(pipeline._has_text_provider_configured())

    def test_openrouter_defaults_to_free_route_even_when_auto_is_configured(self):
        values = {
            "OPENROUTER_API_KEY": "test-openrouter-key",
            "OPENROUTER_MODEL": "openrouter/auto",
            "OPENROUTER_FALLBACK_MODELS": "",
            "ALLOW_PAID_OPENROUTER_FALLBACK": "false",
        }
        response = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "model": "provider/free-model",
                "choices": [{"message": {"content": "Free-only response"}, "finish_reason": "stop"}],
                "usage": {"total_tokens": 900},
            },
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", return_value=response) as post:
                output = pipeline._generate_with_openrouter("user request", "system instructions")
        self.assertEqual(output, "Free-only response")
        self.assertEqual(post.call_args.kwargs["json"]["model"], "openrouter/free")

    def test_openrouter_retries_truncated_free_completion_with_lower_token_ceiling(self):
        values = {
            "OPENROUTER_API_KEY": "test-openrouter-key",
            "OPENROUTER_MODEL": "openrouter/auto",
            "OPENROUTER_FALLBACK_MODELS": "",
            "ALLOW_PAID_OPENROUTER_FALLBACK": "false",
            "OPENROUTER_MAX_TOKENS": "4096",
            "OPENROUTER_TRUNCATION_RETRY_MAX_TOKENS": "3072",
        }
        truncated = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "model": "provider/free-model",
                "choices": [{"message": {"content": "partial"}, "finish_reason": "length"}],
                "usage": {"completion_tokens": 4096, "total_tokens": 5000},
            },
        )
        complete = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "model": "provider/free-model",
                "choices": [{"message": {"content": "Complete script"}, "finish_reason": "stop"}],
                "usage": {"completion_tokens": 2800, "total_tokens": 3600},
            },
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=[truncated, complete]) as post:
                output = pipeline._generate_with_openrouter("user request", "system instructions")
        self.assertEqual(output, "Complete script")
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0].kwargs["json"]["model"], "openrouter/free")
        self.assertEqual(post.call_args_list[0].kwargs["json"]["max_tokens"], 4096)
        self.assertEqual(post.call_args_list[1].kwargs["json"]["max_tokens"], 3072)

    def test_openrouter_returns_chat_completion_and_uses_bearer_secret(self):
        values = {
            "OPENROUTER_API_KEY": "test-openrouter-key",
            "OPENROUTER_MODEL": "openrouter/auto",
            "OPENROUTER_FALLBACK_MODELS": "",
            "ALLOW_PAID_OPENROUTER_FALLBACK": "true",
        }
        response = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "model": "provider/model-version",
                "choices": [{"message": {"content": "OpenRouter long-form text"}}],
                "usage": {"total_tokens": 123},
            },
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", return_value=response) as post:
                output = pipeline._generate_with_openrouter("user request", "system instructions")
        self.assertEqual(output, "OpenRouter long-form text")
        self.assertEqual(post.call_args.args[0], "https://openrouter.ai/api/v1/chat/completions")
        self.assertEqual(post.call_args.kwargs["headers"]["Authorization"], "Bearer test-openrouter-key")
        self.assertEqual(post.call_args.kwargs["json"]["model"], "openrouter/auto")
        self.assertEqual(post.call_args.kwargs["json"]["messages"][0]["content"], "system instructions")

    def test_manus_failure_routes_to_openrouter_before_opencode(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODEL": "",
            "GEMINI_FALLBACK_MODELS": "",
            "OPENROUTER_API_KEY": "test-openrouter-key",
            "OPENROUTER_MODEL": "openrouter/auto",
            "OPENROUTER_FALLBACK_MODELS": "",
        }
        gemini_error = pipeline.requests.Response()
        gemini_error.status_code = 401
        openrouter_success = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": "OpenRouter fallback text"}}]},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=[gemini_error, openrouter_success]):
                with patch.object(pipeline, "_generate_with_manus_fallback", return_value="") as manus:
                    with patch.object(pipeline, "_generate_with_free_opencode") as opencode:
                        output = pipeline._generate_text("prompt", "system", "unused-model")
        self.assertEqual(output, "OpenRouter fallback text")
        manus.assert_called_once()
        opencode.assert_not_called()

    def test_openrouter_failure_continues_to_free_opencode(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODEL": "",
            "GEMINI_FALLBACK_MODELS": "",
            "OPENROUTER_API_KEY": "test-openrouter-key",
            "OPENROUTER_MODEL": "openrouter/auto",
            "OPENROUTER_FALLBACK_MODELS": "",
        }
        gemini_error = pipeline.requests.Response()
        gemini_error.status_code = 401
        openrouter_error = pipeline.requests.Response()
        openrouter_error.status_code = 401
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=[gemini_error, openrouter_error]):
                with patch.object(pipeline, "_generate_with_manus_fallback", return_value=""):
                    with patch.object(pipeline, "_generate_with_free_opencode", return_value="Free fallback") as opencode:
                        output = pipeline._generate_text("prompt", "system", "unused-model")
        self.assertEqual(output, "Free fallback")
        opencode.assert_called_once_with("prompt", "system")

    def test_openrouter_model_list_is_unique_and_ordered(self):
        self.assertEqual(
            pipeline._openrouter_model_ids("openrouter/auto,openrouter/free,openrouter/auto"),
            ["openrouter/auto", "openrouter/free"],
        )

    def test_gemini_outage_uses_manus_before_opencode(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODEL": "",
            "GEMINI_FALLBACK_MODELS": "",
            "OPENCODE_API_KEY": "test-opencode-key",
            "OPENCODE_FALLBACK_MODELS": "opencode/deepseek-v4.1-flash-free",
        }
        unavailable = pipeline.requests.Response()
        unavailable.status_code = 401
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", return_value=unavailable):
                with patch.object(pipeline, "_generate_with_manus_fallback", return_value="Manus script JSON") as manus:
                    with patch.object(pipeline, "_generate_with_free_opencode") as opencode:
                        output = pipeline._generate_text("prompt", "system", "unused-model")
        self.assertEqual(output, "Manus script JSON")
        manus.assert_called_once_with("prompt", "system", "unused-model", purpose="gemini-failure")
        opencode.assert_not_called()

    def test_no_gemini_uses_manus_before_opencode(self):
        values = {
            "GEMINI_API_KEY": "",
            "ALLOW_GEMINI_API": "true",
            "OPENCODE_API_KEY": "test-opencode-key",
            "OPENCODE_FALLBACK_MODELS": "opencode/deepseek-v4.1-flash-free",
        }
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline, "_generate_with_manus_fallback", return_value="Manus script JSON") as manus:
                with patch.object(pipeline, "_generate_with_free_opencode") as opencode:
                    output = pipeline._generate_text("prompt", "system", "unused-model")
        self.assertEqual(output, "Manus script JSON")
        manus.assert_called_once_with("prompt", "system", "unused-model", purpose="gemini-unconfigured")
        opencode.assert_not_called()

    def test_gemini_api_keys_pool_rotates_on_429_without_logging_secrets(self):
        values = {
            "GEMINI_API_KEYS": "pool-key-one, pool-key-two\npool-key-three",
            "GEMINI_API_KEY": "legacy-alias-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODEL": "",
            "GEMINI_FALLBACK_MODELS": "",
        }
        rate_limited = pipeline.requests.Response()
        rate_limited.status_code = 429
        success = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"candidates": [{"content": {"parts": [{"text": "rotated pool text"}]}}]},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=[rate_limited, success]) as post:
                with patch.object(pipeline.time_module, "sleep") as sleep:
                    with patch.object(pipeline, "log") as logged:
                        output = pipeline._generate_text("prompt", "system", "unused-model")
        self.assertEqual(output, "rotated pool text")
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0].kwargs["headers"]["x-goog-api-key"], "pool-key-one")
        self.assertEqual(post.call_args_list[1].kwargs["headers"]["x-goog-api-key"], "pool-key-two")
        sleep.assert_not_called()
        logged_text = " ".join(str(call.args[0]) for call in logged.call_args_list)
        for secret in ("pool-key-one", "pool-key-two", "pool-key-three", "legacy-alias-key"):
            self.assertNotIn(secret, logged_text)

    def test_exhausted_gemini_pool_fails_over_to_manus_without_stalling(self):
        values = {
            "GEMINI_API_KEYS": "dead-key-a,dead-key-b",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODELS": "gemini-3.1-flash-lite",
            "GEMINI_FALLBACK_MODEL": "",
        }
        unauthorized = pipeline.requests.Response()
        unauthorized.status_code = 401
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", return_value=unauthorized) as post:
                with patch.object(pipeline.time_module, "sleep") as sleep:
                    with patch.object(pipeline, "_generate_with_manus_fallback", return_value="Manus after Gemini pool") as manus:
                        output = pipeline._generate_text("prompt", "system", "unused-model")
        self.assertEqual(output, "Manus after Gemini pool")
        self.assertEqual(post.call_count, 2)
        sleep.assert_not_called()
        manus.assert_called_once()

    def test_contract_error_does_not_evict_healthy_gemini_keys(self):
        values = {
            "GEMINI_API_KEYS": "healthy-key-one,healthy-key-two,healthy-key-three",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODELS": "gemini-3.1-flash-lite",
            "GEMINI_FALLBACK_MODEL": "",
        }
        invalid = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "candidates": [{
                    "content": {"parts": [{"text": "This is not valid JSON."}]},
                    "finishReason": "STOP",
                }]
            },
        )
        pipeline._reset_gemini_key_pool_state()
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", return_value=invalid) as post:
                with patch.object(pipeline, "_generate_with_configured_fallbacks", return_value="fallback package"):
                    output = pipeline._generate_text(
                        "prompt",
                        "system",
                        "unused",
                        validator=pipeline.valid_package_candidate,
                        diagnoser=pipeline.package_candidate_contract_issues,
                        response_schema=pipeline.LONGFORM_PACKAGE_RESPONSE_SCHEMA,
                    )
            self.assertEqual(output, "fallback package")
            used_keys = [call.kwargs["headers"]["x-goog-api-key"] for call in post.call_args_list]
            self.assertTrue(used_keys)
            self.assertEqual(set(used_keys), {"healthy-key-one"})
            self.assertEqual(
                pipeline._available_gemini_keys(),
                ["healthy-key-one", "healthy-key-two", "healthy-key-three"],
            )
            pipeline._mark_gemini_key_unavailable("healthy-key-two", "contract")
            self.assertEqual(
                pipeline._available_gemini_keys(),
                ["healthy-key-one", "healthy-key-two", "healthy-key-three"],
            )

    def test_gemini_json_stage_retries_without_mime_type_after_http_400(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODELS": "",
            "GEMINI_FALLBACK_MODEL": "",
        }
        rejected = pipeline.requests.Response()
        rejected.status_code = 400
        package_text = json.dumps(_valid_package_payload())
        success = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"candidates": [{"content": {"parts": [{"text": package_text}]}}]},
        )
        posted_configs = []

        def capture_post(*args, **kwargs):
            posted_configs.append(dict(kwargs["json"]["generationConfig"]))
            if len(posted_configs) == 1:
                return rejected
            return success

        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=capture_post):
                output = pipeline._generate_text(
                    "package prompt",
                    "package system",
                    "unused-model",
                    validator=pipeline.valid_package_candidate,
                    diagnoser=pipeline.package_candidate_contract_issues,
                    response_schema=pipeline.LONGFORM_PACKAGE_RESPONSE_SCHEMA,
                    json_output=True,
                )
        self.assertTrue(pipeline.valid_package_candidate(output))
        self.assertEqual(posted_configs[0]["responseMimeType"], "application/json")
        self.assertNotIn("responseMimeType", posted_configs[1])
        self.assertGreaterEqual(posted_configs[0]["maxOutputTokens"], 8192)

    def test_gemini_outage_falls_back_to_freellmapi_before_anthropic(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODEL": "",
            "GEMINI_FALLBACK_MODELS": "",
            "FREELLMAPI_API_KEY": "test-local-profile-key",
            "FREELLMAPI_BASE_URL": "http://127.0.0.1:3001/v1",
            "FREELLMAPI_MODEL": "auto:smart",
            "ANTHROPIC_API_KEY": "must-not-be-used",
        }
        unavailable = pipeline.requests.Response()
        unavailable.status_code = 503
        unavailable.headers["Retry-After"] = "1"
        free_success = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": "FreeLLMAPI script JSON"}}]},
            headers={"X-Routed-Via": "ovh/example-free-model"},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=[unavailable] * 2 + [free_success]) as post:
                with patch.object(pipeline.time_module, "sleep"):
                    output = pipeline._generate_text("prompt", "system", "unused-model")
        self.assertEqual(output, "FreeLLMAPI script JSON")
        self.assertEqual(post.call_count, 3)
        self.assertEqual(post.call_args.kwargs["timeout"], (10, 600))
        call = post.call_args
        self.assertEqual(call.kwargs["json"]["max_tokens"], 4096)
        self.assertEqual(call.args[0], "http://127.0.0.1:3001/v1/chat/completions")
        self.assertEqual(call.kwargs["headers"]["Authorization"], "Bearer test-local-profile-key")
        self.assertEqual(call.kwargs["json"]["model"], "auto:smart")

    def test_freellmapi_retries_transient_502_then_returns_script(self):
        values = {
            "FREELLMAPI_API_KEY": "test-local-profile-key",
            "FREELLMAPI_BASE_URL": "http://127.0.0.1:3001/v1",
            "FREELLMAPI_MODEL": "koboldcpp/Qwen4-35B-A3B",
            "FREELLMAPI_MAX_ATTEMPTS": "3",
            "FREELLMAPI_REQUEST_TIMEOUT_SECONDS": "600",
        }
        unavailable = pipeline.requests.Response()
        unavailable.status_code = 502
        unavailable.raise_for_status = lambda: (_ for _ in ()).throw(
            pipeline.requests.HTTPError(response=unavailable)
        )
        success = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": "Recovered script JSON"}}]},
            headers={"X-Routed-Via": "aihorde/Qwen4"},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=[unavailable, success]) as post:
                with patch.object(pipeline.time_module, "sleep") as sleep:
                    output = pipeline._generate_with_freellmapi("prompt", "system")
        self.assertEqual(output, "Recovered script JSON")
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args.kwargs["timeout"], (10, 600))
        sleep.assert_called_once_with(5)

    def test_freellmapi_honors_upstream_retry_after_on_429(self):
        values = {
            "FREELLMAPI_API_KEY": "test-local-profile-key",
            "FREELLMAPI_BASE_URL": "http://127.0.0.1:3001/v1",
            "FREELLMAPI_MODEL": "koboldcpp/Qwen3-8B",
            "FREELLMAPI_MAX_ATTEMPTS": "4",
            "FREELLMAPI_REQUEST_TIMEOUT_SECONDS": "600",
        }
        rate_limited = pipeline.requests.Response()
        rate_limited.status_code = 429
        rate_limited.headers["Retry-After"] = "17"
        rate_limited.raise_for_status = lambda: (_ for _ in ()).throw(
            pipeline.requests.HTTPError(response=rate_limited)
        )
        success = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": "Recovered after provider cooldown"}}]},
            headers={"X-Routed-Via": "aihorde/Qwen3-8B"},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=[rate_limited, success]) as post:
                with patch.object(pipeline.time_module, "sleep") as sleep:
                    output = pipeline._generate_with_freellmapi("review prompt", "system")
        self.assertEqual(output, "Recovered after provider cooldown")
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(17.0)

    def test_freellmapi_uses_short_bounded_backoff_for_429_without_retry_after(self):
        values = {
            "FREELLMAPI_API_KEY": "test-local-profile-key",
            "FREELLMAPI_BASE_URL": "http://127.0.0.1:3001/v1",
            "FREELLMAPI_MODEL": "koboldcpp/Qwen3-8B",
            "FREELLMAPI_MAX_ATTEMPTS": "4",
            "FREELLMAPI_REQUEST_TIMEOUT_SECONDS": "600",
        }
        rate_limited = pipeline.requests.Response()
        rate_limited.status_code = 429
        rate_limited.raise_for_status = lambda: (_ for _ in ()).throw(
            pipeline.requests.HTTPError(response=rate_limited)
        )
        success = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": "Recovered on second request"}}]},
            headers={"X-Routed-Via": "aihorde/Qwen3-8B"},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=[rate_limited, success]) as post:
                with patch.object(pipeline.time_module, "sleep") as sleep:
                    output = pipeline._generate_with_freellmapi("review prompt", "system")
        self.assertEqual(output, "Recovered on second request")
        self.assertEqual(post.call_count, 2)
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [8.0])
        self.assertLessEqual(sum(call.args[0] for call in sleep.call_args_list), 20.0)

    def test_freellmapi_caps_retry_after_and_fails_fast_after_one_429_retry(self):
        values = {
            "FREELLMAPI_API_KEY": "test-local-profile-key",
            "FREELLMAPI_BASE_URL": "http://127.0.0.1:3001/v1",
            "FREELLMAPI_MODEL": "koboldcpp/Qwen3-8B",
            "FREELLMAPI_MAX_ATTEMPTS": "4",
            "FREELLMAPI_RETRY_MAX_DELAY_SECONDS": "300",
        }
        rate_limited = pipeline.requests.Response()
        rate_limited.status_code = 429
        rate_limited.headers["Retry-After"] = "300"
        rate_limited.raise_for_status = lambda: (_ for _ in ()).throw(
            pipeline.requests.HTTPError(response=rate_limited)
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", return_value=rate_limited) as post:
                with patch.object(pipeline.time_module, "sleep") as sleep:
                    output = pipeline._generate_with_freellmapi("review prompt", "system")
        self.assertEqual(output, "")
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(20.0)
        self.assertLessEqual(sum(call.args[0] for call in sleep.call_args_list), 20.0)

    def test_freellmapi_does_not_retry_permanent_404(self):
        values = {
            "FREELLMAPI_API_KEY": "test-local-profile-key",
            "FREELLMAPI_BASE_URL": "http://127.0.0.1:3001/v1",
            "FREELLMAPI_MODEL": "koboldcpp/Qwen4-35B-A3B",
            "FREELLMAPI_MAX_ATTEMPTS": "4",
        }
        missing = pipeline.requests.Response()
        missing.status_code = 404
        missing.raise_for_status = lambda: (_ for _ in ()).throw(
            pipeline.requests.HTTPError(response=missing)
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", return_value=missing) as post:
                with patch.object(pipeline.time_module, "sleep") as sleep:
                    output = pipeline._generate_with_freellmapi("prompt", "system")
        self.assertEqual(output, "")
        post.assert_called_once()
        sleep.assert_not_called()

    def test_freellmapi_does_not_retry_permanent_401(self):
        values = {
            "FREELLMAPI_API_KEY": "test-local-profile-key",
            "FREELLMAPI_BASE_URL": "http://127.0.0.1:3001/v1",
            "FREELLMAPI_MODEL": "koboldcpp/Qwen4-35B-A3B",
            "FREELLMAPI_MAX_ATTEMPTS": "3",
        }
        unauthorized = pipeline.requests.Response()
        unauthorized.status_code = 401
        unauthorized.raise_for_status = lambda: (_ for _ in ()).throw(
            pipeline.requests.HTTPError(response=unauthorized)
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", return_value=unauthorized) as post:
                with patch.object(pipeline.time_module, "sleep") as sleep:
                    output = pipeline._generate_with_freellmapi("prompt", "system")
        self.assertEqual(output, "")
        post.assert_called_once()
        sleep.assert_not_called()

    def test_freellmapi_timeout_is_configurable_and_bounded(self):
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: {
            "FREELLMAPI_REQUEST_TIMEOUT_SECONDS": "720",
        }.get(name, default)):
            self.assertEqual(pipeline.freellmapi_request_timeout(), (10, 720))
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: {
            "FREELLMAPI_REQUEST_TIMEOUT_SECONDS": "99999",
        }.get(name, default)):
            self.assertEqual(pipeline.freellmapi_request_timeout(), (10, 900))
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: {
            "FREELLMAPI_REQUEST_TIMEOUT_SECONDS": "invalid",
        }.get(name, default)):
            self.assertEqual(pipeline.freellmapi_request_timeout(), (10, 600))

    def test_anthropic_fallback_respects_cumulative_per_render_budget(self):
        values = {
            "ANTHROPIC_API_KEY": "test-anthropic-key",
            "ALLOW_PAID_ANTHROPIC_FALLBACK": "true",
            "ANTHROPIC_FALLBACK_MODEL": "claude-sonnet-5-6",
            "ANTHROPIC_MAX_RUN_USD": "0.015",
            "ANTHROPIC_INPUT_PRICE_PER_MILLION_USD": "2",
            "ANTHROPIC_OUTPUT_PRICE_PER_MILLION_USD": "10",
            "ANTHROPIC_MAX_OUTPUT_TOKENS": "8500",
        }
        message = SimpleNamespace(
            content=[SimpleNamespace(type="text", text="budgeted Anthropic output")],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=1200),
        )
        created = []
        def create(**kwargs):
            created.append(kwargs)
            return message
        module = SimpleNamespace(
            Anthropic=lambda **kwargs: SimpleNamespace(
                messages=SimpleNamespace(create=create)
            )
        )
        with pipeline._ANTHROPIC_USAGE_LOCK:
            pipeline._ANTHROPIC_USAGE.update({
                "spent_usd": 0.0,
                "reserved_usd": 0.0,
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
            })
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.dict(sys.modules, {"anthropic": module}):
                first = pipeline._generate_with_anthropic_api("short prompt", "short system", "unused-model")
                second = pipeline._generate_with_anthropic_api("short prompt", "short system", "unused-model")
        self.assertEqual(first, "budgeted Anthropic output")
        self.assertEqual(second, "")
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["model"], "claude-sonnet-5-6")
        self.assertLessEqual(created[0]["max_tokens"], 8500)
        self.assertEqual(created[0]["output_config"], {"effort": "medium"})
        usage = pipeline.anthropic_usage_snapshot()
        self.assertEqual(usage["calls"], 1)
        self.assertAlmostEqual(usage["spent_usd"], 0.014, places=6)
        self.assertEqual(usage["reserved_usd"], 0.0)

    def test_anthropic_fallback_logs_http_400_details_and_does_not_invent_aliases(self):
        values = {
            "ANTHROPIC_API_KEY": "test-anthropic-key",
            "ALLOW_PAID_ANTHROPIC_FALLBACK": "true",
            "ANTHROPIC_FALLBACK_MODEL": "claude-sonnet-5-6",
            "ANTHROPIC_MAX_RUN_USD": "0.50",
            "ANTHROPIC_INPUT_PRICE_PER_MILLION_USD": "2",
            "ANTHROPIC_OUTPUT_PRICE_PER_MILLION_USD": "10",
            "ANTHROPIC_MAX_OUTPUT_TOKENS": "8500",
        }
        created = []

        class FakeError(Exception):
            status_code = 400

        def create(**kwargs):
            created.append(kwargs["model"])
            raise FakeError("output_config.effort is invalid for this request")

        module = SimpleNamespace(
            Anthropic=lambda **kwargs: SimpleNamespace(
                messages=SimpleNamespace(create=create)
            )
        )
        with pipeline._ANTHROPIC_USAGE_LOCK:
            pipeline._ANTHROPIC_USAGE.update({
                "spent_usd": 0.0, "reserved_usd": 0.0, "calls": 0,
                "input_tokens": 0, "output_tokens": 0,
            })
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.dict(sys.modules, {"anthropic": module}):
                with patch.object(pipeline, "log") as logged:
                    output = pipeline._generate_with_anthropic_api("short prompt", "short system", "unused-model")
        self.assertEqual(output, "")
        self.assertEqual(created, ["claude-sonnet-5-6", "claude-sonnet-5-6"])
        self.assertTrue(any("HTTP 400" in str(call) and "output_config.effort" in str(call) for call in logged.call_args_list))

    def test_anthropic_api_fallback_remains_disabled_without_opt_in(self):
        with patch.object(
            pipeline, "env",
            side_effect=lambda name, default=None: (
                "test-anthropic-key" if name == "ANTHROPIC_API_KEY" else default
            ),
        ), patch.dict(sys.modules, {"anthropic": SimpleNamespace(Anthropic=unittest.mock.Mock)}):
            with patch("builtins.__import__", side_effect=AssertionError("Anthropic import should not be attempted")):
                self.assertEqual(pipeline._generate_with_anthropic_api("prompt", "system", "unused"), "")

    def test_anthropic_api_usage_is_capped_across_script_stages(self):
        values = {
            "ANTHROPIC_API_KEY": "test-anthropic-key",
            "ALLOW_PAID_ANTHROPIC_FALLBACK": "true",
            "ANTHROPIC_FALLBACK_MODEL": "claude-sonnet-5-6",
            "ANTHROPIC_MAX_RUN_USD": "0.015",
            "ANTHROPIC_INPUT_PRICE_PER_MILLION_USD": "2",
            "ANTHROPIC_OUTPUT_PRICE_PER_MILLION_USD": "10",
            "ANTHROPIC_MAX_OUTPUT_TOKENS": "8500",
        }
        message = SimpleNamespace(
            content=[SimpleNamespace(type="text", text="budgeted Anthropic output")],
            usage=SimpleNamespace(input_tokens=1000, output_tokens=1200),
        )
        created = []
        def create(**kwargs):
            created.append(kwargs)
            return message
        module = SimpleNamespace(
            Anthropic=lambda **kwargs: SimpleNamespace(
                messages=SimpleNamespace(create=create)
            )
        )
        with pipeline._ANTHROPIC_USAGE_LOCK:
            pipeline._ANTHROPIC_USAGE.update({
                "spent_usd": 0.0,
                "reserved_usd": 0.0,
                "calls": 0,
                "input_tokens": 0,
                "output_tokens": 0,
            })
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.dict(sys.modules, {"anthropic": module}):
                first = pipeline._generate_with_anthropic_api("short prompt", "short system", "unused-model")
                second = pipeline._generate_with_anthropic_api("short prompt", "short system", "unused-model")
        self.assertEqual(first, "budgeted Anthropic output")
        self.assertEqual(second, "")
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0]["model"], "claude-sonnet-5-6")
        self.assertLessEqual(created[0]["max_tokens"], 8500)
        usage = pipeline.anthropic_usage_snapshot()
        self.assertEqual(usage["calls"], 1)
        self.assertAlmostEqual(usage["spent_usd"], 0.014, places=6)
        self.assertEqual(usage["reserved_usd"], 0.0)

    def test_gemini_outage_falls_back_to_anthropic_api(self):
        values = {
            "GEMINI_API_KEY": "test-gemini-key",
            "ALLOW_GEMINI_API": "true",
            "GEMINI_MODEL": "gemini-3.5-flash-lite",
            "GEMINI_FALLBACK_MODEL": "",
            "GEMINI_FALLBACK_MODELS": "",
            "FREELLMAPI_API_KEY": "test-local-profile-key",
            "ANTHROPIC_API_KEY": "test-anthropic-key",
            "ALLOW_PAID_ANTHROPIC_FALLBACK": "true",
            "ALLOW_GEMINI_API": "true",
        }
        unavailable = pipeline.requests.Response()
        unavailable.status_code = 503
        unavailable.headers["Retry-After"] = "1"
        message = SimpleNamespace(content=[SimpleNamespace(type="text", text="anthropic fallback text")])
        client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kwargs: message))
        constructed = {}
        def make_anthropic_client(**kwargs):
            constructed.update(kwargs)
            return client
        anthropic_module = SimpleNamespace(Anthropic=make_anthropic_client)
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "post", side_effect=[unavailable] * 3):
                with patch.object(pipeline.time_module, "sleep"):
                    with patch.dict(sys.modules, {"anthropic": anthropic_module}):
                        output = pipeline._generate_text("prompt", "system", "unused-model")
        self.assertEqual(output, "anthropic fallback text")
        self.assertEqual(constructed["timeout"], pipeline.ANTHROPIC_REQUEST_TIMEOUT)



class CreatePackageLengthTests(unittest.TestCase):

    def setUp(self):
        self.review_patcher = patch.object(
            pipeline,
            "review_narrative_engagement",
            return_value={
                "hook": 8.5, "story_arc": 8.5, "retention": 8.5,
                "pacing": 8.5, "specificity": 8.5, "payoff": 8.5,
                "clarity": 8.5, "overall": 8.5, "weaknesses": [],
            },
        )
        self.review_patcher.start()
        self.addCleanup(self.review_patcher.stop)

    def test_short_first_draft_appends_sourced_continuation_and_keeps_minimum(self):
        first_narration = " ".join(["verified"] * 999)
        extra_narration = " ".join(["additional"] * 550)
        first_response = json.dumps({
            "title": "Verified technology story",
            "description": "A sourced long-form report.",
            "tags": ["technology", "news", "analysis"],
            "narration": first_narration,
        })
        source = {
            "publisher": "Example Publisher",
            "published_at": "2026-11-19T00:00:00Z",
            "title": "Primary report about the event",
            "url": "https://news.example/report",
            "article_text": "The verified report describes the event, the people involved and the documented timeline.",
            "summary": "A corroborating summary.",
        }
        values = {"GEMINI_API_KEY": "test-key", "ALLOW_GEMINI_API": "true", "GEMINI_MODEL": "gemini-3.5-flash-lite", "LONGFORM_MODEL": "test-model"}
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline, "_generate_text", side_effect=[first_response, extra_narration]) as generate:
                package = pipeline.create_package(
                    "digital_nomad",
                    {"title": "Verified lead story", "url": "https://news.example/lead"},
                    [source],
                )

        self.assertEqual(package["word_count"], 1549)
        self.assertTrue(package["narration"].startswith("verified verified"))
        self.assertTrue(package["narration"].endswith("additional"))
        self.assertEqual(generate.call_count, 2)
        continuation_prompt = generate.call_args_list[1].args[0]
        self.assertIn("EXISTING NARRATION:", continuation_prompt)
        self.assertIn("SOURCE BUNDLE:", continuation_prompt)
        self.assertIn("Publisher: Example Publisher", continuation_prompt)
        self.assertIn("Primary report about the event", continuation_prompt)
        self.assertIn("Write at least 500 additional spoken words", continuation_prompt)

    def test_oversized_sourced_continuation_is_trimmed_at_sentence_boundary(self):
        first_narration = " ".join(["verified"] * 999)
        extra_narration = "additional facts are supported. " * 400
        first_response = json.dumps({
            "title": "Verified technology story",
            "description": "A sourced long-form report.",
            "tags": ["technology", "news", "analysis"],
            "narration": first_narration,
        })
        source = {
            "publisher": "Example Publisher",
            "published_at": "2026-11-19T00:00:00Z",
            "title": "Primary report about the event",
            "url": "https://news.example/report",
            "article_text": "The verified report describes the event, the people involved and the documented timeline.",
            "summary": "A corroborating summary.",
        }
        values = {"GEMINI_API_KEY": "test-key", "ALLOW_GEMINI_API": "true", "GEMINI_MODEL": "gemini-3.5-flash-lite", "LONGFORM_MODEL": "test-model"}
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline, "_generate_text", side_effect=[first_response, extra_narration]):
                package = pipeline.create_package(
                    "digital_nomad",
                    {"title": "Verified lead story", "url": "https://news.example/lead"},
                    [source],
                )

        self.assertGreaterEqual(package["word_count"], 2100)
        self.assertLessEqual(package["word_count"], 2200)
        self.assertLessEqual(pipeline.narration_word_count(package["narration"]), 2200)
        self.assertTrue(package["narration"].endswith("supported."))


    def test_short_continuation_gets_one_bounded_sourced_top_up(self):
        first_narration = " ".join(["verified"] * 950)
        first_continuation = " ".join(["additional"] * 20)
        second_continuation = " ".join(["contextual"] * 30)
        first_response = json.dumps({
            "title": "Verified technology story",
            "description": "A sourced long-form report.",
            "tags": ["technology", "news", "analysis"],
            "narration": first_narration,
        })
        source = {
            "publisher": "Example Publisher",
            "published_at": "2026-11-19T00:00:00Z",
            "title": "Primary report about the event",
            "url": "https://news.example/report",
            "article_text": "The verified report describes the event, the people involved and the documented timeline.",
            "summary": "A corroborating summary.",
        }
        values = {"GEMINI_API_KEY": "test-key", "ALLOW_GEMINI_API": "true", "GEMINI_MODEL": "gemini-3.5-flash-lite", "LONGFORM_MODEL": "test-model"}
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(
                pipeline, "_generate_text",
                side_effect=[first_response, first_continuation, second_continuation],
            ) as generate:
                package = pipeline.create_package(
                    "digital_nomad",
                    {"title": "Verified lead story", "url": "https://news.example/lead"},
                    [source],
                )

        self.assertEqual(package["word_count"], 1000)
        self.assertEqual(generate.call_count, 3)
        top_up_prompt = generate.call_args_list[2].args[0]
        self.assertIn("Write at least 350 additional spoken words", top_up_prompt)
        self.assertIn("EXISTING NARRATION:", top_up_prompt)
        self.assertIn("additional", top_up_prompt)
        self.assertIn("SOURCE BUNDLE:", top_up_prompt)

    def test_integrity_repair_cannot_drop_the_packaged_script_below_the_word_gate(self):
        narration = " ".join(["supported"] * 1000)
        response = json.dumps({
            "title": "A source-grounded technology story",
            "description": "A short, accurate report.",
            "tags": ["technology", "AI", "analysis", "software", "news", "research", "innovation", "explainer"],
            "narration": narration,
        })
        source = {
            "publisher": "Example Publisher",
            "published_at": "2026-11-19T00:00:00Z",
            "title": "Primary report about the event",
            "url": "https://news.example/report",
            "article_text": "The verified report describes the event, the people involved and the documented timeline.",
            "summary": "A corroborating summary.",
        }
        values = {"GEMINI_API_KEY": "test-key", "ALLOW_GEMINI_API": "true", "GEMINI_MODEL": "gemini-3.5-flash-lite", "LONGFORM_MODEL": "test-model"}
        with (
            patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)),
            patch.object(pipeline.manus_pool.ManusPool, "is_configured", return_value=False),
            patch.object(pipeline, "_generate_text", return_value=response),
            patch.object(
                pipeline, "repair_narration_integrity",
                return_value=" ".join(["short"] * 999),
            ),
        ):
            with self.assertRaisesRegex(
                pipeline.NarrativeQualityGateError,
                "Narration continuity repair produced 999 words",
            ):
                pipeline.create_package(
                    "digital_nomad",
                    {"title": "Verified lead story", "url": "https://news.example/lead"},
                    [source],
                )

    def test_final_package_rechecks_the_word_gate_after_brand_stripping(self):
        narration = " ".join(["supported"] * 1000)
        response = json.dumps({
            "title": "A source-grounded technology story",
            "description": "A short, accurate report.",
            "tags": ["technology", "AI", "analysis", "software", "news", "research", "innovation", "explainer"],
            "narration": narration,
        })
        source = {
            "publisher": "Example Publisher",
            "published_at": "2026-11-19T00:00:00Z",
            "title": "Primary report about the event",
            "url": "https://news.example/report",
            "article_text": "The verified report describes the event, the people involved and the documented timeline.",
            "summary": "A corroborating summary.",
        }
        values = {"GEMINI_API_KEY": "test-key", "ALLOW_GEMINI_API": "true", "GEMINI_MODEL": "gemini-3.5-flash-lite", "LONGFORM_MODEL": "test-model"}
        real_strip = pipeline.strip_video_brand_names
        narration_strips = {"count": 0}

        def strip_after_first_full_narration(text):
            cleaned = real_strip(text)
            if pipeline.narration_word_count(cleaned) >= pipeline.MIN_LONGFORM_WORDS:
                narration_strips["count"] += 1
                if narration_strips["count"] >= 2:
                    return " ".join(cleaned.split()[:990])
            return cleaned

        with (
            patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)),
            patch.object(pipeline.manus_pool.ManusPool, "is_configured", return_value=False),
            patch.object(pipeline, "_generate_text", return_value=response),
            patch.object(pipeline, "repair_narration_integrity", side_effect=lambda text, *args, **kwargs: text),
            patch.object(pipeline, "strip_video_brand_names", side_effect=strip_after_first_full_narration),
        ):
            with self.assertRaisesRegex(
                pipeline.NarrativeQualityGateError,
                "Final packaged narration produced 990 words",
            ):
                pipeline.create_package(
                    "digital_nomad",
                    {"title": "Verified lead story", "url": "https://news.example/lead"},
                    [source],
                )


class NarrativeQualityRecoveryTests(unittest.TestCase):
    def test_manus_engagement_revision_gets_explicit_repetition_cleanup_instructions(self):
        narration = " ".join(["original"] * 1100)
        revised = " ".join(["revised"] * 1500)
        calls = []
        class FakePool:
            def _eligible_accounts(self):
                return [SimpleNamespace(account_number=2, label="account-2")]
            def _run_task(self, account_number, task_key, title, prompt, schema):
                calls.append((account_number, task_key, title, prompt, schema))
                return {"narration": revised}
        review = {
            "hook": 8.0, "story_arc": 7.5, "retention": 7.5, "pacing": 6.5,
            "specificity": 8.0, "payoff": 7.5, "clarity": 8.0, "overall": 7.0,
            "weaknesses": [
                "Delete repeated restatements of the Seattle arena readiness versus Las Vegas site uncertainty contrast."
            ],
        }
        result = pipeline.revise_narrative_with_manus(
            FakePool(),
            "astrotobby",
            {"title": "A sourced NBA expansion story", "url": "https://example.com/lead"},
            [{
                "title": "League reports arena and expansion timeline",
                "publisher": "Example Publisher",
                "url": "https://example.com/report",
                "article_text": "The league confirmed the next expansion milestone and described the arena review process. " * 40,
            }],
            narration,
            review,
            1,
        )
        self.assertEqual(result, revised)
        self.assertEqual(len(calls), 1)
        account_number, task_key, _title, prompt, schema = calls[0]
        self.assertEqual(account_number, 2)
        self.assertTrue(task_key.endswith(":engagement-revision:v3:1"))
        self.assertIn("MANDATORY REPETITION CONTROL", prompt)
        self.assertIn("keep one complete explanation", prompt)
        self.assertIn("DELETE every redundant restatement", prompt)
        self.assertIn("short conversational sentences", prompt)
        self.assertIn("one coherent storyline", prompt)
        self.assertIn("smooth spoken transitions", prompt)
        self.assertIn("Seattle arena readiness versus Las Vegas site uncertainty", prompt)
        self.assertEqual(schema["required"], ["narration"])
        self.assertLess(len(prompt.split()), 4500)
        self.assertLessEqual(len(prompt), pipeline.manus_pool.MAX_MANUS_PROMPT_CHARS)

    def test_manus_engagement_revision_returns_none_when_no_account_is_eligible(self):
        class EmptyPool:
            def _eligible_accounts(self):
                return []
        self.assertIsNone(pipeline.revise_narrative_with_manus(
            EmptyPool(), "astrotobby", {"title": "A story", "url": "https://example.com"},
            [], "narration", {"weaknesses": []}, 1
        ))

    def test_later_revision_rebuilds_story_and_normalizes_whitespace(self):
        generated = ("spoken " * 1500).replace(" ", "\n  ", 35)
        review = {
            "hook": 8.0, "story_arc": 7.0, "retention": 6.5,
            "pacing": 5.5, "specificity": 8.0, "payoff": 7.5,
            "clarity": 7.5, "overall": 6.8,
        }
        sources = [{
            "title": "Primary report",
            "publisher": "Example Publisher",
            "article_text": "Verified reporting about the event and its concrete consequences.",
        }]
        with patch.object(pipeline, "_generate_text", return_value=generated) as generate:
            revised, words = pipeline.improve_narrative_engagement(
                "The previous narration repeated the same explanation.",
                "A verified story",
                sources,
                ["Pacing scored 5.5/10; remove repeated middle summaries."],
                "free-model",
                "Use only verified evidence.",
                review=review,
                revision=3,
            )
        prompt = generate.call_args.args[0]
        self.assertIn("STRUCTURAL REBUILD REQUIRED", prompt)
        self.assertIn("pacing=5.5/10", prompt)
        self.assertIn("repeated middle summaries", prompt)
        self.assertIn("SOURCE BUNDLE:", prompt)
        self.assertEqual(words, 1500)
        self.assertNotIn("\n", revised)

    def test_short_free_provider_revision_gets_source_grounded_length_repair(self):
        short_edit = "concise " * 983
        repaired_edit = "supported " * 1650
        original = "prior " * 1700
        sources = [{
            "title": "Primary report",
            "publisher": "Example Publisher",
            "article_text": "Verified timeline, named participants, documented consequences and unresolved issues.",
        }]
        with (
            patch.object(pipeline, "_generate_with_freellmapi", return_value=""),
            patch.object(
                pipeline, "_generate_text", side_effect=[short_edit, repaired_edit]
            ) as generate,
        ):
            revised, words = pipeline.improve_narrative_engagement(
                original,
                "A verified story",
                sources,
                ["Remove repeated middle summaries."],
                "free-model",
                "Use only verified evidence.",
                review={"overall": 6.8},
                revision=2,
            )

        self.assertEqual(generate.call_count, 2)
        repair_prompt = generate.call_args_list[1].args[0]
        self.assertIn("1,300-1,500 spoken words", repair_prompt)
        self.assertIn("VERIFIED SOURCE BUNDLE:", repair_prompt)
        self.assertIn("Verified timeline, named participants", repair_prompt)
        self.assertIn("prior prior prior", repair_prompt)
        self.assertIn("CURRENT EDITED CANDIDATE TO REPAIR (983 words)", repair_prompt)
        self.assertIn("Do not repeat the thesis", repair_prompt)
        self.assertEqual(words, 1650)
        self.assertLessEqual(words, pipeline.MAX_LONGFORM_WORDS)
        self.assertNotIn("\n", revised)

    def test_length_repair_skips_guard_output_and_uses_curated_text_models(self):
        short_edit = "concise " * 650
        recovered_edit = "supported " * 1650
        source = [{
            "title": "Primary report",
            "publisher": "Example Publisher",
            "article_text": "Verified timeline, named participants and documented consequences.",
        }]
        with (
            patch.object(pipeline, "env", side_effect=lambda name, default=None: default),
            patch.object(pipeline, "_generate_text", return_value=short_edit) as generate,
            patch.object(
                pipeline, "_generate_with_freellmapi",
                side_effect=["This is a guard response.", recovered_edit],
            ) as free_provider,
        ):
            revised, words = pipeline.improve_narrative_engagement(
                "prior " * 1700,
                "A verified story",
                source,
                ["Remove repeated middle summaries."],
                "free-model",
                "Use only verified evidence.",
                review={"overall": 7.7},
                revision=1,
            )

        self.assertEqual(generate.call_count, 1)
        self.assertEqual(free_provider.call_count, 2)
        self.assertEqual(
            free_provider.call_args_list[0].kwargs["model_override"],
            "ovh/Mistral-Small-3.2-24B-Instruct-2506",
        )
        self.assertEqual(
            free_provider.call_args_list[1].kwargs["model_override"],
            "ovh/Meta-Llama-3_3-70B-Instruct",
        )
        self.assertEqual(words, 1650)
        self.assertEqual(revised, recovered_edit.strip())
        self.assertNotIn("\n", revised)

    def test_free_provider_length_repair_still_rejects_under_minimum(self):
        short_edit = "concise " * 983
        still_short = "incomplete " * 998
        still_short_again = "incomplete " * 999
        with (
            patch.object(pipeline, "_generate_with_freellmapi", return_value=""),
            patch.object(
                pipeline, "_generate_text",
                side_effect=[short_edit, still_short, still_short_again, "", ""],
            ) as generate,
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "Engagement revision produced 983 words; curated source-grounded repair chain produced 999 words",
            ):
                pipeline.improve_narrative_engagement(
                    "prior " * 1700,
                    "A verified story",
                    [{"title": "Primary report", "article_text": "Verified evidence."}],
                    ["Remove repetition."],
                    "free-model",
                    "Use only verified evidence.",
                )
        self.assertEqual(generate.call_count, 5)

    def test_failed_topic_is_replaced_with_another_corroborated_story(self):
        first = {"title": "First candidate that failed QA", "url": "https://news.example/first"}
        second = {"title": "Second candidate", "url": "https://news.example/second"}
        first_sources = [{"publisher": "Publisher A"}]
        second_sources = [{"publisher": "Publisher B"}]
        package = {"title": "Second story", "narration": "Approved narration"}
        with (
            patch.object(
                pipeline, "discover",
                side_effect=[(first, first_sources), (second, second_sources)],
            ) as discover,
            patch.object(
                pipeline, "create_package",
                side_effect=[pipeline.NarrativeQualityGateError("pacing remained below threshold"), package],
            ),
        ):
            lead, sources, result = pipeline.create_quality_checked_package(
                "digital_nomad", ["Previously used story"]
            )
        self.assertEqual(lead, second)
        self.assertEqual(sources, second_sources)
        self.assertEqual(result, package)
        self.assertIn(first["title"], discover.call_args_list[1].args[1])
        self.assertTrue(discover.call_args_list[1].kwargs.get("broaden"))

    def test_quality_gate_failure_is_reported_when_no_alternate_topic_exists(self):
        first = {"title": "Only available candidate", "url": "https://news.example/only"}
        with (
            patch.object(pipeline, "discover", side_effect=[
                (first, []), RuntimeError("No fresh and unused story found")
            ]),
            patch.object(
                pipeline, "create_package",
                side_effect=pipeline.NarrativeQualityGateError("pacing remained below threshold"),
            ),
        ):
            with self.assertRaisesRegex(
                pipeline.NarrativeQualityGateError,
                "no alternate corroborated topic",
            ):
                pipeline.create_quality_checked_package("digital_nomad", [])

    def test_initial_primary_discovery_miss_also_runs_broadened_search(self):
        recovered = {
            "title": "Broadened discovery found a corroborated story",
            "url": "https://news.example/broadened",
        }
        sources = [
            {"publisher": "Publisher A"},
            {"publisher": "Publisher B"},
            {"publisher": "Publisher C"},
        ]
        package = {"title": "Recovered story", "narration": "Approved narration"}

        def fake_discover(channel, used_titles, broaden=False, time_budget_seconds=None, **_kwargs):
            if broaden:
                return recovered, sources
            raise RuntimeError("Primary scan found no three-publisher evidence bundle")

        with (
            patch.object(pipeline, "discover", side_effect=fake_discover) as discover,
            patch.object(pipeline, "create_package", return_value=package),
        ):
            lead, selected_sources, result = pipeline.create_quality_checked_package(
                "digital_nomad", []
            )

        self.assertEqual(lead, recovered)
        self.assertEqual(selected_sources, sources)
        self.assertEqual(result, package)
        self.assertEqual(discover.call_count, 2)
        self.assertFalse(discover.call_args_list[0].kwargs.get("broaden", False))
        self.assertTrue(discover.call_args_list[1].kwargs.get("broaden", False))

    def test_rejected_topics_broaden_alternate_search_when_primary_discovery_fails(self):
        first = {"title": "Rejected candidate", "url": "https://news.example/first"}
        recovered = {"title": "Broader corroborated candidate", "url": "https://news.example/broader"}
        recovered_sources = [{"publisher": "Publisher A"}, {"publisher": "Publisher B"}, {"publisher": "Publisher C"}]
        package = {"title": "Recovered story", "narration": "Approved narration"}

        def fake_discover(channel, used_titles, broaden=False, time_budget_seconds=None, **_kwargs):
            if not used_titles:
                return first, [{"publisher": "Publisher Z"}]
            if broaden:
                return recovered, recovered_sources
            raise RuntimeError("Could not find a fresh story in the primary scan")

        with (
            patch.object(pipeline, "discover", side_effect=fake_discover) as discover,
            patch.object(
                pipeline, "create_package",
                side_effect=[pipeline.NarrativeQualityGateError("pacing remained below threshold"), package],
            ),
        ):
            lead, sources, result = pipeline.create_quality_checked_package("astrotobby", [])
        self.assertEqual(lead, recovered)
        self.assertEqual(sources, recovered_sources)
        self.assertEqual(result, package)
        self.assertGreaterEqual(discover.call_count, 2)
        self.assertTrue(any(call.kwargs.get("broaden") for call in discover.call_args_list[1:]))



class EdgeTtsWordTimingTests(unittest.TestCase):
    def test_edge_tts_stream_keeps_native_word_boundaries(self):
        class FakeCommunicate:
            def __init__(self, text, voice, **kwargs):
                self.kwargs = kwargs

            async def stream(self):
                yield {"type": "audio", "data": b"x" * 2048}
                yield {"type": "WordBoundary", "offset": 1_000_000,
                       "duration": 2_000_000, "text": "Hello"}
                yield {"type": "WordBoundary", "offset": 3_500_000,
                       "duration": 1_500_000, "text": "there."}

        observed = {}
        class RecordingCommunicate(FakeCommunicate):
            def __init__(self, text, voice, **kwargs):
                observed.update(kwargs)
                super().__init__(text, voice, **kwargs)

        fake_edge_tts = SimpleNamespace(Communicate=RecordingCommunicate)
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "voice.mp3"
            with patch.dict(sys.modules, {"edge_tts": fake_edge_tts}):
                words = asyncio.run(pipeline.renderer._tts(
                    "Hello there.", "en-US-AndrewNeural", "+0%", "+0Hz", output
                ))
            self.assertTrue(output.exists())
            self.assertGreater(output.stat().st_size, 1024)

        self.assertEqual(observed.get("boundary"), "WordBoundary")
        self.assertEqual(len(words), 2)
        self.assertAlmostEqual(words[0]["start"], 0.1)
        self.assertAlmostEqual(words[0]["end"], 0.3)
        self.assertEqual(words[1]["text"], "there.")
        self.assertAlmostEqual(words[1]["start"], 0.35)

    def test_caption_timing_validator_accepts_complete_ordered_words(self):
        narration = "One two three four five six seven eight"
        words = [
            {"text": token, "start": index * 0.3, "end": index * 0.3 + 0.2}
            for index, token in enumerate(narration.split())
        ]
        self.assertTrue(pipeline.renderer.word_timings_valid(words, narration))

    def test_caption_timing_validator_rejects_sparse_or_malformed_words(self):
        narration = "One two three four five six seven eight"
        sparse = [{"text": "One", "start": 0.0, "end": 0.2}]
        malformed = [
            {"text": "One", "start": 0.5, "end": 0.2},
            {"text": "two", "start": 0.7, "end": 0.8},
        ]
        self.assertFalse(pipeline.renderer.word_timings_valid(sparse, narration))
        self.assertFalse(pipeline.renderer.word_timings_valid(malformed, narration))

    def test_sanitizer_repairs_degenerate_asr_timings(self):
        narration = "One two three four five six seven eight"
        words = [
            {"text": "One", "start": 0.0, "end": 0.0},        # zero-length word
            {"text": "two", "start": 0.3, "end": 0.5},
            {"text": "three", "start": 0.2, "end": 0.4},      # out of order
            {"text": "", "start": 0.5, "end": 0.6},           # empty label
            {"text": "four", "start": 0.6, "end": 0.8},
            {"text": "five", "start": 0.8, "end": 1.0},
            {"text": "six", "start": 1.0, "end": 1.2},
            {"text": "seven", "start": 1.2, "end": 1.4},
            {"text": "eight", "start": 1.4, "end": 1.6},
        ]
        cleaned = pipeline.renderer.sanitize_word_timings(words)
        self.assertEqual(len(cleaned), 8)
        self.assertTrue(pipeline.renderer.word_timings_valid(cleaned, narration))

    def test_synthesized_timings_cover_full_narration(self):
        narration = "One two three four five six seven eight"
        words = pipeline.renderer.synthesize_word_timings(narration, 3.2)
        self.assertTrue(pipeline.renderer.word_timings_valid(words, narration))
        self.assertAlmostEqual(words[-1]["end"], 3.2, places=3)
        self.assertEqual([w["text"] for w in words], narration.split())

    def test_scene_uses_original_editorial_visual_instead_of_black_frame(self):
        with tempfile.TemporaryDirectory() as temporary_dir:
            output_dir = Path(temporary_dir)
            with (
                patch.object(pipeline.renderer, "OUT", output_dir),
                patch.object(pipeline.renderer, "_fetch_video_asset", return_value=(None, None)),
                patch.object(pipeline.renderer, "_fetch_openverse_scene", return_value=(None, None)),
                patch.object(pipeline.renderer, "_fetch_commons_scene", return_value=(None, None)),
                patch.object(pipeline.renderer, "POLLINATIONS_ATTEMPTS", 1),
                patch.object(pipeline.renderer.requests, "get", return_value=SimpleNamespace(
                    status_code=402, content=b""
                )),
                patch.object(pipeline.renderer.time, "sleep"),
            ):
                asset, _meta, source = pipeline.renderer._fetch_scene(
                    1,
                    "a visual scene|broll:data center server room|fallback:data center servers",
                    1280, 720, "offline-test", None, set(), set(), set(), "horizontal"
                )

            from PIL import Image
            with Image.open(asset) as image:
                self.assertEqual(image.size, (1280, 720))
                samples = [(20, 20), (640, 360), (1260, 700), (1000, 120)]
                self.assertGreaterEqual(len({image.getpixel(point) for point in samples}), 3)
            self.assertTrue(asset.is_file())
            self.assertGreater(asset.stat().st_size, 10_000)
            self.assertEqual(source["provider"], "Original editorial artwork")


class ContextualVisualAssetTests(unittest.TestCase):
    def test_music_story_gets_entertainment_scene_profile(self):
        narration = (
            "Universal Music has appointed a new president for its Latin American and Iberian "
            "record label business. The music executive will work with artists, producers and "
            "songwriters, while the company expands its music catalogue, streaming relationships "
            "and concert partnerships. The announcement comes as Latin music continues to grow "
            "across albums, singles, touring and global music charts. A recording studio, a live "
            "concert stage and a record label office are all relevant visual settings for this story. "
        ) * 4
        package = {
            "title": "Universal Music Names New Regional President",
            "description": "A leadership change at a major music company.",
            "tags": ["music", "record label", "Latin music"],
            "narration": narration,
            "word_count": len(narration.split()),
        }
        lead = {"url": "https://news.example/music-story"}
        source = [{"url": "https://publisher.example/music-story"}]
        cfg = pipeline.load_config()
        cfg["visuals"]["scenes"] = 6

        script = pipeline.build_render_script(
            "music-visual-test", lead, source, package, cfg
        )

        self.assertEqual(script["topic_category"], "entertainment")
        self.assertIn(narration, script["post"]["body"])
        prompts = script["scene_prompts"]
        self.assertEqual(len(prompts), 6)
        self.assertTrue(any(
            "record label" in prompt.lower() or "music recording" in prompt.lower()
            or "concert" in prompt.lower()
            for prompt in prompts
        ))


class OpenverseFallbackTests(unittest.TestCase):
    def test_openverse_core_query_removes_renderer_camera_directions(self):
        query = "live concert crowd and stage wide establishing shot, visible environment"
        self.assertEqual(
            pipeline.renderer._openverse_core_query(query),
            "live concert crowd and stage",
        )

    def test_openverse_search_is_anonymous_and_commercial_use_licensed(self):
        response = SimpleNamespace(
            status_code=200,
            json=lambda: {
                "results": [
                    {
                        "id": "cc0-image",
                        "url": "https://media.example/cc0.jpg",
                        "thumbnail": "https://media.example/cc0-thumb.jpg",
                        "foreign_landing_url": "https://commons.example/cc0",
                        "title": "Recording studio",
                        "creator": "Example creator",
                        "license": "cc0",
                        "license_version": "",
                        "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
                        "width": 1920,
                        "height": 1080,
                    },
                    {
                        "id": "by-image",
                        "url": "https://media.example/by.jpg",
                        "foreign_landing_url": "https://commons.example/by",
                        "title": "Live concert",
                        "creator": "Another creator",
                        "creator_url": "https://creators.example/another",
                        "license": "by",
                        "license_version": "4.0",
                        "license_url": "https://creativecommons.org/licenses/by/4.0/",
                        "attribution": "Another creator / Openverse",
                        "width": 1920,
                        "height": 1080,
                    },
                    {
                        "id": "by-nc-image",
                        "url": "https://media.example/by-nc.jpg",
                        "license": "by-nc",
                        "width": 1920,
                        "height": 1080,
                    },
                ]
            },
        )
        with patch.object(pipeline.renderer, "_cache_get", return_value=None):
            with patch.object(pipeline.renderer, "_cache_put") as cache_put:
                with patch.object(pipeline.renderer.requests, "get", return_value=response) as get:
                    items = pipeline.renderer._openverse_image_search(
                        "live concert crowd and stage wide establishing shot, visible environment",
                        1920,
                        1080,
                    )

        self.assertEqual(len(items), 2)
        self.assertEqual({item["license"] for item in items}, {"cc0", "by"})
        by_item = next(item for item in items if item["license"] == "by")
        self.assertEqual(by_item["creator_url"], "https://creators.example/another")
        self.assertEqual(by_item["license_url"], "https://creativecommons.org/licenses/by/4.0/")
        self.assertEqual(by_item["attribution"], "Another creator / Openverse")
        self.assertEqual(get.call_args.args[0], pipeline.renderer.OPENVERSE_IMAGES_URL)
        self.assertEqual(get.call_args.kwargs["params"]["q"], "live concert crowd and stage")
        self.assertEqual(
            get.call_args.kwargs["params"]["license"],
            pipeline.renderer.OPENVERSE_LICENSE_FILTER,
        )
        self.assertEqual(get.call_args.kwargs["params"]["license_type"], "commercial")
        self.assertNotIn("size", get.call_args.kwargs["params"])
        self.assertNotIn("aspect_ratio", get.call_args.kwargs["params"])
        self.assertNotIn("Authorization", get.call_args.kwargs["headers"])
        cache_put.assert_called_once()

    def test_openverse_attribution_includes_creator_source_and_license(self):
        credits = pipeline.renderer._source_credits(
            [
                {
                    "id": "openverse:by-image",
                    "provider": "Openverse",
                    "title": "Live concert",
                    "creator": "Another creator",
                    "creator_url": "https://creators.example/another",
                    "source_url": "https://commons.example/by",
                    "license": "by",
                    "license_url": "https://creativecommons.org/licenses/by/4.0/",
                }
            ]
        )
        self.assertEqual(len(credits), 1)
        self.assertIn("Another creator", credits[0])
        self.assertIn("https://creators.example/another", credits[0])
        self.assertIn("https://commons.example/by", credits[0])
        self.assertIn("CC BY", credits[0])
        self.assertIn("https://creativecommons.org/licenses/by/4.0/", credits[0])

    def test_openverse_download_verifies_image_bytes(self):
        from io import BytesIO
        from PIL import Image

        image = Image.effect_noise((1280, 720), 80).convert("RGB")
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=95)
        payload = buffer.getvalue()
        response = SimpleNamespace(
            status_code=200,
            headers={"content-type": "image/jpeg"},
            content=payload,
        )
        with tempfile.TemporaryDirectory() as temp:
            destination = Path(temp) / "scene.jpg"
            with patch.object(pipeline.renderer.requests, "get", return_value=response):
                ok = pipeline.renderer._download_openverse_image(
                    {"url": "https://media.example/scene.jpg", "thumbnail": ""},
                    destination,
                )
            self.assertTrue(ok)
            with Image.open(destination) as downloaded:
                self.assertEqual(downloaded.size, (1280, 720))

    def test_scene_uses_openverse_before_pollinations_when_stock_is_missing(self):
        with tempfile.TemporaryDirectory() as temp:
            image_path = Path(temp) / "openverse.jpg"
            image_path.write_bytes(b"verified-test-image")
            provenance = {
                "id": "openverse:cc0",
                "provider": "Openverse",
                "creator": "Example creator",
                "source_url": "https://commons.example/cc0",
                "license": "cc0",
            }
            with patch.object(pipeline.renderer, "_fetch_video_asset", return_value=(None, None)):
                with patch.object(
                    pipeline.renderer, "_fetch_openverse_scene",
                    return_value=(image_path, provenance),
                ) as openverse:
                    with patch.object(pipeline.renderer.requests, "get") as request:
                        asset, meta, source = pipeline.renderer._fetch_scene(
                            2,
                            "music studio|broll:record label office|fallback:recording studio",
                            1920, 1080, "music-test", None, set(), set(), set(), "horizontal"
                        )
            self.assertEqual(asset, image_path)
            self.assertEqual(source["provider"], "Openverse")
            openverse.assert_called_once()
            request.assert_not_called()


class ScheduleTests(unittest.TestCase):
    def test_five_publication_times_are_converted_from_kenya_to_utc(self):
        fixed_now = datetime(2026, 11, 18, 8, 0, tzinfo=pipeline.EAT)
        expected = {
            ("astrotobby", "10:00"): "2026-11-19T07:00:00+00:00",
            ("astrotobby", "15:00"): "2026-11-19T12:00:00+00:00",
            ("astrotobby", "20:00"): "2026-11-19T17:00:00+00:00",
            ("digital_nomad", "12:00"): "2026-11-19T09:00:00+00:00",
            ("digital_nomad", "18:00"): "2026-11-19T15:00:00+00:00",
        }
        for (channel, slot), value in expected.items():
            with self.subTest(channel=channel, slot=slot):
                target = pipeline.publish_time(channel, slot, "2026-11-19", fixed_now)
                self.assertEqual(target.isoformat(), value)

    def test_wrong_channel_slot_is_rejected(self):
        with self.assertRaises(ValueError):
            pipeline.publish_time("astrotobby", "18:00", "2026-11-19")
        with self.assertRaises(ValueError):
            pipeline.publish_time("digital_nomad", "20:00", "2026-11-19")
        with self.assertRaises(ValueError):
            pipeline.publish_time("digital_nomad", "10:00", "2026-11-19")

    def test_past_slot_is_rejected_for_manual_target_date(self):
        now = datetime(2026, 11, 18, 11, 0, tzinfo=pipeline.EAT)
        with self.assertRaisesRegex(ValueError, "future"):
            pipeline.publish_time("astrotobby", "10:00", "2026-11-18", now)

    def test_quality_check_and_completed_handoff_may_resolve_a_past_slot(self):
        now = datetime(2026, 11, 18, 11, 0, tzinfo=pipeline.EAT)
        target = pipeline.publish_time(
            "astrotobby", "10:00", "2026-11-18", now, allow_past=True
        )
        self.assertEqual(target.isoformat(), "2026-11-18T07:00:00+00:00")

    def test_job_ids_are_stable_and_slot_specific(self):
        target = datetime(2026, 11, 19, 7, 0, tzinfo=timezone.utc)
        self.assertEqual(
            pipeline.make_job_id("astrotobby", "10:00", target),
            "20261119_astrotobby_1000",
        )
        self.assertNotEqual(
            pipeline.make_job_id("astrotobby", "06:00", target),
            pipeline.make_job_id("digital_nomad", "12:00", target),
        )

    def test_youtube_schedule_comparison_accepts_equivalent_iso8601_formats(self):
        self.assertTrue(
            pipeline._same_youtube_time(
                "2026-11-25T07:00:00.000Z",
                "2026-11-25T07:00:00Z",
            )
        )
        self.assertTrue(
            pipeline._same_youtube_time(
                "2026-11-25T10:00:00+03:00",
                "2026-11-25T07:00:00Z",
            )
        )

    def test_youtube_schedule_comparison_rejects_different_or_invalid_times(self):
        self.assertFalse(
            pipeline._same_youtube_time(
                "2026-11-25T07:00:01Z",
                "2026-11-25T07:00:00Z",
            )
        )
        self.assertFalse(pipeline._same_youtube_time(None, "2026-11-25T07:00:00Z"))
        self.assertFalse(pipeline._same_youtube_time("not-a-date", "2026-11-25T07:00:00Z"))

    def test_private_unscheduled_rollback_omits_publish_at_and_preserves_settings(self):
        status = pipeline._private_unscheduled_status({
            "privacyStatus": "private",
            "publishAt": "2026-11-25T07:00:00Z",
            "license": "youtube",
            "embeddable": True,
            "publicStatsViewable": False,
            "selfDeclaredMadeForKids": False,
            "containsSyntheticMedia": True,
            "uploadStatus": "processed",
        })
        self.assertEqual(status["privacyStatus"], "private")
        self.assertNotIn("publishAt", status)
        self.assertNotIn("uploadStatus", status)
        self.assertEqual(status["license"], "youtube")
        self.assertTrue(status["embeddable"])
        self.assertFalse(status["publicStatsViewable"])
        self.assertFalse(status["selfDeclaredMadeForKids"])
        self.assertTrue(status["containsSyntheticMedia"])

    def test_schedule_verification_polls_through_stale_youtube_readback(self):
        expected = "2026-11-25T07:00:00Z"

        class Request:
            def __init__(self, result):
                self.result = result

            def execute(self):
                return self.result

        class FakeVideos:
            def __init__(self):
                self.updates = []
                self.status_reads = [
                    {"privacyStatus": "private"},
                    {"privacyStatus": "private", "publishAt": expected},
                ]

            def update(self, **kwargs):
                self.updates.append(kwargs)
                return Request({})

            def list(self, **kwargs):
                status = self.status_reads.pop(0)
                return Request({"items": [{"status": status}]})

        class FakeYouTube:
            def __init__(self):
                self.videos_api = FakeVideos()

            def videos(self):
                return self.videos_api

        yt = FakeYouTube()
        target = datetime(2026, 11, 25, 7, 0, tzinfo=timezone.utc)
        with patch.object(pipeline.time_module, "sleep") as sleep:
            result = pipeline.schedule_uploaded_video(yt, "video123", target)

        self.assertEqual(result["publish_at"], expected)
        self.assertEqual(len(yt.videos_api.updates), 1)
        sleep.assert_called_once_with(5)


class FailedJobStateTests(unittest.TestCase):
    def test_gemini_url_key_is_redacted_from_persisted_text(self):
        credential = "AQ.UnitTestSecretExample_1234567890"
        raw = (
            "503 Server Error for "
            "https://generativelanguage.googleapis.com/v1beta/models/"
            f"gemini-3.5-flash-lite:generateContent?key={credential}"
        )
        safe = pipeline._sanitize_persisted_text(raw)
        self.assertNotIn(credential, safe)
        self.assertIn("?key=[REDACTED]", safe)
        self.assertIn("generativelanguage.googleapis.com", safe)

    def test_nested_ledger_values_are_sanitized_before_write(self):
        credential = "AQ.UnitTestSecretExample_1234567890"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.json"
            ledger = {
                "schema": 1,
                "jobs": {
                    "job": {
                        "failure": {
                            "message": f"Gemini failed at https://example.test/generate?key={credential}",
                            "nested": ["Authorization: Bearer bearerTestToken_1234567890"],
                        }
                    }
                },
            }
            with (
                patch.object(pipeline, "ledger_path", return_value=path),
                patch.dict("os.environ", {"GITHUB_ACTIONS": ""}),
            ):
                pipeline.save_ledger(ledger)
            saved = json.loads(path.read_text(encoding="utf-8"))
        serialized = json.dumps(saved)
        self.assertNotIn(credential, serialized)
        self.assertNotIn("bearerTestToken_1234567890", serialized)
        self.assertIn("?key=[REDACTED]", serialized)
        self.assertIn("Authorization: [REDACTED]", serialized)

    def test_load_ledger_redacts_legacy_sensitive_diagnostics(self):
        credential = "AQ.UnitTestSecretExample_1234567890"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.json"
            path.write_text(json.dumps({
                "schema": 1,
                "jobs": {"job": {"failure": {
                    "message": f"request failed: https://example.test/?key={credential}"
                }}},
            }), encoding="utf-8")
            with patch.object(pipeline, "ledger_path", return_value=path):
                loaded = pipeline.load_ledger()
        message = loaded["jobs"]["job"]["failure"]["message"]
        self.assertNotIn(credential, message)
        self.assertIn("?key=[REDACTED]", message)

    def test_mark_job_failed_redacts_gemini_key_from_failure_and_quota_reason(self):
        target_date = "2099-11-29"
        key = pipeline.make_job_id(
            "digital_nomad", "18:00",
            pipeline.publish_time("digital_nomad", "18:00", target_date),
        )
        credential = "AQ.UnitTestSecretExample_1234567890"
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.json"
            path.write_text(json.dumps({
                "schema": 1,
                "jobs": {key: {
                    "job_id": key,
                    "status": "rendering",
                    "attempt_count": 1,
                }},
            }), encoding="utf-8")
            with (
                patch.object(pipeline, "ledger_path", return_value=path),
                patch.dict("os.environ", {"GITHUB_ACTIONS": ""}),
            ):
                updated = pipeline.mark_job_failed(
                    "digital_nomad",
                    "18:00",
                    target_date,
                    False,
                    RuntimeError(
                        "Gemini HTTP failure: "
                        f"https://generativelanguage.googleapis.com/generate?key={credential}"
                    ),
                )
            saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(updated)
        message = saved["jobs"][key]["failure"]["message"]
        self.assertNotIn(credential, message)
        self.assertIn("?key=[REDACTED]", message)

    def test_render_failure_marks_job_terminal_for_safe_retry(self):
        target_date = "2099-11-29"
        key = pipeline.make_job_id(
            "digital_nomad", "18:00",
            pipeline.publish_time("digital_nomad", "18:00", target_date),
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.json"
            path.write_text(json.dumps({
                "schema": 1,
                "jobs": {key: {
                    "job_id": key,
                    "status": "rendering",
                    "workflow_run_id": "old-run",
                    "updated_at": "2099-11-28T00:00:00+00:00",
                }},
                "recent_topics": [],
            }), encoding="utf-8")
            with (
                patch.object(pipeline, "ledger_path", return_value=path),
                patch.dict("os.environ", {"GITHUB_ACTIONS": ""}),
            ):
                updated = pipeline.mark_job_failed(
                    "digital_nomad", "18:00", target_date, False,
                    RuntimeError("No usable visual asset for scene 14"),
                )
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(updated)
        job = data["jobs"][key]
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["failure"]["stage"], "rendering")
        self.assertIn("scene 14", job["failure"]["message"])
        self.assertIn("failed_at", job["failure"])
        self.assertEqual(job["attempt_count"], 1)
        self.assertIsNotNone(job["failure"]["retry_after"])
        self.assertEqual(job["failure"]["attempt_count"], 1)

    def test_youtube_quota_exceeded_defers_without_burning_retry_attempts(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ledger.json"
            key = "20991129_digital_nomad_1800"
            path.write_text(json.dumps({
                "schema": 1,
                "jobs": {key: {
                    "job_id": key,
                    "status": "validated",
                    "attempt_count": 2,
                    "workflow_run_id": "quota-run",
                }},
                "recent_topics": [],
            }), encoding="utf-8")
            with (
                patch.object(pipeline, "ledger_path", return_value=path),
                patch.dict("os.environ", {"GITHUB_ACTIONS": ""}),
            ):
                updated = pipeline.mark_job_failed(
                    "digital_nomad", "18:00", "2099-11-29", False,
                    RuntimeError("HttpError 403 quotaExceeded"),
                )
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(updated)
        job = data["jobs"][key]
        self.assertEqual(job["status"], "quota_deferred")
        self.assertEqual(job["attempt_count"], 1)
        self.assertTrue(job["quota_deferred"])
        self.assertIn("quota_defer_until", job)

    def test_pre_generation_failure_is_persisted_for_scheduler_recovery(self):
        target_date = "2099-11-29"
        key = pipeline.make_job_id(
            "digital_nomad", "18:00",
            pipeline.publish_time("digital_nomad", "18:00", target_date),
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.json"
            path.write_text(json.dumps({
                "schema": 1,
                "jobs": {},
                "recent_topics": [],
            }), encoding="utf-8")
            with (
                patch.object(pipeline, "ledger_path", return_value=path),
                patch.dict("os.environ", {"GITHUB_ACTIONS": ""}),
                patch.object(
                    pipeline,
                    "create_quality_checked_package",
                    side_effect=RuntimeError("Gemini and all LLM providers unavailable"),
                ),
            ):
                with self.assertRaisesRegex(RuntimeError, "all LLM providers unavailable"):
                    pipeline.run_job("digital_nomad", "18:00", target_date, False)
                provisional = json.loads(path.read_text(encoding="utf-8"))["jobs"][key]
                self.assertEqual(provisional["status"], "researching")
                self.assertEqual(provisional["attempt_count"], 1)
                self.assertIsNone(provisional["package"])
                updated = pipeline.mark_job_failed(
                    "digital_nomad", "18:00", target_date, False,
                    RuntimeError("Gemini and all LLM providers unavailable"),
                )
                data = json.loads(path.read_text(encoding="utf-8"))
        self.assertTrue(updated)
        job = data["jobs"][key]
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["failure"]["stage"], "researching")
        self.assertEqual(job["attempt_count"], 1)
        self.assertIsNotNone(job["failure"]["retry_after"])

    def test_second_failure_keeps_bounded_automatic_retries_available(self):
        target_date = "2099-11-29"
        key = pipeline.make_job_id(
            "digital_nomad", "18:00",
            pipeline.publish_time("digital_nomad", "18:00", target_date),
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.json"
            path.write_text(json.dumps({
                "schema": 1,
                "jobs": {key: {
                    "job_id": key,
                    "status": "researching",
                    "attempt_count": 2,
                }},
                "recent_topics": [],
            }), encoding="utf-8")
            with (
                patch.object(pipeline, "ledger_path", return_value=path),
                patch.dict("os.environ", {"GITHUB_ACTIONS": ""}),
            ):
                updated = pipeline.mark_job_failed(
                    "digital_nomad", "18:00", target_date, False,
                    RuntimeError("provider failure on second attempt"),
                )
            job = json.loads(path.read_text(encoding="utf-8"))["jobs"][key]
        self.assertTrue(updated)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["attempt_count"], 2)
        self.assertIsNotNone(job["failure"]["retry_after"])

    def test_fourth_failure_exhausts_automatic_retry_budget(self):
        target_date = "2099-11-29"
        key = pipeline.make_job_id(
            "digital_nomad", "18:00",
            pipeline.publish_time("digital_nomad", "18:00", target_date),
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.json"
            path.write_text(json.dumps({
                "schema": 1,
                "jobs": {key: {
                    "job_id": key,
                    "status": "researching",
                    "attempt_count": 4,
                }},
                "recent_topics": [],
            }), encoding="utf-8")
            with (
                patch.object(pipeline, "ledger_path", return_value=path),
                patch.dict("os.environ", {"GITHUB_ACTIONS": ""}),
            ):
                updated = pipeline.mark_job_failed(
                    "digital_nomad", "18:00", target_date, False,
                    RuntimeError("provider failure on final automatic attempt"),
                )
            job = json.loads(path.read_text(encoding="utf-8"))["jobs"][key]
        self.assertTrue(updated)
        self.assertEqual(job["status"], "failed")
        self.assertEqual(job["attempt_count"], 4)
        self.assertIsNone(job["failure"]["retry_after"])
        self.assertEqual(pipeline.LONGFORM_MAX_AUTOMATIC_ATTEMPTS, 4)

    def test_ambiguous_upload_state_is_not_marked_failed(self):
        target_date = "2099-11-29"
        key = pipeline.make_job_id(
            "digital_nomad", "18:00",
            pipeline.publish_time("digital_nomad", "18:00", target_date),
        )
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ledger.json"
            path.write_text(json.dumps({
                "schema": 1,
                "jobs": {key: {
                    "job_id": key,
                    "status": "uploading",
                    "video_id": "existing-video-id",
                }},
                "recent_topics": [],
            }), encoding="utf-8")
            with (
                patch.object(pipeline, "ledger_path", return_value=path),
                patch.dict("os.environ", {"GITHUB_ACTIONS": ""}),
            ):
                updated = pipeline.mark_job_failed(
                    "digital_nomad", "18:00", target_date, False,
                    RuntimeError("network error during upload"),
                )
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertFalse(updated)
        self.assertEqual(data["jobs"][key]["status"], "uploading")
        self.assertNotIn("failure", data["jobs"][key])


def substantive_test_report(topic: str) -> str:
    """Create varied, realistic-sized publisher prose for evidence-gate tests."""
    verbs = [
        "records", "confirms", "describes", "identifies", "sets out", "details",
        "documents", "explains", "shows", "reports", "states", "lists",
        "notes", "provides", "establishes", "tracks", "reviews", "compares",
        "attributes", "summarizes", "clarifies", "discloses", "examines",
        "reconstructs", "publishes", "quotes", "verifies", "updates",
    ]
    objects = [
        "the official timeline and the public announcement",
        "the organizations and individuals involved in the decision",
        "the sequence described in the primary records",
        "the documented response from the relevant authority",
        "the figures published in the underlying report",
        "the practical effect on the people affected by the event",
        "the next procedural step and its stated deadline",
        "the account provided by a named spokesperson",
        "the records available to independent reporters",
        "the differences between the initial claim and later confirmation",
    ]
    sentences = []
    for index in range(1, 37):
        verb = verbs[(index - 1) % len(verbs)]
        detail = objects[(index - 1) % len(objects)]
        sentences.append(
            f"{topic} evidence item {index} {verb} {detail}, "
            f"with a separate source-specific detail numbered {index}."
        )
    return " ".join(sentences)


class TopicTests(unittest.TestCase):
    def test_similarity_ignores_generic_headline_words(self):
        self.assertGreaterEqual(
            pipeline.similarity(
                "What happened in the AI technology industry today",
                "AI technology industry latest update",
            ),
            0.6,
        )

    def test_unrelated_topics_do_not_match(self):
        self.assertLess(
            pipeline.similarity("Hollywood box office movie premiere", "Open source Python AI agents"),
            0.2,
        )



    def test_google_news_rss_url_resolves_to_real_publisher_article(self):
        original = "https://news.google.com/rss/articles/CBMiTESTTOKEN?oc=5"
        publisher_url = "https://www.reuters.com/world/test-story/"
        page_html = (
            '<html><div data-n-a-id="CBMiTESTTOKEN" '
            'data-n-a-ts="1766430000" data-n-a-sg="test-signature"></div></html>'
        )
        rpc_payload = [
            ["wrb.fr", "Fbv4je", json.dumps(["garturlres", publisher_url, 1]), None, None, None]
        ]
        page_response = SimpleNamespace(
            text=page_html,
            url="https://news.google.com/rss/articles/CBMiTESTTOKEN",
            raise_for_status=lambda: None,
        )
        rpc_response = SimpleNamespace(
            text=")]}'" + "\n\n" + json.dumps(rpc_payload),
            raise_for_status=lambda: None,
        )
        pipeline._GOOGLE_NEWS_RESOLUTION_CACHE.clear()
        with patch.object(pipeline.requests, "get", return_value=page_response) as get, patch.object(
            pipeline.requests, "post", return_value=rpc_response
        ) as post:
            resolved = pipeline.resolve_google_news_url(original)
            cached = pipeline.resolve_google_news_url(original)
        self.assertEqual(resolved, publisher_url)
        self.assertEqual(cached, publisher_url)
        self.assertEqual(get.call_count, 1)
        self.assertEqual(post.call_count, 1)
        self.assertIn("CONSENT=YES+cb", get.call_args.kwargs["headers"]["Cookie"])
        form = post.call_args.kwargs["data"]
        self.assertIn("Fbv4je", form["f.req"])

    def test_google_news_resolution_fails_closed_without_signature(self):
        original = "https://news.google.com/rss/articles/BADTOKEN"
        response = SimpleNamespace(
            text="<html><title>Google News</title></html>",
            url=original,
            raise_for_status=lambda: None,
        )
        pipeline._GOOGLE_NEWS_RESOLUTION_CACHE.clear()
        with patch.object(pipeline.requests, "get", return_value=response) as get, patch.object(
            pipeline.requests, "post"
        ) as post:
            self.assertEqual(pipeline.resolve_google_news_url(original), "")
        self.assertEqual(get.call_count, 1)
        post.assert_not_called()

    def test_enrich_resolves_google_news_before_fetching_article_text(self):
        publisher_url = "https://www.reuters.com/world/test-story/"
        page_html = (
            '<html><head><title>Daniel Radcliffe fantasy film announcement</title></head>'
            '<body><h1>Daniel Radcliffe announces fantasy film project</h1>'
            + "".join(
                f"<p>Daniel Radcliffe fantasy film project detail {i} adds verified article context and reporting.</p>"
                for i in range(80)
            )
            + "</body></html>"
        )
        response = SimpleNamespace(
            url=publisher_url,
            ok=True,
            headers={"content-type": "text/html"},
            text=page_html,
        )
        with patch.object(pipeline, "resolve_google_news_url", return_value=publisher_url), patch.object(
            pipeline.requests, "get", return_value=response
        ) as get:
            row = pipeline.enrich({
                "title": "Daniel Radcliffe announces fantasy film project",
                "url": "https://news.google.com/rss/articles/CBMiTESTTOKEN",
                "publisher": "Reuters",
                "summary": "Short RSS teaser only.",
            })
        self.assertEqual(get.call_args.args[0], publisher_url)
        self.assertEqual(row["url"], publisher_url)
        self.assertTrue(row.get("article_title_match"))
        self.assertGreater(len(row["article_text"]), 1500)

    def test_gdelt_feed_maps_only_article_metadata_not_snippets(self):
        payload = {
            "articles": [{
                "url": "https://www.bbc.co.uk/news/entertainment-arts-123",
                "title": "A verified entertainment development",
                "domain": "www.bbc.co.uk",
                "seendate": "20261222T181500Z",
            }],
        }
        response = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: payload,
        )
        with patch.object(pipeline.requests, "get", return_value=response) as get:
            rows = pipeline.gdelt_feed(
                '(film OR entertainment) sourcelang:english',
                timespan="3d",
                max_records=10,
            )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["publisher"], "bbc.co.uk")
        self.assertEqual(rows[0]["published_at"], "2026-12-22T18:15:00+00:00")
        self.assertEqual(rows[0]["article_text"], "")
        self.assertEqual(rows[0]["summary"], "")
        self.assertEqual(rows[0]["source_provider"], "gdelt-doc")
        self.assertEqual(get.call_args.args[0], "https://api.gdeltproject.org/api/v2/doc/doc")
        self.assertEqual(get.call_args.kwargs["params"]["mode"], "ArtList")
        self.assertEqual(get.call_args.kwargs["params"]["timespan"], "3d")

    def test_gdelt_feed_fails_open_when_free_index_is_unavailable(self):
        with patch.object(pipeline.requests, "get", side_effect=RuntimeError("rate limited")):
            self.assertEqual(pipeline.gdelt_feed("entertainment", timespan="3d"), [])

    def test_person_name_only_overlap_does_not_join_unrelated_story_clusters(self):
        lead = "Clint Eastwood Was the Rare Hollywood Bipartisan"
        obituary = "Clint Eastwood dies at 96 after a long Hollywood career"
        political_profile = "Clint Eastwood's rare bipartisan political career"
        self.assertFalse(pipeline._is_strong_topic_match(lead, obituary))
        self.assertTrue(pipeline._is_strong_topic_match(lead, political_profile))

        rows = [
            {
                "title": obituary,
                "article_text": substantive_test_report("Clint Eastwood death and Hollywood career retrospective"),
            },
            {
                "title": political_profile,
                "article_text": substantive_test_report("Clint Eastwood rare bipartisan political career and Republican convention history"),
            },
        ]
        self.assertFalse(pipeline._source_matches_lead_topic(lead, rows[0], rows))
        self.assertTrue(pipeline._source_matches_lead_topic(lead, rows[1], rows))

    def test_article_parser_extracts_visible_paragraphs_and_ignores_scripts(self):
        parser = pipeline.ArticleText()
        parser.feed(
            "<html><head><meta name='description' content='Summary'></head>"
            "<body><script>ignore this text entirely</script>"
            "<p>This paragraph contains useful article information for the test.</p>"
            "<footer>Ignore this footer content.</footer></body></html>"
        )
        self.assertIn("useful article information", " ".join(parser.parts))
        self.assertNotIn("ignore this text", " ".join(parser.parts))
        self.assertEqual(parser.description, "Summary")

    def test_enrichment_keeps_rss_summary_when_page_extract_is_short(self):
        response = SimpleNamespace(
            url="https://publisher.example/story",
            ok=True,
            headers={"content-type": "text/html"},
            text="<html><body><p>This is a short but valid extracted article paragraph with sufficient detail.</p></body></html>",
        )
        rss_summary = "The publisher's RSS feed provides the longer original story summary that remains useful evidence."
        with patch.object(pipeline.requests, "get", return_value=response):
            result = pipeline.enrich({
                "title": "Example story",
                "url": "https://news.example/story",
                "summary": rss_summary,
                "publisher": "Example Publisher",
            })
        self.assertIn("short but valid extracted article paragraph", result["article_text"])
        self.assertEqual(result["summary"], rss_summary)
        self.assertNotIn(rss_summary, result["article_text"])
        self.assertFalse(pipeline._is_substantive_article_text(result["article_text"]))

    def test_repeated_or_boilerplate_text_does_not_count_as_article_body(self):
        repeated = "Subscribe now for more updates. " * 120
        self.assertFalse(pipeline._is_substantive_article_text(repeated))
        distinct = substantive_test_report("Clint Eastwood bipartisan political history")
        self.assertTrue(pipeline._is_substantive_article_text(distinct))

    def test_normalized_generic_announcement_verb_does_not_hide_shared_topic_terms(self):
        lead_title = "Daniel Radcliffe announces major new fantasy film"
        rows = [
            {
                "title": lead_title,
                "publisher": "CNN",
                "article_text": substantive_test_report("Daniel Radcliffe fantasy film project announced by CNN"),
            },
            {
                "title": "Daniel Radcliffe reveals details of a major new fantasy film",
                "publisher": "Associated Press",
                "article_text": substantive_test_report("Daniel Radcliffe fantasy film project announced by Associated Press"),
            },
            {
                "title": "Daniel Radcliffe confirms new fantasy film announcement",
                "publisher": "BBC",
                "article_text": substantive_test_report("Daniel Radcliffe fantasy film project announced by BBC"),
            },
        ]
        self.assertIn("announc", pipeline._topic_tokens(lead_title))
        self.assertIn("announc", pipeline.TOPIC_GENERIC_TERMS)
        self.assertTrue(all(
            pipeline._source_matches_lead_topic(lead_title, row, rows)
            for row in rows
        ))

    def test_same_person_overlap_does_not_count_as_topic_relevance(self):
        lead_title = "Donald Trump pays tribute to Clint Eastwood by resharing his infamous empty chair speech"
        death_report = {
            "title": "Clint Eastwood dies at 96 after a long Hollywood career",
            "article_text": substantive_test_report("Clint Eastwood death and career retrospective"),
        }
        tribute_report = {
            "title": "Trump reshared Clint Eastwood's empty chair speech in a tribute",
            "article_text": substantive_test_report(
                "Donald Trump tribute Clint Eastwood reshared empty chair speech"
            ),
        }
        self.assertFalse(pipeline._source_matches_lead_topic(lead_title, death_report, [death_report, tribute_report]))
        self.assertTrue(pipeline._source_matches_lead_topic(lead_title, tribute_report, [death_report, tribute_report]))

    def test_headline_only_lead_is_rejected_even_when_related_reports_are_long(self):
        lead = {
            "title": "I’d Never Seen an Avengers Movie. So I Started With Doomsday",
            "url": "https://variety.example/headline-only",
            "publisher": "Variety",
            "source_type": "news",
        }
        key = pipeline.hashlib.sha256(lead["url"].encode()).hexdigest()
        cache = {
            key: {"article_text": "", "summary": "A short headline-only RSS teaser."},
            "other-a": {"article_text": "A" * 5000, "publisher": "Box Office Report A"},
            "other-b": {"article_text": "B" * 5000, "publisher": "Box Office Report B"},
        }
        self.assertFalse(pipeline._lead_has_substantive_article_text(lead, cache))
        lead["source_type"] = "commentary"
        self.assertTrue(pipeline._lead_has_substantive_article_text(lead, cache))

    def test_matching_fulltext_publisher_report_can_replace_aggregator_headline_lead(self):
        lead = {
            "title": "Trump says White House plan would sell Red Cross headquarters",
            "url": "https://news.google.com/rss/articles/wrapper",
            "publisher": "Google News",
            "source_type": "news",
        }
        promoted = {
            "title": "Trump says he is turning Red Cross headquarters into a White House extension",
            "url": "https://cnn.example/politics/report",
            "publisher": "CNN",
            "article_text": substantive_test_report("Trump White House plan Red Cross headquarters"),
        }
        unrelated = {
            "title": "A separate film festival announcement",
            "url": "https://variety.example/festival",
            "publisher": "Variety",
            "article_text": substantive_test_report("film festival announcement unrelated to politics"),
        }
        result = pipeline._promote_fulltext_related_lead(lead, [promoted, unrelated])
        self.assertEqual(result, promoted)

    def test_aggregator_result_is_never_promoted_even_with_long_text(self):
        lead = {
            "title": "Trump says White House plan would sell Red Cross headquarters",
            "url": "https://news.google.com/rss/articles/wrapper",
            "publisher": "Google News",
            "source_type": "news",
        }
        wrapper = {
            "title": "Trump says he is turning Red Cross headquarters into a White House extension",
            "url": "https://news.google.com/rss/search?q=trump",
            "publisher": "Google News",
            "article_text": "Search result snippets are not source reporting. " * 200,
        }
        self.assertIsNone(pipeline._promote_fulltext_related_lead(lead, [wrapper]))

    def test_news_aggregator_pages_never_count_as_publisher_full_text(self):
        lead_url = "https://news.google.com/rss/articles/example"
        lead = {
            "title": "A headline-only Google News result",
            "url": lead_url,
            "publisher": "Example Publisher",
            "source_type": "news",
        }
        cache_key = pipeline.hashlib.sha256(lead_url.encode()).hexdigest()
        cache = {
            cache_key: {
                "url": lead_url,
                "publisher": "Example Publisher",
                "article_text": "Headline and related-search snippets. " * 100,
            }
        }
        self.assertFalse(pipeline._lead_has_substantive_article_text(lead, cache))
        evidence = [
            {"url": lead_url, "publisher": "Google News", "article_text": "A" * 12000},
            {"url": "https://publisher-a.example/story", "publisher": "Publisher A", "article_text": "B" * 3500},
        ]
        self.assertFalse(pipeline._has_sufficient_longform_evidence(evidence))

    def test_news_aggregator_url_is_not_sent_to_secondary_reader(self):
        with patch.object(pipeline.requests, "get") as get:
            result = pipeline._jina_reader_extract(
                "https://news.google.com/rss/articles/example"
            )
        self.assertEqual(result, "")
        get.assert_not_called()

    def test_manus_quality_rejection_moves_to_next_corroborated_topic(self):
        first = {"title": "Weak teaser story", "url": "https://example.com/teaser"}
        second = {"title": "Well-sourced detailed story", "url": "https://example.com/report"}
        first_sources = [{"publisher": "Publisher A"}]
        second_sources = [{"publisher": "Publisher B"}, {"publisher": "Publisher C"}]
        package = {"title": "A verified episode", "narration": "A sourced story."}
        with patch.object(
            pipeline, "discover", side_effect=[
                (first, first_sources), (second, second_sources)
            ]
        ) as discover:
            with patch.object(
                pipeline, "create_package",
                side_effect=[
                    pipeline.manus_pool.ManusQualityError("review score 4/10"),
                    package,
                ],
            ):
                lead, sources, result = pipeline.create_quality_checked_package(
                    "astrotobby", [], max_topic_attempts=3
                )
        self.assertEqual(lead, second)
        self.assertEqual(sources, second_sources)
        self.assertEqual(result, package)
        self.assertEqual(discover.call_count, 2)
        self.assertIn(first["title"], discover.call_args_list[1].args[1])
        self.assertTrue(discover.call_args_list[1].kwargs.get("broaden"))

    def test_enrichment_uses_secondary_reader_when_direct_article_is_too_short(self):
        direct = SimpleNamespace(
            url="https://publisher.example/story",
            ok=True,
            headers={"content-type": "text/html"},
            text="<html><body><p>Short article stub from the publisher.</p></body></html>",
        )
        full_text = "# Verified report\n\n" + substantive_test_report("Example story")
        reader = SimpleNamespace(
            raise_for_status=lambda: None,
            text=full_text,
        )
        with patch.object(pipeline.requests, "get", side_effect=[direct, reader]) as get:
            result = pipeline.enrich({
                "title": "Example story",
                "url": "https://publisher.example/story",
                "summary": "Short RSS teaser only.",
                "publisher": "Example Publisher",
            })
        self.assertEqual(get.call_count, 2)
        self.assertIn("official timeline", result["article_text"])
        self.assertEqual(result["extraction_method"], "jina-reader")
        self.assertGreaterEqual(len(result["article_text"]), 1500)
        self.assertTrue(pipeline._is_substantive_article_text(result["article_text"]))
        self.assertEqual(get.call_args_list[1].args[0],
                         "https://r.jina.ai/https://publisher.example/story")

    def test_secondary_reader_does_not_count_thin_or_failed_responses_as_full_text(self):
        direct = SimpleNamespace(
            url="https://publisher.example/story",
            ok=False,
            headers={"content-type": "text/html"},
            text="",
        )
        reader_error = RuntimeError("HTTP 429")
        with patch.object(pipeline.requests, "get", side_effect=[direct, reader_error]):
            result = pipeline.enrich({
                "title": "Example story",
                "url": "https://publisher.example/story",
                "summary": "A short feed summary only.",
                "publisher": "Example Publisher",
            })
        self.assertEqual(result["article_text"], "")
        self.assertEqual(result["summary"], "A short feed summary only.")
        self.assertNotIn("extraction_method", result)

    def test_astrotobby_source_pool_contains_requested_publishers_and_video_refs(self):
        queries = pipeline.CHANNELS["astrotobby"]["queries"]
        self.assertEqual(pipeline.CHANNELS["astrotobby"]["channel_id"], "UCxndvpcFaVhN1bJxgWIjG_A")
        self.assertEqual(pipeline.CHANNELS["digital_nomad"]["channel_id"], "UCE_cklDludc6nkU1_4K6JzA")
        self.assertTrue(any("site:cnn.com" in q for q in queries))
        self.assertTrue(any("entertainment-arts" in q for q in queries))
        joined_queries = " ".join(queries).casefold()
        self.assertNotIn("world or politics", joined_queries)
        self.assertNotIn("kenya", joined_queries)
        self.assertNotIn("nairobi", joined_queries)
        gdelt = " ".join(pipeline.CHANNEL_GDELT_QUERIES["astrotobby"]).casefold()
        self.assertNotRegex(gdelt, r"\bnfl\b")
        self.assertNotIn("geopolit", gdelt)
        self.assertIn("pop culture", gdelt)
        publishers = {name for name, _url in pipeline.CHANNEL_FEEDS["astrotobby"]}
        self.assertIn("The Guardian Culture", publishers)
        self.assertIn("BBC Entertainment & Arts", publishers)
        self.assertIn("Variety", publishers)
        self.assertIn("Deadline", publishers)
        self.assertIn("The Hollywood Reporter", publishers)
        self.assertIn("NPR Arts & Entertainment", publishers)
        self.assertTrue(any("site:variety.com" in q for q in queries))
        self.assertTrue(any("site:deadline.com" in q for q in queries))
        self.assertTrue(any("CRqhR0tQnKM" in x["url"] for x in pipeline.ASTROTOBBY_YOUTUBE_REFERENCES))
        self.assertTrue(any("18by3TXfH5k" in x["url"] for x in pipeline.ASTROTOBBY_YOUTUBE_REFERENCES))
        self.assertTrue(any("@VALUETAINMENT" in x["url"] for x in pipeline.ASTROTOBBY_YOUTUBE_REFERENCES))
        self.assertNotIn("valuetainment", pipeline.TRUSTED)

    def test_atom_youtube_feed_is_parsed_with_publisher_hint(self):
        atom = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>Valuetainment current affairs discussion</title>
            <link href="https://www.youtube.com/watch?v=abcdefghijk"/>
            <published>2026-11-18T07:00:00+00:00</published>
          </entry>
        </feed>"""
        rows = pipeline.parse_rss(atom, "Valuetainment uploads", "Valuetainment")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["publisher"], "Valuetainment")
        self.assertEqual(rows[0]["title"], "Valuetainment current affairs discussion")
        self.assertEqual(rows[0]["published_at"], "2026-11-18T07:00:00+00:00")

    def test_valuetainment_upload_feed_is_tagged_as_commentary(self):
        atom = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom">
          <entry>
            <title>Valuetainment current affairs discussion</title>
            <link href="https://www.youtube.com/watch?v=abcdefghijk"/>
            <published>2026-11-18T07:00:00+00:00</published>
          </entry>
        </feed>"""
        channel_page = '<html><script>{"channelId":"UCabcdefghijklmnopqrstuv"}</script></html>'
        responses = [
            SimpleNamespace(raise_for_status=lambda: None, text=channel_page),
            SimpleNamespace(raise_for_status=lambda: None, text=atom),
        ]
        with patch.object(pipeline.requests, "get", side_effect=responses):
            rows = pipeline.valuetainment_uploads_feed()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["source_type"], "commentary")
        self.assertEqual(rows[0]["publisher"], "Valuetainment")

    def test_youtube_oembed_metadata_is_not_misrepresented_as_transcript(self):
        response = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"title": "A referenced YouTube video", "author_name": "Example Channel"},
        )
        with patch.object(pipeline.requests, "get", return_value=response):
            result = pipeline.youtube_reference_metadata("https://www.youtube.com/watch?v=abcdefghijk")
        self.assertEqual(result["title"], "A referenced YouTube video")
        self.assertTrue(result["metadata_only"])
        self.assertEqual(result["article_text"], "")



class SourceDiscoveryTests(unittest.TestCase):
    def test_targeted_headline_search_finds_second_independent_report(self):
        now = datetime.now(timezone.utc).isoformat()
        lead = {
            "title": "Daniel Radcliffe announces major new fantasy film",
            "url": "https://cnn.example/story",
            "summary": "A" * 400,
            "publisher": "CNN",
            "published_at": now,
        }
        corroborating = {
            "title": "Daniel Radcliffe reveals details of a major new fantasy film",
            "url": "https://ap.example/story",
            "summary": "B" * 400,
            "publisher": "Associated Press",
            "published_at": now,
        }
        third_report = {
            "title": "Daniel Radcliffe confirms new fantasy film announcement",
            "url": "https://bbc.example/story",
            "summary": "C" * 400,
            "publisher": "BBC",
            "published_at": now,
        }

        def fake_feed(query):
            if '"Daniel Radcliffe announces major new fantasy film"' in query:
                return [dict(corroborating), dict(third_report)]
            if "entertainment OR film" in query:
                return [dict(lead)]
            return []

        def fake_enrich(row):
            result = dict(row)
            result["article_text"] = substantive_test_report(
                "Daniel Radcliffe fantasy film project announced independently by " + row.get("publisher", "")
            )
            return result

        with patch.object(pipeline, "publisher_feeds", return_value=[]):
            with patch.object(pipeline, "valuetainment_uploads_feed", return_value=[]):
                with patch.object(pipeline, "youtube_channel_uploads_feed", return_value=[]):
                    with patch.object(pipeline, "feed", side_effect=fake_feed):
                        with patch.object(pipeline, "enrich", side_effect=fake_enrich):
                            with patch.object(pipeline, "gdelt_feed", return_value=[]):
                                selected_lead, sources = pipeline.discover("astrotobby", [])

        self.assertEqual(selected_lead["title"], lead["title"])
        self.assertGreaterEqual(len(sources), 3)
        self.assertEqual(
            {source["publisher"] for source in sources},
            {"CNN", "Associated Press", "BBC"},
        )
class LedgerMergeTests(unittest.TestCase):
    def test_concurrent_workers_keep_both_independent_jobs(self):
        remote = {
            "schema": 1,
            "jobs": {"astro10": {"status": "rendered", "updated_at": "2026-11-18T07:00:00+00:00"}},
            "recent_topics": [{"job_id": "astro10", "title": "Film release"}],
        }
        local = {
            "schema": 1,
            "jobs": {"digital12": {"status": "scheduled", "updated_at": "2026-11-18T09:00:00+00:00"}},
            "recent_topics": [{"job_id": "digital12", "title": "AI automation"}],
        }
        merged = pipeline._merge_ledgers(local, remote)
        self.assertIn("astro10", merged["jobs"])
        self.assertIn("digital12", merged["jobs"])
        self.assertEqual({x["job_id"] for x in merged["recent_topics"]}, {"astro10", "digital12"})

    def test_newer_job_state_wins_for_the_same_job(self):
        remote = {"schema": 1, "jobs": {
            "astro10": {"status": "rendering", "updated_at": "2026-11-18T07:00:00+00:00"}
        }}
        local = {"schema": 1, "jobs": {
            "astro10": {"status": "scheduled", "updated_at": "2026-11-18T07:30:00+00:00"}
        }}
        merged = pipeline._merge_ledgers(local, remote)
        self.assertEqual(merged["jobs"]["astro10"]["status"], "scheduled")


class MediaGateTests(unittest.TestCase):
    def test_accepts_a_real_10_minute_1080p_video_with_audio(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "video.mp4"
            path.write_bytes(b"x" * 150_000)
            probe = SimpleNamespace(
                stdout=json.dumps({
                    "streams": [
                        {"codec_type": "video", "width": 1920, "height": 1080},
                        {"codec_type": "audio"},
                    ]
                })
            )
            with patch.object(pipeline.renderer, "ffprobe_duration", return_value=599.5), patch.object(
                pipeline.subprocess, "run", return_value=probe
            ):
                result = pipeline.check_media(path)
            self.assertEqual(result["duration_seconds"], 599.5)
            self.assertEqual(result["width"], 1920)
            self.assertEqual(result["height"], 1080)

    def test_rejects_a_video_shorter_than_five_minutes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "short.mp4"
            path.write_bytes(b"x" * 150_000)
            with patch.object(pipeline.renderer, "ffprobe_duration", return_value=299.9):
                with self.assertRaisesRegex(RuntimeError, "minimum required"):
                    pipeline.check_media(path)

    def test_rejects_a_video_longer_than_ten_minutes(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "long.mp4"
            path.write_bytes(b"x" * 150_000)
            with patch.object(pipeline.renderer, "ffprobe_duration", return_value=600.1):
                with self.assertRaisesRegex(RuntimeError, "maximum allowed"):
                    pipeline.check_media(path)

    def test_rejects_missing_audio_stream(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "silent.mp4"
            path.write_bytes(b"x" * 150_000)
            probe = SimpleNamespace(
                stdout=json.dumps({
                    "streams": [{"codec_type": "video", "width": 1920, "height": 1080}]
                })
            )
            with patch.object(pipeline.renderer, "ffprobe_duration", return_value=600), patch.object(
                pipeline.subprocess, "run", return_value=probe
            ):
                with self.assertRaisesRegex(RuntimeError, "audio"):
                    pipeline.check_media(path)


class PrivateQualityCheckUploadTests(unittest.TestCase):
    class Request:
        def __init__(self, payload):
            self.payload = payload

        def execute(self):
            return self.payload

    class FakeVideos:
        def __init__(self, rows):
            self.rows = rows

        def list(self, **kwargs):
            return PrivateQualityCheckUploadTests.Request({"items": self.rows})

    class FakeYouTube:
        def __init__(self, rows):
            self.api = PrivateQualityCheckUploadTests.FakeVideos(rows)

        def videos(self):
            return self.api

    def test_accepts_video_owned_by_expected_channel_when_private_and_unscheduled(self):
        yt = self.FakeYouTube([{
            "id": "qa-video",
            "snippet": {"channelId": "UC_expected"},
            "status": {"privacyStatus": "private"},
        }])
        result = pipeline.verify_private_quality_check_upload(yt, "qa-video", "UC_expected")
        self.assertEqual(result["video_id"], "qa-video")
        self.assertEqual(result["privacy_status"], "private")
        self.assertIsNone(result["publish_at"])
        self.assertEqual(result["url"], "https://youtu.be/qa-video")

    def test_rejects_quality_check_video_with_a_public_status(self):
        yt = self.FakeYouTube([{
            "id": "qa-video",
            "snippet": {"channelId": "UC_expected"},
            "status": {"privacyStatus": "public"},
        }])
        with self.assertRaisesRegex(RuntimeError, "must remain private"):
            pipeline.verify_private_quality_check_upload(yt, "qa-video", "UC_expected")

    def test_rejects_quality_check_video_with_a_scheduled_publish_time(self):
        yt = self.FakeYouTube([{
            "id": "qa-video",
            "snippet": {"channelId": "UC_expected"},
            "status": {
                "privacyStatus": "private",
                "publishAt": "2026-12-23T18:00:00Z",
            },
        }])
        with self.assertRaisesRegex(RuntimeError, "no scheduled publication"):
            pipeline.verify_private_quality_check_upload(yt, "qa-video", "UC_expected")

    def test_rejects_wrong_channel_ownership(self):
        yt = self.FakeYouTube([{
            "id": "qa-video",
            "snippet": {"channelId": "UC_other"},
            "status": {"privacyStatus": "private"},
        }])
        with self.assertRaisesRegex(RuntimeError, "different YouTube channel"):
            pipeline.verify_private_quality_check_upload(yt, "qa-video", "UC_expected")

    def test_rejects_missing_or_ambiguous_video_lookup(self):
        for rows in ([], [{}, {}]):
            with self.subTest(rows=len(rows)):
                with self.assertRaisesRegex(RuntimeError, "exact quality-check video"):
                    pipeline.verify_private_quality_check_upload(
                        self.FakeYouTube(rows), "qa-video", "UC_expected"
                    )

    def test_quality_check_mode_cannot_be_combined_with_dry_run_or_immediate_publication(self):
        with self.assertRaisesRegex(ValueError, "requires upload mode"):
            pipeline.run_job(
                "digital_nomad", "18:00", "2099-12-23",
                dry_run=True, quality_check_only=True,
            )
        with self.assertRaisesRegex(ValueError, "cannot be combined with --publish-now"):
            pipeline.run_job(
                "digital_nomad", "18:00", "2099-12-23",
                publish_now=True, quality_check_only=True,
            )


class VisualManifestGateTests(unittest.TestCase):
    def test_final_gate_rejects_one_perceptually_matching_frame(self):
        assets = [
            {"id": "pexels:scene-a", "visual_hashes": [
                "1111111111111111", "2222222222222222"
            ]},
            {"id": "pixabay:scene-b", "visual_hashes": [
                "aaaaaaaaaaaaaaaa", "1111111111111111"
            ]},
        ]
        with self.assertRaisesRegex(RuntimeError, "perceptually repeated"):
            pipeline.validate_visual_manifest("astrotobby", "test-job", 2, assets)

    def test_final_gate_rejects_assets_without_fingerprints(self):
        assets = [{"id": "openverse:scene-a", "visual_hashes": []}]
        with self.assertRaisesRegex(RuntimeError, "fingerprint"):
            pipeline.validate_visual_manifest("digital_nomad", "test-job", 1, assets)

    def test_final_gate_accepts_unique_fingerprinted_scenes(self):
        assets = [
            {"id": "pexels:scene-a", "visual_hashes": ["1111111111111111", "2222222222222222"]},
            {"id": "pixabay:scene-b", "visual_hashes": ["eeeeeeeeeeeeeeee", "ffffffffffffffff"]},
        ]
        result = pipeline.validate_visual_manifest("digital_nomad", "test-job", 2, assets)
        self.assertEqual(result["policy"], "global-zero-reuse")
        self.assertEqual(result["asset_count"], 2)

    def test_motion_quality_gate_rejects_static_image_scenes(self):
        assets = [{
            "id": "openverse:still",
            "provider": "Openverse",
            "media_type": "image",
            "visual_hashes": ["1234567890abcdef"],
        }]
        with patch.dict("os.environ", {"AI_GEMS_LONGFORM_REQUIRE_MOTION": "true"}):
            with self.assertRaisesRegex(RuntimeError, "Motion-quality gate"):
                pipeline.validate_visual_manifest("astrotobby", "motion-job", 1, assets)

    def test_motion_quality_gate_accepts_only_real_action_footage(self):
        assets = [
            {"id": "pexels:action", "provider": "Pexels", "media_type": "video", "motion_score": 2.5,
             "visual_hashes": ["1111111111111111", "2222222222222222"]},
            {"id": "coverr:action", "provider": "Coverr", "media_type": "video", "motion_score": 3.1,
             "visual_hashes": ["aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"]},
            {"id": "nasa-images-video:action", "provider": "NASA Images Video", "media_type": "video",
             "motion_score": 2.9, "visual_hashes": ["cccccccccccccccc", "dddddddddddddddd"]},
        ]
        with patch.dict("os.environ", {"AI_GEMS_LONGFORM_REQUIRE_MOTION": "true"}):
            result = pipeline.validate_visual_manifest("digital_nomad", "motion-job", 3, assets)
        self.assertEqual(result["asset_count"], 3)
        self.assertEqual(result["policy"], "global-zero-reuse")

    def test_motion_quality_gate_rejects_video_wrapped_static_frames(self):
        assets = [{
            "id": "pexels:static-mp4",
            "provider": "Pexels",
            "media_type": "video",
            "motion_score": 0.0,
            "visual_hashes": ["1111111111111111"] * 5,
        }]
        with patch.dict("os.environ", {"AI_GEMS_LONGFORM_REQUIRE_MOTION": "true"}):
            with self.assertRaisesRegex(RuntimeError, "insufficient visible frame-to-frame movement"):
                pipeline.validate_visual_manifest("astrotobby", "motion-job", 1, assets)




    def test_motion_quality_gate_rejects_animated_graphics_when_real_footage_is_required(self):
        assets = [{
            "id": "motion-graphics:substitute",
            "provider": "motion-graphics",
            "media_type": "video",
            "motion_score": 8.0,
            "visual_hashes": ["aaaaaaaaaaaaaaaa", "bbbbbbbbbbbbbbbb"],
        }]
        with patch.dict("os.environ", {"AI_GEMS_LONGFORM_REQUIRE_MOTION": "true"}):
            with self.assertRaisesRegex(RuntimeError, "unique real moving stock footage"):
                pipeline.validate_visual_manifest("astrotobby", "strict-footage-job", 1, assets)

    def test_render_configuration_locks_male_narrator(self):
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
        result = pipeline.configure_reliable_longform_render(cfg)
        self.assertEqual(result["voice"]["provider"], "f5-tts")
        self.assertEqual(result["voice"]["name"], "f5-tts-master")
        self.assertTrue(result["voice"]["clone"])
        self.assertTrue(result["voice"]["clone_required"])
        self.assertFalse(result["voice"]["kokoro"]["enabled"])
        self.assertFalse(result["voice"]["voicestudio"]["enabled"])
        self.assertTrue(result["video"]["require_male_voice"])


class LLMGatewayFallbackTests(unittest.TestCase):
    def setUp(self):
        pipeline._reset_gemini_key_pool_state()

    def test_xkiro_uses_only_models_marked_free_by_live_catalogue(self):
        values = {
            "XKIRO_API_KEY": "fake-xkiro-key",
            "XKIRO_FREE_MODELS": "paid-model,free-model",
        }
        catalogue = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"data": [
                {"id": "paid-model", "access_tier": "paid"},
                {"id": "free-model", "access_tier": "free"},
            ]},
        )
        completion = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": "xKiro free completion"}}]},
            headers={},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "get", return_value=catalogue) as get:
                with patch.object(pipeline.requests, "post", return_value=completion) as post:
                    output = pipeline._generate_with_xkiro("prompt", "system")
        self.assertEqual(output, "xKiro free completion")
        self.assertEqual(get.call_args.args[0], "https://api.xkiro.com/v1/models")
        self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer fake-xkiro-key")
        self.assertEqual(post.call_args.args[0], "https://api.xkiro.com/v1/chat/completions")
        self.assertEqual(post.call_args.kwargs["json"]["model"], "free-model")

    def test_experiential_labs_uses_only_models_marked_free_by_live_catalogue(self):
        values = {
            "EXPLABS_API_KEY": "fake-explabs-key",
            "EXPLABS_FREE_MODELS": "deepseek-v4.1-flash:free,paid-model",
        }
        catalogue = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"data": [
                {"id": "deepseek-v4.1-flash:free"},
                {"id": "paid-model"},
            ]},
        )
        completion = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": "Experiential Labs free completion"}}]},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "get", return_value=catalogue) as get:
                with patch.object(pipeline.requests, "post", return_value=completion) as post:
                    output = pipeline._generate_with_experiential_labs("prompt", "system")
        self.assertEqual(output, "Experiential Labs free completion")
        self.assertEqual(get.call_args.args[0], "https://api.experientiallabs.ai/v1/models")
        self.assertEqual(get.call_args.kwargs["headers"]["Authorization"], "Bearer fake-explabs-key")
        self.assertEqual(post.call_args.args[0], "https://api.experientiallabs.ai/v1/chat/completions")
        self.assertEqual(post.call_args.kwargs["json"]["model"], "deepseek-v4.1-flash:free")

    def test_experiential_labs_skips_models_not_marked_free_by_live_catalogue(self):
        values = {
            "EXPLABS_API_KEY": "fake-explabs-key",
            "EXPLABS_FREE_MODELS": "paid-model",
        }
        catalogue = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"data": [{"id": "paid-model"}]},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "get", return_value=catalogue):
                with patch.object(pipeline.requests, "post") as post:
                    self.assertEqual(pipeline._generate_with_experiential_labs("prompt", "system"), "")
        post.assert_not_called()

    def test_provider_readiness_recognizes_experiential_labs_key(self):
        values = {
            "EXPLABS_API_KEY": "fake-explabs-key",
            "GEMINI_API_KEY": "",
            "ALLOW_GEMINI_API": "false",
            "OPENROUTER_API_KEY": "",
            "XKIRO_API_KEY": "",
            "FREELLMAPI_API_KEY": "",
            "OPENCODE_API_KEY": "",
        }
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            self.assertTrue(pipeline._has_text_provider_configured())

    def test_xkiro_does_not_call_chat_completions_when_catalogue_has_no_free_model(self):
        values = {
            "XKIRO_API_KEY": "fake-xkiro-key",
            "XKIRO_FREE_MODELS": "paid-model",
        }
        catalogue = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"data": [{"id": "paid-model", "access_tier": "paid"}]},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.requests, "get", return_value=catalogue):
                with patch.object(pipeline.requests, "post") as post:
                    output = pipeline._generate_with_xkiro("prompt", "system")
        self.assertEqual(output, "")
        post.assert_not_called()

    def test_unconfigured_gemini_tries_xkiro_before_openrouter(self):
        values = {
            "ALLOW_GEMINI_API": "false",
            "GEMINI_API_KEY": "",
            "XKIRO_API_KEY": "fake-xkiro-key",
            "OPENROUTER_API_KEY": "fake-openrouter-key",
            "OPENCODE_API_KEY": "fake-opencode-key",
        }
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline, "_generate_with_manus_fallback", return_value=""):
                with patch.object(pipeline, "_generate_with_xkiro", return_value="xKiro text") as xkiro:
                    with patch.object(pipeline, "_generate_with_openrouter") as openrouter:
                        output = pipeline._generate_text("prompt", "system", "unused")
        self.assertEqual(output, "xKiro text")
        xkiro.assert_called_once()
        openrouter.assert_not_called()

    def test_text_provider_guard_recognizes_xkiro_key(self):
        for name in ("XKIRO_API_KEY", "EXPLABS_API_KEY"):
            with self.subTest(name=name), patch.dict("os.environ", {name: "dummy-test-key"}, clear=True):
                self.assertTrue(pipeline._has_text_provider_configured())


    def test_no_gemini_uses_freellmapi_after_all_configured_free_gateways(self):
        values = {
            "ALLOW_GEMINI_API": "false",
            "GEMINI_API_KEY": "",
            "FREELLMAPI_API_KEY": "test-sidecar-key",
            "FREELLMAPI_BASE_URL": "http://127.0.0.1:3001/v1",
            "FREELLMAPI_MODEL": "auto:smart",
        }
        free_success = SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {"choices": [{"message": {"content": "FreeLLMAPI source-grounded script"}}]},
            headers={"X-Routed-Via": "ovh/example-model"},
        )
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline, "_generate_with_manus_fallback", return_value=""):
                with patch.object(pipeline, "_generate_with_xkiro", return_value=""):
                    with patch.object(pipeline, "_generate_with_openrouter", return_value=""):
                        with patch.object(pipeline, "_generate_with_free_opencode", return_value=""):
                            with patch.object(pipeline.requests, "post", return_value=free_success) as post:
                                output = pipeline._generate_text("script prompt", "system", "unused")
        self.assertEqual(output, "FreeLLMAPI source-grounded script")
        self.assertEqual(post.call_args.args[0], "http://127.0.0.1:3001/v1/chat/completions")

    def test_no_gemini_can_use_contentstudio_ai_studio_after_free_routes(self):
        values = {
            "ALLOW_GEMINI_API": "false",
            "GEMINI_API_KEY": "",
            "CONTENTSTUDIO_API_KEY": "contentstudio-test-key",
            "CONTENTSTUDIO_AI_TEXT_ENABLED": "true",
            "CONTENTSTUDIO_AI_TEXT_MAX_WORDS": "2200",
        }
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline, "_generate_with_manus_fallback", return_value=""):
                with patch.object(pipeline, "_generate_with_xkiro", return_value=""):
                    with patch.object(pipeline, "_generate_with_openrouter", return_value=""):
                        with patch.object(pipeline, "_generate_with_free_opencode", return_value=""):
                            with patch.object(pipeline, "_generate_with_freellmapi", return_value=""):
                                with patch(
                                    "external_providers.generate_with_contentstudio_ai_text",
                                    return_value="ContentStudio long-form narration",
                                ) as contentstudio:
                                    output = pipeline._generate_text("script prompt", "system", "unused")
        self.assertEqual(output, "ContentStudio long-form narration")
        contentstudio.assert_called_once_with(
            "script prompt", "system", purpose="long-form script"
        )

    def test_opencode_stops_after_account_wide_free_quota_exhaustion(self):
        values = {
            "OPENCODE_API_KEY": "test-opencode-key",
            "OPENCODE_FALLBACK_MODELS": ",".join(sorted(pipeline.FREE_OPENCODE_MODEL_IDS)),
            "OPENCODE_MAX_FREE_MODEL_ATTEMPTS": "10",
        }
        failure = SimpleNamespace(returncode=1, stdout="", stderr="Free usage limit reached")
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.shutil, "which", return_value="/usr/bin/opencode"):
                with patch.object(pipeline.subprocess, "run", return_value=failure) as run:
                    self.assertEqual(pipeline._generate_with_free_opencode("prompt", "system"), "")
        self.assertEqual(run.call_count, 1)

    def test_opencode_model_specific_unavailability_tries_next_allowlisted_model(self):
        values = {
            "OPENCODE_API_KEY": "test-opencode-key",
            "OPENCODE_FALLBACK_MODELS": "opencode/deepseek-v4.1-flash-free,opencode/nemotron-3.5-lightning-free",
            "OPENCODE_MAX_FREE_MODEL_ATTEMPTS": "10",
        }
        unavailable = SimpleNamespace(returncode=1, stdout="", stderr="Model unavailable")
        success = SimpleNamespace(returncode=0, stdout="usable model output", stderr="")
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.shutil, "which", return_value="/usr/bin/opencode"):
                with patch.object(pipeline.subprocess, "run", side_effect=[unavailable, success]) as run:
                    self.assertEqual(
                        pipeline._generate_with_free_opencode("prompt", "system"),
                        "usable model output",
                    )
        self.assertEqual(run.call_count, 2)

    def test_provider_readiness_does_not_count_disabled_paid_fallback_credentials(self):
        values = {
            "GEMINI_API_KEY": "",
            "ALLOW_GEMINI_API": "false",
            "OPENROUTER_API_KEY": "",
            "XKIRO_API_KEY": "",
            "FREELLMAPI_API_KEY": "",
            "OPENCODE_API_KEY": "",
            "CONTENTSTUDIO_API_KEY": "contentstudio-key",
            "CONTENTSTUDIO_AI_TEXT_ENABLED": "false",
            "GROQ_API_KEY": "groq-key",
            "ALLOW_GROQ_API": "false",
            "GROQ_MAX_RUN_USD": "0.25",
            "CLAUDE_CODE_OAUTH_TOKEN": "claude-token",
            "ALLOW_CLAUDE_SUBSCRIPTION_FALLBACK": "false",
            "ANTHROPIC_API_KEY": "anthropic-key",
            "ALLOW_PAID_ANTHROPIC_FALLBACK": "false",
        }
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            with patch.object(pipeline.manus_pool.ManusPool, "is_configured", return_value=False):
                self.assertFalse(pipeline._has_text_provider_configured())

    def test_contentstudio_counts_only_when_ai_text_route_is_enabled(self):
        values = {
            "GEMINI_API_KEY": "",
            "ALLOW_GEMINI_API": "false",
            "OPENROUTER_API_KEY": "",
            "XKIRO_API_KEY": "",
            "FREELLMAPI_API_KEY": "",
            "OPENCODE_API_KEY": "",
            "CONTENTSTUDIO_API_KEY": "contentstudio-key",
            "CONTENTSTUDIO_AI_TEXT_ENABLED": "true",
            "GROQ_API_KEY": "",
            "ALLOW_GROQ_API": "false",
        }
        with patch.object(pipeline, "env", side_effect=lambda name, default=None: values.get(name, default)):
            self.assertTrue(pipeline._has_text_provider_configured())


class ChannelNicheAndRetentionPromptTests(unittest.TestCase):
    def test_astrotobby_queries_stay_on_entertainment_without_kenya_or_geopolitics(self):
        blobs = []
        blobs.extend(pipeline.CHANNELS["astrotobby"]["queries"])
        blobs.extend(pipeline.CHANNEL_GDELT_QUERIES["astrotobby"])
        blobs.extend(url for _name, url in pipeline.CHANNEL_FEEDS["astrotobby"])
        joined = " ".join(blobs).casefold()
        for banned in ("kenya", "kenyan", "nairobi", "world or politics", "geopolit"):
            self.assertNotIn(banned, joined)
        self.assertNotRegex(joined, r"\bnfl\b")
        self.assertNotRegex(joined, r"\bnba\b")
        self.assertTrue(pipeline._is_astrotobby_niche_story({
            "title": "Zendaya confirms new film as box office race heats up",
            "publisher": "Variety",
        }))
        self.assertFalse(pipeline._is_astrotobby_niche_story({
            "title": "NATO leaders debate a new ceasefire after overnight airstrikes",
            "publisher": "BBC",
        }))
        self.assertFalse(pipeline._channel_story_allowed(
            "astrotobby",
            {"title": "OpenAI releases a new ChatGPT model for developers", "publisher": "The Verge"},
        ))

    def test_digital_nomad_queries_cover_tools_agents_automation_and_digital_business(self):
        joined = " ".join(
            list(pipeline.CHANNELS["digital_nomad"]["queries"])
            + list(pipeline.CHANNEL_GDELT_QUERIES["digital_nomad"])
        ).casefold()
        for required in ("ai tool", "ai agent", "automation", "developer", "digital business"):
            self.assertIn(required, joined)
        publishers = {name for name, _url in pipeline.CHANNEL_FEEDS["digital_nomad"]}
        self.assertIn("TechCrunch", publishers)
        self.assertIn("Engadget", publishers)

    def test_digital_nomad_skips_consecutive_cybersecurity_breach_stories(self):
        previous = ["Major ransomware data breach hits a hospital network"]
        cyber = {"title": "Hackers exploit a zero-day in a popular VPN", "summary": "cybersecurity incident"}
        tools = {"title": "New AI agent automates a developer workflow", "summary": "AI tools"}
        self.assertFalse(pipeline._channel_story_allowed("digital_nomad", cyber, previous))
        self.assertTrue(pipeline._channel_story_allowed("digital_nomad", tools, previous))
        self.assertTrue(pipeline._channel_story_allowed("digital_nomad", cyber, ["A laptop chip breakthrough"]))

    def test_what_happens_when_titles_are_not_repeated_back_to_back(self):
        previous = ["What Happens When an AI Agent Gets Access to Email"]
        rewritten = pipeline.rewrite_repeated_what_happens_when_title(
            "What Happens When ChatGPT Controls a Real Inbox",
            previous,
        )
        self.assertFalse(pipeline.title_uses_what_happens_when(rewritten))
        kept = pipeline.rewrite_repeated_what_happens_when_title(
            "What Happens When ChatGPT Controls a Real Inbox",
            ["Inside a verified coding agent"],
        )
        self.assertTrue(pipeline.title_uses_what_happens_when(kept))

    def test_package_contract_rejects_hashtags(self):
        raw = json.dumps(_valid_package_payload(title="Verified story #AI"))
        issues = pipeline.package_candidate_contract_issues(raw)
        self.assertIn("hashtags are forbidden", issues)
        self.assertFalse(pipeline.valid_package_candidate(raw))

    def test_create_package_prompt_requires_retention_hooks_and_zero_hashtags(self):
        captured = {}
        narration = " ".join(["verified"] * 1200) + "."
        response = json.dumps({
            "title": "Verified technology story",
            "description": "A sourced long-form report.",
            "tags": ["technology", "news", "analysis"],
            "narration": narration,
        })
        source = {
            "publisher": "Example Publisher",
            "published_at": "2026-11-19T00:00:00Z",
            "title": "Primary report about the event",
            "url": "https://news.example/report",
            "article_text": "The verified report describes the event, the people involved and the documented timeline. " * 20,
            "summary": "A corroborating summary.",
        }

        def fake_generate(prompt, *_args, **_kwargs):
            captured["prompt"] = prompt
            return response

        review = {
            "hook": 8.5, "story_arc": 8.5, "retention": 8.5, "pacing": 8.5,
            "specificity": 8.5, "payoff": 8.5, "clarity": 8.5, "overall": 8.5,
            "weaknesses": [],
        }
        with (
            patch.object(pipeline.manus_pool.ManusPool, "is_configured", return_value=False),
            patch.object(pipeline, "_has_text_provider_configured", return_value=True),
            patch.object(pipeline, "_generate_text", side_effect=fake_generate),
            patch.object(pipeline, "review_narrative_engagement", return_value=review),
            patch.object(pipeline, "repair_narration_integrity", side_effect=lambda narration, *_args, **_kwargs: narration),
        ):
            pipeline.create_package(
                "digital_nomad",
                {"title": "Verified lead story", "url": "https://news.example/lead"},
                [source],
                previous_titles=["What Happens When an AI Agent Gets Access to Email"],
            )
        prompt = captured["prompt"]
        self.assertIn("15-second curiosity loop", prompt)
        self.assertIn("90 seconds", prompt)
        self.assertIn("zero hashtags", prompt)
        self.assertIn("What Happens When", prompt)
        self.assertIn("AI tools, AI agents, automation workflows", prompt)


if __name__ == "__main__":
    unittest.main()
