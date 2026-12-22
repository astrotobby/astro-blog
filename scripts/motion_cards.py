"""Animated stat and key-point scenes rendered with HyperFrames (HTML -> MP4).

The blog post's own facts become unbranded motion graphics in place of a few generic
stock clips:
  * stat card   - a DATA scene's headline number counts up, with its claim beneath
  * key points  - the payoff scene lists three takeaways from the post's headings

Each card is an HTML composition (GSAP timeline) rendered once per format by the
HyperFrames CLI (headless Chrome + FFmpeg, see scripts/setup_hyperframes.sh).
apply_cards() swaps the rendered MP4s into the scene asset list; generate_video plays
a card as one continuous shot from its first frame. Any failure keeps the stock clip.
"""
import html
import re
import shutil
import subprocess

from common import OUT, ROOT, log

CARD_SECONDS = 18.0
HF_DIR = ROOT / ".hyperframes"          # npm project with the hyperframes CLI
SKIP_HEADINGS = re.compile(r"^(introduction|conclusion|faq|faqs|frequently asked|summary|"
                           r"final thoughts|table of contents|references|sources)\b", re.I)
_UNITS = r"(?:\s?(?:%|percent|per cent|x|times|million|billion|trillion|[kKmMbB]\b))"
STAT_RE = re.compile(r"(?<![\w.])([$€£]?\d[\d,]*(?:\.\d+)?)" + _UNITS + r"?")


# ---------- 1. facts from the post ----------
def _segments(narration, n):
    """The same word-count split build_script.make_scenes uses for scene i."""
    words = narration.split()
    base, rem = divmod(len(words), n)
    out, idx = [], 0
    for i in range(n):
        count = base + (1 if i < rem else 0)
        out.append(" ".join(words[idx:idx + count]))
        idx += count
    return out


def find_stat(text):
    """Most headline-worthy number in a narration beat, as (value, unit, claim) or
    None. Prefers %, money and big units; ignores bare years and tiny counts."""
    best = None
    for m in STAT_RE.finditer(text or ""):
        raw, whole = m.group(1), m.group(0)
        unit = whole[len(raw):].strip()
        digits = raw.lstrip("$€£").replace(",", "")
        try:
            value = float(digits)
        except ValueError:
            continue
        is_year = not unit and raw[0].isdigit() and 1900 <= value <= 2100 and "." not in digits
        if is_year or (not unit and raw[0].isdigit() and value < 10):
            continue
        score = (3 if unit in ("%", "percent", "per cent") else 0) + (3 if raw[0] in "$€£" else 0) \
            + (2 if unit.lower() in ("million", "billion", "trillion") else 0) + (1 if unit else 0) \
            + (2 if value >= 1000 else 0)
        if best is None or score > best[0]:
            best = (score, raw, unit, m)
    if best is None:
        return None
    _, raw, unit, m = best
    sentence = re.split(r"(?<=[.!?])\s+", text)
    claim = next((s for s in sentence if m.group(0) in s), text)
    claim = " ".join(claim.replace(m.group(0), "", 1).split()).strip(" ,;:-.")
    if len(claim) > 70:
        claim = claim[:70].rsplit(" ", 1)[0] + "…"
    unit = {"percent": "%", "per cent": "%", "times": "x", "million": "M", "billion": "B",
            "trillion": "T"}.get(unit.lower(), unit)
    return raw, unit, claim


def key_points(markdown, n=3):
    """The post's first n section headings (H2, else H3) as short points."""
    for level in ("##", "###"):
        points = []
        for line in (markdown or "").splitlines():
            m = re.match(rf"^{level}\s+(.+)$", line.strip())
            if not m:
                continue
            text = re.sub(r"[*_`#\[\]]|\(http\S+\)|[^\x00- ‐-‿]", "", m.group(1))
            text = re.sub(r"\s*\([^)]*\)", "", text)          # drop "(…)" asides
            text = re.sub(r"^\d+[.)]\s*", "", " ".join(text.split())).strip(" :?.")
            if not text or SKIP_HEADINGS.match(text) or text in points:
                continue
            if len(text) > 44:
                text = text[:44].rsplit(" ", 1)[0] + "…"
            points.append(text)
            if len(points) == n:
                return points
    return []


