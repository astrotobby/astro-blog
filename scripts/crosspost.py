"""Stage 4: cross-post the rendered videos via direct official APIs (no server).

Automated free, no app review:  YouTube + Tumblr + Reddit + X (capped) + Pinterest.
Deferred (need platform app review): Instagram / Facebook / LinkedIn
  -> the workflow saves the rendered Reels as artifacts for hand-upload.

Keeps a content-hash dedup ledger and per-platform daily caps, both persisted
across GitHub Action runs (.pipeline/state, cached by the workflow).

Usage:
  python scripts/crosspost.py .pipeline/render.json [--dry-run] [--force]
"""
import argparse
import datetime as dt
import json

import platforms
from common import (STATE, content_hash, load_config, load_ledger, log,
                    normalize_title, read_json, save_ledger, write_json)

COUNTS = STATE / "post_counts.json"


# ---------- daily cap bookkeeping (persisted in STATE) ----------
def _load_counts():
    today = dt.date.today().isoformat()
    if COUNTS.exists():
        data = json.loads(COUNTS.read_text())
        if data.get("date") == today:
            return data
    return {"date": today, "counts": {}}


def _bump(state, key):
    state["counts"][key] = state["counts"].get(key, 0) + 1
    COUNTS.write_text(json.dumps(state, indent=2))


def _under_cap(state, key, cap):
    return state["counts"].get(key, 0) < cap


def _prior_ok(prior, chash, key, dry, force):
    """True only when this exact content already succeeded on this destination."""
    if dry or force or not prior or prior.get("hash") != chash:
        return False
    result = (prior.get("results") or {}).get(key) or {}
    return result.get("ok") is True


