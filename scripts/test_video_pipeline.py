"""Regression tests for the footage-first blog-to-video contract.

Run from the repository root:
    python3 -m unittest scripts/test_video_pipeline.py
"""
import copy
import hashlib
import json
import requests
import re
from datetime import datetime, timezone
import os
import sys
import unittest
import subprocess
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_script  # noqa: E402
import generate_video  # noqa: E402
import motion_cards  # noqa: E402
import repair_longform_visuals  # noqa: E402
import create_longform_social_release  # noqa: E402
import influencer  # noqa: E402
import longform_pipeline as longform_pipeline  # noqa: E402
import seed_footage_history  # noqa: E402
from common import load_config  # noqa: E402


class StrictVoiceRepairTests(unittest.TestCase):
    def test_clone_required_repair_rejects_edge_tts(self):
        cfg = {"voice": {"clone": True, "clone_required": True}}
        with self.assertRaisesRegex(RuntimeError, "approved F5-TTS master voice"):
            repair_longform_visuals.validate_repair_voice_provider(cfg, "edge-tts")

    def test_clone_required_repair_accepts_f5_tts(self):
        cfg = {"voice": {"clone": True, "clone_required": True}}
        self.assertEqual(
            repair_longform_visuals.validate_repair_voice_provider(cfg, "f5-tts"),
            "f5-tts",
        )

    def test_environment_clone_only_switch_overrides_legacy_voice_config(self):
        with patch.dict(os.environ, {"REQUIRE_CLONED_VOICE": "true"}, clear=False):
            with self.assertRaisesRegex(RuntimeError, "approved F5-TTS master voice"):
                repair_longform_visuals.validate_repair_voice_provider({"voice": {}}, "edge-tts")

    def test_repair_rejects_chatterbox_substitute(self):
        with self.assertRaisesRegex(RuntimeError, "approved F5-TTS master voice"):
            repair_longform_visuals.validate_repair_voice_provider({"voice": {}}, "chatterbox")

    def test_clone_repair_writes_auditable_shared_reference_provenance(self):
        cfg = {"voice": {"clone": True, "clone_required": True}}
        with patch("tts_f5.reference_fingerprint", return_value="f9c2d900665dcbad114b"), patch(
            "tts_f5.approved_settings", return_value={"model": "F5TTS_v1_Base"}
        ):
            provenance = repair_longform_visuals.build_repair_voice_provenance(
                cfg, "digital_nomad", "f5-tts"
            )
        self.assertEqual(provenance["provider"], "f5-tts")
        self.assertEqual(provenance["channel"], "digital_nomad")
        self.assertEqual(provenance["model"], "F5TTS_v1_Base")
        self.assertEqual(provenance["reference_fingerprint"], "sha256:f9c2d900665dcbad114b")
        self.assertIn("verified_at", provenance)

    def test_clone_repair_refuses_to_record_missing_reference_fingerprint(self):
        cfg = {"voice": {"clone": True, "clone_required": True}}
        with patch("tts_f5.reference_fingerprint", return_value=""):
            with self.assertRaisesRegex(RuntimeError, "fingerprint is unavailable"):
                repair_longform_visuals.build_repair_voice_provenance(
                    cfg, "digital_nomad", "f5-tts"
                )

class RepairSourceArchiveTests(unittest.TestCase):
    def test_repair_archives_the_replacement_video_under_the_canonical_shorts_tag(self):
        source_job = {
            "video_id": "old-video",
            "url": "https://youtu.be/old-video",
            "package": {"title": "Saved story"},
        }
        replacement = {
            "video_id": "new-video",
            "url": "https://youtu.be/new-video",
        }
        video_path = Path("/tmp/repaired-source.mp4")
        expected = {"tag": "longform-source-job123", "manifest": {"video_id": "new-video"}}
        with patch.dict(
            os.environ,
            {"GITHUB_REPOSITORY": "astrotobby/AI-GEMS", "GH_TOKEN": "test-token"},
            clear=False,
        ), patch.object(
            create_longform_social_release,
            "create_permanent_source_release",
            return_value=expected,
        ) as create_release:
            result = repair_longform_visuals.create_repair_source_archive(
                "job123", source_job, video_path, "digital_nomad", replacement
            )
        self.assertEqual(result, expected)
        args = create_release.call_args.args
        self.assertEqual(args[0], "astrotobby/AI-GEMS")
        self.assertEqual(args[1], "job123")
        self.assertEqual(args[2], video_path)
        self.assertEqual(args[3]["video_id"], "new-video")
        self.assertEqual(args[3]["url"], "https://youtu.be/new-video")
        self.assertEqual(args[4], "digital_nomad")
        self.assertEqual(args[5]["GH_TOKEN"], "test-token")

    def test_repair_refuses_to_create_archive_without_github_token(self):
        with patch.dict(os.environ, {"GH_TOKEN": "", "GITHUB_TOKEN": ""}, clear=False):
            with self.assertRaisesRegex(RuntimeError, "GitHub token is required"):
                repair_longform_visuals.create_repair_source_archive(
                    "job123", {"package": {}}, Path("/tmp/repaired-source.mp4"),
                    "digital_nomad", {"video_id": "new-video", "url": "https://youtu.be/new-video"},
                )


class ManusEngagementReviewTests(unittest.TestCase):
    def test_post_rewrite_engagement_review_uses_manus_structured_scorecard(self):
        class FakeAccount:
            account_number = 1
            label = "account-1"

        class FakePool:
            def __init__(self):
                self.calls = []
                self.account = FakeAccount()

            def _eligible_accounts(self):
                return [self.account]

            def _run_task(self, account_number, task_key, title, prompt, schema):
                self.calls.append((account_number, task_key, title, prompt, schema))
                return {
                    "hook": 8.5,
                    "story_arc": 8.0,
                    "retention": 8.0,
                    "pacing": 7.5,
                    "specificity": 8.0,
                    "payoff": 8.0,
                    "clarity": 8.5,
                    "overall": 8.1,
                    "weaknesses": ["Clarify the final transition."],
                    "unsupported_claims": ["Verify the date in the third paragraph."],
                    "repeated_ideas": ["The central contrast appears twice."],
                }

        pool = FakePool()
        sources = [{
            "publisher": "Example Publisher",
            "published_at": "2026-12-23T00:00:00Z",
            "title": "A substantive report",
            "url": "https://example.com/report",
            "article_text": "The report documents the confirmed decision and its consequences.",
        }]
        review = longform_pipeline.review_narrative_with_manus(
            pool,
            "astrotobby",
            {"title": "A verified documentary story", "url": "https://example.com/lead"},
            sources,
            "The revised narration contains the documented sequence and consequence.",
            2,
        )

        self.assertEqual(review["overall"], 8.1)
        self.assertEqual(review["hook"], 8.5)
        self.assertEqual(len(review["weaknesses"]), 3)
        self.assertIn("Clarify the final transition.", review["weaknesses"])
        self.assertTrue(any(item.startswith("Verify source support:") for item in review["weaknesses"]))
        self.assertTrue(any(item.startswith("Remove repeated idea:") for item in review["weaknesses"]))
        self.assertEqual(len(pool.calls), 1)
        account_number, task_key, title, prompt, schema = pool.calls[0]
        self.assertEqual(account_number, 1)
        self.assertTrue(task_key.endswith(":engagement-review:v1:2"))
        self.assertIn("engagement re-review 2", title.lower())
        self.assertIn("REVISED NARRATION:", prompt)
        self.assertIn("substantive report", prompt)
        self.assertIn("unsupported_claims", schema["required"])
        self.assertIn("repeated_ideas", schema["required"])


class NarrationIntegrityTests(unittest.TestCase):
    def test_flags_incomplete_question_spliced_to_new_financial_section(self):
        broken = (
            "The question is whether we are racing toward something that "
            "The financial strain of the AI race is already reshaping the industry."
        )
        issues = longform_pipeline.narration_integrity_issues(broken)
        self.assertTrue(issues)
        self.assertIn("continuation splice", issues[0].lower())

    def test_flags_sentence_ending_with_a_dangling_clause(self):
        issues = longform_pipeline.narration_integrity_issues(
            "The result depends on several factors because."
        )
        self.assertTrue(any("incomplete sentence" in item.lower() for item in issues))

    def test_accepts_a_complete_question_followed_by_a_new_section(self):
        narration = (
            "Are we racing toward a meaningful goal, or simply trying to keep up? "
            "The financial strain of the AI race is already reshaping the industry."
        )
        self.assertEqual(longform_pipeline.narration_integrity_issues(narration), [])

    def test_does_not_treat_a_publisher_name_as_a_splice(self):
        narration = (
            "The report that The Verge published on Monday explains several "
            "different competitions in the AI industry."
        )
        self.assertEqual(longform_pipeline.narration_integrity_issues(narration), [])

    def test_saved_broken_narration_is_rejected_before_scene_render(self):
        package = {
            "title": "A broken story",
            "description": "A documentary description.",
            "tags": ["AI"],
            "narration": (
                "The question is whether we are racing toward something that "
                "The financial strain of the AI race is already reshaping the industry."
            ),
        }
        with self.assertRaisesRegex(RuntimeError, "Saved narration rejected before rendering"):
            longform_pipeline.build_render_script(
                "broken-test", {}, [], package, {}
            )


class LongformJobIdIsolationTests(unittest.TestCase):
    def test_private_qa_job_id_does_not_claim_real_scheduled_slot(self):
        target = datetime(2026, 12, 26, 7, 0, tzinfo=timezone.utc)
        production = longform_pipeline.make_job_id("astrotobby", "10:00", target)
        qa = longform_pipeline.make_job_id(
            "astrotobby", "10:00", target,
            quality_check_only=True, run_id="51741774962",
        )
        self.assertEqual(production, "20261226_astrotobby_1000")
        self.assertEqual(qa, "qa_51741774962_20261226_astrotobby_1000")
        self.assertNotEqual(qa, production)

    def test_private_qa_without_github_run_id_still_gets_distinct_namespace(self):
        target = datetime(2026, 12, 26, 7, 0, tzinfo=timezone.utc)
        qa = longform_pipeline.make_job_id(
            "astrotobby", "10:00", target, quality_check_only=True
        )
        self.assertTrue(qa.startswith("qa_local-"))
        self.assertIn("_20261226_astrotobby_1000", qa)


class LongformDurationGateTests(unittest.TestCase):
    def test_exactly_five_minutes_passes(self):
        self.assertEqual(longform_pipeline.validate_longform_duration(300), 300)

    def test_under_five_minutes_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, r"300s \(5 minutes\) minimum required"):
            longform_pipeline.validate_longform_duration(299.9)

    def test_exactly_ten_minutes_passes(self):
        self.assertEqual(longform_pipeline.validate_longform_duration(600), 600)

    def test_over_ten_minutes_is_rejected(self):
        with self.assertRaisesRegex(RuntimeError, r"600s \(10 minutes\) maximum allowed"):
            longform_pipeline.validate_longform_duration(600.1)

    def test_sentence_trim_brings_an_overlong_script_under_the_ten_minute_cap(self):
        sentences = [
            f"Documented development number {index} changed the production timeline for the hardware team."
            for index in range(1, 220)
        ]
        narration = " ".join(sentences)
        self.assertGreater(longform_pipeline.estimate_narration_seconds(narration), 600)
        fitted = longform_pipeline.fit_narration_to_duration_cap(narration)
        self.assertLessEqual(
            longform_pipeline.estimate_narration_seconds(fitted),
            longform_pipeline.MAX_LONGFORM_DURATION_SECONDS - longform_pipeline.DURATION_CAP_SAFETY_SECONDS,
        )
        self.assertGreaterEqual(longform_pipeline.narration_word_count(fitted), longform_pipeline.MIN_LONGFORM_WORDS)
        self.assertTrue(fitted.endswith("."))
        self.assertNotEqual(fitted, narration)
        self.assertFalse(fitted.endswith("hardware team"))

    def test_duration_fit_fails_closed_when_trimming_would_break_the_five_minute_floor(self):
        narration = " ".join(
            f"Documented fact {index} stays inside a complete sentence."
            for index in range(1, 160)
        )
        self.assertGreaterEqual(longform_pipeline.narration_word_count(narration), 1000)
        with self.assertRaisesRegex(RuntimeError, "5-minute|1,000-word|minimum|cannot be shortened"):
            longform_pipeline.fit_narration_to_duration_cap(narration, max_seconds=120)


