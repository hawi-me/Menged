"""Tour mode stories.

Where facts come from, in order:
1. `data/stories.json` — short stories written and checked by hand (demo places);
2. the place's Wikipedia summary (via the OSM `wikipedia`/`wikidata` tags).

Claude is used ONLY to shorten and translate the Wikipedia text it is given,
never to write facts from scratch. Without an API key (or on any error) we use
the first sentences of the summary as-is.
"""

import json
import logging
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from app.config import get_settings
from app.geo import haversine
from app.services import wikipedia
from app.services.http import ServiceError, TTLCache
from app.text.amharic import normalize

log = logging.getLogger(__name__)

DATA = Path(__file__).resolve().parent.parent / "data"
MATCH_RADIUS_M = 200.0

_ai_cache = TTLCache(max_items=2000, ttl_s=30 * 24 * 3600)


@dataclass
class Story:
    place: str
    short: str
    long: str
    source: str  # "menged" (hand-checked) | "wikipedia"
    url: str = ""
    demo_id: str | None = None


# --- Hand-written stories and ready-made tours -----------------------------------------
@lru_cache
def demo_places() -> list[dict]:
    return json.loads((DATA / "stories.json").read_text(encoding="utf-8"))["places"]


@lru_cache
def tours() -> list[dict]:
    return json.loads((DATA / "tours.json").read_text(encoding="utf-8"))["tours"]


@lru_cache
def _tips() -> dict:
    return json.loads((DATA / "tips.json").read_text(encoding="utf-8"))["tips"]


def tip(context: str | None, lang: str) -> dict | None:
    """Etiquette tip for a context (church, mosque, market, restaurant, coffee)."""
    t = _tips().get(context or "")
    if t is None:
        return None
    return {"context": context, "icon": t["icon"], "title": _text(t["title"], lang), "text": _text(t["text"], lang)}


def then_now(demo_id: str | None, lang: str) -> dict | None:
    """Then-vs-Now for a hand-written place: year, caption, old and new photo (with credit)."""
    p = demo_by_id(demo_id) if demo_id else None
    t = p.get("then") if p else None
    if not t:
        return None
    return {"year": t["year"], "text": _text(t["text"], lang), "then": t["then"], "now": t["now"]}


def demo_by_id(pid: str) -> dict | None:
    return next((p for p in demo_places() if p["id"] == pid), None)


def tour_by_id(tid: str) -> dict | None:
    return next((t for t in tours() if t["id"] == tid), None)


def demo_match(name: str | None, lat: float, lon: float) -> dict | None:
    """A hand-written story for this place: same name/alias nearby, or the same spot."""
    key = normalize(name) if name else None
    best = None
    for p in demo_places():
        d = haversine(lat, lon, p["lat"], p["lon"])
        if d > MATCH_RADIUS_M:
            continue
        names = {normalize(n) for n in [p["name"], p.get("name_am") or "", *p.get("aliases", [])] if n}
        if (key and key in names) or d <= 40:
            if best is None or d < best[0]:
                best = (d, p)
    return best[1] if best else None


def _text(variants: dict, lang: str) -> str:
    return variants.get(lang) or variants["en"]


def demo_story(p: dict, lang: str) -> Story:
    name = p.get("name_am") if lang == "am" and p.get("name_am") else p["name"]
    short = _text(p["short"], lang)
    long_ = p["long"].get(lang) or (p["long"]["en"] if lang == "en" else short)
    return Story(name, short, long_, "menged", demo_id=p["id"])


# --- Wikipedia + Claude (shorten / translate only) ------------------------------------
def first_sentences(text: str, n: int) -> str:
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return " ".join(parts[:n]).strip()


_PROMPT = """You rewrite encyclopedia text for a spoken city guide.

Rules:
- Use ONLY facts stated in the text below. Do not add any fact, date, number or name that is not in it.
- Write {n} in {language}, plain and friendly, easy to understand when heard aloud.
- Output only the rewritten text, with no preamble.
- If you are unsure, output the first sentence of the text, translated to {language}.

Place: {place}
Text:
{text}"""

LANG_NAMES = {"en": "English", "am": "Amharic"}


async def _rewrite(place: str, text: str, lang: str, long: bool) -> str | None:
    """Shorten/translate with Claude. None when unavailable."""
    s = get_settings()
    if not s.anthropic_api_key:
        return None
    key = (place, lang, long, hash(text))
    if (hit := _ai_cache.get(key)) is not None:
        return hit
    try:
        import anthropic

        client = anthropic.AsyncAnthropic(api_key=s.anthropic_api_key, timeout=20.0, max_retries=1)
        resp = await client.messages.create(
            model=s.story_model,
            max_tokens=1024,
            output_config={"effort": "low"},
            messages=[
                {
                    "role": "user",
                    "content": _PROMPT.format(
                        n="at most 6 short sentences" if long else "at most 2 short sentences",
                        language=LANG_NAMES.get(lang, "English"),
                        place=place,
                        text=text,
                    ),
                }
            ],
        )
        if resp.stop_reason == "refusal":
            return None
        out = "".join(b.text for b in resp.content if b.type == "text").strip()
    except Exception as e:  # noqa: BLE001 — a story is optional; never break a trip
        log.warning("story rewrite failed for %s: %s", place, e)
        return None
    if not out:
        return None
    _ai_cache.set(key, out)
    return out


async def wiki_story(place: str, wikipedia_tag: str | None, wikidata: str | None, lang: str) -> Story | None:
    tag = wikipedia_tag
    if not tag and wikidata:
        tag = await wikipedia.title_from_wikidata(wikidata, lang)
    if not tag:
        return None
    try:
        page = await wikipedia.summary(tag)
    except ServiceError as e:
        log.warning("%s", e)
        return None
    if not page:
        return None
    text = page["extract"]
    short = await _rewrite(place, text, lang, long=False)
    long_ = await _rewrite(place, text, lang, long=True)
    # Without AI the text stays in the summary's language (usually English).
    return Story(
        place,
        short or first_sentences(text, 2),
        long_ or first_sentences(text, 6),
        "wikipedia",
        page["url"],
    )


async def story_for(name: str, lat: float, lon: float, lang: str, wikipedia_tag=None, wikidata=None) -> Story | None:
    if (p := demo_match(name, lat, lon)) is not None:
        return demo_story(p, lang)
    return await wiki_story(name, wikipedia_tag, wikidata, lang)
