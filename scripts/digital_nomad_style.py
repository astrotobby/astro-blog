"""DIJITOL NOMAD storytelling/visual profile inspired by animated explainers.

The profile adapts general narrative and visual grammar. It does not copy another
creator's scripts, characters, artwork, thumbnails or branded assets. Its overlays
are additive only: the existing full-frame moving footage remains visible and the
strict long-form footage, voice, caption and duplicate gates stay authoritative.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
PROFILE_PATH = ROOT / "config" / "dijitol_nomad_style.yaml"
STOP_WORDS = {
    "about", "after", "again", "also", "because", "before", "being", "between",
    "could", "does", "doing", "during", "each", "from", "have", "here", "into",
    "just", "more", "most", "much", "only", "other", "over", "really", "should",
    "some", "such", "than", "that", "their", "them", "then", "there", "these",
    "they", "this", "those", "through", "under", "very", "what", "when", "where",
    "which", "while", "with", "would", "your", "you", "the", "and", "for", "are",
    "was", "were", "will", "can", "has", "had", "its", "it's", "not", "but",
}


def load_profile() -> dict[str, Any]:
    with PROFILE_PATH.open("r", encoding="utf-8") as handle:
        value = yaml.safe_load(handle)
    if not isinstance(value, dict) or value.get("profile_id") != "dijitol_nomad_animated_tech_explainer":
        raise ValueError("DIJITOL NOMAD style profile is invalid")
    return value


def editorial_directive() -> str:
    """Return source-grounded writing instructions for DIJITOL NOMAD scripts."""
    profile = load_profile()
    fmt = profile["video_format"]
    arc = "\n".join(f"{i + 1}. {item}" for i, item in enumerate(fmt["story_arc"]))
    title_patterns = "\n".join(f"- {item}" for item in fmt["title_patterns"])
    return f"""
DIJITOL NOMAD EDITORIAL FORMAT — animated technology explainer:
Use a narrative-first, curiosity-led explainer approach. The subject remains AI,
software, coding, AI tools, agents and practical automation. Do not drift into
dating, relationships or generic self-improvement.

Build one specific, source-supported scenario around a real tool, capability,
developer, organisation, user workflow or documented event. Start with the
consequence or surprising practical question, then reveal how the system works.
Use this story progression, adapting it to the evidence rather than forcing a
template:
{arc}

Title pattern inspiration (choose only when factually supported):
{title_patterns}
Never invent an expert, job title, experiment, quote, testimonial, benchmark,
capability, product feature, price or outcome. An expert/role-led framing is
allowed only when that person and their relevant statements are present in the
verified source bundle. Keep the hook powerful but accurate.

Use accessible analogies and concrete demonstrations. Explain the input, process,
decision and output. Every 45–60 seconds, introduce a meaningful new reveal,
example, comparison, practical consequence or mini-payoff. Include the strongest
counterpoint and the real limitations. Finish with a useful takeaway.

