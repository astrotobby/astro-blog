"""Regression tests for safe retries when other Actions jobs update a branch."""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import git_push_with_rebase_retry as retry


def ok():
    return SimpleNamespace(returncode=0, stdout="", stderr="")


def failed(message="non-fast-forward"):
    return SimpleNamespace(returncode=1, stdout="", stderr=message)


class PushWithRebaseRetryTests(unittest.TestCase):
    def test_retries_after_a_concurrent_update_with_fetch_and_rebase(self):
        results = [
            ok(), ok(), failed(),
            ok(), ok(), ok(),
        ]
        with patch.object(retry, "_git", side_effect=results) as git, patch.object(
            retry.time, "sleep"
        ) as sleep:
            attempts = retry.push_with_rebase_retry("main", attempts=3)

        self.assertEqual(attempts, 2)
        self.assertEqual(
            [call.args for call in git.call_args_list],
            [
                ("fetch", "--no-tags", "origin", "main"),
                ("rebase", "origin/main"),
                ("push", "origin", "HEAD:refs/heads/main"),
                ("fetch", "--no-tags", "origin", "main"),
                ("rebase", "origin/main"),
                ("push", "origin", "HEAD:refs/heads/main"),
            ],
        )
        self.assertEqual(sleep.call_count, 1)

    def test_stops_after_bounded_push_rejections_without_force_push(self):
        with patch.object(retry, "_git", side_effect=[ok(), ok(), failed()] * 2) as git, patch.object(
            retry.time, "sleep"
        ):
            with self.assertRaisesRegex(RuntimeError, "no force push was attempted"):
                retry.push_with_rebase_retry("main", attempts=2)

        pushes = [call.args for call in git.call_args_list if call.args[0] == "push"]
        self.assertEqual(len(pushes), 2)
        self.assertTrue(all("--force" not in args for args in pushes))

    def test_rebase_conflict_aborts_and_never_pushes(self):
        with patch.object(retry, "_git", side_effect=[ok(), failed("conflict"), ok()]) as git:
            with self.assertRaisesRegex(RuntimeError, "conflict was not discarded"):
                retry.push_with_rebase_retry("main")

        self.assertEqual(
            [call.args for call in git.call_args_list],
            [
                ("fetch", "--no-tags", "origin", "main"),
                ("rebase", "origin/main"),
                ("rebase", "--abort"),
            ],
        )

    def test_fetch_failure_stops_before_rebase_or_push(self):
        with patch.object(retry, "_git", return_value=failed("network unavailable")) as git:
            with self.assertRaisesRegex(RuntimeError, "git fetch failed"):
                retry.push_with_rebase_retry("main")

        git.assert_called_once_with("fetch", "--no-tags", "origin", "main")

    def test_rejects_invalid_branch_and_attempt_count(self):
        for branch in ("", "../main", "main..evil", "main/"):
            with self.subTest(branch=branch):
                with self.assertRaises(ValueError):
                    retry.push_with_rebase_retry(branch)
        with self.assertRaises(ValueError):
            retry.push_with_rebase_retry("main", attempts=0)


if __name__ == "__main__":
    unittest.main()
