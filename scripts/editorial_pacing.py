"""Shared sentence-aware scene segmentation for the video production pipeline.

Both the visual planner and renderer consume the same word-index ranges so B-roll
briefs, scene boundaries, and word-level timing stay aligned.
"""
from __future__ import annotations

import re

_ABBREVIATIONS = {
    "mr.", "mrs.", "ms.", "dr.", "prof.", "sr.", "jr.", "st.", "vs.",
    "etc.", "e.g.", "i.e.", "inc.", "ltd.", "co.", "no.", "fig.", "approx.",
}


def sentence_aware_word_slices(narration: str, count: int) -> list[tuple[int, int]]:
    """Partition narration into non-empty word ranges, preferring sentence ends.

    The requested number of scenes is retained whenever there are enough words.
    Each ideal equal-word boundary is snapped to the nearest available sentence
    boundary, while reserving at least one word for every remaining scene. If a
    narration has fewer sentence boundaries than scenes, only the unavoidable
    cuts fall inside sentences. With unpunctuated text, the result is an even split.
    """
    words = str(narration or "").split()
    if not words:
        return []

    try:
        requested = int(count)
    except (TypeError, ValueError):
        raise ValueError("scene count must be a positive integer") from None
    if requested < 1:
        raise ValueError("scene count must be a positive integer")

    scene_count = min(requested, len(words))
    if scene_count == 1:
        return [(0, len(words))]

    sentence_ends: list[int] = []
    for index, raw in enumerate(words[:-1]):
        token = raw.rstrip('"”’)]}')
        folded = token.casefold()
        if not token.endswith((".", "?", "!")):
            continue
        if folded in _ABBREVIATIONS or re.fullmatch(r"(?:[a-z]\.){2,}", folded):
            continue
        sentence_ends.append(index + 1)
    sentence_ends.append(len(words))

    slices: list[tuple[int, int]] = []
    previous_end = 0
    for scene_index in range(1, scene_count):
        ideal_end = round(len(words) * scene_index / scene_count)
        latest_end = len(words) - (scene_count - scene_index)
        candidates = [
            boundary for boundary in sentence_ends
            if previous_end < boundary <= latest_end
        ]
        if candidates:
            # On an exact tie, prefer the boundary just after the ideal point:
            # it avoids chopping the thought that is still being spoken.
            end = min(
                candidates,
                key=lambda boundary: (
                    abs(boundary - ideal_end),
                    0 if boundary >= ideal_end else 1,
                ),
            )
        else:
            end = min(max(ideal_end, previous_end + 1), latest_end)
        slices.append((previous_end, end))
        previous_end = end

    slices.append((previous_end, len(words)))
    return slices
