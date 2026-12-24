"""Draws a picture for posts that have no chart, in the colours of the charts.

The model only chooses which everyday objects to show and how to arrange them. The drawing itself is
done here from a bundled set of open-source objects (Noto Emoji, Apache 2.0), recoloured in the house
blues, or in the colour of the account. It is free, works offline, and always produces an image, even when the model does not answer.
"""

from __future__ import annotations

import colorsys
import hashlib
import html
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any, Dict, List, Sequence, Tuple

from src.processors.chart_data import _NAME_RE, parse_numbers
from src.processors.chart_render import VENDOR_DIR, truncate_clean
from src.processors.llm_client import GeminiClient
from src.processors.models import CuratedTopic, GeneratedDraft
from src.utils.config import today_line
from src.utils.logger import get_logger

logger = get_logger(__name__)

OBJECTS_PATH = VENDOR_DIR / "illustration-objects.json"
LAYOUTS = ("hero", "versus", "giant", "crowd")
MAX_HEADLINE = 60

RGB = Tuple[int, int, int]
HOUSE_BLUE = "#1D4ED8"
_BLUES: List[Tuple[float, RGB]] = [
    (0.0, (10, 23, 77)), (0.3, (23, 55, 160)), (0.5, (29, 78, 216)),
    (0.72, (122, 162, 247)), (0.88, (200, 216, 253)), (1.0, (255, 255, 255)),
]
_GREYS: List[Tuple[float, RGB]] = [
    (0.0, (24, 24, 27)), (0.35, (63, 63, 70)), (0.6, (148, 150, 160)), (0.85, (214, 216, 224)), (1.0, (255, 255, 255)),
]


@dataclass(frozen=True)
class Backdrop:
    sky: str
    disc: str
    ground: str
    title: str
    footer: str


# Three moods of the same palette, so a feed of several posts a day does not repeat one image.
BACKDROPS = (
    Backdrop("#DCE7FF", "#B9CEFC", "#1D4ED8", "#18181B", "#FFFFFF"),
    Backdrop("#1D4ED8", "#DCE7FF", "#12308F", "#FFFFFF", "#FFFFFF"),
    Backdrop("#FFFFFF", "#C7D8FE", "#E4ECFF", "#18181B", "#3F3F46"),
)

# Used when the model is unavailable: words of the post -> object. First match wins the main place.
_KEYWORDS: Tuple[Tuple[str, str], ...] = (
    (r"mortgage|hous|home|rent\b|renter|landlord", "house-with-garden"), (r"grocer|supermarket|shopp", "shopping-cart"),
    (r"\bai\b|chatbot|openai|anthropic|robot", "robot"), (r"chip|semiconductor|nvidia|server|software|computer", "laptop"),
    (r"\boil\b|crude|opec", "oil-drum"), (r"gasoline|fuel|petrol", "fuel-pump"), (r"\bcars?\b|vehicle|tesla|automaker", "automobile"),
    (r"airline|flight|boeing|airbus", "airplane"), (r"shipping|tariff|export|import|trade\b", "ship"),
    (r"factor(y|ies)|manufactur|industr", "factory"), (r"gold|silver|mining|metal|rare earth", "gem-stone"),
    (r"coffee|starbucks", "hot-beverage"), (r"wheat|bread|food", "bread"), (r"farm|crop", "tractor"),
    (r"phone|apple\b|iphone", "mobile-phone"), (r"electric|power grid|energy", "high-voltage"), (r"credit card|debt", "credit-card"),
    (r"hospital|health|drug|pharma", "pill"), (r"college|student|universit", "graduation-cap"), (r"retire|older|aging|elderly", "older-person"),
    (r"job|worker|wage|salary|office", "office-worker"), (r"law|court|regulat|congress|senate", "classical-building"),
    (r"\bfed\b|bank|treasur|bond|yield|interest rate", "bank"), (r"hack|cyber|security", "locked"), (r"climate|heat|weather", "sun"),
    (r"china|asia|japan", "globe-showing-asia-australia"), (r"europe|\beu\b|africa", "globe-showing-europe-africa"),
    (r"invest|stock|market|wealth|rich|money|dollar|price", "money-bag"),
)


