"""Stage 2: turn the post into a narration script + per-scene image prompts.

Extractive + template based (no paid LLM needed). If ANTHROPIC_API_KEY is set,
Claude rewrites the extractive draft into a spoken voiceover script (same facts,
same hook, re-hook and mid-CTA); any failure keeps the extractive draft.

Usage: python scripts/build_script.py .pipeline/post.json
"""
import argparse
import hashlib
import os
import re

from common import load_config, log, read_json, write_json
from editorial_pacing import sentence_aware_word_slices

# Niche -> (signal words that detect it in the post, curated relevant hashtags).
# Hashtags are chosen to MATCH the content niche instead of dumping a fixed set.
NICHE_TAGS = {
    "ai": (["ai", "a.i", "llm", "gpt", "model", "agent", "machine learning", "neural",
            "prompt", "openai", "anthropic", "claude", "gemini", "chatbot", "inference",
            "multiagent", "multi-agent"],
           ["#AI", "#ArtificialIntelligence", "#MachineLearning", "#LLM", "#AIagents",
            "#GenAI", "#AItools", "#FutureOfAI"]),
    "crypto": (["crypto", "web3", "blockchain", "defi", "gamefi", "nft", "token",
                "ethereum", "bitcoin", "wallet", "dao", "staking", "altcoin"],
               ["#crypto", "#web3", "#blockchain", "#DeFi", "#GameFi", "#NFT",
                "#cryptocurrency", "#CryptoNews"]),
    "dev": (["code", "coding", "developer", "programming", "software", "github",
             "copilot", "framework", "api", "open-source", "open source", "python",
             "javascript", "devtools"],
            ["#coding", "#developer", "#programming", "#softwaredevelopment",
             "#opensource", "#devtools"]),
    "video": (["video", "sora", "reels", "footage", "render", "animation",
               "filmmaking", "veo", "runway", "midjourney"],
              ["#AIvideo", "#contentcreation", "#videomarketing", "#creators"]),
    "automation": (["automation", "automate", "workflow", "no-code", "nocode",
                    "zapier", "make.com", "productivity"],
                   ["#automation", "#nocode", "#productivity", "#AIautomation"]),
    "business": (["startup", "founder", "saas", "marketing", "growth", "revenue",
                  "business", "entrepreneur"],
                 ["#startup", "#SaaS", "#marketing", "#growth", "#entrepreneur"]),
}

_TERM_STOP = set(
    "the a an and or of to in for with on is are be this that it as at by from your "
    "you why what how when where who which 2026 2025 year new best top guide ways "
    "things into about will can your most free secret secretly system real big huge "
    "quietly dominating shifts everything nobody secretly using becoming".split()
)

# ---------------------------------------------------------------------------
# Topic category detection — drives the visual language per post
# ---------------------------------------------------------------------------
# Each category maps to a visual grammar: a set of image-prompt modifiers that
# produce footage matching the post's world, not generic "AI face" stock tropes.
TOPIC_VISUAL_PROFILES = {
    "security": {
        "signals": ["security", "cyber", "threat", "breach", "attack", "vulnerability",
                    "risk", "hack", "malware", "ransomware", "firewall", "encryption"],
        "visual_language": [
            "dark server room with red warning lights, cinematic surveillance aesthetic",
            "digital lock and shield hologram, deep shadow, high contrast",
            "cybersecurity operations center, analysts at screens, dramatic blue light",
            "abstract data breach visualization, red particle streams on black",
            "encrypted data tunnel, glowing green matrix-style, documentary style",
        ],
        "grade": "eq=contrast=1.07:saturation=1.06:brightness=0.03:gamma=1.08,"
                 "colorbalance=rs=0.03:bs=-0.02:rh=0.03:bh=-0.02,"
                 "unsharp=5:5:0.45:5:5:0.0",
    },
    "healthcare": {
        "signals": ["healthcare", "health", "medical", "hospital", "patient", "clinical",
                    "doctor", "diagnosis", "treatment", "pharma", "biotech", "surgery"],
        "visual_language": [
            "modern hospital corridor with soft blue light, clean clinical aesthetic",
            "doctor reviewing AI diagnostic interface, warm professional lighting",
            "medical data visualization on holographic display, teal and white",
            "human hands and technology interface, shallow depth of field, editorial",
            "research laboratory with scientists, cool desaturated documentary style",
        ],
        "grade": "eq=contrast=1.06:saturation=1.04:brightness=0.04:gamma=1.08,"
                 "colorbalance=rs=-0.02:bs=0.03:rh=-0.01:bh=0.02,"
                 "unsharp=5:5:0.45:5:5:0.0",
    },
    "government": {
        "signals": [
            "red cross", "federal property", "federal building", "government property",
            "government", "federal", "congress", "congressional", "democrats", "democrat",
            "senator", "senators", "lawmakers", "president", "white house",
            "general services administration", "GSA", "historic", "landmark",
            "headquarters", "property", "legal", "statutory", "public land",
            "court", "courthouse", "national mall", "Washington DC", "library foundation",
        ],
        "visual_language": [
            "historic federal government building in Washington DC, neoclassical stone facade, documentary architectural photography",
            "American Red Cross headquarters exterior, historic landmark architecture, realistic daylight editorial photograph",
            "United States Capitol exterior with congressional activity, cinematic Washington DC documentary photography",
            "federal courthouse columns and legal documents on a desk, natural editorial lighting",
            "landmarked civic building facade with preservation details, architectural documentary photography",
        ],
        "grade": "eq=contrast=1.06:saturation=1.05:brightness=0.03:gamma=1.07,"
                 "colorbalance=rs=0.01:bs=0.02:rh=0.02:bh=-0.01,"
                 "unsharp=5:5:0.45:5:5:0.0",
    },
    "finance": {
        "signals": ["finance", "payment", "fintech", "banking", "transaction", "revenue",
                    "investment", "trading", "stock", "currency", "crypto", "wallet",
                    "accounting", "invoice", "budget", "financial", "gold", "bullion",
                    "commodity", "commodities", "precious metal", "precious metals",
                    "safe haven", "markets", "market"],
        "visual_language": [
            "trading floor with real-time data screens, warm amber and gold tones",
            "financial data dashboard with charts, sharp editorial photography",
            "hands exchanging digital payment, close-up, warm cinematic light",
            "bank vault or secure server room, deep shadow, gold accent lighting",
            "global financial network visualization, aerial perspective, warm tones",
        ],
        "grade": "eq=contrast=1.06:saturation=1.10:brightness=0.03:gamma=1.07,"
                 "colorbalance=rs=0.03:bs=-0.03:rh=0.04:bh=-0.02,"
                 "unsharp=5:5:0.45:5:5:0.0",
    },
    "automation": {
        "signals": ["automation", "automate", "workflow", "no-code", "nocode",
                    "pipeline", "zapier", "make.com", "productivity", "process",
                    "robotic", "rpa", "orchestration"],
        "visual_language": [
            "ultra-modern neon-lit workstation with floating holographic workflow nodes, cybernetic aesthetic",
            "hyper-realistic robotic hand precisely assembling a glowing AI core, macro cinematic shot",
            "dynamic visualization of data packets flowing through a crystal-clear glass pipeline, 8k resolution",
            "futuristic engineer wearing AR glasses interacting with a complex 3D automation grid, volumetric lighting",
            "stunning bird's-eye view of a fully automated smart city at night, glowing light trails, cinematic drone shot",
        ],
        "grade": "eq=contrast=1.07:saturation=1.09:brightness=0.03:gamma=1.08,"
                 "colorbalance=rs=-0.02:bs=0.02:rh=0.03:bh=-0.02,"
                 "unsharp=5:5:0.45:5:5:0.0",
    },
    "llm_model": {
        "signals": ["llm", "gpt", "claude", "gemini", "model", "language model",
                    "transformer", "neural network", "inference", "training", "weights",
                    "parameter", "benchmark", "multimodal"],
        "visual_language": [
            "breathtaking visualization of a sentient neural galaxy, billions of glowing connections, deep space epic",
            "imposing monolith of a supercomputer bathed in ethereal violet light, steam rising, futuristic tech",
            "ethereal fusion of a human mind and digital code, translucent layers, glowing synapses, masterpiece",
            "vibrant explosion of digital tokens forming a DNA helix, abstract data art, high energy",
            "visionary scientist witnessing the birth of an AGI inside a glowing glass chamber, dramatic lighting",
        ],
        "grade": "eq=contrast=1.06:saturation=1.10:brightness=0.03:gamma=1.08,"
                 "colorbalance=rs=-0.02:bs=0.03:rh=0.03:bh=-0.03,"
                 "unsharp=5:5:0.45:5:5:0.0",
    },
    "entertainment": {
        "signals": [
            "entertainment", "music industry", "record label", "recording studio",
            "music", "artist", "album", "song", "concert", "tour", "singer",
            "producer", "billboard", "latin music", "film", "movie", "actor",
            "television", "streaming", "box office", "cinema", "soundtrack",
            "celebrity", "festival", "music executive",
        ],
        "visual_language": [
            "music producer at a professional recording console, cinematic studio light",
            "artist recording vocals into a studio microphone, documentary photography",
            "live concert crowd and stage lighting, energetic wide shot",
            "music executive meeting inside a modern record label office",
            "film production camera on a professional set, behind-the-scenes editorial",
            "television studio with cameras, presenters and stage lighting",
        ],
        "grade": "eq=contrast=1.06:saturation=1.09:brightness=0.03:gamma=1.07,"
                 "colorbalance=rs=0.02:bs=-0.02:rh=0.03:bh=-0.02,"
                 "unsharp=5:5:0.45:5:5:0.0",
    },
    "infrastructure": {
        "signals": [
            "elevator", "elevators", "lift", "lifts", "escalator", "escalators",
            "mechanic", "mechanics", "technician", "technicians", "apprentice",
            "apprenticeship", "maintenance", "hoistway", "hydraulic cylinder",
            "vertical transport", "building services", "skilled trade", "skilled trades",
            "industrial equipment", "lift engineer",
        ],
        "visual_language": [
            "elevator mechanic inspecting an open lift control panel, documentary photography",
            "technician servicing elevator machinery in a high-rise machine room",
            "close-up of industrial elevator motor, cables and hydraulic components",
            "elevator doors opening inside a modern high-rise building",
            "apprentice lift engineers learning safe maintenance procedures",
        ],
        "grade": "eq=contrast=1.06:saturation=1.04:brightness=0.03:gamma=1.07,"
                 "colorbalance=rs=0.01:bs=-0.01:rh=0.02:bh=-0.02,"
                 "unsharp=5:5:0.45:5:5:0.0",
    },
    "general_ai": {
        "signals": ["ai", "artificial intelligence", "machine learning", "agent",
                    "chatbot", "openai", "anthropic", "deepmind", "algorithm"],
        "visual_language": [
            "futuristic AI research lab with scientists, cinematic documentary style",
            "human and robot collaboration, warm natural light, editorial photography",
            "AI chip close-up with dramatic macro photography, teal-orange grade",
            "city skyline with AI infrastructure overlay, aerial cinematic shot",
            "person interacting with AI interface, shallow depth of field, warm tones",
        ],
        "grade": "eq=contrast=1.06:saturation=1.10:brightness=0.03:gamma=1.08,"
                 "colorbalance=rs=-0.02:bs=0.03:rh=0.03:bh=-0.03,"
                 "unsharp=5:5:0.45:5:5:0.0",
    },
}