class PrivateQualityCheckPackageTests(unittest.TestCase):
    def _payload(self, word_count=1000):
        return {
            "channel": "astrotobby",
            "lead": {"title": "A verified story", "url": "https://apnews.com/example"},
            "sources": [
                {"publisher": "Associated Press", "title": "Report one", "url": "https://apnews.com/example"},
                {"publisher": "CBS News", "title": "Report two", "url": "https://cbsnews.com/example"},
                {"publisher": "Academy of Motion Picture Arts and Sciences", "title": "Official profile", "url": "https://oscars.org/example"},
            ],
            "package": {
                "title": "A verified documentary story",
                "description": "A concise, source-grounded documentary episode.",
                "tags": ["Film", "Cinema", "Actor", "Director", "Hollywood", "Awards", "History", "Documentary", "Culture", "Entertainment"],
                "narration": " ".join(["documented"] * word_count),
            },
        }

    def test_private_qa_package_loads_and_recounts_narration(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "qa.json"
            path.write_text(json.dumps(self._payload()), encoding="utf-8")
            lead, sources, package = longform_pipeline.load_private_quality_check_package(path, "astrotobby")
        self.assertEqual(lead["title"], "A verified story")
        self.assertEqual(len(sources), 3)
        self.assertEqual(package["word_count"], 1000)
        self.assertEqual(package["model"], "manual source-grounded QA package")
        self.assertIsNone(package["promotion"])

    def test_private_qa_package_rejects_too_short_narration(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "qa.json"
            path.write_text(json.dumps(self._payload(word_count=999)), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "expected 1,000-2,200"):
                longform_pipeline.load_private_quality_check_package(path, "astrotobby")

    def test_private_qa_package_accepts_paragraph_formatted_narration(self):
        payload = self._payload()
        payload["package"]["narration"] = (
            " ".join(["documented"] * 500)
            + "\n\n"
            + " ".join(["documented"] * 500)
        )
        with TemporaryDirectory() as folder:
            path = Path(folder) / "qa.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            _, _, package = longform_pipeline.load_private_quality_check_package(path, "astrotobby")
        self.assertEqual(package["word_count"], 1000)
        self.assertIn("\n\n", package["narration"])

    def test_private_qa_package_still_rejects_brand_names_in_narration(self):
        payload = self._payload()
        payload["package"]["narration"] = "Astro Tobby " + payload["package"]["narration"]
        with TemporaryDirectory() as folder:
            path = Path(folder) / "qa.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "creator/channel branding"):
                longform_pipeline.load_private_quality_check_package(path, "astrotobby")

    def test_private_qa_package_requires_three_independent_publishers(self):
        payload = self._payload()
        payload["sources"][2]["publisher"] = "CBS News"
        with TemporaryDirectory() as folder:
            path = Path(folder) / "qa.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            with self.assertRaisesRegex(RuntimeError, "three distinct publishers"):
                longform_pipeline.load_private_quality_check_package(path, "astrotobby")

class FootageBriefTests(unittest.TestCase):
    def setUp(self):
        generate_video._reset_gemini_key_pool_state()
        self.cfg = copy.deepcopy(load_config())
        self.cfg["visuals"]["scenes"] = 7
        self.cfg["script"]["target_seconds"] = 40
        self._footage_patches = [
            patch.object(generate_video, "_search_cache", {}),
            patch.object(generate_video, "_coverr_empty_searches", set()),
            patch.object(generate_video, "_coverr_live_queries_this_run", set()),
            patch.object(generate_video, "_coverr_scene_live_searches", 0),
            patch.object(generate_video, "_coverr_request_counts", {}),
            patch.object(generate_video, "_coverr_blocked_key_fingerprints", set()),
            patch.object(generate_video, "_commons_empty_video_searches", set()),
            patch.object(generate_video, "_commons_video_search_pages", {}),
            patch.object(generate_video, "_accepted_footage_sources", []),
            patch.object(generate_video, "_nasa_video_search", return_value=[]),
        ]
        for item in self._footage_patches:
            item.start()
        self.post = {
            "slug": "llm-data-centers",
            "title": "Why LLM Inference Is Changing Data Centers",
            "description": "AI companies are investing in inference infrastructure and GPU capacity.",
            "body": (
                "A data center needs efficient cooling for GPU workloads. "
                "The new model benchmarks are changing how teams deploy software. "
                "Analysts estimate a 40% increase in computing demand. "
                "That creates a workflow challenge for engineering teams."
            ),
            "url": "https://example.test/blog/llm-data-centers",
            "tags": ["AI"],
        }

    def tearDown(self):
        for item in reversed(getattr(self, "_footage_patches", [])):
            item.stop()

    def test_source_headline_prevents_ai_title_from_misclassifying_gold_story(self):
        post = {
            "title": "Global AI Markets Rebound: Nvidia, Asia, and the New Tech Landscape",
            "source_title": "Gold rebounds from one-year low as AI jitters ease",
            "description": "Gold prices recover as investors reassess technology-market volatility.",
            "body": (
                "AI jitters eased and gold, bullion, and precious-metal prices rebounded. "
                "Investors returned to commodities as the safe-haven trade cooled."
            ),
        }
        self.assertEqual(build_script.detect_topic_category(post), "finance")

    def test_gold_market_story_creates_gold_specific_footage_and_image_queries(self):
        primary, _fallback = build_script._footage_brief(
            "Gold rebounds as investors buy bullion and precious metals.", "finance", "HOOK"
        )
        self.assertIn("gold bullion", primary)
        queries = generate_video._contextual_fallback_queries(
            {"broll": "person using smartphone app", "fallback": "content creator video editing"},
            "Global AI Markets Rebound: Gold rebounds from one-year low as AI jitters ease",
        )
        self.assertIn("gold bullion bars", queries)
        commons_queries = generate_video._commons_search_queries({
            "topic_context": "Global AI Markets Rebound: Gold rebounds from one-year low as AI jitters ease",
            "broll": "person using smartphone app",
            "fallback": "content creator video editing",
        })
        self.assertIn("gold bullion bars", commons_queries)
        self.assertIn("gold commodities trading", commons_queries)

    def test_human_collaboration_scene_uses_broad_licensed_visual_fallback(self):
        title = (
            "SAP Considers 10,000 Job Cuts in Major AI Pivot "
            "German software major SAP weighs cutting at least 10,000 jobs in AI push"
        )
        meta = {
            "broll": "content creator video editing human collaboration",
            "fallback": "software developer laptop human collaboration",
        }
        queries = generate_video._contextual_fallback_queries(meta, title)
        self.assertEqual(queries[:3], [
            "office workers collaborating",
            "team meeting around laptop",
            "coworkers working together in office",
        ])

        asset = Path("/tmp/collaboration-contextual.jpg")
        source = {"id": "wikimedia-commons:collaboration-asset", "provider": "Wikimedia Commons"}
        prompt = (
            "human and robot collaboration, warm natural light, editorial photography, "
            "across meta struggle, scene_type:PAYOFF|kb:pull_back|dur:1.30|"
            "broll:content creator video editing human collaboration|"
            "fallback:software developer laptop human collaboration"
        )
        with (
            patch.object(generate_video, "_fetch_video_asset", return_value=(None, None)),
            patch.object(generate_video, "_fetch_openverse_scene", return_value=(None, None)),
            patch.object(generate_video, "_fetch_commons_scene", side_effect=[
                (None, None), (asset, source),
            ]) as commons,
            patch.object(generate_video.requests, "get",
                         side_effect=AssertionError("unavailable generated-image fallback must not be needed")),
        ):
            result_asset, _meta, provenance = generate_video._fetch_scene(
                26, prompt, 1920, 1080, "sap-workforce-story", None,
                set(), set(), set(), "horizontal", title,
            )

        self.assertEqual(result_asset, asset)
        self.assertEqual(provenance, source)
        self.assertEqual(commons.call_count, 2)
        self.assertEqual(commons.call_args_list[1].args[1]["broll"],
                         "office workers collaborating")

    def test_golden_opportunity_does_not_trigger_gold_bullion_footage(self):
        primary, fallback = build_script._footage_brief(
            "The company sees a golden opportunity to expand AI infrastructure.",
            "general_ai",
            "EXPLAIN",
        )
        self.assertNotIn("gold bullion", primary.lower())
        self.assertNotIn("gold bullion", fallback.lower())

    def test_scene_fallback_creates_unique_original_art_when_external_services_fail(self):
        class PaymentRequired:
            status_code = 402
            content = b""

        with TemporaryDirectory() as temporary_dir:
            output_dir = Path(temporary_dir)
            prompt = (
                "AI hardware, scene_type:EXPLAIN|kb:pan_right|dur:1.10|"
                "broll:data center server room|fallback:data center servers"
            )
            with (
                patch.dict("os.environ", {"AI_GEMS_LONGFORM_REQUIRE_MOTION": ""}),
                patch.object(generate_video, "OUT", output_dir),
                patch.object(
                    generate_video, "_visual_run_identity",
                    return_value="test-run-fixed-visual-art",
                ),
                patch.object(generate_video, "_fetch_video_asset", return_value=(None, None)),
                patch.object(generate_video, "_fetch_openverse_scene", return_value=(None, None)),
                patch.object(generate_video, "_fetch_commons_scene", return_value=(None, None)),
                patch.object(generate_video, "POLLINATIONS_ATTEMPTS", 1),
                patch.object(generate_video.requests, "get", return_value=PaymentRequired()),
            ):
                first_path, _first_meta, first_source = generate_video._fetch_scene(
                    23, prompt, 1920, 1080, "nvidia-sample", None,
                    set(), set(), set(), "horizontal",
                    "Asia made a big AI bet on Nvidia and semiconductor supply chains",
                )
                second_path, _second_meta, second_source = generate_video._fetch_scene(
                    24, prompt, 1920, 1080, "nvidia-sample", None,
                    set(), set(), set(), "horizontal",
                    "Asia made a big AI bet on Nvidia and semiconductor supply chains",
                )

            from PIL import Image
            with Image.open(first_path) as image:
                self.assertEqual(image.size, (1920, 1080))
                sample_points = [(30, 30), (960, 540), (1880, 1040), (1400, 260)]
                self.assertGreaterEqual(len({image.getpixel(point) for point in sample_points}), 3)
            with Image.open(second_path) as image:
                self.assertEqual(image.size, (1920, 1080))
            self.assertTrue(first_path.stat().st_size > 10_000)
            self.assertTrue(second_path.stat().st_size > 10_000)
            self.assertEqual(first_source["provider"], "Original editorial artwork")
            self.assertEqual(second_source["provider"], "Original editorial artwork")
            self.assertNotEqual(first_source["id"], second_source["id"])
            first_hashes = generate_video._visual_hashes(first_path)
            second_hashes = generate_video._visual_hashes(second_path)
            self.assertNotEqual(first_hashes, second_hashes)
            self.assertIsNone(generate_video._find_visual_duplicate(
                second_hashes,
                [{"id": first_source["id"], "visual_hashes": first_hashes}],
            ))

    def test_same_scene_fallback_is_unique_across_workflow_reruns(self):
        class PaymentRequired:
            status_code = 402
            content = b""

        with TemporaryDirectory() as temporary_dir:
            output_dir = Path(temporary_dir)
            prompt = (
                "AI hardware, scene_type:EXPLAIN|kb:pan_right|dur:1.10|"
                "broll:data center server room|fallback:data center servers"
            )
            common_patches = (
                patch.object(generate_video, "OUT", output_dir),
                patch.object(generate_video, "_fetch_video_asset", return_value=(None, None)),
                patch.object(generate_video, "_fetch_openverse_scene", return_value=(None, None)),
                patch.object(generate_video, "_fetch_commons_scene", return_value=(None, None)),
                patch.object(generate_video, "POLLINATIONS_ATTEMPTS", 1),
                patch.object(generate_video.requests, "get", return_value=PaymentRequired()),
            )
            with (
                common_patches[0],
                common_patches[1],
                common_patches[2],
                common_patches[3],
                common_patches[4],
                common_patches[5],
            ):
                with patch.dict(os.environ, {"GITHUB_RUN_ID": "run-visual-100", "GITHUB_RUN_ATTEMPT": "1"}):
                    first_path, _first_meta, first_source = generate_video._fetch_scene(
                        23, prompt, 1920, 1080, "same-publication-slot", None,
                        set(), set(), set(), "horizontal",
                        "Asia made a big AI bet on Nvidia and semiconductor supply chains",
                    )
                    first_hashes = generate_video._visual_hashes(first_path)
                with patch.dict(os.environ, {"GITHUB_RUN_ID": "run-visual-101", "GITHUB_RUN_ATTEMPT": "1"}):
                    second_path, _second_meta, second_source = generate_video._fetch_scene(
                        23, prompt, 1920, 1080, "same-publication-slot", None,
                        set(), set(), set(), "horizontal",
                        "Asia made a big AI bet on Nvidia and semiconductor supply chains",
                    )
                    second_hashes = generate_video._visual_hashes(second_path)

            self.assertNotEqual(first_source["id"], second_source["id"])
            self.assertNotEqual(first_hashes, second_hashes)
            self.assertIsNone(generate_video._find_visual_duplicate(
                second_hashes,
                [{"id": first_source["id"], "visual_hashes": first_hashes}],
            ))

    def test_nvidia_data_center_scene_uses_server_rack_licensed_fallbacks(self):
        title = "Asia made a big AI bet on Nvidia. What happens now?"
        meta = {
            "broll": "data center server room over-the-shoulder action, hands interacting with technology",
            "fallback": "data center servers over-the-shoulder action, hands interacting with technology",
        }
        queries = generate_video._contextual_fallback_queries(meta, title)
        self.assertEqual(queries[:3], [
            "server rack aisle",
            "data center interior",
            "semiconductor wafer fabrication",
        ])

        asset = Path("/tmp/nvidia-data-center-contextual.jpg")
        source = {"id": "wikimedia-commons:data-center-asset", "provider": "Wikimedia Commons"}
        prompt = (
            "city skyline with AI infrastructure overlay, aerial cinematic shot, "
            "technological massive single, scene_type:EXPLAIN|kb:pan_right|dur:1.10|"
            "broll:data center server room over-the-shoulder action, hands interacting with technology|"
            "fallback:data center servers over-the-shoulder action, hands interacting with technology"
        )
        with (
            patch.object(generate_video, "_fetch_video_asset", return_value=(None, None)),
            patch.object(generate_video, "_fetch_openverse_scene", return_value=(None, None)),
            patch.object(generate_video, "_fetch_commons_scene", side_effect=[
                (None, None), (asset, source),
            ]) as commons,
            patch.object(generate_video.requests, "get",
                         side_effect=AssertionError("unavailable generated-image fallback must not be needed")),
        ):
            result_asset, _meta, provenance = generate_video._fetch_scene(
                23, prompt, 1920, 1080, "nvidia-data-center-story", None,
                set(), set(), set(), "horizontal", title,
            )

        self.assertEqual(result_asset, asset)
        self.assertEqual(provenance, source)
        self.assertEqual(commons.call_count, 2)
        self.assertEqual(commons.call_args_list[1].args[1]["broll"], "server rack aisle")

    def test_anaphoric_cooling_scene_inherits_the_prior_narration_subject(self):
        previous = (
            "Meanwhile cooling systems are designed to handle the heat generated by AI processors, "
            "with refrigeration units operating around the clock."
        )
        current = "These systems are not just engineering marvels; they are economic lifelines."
        resolved = build_script._scene_visual_context(current, previous)
        primary, fallback = build_script._footage_brief(resolved, "general_ai", "EXPLAIN")
        self.assertEqual(primary, "data center cooling")
        self.assertEqual(fallback, "industrial refrigeration technician")

    def test_cooling_scene_beat_drives_stock_and_commons_video_searches(self):
        meta = {
            "broll": "data center cooling",
            "fallback": "industrial refrigeration technician",
            "beat": (
                "These systems are not just engineering marvels; they are economic lifelines, "
                "ensuring processing power remains available."
            ),
        }
        stock = generate_video._contextual_fallback_queries(meta, "The AI Race: Who's Winning and Why It Matters")
        self.assertEqual(stock[:8], [
            "data center cooling equipment",
            "industrial chiller maintenance",
            "server room HVAC cooling",
            "technician servicing refrigeration unit",
            "industrial cooling tower",
            "liquid cooling data center",
            "data center cooling infrastructure",
            "industrial refrigeration plant",
        ])
        self.assertEqual(
            generate_video._commons_video_search_queries(meta, "The AI Race: Who's Winning and Why It Matters"),
            ["data center cooling", "industrial chiller", "cooling tower", "server room cooling", "HVAC"],
        )

    def test_microchip_scene_uses_broader_licensed_technology_fallbacks(self):
        title = "Meta's Smart Glasses Sales Are Banned in the Netherlands"
        meta = {
            "broll": "computer microchip macro over-the-shoulder action, hands interacting with technology",
            "fallback": "software developer laptop over-the-shoulder action, hands interacting with technology",
        }
        queries = generate_video._contextual_fallback_queries(meta, title)
        self.assertEqual(queries[:8], [
            "microchip manufacturing",
            "semiconductor wafer production",
            "circuit board assembly",
            "electronics engineer working",
            "computer hardware components",
            "electronics factory production",
            "microprocessor close up",
            "computer chip factory",
        ])

        commons = generate_video._commons_video_search_queries(meta, title)
        self.assertEqual(
            commons,
            ["computer", "electronics", "computer hardware", "robotics", "semiconductor"],
        )

    def test_explicit_software_engineering_scenes_get_expanded_queries(self):
        title = "Inside Adalat AI: How Code Is Clearing India's 50 Million Case Backlog"
        meta = {
            "broll": "software developer writing code at workstation with multiple monitors",
            "fallback": "programmer testing a legal case management application",
        }
        stock = generate_video._contextual_fallback_queries(meta, title)
        self.assertEqual(stock[:8], [
            "software developer coding",
            "computer programmer working",
            "computer workstation monitors",
            "software engineering office",
            "computer monitor programming",
            "robotics laboratory",
            "technology office workers",
            "electronics engineering lab",
        ])
        commons = generate_video._commons_video_search_queries(meta, title)
        self.assertEqual(
            commons,
            ["computer", "programming", "robotics", "electronics", "artificial intelligence"],
        )

    def test_wearable_scene_uses_smart_glasses_and_ar_footage_queries(self):
        title = "Meta's Smart Glasses Sales Are Banned in the Netherlands"
        meta = {
            "broll": "person wearing smart glasses close-up camera recording activity",
            "fallback": "wearable camera technology over-the-shoulder action",
        }
        queries = generate_video._contextual_fallback_queries(meta, title)
        self.assertEqual(queries[:8], [
            "smart glasses wearable technology",
            "person wearing smart glasses",
            "augmented reality glasses",
            "wearable camera technology",
            "camera glasses close up",
            "electronics testing wearable devices",
            "wearable technology development",
            "smart glasses camera lens",
        ])

        commons = generate_video._commons_video_search_queries(meta, title)
        self.assertEqual(
            commons,
            ["smart glasses", "wearable technology", "augmented reality", "camera", "virtual reality"],
        )

    def test_weak_transaction_mention_does_not_misclassify_story_as_finance(self):
        post = {
            "title": "A Museum Opens a New Public Gallery",
            "source_title": "Museum Opens New Public Gallery",
            "description": "The gallery adds several new exhibits.",
            "body": "The transaction was discussed briefly in one paragraph.",
        }
        self.assertEqual(build_script.detect_topic_category(post), "general_ai")

    def test_red_cross_property_story_is_classified_and_illustrated_as_government(self):
        post = {
            "slug": "red-cross-headquarters-sale",
            "title": "Democrats Vow to Block Reported Sale of Historic Red Cross HQ to Trump's Library Foundation",
            "source_title": "Top Democrats vow to stop reported plans to sell historic Red Cross HQ to Trump's library foundation",
            "description": "The landmarked federal headquarters in Washington is at the center of a legal dispute.",
            "body": (
                "The American Red Cross says federal law keeps its historic headquarters in federal ownership. "
                "The General Services Administration manages the property and congressional leaders are reviewing "
                "the reported plan. The landmarked building sits near the White House and National Mall."
            ),
            "url": "https://example.test/red-cross-headquarters",
        }
        self.assertEqual(build_script.detect_topic_category(post), "government")
        primary, fallback = build_script._footage_brief(
            "The Red Cross says its historic headquarters remains federal property under federal law.",
            "government",
            "EXPLAIN",
        )
        self.assertIn("red cross headquarters", primary.lower())
        self.assertNotIn("commodity", primary.lower())
        self.assertNotIn("bullion", fallback.lower())
        prompts = build_script.make_scenes(post, self.cfg, narration=(
            "The American Red Cross says federal law keeps its historic headquarters in federal ownership. "
            "Congressional leaders are reviewing the reported plan. "
        ) * 12)
        self.assertTrue(all("market" not in prompt.lower() and "bullion" not in prompt.lower()
                            for prompt in prompts))
    def test_topic_classifier_uses_word_boundaries_and_detects_elevator_industry(self):
        post = {
            "title": "The Looming Shortage of Wizard Elevator Mechanics",
            "description": "Why lift technicians are difficult to recruit and retain.",
            "body": (
                "Maintaining aging elevators requires experienced mechanics. "
                "AI monitoring can help, but it cannot replace a trained technician. "
                "Maintenance delays affect high-rise residents."
            ),
        }
        self.assertEqual(build_script.detect_topic_category(post), "infrastructure")

    def test_elevator_story_generates_relevant_scene_searches(self):
        post = {
            "slug": "elevator-mechanics-shortage",
            "title": "The Looming Shortage of Wizard Elevator Mechanics",
            "source_title": "Why is there a shortage of wizard elevator mechanics?",
            "description": "The shortage of trained lift mechanics is worsening.",
            "body": (
                "Elevator technicians repair hydraulic cylinders, service lift doors, "
                "inspect machine rooms and train apprentices."
            ),
            "url": "https://example.test/elevator-mechanics",
        }
        prompts = build_script.make_scenes(post, self.cfg)
        self.assertTrue(any("elevator" in prompt.lower() or "lift" in prompt.lower()
                            for prompt in prompts))
        self.assertFalse(any("software developer laptop" in prompt.lower()
                             for prompt in prompts))

    def test_entertainment_award_and_fashion_terms_use_relevant_footage(self):
        award, _fallback = build_script._footage_brief(
            "Gotham Awards winners and nominees accept trophies at the ceremony.",
            "entertainment",
            "EXPLAIN",
        )
        fashion, _fallback = build_script._footage_brief(
            "Fashion Awards red carpet runway designers and couture.",
            "entertainment",
            "EXPLAIN",
        )
        self.assertIn("film awards ceremony", award)
        self.assertIn("fashion awards red carpet", fashion)
        self.assertNotIn("AI video generation", fashion)
        self.assertNotIn("digital invoice", fashion)

    def test_film_biography_prefers_film_visuals_despite_jazz_in_later_body(self):
        post = {
            "slug": "clint-eastwood-career",
            "title": "Clint Eastwood Dies at 96: The Career Behind the Tough-Guy Image",
            "source_title": (
                "Clint Eastwood, tough-guy movie star and Oscar-winning director, dies at 96"
            ),
            "description": (
                "A six-decade career that moved from television Westerns to modern cinema. "
                "The actor became an enduring filmmaker."
            ),
            "body": (
                "Eastwood became an international movie star and directed acclaimed films. "
                "His later work included Westerns and crime dramas. He also had a lifelong "
                "interest in music, jazz and piano."
            ),
            "url": "https://example.test/clint-eastwood-career",
            "tags": ["entertainment"],
        }
        self.assertEqual(build_script.detect_topic_category(post), "entertainment")
        self.assertEqual(build_script._entertainment_media_focus(post), "film")

        establish_beat = (
            "A vast landscape. The most important part of his career was what came after "
            "the tough-guy image had made him famous."
        )
        focus = build_script._entertainment_media_focus(post, establish_beat)
        self.assertEqual(focus, "film")
        primary, fallback = build_script._footage_brief(
            establish_beat, "entertainment", "ESTABLISH", media_focus=focus
        )
        self.assertTrue(
            any(term in primary.lower() for term in ("film", "western", "actor", "movie"))
        )
        self.assertTrue(
            any(term in fallback.lower() for term in ("film", "western", "actor", "movie"))
        )
        self.assertNotIn("music", primary.lower())
        self.assertNotIn("concert", fallback.lower())

        narration = (
            "Clint Eastwood began as a television actor and became an international star "
            "through Western films. His movie roles led to a long career as a director. "
            "He made films about violence, memory and regret. His work behind the camera "
            "changed how audiences understood his screen persona. " * 8
            + "Music was also important to him. He loved jazz and played piano as a teenager."
        )
        prompts = build_script.make_scenes(post, self.cfg, narration=narration)
        self.assertNotIn("music producer at a professional recording console", prompts[0])
        self.assertNotIn("artist recording vocals into a studio microphone", prompts[1])
        self.assertNotIn("live concert crowd and stage lighting", prompts[1])
        self.assertIn("film production camera on a professional set", prompts[0])
        self.assertIn("actor rehearsing a scene on a classic Western film set", prompts[1])

    def test_film_biography_switches_to_music_visuals_for_a_jazz_scene(self):
        post = {
            "title": "Clint Eastwood Dies at 96: The Career Behind the Tough-Guy Image",
            "source_title": "Clint Eastwood, tough-guy movie star and Oscar-winning director, dies at 96",
            "description": "The actor became an enduring filmmaker.",
        }
        jazz_beat = (
            "Music was already a part of his life. He played piano and kept a lifelong "
            "interest in jazz."
        )
        self.assertEqual(build_script._entertainment_media_focus(post, jazz_beat), "music")
        primary, fallback = build_script._footage_brief(
            jazz_beat, "entertainment", "EXPLAIN",
            media_focus=build_script._entertainment_media_focus(post, jazz_beat),
        )
        self.assertTrue(any(term in primary.lower() for term in ("music", "jazz", "piano", "studio")))
        self.assertTrue(any(term in fallback.lower() for term in ("music", "concert", "record", "studio")))

    def test_entertainment_repeated_queries_keep_category_relevant_visuals(self):
        cfg = copy.deepcopy(self.cfg)
        cfg["visuals"]["scenes"] = 10
        post = {
            "slug": "gotham-awards-2026",
            "title": "Gotham Awards 2026 Winners and Fashion Awards Red Carpet",
            "description": "Independent film awards, nominees, winners, fashion and culture.",
            "body": (
                "The Gotham Awards celebrate independent film, actors, directors and winners. "
                "The Fashion Awards bring designers, couture and red carpet style together."
            ),
            "url": "https://example.test/gotham-awards-2026",
            "tags": ["entertainment"],
        }
        narration = (
            "At the 2026 Gotham Awards, 40 nominees and 12 winners celebrate independent "
            "film, actors, directors and red carpet fashion. The Fashion Awards bring designers "
            "and couture to the stage. "
        ) * 18

        self.assertEqual(build_script.detect_topic_category(post), "entertainment")
        prompts = build_script.make_scenes(post, cfg, narration=narration)
        brolls = [
            prompt.split("|broll:", 1)[1].split("|", 1)[0]
            for prompt in prompts
            if "|broll:" in prompt
        ]
        self.assertTrue(brolls)
        off_topic = (
            "programmer typing code", "data center server racks", "computer microchip macro",
            "robotic arm factory", "analytics dashboard screen", "circuit board close up",
            "network cables server room", "digital invoice video production pricing",
            "AI video generation interface",
        )
        self.assertFalse(
            [query for query in brolls if any(term.lower() in query.lower() for term in off_topic)],
            brolls,
        )
        data_prompts = [prompt for prompt in prompts if "scene_type:DATA" in prompt]
        self.assertTrue(data_prompts)
        self.assertTrue(all("award-season results display" in prompt for prompt in data_prompts))
        self.assertFalse(any("sci-fi interface" in prompt for prompt in data_prompts))

    def test_red_cross_contextual_search_prioritizes_relevant_civic_images(self):
        queries = generate_video._contextual_fallback_queries(
            {"broll": "commodity trading floor", "fallback": "gold bullion bars"},
            "Democrats Vow to Block Reported Sale of Historic Red Cross HQ to Trump's Library Foundation",
        )
        self.assertEqual(queries[:3], [
            "American Red Cross headquarters Washington DC",
            "historic federal buildings Washington DC",
            "US Capitol exterior Washington DC",
        ])

    def test_red_cross_original_artwork_uses_government_building_motif(self):
        with TemporaryDirectory() as temporary_dir:
            destination = Path(temporary_dir) / "civic-fallback.jpg"
            source = generate_video._render_original_editorial_visual(
                destination, 1280, 720, "red-cross-headquarters", 4, "horizontal",
                {"broll": "commodity trading floor", "fallback": "gold bullion bars"},
                "Historic Red Cross headquarters federal property dispute in Washington DC",
            )
            self.assertEqual(source["theme"], "government")
            self.assertEqual(source["title"], "Public Property")
            self.assertTrue(destination.is_file())
    def test_commons_context_adds_story_specific_elevator_queries(self):
        queries = generate_video._commons_search_queries({
            "topic_context": "The Looming Shortage of Wizard Elevator Mechanics",
            "broll": "software developer laptop",
            "fallback": "data center servers",
        })
        self.assertIn("elevator mechanic", queries)
        self.assertIn("elevator maintenance", queries)

    def test_scene_metadata_contains_concrete_footage_queries(self):
        prompts = build_script.make_scenes(self.post, self.cfg)
        self.assertEqual(len(prompts), self.cfg["visuals"]["scenes"])
        self.assertTrue(all("|broll:" in prompt and "|fallback:" in prompt for prompt in prompts))
        # A technology story should search visible computing infrastructure, not a
        # broad article title or generic scenery.
        self.assertTrue(any("data center" in prompt or "software developer" in prompt
                            for prompt in prompts))
        self.assertFalse(any("theme:" in prompt for prompt in prompts))

    def test_real_world_concepts_override_generic_ai_filler(self):
        primary, fallback = build_script._footage_brief(
            "A smart thermostat learns from an intelligent environment.", "general_ai", "EXPLAIN"
        )
        self.assertEqual(primary, "smart home thermostat")
        self.assertNotEqual(primary, fallback)

    def test_renderer_parses_scene_brief_and_stat(self):
        prompt = (
            "test prompt, scene_type:DATA|kb:static|dur:1.20"
            "|broll:financial data charts screen|fallback:business analytics dashboard"
            "|stat:Revenue increased by 42 percent"
        )
        meta = generate_video._parse_scene_meta(prompt)
        self.assertEqual(meta["scene_type"], "DATA")
        self.assertEqual(meta["broll"], "financial data charts screen")
        self.assertEqual(meta["fallback"], "business analytics dashboard")
        self.assertEqual(meta["stat"], "Revenue increased by 42 percent")

    def test_coverr_search_query_drops_headline_fluff_and_keeps_concrete_broll(self):
        query = generate_video._coverr_search_query(
            "ftc sues roblox allegedly misleading software developer laptop dramatic close-up, fast movement",
            "ftc sues roblox allegedly misleading technology office team dramatic close-up, fast movement",
        )
        self.assertEqual(query, "software developer laptop")
        self.assertEqual(
            generate_video._coverr_search_query("cinematic data center servers close-up", "server room"),
            "data center servers",
        )
        self.assertEqual(
            generate_video._coverr_search_query("", "software developer laptop over-the-shoulder action"),
            "software developer laptop",
        )

    def test_coverr_search_variants_broaden_without_combining_primary_and_fallback(self):
        variants = generate_video._coverr_search_variants(
            "ftc sues roblox allegedly misleading software developer laptop dramatic close-up, fast movement",
            "ftc sues roblox allegedly misleading technology office team dramatic close-up, fast movement",
        )
        self.assertEqual(
            variants,
            ["software developer laptop", "developer laptop", "laptop", "technology office team"],
        )

    def test_coverr_search_strips_truncated_scene_style_suffixes(self):
        broll = (
            "red carpet arrivals and press photographers over-the-shoulder action, "
            "hands interacting with tec"
        )
        fallback = (
            "film awards ceremony and trophy stage over-the-shoulder action, "
            "hands interacting with technolog"
        )
        self.assertEqual(generate_video._coverr_search_query(broll), "arrivals press photographers")
        self.assertEqual(generate_video._coverr_search_query(fallback), "ceremony trophy stage")
        self.assertEqual(
            generate_video._coverr_search_variants(broll, fallback),
            ["arrivals press photographers", "press photographers", "photographers", "ceremony trophy stage"],
        )
        self.assertEqual(
            generate_video._coverr_search_query(
                "film production set with camera crew over-the-shoulder action, hands interacting with technolog"
            ),
            "production set crew",
        )

    def test_coverr_quota_exhaustion_does_not_let_pexels_starve_pixabay_fallback(self):
        pexels_candidates = [
            {
                "id": f"pexels:broken-{index}",
                "provider": "Pexels",
                "creator": f"Pexels creator {index}",
                "score": 1.03,
                "url": f"https://cdn.pexels.test/broken-{index}.mp4",
                "source_url": "https://www.pexels.com/",
                "query": "developer laptop",
            }
            for index in range(1, 9)
        ]
        pixabay_candidate = {
            "id": "pixabay:working-fallback",
            "provider": "Pixabay",
            "creator": "Pixabay creator",
            "score": 0.95,
            "url": "https://cdn.pixabay.test/working.mp4",
            "source_url": "https://pixabay.com/",
            "query": "developer laptop",
        }
        attempts = []

        def fake_download(candidate, destination, _timeout):
            attempts.append(candidate["id"])
            if candidate["provider"] == "Pexels":
                return False
            Path(destination).write_bytes(b"verified-moving-video" * 256)
            return True

        with TemporaryDirectory() as temporary_dir:
            with (
                patch.object(generate_video, "OUT", Path(temporary_dir)),
                patch.object(generate_video, "_contextual_fallback_queries", return_value=[]),
                patch.object(generate_video, "_coverr_search_variants", return_value=["developer laptop"]),
                # A Coverr 403/quota failure is normalized to an empty result by
                # the provider adapter; production must then reach other sources.
                patch.object(generate_video, "_coverr_video_search", return_value=[]),
                patch.object(generate_video, "_pexels_video_search", return_value=pexels_candidates),
                patch.object(generate_video, "_pixabay_video_search", return_value=[pixabay_candidate]),
                patch.object(generate_video, "_wikimedia_commons_video_search", return_value=[]),
                patch.object(generate_video, "_download_candidate", side_effect=fake_download),
                patch.object(generate_video, "_video_motion_score", return_value=3.4),
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(generate_video, "FOOTAGE_MAX_DOWNLOAD_ATTEMPTS", 8),
            ):
                asset, provenance = generate_video._fetch_video_asset(
                    44,
                    {"broll": "developer laptop", "fallback": ""},
                    1920, 1080, set(), set(), set(), "horizontal",
                    context_title="software developer story",
                )

        self.assertTrue(asset)
        self.assertEqual(provenance["id"], "pixabay:working-fallback")
        self.assertEqual(provenance["provider"], "Pixabay")
        self.assertEqual(attempts[:2], ["pexels:broken-1", "pixabay:working-fallback"])

    def test_video_candidate_interleaving_preserves_provider_fairness_and_rank(self):
        candidates = [
            {"id": "px-1", "provider": "Pexels", "score": 1.2},
            {"id": "px-2", "provider": "Pexels", "score": 1.1},
            {"id": "pb-1", "provider": "Pixabay", "score": 1.0},
            {"id": "cr-1", "provider": "Coverr", "score": 0.9},
            {"id": "wc-1", "provider": "Wikimedia Commons Video", "score": 0.8},
        ]
        result = generate_video._interleave_video_candidates(candidates)
        self.assertEqual(
            [item["id"] for item in result],
            ["cr-1", "px-1", "pb-1", "wc-1", "px-2"],
        )

    def test_stock_video_search_uses_story_context_fallback_queries(self):
        candidate = {
            "id": "coverr:story-context-film",
            "provider": "Coverr",
            "creator": "Test contributor",
            "score": 1.0,
            "url": "https://cdn.coverr.test/story-context.mp4",
            "source_url": "https://coverr.co/videos/story-context",
        }

        def fake_download(_candidate, destination, _timeout):
            Path(destination).write_bytes(b"moving-footage-test" * 256)
            return True

        with TemporaryDirectory() as temporary_dir:
            with (
                patch.object(generate_video, "OUT", Path(temporary_dir)),
                patch.object(
                    generate_video, "_contextual_fallback_queries",
                    return_value=["film production camera set"],
                ),
                patch.object(
                    generate_video, "_coverr_search_variants",
                    return_value=["red carpet arrivals"],
                ),
                patch.object(
                    generate_video, "_coverr_video_search",
                    side_effect=[[], [candidate]],
                ) as coverr_search,
                patch.object(generate_video, "_pexels_video_search", return_value=[]),
                patch.object(generate_video, "_pixabay_video_search", return_value=[]),
                patch.object(generate_video, "_wikimedia_commons_video_search", return_value=[]),
                patch.object(generate_video, "_download_candidate", side_effect=fake_download),
                patch.object(generate_video, "_video_motion_score", return_value=3.4),
                patch.object(generate_video, "_longform_motion_required", return_value=True),
            ):
                asset, provenance = generate_video._fetch_video_asset(
                    39,
                    {"broll": "red carpet arrivals", "fallback": ""},
                    1920, 1080, set(), set(), set(), "horizontal",
                    context_title="Clint Eastwood film story",
                )

        self.assertTrue(asset)
        self.assertEqual(provenance["id"], "coverr:story-context-film")
        self.assertIn(
            "film production camera set",
            [call.args[0] for call in coverr_search.call_args_list],
        )


    def test_commons_video_rescue_uses_short_subject_synonyms_and_keeps_motion_gate(self):
        candidate = {
            "id": "wikimedia-commons-video:wardrobe-clip",
            "provider": "Wikimedia Commons Video",
            "creator": "Wardrobe crew",
            "score": 0.9,
            "url": "https://commons.wikimedia.org/example/wardrobe.webm",
            "source_url": "https://commons.wikimedia.org/wiki/File:Wardrobe_preparation.webm",
            "title": "Wardrobe preparation.webm",
            "license": "cc0",
            "license_version": "CC0",
            "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        }
        searched = []

        def fake_commons_search(query, *_args, **_kwargs):
            searched.append(query)
            return [candidate] if query == "wardrobe" else []

        def fake_download(_candidate, destination, _timeout):
            Path(destination).write_bytes(b"moving-real-world-video" * 256)
            return True

        meta = {
            "broll": "costume designer preparing wardrobe backstage over-the-shoulder action",
            "fallback": "film production set with camera crew",
        }
        self.assertEqual(
            generate_video._commons_video_search_queries(meta, "film awards documentary"),
            ["costume", "wardrobe"],
        )

        with TemporaryDirectory() as temporary_dir:
            with (
                patch.object(generate_video, "OUT", Path(temporary_dir)),
                patch.object(generate_video, "_contextual_fallback_queries", return_value=[]),
                patch.object(generate_video, "_coverr_search_variants", return_value=[]),
                patch.object(generate_video, "_coverr_video_search", return_value=[]),
                patch.object(generate_video, "_pexels_video_search", return_value=[]),
                patch.object(generate_video, "_pixabay_video_search", return_value=[]),
                patch.object(generate_video, "_wikimedia_commons_video_search",
                             side_effect=fake_commons_search),
                patch.object(generate_video, "_download_candidate", side_effect=fake_download),
                patch.object(generate_video, "_video_motion_score", return_value=3.5),
                patch.object(generate_video, "_longform_motion_required", return_value=True),
            ):
                asset, provenance = generate_video._fetch_video_asset(
                    70, meta, 1920, 1080, set(), set(), set(), "horizontal",
                    context_title="film awards documentary",
                )

        self.assertTrue(asset)
        self.assertEqual(provenance["id"], candidate["id"])
        self.assertEqual(provenance["motion_score"], 3.5)
        self.assertIn("costume", searched)
        self.assertIn("wardrobe", searched)

    def test_coverr_uses_unique_cached_candidates_after_both_keys_are_blocked(self):
        keys = {"COVERR_API_KEY": "coverr-blocked-one", "COVERR_API_KEY_2": "coverr-blocked-two"}
        blocked = {
            hashlib.sha256(value.encode("utf-8")).hexdigest()
            for value in keys.values()
        }
        cached = [
            {"id": "coverr:already-used", "provider": "Coverr", "url": "https://cdn.test/used.mp4"},
            {"id": "coverr:still-fresh", "provider": "Coverr", "url": "https://cdn.test/fresh.mp4"},
        ]
        with (
            patch.object(generate_video, "_search_cache", None),
            patch.object(generate_video, "_coverr_empty_searches", set()),
            patch.object(generate_video, "_coverr_blocked_key_fingerprints", blocked),
            patch.object(generate_video, "_coverr_request_counts", {}),
            patch.object(generate_video, "env", side_effect=lambda name, default=None: keys.get(name, default)),
            patch.object(generate_video, "_cache_get", return_value=cached),
            patch.object(generate_video, "requests") as requests_mock,
        ):
            result = generate_video._coverr_video_search(
                "premiere", 1920, 1080, excluded_ids={"coverr:already-used"}
            )

        self.assertEqual([item["id"] for item in result], ["coverr:still-fresh"])
        requests_mock.get.assert_not_called()

    def test_coverr_paginates_when_only_a_few_candidates_remain_fresh(self):
        class PageResponse:
            status_code = 200

            def __init__(self, page):
                self.page = page

            def json(self):
                ids = (
                    ["fresh-1", "fresh-2", "fresh-3", "fresh-4"]
                    if self.page == 0 else ["fresh-page-two"]
                )
                hits = [{
                    "id": video_id,
                    "is_premium": False,
                    "is_ai_generated": False,
                    "max_width": 1920,
                    "max_height": 1080,
                    "duration": 12,
                    "urls": {"mp4_download": f"https://cdn.test/{video_id}.mp4"},
                } for video_id in ids]
                return {"pages": 2, "hits": hits}

        with TemporaryDirectory() as temporary_dir:
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", Path(temporary_dir) / "cache.json"),
                patch.object(generate_video, "_search_cache", None),
                patch.object(generate_video, "_coverr_key_cursor", 0),
                patch.object(generate_video, "_coverr_blocked_key_fingerprints", set()),
                patch.object(generate_video, "_coverr_request_counts", {}),
                patch.object(generate_video, "_coverr_empty_searches", set()),
                patch.object(generate_video, "COVERR_SPARSE_RESULT_THRESHOLD", 12),
                patch.object(generate_video, "env", return_value="coverr-pagination-key"),
                patch.object(
                    generate_video.requests, "get",
                    side_effect=lambda *args, **kwargs: PageResponse(kwargs["params"]["page"]),
                ) as request_get,
            ):
                result = generate_video._coverr_video_search(
                    "award ceremony", 1920, 1080,
                    excluded_ids={"coverr:already-used"},
                )

        self.assertEqual(request_get.call_count, 2)
        self.assertEqual(
            [item["id"] for item in result],
            ["coverr:fresh-1", "coverr:fresh-2", "coverr:fresh-3",
             "coverr:fresh-4", "coverr:fresh-page-two"],
        )
        self.assertEqual(
            [call.kwargs["params"]["page"] for call in request_get.call_args_list],
            [0, 1],
        )

    def test_contextual_award_footage_fallbacks_include_trophy_and_audience_actions(self):
        queries = generate_video._contextual_fallback_queries(
            {
                "broll": "award ceremony trophy close-up on stage",
                "fallback": "film production set with camera crew",
            },
            "film awards documentary",
        )
        self.assertIn("award ceremony trophy presentation", queries)
        self.assertIn("award show audience applause", queries)

    def test_government_architecture_fallbacks_broaden_to_stock_friendly_queries(self):
        meta = {
            "broll": "historic landmark building restoration",
            "fallback": "federal property government building exterior",
        }
        title = "US Precision Strike on Cuba Raises Questions About War and Authority"
        queries = generate_video._contextual_fallback_queries(meta, title)
        self.assertEqual(queries[:5], [
            "government building exterior",
            "courthouse exterior",
            "city hall exterior",
            "public building exterior",
            "office building exterior",
        ])
        self.assertIn("United States Capitol building exterior", queries)
        self.assertLessEqual(len(queries), 16)

        commons = generate_video._commons_video_search_queries(meta, title)
        self.assertEqual(
            commons,
            ["government building", "courtroom", "parliament", "municipal council", "public office"],
        )

    def test_government_records_and_maps_expand_to_relevant_stock_and_commons_searches(self):
        meta = {
            "broll": "government property records and maps over-the-shoulder action",
            "fallback": "historic federal building Washington DC exterior",
        }
        title = "Federal Property Records and Government Authority"
        stock_queries = generate_video._contextual_fallback_queries(meta, title)
        self.assertIn("public records office", stock_queries)
        self.assertIn("property records documents", stock_queries)
        self.assertIn("land registry maps", stock_queries)
        self.assertIn("courtroom legal hearing", stock_queries)
        self.assertLessEqual(len(stock_queries), 16)

        commons_queries = generate_video._commons_video_search_queries(meta, title)
        self.assertEqual(
            commons_queries,
            ["public records", "land registry", "government office", "courtroom", "parliament"],
        )

    def test_commons_video_search_prefers_trophy_scene_over_generic_film_crew(self):
        queries = generate_video._commons_video_search_queries(
            {
                "broll": "award ceremony trophy close-up on stage",
                "fallback": "film production set with camera crew",
            },
            "film awards documentary",
        )
        self.assertEqual(queries, ["award ceremony", "trophy presentation"])

    def test_coverr_keeps_fresh_cache_when_provider_returns_403(self):
        class Forbidden:
            status_code = 403

        keys = {"COVERR_API_KEY": "coverr-forbidden-one", "COVERR_API_KEY_2": "coverr-forbidden-two"}
        cached = [
            {"id": "coverr:historical", "provider": "Coverr", "url": "https://cdn.test/old.mp4"},
            {"id": "coverr:cached-fresh", "provider": "Coverr", "url": "https://cdn.test/fresh.mp4"},
        ]
        with (
            patch.object(generate_video, "_search_cache", None),
            patch.object(generate_video, "_coverr_key_cursor", 0),
            patch.object(generate_video, "_coverr_blocked_key_fingerprints", set()),
            patch.object(generate_video, "_coverr_request_counts", {}),
            patch.object(generate_video, "_coverr_empty_searches", set()),
            patch.object(generate_video, "env", side_effect=lambda name, default=None: keys.get(name, default)),
            patch.object(generate_video, "_cache_get", return_value=cached),
            patch.object(generate_video.requests, "get", return_value=Forbidden()) as request_get,
        ):
            result = generate_video._coverr_video_search(
                "premiere", 1920, 1080, excluded_ids={"coverr:historical"}
            )

        self.assertEqual([item["id"] for item in result], ["coverr:cached-fresh"])
        request_get.assert_not_called()

        with (
            patch.object(generate_video, "_search_cache", {}),
            patch.object(generate_video, "_coverr_key_cursor", 0),
            patch.object(generate_video, "_coverr_blocked_key_fingerprints", set()),
            patch.object(generate_video, "_coverr_request_counts", {}),
            patch.object(generate_video, "_coverr_empty_searches", set()),
            patch.object(generate_video, "env", side_effect=lambda name, default=None: keys.get(name, default)),
            patch.object(generate_video, "_cache_get", return_value=[cached[0]]),
            patch.object(generate_video.requests, "get", return_value=Forbidden()) as forbidden_get,
        ):
            exhausted = generate_video._coverr_video_search(
                "premiere", 1920, 1080, excluded_ids={"coverr:historical"}
            )
        self.assertEqual(exhausted, [])
        self.assertEqual(forbidden_get.call_count, 2)

    def test_coverr_per_key_request_budget_uses_the_other_key(self):
        class Success:
            status_code = 200

            @staticmethod
            def json():
                return {
                    "hits": [{
                        "id": "budget-fallback",
                        "is_premium": False,
                        "is_ai_generated": False,
                        "max_width": 1920,
                        "max_height": 1080,
                        "duration": 12,
                        "urls": {"mp4_download": "https://cdn.test/budget-fallback.mp4"},
                    }]
                }

        values = {
            "COVERR_API_KEY": "budget-first-key",
            "COVERR_API_KEY_2": "budget-second-key",
        }
        first_fingerprint = hashlib.sha256(values["COVERR_API_KEY"].encode("utf-8")).hexdigest()
        with TemporaryDirectory() as temporary_dir:
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", Path(temporary_dir) / "cache.json"),
                patch.object(generate_video, "_search_cache", None),
                patch.object(generate_video, "_coverr_key_cursor", 0),
                patch.object(generate_video, "_coverr_blocked_key_fingerprints", set()),
                patch.object(
                    generate_video, "_coverr_request_counts",
                    {first_fingerprint: generate_video.COVERR_MAX_REQUESTS_PER_KEY_PER_RUN},
                ),
                patch.object(generate_video, "_coverr_empty_searches", set()),
                patch.object(generate_video, "env", side_effect=lambda name, default=None: values.get(name, default)),
                patch.object(generate_video.requests, "get", return_value=Success()) as request_get,
            ):
                result = generate_video._coverr_video_search("budgeted query", 1920, 1080)

        self.assertEqual([item["id"] for item in result], ["coverr:budget-fallback"])
        self.assertEqual(request_get.call_count, 1)
        self.assertEqual(
            request_get.call_args.kwargs["headers"]["x-api-key"],
            "budget-second-key",
        )

    def test_coverr_search_uses_free_non_ai_api_filter_and_caches_results(self):
        class FakeResponse:
            status_code = 200

            @staticmethod
            def json():
                return {
                    "hits": [
                        {
                            "id": "wide-free",
                            "title": "Engineer working with server equipment",
                            "description": "A real engineer works in a data centre.",
                            "is_premium": False,
                            "is_ai_generated": False,
                            "max_width": 1920,
                            "max_height": 1080,
                            "duration": 12.5,
                            "urls": {"mp4_download": "https://cdn.coverr.test/wide-free.mp4"},
                        },
                        {
                            "id": "premium",
                            "is_premium": True,
                            "is_ai_generated": False,
                            "max_width": 1920,
                            "max_height": 1080,
                            "duration": 12.5,
                            "urls": {"mp4_download": "https://cdn.coverr.test/premium.mp4"},
                        },
                        {
                            "id": "ai",
                            "is_premium": False,
                            "is_ai_generated": True,
                            "max_width": 1920,
                            "max_height": 1080,
                            "duration": 12.5,
                            "urls": {"mp4_download": "https://cdn.coverr.test/ai.mp4"},
                        },
                        {
                            "id": "sponsored",
                            "is_premium": False,
                            "is_ai_generated": False,
                            "is_sponsored": True,
                            "max_width": 1920,
                            "max_height": 1080,
                            "duration": 12.5,
                            "urls": {"mp4_download": "https://cdn.coverr.test/sponsored.mp4"},
                        },
                    ]
                }

        with TemporaryDirectory() as temporary_dir:
            cache_file = Path(temporary_dir) / "footage_cache.json"
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", cache_file),
                patch.object(generate_video, "_search_cache", None),
                patch.object(generate_video, "env", return_value="redacted-coverr-key"),
                patch.object(generate_video.requests, "get", return_value=FakeResponse()) as request_get,
            ):
                candidates = generate_video._coverr_video_search("data center engineer", 1920, 1080)
                cached_candidates = generate_video._coverr_video_search("data center engineer", 1920, 1080)

        self.assertEqual([item["id"] for item in candidates], ["coverr:wide-free"])
        self.assertEqual(candidates[0]["provider"], "Coverr")
        self.assertEqual(candidates[0]["url"], "https://cdn.coverr.test/wide-free.mp4")
        self.assertEqual(cached_candidates, candidates)
        self.assertEqual(request_get.call_count, 1)
        self.assertEqual(request_get.call_args.kwargs["headers"], {"x-api-key": "redacted-coverr-key"})
        params = request_get.call_args.kwargs["params"]
        self.assertEqual(params["filter"], "is_premium:false,is_ai_generated:false")
        self.assertEqual(params["urls"], "true")

    def test_coverr_empty_persistent_cache_is_refreshed(self):
        class FreshResponse:
            status_code = 200

            @staticmethod
            def json():
                return {
                    "hits": [{
                        "id": "fresh-after-empty-cache",
                        "is_premium": False,
                        "is_ai_generated": False,
                        "max_width": 1920,
                        "max_height": 1080,
                        "duration": 12,
                        "urls": {"mp4_download": "https://cdn.coverr.test/fresh-after-empty-cache.mp4"},
                    }]
                }

        query = "red carpet film footage cache refresh"
        with TemporaryDirectory() as temporary_dir:
            cache_file = Path(temporary_dir) / "cache.json"
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", cache_file),
                patch.object(generate_video, "_search_cache", None),
                patch.object(generate_video, "_coverr_key_cursor", 0),
                patch.object(generate_video, "_coverr_blocked_key_fingerprints", set()),
                patch.object(generate_video, "_coverr_empty_searches", set()),
                patch.object(generate_video, "env", return_value="coverr-empty-cache-key"),
                patch.object(generate_video.requests, "get", return_value=FreshResponse()) as request_get,
            ):
                generate_video._cache_put("coverr", query, 1920, 1080, [])
                candidates = generate_video._coverr_video_search(query, 1920, 1080)

        self.assertEqual([item["id"] for item in candidates], ["coverr:fresh-after-empty-cache"])
        request_get.assert_called_once()

    def test_coverr_empty_live_result_is_memoized_only_for_current_render(self):
        class EmptyResponse:
            status_code = 200

            @staticmethod
            def json():
                return {"hits": []}

        query = "rare empty query current-render memoization"
        with TemporaryDirectory() as temporary_dir:
            cache_file = Path(temporary_dir) / "cache.json"
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", cache_file),
                patch.object(generate_video, "_search_cache", None),
                patch.object(generate_video, "_coverr_key_cursor", 0),
                patch.object(generate_video, "_coverr_blocked_key_fingerprints", set()),
                patch.object(generate_video, "_coverr_empty_searches", set()),
                patch.object(generate_video, "env", return_value="coverr-empty-query-key"),
                patch.object(generate_video.requests, "get", return_value=EmptyResponse()) as request_get,
            ):
                first = generate_video._coverr_video_search(query, 1920, 1080)
                second = generate_video._coverr_video_search(query, 1920, 1080)

        self.assertEqual(first, [])
        self.assertEqual(second, [])
        request_get.assert_called_once()
        self.assertFalse(cache_file.exists(), "Empty Coverr results must not poison the persistent search cache")

    def test_coverr_search_fetches_a_second_page_when_first_page_is_sparse(self):
        class PageResponse:
            status_code = 200

            def __init__(self, page, video_id):
                self.page = page
                self.video_id = video_id

            def json(self):
                return {
                    "page": self.page,
                    "pages": 2,
                    "page_size": 100,
                    "total": 101,
                    "hits": [{
                        "id": self.video_id,
                        "is_premium": False,
                        "is_ai_generated": False,
                        "max_width": 1920,
                        "max_height": 1080,
                        "duration": 10,
                        "urls": {"mp4_download": f"https://cdn.coverr.test/{self.video_id}.mp4"},
                    }],
                }

        with TemporaryDirectory() as temporary_dir:
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", Path(temporary_dir) / "cache.json"),
                patch.object(generate_video, "_search_cache", None),
                patch.object(generate_video, "env", return_value="coverr-pagination-key"),
                patch.object(
                    generate_video.requests, "get",
                    side_effect=[PageResponse(0, "page-zero"), PageResponse(1, "page-one")],
                ) as request_get,
            ):
                candidates = generate_video._coverr_video_search(
                    "industrial robotics", 1920, 1080
                )

        self.assertEqual(
            [item["id"] for item in candidates],
            ["coverr:page-zero", "coverr:page-one"],
        )
        self.assertEqual(
            [call.kwargs["params"]["page"] for call in request_get.call_args_list],
            [0, 1],
        )
        self.assertTrue(all(
            call.kwargs["params"]["page_size"] == 100
            for call in request_get.call_args_list
        ))

    def test_coverr_search_pages_past_assets_blocked_by_global_history(self):
        class PageResponse:
            status_code = 200

            def __init__(self, page):
                self.page = page

            def json(self):
                if self.page == 0:
                    hits = [{
                        "id": f"used-{index}",
                        "is_premium": False,
                        "is_ai_generated": False,
                        "max_width": 1920,
                        "max_height": 1080,
                        "duration": 10,
                        "urls": {"mp4_download": f"https://cdn.coverr.test/used-{index}.mp4"},
                    } for index in range(8)]
                else:
                    hits = [{
                        "id": "unused-second-page",
                        "is_premium": False,
                        "is_ai_generated": False,
                        "max_width": 1920,
                        "max_height": 1080,
                        "duration": 10,
                        "urls": {"mp4_download": "https://cdn.coverr.test/unused-second-page.mp4"},
                    }]
                return {"page": self.page, "pages": 2, "hits": hits}

        excluded = {f"coverr:used-{index}" for index in range(8)}
        with TemporaryDirectory() as temporary_dir:
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", Path(temporary_dir) / "cache.json"),
                patch.object(generate_video, "_search_cache", None),
                patch.object(generate_video, "env", return_value="coverr-history-key"),
                patch.object(
                    generate_video.requests, "get",
                    side_effect=[PageResponse(0), PageResponse(1)],
                ) as request_get,
            ):
                candidates = generate_video._coverr_video_search(
                    "industrial automation", 1920, 1080, excluded_ids=excluded
                )

        self.assertEqual(
            [item["id"] for item in candidates],
            [f"coverr:used-{index}" for index in range(8)] + ["coverr:unused-second-page"],
        )
        self.assertEqual(
            [call.kwargs["params"]["page"] for call in request_get.call_args_list],
            [0, 1],
        )

    def test_coverr_rotates_to_second_account_when_first_is_rate_limited(self):
        class RateLimited:
            status_code = 429

        class Success:
            status_code = 200

            @staticmethod
            def json():
                return {
                    "hits": [{
                        "id": "account-two-clip",
                        "is_premium": False,
                        "is_ai_generated": False,
                        "max_width": 1920,
                        "max_height": 1080,
                        "duration": 10,
                        "urls": {"mp4_download": "https://cdn.coverr.test/account-two.mp4"},
                    }]
                }

        values = {
            "COVERR_API_KEY": "primary-test-key",
            "COVERR_API_KEY_2": "secondary-test-key",
        }
        with TemporaryDirectory() as temporary_dir:
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", Path(temporary_dir) / "cache.json"),
                patch.object(generate_video, "_search_cache", None),
                patch.object(generate_video, "_coverr_key_cursor", 0),
                patch.object(generate_video, "_coverr_blocked_key_fingerprints", set()),
                patch.object(generate_video, "env", side_effect=lambda name, default=None: values.get(name, default)),
                patch.object(generate_video.requests, "get", side_effect=[RateLimited(), Success()]) as request_get,
            ):
                candidates = generate_video._coverr_video_search("factory robotics action", 1920, 1080)

        self.assertEqual(len(candidates), 1)
        self.assertEqual(candidates[0]["id"], "coverr:account-two-clip")
        self.assertEqual(request_get.call_count, 2)
        self.assertEqual(
            [call.kwargs["headers"]["x-api-key"] for call in request_get.call_args_list],
            ["primary-test-key", "secondary-test-key"],
        )

    def test_coverr_round_robins_successful_searches_between_accounts(self):
        class Success:
            status_code = 200

            @staticmethod
            def json():
                return {"hits": []}

        values = {
            "COVERR_API_KEY": "primary-test-key",
            "COVERR_API_KEY_2": "secondary-test-key",
        }
        with TemporaryDirectory() as temporary_dir:
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", Path(temporary_dir) / "cache.json"),
                patch.object(generate_video, "_search_cache", None),
                patch.object(generate_video, "_coverr_key_cursor", 0),
                patch.object(generate_video, "env", side_effect=lambda name, default=None: values.get(name, default)),
                patch.object(generate_video.requests, "get", side_effect=[Success(), Success()]) as request_get,
            ):
                generate_video._coverr_video_search("unique search one", 1920, 1080)
                generate_video._coverr_video_search("unique search two", 1920, 1080)

        self.assertEqual(
            [call.kwargs["headers"]["x-api-key"] for call in request_get.call_args_list],
            ["primary-test-key", "secondary-test-key"],
        )

    def test_nasa_video_is_accepted_by_strict_motion_manifest(self):
        source = {
            "id": "nasa-images-video:strict-motion-test",
            "provider": "NASA Images Video",
            "media_type": "video",
            "motion_score": 2.8,
            "visual_hashes": ["nasa-video-motion-hash"],
        }
        with patch.dict(os.environ, {"AI_GEMS_LONGFORM_REQUIRE_MOTION": "true"}):
            audit = longform_pipeline.validate_visual_manifest(
                "astrotobby", "nasa-video-motion-test", 1, [source]
            )
        self.assertEqual(audit["asset_count"], 1)

    def test_commons_video_is_accepted_by_strict_motion_manifest(self):
        source = {
            "id": "wikimedia-commons-video:strict-motion-test",
            "provider": "Wikimedia Commons Video",
            "media_type": "video",
            "motion_score": 2.5,
            "visual_hashes": ["commons-video-motion-hash"],
        }
        with patch.dict(os.environ, {"AI_GEMS_LONGFORM_REQUIRE_MOTION": "true"}):
            audit = longform_pipeline.validate_visual_manifest(
                "astrotobby", "commons-video-motion-test", 1, [source]
            )
        self.assertEqual(audit["asset_count"], 1)
    def test_coverr_is_accepted_by_motion_gate_and_adds_description_credit(self):
        source = {
            "id": "coverr:motion-test",
            "provider": "Coverr",
            "media_type": "video",
            "motion_score": 2.5,
            "visual_hashes": ["coverr-frame-hash"],
        }
        with (
            patch.dict(os.environ, {"AI_GEMS_LONGFORM_REQUIRE_MOTION": "true"}),
            patch.object(longform_pipeline.renderer, "_find_visual_duplicate", return_value=None),
        ):
            audit = longform_pipeline.validate_visual_manifest("astrotobby", "coverr-test", 1, [source])
        self.assertEqual(audit["asset_count"], 1)

        package = {"title": "Test", "description": "A concise video description."}
        credited = longform_pipeline.add_coverr_attribution(package, [source])
        self.assertIn("Videos by Coverr: https://coverr.co/", credited["description"])
        self.assertEqual(
            longform_pipeline.add_coverr_attribution(credited, [source])["description"],
            credited["description"],
        )

    def test_commons_cc_by_video_attribution_is_added_to_longform_description_once(self):
        source = {
            "id": "wikimedia-commons-video:ccby-42",
            "provider": "Wikimedia Commons Video",
            "title": "Server room maintenance.webm",
            "creator": "Camera Operator",
            "source_url": "https://commons.wikimedia.org/wiki/File:Server_room_maintenance.webm",
            "license": "by",
            "license_version": "CC BY 4.0",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
        }
        package = {"title": "Test", "description": "A concise video description."}
        credited = longform_pipeline.add_coverr_attribution(package, [source])
        description = credited["description"]
        self.assertIn("Video attribution (CC BY):", description)
        self.assertIn("Server room maintenance.webm", description)
        self.assertIn("Camera Operator", description)
        self.assertIn("Commons source pages: https://commons.wikimedia.org/wiki/", description)
        self.assertIn(source["source_url"].removeprefix("https://commons.wikimedia.org/wiki/"), description)
        self.assertIn("CC BY 4.0", description)
        self.assertIn(source["license_url"], description)
        self.assertIn("Changes: trimmed and converted for this video.", description)
        self.assertEqual(
            longform_pipeline.add_coverr_attribution(credited, [source])["description"],
            description,
        )

    def test_commons_cc_by_attribution_compacts_license_links_and_preserves_every_work(self):
        sources = [
            {
                "id": f"wikimedia-commons-video:{90000 + index}",
                "provider": "Wikimedia Commons Video",
                "title": f"Documentary server room operation, camera angle {index}.webm",
                "creator": f"Camera operator {index}",
                "source_url": f"https://commons.wikimedia.org/wiki/File:Documentary_server_room_operation_camera_angle_{index}.webm",
                "license": "by",
                "license_version": "CC BY 4.0",
                "license_url": "https://creativecommons.org/licenses/by/4.0/",
            }
            for index in range(1, 31)
        ]
        package = {
            "title": "A detailed documentary",
            "description": "A " + ("long but useful opening description. " * 120),
        }
        def fake_shorten(url, data, headers, timeout):
            page_id = re.search(r"curid=(\d+)", str(data.get("url") or "")).group(1)
            class Response:
                @staticmethod
                def raise_for_status():
                    return None
                @staticmethod
                def json():
                    return {"shortenurl": {"shorturl": f"https://w.wiki/a{page_id}"}}
            return Response()

        with patch.object(longform_pipeline.requests, "post", side_effect=fake_shorten):
            result = longform_pipeline.add_coverr_attribution(package, sources)
        description = result["description"]
        self.assertLessEqual(len(description), 4900)
        self.assertLessEqual(len(description.encode("utf-8")), 4900)
        self.assertNotRegex(description, r"(?<!\w)#\w+")
        self.assertIn("CC BY 4.0: https://creativecommons.org/licenses/by/4.0/", description)
        self.assertEqual(description.count("https://creativecommons.org/licenses/by/4.0/"), 1)
        self.assertIn("Changes: trimmed and converted for this video.", description)
        for source in sources:
            self.assertIn(source["title"], description)
            self.assertIn(source["creator"], description)
            self.assertIn("Commons source pages: https://commons.wikimedia.org/wiki/", description)
            self.assertIn(source["source_url"].removeprefix("https://commons.wikimedia.org/wiki/"), description)
        self.assertEqual(
            longform_pipeline.add_coverr_attribution(result, sources)["description"],
            description,
        )

    def test_credit_heavy_cc_by_description_is_capped_without_dropping_any_work(self):
        # Real Commons CC BY works recorded by the long-form pipeline (titles match
        # their file names), repeated with distinct file names to exceed 5,000 bytes.
        base = [
            ("Sustainably-powering-wearable-electronics-solely-by-biomechanical-energy-ncomms12744-s2.ogv", "Wang J, Li S, Yi F, Zi Y, Lin J, Wang X, Xu Y, Wang Z"),
            ("Sustainably-powering-wearable-electronics-solely-by-biomechanical-energy-ncomms12744-s3.ogv", "Wang J, Li S, Yi F, Zi Y, Lin J, Wang X, Xu Y, Wang Z"),
            ("Deafblind Users of Tadoma Speechreading Method.webm", "Ted Moallem"),
            ("EduWiki 2023 Artificial intelligence in Wikipedia.webm", "Wikipedia & Education User Group"),
            ("A universal self charging system driven by random biomechanical energy.ogv", "Wang X, Yi F, Zhou Y, Wang Z"),
        ]
        sources = []
        for index in range(45):
            title, creator = base[index % len(base)]
            name = title if index < len(base) else "Copy %d %s" % (index, title)
            sources.append({
                "id": "wikimedia-commons-video:%d" % (910000 + index),
                "provider": "Wikimedia Commons Video",
                "title": name,
                "creator": creator,
                "source_url": "https://commons.wikimedia.org/wiki/File:" + name.replace(" ", "_"),
                "license": "by",
                "license_version": "CC BY 4.0",
                "license_url": "https://creativecommons.org/licenses/by/4.0/",
            })
        package = {"title": "Credit heavy", "description": "A concise editorial description. " * 6}
        result = longform_pipeline.add_coverr_attribution(package, sources)
        description = result["description"]
        self.assertLessEqual(len(description), 4900)
        self.assertLessEqual(len(description.encode("utf-8")), 4900)
        self.assertIn("Changes: trimmed and converted for this video.", description)
        self.assertEqual(description.count("https://creativecommons.org/licenses/by/4.0/"), 1)
        for source in sources:
            self.assertIn(source["creator"], description)
            self.assertIn(
                source["source_url"].removeprefix("https://commons.wikimedia.org/wiki/"),
                description,
            )
        # Reruns rebuild the same bounded description.
        self.assertEqual(
            longform_pipeline.add_coverr_attribution(result, sources)["description"],
            description,
        )

    def test_cc_by_compacts_long_commons_paths_to_page_ids_without_omitting_works(self):
        sources = [
            {
                "id": f"wikimedia-commons-video:{720000 + index}",
                "provider": "Wikimedia Commons Video",
                "title": f"Very long documentary source recording title {index} " + ("camera footage " * 5),
                "creator": "Documentary Camera Collective",
                "source_url": (
                    "https://commons.wikimedia.org/wiki/File:"
                    + ("Very_long_documentary_source_recording_camera_footage_" * 2)
                    + f"{index}.webm"
                ),
                "license": "by",
                "license_version": "CC BY 4.0",
                "license_url": "https://creativecommons.org/licenses/by/4.0/",
            }
            for index in range(1, 46)
        ]
        result = longform_pipeline.add_coverr_attribution(
            {"title": "Page ID compact", "description": "A concise documentary description."},
            sources,
        )
        description = result["description"]
        self.assertLessEqual(len(description.encode("utf-8")), 4900)
        self.assertIn("CC BY 4.0", description)
        self.assertIn("https://creativecommons.org/licenses/by/4.0/", description)
        self.assertIn("Changes: trimmed and converted for this video.", description)
        self.assertIn("Documentary Camera Collective", description)
        for index in range(1, 46):
            self.assertIn(
                f"https://commons.wikimedia.org/w/index.php?curid={720000 + index}",
                description,
            )
        self.assertNotIn("Additional CC BY footage", description)
        self.assertEqual(
            longform_pipeline.add_coverr_attribution(result, sources)["description"],
            description,
        )

    def test_cc_by_never_silently_drops_sources_when_even_page_ids_exceed_budget(self):
        sources = [
            {
                "id": f"wikimedia-commons-video:{800000 + index}",
                "provider": "Wikimedia Commons Video",
                "title": f"Clip {index}",
                "creator": f"Creator {index}",
                "source_url": f"https://commons.wikimedia.org/wiki/File:Clip_{index}.webm",
                "license": "by",
                "license_version": "CC BY 4.0",
                "license_url": "https://creativecommons.org/licenses/by/4.0/",
            }
            for index in range(500)
        ]
        with patch.object(
            longform_pipeline.requests,
            "post",
            side_effect=lambda url, data, headers, timeout: type("Response", (), {
                "raise_for_status": staticmethod(lambda: None),
                "json": staticmethod(lambda: {"shortenurl": {"shorturl": "https://w.wiki/xxxxxxxxxx"}}),
            })(),
        ), self.assertRaisesRegex(RuntimeError, "No work was omitted"):
            longform_pipeline.add_coverr_attribution(
                {"title": "Too many sources", "description": "Description."},
                sources,
            )

    def test_long_description_without_cc_by_credits_is_shortened_not_failed(self):
        package = {"title": "Long", "description": "word " * 1300}
        result = longform_pipeline.add_coverr_attribution(
            package, [{"id": "pexels:1", "provider": "Pexels", "title": "clip"}]
        )
        self.assertLessEqual(len(result["description"]), 4900)
        self.assertLessEqual(len(result["description"].encode("utf-8")), 4900)
        self.assertTrue(result["description"].startswith("word word"))

    def test_multibyte_description_respects_youtube_byte_limit(self):
        package = {"title": "Unicode", "description": "日本語の説明文です。" * 400}
        result = longform_pipeline.add_coverr_attribution(package, [])
        self.assertLessEqual(len(result["description"]), 4900)
        self.assertLessEqual(len(result["description"].encode("utf-8")), 4900)

    def test_credit_overflow_from_164_stock_clips_stays_under_4900_without_hashtags(self):
        sources = []
        for index in range(164):
            sources.append({
                "id": f"wikimedia-commons-video:{920000 + index}",
                "provider": "Wikimedia Commons Video",
                "title": f"Documentary laboratory process camera angle {index}.webm",
                "creator": f"Camera operator {index}",
                "source_url": (
                    "https://commons.wikimedia.org/wiki/"
                    f"File:Documentary_laboratory_process_camera_angle_{index}.webm"
                ),
                "license": "by",
                "license_version": "CC BY 4.0",
                "license_url": "https://creativecommons.org/licenses/by/4.0/",
            })
            sources.append({
                "id": f"pexels:overflow-{index}",
                "provider": "Pexels",
                "creator": f"Pexels creator {index}",
                "source_url": f"https://www.pexels.com/video/{index}",
            })
        package = {
            "title": "Overflow",
            "description": "A sourced report. #AI #Technology #Longform",
        }
        def fake_shorten(url, data, headers, timeout):
            page_match = re.search(r"curid=(\d+)", str(data.get("url") or ""))
            if not page_match:
                raise AssertionError("Wikimedia shortener received a non-Compact Commons URL")
            page_id = page_match.group(1)

            class Response:
                @staticmethod
                def raise_for_status():
                    return None

                @staticmethod
                def json():
                    return {"shortenurl": {"shorturl": f"https://w.wiki/a{page_id}"}}

            return Response()

        with patch.object(
            longform_pipeline.requests, "post", side_effect=fake_shorten
        ):
            result = longform_pipeline.add_coverr_attribution(package, sources)
        description = result["description"]
        self.assertLessEqual(len(description), 4900)
        self.assertLessEqual(len(description.encode("utf-8")), 4900)
        self.assertNotRegex(description, r"(?<!\w)#\w+")
        self.assertIn("Stock footage:", description)
        self.assertIn("Pexels", description)
        self.assertIn("Wikimedia Commons", description)
        self.assertIn("https://creativecommons.org/licenses/by/4.0/", description)
        self.assertEqual(len(re.findall(r"https://w\.wiki/a\d+", description)), 164)
        self.assertEqual(
            longform_pipeline.add_coverr_attribution(result, sources)["description"],
            description,
        )

    def test_upload_sends_full_description_within_youtube_limit(self):
        import inspect

        source = inspect.getsource(longform_pipeline.upload_scheduled)
        self.assertNotIn('package["description"][:4800]', source)
        self.assertIn('"description":package["description"]', source)

    def test_commons_cc0_video_does_not_add_unnecessary_attribution_block(self):
        source = {
            "id": "wikimedia-commons-video:cc0-43",
            "provider": "Wikimedia Commons Video",
            "title": "Public domain server room.webm",
            "creator": "Creator A",
            "source_url": "https://commons.wikimedia.org/wiki/File:Public_domain_server_room.webm",
            "license": "cc0",
            "license_version": "CC0",
            "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        }
        package = {"title": "Test", "description": "A concise video description."}
        result = longform_pipeline.add_coverr_attribution(package, [source])
        self.assertEqual(
            result["description"],
            package["description"] + "\n\nStock footage: Wikimedia Commons.",
        )
        self.assertNotIn("Video attribution (CC BY):", result["description"])

    def test_commons_cc_by_video_without_required_source_links_fails_closed(self):
        source = {
            "id": "wikimedia-commons-video:missing-credit-links",
            "provider": "Wikimedia Commons Video",
            "title": "Unattributed footage.webm",
            "creator": "Unknown creator",
            "license": "by",
            "license_version": "CC BY 4.0",
            "license_url": "",
            "source_url": "",
        }
        with self.assertRaisesRegex(RuntimeError, "missing its source or license URL"):
            longform_pipeline.add_coverr_attribution(
                {"title": "Test", "description": "Description."},
                [source],
            )

    def test_pexels_results_prefer_target_aspect_ratio(self):
        class FakeResponse:
            status_code = 200

            @staticmethod
            def json():
                return {
                    "videos": [
                        {
                            "id": 1,
                            "user": {"name": "Wide"},
                            "url": "https://pexels.test/1",
                            "video_files": [{
                                "link": "https://cdn.test/wide.mp4",
                                "width": 1920,
                                "height": 1080,
                                "file_type": "video/mp4",
                            }],
                        },
                        {
                            "id": 2,
                            "user": {"name": "Tall"},
                            "url": "https://pexels.test/2",
                            "video_files": [{
                                "link": "https://cdn.test/tall.mp4",
                                "width": 1080,
                                "height": 1920,
                                "file_type": "video/mp4",
                            }],
                        },
                    ]
                }

        with TemporaryDirectory() as temporary_dir:
            cache_file = Path(temporary_dir) / "footage_cache.json"
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", cache_file),
                patch.object(generate_video, "_search_cache", {}),
                patch.object(generate_video, "env", return_value="redacted-test-key"),
                patch.object(generate_video.requests, "get", return_value=FakeResponse()) as request_get,
            ):
                candidates = generate_video._pexels_video_search("data center servers", 1080, 1920)
                cached_candidates = generate_video._pexels_video_search("data center servers", 1080, 1920)
        self.assertEqual(candidates[0]["id"], "pexels:2")
        self.assertEqual(candidates[0]["query"], "data center servers")
        self.assertEqual(cached_candidates, candidates)
        self.assertEqual(request_get.call_count, 1)


    def test_commons_licence_filter_rejects_restrictive_terms(self):
        self.assertEqual(generate_video._commons_license({
            "LicenseShortName": {"value": "CC BY 4.0"}
        }), ("by", "CC BY 4.0"))
        self.assertEqual(generate_video._commons_license({
            "LicenseShortName": {"value": "CC0 1.0"}
        }), ("cc0", "CC0 1.0"))
        self.assertEqual(generate_video._commons_license({
            "LicenseShortName": {"value": "Public domain"}
        }), ("pdm", "Public domain"))
        for licence in ("CC BY-SA 4.0", "CC BY-NC 4.0", "CC BY-ND 4.0", "All rights reserved"):
            self.assertIsNone(generate_video._commons_license({
                "LicenseShortName": {"value": licence}
            })[0], licence)

    def test_commons_search_keeps_only_commercial_safe_attributed_images(self):
        class FakeResponse:
            status_code = 200

            def raise_for_status(self):
                return None

            @staticmethod
            def json():
                def page(page_id, license_name):
                    return {
                        "pageid": page_id,
                        "title": f"File:film-production-studio-scene-{page_id}.jpg",
                        "imageinfo": [{
                            "url": f"https://upload.wikimedia.test/{page_id}.jpg",
                            "thumburl": f"https://upload.wikimedia.test/thumb-{page_id}.jpg",
                            "descriptionurl": f"https://commons.wikimedia.org/wiki/File:scene-{page_id}.jpg",
                            "width": 1920,
                            "height": 1080,
                            "extmetadata": {
                                "LicenseShortName": {"value": license_name},
                                "LicenseUrl": {"value": "https://creativecommons.org/licenses/by/4.0/"},
                                "Artist": {"value": "<a>Photographer A</a>"},
                                "ImageDescription": {"value": "A useful scene"},
                            },
                        }],
                    }
                return {"query": {"pages": {
                    "1": page(1, "CC BY 4.0"),
                    "2": page(2, "CC BY-SA 4.0"),
                    "3": page(3, "CC BY-NC 4.0"),
                    "4": page(4, "Public domain"),
                }}}

        with TemporaryDirectory() as temporary_dir:
            cache_file = Path(temporary_dir) / "footage_cache.json"
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", cache_file),
                patch.object(generate_video, "_search_cache", {}),
                patch.object(generate_video.requests, "get", return_value=FakeResponse()) as request_get,
            ):
                candidates = generate_video._wikimedia_commons_image_search(
                    "film production studio", 1920, 1080
                )
        self.assertEqual({item["id"] for item in candidates},
                         {"wikimedia-commons:1", "wikimedia-commons:4"})
        self.assertEqual(candidates[0]["provider"], "Wikimedia Commons")
        self.assertEqual(candidates[0]["creator"], "Photographer A")
        self.assertIn("creativecommons.org", candidates[0]["license_url"])
        self.assertEqual(request_get.call_count, 1)

    def test_commons_video_search_keeps_only_commercial_safe_real_video_files(self):
        class FakeResponse:
            status_code = 200
            def raise_for_status(self):
                return None
            @staticmethod
            def json():
                def page(page_id, license_name, mime="video/webm", size=2_000_000, extension="webm"):
                    return {
                        "pageid": page_id,
                        "title": f"File:data-center-server-room-maintenance-{page_id}.{extension}",
                        "imageinfo": [{
                            "url": f"https://upload.wikimedia.test/{page_id}.{extension}",
                            "descriptionurl": f"https://commons.wikimedia.org/wiki/File:server-room-{page_id}",
                            "mime": mime,
                            "size": size,
                            "width": 1920,
                            "height": 1080,
                            "extmetadata": {
                                "LicenseShortName": {"value": license_name},
                                "LicenseUrl": {"value": "https://creativecommons.org/licenses/by/4.0/"},
                                "Artist": {"value": "<a>Camera Operator</a>"},
                                "ImageDescription": {"value": "Technicians working inside a data center server room"},
                            },
                        }],
                    }
                return {"query": {"pages": {
                    "1": page(1, "CC BY 4.0"),
                    "2": page(2, "CC BY-SA 4.0"),
                    "3": page(3, "CC BY-NC 4.0"),
                    "4": page(4, "Public domain"),
                    "5": page(5, "CC BY 4.0", size=200_000_000),
                    "6": page(6, "CC BY 4.0", mime="image/jpeg"),
                }}}

        with TemporaryDirectory() as temporary_dir:
            cache_file = Path(temporary_dir) / "footage_cache.json"
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", cache_file),
                patch.object(generate_video, "_search_cache", {}),
                patch.object(generate_video.requests, "get", return_value=FakeResponse()) as request_get,
            ):
                candidates = generate_video._wikimedia_commons_video_search(
                    "data center server room", 1920, 1080
                )
        self.assertEqual({item["id"] for item in candidates}, {"wikimedia-commons-video:1", "wikimedia-commons-video:4"})
        self.assertEqual(candidates[0]["provider"], "Wikimedia Commons Video")
        self.assertEqual(candidates[0]["creator"], "Camera Operator")
        self.assertEqual(candidates[0]["license"], "by")
        self.assertTrue(candidates[0]["url"].endswith(".webm"))
        self.assertIn("filetype:video", request_get.call_args.kwargs["params"]["gsrsearch"])
    def test_commons_query_broadening_removes_overly_specific_words(self):
        queries = generate_video._commons_search_queries({
            "broll": "record label executive office meeting",
            "fallback": "music industry office"
        })
        self.assertIn("record label executive office meeting", queries)
        self.assertIn("record label executive", queries)
        self.assertIn("music production studio", queries)
        self.assertIn("music executive", queries)
        self.assertLessEqual(len(queries), 7)

    def test_contextual_fallback_queries_use_story_topic(self):
        queries = generate_video._contextual_fallback_queries(
            {"broll": "programmer typing code close up", "fallback": "digital invoice video production"},
            "BAFTA Loses EE Sponsor as Record 38 Films Chase Oscar Glory",
        )
        self.assertIn("British Academy Film Awards", queries)
        self.assertIn("BAFTA award ceremony", queries)
        self.assertIn("Academy Awards ceremony", queries)
        self.assertIn("software developer coding", queries)
        self.assertLessEqual(len(queries), 8)

    def test_fetch_assets_uses_each_master_dimensions(self):
        script = {
            "post": {"slug": "format-test", "title": "AI agent tooling changes", "image_url": ""},
            "scene_prompts": [
                "scene one, scene_type:HOOK|kb:punch_in|dur:0.60|broll:software developer laptop|fallback:data center servers",
                "scene two, scene_type:CTA|kb:gentle_zoom|dur:1.20|broll:technology office team|fallback:software developer laptop",
            ],
        }
        cfg = {"video": {"vertical": {"w": 1080, "h": 1920}, "horizontal": {"w": 1920, "h": 1080}}}
        result_one = (Path("/tmp/scene-one.png"), {"scene_type": "HOOK"}, None)
        result_two = (Path("/tmp/scene-two.png"), {"scene_type": "CTA"}, None)
        with (
            patch.object(generate_video, "_load_footage_history", return_value=[]),
            patch.object(generate_video, "_save_footage_history"),
            patch.object(generate_video, "_visual_hashes", side_effect=[["1111111111111111"], ["eeeeeeeeeeeeeeee"]]),
            patch.object(generate_video, "_fetch_scene", side_effect=[result_one, result_two]) as fetch,
        ):
            assets, sources = generate_video.fetch_scene_assets(script, cfg, "horizontal")
        self.assertEqual(len(assets), 2)
        self.assertEqual(len(sources), 2)
        self.assertTrue(all(item["provider"] == "generated-image" for item in sources))
        self.assertEqual(fetch.call_args_list[0].args[2:4], (1920, 1080))
        self.assertEqual(fetch.call_args_list[0].args[-2], "horizontal")
        self.assertEqual(fetch.call_args_list[0].args[-1], "AI agent tooling changes")


    def test_fetch_scene_uses_commons_when_video_and_openverse_fail(self):
        asset = Path("/tmp/commons-scene.jpg")
        source = {"id": "wikimedia-commons:10", "provider": "Wikimedia Commons"}
        with (
            patch.object(generate_video, "_fetch_video_asset", return_value=(None, None)),
            patch.object(generate_video, "_fetch_openverse_scene", return_value=(None, None)),
            patch.object(generate_video, "_fetch_commons_scene", return_value=(asset, source)) as commons,
        ):
            result_asset, meta, provenance = generate_video._fetch_scene(
                1,
                "scene, scene_type:EXPLAIN|kb:static|dur:2|broll:music production studio|fallback:recording studio",
                1920, 1080, "test-story", None, set(), set(), set(), "horizontal",
            )
        self.assertEqual(result_asset, asset)
        self.assertEqual(provenance, source)
        self.assertEqual(meta["broll"], "music production studio")
        commons.assert_called_once()

    def test_fetch_scene_uses_story_context_after_specific_licensed_searches_fail(self):
        asset = Path("/tmp/contextual-film-awards.jpg")
        source = {"id": "wikimedia-commons:99", "provider": "Wikimedia Commons"}
        commons_results = [(None, None), (asset, source)]
        with (
            patch.object(generate_video, "_fetch_video_asset", return_value=(None, None)),
            patch.object(generate_video, "_fetch_openverse_scene", return_value=(None, None)) as openverse,
            patch.object(generate_video, "_fetch_commons_scene", side_effect=commons_results) as commons,
        ):
            result_asset, _meta, provenance = generate_video._fetch_scene(
                20,
                "scene, scene_type:EXPLAIN|kb:static|dur:2|broll:programmer typing code close up|fallback:digital invoice video production pricing",
                1920, 1080, "bafta-story", None, set(), set(), set(), "horizontal",
                "BAFTA Loses EE Sponsor as Record 38 Films Chase Oscar Glory",
            )
        self.assertEqual(result_asset, asset)
        self.assertEqual(provenance, source)
        self.assertEqual(commons.call_count, 2)
        self.assertEqual(commons.call_args_list[1].args[1]["broll"], "British Academy Film Awards")
        self.assertEqual(openverse.call_args_list[1].args[1]["broll"], "British Academy Film Awards")

    def test_commons_cc_by_assets_receive_youtube_description_attribution(self):
        source = {
            "id": "wikimedia-commons:42",
            "provider": "Wikimedia Commons",
            "title": "Recording studio.jpg",
            "creator": "Photographer A",
            "source_url": "https://commons.wikimedia.org/wiki/File:Recording_studio.jpg",
            "license": "by",
            "license_version": "CC BY 4.0",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
        }
        result = generate_video._with_attribution({"yt_desc": "Read more below."}, [source])
        self.assertIn("Image attribution (CC BY):", result["yt_desc"])
        self.assertIn("Photographer A", result["yt_desc"])
        self.assertIn(source["source_url"], result["yt_desc"])
        self.assertIn(source["license_url"], result["yt_desc"])
        self.assertIn("Changes: cropped, resized and animated", result["yt_desc"])
        self.assertEqual(len(result["footage_credits"]), 1)

    def test_commons_cc_by_videos_receive_video_description_attribution(self):
        source = {
            "id": "wikimedia-commons-video:42",
            "provider": "Wikimedia Commons Video",
            "title": "Data center server maintenance.webm",
            "creator": "Camera Operator",
            "source_url": "https://commons.wikimedia.org/wiki/File:Data_center_server_maintenance.webm",
            "license": "by",
            "license_version": "CC BY 4.0",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
        }
        result = generate_video._with_attribution({"yt_desc": "Read more below."}, [source])
        self.assertIn("Video attribution (CC BY):", result["yt_desc"])
        self.assertIn("Camera Operator", result["yt_desc"])
        self.assertIn(source["source_url"], result["yt_desc"])
        self.assertIn(source["license_url"], result["yt_desc"])
        self.assertIn("Changes: trimmed and converted for this video.", result["yt_desc"])
    def test_commons_public_domain_assets_do_not_clutter_youtube_description(self):
        source = {
            "id": "wikimedia-commons:43",
            "provider": "Wikimedia Commons",
            "title": "Music producer.jpg",
            "creator": "Creator B",
            "source_url": "https://commons.wikimedia.org/wiki/File:Music_producer.jpg",
            "license": "cc0",
            "license_version": "CC0",
            "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        }
        result = generate_video._with_attribution({"yt_desc": "Read more below."}, [source])
        self.assertEqual(result["yt_desc"], "Read more below.")
        self.assertIn("Wikimedia Commons image:", result["footage_credits"][0])

    def test_youtube_description_excludes_asset_credits(self):
        platform = {"yt_desc": "Read the full post."}
        sources = [
            {"id": "pexels:1", "provider": "Pexels", "creator": "Ava", "source_url": "https://pexels.test/1"},
            {"id": "pexels:1", "provider": "Pexels", "creator": "Ava", "source_url": "https://pexels.test/1"},
            {"id": "pixabay:2", "provider": "Pixabay", "creator": "Ben", "source_url": "https://pixabay.test/2"},
        ]
        result = generate_video._with_attribution(platform, sources)
        self.assertEqual(len(result["footage_credits"]), 2)
        self.assertEqual(result["yt_desc"], platform["yt_desc"])
        self.assertNotIn("Footage credits:", result["yt_desc"])
        self.assertNotIn("Pexels: Ava", result["yt_desc"])
        self.assertNotIn("Pixabay: Ben", result["yt_desc"])

    def test_coverr_sparse_cache_with_unused_clip_does_not_spend_another_request(self):
        cached = [{
            "id": "coverr:still-fresh",
            "provider": "Coverr",
            "url": "https://cdn.test/fresh.mp4",
            "query": "software developer laptop",
        }]
        with (
            patch.object(generate_video, "_cache_get", return_value=cached),
            patch.object(generate_video, "env", return_value="coverr-sparse-cache-key"),
            patch.object(generate_video.requests, "get") as request_get,
        ):
            result = generate_video._coverr_video_search(
                "software developer laptop", 1920, 1080,
                excluded_ids={"coverr:already-used-elsewhere"},
            )
        self.assertEqual([item["id"] for item in result], ["coverr:still-fresh"])
        request_get.assert_not_called()

    def test_coverr_budget_exhaustion_reuses_unused_clips_from_other_cached_queries(self):
        values = {
            "COVERR_API_KEY": "budget-pool-first",
            "COVERR_API_KEY_2": "budget-pool-second",
        }
        counts = {
            hashlib.sha256(values["COVERR_API_KEY"].encode("utf-8")).hexdigest():
                generate_video.COVERR_MAX_REQUESTS_PER_KEY_PER_RUN,
            hashlib.sha256(values["COVERR_API_KEY_2"].encode("utf-8")).hexdigest():
                generate_video.COVERR_MAX_REQUESTS_PER_KEY_PER_RUN,
        }
        cache = {
            generate_video._cache_key("coverr", "laptop", 1920, 1080): {
                "cached_at": __import__("time").time(),
                "candidates": [{
                    "id": "coverr:pooled-laptop",
                    "provider": "Coverr",
                    "url": "https://cdn.test/pooled-laptop.mp4",
                    "query": "laptop",
                    "title": "Developer working on a laptop",
                    "score": 0.9,
                }],
            }
        }
        with (
            patch.object(generate_video, "_search_cache", cache),
            patch.object(generate_video, "_coverr_request_counts", counts),
            patch.object(generate_video, "env", side_effect=lambda name, default=None: values.get(name, default)),
            patch.object(generate_video.requests, "get") as request_get,
        ):
            result = generate_video._coverr_video_search(
                "factory", 1920, 1080, excluded_ids={"coverr:already-used"}
            )
        self.assertEqual(result, [])
        request_get.assert_not_called()

    def test_coverr_budget_exhaustion_reuses_only_query_relevant_cached_clips(self):
        values = {
            "COVERR_API_KEY": "budget-pool-relevant-first",
            "COVERR_API_KEY_2": "budget-pool-relevant-second",
        }
        counts = {
            hashlib.sha256(values["COVERR_API_KEY"].encode("utf-8")).hexdigest():
                generate_video.COVERR_MAX_REQUESTS_PER_KEY_PER_RUN,
            hashlib.sha256(values["COVERR_API_KEY_2"].encode("utf-8")).hexdigest():
                generate_video.COVERR_MAX_REQUESTS_PER_KEY_PER_RUN,
        }
        cache = {
            generate_video._cache_key("coverr", "software developer laptop", 1920, 1080): {
                "cached_at": __import__("time").time(),
                "candidates": [{
                    "id": "coverr:pooled-laptop",
                    "provider": "Coverr",
                    "url": "https://cdn.test/pooled-laptop.mp4",
                    "query": "software developer laptop",
                    "title": "Developer working on a laptop",
                    "score": 0.9,
                }],
            }
        }
        with (
            patch.object(generate_video, "_search_cache", cache),
            patch.object(generate_video, "_coverr_request_counts", counts),
            patch.object(generate_video, "env", side_effect=lambda name, default=None: values.get(name, default)),
            patch.object(generate_video.requests, "get") as request_get,
        ):
            result = generate_video._coverr_video_search(
                "developer laptop", 1920, 1080, excluded_ids={"coverr:already-used"}
            )
        self.assertEqual([item["id"] for item in result], ["coverr:pooled-laptop"])
        request_get.assert_not_called()

    def test_commons_video_search_strips_camera_directions_and_accepts_mp4(self):
        class FakeResponse:
            status_code = 200

            @staticmethod
            def json():
                return {"query": {"pages": {
                    "11": {
                        "pageid": 11,
                        "title": "File:robotic-arm-factory.mp4",
                        "imageinfo": [{
                            "url": "https://upload.wikimedia.test/robotic-arm-factory.mp4",
                            "descriptionurl": "https://commons.wikimedia.org/wiki/File:robotic-arm-factory.mp4",
                            "mime": "video/mp4",
                            "size": 2_000_000,
                            "width": 1920,
                            "height": 1080,
                            "extmetadata": {
                                "LicenseShortName": {"value": "CC0"},
                                "LicenseUrl": {"value": "https://creativecommons.org/publicdomain/zero/1.0/"},
                                "Artist": {"value": "Factory Camera"},
                                "ImageDescription": {"value": "Robotic arm working in a factory"},
                            },
                        }],
                    }
                }}}

        with TemporaryDirectory() as temporary_dir:
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", Path(temporary_dir) / "cache.json"),
                patch.object(generate_video, "_search_cache", None),
                patch.object(generate_video.requests, "get", return_value=FakeResponse()) as request_get,
            ):
                candidates = generate_video._wikimedia_commons_video_search(
                    "robotic arm factory over-the-shoulder action, hands interacting with technology",
                    1920, 1080,
                )
        self.assertEqual([item["id"] for item in candidates], ["wikimedia-commons-video:11"])
        self.assertTrue(candidates[0]["url"].endswith(".mp4"))
        self.assertEqual(
            request_get.call_args.kwargs["params"]["gsrsearch"],
            "robotic arm factory filetype:video",
        )

    def test_commons_exhausted_cache_paginates_for_unused_clips(self):
        class PageResponse:
            status_code = 200

            def __init__(self, page_id, offset):
                self.page_id = page_id
                self.offset = offset

            def json(self):
                payload = {"query": {"pages": {
                    str(self.page_id): {
                        "pageid": self.page_id,
                        "title": f"File:computer-lab-{self.page_id}.webm",
                        "imageinfo": [{
                            "url": f"https://upload.wikimedia.test/{self.page_id}.webm",
                            "descriptionurl": f"https://commons.wikimedia.org/wiki/File:{self.page_id}",
                            "mime": "video/webm",
                            "size": 2_000_000,
                            "width": 1280,
                            "height": 720,
                            "extmetadata": {
                                "LicenseShortName": {"value": "Public domain"},
                                "Artist": {"value": "Lab Camera"},
                                "ImageDescription": {"value": "Researchers working in a computer laboratory"},
                            },
                        }],
                    }
                }}}
                if self.offset == 0:
                    payload["continue"] = {"gsroffset": 50}
                return payload

        cached = [{
            "id": "wikimedia-commons-video:1",
            "provider": "Wikimedia Commons Video",
            "url": "https://upload.wikimedia.test/1.webm",
            "score": 0.8,
            "query": "computer",
        }]
        with TemporaryDirectory() as temporary_dir:
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", Path(temporary_dir) / "cache.json"),
                patch.object(generate_video, "_search_cache", None),
                patch.object(
                    generate_video.requests, "get",
                    side_effect=lambda *args, **kwargs: PageResponse(
                        99 if kwargs["params"].get("gsroffset") else 1,
                        kwargs["params"].get("gsroffset") or 0,
                    ),
                ) as request_get,
            ):
                generate_video._cache_put("wikimedia-commons-video", "computer", 1920, 1080, cached)
                candidates = generate_video._wikimedia_commons_video_search(
                    "computer", 1920, 1080, excluded_ids={"wikimedia-commons-video:1"}
                )
        self.assertGreaterEqual(request_get.call_count, 1)
        self.assertIn("wikimedia-commons-video:99", [item["id"] for item in candidates])
        self.assertNotIn("wikimedia-commons-video:1", [item["id"] for item in candidates])

    def test_late_scene_uses_nasa_video_after_coverr_budget_and_commons_are_exhausted(self):
        candidate = {
            "id": "nasa-images-video:SSC2026m000132",
            "provider": "NASA Images Video",
            "creator": "NASA",
            "score": 0.72,
            "url": "https://images-assets.nasa.gov/video/robotics.mp4",
            "source_url": "https://images.nasa.gov/details/SSC2026m000132",
            "query": "robotic arm factory",
            "title": "Robotic arm on a factory assembly line",
            "description": "A robotic arm moves parts across a factory floor.",
            "license": "pdm",
        }

        def fake_download(_candidate, destination, _timeout):
            Path(destination).write_bytes(b"nasa-moving-footage" * 256)
            return True

        with TemporaryDirectory() as temporary_dir:
            with (
                patch.object(generate_video, "OUT", Path(temporary_dir)),
                patch.object(generate_video, "_contextual_fallback_queries", return_value=[]),
                patch.object(generate_video, "_coverr_search_variants", return_value=["robotic arm factory"]),
                patch.object(generate_video, "_coverr_video_search", return_value=[]),
                patch.object(generate_video, "_coverr_unused_cached_candidates", return_value=[]),
                patch.object(generate_video, "_pexels_video_search", return_value=[]),
                patch.object(generate_video, "_pixabay_video_search", return_value=[]),
                patch.object(generate_video, "_wikimedia_commons_video_search", return_value=[]),
                patch.object(generate_video, "_nasa_video_search", return_value=[candidate]),
                patch.object(generate_video, "_download_candidate", side_effect=fake_download),
                patch.object(generate_video, "_video_motion_score", return_value=3.6),
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(generate_video, "ffprobe_duration", return_value=14.0),
            ):
                asset, provenance = generate_video._fetch_video_asset(
                    81,
                    {
                        "broll": "robotic arm factory over-the-shoulder action, hands interacting with technology",
                        "fallback": "software developer laptop over-the-shoulder action, hands interacting with technology",
                    },
                    1920, 1080, set(), set(), set(), "horizontal",
                    context_title="AI factory automation",
                )
        self.assertTrue(asset)
        self.assertEqual(provenance["id"], candidate["id"])
        self.assertEqual(provenance["provider"], "NASA Images Video")
        self.assertEqual(provenance["motion_score"], 3.6)

    def test_high_scene_count_coverr_budget_stays_within_two_account_limit(self):
        class Success:
            status_code = 200

            def __init__(self, query):
                self.query = query

            def json(self):
                token = re.sub(r"[^a-z0-9]+", "-", self.query.casefold()).strip("-") or "clip"
                return {
                    "pages": 1,
                    "hits": [{
                        "id": f"{token}-{index}",
                        "is_premium": False,
                        "is_ai_generated": False,
                        "max_width": 1920,
                        "max_height": 1080,
                        "duration": 12,
                        "title": self.query,
                        "urls": {"mp4_download": f"https://cdn.test/{token}-{index}.mp4"},
                    } for index in range(4)]
                }

        values = {"COVERR_API_KEY": "scene-budget-one", "COVERR_API_KEY_2": "scene-budget-two"}
        queries = [f"scene subject {index}" for index in range(90)]
        with TemporaryDirectory() as temporary_dir:
            with (
                patch.object(generate_video, "FOOTAGE_CACHE_FILE", Path(temporary_dir) / "cache.json"),
                patch.object(generate_video, "_search_cache", None),
                patch.object(generate_video, "env", side_effect=lambda name, default=None: values.get(name, default)),
                patch.object(
                    generate_video.requests, "get",
                    side_effect=lambda *args, **kwargs: Success(kwargs["params"]["query"]),
                ) as request_get,
            ):
                used = set()
                for query in queries:
                    generate_video._coverr_scene_live_searches = 0
                    results = generate_video._coverr_video_search(
                        query, 1920, 1080, excluded_ids=used
                    )
                    for item in results:
                        used.add(item["id"])
                        break
        self.assertLessEqual(request_get.call_count, 90)
        self.assertGreaterEqual(len(used), 80)

    def test_non_overlapping_segment_is_used_when_unique_source_ids_are_exhausted(self):
        source_path = None

        def fake_extract(_source, destination, _start, _duration):
            Path(destination).write_bytes(b"segment-moving-footage" * 256)
            return True

        with TemporaryDirectory() as temporary_dir:
            source_path = Path(temporary_dir) / "long-source.mp4"
            source_path.write_bytes(b"long-source-bytes" * 256)
            generate_video._accepted_footage_sources.append({
                "id": "coverr:long-factory",
                "path": str(source_path),
                "duration": 20.0,
                "provider": "Coverr",
                "creator": "Factory Camera",
                "source_url": "https://coverr.co/long-factory",
                "query": "factory",
                "title": "Factory floor",
                "license": "Coverr free stock library",
                "used_until": 8.0,
            })
            with (
                patch.object(generate_video, "OUT", Path(temporary_dir)),
                patch.object(generate_video, "_contextual_fallback_queries", return_value=[]),
                patch.object(generate_video, "_coverr_search_variants", return_value=["factory"]),
                patch.object(generate_video, "_coverr_video_search", return_value=[]),
                patch.object(generate_video, "_coverr_unused_cached_candidates", return_value=[]),
                patch.object(generate_video, "_pexels_video_search", return_value=[]),
                patch.object(generate_video, "_pixabay_video_search", return_value=[]),
                patch.object(generate_video, "_wikimedia_commons_video_search", return_value=[]),
                patch.object(generate_video, "_extract_footage_segment", side_effect=fake_extract),
                patch.object(generate_video, "_video_motion_score", return_value=3.2),
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(generate_video, "_visual_hashes", return_value=["segment-hash-a", "segment-hash-b"]),
                patch.object(generate_video, "_find_visual_duplicate", return_value=None),
                patch.object(generate_video, "_load_footage_history", return_value=[]),
            ):
                asset, provenance = generate_video._fetch_video_asset(
                    82,
                    {"broll": "robotic arm factory", "fallback": "factory"},
                    1920, 1080, {"coverr:long-factory"}, set(), set(), "horizontal",
                )
        self.assertTrue(asset)
        self.assertEqual(provenance["id"], "coverr:long-factory#segment-8000")
        self.assertEqual(provenance["provider"], "Coverr")
        self.assertEqual(provenance["motion_score"], 3.2)

    def test_accepted_clip_reserves_full_duration_so_later_segments_cannot_overlap(self):
        with TemporaryDirectory() as temporary_dir:
            source_path = Path(temporary_dir) / "long-source.mp4"
            source_path.write_bytes(b"long-source-bytes" * 256)
            with (
                patch.object(generate_video, "_accepted_footage_sources", []),
                patch.object(generate_video, "ffprobe_duration", return_value=20.0),
                patch.object(generate_video, "_visual_hashes", return_value=["full-clip-hash"]),
            ):
                generate_video._remember_accepted_footage(
                    {"id": "coverr:long-factory", "provider": "Coverr", "query": "factory"},
                    source_path,
                    {"id": "coverr:long-factory"},
                )
                reserved = generate_video._accepted_footage_sources[0]
                segments = generate_video._unused_footage_segment_candidates()
        self.assertEqual(reserved["used_until"], 20.0)
        self.assertEqual(segments, [])

    def test_nasa_search_rejects_candidates_unrelated_to_the_scene_query(self):
        self.assertFalse(
            generate_video._candidate_matches_footage_query(
                {
                    "query": "robotic arm factory",
                    "title": "Earth views from the International Space Station",
                    "description": "Orbital sunrise over the Pacific Ocean",
                },
                "robotic arm factory",
            )
        )
        self.assertTrue(
            generate_video._candidate_matches_footage_query(
                {
                    "query": "robotic arm factory",
                    "title": "Robotic arm on a factory assembly line",
                    "description": "A robotic arm moves parts across a factory floor.",
                },
                "robotic arm factory",
            )
        )


