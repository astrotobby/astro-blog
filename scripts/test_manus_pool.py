"""Tests for the four-account Manus Lite orchestration."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import requests

from manus_pool import (
    ManusAccount,
    ManusPool,
    ManusPoolError,
    ManusQualityError,
    ManusSubmissionUnknown,
    ManusTaskRejected,
    ManusTaskWaiting,
    MAX_MANUS_PROMPT_CHARS,
    PROFILE,
    compact_manus_prompt,
    select_relevant_source_excerpt,
)


class FakeResponse:
    def __init__(self, payload=None, status_code=200, text=""):
        self.payload = payload or {}
        self.status_code = status_code
        self.text = text

    def json(self):
        return self.payload


class FakeSession:
    def __init__(
        self, account_number, result=None, result_sequence=None, active=None,
        post_timeout=False, waiting=False, detail_status=None, messages_override=None,
    ):
        self.account_number = account_number
        self.result = result or {}
        self.result_sequence = list(result_sequence or [])
        self.current_result = self.result
        self.active = active or []
        self.detail_status = dict(detail_status or {})
        self.messages_override = messages_override
        self.post_timeout = post_timeout
        self.waiting = waiting
        self.reject_create_once = False
        self.unexpected_server_errors = 0
        self.structured_error_once = False
        self.headers = {}
        self.calls = []
        self.created = 0
        self.balance = 300

    def request(self, method, url, params=None, json=None, timeout=None):
        self.calls.append((method, url, params, json, timeout))
        if url.endswith("/usage.availableCredits"):
            return FakeResponse({
                "ok": True,
                "total_credits": self.balance,
                "refresh_credits": min(self.balance, 300),
                "max_refresh_credits": 300,
                "next_refresh_time": "1767225600",
            })
        if url.endswith("/task.list"):
            return FakeResponse({"ok": True, "data": self.active})
        if url.endswith("/task.create"):
            self.created += 1
            if self.result_sequence:
                self.current_result = self.result_sequence.pop(0)
            if self.post_timeout:
                raise requests.Timeout("lost response")
            if self.reject_create_once:
                self.reject_create_once = False
                return FakeResponse(
                    {"error": {"message": "message content must be at most 5000 estimated tokens"}},
                    status_code=400,
                )
            if self.unexpected_server_errors > 0:
                self.unexpected_server_errors -= 1
                return FakeResponse(
                    {"error": {"message": "unexpected error from node server"}},
                    status_code=400,
                )
            return FakeResponse({"ok": True, "task_id": f"task-{self.account_number}-{self.created}"})
        if url.endswith("/task.listMessages"):
            if self.messages_override is not None:
                messages = self.messages_override
            elif self.waiting:
                messages = [{
                    "type": "status_update",
                    "status_update": {
                        "agent_status": "waiting",
                        "status_detail": {"waiting_for_event_type": "messageAskUser"},
                    },
                }]
            elif self.structured_error_once:
                self.structured_error_once = False
                messages = [
                    {
                        "type": "structured_output_result",
                        "structured_output_result": {
                            "success": False,
                            "value": None,
                            "error": "The source reports are not visible in the message body, so a full source audit cannot be completed.",
                        },
                    },
                    {
                        "type": "status_update",
                        "status_update": {"agent_status": "stopped"},
                    },
                ]
            else:
                messages = [
                    {
                        "type": "structured_output_result",
                        "structured_output_result": {
                            "success": True, "value": self.current_result, "error": None,
                        },
                    },
                    {
                        "type": "status_update",
                        "status_update": {"agent_status": "stopped"},
                    },
                ]
            return FakeResponse({"ok": True, "messages": messages})
        if url.endswith("/task.detail"):
            task_id = str((params or {}).get("task_id") or "")
            active_row = next(
                (row for row in self.active if str(row.get("id") or "") == task_id),
                {},
            )
            status = self.detail_status.get(
                task_id,
                str(active_row.get("status") or "stopped"),
            )
            background = active_row.get("has_running_background_jobs", False)
            return FakeResponse({
                "ok": True,
                "task": {
                    "id": task_id or f"task-{self.account_number}-{self.created}",
                    "status": status,
                    "has_running_background_jobs": background,
                    "credit_usage": 18,
                },
            })
        raise AssertionError(f"Unexpected API call: {method} {url}")


def visible_prompt_text(request):
    """Extract visible text from either Manus' string or ContentPart-array format."""
    content = request["message"]["content"]
    if isinstance(content, str):
        return content
    return "\n".join(
        str(part.get("text") or "")
        for part in content
        if isinstance(part, dict)
        and part.get("type") == "text"
        and part.get("visibility", "visible") == "visible"
    )


def sample_sources():
    """Three independent, substantive source reports for positive package tests."""
    rows = [
        ("Example Publisher", "https://example.com/source", "The board approved the change at its meeting. The decision takes effect in January."),
        ("Example Publisher Two", "https://publisher-two.example/source", "The public notice identifies three affected agencies. The regulator published an implementation schedule."),
        ("Example Publisher Three", "https://publisher-three.example/source", "A review meeting is scheduled for February. The implementation plan assigns a responsible team."),
    ]
    return [{
        "publisher": publisher,
        "published_at": "2026-12-22T00:00:00Z",
        "title": "A sourced report" if index == 1 else f"A detailed corroborating report {index}",
        "url": url,
        "article_text": opening + " " + ("The published documents describe the timeline, responsibilities, affected parties, and next procedural steps. " * 28),
    } for index, (publisher, url, opening) in enumerate(rows, 1)]