# Footage-specific search grammar. Stock-footage search engines respond best to a
# visible subject, action, and setting—not abstract phrases such as "AI disruption".
# Each profile therefore maps common concepts to concrete B-roll queries and supplies
# safe fallbacks that deliberately avoid unrelated scenic filler.
FOOTAGE_BROLL_PROFILES = {
    "security": {
        "fallbacks": ("cybersecurity analyst computer", "data center server room", "computer code security"),
        "matches": (
            (("breach", "attack", "ransomware", "malware", "threat"), "cybersecurity analyst computer"),
            (("password", "encryption", "privacy", "authentication"), "secure data lock computer"),
            (("server", "cloud", "infrastructure"), "data center server room"),
        ),
    },
    "healthcare": {
        "fallbacks": ("doctor reviewing tablet", "medical research laboratory", "hospital technology"),
        "matches": (
            (("doctor", "patient", "clinical", "diagnosis", "treatment"), "doctor reviewing tablet"),
            (("research", "biotech", "pharma", "laboratory"), "medical research laboratory"),
            (("hospital", "healthcare"), "modern hospital corridor"),
        ),
    },
    "government": {
        "fallbacks": (
            "historic federal building Washington DC exterior",
            "historic landmark headquarters exterior",
            "United States Capitol building congressional hearing",
        ),
        "matches": (
            (("red cross", "headquarters"), "American Red Cross headquarters exterior Washington DC"),
            (("GSA", "general services administration", "federal", "government", "agency"),
             "federal government building Washington DC"),
            (("congress", "democrats", "senator", "lawmakers"), "United States Capitol congressional hearing"),
            (("law", "legal", "court", "statutory"), "federal courthouse and legal documents"),
            (("historic", "landmark", "property", "building"), "historic landmark building Washington DC"),
        ),
    },
    "finance": {
        "fallbacks": (
            "commodity trading floor screens",
            "gold bullion bars close up",
            "financial market price charts",
        ),
        "matches": (
            (("gold", "bullion", "precious metal", "precious metals", "safe haven"),
             "gold bullion bars and commodities trading"),
            (("commodity", "commodities", "futures", "mining", "metal prices"),
             "commodities trading floor and market screens"),
            (("stock", "trading", "market", "investment", "investor"),
             "financial market trading floor"),
            (("payment", "transaction", "banking", "wallet"), "digital payment phone"),
            (("revenue", "budget", "invoice", "finance"), "business analytics dashboard"),
        ),
    },
    "automation": {
        "fallbacks": ("business workflow on computer", "software developer laptop", "automated factory robot"),
        "matches": (
            (("workflow", "zapier", "make.com", "orchestration", "pipeline"), "business workflow on computer"),
            (("robot", "robotic", "rpa", "manufacturing"), "automated factory robot"),
            (("productivity", "process", "automate"), "office worker using laptop"),
        ),
    },
    "llm_model": {
        "fallbacks": ("software developer using computer", "data center servers", "computer microchip close up"),
        "matches": (
            (("llm", "gpt", "claude", "gemini", "openai", "anthropic", "model", "prompt"), "software developer using computer"),
            (("training", "inference", "parameter", "benchmark", "compute"), "data center servers"),
            (("chip", "gpu", "hardware", "semiconductor"), "computer microchip close up"),
        ),
    },
    "entertainment": {
        "fallbacks": (
            "music recording studio mixing console",
            "live concert crowd on stage",
            "record label executive office meeting",
        ),
        "matches": (
            (("fashion", "runway", "red carpet", "designer", "couture", "style"),
             "fashion awards red carpet arrivals"),
            (("gotham", "award", "awards", "nomination", "nominee", "winner", "trophy", "ceremony"),
             "film awards ceremony and trophy stage"),
            (("documentary", "non-fiction", "contenders", "screening", "filmmaker", "independent film"),
             "independent film screening and documentary Q&A"),
            (("record label", "music industry", "universal music", "warner music",
              "sony music", "music executive"), "record label executive office"),
            (("singer", "vocalist", "artist", "album", "song", "recording"),
             "singer recording vocals in music studio"),
            (("concert", "tour", "festival", "performance", "stage"),
             "live concert crowd and stage"),
            (("latin music", "reggaeton", "salsa", "bachata", "latin america", "iberia"),
             "latin music concert performance"),
            (("film", "movie", "actor", "director", "cinema", "box office"),
             "film production set with camera crew"),
            (("television", "tv series", "streaming", "soundtrack"),
             "television production studio"),
        ),
    },
    "infrastructure": {
        "fallbacks": (
            "elevator mechanic repairing a lift",
            "elevator machine room control panel",
            "escalator maintenance technician",
        ),
        "matches": (
            (("elevator", "elevators", "lift", "lifts", "escalator", "escalators",
              "hoistway", "vertical transport"), "elevator technician servicing a lift"),
            (("mechanic", "mechanics", "technician", "technicians", "repair",
              "maintenance", "apprenticeship", "apprentice"), "elevator mechanic at work"),
            (("hydraulic", "cylinder", "gearbox", "motor", "machinery", "machine room"),
             "elevator hydraulic machinery and control panel"),
            (("high-rise", "apartment", "building", "residents", "accessibility"),
             "modern elevator inside a high-rise building"),
        ),
    },
    "general_ai": {
        "fallbacks": ("software developer laptop", "technology office team", "data center servers"),
        "matches": (
            (("agent", "chatbot", "assistant", "automation"), "software developer using laptop"),
            (("robot", "robotics"), "industrial robot factory"),
            (("chip", "gpu", "hardware", "server", "cloud"), "data center server room"),
            (("video", "creator", "content", "editing"), "content creator video editing"),
        ),
    },
}