@lru_cache(maxsize=1)
def load_objects() -> Dict[str, str]:
    return json.loads(OBJECTS_PATH.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- colours


def _rgb(code: str) -> RGB:
    code = code.lstrip("#")
    return int(code[:2], 16), int(code[2:4], 16), int(code[4:6], 16)


def _light(rgb: Sequence[float]) -> float:
    return 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]


@lru_cache(maxsize=256)
def tint(blue: str, accent: str) -> str:
    """The same shade in the colour of another account, as light as the original so texts stay readable."""
    if accent.upper() == HOUSE_BLUE:
        return blue
    source, target = (colorsys.rgb_to_hls(*(v / 255 for v in _rgb(c))) for c in (blue, accent))
    wanted, saturation = _light(_rgb(blue)) / 255, min(1.0, source[2] * target[2] / 0.76)
    low, high = 0.0, 1.0
    for _ in range(20):
        middle = (low + high) / 2
        low, high = (middle, high) if _light(colorsys.hls_to_rgb(target[0], middle, saturation)) < wanted else (low, middle)
    return "#" + "".join(f"{round(v * 255):02X}" for v in colorsys.hls_to_rgb(target[0], low, saturation))


@lru_cache(maxsize=16)
def _shades(accent: str) -> List[Tuple[float, RGB]]:
    return [(at, _rgb(tint("#%02X%02X%02X" % rgb, accent))) for at, rgb in _BLUES]


def _ramp(stops: List[Tuple[float, RGB]], light: float) -> str:
    for (a, low), (b, high) in zip(stops, stops[1:]):
        if light <= b:
            t = (light - a) / (b - a)
            return "#" + "".join(f"{round(x + (y - x) * t):02X}" for x, y in zip(low, high))
    return "#FFFFFF"


def _recolour(match: "re.Match[str]", accent: str) -> str:
    """Keep how light a colour is, replace its hue: colours take the account's, greys stay grey."""
    code = match.group(1)
    if len(code) == 3:
        code = "".join(c * 2 for c in code)
    r, g, b = (int(code[i : i + 2], 16) / 255 for i in (0, 2, 4))
    light = min(1.0, 0.299 * r + 0.587 * g + 0.114 * b)
    return _ramp(_GREYS if max(r, g, b) - min(r, g, b) < 0.12 else _shades(accent), light)


def object_svg(name: str, uid: str, accent: str = HOUSE_BLUE) -> str:
    """One recoloured object. ``uid`` keeps gradient ids unique when objects share a page."""
    body = re.sub(r'(?<==")#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})(?=")', lambda m: _recolour(m, accent), load_objects()[name])
    body = re.sub(r'\bid="([^"]+)"', rf'id="{uid}-\1"', body)
    body = re.sub(r"url\(#([^)]+)\)", rf"url(#{uid}-\1)", body)
    return re.sub(r'href="#([^"]+)"', rf'href="#{uid}-\1"', body)


# --------------------------------------------------------------------------- choosing


def _guess_objects(text: str) -> List[str]:
    found = [name for pattern, name in _KEYWORDS if re.search(pattern, text, re.IGNORECASE)]
    return list(dict.fromkeys(found))[:3] or ["newspaper", "globe-showing-americas"]


def _clean_headline(text: str, fallback: str) -> str:
    """Pictures carry no figures: nobody can check a number against a drawing."""
    for candidate in (text, fallback):
        candidate = " ".join(str(candidate or "").split()).rstrip(".")
        if candidate and len(candidate) <= 90 and not parse_numbers(_NAME_RE.sub(" ", candidate)):
            return truncate_clean(candidate, MAX_HEADLINE + 10)
    return ""