class VoiceAndEditTimingTests(unittest.TestCase):
    def test_elevenlabs_alignment_becomes_word_timings(self):
        import tts_elevenlabs
        alignment = {
            "characters": list("Hi there."),
            "character_start_times_seconds": [0.0, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8],
            "character_end_times_seconds": [0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9],
        }
        words = tts_elevenlabs.alignment_to_words(alignment)
        self.assertEqual([w["text"] for w in words], ["Hi", "there."])
        self.assertEqual((words[1]["start"], words[1]["end"]), (0.3, 0.9))

    def _late_short_sentence_fixture(self, trailing_sentences):
        word_count, speech = 1245, 455.1
        tokens = ["word"] * word_count
        for i in range(word_count - trailing_sentences, word_count):
            tokens[i] = "word."
        narration = " ".join(tokens)
        words = [
            {"start": i * speech / word_count, "end": (i + 1) * speech / word_count}
            for i in range(word_count)
        ]
        return words, narration, speech + 0.6

    def test_late_short_scenes_never_get_zero_or_negative_durations(self):
        """Regression for AI-GEMS run 52723677500 (DIJITOL NOMAD, scene 82/84).

        Several one-word sentences near the end made the 0.8s minimum cut
        spacing push late cut points past the end of the narration. Clipping
        each window to the total duration then gave scene 82 a negative
        duration: "Scene 82 has an invalid duration." Every scene must keep a
        positive duration, windows must stay contiguous, and the timeline must
        still end exactly at the narration total.
        """
        for trailing in (5, 9, 12, 30):
            with self.subTest(trailing_sentences=trailing):
                words, narration, total = self._late_short_sentence_fixture(trailing)
                windows = generate_video.scene_windows(words, narration, 84, total)
                self.assertEqual(len(windows), 84)
                self.assertEqual(windows[0][0], 0.0)
                self.assertAlmostEqual(windows[-1][1], total, places=6)
                for index, (start, end) in enumerate(windows):
                    self.assertGreater(end - start, 0.0, f"scene {index + 1}: {start} -> {end}")
                    self.assertLessEqual(end, total + 1e-9, f"scene {index + 1} ends after the timeline")
                    if index:
                        self.assertAlmostEqual(windows[index - 1][1], start, places=6,
                                               msg=f"scene {index + 1} is not contiguous")
                self.assertAlmostEqual(sum(end - start for start, end in windows), total, places=6)

    def test_normal_scene_windows_are_unchanged_by_timeline_fit(self):
        words, narration, total = self._late_short_sentence_fixture(0)
        windows = generate_video.scene_windows(words, narration, 84, total)
        times = [0.0]
        slices = generate_video.sentence_aware_word_slices(narration, 84)
        for start_index, _ in slices[1:]:
            mapped = min(len(words) - 1, int(round(start_index * len(words) / len(narration.split()))))
            times.append(max(times[-1] + 0.8, words[mapped]["start"] - 0.08))
        times.append(total)
        self.assertEqual([round(s, 6) for s, _ in windows], [round(t, 6) for t in times[:-1]])
        self.assertAlmostEqual(windows[-1][1], total, places=6)

    def test_scene_cuts_follow_spoken_words(self):
        narration = "one two three four five six seven eight"
        words = [{"text": t, "start": i * 1.0, "end": i * 1.0 + 0.8}
                 for i, t in enumerate(narration.split())]
        windows = generate_video.scene_windows(words, narration, 4, 8.5)
        self.assertEqual(len(windows), 4)
        self.assertEqual(windows[0][0], 0.0)
        # Scene 2 starts on word 3 ("three", spoken at 2.0s), a beat early.
        self.assertAlmostEqual(windows[1][0], 1.92, places=2)
        self.assertEqual(windows[-1][1], 8.5)

    def test_scene_briefs_prefer_complete_sentence_boundaries(self):
        narration = (
            "A complete story begins. "
            "New evidence changes everything. "
            "A surprising witness responds. "
            "The final question resolves."
        )
        segments = build_script._segment_narration(narration, 4)
        self.assertEqual(
            segments,
            [
                "A complete story begins.",
                "New evidence changes everything.",
                "A surprising witness responds.",
                "The final question resolves.",
            ],
        )
        self.assertTrue(all(segment.split() for segment in segments))

    def test_scene_windows_share_sentence_aware_boundaries_with_scene_briefs(self):
        narration = (
            "A complete story begins. "
            "New evidence changes everything. "
            "A surprising witness responds. "
            "The final question resolves."
        )
        words = [
            {"text": token, "start": float(index), "end": float(index) + 0.8}
            for index, token in enumerate(narration.split())
        ]
        windows = generate_video.scene_windows(words, narration, 4, 16.0)
        self.assertEqual(len(windows), 4)
        self.assertEqual(
            [round(window[0], 2) for window in windows],
            [0.0, 3.92, 7.92, 11.92],
        )
        self.assertEqual(windows[-1][1], 16.0)

    def test_sparse_sentence_boundaries_never_create_empty_scene_segments(self):
        narration = "One long spoken thought contains enough words for several scenes."
        segments = build_script._segment_narration(narration, 5)
        self.assertEqual(len(segments), 5)
        self.assertTrue(all(segment.split() for segment in segments))
        self.assertEqual(" ".join(segments), narration)

    def test_captions_break_on_punctuation_and_cap_length(self):
        words = [{"text": t, "start": i * 0.3, "end": i * 0.3 + 0.25}
                 for i, t in enumerate("THIS IS BIG. AGENTS NOW RUN REAL WORK".split())]
        chunks = generate_video._caption_chunks(words, 3, 18)
        self.assertEqual([" ".join(w["text"] for w in c) for c in chunks],
                         ["THIS IS BIG.", "AGENTS NOW RUN", "REAL WORK"])