# Film-first fallback profile for biographies and movie/television stories. Music
# remains a separate per-scene focus, selected only when the headline or narration
# beat is actually about music rather than because the article mentions jazz once.
ENTERTAINMENT_FILM_BROLL_PROFILE = {
    "fallbacks": (
        "film production set with camera crew",
        "actor performing a scene on a Western movie set",
        "film director reviewing a scene monitor",
        "movie theater audience watching a classic film",
    ),
    "matches": (
        (("fashion", "runway", "red carpet", "designer", "couture", "style"),
         "fashion awards red carpet arrivals"),
        (("gotham", "award", "awards", "nomination", "nominee", "winner", "trophy", "ceremony"),
         "film awards ceremony and trophy stage"),
        (("documentary", "non-fiction", "contenders", "screening", "filmmaker", "independent film"),
         "independent film screening and documentary Q&A"),
        (("western", "cowboy", "spaghetti western", "rawhide", "horseback"),
         "Western movie set with actors and horses"),
        (("director", "filmmaker", "camera crew", "film set", "cinematographer"),
         "film director and camera crew on movie set"),
        (("actor", "movie star", "film", "movie", "cinema", "box office", "screen role"),
         "film production set with camera crew"),
        (("television", "tv series", "streaming"),
         "television western production studio"),
    ),
}

ENTERTAINMENT_VISUAL_POOLS = {
    "film": (
        "film production camera on a professional set, behind-the-scenes editorial",
        "actor rehearsing a scene on a classic Western film set, documentary photography",
        "film director reviewing a scene monitor on set",
        "cinematographer operating a cinema camera on location",
        "movie theater audience watching a classic film",
        "red carpet movie premiere with press photographers",
        "television Western production set with cast and crew",
        "film editor reviewing footage in a post-production suite",
    ),
    "music": (
        "music producer at a professional recording console, cinematic studio light",
        "artist recording vocals into a studio microphone, documentary photography",
        "live concert crowd and stage lighting, energetic wide shot",
        "music executive meeting inside a modern record label office",
        "jazz pianist performing at a grand piano, documentary photography",
        "music producer mixing a track in a recording studio",
        "singer performing on stage with a live band",
        "concert audience under stage lighting",
    ),
}

# Cross-category concepts take priority when an article names a visible object,
# environment, or real-world application. They directly address the common failure
# mode where an AI article is illustrated by generic mountains or forests.
CONCRETE_FOOTAGE_MATCHES = (
    (("red cross", "red cross headquarters"), "American Red Cross headquarters exterior Washington DC"),
    (("general services administration", "GSA", "federal property", "federal building"),
     "historic federal government building Washington DC"),
    (("historic headquarters", "landmarked property", "historic landmark"),
     "historic landmark building exterior Washington DC"),
    (("congress", "democrats", "senators", "lawmakers"),
     "United States Capitol congressional hearing"),
    (("federal law", "legal challenge", "statutory ownership", "courthouse"),
     "federal courthouse and legal documents"),
    (("gold", "bullion", "precious metal", "precious metals"), "gold bullion bars and commodities trading"),
    (("commodity", "commodities", "futures", "metal prices"), "commodities trading floor and market screens"),
    (("elevator", "elevators", "lift", "lifts", "escalator", "escalators", "hoistway", "vertical transport"), "elevator mechanic servicing a lift"),
    (("hydraulic cylinder", "elevator motor", "lift machinery", "elevator machine room"), "elevator machine room hydraulic components"),
    (("veo", "kling", "runway ml", "runway gen", "luma", "sora", "ai video", "video generator", "text to video"), "AI video generation interface"),
    (("cents per second", "video production pricing", "render cost", "gpu budget", "ai video subscription", "generation credits"), "digital invoice video production pricing"),
    (("smart thermostat", "smart home", "home automation", "intelligent environment"), "smart home thermostat"),
    (("industrial iot", "iot sensor", "factory sensor", "predictive maintenance"), "industrial factory automation"),
    (("supply chain", "warehouse", "logistics", "fulfillment"), "warehouse automation workers"),
    (("autonomous vehicle", "self-driving", "driverless"), "autonomous car road"),
    (("wearable", "smartwatch", "fitness tracker"), "smartwatch health technology"),
    (("renewable energy", "solar", "wind turbine", "power grid"), "renewable energy technology"),
    (("classroom", "student", "education", "teacher"), "student using laptop classroom"),
    (("video editing", "content creator", "creator economy"), "content creator video editing"),
)

# Visually distinct, still on-topic subjects used when a post keeps naming the same
# concept. Without this a 12-scene AI story can request "software developer laptop"
# ten times and the whole video looks like one shot.
FOOTAGE_VARIETY_POOL = (
    "programmer typing code close up", "data center server racks", "computer microchip macro",
    "engineers looking at monitors", "team meeting modern office", "person using smartphone app",
    "robotic arm factory", "analytics dashboard screen", "city skyline night timelapse",
    "hands typing keyboard", "startup team whiteboard", "circuit board close up",
    "woman working on laptop cafe", "network cables server room", "presentation in conference room",
)

# Repeated queries must stay inside the article's subject category. The general
# technology pool is reserved for AI/model stories rather than leaking into culture.
FOOTAGE_VARIETY_POOLS = {
    "government": (
        "US Capitol exterior Washington DC",
        "historic federal office building facade",
        "American Red Cross headquarters exterior",
        "congressional hearing room",
        "federal courthouse columns",
        "historic landmark building restoration",
        "government property records and maps",
        "Washington DC civic architecture near National Mall",
        "legal documents on government desk",
        "Supreme Court exterior Washington DC",
        "White House exterior Washington DC",
        "historic stone institutional building interior",
    ),
    "general_ai": FOOTAGE_VARIETY_POOL,
    "llm_model": FOOTAGE_VARIETY_POOL,
    "entertainment": (
        "red carpet arrivals and press photographers",
        "award ceremony trophy close-up on stage",
        "independent film screening audience",
        "film director reviewing a scene monitor",
        "cinematographer operating a camera on set",
        "actor interview backstage at a premiere",
        "fashion runway show and audience",
        "orchestra performance in a concert hall",
        "live concert stage and audience",
        "film editor working in a post-production suite",
        "movie theater marquee and premiere crowd",
        "documentary film crew filming an interview",
        "costume designer preparing wardrobe backstage",
        "award nominees at a press wall",
        "cinema audience applauding at a screening",
    ),
}

# Scene type modifiers — applied on top of the topic visual language.
# Each type shapes the composition and energy of the image prompt.
SCENE_TYPE_MODIFIERS = {
    "HOOK":      "stunning cinematic reveal, high-speed motion, intense volumetric lighting, 8k masterpiece",
    "ESTABLISH": "breathtaking wide angle, epic world-building, anamorphic lens flares, cinematic depth",
    "EXPLAIN":   "crisp editorial photography, shallow depth of field, elegant composition, professional lighting",
    "TENSION":   "dynamic low angle, sharp shadows, glitch aesthetic, high-energy particle effects",
    "DATA":      "futuristic holographic display, glowing neon elements, ultra-sharp detail, sci-fi interface",
    "PAYOFF":    "glorious cinematic resolution, ethereal light rays, expansive vista, awe-inspiring",
    "CTA":       "sleek minimalist branding, premium typography, bold focus, clean professional finish",
}

# Ken Burns preset tags — passed to generate_video.py via scene metadata.
# The renderer maps these to specific zoompan expressions.
SCENE_TYPE_KENBURNS = {
    "HOOK":      "punch_in",      # hard fast zoom in — maximum energy
    "ESTABLISH": "pull_out",      # slow pull-out — reveals the world
    "EXPLAIN":   "pan_right",     # steady pan — clarity and flow
    "TENSION":   "diagonal",      # fast diagonal push — pattern interrupt
    "DATA":      "static",        # near-static — let the data breathe
    "PAYOFF":    "pull_back",     # slow pull-back — resolution
    "CTA":       "gentle_zoom",   # gentle zoom in — inviting
}

