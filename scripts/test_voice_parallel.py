from __future__ import annotations

import base64
import io
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
import wave
import zipfile
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import chatterbox_cli
import voice_clone
import voice_parallel


def wav_bytes(value: int = 1000, frames: int = 2400) -> bytes:
    data = io.BytesIO()
    with wave.open(data, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(24000)
        out.writeframes(int(value).to_bytes(2, "little", signed=True) * frames)
    return data.getvalue()


class FakeStore(voice_parallel.Store):
    def __init__(self, manifest, rounds):
        self.manifest = manifest
        self.rounds = list(rounds)
        self.data = {}
        self.counter = 0
        self.dispatches = []
        self.current = None

    def find_or_create(self, manifest):
        return 1

    def releases(self):
        return [{"id": 1, "tag_name": voice_parallel.PREFIX + self.manifest["id"], "draft": True}]

    def add(self, name, payload):
        self.counter += 1
        self.data[name] = ({"id": self.counter, "name": name}, payload)

    def assets(self, rid):
        return {name: item[0] for name, item in self.data.items()}

    def download(self, asset):
        return self.data[asset["name"]][1]

    def dispatch(self, rid, manifest, shards, workers, request_id):
        self.dispatches.append(list(shards))
        selected = self.rounds.pop(0) if self.rounds else []
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            for index, name in enumerate(dict.fromkeys(manifest["chunks"])):
                if index in selected:
                    archive.writestr(name, wav_bytes(1000 + index))
        self.add(f"checkpoint-{request_id}-s0-final-1-test.zip", buf.getvalue())
        self.current = request_id

    def find_run(self, request_id):
        return {"id": 42, "status": "completed", "conclusion": "failure"}

    def request(self, *args, **kwargs):
        raise AssertionError("unexpected request")


class VoiceParallelTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cache = self.root / "cache"
        self.cache.mkdir()
        self.env = patch.dict(os.environ, {
            "VOICE_CLONE_REF_B64": base64.b64encode(b"R" * 2048).decode(),
            "VOICE_CLONE_REFERENCE_PATH": "",
            "VOICE_CLONE_REFERENCE_PATH_DIGITAL_NOMAD": "",
            "VOICE_CLONE_REF_B64_DIGITAL_NOMAD": "",
            "VOICE_CLONE_REF_B64_DIGITAL_NOMAD_1": "",
            "CHATTERBOX_CHUNK_CACHE": str(self.cache),
            "CHATTERBOX_PARALLEL_ENABLED": "true",
            "CHATTERBOX_PARALLEL_WORKERS": "4",
            "CHATTERBOX_MODEL": "standard",
            "REQUIRE_CLONED_VOICE": "true",
        })
        self.env.start()
        voice_parallel._TASKS.clear()
        self.cfg = {"voice": {"clone": True, "clone_required": True, "channel": "digital_nomad"}}
        self.text = " ".join(
            f"This is sentence number {i}, describing a different detail of the story in plain words."
            for i in range(12)
        )
        self.manifest = voice_parallel.manifest_for(self.text, self.cfg, "digital_nomad")

    def tearDown(self):
        voice_parallel._TASKS.clear()
        self.env.stop()
        self.tmp.cleanup()

    def test_manifest_changes_with_voice_text_and_settings(self):
        original = self.manifest["id"]
        self.assertEqual(original, voice_parallel.manifest_for(self.text, self.cfg, "digital_nomad")["id"])
        self.assertNotEqual(original, voice_parallel.manifest_for(self.text + " More.", self.cfg, "digital_nomad")["id"])
        with patch.dict(os.environ, {"VOICE_CLONE_REF_B64": base64.b64encode(b"S" * 2048).decode()}):
            changed = voice_parallel.manifest_for(self.text, self.cfg, "digital_nomad")
            self.assertNotEqual(original, changed["id"])
            self.assertNotEqual(self.manifest["chunks"], changed["chunks"])
        with patch.dict(os.environ, {"CHATTERBOX_CFG_WEIGHT": "0.6"}):
            self.assertNotEqual(original, voice_parallel.manifest_for(self.text, self.cfg, "digital_nomad")["id"])
        self.assertNotIn(os.environ["VOICE_CLONE_REF_B64"], json.dumps(self.manifest))

    def test_restore_refreshes_checkpoint_list_when_worker_replaced_asset(self):
        count = len(dict.fromkeys(self.manifest["chunks"]))
        old_asset = {"id": 10, "name": "checkpoint-old.zip"}
        new_asset = {"id": 11, "name": "checkpoint-new.zip"}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as archive:
            for index, name in enumerate(dict.fromkeys(self.manifest["chunks"])):
                archive.writestr(name, wav_bytes(1200 + index, frames=24000))

        store = object.__new__(voice_parallel.Store)
        with patch.object(store, "assets", return_value={"checkpoint-new.zip": new_asset}) as refresh, patch.object(
            store, "download",
            side_effect=[
                RuntimeError("GitHub GET https://api.github.com/repos/example/release/assets/10 returned HTTP 404"),
                buf.getvalue(),
            ],
        ):
            store.restore(1, self.manifest, self.cache, {"checkpoint-old.zip": old_asset})
        self.assertEqual(refresh.call_count, 1)
        self.assertEqual(voice_parallel.missing_chunks(self.manifest, self.cache), [])

    def test_retry_dispatches_only_missing_shards(self):
        count = len(dict.fromkeys(self.manifest["chunks"]))
        first = [i for i in range(count) if (i % 4) != 3]
        store = FakeStore(self.manifest, [first, list(range(count))])
        voice_parallel.populate(self.manifest, store=store, poll_seconds=0)
        self.assertEqual(store.dispatches[0], [0, 1, 2, 3])
        self.assertEqual(store.dispatches[1], [3])
        self.assertEqual(voice_parallel.missing_chunks(self.manifest, self.cache), [])

    def test_persistent_remote_cache_resumes_without_dispatch(self):
        count = len(dict.fromkeys(self.manifest["chunks"]))
        store = FakeStore(self.manifest, [list(range(count))])
        voice_parallel.populate(self.manifest, store=store, poll_seconds=0)
        for path in self.cache.iterdir():
            path.unlink()
        voice_parallel.populate(self.manifest, store=store, poll_seconds=0)
        self.assertEqual(len(store.dispatches), 1)
        self.assertEqual(voice_parallel.missing_chunks(self.manifest, self.cache), [])

    def test_failed_workers_keep_partial_cache_and_fail_closed(self):
        store = FakeStore(self.manifest, [[0], []])
        with patch.object(voice_parallel, "Store", return_value=store):
            with patch.object(voice_parallel.time, "sleep", return_value=None):
                with self.assertRaisesRegex(RuntimeError, "refusing every stock voice fallback"):
                    voice_parallel.populate(self.manifest, store=store, poll_seconds=0)
        self.assertTrue(chatterbox_cli.valid_cached_chunk(self.cache / self.manifest["chunks"][0]))

    def _local_clone_run(self, captured):
        def fake_run(cmd, timeout, child_env=None):
            captured["timeout"] = timeout
            captured["env"] = dict(child_env or {})
            Path(cmd[4]).write_bytes(wav_bytes())
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return fake_run

    def test_failed_workers_fall_back_to_in_process_owner_clone(self):
        store = FakeStore(self.manifest, [[0], []])
        captured = {}
        out = self.root / "out.wav"
        ref = self.root / "ref.wav"
        ref.write_bytes(wav_bytes())
        with patch.object(voice_parallel, "Store", return_value=store), \
             patch.object(voice_clone, "_chatterbox_python", return_value=Path(sys.executable)), \
             patch.object(voice_clone, "_prepare_reference_wav", return_value=ref), \
             patch.object(voice_clone, "_run_voice_process", side_effect=self._local_clone_run(captured)), \
             patch.object(voice_parallel, "fallback_timeout_seconds", return_value=1200), \
             patch.object(voice_parallel.time, "sleep", return_value=None):
            result = voice_clone.synthesize(self.text, out, self.cfg, channel="digital_nomad")
        self.assertEqual(result, out)
        self.assertTrue(out.is_file())
        self.assertEqual(captured["env"]["CHATTERBOX_CACHE_ONLY"], "false")
        self.assertEqual(captured["env"]["CHATTERBOX_CACHE_VOICE_ID"], self.manifest["fingerprint"])
        self.assertEqual(captured["timeout"], 1200)
        self.assertTrue(chatterbox_cli.valid_cached_chunk(self.cache / self.manifest["chunks"][0]))
        self.assertEqual(captured["env"]["REQUIRE_CLONED_VOICE"], "true")
        self.assertNotEqual((captured["env"].get("NARRATOR") or "").strip().lower(), "edge")
        self.assertNotIn("edge-tts", (captured["env"].get("NARRATOR") or "").lower())

    def test_parallel_timeout_falls_back_to_in_process_owner_clone(self):
        store = FakeStore(self.manifest, [[], []])
        store.find_run = lambda _request_id: {"id": 42, "status": "in_progress", "conclusion": None}
        store.request = lambda *_args, **_kwargs: types.SimpleNamespace(
            json=lambda: {"id": 42, "status": "in_progress", "conclusion": None}
        )
        captured = {}
        out = self.root / "out.wav"
        ref = self.root / "ref.wav"
        ref.write_bytes(wav_bytes())
        with patch.object(voice_parallel, "Store", return_value=store), \
             patch.object(voice_clone, "_chatterbox_python", return_value=Path(sys.executable)), \
             patch.object(voice_clone, "_prepare_reference_wav", return_value=ref), \
             patch.object(voice_clone, "_run_voice_process", side_effect=self._local_clone_run(captured)), \
             patch.object(voice_parallel, "fallback_timeout_seconds", return_value=900), \
             patch.object(voice_parallel.time, "sleep", return_value=None), \
             patch.dict(os.environ, {"CHATTERBOX_PARALLEL_TIMEOUT": "0"}):
            result = voice_clone.synthesize(self.text, out, self.cfg, channel="digital_nomad")
        self.assertEqual(result, out)
        self.assertEqual(captured["env"]["CHATTERBOX_CACHE_ONLY"], "false")
        self.assertEqual(captured["timeout"], 900)

    def test_insufficient_fallback_budget_fails_closed_without_tts(self):
        store = FakeStore(self.manifest, [[0], []])
        out = self.root / "out.wav"
        ref = self.root / "ref.wav"
        ref.write_bytes(wav_bytes())
        with patch.object(voice_parallel, "Store", return_value=store), \
             patch.object(voice_clone, "_chatterbox_python", return_value=Path(sys.executable)), \
             patch.object(voice_clone, "_prepare_reference_wav", return_value=ref), \
             patch.object(voice_parallel, "fallback_timeout_seconds", return_value=30), \
             patch.object(voice_parallel.time, "sleep", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "Not enough workflow time remains"):
                voice_clone.synthesize(self.text, out, self.cfg, channel="digital_nomad")
        self.assertFalse(out.exists())
        self.assertTrue(chatterbox_cli.valid_cached_chunk(self.cache / self.manifest["chunks"][0]))

    def test_fallback_timeout_reserves_render_and_upload_time(self):
        started = 1_000_000.0
        with patch.object(voice_parallel, "job_started", return_value=started), \
             patch.object(voice_parallel.time, "time", return_value=started + 60), \
             patch.dict(os.environ, {
                 "CHATTERBOX_JOB_TIMEOUT_MINUTES": "350",
                 "CHATTERBOX_RENDER_RESERVE_MINUTES": "45",
                 "CHATTERBOX_FALLBACK_TIMEOUT": "",
                 "CHATTERBOX_TIMEOUT": "",
             }):
            remaining = voice_parallel.fallback_timeout_seconds()
        self.assertEqual(remaining, (350 - 45) * 60 - 60)

    def test_corrupt_cached_chunk_is_not_reused(self):
        path = self.cache / self.manifest["chunks"][0]
        path.write_bytes(wav_bytes()[:-20])
        self.assertFalse(chatterbox_cli.valid_cached_chunk(path))
        path.write_bytes(b"not audio")
        self.assertFalse(chatterbox_cli.valid_cached_chunk(path))

    def test_prefetch_is_reused_by_final_synthesis(self):
        with patch.object(voice_parallel, "populate") as populate:
            def complete(manifest):
                for name in manifest["chunks"]:
                    (self.cache / name).write_bytes(wav_bytes())
            populate.side_effect = complete
            voice_parallel.prefetch(self.text, self.cfg, "digital_nomad")
            voice_parallel.ensure(self.text, self.cfg, "digital_nomad")
            self.assertEqual(populate.call_count, 1)

    def test_streaming_process_and_timeout(self):
        with patch.object(voice_clone, "_common_log") as logger:
            result = voice_clone._run_voice_process(
                [sys.executable, "-c", "import sys; print('[chatterbox] chunk 1/1', file=sys.stderr)"], 10
            )
        self.assertEqual(result.returncode, 0)
        logger.assert_called_once_with("[chatterbox] chunk 1/1")
        with self.assertRaisesRegex(RuntimeError, "completed chunks remain cached"):
            voice_clone._run_voice_process([sys.executable, "-c", "import time; time.sleep(10)"], 0.2)


class ChatterboxChunkCacheTests(unittest.TestCase):
    def setUp(self):
        try:
            import torch  # noqa: F401
        except ImportError:
            self.skipTest("torch is required for audio assembly test")
        try:
            import torchaudio  # noqa: F401
        except ImportError:
            self.skipTest("torchaudio is required for audio assembly test")
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cache = self.root / "cache"
        self.text = self.root / "text.txt"
        self.text.write_text(" ".join(
            f"Sentence {i} contains several words and describes something useful for this test."
            for i in range(6)
        ))
        self.ref = self.root / "ref.wav"
        self.ref.write_bytes(wav_bytes())
        self.generated = []
        self.loads = 0
        self.fail_after = None

    def tearDown(self):
        if hasattr(self, "tmp"):
            self.tmp.cleanup()

    def synthesize(self, extra=None):
        import torch
        owner = self

        class FakeModel:
            sr = 24000

            @classmethod
            def from_pretrained(cls, device):
                owner.loads += 1
                return cls()

            def prepare_conditionals(self, path, exaggeration=0.5):
                pass

            def generate(self, text, **kwargs):
                if owner.fail_after is not None and len(owner.generated) >= owner.fail_after:
                    raise RuntimeError("simulated interruption")
                owner.generated.append(text)
                index = int(text.split()[1]) if text.split()[1].isdigit() else 0
                # Use a distinct value for each first sentence in the chunk.
                return torch.full((1, 2400), 0.05 + index * 0.05)

        fake = types.ModuleType("chatterbox.tts")
        fake.ChatterboxTTS = FakeModel
        env = {
            "CHATTERBOX_CHUNK_CACHE": str(self.cache),
            "CHATTERBOX_CACHE_VOICE_ID": "test-voice",
            "CHATTERBOX_SHARD_COUNT": "",
            "CHATTERBOX_SHARD_INDEX": "0",
            "CHATTERBOX_CACHE_ONLY": "false",
        }
        env.update(extra or {})
        with patch.dict(os.environ, env), patch.dict(sys.modules, {"chatterbox.tts": fake}):
            return chatterbox_cli.synthesize_file(self.text, self.ref, self.root / "out.wav", max_chars=100)

    def test_interruption_resumes_and_shards_assemble_in_order(self):
        self.fail_after = 2
        with self.assertRaisesRegex(RuntimeError, "simulated interruption"):
            self.synthesize()
        first = list(self.generated)
        self.assertEqual(len(first), 2)

        with self.assertRaisesRegex(RuntimeError, "refusing to assemble incomplete narration"):
            self.synthesize({"CHATTERBOX_CACHE_ONLY": "true"})

        self.fail_after = None
        for shard in range(3):
            self.synthesize({"CHATTERBOX_SHARD_COUNT": "3", "CHATTERBOX_SHARD_INDEX": str(shard)})
        chunks = chatterbox_cli.split_narration_chunks(self.text.read_text(), max_chars=100)
        self.assertEqual(sorted(self.generated), sorted(text for text, _ in chunks))

        loads = self.loads
        self.synthesize({"CHATTERBOX_CACHE_ONLY": "true"})
        self.assertEqual(self.loads, loads)
        import numpy as np
        with wave.open(str(self.root / "out.wav"), "rb") as src:
            audio = np.frombuffer(src.readframes(src.getnframes()), dtype="<i2")
        offset = 0
        for text, pause in chunks:
            index = int(text.split()[1])
            expected = (0.05 + index * 0.05) * 32767
            self.assertAlmostEqual(float(audio[offset + 10]), expected, delta=3)
            offset += 2400 + int(24000 * pause)
        self.assertEqual(len(audio), offset)


if __name__ == "__main__":
    unittest.main()
