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
    """Create an unbranded, topic-specific kinetic graphic with motion across the full clip."""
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
    text = " ".join((headline or query or "The story behind the change").split())[:100]
    query = " ".join((query or "").split())[:110]
    words = re.findall(r"[A-Za-z0-9][A-Za-z0-9'-]{2,}", query or text)
    chips = list(dict.fromkeys(words))[:4]
    chips_html = "".join(
        f'<span class="chip" id="chip{i}">{html.escape(word.upper())}</span>'
        for i, word in enumerate(chips)
    )
    nodes = "".join(
        f'<span class="node" id="node{i}" style="left:{12 + ((i * 23 + seed * 7) % 78)}%;'
        f'top:{12 + ((i * 31 + seed * 11) % 72)}%;background:{accent};"></span>'
        for i in range(8)
    )
    bars = "".join(
        f'<span class="bar" id="bar{i}" style="height:{25 + ((i * 19 + seed * 13) % 72)}%;'
        f'background:{accent};"></span>'
        for i in range(7)
    )
    title_size = int((92 if vertical else 78) * scale)
    label_size = int(25 * scale)
    top = int((255 if vertical else 220) * scale)
    css = f"""
    #stage{{background:radial-gradient(100% 100% at 70% 30%,{mid} 0%,{background} 58%,#04070C 100%);}}
    .grid{{position:absolute;inset:-15%;opacity:.22;background-image:linear-gradient(rgba(255,255,255,.13) 1px,transparent 1px),linear-gradient(90deg,rgba(255,255,255,.13) 1px,transparent 1px);background-size:{int(70*scale)}px {int(70*scale)}px;transform:perspective(900px) rotateX(58deg) scale(1.3);}}
    .orb{{position:absolute;width:{int(780*scale)}px;height:{int(780*scale)}px;left:65%;top:47%;margin:-{int(390*scale)}px 0 0 -{int(390*scale)}px;border-radius:50%;background:radial-gradient(circle,{accent}66,transparent 68%);filter:blur({int(42*scale)}px);}}
    .ring{{position:absolute;width:{int(520*scale)}px;height:{int(520*scale)}px;left:64%;top:49%;margin:-{int(260*scale)}px 0 0 -{int(260*scale)}px;border:{max(2,int(4*scale))}px solid {accent}88;border-radius:50%;box-shadow:0 0 50px {accent}44;}}
    .ring:before,.ring:after{{content:"";position:absolute;inset:13%;border:2px solid {accent}55;border-radius:50%;}}
    .ring:after{{inset:30%;border-style:dashed;}}
    .node{{position:absolute;width:{int(17*scale)}px;height:{int(17*scale)}px;border-radius:50%;box-shadow:0 0 24px {accent};}}
    .copy{{position:absolute;left:{int(88*scale)}px;right:{int(88*scale)}px;top:{top}px;z-index:5;}}
    .tag{{font:700 {label_size}px/1.2 Arial,sans-serif;letter-spacing:.28em;color:{accent};text-transform:uppercase;}}
    .headline{{margin-top:{int(28*scale)}px;max-width:{int((850 if vertical else 1190)*scale)}px;font:800 {title_size}px/.98 Arial,sans-serif;letter-spacing:-.045em;color:#F7FAFF;text-shadow:0 8px 50px rgba(0,0,0,.45);}}
    .sub{{margin-top:{int(30*scale)}px;max-width:{int(820*scale)}px;font:600 {int(30*scale)}px/1.35 Arial,sans-serif;color:#C2D5E3;opacity:.92;}}
    .chips{{display:flex;flex-wrap:wrap;gap:{int(12*scale)}px;margin-top:{int(34*scale)}px;max-width:{int(900*scale)}px;}}
    .chip{{padding:{int(12*scale)}px {int(20*scale)}px;border:1px solid {accent}88;border-radius:999px;background:rgba(4,12,23,.58);font:700 {int(19*scale)}px/1 Arial,sans-serif;letter-spacing:.12em;color:#EAFBFF;}}
    .bars{{position:absolute;right:{int(110*scale)}px;bottom:{int(180*scale)}px;height:{int(240*scale)}px;display:flex;align-items:flex-end;gap:{int(15*scale)}px;opacity:.8;}}
    .bar{{width:{int(28*scale)}px;border-radius:99px 99px 6px 6px;transform-origin:bottom center;box-shadow:0 0 24px {accent}66;}}
    .track{{position:absolute;left:{int(90*scale)}px;right:{int(90*scale)}px;bottom:{int(112*scale)}px;height:3px;background:linear-gradient(90deg,transparent,{accent},#fff,transparent);opacity:.8;}}
    .progress{{position:absolute;left:0;top:-2px;width:100%;height:7px;background:{accent};transform:scaleX(0);transform-origin:left;box-shadow:0 0 18px {accent};}}
    .scan{{position:absolute;left:0;right:0;height:3px;top:-6px;background:linear-gradient(90deg,transparent,#fff,{accent},transparent);opacity:.85;}}
    """
    scene_type = re.sub(r"[^A-Z ]", "", (scene_type or "EXPLAIN").upper())[:18]
    body = _clip(
        f'<style>{css}</style><div class="grid" id="grid"></div>'
        f'<div class="orb" id="orb"></div><div class="ring" id="ring"></div>{nodes}'
        f'<div class="copy"><div class="tag" id="tag">{html.escape(scene_type or "EXPLAIN")}</div>'
        f'<div class="headline" id="headline">{html.escape(text)}</div>'
        f'<div class="sub" id="sub">{html.escape(query)}</div>'
        f'<div class="chips">{chips_html}</div></div>'
        f'<div class="bars">{bars}</div><div class="track"><div class="progress" id="progress"></div></div>'
        f'<div class="scan" id="scan"></div>',
        style="position:absolute;inset:0", duration=CARD_SECONDS,
    )
    script = f"""
tl.from("#tag", {{y: 34, opacity: 0, duration: 0.55, ease: "power3.out"}}, 0.1)
  .from("#headline", {{x: -90, opacity: 0, duration: 0.8, ease: "power4.out"}}, 0.35)
  .from("#sub", {{y: 28, opacity: 0, duration: 0.65, ease: "power3.out"}}, 0.75)
  .from(".chip", {{y: 24, opacity: 0, stagger: 0.13, duration: 0.45, ease: "power3.out"}}, 1.0)
  .from(".node", {{scale: 0, opacity: 0, stagger: 0.12, duration: 0.5, ease: "back.out(1.7)"}}, 0.5)
  .from(".bar", {{scaleY: 0.08, stagger: 0.12, duration: 0.85, ease: "power3.out"}}, 1.1)
  .to("#ring", {{rotation: 360, duration: {CARD_SECONDS}, ease: "none"}}, 0)
  .to("#grid", {{x: {int(55*scale)}, y: {-int(35*scale)}, duration: {CARD_SECONDS}, ease: "none"}}, 0)
  .to("#orb", {{x: {int(120*scale)}, y: {-int(70*scale)}, scale: 1.22, duration: 9, repeat: 1, yoyo: true, ease: "sine.inOut"}}, 0)
  .to(".node", {{scale: 1.35, opacity: 0.35, duration: 1.7, stagger: 0.22, repeat: 5, yoyo: true, ease: "sine.inOut"}}, 2.4)
  .to(".bar", {{scaleY: 0.62, duration: 1.1, stagger: 0.16, repeat: 7, yoyo: true, ease: "sine.inOut"}}, 2.2)
  .to("#progress", {{scaleX: 1, duration: {CARD_SECONDS - 1.0}, ease: "none"}}, 1.0)
  .to("#scan", {{y: {int(h*1.03)}, duration: 9, repeat: 1, ease: "none"}}, 0);
"""
    return _page(card_id, w, h, body, script)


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
