"""Comprehensive regression tests for the 5 YouTube retention upgrades."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_script  # noqa: E402
import digital_nomad_style  # noqa: E402
import generate_video  # noqa: E402
import longform_pipeline  # noqa: E402
import motion_cards  # noqa: E402
import whop_product_promotions  # noqa: E402


class Upgrade1FootageRelevanceGateTests(unittest.TestCase):
    def test_rejects_one_word_generic_fallback_queries(self):
        self.assertTrue(build_script._is_generic_single_word_query("exterior"))
        self.assertTrue(build_script._is_generic_single_word_query("building"))
        self.assertFalse(build_script._is_generic_single_word_query("federal courthouse hearing"))

        self.assertTrue(generate_video._is_generic_single_word_query("exterior"))
        variants = generate_video._coverr_search_variants(
            "federal courthouse exterior", "government building exterior"
        )
        self.assertNotIn("exterior", variants)
        self.assertTrue(all(len(v.split()) >= 2 for v in variants))

    def test_footage_brief_prefers_story_specific_multiword_fallback(self):
        primary, fallback = build_script._footage_brief(
            "Prosecutors reviewed sealed testimony during the morning recess.",
            "entertainment",
            "EXPLAIN",
            story_context="Sean Combs Manhattan federal trial witness testimony",
        )
        self.assertFalse(build_script._is_generic_single_word_query(primary))
        self.assertFalse(build_script._is_generic_single_word_query(fallback))
        self.assertGreaterEqual(len(primary.split()), 2)
        self.assertTrue(
            any(tok in primary.lower() for tok in ("prosecutors", "testimony", "manhattan", "combs", "trial")),
            f"Expected story-specific query, got {primary!r}",
        )

    def test_candidate_relevance_scores_story_entities_above_offtopic_clips(self):
        meta = {
            "topic_context": "Sean Combs federal trial Manhattan courthouse",
            "beat": "Reporters waited outside the Manhattan federal courthouse for the verdict.",
            "broll": "manhattan federal courthouse reporters",
        }
        on_topic = {
            "id": "clip-good",
            "title": "Manhattan federal courthouse reporters and cameras",
            "description": "Journalists gathered outside the courthouse during trial",
            "tags": ["courthouse", "manhattan", "reporters", "trial"],
            "score": 1.0,
        }
        off_topic = {
            "id": "clip-bad",
            "title": "Lisbon architecture sunlit exterior",
            "description": "BurstCube magnetic calibration in Lisbon",
            "tags": ["lisbon", "architecture", "exterior"],
            "score": 5.0,
        }
        good_rel = generate_video._score_candidate_relevance(
            on_topic, meta, query="manhattan federal courthouse", context_title="Sean Combs Manhattan trial"
        )
        bad_rel = generate_video._score_candidate_relevance(
            off_topic, meta, query="manhattan federal courthouse", context_title="Sean Combs Manhattan trial"
        )
        self.assertGreater(good_rel, bad_rel)
        self.assertLess(bad_rel, 0.0)


class Upgrade2StoryMatchedVisualOverlaysTests(unittest.TestCase):
    def test_plans_stat_quote_timeline_and_diagram_overlays_from_narration(self):
        prompts = [
            "scene_type:EXPLAIN|broll:server racks board|beat:An agent prompt routes to a sandbox compiler and outputs verified code",
            "scene_type:DATA|broll:server racks|stat:$1.4 billion lost|beat:The outage cost $1.4 billion across three quarters",
            'scene_type:TENSION|broll:office exterior|beat:The founder told reporters "We rebuilt the stack in 48 hours"',
            "scene_type:ESTABLISH|broll:city street|beat:In January 2026 engineers deployed the automated rollout across Europe",
        ]
        windows = [(0.0, 10.0), (10.0, 20.0), (20.0, 30.0), (30.0, 40.0)]
        overlays = motion_cards.plan_story_overlays(
            prompts, windows, channel="digital_nomad", max_overlays=6
        )
        kinds = {item["kind"] for item in overlays}
        self.assertEqual(kinds, {"diagram", "stat", "quote", "timeline"})
        for item in overlays:
            self.assertEqual(item["overlay_mode"], "additive_on_footage")
            self.assertNotIn("RACKS", item["label"])
            self.assertNotIn("BOARD", item["label"])

    def test_digital_nomad_label_rejects_footage_keywords(self):
        noisy_prompt = "scene_type:EXPLAIN|broll:server racks board|beat:racks board screen desk"
        self.assertEqual(digital_nomad_style._label_for_scene(noisy_prompt, 0), "")

    def test_apply_longform_motion_graphics_overlay_mode_preserves_moving_footage_manifest(self):
        script = {
            "scene_prompts": [
                "scene_type:DATA|broll:developer workstation|stat:42 percent faster|beat:Teams shipped 42 percent faster after automating code review",
                "scene_type:EXPLAIN|broll:software engineer|beat:In 2026 the team shipped automated rollouts worldwide",
            ]
        }
        cfg = {"motion_cards": {"enabled": True, "mode": "overlay", "overlay_on_footage": True, "max_stat_cards": 4}}
        assets = [
            (Path("/tmp/scene_00.mp4"), {"scene_type": "DATA"}),
            (Path("/tmp/scene_01.mp4"), {"scene_type": "EXPLAIN"}),
        ]
        stock_sources = [
            {"id": "pexels:1", "provider": "Pexels", "scene": 0, "media_type": "video", "motion_score": 12.0, "visual_hashes": ["10101010" * 8]},
            {"id": "pexels:2", "provider": "Pexels", "scene": 1, "media_type": "video", "motion_score": 11.5, "visual_hashes": ["01010101" * 8]},
        ]
        updated_assets, updated_sources = longform_pipeline.apply_longform_motion_graphics(
            script, cfg, assets, stock_sources, "astrotobby", "job-overlay-1"
        )
        self.assertEqual(len(updated_assets), 2)
        self.assertEqual(updated_assets[0][0], Path("/tmp/scene_00.mp4"))
        self.assertIn("story_overlay", updated_assets[0][1])
        self.assertEqual(updated_sources[0]["provider"], "Pexels")
        self.assertEqual(updated_sources[0]["media_type"], "video")
        self.assertIn("story_overlay", updated_sources[0])
        self.assertGreaterEqual(len(script.get("story_overlays") or []), 1)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is not installed")
    def test_story_overlay_filters_render_in_real_ffmpeg(self):
        overlays = [
            {"scene_index": 0, "kind": "diagram", "kicker": "HOW IT WORKS", "label": "PROMPT -> AGENT -> CODE", "start": 0.5, "end": 3.0},
            {"scene_index": 1, "kind": "stat", "kicker": "KEY NUMBER", "label": "$1.4B COST", "start": 3.5, "end": 6.0},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            filters = motion_cards.build_story_overlay_filters(overlays, 640, 360, tmp)
            self.assertEqual(len(filters), 8)
            out_mp4 = Path(tmp) / "overlay-smoke.mp4"
            subprocess.run(
                [
                    shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
                    "-f", "lavfi", "-i", "color=c=0x1E293B:s=640x360:r=25:d=6.5",
                    "-vf", ",".join(filters + ["format=yuv420p"]),
                    "-an", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-t", "6.5", str(out_mp4),
                ],
                cwd=tmp, check=True, capture_output=True, text=True, timeout=60,
            )
            self.assertTrue(out_mp4.is_file())
            self.assertGreater(out_mp4.stat().st_size, 8_000)


class Upgrade3HookPacingEndingGateTests(unittest.TestCase):
    def test_pacing_threshold_raised_to_7_5(self):
        self.assertEqual(longform_pipeline.PACING_MIN_SCORE, 7.5)
        review_7_0 = {
            "hook": 8.0, "story_arc": 8.0, "retention": 8.0, "pacing": 7.0,
            "specificity": 8.0, "payoff": 8.0, "clarity": 8.0, "overall": 7.9,
        }
        self.assertIn("pacing", longform_pipeline._weak_engagement_dimensions(review_7_0))

        review_7_5 = dict(review_7_0, pacing=7.5)
        self.assertEqual(longform_pipeline._weak_engagement_dimensions(review_7_5), [])

    def test_hook_quality_gate_requires_concrete_stake_and_open_question(self):
        weak_hook = "Today we are going to talk about something very interesting in the world of modern software and everyday ideas."
        issues = longform_pipeline.hook_quality_issues(weak_hook)
        self.assertEqual(len(issues), 2)

        strong_hook = (
            "Meta lost $1.2 billion in a single quarter after a leaked internal recording shook its AI lab — "
            "so how did one meeting derail the entire roadmap?"
        )
        self.assertEqual(longform_pipeline.hook_quality_issues(strong_hook), [])

    def test_ending_callback_gate_rejects_trailing_cliches_and_requires_callback(self):
        trailing = (
            "Meta lost $1.2 billion after a leaked recording shook its AI roadmap — how did one meeting derail it? "
            + ("Engineers documented the timeline and budget shifts carefully. " * 20)
            + "Only time will tell what happens next in this fast-moving industry."
        )
        issues = longform_pipeline.ending_callback_issues(trailing)
        self.assertTrue(any("reflective" in item.lower() for item in issues))
        self.assertTrue(any("call back" in item.lower() for item in issues))

        callback = (
            "Meta lost $1.2 billion after a leaked recording shook its AI roadmap — how did one meeting derail it? "
            + ("Engineers documented the timeline and budget shifts carefully. " * 20)
            + "That single leaked recording forced Meta to rewrite its $1.2 billion AI roadmap before Q2."
        )
        self.assertEqual(longform_pipeline.ending_callback_issues(callback), [])

    def test_scene_one_lead_story_match(self):
        good_prompts = ["scene_type:HOOK|broll:meta recording datacenter headquarters|beat:Meta leaked recording"]
        bad_prompts = ["scene_type:HOOK|broll:exterior|beat:generic building"]
        self.assertTrue(longform_pipeline.scene_one_matches_lead_story(good_prompts, "Meta leaked internal recording"))
        self.assertFalse(longform_pipeline.scene_one_matches_lead_story(bad_prompts, "Meta leaked internal recording"))


class Upgrade4MidrollWhopBridgeTests(unittest.TestCase):
    def test_digital_nomad_inserts_midroll_around_55_to_65_percent_and_end_cta(self):
        promo = {
            "product_slug": "ai-agent-mastery-kit-for-developers",
            "product_title": "AI Agent Mastery Kit for Developers",
            "midroll_voiceover": "Quick note while this is fresh: if you want to explore AI Agent Mastery Kit for Developers yourself, I put the link right at the top of the description and in the pinned comment.",
            "midroll_eligible": True,
            "voiceover": "If you want to explore AI Agent Mastery Kit for Developers, you'll find the product link in the description.",
        }
        paragraphs = [f"Paragraph {i} explains concrete verified developer automation steps in detail. " * 4 for i in range(10)]
        narration = "\n\n".join(paragraphs)
        result = whop_product_promotions.insert_midroll_and_end_cta(
            narration, promo, channel="digital_nomad", topic="AI agent coding workflow automation"
        )
        self.assertIn(promo["midroll_voiceover"], result)
        self.assertTrue(result.endswith(promo["voiceover"]))
        # Verify mid-roll lands around 50-70% (target 55-65%) of the base story.
        before_midroll = result.split(promo["midroll_voiceover"])[0]
        ratio = len(before_midroll.split()) / len(narration.split())
        self.assertGreaterEqual(ratio, 0.50)
        self.assertLessEqual(ratio, 0.70)

    def test_astrotobby_midroll_only_triggers_for_creator_clips_or_monetisation_stories(self):
        promo = {
            "product_slug": "campaign-starter-clips",
            "product_title": "Podcast Shorts That Actually Get Watched",
            "midroll_voiceover": "Quick note while this is fresh: check the link in the description.",
            "midroll_eligible": True,
            "voiceover": "If you want to explore Podcast Shorts That Actually Get Watched, you'll find the product link in the description.",
        }
        narration = "\n\n".join([f"Paragraph {i} covers the verified facts of the story. " * 4 for i in range(6)])

        unrelated = whop_product_promotions.insert_midroll_and_end_cta(
            narration, promo, channel="astrotobby", topic="Hollywood box office drama and red carpet awards"
        )
        self.assertNotIn(promo["midroll_voiceover"], unrelated)
        self.assertTrue(unrelated.endswith(promo["voiceover"]))

        creator_story = whop_product_promotions.insert_midroll_and_end_cta(
            narration, promo, channel="astrotobby", topic="How viral podcast clips and YouTube creator monetization reshaped talk shows"
        )
        self.assertIn(promo["midroll_voiceover"], creator_story)
        self.assertTrue(creator_story.endswith(promo["voiceover"]))


class Upgrade5MusicSfxAndCrossChannelDedupeTests(unittest.TestCase):
    def test_cc0_music_available_and_transition_sfx_synthesizes_valid_wav(self):
        track = generate_video.choose_music({"post": {"slug": "retention-upgrade-test"}})
        self.assertIsNotNone(track)
        self.assertTrue(Path(track).is_file())

        windows = [(i * 10.0, (i + 1) * 10.0) for i in range(8)]
        ts = generate_video.build_transition_sfx_timestamps(windows, 80.0, max_accents=6, min_gap_seconds=18.0)
        self.assertGreaterEqual(len(ts), 2)
        self.assertTrue(all(4.5 <= t <= 75.5 for t in ts))

        with tempfile.TemporaryDirectory() as tmp:
            wav_path = generate_video.synthesize_transition_sfx_track(
                ts, 80.0, Path(tmp) / "sfx.wav", volume=0.14
            )
            self.assertIsNotNone(wav_path)
            self.assertTrue(wav_path.is_file())
            with wave.open(str(wav_path), "rb") as wf:
                self.assertEqual(wf.getnchannels(), 1)
                self.assertEqual(wf.getframerate(), 48000)
                self.assertGreater(wf.getnframes(), 48000 * 70)

    def test_cross_channel_dedupe_blocks_same_lead_story_or_person_across_channels(self):
        now = datetime(2027, 1, 1, 9, 0, tzinfo=timezone.utc)
        ledger = {
            "recent_topics": [
                {"title": "Alexandr Wang leaked Meta AI recording sparks leadership shakeup", "job_id": "astrotobby_20261230_1500"},
            ],
            "jobs": {
                "astrotobby_20261230_1500": {
                    "channel": "astrotobby",
                    "title": "Inside the Leaked Alexandr Wang Meta Recording",
                    "topic_title": "Alexandr Wang leaked Meta AI recording",
                    "scripted_at": (now - timedelta(days=2)).isoformat(),
                },
                "astrotobby_20261101_1500": {
                    "channel": "astrotobby",
                    "title": "Old November Story Outside Window",
                    "topic_title": "Old November Story Outside Window",
                    "scripted_at": (now - timedelta(days=45)).isoformat(),
                },
            },
        }
        used = longform_pipeline.collect_cross_channel_used_topics(
            ledger, current_job_id="digital_nomad_20270101_1200", window_days=14, now=now
        )
        self.assertTrue(
            longform_pipeline._matches_used_topic(
                "What Actually Happened in the Alexandr Wang Meta Recording", used
            )
        )
        self.assertFalse(
            longform_pipeline._matches_used_topic(
                "Old November Story Outside Window", used
            )
        )
        self.assertFalse(
            longform_pipeline._matches_used_topic(
                "Open-source robotics benchmark cuts warehouse picking latency", used
            )
        )


if __name__ == "__main__":
    unittest.main()