def _post_markdown(post):
    """Raw markdown of the post (headings intact); post['body'] is plain text."""
    path = ROOT / (post.get("file") or "")
    if post.get("file") and path.is_file():
        return path.read_text(encoding="utf-8", errors="replace")
    return post.get("body", "")


# ---------- 2. compositions ----------
_STYLE = """
:root{--gold:#E8C27A;--ink:#0B0B0F}
*{margin:0;padding:0;box-sizing:border-box}
#stage{position:relative;overflow:hidden;background:radial-gradient(120% 80% at 50% 35%,#1d1a14 0%,#0d0c10 55%,#060608 100%);
 font-family:'Inter','Helvetica Neue',Arial,sans-serif;color:#fff}
.glow{position:absolute;border-radius:50%;filter:blur(120px);background:radial-gradient(circle,#c99a4a 0%,transparent 70%)}
.kicker{color:var(--gold);letter-spacing:.32em;font-weight:700;text-transform:uppercase}
.num{font-family:'Anton','Impact',sans-serif;line-height:.9;letter-spacing:-.01em;
 background:linear-gradient(180deg,#fff 0%,#f3dfb3 60%,var(--gold) 100%);-webkit-background-clip:text;color:transparent}
.bar{height:6px;background:linear-gradient(90deg,var(--gold),#fff3d6);border-radius:3px;transform-origin:left center}
.claim{font-weight:600;line-height:1.25;color:#f2efe8}
.brand{position:absolute;color:rgba(255,255,255,.55);letter-spacing:.2em;font-weight:600;text-transform:uppercase}
.item{display:flex;align-items:center;gap:.7em;font-weight:700;color:#f6f2ea;line-height:1.15}
.dot{flex:none;display:flex;align-items:center;justify-content:center;border-radius:50%;
 background:var(--gold);color:var(--ink);font-family:'Anton','Impact',sans-serif}
"""


def _page(card_id, w, h, body, script):
    return f"""<!doctype html>
<html><head><meta charset="utf-8">

<style>{_STYLE} #stage{{width:{w}px;height:{h}px}}</style></head>
<body>
<div id="stage" data-composition-id="{card_id}" data-start="0" data-width="{w}" data-height="{h}">
{body}
<script src="gsap.min.js"></script>
<script>
const tl = gsap.timeline({{paused: true}});
{script}
window.__timelines = window.__timelines || {{}};
window.__timelines["{card_id}"] = tl;
</script>
</div></body></html>"""


def _clip(inner, cls="", style="", duration=CARD_SECONDS):
    return (f'<div class="clip {cls}" data-start="0" data-duration="{duration}" '
            f'data-track-index="0" style="{style}">{inner}</div>')


def stat_html(card_id, w, h, value, unit, claim, brand):
    vertical = h > w
    s = w / 1080 if vertical else h / 1080           # scale relative to 1080 short side
    top = int(h * (0.24 if vertical else 0.16))
    digits = value.lstrip("$€£").replace(",", "")
    prefix = value[:len(value) - len(value.lstrip("$€£"))]
    decimals = len(digits.split(".")[1]) if "." in digits else 0
    num_size = int((340 if len(value + unit) <= 5 else 260) * s)
    body = _clip(
        f'<div class="glow" style="width:{int(900*s)}px;height:{int(900*s)}px;left:50%;top:{int(top+150*s)}px;'
        f'margin-left:-{int(450*s)}px;opacity:.35" id="glow"></div>'
        f'<div style="position:absolute;left:0;right:0;top:{top}px;text-align:center;padding:0 {int(80*s)}px">'
        f'<div class="kicker" id="kick" style="font-size:{int(34*s)}px">The number</div>'
        f'<div class="num" id="num" style="font-size:{num_size}px;margin-top:{int(30*s)}px">'
        f'{html.escape(prefix)}<span id="val">0</span>{html.escape(unit)}</div>'
        f'<div class="bar" id="bar" style="width:{int(260*s)}px;margin:{int(36*s)}px auto 0"></div>'
        f'<div class="claim" id="claim" style="font-size:{int(60*s)}px;margin-top:{int(44*s)}px">'
        f'{html.escape(claim)}</div></div>'
        f'<div class="brand" style="font-size:{int(26*s)}px;left:0;right:0;text-align:center;'
        f'top:{int(top - 90*s)}px">{html.escape(brand)}</div>',
        style="position:absolute;inset:0")
    target = float(digits)
    script = f"""
const counter = {{v: 0}};
const fmt = v => v.toLocaleString('en-US', {{minimumFractionDigits: {decimals}, maximumFractionDigits: {decimals}}});
tl.from("#kick", {{y: 30, opacity: 0, duration: 0.5, ease: "power3.out"}}, 0.1)
  .from("#num", {{scale: 0.6, opacity: 0, duration: 0.7, ease: "back.out(1.6)"}}, 0.25)
  .to(counter, {{v: {target}, duration: 1.4, ease: "power2.out",
     onUpdate: () => {{ document.getElementById("val").textContent = fmt(counter.v); }}}}, 0.25)
  .from("#bar", {{scaleX: 0, duration: 0.6, ease: "power3.inOut"}}, 0.9)
  .from("#claim", {{y: 40, opacity: 0, duration: 0.6, ease: "power3.out"}}, 1.2)
  .to("#num", {{scale: 1.04, duration: {CARD_SECONDS - 1.6}, ease: "none"}}, 1.6)
  .to("#glow", {{opacity: 0.55, scale: 1.15, duration: {CARD_SECONDS}, ease: "sine.inOut"}}, 0);
document.getElementById("val").textContent = fmt(0);
"""
    return _page(card_id, w, h, body, script)


