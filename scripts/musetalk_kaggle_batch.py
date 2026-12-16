#!/usr/bin/env python3
"""Run MuseTalk 1.5 on Kaggle's free GPU for a private batch of presenter clips.

The input videos and narration are uploaded only to a private Kaggle Dataset.
The notebook is private, uses a free NvidiaTeslaT4 request, and loads MuseTalk
once for up to four presenter/audio pairs. No paid fallback is permitted.
"""
from __future__ import annotations

import atexit
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction
import time
import uuid
from pathlib import Path

import requests
from typing import Any

from musetalk_output_relay import OutputRelay

ROOT = Path(__file__).resolve().parents[1]
NOTEBOOK = ROOT / "notebooks" / "musetalk_free_kaggle_test.ipynb"
MAX_TASKS = 4
KAGGLE_TIMEOUT = 120 * 60
STATUS_INTERVAL = 60
OUTPUT_COOLDOWN = 90
# Kaggle's free GPU queue is not FIFO-fast: the last successful preview was
# QUEUED for ~60 minutes before it started RUNNING. Treat a queued kernel as
# waiting (not failed) for long enough to cover that normal queue, then fail
# over to the next account. A hard failure (auth, quota, CPU-only mount) still
# fails over immediately.
QUEUED_STALL_TIMEOUT = 75 * 60
# Kaggle only allows a small number of batch GPU sessions per account. Failed
# or abandoned runs leave private kernels behind, so a later run can be
# accepted but never allocated a GPU. Clear only this pipeline's old private
# kernels that are still QUEUED or already failed before submitting a new one.
STALE_KERNEL_PREFIXES = ("musetalk-batch-", "musetalk-preview-")
# Kaggle lists newest first, so checking a bounded number of recent kernels is
# enough to find abandoned QUEUED/ERROR sessions without spending minutes on
# status calls for old COMPLETE runs. The scan also has a wall-clock budget so
# a slow Kaggle API cannot consume the failover window.
STALE_KERNEL_SCAN_LIMIT = 8
STALE_KERNEL_SCAN_BUDGET = 120
STALE_KERNEL_STATUS_DELAY = 1.0
MUSE_TALK_INPUT_FPS = 25

# Kaggle credential slots are paired by index: token 1 with username 1, etc.
# The secrets remain in the Actions environment and are never written to disk.
KAGGLE_TOKEN_ENV_NAMES = tuple(
    "KAGGLE_API_TOKEN" if slot == 1 else f"KAGGLE_API_TOKEN_{slot}"
    for slot in range(1, 13)
)
KAGGLE_USERNAME_ENV_NAMES = tuple(
    "KAGGLE_USERNAME" if slot == 1 else f"KAGGLE_USERNAME_{slot}"
    for slot in range(1, 13)
)
_REDACTION_TOKENS: tuple[str, ...] = ()


def _credential_profiles() -> list[dict[str, Any]]:
    """Return configured token/username pairs without exposing token values."""
    profiles: list[dict[str, Any]] = []
    seen_tokens: set[str] = set()
    for slot, (token_name, username_name) in enumerate(
        zip(KAGGLE_TOKEN_ENV_NAMES, KAGGLE_USERNAME_ENV_NAMES), start=1
    ):
        token = os.environ.get(token_name, "").strip()
        username = os.environ.get(username_name, "").strip()
        if not token or token in seen_tokens:
            continue
        # Numbered credentials must have their matching account name. For the
        # primary token only, preserve the existing Kaggle CLI config lookup.
        if slot > 1 and not username:
            continue
        profiles.append({"slot": slot, "token": token, "username": username})
        seen_tokens.add(token)
    return profiles


def _ordered_credential_profiles(
    profiles: list[dict[str, Any]],
    run_number: str | int | None = None,
    preferred_username: str | None = None,
) -> list[dict[str, Any]]:
    """Prefer a known GPU-eligible account, then retain the fixed failover order.

    The preferred account is configured by KAGGLE_PREFERRED_USERNAME. All other
    profiles keep the existing order: slots 2 through 12, then slot 1. The run
    number is accepted for backwards compatibility but does not change priority.
    """
    del run_number
    preferred = (
        preferred_username
        if preferred_username is not None
        else os.environ.get("KAGGLE_PREFERRED_USERNAME", "")
    )
    preferred = str(preferred or "").strip().casefold()
    priority = {slot: index for index, slot in enumerate([*range(2, 13), 1])}
    return sorted(
        profiles,
        key=lambda profile: (
            0 if preferred and str(profile.get("username") or "").strip().casefold() == preferred else 1,
            priority.get(int(profile.get("slot", 999)), 999),
        ),
    )


def _redact_kaggle_secrets(value: str) -> str:
    """Ensure a CLI/API error can never echo any configured Kaggle token."""
    redacted = str(value)
    tokens = set(_REDACTION_TOKENS)
    tokens.update(
        os.environ.get(name, "").strip()
        for name in KAGGLE_TOKEN_ENV_NAMES
        if os.environ.get(name, "").strip()
    )
    for token in tokens:
        redacted = redacted.replace(token, "[REDACTED]")
    return redacted


