"""Wikipedia page summaries (free REST API). Used only as a fact source for Tour mode."""

import logging
from urllib.parse import quote

from app.services.http import ServiceError, TTLCache, client

log = logging.getLogger(__name__)

_cache = TTLCache(max_items=1000, ttl_s=7 * 24 * 3600)


def parse_tag(tag: str) -> tuple[str, str]:
    """OSM `wikipedia` tag "en:Meskel Square" → ("en", "Meskel Square")."""
    if ":" in tag and len(tag.split(":", 1)[0]) <= 3:
        lang, title = tag.split(":", 1)
        return lang, title
    return "en", tag


async def title_from_wikidata(qid: str, lang: str = "en") -> str | None:
    """Wikidata id → Wikipedia title in `lang` (or English)."""
    key = ("wd", qid, lang)
    if (hit := _cache.get(key)) is not None:
        return hit or None
    try:
        r = await client().get(
            "https://www.wikidata.org/w/api.php",
            params={"action": "wbgetentities", "ids": qid, "props": "sitelinks", "format": "json"},
            timeout=8,
        )
        r.raise_for_status()
        links = r.json()["entities"][qid].get("sitelinks", {})
    except Exception as e:  # noqa: BLE001
        log.warning("wikidata %s failed: %s", qid, e)
        return None
    for site in (f"{lang}wiki", "enwiki"):
        if site in links:
            title = f"{site[:-4]}:{links[site]['title']}"
            _cache.set(key, title)
            return title
    _cache.set(key, "")
    return None


async def summary(tag: str) -> dict | None:
    """Summary for an OSM-style tag ("en:Title"). Returns {title, extract, url} or None."""
    if (hit := _cache.get(("sum", tag))) is not None:
        return hit or None
    lang, title = parse_tag(tag)
    url = f"https://{lang}.wikipedia.org/api/rest_v1/page/summary/{quote(title.replace(' ', '_'), safe='')}"
    try:
        r = await client().get(url, timeout=8, follow_redirects=True)
        if r.status_code == 404:
            _cache.set(("sum", tag), {})
            return None
        r.raise_for_status()
        data = r.json()
    except Exception as e:  # noqa: BLE001
        raise ServiceError(f"wikipedia {tag}: {e}") from e
    if data.get("type") == "disambiguation" or not data.get("extract"):
        _cache.set(("sum", tag), {})
        return None
    out = {
        "title": data.get("title", title),
        "extract": data["extract"],
        "url": data.get("content_urls", {}).get("desktop", {}).get("page", ""),
        "lang": lang,
    }
    _cache.set(("sum", tag), out)
    return out