def points_html(card_id, w, h, points, brand):
    vertical = h > w
    s = w / 1080 if vertical else h / 1080
    top = int(h * (0.22 if vertical else 0.14))
    items = "".join(
        f'<div class="item" id="p{i}" style="font-size:{int(68*s)}px;margin-top:{int(60*s)}px">'
        f'<span class="dot" style="width:{int(96*s)}px;height:{int(96*s)}px;font-size:{int(54*s)}px">{i + 1}</span>'
        f'<span>{html.escape(p)}</span></div>' for i, p in enumerate(points))
    body = _clip(
        f'<div class="glow" style="width:{int(800*s)}px;height:{int(800*s)}px;left:-{int(200*s)}px;'
        f'top:{int(top)}px;opacity:.3" id="glow"></div>'
        f'<div style="position:absolute;left:{int(90*s)}px;right:{int(90*s)}px;top:{top}px">'
        f'<div class="brand" style="position:static;font-size:{int(26*s)}px">{html.escape(brand)}</div>'
        f'<div class="kicker" id="kick" style="font-size:{int(46*s)}px;margin-top:{int(24*s)}px">The breakdown</div>'
        f'<div class="bar" id="bar" style="width:{int(220*s)}px;margin-top:{int(24*s)}px"></div>'
        f'{items}</div>',
        style="position:absolute;inset:0")
    script = """
tl.from("#kick", {y: 30, opacity: 0, duration: 0.5, ease: "power3.out"}, 0.1)
  .from("#bar", {scaleX: 0, duration: 0.6, ease: "power3.inOut"}, 0.3)
""" + "".join(
        f'  .from("#p{i}", {{x: -60, opacity: 0, duration: 0.6, ease: "power3.out"}}, {0.7 + i * 0.9:.1f})\n'
        for i in range(len(points))) + f"""  .to("#glow", {{x: 120, opacity: 0.5, duration: {CARD_SECONDS}, ease: "sine.inOut"}}, 0);
"""
    return _page(card_id, w, h, body, script)