class SceneVisualMatchTests(unittest.TestCase):
    def setUp(self):
        generate_video._reset_gemini_key_pool_state()

    def _response(self, payload):
        return SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "candidates": [{
                    "content": {"parts": [{"text": json.dumps(payload)}]}
                }]
            },
        )

    def _response_text(self, text):
        return SimpleNamespace(
            raise_for_status=lambda: None,
            json=lambda: {
                "candidates": [{
                    "content": {"parts": [{"text": text}]}
                }]
            },
        )

    def test_relevant_phone_repair_frames_pass_against_narration_beat(self):
        env_map = {
            "AI_GEMS_REQUIRE_SCENE_VISUAL_MATCH": "true",
            "GEMINI_API_KEY": "unit-test-key",
            "GEMINI_VISUAL_MATCH_MIN_SCORE": "0.78",
        }
        with (
            patch.dict(os.environ, env_map, clear=False),
            patch.object(generate_video, "_scene_visual_sample_frames", return_value=[b"f1", b"f2", b"f3"]),
            patch.object(generate_video.requests, "post", return_value=self._response({
                "match": True,
                "score": 0.94,
                "observed_subject": "Technician opens a smartphone and replaces its screen.",
                "reason": "The sampled frames visibly show phone repair tools and screen work.",
            })) as post,
        ):
            result = generate_video._verify_scene_visual_match(
                Path("phone-repair.mp4"),
                {"beat": "A technician carefully opens the phone and replaces the damaged screen."},
                "smartphone screen repair technician",
                "How a cracked phone screen is repaired",
            )
        self.assertTrue(result["passed"])
        self.assertEqual(result["status"], "matched")
        self.assertEqual(
            post.call_args.kwargs["headers"]["x-goog-api-key"],
            "unit-test-key",
        )
        self.assertEqual(post.call_args.kwargs["headers"]["Content-Type"], "application/json")
        self.assertNotIn("params", post.call_args.kwargs)
        generation_config = post.call_args.kwargs["json"]["generationConfig"]
        self.assertEqual(generation_config["responseMimeType"], "application/json")
        schema = generation_config["responseSchema"]
        self.assertEqual(schema["type"], "OBJECT")
        self.assertEqual(
            set(schema["required"]),
            {"match", "score", "observed_subject", "reason"},
        )
        self.assertEqual(schema["properties"]["match"]["type"], "BOOLEAN")
        sent = post.call_args.kwargs["json"]["contents"][0]["parts"][0]["text"]
        self.assertIn("replaces the damaged screen", sent)
        self.assertIn("judge only what is visibly present", sent)

    def test_unrelated_swimming_frames_are_rejected_for_phone_repair_beat(self):
        env_map = {
            "AI_GEMS_REQUIRE_SCENE_VISUAL_MATCH": "true",
            "GEMINI_API_KEY": "unit-test-key",
        }
        with (
            patch.dict(os.environ, env_map, clear=False),
            patch.object(generate_video, "_scene_visual_sample_frames", return_value=[b"f1", b"f2", b"f3"]),
            patch.object(generate_video.requests, "post", return_value=self._response({
                "match": False,
                "score": 0.03,
                "observed_subject": "A person swimming in a pool.",
                "reason": "No phone, repair tool, or device appears in the frames.",
            })),
        ):
            result = generate_video._verify_scene_visual_match(
                Path("swimming.mp4"),
                {"beat": "A technician carefully opens the phone and replaces the damaged screen."},
                "smartphone screen repair technician",
                "How a cracked phone screen is repaired",
            )
        self.assertFalse(result["passed"])
        self.assertEqual(result["status"], "rejected")
        self.assertIn("swimming", result["observed_subject"])

    def test_production_fails_closed_when_visual_verification_key_is_missing(self):
        with patch.dict(os.environ, {
            "AI_GEMS_REQUIRE_SCENE_VISUAL_MATCH": "true",
            "GEMINI_API_KEY": "",
        }, clear=False):
            with self.assertRaisesRegex(RuntimeError, "GEMINI_API_KEY is not configured"):
                generate_video._verify_scene_visual_match(
                    Path("phone-repair.mp4"),
                    {"beat": "A technician repairs a phone."},
                    "phone repair technician",
                    "Phone repair",
                )

    def test_visual_verification_is_explicitly_marked_when_not_required(self):
        with patch.dict(os.environ, {"AI_GEMS_REQUIRE_SCENE_VISUAL_MATCH": "false"}, clear=False):
            result = generate_video._verify_scene_visual_match(
                Path("unused.mp4"), {"beat": "A phone is repaired."}, "phone repair", "Phone repair"
            )
        self.assertEqual(result["status"], "not_required")
        self.assertTrue(result["passed"])


    @staticmethod
    def _http_error(status, headers=None):
        response = SimpleNamespace(status_code=status, headers=dict(headers or {}))

        def _raise():
            raise requests.HTTPError(f"{status} Server Error", response=response)

        return SimpleNamespace(status_code=status, raise_for_status=_raise, json=lambda: {})

    def _verify_phone(self):
        return generate_video._verify_scene_visual_match(
            Path("phone-repair.mp4"),
            {"beat": "A technician carefully opens the phone and replaces the damaged screen."},
            "smartphone screen repair technician",
            "How a cracked phone screen is repaired",
        )

    _MATCH = {
        "match": True,
        "score": 0.94,
        "observed_subject": "Technician opens a smartphone and replaces its screen.",
        "reason": "Frames show phone repair.",
    }
    _ENV = {
        "AI_GEMS_REQUIRE_SCENE_VISUAL_MATCH": "true",
        "GEMINI_API_KEY": "unit-test-key",
        "GEMINI_VISUAL_MODEL": "gemini-3.5-flash-lite",
        "GEMINI_FALLBACK_MODELS": "gemini-3.1-flash-lite",
        "GEMINI_FALLBACK_MODEL": "",
        "GEMINI_VISUAL_MIN_INTERVAL_SECONDS": "0",
    }

    def test_invalid_json_array_falls_back_to_configured_visual_model(self):
        responses = [self._response_text("[]"), self._response(self._MATCH)]
        with (
            patch.dict(os.environ, self._ENV, clear=False),
            patch.object(generate_video, "_scene_visual_sample_frames", return_value=[b"f1", b"f2", b"f3"]),
            patch.object(generate_video, "_wait_for_gemini_visual_request_slot") as rate_slot,
            patch.object(generate_video.requests, "post", side_effect=responses) as post,
        ):
            result = self._verify_phone()
        self.assertTrue(result["passed"])
        self.assertEqual(result["model"], "gemini-3.1-flash-lite")
        self.assertEqual(post.call_count, 2)
        self.assertEqual(rate_slot.call_count, 2)
        self.assertIn("gemini-3.1-flash-lite", post.call_args.args[0])

    def test_wrongly_typed_visual_verdict_falls_back_to_configured_model(self):
        malformed = dict(self._MATCH, match="true")
        responses = [self._response(malformed), self._response(self._MATCH)]
        with (
            patch.dict(os.environ, self._ENV, clear=False),
            patch.object(generate_video, "_scene_visual_sample_frames", return_value=[b"f1", b"f2", b"f3"]),
            patch.object(generate_video.requests, "post", side_effect=responses) as post,
        ):
            result = self._verify_phone()
        self.assertTrue(result["passed"])
        self.assertEqual(result["model"], "gemini-3.1-flash-lite")
        self.assertEqual(post.call_count, 2)

    def test_invalid_visual_verdicts_from_all_models_fail_closed(self):
        with (
            patch.dict(os.environ, self._ENV, clear=False),
            patch.object(generate_video, "_scene_visual_sample_frames", return_value=[b"f1", b"f2", b"f3"]),
            patch.object(
                generate_video.requests,
                "post",
                side_effect=[self._response_text("[]"), self._response({"match": "yes"})],
            ) as post,
        ):
            with self.assertRaisesRegex(RuntimeError, "All configured Gemini visual-verification models failed"):
                self._verify_phone()
        self.assertEqual(post.call_count, 2)

    def test_transient_503_is_retried_and_verification_still_passes(self):
        responses = [self._http_error(503), self._response(self._MATCH)]
        with (
            patch.dict(os.environ, self._ENV, clear=False),
            patch.object(generate_video, "_scene_visual_sample_frames", return_value=[b"f1", b"f2", b"f3"]),
            patch.object(generate_video.time, "sleep") as sleep,
            patch.object(generate_video.requests, "post", side_effect=responses) as post,
        ):
            result = self._verify_phone()
        self.assertTrue(result["passed"])
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once()

    def test_visual_request_spacing_defaults_to_ten_requests_per_minute(self):
        with (
            patch.dict(os.environ, {**self._ENV, "GEMINI_VISUAL_MIN_INTERVAL_SECONDS": "6"}, clear=False),
            patch.object(generate_video, "_GEMINI_VISUAL_LAST_REQUEST_AT", 100.0),
            patch.object(generate_video.time, "monotonic", side_effect=[103.0, 106.0]),
            patch.object(generate_video.time, "sleep") as sleep,
        ):
            generate_video._wait_for_gemini_visual_request_slot()
        sleep.assert_called_once_with(3.0)
        self.assertEqual(generate_video.GEMINI_VISUAL_MIN_INTERVAL_SECONDS, 6.0)

    def test_visual_verifier_honors_numeric_retry_after_header(self):
        responses = [
            self._http_error(429, {"Retry-After": "15"}),
            self._response(self._MATCH),
        ]
        with (
            patch.dict(os.environ, self._ENV, clear=False),
            patch.object(generate_video, "_scene_visual_sample_frames", return_value=[b"f1", b"f2", b"f3"]),
            patch.object(generate_video.time, "sleep") as sleep,
            patch.object(generate_video.requests, "post", side_effect=responses) as post,
        ):
            result = self._verify_phone()
        self.assertTrue(result["passed"])
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(15.0)

    def test_visual_verifier_caps_unreasonable_retry_after_header(self):
        responses = [
            self._http_error(429, {"Retry-After": "900"}),
            self._response(self._MATCH),
        ]
        with (
            patch.dict(os.environ, self._ENV, clear=False),
            patch.object(generate_video, "_scene_visual_sample_frames", return_value=[b"f1", b"f2", b"f3"]),
            patch.object(generate_video.time, "sleep") as sleep,
            patch.object(generate_video.requests, "post", side_effect=responses) as post,
        ):
            result = self._verify_phone()
        self.assertTrue(result["passed"])
        self.assertEqual(post.call_count, 2)
        sleep.assert_called_once_with(60.0)

    def test_persistent_503_falls_back_to_configured_gemini_model(self):
        responses = [self._http_error(503)] * 3 + [self._response(self._MATCH)]
        with (
            patch.dict(os.environ, self._ENV, clear=False),
            patch.object(generate_video, "_scene_visual_sample_frames", return_value=[b"f1", b"f2", b"f3"]),
            patch.object(generate_video.time, "sleep"),
            patch.object(generate_video.requests, "post", side_effect=responses) as post,
        ):
            result = self._verify_phone()
        self.assertTrue(result["passed"])
        self.assertEqual(result["model"], "gemini-3.1-flash-lite")
        self.assertEqual(post.call_count, 4)
        self.assertIn("gemini-3.1-flash-lite", post.call_args.args[0])

    def test_verification_fails_closed_when_every_model_stays_unavailable(self):
        with (
            patch.dict(os.environ, self._ENV, clear=False),
            patch.object(generate_video, "_scene_visual_sample_frames", return_value=[b"f1", b"f2", b"f3"]),
            patch.object(generate_video.time, "sleep"),
            patch.object(generate_video.requests, "post", side_effect=[self._http_error(503)] * 6) as post,
        ):
            with self.assertRaisesRegex(RuntimeError, "All configured Gemini visual-verification models failed"):
                self._verify_phone()
        self.assertEqual(post.call_count, 6)

    def test_non_transient_client_error_is_not_retried(self):
        with (
            patch.dict(os.environ, self._ENV, clear=False),
            patch.object(generate_video, "_scene_visual_sample_frames", return_value=[b"f1", b"f2", b"f3"]),
            patch.object(generate_video.time, "sleep") as sleep,
            patch.object(generate_video.requests, "post", side_effect=[self._http_error(400)]) as post,
        ):
            with self.assertRaises(requests.HTTPError):
                self._verify_phone()
        self.assertEqual(post.call_count, 1)
        sleep.assert_not_called()

    def test_visual_verifier_rotates_gemini_keys_on_429_without_logging_secrets(self):
        env_map = {
            **self._ENV,
            "GEMINI_API_KEYS": "visual-key-one,visual-key-two",
            "GEMINI_API_KEY": "visual-key-one",
        }
        responses = [self._http_error(429, {"Retry-After": "15"}), self._response(self._MATCH)]
        with (
            patch.dict(os.environ, env_map, clear=False),
            patch.object(generate_video, "_scene_visual_sample_frames", return_value=[b"f1", b"f2", b"f3"]),
            patch.object(generate_video.time, "sleep") as sleep,
            patch.object(generate_video.requests, "post", side_effect=responses) as post,
            patch.object(generate_video, "log") as logged,
        ):
            result = self._verify_phone()
        self.assertTrue(result["passed"])
        self.assertEqual(post.call_count, 2)
        self.assertEqual(post.call_args_list[0].kwargs["headers"]["x-goog-api-key"], "visual-key-one")
        self.assertEqual(post.call_args_list[1].kwargs["headers"]["x-goog-api-key"], "visual-key-two")
        sleep.assert_not_called()
        logged_text = " ".join(str(call.args[0]) for call in logged.call_args_list)
        self.assertNotIn("visual-key-one", logged_text)
        self.assertNotIn("visual-key-two", logged_text)

    def test_local_prerank_prefers_metadata_match_duration_and_freshness(self):
        ranked = generate_video._prerank_broll_candidates(
            [
                {
                    "id": "pexels:generic",
                    "provider": "Pexels",
                    "score": 1.0,
                    "title": "city skyline at dusk",
                    "duration": 2.0,
                    "creator": "Used Creator",
                },
                {
                    "id": "coverr:match",
                    "provider": "Coverr",
                    "score": 0.8,
                    "title": "technician repairing smartphone screen",
                    "tags": "phone repair technician",
                    "duration": 12.0,
                    "creator": "Fresh Creator",
                },
            ],
            "smartphone screen repair technician",
            recent_ids={"pexels:generic"},
            used_creators={"Used Creator"},
        )
        self.assertEqual(ranked[0]["id"], "coverr:match")

    def test_scene_visual_verify_budget_caps_gemini_calls_after_local_prerank(self):
        candidates = [
            {
                "id": f"coverr:candidate-{index}",
                "provider": "Coverr",
                "creator": f"Creator {index}",
                "score": 1.0 - (index * 0.01),
                "url": f"https://cdn.coverr.test/{index}.mp4",
                "source_url": f"https://coverr.co/{index}",
                "query": "smartphone screen repair technician",
                "title": f"smartphone screen repair technician {index}",
                "duration": 12,
            }
            for index in range(6)
        ]

        def fake_download(_candidate, destination, _timeout):
            Path(destination).write_bytes(b"moving-footage" * 512)
            return True

        with TemporaryDirectory() as temporary_dir:
            with (
                patch.dict(os.environ, {
                    "AI_GEMS_REQUIRE_SCENE_VISUAL_MATCH": "true",
                    "GEMINI_API_KEY": "unit-test-key",
                }, clear=False),
                patch.object(generate_video, "OUT", Path(temporary_dir)),
                patch.object(generate_video, "_contextual_fallback_queries", return_value=[]),
                patch.object(generate_video, "_coverr_search_variants", return_value=["smartphone screen repair technician"]),
                patch.object(generate_video, "_coverr_video_search", return_value=candidates),
                patch.object(generate_video, "_coverr_unused_cached_candidates", return_value=[]),
                patch.object(generate_video, "_pexels_video_search", return_value=[]),
                patch.object(generate_video, "_pixabay_video_search", return_value=[]),
                patch.object(generate_video, "_wikimedia_commons_video_search", return_value=[]),
                patch.object(generate_video, "_nasa_video_search", return_value=[]),
                patch.object(generate_video, "_download_candidate", side_effect=fake_download),
                patch.object(generate_video, "_video_motion_score", return_value=3.4),
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(generate_video, "_verify_scene_visual_match", return_value={
                    "passed": False, "status": "rejected", "score": 0.1, "observed_subject": "unrelated",
                }) as verify,
                patch.object(generate_video, "FOOTAGE_MAX_ALTERNATE_ATTEMPTS", 0),
            ):
                asset, provenance = generate_video._fetch_video_asset(
                    12,
                    {"broll": "smartphone screen repair technician", "fallback": "", "beat": "A technician repairs a phone."},
                    1920, 1080, set(), set(), set(), "horizontal",
                    context_title="Phone repair",
                )
        self.assertIsNone(asset)
        self.assertIsNone(provenance)
        self.assertLessEqual(verify.call_count, generate_video.GEMINI_VISUAL_MAX_VERIFIES_PER_SCENE)
        self.assertGreaterEqual(verify.call_count, 1)


