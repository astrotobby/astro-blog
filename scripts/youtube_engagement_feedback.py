"""Turn YouTube Analytics exports into measurable editorial recommendations."""
from __future__ import annotations
import argparse, csv, json, statistics
from pathlib import Path
from typing import Any

def _number(row: dict[str, str], *keys: str) -> float | None:
    for key in keys:
        raw = row.get(key)
        if raw in (None, ""): continue
        try: return float(str(raw).replace("%", "").replace(",", ""))
        except ValueError: continue
    return None

def read_csv(path: str | Path) -> list[dict[str, str]]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        return list(csv.DictReader(handle))

def retention_insights(rows: list[dict[str, str]], duration_seconds: float | None = None) -> dict[str, Any]:
    points = []
    for row in rows:
        ratio = _number(row, "elapsedVideoTimeRatio", "elapsed_video_time_ratio")
        watch = _number(row, "audienceWatchRatio", "audience_watch_ratio")
        if ratio is None or watch is None: continue
        # elapsedVideoTimeRatio is a normalized position in the video, not seconds.
        position = ratio * duration_seconds if duration_seconds and 0 <= ratio <= 1 else ratio
        watch = watch * 100  # audienceWatchRatio is a ratio and can exceed 1 due to rewatches.
        points.append({"position": round(position, 4), "retention_pct": round(watch, 2)})
    points.sort(key=lambda item: item["position"])
    if not points: return {"points": [], "first_30s_change_pp": None, "largest_dip": None,
                           "position_unit": "seconds" if duration_seconds else "video_ratio"}
    start = min(points, key=lambda p: abs(p["position"]))
    at_30 = min(points, key=lambda p: abs(p["position"] - 30)) if duration_seconds else None
    dips = [{"from_position": a["position"], "to_position": b["position"],
             "drop_pp": round(a["retention_pct"] - b["retention_pct"], 2)}
            for a, b in zip(points, points[1:])]
    largest = max(dips, key=lambda d: d["drop_pp"], default=None)
    return {"points": points,
            "first_30s_change_pp": round(at_30["retention_pct"] - start["retention_pct"], 2) if at_30 else None,
            "largest_dip": largest if largest and largest["drop_pp"] > 0 else None,
            "position_unit": "seconds" if duration_seconds else "video_ratio"}

def build_feedback(video_rows: list[dict[str, str]], retention_rows: list[dict[str, str]] | None = None,
                   duration_seconds: float | None = None) -> dict[str, Any]:
    metrics = []
    for row in video_rows:
        metrics.append({"video_id": row.get("video") or row.get("video_id") or row.get("Video"),
            "date": row.get("day") or row.get("date") or row.get("Date"),
            "views": _number(row, "views", "Views"),
            "avg_view_duration_seconds": _number(row, "averageViewDuration", "average_view_duration"),
            "avg_view_percentage": _number(row, "averageViewPercentage", "average_view_percentage"),
            "impressions": _number(row, "impressions", "Impressions"),
            "impressions_ctr": _number(row, "impressionsCtr", "impressions_ctr"),
            "subscribers_gained": _number(row, "subscribersGained", "subscribers_gained")})
    ctr = [(m["impressions_ctr"] * 100 if 0 <= m["impressions_ctr"] <= 1 else m["impressions_ctr"]) for m in metrics if m["impressions_ctr"] is not None]
    avd = [m["avg_view_duration_seconds"] for m in metrics if m["avg_view_duration_seconds"] is not None]
    pct = [m["avg_view_percentage"] for m in metrics if m["avg_view_percentage"] is not None]
    retention = retention_insights(retention_rows or [], duration_seconds)
    recs = []
    if retention["first_30s_change_pp"] is not None and retention["first_30s_change_pp"] < -15:
        recs.append("Rewrite the opening: show the consequence first, remove greetings/context, and deliver a concrete curiosity gap before background.")
    if retention["largest_dip"] and retention["largest_dip"]["drop_pp"] >= 8:
        d = retention["largest_dip"]
        unit = "s" if retention["position_unit"] == "seconds" else "video ratio"
        recs.append(f"Review around {d['to_position']:.3g} {unit}: retention falls {d['drop_pp']:.1f} percentage points. Shorten setup and change visual/action at that beat.")
    if ctr and statistics.mean(ctr) < 4:
        recs.append("Packaging is underperforming: test a clearer viewer-benefit title and a thumbnail with one focal subject and a readable conflict/result.")
    if pct and statistics.mean(pct) < 35:
        recs.append("Improve story progression and pacing: add concrete examples, meaningful visual changes and stronger transitions; remove repeated explanations.")
    if not recs: recs.append("No threshold breach detected. Compare videos by topic, length and channel before changing the editorial template.")
    return {"schema_version": 1, "sample_size": len(metrics),
        "summary": {"mean_impressions_ctr": round(statistics.mean(ctr), 4) if ctr else None,
            "mean_avg_view_duration_seconds": round(statistics.mean(avd), 2) if avd else None,
            "mean_avg_view_percentage": round(statistics.mean(pct), 2) if pct else None},
        "videos": metrics, "retention": retention, "recommendations": recs,
        "limitations": ["Compare matching date windows and separate channel/topic cohorts.",
            "CTR and retention vary by traffic source, audience and video length; thresholds are triage signals, not universal benchmarks.",
            "Retention reports may be sampled or unavailable for very recent/low-view videos."]}

def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--videos", required=True); p.add_argument("--retention"); p.add_argument("--duration-seconds", type=float)
    p.add_argument("--output", required=True); a = p.parse_args()
    result = build_feedback(read_csv(a.videos), read_csv(a.retention) if a.retention else None, a.duration_seconds)
    out = Path(a.output); out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(f"Wrote {out}; {result['sample_size']} videos; {len(result['recommendations'])} recommendations")
    return 0
if __name__ == "__main__": raise SystemExit(main())