def _is_credential_or_capacity_failure(exc: Exception) -> bool:
    """Only retry another account for auth, rate-limit, quota, or transport faults."""
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired, requests.Timeout,
                        requests.ConnectionError)):
        return True
    message = str(exc)
    return bool(re.search(
        r"\\b(?:401|403|429|500|502|503|504)\\b|unauthori[sz]ed|forbidden|"
        r"authentication required to call the kaggle api|authentication required|invalid or expired access token|"
        r"permission.{0,50}denied|rate.?limit|too many requests|quota|"
        r"maximum batch gpu session count|maximum.{0,50}batch gpu sessions?|batch gpu sessions?|"
        r"gpu.{0,30}(?:limit|quota|capacity|unavailable)|"
        r"capacity.{0,30}(?:unavailable|exhausted)|service unavailable|"
        r"phone.{0,30}verif(?:ication|y)|verif(?:y|ication).{0,30}phone|"
        r"temporarily unavailable|connection reset|connection aborted|timed? out|timeout|"
        r"could not read its authenticated account configuration|did not expose the account username|"
        r"KAGGLE_API_TOKEN.{0,40}missing|missing.{0,40}KAGGLE_API_TOKEN",
        message,
        re.I,
    ))


def _is_dataset_create_auth_failure(exc: Exception) -> bool:
    """Identify an auth rejection before any remote dataset was created.

    Kaggle supports modern personal access tokens (KAGGLE_API_TOKEN) and legacy
    username/key pairs (KAGGLE_USERNAME + KAGGLE_KEY). Older stored API keys
    must not be sent only as access tokens. Limit this fallback to the first
    dataset-create request, before any remote dataset or kernel can exist.
    """
    message = str(exc)
    return bool(
        re.search(r"\bkaggle datasets create\b", message, re.I)
        and re.search(
            r"\b401\b|unauthori[sz]ed|authentication required|"
            r"invalid or expired access token",
            message,
            re.I,
        )
    )