class VisualDuplicateGuardTests(unittest.TestCase):
    def setUp(self):
        generate_video._reset_gemini_key_pool_state()
        self._footage_patches = [
            patch.object(generate_video, "_search_cache", {}),
            patch.object(generate_video, "_accepted_footage_sources", []),
            patch.object(generate_video, "_nasa_video_search", return_value=[]),
            patch.object(generate_video, "_coverr_unused_cached_candidates", return_value=[]),
        ]
        for item in self._footage_patches:
            item.start()

    def tearDown(self):
        for item in reversed(getattr(self, "_footage_patches", [])):
            item.stop()

    def _pattern_image(self, path, checker=False):
        from PIL import Image
        image = Image.new("RGB", (192, 128))
        pixels = []
        for y in range(128):
            for x in range(192):
                if checker:
                    value = 240 if ((x // 12) + (y // 12)) % 2 else 12
                    pixels.append((value, value, value))
                else:
                    value = int(35 + 0.8 * x + 0.2 * y) % 256
                    pixels.append((value, int(value * 0.65) % 256, 255 - value))
        image.putdata(pixels)
        image.save(path, format="PNG")

    def test_perceptual_hash_detects_the_same_image(self):
        with TemporaryDirectory() as temporary_dir:
            first = Path(temporary_dir) / "first.png"
            second = Path(temporary_dir) / "copy.png"
            self._pattern_image(first)
            self._pattern_image(second)
            first_hashes = generate_video._visual_hashes(first)
            second_hashes = generate_video._visual_hashes(second)
            self.assertEqual(first_hashes, second_hashes)
            match = generate_video._find_visual_duplicate(
                second_hashes, [{"id": "previous-channel-image", "visual_hashes": first_hashes}]
            )
            self.assertIsNotNone(match)
            self.assertEqual(match["id"], "previous-channel-image")

    def test_mirrored_image_is_rejected_as_reuse(self):
        from PIL import Image, ImageOps
        with TemporaryDirectory() as temporary_dir:
            original = Path(temporary_dir) / "original.png"
            mirrored = Path(temporary_dir) / "mirrored.png"
            self._pattern_image(original)
            with Image.open(original) as image:
                ImageOps.mirror(image).save(mirrored)
            original_hashes = generate_video._visual_hashes(original)
            mirrored_hashes = generate_video._visual_hashes(mirrored)
            match = generate_video._find_visual_duplicate(
                mirrored_hashes, [{"id": "original-scene", "visual_hashes": original_hashes}]
            )
            self.assertIsNotNone(match)
            self.assertEqual(match["id"], "original-scene")

    def test_cropped_image_is_rejected_as_reuse(self):
        from PIL import Image
        with TemporaryDirectory() as temporary_dir:
            original = Path(temporary_dir) / "original.png"
            cropped = Path(temporary_dir) / "cropped.png"
            self._pattern_image(original)
            with Image.open(original) as image:
                width, height = image.size
                image.crop((int(width * 0.1), int(height * 0.1),
                            int(width * 0.9), int(height * 0.9))).save(cropped)
            original_hashes = generate_video._visual_hashes(original)
            cropped_hashes = generate_video._visual_hashes(cropped)
            match = generate_video._find_visual_duplicate(
                cropped_hashes, [{"id": "original-scene", "visual_hashes": original_hashes}]
            )
            self.assertIsNotNone(match)
            self.assertEqual(match["id"], "original-scene")

    def test_perceptually_different_images_are_not_duplicates(self):
        with TemporaryDirectory() as temporary_dir:
            first = Path(temporary_dir) / "gradient.png"
            second = Path(temporary_dir) / "checker.png"
            self._pattern_image(first)
            self._pattern_image(second, checker=True)
            first_hashes = generate_video._visual_hashes(first)
            second_hashes = generate_video._visual_hashes(second)
            self.assertIsNone(generate_video._find_visual_duplicate(
                second_hashes, [{"id": "different-image", "visual_hashes": first_hashes}]
            ))

    def test_single_matching_video_frame_blocks_reuse(self):
        current_hashes = [
            "1111111111111111", "2222222222222222", "3333333333333333",
            "4444444444444444", "5555555555555555",
        ]
        history = [{
            "id": "old-video-containing-reused-scene",
            "visual_hashes": ["1111111111111111", "aaaaaaaaaaaaaaaa",
                              "bbbbbbbbbbbbbbbb", "cccccccccccccccc",
                              "dddddddddddddddd"],
        }]
        match = generate_video._find_visual_duplicate(current_hashes, history)
        self.assertIsNotNone(match)
        self.assertEqual(match["id"], "old-video-containing-reused-scene")

    def test_production_refuses_to_load_missing_visual_history(self):
        with TemporaryDirectory() as temporary_dir:
            missing = Path(temporary_dir) / "missing-history.json"
            with (
                patch.object(generate_video, "FOOTAGE_HISTORY_FILE", missing),
                patch.object(generate_video, "_history_is_required", return_value=True),
            ):
                with self.assertRaisesRegex(RuntimeError, "missing"):
                    generate_video._load_footage_history()

    def test_production_refuses_to_load_corrupt_visual_history(self):
        with TemporaryDirectory() as temporary_dir:
            corrupt = Path(temporary_dir) / "corrupt-history.json"
            corrupt.write_text("{not-json", encoding="utf-8")
            with (
                patch.object(generate_video, "FOOTAGE_HISTORY_FILE", corrupt),
                patch.object(generate_video, "_history_is_required", return_value=True),
            ):
                with self.assertRaisesRegex(RuntimeError, "unreadable"):
                    generate_video._load_footage_history()

    def test_production_refuses_to_continue_when_visual_history_cannot_be_saved(self):
        with TemporaryDirectory() as temporary_dir:
            blocker = Path(temporary_dir) / "not-a-directory"
            blocker.write_text("file", encoding="utf-8")
            impossible_history_path = blocker / "history.json"
            with (
                patch.object(generate_video, "FOOTAGE_HISTORY_FILE", impossible_history_path),
                patch.object(generate_video, "_history_is_required", return_value=True),
            ):
                with self.assertRaisesRegex(RuntimeError, "persisted"):
                    generate_video._save_footage_history([{
                        "id": "asset-1", "used_at": 1, "visual_hashes": ["1111111111111111"]
                    }])

    def test_seed_merges_fingerprints_from_all_ledger_rows_with_same_asset_id(self):
        with TemporaryDirectory() as temporary_dir:
            state = Path(temporary_dir) / "state"
            history_path = state / "footage_history.json"
            state.mkdir()
            history_path.write_text(json.dumps({"items": [{
                "id": "openverse:historic-asset",
                "provider": "Openverse",
                "visual_hashes": [],
                "used_at": 100,
            }]}), encoding="utf-8")
            ledger = Path(temporary_dir) / "ledger.json"
            ledger.write_text(json.dumps({"jobs": {
                "job-one": {"rendered_at": "2026-11-19T10:00:00+00:00",
                            "stock_sources": [{"id": "openverse:historic-asset", "visual_hashes": []}]},
                "job-two": {"rendered_at": "2026-11-20T10:00:00+00:00",
                            "stock_sources": [{"id": "openverse:historic-asset",
                                               "visual_hashes": ["1111111111111111", "2222222222222222"]}]},
            }}), encoding="utf-8")
            with (
                patch.object(seed_footage_history, "STATE", state),
                patch.object(seed_footage_history, "HISTORY", history_path),
                patch.object(seed_footage_history, "KNOWN_DUPLICATES", []),
                patch.object(sys, "argv", ["seed_footage_history.py", "--ledger", str(ledger)]),
            ):
                self.assertEqual(seed_footage_history.main(), 0)
            rows = json.loads(history_path.read_text(encoding="utf-8"))["items"]
            self.assertEqual(len(rows), 1)
            self.assertEqual(set(rows[0]["visual_hashes"]),
                             {"1111111111111111", "2222222222222222"})

    def test_stock_video_search_skips_low_motion_clip_and_tries_next_candidate(self):
        with TemporaryDirectory() as temporary_dir:
            output_dir = Path(temporary_dir)
            candidates = [
                {
                    "id": "pexels:static-clip",
                    "provider": "Pexels",
                    "creator": "Creator A",
                    "score": 1.0,
                    "url": "https://example.test/static.mp4",
                    "source_url": "https://pexels.com/static",
                    "query": "technology lab",
                },
                {
                    "id": "pexels:moving-clip",
                    "provider": "Pexels",
                    "creator": "Creator B",
                    "score": 0.95,
                    "url": "https://example.test/moving.mp4",
                    "source_url": "https://pexels.com/moving",
                    "query": "technology lab",
                },
            ]

            def download(candidate, destination, timeout_seconds=None):
                Path(destination).write_bytes(b"x" * 12_000)
                return True

            used_clips = set()
            with (
                patch.object(generate_video, "OUT", output_dir),
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(generate_video, "_coverr_video_search", return_value=[]),
                patch.object(generate_video, "_pexels_video_search", return_value=candidates),
                patch.object(generate_video, "_pixabay_video_search", return_value=[]),
                patch.object(generate_video, "_wikimedia_commons_video_search", return_value=[]),
                patch.object(generate_video, "_download_candidate", side_effect=download),
                patch.object(generate_video, "_video_motion_score", side_effect=[0.4, 3.2]) as motion,
                patch.object(generate_video, "_visual_hashes", return_value=["1111111111111111"]),
                patch.object(generate_video, "_verify_scene_visual_match", return_value={"passed": True, "status": "unit-test-stub"}),
                patch.object(generate_video, "FOOTAGE_MAX_ALTERNATE_ATTEMPTS", 0),
            ):
                asset, source = generate_video._fetch_video_asset(
                    0,
                    {"broll": "technology lab", "fallback": ""},
                    1920,
                    1080,
                    used_clips,
                    set(),
                    set(),
                    "horizontal",
                )

            self.assertIsNotNone(asset)
            self.assertTrue(Path(asset).is_file())
            self.assertEqual(source["id"], "pexels:moving-clip")
            self.assertEqual(source["motion_score"], 3.2)
            self.assertIn("pexels:static-clip", used_clips)
            self.assertIn("pexels:moving-clip", used_clips)
            self.assertEqual(motion.call_count, 2)
            self.assertFalse((output_dir / "scene_00_horizontal.mp4").read_bytes() == b"")

    def test_commons_video_is_used_when_registered_stock_apis_return_sparse_results(self):
        candidate = {
            "id": "wikimedia-commons-video:9001",
            "provider": "Wikimedia Commons Video",
            "url": "https://upload.wikimedia.test/server-room.webm",
            "score": 0.72,
            "creator": "Camera Operator",
            "source_url": "https://commons.wikimedia.org/wiki/File:Server_room.webm",
            "query": "server room maintenance",
            "title": "Server room maintenance.webm",
            "license": "cc0",
            "license_version": "CC0",
            "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        }
        def fake_download(_candidate, destination, _remaining):
            Path(destination).write_bytes(b"fake video data" * 2048)
            return True
        with (
            patch.object(generate_video, "_coverr_search_variants", return_value=["server room maintenance"]),
            patch.object(generate_video, "_coverr_video_search", return_value=[]),
            patch.object(generate_video, "_pexels_video_search", return_value=[]),
            patch.object(generate_video, "_pixabay_video_search", return_value=[]),
            patch.object(generate_video, "_wikimedia_commons_video_search", return_value=[candidate]) as commons,
            patch.object(generate_video, "_download_candidate", side_effect=fake_download),
            patch.object(generate_video, "_video_motion_score", return_value=3.0),
            patch.object(generate_video, "_visual_hashes", return_value=["2222222222222222"]),
            patch.object(generate_video, "_verify_scene_visual_match", return_value={"passed": True, "status": "unit-test-stub"}),
            patch.object(generate_video, "_longform_motion_required", return_value=True),
        ):
            asset, provenance = generate_video._fetch_video_asset(
                4, {"broll": "server room maintenance", "fallback": "data center engineer"},
                1920, 1080, set(), set(), set(), "horizontal"
            )
        self.assertTrue(asset)
        self.assertEqual(provenance["id"], candidate["id"])
        self.assertEqual(provenance["provider"], "Wikimedia Commons Video")
        self.assertEqual(provenance["license"], "cc0")
        self.assertEqual(provenance["media_type"], "video")
        commons.assert_called_once()
        Path(asset).unlink(missing_ok=True)
    def test_commons_is_tried_after_stock_candidates_all_fail_motion(self):
        stock_candidates = [
            {
                "id": f"coverr:low-motion-{index}",
                "provider": "Coverr",
                "url": f"https://coverr.test/low-motion-{index}.mp4",
                "score": 1.0,
                "creator": f"Creator {index}",
                "source_url": f"https://coverr.co/low-motion-{index}",
                "query": "server room maintenance",
            }
            for index in range(generate_video.FOOTAGE_MIN_UNIQUE_CANDIDATES)
        ]
        commons_candidate = {
            "id": "wikimedia-commons-video:last-resort-1",
            "provider": "Wikimedia Commons Video",
            "url": "https://upload.wikimedia.test/server-room.webm",
            "score": 0.72,
            "creator": "Camera Operator",
            "source_url": "https://commons.wikimedia.org/wiki/File:Server_room.webm",
            "query": "server room maintenance",
            "title": "Server room maintenance.webm",
            "license": "cc0",
            "license_version": "CC0",
            "license_url": "https://creativecommons.org/publicdomain/zero/1.0/",
        }

        def fake_download(_candidate, destination, _remaining):
            Path(destination).write_bytes(b"fake video data" * 2048)
            return True

        with TemporaryDirectory() as temporary_dir:
            output_dir = Path(temporary_dir)
            with (
                patch.object(generate_video, "OUT", output_dir),
                patch.object(generate_video, "_coverr_search_variants", return_value=["server room maintenance"]),
                patch.object(generate_video, "_coverr_video_search", return_value=stock_candidates),
                patch.object(generate_video, "_pexels_video_search", return_value=[]),
                patch.object(generate_video, "_pixabay_video_search", return_value=[]),
                patch.object(generate_video, "_wikimedia_commons_video_search", return_value=[commons_candidate]) as commons,
                patch.object(generate_video, "_download_candidate", side_effect=fake_download),
                patch.object(
                    generate_video, "_video_motion_score",
                    side_effect=[0.1] * len(stock_candidates) + [3.0],
                ),
                patch.object(generate_video, "_visual_hashes", return_value=["3333333333333333"]),
                patch.object(generate_video, "_verify_scene_visual_match", return_value={"passed": True, "status": "unit-test-stub"}),
                patch.object(generate_video, "_longform_motion_required", return_value=True),
            ):
                asset, provenance = generate_video._fetch_video_asset(
                    41,
                    {"broll": "server room maintenance", "fallback": ""},
                    1920, 1080, set(), set(), set(), "horizontal",
                )

        self.assertTrue(asset)
        self.assertEqual(provenance["id"], commons_candidate["id"])
        self.assertEqual(provenance["provider"], "Wikimedia Commons Video")
        self.assertEqual(provenance["license"], "cc0")
        self.assertEqual(provenance["media_type"], "video")
        self.assertEqual(provenance["motion_score"], 3.0)
        commons.assert_called_once()
        Path(asset).unlink(missing_ok=True)

    def test_coverr_broadens_query_after_one_unused_clip_is_found(self):
        with TemporaryDirectory() as temporary_dir:
            output_dir = Path(temporary_dir)
            first_page_pool = [{
                "id": "coverr:static-specific",
                "provider": "Coverr",
                "creator": "Creator A",
                "score": 1.0,
                "url": "https://example.test/static-specific.mp4",
                "source_url": "https://coverr.co/static-specific",
                "query": "robotics assembly",
            }]
            broader_pool = [
                {
                    "id": "coverr:static-specific",
                    "provider": "Coverr",
                    "creator": "Creator A",
                    "score": 1.0,
                    "url": "https://example.test/static-specific.mp4",
                    "source_url": "https://coverr.co/static-specific",
                    "query": "robotics",
                },
                {
                    "id": "coverr:moving-general",
                    "provider": "Coverr",
                    "creator": "Creator B",
                    "score": 0.95,
                    "url": "https://example.test/moving-general.mp4",
                    "source_url": "https://coverr.co/moving-general",
                    "query": "robotics",
                },
            ]

            downloaded_ids = []

            def download(candidate, destination, timeout_seconds=None):
                downloaded_ids.append(candidate["id"])
                Path(destination).write_bytes(b"x" * 12_000)
                return True

            used_clips = set()
            with (
                patch.object(generate_video, "OUT", output_dir),
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "_coverr_search_variants",
                    return_value=["robotics assembly", "robotics"],
                ),
                patch.object(
                    generate_video, "_coverr_video_search",
                    side_effect=[first_page_pool, broader_pool],
                ) as coverr_search,
                patch.object(generate_video, "_pexels_video_search", return_value=[]),
                patch.object(generate_video, "_pixabay_video_search", return_value=[]),
                patch.object(generate_video, "_wikimedia_commons_video_search", return_value=[]),
                patch.object(generate_video, "_download_candidate", side_effect=download),
                patch.object(generate_video, "_video_motion_score", side_effect=[0.3, 3.4]),
                patch.object(generate_video, "_visual_hashes", return_value=["4444444444444444"]),
                patch.object(generate_video, "_verify_scene_visual_match", return_value={"passed": True, "status": "unit-test-stub"}),
                patch.object(generate_video, "FOOTAGE_MAX_ALTERNATE_ATTEMPTS", 0),
            ):
                asset, source = generate_video._fetch_video_asset(
                    0,
                    {"broll": "robotics assembly", "fallback": ""},
                    1920,
                    1080,
                    used_clips,
                    set(),
                    set(),
                    "horizontal",
                )

            self.assertEqual(coverr_search.call_count, 2)
            self.assertEqual(source["id"], "coverr:moving-general")
            self.assertEqual(source["motion_score"], 3.4)
            self.assertTrue(Path(asset).is_file())
            self.assertIn("coverr:static-specific", used_clips)
            # The same Coverr ID appeared twice across variants, but was only
            # downloaded and motion-scored once.
            self.assertEqual(downloaded_ids, [
                "coverr:static-specific", "coverr:moving-general",
            ])

    def test_stock_video_search_never_relaxes_global_history_blocklist(self):
        from pathlib import Path
        from unittest.mock import patch
        with TemporaryDirectory() as temporary_dir:
            old_candidate = {
                "id": "pexels:already-used", "provider": "Pexels",
                "creator": "Old Creator", "score": 1, "url": "https://example.test/old",
            }
            with (
                patch.object(generate_video, "OUT", Path(temporary_dir)),
                patch.object(generate_video, "_pexels_video_search", return_value=[old_candidate]),
                patch.object(generate_video, "_pixabay_video_search", return_value=[]),
                # Isolate this blocklist test from live network-backed providers.
                patch.object(generate_video, "_coverr_video_search", return_value=[]),
                patch.object(generate_video, "_wikimedia_commons_video_search", return_value=[]),
                patch.object(generate_video, "_download_candidate") as download,
            ):
                asset, source = generate_video._fetch_video_asset(
                    0, {"broll": "cinematic technology lab", "fallback": "technology lab"},
                    1920, 1080, set(), set(), {"pexels:already-used"}, "horizontal",
                )
            self.assertIsNone(asset)
            self.assertIsNone(source)
            download.assert_not_called()

    def test_editorial_recovery_does_not_reuse_previous_scene_alternate_angle(self):
        """Regression for AI-GEMS run 52691697655 (DIJITOL NOMAD, scene 35/84).

        Scene 1 keeps a unique alternate angle. Scene 2 rejects every stock
        candidate as a duplicate and falls back to the original editorial
        recovery layout, which breaks out before alt_path is assigned. The
        stale alt_path from scene 1 must not leak into scene 2.

        The editorial still layout is only reachable when strict motion is
        off; production sets AI_GEMS_LONGFORM_REQUIRE_MOTION=true, where
        PR #175 recovers real moving footage instead. That strict path is
        covered by test_strict_motion_recovery_does_not_reuse_previous_scene_alternate_angle.
        """
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            primary = root / "scene1_primary.png"
            alternate = root / "scene1_alternate.png"
            repeated = root / "scene2_repeated.png"
            recovery = root / "scene2_recovery.jpg"
            self._pattern_image(primary)
            self._pattern_image(alternate, checker=True)
            from PIL import Image, ImageDraw
            stripes = Image.new("RGB", (192, 128), (250, 250, 250))
            draw = ImageDraw.Draw(stripes)
            for y in range(0, 128, 16):
                draw.rectangle((0, y, 191, y + 5), fill=(10, 10, 10))
            stripes.save(repeated, format="PNG")
            repeated_hashes = generate_video._visual_hashes(repeated)
            history = [{
                "id": "coverr:already-used",
                "provider": "Coverr",
                "visual_hashes": repeated_hashes,
                "used_at": 1,
                "slug": "earlier-story",
                "variant": "horizontal",
            }]
            script = {
                "post": {"slug": "alt-leak", "title": "Keyboard development", "image_url": ""},
                "scene_prompts": [
                    "HOOK|broll:software developer laptop|fallback:laptop",
                    "EXPLAIN|broll:software developer laptop|fallback:laptop",
                ],
            }
            cfg = {"video": {"horizontal": {"w": 1920, "h": 1080}}}

            def fake_recovery(destination, *args, **kwargs):
                self._pattern_image(destination, checker=True)
                # Make the recovery layout distinct from the checker alternate.
                from PIL import Image, ImageOps
                with Image.open(destination) as image:
                    ImageOps.invert(image.convert("RGB")).save(destination)
                return destination, {"id": "original-editorial:recovery", "provider": "Original editorial artwork"}, ["0f0f0f0f0f0f0f0f"]

            def repeated_candidate(*args, **kwargs):
                # A rejected duplicate is deleted, so hand back a fresh copy each attempt.
                stripes.save(repeated, format="PNG")
                return str(repeated), {"alt_source": None}, {"id": "coverr:already-used", "provider": "Coverr"}

            calls = {"n": 0}

            def fake_fetch(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    return (str(primary), {"alt": str(alternate), "alt_source": {"id": "pexels:alt", "provider": "Pexels"}},
                            {"id": "pexels:primary", "provider": "Pexels"})
                return repeated_candidate()
            with (
                patch.dict(os.environ, {"AI_GEMS_LONGFORM_REQUIRE_MOTION": ""}),
                patch.object(generate_video, "_load_footage_history", return_value=history),
                patch.object(generate_video, "_save_footage_history"),
                patch.object(generate_video, "_fetch_scene", side_effect=fake_fetch),
                patch.object(generate_video, "_render_unique_original_editorial_visual", side_effect=fake_recovery) as recover,
            ):
                assets, sources = generate_video.fetch_scene_assets(script, cfg, "horizontal")

            self.assertEqual(recover.call_count, 1)
            self.assertEqual(len(assets), 2)
            self.assertTrue(str(assets[1][0]).endswith("scene_01_horizontal_unique_editorial_recovery.jpg"), assets[1][0])
            self.assertIn("original-editorial:recovery", {item.get("id") for item in sources})
            self.assertNotIn("generated-image:0f0f0f0f0f0f0f0f", {item.get("id") for item in sources})

    def test_strict_motion_recovery_does_not_reuse_previous_scene_alternate_angle(self):
        """Strict-motion counterpart of the scene 35/84 stale-alternate regression.

        Production runs with AI_GEMS_LONGFORM_REQUIRE_MOTION=true. Scene 1 keeps
        a unique alternate angle. Scene 2 rejects every stock candidate as a
        duplicate, so strict recovery must supply unique moving MP4 footage.
        Scene 2 must not inherit scene 1's alternate angle, must not use the
        still editorial layout, and must not record scene 1's alternate again.
        """
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            primary = root / "scene1_primary.png"
            alternate = root / "scene1_alternate.png"
            repeated = root / "scene2_repeated.png"
            self._pattern_image(primary)
            self._pattern_image(alternate, checker=True)
            from PIL import Image, ImageDraw
            stripes = Image.new("RGB", (192, 128), (250, 250, 250))
            draw = ImageDraw.Draw(stripes)
            for y in range(0, 128, 16):
                draw.rectangle((0, y, 191, y + 5), fill=(10, 10, 10))
            stripes.save(repeated, format="PNG")
            history = [{
                "id": "coverr:already-used",
                "provider": "Coverr",
                "visual_hashes": generate_video._visual_hashes(repeated),
                "used_at": 1,
                "slug": "earlier-story",
                "variant": "horizontal",
            }]
            script = {
                "post": {"slug": "alt-leak-strict", "title": "Keyboard development", "image_url": ""},
                "scene_prompts": [
                    "HOOK|broll:software developer laptop|fallback:laptop",
                    "EXPLAIN|broll:software developer laptop|fallback:laptop",
                ],
            }
            cfg = {"video": {"horizontal": {"w": 1920, "h": 1080}}}
            recovered = root / "scene_01_horizontal_motion_recovery_3.mp4"
            recovered.write_bytes(b"clip" * 512)

            calls = {"n": 0}

            def fake_fetch(*args, **kwargs):
                calls["n"] += 1
                if calls["n"] == 1:
                    return (str(primary), {"alt": str(alternate), "alt_source": {"id": "pexels:alt", "provider": "Pexels"}},
                            {"id": "pexels:primary", "provider": "Pexels"})
                stripes.save(repeated, format="PNG")
                return str(repeated), {"alt_source": None}, {"id": "coverr:already-used", "provider": "Coverr"}

            with (
                patch.dict(os.environ, {"AI_GEMS_LONGFORM_REQUIRE_MOTION": "true"}),
                patch.object(generate_video, "_load_footage_history", return_value=history),
                patch.object(generate_video, "_save_footage_history"),
                patch.object(generate_video, "_fetch_scene", side_effect=fake_fetch),
                patch.object(generate_video, "_render_unique_original_editorial_visual") as editorial,
                patch.object(
                    generate_video, "_recover_unique_real_footage",
                    return_value=(str(recovered), {"alt": None, "alt_source": None},
                                  {"id": "pexels:fresh-motion", "provider": "Pexels"}, ["123456789abcdef0"]),
                ) as motion_recovery,
            ):
                assets, sources = generate_video.fetch_scene_assets(script, cfg, "horizontal")

            self.assertEqual(motion_recovery.call_count, 1)
            self.assertEqual(motion_recovery.call_args.args[0], 1)
            editorial.assert_not_called()
            self.assertEqual(len(assets), 2)
            self.assertEqual(assets[1][0], str(recovered))
            self.assertTrue(str(assets[1][0]).endswith(".mp4"), assets[1][0])
            self.assertNotEqual(Path(assets[1][0]).resolve(), alternate.resolve())
            self.assertIsNone((assets[1][1] or {}).get("alt"))
            source_ids = [item.get("id") for item in sources]
            self.assertIn("pexels:fresh-motion", source_ids)
            self.assertEqual(source_ids.count("pexels:alt"), 1, source_ids)
            self.assertFalse(any(str(i).startswith("generated-image:") for i in source_ids), source_ids)

    def _strict_duplicate_fixture(self, root):
        repeated = root / "repeated.png"
        from PIL import Image, ImageDraw
        stripes = Image.new("RGB", (192, 128), (250, 250, 250))
        draw = ImageDraw.Draw(stripes)
        for y in range(0, 128, 16):
            draw.rectangle((0, y, 191, y + 5), fill=(10, 10, 10))
        stripes.save(repeated, format="PNG")
        history = [{
            "id": "coverr:already-used",
            "provider": "Coverr",
            "visual_hashes": generate_video._visual_hashes(repeated),
            "used_at": 1,
            "slug": "earlier-story",
            "variant": "horizontal",
        }]

        def fake_fetch(*args, **kwargs):
            stripes.save(repeated, format="PNG")
            return str(repeated), {"alt_source": None}, {"id": "coverr:already-used", "provider": "Coverr"}

        return repeated, history, fake_fetch

    def test_strict_motion_duplicate_exhaustion_recovers_real_mp4_not_editorial_still(self):
        """Regression for AI-GEMS run 52703217524 (DIJITOL NOMAD, scene 73/84).

        Every stock candidate was a near-duplicate, then the original editorial
        layout (a still JPG) was accepted and the real-footage gate failed with
        "scene 73 is not an MP4 video source". In strict motion mode the
        recovery must return real moving footage and never the editorial still.
        """
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            repeated, history, fake_fetch = self._strict_duplicate_fixture(root)
            recovered = root / "scene_00_horizontal_motion_recovery_1.mp4"
            recovered.write_bytes(b"clip" * 512)
            script = {
                "post": {"slug": "strict-recovery", "title": "Keyboard development", "image_url": ""},
                "scene_prompts": ["EXPLAIN|broll:software developer laptop|fallback:laptop"],
            }
            cfg = {"video": {"horizontal": {"w": 1920, "h": 1080}}}
            with (
                patch.dict(os.environ, {"AI_GEMS_LONGFORM_REQUIRE_MOTION": "true"}),
                patch.object(generate_video, "_load_footage_history", return_value=history),
                patch.object(generate_video, "_save_footage_history"),
                patch.object(generate_video, "_fetch_scene", side_effect=fake_fetch),
                patch.object(generate_video, "_render_unique_original_editorial_visual") as editorial,
                patch.object(
                    generate_video, "_recover_unique_real_footage",
                    return_value=(str(recovered), {"alt": None}, {"id": "pexels:fresh", "provider": "Pexels"}, ["123456789abcdef0"]),
                ) as motion_recovery,
            ):
                assets, sources = generate_video.fetch_scene_assets(script, cfg, "horizontal")
            self.assertEqual(motion_recovery.call_count, 1)
            editorial.assert_not_called()
            self.assertEqual(assets[0][0], str(recovered))
            self.assertTrue(str(assets[0][0]).endswith(".mp4"))
            self.assertEqual(sources[0]["id"], "pexels:fresh")

    def test_strict_motion_duplicate_exhaustion_fails_closed_without_still(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            repeated, history, fake_fetch = self._strict_duplicate_fixture(root)
            script = {
                "post": {"slug": "strict-recovery", "title": "Keyboard development", "image_url": ""},
                "scene_prompts": ["EXPLAIN|broll:software developer laptop|fallback:laptop"],
            }
            cfg = {"video": {"horizontal": {"w": 1920, "h": 1080}}}
            with (
                patch.dict(os.environ, {"AI_GEMS_LONGFORM_REQUIRE_MOTION": "true"}),
                patch.object(generate_video, "_load_footage_history", return_value=history),
                patch.object(generate_video, "_save_footage_history"),
                patch.object(generate_video, "_fetch_scene", side_effect=fake_fetch),
                patch.object(generate_video, "_render_unique_original_editorial_visual") as editorial,
                patch.object(generate_video, "_recover_unique_real_footage", return_value=None),
            ):
                with self.assertRaises(RuntimeError) as ctx:
                    generate_video.fetch_scene_assets(script, cfg, "horizontal")
            editorial.assert_not_called()
            self.assertIn("no unique visual", str(ctx.exception))

    def test_motion_recovery_rejects_still_and_duplicate_candidates(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            still = root / "downloaded.mp4"
            history = [{"id": "coverr:old", "provider": "Coverr", "visual_hashes": ["aaaaaaaaaaaaaaaa"], "used_at": 1}]

            def fake_video_asset(index, meta, *args, **kwargs):
                still.write_bytes(b"clip" * 512)
                return str(still), {"id": "pexels:cand", "provider": "Pexels"}

            common = dict(
                index=72, prompt="EXPLAIN|broll:software developer laptop|fallback:laptop",
                target_w=1920, target_h=1080, slug="s", variant="horizontal",
                context_title="Keyboard", applicable_history=history,
            )
            # A candidate whose perceptual hash matches history is rejected.
            with (
                patch.object(generate_video, "OUT", root),
                patch.object(generate_video, "_contextual_fallback_queries", return_value=["office team meeting"]),
                patch.object(generate_video, "_fetch_video_asset", side_effect=fake_video_asset),
                patch.object(generate_video, "_video_motion_score", return_value=9.0),
                patch.object(generate_video, "_visual_hashes", return_value=["aaaaaaaaaaaaaaaa"]),
                patch.object(generate_video, "_coverr_unused_cached_candidates", return_value=[]),
            ):
                result = generate_video._recover_unique_real_footage(
                    used_clips=set(), used_creators=set(), recent_ids=set(), **common
                )
            self.assertIsNone(result)

            # A unique candidate with visible motion is accepted as MP4.
            with (
                patch.object(generate_video, "OUT", root),
                patch.object(generate_video, "_contextual_fallback_queries", return_value=["office team meeting"]),
                patch.object(generate_video, "_fetch_video_asset", side_effect=fake_video_asset),
                patch.object(generate_video, "_video_motion_score", return_value=9.0),
                patch.object(generate_video, "_visual_hashes", return_value=["123456789abcdef0"]),
                patch.object(generate_video, "_coverr_unused_cached_candidates", return_value=[]),
            ):
                result = generate_video._recover_unique_real_footage(
                    used_clips=set(), used_creators=set(), recent_ids=set(), **common
                )
            self.assertIsNotNone(result)
            self.assertTrue(result[0].endswith(".mp4"))
            self.assertEqual(result[2]["id"], "pexels:cand")

            # A static candidate (low motion score) is rejected.
            with (
                patch.object(generate_video, "OUT", root),
                patch.object(generate_video, "_contextual_fallback_queries", return_value=["office team meeting"]),
                patch.object(generate_video, "_fetch_video_asset", side_effect=fake_video_asset),
                patch.object(generate_video, "_video_motion_score", return_value=0.1),
                patch.object(generate_video, "_visual_hashes", return_value=["123456789abcdef0"]),
                patch.object(generate_video, "_coverr_unused_cached_candidates", return_value=[]),
            ):
                result = generate_video._recover_unique_real_footage(
                    used_clips=set(), used_creators=set(), recent_ids=set(), **common
                )
            self.assertIsNone(result)

    def test_additional_motion_recovery_keeps_duplicate_checks(self):
        for accept_additional in (True, False):
            with self.subTest(accept_additional=accept_additional), TemporaryDirectory() as temporary_dir:
                root = Path(temporary_dir)
                calls = []

                def fetch(index, meta, *args, **kwargs):
                    calls.append(meta["broll"])
                    path = root / f"download-{len(calls)}.mp4"
                    path.write_bytes(b"video" * 100)
                    return str(path), {"id": f"pexels:{len(calls)}", "provider": "Pexels"}

                def duplicate(hashes, history):
                    if accept_additional and len(calls) > 6:
                        return None
                    return {"id": "old"}

                with (
                    patch.object(generate_video, "OUT", root),
                    patch.object(generate_video, "_contextual_fallback_queries",
                                 return_value=[f"office query {i}" for i in range(6)]),
                    patch.object(generate_video, "_fetch_video_asset", side_effect=fetch),
                    patch.object(generate_video, "_video_motion_score", return_value=9.0),
                    patch.object(generate_video, "_visual_hashes", return_value=["123456789abcdef0"]),
                    patch.object(generate_video, "_find_visual_duplicate", side_effect=duplicate),
                    patch.object(generate_video, "_coverr_unused_cached_candidates", return_value=[]),
                ):
                    result = generate_video._recover_unique_real_footage(
                        2, "EXPLAIN|broll:software developer laptop|fallback:laptop",
                        1920, 1080, "s", "horizontal", set(), set(), set(), "AI news", []
                    )
                if accept_additional:
                    self.assertIsNotNone(result)
                    self.assertTrue(Path(result[0]).suffix == ".mp4")
                    self.assertEqual(len(calls), 7)
                else:
                    self.assertIsNone(result)
                    self.assertEqual(len(calls), 14)
                self.assertEqual(len(set(calls)), len(calls))

    def test_scene_fetch_retries_duplicate_asset_before_accepting_new_one(self):
        with TemporaryDirectory() as temporary_dir:
            repeated = Path(temporary_dir) / "repeated.png"
            unique = Path(temporary_dir) / "unique.png"
            self._pattern_image(repeated)
            self._pattern_image(unique, checker=True)
            repeated_hashes = generate_video._visual_hashes(repeated)
            history = [{
                "id": "old-cross-channel-asset",
                "provider": "Openverse",
                "visual_hashes": repeated_hashes,
                "used_at": 1,
                "slug": "same-story",
                "variant": "vertical",
            }]
            script = {
                "post": {"slug": "same-story", "title": "A new story", "image_url": ""},
                "scene_prompts": ["HOOK|broll:topic-specific image|fallback:topic image"],
            }
            cfg = {"video": {"horizontal": {"w": 1920, "h": 1080}}}

            with (
                patch.object(generate_video, "_load_footage_history", return_value=history),
                patch.object(generate_video, "_save_footage_history") as save_history,
                patch.object(generate_video, "_fetch_scene", side_effect=[
                    (str(repeated), {"alt_source": None}, {"id": "pexels:copy", "provider": "Pexels"}),
                    (str(unique), {}, {"id": "pixabay:unique", "provider": "Pixabay"}),
                ]) as fetch,
            ):
                assets, sources = generate_video.fetch_scene_assets(script, cfg, "horizontal")

            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(assets[0][0], str(unique))
            self.assertFalse(repeated.exists())
            self.assertEqual(sources[0]["id"], "pixabay:unique")
            save_history.assert_called_once()


    def test_force_original_visual_skips_stock_searches_and_uses_editorial_art(self):
        with TemporaryDirectory() as temporary_dir:
            output_dir = Path(temporary_dir)

            def render_original(destination, width, height, slug, index, variant,
                                meta, context_title, run_identity):
                destination.write_bytes(b"x" * 12_000)
                return {
                    "id": "original-editorial:forced-final",
                    "provider": "Original editorial artwork",
                    "theme": "technology",
                }

            with (
                patch.dict("os.environ", {"AI_GEMS_LONGFORM_REQUIRE_MOTION": ""}),
                patch.object(generate_video, "OUT", output_dir),
                patch.object(generate_video, "_fetch_video_asset") as video,
                patch.object(generate_video, "_fetch_openverse_scene") as openverse,
                patch.object(generate_video, "_fetch_commons_scene") as commons,
                patch.object(generate_video, "_render_original_editorial_visual",
                             side_effect=render_original) as render,
            ):
                asset, meta, source = generate_video._fetch_scene(
                    4,
                    "scene, scene_type:EXPLAIN|broll:technology team|fallback:server room",
                    1920, 1080, "visual-attempt-4", None,
                    set(), set(), set(), "horizontal", "A technology story",
                    force_original=True,
                )

            self.assertTrue(Path(asset).is_file())
            self.assertEqual(source["id"], "original-editorial:forced-final")
            self.assertEqual(meta["topic_context"], "A technology story")
            render.assert_called_once()
            video.assert_not_called()
            openverse.assert_not_called()
            commons.assert_not_called()

    def test_scene_fetch_uses_original_art_on_the_final_duplicate_retry(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            repeated_template = root / "repeated-template.png"
            unique_template = root / "unique-template.png"
            self._pattern_image(repeated_template)
            self._pattern_image(unique_template, checker=True)
            repeated_hashes = generate_video._visual_hashes(repeated_template)
            history = [{
                "id": "old-cross-channel-asset",
                "provider": "Openverse",
                "visual_hashes": repeated_hashes,
                "used_at": 1,
                "slug": "same-story",
                "variant": "vertical",
            }]
            script = {
                "post": {"slug": "same-story", "title": "A new story", "image_url": ""},
                "scene_prompts": ["HOOK|broll:topic-specific image|fallback:topic image"],
            }
            cfg = {"video": {"horizontal": {"w": 1920, "h": 1080}}}
            force_flags = []

            def fake_fetch_scene(*args, **kwargs):
                force_original = kwargs.get("force_original", False)
                force_flags.append(force_original)
                attempt = len(force_flags)
                asset = root / f"attempt-{attempt}.png"
                source_template = unique_template if force_original else repeated_template
                asset.write_bytes(source_template.read_bytes())
                source = {
                    "id": "original-editorial:unique-final" if force_original else f"openverse:duplicate-{attempt}",
                    "provider": "Original editorial artwork" if force_original else "Openverse",
                }
                return str(asset), {"alt_source": None}, source

            with (
                patch.object(generate_video, "_load_footage_history", return_value=history),
                patch.object(generate_video, "_save_footage_history"),
                patch.object(generate_video, "_fetch_scene", side_effect=fake_fetch_scene) as fetch,
            ):
                assets, sources = generate_video.fetch_scene_assets(script, cfg, "horizontal")

            self.assertEqual(fetch.call_count, generate_video.VISUAL_SELECTION_ATTEMPTS)
            self.assertEqual(
                force_flags,
                [False] * (generate_video.VISUAL_SELECTION_ATTEMPTS - 1) + [True],
            )
            self.assertEqual(sources[0]["id"], "original-editorial:unique-final")
            self.assertTrue(Path(assets[0][0]).is_file())


    def test_original_editorial_art_mosaic_is_unique_across_same_topic_scenes(self):
        with TemporaryDirectory() as temporary_dir:
            output_dir = Path(temporary_dir)
            history = []
            meta = {
                "topic_context": "AI data center infrastructure and GPU server facilities",
                "broll": "data center server racks and liquid cooling infrastructure",
                "fallback": "AI computing infrastructure",
            }
            for index in range(12):
                destination = output_dir / f"infrastructure-{index:02d}.jpg"
                source = generate_video._render_original_editorial_visual(
                    destination,
                    1280,
                    720,
                    f"infrastructure-scene-{index}",
                    index,
                    "horizontal",
                    meta,
                    "AI infrastructure is expanding as demand for computing capacity grows",
                    "github:original-art-mosaic-regression:1",
                )
                hashes = generate_video._visual_hashes(destination)
                duplicate = generate_video._find_visual_duplicate(hashes, history)
                self.assertIsNone(
                    duplicate,
                    f"procedural infrastructure visual {index} collided with {duplicate}",
                )
                history.append({"id": source["id"], "visual_hashes": hashes})


    def test_original_editorial_recovery_retries_until_global_history_passes(self):
        with TemporaryDirectory() as temporary_dir:
            destination = Path(temporary_dir) / "recovery.jpg"
            calls = []

            def render_candidate(path, width, height, slug, index, variant,
                                 meta, context_title, run_identity):
                calls.append((slug, variant))
                path.write_bytes((f"candidate-{len(calls)}".encode("utf-8")) * 4000)
                return {
                    "id": f"original-editorial:candidate-{len(calls)}",
                    "provider": "Original editorial artwork",
                    "theme": "technology",
                }

            with (
                patch.object(generate_video, "_render_original_editorial_visual",
                             side_effect=render_candidate),
                patch.object(generate_video, "_visual_hashes",
                             return_value=["1234567890abcdef"]),
                patch.object(generate_video, "_find_visual_duplicate",
                             side_effect=[
                                 {"id": "historic-visual-one"},
                                 {"id": "historic-visual-two"},
                                 None,
                             ]),
            ):
                asset, source, hashes = generate_video._render_unique_original_editorial_visual(
                    destination, 1920, 1080, "sample-story", 0,
                    "horizontal", {"broll": "AI research laboratory"},
                    "A story about AI research", [{"id": "historic"}],
                    "github:recovery-test:1",
                )

            self.assertTrue(Path(asset).is_file())
            self.assertEqual(len(calls), 3)
            self.assertEqual(source["id"], "original-editorial:candidate-3")
            self.assertEqual(source["visual_hashes"], hashes)
            self.assertEqual(hashes, ["1234567890abcdef"])


class ProductionVisualQualityGateTests(unittest.TestCase):
    def test_production_refuses_generic_editorial_filler_when_real_visuals_are_required(self):
        from types import SimpleNamespace

        with TemporaryDirectory() as temporary_dir:
            with (
                patch.object(generate_video, "OUT", Path(temporary_dir)),
                patch.object(generate_video, "_fetch_video_asset", return_value=(None, None)),
                patch.object(generate_video, "_fetch_openverse_scene", return_value=(None, None)),
                patch.object(generate_video, "_fetch_commons_scene", return_value=(None, None)),
                patch.object(generate_video, "_contextual_fallback_queries", return_value=[]),
                patch.object(generate_video.requests, "get",
                             return_value=SimpleNamespace(status_code=402, content=b"")),
                patch.object(generate_video.time, "sleep"),
                patch.object(generate_video, "POLLINATIONS_ATTEMPTS", 1),
                patch.object(generate_video, "_render_original_editorial_visual") as editorial,
                patch.dict(os.environ, {"AI_GEMS_LONGFORM_REQUIRE_REAL_VISUALS": "true"}),
            ):
                with self.assertRaisesRegex(RuntimeError, "refusing generic template art"):
                    generate_video._fetch_scene(
                        0,
                        "scene_type:EXPLAIN|broll:documentary research lab|fallback:science laboratory",
                        1280, 720, "strict-visual-test", None,
                        set(), set(), set(), "horizontal", "A research story",
                    )
            editorial.assert_not_called()



class StrictNarrationAndVisualTextTests(unittest.TestCase):
    def test_male_edge_voice_failure_does_not_fall_back_to_unverified_gtts(self):
        with TemporaryDirectory() as temporary_dir:
            cfg = {
                "voice": {
                    "name": "en-US-AndrewNeural",
                    "rate": "+0%",
                    "pitch": "+0Hz",
                    "clone": False,
                },
                "video": {"require_male_voice": True},
            }
            with (
                patch.object(generate_video, "OUT", Path(temporary_dir)),
                patch.object(generate_video.asyncio, "run", side_effect=RuntimeError("mock Edge failure")),
                patch.object(generate_video.time, "sleep"),
            ):
                with self.assertRaisesRegex(RuntimeError, "male Edge TTS narrator"):
                    generate_video._make_voice_fallback("A short test narration.", cfg)

    def test_required_male_edge_voice_retries_transient_failures_then_succeeds(self):
        with TemporaryDirectory() as temporary_dir:
            cfg = {
                "voice": {
                    "name": "en-US-AndrewNeural",
                    "rate": "+0%",
                    "pitch": "+0Hz",
                    "clone": False,
                },
                "video": {"require_male_voice": True},
            }
            attempts = {"count": 0}

            async def fake_tts(_text, _voice, _rate, _pitch, out_path):
                attempts["count"] += 1
                if attempts["count"] < 3:
                    raise RuntimeError("transient Edge websocket failure")
                Path(out_path).write_bytes(b"valid-edge-audio" * 256)
                return [{"text": "A", "start": 0.0, "end": 0.5}]

            with (
                patch.object(generate_video, "OUT", Path(temporary_dir)),
                patch.object(generate_video, "_tts", new=fake_tts),
                patch.object(generate_video, "ffprobe_duration", return_value=12.0),
                patch.object(generate_video.time, "sleep") as sleep,
            ):
                audio, duration, timings, provider = generate_video._make_voice_fallback(
                    "A short test narration.", cfg
                )
                self.assertTrue(Path(audio).is_file())

        self.assertEqual(attempts["count"], 3)
        self.assertEqual(sleep.call_args_list[0].args[0], 2)
        self.assertEqual(sleep.call_args_list[1].args[0], 5)
        self.assertEqual(duration, 12.0)
        self.assertEqual(provider, "edge-tts")
        self.assertEqual(len(timings), 1)

    def test_required_male_edge_voice_reports_final_provider_error_without_substitution(self):
        with TemporaryDirectory() as temporary_dir:
            cfg = {
                "voice": {
                    "name": "en-US-AndrewNeural",
                    "rate": "+0%",
                    "pitch": "+0Hz",
                    "clone": False,
                },
                "video": {"require_male_voice": True},
            }

            async def failed_tts(*_args):
                raise RuntimeError("HTTP 403: Edge websocket rejected request")

            with (
                patch.object(generate_video, "OUT", Path(temporary_dir)),
                patch.object(generate_video, "_tts", new=failed_tts),
                patch.object(generate_video.time, "sleep"),
                patch.object(generate_video, "_gtts_fallback") as gtts,
            ):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "failed after 8 attempts: RuntimeError: HTTP 403",
                ):
                    generate_video._make_voice_fallback("A short test narration.", cfg)
            gtts.assert_not_called()

    def test_motion_scene_fallback_contains_no_brand_or_unrelated_text(self):
        page = motion_cards.motion_scene_html(
            "text-free-card",
            1920,
            1080,
            "EXPLAIN",
            "CHANNEL BRAND AND UNRELATED HEADING",
            "irrelevant search phrase",
            seed=7,
        )
        self.assertNotIn("CHANNEL BRAND", page)
        self.assertNotIn("UNRELATED HEADING", page)
        self.assertNotIn("irrelevant search phrase", page)


class NoLoopRealFootageTests(unittest.TestCase):
    def test_strict_shot_planner_slices_unique_source_frames_without_overlap(self):
        source = Path("unique-stock-clip.mp4")
        with (
            patch.object(generate_video, "_longform_motion_required", return_value=True),
            patch.object(generate_video, "ffprobe_duration", return_value=8.0),
        ):
            shots = generate_video._plan_shots(
                [(source, {})],
                [(0.0, 6.0)],
                fps=25,
                cfg={"video": {"shot_seconds": 2.8}},
                total_frames=150,
            )
        self.assertGreaterEqual(len(shots), 2)
        intervals = [
            (shot["source_offset"], shot["source_offset"] + shot["frames"] / 25)
            for shot in shots
        ]
        self.assertAlmostEqual(intervals[0][0], 0.0, places=3)
        for previous, current in zip(intervals, intervals[1:]):
            self.assertLessEqual(previous[1], current[0] + 0.05)

    def test_strict_planner_rebalances_small_cut_shift_using_unused_unique_footage(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            donor = root / "long-donor.mp4"
            short = root / "slightly-short.mp4"
            donor.touch()
            short.touch()
            durations = {donor: 12.0, short: 8.83}

            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "ffprobe_duration",
                    side_effect=lambda path: durations.get(Path(path), 0.0),
                ),
            ):
                shots = generate_video._plan_shots(
                    [(donor, {}), (short, {})],
                    [(0.0, 8.0), (8.0, 17.05)],
                    fps=25,
                    cfg={"video": {"shot_seconds": 2.8}},
                    total_frames=426,
                )

        self.assertEqual(sum(shot["frames"] for shot in shots), 426)
        second_scene = [shot for shot in shots if shot["scene"] == 1]
        self.assertTrue(second_scene)
        self.assertAlmostEqual(min(shot["start"] for shot in second_scene), 8.20, delta=0.02)
        self.assertLessEqual(
            max(shot["source_offset"] + shot["frames"] / 25 for shot in second_scene),
            durations[short] + 0.05,
        )
        for source in (donor, short):
            intervals = sorted(
                (
                    shot["source_offset"],
                    shot["source_offset"] + shot["frames"] / 25,
                )
                for shot in shots if Path(shot["asset"]) == source
            )
            for previous, current in zip(intervals, intervals[1:]):
                self.assertLessEqual(previous[1], current[0] + 0.05)

    def test_strict_planner_does_not_borrow_more_than_available_boundary_slack(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            donor = root / "no-spare.mp4"
            short = root / "short.mp4"
            donor.touch()
            short.touch()
            durations = {donor: 8.0, short: 8.83}

            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "ffprobe_duration",
                    side_effect=lambda path: durations.get(Path(path), 0.0),
                ),
            ):
                with self.assertRaisesRegex(RuntimeError, "refusing to loop, freeze, or repeat footage"):
                    generate_video._plan_shots(
                        [(donor, {}), (short, {})],
                        [(0.0, 8.0), (8.0, 17.05)],
                        fps=25,
                        cfg={"video": {"shot_seconds": 2.8}},
                        total_frames=426,
                    )

    def test_strict_shot_planner_rejects_source_shorter_than_scene(self):
        with (
            patch.object(generate_video, "_longform_motion_required", return_value=True),
            patch.object(generate_video, "ffprobe_duration", return_value=5.5),
        ):
            with self.assertRaisesRegex(RuntimeError, "refusing to loop, freeze, or repeat footage"):
                generate_video._plan_shots(
                    [(Path("short-stock-clip.mp4"), {})],
                    [(0.0, 6.0)],
                    fps=25,
                    cfg={"video": {"shot_seconds": 2.8}},
                    total_frames=150,
                )

    def test_strict_shot_planner_combines_primary_and_validated_alternate_clips(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            primary = root / "primary.mp4"
            alternate = root / "alternate.mp4"
            primary.touch()
            alternate.touch()
            durations = {primary: 5.5, alternate: 5.5}

            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "ffprobe_duration",
                    side_effect=lambda path: durations.get(Path(path), 0.0),
                ),
            ):
                shots = generate_video._plan_shots(
                    [(primary, {"scene_type": "EXPLAIN", "alt": alternate})],
                    [(0.0, 9.0)],
                    fps=25,
                    cfg={"video": {"shot_seconds": 2.6}},
                    total_frames=225,
                )

        self.assertEqual({Path(shot["asset"]) for shot in shots}, {primary, alternate})
        self.assertEqual(sum(shot["frames"] for shot in shots), 225)
        for source in (primary, alternate):
            intervals = sorted(
                (
                    shot["source_offset"],
                    shot["source_offset"] + shot["frames"] / 25,
                )
                for shot in shots if Path(shot["asset"]) == source
            )
            self.assertTrue(intervals)
            for previous, current in zip(intervals, intervals[1:]):
                self.assertLessEqual(previous[1], current[0] + 0.05)
            self.assertLessEqual(intervals[-1][1], durations[source] + 0.05)

    def test_strict_shot_planner_uses_short_alternate_only_for_remaining_unique_time(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            primary = root / "primary.mp4"
            alternate = root / "alternate.mp4"
            primary.touch()
            alternate.touch()
            durations = {primary: 5.5, alternate: 1.5}

            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "ffprobe_duration",
                    side_effect=lambda path: durations.get(Path(path), 0.0),
                ),
            ):
                shots = generate_video._plan_shots(
                    [(primary, {"scene_type": "EXPLAIN", "alt": alternate})],
                    [(0.0, 6.5)],
                    fps=25,
                    cfg={"video": {"shot_seconds": 2.6}},
                    total_frames=163,
                )

        self.assertEqual({Path(shot["asset"]) for shot in shots}, {primary, alternate})
        self.assertEqual(sum(shot["frames"] for shot in shots), 163)
        for shot in shots:
            self.assertLessEqual(
                shot["source_offset"] + shot["frames"] / 25,
                durations[Path(shot["asset"])] + 0.05,
            )

    def test_strict_shot_planner_still_rejects_insufficient_combined_unique_footage(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            primary = root / "primary.mp4"
            alternate = root / "alternate.mp4"
            primary.touch()
            alternate.touch()
            durations = {primary: 5.5, alternate: 0.3}

            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "ffprobe_duration",
                    side_effect=lambda path: durations.get(Path(path), 0.0),
                ),
            ):
                with self.assertRaisesRegex(RuntimeError, "refusing to loop, freeze, or repeat footage"):
                    generate_video._plan_shots(
                        [(primary, {"scene_type": "EXPLAIN", "alt": alternate})],
                        [(0.0, 6.5)],
                        fps=25,
                        cfg={"video": {"shot_seconds": 2.6}},
                        total_frames=163,
                    )

    def test_short_scene_without_alternate_gets_distinct_coverage_clip_before_gate(self):
        """Run 52733320018: scene 21 lost its alternate angle as a duplicate and had
        8.72s of footage for a 9.84s window; rebalancing left 0.10s unavailable."""
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            left = root / "left-donor.mp4"
            primary = root / "scene-21-primary.mp4"
            right = root / "right-donor.mp4"
            coverage = root / "scene-21-coverage.mp4"
            for path in (left, primary, right, coverage):
                path.touch()
            durations = {left: 12.0, primary: 8.72, right: 12.0, coverage: 6.0}
            scene_assets = [(left, {}), (primary, {"scene_type": "EXPLAIN", "alt": None}), (right, {})]
            windows = [(0.0, 6.0), (6.0, 15.84), (15.84, 21.84)]
            script = {"post": {"slug": "scene-21-regression", "title": "Coverage"}, "scene_prompts": ["a", "b", "c"]}
            cfg = {"video": {"shot_seconds": 2.8, "horizontal": {"w": 1920, "h": 1080}}}
            recovered = (str(coverage), {"alt": None}, {"id": "pexels:coverage-21", "provider": "Pexels", "media_type": "video", "motion_score": 4.0}, ["ffff0000ffff0000"])

            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "ffprobe_duration",
                    side_effect=lambda path: durations.get(Path(path), 0.0),
                ),
                patch.object(generate_video, "_load_footage_history", return_value=[]),
                patch.object(generate_video, "_save_footage_history") as save_history,
                patch.object(generate_video, "_visual_hashes", return_value=["0f0f0f0f0f0f0f0f"]),
                patch.object(generate_video, "_recover_unique_real_footage", return_value=recovered) as recover,
            ):
                covered = generate_video._cover_short_strict_scenes_with_distinct_footage(
                    scene_assets, windows, script, cfg, "horizontal"
                )
                shots = generate_video._plan_shots(
                    covered, windows, fps=25, cfg=cfg, total_frames=546,
                )

        recover.assert_called_once()
        self.assertEqual(recover.call_args.args[0], 1)
        save_history.assert_called_once()
        self.assertEqual(Path(covered[1][1]["alt"]), coverage)
        scene_two = [shot for shot in shots if shot["scene"] == 1]
        self.assertEqual({Path(shot["asset"]) for shot in scene_two}, {primary, coverage})
        self.assertAlmostEqual(
            sum(shot["end"] - shot["start"] for shot in scene_two), 9.84, delta=0.05
        )
        for source in (left, primary, right, coverage):
            intervals = sorted(
                (shot["source_offset"], shot["source_offset"] + shot["frames"] / 25)
                for shot in shots if Path(shot["asset"]) == source
            )
            for previous, current in zip(intervals, intervals[1:]):
                self.assertLessEqual(previous[1], current[0] + 0.05)
            if intervals:
                self.assertLessEqual(intervals[-1][1], durations[source] + 0.05)
        for shot in shots:
            self.assertEqual(Path(shot["asset"]).suffix, ".mp4")

    def test_short_scene_still_fails_gate_when_no_distinct_coverage_clip_exists(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            left = root / "left-donor.mp4"
            primary = root / "scene-21-primary.mp4"
            right = root / "right-donor.mp4"
            for path in (left, primary, right):
                path.touch()
            durations = {left: 12.0, primary: 8.72, right: 12.0}
            scene_assets = [(left, {}), (primary, {"scene_type": "EXPLAIN", "alt": None}), (right, {})]
            windows = [(0.0, 6.0), (6.0, 15.84), (15.84, 21.84)]

            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "ffprobe_duration",
                    side_effect=lambda path: durations.get(Path(path), 0.0),
                ),
                patch.object(generate_video, "_load_footage_history", return_value=[]),
                patch.object(generate_video, "_save_footage_history"),
                patch.object(generate_video, "_visual_hashes", return_value=["0f0f0f0f0f0f0f0f"]),
                patch.object(generate_video, "_recover_unique_real_footage", return_value=None),
            ):
                covered = generate_video._cover_short_strict_scenes_with_distinct_footage(
                    scene_assets, windows, {"post": {"slug": "x"}, "scene_prompts": []},
                    {"video": {"horizontal": {"w": 1920, "h": 1080}}}, "horizontal",
                )
                with self.assertRaisesRegex(RuntimeError, "refusing to loop, freeze, or repeat footage"):
                    generate_video._plan_shots(
                        covered, windows, fps=25, cfg={"video": {"shot_seconds": 2.8}}, total_frames=546,
                    )

    def test_scenes_with_enough_unique_footage_do_not_fetch_coverage_clips(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            first = root / "first.mp4"
            second = root / "second.mp4"
            first.touch()
            second.touch()
            durations = {first: 8.0, second: 8.0}
            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "ffprobe_duration",
                    side_effect=lambda path: durations.get(Path(path), 0.0),
                ),
                patch.object(generate_video, "_recover_unique_real_footage") as recover,
            ):
                scene_assets = [(first, {}), (second, {})]
                result = generate_video._cover_short_strict_scenes_with_distinct_footage(
                    scene_assets, [(0.0, 6.0), (6.0, 12.0)], {"post": {}}, {"video": {}}, "horizontal",
                )
        recover.assert_not_called()
        self.assertEqual([Path(asset) for asset, _meta in result], [first, second])

    def test_strict_clip_encoder_never_uses_stream_loop(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            source = root / "unique-stock-clip.mp4"
            output = root / "master.mp4"
            calls = []
            def record_run(command, **kwargs):
                calls.append([str(value) for value in command])
            with (
                patch.object(generate_video, "OUT", root),
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(generate_video, "ffprobe_duration", return_value=8.0),
                patch.object(generate_video, "run", side_effect=record_run),
            ):
                generate_video.build_clip(
                    [(source, {})],
                    [(0.0, 6.0)],
                    {"w": 1920, "h": 1080},
                    25,
                    output,
                    cfg={"video": {"shot_seconds": 2.8}},
                    total_duration=6.0,
                )
            self.assertGreaterEqual(len(calls), 3)
            self.assertTrue(all("-stream_loop" not in call for call in calls))

    def _assert_strict_shots_fit_sources(self, shots, durations, fps=25):
        consumed = {}
        for shot in shots:
            source = Path(shot["asset"])
            seconds = shot["frames"] / fps
            offset = float(shot["source_offset"])
            previous = consumed.get(source, 0.0)
            self.assertGreaterEqual(offset + 1e-9, previous)
            self.assertLessEqual(offset + seconds, durations[source] + 0.05)
            consumed[source] = offset + seconds

    def test_frame_rounded_shot_cannot_overrun_source_after_planner_accepts_window(self):
        """Run 52753238158: planner accepted scene 13, then shot 43 exceeded its clip.

        Production fps=25 and shot_seconds=2.8. A 5.54s window that starts at 79.48s
        encodes as 69+70 frames. The 5.50s primary clip is within the 50ms window
        slack, but the second shot's planned 2.77s offset plus 70 frames needs 5.57s.
        """
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            primary = root / "scene-13-primary.mp4"
            primary.touch()
            durations = {primary: 5.50}
            windows = [(79.48, 85.02)]
            cfg = {"video": {"shot_seconds": 2.8, "fps": 25}}
            total_frames = int(round(85.02 * 25))

            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "ffprobe_duration",
                    side_effect=lambda path: durations.get(Path(path), 0.0),
                ),
            ):
                with self.assertRaisesRegex(
                    RuntimeError, "refusing to loop, freeze, or repeat footage|refusing to loop or replay footage"
                ):
                    generate_video._plan_shots(
                        [(primary, {"scene_type": "EXPLAIN"})],
                        windows,
                        fps=25,
                        cfg=cfg,
                        total_frames=total_frames,
                    )

    def test_quantized_short_scene_gets_coverage_before_shot_43_encoder_gate(self):
        """Coverage must treat frame-rounded encoder duration as the real footage need."""
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            primary = root / "scene-13-primary.mp4"
            coverage = root / "scene-13-coverage.mp4"
            primary.touch()
            coverage.touch()
            durations = {primary: 5.50, coverage: 4.00}
            windows = [(79.48, 85.02)]
            script = {
                "post": {"slug": "shot-43-regression", "title": "Coverage"},
                "scene_prompts": ["person using smartphone app"],
            }
            cfg = {"video": {"shot_seconds": 2.8, "fps": 25, "horizontal": {"w": 1920, "h": 1080}}}
            recovered = (
                str(coverage),
                {"alt": None},
                {
                    "id": "pexels:coverage-13",
                    "provider": "Pexels",
                    "media_type": "video",
                    "motion_score": 4.0,
                },
                ["ffff0000ffff0000"],
            )
            total_frames = int(round(85.02 * 25))

            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "ffprobe_duration",
                    side_effect=lambda path: durations.get(Path(path), 0.0),
                ),
                patch.object(generate_video, "_load_footage_history", return_value=[]),
                patch.object(generate_video, "_save_footage_history") as save_history,
                patch.object(generate_video, "_visual_hashes", return_value=["0f0f0f0f0f0f0f0f"]),
                patch.object(generate_video, "_recover_unique_real_footage", return_value=recovered) as recover,
            ):
                covered = generate_video._cover_short_strict_scenes_with_distinct_footage(
                    [(primary, {"scene_type": "EXPLAIN", "alt": None})],
                    windows, script, cfg, "horizontal",
                )
                shots = generate_video._plan_shots(
                    covered, windows, fps=25, cfg=cfg, total_frames=total_frames,
                )

        recover.assert_called()
        save_history.assert_called()
        self.assertEqual(Path(covered[0][1]["alt"]), coverage)
        self.assertEqual({Path(shot["asset"]) for shot in shots}, {primary, coverage})
        self._assert_strict_shots_fit_sources(shots, durations)
        self.assertEqual(sum(shot["frames"] for shot in shots), total_frames - int(round(79.48 * 25)))

    def test_quantized_short_scene_still_fails_closed_without_coverage_footage(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            primary = root / "scene-13-primary.mp4"
            primary.touch()
            durations = {primary: 5.50}
            windows = [(79.48, 85.02)]
            cfg = {"video": {"shot_seconds": 2.8, "fps": 25, "horizontal": {"w": 1920, "h": 1080}}}

            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "ffprobe_duration",
                    side_effect=lambda path: durations.get(Path(path), 0.0),
                ),
                patch.object(generate_video, "_load_footage_history", return_value=[]),
                patch.object(generate_video, "_save_footage_history"),
                patch.object(generate_video, "_visual_hashes", return_value=["0f0f0f0f0f0f0f0f"]),
                patch.object(generate_video, "_recover_unique_real_footage", return_value=None),
            ):
                covered = generate_video._cover_short_strict_scenes_with_distinct_footage(
                    [(primary, {"scene_type": "EXPLAIN", "alt": None})],
                    windows, {"post": {"slug": "x"}, "scene_prompts": []}, cfg, "horizontal",
                )
                with self.assertRaisesRegex(
                    RuntimeError, "refusing to loop, freeze, or repeat footage|refusing to loop or replay footage"
                ):
                    generate_video._plan_shots(
                        covered, windows, fps=25, cfg=cfg, total_frames=int(round(85.02 * 25)),
                    )

    def test_aligned_source_offsets_keep_encoder_gate_from_overrunning_a_rounded_shot(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            source = root / "unique-stock-clip.mp4"
            output = root / "master.mp4"
            source.touch()
            calls = []

            def record_run(command, **kwargs):
                calls.append([str(value) for value in command])

            with (
                patch.object(generate_video, "OUT", root),
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(generate_video, "ffprobe_duration", return_value=5.56),
                patch.object(generate_video, "run", side_effect=record_run),
            ):
                generate_video.build_clip(
                    [(source, {"scene_type": "EXPLAIN"})],
                    [(79.48, 85.02)],
                    {"w": 1920, "h": 1080},
                    25,
                    output,
                    cfg={"video": {"shot_seconds": 2.8, "fps": 25}},
                    total_duration=85.02,
                )

            self.assertGreaterEqual(len(calls), 2)
            self.assertTrue(all("-stream_loop" not in call for call in calls))
            offsets = []
            frames = []
            for call in calls:
                if "-ss" in call and "-frames:v" in call:
                    offsets.append(float(call[call.index("-ss") + 1]))
                    frames.append(int(call[call.index("-frames:v") + 1]))
            self.assertEqual(len(offsets), 2)
            self.assertAlmostEqual(offsets[0], 0.0, places=3)
            self.assertAlmostEqual(offsets[1], frames[0] / 25, places=3)
            self.assertLessEqual(offsets[1] + frames[1] / 25, 5.56 + 0.05)

    def test_motion_recovery_does_not_unlink_existing_scene_primary_or_alternate(self):
        """Run 52833825370: coverage recovery for scene 6 reused index 5 and
        `_fetch_video_asset` deleted scene_05_horizontal.mp4 before searching."""
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            primary = root / "scene_05_horizontal.mp4"
            alternate = root / "scene_05_horizontal_b.mp4"
            primary.write_bytes(b"primary-scene-clip")
            alternate.write_bytes(b"alternate-scene-clip")
            with (
                patch.object(generate_video, "OUT", root),
                patch.object(generate_video, "_contextual_fallback_queries", return_value=["office team meeting"]),
                patch.object(generate_video, "_coverr_search_variants", return_value=["office team meeting"]),
                patch.object(generate_video, "_coverr_video_search", return_value=[]),
                patch.object(generate_video, "_pexels_video_search", return_value=[]),
                patch.object(generate_video, "_pixabay_video_search", return_value=[]),
                patch.object(generate_video, "_wikimedia_commons_video_search", return_value=[]),
                patch.object(generate_video, "_nasa_video_search", return_value=[]),
                patch.object(generate_video, "_coverr_unused_cached_candidates", return_value=[]),
                patch.object(generate_video, "_unused_footage_segment_candidates", return_value=[]),
                patch.object(generate_video, "_commons_video_search_queries", return_value=[]),
                patch.object(generate_video, "FOOTAGE_SCENE_BUDGET_SECONDS", 3),
            ):
                result = generate_video._recover_unique_real_footage(
                    5, "EXPLAIN|broll:train passengers traveling|fallback:train",
                    1920, 1080, "scene-6-coverage", "horizontal",
                    set(), set(), set(), "digital nomad", [],
                )
            self.assertIsNone(result)
            self.assertTrue(primary.is_file())
            self.assertEqual(primary.read_bytes(), b"primary-scene-clip")
            self.assertTrue(alternate.is_file())
            self.assertEqual(alternate.read_bytes(), b"alternate-scene-clip")

    def test_missing_primary_clip_is_replaced_with_unique_moving_footage_before_gate(self):
        """Invalid/missing primary duration must be replaced before the strict gate."""
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            missing_primary = root / "scene_05_horizontal.mp4"
            replacement = root / "scene-06-replacement.mp4"
            replacement.touch()
            durations = {replacement: 16.0}
            recovered = (
                str(replacement),
                {"alt": None},
                {
                    "id": "pexels:replacement-6",
                    "provider": "Pexels",
                    "media_type": "video",
                    "motion_score": 4.2,
                },
                ["ffff0000ffff0000"],
            )
            scene_assets = [(missing_primary, {"scene_type": "EXPLAIN", "alt": None})]
            windows = [(0.0, 14.96)]
            script = {
                "post": {"slug": "scene-6-invalid-duration", "title": "Replacement"},
                "scene_prompts": ["train passengers traveling"],
            }
            cfg = {"video": {"shot_seconds": 2.8, "fps": 25, "horizontal": {"w": 1920, "h": 1080}}}

            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "ffprobe_duration",
                    side_effect=lambda path: durations.get(Path(path), 0.0),
                ),
                patch.object(generate_video, "_load_footage_history", return_value=[]),
                patch.object(generate_video, "_save_footage_history") as save_history,
                patch.object(generate_video, "_visual_hashes", return_value=["0f0f0f0f0f0f0f0f"]),
                patch.object(generate_video, "_recover_unique_real_footage", return_value=recovered) as recover,
            ):
                repaired = generate_video._replace_unusable_strict_scene_clips(
                    scene_assets, script, cfg, "horizontal"
                )
                shots = generate_video._plan_shots(
                    repaired, windows, fps=25, cfg=cfg, total_frames=374,
                )

        recover.assert_called()
        save_history.assert_called_once()
        self.assertEqual(Path(repaired[0][0]), replacement)
        self.assertEqual(repaired[0][1]["coverage_sources"][0]["id"], "pexels:replacement-6")
        self.assertTrue(shots)
        self.assertEqual({Path(shot["asset"]) for shot in shots}, {replacement})
        for shot in shots:
            self.assertEqual(Path(shot["asset"]).suffix, ".mp4")
            self.assertLessEqual(shot["source_offset"] + shot["frames"] / 25, 16.0 + 0.05)

    def test_unusable_primary_duration_still_fails_gate_without_replacement_footage(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            primary = root / "scene_05_horizontal.mp4"
            primary.touch()
            scene_assets = [(primary, {"scene_type": "EXPLAIN"})]
            windows = [(0.0, 6.0)]
            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(generate_video, "ffprobe_duration", return_value=0.0),
                patch.object(generate_video, "_load_footage_history", return_value=[]),
                patch.object(generate_video, "_save_footage_history"),
                patch.object(generate_video, "_visual_hashes", return_value=["0f0f0f0f0f0f0f0f"]),
                patch.object(generate_video, "_recover_unique_real_footage", return_value=None),
            ):
                repaired = generate_video._replace_unusable_strict_scene_clips(
                    scene_assets, {"post": {"slug": "x"}, "scene_prompts": []},
                    {"video": {"horizontal": {"w": 1920, "h": 1080}}}, "horizontal",
                )
                with self.assertRaisesRegex(
                    RuntimeError, "invalid primary clip duration"
                ):
                    generate_video._plan_shots(
                        repaired, windows, fps=25, cfg={"video": {"shot_seconds": 2.8}},
                        total_frames=150,
                    )

    def test_valid_alternate_replaces_unusable_primary_without_new_search(self):
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            primary = root / "broken-primary.mp4"
            alternate = root / "valid-alternate.mp4"
            primary.touch()
            alternate.touch()
            durations = {primary: 0.0, alternate: 8.0}
            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "ffprobe_duration",
                    side_effect=lambda path: durations.get(Path(path), 0.0),
                ),
                patch.object(generate_video, "_recover_unique_real_footage") as recover,
            ):
                repaired = generate_video._replace_unusable_strict_scene_clips(
                    [(primary, {"alt": alternate, "alt_source": {"id": "coverr:alt"}})],
                    {"post": {"slug": "x"}, "scene_prompts": []},
                    {"video": {}}, "horizontal",
                )
                shots = generate_video._plan_shots(
                    repaired, [(0.0, 6.0)], fps=25,
                    cfg={"video": {"shot_seconds": 2.8}}, total_frames=150,
                )
        recover.assert_not_called()
        self.assertEqual(Path(repaired[0][0]), alternate)
        self.assertIsNone(repaired[0][1].get("alt"))
        self.assertEqual({Path(shot["asset"]) for shot in shots}, {alternate})

    def test_short_scene_coverage_keeps_primary_when_recovery_downloads_separately(self):
        """Coverage may add another unique clip, but it must keep a usable primary."""
        with TemporaryDirectory() as temporary_dir:
            root = Path(temporary_dir)
            primary = root / "scene_05_horizontal.mp4"
            coverage = root / "scene_05_horizontal_motion_recovery_1_extra.mp4"
            primary.touch()
            coverage.touch()
            durations = {primary: 9.80, coverage: 8.0}
            recovered = (
                str(coverage), {"alt": None},
                {"id": "pexels:35333121", "provider": "Pexels", "media_type": "video", "motion_score": 4.0},
                ["ffff0000ffff0000"],
            )
            with (
                patch.object(generate_video, "_longform_motion_required", return_value=True),
                patch.object(
                    generate_video, "ffprobe_duration",
                    side_effect=lambda path: durations.get(Path(path), 0.0),
                ),
                patch.object(generate_video, "_load_footage_history", return_value=[]),
                patch.object(generate_video, "_save_footage_history"),
                patch.object(generate_video, "_visual_hashes", return_value=["0f0f0f0f0f0f0f0f"]),
                patch.object(generate_video, "_recover_unique_real_footage", return_value=recovered),
            ):
                covered = generate_video._cover_short_strict_scenes_with_distinct_footage(
                    [(primary, {"scene_type": "EXPLAIN", "alt": None})],
                    [(0.0, 14.96)],
                    {"post": {"slug": "scene-6", "title": "Coverage"}, "scene_prompts": ["train"]},
                    {"video": {"shot_seconds": 2.8, "fps": 25, "horizontal": {"w": 1920, "h": 1080}}},
                    "horizontal",
                )
                shots = generate_video._plan_shots(
                    covered, [(0.0, 14.96)], fps=25,
                    cfg={"video": {"shot_seconds": 2.8, "fps": 25}},
                    total_frames=374,
                )
                self.assertTrue(primary.is_file())
                self.assertEqual(Path(covered[0][0]), primary)
                self.assertEqual({Path(shot["asset"]) for shot in shots}, {primary, coverage})