def plan_illustration(topic: CuratedTopic, draft: GeneratedDraft, client: GeminiClient | None, feedback: Sequence[str] = ()) -> Dict[str, Any]:
    """Objects, layout and headline of the picture. Never fails."""
    objects = load_objects()
    # A refused chart leaves a chart idea behind; only an illustration idea describes a scene.
    scene = topic.visual_idea if topic.visual_type == "illustration" else ""
    post = " ".join(draft.tweets[:2])
    payload: Dict[str, Any] = {}
    if client is not None:
        try:
            payload = client.complete_json(
                system_prompt="You are the art director of a publication for the general public. You turn an idea into a simple picture that is understood at a glance.",
                user_prompt=f"""{today_line()}
Choose the picture for this post. It is seen on a phone for one second.

Topic: {topic.title}
Post: {json.dumps(post, ensure_ascii=False)}
{f"Scene wanted: {scene}" if scene else ""}
{f"Fix these remarks on the last picture: {json.dumps(list(feedback), ensure_ascii=False)}" if feedback else ""}

Pick 1 to 3 objects ONLY from this list. The first is the subject of the post itself, the others say what happens to it. Prefer the literal thing the post is about over a symbol of money:
{", ".join(objects)}

Layout:
- "hero": the subject, large, with the others in front of it.
- "versus": exactly 2 objects side by side, for an opposition.
- "giant": the first object huge, the second tiny beside it, for a power gap.
- "crowd": the first object repeated many times, for something that spreads or piles up.

headline: at most {MAX_HEADLINE} characters, plain English, the point of the post as a sentence. No digits. Say nothing the post does not say.

Return strictly valid JSON: {{"objects": ["house", "older-person"], "layout": "hero", "headline": ""}}""",
                max_tokens=512,
                temperature=0.4,
            )
        except Exception as exc:
            logger.warning("Illustration plan failed for '%s' (%s); choosing objects from keywords.", topic.title, exc)

    raw = payload.get("objects")
    chosen = [str(n).strip().lower().replace(" ", "-") for n in raw] if isinstance(raw, list) else []
    chosen = [n for n in dict.fromkeys(chosen) if n in objects][:3]
    if not chosen:
        chosen = _guess_objects(f"{topic.title} {scene} {post}")
    layout = payload.get("layout")
    if layout not in LAYOUTS or (layout in {"versus", "giant"} and len(chosen) < 2):
        layout = "hero"
    return {"objects": chosen, "layout": layout, "headline": _clean_headline(payload.get("headline", ""), topic.title)}


# --------------------------------------------------------------------------- drawing

# Each place is (centre x, ground y, max width, max height) in a 1080 x 1000 scene, back to front.
Place = Tuple[int, int, int, int]
GROUND = 800
# Beside the subject, these belong in the air rather than on the ground.
AIRBORNE = {
    "airplane", "airplane-arrival", "airplane-departure", "cloud", "cloud-with-lightning", "cloud-with-rain", "comet",
    "crescent-moon", "full-moon", "helicopter", "high-voltage", "kite", "parachute", "satellite", "small-airplane",
    "snowflake", "sun", "tornado",
}


def _places(layout: str, names: List[str]) -> List[Tuple[str, Place]]:
    placed = _arrange(layout, names)
    if layout != "hero":
        return placed
    return [placed[0]] + [(n, (x, 270, 250, 230) if n in AIRBORNE else (x, y, w, h)) for n, (x, y, w, h) in placed[1:]]


def _arrange(layout: str, names: List[str]) -> List[Tuple[str, Place]]:
    if layout == "versus":
        return [(names[0], (285, GROUND + 50, 430, 560)), (names[1], (795, GROUND + 50, 430, 560))]
    if layout == "giant":
        return [(names[0], (430, GROUND + 30, 760, 740)), (names[1], (915, GROUND + 60, 210, 230))]
    if layout == "crowd":
        rows = ((5, 215, GROUND - 230, 215), (4, 265, GROUND - 70, 265), (3, 345, GROUND + 100, 325))
        return [
            (names[0], (round(540 + (i - (count - 1) / 2) * step), ground, size, size))
            for count, step, ground, size in rows
            for i in range(count)
        ]
    if len(names) == 1:
        return [(names[0], (540, GROUND + 40, 780, 720))]
    if len(names) == 2:
        return [(names[0], (460, GROUND + 20, 700, 680)), (names[1], (850, GROUND + 95, 350, 350))]
    return [
        (names[0], (540, GROUND + 10, 660, 660)),
        (names[1], (220, GROUND + 95, 330, 330)),
        (names[2], (865, GROUND + 95, 330, 330)),
    ]