def _run(
    args: list[str],
    *,
    cwd: Path | None = None,
    timeout: int = 300,
    check: bool = True,
) -> subprocess.CompletedProcess[str]:
    command = ["kaggle", *args]
    print("$ " + " ".join(command), flush=True)
    result = subprocess.run(
        command,
        cwd=str(cwd) if cwd else None,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if result.stdout:
        print(_redact_kaggle_secrets(result.stdout[-6000:]), flush=True)
    if result.returncode and result.stderr:
        print(_redact_kaggle_secrets(result.stderr[-6000:]), file=sys.stderr, flush=True)
    if check and result.returncode:
        raw_detail = (result.stderr or result.stdout or "").strip()
        detail = _redact_kaggle_secrets(raw_detail)
        # Keep the retry classifier's signal even when Kaggle's long login
        # instructions push the actual authentication error out of the tail
        # retained for diagnostics. Without this stable prefix, a real auth
        # failure was incorrectly treated as a non-retryable render failure
        # and the remaining configured Kaggle accounts were never attempted.
        auth_hint = ""
        if re.search(
            r"authentication required to call the kaggle api|authentication required",
            raw_detail,
            re.I,
        ):
            auth_hint = "Authentication required to call the Kaggle API. "
        raise RuntimeError(
            f"Kaggle command failed (exit {result.returncode}): "
            + " ".join(command[:3])
            + (f" — {auth_hint}{detail[-1100:]}" if detail else "")
        )
    return result


def _validate_kernel_title_slug(kernel_id: str, title: str) -> str:
    """Require the notebook title to resolve to the exact slug used by the API.

    Kaggle derives the /code/<slug> URL from the title. A descriptive title
    that differs from kernel-metadata.json's id can be accepted by kernels.push
    while subsequent status/output calls against the id slug receive 403.
    """
    parts = kernel_id.strip("/").split("/")
    if len(parts) != 2 or not all(parts):
        raise ValueError("Kaggle kernel id must be owner/kernel-slug.")
    expected_slug = parts[1]
    derived_slug = re.sub(r"[^a-z0-9]+", "-", title.strip().lower()).strip("-")
    if not derived_slug or derived_slug != expected_slug:
        raise ValueError(
            "Kaggle notebook title does not resolve to the kernel id slug: "
            f"{derived_slug!r} != {expected_slug!r}. Use the exact slug as the title."
        )
    return derived_slug


def _cleanup_stale_kernels(owner: str) -> None:
    """Delete this pipeline's abandoned private kernels before a new submission.

    Failed and timed-out runs leave kernels behind. Kaggle caps each account at
    a small number of batch GPU sessions, so a stale QUEUED kernel can keep a
    new submission from ever receiving a GPU (it is accepted, then sits in
    QUEUED forever or starts on CPU). Only private kernels created by this
    pipeline (musetalk-batch-* / musetalk-preview-*) are removed.
    """
    try:
        result = _run(
            ["kernels", "list", "--mine", "--page-size", "100", "--csv"],
            timeout=120,
            check=False,
        )
    except Exception as exc:
        print(f"Stale Kaggle kernel scan unavailable: {exc}", flush=True)
        return
    if result.returncode:
        return
    candidates = []
    for row in csv.reader(io.StringIO(result.stdout)):
        if not row:
            continue
        ref = row[0].strip()
        if not ref.startswith(f"{owner}/"):
            continue
        if not ref.rsplit("/", 1)[-1].startswith(STALE_KERNEL_PREFIXES):
            continue
        candidates.append(ref)
        if len(candidates) >= STALE_KERNEL_SCAN_LIMIT:
            break

    deleted = 0
    scan_started = time.monotonic()
    for ref in candidates:
        if time.monotonic() - scan_started > STALE_KERNEL_SCAN_BUDGET:
            print(
                "Stale Kaggle kernel scan reached its time budget; "
                "continuing with the new submission.",
                flush=True,
            )
            break
        try:
            status = _run(["kernels", "status", ref], timeout=60, check=False)
        except subprocess.TimeoutExpired:
            print(f"Kaggle status check timed out for {ref}; skipping.", flush=True)
            continue
        state = (status.stdout or "") + "\n" + (status.stderr or "")
        if not re.search(r"\bqueued\b|\berror\b|\bfailed\b|\bcancelled\b", state, re.I):
            continue
        try:
            deleted_result = _run(
                ["kernels", "delete", "-y", ref],
                timeout=60,
                check=False,
            )
        except subprocess.TimeoutExpired:
            print(f"Kaggle delete timed out for {ref}; skipping.", flush=True)
            continue
        if deleted_result.returncode == 0:
            deleted += 1
        time.sleep(STALE_KERNEL_STATUS_DELAY)
    if deleted:
        print(
            f"Deleted {deleted} stale private MuseTalk Kaggle kernel(s) "
            "to free batch GPU session slots.",
            flush=True,
        )


def _push_kernel(kernel_dir: Path, kernel_id: str) -> None:
    """Submit a Kaggle batch and require an explicit success acknowledgement.

    Kaggle CLI 2.2.x can print a push error for the two-session GPU limit while
    still exiting with status 0. Treat the message, not the process exit code,
    as authoritative so we never query status or output for a rejected slug.
    """
    result = _run(
        [
            "kernels", "push", "-p", str(kernel_dir),
            "--accelerator", "NvidiaTeslaT4",
        ],
        timeout=900,
        check=False,
    )
    response = (result.stdout or "") + "\n" + (result.stderr or "")

    if re.search(
        r"maximum\s+batch\s+gpu\s+session\s+count\s+of\s+\d+\s+reached",
        response,
        re.I,
    ):
        raise RuntimeError(
            "Kaggle rejected this MuseTalk submission because the account already "
            "has the maximum of two batch GPU sessions active. Kaggle CLI may exit "
            "with code 0 for this rejection, so this notebook was NOT submitted and "
            "its status/output must not be polled. Stop or wait for one existing "
            "batch GPU session in Kaggle's Active Events/session manager, then start "
            "a fresh workflow run. Each run uses a new private kernel slug."
        )

    if result.returncode:
        raise RuntimeError(
            "Kaggle MuseTalk kernel push failed: " + response.strip()[-1200:]
        )

    if not re.search(r"kernel\s+version\s+\d+\s+successfully\s+pushed", response, re.I):
        raise RuntimeError(
            "Kaggle CLI returned without confirming that the MuseTalk notebook "
            "was pushed successfully. Refusing to query this kernel's session or "
            "download outputs because submission is unconfirmed. Response: "
            + response.strip()[-1200:]
        )

    print(
        f"Kaggle accepted the MuseTalk batch submission: {kernel_id}",
        flush=True,
    )

def _username() -> str:
    configured = os.environ.get("KAGGLE_USERNAME", "").strip()
    if configured:
        username = configured.lower()
    else:
        # Do not route config-view output through the normal command logger:
        # some Kaggle CLI versions display credential fields in this response.
        result = subprocess.run(
            ["kaggle", "config", "view"],
            env=os.environ.copy(),
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode:
            detail = _redact_kaggle_secrets((result.stderr or result.stdout or "").strip())
            raise RuntimeError(
                "Kaggle CLI could not read its authenticated account configuration."
                + (f" {detail[-800:]}" if detail else "")
            )
        match = re.search(
            r"(?im)^\s*-?\s*username\s*:\s*([^\s]+)",
            result.stdout,
        )
        if not match:
            raise RuntimeError(
                "Kaggle authenticated, but the CLI did not expose the account username. "
                "Set KAGGLE_USERNAME as a GitHub Actions variable for the Kaggle account."
            )
        username = match.group(1).strip("\"'").lower()
    if not re.fullmatch(r"[a-z0-9_-]+", username):
        raise RuntimeError("Kaggle returned an invalid account username.")
    return username


def _probe(path: Path) -> dict[str, Any]:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_streams", "-show_format",
            "-of", "json", str(path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if result.returncode:
        raise RuntimeError(f"ffprobe could not read MuseTalk output {path.name}.")
    data = json.loads(result.stdout)
    streams = data.get("streams", [])
    types = {stream.get("codec_type") for stream in streams}
    duration = float((data.get("format") or {}).get("duration") or 0)
    if not {"audio", "video"}.issubset(types):
        raise RuntimeError(
            f"MuseTalk output {path.name} must contain audio and video; got {sorted(types)}."
        )
    if duration < 1.0 or path.stat().st_size < 100_000:
        raise RuntimeError(
            f"MuseTalk output {path.name} is incomplete ({duration:.2f}s, {path.stat().st_size} bytes)."
        )
    video = next(stream for stream in streams if stream.get("codec_type") == "video")
    rate_text = video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1"
    try:
        frame_rate = Fraction(rate_text)
    except (ValueError, ZeroDivisionError):
        frame_rate = Fraction(0, 1)
    expected_rate = Fraction(MUSE_TALK_INPUT_FPS, 1)
    if frame_rate != expected_rate:
        raise RuntimeError(
            f"MuseTalk output {path.name} must preserve the preview cadence "
            f"of {MUSE_TALK_INPUT_FPS} fps; got {rate_text}."
        )
    return {
        "bytes": path.stat().st_size,
        "duration_seconds": duration,
        "resolution": f"{video.get('width')}x{video.get('height')}",
        "fps": float(frame_rate),
        "streams": sorted(types),
    }


def _wait_for_dataset(dataset_id: str, expected_names: set[str]) -> None:
    """Wait for Kaggle private dataset indexing after create and upload.

    Kaggle can report a dataset as still being created while its files endpoint
    temporarily responds with 403/404. Since create and the file uploads already
    succeeded, retry these visibility responses with a bounded wait. Preserve any
    final response to make persistent permission failures diagnosable.
    """
    last_response = ""
    for attempt in range(1, 31):
        result = _run(
            ["datasets", "files", dataset_id, "--page-size", "100"],
            timeout=90,
            check=False,
        )
        visible = (result.stdout or "") + "\n" + (result.stderr or "")
        last_response = visible.strip()[-1000:]
        if result.returncode == 0 and all(name in visible for name in expected_names):
            print(f"Private Kaggle input dataset is ready: {dataset_id}", flush=True)
            return
        transient_visibility = bool(re.search(
            r"429|too many requests|rate.?limit|403|forbidden|"
            r"you do not have access|you don't have access|404|not found|"
            r"still being created|being created",
            visible,
            re.I,
        ))
        if result.returncode and not transient_visibility:
            raise RuntimeError(
                "Kaggle could not list the private input dataset. "
                f"Response: {last_response[:500]}"
            )
        print(
            f"Private Kaggle dataset is not fully visible yet ({attempt}/30); retrying shortly.",
            flush=True,
        )
        time.sleep(10)
    raise TimeoutError(
        "Kaggle did not make all private input files visible within five minutes. "
        f"Last response: {last_response[:700]}"
    )


def _wait_for_kernel(kernel_id: str, *, relay_available: bool = False) -> bool:
    max_polls = max(1, KAGGLE_TIMEOUT // STATUS_INTERVAL)
    queued_since: float | None = None
    for attempt in range(1, max_polls + 1):
        result = _run(["kernels", "status", kernel_id], timeout=90, check=False)
        status = (result.stdout + "\n" + result.stderr).strip()
        if result.returncode:
            if re.search(r"429|too many requests|rate.?limit", status, re.I):
                if relay_available:
                    # The run-scoped relay receives each MP4 directly from the private
                    # Kaggle notebook. Do not spend the two-hour GPU window polling a
                    # throttled status endpoint; the caller will wait for the exact
                    # expected files on the authenticated relay, then use the CLI as
                    # a bounded fallback if the relay does not receive them.
                    print(
                        "Kaggle status API is rate-limited; switching to the "
                        "run-scoped private output relay for completion.",
                        flush=True,
                    )
                    return False
                print(f"Kaggle status is rate-limited; pausing {STATUS_INTERVAL}s.", flush=True)
                time.sleep(STATUS_INTERVAL)
                continue
            if re.search(
                r"kernels[.]get|permission.{0,40}(?:denied|forbidden)|"
                r"(?:403|forbidden).{0,40}kernels|"
                r"GetKernelSessionStatus|\b404\b|\bnot found\b",
                status,
                re.I,
            ):
                if relay_available:
                    print(
                        "Kaggle accepted the private MuseTalk kernel push, but its private "
                        "session-status endpoint is unavailable (permission or 404). "
                        "Using the run-scoped, "
                        "bearer-protected output relay as the completion signal.",
                        flush=True,
                    )
                else:
                    print(
                        "Kaggle accepted the private MuseTalk kernel push, but its private "
                        "session-status endpoint is unavailable (permission or 404). "
                        "Polling the exact private "
                        "notebook session outputs through Kaggle MCP instead; this path "
                        "does not call kernels.get.",
                        flush=True,
                    )
                return False
            raise RuntimeError(f"Kaggle kernel status request failed: {status[:800]}")
        print(f"MuseTalk GPU kernel status ({attempt}/{max_polls}): {status}", flush=True)
        if re.search(r"\bcomplete\b", status, re.I):
            print(f"MuseTalk kernel completed: https://www.kaggle.com/code/{kernel_id}", flush=True)
            return True
        if re.search(r"\b(error|failed|cancelled)\b", status, re.I):
            logs = _run(["kernels", "logs", kernel_id], timeout=120, check=False)
            raise RuntimeError(
                "MuseTalk Kaggle kernel failed. Recent logs:\n"
                + (logs.stdout + "\n" + logs.stderr)[-12000:]
            )
        queued = bool(re.search(r"\bqueued\b", status, re.I))
        running = bool(re.search(r"\brunning\b|\bpending\b", status, re.I))
        if queued and not running:
            if queued_since is None:
                queued_since = time.monotonic()
            elif time.monotonic() - queued_since > QUEUED_STALL_TIMEOUT:
                raise TimeoutError(
                    f"MuseTalk GPU kernel stayed queued for "
                    f"{QUEUED_STALL_TIMEOUT // 60} minutes without starting. "
                    "The selected Kaggle account likely has no GPU eligibility "
                    "or free capacity; failing over to the next account."
                )
        else:
            queued_since = None
        time.sleep(STATUS_INTERVAL)
    raise TimeoutError(
        f"MuseTalk GPU kernel did not complete within {KAGGLE_TIMEOUT // 60} minutes. "
        "No paid GPU or unsynchronized fallback was attempted."
    )


def _wait_for_session_outputs(
    kernel_id: str,
    filenames: set[str],
    destination: Path,
    *,
    timeout: int = KAGGLE_TIMEOUT,
) -> None:
    """Poll MuseTalk outputs, falling back from unavailable MCP to Kaggle CLI.

    Kaggle can accept a private notebook push while its MCP HTTP endpoint is
    unavailable to a runner. A transport-level 404 is not a missing output
    file: switch to the official `kaggle kernels output` command and keep
    polling until the exact expected MP4s arrive or the bounded job timeout
    expires. Every downloaded file must pass ffprobe before it is accepted.
    """
    from kaggle_mcp_download_output import download_output

    destination.mkdir(parents=True, exist_ok=True)
    missing = set(filenames)
    deadline = time.monotonic() + timeout
    attempt = 0
    use_cli = False

    while missing and time.monotonic() < deadline:
        attempt += 1

        if not use_cli:
            for filename in sorted(tuple(missing)):
                target = destination / filename
                try:
                    download_output(kernel_id, filename, target, session_only=True)
                    _probe(target)
                    missing.discard(filename)
                    print(
                        f"Kaggle session output received and validated: {filename}",
                        flush=True,
                    )
                except FileNotFoundError:
                    target.unlink(missing_ok=True)
                except requests.HTTPError as exc:
                    response = getattr(exc, "response", None)
                    status_code = getattr(response, "status_code", None)
                    if status_code == 404 or (isinstance(status_code, int) and status_code >= 500):
                        use_cli = True
                        target.unlink(missing_ok=True)
                        print(
                            f"Kaggle MCP returned HTTP {status_code}; switching to the "
                            "official Kaggle CLI output downloader.",
                            file=sys.stderr,
                            flush=True,
                        )
                        break
                    raise RuntimeError(
                        "Kaggle MCP output access was rejected with "
                        f"HTTP {status_code or 'an HTTP error'} for {filename}."
                    ) from exc
                except requests.RequestException as exc:
                    use_cli = True
                    target.unlink(missing_ok=True)
                    print(
                        "Kaggle MCP transport is unavailable; switching to the "
                        f"official Kaggle CLI output downloader ({type(exc).__name__}).",
                        file=sys.stderr,
                        flush=True,
                    )
                    break
                except RuntimeError as exc:
                    if re.search(r"429|too many requests|rate.?limit", str(exc), re.I):
                        print(
                            "Kaggle MCP output listing is rate-limited; "
                            f"retrying after {STATUS_INTERVAL}s.",
                            flush=True,
                        )
                        continue
                    if re.search(r"HTTP 404|not found.*mcp|mcp.*not found", str(exc), re.I):
                        use_cli = True
                        target.unlink(missing_ok=True)
                        print(
                            "Kaggle MCP endpoint is unavailable; switching to the "
                            "official Kaggle CLI output downloader.",
                            file=sys.stderr,
                            flush=True,
                        )
                        break
                    raise RuntimeError(
                        "Kaggle could not retrieve the private MuseTalk session output "
                        f"{filename}: {str(exc)[:700]}"
                    ) from exc

        if missing and use_cli:
            result = _run(
                [
                    "kernels", "output", kernel_id,
                    "--path", str(destination),
                    "--file-pattern", r".*musetalk_preview_[0-9]+\.mp4$",
                    "--page-size", "200",
                ],
                timeout=300,
                check=False,
            )
            message = (result.stdout or "") + "\n" + (result.stderr or "")
            if result.returncode and re.search(
                r"permission.{0,50}(?:denied|forbidden)|"
                r"(?:403|forbidden).{0,80}kernels|get.{0,30}denied",
                message,
                re.I,
            ):
                raise RuntimeError(
                    "Kaggle accepted the MuseTalk notebook, but this API token cannot "
                    "read notebook outputs. Regenerate the Kaggle token with notebook "
                    "read access (kernels.get) and update KAGGLE_API_TOKEN in the "
                    "AI-GEMS GitHub Actions secrets. Do not paste the token into chat. "
                    f"Private notebook: https://www.kaggle.com/code/{kernel_id}"
                )
            if result.returncode and not re.search(
                r"429|too many requests|rate.?limit|404|not found|"
                r"no output|not available|still running",
                message,
                re.I,
            ):
                raise RuntimeError(
                    "The official Kaggle CLI could not retrieve MuseTalk outputs: "
                    f"{message[-1200:]}"
                )

            for filename in sorted(tuple(missing)):
                matches = [
                    candidate
                    for candidate in destination.rglob(filename)
                    if candidate.is_file() and candidate.stat().st_size >= 100_000
                ]
                if len(matches) > 1:
                    raise RuntimeError(
                        f"Expected one Kaggle output named {filename}, found {len(matches)}. "
                        "Refusing to choose an ambiguous video."
                    )
                if not matches:
                    continue
                target = destination / filename
                if matches[0].resolve() != target.resolve():
                    shutil.copy2(matches[0], target)
                _probe(target)
                missing.discard(filename)
                print(
                    f"Kaggle CLI output received and validated: {filename}",
                    flush=True,
                )

        if missing:
            print(
                f"Waiting for private Kaggle MuseTalk output ({attempt}): "
                f"{len(missing)} file(s) still pending via "
                f"{'Kaggle CLI' if use_cli else 'MCP session output'}.",
                flush=True,
            )
            time.sleep(STATUS_INTERVAL)

    if missing:
        raise TimeoutError(
            f"Kaggle did not expose the MuseTalk output file(s) within "
            f"{timeout // 60} minutes: {', '.join(sorted(missing))}. "
            f"Private notebook: https://www.kaggle.com/code/{kernel_id}"
        )


def _download_outputs(kernel_id: str, filenames: set[str], destination: Path) -> None:
    """Fetch only the result files that the private relay did not already return."""
    destination.mkdir(parents=True, exist_ok=True)
    missing = set()
    for filename in filenames:
        local = destination / filename
        if local.is_file():
            try:
                _probe(local)
                continue
            except Exception:
                local.unlink(missing_ok=True)
        missing.add(filename)
    if not missing:
        return

    # The direct per-file MCP route first tries Kaggle's session-output listing,
    # avoiding the older kernels.get metadata permission that failed on preview #53.
    # If that route is denied/unavailable, use the official CLI after a cooldown.
    try:
        from kaggle_mcp_download_output import download_output
    except ImportError as exc:
        print(f"Kaggle MCP downloader helper unavailable: {exc}", file=sys.stderr)
        download_output = None

    if download_output is not None:
        for filename in sorted(tuple(missing)):
            target = destination / filename
            try:
                download_output(kernel_id, filename, target)
                _probe(target)
                missing.discard(filename)
            except Exception as exc:  # noqa - CLI remains a supported fallback
                print(
                    f"Direct Kaggle MCP download unavailable for {filename}: "
                    f"{str(exc)[:300]}; will try the official CLI.",
                    file=sys.stderr,
                    flush=True,
                )
                target.unlink(missing_ok=True)

    if missing:
        # One targeted batch request after a cooldown is less likely to hit
        # Kaggle's session-output rate limit than polling/listing repeatedly.
        for attempt, delay in ((1, OUTPUT_COOLDOWN), (2, 240)):
            print(
                f"Waiting {delay}s before Kaggle CLI output retrieval "
                f"(attempt {attempt}/2).",
                flush=True,
            )
            time.sleep(delay)
            result = _run(
                [
                    "kernels", "output", kernel_id,
                    "--path", str(destination),
                    "--file-pattern", r".*musetalk_preview_[0-9]+\.mp4$",
                    "--page-size", "200",
                ],
                timeout=300,
                check=False,
            )
            message = (result.stdout or "") + "\n" + (result.stderr or "")
            if result.returncode == 0:
                break
            if not re.search(r"429|too many requests|rate.?limit", message, re.I):
                raise RuntimeError(
                    "MuseTalk inference completed, but Kaggle did not return the "
                    f"requested MP4 files. Recent response: {message[-1200:]}"
                )
            if attempt == 2:
                raise RuntimeError(
                    "MuseTalk GPU inference completed, but Kaggle rate-limited the "
                    "output download. The private notebook is preserved at "
                    f"https://www.kaggle.com/code/{kernel_id}."
                )

        for filename in sorted(missing):
            matches = [
                output_path for output_path in destination.rglob(filename)
                if output_path.is_file() and output_path.stat().st_size > 100_000
            ]
            if len(matches) != 1:
                raise RuntimeError(
                    f"Expected one downloaded {filename}, found {len(matches)}. "
                    f"Private notebook: https://www.kaggle.com/code/{kernel_id}"
                )
            target = destination / filename
            if matches[0].resolve() != target.resolve():
                shutil.copy2(matches[0], target)
            _probe(target)
            missing.discard(filename)

    if missing:
        raise RuntimeError(
            "MuseTalk batch output collection is incomplete: "
            + ", ".join(sorted(missing))
        )


def _has_kaggle_cli_credentials() -> bool:
    """Return whether Kaggle CLI credentials are available in either supported format."""
    access_token = os.environ.get("KAGGLE_API_TOKEN", "").strip()
    legacy_username = os.environ.get("KAGGLE_USERNAME", "").strip()
    legacy_key = os.environ.get("KAGGLE_KEY", "").strip()
    return bool(access_token or (legacy_username and legacy_key))


def _generate_batch_once(tasks: list[dict[str, Any]], output_dir: Path | None = None) -> dict[str, Path]:
    """Run the supplied presenter/audio pairs as one private Kaggle GPU job.

    Each task must include id, video, audio, and output paths. The return value
    maps the id back to its validated, audio-bearing MuseTalk 1.5 MP4.
    """
    if not _has_kaggle_cli_credentials():
        raise RuntimeError(
            "MuseTalk production lip-sync is selected, but Kaggle credentials are missing. "
            "Configure KAGGLE_API_TOKEN, or the paired KAGGLE_USERNAME + KAGGLE_KEY "
            "for a legacy Kaggle API key. Do not paste credentials into chat. "
            "The pipeline will not silently fall back to unsynchronized or Wav2Lip footage."
        )
    if not NOTEBOOK.is_file():
        raise RuntimeError(f"MuseTalk Kaggle notebook is missing: {NOTEBOOK}")
    if not tasks or len(tasks) > MAX_TASKS:
        raise ValueError(f"MuseTalk batch must contain 1–{MAX_TASKS} tasks.")

    clean_tasks: list[dict[str, Any]] = []
    for index, task in enumerate(tasks):
        task_id = str(task.get("id") or f"look_{index}")
        video = Path(task["video"]).resolve()
        audio = Path(task["audio"]).resolve()
        output = Path(task["output"]).resolve()
        if not video.is_file() or not audio.is_file():
            raise FileNotFoundError(f"MuseTalk presenter/audio input is missing for {task_id}.")
        if output.suffix.lower() != ".mp4":
            raise ValueError(f"MuseTalk output for {task_id} must be an MP4.")
        clean_tasks.append({
            "id": task_id,
            "video": video,
            "audio": audio,
            "output": output,
        })

    run_slug = uuid.uuid4().hex[:10]
    with tempfile.TemporaryDirectory(prefix="musetalk-batch-") as temporary:
        temp_root = Path(temporary)
        dataset_dir = temp_root / "dataset"
        kernel_dir = temp_root / "kernel"
        downloads = temp_root / "downloads"
        dataset_dir.mkdir()
        kernel_dir.mkdir()
        downloads.mkdir()

        owner = _username()
        dataset_slug = f"musetalk-input-{run_slug}"
        kernel_slug = f"musetalk-batch-{run_slug}"
        dataset_id = f"{owner}/{dataset_slug}"
        kernel_id = f"{owner}/{kernel_slug}"
        kernel_title = kernel_slug
        _validate_kernel_title_slug(kernel_id, kernel_title)

        manifest_tasks = []
        expected_files: set[str] = {"musetalk_manifest.json", "musetalk_streaming_patch.py"}
        output_map: dict[str, Path] = {}
        for index, task in enumerate(clean_tasks):
            video_name = f"presenter_{index}.mp4"
            audio_name = f"narration_{index}{task['audio'].suffix.lower()}"
            result_name = f"musetalk_preview_{index}.mp4"
            shutil.copy2(task["video"], dataset_dir / video_name)
            shutil.copy2(task["audio"], dataset_dir / audio_name)
            manifest_tasks.append({
                "video": video_name,
                "audio": audio_name,
                "result_name": result_name,
            })
            expected_files.update({video_name, audio_name})
            output_map[task["id"]] = task["output"]

        expected_outputs = {item["result_name"] for item in manifest_tasks}
        relay = OutputRelay(expected_outputs, downloads)
        relay_config = None
        try:
            relay_config = relay.start_quick_tunnel(temp_root / "cloudflared")
            # The server and random bearer token are per-run only. The callback
            # is stored in the private Kaggle input dataset and is never logged.
            atexit.register(relay.close)
            print(
                "Temporary private output relay active for this one render; "
                "Kaggle CLI remains the fallback if transfer fails.",
                flush=True,
            )
        except Exception as exc:  # noqa - keep the supported CLI output fallback
            relay.close()
            relay = None
            print(
                f"Temporary output relay could not start ({str(exc)[:220]}); "
                "will use the Kaggle output API fallback.",
                file=sys.stderr,
                flush=True,
            )

        manifest_payload = {"tasks": manifest_tasks}
        if relay_config:
            manifest_payload["return"] = relay_config
        shutil.copy2(ROOT / "scripts" / "musetalk_streaming_patch.py", dataset_dir / "musetalk_streaming_patch.py")
        manifest_path = dataset_dir / "musetalk_manifest.json"
        manifest_path.write_text(
            json.dumps(manifest_payload, indent=2),
            encoding="utf-8",
        )
        (dataset_dir / "dataset-metadata.json").write_text(
            json.dumps({
                "title": f"Private MuseTalk inputs {run_slug}",
                "id": dataset_id,
                "licenses": [{"name": "other"}],
                "description": "Private presenter/audio input pairs for owner-approved MuseTalk lip-sync. Not for redistribution.",
            }, indent=2),
            encoding="utf-8",
        )

        print(f"Creating private Kaggle input dataset {dataset_id}.", flush=True)
        _run(["datasets", "create", "-p", str(dataset_dir)], timeout=900)
        _wait_for_dataset(dataset_id, expected_files)

        shutil.copy2(NOTEBOOK, kernel_dir / "musetalk_free_kaggle_test.ipynb")
        (kernel_dir / "kernel-metadata.json").write_text(
            json.dumps({
                "id": kernel_id,
                "title": kernel_title,
                "code_file": "musetalk_free_kaggle_test.ipynb",
                "language": "python",
                "kernel_type": "notebook",
                "is_private": "true",
                "enable_gpu": "true",
                "enable_internet": "true",
                "machine_shape": "NvidiaTeslaT4",
                "dataset_sources": [dataset_id],
            }, indent=2),
            encoding="utf-8",
        )

        print("Submitting private MuseTalk 1.5 notebook with free NvidiaTeslaT4 request.", flush=True)
        _cleanup_stale_kernels(owner)
        _push_kernel(kernel_dir, kernel_id)

        # Validate the exact metadata submitted locally. Kaggle's kernels.push
        # already confirms that version 1 was accepted; kernels.pull -m calls
        # GetKernel metadata and can return a spurious 403 for newly-created
        # private kernels even when the owner just pushed them successfully.
        submitted_metadata = json.loads(
            (kernel_dir / "kernel-metadata.json").read_text(encoding="utf-8")
        )
        if str(submitted_metadata.get("enable_gpu", "")).lower() != "true":
            raise RuntimeError("Submitted Kaggle metadata does not enable the free GPU.")
        if submitted_metadata.get("machine_shape") != "NvidiaTeslaT4":
            raise RuntimeError("Submitted Kaggle metadata is not the free NvidiaTeslaT4 request.")
        if dataset_id not in submitted_metadata.get("dataset_sources", []):
            raise RuntimeError("Submitted Kaggle metadata does not attach the private input dataset.")
        print(
            "Local Kaggle metadata validated; skipping private GetKernel pull "
            "that previously returned 403 after a successful push.",
            flush=True,
        )

        kernel_status_completed = _wait_for_kernel(kernel_id, relay_available=relay is not None)
        expected_outputs = {f"musetalk_preview_{index}.mp4" for index in range(len(clean_tasks))}

        relay_delivered = False
        if relay is not None:
            # MuseTalk setup and T4 inference can take several minutes. When
            # Kaggle hides private kernel status metadata, the signed relay is the
            # authoritative completion signal and must be allowed the full job window.
            relay_delivered = relay.wait_for_outputs(expected_outputs, timeout=KAGGLE_TIMEOUT)
            if relay_delivered:
                for filename in sorted(expected_outputs):
                    _probe(downloads / filename)
                print(
                    f"Private output relay received all {len(expected_outputs)} MP4 file(s).",
                    flush=True,
                )
            else:
                print(
                    "Private output relay did not receive every MP4; "
                    "trying the Kaggle exact-file/CLI download fallback.",
                    file=sys.stderr,
                    flush=True,
                )
        if not relay_delivered:
            if relay is None and not kernel_status_completed:
                _wait_for_session_outputs(kernel_id, expected_outputs, downloads)
            else:
                _download_outputs(kernel_id, expected_outputs, downloads)

        if relay is not None:
            relay.close()
            atexit.unregister(relay.close)

        for index, task in enumerate(clean_tasks):
            filename = f"musetalk_preview_{index}.mp4"
            downloaded = downloads / filename
            destination = task["output"]
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(downloaded, destination)
            result = _probe(destination)
            print(json.dumps({
                "task_id": task["id"],
                "output": str(destination),
                "kernel": kernel_id,
                "media": result,
            }, indent=2), flush=True)

        print(f"MuseTalk batch complete: https://www.kaggle.com/code/{kernel_id}", flush=True)
        return {task["id"]: task["output"] for task in clean_tasks}


def generate_batch(tasks: list[dict[str, Any]], output_dir: Path | None = None) -> dict[str, Path]:
    """Run MuseTalk with round-robin Kaggle credentials and bounded failover.

    Each account is first tried as a modern personal access token. If Kaggle
    rejects that format specifically during the initial private dataset create,
    the same paired account/credential is retried as the legacy
    KAGGLE_USERNAME + KAGGLE_KEY format before rotating to another account.
    This supports both current Kaggle tokens and older API keys without
    weakening the renderer's lip-sync requirement or retrying after side effects.
    """
    global _REDACTION_TOKENS
    profiles = _credential_profiles()
    if not profiles:
        raise RuntimeError(
            "MuseTalk requires at least one configured Kaggle token/account pair. "
            "Set KAGGLE_API_TOKEN with KAGGLE_USERNAME, and optionally add matching "
            "KAGGLE_API_TOKEN_2.._12 / KAGGLE_USERNAME_2.._12 GitHub Actions secrets."
        )

    ordered = _ordered_credential_profiles(profiles, os.environ.get("GITHUB_RUN_NUMBER"))
    original_token = os.environ.get("KAGGLE_API_TOKEN")
    original_username = os.environ.get("KAGGLE_USERNAME")
    original_key = os.environ.get("KAGGLE_KEY")
    had_token = "KAGGLE_API_TOKEN" in os.environ
    had_username = "KAGGLE_USERNAME" in os.environ
    had_key = "KAGGLE_KEY" in os.environ
    _REDACTION_TOKENS = tuple(profile["token"] for profile in profiles)
    failures: list[str] = []
    try:
        for index, profile in enumerate(ordered):
            if profile["username"]:
                os.environ["KAGGLE_USERNAME"] = profile["username"]
            else:
                os.environ.pop("KAGGLE_USERNAME", None)
            os.environ["KAGGLE_API_TOKEN"] = profile["token"]
            os.environ.pop("KAGGLE_KEY", None)

            print(
                f"Using authorized Kaggle credential slot {profile['slot']} "
                f"({index + 1}/{len(ordered)} configured profiles).",
                flush=True,
            )
            try:
                return _generate_batch_once(tasks, output_dir)
            except Exception as exc:
                # Authentication rejection on dataset creation happens before
                # any remote object exists, so we can safely try this same
                # credential in the legacy username/key representation.
                if profile["username"] and _is_dataset_create_auth_failure(exc):
                    first_error = _redact_kaggle_secrets(str(exc))[:1200]
                    print(
                        f"Kaggle slot {profile['slot']} rejected KAGGLE_API_TOKEN "
                        "during private dataset creation; retrying the same paired "
                        "credential as legacy KAGGLE_USERNAME + KAGGLE_KEY.",
                        flush=True,
                    )
                    os.environ.pop("KAGGLE_API_TOKEN", None)
                    os.environ["KAGGLE_KEY"] = profile["token"]
                    try:
                        return _generate_batch_once(tasks, output_dir)
                    except Exception as legacy_exc:
                        safe_legacy = _redact_kaggle_secrets(str(legacy_exc))[:1200]
                        failures.append(
                            f"slot {profile['slot']} (access-token mode): "
                            f"{type(exc).__name__}: {first_error}"
                        )
                        failures.append(
                            f"slot {profile['slot']} (legacy-key mode): "
                            f"{type(legacy_exc).__name__}: {safe_legacy}"
                        )
                        exc = legacy_exc

                safe_message = _redact_kaggle_secrets(str(exc))[:1200]
                if not any(
                    item.startswith(f"slot {profile['slot']} (legacy-key mode):")
                    for item in failures
                ):
                    failures.append(f"slot {profile['slot']}: {type(exc).__name__}: {safe_message}")
                has_next = index + 1 < len(ordered)
                retryable = _is_credential_or_capacity_failure(exc)
                if not has_next and retryable:
                    raise RuntimeError(
                        "All configured Kaggle credential slots failed: "
                        + " | ".join(failures)
                    ) from None
                if not has_next or not retryable:
                    raise RuntimeError(
                        f"Kaggle MuseTalk attempt on credential slot {profile['slot']} failed: "
                        f"{safe_message}"
                    ) from None
                next_profile = ordered[index + 1]
                print(
                    f"Kaggle credential slot {profile['slot']} hit an authorized-account "
                    f"or temporary-capacity failure; retrying with slot {next_profile['slot']}.",
                    flush=True,
                )
        raise RuntimeError("All configured Kaggle credential slots failed: " + " | ".join(failures))
    finally:
        if had_token:
            os.environ["KAGGLE_API_TOKEN"] = original_token or ""
        else:
            os.environ.pop("KAGGLE_API_TOKEN", None)
        if had_username:
            os.environ["KAGGLE_USERNAME"] = original_username or ""
        else:
            os.environ.pop("KAGGLE_USERNAME", None)
        if had_key:
            os.environ["KAGGLE_KEY"] = original_key or ""
        else:
            os.environ.pop("KAGGLE_KEY", None)
        _REDACTION_TOKENS = ()