def motion_scene_html(card_id, w, h, scene_type, headline, query, seed=0):
    """Create a fully animated, text-free visual metaphor tied to the scene topic.

    Query/headline values are used only to select the visual family. They are never
    rendered, so brand names, filler labels, search phrases, and unrelated text
    cannot leak into the video. Narration captions remain the only text overlay.
    """
    vertical = h > w
    scale = min(w, h) / 1080
    palettes = (
        ("#071321", "#123B52", "#53D8D0"),
        ("#130D1D", "#3B1B44", "#F0A4D5"),
        ("#0A1A18", "#124C42", "#8DE5A5"),
        ("#1D150A", "#4C3214", "#FFD17C"),
        ("#11142B", "#282B63", "#9DB7FF"),
        ("#1A1010", "#51251F", "#FF9D72"),
    )
    background, mid, accent = palettes[seed % len(palettes)]
    context = " ".join((str(query or ""), str(scene_type or ""))).casefold()

    if any(word in context for word in ("music", "song", "audio", "album", "artist", "concert", "sound")):
        theme = "music"
    elif any(word in context for word in ("football", "soccer", "basketball", "sport", "stadium", "match", "athlete")):
        theme = "sports"
    elif any(word in context for word in ("money", "market", "finance", "stock", "revenue", "economy", "price")):
        theme = "finance"
    elif any(word in context for word in ("forest", "wildlife", "nature", "ocean", "climate", "animal", "plant")):
        theme = "nature"
    elif any(word in context for word in ("technology", "software", "computer", "data", "robot", "artificial intelligence", "server", "digital")):
        theme = "technology"
    else:
        theme = "cinematic"

    bars = "".join(
        f'<i class="wave-bar" style="--bar:{18 + ((i * 17 + seed * 11) % 82)}%;--i:{i};"></i>'
        for i in range(40)
    )
    nodes = "".join(
        f'<i class="node" style="--x:{8 + ((i * 23 + seed * 7) % 84)}%;'
        f'--y:{10 + ((i * 31 + seed * 11) % 78)}%;--delay:{(i % 7) * 0.17}s;"></i>'
        for i in range(12)
    )
    finance_bars = "".join(
        f'<i class="finance-bar" style="--bar:{22 + ((i * 19 + seed * 13) % 70)}%;--i:{i};"></i>'
        for i in range(12)
    )
    leaves = "".join(
        f'<i class="leaf" style="--x:{10 + ((i * 19 + seed * 5) % 82)}%;'
        f'--y:{15 + ((i * 29 + seed * 9) % 70)}%;--r:{(i * 37 + seed * 13) % 170 - 85}deg;'
        f'--delay:{(i % 6) * 0.23}s;"></i>'
        for i in range(14)
    )

    if theme == "music":
        visual = (
            '<div class="music-glow"></div>'
            '<div class="vinyl" id="vinyl"><i class="groove groove-a"></i>'
            '<i class="groove groove-b"></i><i class="vinyl-core"></i></div>'
            '<div class="tonearm" id="tonearm"><i></i></div>'
            f'<div class="waveform" id="waveform">{bars}</div>'
            '<div class="sound-ring ring-a"></div><div class="sound-ring ring-b"></div>'
        )
        motion_script = f"""
tl.to("#vinyl", {{rotation: 360, duration: 7, repeat: -1, ease: "none"}}, 0)
  .to("#tonearm", {{rotation: -5, duration: 3.5, yoyo: true, repeat: -1, ease: "sine.inOut"}}, 0)
  .to(".wave-bar", {{scaleY: 0.16, duration: 0.42, stagger: 0.035, yoyo: true, repeat: -1, ease: "sine.inOut"}}, 0)
  .to(".sound-ring", {{scale: 1.25, opacity: 0, duration: 2.8, stagger: 1.4, repeat: -1, ease: "power1.out"}}, 0);
"""
    elif theme == "sports":
        visual = (
            '<div class="stadium-glow"></div><div class="stadium-bowl"></div>'
            '<div class="field"><i class="field-mid"></i><i class="field-circle"></i>'
            '<i class="field-box field-box-a"></i><i class="field-box field-box-b"></i></div>'
            '<div class="spotlight light-a"></div><div class="spotlight light-b"></div>'
            '<div class="sport-ball" id="sport-ball"></div>'
        )
        motion_script = """
tl.to(".light-a", {x: 160, rotation: 8, duration: 5, repeat: -1, yoyo: true, ease: "sine.inOut"}, 0)
  .to(".light-b", {x: -140, rotation: -8, duration: 6, repeat: -1, yoyo: true, ease: "sine.inOut"}, 0)
  .to("#sport-ball", {x: 360, y: -95, rotation: 720, duration: 2.8, repeat: -1, yoyo: true, ease: "power1.inOut"}, 0);
"""
    elif theme == "finance":
        visual = (
            '<div class="chart-grid"></div>'
            f'<div class="finance-bars" id="finance-bars">{finance_bars}</div>'
            '<svg class="trend" viewBox="0 0 1000 420" preserveAspectRatio="none">'
            '<path d="M20 350 C130 320 140 240 250 265 S390 315 475 210 S610 240 700 130 S860 165 980 35" />'
            '</svg><div class="chart-orb"></div>'
        )
        motion_script = """
tl.from(".finance-bar", {scaleY: 0.02, stagger: 0.075, duration: 0.9, transformOrigin: "bottom", ease: "power3.out"}, 0)
  .to(".finance-bar", {scaleY: 0.62, stagger: 0.11, duration: 1.35, yoyo: true, repeat: -1, transformOrigin: "bottom", ease: "sine.inOut"}, 1)
  .to(".trend path", {strokeDashoffset: 0, duration: 5.5, repeat: -1, yoyo: true, ease: "sine.inOut"}, 0)
  .to(".chart-orb", {x: 450, y: -90, duration: 7, repeat: -1, yoyo: true, ease: "sine.inOut"}, 0);
"""
    elif theme == "nature":
        visual = (
            '<div class="sun"></div><div class="horizon"></div>'
            '<div class="mountain mountain-a"></div><div class="mountain mountain-b"></div>'
            f'<div class="leaves" id="leaves">{leaves}</div>'
            '<div class="water"></div>'
        )
        motion_script = """
tl.to(".sun", {y: -45, scale: 1.12, duration: 8, repeat: -1, yoyo: true, ease: "sine.inOut"}, 0)
  .to(".leaf", {x: 80, y: -45, rotation: 35, duration: 5, stagger: 0.25, repeat: -1, yoyo: true, ease: "sine.inOut"}, 0)
  .to(".water", {backgroundPositionX: "100%", duration: 6, repeat: -1, yoyo: true, ease: "none"}, 0);
"""
    elif theme == "technology":
        visual = (
            '<div class="tech-grid"></div><div class="orbit orbit-a"></div>'
            '<div class="orbit orbit-b"></div>'
            f'<div class="network" id="network">{nodes}</div>'
            '<div class="pulse-core"></div><div class="data-beam"></div>'
        )
        motion_script = """
tl.to(".orbit-a", {rotation: 360, duration: 12, repeat: -1, ease: "none"}, 0)
  .to(".orbit-b", {rotation: -360, duration: 17, repeat: -1, ease: "none"}, 0)
  .to(".node", {scale: 1.75, opacity: 0.25, duration: 1.25, stagger: 0.18, repeat: -1, yoyo: true, ease: "sine.inOut"}, 0)
  .to(".pulse-core", {scale: 1.35, opacity: 0.35, duration: 2.4, repeat: -1, yoyo: true, ease: "sine.inOut"}, 0)
  .to(".data-beam", {x: 900, opacity: 0.1, duration: 3.6, repeat: -1, ease: "none"}, 0);
"""
    else:
        visual = (
            '<div class="cinema-grid"></div><div class="cinema-glow"></div>'
            '<div class="orbit orbit-a"></div><div class="orbit orbit-b"></div>'
            f'<div class="network" id="network">{nodes}</div>'
            '<div class="pulse-core"></div><div class="scan-line"></div>'
        )
        motion_script = """
tl.to(".orbit-a", {rotation: 360, duration: 14, repeat: -1, ease: "none"}, 0)
  .to(".orbit-b", {rotation: -360, duration: 19, repeat: -1, ease: "none"}, 0)
  .to(".node", {scale: 1.7, opacity: 0.2, duration: 1.4, stagger: 0.2, repeat: -1, yoyo: true, ease: "sine.inOut"}, 0)
  .to(".pulse-core", {scale: 1.4, opacity: 0.3, duration: 2.8, repeat: -1, yoyo: true, ease: "sine.inOut"}, 0)
  .to(".scan-line", {y: HEIGHT, duration: 7, repeat: -1, ease: "none"}, 0);
""".replace("HEIGHT", str(h))

    css = f"""
    #stage{{overflow:hidden;background:radial-gradient(ellipse at 68% 42%,{mid} 0%,{background} 54%,#03060B 100%);}}
    .music-glow,.stadium-glow,.cinema-glow{{position:absolute;width:75%;height:75%;left:25%;top:12%;border-radius:50%;background:radial-gradient(circle,{accent}55,transparent 70%);filter:blur({int(55*scale)}px);}}
    .vinyl{{position:absolute;width:{int(680*scale)}px;height:{int(680*scale)}px;left:55%;top:49%;margin:-{int(340*scale)}px 0 0 -{int(340*scale)}px;border-radius:50%;background:repeating-radial-gradient(circle,#080A10 0px,#080A10 {max(2,int(5*scale))}px,#252A36 {max(3,int(7*scale))}px);box-shadow:0 0 85px {accent}66,inset 0 0 40px #000;}}
    .groove{{position:absolute;inset:17%;border:2px solid {accent}55;border-radius:50%;}}
    .groove-b{{inset:31%;border-color:#FFFFFF33;}}
    .vinyl-core{{position:absolute;width:18%;height:18%;left:41%;top:41%;border-radius:50%;background:radial-gradient(circle,#F8F8F8 0 7%,{accent} 8% 34%,#111827 35% 100%);}}
    .tonearm{{position:absolute;width:{int(420*scale)}px;height:{max(8,int(12*scale))}px;left:62%;top:21%;background:linear-gradient(90deg,#D7E1EE,{accent});border-radius:99px;transform-origin:12% 50%;transform:rotate(25deg);box-shadow:0 0 24px {accent}88;}}
    .tonearm i{{position:absolute;right:-{int(20*scale)}px;top:-{int(7*scale)}px;width:{int(32*scale)}px;height:{int(28*scale)}px;border-radius:5px;background:#D7E1EE;}}
    .waveform{{position:absolute;left:6%;right:6%;bottom:14%;height:24%;display:flex;align-items:center;justify-content:center;gap:{max(3,int(5*scale))}px;}}
    .wave-bar{{flex:1;max-width:{int(17*scale)}px;height:var(--bar);border-radius:99px;background:linear-gradient(180deg,#FFFFFF,{accent});box-shadow:0 0 16px {accent}66;transform:scaleY(.45);}}
    .sound-ring{{position:absolute;left:55%;top:49%;width:70%;height:70%;margin:-35% 0 0 -35%;border:2px solid {accent}99;border-radius:50%;opacity:0;}}
    .sound-ring.ring-b{{width:92%;height:92%;margin:-46% 0 0 -46%;}}
    .stadium-bowl{{position:absolute;left:5%;top:18%;width:90%;height:75%;border:4px solid {accent}77;border-bottom:0;border-radius:50% 50% 0 0;box-shadow:0 -30px 80px {accent}22;}}
    .field{{position:absolute;left:9%;right:9%;bottom:12%;height:30%;border:4px solid #FFFFFF88;border-radius:4%;background:linear-gradient(110deg,#0B513E,{mid});box-shadow:0 0 70px {accent}33;}}
    .field-mid{{position:absolute;left:50%;top:0;bottom:0;border-left:3px solid #FFFFFF88;}}
    .field-circle{{position:absolute;width:22%;height:60%;left:39%;top:20%;border:3px solid #FFFFFF88;border-radius:50%;}}
    .field-box{{position:absolute;top:24%;height:52%;width:13%;border:3px solid #FFFFFF88;}}
    .field-box-a{{left:0;border-left:0;}} .field-box-b{{right:0;border-right:0;}}
    .spotlight{{position:absolute;top:-18%;width:40%;height:80%;background:linear-gradient(180deg,#FFFFFF55,transparent);filter:blur(18px);transform-origin:top center;}}
    .light-a{{left:8%;transform:rotate(18deg);}} .light-b{{right:8%;transform:rotate(-18deg);}}
    .sport-ball{{position:absolute;left:47%;top:47%;width:{int(74*scale)}px;height:{int(74*scale)}px;border-radius:50%;background:radial-gradient(circle at 35% 30%,#FFFFFF,#B8C4D2 50%,#263449 100%);box-shadow:0 12px 35px #0009;}}
    .chart-grid,.tech-grid,.cinema-grid{{position:absolute;inset:0;opacity:.24;background-image:linear-gradient(#FFFFFF22 1px,transparent 1px),linear-gradient(90deg,#FFFFFF22 1px,transparent 1px);background-size:{int(72*scale)}px {int(72*scale)}px;}}
    .finance-bars{{position:absolute;left:8%;right:8%;bottom:13%;height:54%;display:flex;align-items:flex-end;justify-content:space-around;gap:{int(18*scale)}px;}}
    .finance-bar{{flex:1;height:var(--bar);max-width:{int(70*scale)}px;transform:scaleY(.05);transform-origin:bottom;border-radius:{int(8*scale)}px {int(8*scale)}px 0 0;background:linear-gradient(180deg,{accent},#FFFFFF22);box-shadow:0 0 30px {accent}44;}}
    .trend{{position:absolute;left:7%;top:14%;width:86%;height:63%;overflow:visible;}}
    .trend path{{fill:none;stroke:#FFFFFF;stroke-width:7;stroke-linecap:round;stroke-dasharray:2600;stroke-dashoffset:2600;filter:drop-shadow(0 0 13px {accent});}}
    .chart-orb,.sun{{position:absolute;width:{int(120*scale)}px;height:{int(120*scale)}px;left:15%;top:16%;border-radius:50%;background:radial-gradient(circle,#FFFFFF,{accent}66,transparent 72%);}}
    .sun{{width:{int(240*scale)}px;height:{int(240*scale)}px;left:68%;top:10%;box-shadow:0 0 90px {accent}55;}}
    .horizon{{position:absolute;left:0;right:0;bottom:26%;height:2px;background:linear-gradient(90deg,transparent,#FFFFFFAA,transparent);}}
    .mountain{{position:absolute;bottom:24%;width:75%;height:42%;background:linear-gradient(135deg,{mid},{background});clip-path:polygon(0 100%,50% 0,100% 100%);}}
    .mountain-a{{left:-8%;}} .mountain-b{{right:-18%;height:34%;width:68%;opacity:.8;}}
    .water{{position:absolute;left:0;right:0;bottom:0;height:26%;background:repeating-linear-gradient(0deg,{accent}00 0 12px,{accent}66 13px 15px);background-size:100% 40px;}}
    .leaves{{position:absolute;inset:0;}}
    .leaf{{position:absolute;left:var(--x);top:var(--y);width:{int(88*scale)}px;height:{int(34*scale)}px;border-radius:100% 0 100% 0;background:linear-gradient(130deg,{accent},#FFFFFF33);box-shadow:0 0 25px {accent}44;transform:rotate(var(--r));}}
    .orbit{{position:absolute;left:52%;top:48%;width:65%;height:65%;margin:-32.5% 0 0 -32.5%;border:2px solid {accent}88;border-radius:50%;box-shadow:0 0 60px {accent}22;}}
    .orbit-b{{width:45%;height:82%;margin:-41% 0 0 -22.5%;border-color:#FFFFFF66;}}
    .network{{position:absolute;inset:0;}}
    .node{{position:absolute;left:var(--x);top:var(--y);width:{int(18*scale)}px;height:{int(18*scale)}px;border-radius:50%;background:{accent};box-shadow:0 0 28px {accent};}}
    .pulse-core{{position:absolute;left:52%;top:48%;width:{int(210*scale)}px;height:{int(210*scale)}px;margin:-{int(105*scale)}px 0 0 -{int(105*scale)}px;border:5px solid {accent};border-radius:50%;box-shadow:0 0 70px {accent}88;}}
    .data-beam,.scan-line{{position:absolute;left:-35%;top:0;bottom:0;width:12px;background:linear-gradient(180deg,transparent,#FFFFFF,{accent},transparent);box-shadow:0 0 35px {accent};}}
    """
    body = _clip(
        f'<style>{css}</style>{visual}',
        style="position:absolute;inset:0",
        duration=CARD_SECONDS,
    )
    return _page(card_id, w, h, body, motion_script)