def sample_results():
    return {
        1: {
            "supported_facts": [
                "The board approved the change, according to Source 1. [S1]",
                "The decision was announced in the published report. [S1]",
                "The board identified the effective date in its public notice. [S1]",
                "The report names the parties affected by the decision. [S2]",
                "The source describes the next procedural milestone. [S3]",
            ],
            "core_story_facts": [
                "The board approved the change at its meeting. [S1]",
                "The decision takes effect in January. [S1]",
                "The public notice identifies three affected agencies. [S2]",
                "The regulator published an implementation schedule. [S2]",
                "A review meeting is scheduled for February. [S3]",
                "The implementation plan assigns a responsible team. [S3]",
            ],
            "chronology": ["The event occurred before the report was published."],
            "conflicts_or_unknowns": [],
            "critical_context": ["The source does not establish the long-term outcome."],
        },
        2: {
            "hook": "A concrete consequence has already reached the audience.",
            "central_question": "What changed and who is affected?",
            "movements": ["Hook", "Timeline", "Mechanism", "Consequences", "Unknowns", "Payoff"],
            "payoff": "Explain the next verifiable milestone.",
            "avoid_repeating": ["Do not repeat the opening contrast."],
        },
        3: {
            "title": "A Verified Technology Decision",
            "description": "What changed, why it matters, and what happens next.",
            "tags": ["technology", "analysis", "news", "software", "AI", "business", "research", "explainer"],
            "narration": " ".join(["verified"] * 1000),
        },
        4: {
            "hook": 8.0,
            "story_arc": 8.0,
            "retention": 8.0,
            "pacing": 8.0,
            "specificity": 8.0,
            "payoff": 8.0,
            "clarity": 8.0,
            "overall": 8.0,
            "weaknesses": [],
            "unsupported_claims": [],
            "repeated_ideas": [],
        },
    }


class ManusPromptCompactionTests(unittest.TestCase):
    def test_compacts_long_inline_source_reports_without_losing_source_identity(self):
        rows = []
        for index in range(1, 11):
            rows.append(
                f"SOURCE S{index} | Publisher: Example Publisher {index} | "
                f"Published: 2026-12-25\n"
                f"Headline: Verified report headline {index}\n"
                f"URL: https://example.com/report-{index}\n"
                f"Expanded report excerpt: " + (f"Verified evidence detail {index}. " * 80)
            )
        prompt = (
            "ROLE: SOURCE AUDITOR. Extract supported facts. Preserve all instructions.\n"
            "Return JSON with supported_facts and core_story_facts.\n"
            "INLINE SOURCE TEXT BEGINS\n"
            + "\n\n".join(rows)
            + "\nINLINE SOURCE TEXT ENDS\n"
            "OUTPUT CONTRACT: return only valid JSON using the required schema."
        )

        compacted = compact_manus_prompt(prompt)

        self.assertLessEqual(len(compacted), MAX_MANUS_PROMPT_CHARS)
        self.assertIn("ROLE: SOURCE AUDITOR", compacted)
        self.assertIn("Return JSON with supported_facts and core_story_facts", compacted)
        self.assertIn("OUTPUT CONTRACT: return only valid JSON", compacted)
        self.assertIn("INLINE SOURCE TEXT BEGINS", compacted)
        self.assertIn("INLINE SOURCE TEXT ENDS", compacted)
        for index in range(1, 11):
            self.assertIn(f"SOURCE S{index}", compacted)
            self.assertIn(f"https://example.com/report-{index}", compacted)
            self.assertIn(f"Verified report headline {index}", compacted)
        self.assertLess(len(compacted), len(prompt))

    def test_compacts_compact_single_line_source_rows_used_by_review_prompts(self):
        source_rows = [
            f"S{index} | Publisher {index} | Verified headline {index} | "
            + (f"Verified detail {index}. " * 100)
            for index in range(1, 9)
        ]
        prompt = (
            "ROLE: REVIEWER. Preserve all instructions.\n"
            "VERIFIED SOURCE EXCERPTS:\n"
            + "\n".join(source_rows)
            + "\n\nCOMPLETE DRAFT NARRATION: " + ("Narration must remain intact. " * 250)
        )
        compacted = compact_manus_prompt(prompt)

        self.assertLessEqual(len(compacted), MAX_MANUS_PROMPT_CHARS)
        self.assertIn("ROLE: REVIEWER", compacted)
        self.assertIn("COMPLETE DRAFT NARRATION:", compacted)
        self.assertIn("Narration must remain intact.", compacted)
        for index in range(1, 9):
            self.assertIn(f"S{index} | Publisher {index} | Verified headline {index} |", compacted)

    def test_does_not_truncate_an_oversized_prompt_without_compactable_evidence(self):
        prompt = "Long narration and required instructions. " * 400
        self.assertEqual(compact_manus_prompt(prompt), prompt)


class ManusTaskCreateRetryTests(unittest.TestCase):
    def test_retries_explicit_node_server_400_then_creates_once(self):
        session = FakeSession(1)
        session.unexpected_server_errors = 1
        delays = []
        account = ManusAccount(
            1,
            "private-test-key",
            session=session,
            sleep=delays.append,
            monotonic=lambda: 0,
        )
        task_id = account.create_task(
            "A test narration task",
            "Write a short source-grounded narration.",
            {
                "type": "object",
                "properties": {"narration": {"type": "string"}},
                "required": ["narration"],
                "additionalProperties": False,
            },
        )
        self.assertEqual(task_id, "task-1-2")
        self.assertEqual(session.created, 2)
        self.assertEqual(delays, [2])

    def test_does_not_retry_definitive_prompt_size_rejection(self):
        session = FakeSession(1)
        session.reject_create_once = True
        delays = []
        account = ManusAccount(
            1,
            "private-test-key",
            session=session,
            sleep=delays.append,
            monotonic=lambda: 0,
        )
        with self.assertRaisesRegex(ManusTaskRejected, "5000 estimated tokens"):
            account.create_task(
                "A test narration task",
                "An oversized request",
                {"type": "object"},
            )
        self.assertEqual(session.created, 1)
        self.assertEqual(delays, [])


class ManusStructuredOutputRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.schema = {
            "type": "object",
            "properties": {"narration": {"type": "string"}},
            "required": ["narration"],
            "additionalProperties": False,
        }

    def account(self, messages):
        session = FakeSession(1, messages_override=messages)
        return ManusAccount(
            1,
            "private-test-key",
            session=session,
            sleep=lambda _: None,
            monotonic=lambda: 0,
        )

    def test_accepts_schema_valid_value_when_extraction_event_reports_failure(self):
        expected = {"narration": "A complete, source-grounded narration."}
        account = self.account([
            {
                "type": "structured_output_result",
                "structured_output_result": {
                    "success": None,
                    "value": expected,
                    "error": "Failed to extract structured output",
                },
            },
            {"type": "status_update", "status_update": {"agent_status": "stopped"}},
        ])
        value, _ = account.wait_for_result("task-recovery-1", schema=self.schema)
        self.assertEqual(value, expected)

    def test_recovers_schema_valid_json_from_final_assistant_message(self):
        expected = {"narration": "A complete narration returned as JSON."}
        account = self.account([
            {
                "type": "assistant_message",
                "assistant_message": {"content": json.dumps(expected)},
            },
            {
                "type": "structured_output_result",
                "structured_output_result": {
                    "success": False,
                    "value": None,
                    "error": "Failed to extract structured output",
                },
            },
            {"type": "status_update", "status_update": {"agent_status": "stopped"}},
        ])
        value, _ = account.wait_for_result("task-recovery-2", schema=self.schema)
        self.assertEqual(value, expected)

    def test_rejects_recovered_json_that_does_not_match_schema(self):
        invalid = {"narration": 42}
        account = self.account([
            {
                "type": "assistant_message",
                "assistant_message": {"content": json.dumps(invalid)},
            },
            {
                "type": "structured_output_result",
                "structured_output_result": {
                    "success": False,
                    "value": invalid,
                    "error": "Failed to extract structured output",
                },
            },
            {"type": "status_update", "status_update": {"agent_status": "stopped"}},
        ])
        with self.assertRaisesRegex(ManusPoolError, "structured output failed"):
            account.wait_for_result("task-recovery-3", schema=self.schema)


