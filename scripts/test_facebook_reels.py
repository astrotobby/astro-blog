import tempfile
import unittest
from pathlib import Path
from unittest import mock

import render_facebook_reels as reels


class FacebookReelRendererTests(unittest.TestCase):
    def test_ass_time_and_escape_are_deterministic(self):
        self.assertEqual(reels.ass_time(62.346), "0:01:02.35")
        expected = "A " + chr(92) + "{hook" + chr(92) + "}" + chr(92) + "Nwith a slash " + chr(92) * 2
        actual = reels.ass_escape("A {hook}" + chr(10) + "with a slash " + chr(92))
        self.assertEqual(actual, expected)

    def test_hook_overlay_wraps_to_mobile_safe_lines(self):
        hook = "Deploying AI agents without guardrails is a massive security risk for small teams."
        wrapped = reels.wrap_hook(hook)
        lines = wrapped.splitlines()
        self.assertGreater(len(lines), 1)
        self.assertTrue(all(len(line) <= 24 for line in lines))
        self.assertEqual(" ".join(lines), hook)

    def test_video_file_options_reject_non_mp4_and_rank_portrait(self):
        video = {
            "video_files": [
                {"file_type": "video/webm", "link": "https://x/webm", "width": 1080, "height": 1920},
                {"file_type": "video/mp4", "link": "", "width": 1080, "height": 1920},
                {"file_type": "video/mp4", "link": "https://x/landscape", "width": 1920, "height": 1080},
                {"file_type": "video/mp4", "link": "https://x/portrait", "width": 1080, "height": 1920},
            ]
        }
        options = reels.video_file_options(video)
        self.assertEqual(len(options), 2)
        self.assertEqual(options[0]["link"], "https://x/portrait")

    def test_matching_clip_is_downloaded_and_provenance_is_returned(self):
        candidate = {
            "id": 123,
            "url": "https://www.pexels.com/video/123/",
            "video_files": [
                {"file_type": "video/mp4", "link": "https://cdn.test/clip.mp4", "width": 1080, "height": 1920}
            ],
        }
        used = set()
        scene = {"query": "developer testing a security dashboard", "beat": "A developer checks an access control screen"}
        with tempfile.TemporaryDirectory() as folder:
            def write_clip(_url, path):
                Path(path).write_bytes(b"x" * 120_000)

            with mock.patch.object(reels, "fetch_pexels_candidates", return_value=[candidate]), \
                 mock.patch.object(reels, "download_candidate", side_effect=write_clip), \
                 mock.patch.object(reels, "_verify_scene_visual_match", return_value={"passed": True, "status": "matched", "score": 0.93}):
                path, provenance = reels.select_matching_clip(scene, "AI access control", "pexels-key", Path(folder), used)

            self.assertTrue(path.is_file())
            self.assertIn("123", used)
            self.assertEqual(provenance["provider"], "pexels")
            self.assertEqual(provenance["video_id"], "123")
            self.assertEqual(provenance["visual_match"]["status"], "matched")

    def test_already_used_pexels_id_is_never_downloaded_again(self):
        candidate = {
            "id": 456,
            "video_files": [
                {"file_type": "video/mp4", "link": "https://cdn.test/clip.mp4", "width": 1080, "height": 1920}
            ],
        }
        used = {"456"}
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(reels, "fetch_pexels_candidates", return_value=[candidate]), \
                 mock.patch.object(reels, "download_candidate") as download:
                with self.assertRaisesRegex(RuntimeError, "No footage passed"):
                    reels.select_matching_clip(
                        {"query": "people collaborating", "beat": "Two people compare plans"},
                        "Team workflow", "pexels-key", Path(folder), used
                    )
            download.assert_not_called()
        self.assertEqual(used, {"456"})

    def test_provider_failure_urls_are_redacted_from_renderer_errors(self):
        candidate = {
            "id": 991,
            "video_files": [
                {"file_type": "video/mp4", "link": "https://cdn.test/clip.mp4", "width": 1080, "height": 1920}
            ],
        }
        secret = "AQ.UnitTestSecretExample_1234567890"
        used = set()
        with tempfile.TemporaryDirectory() as folder:
            def write_clip(_url, path):
                Path(path).write_bytes(b"x" * 120_000)

            provider_error = reels.requests.HTTPError(
                "503 Server Error for "
                f"https://generativelanguage.googleapis.com/v1beta/models/test:generateContent?key={secret}"
            )
            with mock.patch.object(reels, "fetch_pexels_candidates", return_value=[candidate]), \
                 mock.patch.object(reels, "download_candidate", side_effect=write_clip), \
                 mock.patch.object(reels, "_verify_scene_visual_match", side_effect=provider_error):
                with self.assertRaises(RuntimeError) as caught:
                    reels.select_matching_clip(
                        {"query": "developer typing on laptop", "beat": "A developer types on a laptop"},
                        "AI security", "pexels-key", Path(folder), used
                    )

            self.assertNotIn(secret, str(caught.exception))
            self.assertIn("?key=[REDACTED]", str(caught.exception))

    def test_visual_mismatch_is_rejected_and_clip_removed(self):
        candidate = {
            "id": 789,
            "video_files": [
                {"file_type": "video/mp4", "link": "https://cdn.test/unrelated.mp4", "width": 1080, "height": 1920}
            ],
        }
        used = set()
        with tempfile.TemporaryDirectory() as folder:
            def write_clip(_url, path):
                Path(path).write_bytes(b"x" * 120_000)

            with mock.patch.object(reels, "fetch_pexels_candidates", return_value=[candidate]), \
                 mock.patch.object(reels, "download_candidate", side_effect=write_clip), \
                 mock.patch.object(reels, "_verify_scene_visual_match", return_value={"passed": False, "status": "rejected", "score": 0.12, "reason": "wrong subject"}):
                with self.assertRaisesRegex(RuntimeError, "No footage passed"):
                    reels.select_matching_clip(
                        {"query": "firefighter entering a station", "beat": "A firefighter enters the station"},
                        "Emergency response", "pexels-key", Path(folder), used
                    )
            self.assertEqual(list(Path(folder).iterdir()), [])
        self.assertEqual(used, set())

    def test_short_or_incomplete_reel_fails_before_voice_or_footage(self):
        job = {
            "id": "bad-reel",
            "target": "facebook_page",
            "title": "Short test",
            "narration": "too few words",
            "scenes": [{"query": "q", "beat": "b", "narration": "n"}] * 3,
        }
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(reels, "synthesize") as synth:
                with self.assertRaisesRegex(RuntimeError, "at least four"):
                    reels.render_reel(job, Path(folder), {}, "pexels-key")
                synth.assert_not_called()

    def test_missing_owner_clone_fingerprint_fails_closed(self):
        job = {
            "id": "no-clone",
            "target": "facebook_page",
            "title": "Owner voice required",
            "narration": " ".join(["word"] * 130),
            "caption": "Voice provenance check",
            "scenes": [{"query": f"moving action {i}", "beat": f"Action {i}", "narration": "word"} for i in range(5)],
        }
        with tempfile.TemporaryDirectory() as folder:
            with mock.patch.object(reels, "voice_reference_fingerprint", return_value=""), \
                 mock.patch.object(reels, "synthesize") as synth:
                with self.assertRaisesRegex(RuntimeError, "fingerprint is missing"):
                    reels.render_reel(job, Path(folder), {}, "pexels-key")
                synth.assert_not_called()


if __name__ == "__main__":
    unittest.main()
