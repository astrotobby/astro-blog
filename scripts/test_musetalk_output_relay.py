"""Local HTTP tests for the per-run MuseTalk output relay."""
from __future__ import annotations

import hashlib
import http.client
import json
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from urllib.parse import urlsplit
from unittest.mock import MagicMock, patch

from musetalk_output_relay import OutputRelay


class MuseTalkOutputRelayTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="musetalk-relay-test-")
        self.root = Path(self.temp.name)
        self.filename = "musetalk_preview_0.mp4"
        self.relay = OutputRelay(
            {self.filename},
            self.root,
            max_upload_bytes=2 * 1024 * 1024,
        )
        self.local_url = self.relay.start_local()
        self.payload = (b"synthetic-mp4-payload-" * 7000)[:140_000]
        self.digest = hashlib.sha256(self.payload).hexdigest()

    def tearDown(self):
        self.relay.close()
        self.temp.cleanup()

    def _request(self, filename=None, token=None, digest=None, body=None):
        filename = filename or self.filename
        token = self.relay.token if token is None else token
        digest = self.digest if digest is None else digest
        body = self.payload if body is None else body
        request = Request(
            f"{self.local_url}/upload/{self.relay.route}/{filename}",
            data=body,
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "video/mp4",
                "X-Content-SHA256": digest,
            },
            method="PUT",
        )
        with urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_quick_tunnel_health_retries_transient_gateway_error(self):
        self.relay._tunnel = MagicMock()
        self.relay._tunnel.poll.return_value = None
        ready = MagicMock()
        ready.__enter__.return_value.status = 200
        transient = HTTPError(
            "https://example.invalid/health",
            502,
            "Bad Gateway",
            None,
            None,
        )
        health_url = f"https://example.invalid/health/{self.relay.route}"

        with (
            patch(
                "musetalk_output_relay.urllib.request.urlopen",
                side_effect=[transient, ready],
            ) as open_url,
            patch("musetalk_output_relay.time.sleep") as sleep,
        ):
            self.relay._wait_for_authenticated_health(health_url)

        self.assertEqual(open_url.call_count, 2)
        sleep.assert_called_once_with(2)

    def test_quick_tunnel_health_fails_fast_on_invalid_bearer(self):
        self.relay._tunnel = MagicMock()
        self.relay._tunnel.poll.return_value = None
        unauthorized = HTTPError(
            "https://example.invalid/health",
            401,
            "Unauthorized",
            None,
            None,
        )
        with (
            patch(
                "musetalk_output_relay.urllib.request.urlopen",
                side_effect=unauthorized,
            ) as open_url,
            patch("musetalk_output_relay.time.sleep") as sleep,
        ):
            with self.assertRaisesRegex(RuntimeError, "non-retryable HTTP 401"):
                self.relay._wait_for_authenticated_health(
                    f"https://example.invalid/health/{self.relay.route}"
                )

        open_url.assert_called_once()
        sleep.assert_not_called()

    def _chunk_request(
        self,
        payload,
        *,
        index,
        count,
        file_size,
        file_digest,
        chunk_digest=None,
    ):
        chunk_digest = hashlib.sha256(payload).hexdigest() if chunk_digest is None else chunk_digest
        request = Request(
            f"{self.local_url}/upload/{self.relay.route}/{self.filename}/chunks/{index}",
            data=payload,
            headers={
                "Authorization": f"Bearer {self.relay.token}",
                "Content-Type": "application/octet-stream",
                "X-File-Size": str(file_size),
                "X-File-SHA256": file_digest,
                "X-Chunk-Count": str(count),
                "X-Chunk-SHA256": chunk_digest,
            },
            method="PUT",
        )
        with urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read().decode("utf-8"))

    def test_chunked_upload_assembles_large_file_and_verifies_full_digest(self):
        file_digest = hashlib.sha256(self.payload).hexdigest()
        with patch("musetalk_output_relay.RELAY_CHUNK_SIZE", 70_000):
            first_status, first_receipt = self._chunk_request(
                self.payload[:70_000],
                index=0,
                count=2,
                file_size=len(self.payload),
                file_digest=file_digest,
            )
            second_status, second_receipt = self._chunk_request(
                self.payload[70_000:],
                index=1,
                count=2,
                file_size=len(self.payload),
                file_digest=file_digest,
            )

        saved = self.root / self.filename
        self.assertEqual(first_status, 202)
        self.assertFalse(first_receipt["complete"])
        self.assertEqual(second_status, 201)
        self.assertTrue(second_receipt["complete"])
        self.assertEqual(second_receipt["sha256"], file_digest)
        self.assertEqual(second_receipt["bytes"], len(self.payload))
        self.assertTrue(saved.is_file())
        self.assertEqual(saved.read_bytes(), self.payload)
        self.assertFalse((self.root / f".{self.filename}.chunks").exists())

    def test_chunked_upload_is_idempotent_when_a_chunk_is_retried(self):
        file_digest = hashlib.sha256(self.payload).hexdigest()
        with patch("musetalk_output_relay.RELAY_CHUNK_SIZE", 70_000):
            first = self._chunk_request(
                self.payload[:70_000],
                index=0,
                count=2,
                file_size=len(self.payload),
                file_digest=file_digest,
            )
            retry = self._chunk_request(
                self.payload[:70_000],
                index=0,
                count=2,
                file_size=len(self.payload),
                file_digest=file_digest,
            )
            last = self._chunk_request(
                self.payload[70_000:],
                index=1,
                count=2,
                file_size=len(self.payload),
                file_digest=file_digest,
            )

        self.assertEqual(first[0], 202)
        self.assertEqual(retry[0], 202)
        self.assertEqual(retry[1]["received_chunks"], 1)
        self.assertEqual(last[0], 201)
        self.assertTrue((self.root / self.filename).is_file())

    def test_chunked_upload_rejects_a_corrupted_chunk_digest(self):
        file_digest = hashlib.sha256(self.payload).hexdigest()
        with patch("musetalk_output_relay.RELAY_CHUNK_SIZE", 70_000):
            with self.assertRaises(HTTPError) as caught:
                self._chunk_request(
                    self.payload[:70_000],
                    index=0,
                    count=2,
                    file_size=len(self.payload),
                    file_digest=file_digest,
                    chunk_digest="0" * 64,
                )
        self.assertEqual(caught.exception.code, 400)
        self.assertFalse((self.root / self.filename).exists())
        chunk_dir = self.root / f".{self.filename}.chunks"
        self.assertFalse(any(chunk_dir.glob("*.part")))

    def test_chunked_upload_rejects_file_larger_than_configured_limit(self):
        file_digest = hashlib.sha256(self.payload).hexdigest()
        self.relay.max_file_bytes = len(self.payload) - 1
        with patch("musetalk_output_relay.RELAY_CHUNK_SIZE", 70_000):
            with self.assertRaises(HTTPError) as caught:
                self._chunk_request(
                    self.payload[:70_000],
                    index=0,
                    count=2,
                    file_size=len(self.payload),
                    file_digest=file_digest,
                )
        self.assertEqual(caught.exception.code, 400)
        self.assertFalse((self.root / self.filename).exists())

    def test_kaggle_notebook_uses_verified_chunked_relay_uploads(self):
        root = Path(__file__).resolve().parents[1]
        notebook = json.loads(
            (root / "notebooks" / "musetalk_free_kaggle_test.ipynb").read_text(encoding="utf-8")
        )
        output_cell = next(
            cell for cell in notebook["cells"]
            if "Return the rendered MP4 directly to this one GitHub Actions runner."
            in "".join(cell.get("source", []))
        )
        source = "".join(output_cell["source"])
        compile(source, "musetalk_free_kaggle_test_output_cell", "exec")
        self.assertIn("/chunks/{chunk_index}", source)
        self.assertIn("'X-File-SHA256': digest", source)
        self.assertIn("'X-Chunk-SHA256': chunk_digest", source)
        self.assertIn("max_file_bytes", source)

    def test_accepts_allowlisted_upload_with_valid_bearer_and_digest(self):
        status, receipt = self._request()
        saved = self.root / self.filename
        self.assertEqual(status, 201)
        self.assertTrue(saved.is_file())
        self.assertEqual(saved.read_bytes(), self.payload)
        self.assertEqual(receipt["sha256"], self.digest)
        self.assertEqual(receipt["file"], self.filename)

    def test_rejects_request_without_valid_bearer_token(self):
        with self.assertRaises(HTTPError) as caught:
            self._request(token="wrong-token")
        self.assertEqual(caught.exception.code, 401)
        self.assertFalse((self.root / self.filename).exists())

    def test_rejects_filename_not_in_the_run_allowlist(self):
        with self.assertRaises(HTTPError) as caught:
            self._request(filename="other.mp4")
        self.assertEqual(caught.exception.code, 404)

    def test_rejects_invalid_sha256_without_creating_output_file(self):
        with self.assertRaises(HTTPError) as caught:
            self._request(digest="0" * 64)
        self.assertEqual(caught.exception.code, 400)
        self.assertFalse((self.root / self.filename).exists())

    def test_rejects_oversized_file_before_writing(self):
        # Send only the headers. The relay must reject Content-Length before it
        # attempts to read the body; sending a body that large can race the early
        # 413 response and produce a client-side BrokenPipeError on CI.
        parsed = urlsplit(self.local_url)
        connection = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
        connection.putrequest(
            "PUT", f"/upload/{self.relay.route}/{self.filename}"
        )
        connection.putheader("Authorization", f"Bearer {self.relay.token}")
        connection.putheader("Content-Type", "video/mp4")
        connection.putheader("Content-Length", str(self.relay.max_upload_bytes + 1))
        connection.putheader("X-Content-SHA256", "0" * 64)
        connection.endheaders()
        try:
            response = connection.getresponse()
            self.assertEqual(response.status, 413)
            response.read()
        finally:
            connection.close()
        self.assertFalse((self.root / self.filename).exists())


if __name__ == "__main__":
    unittest.main()