class ManusAccountTests(unittest.TestCase):
    def test_source_excerpt_selects_core_details_from_later_in_article(self):
        article = (
            "The company has operated in the region for more than two decades. "
            "Its earlier product line was expanded several times after the first factory opened. "
            "The Riverton council voted 7-2 to approve a 500-unit battery plant on January 8, "
            "with construction scheduled to begin in March and 450 permanent jobs planned. "
            "The permit also requires quarterly environmental reporting and a public review "
            "after the first year of operation. "
            + ("General corporate background with no connection to the plant. " * 12)
        )
        excerpt = select_relevant_source_excerpt(
            article,
            "Riverton Council Approves 500-Unit Battery Plant",
            "Council approves battery plant",
            max_chars=280,
        )
        self.assertIn("Riverton council voted 7-2", excerpt)
        self.assertIn("500-unit battery plant", excerpt)
        self.assertNotIn("operated in the region for more than two decades", excerpt)
        self.assertLessEqual(len(excerpt), 280)

    def test_create_task_always_uses_lite_private_no_connector_mode(self):
        result = sample_results()[1]
        session = FakeSession(1, result=result)
        account = ManusAccount(
            1, "private-test-key", session=session, sleep=lambda _: None,
            monotonic=lambda: 0,
        )
        task_id = account.create_task(
            "Source audit",
            "Review these supplied sources only.",
            {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        )
        self.assertEqual(task_id, "task-1-1")
        create_call = next(call for call in session.calls if call[1].endswith("/task.create"))
        body = create_call[3]
        self.assertEqual(body["agent_profile"], PROFILE)
        self.assertFalse(body["interactive_mode"])
        self.assertTrue(body["clear_connectors"])
        self.assertEqual(body["share_visibility"], "private")
        self.assertEqual(create_call[1], "https://api.manus.ai/v2/task.create")

    def test_substantive_fulltext_sources_are_numbered_first_and_mapped_to_citations(self):
        results = sample_results()
        sessions = {
            1: FakeSession(1, result=results[1]),
            2: FakeSession(2, result=results[2]),
            3: FakeSession(3, result=results[4]),
            4: FakeSession(4, result=results[3]),
        }
        short_sources = [
            {
                "publisher": f"Short Outlet {index}",
                "published_at": "2026-12-22T00:00:00Z",
                "title": f"Brief corroborating report {index}",
                "url": f"https://short-{index}.example/report",
                "article_text": "Short feed summary with limited reporting. " * 15,
            }
            for index in range(1, 11)
        ]
        substantive_sources = [
            {
                "publisher": "Fulltext Publisher A",
                "published_at": "2026-12-22T00:00:00Z",
                "title": "Full report A confirms the decision",
                "url": "https://full-a.example/report",
                "article_text": (
                    "Publisher A's substantive article reports the board decision, the effective date, "
                    "and the official notice. " * 35
                ),
            },
            {
                "publisher": "Fulltext Publisher B",
                "published_at": "2026-12-22T00:00:00Z",
                "title": "Full report B confirms the implementation schedule",
                "url": "https://full-b.example/report",
                "article_text": (
                    "Publisher B's substantive report confirms the agencies affected, the published "
                    "implementation schedule, the next review meeting and the responsible team. " * 35
                ),
            },
        ]
        sources = short_sources + substantive_sources
        with tempfile.TemporaryDirectory() as directory:
            accounts = [
                ManusAccount(number, f"secret-{number}", session=sessions[number],
                             sleep=lambda _: None, monotonic=lambda: 0)
                for number in range(1, 5)
            ]
            pool = ManusPool(accounts, state_file=Path(directory) / "manus_tasks.json")
            package = pool.generate_longform_package(
                "astrotobby",
                {"title": "A verified implementation decision", "url": "https://example.com/fulltext-lead"},
                sources,
            )

        audit_prompt = next(
            visible_prompt_text(call[3]) for call in sessions[1].calls
            if call[1].endswith("/task.create")
        )
        writer_prompt = next(
            visible_prompt_text(call[3]) for call in sessions[4].calls
            if call[1].endswith("/task.create")
        )
        self.assertIn("SOURCE S1 | Publisher: Fulltext Publisher B", audit_prompt)
        self.assertIn("SOURCE S2 | Publisher: Fulltext Publisher A", audit_prompt)
        self.assertIn("Fulltext Publisher A", writer_prompt)
        self.assertEqual(package["manus"]["core_story_evidence"]["unique_facts"], 6)
        self.assertEqual(
            package["manus"]["core_story_evidence"]["substantive_full_text_publishers"],
            ["fulltext publisher a", "fulltext publisher b"],
        )

    def test_thin_source_audit_is_rejected_before_writer_or_reviewer_tasks(self):
        results = sample_results()
        results[1] = {
            "supported_facts": [
                "The supplied headline identifies a single source. [S1]",
                "The supplied headline identifies a single source. [S2]",
                "The supplied headline identifies a single source. [S3]",
                "The supplied headline identifies a single source. [S4]",
                "The supplied headline identifies a single source. [S5]",
            ],
            "chronology": [],
            "conflicts_or_unknowns": ["No article body is available."],
            "critical_context": ["The headline alone cannot support a long-form episode."],
        }
        with tempfile.TemporaryDirectory() as directory:
            sessions = {
                number: FakeSession(number, result=results[number])
                for number in range(1, 5)
            }
            accounts = [
                ManusAccount(number, f"secret-{number}", session=sessions[number],
                             sleep=lambda _: None, monotonic=lambda: 0)
                for number in range(1, 5)
            ]
            pool = ManusPool(accounts, state_file=Path(directory) / "manus_tasks.json")
            with self.assertRaisesRegex(ManusPoolError, "Source audit recovery still found only"):
                pool.generate_longform_package(
                    "astrotobby",
                    {"title": "A headline-only topic", "url": "https://example.com/lead"},
                    [{
                        "publisher": "Example Publisher",
                        "published_at": "2026-12-22T00:00:00Z",
                        "title": "A headline-only topic",
                        "url": "https://example.com/source",
                        "article_text": "A short headline and no report body.",
                    }],
                )
            self.assertEqual(sessions[3].created, 0)
            self.assertEqual(sessions[4].created, 1)

    def test_thin_first_audit_is_recovered_from_expanded_evidence_before_script_drafting(self):
        results = sample_results()
        thin_audit = {
            "supported_facts": ["The report confirms the initial decision."],
            "chronology": [],
            "conflicts_or_unknowns": [],
            "critical_context": [],
        }
        sessions = {
            1: FakeSession(1, result=thin_audit),
            2: FakeSession(2, result=results[2]),
            3: FakeSession(3, result=results[4]),
            4: FakeSession(4, result_sequence=[results[1], results[3]]),
        }
        with tempfile.TemporaryDirectory() as directory:
            accounts = [
                ManusAccount(number, f"secret-{number}", session=sessions[number],
                             sleep=lambda _: None, monotonic=lambda: 0)
                for number in range(1, 5)
            ]
            pool = ManusPool(accounts, state_file=Path(directory) / "manus_tasks.json")
            package = pool.generate_longform_package(
                "astrotobby",
                {"title": "A verified technology decision", "url": "https://example.com/recovery"},
                [{
                    "publisher": f"Example Publisher {index}",
                    "published_at": "2026-12-22T00:00:00Z",
                    "title": f"A detailed sourced report {index}",
                    "url": f"https://example.com/detailed-report-{index}",
                    "article_text": (
                        (
                            f"Report {index}: The board approved the change. The decision takes effect "
                            "in January. The public notice names three affected agencies. The regulator "
                            "published the implementation schedule. A review meeting is set for February. "
                        ) * 3
                        + "Additional verified detail beyond the initial source excerpt: the regulator "
                        "identified a responsible implementation team, published a staged rollout, and "
                        "listed a review milestone for affected agencies. "
                        + ("Supporting report detail and documented procedural context. " * 18)
                    ),
                } for index in range(1, 11)],
            )
        self.assertEqual(package["word_count"], 1000)
        self.assertEqual(package["review"]["overall"], 8.0)
        self.assertEqual(sessions[1].created, 1)
        self.assertEqual(sessions[2].created, 1)
        self.assertEqual(sessions[3].created, 1)
        self.assertEqual(sessions[4].created, 2)
        recovery_request = next(
            call[3] for call in sessions[4].calls
            if call[1].endswith("/task.create")
            and str(call[3].get("title", "")).startswith("Longform source-audit recovery")
        )
        self.assertIn("Re-examine the expanded inline source excerpts", visible_prompt_text(recovery_request))
        self.assertIn("core_story_facts", visible_prompt_text(recovery_request))
        self.assertIn("SOURCE S10", visible_prompt_text(recovery_request))
        self.assertLessEqual(len(visible_prompt_text(recovery_request)), MAX_MANUS_PROMPT_CHARS)
        audit_request = next(
            call[3] for call in sessions[1].calls
            if call[1].endswith("/task.create")
            and str(call[3].get("title", "")).startswith("Longform source audit")
        )
        audit_body = visible_prompt_text(audit_request)
        recovery_body = visible_prompt_text(recovery_request)
        self.assertIn("Additional verified detail beyond the initial source excerpt", recovery_body)
        self.assertIn("Additional verified detail beyond the initial source excerpt", audit_body)
        self.assertIn("expanded inline source excerpts", visible_prompt_text(recovery_request))
        self.assertLessEqual(len(audit_body), MAX_MANUS_PROMPT_CHARS)
        self.assertLessEqual(len(recovery_body), MAX_MANUS_PROMPT_CHARS)
        writer_request = next(
            call[3] for call in sessions[4].calls
            if call[1].endswith("/task.create")
            and str(call[3].get("title", "")).startswith("Longform narration draft")
        )
        self.assertIn("SOURCE AUDIT:", visible_prompt_text(writer_request))
        self.assertIn("S8 | Example Publisher 7", visible_prompt_text(writer_request))


    def test_tangential_headline_facts_do_not_pass_core_story_evidence_gate(self):
        results = sample_results()
        weak_audit = {
            "supported_facts": [
                "The headline reports a campaign record. [S1]",
                "A separate report describes the actor's career. [S2]",
                "Another headline reports a box-office total. [S3]",
                "A fourth headline repeats the box-office milestone. [S2]",
                "The campaign headline names a comparison title. [S1]",
            ],
            "core_story_facts": [
                "The headline reports a campaign record without its methodology. [S1]",
                "The headline names a comparison title. [S1]",
            ],
            "chronology": [],
            "conflicts_or_unknowns": ["The campaign methodology is absent."],
            "critical_context": ["Most material is unrelated headline-level context."],
        }
        sessions = {
            1: FakeSession(1, result=weak_audit),
            2: FakeSession(2, result=results[2]),
            3: FakeSession(3, result=results[4]),
            4: FakeSession(4, result=weak_audit),
        }
        with tempfile.TemporaryDirectory() as directory:
            accounts = [
                ManusAccount(number, f"secret-{number}", session=sessions[number],
                             sleep=lambda _: None, monotonic=lambda: 0)
                for number in range(1, 5)
            ]
            pool = ManusPool(accounts, state_file=Path(directory) / "manus_tasks.json")
            with self.assertRaisesRegex(ManusQualityError, "Long-form topic evidence gate rejected"):
                pool.generate_longform_package(
                    "astrotobby",
                    {"title": "A headline with tangential coverage", "url": "https://example.com/tangential"},
                    sample_sources(),
                )
        self.assertEqual(sessions[4].created, 1)  # One evidence recovery, no writer task.
        self.assertEqual(sessions[3].created, 0)  # No independent review was purchased.


    def test_four_account_ensemble_runs_four_roles_and_tracks_credits(self):
        results = sample_results()
        with tempfile.TemporaryDirectory() as directory:
            state_file = Path(directory) / "manus_tasks.json"
            accounts = [
                ManusAccount(
                    number,
                    f"secret-{number}",
                    session=FakeSession(
                        number,
                        result={
                            1: results[1],
                            2: results[2],
                            3: results[4],
                            4: results[3],
                        }[number],
                    ),
                    sleep=lambda _: None,
                    monotonic=lambda: 0,
                )
                for number in range(1, 5)
            ]
            pool = ManusPool(accounts, state_file=state_file)
            package = pool.generate_longform_package(
                "digital_nomad",
                {"title": "A verified technology decision", "url": "https://example.com/lead"},
                sample_sources(),
            )
            self.assertEqual(package["model"], "Manus API v2 / Manus 2.0 Lite")
            self.assertEqual(package["word_count"], 1000)
            self.assertEqual(package["manus"]["accounts"], [
                "account-1", "account-2", "account-3", "account-4"
            ])
            self.assertEqual(package["review"]["overall"], 8.0)
            self.assertEqual(len(package["tags"]), 8)
            audit_request = next(
                call[3] for call in accounts[0].session.calls if call[1].endswith("/task.create")
            )
            audit_prompt = visible_prompt_text(audit_request)
            self.assertIn("INLINE SOURCE TEXT BEGINS", audit_prompt)
            self.assertIn("Headline: A sourced report", audit_prompt)
            self.assertIn("https://example.com/source", audit_prompt)
            self.assertIn("The board approved the change", audit_prompt)
            self.assertLess(len(audit_prompt.split()), 2500)
            self.assertLessEqual(len(audit_prompt), MAX_MANUS_PROMPT_CHARS)
            outline_request = next(
                call[3] for call in accounts[1].session.calls if call[1].endswith("/task.create")
            )
            outline_prompt = visible_prompt_text(outline_request)
            self.assertIn("INLINE SOURCE TEXT BEGINS", outline_prompt)
            self.assertIn("Headline: A sourced report", outline_prompt)
            self.assertIn("https://example.com/source", outline_prompt)
            self.assertIn("The board approved the change at its meeting.", outline_prompt)
            self.assertLessEqual(len(outline_prompt), MAX_MANUS_PROMPT_CHARS)
            self.assertIn(":story-outline:v7", state_file.read_text(encoding="utf-8"))
            writer_request = next(
                call[3] for call in accounts[3].session.calls if call[1].endswith("/task.create")
            )
            review_request = next(
                call[3] for call in accounts[2].session.calls if call[1].endswith("/task.create")
            )
            writer_text = visible_prompt_text(writer_request)
            review_text = visible_prompt_text(review_request)
            self.assertLess(len(writer_text.split()), 3000)
            self.assertLess(len(review_text.split()), 4500)
            self.assertLessEqual(len(writer_text), 8_500)
            self.assertLessEqual(len(review_text), MAX_MANUS_PROMPT_CHARS)
            # The writer retains every supplied source record; production evidence
            # gates independently require the configured minimum substantive publishers.
            for source_number in range(1, min(8, len(sample_sources())) + 1):
                self.assertIn(f"S{source_number} |", writer_text)
            self.assertIn("core_story_facts", writer_text)
            state = json.loads(state_file.read_text(encoding="utf-8"))
            self.assertEqual(len(state["tasks"]), 4)
            for number, account in enumerate(accounts, 1):
                self.assertEqual(account.session.created, 1)
                self.assertEqual(
                    state["accounts"][f"account-{number}"]["total_credits"], 300
                )
                self.assertNotIn(
                    f"secret-{number}", state_file.read_text(encoding="utf-8")
                )
            self.assertNotIn("secret-1", state_file.read_text(encoding="utf-8"))

    def test_one_credit_ready_account_runs_all_editorial_roles_sequentially(self):
        results = sample_results()
        sessions = {
            1: FakeSession(1, result=results[1]),
            2: FakeSession(2, result_sequence=[
                results[1], results[1], results[2], results[3], results[4],
            ]),
            3: FakeSession(3, result=results[1]),
            4: FakeSession(4, result=results[4]),
        }
        sessions[1].balance = 24
        sessions[2].balance = 261
        sessions[2].structured_error_once = True
        sessions[3].balance = 24
        sessions[4].balance = -3
        accounts = [
            ManusAccount(
                number, f"secret-{number}", session=sessions[number],
                reserve_credits=25, sleep=lambda _: None, monotonic=lambda: 0,
            )
            for number in range(1, 5)
        ]
        with tempfile.TemporaryDirectory() as directory:
            pool = ManusPool(accounts, state_file=Path(directory) / "manus_tasks.json")
            package = pool.generate_longform_package(
                "astrotobby",
                {"title": "A verified story", "url": "https://example.com/one-account-lead"},
                sample_sources(),
            )
        self.assertEqual(package["word_count"], 1000)
        self.assertEqual(package["review"]["overall"], 8.0)
        self.assertEqual(package["manus"]["role_accounts"], {
            "source-audit": "account-2",
            "story-outline": "account-2",
            "script-draft": "account-2",
            "final-review": "account-2",
        })
        self.assertEqual(sessions[1].created, 0)
        self.assertEqual(sessions[2].created, 5)
        self.assertTrue(any(
            call[3]["title"].endswith("(inline-text retry)")
            for call in sessions[2].calls if call[1].endswith("/task.create")
        ))
        audit_retry_calls = [
            call for call in sessions[2].calls
            if call[1].endswith("/task.create")
            and call[3]["title"].endswith("(inline-text retry)")
        ]
        self.assertEqual(len(audit_retry_calls), 1)
        self.assertIn("not an attachment", visible_prompt_text(audit_retry_calls[0][3]).casefold())
        self.assertTrue(any(
            key.endswith(":source-audit:v6:inline-evidence-retry")
            for key in package["manus"]["tasks"]
        ))
        self.assertEqual(sessions[3].created, 0)
        self.assertEqual(sessions[4].created, 0)

    def test_two_credit_ready_accounts_revise_and_re_review_entirely_in_manus(self):
        results = sample_results()
        weak_review = dict(results[4])
        weak_review.update({
            "hook": 6.0,
            "story_arc": 5.0,
            "retention": 4.0,
            "pacing": 4.0,
            "payoff": 5.0,
            "overall": 5.0,
            "weaknesses": ["The opening is weak and the middle repeats the same caveat."],
            "unsupported_claims": [],
            "repeated_ideas": [],
        })
        short_draft = dict(results[3])
        short_draft["narration"] = " ".join(["verified"] * 612)
        continuation = {"continuation": " ".join(["additional"] * 250)}
        revised_draft = {
            "narration": " ".join(["improved"] * 650),
            "title": "An evidence-led story with a corrected headline",
        }
        revision_continuation = {"continuation": " ".join(["supported"] * 200)}
        sessions = {
            1: FakeSession(1, result_sequence=[
                results[1], weak_review, results[4],
            ]),
            2: FakeSession(2, result_sequence=[
                results[2], short_draft, continuation, revised_draft, revision_continuation,
            ]),
            3: FakeSession(3, result=results[1]),
            4: FakeSession(4, result=results[4]),
        }
        sessions[1].balance = 71
        sessions[2].balance = 290
        sessions[3].balance = 24
        sessions[4].balance = -3
        accounts = [
            ManusAccount(
                number, f"secret-{number}", session=sessions[number],
                reserve_credits=25, sleep=lambda _: None, monotonic=lambda: 0,
            )
            for number in range(1, 5)
        ]
        with tempfile.TemporaryDirectory() as directory:
            pool = ManusPool(accounts, state_file=Path(directory) / "manus_tasks.json")
            package = pool.generate_longform_package(
                "astrotobby",
                {"title": "A verified story requiring stronger retention", "url": "https://example.com/lead"},
                sample_sources(),
            )
        self.assertEqual(package["word_count"], 850)
        self.assertEqual(package["narration"].split()[0], "improved")
        self.assertEqual(package["title"], "An evidence-led story with a corrected headline")
        self.assertEqual(package["review"]["overall"], 8.0)
        self.assertEqual(package["manus"]["engagement_revisions"], 1)
        self.assertEqual(package["manus"]["engagement_expansions"], 1)
        self.assertEqual(package["manus"]["role_accounts"], {
            "source-audit": "account-1",
            "story-outline": "account-2",
            "script-draft": "account-2",
            "final-review": "account-1",
        })
        self.assertEqual(sessions[1].created, 3)
        self.assertEqual(sessions[2].created, 5)
        revision_request = next(
            call[3] for call in sessions[2].calls
            if call[1].endswith("/task.create")
            and str(call[3].get("title", "")).startswith("Longform engagement rewrite")
        )
        self.assertLess(len(visible_prompt_text(revision_request).split()), 4500)
        self.assertIn("COMPLETE PREVIOUS NARRATION", visible_prompt_text(revision_request))
        self.assertIn("VERIFIED SOURCE EXCERPTS:", visible_prompt_text(revision_request))
        self.assertIn("Example Publisher", visible_prompt_text(revision_request))
        self.assertTrue(any(
            key.endswith(":script-expansion:v8:1")
            for key in package["manus"]["tasks"]
        ))
        self.assertTrue(any(
            key.endswith(":engagement-expansion:v8:1:1")
            for key in package["manus"]["tasks"]
        ))
        self.assertEqual(sessions[3].created, 0)
        self.assertEqual(sessions[4].created, 0)

    def test_four_stage_ensemble_routes_around_one_busy_free_account(self):
        results = sample_results()
        with tempfile.TemporaryDirectory() as directory:
            sessions = {
                1: FakeSession(1, result=results[1], active=[
                    {"id": "pre-existing-manus-task", "status": "running"},
                ]),
                2: FakeSession(2, result_sequence=[results[1], results[4]]),
                3: FakeSession(3, result_sequence=[results[2]]),
                4: FakeSession(4, result_sequence=[results[3]]),
            }
            accounts = [
                ManusAccount(
                    number, f"secret-{number}", session=sessions[number],
                    sleep=lambda _: None, monotonic=lambda: 0,
                )
                for number in range(1, 5)
            ]
            pool = ManusPool(accounts, state_file=Path(directory) / "manus_tasks.json")
            package = pool.generate_longform_package(
                "digital_nomad",
                {"title": "A verified technology decision", "url": "https://example.com/lead"},
                sample_sources(),
            )
            self.assertEqual(package["word_count"], 1000)
            self.assertEqual(package["manus"]["accounts"], ["account-2", "account-3", "account-4"])
            self.assertEqual(package["manus"]["role_accounts"], {
                "source-audit": "account-2",
                "story-outline": "account-3",
                "script-draft": "account-4",
                "final-review": "account-2",
            })
            self.assertEqual(sessions[1].created, 0)
            self.assertEqual(sessions[2].created, 2)
            self.assertEqual(sessions[3].created, 1)
            self.assertEqual(sessions[4].created, 1)

    def test_existing_running_task_prevents_new_submission(self):
        session = FakeSession(
            1,
            result=sample_results()[1],
            active=[{"id": "manual-task", "status": "running"}],
        )
        account = ManusAccount(1, "secret", session=session)
        with tempfile.TemporaryDirectory() as directory:
            pool = ManusPool(
                [
                    account,
                    ManusAccount(2, "s2", session=FakeSession(2)),
                    ManusAccount(3, "s3", session=FakeSession(3)),
                    ManusAccount(4, "s4", session=FakeSession(4)),
                ],
                state_file=Path(directory) / "state.json",
            )
            with self.assertRaisesRegex(ManusPoolError, "already has an active"):
                pool._run_task(
                    1, "episode:source-audit", "Source audit", "Prompt",
                    {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
                )
        self.assertEqual(session.created, 0)

    def test_stale_running_task_list_row_is_reconciled_against_stopped_task_detail(self):
        session = FakeSession(
            1,
            result=sample_results()[1],
            active=[{"id": "task-1-1", "status": "running",
                     "has_running_background_jobs": False}],
            detail_status={"task-1-1": "stopped"},
        )
        account = ManusAccount(1, "secret", session=session)
        # FakeSession.task.detail returns stopped with no background work.
        # The stale task.list row must not block a new sequential editorial role.
        self.assertEqual(account.active_tasks(), [])
        self.assertEqual(
            sum(1 for call in session.calls if call[1].endswith("/task.detail")),
            1,
        )
        self.assertEqual(session.created, 0)

    def test_locally_completed_task_id_overrides_stale_running_status_for_next_role(self):
        session = FakeSession(
            1,
            result=sample_results()[1],
            active=[{"id": "previous-task", "status": "running",
                     "has_running_background_jobs": False}],
            detail_status={"previous-task": "running"},
        )
        account = ManusAccount(1, "secret", session=session)
        with tempfile.TemporaryDirectory() as directory:
            pool = ManusPool(
                [
                    account,
                    ManusAccount(2, "s2", session=FakeSession(2)),
                    ManusAccount(3, "s3", session=FakeSession(3)),
                    ManusAccount(4, "s4", session=FakeSession(4)),
                ],
                state_file=Path(directory) / "state.json",
            )
            pool._state["tasks"]["previous:source-audit"] = {
                "account": 1,
                "status": "completed",
                "task_id": "previous-task",
                "result": sample_results()[1],
            }
            pool._save_state()
            result = pool._run_task(
                1,
                "next:story-outline",
                "Next editorial role",
                "Use only the supplied evidence.",
                {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
            )
        self.assertEqual(result, sample_results()[1])
        self.assertEqual(session.created, 1)

    def test_eligibility_ignores_only_locally_completed_stale_task_rows(self):
        session = FakeSession(
            1,
            result=sample_results()[1],
            active=[{"id": "previous-task", "status": "running",
                     "has_running_background_jobs": False}],
            detail_status={"previous-task": "running"},
        )
        account = ManusAccount(1, "secret", session=session)
        with tempfile.TemporaryDirectory() as directory:
            pool = ManusPool(
                [
                    account,
                    ManusAccount(2, "s2", session=FakeSession(2)),
                    ManusAccount(3, "s3", session=FakeSession(3)),
                    ManusAccount(4, "s4", session=FakeSession(4)),
                ],
                state_file=Path(directory) / "state.json",
            )
            pool._state["tasks"]["previous:engagement-rewrite"] = {
                "account": 1,
                "status": "completed",
                "task_id": "previous-task",
                "result": sample_results()[1],
            }
            pool._save_state()
            eligible = pool._eligible_accounts()
        self.assertIn(account, eligible)
        self.assertEqual(session.created, 0)

    def test_active_task_detail_still_blocks_a_concurrent_submission(self):
        session = FakeSession(
            1,
            result=sample_results()[1],
            active=[{"id": "manual-task", "status": "running",
                     "has_running_background_jobs": False}],
        )
        original_request = session.request

        def request_with_running_detail(method, url, params=None, json=None, timeout=None):
            if url.endswith("/task.detail"):
                session.calls.append((method, url, params, json, timeout))
                return FakeResponse({
                    "ok": True,
                    "task": {
                        "id": "manual-task",
                        "status": "running",
                        "has_running_background_jobs": False,
                        "credit_usage": 0,
                    },
                })
            return original_request(method, url, params=params, json=json, timeout=timeout)

        session.request = request_with_running_detail
        account = ManusAccount(1, "secret", session=session)
        active = account.active_tasks()
        self.assertEqual(len(active), 1)
        self.assertEqual(active[0]["id"], "manual-task")
        self.assertEqual(active[0]["status"], "running")
        self.assertEqual(session.created, 0)

    def test_waiting_task_without_background_work_does_not_consume_active_slot(self):
        session = FakeSession(
            1,
            result=sample_results()[1],
            active=[{"id": "paused-user-task", "status": "waiting",
                     "has_running_background_jobs": False}],
        )
        account = ManusAccount(1, "secret", session=session, sleep=lambda _: None,
                               monotonic=lambda: 0)
        self.assertEqual(account.active_tasks(), [])
        self.assertEqual(account.create_task(
            "Editorial task", "Use the supplied sources only.",
            {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
        ), "task-1-1")
        self.assertEqual(session.created, 1)

    def test_final_review_moves_to_remaining_account_after_low_credit_audit_is_exhausted(self):
        results = sample_results()
        sessions = {
            1: FakeSession(1, result=results[1]),
            2: FakeSession(2, result_sequence=[results[3], results[4]]),
            3: FakeSession(3, result=results[2]),
            4: FakeSession(4, result=results[4]),
        }
        sessions[1].balance = 3
        sessions[2].balance = 5
        sessions[3].balance = 3
        sessions[4].balance = -3
        accounts = [
            ManusAccount(
                number, f"secret-{number}", session=sessions[number],
                reserve_credits=1, sleep=lambda _: None, monotonic=lambda: 0,
            )
            for number in range(1, 5)
        ]
        with tempfile.TemporaryDirectory() as directory:
            pool = ManusPool(accounts, state_file=Path(directory) / "manus_tasks.json")
            original_run_task = pool._run_task

            def record_live_spend(account_number, task_key, title, prompt, schema):
                result = original_run_task(account_number, task_key, title, prompt, schema)
                if title.startswith("Longform source audit") :
                    sessions[1].balance = -2
                elif title.startswith("Longform story outline") :
                    sessions[3].balance = 1
                elif title.startswith("Longform narration draft") :
                    sessions[2].balance = 3
                return result

            pool._run_task = record_live_spend
            package = pool.generate_longform_package(
                "astrotobby",
                {"title": "A verified story", "url": "https://example.com/credit-rotation"},
                sample_sources(),
            )
        self.assertEqual(package["word_count"], 1000)
        self.assertEqual(package["review"]["overall"], 8.0)
        self.assertEqual(package["manus"]["role_accounts"]["source-audit"], "account-1")
        self.assertEqual(package["manus"]["role_accounts"]["story-outline"], "account-3")
        self.assertEqual(package["manus"]["role_accounts"]["script-draft"], "account-2")
        self.assertEqual(package["manus"]["role_accounts"]["final-review"], "account-2")
        self.assertEqual(sessions[1].created, 1)
        self.assertEqual(sessions[2].created, 2)
        self.assertEqual(sessions[3].created, 1)
        self.assertEqual(sessions[4].created, 0)
    def test_accounts_are_credit_ordered_so_the_writer_gets_the_largest_balance(self):
        sessions = [FakeSession(i, result=sample_results()[i]) for i in range(1, 5)]
        sessions[0].balance = 78
        sessions[1].balance = 290
        sessions[2].balance = 59
        sessions[3].balance = -3
        accounts = [ManusAccount(i + 1, f"secret-{i+1}", session=sessions[i]) for i in range(4)]
        with tempfile.TemporaryDirectory() as directory:
            pool = ManusPool(accounts, state_file=Path(directory) / "state.json")
            eligible = pool._eligible_accounts()
        self.assertEqual([a.account_number for a in eligible], [3, 1, 2])

    def test_definitive_prompt_size_rejection_can_be_retried_without_duplicate_task(self):
        with tempfile.TemporaryDirectory() as directory:
            sessions = {number: FakeSession(number, result=sample_results()[number])
                        for number in range(1, 5)}
            sessions[2].reject_create_once = True
            accounts = [
                ManusAccount(number, f"secret-{number}", session=sessions[number],
                             sleep=lambda _: None, monotonic=lambda: 0)
                for number in range(1, 5)
            ]
            state_file = Path(directory) / "manus_tasks.json"
            pool = ManusPool(accounts, state_file=state_file)
            task_key = "episode:script-draft"
            schema = {"type": "object", "properties": {}, "required": [],
                      "additionalProperties": False}
            with self.assertRaises(ManusTaskRejected):
                pool._run_task(2, task_key, "Script draft", "oversized prompt", schema)

            state = json.loads(state_file.read_text(encoding="utf-8"))
            record = state["tasks"][task_key]
            self.assertEqual(record["status"], "rejected")
            self.assertTrue(record["safe_to_retry"])
            self.assertFalse(record.get("task_id"))

            result = pool._run_task(2, task_key, "Script draft", "compacted prompt", schema)
            self.assertEqual(result, sample_results()[2])
            self.assertEqual(sessions[2].created, 2)
            self.assertEqual(
                json.loads(state_file.read_text(encoding="utf-8"))["tasks"][task_key]["status"],
                "completed",
            )

    def test_unknown_create_timeout_is_quarantined_and_never_retried(self):
        session = FakeSession(1, post_timeout=True)
        account = ManusAccount(1, "secret", session=session)
        with tempfile.TemporaryDirectory() as directory:
            pool = ManusPool(
                [
                    account,
                    ManusAccount(2, "s2", session=FakeSession(2)),
                    ManusAccount(3, "s3", session=FakeSession(3)),
                    ManusAccount(4, "s4", session=FakeSession(4)),
                ],
                state_file=Path(directory) / "state.json",
            )
            args = (
                1, "episode:source-audit", "Source audit", "Prompt",
                {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
            )
            with self.assertRaises(ManusSubmissionUnknown):
                pool._run_task(*args)
            with self.assertRaises(ManusSubmissionUnknown):
                pool._run_task(*args)
        self.assertEqual(session.created, 1)

    def test_task_create_sends_source_as_explicit_visible_text_part(self):
        session = FakeSession(1, result=sample_results()[1])
        account = ManusAccount(1, "secret", session=session)
        prompt = (
            "ROLE: SOURCE AUDITOR\\n"
            "INLINE SOURCE TEXT BEGINS\\n"
            "SOURCE S1 | Publisher: Example | Evidence excerpt: Visible reporting detail.\\n"
            "INLINE SOURCE TEXT ENDS"
        )
        schema = {
            "type": "object",
            "properties": {"accepted": {"type": "boolean"}},
            "required": ["accepted"],
            "additionalProperties": False,
        }
        account.create_task("Visible source test", prompt, schema)
        request = next(
            call[3] for call in session.calls if call[1].endswith("/task.create")
        )
        parts = request["message"]["content"]
        self.assertIsInstance(parts, list)
        self.assertEqual(len(parts), 1)
        self.assertEqual(parts[0]["type"], "text")
        self.assertEqual(parts[0]["visibility"], "visible")
        self.assertEqual(parts[0]["text"], prompt)
        self.assertIn("SOURCE S1 | Publisher: Example", visible_prompt_text(request))

    def test_oversized_prompt_is_rejected_before_manus_api_call(self):
        session = FakeSession(1, result=sample_results()[1])
        account = ManusAccount(1, "secret", session=session)
        with self.assertRaisesRegex(ManusTaskRejected, "local safety ceiling"):
            account.create_task(
                "Oversized prompt",
                "x" * (MAX_MANUS_PROMPT_CHARS + 1),
                {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
            )
        self.assertEqual(session.created, 0)
        self.assertFalse(any(call[1].endswith("/task.create") for call in session.calls))

    def test_waiting_task_is_not_auto_confirmed(self):
        session = FakeSession(1, waiting=True)
        account = ManusAccount(
            1, "secret", session=session, sleep=lambda _: None, monotonic=lambda: 0,
        )
        with self.assertRaises(ManusTaskWaiting):
            account.wait_for_result("task-1")
        self.assertFalse(any(call[1].endswith("/task.confirmAction") for call in session.calls))

    def test_low_credit_balance_respects_reserve(self):
        session = FakeSession(1, result=sample_results()[1])
        session.balance = 20
        account = ManusAccount(1, "secret", session=session, reserve_credits=25)
        with tempfile.TemporaryDirectory() as directory:
            pool = ManusPool(
                [
                    account,
                    ManusAccount(2, "s2", session=FakeSession(2)),
                    ManusAccount(3, "s3", session=FakeSession(3)),
                    ManusAccount(4, "s4", session=FakeSession(4)),
                ],
                state_file=Path(directory) / "state.json",
            )
            with self.assertRaisesRegex(ManusPoolError, "keeping a 25-credit reserve"):
                pool._run_task(
                    1, "episode:source-audit", "Source audit", "Prompt",
                    {"type": "object", "properties": {}, "required": [], "additionalProperties": False},
                )
        self.assertEqual(session.created, 0)

    def test_partial_environment_configuration_does_not_enable_pool(self):
        import os
        from unittest.mock import patch

        values = {f"MANUS_API_KEY_{i}": f"key-{i}" for i in range(1, 4)}
        values["MANUS_API_KEY_4"] = ""
        with patch.dict(os.environ, values, clear=True):
            self.assertFalse(ManusPool.is_configured())
            self.assertIsNone(ManusPool.from_env())


if __name__ == "__main__":
    unittest.main(verbosity=2)