class CoverageSourceManifestTests(unittest.TestCase):
    """Late coverage clips must be credited and included in the final visual gate."""

    def _source(self, name, provider="Pexels", fingerprint="0000000000000000"):
        return {
            "id": f"{provider.casefold()}:{name}",
            "provider": provider,
            "creator": f"Creator {name}",
            "source_url": f"https://example.com/{name}",
            "query": "city traffic",
            "scene": 0,
            "variant": "horizontal",
            "media_type": "video",
            "motion_score": 4.0,
            "visual_hashes": [fingerprint],
        }

    def setUp(self):
        from contextlib import ExitStack
        import random

        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.root = Path(self.stack.enter_context(TemporaryDirectory()))
        self.stack.enter_context(patch.dict("os.environ", {
            "AI_GEMS_LONGFORM_REQUIRE_MOTION": "true",
            "AI_GEMS_LONGFORM_REQUIRE_REAL_VISUALS": "true",
        }))
        rng = random.Random(179)
        self.fingerprints = []
        while len(self.fingerprints) < 5:
            value = f"{rng.getrandbits(64):016x}"
            if all((int(value, 16) ^ int(old, 16)).bit_count() > 16 for old in self.fingerprints):
                self.fingerprints.append(value)
        self.paths = [self.root / f"clip-{i}.mp4" for i in range(5)]
        for path in self.paths:
            path.touch()
        self.primary = self._source("primary", fingerprint=self.fingerprints[0])
        self.alternate = self._source("alternate", fingerprint=self.fingerprints[1])
        self.first = self._source("first-coverage", "Coverr", self.fingerprints[2])
        self.second = self._source("second-coverage", "Pixabay", self.fingerprints[3])
        self.third = self._source("third-coverage", "Pexels", self.fingerprints[4])
        self.cfg = {
            "video": {
                "shot_seconds": 2.8,
                "tail_seconds": 0,
                "captions": True,
                "fps": 25,
                "horizontal": {"w": 1920, "h": 1080},
                "make_horizontal": False,
            },
            "visuals": {},
            "influencer": {},
            "voice": {},
            "motion_cards": {"enabled": False},
        }
        self.script = {
            "post": {"slug": "coverage-manifest", "title": "Coverage"},
            "narration": "Traffic moves through the city.",
            "scene_prompts": ["city traffic"],
            "platform": {},
        }
        self.duration = 6.0
        self.recovered = []

        def plan_only(scene_assets, windows, size, fps, out_path, cfg=None, total_duration=None):
            generate_video._plan_shots(
                scene_assets, windows, fps, cfg, int(round(total_duration * fps))
            )
            return out_path

        patches = {
            "make_voice": lambda *a, **k: (self.root / "voice.wav", self.duration, [{"word": "Traffic"}], "f5-tts"),
            "word_timings_valid": lambda *a, **k: True,
            "master_voice": lambda voice, tag: voice,
            "scene_windows": lambda words, narration, count, total_duration: [(0.0, float(total_duration))],
            "ffprobe_duration": lambda path: 2.0,
            "_load_footage_history": lambda: [],
            "build_clip": plan_only,
            "finalize": lambda *a, **k: None,
            "log": lambda *a, **k: None,
            "OUT": self.root,
        }
        for name, value in patches.items():
            self.stack.enter_context(patch.object(generate_video, name, value))
        self.stack.enter_context(patch.object(generate_video, "_save_footage_history"))
        self.stack.enter_context(patch.object(
            generate_video, "_visual_hashes",
            side_effect=lambda path: [self.fingerprints[self.paths.index(Path(path))]],
        ))
        self.recover = self.stack.enter_context(patch.object(
            generate_video, "_recover_unique_real_footage",
            side_effect=lambda *a, **k: self.recovered.pop(0) if self.recovered else None,
        ))
        self.stack.enter_context(patch("external_providers.clean_audio_with_veed", return_value=None))

    def _queue(self, index, source):
        self.recovered.append((
            str(self.paths[index]), {}, copy.deepcopy(source),
            list(source.get("visual_hashes") or []),
        ))

    def _render(self, with_alternate=False):
        if with_alternate:
            meta = {"alt": self.paths[1], "alt_source": copy.deepcopy(self.alternate)}
            sources = [copy.deepcopy(self.primary), copy.deepcopy(self.alternate)]
        else:
            meta = {"alt": None}
            sources = [copy.deepcopy(self.primary)]
        assets = [(self.paths[0], meta)]
        generate_video.render_variant(
            "horizontal", self.script["narration"], self.script, self.cfg, assets, None
        )
        return assets, sources

    def test_render_exposes_alternate_and_extra_coverage_for_credits(self):
        self._queue(2, self.first)
        self._queue(3, self.second)
        assets, original = self._render()
        before = copy.deepcopy(original)
        self.assertEqual(Path(assets[0][1]["alt"]), self.paths[2])
        self.assertEqual([Path(p) for p in assets[0][1]["extra_moving_clips"]], [self.paths[3]])

        merged = generate_video._merge_coverage_sources(original, assets)
        self.assertEqual(merged, [self.primary, self.first, self.second])
        self.assertEqual(original, before)
        self.assertEqual(generate_video._merge_coverage_sources(merged, assets), merged)
        credits = generate_video._source_credits(merged)
        self.assertEqual(len(credits), 3)
        self.assertIn("Coverr: Creator first-coverage - https://example.com/first-coverage", credits)
        self.assertIn("Pixabay: Creator second-coverage - https://example.com/second-coverage", credits)
        audit = longform_pipeline.validate_visual_manifest(
            "astrotobby", "coverage-job", 1, merged,
            rendered_assets=assets, pre_render_sources=original,
        )
        self.assertEqual(audit["asset_count"], 3)

    def test_repeated_coverage_metadata_is_deduplicated_in_credits_but_rejected_by_gate(self):
        original = [copy.deepcopy(self.primary)]
        assets = [(self.paths[0], {
            "alt": self.paths[2],
            "alt_source": copy.deepcopy(self.first),
            "coverage_sources": [copy.deepcopy(self.first), copy.deepcopy(self.first)],
        })]
        merged = generate_video._merge_coverage_sources(original, assets)
        self.assertEqual(merged, [self.primary, self.first])
        with self.assertRaisesRegex(RuntimeError, "appears more than once"):
            longform_pipeline.validate_visual_manifest(
                "astrotobby", "coverage-job", 1, merged,
                rendered_assets=assets, pre_render_sources=original,
            )

    def _run_job(self, channel="astrotobby", with_alternate=False):
        pipeline = longform_pipeline
        if with_alternate:
            assets = [(self.paths[0], {
                "alt": self.paths[1], "alt_source": copy.deepcopy(self.alternate),
            })]
            sources = [copy.deepcopy(self.primary), copy.deepcopy(self.alternate)]
        else:
            assets = [(self.paths[0], {"alt": None})]
            sources = [copy.deepcopy(self.primary)]
        package = {"title": "Coverage", "description": "Description.", "tags": []}
        thumbnail = {"id": "thumbnail:test", "provider": "youtube-custom-thumbnail", "visual_hashes": []}
        from contextlib import ExitStack
        with ExitStack() as stack:
            mocked = {
                "load_ledger": {"jobs": {}},
                "create_quality_checked_package": (
                    {"title": "Coverage", "url": "", "summary": "", "publisher": "",
                     "publisher_url": "", "published_at": ""},
                    [{"url": "https://example.com/source"}],
                    package,
                ),
                "load_config": self.cfg,
                "configure_reliable_longform_render": self.cfg,
                "build_render_script": self.script,
                "check_media": {"duration": 360},
                "yt_service": (None, None, None, {"id": "test"}),
                "build_cinematic_thumbnail": (self.root / "thumb.jpg", thumbnail),
            }
            for name, value in mocked.items():
                stack.enter_context(patch.object(pipeline, name, return_value=value))
            for name in ("save_ledger", "write_json", "log"):
                stack.enter_context(patch.object(pipeline, name))
            stack.enter_context(patch.object(generate_video, "fetch_scene_assets", return_value=(assets, sources)))
            upload = stack.enter_context(patch.object(pipeline, "upload_scheduled"))
            try:
                slot = "10:00" if channel == "astrotobby" else "12:00"
                return pipeline.run_job(channel, slot, "2099-11-29", True)
            finally:
                upload.assert_not_called()

    def test_longform_job_credits_and_records_coverage_on_both_channels(self):
        for channel in ("astrotobby", "digital_nomad"):
            with self.subTest(channel=channel):
                self.duration = 6.0
                self._queue(2, self.first)
                self._queue(3, self.second)
                self._queue(4, self.third)
                job = self._run_job(channel)
                self.assertEqual(job["status"], "dry_run_complete")
                self.assertEqual(
                    job["stock_sources"][:-1],
                    [self.primary, self.first, self.second, self.third],
                )
                self.assertEqual(job["package"]["description"].count("Videos by Coverr: https://coverr.co/"), 1)
                self.assertEqual(job["visual_audit"]["asset_count"], 4)

    def test_longform_job_includes_coverage_added_after_existing_alternate(self):
        self._queue(2, self.first)
        self._queue(3, self.second)
        job = self._run_job(with_alternate=True)
        self.assertEqual(job["stock_sources"][:-1], [self.primary, self.alternate, self.first, self.second])
        self.assertIn("Videos by Coverr: https://coverr.co/", job["package"]["description"])
        self.assertEqual(job["visual_audit"]["asset_count"], 4)

    def test_longform_job_rejects_repeated_or_invalid_coverage(self):
        same_id = copy.deepcopy(self.first)
        same_id["id"] = self.primary["id"]
        same_visual = copy.deepcopy(self.first)
        same_visual["visual_hashes"] = list(self.primary["visual_hashes"])
        missing = copy.deepcopy(self.first)
        missing["visual_hashes"] = []
        still = copy.deepcopy(self.first)
        still["media_type"] = "image"
        cases = [
            (same_id, "appears more than once"),
            (same_visual, "perceptually repeated"),
            (missing, "no stable ID or visual fingerprint"),
            (still, "Motion-quality gate"),
        ]
        self.duration = 3.0
        for with_alternate in (False, True):
            for source, error in cases:
                with self.subTest(with_alternate=with_alternate, error=error):
                    self.recovered = []
                    self._queue(2, source)
                    if with_alternate:
                        # Two 2-second clips plus the 0.8s production tail still need coverage.
                        self.duration = 5.0
                    else:
                        self.duration = 3.0
                    with self.assertRaisesRegex(RuntimeError, error):
                        self._run_job(with_alternate=with_alternate)

    def test_no_coverage_preserves_existing_manifest_and_credits(self):
        self.duration = 1.2
        original = [copy.deepcopy(self.primary)]
        self.assertIs(generate_video._merge_coverage_sources(
            original, [(self.paths[0], {})]
        ), original)
        job = self._run_job()
        self.recover.assert_not_called()
        self.assertEqual(job["stock_sources"][:-1], original)
        self.assertEqual(
            job["package"]["description"],
            "Description.\n\nStock footage: Pexels.",
        )

    def test_standard_renderer_writes_coverage_credits(self):
        self.duration = 4.0
        self._queue(2, self.first)
        assets = [(self.paths[0], {"alt": None})]
        with (
            patch.object(sys, "argv", ["generate_video.py", "script.json"]),
            patch.object(generate_video, "load_config", return_value=self.cfg),
            patch.object(generate_video, "read_json", return_value=copy.deepcopy(self.script)),
            patch.object(generate_video, "fetch_scene_assets", return_value=(assets, [copy.deepcopy(self.primary)])),
            patch.object(generate_video, "write_json") as write_json,
        ):
            self.cfg["video"]["vertical"] = {"w": 1080, "h": 1920}
            generate_video.main()
        output = write_json.call_args.args[1]
        self.assertEqual(output["assets"]["vertical"], [self.primary, self.first])
        self.assertEqual(len(output["platform"]["footage_credits"]), 2)