# Scene duration multipliers relative to the base per-scene duration.
SCENE_TYPE_DURATION = {
    "HOOK":      0.60,   # shortest — high energy, fast cut
    "ESTABLISH": 1.00,   # baseline
    "EXPLAIN":   1.10,   # slightly longer — comprehension
    "TENSION":   0.70,   # short — abrupt pattern interrupt
    "DATA":      1.20,   # longer — let the stat land
    "PAYOFF":    1.30,   # longest — breathing room
    "CTA":       1.20,   # longer — let the CTA register
}

# Search modifiers change the visual grammar even when the subject is similar.
# This prevents ten scenes from becoming ten near-identical medium shots of a laptop.
SCENE_SHOT_VARIANTS = {
    "HOOK": "dramatic close-up, fast movement",
    "ESTABLISH": "wide establishing shot, visible environment",
    "EXPLAIN": "over-the-shoulder action, hands interacting with technology",
    "TENSION": "dynamic angle, motion blur, high-energy action",
    "DATA": "crisp screen close-up, readable interface detail",
    "PAYOFF": "human collaboration, confident medium shot",
    "CTA": "clean premium desk shot, deliberate hand movement",
}


def _brandify(term: str) -> str:
    """Turn a word into a hashtag, preserving brand casing (NFT, GameFi, DeFi)."""
    core = re.sub(r"[^A-Za-z0-9]", "", term)
    if not core:
        return ""
    if core.isupper() or any(c.isupper() for c in core[1:]):  # NFT / GameFi / dApp
        return "#" + core
    return "#" + core[0].upper() + core[1:]


def _title_terms(title: str, n: int = 2):
    """A couple of meaningful, specific terms from the headline (casing preserved)."""
    out, seen = [], set()
    for w in re.findall(r"[A-Za-z][A-Za-z0-9]{2,}", title):
        lw = w.lower()
        if lw in _TERM_STOP or lw in seen:
            continue
        seen.add(lw)
        out.append(w)
        if len(out) >= n:
            break
    return out


def relevant_hashtags(post, cfg):
    """Content-matched hashtags: the post's own tags + a couple of specific title
    terms + curated tags for the 1-2 niches the text actually scores on. Falls back
    to config 'base' only if nothing matches."""
    text = (post.get("title", "") + " " + post.get("description", "") + " "
            + (post.get("body", "") or "")[:2000]).lower()
    scored = []
    for niche, (signals, tags) in NICHE_TAGS.items():
        score = sum(text.count(s) for s in signals)
        if score:
            scored.append((score, niche, tags))
    scored.sort(reverse=True)

    out, seen = [], set()

    def add(h):
        h = (h or "").strip()
        if len(h) > 1 and h.lower() not in seen:
            seen.add(h.lower())
            out.append(h)

    for t in (post.get("tags") or []):          # 1) the post's own tags (most relevant)
        add(_brandify(t))
    for kw in _title_terms(post.get("title", "")):  # 2) specific terms from the headline
        add(_brandify(kw))
    for _, _, tags in scored[:2]:               # 3) curated tags for top matched niches
        for h in tags:
            add(h)
    if not out:                                  # 4) nothing matched -> config base
        for h in cfg["hashtags"]["base"]:
            add(h)
    return out[: cfg["hashtags"]["max"]]


def sentences(text: str):
    """Split prose into speakable sentences. Markdown tables, heading runs, HTML
    entities and symbol-soup survive upstream stripping in some posts — TTS would
    read them aloud ('pipe pipe dash dash') — so anything that isn't mostly prose
    is dropped here."""
    text = (text.replace("\x26amp;", "&").replace("\x26#39;", "'")
                .replace("\x26quot;", '"').replace("→", " ").replace("`", ""))
    out = []
    for s in re.split(r"(?<=[.!?])\s+", text):
        s = " ".join(s.split())
        if len(s) <= 25:
            continue
        if s.count("|") >= 2 or "---" in s or s.count("#") > 1:
            continue
        prose = sum(1 for c in s if c.isalpha() or c.isspace() or c in ".,'%$&-()")
        if prose / len(s) < 0.85:
            continue
        out.append(s)
    return out


def keywords(text: str, n=6):
    stop = set("the a an and or of to in for with on is are be this that it as at by from your you".split())
    words = re.findall(r"[A-Za-z][A-Za-z0-9\-]{3,}", text.lower())
    freq = {}
    for w in words:
        if w in stop:
            continue
        freq[w] = freq.get(w, 0) + 1
    return [w for w, _ in sorted(freq.items(), key=lambda kv: -kv[1])[:n]]


# Stripped only when they make the clause ungrammatical. "How" is kept on purpose
# ("how to stake a token" reads fine; "to stake a token" does not).
INTERROGATIVES = ("why ", "what ", "when ", "where ", "who ", "which ",
                  "is ", "are ", "does ", "do ")


def _smart_lower(word: str) -> str:
    """Lower-case normal Title-Case words, but keep ALL-CAPS (NFT) and
    CamelCase / mixed brand tokens (GameFi, DeFi, Web3, dApp) intact."""
    if not word:
        return word
    core = word.strip(".,!?:;")
    if core.isupper():                      # NFT, DAO, API
        return word
    if any(c.isupper() for c in core[1:]):  # GameFi, DeFi, dApp
        return word
    return word.lower()


def clean_topic(title: str) -> str:
    """Turn a headline into a clause that slots into a hook template cleanly.
    'Why GameFi Is Quietly Eating Web2 Gaming' -> 'GameFi is quietly eating web2 gaming'.
    Two-part SEO headlines are cut at '?', ':' or ' — ' so the hook stays punchy:
    'What Is AEO? The 2026 Guide to...' -> 'AEO' (not the whole 20-word title).
    Interrogatives are stripped repeatedly ('What Is X' sheds both 'what' and 'is')."""
    t = title.strip()
    head = re.split(r"[?:]|\s+[—–|]\s+", t, maxsplit=1)[0].strip()
    if len(head.split()) >= 2 or len(t.split()) > 8:
        t = head or t
    t = t.rstrip(" ?.!")
    low = t.lower()
    stripped = True
    while stripped:
        stripped = False
        for q in INTERROGATIVES + ("will ", "can ", "could ", "should "):
            if low.startswith(q) and len(low) > len(q) + 3:
                t = t[len(q):]
                low = t.lower()
                stripped = True
                break
    return " ".join(_smart_lower(w) for w in t.split())


def _specificity(s: str) -> float:
    """Score a sentence by how concrete/quotable it is. Numbers, money, percentages,
    named tools/brands, and comparisons are what stop the scroll; vague filler
    ('in today's fast-paced world...') scores ~0 and gets skipped."""
    score = 0.0
    score += 3.0 * len(re.findall(r"\d[\d,.]*", s))          # numbers / versions / dates
    score += 2.0 * len(re.findall(r"[$%]|\bper cent\b", s))  # money & percentages
    # capitalised tokens mid-sentence = named entities (Claude, TikTok, Make.com)
    words = s.split()
    score += 1.0 * sum(1 for w in words[1:] if w[:1].isupper() and len(w) > 2)
    score += 1.5 * len(re.findall(r"\b(vs\.?|versus|instead of|faster|cheaper|beats?|"
                                  r"replac\w+|kill\w+|nobody|never|first|only)\b", s, re.I))
    n = len(words)
    if n > 32:                                # rambling sentences read badly aloud
        score *= 0.55
    elif n < 6:
        score *= 0.6
    return score


