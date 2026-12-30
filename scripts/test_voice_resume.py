from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import chatterbox_cli
import longform_pipeline
import voice_parallel
import voice_resume


def wav_bytes(value=1000):
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(24000)
        w.writeframes(int(value).to_bytes(2, "little", signed=True) * 2400)
    return out.getvalue()


def git(cwd, *args):
    return subprocess.run(
        ["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


class ResumeTests(unittest.TestCase):
    def setUp(self):
        voice_resume.close()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.remote = self.root / "remote.git"
        subprocess.run(["git", "init", "--quiet", "--bare", str(self.remote)], check=True)
        self.workspace = self.root / "workspace"
        subprocess.run(["git", "init", "--quiet", str(self.workspace)], check=True)
        git(self.workspace, "remote", "add", "origin", self.remote.as_uri())
        self.reference = b"private-reference-" * 160
        self.env = patch.dict(os.environ, {
            "VOICE_CLONE_REF_B64": base64.b64encode(self.reference).decode(),
            "VOICE_CLONE_REFERENCE_PATH": "",
            "VOICE_CLONE_REFERENCE_PATH_ASTROTOBBY": "",
            "VOICE_CLONE_REF_B64_ASTROTOBBY": "",
            "VOICE_CLONE_REF_B64_ASTROTOBBY_1": "",
            "GITHUB_WORKSPACE": str(self.workspace),
            "CHATTERBOX_PARALLEL_ENABLED": "false",
            "CHATTERBOX_MODEL": "standard",
            "REQUIRE_CLONED_VOICE": "true",
            "NARRATOR": "voice_clone",
            "CHATTERBOX_TIMEOUT": "",
        })
        self.env.start()
        self.text = " ".join(f"This narration sentence number {i} describes another detail about the subject in plain language." for i in range(6))
        self.cfg = {"voice": {"clone": True, "clone_required": True, "channel": "astrotobby"}}
        self.manifest = voice_parallel.manifest_for(self.text, self.cfg, "astrotobby")
        self.key = voice_resume.reference_key(self.cfg, "astrotobby")

    def tearDown(self):
        voice_resume.close()
        self.env.stop()
        self.tmp.cleanup()

    def store(self, name):
        return voice_resume.GitStore(self.workspace, "astrotobby", self.key, self.root / name)

    def test_encrypted_checkpoint_survives_new_runner_without_touching_checkout(self):
        first = self.root / "first"
        first.mkdir()
        names = self.manifest["chunks"]
        (first / names[0]).write_bytes(wav_bytes())
        store = self.store("store1")
        store.save(names, first)

        second = self.root / "second"
        second.mkdir()
        restored = self.store("store2")
        self.assertEqual(restored.restore(names, second), 1)
        self.assertEqual((second / names[0]).read_bytes(), wav_bytes())
        self.assertEqual(restored.entries and set(restored.entries), {names[0]})

        oid = restored.entries[names[0]][0]
        blob = subprocess.run(
            ["git", "--git-dir", str(self.remote), "cat-file", "blob", oid],
            check=True, capture_output=True,
        ).stdout
        self.assertNotIn(b"RIFF", blob)
        self.assertNotIn(self.reference, blob)
        with self.assertRaises(ValueError):
            voice_resume.decrypt(names[0], blob, b"x" * 32)

        # A stale writer must merge with the latest remote checkpoint.
        (second / names[-1]).write_bytes(wav_bytes(2000))
        stale = store
        stale.save(names, second)
        third = self.root / "third"
        third.mkdir()
        final = self.store("store3")
        self.assertEqual(final.restore(names, third), 2)

        # Each snapshot is parentless, so audio history does not accumulate forever.
        self.assertEqual(git(self.remote, "rev-list", "--count", final.ref), "1")
        self.assertEqual(git(self.workspace, "status", "--porcelain"), "")

    def fake_runtime(self, fail_marker=None):
        fake = self.root / "fake_cli.py"
        manifest_file = self.root / "manifest.json"
        manifest_file.write_text(json.dumps(self.manifest["chunks"]))
        marker = fail_marker or self.root / "unused"
        fake.write_text(
            "import os,sys,json,wave\n"
            "from pathlib import Path\n"
            f"names=json.loads(Path({str(manifest_file)!r}).read_text())\n"
            "cache=Path(os.environ['CHATTERBOX_CHUNK_CACHE'])\n"
            f"marker=Path({str(marker)!r})\n"
            "for i,n in enumerate(names):\n"
            " p=cache/n\n"
            " if p.exists(): continue\n"
            " if marker==Path('never'): pass\n"
            f" if marker.name=='fail-once' and not marker.exists() and i==1:\n"
            "  marker.write_text('failed'); sys.exit(2)\n"
            f" p.write_bytes(bytes.fromhex({wav_bytes().hex()!r}))\n"
        )
        return fake

    def test_background_synthesis_restarts_after_failure_and_persists(self):
        marker = self.root / "fail-once"
        fake = self.fake_runtime(marker)
        ref = self.root / "ref.wav"
        ref.write_bytes(wav_bytes())
        with patch("voice_clone._prepare_reference_wav", return_value=ref), patch(
            "voice_resume.command", return_value=[sys.executable, str(fake)]
        ):
            voice_resume.prefetch(self.text, self.cfg, "astrotobby")
            result = voice_resume.ensure(self.text, self.cfg, "astrotobby")
        self.assertEqual(result["id"], self.manifest["id"])
        self.assertTrue(marker.exists())
        voice_resume.close()

        restored = self.root / "restored"
        restored.mkdir()
        self.assertEqual(
            self.store("after").restore(self.manifest["chunks"], restored),
            len(set(self.manifest["chunks"])),
        )

    def test_repeated_failure_raises_and_keeps_completed_chunks(self):
        fake = self.fake_runtime()
        with fake.open("a") as f:
            f.write("sys.exit(3)\n")
        # Generate only the first chunk, then fail on every attempt.
        fake.write_text(
            "import os,sys\nfrom pathlib import Path\n"
            "cache=Path(os.environ['CHATTERBOX_CHUNK_CACHE'])\n"
            f"(cache/{self.manifest['chunks'][0]!r}).write_bytes(bytes.fromhex({wav_bytes().hex()!r}))\n"
            "sys.exit(3)\n"
        )
        ref = self.root / "ref.wav"
        ref.write_bytes(wav_bytes())
        with patch("voice_clone._prepare_reference_wav", return_value=ref), patch(
            "voice_resume.command", return_value=[sys.executable, str(fake)]
        ):
            voice_resume.prefetch(self.text, self.cfg, "astrotobby")
            with self.assertRaisesRegex(RuntimeError, "refusing every stock or generic voice fallback"):
                voice_resume.ensure(self.text, self.cfg, "astrotobby")
        restored = self.root / "restored"
        restored.mkdir()
        self.assertEqual(self.store("after").restore(self.manifest["chunks"], restored), 1)

    def test_automatic_mode_only_for_existing_production_workflow(self):
        with patch.dict(os.environ, {
            "GITHUB_ACTIONS": "true",
            "GITHUB_REPOSITORY": "astrotobby/AI-GEMS",
            "GITHUB_WORKFLOW": "Daily long-form YouTube",
        }):
            self.assertTrue(voice_resume.production())
            with patch.dict(os.environ, {"CHATTERBOX_PARALLEL_ENABLED": "true"}):
                self.assertFalse(voice_resume.production())
            with patch.dict(os.environ, {"GITHUB_WORKFLOW": "Parallel voice clone tests"}):
                self.assertFalse(voice_resume.production())


class QuotaTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.tmp.name)
        scripts = self.workspace / ".github" / "scripts"
        scripts.mkdir(parents=True)
        self.quota = scripts / "youtube_quota.py"
        self.env = patch.dict(os.environ, {
            "GITHUB_ACTIONS": "true",
            "GITHUB_REPOSITORY": "astrotobby/AI-GEMS",
            "GITHUB_WORKFLOW": "Daily long-form YouTube",
            "GITHUB_WORKSPACE": str(self.workspace),
            "LONGFORM_ALLOW_PAST_SLOT": "true",
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def write_quota(self, body):
        self.quota.write_text(body)

    def test_quota_checker_errors_fail_closed(self):
        self.write_quota(" raise SystemExit(0)\n")
        with self.assertRaisesRegex(RuntimeError, "quota checker failed"):
            longform_pipeline.production_quota_status("astrotobby", "10:00")
        self.quota.write_text(
            "import os\n"
            "def slot_allowed(*args): return False, ''\n"
            "def defer_until_iso():\n"
            "    os._exit(0)\n"
        )
        with self.assertRaisesRegex(RuntimeError, "invalid result"):
            longform_pipeline.production_quota_status("astrotobby", "10:00")

    def test_denied_quota_defers_but_preserves_existing_video(self):
        self.write_quota(
            "def slot_allowed(*args): return False, 'budget exhausted'\n"
            "def defer_until_iso(): return '2026-12-31T08:00:00+00:00'\n"
        )
        args = types.SimpleNamespace(
            channel="astrotobby", slot="10:00", target_date="2026-12-31",
            dry_run=False, quality_check_only=False,
        )
        ledger = {"jobs": {"20261231_astrotobby_1000": {"status": "failed", "attempt_count": 2}}}
        with patch.object(longform_pipeline, "load_ledger", return_value=ledger), patch.object(
            longform_pipeline, "save_ledger"
        ) as save:
            self.assertTrue(longform_pipeline.defer_for_quota_if_needed(args))
            self.assertEqual(ledger["jobs"]["20261231_astrotobby_1000"]["status"], "quota_deferred")
            save.assert_called_once()
            ledger["jobs"]["20261231_astrotobby_1000"] = {
                "status": "scheduled", "video_id": "existing-video"
            }
            save.reset_mock()
            self.assertFalse(longform_pipeline.defer_for_quota_if_needed(args))
            save.assert_not_called()
            self.assertEqual(ledger["jobs"]["20261231_astrotobby_1000"]["video_id"], "existing-video")


if __name__ == "__main__":
    unittest.main()
