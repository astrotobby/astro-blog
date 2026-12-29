"""Publish a temporary public handoff asset for the Astro-blog social publisher.

This bridges long-form YouTube uploads in AI-GEMS to Facebook and a manual Rumble
handoff in astro-blog. Instagram is disabled for long-form videos. The release contains the exact rendered MP4 and a short
manifest; no credentials are copied between repositories.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import longform_pipeline as lp
from common import OUT, log


def brief_description(raw: str) -> str:
    text = str(raw or "").replace("\r", "\n")
    lower = text.casefold()
    markers = (
        "\nsources and further reading:", "\nsources:", "\nreferences:",
        "\ncitations:", "\nfurther reading:",
    )
    positions = [lower.find(marker) for marker in markers if lower.find(marker) >= 0]
    if positions:
        text = text[:min(positions)]
    text = re.sub(r"\[([^\]]+)\]\((?:https?://|www\.)[^)]+\)", r"\1", text, flags=re.I)
    text = re.sub(r"https?://\S+|www\.\S+", "", text, flags=re.I)
    text = re.sub(r"\s+", " ", text).strip(" \t\n-–—;:,.")
    sentences = re.split(r"(?<=[.!?])\s+", text)
    text = " ".join(sentences[:2]).strip()
    if len(text) > 280:
        text = text[:280].rsplit(" ", 1)[0].rstrip(" ,;:-") + "."
    return text


def _run(command: list[str], env: dict[str, str]) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, env=env, check=False)




SOURCE_RELEASE_PREFIX = "longform-source-"
SOURCE_CHUNK_BYTES = 1_500_000_000


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def prepare_source_assets(video_path: Path, work_dir: Path, chunk_bytes: int = SOURCE_CHUNK_BYTES) -> list[Path]:
    """Split large source MP4s into release-safe chunks without loading them into memory."""
    if chunk_bytes < 1:
        raise ValueError("chunk_bytes must be positive")
    size = video_path.stat().st_size
    if size <= chunk_bytes:
        return [video_path]

    work_dir.mkdir(parents=True, exist_ok=True)
    assets: list[Path] = []
    with video_path.open("rb") as source:
        part_number = 1
        while True:
            remaining = chunk_bytes
            part = work_dir / f"video_16x9.mp4.part{part_number:04d}"
            written = 0
            with part.open("wb") as target:
                while remaining:
                    block = source.read(min(1024 * 1024, remaining))
                    if not block:
                        break
                    target.write(block)
                    written += len(block)
                    remaining -= len(block)
            if written == 0:
                part.unlink(missing_ok=True)
                break
            assets.append(part)
            part_number += 1
            if remaining:
                break

    if sum(item.stat().st_size for item in assets) != size:
        raise RuntimeError("Source media chunking did not preserve every input byte")
    return assets


def build_source_manifest(job_id: str, channel: str, job: dict, video_path: Path, assets: list[Path]) -> dict:
    """Bind the source bytes to their YouTube video, channel, and long-form job."""
    package = job.get("package") or {}
    return {
        "schema_version": 1,
        "job_id": job_id,
        "channel": channel,
        "channel_title": lp.CHANNELS[channel]["title"],
        "video_id": str(job["video_id"]),
        "youtube_url": str(job.get("url") or f"https://youtu.be/{job['video_id']}"),
        "title": str(package.get("title") or job.get("title") or "")[:95],
        "created_at": str(job.get("published_verified_at") or job.get("scheduled_at") or job.get("updated_at") or ""),
        "source_file": "video_16x9.mp4",
        "source_size_bytes": video_path.stat().st_size,
        "source_sha256": sha256_file(video_path),
        "asset_files": [asset.name for asset in assets],
        "asset_sizes_bytes": [asset.stat().st_size for asset in assets],
    }


def create_permanent_source_release(repo: str, job_id: str, video_path: Path, job: dict, channel: str, env: dict) -> dict:
    """Publish canonical rendered source bytes independently of expiring Actions artifacts."""
    if video_path.stat().st_size < 100_000:
        raise RuntimeError("Rendered source MP4 is unexpectedly small")

    tag = f"{SOURCE_RELEASE_PREFIX}{job_id}"
    with tempfile.TemporaryDirectory(prefix="longform-source-release-") as work:
        work_dir = Path(work)
        assets = prepare_source_assets(video_path, work_dir)
        manifest = build_source_manifest(job_id, channel, job, video_path, assets)
        manifest_path = work_dir / "source_manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

        existing = _run(["gh", "release", "view", tag, "--repo", repo, "--json", "assets"], env)
        if existing.returncode != 0:
            created = _run([
                "gh", "release", "create", tag, "--repo", repo,
                "--title", f"Long-form source media: {job_id}",
                "--notes", "Canonical original render for automated short-form derivatives. Retained until explicitly removed.",
            ], env)
            if created.returncode != 0:
                # Another worker may have created this idempotent tag concurrently.
                existing = _run(["gh", "release", "view", tag, "--repo", repo, "--json", "assets"], env)
                if existing.returncode != 0:
                    raise RuntimeError("Permanent source release could not be created: " + (created.stderr or created.stdout)[-500:])

        upload_paths = [*assets, manifest_path]
        uploaded = _run([
            "gh", "release", "upload", tag, *[str(path) for path in upload_paths],
            "--repo", repo, "--clobber",
        ], env)
        if uploaded.returncode != 0:
            raise RuntimeError("Permanent source release upload failed: " + (uploaded.stderr or uploaded.stdout)[-500:])

        verified = _run(["gh", "release", "view", tag, "--repo", repo, "--json", "assets"], env)
        if verified.returncode != 0:
            raise RuntimeError("Could not verify permanent source release assets: " + (verified.stderr or verified.stdout)[-500:])
        try:
            release_assets = json.loads(verified.stdout).get("assets") or []
        except (TypeError, ValueError) as exc:
            raise RuntimeError("GitHub returned invalid source release asset metadata") from exc
        actual = {str(item.get("name")): int(item.get("size") or -1) for item in release_assets}
        expected = {path.name: path.stat().st_size for path in upload_paths}
        mismatch = {
            name: {"expected": size, "actual": actual.get(name)}
            for name, size in expected.items()
            if actual.get(name) != size
        }
        if mismatch:
            raise RuntimeError(f"Permanent source release asset verification failed: {mismatch}")

    log(f"Permanent source media release ready: {tag} ({video_path.stat().st_size} bytes; sha256={manifest['source_sha256']})")
    return {"tag": tag, "manifest": manifest}


def main() -> int:
    channel = os.environ.get("CHANNEL", "")
    slot = os.environ.get("SLOT", "")
    target_date = os.environ.get("TARGET_DATE") or None
    if channel not in lp.CHANNELS or not slot:
        raise SystemExit("Missing or invalid CHANNEL/SLOT inputs")

    ledger = lp.load_ledger()
    jobs = ledger.get("jobs") or {}
    job_id = str(ledger.get("_active_job_id") or "")
    job = jobs.get(job_id) if job_id else None
    if not job:
        # After a long render the scheduled clock time may already have passed.
        # Resolve the completed slot without requiring a still-future publish time.
        target = lp.publish_time(channel, slot, target_date, allow_past=True)
        job_id = lp.make_job_id(channel, slot, target)
        job = jobs.get(job_id)
    else:
        target = lp.publish_time(channel, slot, target_date, allow_past=True)
    if not job or job.get("status") not in ("scheduled", "published") or not job.get("video_id"):
        log(f"Social handoff skipped: long-form job {job_id} is not a verified YouTube upload")
        return 0

    tag = f"social-handoff-{job_id}"
    repo = os.environ.get("GITHUB_REPOSITORY", "astrotobby/AI-GEMS")
    env = dict(os.environ)
    env["GH_TOKEN"] = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN", "")
    if not env["GH_TOKEN"]:
        raise SystemExit("GitHub token missing; cannot create social handoff release")

    existing = _run(["gh", "release", "view", tag, "--repo", repo, "--json", "tagName,assets"], env)
    video_path = Path(OUT) / "video_16x9.mp4"
    temporary_dir = None

    if not video_path.exists() or video_path.stat().st_size < 100_000:
        # When re-running a completed slot, restore its original artifact rather than
        # rendering or uploading another YouTube video.
        run_id = str(job.get("workflow_run_id") or "")
        artifact_name = str(job.get("artifact_name") or "")
        if run_id and artifact_name:
            temporary_dir = tempfile.TemporaryDirectory()
            download = _run([
                "gh", "run", "download", run_id, "--repo", repo,
                "--name", artifact_name, "--dir", temporary_dir.name,
            ], env)
            if download.returncode == 0:
                found = list(Path(temporary_dir.name).rglob("video_16x9.mp4"))
                if found:
                    video_path = found[0]
        if (not video_path.exists() or video_path.stat().st_size < 100_000) and existing.returncode == 0:
            # Older jobs may have a social-handoff release but no permanent source release.
            # Restore that already-published original once to migrate it into durable storage.
            if temporary_dir is None:
                temporary_dir = tempfile.TemporaryDirectory()
            social_dir = Path(temporary_dir.name) / "social-handoff"
            social_dir.mkdir(parents=True, exist_ok=True)
            restored = _run([
                "gh", "release", "download", tag, "--repo", repo,
                "--pattern", "video_16x9.mp4", "--dir", str(social_dir),
            ], env)
            if restored.returncode == 0:
                found = list(social_dir.rglob("video_16x9.mp4"))
                if found:
                    video_path = found[0]
        if not video_path.exists() or video_path.stat().st_size < 100_000:
            if existing.returncode == 0:
                log(f"Social handoff already exists for {job_id}; original source could not be restored for durable migration")
                if temporary_dir:
                    temporary_dir.cleanup()
                return 0
            log(f"Social handoff skipped: original render file is unavailable for {job_id}")
            if temporary_dir:
                temporary_dir.cleanup()
            return 0

    # Preserve the exact original render under a durable per-job release.
    source_release = create_permanent_source_release(repo, job_id, video_path, job, channel, env)

    package = job.get("package") or {}
    manifest = {
        "job_id": job_id,
        "channel": channel,
        "channel_title": lp.CHANNELS[channel]["title"],
        "title": str(package.get("title") or job.get("title") or "")[:95],
        "description": brief_description(package.get("description", "")),
        "tags": list(package.get("tags") or [])[:15],
        "video_id": str(job["video_id"]),
        "youtube_url": str(job.get("url") or f"https://youtu.be/{job['video_id']}"),
        "publish_at": str(job.get("publish_at") or target.isoformat()),
        "workflow_run_id": str(job.get("workflow_run_id") or os.environ.get("GITHUB_RUN_ID", "")),
        "created_at": str(job.get("scheduled_at") or job.get("updated_at") or ""),
    }

    with tempfile.TemporaryDirectory() as work:
        manifest_path = Path(work) / "manifest.json"
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        if existing.returncode == 0:
            command = [
                "gh", "release", "upload", tag, str(video_path), str(manifest_path),
                "--repo", repo, "--clobber",
            ]
        else:
            command = [
                "gh", "release", "create", tag, str(video_path), str(manifest_path),
                "--repo", repo, "--title", tag,
                "--notes", "Temporary handoff for the connected Astro-blog social publisher. Retained for up to 90 days.",
            ]
        result = _run(command, env)
        if result.returncode:
            raise SystemExit("Social handoff release failed: " + (result.stderr or result.stdout)[-600:])
    log(f"Social handoff release ready: {tag} ({video_path.stat().st_size} bytes)")
    if temporary_dir:
        temporary_dir.cleanup()
    print(json.dumps({"result": "SOCIAL_HANDOFF_READY", "job_id": job_id, "tag": tag,
                      "source_release_tag": source_release["tag"],
                      "source_sha256": source_release["manifest"]["source_sha256"],
                      "video_id": manifest["video_id"], "publish_at": manifest["publish_at"]}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