# Objects do not fill their own frame evenly: measure each one, then stand it on the ground.
_FIT_SCRIPT = """
<script>
  document.querySelectorAll('g[data-place]').forEach((g) => {
    const [cx, ground, maxW, maxH] = g.dataset.place.split(',').map(Number);
    const box = g.getBBox();
    const k = Math.min(maxW / box.width, maxH / box.height);
    g.setAttribute('transform', `translate(${cx - (box.x + box.width / 2) * k} ${ground - (box.y + box.height) * k}) scale(${k})`);
    const shade = g.previousElementSibling;
    shade.setAttribute('rx', box.width * k * 0.46);
  });
</script>"""


def render_illustration(
    plan: Dict[str, Any], seed: str, wide: bool, source: str, handle: str, font_css: str, accent: str | None = None
) -> str:
    """Complete HTML page: the scene fills the image, with a short headline above it."""
    accent = accent or HOUSE_BLUE
    look = BACKDROPS[int(hashlib.sha256(seed.encode("utf-8")).hexdigest(), 16) % len(BACKDROPS)]
    sky, disc, ground_fill = (tint(c, accent) for c in (look.sky, look.disc, look.ground))
    width, height = (1200, 675) if wide else (1080, 1350)
    figures = "".join(
        f'<ellipse cx="{x}" cy="{ground - 4}" rx="{w * 0.4:.0f}" ry="15" fill="{tint("#0A174D", accent)}" opacity="{0.18 if ground > GROUND - 300 else 0}"/>'
        f'<g class="object" data-place="{x},{ground},{w},{h}">{object_svg(name, f"o{i}", accent)}</g>'
        for i, (name, (x, ground, w, h)) in enumerate(_places(plan["layout"], plan["objects"]))
    )
    # The scene keeps its proportions: full width under the headline, or on the right of it.
    scale, left, top = (0.66, 487, 15) if wide else (1.0, 0, 285)
    horizon = top + GROUND * scale
    title_size = 58 if wide else 74
    title = html.escape(plan["headline"])
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="UTF-8" /><title>{title}</title><style>
{font_css}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
body {{ width: {width}px; height: {height}px; overflow: hidden; position: relative; font-family: 'Inter', Arial, sans-serif; -webkit-font-smoothing: antialiased; }}
svg {{ position: absolute; inset: 0; }}
h1 {{ position: absolute; left: 56px; top: {150 if wide else 56}px; width: {460 if wide else 968}px; font-size: {title_size}px; line-height: 1.06; font-weight: 800; letter-spacing: -0.03em; text-wrap: balance; color: {look.title}; }}
footer {{ position: absolute; left: 56px; right: 56px; bottom: {22 if wide else 34}px; display: flex; justify-content: space-between; gap: 24px; font-size: {19 if wide else 25}px; font-weight: 500; color: {look.footer}; }}
footer b {{ font-weight: 700; }}
</style></head><body>
<svg width="{width}" height="{height}" viewBox="0 0 {width} {height}">
  <rect width="{width}" height="{height}" fill="{sky}"/>
  <circle cx="{left + 540 * scale:.0f}" cy="{horizon - 330 * scale:.0f}" r="{455 * scale:.0f}" fill="{disc}"/>
  <rect y="{horizon:.0f}" width="{width}" height="{height}" fill="{ground_fill}"/>
  <g transform="translate({left} {top}) scale({scale})">{figures}</g>
</svg>
<h1>{title}</h1>
<footer><span>{f"Source: {html.escape(truncate_clean(source, 60))}" if source else ""}</span><b>{html.escape(handle)}</b></footer>
{_FIT_SCRIPT}
</body></html>"""