if __name__ == "__main__":
    unittest.main()



class PersistentInfluencerLayoutTests(unittest.TestCase):
    def test_every_timeline_segment_has_a_presenter_look(self):
        looks = [
            {"id": "front", "clip": Path("front.mp4"), "location": "studio"},
            {"id": "monitor", "clip": Path("monitor.mp4"), "location": "desk"},
        ]
        cfg = {
            "influencer": {
                "aroll_seconds": [4.0, 4.0],
                "broll_seconds": [7.0, 7.0],
                "min_segment": 1.0,
            }
        }
        timeline = influencer.plan_timeline(40.0, looks, cfg, "persistent-presenter")
        self.assertTrue(timeline)
        self.assertEqual(timeline[0]["kind"], "A")
        # The final interval can remain B-roll + presenter PiP when too short
        # for a separate full-screen closing shot; the presenter must still exist.
        self.assertTrue(timeline[-1].get("look"))
        self.assertTrue(all(segment.get("look") for segment in timeline))
        self.assertTrue(any(segment["kind"] == "B" for segment in timeline))
        for previous, current in zip(timeline, timeline[1:]):
            self.assertEqual(previous["kind"], "A" if current["kind"] == "B" else "B")
        # B-roll retains the look from the preceding full-screen appearance.
        for index, segment in enumerate(timeline):
            if segment["kind"] == "B":
                self.assertEqual(segment["look"], timeline[index - 1]["look"])

    def test_broll_composition_overlays_presenter_in_caption_safe_corner(self):
        with TemporaryDirectory() as temp:
            output = Path(temp) / "pip.mp4"
            seen = {}
            def fake_run(command, **kwargs):
                seen["command"] = command
                seen["cwd"] = kwargs.get("cwd")
            cfg = {"influencer": {
                "pip_height_frac": 0.36,
                "pip_position": "top-right",
            }}
            with (
                patch.object(influencer, "_dims", return_value=(540, 720)),
                patch.object(influencer, "_run", side_effect=fake_run),
            ):
                result = influencer.build_broll_with_presenter(
                    Path("broll.mp4"), Path("talking.mp4"),
                    {"w": 1920, "h": 1080}, 24, 12.0, 8.0,
                    output, cfg,
                )
        self.assertEqual(result, output)
        command = seen["command"]
        self.assertIn("overlay=x=", command[command.index("-filter_complex") + 1])
        self.assertIn("drawbox=", command[command.index("-filter_complex") + 1])
        self.assertEqual(command[command.index("-ss") + 1], "12.000")
        self.assertIn("talking.mp4", command)

    def test_broll_pip_ffmpeg_smoke_render_preserves_presenter_pixels(self):
        from PIL import Image
        import tempfile

        with tempfile.TemporaryDirectory() as temporary:
            temp = Path(temporary)
            broll = temp / "broll.mp4"
            presenter = temp / "presenter.mp4"
            output = temp / "composite.mp4"

            subprocess.run([
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", "color=c=blue:s=640x360:r=24:d=2",
                "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(broll),
            ], check=True, capture_output=True)
            subprocess.run([
                "ffmpeg", "-y", "-v", "error",
                "-f", "lavfi", "-i", "color=c=red:s=180x240:r=24:d=2",
                "-an", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(presenter),
            ], check=True, capture_output=True)

            with patch.object(influencer, "OUT", temp):
                rendered = influencer.build_broll_with_presenter(
                    broll, presenter, {"w": 640, "h": 360},
                    24, 0.0, 2.0, output,
                    {"influencer": {
                        "pip_height_frac": 0.36,
                        "pip_position": "top-right",
                        "pip_margin_x": 0.035,
                        "pip_margin_y": 0.045,
                    }},
                )

            self.assertTrue(rendered.is_file())
            probe = subprocess.run([
                "ffprobe", "-v", "error", "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1", str(rendered),
            ], check=True, capture_output=True, text=True)
            self.assertAlmostEqual(float(probe.stdout.strip()), 2.0, delta=0.12)

            frame = temp / "frame.png"
            subprocess.run([
                "ffmpeg", "-y", "-v", "error", "-ss", "1.0",
                "-i", str(rendered), "-frames:v", "1", str(frame),
            ], check=True, capture_output=True)
            image = Image.open(frame).convert("RGB")
            # Presenter image should be red inside the top-right inset, over a blue B-roll base.
            pip_pixel = image.getpixel((550, 80))
            background_pixel = image.getpixel((100, 80))
            self.assertGreater(pip_pixel[0], 170, pip_pixel)
            self.assertLess(pip_pixel[2], 100, pip_pixel)
            self.assertGreater(background_pixel[2], 140, background_pixel)

    def test_pip_position_validation_rejects_invalid_layout(self):
        with TemporaryDirectory() as temp:
            with patch.object(influencer, "_dims", return_value=(540, 720)):
                with self.assertRaisesRegex(ValueError, "Unsupported influencer PiP"):
                    influencer.build_broll_with_presenter(
                        Path("broll.mp4"), Path("talking.mp4"),
                        {"w": 1920, "h": 1080}, 24, 0.0, 5.0,
                        Path(temp) / "pip.mp4",
                        {"influencer": {"pip_position": "center"}},
                    )


