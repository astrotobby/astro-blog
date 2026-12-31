#!/usr/bin/env python3
"""Publish verified AI-GEMS Reel releases to the configured Facebook Page.

The job is intentionally Page-only. It consumes public, checksum-verified
facebook-reel-ready-* GitHub releases and records a durable idempotency ledger.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

REPO = "astrotobby/AI-GEMS"
RELEASE_PREFIX = "facebook-reel-ready-"
DEFAULT_GRAPH_VERSION = "v27.0"
LEDGER_PATH = Path(".pipeline/state/facebook_reel_publish_ledger.json")
MAX_VIDEO_BYTES = 1024 * 1024 * 1024
MIN_SCHEDULE_AHEAD = timedelta(minutes=10)
MAX_SCHEDULE_AHEAD = timedelta(days=29)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def parse_publish_time(value: str, now: datetime | None = None) -> int:
    """Validate and return an allowed Meta scheduled_publish_time UNIX timestamp."""
    raw = (value or "").strip()
    if not raw:
        raise ValueError("publish_at_utc is required for Page Reel scheduling.")
    parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("publish_at_utc must include a timezone.")
    current = now or _utc_now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    current = current.astimezone(timezone.utc)
    target = parsed.astimezone(timezone.utc)
    delta = target - current
    if delta < MIN_SCHEDULE_AHEAD:
        raise ValueError("Facebook scheduled publishing must be at least 10 minutes in the future.")
    if delta > MAX_SCHEDULE_AHEAD:
        raise ValueError("Facebook scheduled publishing must be no more than 29 days ahead.")
    return int(target.timestamp())


def load_ledger(path: Path = LEDGER_PATH) -> dict:
    if not path.exists():
        return {"schema_version": 1, "releases": {}}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("releases"), dict):
        raise ValueError(f"Invalid Facebook Reel ledger: {path}")
    return data


def save_ledger(ledger: dict, path: Path = LEDGER_PATH) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _session() -> requests.Session:
    client = requests.Session()
    client.headers.update({"User-Agent": "AstroTobby-FacebookReelPublisher/1.0"})
    return client


def fetch_ready_releases(session: requests.Session, per_page: int = 100) -> list[dict]:
    url = f"https://api.github.com/repos/{REPO}/releases"
    response = session.get(url, params={"per_page": per_page}, timeout=(15, 60))
    response.raise_for_status()
    releases = response.json()
    if not isinstance(releases, list):
        raise RuntimeError("GitHub Releases endpoint returned an unexpected payload.")
    return [
        release for release in releases
        if str(release.get("tag_name") or "").startswith(RELEASE_PREFIX)
        and not release.get("draft")
        and not release.get("prerelease")
    ]


def _public_download_url(value: str) -> str:
    parsed = urlparse(value or "")
    if parsed.scheme != "https" or parsed.hostname not in {"github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com"}:
        raise ValueError("Release asset URL is not an approved HTTPS GitHub download URL.")
    return value


def _release_assets(release: dict) -> tuple[dict, dict]:
    assets = release.get("assets") or []
    videos = [a for a in assets if str(a.get("name") or "").lower().endswith(".mp4")]
    manifests = [
        a for a in assets
        if str(a.get("name") or "").lower().endswith(".json")
        and "batch-manifest" not in str(a.get("name") or "").lower()
    ]
    if len(videos) != 1 or len(manifests) != 1:
        raise ValueError("A ready Reel release must contain exactly one MP4 and one per-Reel JSON manifest.")
    return videos[0], manifests[0]


def download_and_verify_release(session: requests.Session, release: dict, work_dir: Path) -> tuple[Path, dict]:
    video_asset, manifest_asset = _release_assets(release)
    manifest_url = _public_download_url(str(manifest_asset.get("browser_download_url") or ""))
    video_url = _public_download_url(str(video_asset.get("browser_download_url") or ""))
    manifest_response = session.get(manifest_url, timeout=(15, 60))
    manifest_response.raise_for_status()
    manifest = manifest_response.json()
    if not isinstance(manifest, dict):
        raise ValueError("Reel manifest must be a JSON object.")
    if manifest.get("verified") is not True or manifest.get("publish_to_page") is not True:
        raise ValueError("Release manifest is not verified and approved for Page publishing.")
    if manifest.get("target") != "facebook_page":
        raise ValueError("Refusing a release that does not target the Facebook Page.")
    if not manifest.get("id") or not manifest.get("title") or not manifest.get("caption"):
        raise ValueError("Reel manifest is missing its id, title, or caption.")
    if manifest.get("voice_provider") != "chatterbox" or not manifest.get("voice_reference_fingerprint"):
        raise ValueError("Reel manifest does not prove owner Chatterbox voice provenance.")
    if manifest.get("verification", {}).get("width") != 1080 or manifest.get("verification", {}).get("height") != 1920:
        raise ValueError("Reel manifest does not verify 1080x1920 output.")
    if not manifest.get("sha256") or not re.fullmatch(r"[a-f0-9]{64}", str(manifest["sha256"])):
        raise ValueError("Reel manifest does not contain a valid SHA-256 digest.")

    video_response = session.get(video_url, stream=True, timeout=(30, 240))
    video_response.raise_for_status()
    declared = int(video_response.headers.get("content-length") or 0)
    if declared and declared > MAX_VIDEO_BYTES:
        raise ValueError("Reel MP4 exceeds the configured 1 GiB upload limit.")
    video_path = work_dir / str(video_asset["name"])
    digest = hashlib.sha256()
    written = 0
    with video_path.open("wb") as target:
        for chunk in video_response.iter_content(chunk_size=1024 * 1024):
            if not chunk:
                continue
            written += len(chunk)
            if written > MAX_VIDEO_BYTES:
                raise ValueError("Downloaded Reel MP4 exceeds the configured 1 GiB upload limit.")
            digest.update(chunk)
            target.write(chunk)
    if written < 300_000:
        raise ValueError("Downloaded Reel MP4 is unexpectedly small.")
    if digest.hexdigest() != manifest["sha256"]:
        raise ValueError("Downloaded Reel MP4 checksum does not match its verified manifest.")
    return video_path, manifest


def _json_response(response: requests.Response, action: str) -> dict:
    response.raise_for_status()
    try:
        data = response.json()
    except ValueError as exc:
        raise RuntimeError(f"Meta {action} returned non-JSON data.") from exc
    if not isinstance(data, dict) or data.get("error"):
        error = (data or {}).get("error") if isinstance(data, dict) else None
        message = error.get("message", "unknown Meta API error") if isinstance(error, dict) else str(error or "unexpected response")
        raise RuntimeError(f"Meta {action} failed: {message[:400]}")
    return data


def upload_page_reel(
    session: requests.Session,
    video_path: Path,
    manifest: dict,
    page_id: str,
    page_token: str,
    graph_version: str = DEFAULT_GRAPH_VERSION,
    now: datetime | None = None,
) -> dict:
    """Start, upload and schedule one MP4 on the configured Facebook Page."""
    if not page_id or not page_token:
        raise RuntimeError("FACEBOOK_PAGE_ID and FACEBOOK_PAGE_TOKEN must be configured.")
    if not video_path.is_file() or video_path.stat().st_size < 300_000:
        raise ValueError("Verified Reel MP4 is missing or too small.")
    if video_path.stat().st_size > MAX_VIDEO_BYTES:
        raise ValueError("Verified Reel MP4 exceeds the 1 GiB upload limit.")
    scheduled_at = parse_publish_time(str(manifest.get("publish_at_utc") or ""), now=now)
    root = f"https://graph.facebook.com/{graph_version}/{page_id}/video_reels"

    started = _json_response(
        session.post(root, data={"upload_phase": "start", "access_token": page_token}, timeout=(20, 60)),
        "Reel upload start",
    )
    video_id = str(started.get("video_id") or "")
    upload_url = str(started.get("upload_url") or "")
    if not video_id or not upload_url:
        raise RuntimeError("Meta Reel start response did not contain video_id and upload_url.")
    parsed = urlparse(upload_url)
    if parsed.scheme != "https" or parsed.hostname not in {"rupload.facebook.com"}:
        raise RuntimeError("Meta returned an unexpected Reel upload host.")

    size = video_path.stat().st_size
    with video_path.open("rb") as stream:
        uploaded = _json_response(
            session.post(
                upload_url,
                data=stream,
                headers={
                    "Authorization": f"OAuth {page_token}",
                    "offset": "0",
                    "file_size": str(size),
                    "Content-Type": "application/octet-stream",
                },
                timeout=(30, 900),
            ),
            "Reel binary upload",
        )
    if uploaded.get("success") is False:
        raise RuntimeError("Meta did not accept the uploaded Reel binary.")

    finished = _json_response(
        session.post(
            root,
            data={
                "upload_phase": "finish",
                "video_id": video_id,
                "video_state": "SCHEDULED",
                "scheduled_publish_time": str(scheduled_at),
                "title": str(manifest["title"])[:95],
                "description": str(manifest["caption"]),
                "is_ai_generated": "true",
                "access_token": page_token,
            },
            timeout=(20, 120),
        ),
        "Reel publish scheduling",
    )
    if finished.get("success") is not True:
        raise RuntimeError("Meta did not confirm the Reel scheduling request.")
    return {
        "video_id": video_id,
        "status": "scheduled",
        "scheduled_publish_time": scheduled_at,
        "page_id": page_id,
        "release_tag": "",
    }


def process_releases(
    dry_run: bool = False,
    limit: int = 2,
    ledger_path: Path = LEDGER_PATH,
    page_id: str | None = None,
    page_token: str | None = None,
    session: requests.Session | None = None,
) -> dict:
    if limit < 1 or limit > 10:
        raise ValueError("limit must be between 1 and 10.")
    page_id = (page_id if page_id is not None else os.environ.get("FACEBOOK_PAGE_ID", "")).strip()
    page_token = (page_token if page_token is not None else os.environ.get("FACEBOOK_PAGE_TOKEN", "")).strip()
    expected = os.environ.get("FACEBOOK_EXPECTED_PAGE_ID", "").strip()
    if not dry_run and expected and page_id != expected:
        raise RuntimeError("Configured FACEBOOK_PAGE_ID does not match the expected AstroSignal Page ID.")
    if not dry_run and (not page_id or not page_token):
        raise RuntimeError("Facebook Page credentials are missing; no Reel was uploaded.")
    graph_version = os.environ.get("FACEBOOK_GRAPH_VERSION", DEFAULT_GRAPH_VERSION)
    if not re.fullmatch(r"v\d+\.\d+", graph_version):
        raise ValueError("FACEBOOK_GRAPH_VERSION must look like v27.0.")

    client = session or _session()
    ledger = load_ledger(ledger_path)
    releases = sorted(fetch_ready_releases(client), key=lambda r: str(r.get("created_at") or ""))
    handled = []
    errors = []
    for release in releases:
        tag = str(release.get("tag_name") or "")
        existing = ledger["releases"].get(tag)
        if existing and existing.get("status") in {"scheduled", "attempting", "needs_review"}:
            continue
        if len(handled) >= limit:
            break

        # Mark before the first remote write. An interrupted upload is held for
        # owner review instead of blindly creating a second Reel on the next poll.
        entry = {
            "release_tag": tag,
            "status": "attempting",
            "attempted_at": _utc_now().isoformat(),
            "reel_id": tag.removeprefix(RELEASE_PREFIX),
        }
        ledger["releases"][tag] = entry
        save_ledger(ledger, ledger_path)

        try:
            with tempfile.TemporaryDirectory(prefix="facebook-reel-publish-") as tmp:
                video_path, manifest = download_and_verify_release(client, release, Path(tmp))
                entry["reel_id"] = str(manifest["id"])
                entry["source_sha256"] = str(manifest["sha256"])
                if dry_run:
                    entry["status"] = "dry_run_verified"
                    entry["publish_at_utc"] = str(manifest["publish_at_utc"])
                    ledger["releases"][tag] = entry
                    save_ledger(ledger, ledger_path)
                    handled.append({"tag": tag, "status": "dry_run_verified"})
                    continue
                result = upload_page_reel(
                    client, video_path, manifest, page_id, page_token, graph_version=graph_version
                )
                result["release_tag"] = tag
                result["reel_id"] = str(manifest["id"])
                result["source_sha256"] = str(manifest["sha256"])
                result["confirmed_at"] = _utc_now().isoformat()
                ledger["releases"][tag] = result
                save_ledger(ledger, ledger_path)
                handled.append({"tag": tag, "status": "scheduled", "video_id": result["video_id"]})
        except Exception as exc:
            entry["status"] = "needs_review"
            entry["last_error"] = f"{type(exc).__name__}: {str(exc)[:350]}"
            entry["failed_at"] = _utc_now().isoformat()
            ledger["releases"][tag] = entry
            save_ledger(ledger, ledger_path)
            errors.append({"tag": tag, "error": entry["last_error"]})

    return {"handled": handled, "errors": errors, "ledger_path": str(ledger_path)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--limit", type=int, default=2)
    args = parser.parse_args(argv)
    result = process_releases(dry_run=args.dry_run, limit=args.limit)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 1 if result["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