def build_narration(post, cfg):
    """Retention-structured narration:
        HOOK -> context line -> punchiest facts -> RE-HOOK (~40%) -> more facts
        -> MID-CTA (~65%) -> final facts -> closing CTA.
    The re-hook re-opens the curiosity loop right where short-form drop-off peaks,
    and the mid-CTA plants the blog link before viewers who bail early are gone."""
    sc = cfg["script"]
    target = sc["target_seconds"]
    wpm = sc["words_per_minute"]
    budget = int(target * wpm / 60)  # total words

    topic = clean_topic(post["title"])
    seed = int(hashlib.sha256(post["slug"].encode("utf-8")).hexdigest()[:8], 16)
    hook_tpl = sc["hook_styles"][seed % len(sc["hook_styles"])]
    hook = hook_tpl.format(topic=topic)
    hook = hook[0].upper() + hook[1:] if hook else hook  # capitalise sentence start

    rehooks = sc.get("rehooks") or []
    rehook = rehooks[seed % len(rehooks)] if rehooks else ""
    mid_cta = sc.get("mid_cta", "")

    # ---- pick body sentences: keep the opening 1-2 for context, then fill the
    # budget with the most SPECIFIC sentences, replayed in original order so the
    # narration still flows as a story instead of a highlight salad.
    sents = sentences(post["description"] + " " + post["body"])
    overhead = (len(hook.split()) + len(rehook.split()) + len(mid_cta.split()) + 14)
    body_budget = budget - overhead
    lead = sents[:2]
    used = sum(len(s.split()) for s in lead)
    rest = sents[2:]
    ranked = sorted(range(len(rest)), key=lambda i: -_specificity(rest[i]))
    chosen_idx = []
    for i in ranked:
        w = len(rest[i].split())
        if used + w > body_budget:
            continue
        chosen_idx.append(i)
        used += w
    picked = lead + [rest[i] for i in sorted(chosen_idx)]
    if not picked:
        picked = [post["description"]]

    # ---- weave in the re-hook (~40% of body words) and mid-CTA (~65%)
    total_words = sum(len(s.split()) for s in picked)
    woven, acc = [], 0
    rehook_done, midcta_done = not rehook, not mid_cta
    for s in picked:
        woven.append(s)
        acc += len(s.split())
        if not rehook_done and acc >= total_words * 0.40:
            woven.append(rehook)
            rehook_done = True
        elif not midcta_done and rehook_done and acc >= total_words * 0.65:
            woven.append(mid_cta)
            midcta_done = True

    # Per-platform CTA verb: YouTube watches the HORIZONTAL cut ("subscribe"); every
    # other platform (TikTok/IG/FB/X/Threads) watches the VERTICAL cut ("follow"). The
    # body is identical — only the closing verb differs — so we emit both narrations and
    # generate_video renders each cut with its matching voiceover/captions.
    body = [hook] + woven
    def _with_cta(verb):
        return " ".join(body + [sc["cta"].format(sub_or_follow=verb)])
    narration = _with_cta("follow")        # vertical -> TikTok / IG / FB / X / Threads

    # ---- YouTube longform narration (3-8 min) ----
    # Uses a larger word budget from yt_target_seconds, a proper intro, more body
    # sentences, and section transitions between major topics.
    yt_target = sc.get("yt_target_seconds", target)
    if yt_target > target:
        yt_budget = int(yt_target * wpm / 60)
        yt_intro_tpl = sc.get("yt_intro", "")
        yt_intro = yt_intro_tpl.format(topic=topic) if yt_intro_tpl else ""
        yt_transitions = sc.get("yt_transitions", [])

        # Larger body budget: subtract hook + intro + rehook + mid_cta + CTA overhead
        yt_overhead = (len(hook.split()) + len(yt_intro.split())
                       + len(rehook.split()) + len(mid_cta.split()) + 14)
        yt_body_budget = yt_budget - yt_overhead

        # Pick MORE sentences from the full post body for the extended cut
        yt_lead = sents[:3]  # one extra context sentence
        yt_used = sum(len(s.split()) for s in yt_lead)
        yt_rest = sents[3:]
        yt_ranked = sorted(range(len(yt_rest)), key=lambda i: -_specificity(yt_rest[i]))
        yt_chosen_idx = []
        for i in yt_ranked:
            w = len(yt_rest[i].split())
            if yt_used + w > yt_body_budget:
                continue
            yt_chosen_idx.append(i)
            yt_used += w
        yt_picked = yt_lead + [yt_rest[i] for i in sorted(yt_chosen_idx)]
        if not yt_picked:
            yt_picked = [post["description"]]

        # Weave retention structure: HOOK -> INTRO -> BODY -> RE-HOOK (~30%) ->
        # transition -> MORE BODY -> MID-CTA (~55%) -> transition -> FINAL -> CTA
        yt_total_words = sum(len(s.split()) for s in yt_picked)
        yt_woven, yt_acc = [], 0
        yt_rehook_done, yt_midcta_done = not rehook, not mid_cta
        transition_idx = 0
        transitions_placed = 0
        for s in yt_picked:
            yt_woven.append(s)
            yt_acc += len(s.split())
            if not yt_rehook_done and yt_acc >= yt_total_words * 0.30:
                yt_woven.append(rehook)
                yt_rehook_done = True
                if yt_transitions:
                    yt_woven.append(yt_transitions[transition_idx % len(yt_transitions)])
                    transition_idx += 1
                    transitions_placed += 1
            elif not yt_midcta_done and yt_rehook_done and yt_acc >= yt_total_words * 0.55:
                yt_woven.append(mid_cta)
                yt_midcta_done = True
                if yt_transitions and transition_idx < len(yt_transitions):
                    yt_woven.append(yt_transitions[transition_idx % len(yt_transitions)])
                    transition_idx += 1
                    transitions_placed += 1
            elif (transitions_placed < 2 and yt_transitions
                  and yt_rehook_done and yt_midcta_done
                  and yt_acc >= yt_total_words * 0.80):
                yt_woven.append(yt_transitions[transition_idx % len(yt_transitions)])
                transition_idx += 1
                transitions_placed += 1

        yt_body = [hook]
        if yt_intro:
            yt_body.append(yt_intro)
        yt_body.extend(yt_woven)
        narration_yt = " ".join(yt_body + [sc["cta"].format(sub_or_follow="subscribe")])
        log(f"yt longform narration: ~{len(narration_yt.split())} words "
            f"(budget {yt_budget}, {transitions_placed} transitions)")
    else:
        narration_yt = _with_cta("subscribe")  # horizontal -> YouTube (same length)

    return hook, narration, narration_yt


# ---------------------------------------------------------------------------
# Topic category detection
# ---------------------------------------------------------------------------

def detect_topic_category(post) -> str:
    """Detect the dominant story topic using whole-word, title-weighted matches.

    Short signals such as "ai" must match as complete words; substring counting
    previously treated words such as "maintaining" as AI mentions.
    """
    title = str(post.get("title") or "").lower()
    source_title = str(post.get("source_title") or "").lower()
    description = str(post.get("description") or "").lower()
    body = str(post.get("body") or "")[:3000].lower()

    def occurrences(text, signal):
        expression = r"\\s+".join(re.escape(part) for part in signal.lower().split())
        pattern = rf"(?<![a-z0-9]){expression}(?![a-z0-9])"
        return len(re.findall(pattern, text))

    best_cat, best_score = "general_ai", 0
    for cat, profile in TOPIC_VISUAL_PROFILES.items():
        score = 0
        for signal in profile["signals"]:
            # The publisher's original headline is the strongest topic signal.
            # A generated YouTube title or narration may add secondary AI terms
            # that should not displace the actual story category.
            score += min(occurrences(source_title, signal), 2) * 8
            score += min(occurrences(title, signal), 2) * 3
            score += min(occurrences(description, signal), 3) * 2
            score += min(occurrences(body, signal), 3) * 0.5
        if score > best_score:
            best_score = score
            best_cat = cat
    if best_cat != "general_ai" and best_score < 1.5:
        log(f"topic category: ignoring weak {best_cat} signal (score={best_score}); using general_ai")
        best_cat, best_score = "general_ai", 0
    log(f"topic category: {best_cat} (score={best_score})")
    return best_cat


# ---------------------------------------------------------------------------
# Cinematic scene generation — the core of the redesign
# ---------------------------------------------------------------------------

def _has_stat(text: str) -> bool:
    """True if the text contains a number, percentage, or dollar figure."""
    return bool(re.search(r"\d[\d,.]*\s*[%$kKmMbB]?|\bper cent\b", text))


def _segment_narration(narration: str, n: int) -> list:
    """Split narration into balanced segments, preferring complete spoken sentences.

    The shared word-index ranges are also used by generate_video.scene_windows,
    so each stock-footage brief and its timed scene refer to the same spoken beat.
    """
    words = str(narration or "").split()
    return [
        " ".join(words[start:end])
        for start, end in sentence_aware_word_slices(narration, n)
    ]