class WikimediaCommonsVideoDownloadHeaderTests(unittest.TestCase):
    def test_commons_video_download_sends_user_agent_and_file_page_referer(self):
        candidate = {
            "id": "wikimedia-commons-video:header-test",
            "provider": "Wikimedia Commons Video",
            "url": "https://upload.wikimedia.test/server-room.webm",
            "source_url": "https://commons.wikimedia.org/wiki/File:Server_room.webm",
        }

        class FakeResponse:
            status_code = 200

            @staticmethod
            def iter_content(chunk_size):
                return [b"verified moving video bytes"]

        with TemporaryDirectory() as temporary_dir:
            destination = Path(temporary_dir) / "commons.webm"
            with (
                patch.object(generate_video.requests, "get", return_value=FakeResponse()) as request_get,
                patch.object(generate_video, "_is_video_valid", return_value=True),
            ):
                self.assertTrue(generate_video._download_candidate(candidate, destination, 10))

            self.assertTrue(destination.is_file())
            headers = request_get.call_args.kwargs["headers"]
            self.assertIn("AstroTobbyLongform/1.0", headers["User-Agent"])
            self.assertEqual(headers["Referer"], candidate["source_url"])
            self.assertIn("video/*", headers["Accept"])

    def test_non_commons_video_download_does_not_receive_commons_headers(self):
        candidate = {
            "id": "coverr:header-test",
            "provider": "Coverr",
            "url": "https://cdn.coverr.test/clip.mp4",
        }

        class FakeResponse:
            status_code = 200

            @staticmethod
            def iter_content(chunk_size):
                return [b"verified moving video bytes"]

        with TemporaryDirectory() as temporary_dir:
            destination = Path(temporary_dir) / "coverr.mp4"
            with (
                patch.object(generate_video.requests, "get", return_value=FakeResponse()) as request_get,
                patch.object(generate_video, "_is_video_valid", return_value=True),
            ):
                self.assertTrue(generate_video._download_candidate(candidate, destination, 10))

            self.assertNotIn("headers", request_get.call_args.kwargs)


class LightingAndRetentionCaptionTests(unittest.TestCase):
    def test_adaptive_exposure_lifts_dark_and_protects_bright_clips(self):
        dark_filter = generate_video._adaptive_exposure_filter(45.0)
        mid_filter = generate_video._adaptive_exposure_filter(135.0)
        bright_filter = generate_video._adaptive_exposure_filter(168.0)
        very_bright_filter = generate_video._adaptive_exposure_filter(205.0)

        self.assertIn("eq=brightness=", dark_filter)
        dark_gamma = float(re.search(r"gamma=([0-9.]+)", dark_filter).group(1))
        dark_bright = float(re.search(r"brightness=(-?[0-9.]+)", dark_filter).group(1))
        self.assertGreater(dark_gamma, 1.25)
        self.assertGreater(dark_bright, 0.05)

        mid_gamma = float(re.search(r"gamma=([0-9.]+)", mid_filter).group(1))
        self.assertGreaterEqual(mid_gamma, 1.0)
        self.assertLessEqual(mid_gamma, 1.05)

        bright_gamma = float(re.search(r"gamma=([0-9.]+)", bright_filter).group(1))
        self.assertLess(bright_gamma, 1.0)
        very_bright_gamma = float(re.search(r"gamma=([0-9.]+)", very_bright_filter).group(1))
        self.assertLess(very_bright_gamma, bright_gamma)

        self.assertEqual(
            generate_video._adaptive_exposure_filter(45.0, {"video": {"lighting_enabled": False}}),
            "",
        )

    def test_measure_asset_luma_returns_none_for_missing_file(self):
        self.assertIsNone(generate_video._measure_asset_luma(Path("/nonexistent/clip.mp4")))

    def test_default_and_topic_grades_do_not_darken_or_heavy_vignette(self):
        grades = [generate_video.DEFAULT_GRADE] + [
            profile["grade"] for profile in build_script.TOPIC_VISUAL_PROFILES.values()
        ]
        for grade in grades:
            self.assertNotIn("vignette=PI/4", grade)
            self.assertNotIn("vignette=PI/5", grade)
            gamma_match = re.search(r"gamma=([0-9.]+)", grade)
            self.assertIsNotNone(gamma_match, grade)
            self.assertGreaterEqual(float(gamma_match.group(1)), 1.04, grade)
            bright_match = re.search(r"brightness=(-?[0-9.]+)", grade)
            self.assertIsNotNone(bright_match, grade)
            self.assertGreaterEqual(float(bright_match.group(1)), 0.02, grade)

    def test_write_ass_captions_renders_box_keywords_hook_and_callouts(self):
        with TemporaryDirectory() as tmp:
            out = Path(tmp) / "captions.ass"
            words = [
                {"text": "This", "start": 0.2, "end": 0.5},
                {"text": "$500M", "start": 0.55, "end": 1.0},
                {"text": "secret", "start": 1.05, "end": 1.5},
                {"text": "changes", "start": 1.6, "end": 2.1},
                {"text": "90%", "start": 2.15, "end": 2.6},
                {"text": "now.", "start": 2.65, "end": 3.1},
            ]
            prompts = [
                "Intro dark studio",
                "Solar grid breakthrough",
                "Autonomous robotics factory line",
            ]
            windows = [(0.0, 15.0), (20.0, 70.0), (70.0, 120.0)]
            generate_video.write_ass_captions(
                words,
                {"w": 1920, "h": 1080},
                out,
                cfg={"video": {}},
                hook_text="Astro Tobby: The $500M AI Shift Nobody Saw Coming",
                scene_prompts=prompts,
                scene_windows=windows,
            )
            text = out.read_text(encoding="utf-8")
            self.assertIn("Style: CapBox,", text)
            self.assertIn("Style: Cap,", text)
            self.assertIn("Style: Hook,", text)
            self.assertIn("Style: Callout,", text)
            self.assertIn("Dialogue: 0,", text)
            self.assertIn("Dialogue: 1,", text)
            self.assertIn("\\fad(55,35)", text)
            self.assertIn("&H00FFF040", text)  # keyword accent on $500M / SECRET / 90%
            self.assertIn("THE $500M AI SHIFT", text)
            self.assertNotIn("ASTRO TOBBY", text)  # brand names stripped
            self.assertIn("SOLAR GRID BREAKTHROUGH", text)
            self.assertIn("AUTONOMOUS ROBOTICS FACTORY", text)

            # DIJITOL NOMAD profile skips generic callouts so it does not duplicate its own overlays
            out_dn = Path(tmp) / "captions_dn.ass"
            generate_video.write_ass_captions(
                words,
                {"w": 1920, "h": 1080},
                out_dn,
                cfg={"video": {}},
                scene_prompts=prompts,
                scene_windows=windows,
                style_profile="dijitol_nomad_animated_tech_explainer",
            )
            self.assertNotIn(",Callout,", out_dn.read_text(encoding="utf-8"))