Target {fmt["target_duration_seconds"] // 60} minutes (hard limits
{fmt["minimum_duration_seconds"] // 60}–{fmt["maximum_duration_seconds"] // 60}
minutes) and {fmt["narration_words_min"]}–{fmt["narration_words_max"]} words.
Keep the established narration voice, word-level captions, fact checks and
unbranded production contract.
""".strip()


def manus_editorial_directive() -> str:
    """Compact style instruction that fits the Manus API's bounded prompt budget."""
    return (
        "DIJITOL NOMAD STYLE: create a curiosity-led animated technology explainer about AI, "
        "software, coding, agents or workflow automation. Anchor it in one specific, verified "
        "real-world scenario; explain the mechanism with plain-English analogies and concrete "
        "steps; build escalating examples, trade-offs and a satisfying practical payoff. Add a "
        "meaningful reveal or mini-payoff every 45–60 seconds. Use a conversational male-narrator "
        "voice, precise curiosity-led titles and clear cause/effect. No hype, fake experts, invented "
        "demos, quotes, benchmarks, features or outcomes. Do not copy another channel's wording, "
        "characters or artwork; do not drift into dating or self-improvement."
    )


def _metadata_value(prompt: str, key: str) -> str:
    match = re.search(rf"(?:^|\|){re.escape(key)}:([^|]*)", str(prompt or ""))
    return re.sub(r"\s+", " ", match.group(1)).strip() if match else ""


FOOTAGE_NOISE_WORDS = frozenset({
    "board", "racks", "rack", "exterior", "interior", "building", "office",
    "desk", "screen", "screens", "studio", "shot", "footage", "camera",
    "person", "people", "hands", "room", "street", "city", "urban",
    "background", "scene", "video", "clip", "server", "servers", "laptop",
})


def _label_for_scene(prompt: str, index: int) -> str:
    """Derive a compact narration-grounded label (stat, quote, timeline, or flow).

    Never emits generic footage keywords like 'BOARD' or 'RACKS'.
    """
    scene_type = _metadata_value(prompt, "scene_type").upper()
    stat = _metadata_value(prompt, "stat")
    beat = _metadata_value(prompt, "beat")
    if stat:
        candidate = stat
    else:
        try:
            import motion_cards
            planned = motion_cards.plan_story_overlays([prompt], channel="digital_nomad", max_overlays=1)
        except Exception:
            planned = []
        if planned and planned[0].get("kind") in {"diagram", "stat", "quote", "timeline"}:
            candidate = str(planned[0]["label"])
        else:
            words = [
                word.lower()
                for word in re.findall(r"[A-Za-z0-9][A-Za-z0-9.+#-]*", beat)
                if word.lower() not in STOP_WORDS
                and word.lower() not in FOOTAGE_NOISE_WORDS
                and len(word) > 2
            ]
            candidate = " ".join(words[:4])
    if not candidate:
        return ""
    candidate = candidate.upper().strip(" .,:;!?-")
    tokens = [tok for tok in re.findall(r"[a-z0-9]+", candidate.casefold()) if len(tok) >= 2]
    if not tokens or all(tok in FOOTAGE_NOISE_WORDS or tok in STOP_WORDS for tok in tokens):
        return ""
    return candidate[:42]


def build_overlay_filters(
    scene_prompts: list[str],
    scene_windows: list[tuple[float, float]],
    width: int,
    height: int,
    output_dir: str | Path,
    *,
    enabled: bool = True,
    max_overlays: int = 8,
) -> list[str]:
    """Create compact animated doodle-style callouts over the existing footage.

    The filters only draw a small label panel/marker underline; no source clip,
    full-frame footage, narration or caption timing is replaced.
    """
    if not enabled or not scene_prompts or not scene_windows or width < 320 or height < 240:
        return []
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    x = max(28, int(width * 0.045))
    y = max(42, int(height * 0.085))
    box_w = min(int(width * 0.58), width - x * 2)
    box_h = max(66, int(height * 0.105))
    font_size = max(24, min(42, int(height * 0.041)))
    underline_w = max(100, min(int(width * 0.25), box_w - 48))
    filters: list[str] = []
    candidates = []
    # Sparse overlays preserve visual breathing room; the footage remains the scene.
    for i, (prompt, window) in enumerate(zip(scene_prompts, scene_windows)):
        if i % 2:
            continue
        try:
            start, end = float(window[0]), float(window[1])
        except (TypeError, ValueError, IndexError):
            continue
        duration = end - start
        if duration < 5.0:
            continue
        label = _label_for_scene(prompt, i)
        if label:
            candidates.append((i, start, min(end, start + 4.2), label))
        if len(candidates) >= max(1, int(max_overlays)):
            break

    for number, (scene_index, start, end, label) in enumerate(candidates, 1):
        text_path = out / f"dn_explainer_callout_{number:02d}.txt"
        text_path.write_text(label, encoding="utf-8")
        text_name = text_path.name
        fade = (
            f"if(lt(t,{start + 0.22:.3f}),max(0,(t-{start:.3f})/0.22),"
            f"if(gt(t,{end - 0.22:.3f}),max(0,({end:.3f}-t)/0.22),1))"
        )
        enable = f"between(t,{start:.3f},{end:.3f})"
        box = f"x={x}:y={y}:w={box_w}:h={box_h}"
        filters.extend([
            f"drawbox={box}:color=0xFFFDF7@0.94:t=fill:enable='{enable}'",
            f"drawbox={box}:color=0x20252C@0.94:t=2:enable='{enable}'",
            (
                f"drawbox=x={x + 14}:y={y + box_h - 13}:"
                f"w='min({underline_w},max(0,(t-{start:.3f})*{underline_w / 0.38:.1f}))':"
                f"h=4:color=0x19B8D2@1.0:t=fill:enable='between(t,{start:.3f},{min(end, start + 0.42):.3f})'"
            ),
            (
                f"drawtext=textfile={text_name}:reload=0:font='DejaVu Sans':"
                f"fontcolor=0x20252C:fontsize={font_size}:"
                f"x={x + 22}:y={y + int(box_h * 0.25)}:alpha='{fade}':enable='{enable}'"
            ),
        ])
    return filters


def style_summary() -> dict[str, Any]:
    profile = load_profile()
    visuals = profile["visual_style"]
    return {
        "profile_id": profile["profile_id"],
        "name": visuals["name"],
        "base_visual_requirement": visuals["base_visual_requirement"],
        "overlay_enabled": True,
        "max_overlay_area_ratio": 0.30,
        "max_overlay_words": 5,
        "narration_voice_locked": "en-US-AndrewNeural",
        "duration_seconds": [
            profile["video_format"]["minimum_duration_seconds"],
            profile["video_format"]["maximum_duration_seconds"],
        ],
    }