def _classify_scene(i: int, n: int, segment: str, narration: str) -> str:
    """Classify a scene by its position and content into a semantic type.

    Position-based rules (primary):
      0         -> HOOK   (always — first impression, scroll-stopper)
      1         -> ESTABLISH (second scene sets the world)
      n-2       -> PAYOFF (penultimate — resolution beat)
      n-1       -> CTA    (last — call to action)

    Content-based rules (override EXPLAIN for middle scenes):
      ~40% mark -> TENSION (re-hook beat, pattern interrupt)
      has stat  -> DATA
      else      -> EXPLAIN
    """
    if i == 0:
        return "HOOK"
    if i == 1:
        return "ESTABLISH"
    if i == n - 1:
        return "CTA"
    if i == n - 2:
        return "PAYOFF"
    # Middle scenes: check content
    tension_idx = max(2, int(n * 0.40))
    if i == tension_idx:
        return "TENSION"
    if _has_stat(segment):
        return "DATA"
    return "EXPLAIN"


def _metadata_value(value: str, limit: int = 96) -> str:
    """Keep pipe-delimited scene metadata compact and safe to parse downstream."""
    return re.sub(r"[|:\n\r]+", " ", (value or "")).strip()[:limit]


def _matches_footage_signal(text: str, signal: str) -> bool:
    """Match whole words/phrases only; avoid 'gold' matching 'golden', etc."""
    parts = str(signal or "").lower().split()
    if not parts:
        return False
    expression = r"[\s-]+".join(re.escape(part) for part in parts)
    pattern = rf"(?<![a-z0-9]){expression}(?![a-z0-9])"
    return bool(re.search(pattern, str(text or "").lower()))


def _entertainment_media_focus(post=None, segment: str = "") -> str:
    """Choose film or music visuals from the headline and the current narration beat.

    Entertainment biographies often mention music as a secondary interest. Whole-body
    keyword counting can then select music-studio footage for a film actor/director.
    The headline establishes the main medium; a strongly music-specific scene beat may
    still switch an individual scene to music visuals.
    """
    post = post or {}
    headline = " ".join(
        str(post.get(key) or "")
        for key in ("source_title", "title", "description")
    ).lower()
    beat = str(segment or "").lower()

    film_signals = (
        "film", "movie", "movie star", "actor", "director", "western",
        "cinema", "filmmaker", "television series", "tv series",
        "box office", "filmography", "rawhide",
    )
    music_signals = (
        "music", "jazz", "piano", "musician", "singer", "album", "song",
        "concert", "record label", "recording studio", "band", "tour",
        "grammy", "music industry",
    )

    headline_film = sum(_matches_footage_signal(headline, signal) for signal in film_signals)
    headline_music = sum(_matches_footage_signal(headline, signal) for signal in music_signals)
    beat_film = sum(_matches_footage_signal(beat, signal) for signal in film_signals)
    beat_music = sum(_matches_footage_signal(beat, signal) for signal in music_signals)

    if beat_music >= 2 and beat_music > beat_film:
        return "music"
    if beat_film >= 2 and beat_film > beat_music:
        return "film"
    if headline_music > headline_film:
        return "music"
    # Film is the safer default for an entertainment story with no clear music lead.
    return "film"


GENERIC_SINGLE_WORD_FOOTAGE_QUERIES = frozenset({
    "exterior", "interior", "building", "office", "city", "urban", "street",
    "person", "people", "work", "background", "scene", "video", "footage",
    "technology", "business", "modern", "room", "screen", "computer",
    "studio", "stage", "crowd", "news", "media", "data", "digital",
})

_STORY_ENTITY_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "over", "under",
    "about", "after", "before", "between", "their", "there", "these", "those",
    "would", "could", "should", "where", "which", "while", "when", "what", "why",
    "how", "have", "been", "were", "will", "just", "more", "most", "some", "such",
    "than", "then", "they", "them", "your", "ours", "only", "also", "very", "here",
    "says", "said", "told", "makes", "made", "still", "even", "now", "today",
    "new", "real", "story", "video", "report", "news", "update", "latest",
})


def _is_generic_single_word_query(query: str) -> bool:
    tokens = [
        tok for tok in re.findall(r"[a-z0-9]+", str(query or "").casefold())
        if len(tok) >= 3
    ]
    if len(tokens) < 2:
        return True
    return len(set(tokens) - GENERIC_SINGLE_WORD_FOOTAGE_QUERIES) == 0


def _story_specific_fallback_query(
    segment: str, story_context: str = "", default_fallback: str = ""
) -> str:
    """Build a concrete multi-word story query instead of a generic single-word fallback."""
    tokens: list[str] = []
    for source_text in (segment or "", story_context or ""):
        # Prioritize capitalized proper nouns / entities first, then concrete content words.
        for match in re.findall(r"\b[A-Z][a-zA-Z0-9]{2,}\b", source_text):
            low = match.casefold()
            if low not in _STORY_ENTITY_STOPWORDS and low not in GENERIC_SINGLE_WORD_FOOTAGE_QUERIES and low not in tokens:
                tokens.append(low)
        for match in re.findall(r"[a-z0-9]+", source_text.casefold()):
            if (
                len(match) >= 4
                and match not in _STORY_ENTITY_STOPWORDS
                and match not in GENERIC_SINGLE_WORD_FOOTAGE_QUERIES
                and match not in tokens
            ):
                tokens.append(match)
            if len(tokens) >= 4:
                break
        if len(tokens) >= 4:
            break
    if len(tokens) >= 2:
        return _metadata_value(" ".join(tokens[:4]))
    cleaned_default = _metadata_value(default_fallback)
    if cleaned_default and not _is_generic_single_word_query(cleaned_default):
        return cleaned_default
    return "documentary newsroom editorial desk"


def _ensure_multiword_footage_query(
    query: str, segment: str, story_context: str, default_fallback: str
) -> str:
    cleaned = _metadata_value(query)
    if cleaned and not _is_generic_single_word_query(cleaned):
        return cleaned
    story_query = _story_specific_fallback_query(segment, story_context, default_fallback)
    if cleaned and cleaned.casefold() not in story_query.casefold():
        combined = _metadata_value(f"{story_query} {cleaned}")
        if not _is_generic_single_word_query(combined):
            return combined
    return story_query


def _footage_brief(
    segment: str, category: str, scene_type: str, media_focus: str | None = None,
    story_context: str = "",
) -> tuple[str, str]:
    """Return a concrete primary and fallback B-roll query for a narration beat.

    The stock APIs work best with visible people, objects, actions and locations.
    Rejects one-word generic fallbacks (such as 'exterior') and prefers concrete
    story-specific multi-word queries when no profile signal matches.
    """
    profile = FOOTAGE_BROLL_PROFILES.get(category, FOOTAGE_BROLL_PROFILES["general_ai"])
    if category == "entertainment":
        focus = media_focus or _entertainment_media_focus({}, segment)
        profile = (
            FOOTAGE_BROLL_PROFILES["entertainment"]
            if focus == "music"
            else ENTERTAINMENT_FILM_BROLL_PROFILE
        )
    text = (segment or "").lower()
    if any(_matches_footage_signal(text, signal) for signal in (
        "cooling", "refrigeration", "chiller", "chillers", "thermal management",
        "liquid cooling", "cooling tower", "hvac", "overheating",
    )):
        return "data center cooling", "industrial refrigeration technician"
    for signals, concrete_query in CONCRETE_FOOTAGE_MATCHES:
        if any(_matches_footage_signal(text, signal) for signal in signals):
            fallback = profile["fallbacks"][(len(concrete_query) + len(segment)) % len(profile["fallbacks"])]
            return (
                _ensure_multiword_footage_query(concrete_query, segment, story_context, profile["fallbacks"][0]),
                _ensure_multiword_footage_query(fallback, segment, story_context, profile["fallbacks"][0]),
            )

    matched_profile = False
    for signals, query in profile["matches"]:
        if any(_matches_footage_signal(text, signal) for signal in signals):
            matched_profile = True
            break
    else:
        query = profile["fallbacks"][0]

    # Variety is useful only after relevance: rotate between equally safe category
    # fallbacks by scene type when no specific concept is named in the narration.
    if not matched_profile and story_context:
        story_query = _story_specific_fallback_query(segment, story_context, query)
        if story_query and not _is_generic_single_word_query(story_query):
            fallback = profile["fallbacks"][(len(story_query) + len(segment)) % len(profile["fallbacks"])]
            return (
                _metadata_value(story_query),
                _ensure_multiword_footage_query(fallback, segment, story_context, profile["fallbacks"][0]),
            )

    if query == profile["fallbacks"][0] and scene_type in {"ESTABLISH", "PAYOFF"}:
        query = profile["fallbacks"][1 % len(profile["fallbacks"])]
    elif query == profile["fallbacks"][0] and scene_type == "CTA":
        query = profile["fallbacks"][2 % len(profile["fallbacks"])]

    fallback = profile["fallbacks"][(len(query) + len(segment)) % len(profile["fallbacks"])]
    if fallback == query and len(profile["fallbacks"]) > 1:
        fallback = profile["fallbacks"][(profile["fallbacks"].index(fallback) + 1) % len(profile["fallbacks"])]
    return (
        _ensure_multiword_footage_query(query, segment, story_context, profile["fallbacks"][0]),
        _ensure_multiword_footage_query(fallback, segment, story_context, profile["fallbacks"][0]),
    )


