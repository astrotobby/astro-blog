"""Regression tests for subject-driven high-CTR YouTube thumbnails."""
from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import generate_video
import longform_pipeline
import thumbnail


def _subject_frame(path: Path, color=(232, 92, 18), size=(1280, 720)):
    image = Image.new("RGB", size, (12, 16, 22))
    draw = ImageDraw.Draw(image)
    draw.rectangle((760, 120, 1180, 560), fill=color)
    draw.ellipse((820, 180, 1120, 500), fill=(255, 214, 64))
    image.save(path, "JPEG", quality=92)
    return path


def _write_color_clip(path: Path, color: str, seconds=2):
    subprocess.run(
        [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-f", "lavfi", "-i", f"color=c={color}:s=1280x720:d={seconds}",
            "-pix_fmt", "yuv420p", str(path),
        ],
        check=True,
        timeout=30,
    )
    return path


class SubjectThumbnailTests(unittest.TestCase):
    def test_hook_phrase_is_two_to_four_words_and_not_the_full_title(self):
        title = "How NVIDIA's new chip changes AI training workloads in 2027 #AI"
        hook = thumbnail.hook_phrase(title)
        words = hook.split()
        self.assertGreaterEqual(len(words), 2)
        self.assertLessEqual(len(words), 4)
        self.assertNotEqual(hook.casefold(), title.casefold())
        self.assertNotIn("#", hook)
        self.assertNotIn("SHOCKING", hook)
        self.assertTrue(any(token in hook for token in ("NVIDIA", "CHIP", "TRAINING", "WORKLOADS")))

    def test_hook_phrase_strips_hashtags_clickbait_and_brand_names(self):
        hook = thumbnail.hook_phrase(
            "Astro Tobby: SHOCKING AI-GEMS reveal for chip factories #MustWatch"
        )
        lowered = hook.casefold()
        self.assertNotIn("#", hook)
        self.assertNotIn("astro", lowered)
        self.assertNotIn("ai-gems", lowered)
        self.assertNotIn("shocking", lowered)
        self.assertGreaterEqual(len(hook.split()), 2)
        self.assertLessEqual(len(hook.split()), 4)

    def test_real_frame_composition_uses_story_visual_and_meets_youtube_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            visual = _subject_frame(root / "story.jpg")
            out = root / "thumb.jpg"
            path, meta = thumbnail.compose_thumbnail(
                "Inside the secret chip factory expansion plan",
                visual_path=visual,
                output_path=out,
            )
            self.assertEqual(path, out)
            self.assertTrue(meta["used_real_frame"])
            self.assertEqual(meta["source"], "story-frame")
            self.assertEqual(meta["width"], 1280)
            self.assertEqual(meta["height"], 720)
            self.assertLess(meta["bytes"], 2_000_000)
            self.assertGreaterEqual(len(meta["headline"].split()), 2)
            self.assertLessEqual(len(meta["headline"].split()), 4)
            with Image.open(out) as composed:
                self.assertEqual(composed.size, (1280, 720))
                subject = composed.getpixel((980, 300))
                self.assertGreater(subject[0], subject[2])
                self.assertGreater(sum(subject), 80)

    def test_video_frame_composition_extracts_real_broll(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            clip = _write_color_clip(root / "opening.mp4", "orange")
            out = root / "from-video.jpg"
            _path, meta = thumbnail.compose_thumbnail(
                "Factory robots lift chip yields this quarter",
                video_path=clip,
                output_path=out,
                timestamp=0.4,
            )
            self.assertEqual(meta["source"], "video-frame")
            self.assertTrue(meta["used_real_frame"])
            with Image.open(out) as composed:
                self.assertEqual(composed.size, (1280, 720))
                pixel = composed.getpixel((980, 220))
                self.assertGreater(pixel[0], pixel[2])
            self.assertLess(out.stat().st_size, 2_000_000)

    def test_missing_visual_falls_back_cleanly_without_crashing(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "fallback.jpg"
            path, meta = thumbnail.compose_thumbnail(
                "Grid operators race to add battery storage",
                visual_path=Path(tmp) / "missing.jpg",
                video_path=Path(tmp) / "missing.mp4",
                output_path=out,
            )
            self.assertEqual(meta["source"], "fallback")
            self.assertFalse(meta["used_real_frame"])
            self.assertEqual(meta["width"], 1280)
            self.assertEqual(meta["height"], 720)
            self.assertLess(path.stat().st_size, 2_000_000)
            with Image.open(path) as composed:
                self.assertEqual(composed.size, (1280, 720))

    def test_extract_story_keyframe_prefers_opening_broll(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            opening = _write_color_clip(root / "scene0.mp4", "orange")
            later = _write_color_clip(root / "scene1.mp4", "blue")
            master = _write_color_clip(root / "master.mp4", "green")
            keyframe = generate_video.extract_story_keyframe(
                [(str(opening), {}), (str(later), {})],
                video_path=master,
                out_path=root / "keyframe.jpg",
                job_id="unit",
            )
            self.assertIsNotNone(keyframe)
            with Image.open(keyframe) as image:
                self.assertEqual(image.size, (1280, 720))
                pixel = image.getpixel((640, 360))
                self.assertGreater(pixel[0], pixel[2])
                self.assertGreater(pixel[0], pixel[1])

    def test_extract_story_keyframe_returns_none_without_visuals(self):
        self.assertIsNone(
            generate_video.extract_story_keyframe(
                [], video_path=None, out_path=Path("/tmp/unused-keyframe.jpg")
            )
        )

    def test_build_cinematic_thumbnail_composes_from_real_story_keyframe(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            master = _write_color_clip(root / "master.mp4", "green", seconds=3)
            keyframe = _subject_frame(root / "story-keyframe.jpg")
            out = root / "thumb-job-1.jpg"
            history = []

            def fake_history_record(asset_id, provider, hashes, slug=None, variant=None):
                return {"id": asset_id, "provider": provider, "visual_hashes": hashes}

            with unittest.mock.patch.object(longform_pipeline, "OUT", root), \
                    unittest.mock.patch.object(longform_pipeline.renderer, "ffprobe_duration", return_value=3.0), \
                    unittest.mock.patch.object(longform_pipeline.renderer, "_load_footage_history", return_value=history), \
                    unittest.mock.patch.object(longform_pipeline.renderer, "_visual_hashes", return_value=["thumb-hash"]), \
                    unittest.mock.patch.object(longform_pipeline.renderer, "_find_visual_duplicate", return_value=None), \
                    unittest.mock.patch.object(longform_pipeline.renderer, "_history_record", side_effect=fake_history_record), \
                    unittest.mock.patch.object(longform_pipeline.renderer, "_save_footage_history"):
                thumb, record = longform_pipeline.build_cinematic_thumbnail(
                    master,
                    "Inside the secret chip factory expansion plan",
                    "job-1",
                    "astrotobby",
                    [{"id": "pexels:1"}],
                    keyframe_path=keyframe,
                )
            self.assertEqual(thumb, out)
            self.assertTrue(thumb.is_file())
            self.assertLess(thumb.stat().st_size, 2_000_000)
            self.assertEqual(record["provider"], "youtube-custom-thumbnail")
            with Image.open(thumb) as composed:
                self.assertEqual(composed.size, (1280, 720))
                subject = composed.getpixel((980, 300))
                self.assertGreater(subject[0], subject[2])

    def test_longform_display_title_is_a_short_unbranded_hook(self):
        hook = longform_pipeline._thumbnail_display_title(
            "Astro Tobby: AI-GEMS and Astrosignal reveal new tools"
        )
        self.assertGreaterEqual(len(hook.split()), 2)
        self.assertLessEqual(len(hook.split()), 4)
        self.assertIn("REVEAL", hook)
        lowered = hook.casefold()
        for brand in ("astro tobby", "astrosignal", "ai-gems", "dijitol nomad"):
            self.assertNotIn(brand, lowered)


if __name__ == "__main__":
    unittest.main()