def _ensure_tiktok_metricool_media(render, post, prior_results=None, dry_run=False):
    """Host the vertical render as a stable public URL for Metricool scheduling.

    The GitHub Release tag includes the actual video digest so a later rerender of
    the same blog slug cannot silently replace media already queued in Metricool.
    """
    if dry_run:
        return None

    from pathlib import Path
    import hashlib
    import re

    videos = render.get("videos") or {}
    # TikTok accepts only the dedicated vertical master. Never substitute a
    # horizontal export: doing so silently violates the short-form format gate.
    video_path = videos.get("vertical")
    if not video_path:
        return {"ok": False, "error": "render has no vertical video"}

    path = Path(str(video_path))
    if not path.is_file():
        return {"ok": False, "error": f"rendered video is missing: {path.name}"}

    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError as exc:
        return {"ok": False, "error": f"could not hash rendered video: {exc}"}
    video_sha256 = digest.hexdigest()

    prior_media = (prior_results or {}).get("tiktok_media") or {}
    if (prior_media.get("ok") is True and prior_media.get("url")
            and prior_media.get("sha256") == video_sha256):
        return prior_media

    slug = re.sub(r"[^a-z0-9-]+", "-", str(post.get("slug") or "video").lower()).strip("-")
    slug = slug[:38] or "video"
    release_slug = f"{slug}-{video_sha256[:12]}"
    try:
        public_url = platforms._host_public_url(str(path), release_slug)
    except Exception as exc:  # noqa
        return {"ok": False, "error": f"public media hosting failed: {type(exc).__name__}: {str(exc)[:250]}"}

    if not public_url:
        return {"ok": False, "error": "could not create a stable public GitHub Release video URL"}
    return {
        "ok": True,
        "url": public_url,
        "sha256": video_sha256,
        "asset_name": path.name,
        "host": "github_release",
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("render_json")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true", help="ignore dedup ledger")
    ap.add_argument("--only", default="",
                    help="comma list (e.g. tiktok): post ONLY to these destinations, "
                         "reposting them; every other destination is left untouched")
    args = ap.parse_args()
    cfg = load_config()
    render = read_json(args.render_json)
    post = render["post"]

    # ----- dedup/retry: preserve successes, retry only failed destinations -----
    chash = content_hash(post["slug"], post["title"], post["description"])
    ledger = load_ledger()
    prior = ledger.get(post["slug"])
    prior_results = (prior or {}).get("results") or {}
    only = {p.strip() for p in args.only.split(",") if p.strip()}
    if only:
        # Every destination not listed counts as already done; listed ones repost.
        global _prior_ok
        _prior_ok = lambda _prior, _chash, key, _dry, _force: key not in only  # noqa: E731
        log(f"--only {sorted(only)}: other destinations are skipped and keep their results")
    if prior and prior.get("hash") == chash and not args.dry_run and not args.force and not only:
        retryable = any(
            isinstance(result, dict) and result.get("error")
            for result in prior_results.values())
        if not retryable:
            log(f"already posted '{post['slug']}' (hash {chash}); skipping. Use --force to repost.")
            write_json("results.json", {"post": post, "results": prior_results,
                                        "skipped": "duplicate"})
            return
        log(f"retrying failed destinations for '{post['slug']}' without reposting prior successes")

    state = _load_counts()
    results = (dict(prior_results) if prior and prior.get("hash") == chash
               and (not args.force or only) else {})
    enabled = set(cfg["platforms"].get("direct", []))

    # Host the vertical MP4 independently of TikTok OAuth. Metricool can then
    # fetch a stable asset even when TikTok's separate inbox token is unavailable.
    if "tiktok" in enabled:
        media_result = _ensure_tiktok_metricool_media(
            render, post, prior_results=results, dry_run=args.dry_run
        )
        if media_result is not None:
            results["tiktok_media"] = media_result

    # ----- YouTube (own module: handles main + optional Short) -----
    if (cfg["platforms"]["youtube"]["enabled"]
            and (not _prior_ok(prior, chash, "youtube", args.dry_run, args.force)
                 or (cfg["platforms"]["youtube"].get("also_short")
                     and not _prior_ok(prior, chash, "youtube_short", args.dry_run, args.force)))):
        try:
            results.update(platforms.post_youtube(
                render, cfg, args.dry_run,
                skip_main=_prior_ok(prior, chash, "youtube", args.dry_run, args.force),
                skip_short=_prior_ok(prior, chash, "youtube_short", args.dry_run, args.force)))
        except Exception as e:  # noqa
            results["youtube"] = {"ok": False, "error": str(e)}

    # ----- Tumblr (no cap) -----
    if ("tumblr" in enabled
            and not _prior_ok(prior, chash, "tumblr", args.dry_run, args.force)):
        results["tumblr"] = platforms.post_tumblr(render, cfg, args.dry_run)

    also_story = cfg["platforms"].get("also_story", True)

    # ----- Facebook Page (no cap) + Story (TikTok has no Stories API) -----
    if "facebook" in enabled:
        if not _prior_ok(prior, chash, "facebook", args.dry_run, args.force):
            results["facebook"] = platforms.post_facebook(render, cfg, args.dry_run)
        if (also_story and not _prior_ok(prior, chash, "facebook_story", args.dry_run, args.force)):
            results["facebook_story"] = platforms.post_facebook_story(render, cfg, args.dry_run)

    # ----- Instagram (reuses FB token; needs a public video URL via GitHub Release) + Story -----
    if "instagram" in enabled:
        if not _prior_ok(prior, chash, "instagram", args.dry_run, args.force):
            results["instagram"] = platforms.post_instagram(render, cfg, args.dry_run)
        if (also_story and not _prior_ok(prior, chash, "instagram_story", args.dry_run, args.force)):
            results["instagram_story"] = platforms.post_instagram_story(render, cfg, args.dry_run)

    # ----- Threads (no cap; needs a public video URL via GitHub Release) -----
    if ("threads" in enabled
            and not _prior_ok(prior, chash, "threads", args.dry_run, args.force)):
        results["threads"] = platforms.post_threads(render, cfg, args.dry_run)

    # ----- TikTok (draft/inbox mode; no cap) -----
    if ("tiktok" in enabled
            and not _prior_ok(prior, chash, "tiktok", args.dry_run, args.force)):
        results["tiktok"] = platforms.post_tiktok(render, cfg, args.dry_run)

    # ----- Rumble (browser automation; no official API; no cap) -----
    if ("rumble" in enabled
            and not _prior_ok(prior, chash, "rumble", args.dry_run, args.force)):
        results["rumble"] = platforms.post_rumble(render, cfg, args.dry_run)

    # ----- X / Twitter (daily cap) -----
    if "x" in enabled and not _prior_ok(prior, chash, "x", args.dry_run, args.force):
        if _under_cap(state, "x", cfg["limits"]["x_per_day"]):
            results["x"] = platforms.post_twitter(render, cfg, args.dry_run)
            if not args.dry_run and results["x"].get("ok"):
                _bump(state, "x")
        else:
            results["x"] = {"ok": False, "skipped": "daily cap reached"}

    # ----- Reddit (opt-in + daily cap; off by default, see HONEST-LIMITS.md) -----
    if ("reddit" in enabled and cfg["limits"].get("reddit_enabled")
            and not _prior_ok(prior, chash, "reddit", args.dry_run, args.force)):
        if _under_cap(state, "reddit", cfg["limits"]["reddit_per_day"]):
            results["reddit"] = platforms.post_reddit(render, cfg, args.dry_run)
            if not args.dry_run and results["reddit"].get("ok"):
                _bump(state, "reddit")
        else:
            results["reddit"] = {"ok": False, "skipped": "daily cap reached"}

    # ----- Pinterest (pin the post hero image; no cap) -----
    if ("pinterest" in enabled
            and not _prior_ok(prior, chash, "pinterest", args.dry_run, args.force)):
        results["pinterest"] = platforms.post_pinterest(render, cfg, args.dry_run)

    # ----- record in ledger -----
    if not args.dry_run:
        ledger[post["slug"]] = {"hash": chash, "ts": dt.datetime.now(dt.timezone.utc).isoformat(),
                                "title_key": normalize_title(post["title"]),
                                "results": results}
        save_ledger(ledger)

    summary = {"post": post, "results": results}
    for plat, r in results.items():
        flag = "OK " if r.get("ok") else "FAIL"
        log(f"  [{flag}] {plat}: {r.get('url') or r.get('error') or r.get('skipped') or ''}")
    write_json("results.json", summary)


if __name__ == "__main__":
    main()