def render_motion_scene(index, meta, target_w, target_h, variant, context_title="", render_nonce=""):
    """Render a genuinely animated, unbranded scene to replace a still-image fallback."""
    scene_type = str((meta or {}).get("scene_type") or "EXPLAIN")
    narration_beat = str((meta or {}).get("beat") or "").strip()
    query = str((meta or {}).get("broll") or (meta or {}).get("fallback") or context_title or "")
    headline = narration_beat or query or context_title or "The story behind the change"
    seed_text = "|".join((variant, str(index), scene_type, headline, query, context_title, str(render_nonce)))
    seed = int(__import__("hashlib").sha256(seed_text.encode("utf-8")).hexdigest()[:8], 16)
    card_id = f"{variant}_motion_scene_{index}_{seed:08x}"
    page = motion_scene_html(card_id, target_w, target_h, scene_type, headline, query, seed)
    output = OUT / f"motion_{variant}_{index:02d}_{seed:08x}.mp4"
    return render_card(card_id, page, output)


# ---------- 3. render ----------
def _cli():
    exe = HF_DIR / "node_modules" / ".bin" / "hyperframes"
    return exe if exe.exists() else None


def render_card(card_id, page_html, out_path):
    """Render one composition to MP4 with the HyperFrames CLI. Returns out_path or None."""
    cli = _cli()
    if cli is None:
        log("motion cards: HyperFrames not set up (.hyperframes missing)")
        return None
    project = OUT / f"_card_{card_id}"
    shutil.rmtree(project, ignore_errors=True)
    project.mkdir(parents=True)
    gsap_bundle = HF_DIR / "node_modules" / "gsap" / "dist" / "gsap.min.js"
    if not gsap_bundle.is_file():
        log("motion cards: local GSAP bundle is missing; refusing a non-animated card render")
        return None
    shutil.copy2(gsap_bundle, project / "gsap.min.js")
    (project / "index.html").write_text(page_html, encoding="utf-8")
    cmd = [str(cli), "render", "-c", "index.html", "-o", str(out_path)]
    r = subprocess.run(cmd, cwd=project, capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not out_path.exists() or out_path.stat().st_size < 10000:
        log(f"motion card {card_id} failed (rc={r.returncode}): "
            f"{((r.stderr or '') + (r.stdout or ''))[-600:]}")
        return None
    log(f"motion card {card_id} -> {out_path.name}")
    return out_path


def apply_cards(script, cfg, assets, variant):
    """Replace up to `max_stat_cards` DATA scenes with stat cards and the PAYOFF scene
    with a key-points card. `assets` is [(path, meta)] from fetch_scene_assets."""
    mc = cfg.get("motion_cards", {})
    if not mc.get("enabled") or not assets:
        return assets
    size = cfg["video"][variant]
    w, h = size["w"], size["h"]
    brand = mc.get("brand", "")
    segments = _segments(script.get("narration", ""), len(assets))
    out = list(assets)
    stats_left = int(mc.get("max_stat_cards", 2))
    for i, (asset, meta) in enumerate(assets):
        kind = (meta or {}).get("scene_type")
        page = None
        if kind == "DATA" and stats_left > 0:
            stat = find_stat(segments[i])
            if stat:
                page = stat_html(f"stat{i}", w, h, *stat, brand)
                stats_left -= 1
        elif kind == "PAYOFF" and mc.get("key_points", True):
            points = key_points(_post_markdown(script["post"]))
            if points:
                page = points_html(f"points{i}", w, h, points, brand)
        if page is None:
            if kind in ("DATA", "PAYOFF"):
                log(f"motion cards: scene {i} [{kind}] has no usable stat/headings -> stock clip")
            continue
        card = render_card(f"{variant}_{i}", page, OUT / f"card_{variant}_{i:02d}.mp4")
        if card:
            out[i] = (card, dict(meta or {}, card=True, motion_graphic_card=True))
    return out


if __name__ == "__main__":
    import sys
    if sys.argv[1:] != ["--sample"]:
        sys.exit("usage: python scripts/motion_cards.py --sample")
    for name, (w, h) in {"9x16": (1080, 1920), "16x9": (1920, 1080)}.items():
        render_card(f"sample_stat_{name}", stat_html(f"s{name}", w, h, "72", "%",
                    "of companies now use AI agents every day", ""),
                    OUT / f"sample_stat_{name}.mp4")
        render_card(f"sample_points_{name}", points_html(f"p{name}", w, h,
                    ["Agents now run whole workflows", "Costs dropped 10x in a year",
                     "Start with one repeatable task"], "astrotobby"),
                    OUT / f"sample_points_{name}.mp4")