def _stat_label(segment: str) -> str:
    """Extract a short, readable numeric claim for a DATA-scene lower third."""
    match = re.search(r"[^.!?]{0,36}(?:[$€£]?\\d[\\d,.]*(?:\\s*(?:%|percent|million|billion|[kKmMbB]))?)[^.!?]{0,42}", segment or "")
    if not match:
        return ""
    label = " ".join(match.group(0).split()).strip(" ,;:-")
    return _metadata_value(label, 72)


def _story_visual_terms(post) -> str:
    """Return distinctive story/entity terms for a topic-specific opening shot."""
    stop = set(
        "the a an and or of to in for with on is are be this that it as at by from "
        "already has have was were their its your you we our more new latest inside "
        "news story stories explained guide update today company companies "
        "million billion thousand 2025 2026 2027 first second third four two three "
        "what when where which who why how".split()
    )
    source_title = str(post.get("source_title") or "")
    post_title = str(post.get("title") or "")
    combined_headline = f"{source_title} {post_title}".lower()
    if "red cross" in combined_headline:
        return "American Red Cross headquarters Washington DC"
    words = re.findall(r"[A-Za-z][A-Za-z0-9-]{2,}", f"{source_title} {post_title}".lower())
    selected = []
    seen = set()
    for word in words:
        if word in stop or word in seen or word.isdigit():
            continue
        seen.add(word)
        selected.append(word)
        if len(selected) >= 5:
            break
    return " ".join(selected)


def _scene_keywords(segment: str, post_title: str, n_kw: int = 3) -> str:
    """Extract the most relevant keywords from a narration segment for the prompt."""
    stop = set("the a an and or of to in for with on is are be this that it as at "
               "by from your you here now just really very quite also but here's "
               "that's what's it's don't won't can't isn't aren't we're they're".split())
    words = re.findall(r"[A-Za-z][A-Za-z0-9\-]{3,}", segment.lower())
    freq = {}
    for w in words:
        if w not in stop:
            freq[w] = freq.get(w, 0) + 1
    # Also pull key terms from the post title for grounding
    title_words = re.findall(r"[A-Za-z][A-Za-z0-9\-]{3,}", post_title.lower())
    for w in title_words:
        if w not in stop:
            freq[w] = freq.get(w, 0) + 0.5  # lower weight than segment words
    top = [w for w, _ in sorted(freq.items(), key=lambda kv: -kv[1])[:n_kw]]
    return " ".join(top) if top else post_title.lower()


def _scene_visual_context(segment: str, previous_segment: str = "") -> str:
    """Resolve pronoun-led visual beats using the immediately preceding narration."""
    current = " ".join(str(segment or "").split()).strip()
    previous = " ".join(str(previous_segment or "").split()).strip()
    if not current or not previous:
        return current
    if re.match(
        r"^(?:these|those|such|this|that|they|it|their|its|the same|as a result|because of that)\b",
        current,
        flags=re.IGNORECASE,
    ):
        return f"{previous} {current}".strip()
    return current


def make_scenes(post, cfg, narration=None, scene_count=None, aspect="9:16"):
    """Generate cinematic, semantically-typed scene prompts.

    Each scene prompt is built from:
      1. The topic visual language (category-specific, not generic "AI face")
      2. The scene type modifier (HOOK / ESTABLISH / EXPLAIN / TENSION / DATA / PAYOFF / CTA)
      3. Keywords extracted from the narration segment spoken during that scene
      4. Aspect ratio and quality suffix

    The prompt also embeds metadata (type, kb_preset, duration_mult) so
    generate_video.py can apply the correct Ken Burns motion and pacing.
    """
    n = scene_count or cfg["visuals"]["scenes"]
    # Use the actual vertical/follow narration for segmentation. `narration` already
    # begins with the hook, so prepending it again would make early visual beats track
    # a duplicated sentence instead of the spoken voiceover.
    full_narration = narration or build_narration(post, cfg)[1]

    # Detect topic category and load its visual profile
    cat = detect_topic_category(post)
    profile = TOPIC_VISUAL_PROFILES[cat]
    visual_pool = profile["visual_language"]

    # Segment the narration into n parts
    segments = _segment_narration(full_narration, n)

    prompts, used_queries = [], set()
    for i, segment in enumerate(segments):
        scene_type = _classify_scene(i, n, segment, full_narration)
        type_modifier = SCENE_TYPE_MODIFIERS[scene_type]
        if cat == "entertainment" and scene_type == "DATA":
            type_modifier = (
                "award-season results display with trophy silhouettes, elegant gold typography, "
                "cinematic film-festival stage lighting, editorial realism"
            )
        kb_preset = SCENE_TYPE_KENBURNS[scene_type]
        dur_mult = SCENE_TYPE_DURATION[scene_type]

        # Choose entertainment visuals per story headline and narration beat. A film
        # biography may discuss a musician's private interests without becoming a
        # music-industry story; later jazz/piano beats can switch back to music.
        scene_focus = _entertainment_media_focus(post, segment) if cat == "entertainment" else None
        scene_visual_pool = (
            ENTERTAINMENT_VISUAL_POOLS[scene_focus] if scene_focus else visual_pool
        )
        base_visual = scene_visual_pool[i % len(scene_visual_pool)]

        # Generate both a scene-specific stock-footage brief and a matching fallback.
        # The visual prompt remains available only if all footage sources fail.
        seg_kws = _scene_keywords(segment, post["title"])
        search_segment = _scene_visual_context(
            segment, segments[i - 1] if i else ""
        )
        story_context = " ".join(
            str(post.get(key) or "") for key in ("title", "source_title")
        ).strip()
        broll_query, fallback_query = _footage_brief(
            search_segment, cat, scene_type, media_focus=scene_focus,
            story_context=story_context,
        )
        # The opening shot must be anchored to this episode's actual lead story.
        # Without this, broad category fallbacks can select the same stock photo
        # for unrelated videos (for example, generic "film production" imagery).
        if i == 0 and scene_type == "HOOK":
            story_terms = _story_visual_terms(post)
            if story_terms:
                broll_query = _metadata_value(f"{story_terms} {broll_query}")
                fallback_query = _metadata_value(f"{story_terms} {fallback_query}")
        if broll_query in used_queries:
            # Use this scene's specific fallback before switching to global variety.
            if fallback_query and fallback_query not in used_queries:
                broll_query, fallback_query = fallback_query, broll_query
            else:
                profile_pool = FOOTAGE_BROLL_PROFILES.get(cat, FOOTAGE_BROLL_PROFILES["general_ai"])["fallbacks"]
                variety_pool = FOOTAGE_VARIETY_POOLS.get(cat, profile_pool)
                candidate_pool = tuple(dict.fromkeys((*profile_pool, *variety_pool)))
                pool = [q for q in candidate_pool if q not in used_queries]
                if not pool:
                    # Query reuse is safer than switching to a different subject category;
                    # the visual fingerprint gate still rejects any repeated asset.
                    pool = list(candidate_pool)
                if pool:
                    fallback_query = broll_query
                    broll_query = pool[(i * 7) % len(pool)]
        used_queries.add(broll_query)
        shot_variant = SCENE_SHOT_VARIANTS.get(scene_type, "editorial action shot")
        broll_query = _metadata_value(f"{broll_query} {shot_variant}")
        fallback_query = _metadata_value(f"{fallback_query} {shot_variant}")
        stat = _stat_label(segment) if scene_type == "DATA" else ""

        # The renderer reads the pipe-delimited metadata; the text before it remains
        # a usable image-generation prompt for the rare no-footage fallback.
        prompt = (
            f"{base_visual}, {seg_kws}, {type_modifier}, "
            f"photorealistic, ultra detailed, film grain, {aspect}, "
            f"scene_type:{scene_type}|kb:{kb_preset}|dur:{dur_mult:.2f}"
            f"|broll:{broll_query}|fallback:{fallback_query}"
            f"|beat:{_metadata_value(segment, 180)}"
            + (f"|stat:{stat}" if stat else "")
        )
        prompts.append(prompt)
        log(f"scene {i} [{scene_type}] broll={broll_query!r} fallback={fallback_query!r}")

    return prompts


