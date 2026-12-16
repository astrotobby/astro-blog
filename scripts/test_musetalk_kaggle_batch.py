"""Unit tests for the private Kaggle MuseTalk batch runner."""
from __future__ import annotations

import contextlib
import json
import io
import os
import subprocess
import tempfile
import unittest

import requests
import sys
from pathlib import Path
from unittest.mock import Mock, patch
from types import SimpleNamespace

import musetalk_kaggle_batch as batch
import musetalk_preview_envelope as envelope


class MuseTalkKaggleBatchTests(unittest.TestCase):
    def test_missing_kaggle_token_fails_closed_before_remote_calls(self):
        with patch.dict(os.environ, {}, clear=True):
            with patch.object(batch, "_run") as kaggle_call:
                with self.assertRaisesRegex(RuntimeError, "requires at least one configured Kaggle token/account pair") as raised:
                    batch.generate_batch([])
                self.assertIn("KAGGLE_API_TOKEN", str(raised.exception))
                kaggle_call.assert_not_called()

    def test_kaggle_credential_guard_accepts_legacy_username_key_pair(self):
        with patch.dict(
            os.environ,
            {"KAGGLE_USERNAME": "tobbygee", "KAGGLE_KEY": "legacy-key"},
            clear=True,
        ):
            self.assertTrue(batch._has_kaggle_cli_credentials())

    def test_kaggle_credential_guard_rejects_unpaired_legacy_key(self):
        with patch.dict(os.environ, {"KAGGLE_KEY": "legacy-key"}, clear=True):
            self.assertFalse(batch._has_kaggle_cli_credentials())

    def test_kaggle_credential_guard_accepts_modern_access_token(self):
        with patch.dict(os.environ, {"KAGGLE_API_TOKEN": "access-token"}, clear=True):
            self.assertTrue(batch._has_kaggle_cli_credentials())

    def test_blog_to_video_workflow_passes_kaggle_secret_to_render_pipeline(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github"
            / "workflows"
            / "blog-to-video.yml"
        ).read_text(encoding="utf-8")
        lines = workflow.splitlines()
        step_start = next(
            index for index, line in enumerate(lines)
            if line.strip() == "- name: Run pipeline"
        )
        step_end = next(
            (
                index for index in range(step_start + 1, len(lines))
                if lines[index].startswith("      - name:")
            ),
            len(lines),
        )
        run_step = "\\n".join(lines[step_start:step_end])
        self.assertIn(
            "KAGGLE_API_TOKEN: ${{ secrets.KAGGLE_API_TOKEN }}",
            run_step,
        )

    def test_credential_profiles_pair_tokens_with_their_account_usernames(self):
        values = {
            "KAGGLE_API_TOKEN": "token-primary",
            "KAGGLE_USERNAME": "primary-user",
            "KAGGLE_API_TOKEN_2": "token-two",
            "KAGGLE_USERNAME_2": "second-user",
            "KAGGLE_API_TOKEN_3": "token-three",
            # A numbered token without its matching username must not be selected.
        }
        with patch.dict(os.environ, values, clear=True):
            profiles = batch._credential_profiles()
        self.assertEqual(
            [(p["slot"], p["token"], p["username"]) for p in profiles],
            [(1, "token-primary", "primary-user"), (2, "token-two", "second-user")],
        )

    def test_credential_pool_supports_all_twelve_matched_profiles(self):
        values = {}
        for slot in range(1, 13):
            token_name = "KAGGLE_API_TOKEN" if slot == 1 else f"KAGGLE_API_TOKEN_{slot}"
            username_name = "KAGGLE_USERNAME" if slot == 1 else f"KAGGLE_USERNAME_{slot}"
            values[token_name] = f"token-{slot}"
            values[username_name] = f"user-{slot}"
        with patch.dict(os.environ, values, clear=True):
            profiles = batch._credential_profiles()
            ordered = batch._ordered_credential_profiles(profiles)
        self.assertEqual([p["slot"] for p in profiles], list(range(1, 13)))
        self.assertEqual([p["slot"] for p in ordered], [*range(2, 13), 1])

    def test_kaggle_active_batch_gpu_session_limit_is_retryable(self):
        self.assertTrue(batch._is_credential_or_capacity_failure(
            RuntimeError(
                "Kaggle rejected this MuseTalk submission because the account already "
                "has the maximum of two batch GPU sessions active."
            )
        ))

    def test_unresolved_primary_account_identity_is_retryable(self):
        self.assertTrue(batch._is_credential_or_capacity_failure(
            RuntimeError("Kaggle authenticated, but the CLI did not expose the account username.")
        ))
        self.assertTrue(batch._is_credential_or_capacity_failure(
            RuntimeError("Kaggle CLI could not read its authenticated account configuration.")
        ))

    def test_credential_order_is_fixed_and_independent_of_workflow_run_number(self):
        slots = [1, 6, 3, 5, 2, 4, 12, 8, 10, 7, 11, 9]
        profiles = [
            {"slot": slot, "token": f"token-{slot}", "username": f"user-{slot}"}
            for slot in slots
        ]
        for run_number in ("1", "2", "206", "999"):
            ordered = batch._ordered_credential_profiles(
                profiles, run_number, preferred_username=""
            )
            self.assertEqual([item["slot"] for item in ordered], [*range(2, 13), 1])

        sparse = batch._ordered_credential_profiles(
            [{"slot": 1}, {"slot": 4}, {"slot": 2}, {"slot": 6}],
            preferred_username="",
        )
        self.assertEqual([item["slot"] for item in sparse], [2, 4, 6, 1])

    def test_verified_preferred_username_is_attempted_first_case_insensitively(self):
        profiles = [
            {"slot": 2, "token": "token-two", "username": "other-two"},
            {"slot": 8, "token": "token-eight", "username": "AstroTobby"},
            {"slot": 4, "token": "token-four", "username": "other-four"},
            {"slot": 1, "token": "token-primary", "username": "primary"},
        ]
        with patch.dict(os.environ, {"KAGGLE_PREFERRED_USERNAME": "astrotobby"}, clear=True):
            ordered = batch._ordered_credential_profiles(profiles)
        self.assertEqual([item["slot"] for item in ordered], [8, 2, 4, 1])

    def test_cleanup_stale_kernels_deletes_only_pipeline_queued_or_failed(self):
        listing = (
            "ref,title,author,lastRunTime,totalVotes\n"
            "astrotobby/musetalk-batch-stale,musetalk-batch-stale,AstroTobby,2026-12-07,0\n"
            "astrotobby/musetalk-preview-failed,musetalk-preview-failed,AstroTobby,2026-12-07,0\n"
            "astrotobby/musetalk-batch-done,musetalk-batch-done,AstroTobby,2026-12-07,0\n"
            "astrotobby/unrelated-notebook,unrelated-notebook,AstroTobby,2026-12-07,0\n"
            ",[Private Notebook],,2010-04-01 00:00:00,0\n"
        )
        responses = {
            ("kernels", "status", "astrotobby/musetalk-batch-stale"): "KernelWorkerStatus.QUEUED",
            ("kernels", "status", "astrotobby/musetalk-preview-failed"): "KernelWorkerStatus.ERROR",
            ("kernels", "status", "astrotobby/musetalk-batch-done"): "KernelWorkerStatus.COMPLETE",
        }

        def fake_run(args, **kwargs):
            if args[:3] == ["kernels", "list", "--mine"]:
                return SimpleNamespace(returncode=0, stdout=listing, stderr="")
            key = (args[0], args[1], args[2])
            if key[0] == "kernels" and key[1] == "status":
                return SimpleNamespace(
                    returncode=0,
                    stdout=responses[tuple(args[0:3])],
                    stderr="",
                )
            if key[0] == "kernels" and key[1] == "delete":
                return SimpleNamespace(returncode=0, stdout="deleted", stderr="")
            raise AssertionError(f"unexpected Kaggle call: {args}")

        with patch.object(batch, "_run", side_effect=fake_run) as command, patch.object(
            batch.time, "sleep"
        ):
            batch._cleanup_stale_kernels("astrotobby")

        calls = [call.args[0] for call in command.call_args_list]
        deleted = [args[3] for args in calls if args[:3] == ["kernels", "delete", "-y"]]
        self.assertEqual(
            deleted,
            [
                "astrotobby/musetalk-batch-stale",
                "astrotobby/musetalk-preview-failed",
            ],
        )

    def test_cleanup_stale_kernels_ignores_listing_failure(self):
        with patch.object(
            batch,
            "_run",
            return_value=SimpleNamespace(returncode=1, stdout="", stderr="denied"),
        ) as command:
            batch._cleanup_stale_kernels("astrotobby")
        command.assert_called_once()

    def test_queued_kernel_stall_fails_over_to_next_account(self):
        def fake_run(args, **kwargs):
            return SimpleNamespace(
                returncode=0,
                stdout='owner/kernel has status "KernelWorkerStatus.QUEUED"',
                stderr="",
            )

        with (
            patch.object(batch, "_run", side_effect=fake_run),
            patch.object(batch, "STATUS_INTERVAL", 1),
            patch.object(batch, "QUEUED_STALL_TIMEOUT", 2),
            patch.object(batch.time, "sleep"),
            patch.object(batch.time, "monotonic", side_effect=[0, 10, 20, 30]),
            self.assertRaisesRegex(TimeoutError, "stayed queued"),
        ):
            batch._wait_for_kernel("astrotobby/musetalk-batch-stalled")

    def test_normal_gpu_queue_wait_is_allowed_before_failover(self):
        # The last successful free Kaggle GPU preview was QUEUED for about one
        # hour before RUNNING, so the stall guard must not fire early.
        self.assertGreaterEqual(batch.QUEUED_STALL_TIMEOUT, 60 * 60)

    def test_phone_verification_requirement_is_retryable_for_next_account(self):
        self.assertTrue(batch._is_credential_or_capacity_failure(
            RuntimeError("Phone verification is required before using Kaggle GPU accelerators.")
        ))
        self.assertTrue(batch._is_credential_or_capacity_failure(
            RuntimeError("Please verify your phone number to enable GPU access.")
        ))


    def test_kaggle_cli_authentication_required_message_is_retryable(self):
        self.assertTrue(batch._is_credential_or_capacity_failure(
            RuntimeError(
                "Kaggle command failed (exit 1): kaggle datasets create — "
                "Authentication required to call the Kaggle API."
            )
        ))
        self.assertTrue(batch._is_credential_or_capacity_failure(
            RuntimeError("Kaggle authentication required.")
        ))

    def test_auth_error_remains_retryable_when_cli_guidance_exceeds_diagnostic_tail(self):
        guidance = "Kaggle login help and account setup instructions. " * 80
        response = (
            "Authentication required to call the Kaggle API.\\n"
            + guidance
        )
        failed = SimpleNamespace(returncode=1, stdout="", stderr=response)
        with (
            patch.object(batch.subprocess, "run", return_value=failed),
            patch("builtins.print"),
        ):
            with self.assertRaises(RuntimeError) as raised:
                batch._run(["datasets", "create", "-p", "/tmp/private-input"])
        self.assertIn(
            "Authentication required to call the Kaggle API",
            str(raised.exception),
        )
        self.assertTrue(batch._is_credential_or_capacity_failure(raised.exception))

    def test_batch_retries_legacy_username_key_when_api_token_auth_is_rejected(self):
        seen = []

        def attempt(tasks, output_dir=None):
            seen.append((
                os.environ.get("KAGGLE_API_TOKEN"),
                os.environ.get("KAGGLE_USERNAME"),
                os.environ.get("KAGGLE_KEY"),
            ))
            if os.environ.get("KAGGLE_API_TOKEN"):
                raise RuntimeError(
                    "Kaggle command failed (exit 1): kaggle datasets create — "
                    "Authentication required to call the Kaggle API."
                )
            self.assertEqual(os.environ.get("KAGGLE_USERNAME"), "tobbygee")
            self.assertEqual(os.environ.get("KAGGLE_KEY"), "legacy-key")
            return {"look": Path("/tmp/musetalk-output.mp4")}

        with (
            patch.dict(os.environ, {
                "KAGGLE_API_TOKEN_2": "legacy-key",
                "KAGGLE_USERNAME_2": "tobbygee",
                "KAGGLE_PREFERRED_USERNAME": "tobbygee",
            }, clear=True),
            patch.object(batch, "_generate_batch_once", side_effect=attempt) as mocked,
            patch("builtins.print"),
        ):
            result = batch.generate_batch([{"id": "look"}])

        self.assertEqual(result["look"], Path("/tmp/musetalk-output.mp4"))
        self.assertEqual(mocked.call_count, 2)
        self.assertEqual(seen, [
            ("legacy-key", "tobbygee", None),
            (None, "tobbygee", "legacy-key"),
        ])

    def test_batch_rotates_to_next_profile_when_both_auth_formats_are_rejected(self):
        seen = []

        def attempt(tasks, output_dir=None):
            token = os.environ.get("KAGGLE_API_TOKEN")
            username = os.environ.get("KAGGLE_USERNAME")
            key = os.environ.get("KAGGLE_KEY")
            seen.append((token, username, key))
            if token == "token-two" or key == "token-two":
                raise RuntimeError(
                    "Kaggle command failed (exit 1): kaggle datasets create — "
                    "Authentication required to call the Kaggle API."
                )
            return {"look": Path("/tmp/musetalk-output.mp4")}

        with (
            patch.dict(os.environ, {
                "KAGGLE_API_TOKEN_2": "token-two",
                "KAGGLE_USERNAME_2": "second-user",
                "KAGGLE_API_TOKEN_3": "token-three",
                "KAGGLE_USERNAME_3": "third-user",
                "KAGGLE_PREFERRED_USERNAME": "",
            }, clear=True),
            patch.object(batch, "_generate_batch_once", side_effect=attempt) as mocked,
            patch("builtins.print"),
        ):
            result = batch.generate_batch([{"id": "look"}])

        self.assertEqual(result["look"], Path("/tmp/musetalk-output.mp4"))
        self.assertEqual(mocked.call_count, 3)
        self.assertEqual(seen, [
            ("token-two", "second-user", None),
            (None, "second-user", "token-two"),
            ("token-three", "third-user", None),
        ])

    def test_batch_retries_next_kaggle_profile_after_rate_limit(self):
        seen = []

        def attempt(tasks, output_dir=None):
            seen.append((os.environ.get("KAGGLE_API_TOKEN"), os.environ.get("KAGGLE_USERNAME")))
            if os.environ.get("KAGGLE_API_TOKEN") == "token-two":
                raise RuntimeError("429 Too Many Requests; account rate limit")
            return {"look": Path("/tmp/musetalk-output.mp4")}

        original_token = os.environ.get("KAGGLE_API_TOKEN")
        original_username = os.environ.get("KAGGLE_USERNAME")
        original_key = os.environ.get("KAGGLE_KEY")
        values = {
            "GITHUB_RUN_NUMBER": "1",
            "KAGGLE_KEY": "legacy-key-before",
            "KAGGLE_API_TOKEN": "token-primary",
            "KAGGLE_USERNAME": "primary-user",
            "KAGGLE_API_TOKEN_2": "token-two",
            "KAGGLE_USERNAME_2": "second-user",
            "KAGGLE_API_TOKEN_3": "token-three",
            "KAGGLE_USERNAME_3": "third-user",
        }
        with (
            patch.dict(os.environ, values, clear=True),
            patch.object(batch, "_generate_batch_once", side_effect=attempt),
            patch("builtins.print"),
        ):
            result = batch.generate_batch([{"id": "look"}])
        self.assertEqual(result["look"], Path("/tmp/musetalk-output.mp4"))
        self.assertEqual(seen, [
            ("token-two", "second-user"),
            ("token-three", "third-user"),
        ])
        self.assertEqual(os.environ.get("KAGGLE_API_TOKEN"), original_token)
        self.assertEqual(os.environ.get("KAGGLE_USERNAME"), original_username)
        self.assertEqual(os.environ.get("KAGGLE_KEY"), original_key)

    def test_batch_fails_over_through_all_twelve_profiles_in_fixed_order(self):
        seen = []

        def attempt(tasks, output_dir=None):
            token = os.environ.get("KAGGLE_API_TOKEN")
            username = os.environ.get("KAGGLE_USERNAME")
            seen.append((token, username))
            if token != "token-primary":
                raise RuntimeError("Kaggle weekly GPU quota exhausted")
            return {"look": Path("/tmp/musetalk-output.mp4")}

        values = {}
        for slot in range(1, 13):
            token_name = "KAGGLE_API_TOKEN" if slot == 1 else f"KAGGLE_API_TOKEN_{slot}"
            username_name = "KAGGLE_USERNAME" if slot == 1 else f"KAGGLE_USERNAME_{slot}"
            values[token_name] = "token-primary" if slot == 1 else f"token-{slot}"
            values[username_name] = "primary-user" if slot == 1 else f"user-{slot}"

        with (
            patch.dict(os.environ, values, clear=True),
            patch.object(batch, "_generate_batch_once", side_effect=attempt),
            patch("builtins.print"),
        ):
            result = batch.generate_batch([{"id": "look"}])

        self.assertEqual(result["look"], Path("/tmp/musetalk-output.mp4"))
        self.assertEqual(
            seen,
            [(f"token-{slot}", f"user-{slot}") for slot in range(2, 13)]
            + [("token-primary", "primary-user")],
        )

    def test_all_retryable_profile_failures_are_reported_as_pool_exhaustion(self):
        values = {
            "KAGGLE_API_TOKEN_2": "token-two",
            "KAGGLE_USERNAME_2": "second-user",
            "KAGGLE_API_TOKEN_3": "token-three",
            "KAGGLE_USERNAME_3": "third-user",
        }
        with (
            patch.dict(os.environ, values, clear=True),
            patch.object(
                batch,
                "_generate_batch_once",
                side_effect=RuntimeError("Maximum weekly GPU quota reached"),
            ) as attempt,
            patch("builtins.print"),
        ):
            with self.assertRaisesRegex(
                RuntimeError, "All configured Kaggle credential slots failed"
            ) as raised:
                batch.generate_batch([{"id": "look"}])

        self.assertEqual(attempt.call_count, 2)
        self.assertIn("slot 2", str(raised.exception))
        self.assertIn("slot 3", str(raised.exception))
        self.assertIn("Maximum weekly GPU quota reached", str(raised.exception))

    def test_non_retryable_render_error_does_not_rotate_credentials(self):
        with (
            patch.dict(os.environ, {
                "KAGGLE_API_TOKEN": "token-primary",
                "KAGGLE_USERNAME": "primary-user",
                "KAGGLE_API_TOKEN_2": "token-two",
                "KAGGLE_USERNAME_2": "second-user",
            }, clear=True),
            patch.object(batch, "_generate_batch_once", side_effect=RuntimeError("invalid local input file")) as attempt,
            patch("builtins.print"),
        ):
            with self.assertRaisesRegex(RuntimeError, "invalid local input file"):
                batch.generate_batch([{"id": "look"}])
        attempt.assert_called_once()

    def test_kaggle_token_values_are_redacted_from_errors(self):
        with patch.dict(os.environ, {
            "KAGGLE_API_TOKEN": "token-primary",
            "KAGGLE_API_TOKEN_2": "token-two",
        }, clear=True):
            previous = batch._REDACTION_TOKENS
            try:
                batch._REDACTION_TOKENS = ("token-primary", "token-two")
                safe = batch._redact_kaggle_secrets("failed with token-primary and token-two")
            finally:
                batch._REDACTION_TOKENS = previous
        self.assertEqual(safe, "failed with [REDACTED] and [REDACTED]")

    def test_kaggle_kernel_title_must_resolve_to_submitted_id_slug(self):
        kernel_id = "astrotobby/musetalk-batch-abcdef1234"
        self.assertEqual(
            batch._validate_kernel_title_slug(kernel_id, "musetalk-batch-abcdef1234"),
            "musetalk-batch-abcdef1234",
        )
        with self.assertRaisesRegex(ValueError, "does not resolve to the kernel id slug"):
            batch._validate_kernel_title_slug(
                kernel_id,
                "Private MuseTalk batch abcdef1234",
            )

    def test_kaggle_gpu_session_limit_is_detected_even_when_cli_exits_zero(self):
        rejected = SimpleNamespace(
            returncode=0,
            stdout="Kernel push error: Maximum batch GPU session count of 2 reached.",
            stderr="",
        )
        with patch.object(batch, "_run", return_value=rejected) as command:
            with self.assertRaisesRegex(
                RuntimeError,
                "already has the maximum of two batch GPU sessions active",
            ):
                batch._push_kernel(Path("/tmp/kernel"), "astrotobby/musetalk-batch-abc123")
        command.assert_called_once()
        self.assertFalse(any(
            call.args and call.args[0][:2] == ["kernels", "status"]
            for call in command.call_args_list
        ))

    def test_kernel_push_requires_success_confirmation_not_only_exit_zero(self):
        ambiguous = SimpleNamespace(
            returncode=0,
            stdout="Kernel submitted; waiting",
            stderr="",
        )
        with patch.object(batch, "_run", return_value=ambiguous):
            with self.assertRaisesRegex(RuntimeError, "without confirming"):
                batch._push_kernel(Path("/tmp/kernel"), "astrotobby/musetalk-batch-abc123")

    def test_successful_kernel_push_requires_and_accepts_cli_acknowledgement(self):
        accepted = SimpleNamespace(
            returncode=0,
            stdout="Kernel version 1 successfully pushed. Please check progress.",
            stderr="",
        )
        with patch.object(batch, "_run", return_value=accepted) as command, patch("builtins.print"):
            batch._push_kernel(Path("/tmp/kernel"), "astrotobby/musetalk-batch-abc123")
        command.assert_called_once()

    def test_preview_workflow_uses_push_guard_and_omits_unsupported_bbox_control(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github" / "workflows" / "musetalk-kaggle-preview.yml"
        )
        source = workflow.read_text(encoding="utf-8")
        self.assertIn("batch._push_kernel", source)
        self.assertNotIn("bbox_shift", source)
        self.assertIn("AI video is currently leading the AI revolution.", source)
        self.assertNotIn("Welcome back. Create, learn, and grow together.", source)

    def test_retrieval_workflow_uploads_only_encrypted_preview_material(self):
        workflow = (
            Path(__file__).resolve().parents[1]
            / ".github" / "workflows" / "musetalk-retrieve-output.yml"
        )
        source = workflow.read_text(encoding="utf-8")
        self.assertIn("recipient_public_key", source)
        self.assertIn("musetalk_preview_envelope.py seal", source)
        self.assertIn("python -m pip install --upgrade pip kaggle six", source)
        self.assertRegex(source, r"(?m)^\s+path:\s*output/encrypted/\s*$")
        self.assertNotRegex(source, r"(?m)^\s+path:\s*output/\s*$")
        self.assertIn("retention-days: 1", source)
        self.assertIn('rm -f "${files[0]}"', source)

    def test_preview_envelope_round_trips_and_rejects_tampering(self):
        try:
            subprocess.run(
                ["openssl", "version"], check=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except (FileNotFoundError, subprocess.CalledProcessError):
            self.skipTest("OpenSSL is not available")

        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            private_key = root / "private.pem"
            public_key = root / "public.pem"
            source = root / "preview.mp4"
            payload = b"short synthetic preview test payload" * 100
            source.write_bytes(payload)
            subprocess.run(
                ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt",
                 "rsa_keygen_bits:2048", "-out", str(private_key)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            subprocess.run(
                ["openssl", "pkey", "-in", str(private_key), "-pubout",
                 "-out", str(public_key)],
                check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            encrypted, mac_file, wrapped_key = envelope.seal(
                source, public_key, root / "sealed"
            )
            self.assertNotEqual(encrypted.read_bytes(), payload)
            restored = envelope.unseal(
                encrypted, mac_file, wrapped_key, private_key, root / "restored.mp4"
            )
            self.assertEqual(restored.read_bytes(), payload)

            altered = bytearray(encrypted.read_bytes())
            altered[0] ^= 1
            encrypted.write_bytes(altered)
            tampered_output = root / "tampered.mp4"
            with self.assertRaisesRegex(RuntimeError, "authentication failed"):
                envelope.unseal(
                    encrypted, mac_file, wrapped_key, private_key, tampered_output
                )
            self.assertFalse(tampered_output.exists())

    def test_explicit_username_avoids_kaggle_config_lookup(self):
        with patch.dict(os.environ, {"KAGGLE_USERNAME": "AstroTobby"}, clear=True):
            with patch.object(batch.subprocess, "run") as command:
                self.assertEqual(batch._username(), "astrotobby")
                command.assert_not_called()

    def test_config_lookup_extracts_username_without_printing_config(self):
        private_config = (
            "username: astrotobby\n"
            "key: DO_NOT_PRINT_THIS_VALUE\n"
            "access_token: DO_NOT_PRINT_THIS_VALUE_TOO\n"
        )
        completed = SimpleNamespace(returncode=0, stdout=private_config, stderr="")
        captured = io.StringIO()
        with patch.dict(os.environ, {"KAGGLE_USERNAME": ""}, clear=True):
            with patch.object(batch.subprocess, "run", return_value=completed) as command:
                with contextlib.redirect_stdout(captured), contextlib.redirect_stderr(captured):
                    self.assertEqual(batch._username(), "astrotobby")
        command.assert_called_once()
        self.assertNotIn("DO_NOT_PRINT_THIS_VALUE", captured.getvalue())

    def test_dataset_readiness_retries_transient_403_after_successful_upload(self):
        denied = SimpleNamespace(returncode=1, stdout="", stderr="403 Forbidden. You don't have access to this resource.")
        visible = SimpleNamespace(returncode=0, stdout="presenter_0.mp4 narration_0.wav musetalk_manifest.json", stderr="")
        with patch.object(batch, "_run", side_effect=[denied, visible]) as command:
            with patch.object(batch.time, "sleep") as sleep:
                batch._wait_for_dataset("astrotobby/musetalk-input-test", {"presenter_0.mp4", "narration_0.wav", "musetalk_manifest.json"})
        self.assertEqual(command.call_count, 2)
        sleep.assert_called_once_with(10)

    def test_dataset_readiness_403_times_out_after_bounded_retries(self):
        denied = SimpleNamespace(returncode=1, stdout="", stderr="403 Forbidden. You don't have access to this resource.")
        with patch.object(batch, "_run", return_value=denied) as command:
            with patch.object(batch.time, "sleep"):
                with self.assertRaisesRegex(TimeoutError, "within five minutes"):
                    batch._wait_for_dataset("astrotobby/musetalk-input-test", {"presenter_0.mp4"})
        self.assertEqual(command.call_count, 30)

    def test_kernel_status_429_hands_off_to_private_relay_without_two_hour_wait(self):
        rate_limited = SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="429 Too Many Requests",
        )
        with patch.object(batch, "_run", return_value=rate_limited) as command:
            with patch.object(batch.time, "sleep") as sleep:
                completed = batch._wait_for_kernel(
                    "astrotobby/musetalk-batch-rate-limited",
                    relay_available=True,
                )
        command.assert_called_once()
        self.assertFalse(completed)
        sleep.assert_not_called()

    def test_kernel_status_429_without_relay_keeps_polling_until_complete(self):
        rate_limited = SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="429 Too Many Requests",
        )
        complete = SimpleNamespace(
            returncode=0,
            stdout="Kernel state: COMPLETE",
            stderr="",
        )
        with patch.object(batch, "_run", side_effect=[rate_limited, complete]) as command:
            with patch.object(batch.time, "sleep") as sleep:
                with patch.object(batch, "KAGGLE_TIMEOUT", 120):
                    completed = batch._wait_for_kernel(
                        "astrotobby/musetalk-batch-no-relay",
                        relay_available=False,
                    )
        self.assertTrue(completed)
        self.assertEqual(command.call_count, 2)
        sleep.assert_called_once_with(batch.STATUS_INTERVAL)

    def test_private_kernel_status_permission_uses_signed_relay(self):
        denied = SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="Cannot access private kernel. Permission 'kernels.get' was denied.",
        )
        with patch.object(batch, "_run", return_value=denied) as command:
            with patch("builtins.print") as output:
                batch._wait_for_kernel(
                    "astrotobby/musetalk-batch-private",
                    relay_available=True,
                )
        command.assert_called_once()
        self.assertTrue(any(
            "output relay as the completion signal" in str(call)
            for call in output.call_args_list
        ))

    def test_private_kernel_status_permission_uses_session_output_without_relay(self):
        denied = SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="Cannot access private kernel. Permission 'kernels.get' was denied.",
        )
        with patch.object(batch, "_run", return_value=denied) as command:
            with patch("builtins.print") as output:
                completed = batch._wait_for_kernel(
                    "astrotobby/musetalk-batch-private",
                    relay_available=False,
                )
        command.assert_called_once()
        self.assertFalse(completed)
        self.assertTrue(any(
            "Polling the exact private notebook session outputs" in str(call)
            for call in output.call_args_list
        ))

    def test_kernel_status_404_uses_output_relay_instead_of_failing(self):
        unavailable = SimpleNamespace(
            returncode=1,
            stdout="",
            stderr="404 Client Error: Not Found for url: GetKernelSessionStatus",
        )
        with patch.object(batch, "_run", return_value=unavailable) as command:
            with patch("builtins.print") as output:
                completed = batch._wait_for_kernel(
                    "astrotobby/musetalk-batch-private",
                    relay_available=True,
                )
        command.assert_called_once()
        self.assertFalse(completed)
        self.assertTrue(any(
            "output relay as the completion signal" in str(call)
            for call in output.call_args_list
        ))

    def test_session_output_polling_retries_until_validated_mp4_arrives(self):
        calls = []

        def fake_download(kernel_id, filename, destination, *, session_only=False):
            calls.append((kernel_id, filename, session_only))
            if len(calls) == 1:
                raise FileNotFoundError("output is not available yet")
            Path(destination).write_bytes(b"x" * 120_000)

        fake_helper = SimpleNamespace(download_output=fake_download)
        with tempfile.TemporaryDirectory() as folder:
            target_dir = Path(folder)
            with (
                patch.dict(sys.modules, {"kaggle_mcp_download_output": fake_helper}),
                patch.object(batch, "_probe", return_value={"fps": 25.0}),
                patch.object(batch.time, "sleep"),
                patch("builtins.print"),
            ):
                batch._wait_for_session_outputs(
                    "astrotobby/musetalk-batch-private",
                    {"musetalk_preview_0.mp4"},
                    target_dir,
                    timeout=120,
                )
            self.assertTrue((target_dir / "musetalk_preview_0.mp4").is_file())
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(call[2] is True for call in calls))

    def test_session_output_polling_fails_closed_on_auth_error(self):
        def denied_download(kernel_id, filename, destination, *, session_only=False):
            raise RuntimeError("Kaggle MCP authorization denied list session output")

        fake_helper = SimpleNamespace(download_output=denied_download)
        with tempfile.TemporaryDirectory() as folder:
            with (
                patch.dict(sys.modules, {"kaggle_mcp_download_output": fake_helper}),
                patch.object(batch.time, "sleep") as sleep,
            ):
                with self.assertRaisesRegex(RuntimeError, "could not retrieve the private MuseTalk session output"):
                    batch._wait_for_session_outputs(
                        "astrotobby/musetalk-batch-private",
                        {"musetalk_preview_0.mp4"},
                        Path(folder),
                        timeout=120,
                    )
        sleep.assert_not_called()

    def test_mcp_http_404_falls_back_to_official_kaggle_cli_output(self):
        error = requests.HTTPError("404 Client Error: Not Found for url: https://www.kaggle.com/mcp")
        error.response = SimpleNamespace(status_code=404)
        fake_helper = SimpleNamespace(download_output=Mock(side_effect=error))

        def fake_kaggle_run(args, **kwargs):
            self.assertEqual(args[:3], ["kernels", "output", "astrotobby/musetalk-batch-private"])
            self.assertIn("--file-pattern", args)
            (Path(args[args.index("--path") + 1]) / "musetalk_preview_0.mp4").write_bytes(b"x" * 120_000)
            return SimpleNamespace(returncode=0, stdout="downloaded outputs", stderr="")

        with tempfile.TemporaryDirectory() as folder:
            target_dir = Path(folder)
            with (
                patch.dict(sys.modules, {"kaggle_mcp_download_output": fake_helper}),
                patch.object(batch, "_run", side_effect=fake_kaggle_run) as kaggle_call,
                patch.object(batch, "_probe", return_value={"fps": 25.0}),
                patch("builtins.print"),
            ):
                batch._wait_for_session_outputs(
                    "astrotobby/musetalk-batch-private",
                    {"musetalk_preview_0.mp4"},
                    target_dir,
                    timeout=120,
                )
            self.assertTrue((target_dir / "musetalk_preview_0.mp4").is_file())
            kaggle_call.assert_called_once()

    def test_probe_accepts_only_preview_matched_25fps_output(self):
        payload = {
            "streams": [
                {"codec_type": "video", "width": 720, "height": 1280, "avg_frame_rate": "25/1"},
                {"codec_type": "audio"},
            ],
            "format": {"duration": "4.6"},
        }
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "musetalk_preview_0.mp4"
            video.write_bytes(b"x" * 120_000)
            result = SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
            with patch.object(batch.subprocess, "run", return_value=result):
                media = batch._probe(video)
        self.assertEqual(media["fps"], 25.0)
        self.assertEqual(media["resolution"], "720x1280")

    def test_probe_rejects_output_with_non_preview_frame_rate(self):
        payload = {
            "streams": [
                {"codec_type": "video", "width": 720, "height": 1280, "avg_frame_rate": "24/1"},
                {"codec_type": "audio"},
            ],
            "format": {"duration": "4.6"},
        }
        with tempfile.TemporaryDirectory() as folder:
            video = Path(folder) / "musetalk_preview_0.mp4"
            video.write_bytes(b"x" * 120_000)
            result = SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")
            with patch.object(batch.subprocess, "run", return_value=result):
                with self.assertRaisesRegex(RuntimeError, "preview cadence of 25 fps"):
                    batch._probe(video)

    def test_username_parser_rejects_unexpected_account_format(self):
        with patch.dict(os.environ, {"KAGGLE_USERNAME": "bad/owner"}, clear=True):
            with self.assertRaisesRegex(RuntimeError, "invalid account username"):
                batch._username()


    def test_batch_fails_over_when_legacy_retry_reports_missing_api_token(self):
        seen = []

        def attempt(tasks, output_dir=None):
            token = os.environ.get("KAGGLE_API_TOKEN")
            username = os.environ.get("KAGGLE_USERNAME")
            key = os.environ.get("KAGGLE_KEY")
            seen.append((token, username, key))
            if token == "token-two":
                raise RuntimeError(
                    "Kaggle command failed (exit 1): kaggle datasets create — "
                    "401 Unauthorized"
                )
            if key == "token-two":
                raise RuntimeError(
                    "MuseTalk production lip-sync is selected, but "
                    "KAGGLE_API_TOKEN is missing."
                )
            return {"look": Path("/tmp/musetalk-output.mp4")}

        values = {
            "KAGGLE_API_TOKEN_2": "token-two",
            "KAGGLE_USERNAME_2": "second-user",
            "KAGGLE_API_TOKEN_3": "token-three",
            "KAGGLE_USERNAME_3": "third-user",
        }
        with (
            patch.dict(os.environ, values, clear=True),
            patch.object(batch, "_generate_batch_once", side_effect=attempt),
            patch("builtins.print"),
        ):
            result = batch.generate_batch([{"id": "look"}])

        self.assertEqual(result["look"], Path("/tmp/musetalk-output.mp4"))
        self.assertEqual(
            seen,
            [
                ("token-two", "second-user", None),
                (None, "second-user", "token-two"),
                ("token-three", "third-user", None),
            ],
        )


if __name__ == "__main__":
    unittest.main()
