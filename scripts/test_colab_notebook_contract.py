"""Static safety/structure checks for the manual Colab MuseTalk notebook."""
import json
import unittest
from pathlib import Path

NOTEBOOK = Path(__file__).resolve().parents[1] / "notebooks" / "musetalk_free_colab_fallback.ipynb"


def source(cell):
    value = cell.get("source", "")
    return "".join(value) if isinstance(value, list) else str(value)


class ColabNotebookContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.notebook = json.loads(NOTEBOOK.read_text(encoding="utf-8"))
        cls.cells = cls.notebook.get("cells", [])
        cls.all_code = "\n".join(source(cell) for cell in cls.cells if cell.get("cell_type") == "code")

    def test_notebook_format_and_colab_gpu_metadata(self):
        self.assertEqual(self.notebook.get("nbformat"), 4)
        self.assertEqual(self.notebook.get("nbformat_minor"), 5)
        self.assertEqual(self.notebook["metadata"]["colab"].get("gpuType"), "T4")
        self.assertEqual(len(self.cells), 8)

    def test_mounts_private_drive_and_fails_without_cuda(self):
        code = source(self.cells[1])
        self.assertIn("from google.colab import drive", code)
        self.assertIn("drive.mount(", code)
        self.assertIn("torch.cuda.is_available()", code)
        self.assertIn("CPU inference is intentionally disabled", code)
        self.assertIn("LongformStudio", code)

    def test_manifest_paths_are_confined_to_drive_input(self):
        code = source(self.cells[4])
        self.assertIn("is_relative_to(input_root)", code)
        self.assertIn("musetalk_manifest.json", code)
        self.assertIn("len(task_specs) > 4", code)
        self.assertIn("result_name", code)

    def test_empty_drive_input_builds_an_approved_presenter_quality_demo(self):
        code = source(self.cells[4])
        self.assertIn("not video_candidates and not audio_candidates", code)
        self.assertIn("kling_20261125_VIDEO_A_medium_s_613_0.mp4", code)
        self.assertIn("edge-tts>=7.0", code)
        self.assertIn("en-US-GuyNeural", code)
        self.assertIn("musetalk_preview_quality_demo.mp4", code)

    def test_private_output_is_validated_before_copy(self):
        code = source(self.cells[7])
        for marker in ("ffprobe", "Fraction(25, 1)", '{"video", "audio"}',
                       "run_output_dir", "musetalk_preview_manifest.json"):
            self.assertIn(marker, code)
        self.assertNotIn("youtube", code.lower())
        self.assertNotIn("requests.put", code)

    def test_shell_cells_are_explicit_and_paths_are_not_kaggle_specific(self):
        for index in (2, 3, 6):
            self.assertTrue(source(self.cells[index]).startswith("%%bash"))
        self.assertNotIn("/kaggle/working", self.all_code)
        self.assertIn("colab_free_test.yaml", self.all_code)

    def test_no_secrets_remote_tunnel_or_public_publisher_in_code(self):
        blocked = (
            "KAGGLE_API_TOKEN",
            "YOUTUBE_OAUTH",
            "YOUTUBE_REFRESH_TOKEN",
            "cloudflared",
            "ttyd",
        )
        for marker in blocked:
            self.assertNotIn(marker.lower(), self.all_code.lower())

    def test_python_cells_compile(self):
        for index in (1, 4, 5, 7):
            compile(source(self.cells[index]), f"colab-cell-{index}", "exec")


if __name__ == "__main__":
    unittest.main(verbosity=2)