REWRITE_SYSTEM = """You write voiceover scripts for AI-tech videos that promote blog articles.
The script is read aloud by a single narrator, so it must sound like natural speech:
short sentences, active voice, contractions, one idea per sentence, a clear arc from
the hook to the payoff. Use only facts stated in the article; never invent numbers,
names, quotes or claims. No markdown, lists, emojis, hashtags, URLs or stage
directions. Output the script text only."""


def rewrite_narration(post, cfg, hook, target_seconds=None):
    """Have Claude turn the article into a spoken script. Returns None on any failure."""
    import os
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return None
    sc = cfg["script"]
    seconds = target_seconds or sc["target_seconds"]
    words = int(seconds * sc["words_per_minute"] / 60)
    cta_words = len(sc["cta"].split())
    budget = max(60, words - cta_words)
    rehooks = sc.get("rehooks") or []
    seed = int(hashlib.sha256(post["slug"].encode("utf-8")).hexdigest()[:8], 16)
    rehook = rehooks[seed % len(rehooks)] if rehooks else ""
    mid_cta = sc.get("mid_cta", "")
    article = (post.get("body") or "")[:14000]
    prompt = (
        f"Article title: {post['title']}\n"
        f"Article summary: {post.get('description', '')}\n\n"
        f"<article>\n{article}\n</article>\n\n"
        f"Write a voiceover script of about {budget} words.\n"
        f"- The first sentence must be exactly: {hook}\n"
        f"- Around 40% of the way in, include this line verbatim: {rehook}\n"
        f"- Around 65% of the way in, include this line verbatim: {mid_cta}\n"
        "- End on the article's most useful takeaway. Do not add a closing call to action; "
        "one is appended automatically."
    )
    try:
        import anthropic
        client = anthropic.Anthropic(max_retries=0, timeout=90.0)
        response = client.beta.messages.create(
            model=cfg.get("script", {}).get("rewrite_model", "claude-opus-5-5"),
            max_tokens=16000,
            system=REWRITE_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "medium"},
        )
        if response.stop_reason in ("refusal", "max_tokens"):
            log(f"narration rewrite stopped ({response.stop_reason}); keeping extractive script")
            return None
        text = " ".join(b.text for b in response.content if b.type == "text")
    except Exception as exc:  # noqa
        log(f"narration rewrite skipped ({exc})")
        return None
    text = " ".join(text.split())
    count = len(text.split())
    if (not text.startswith(hook[:24]) or not (0.6 * budget <= count <= 1.35 * budget)
            or re.search(r"https?://|[#*_`]", text)):
        log(f"narration rewrite rejected ({count} words); keeping extractive script")
        return None
    log(f"narration rewritten by Claude: {count} words")
    return text


def _yt_chapters(post, cfg):
    """Extract H2 headings from the blog body and space them as YouTube chapters."""
    body = post.get("body", "")
    headings = re.findall(r"^##\s+(.+)", body, re.MULTILINE)
    if not headings:
        return ""
    headings = headings[:6]
    target = cfg["script"].get("yt_target_seconds", cfg["script"]["target_seconds"])
    # First chapter must be 0:00; remaining headings spaced evenly across the video
    interval = target / (len(headings) + 1)
    lines = ["0:00 Intro"]
    for i, h in enumerate(headings, 1):
        secs = int(interval * i)
        m, s = divmod(secs, 60)
        lines.append(f"{m}:{s:02d} {h.strip()}")
    return "\n".join(lines)


def platform_text(post, cfg):
    out = relevant_hashtags(post, cfg)
    # Use the FULL post URL (not a shortener). URL shorteners (TinyURL/is.gd) showed
    # an interstitial/preview page for script-created links, confusing visitors; the
    # real domain is trustworthy, clean, and resolves straight to the post.
    link = post["url"]
    store = cfg["site"].get("products_url", "")
    store_line = f"\n🧰 AI Starter Pack (guides + templates): {store}" if store else ""
    log(f"{len(out)} matched hashtags; link {link}")
    caption = (f"{post['title']}\n\n{post['description'][:200]}\n\n"
               f"Full post: {link}{store_line}\n\n" + " ".join(out))
    # Instagram strips links in captions (only the bio link is clickable), so a raw URL
    # is dead text — use a "link in bio" CTA there instead.
    ig_caption = (f"{post['title']}\n\n{post['description'][:200]}\n\n"
                  f"🔗 Full breakdown + AI Starter Pack — link in bio\n\n" + " ".join(out))
    yt_title = post["title"][:95]
    yt_hashtags = " ".join(out[:3])
    chapters = _yt_chapters(post, cfg)
    chapters_block = f"\n\n📑 Chapters\n{chapters}" if chapters else ""
    yt_desc = (
        f"{yt_hashtags}\n"
        f"{post['description']}"
        f"{chapters_block}\n\n"
        f"📖 Read the full post: {link}"
        f"{store_line}\n"
        f"🔔 Subscribe for more AI breakdowns!\n\n"
        f"📹 Stock footage: Pexels.com\n\n"
        f"{' '.join(out)}")
    return {"caption": caption, "ig_caption": ig_caption, "hashtags": out, "short_url": link,
            "yt_title": yt_title, "yt_desc": yt_desc}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("post_json")
    args = ap.parse_args()
    cfg = load_config()
    if os.environ.get("BLOG2VIDEO_SHORTFORM_ONLY", "").strip().lower() == "true":
        # This workflow produces only the short vertical cut. Keep the shared
        # config's independent YouTube long-form settings intact for other jobs.
        cfg["script"]["yt_target_seconds"] = cfg["script"]["target_seconds"]
        cfg["script"]["yt_scenes"] = cfg.get("visuals", {}).get(
            "scenes", cfg["script"].get("yt_scenes", 12)
        )
    post = read_json(args.post_json)

    hook, narration, narration_yt = build_narration(post, cfg)
    spoken = rewrite_narration(post, cfg, hook)
    cta = cfg["script"]["cta"]
    if spoken:
        narration = f"{spoken} {cta.format(sub_or_follow='follow')}"
    # Longform needs its own longer rewrite; never let the ~75s short script
    # overwrite the 5-minute YouTube narration. If the long rewrite fails, the
    # extractive narration_yt from build_narration (already yt_target_seconds long) stays.
    spoken_yt = rewrite_narration(
        post, cfg, hook, target_seconds=cfg["script"].get("yt_target_seconds"))
    if spoken_yt:
        narration_yt = f"{spoken_yt} {cta.format(sub_or_follow='subscribe')}"
    scenes = make_scenes(post, cfg, narration)
    category = detect_topic_category(post)
    ptext = platform_text(post, cfg)
    ptext["topic_category"] = category

    # Horizontal / YouTube longform gets its own scene list, sized to the longer
    # narration and rendered 16:9, so the 5-minute cut isn't stuck on 12 short clips.
    scenes_yt = make_scenes(
        post, cfg, narration_yt,
        scene_count=cfg["script"].get("yt_scenes"),
        aspect="16:9")

    out = {
        "post": post,
        "hook": hook,
        "narration": narration,          # vertical cut (TikTok/IG/FB/X) -> "follow"
        "narration_yt": narration_yt,    # horizontal cut (YouTube) -> "subscribe"
        "scene_prompts": scenes,
        "scene_prompts_yt": scenes_yt,
        "topic_category": category,
        "grade": TOPIC_VISUAL_PROFILES[category]["grade"],
        "platform": ptext,
        "est_words": len(narration.split()),
    }
    log(f"narration ~{out['est_words']} words, {len(scenes)} scenes")
    write_json("script.json", out)


if __name__ == "__main__":
    main()
