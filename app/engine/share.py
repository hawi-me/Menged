"""Group / ride-share sync: a read-only link to follow someone's trip live.

Followers get the same messages, re-rendered in *their* language: most
messages are templates (re-rendered from their params), tour stories come
from the hand-written stories (which exist in every language), and tips from
tips.json. Wikipedia stories only exist in the owner's language and are
passed through as they are.
"""

import secrets
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.engine.notifications import tour_text
from app.engine.templates import render
from app.models import Notification, Trip, TripShare, utcnow
from app.services import storyteller

# No 0/O/1/I/L: codes are read aloud and typed by hand.
_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"


def new_code(n: int = 6) -> str:
    return "".join(secrets.choice(_ALPHABET) for _ in range(n))


def normalize_code(code: str) -> str:
    return "".join(c for c in code.upper() if c.isalnum())


async def share_trip(session: AsyncSession, trip: Trip, now: datetime | None = None) -> TripShare:
    """The trip's share link (reuses a live one)."""
    now = now or utcnow()
    existing = await session.scalar(
        select(TripShare).where(TripShare.trip_id == trip.id, TripShare.expires_at > now).order_by(TripShare.id.desc())
    )
    if existing:
        return existing
    for _ in range(5):
        code = new_code()
        if not await session.scalar(select(TripShare.id).where(TripShare.code == code)):
            break
    share = TripShare(code=code, trip_id=trip.id, expires_at=now + timedelta(hours=get_settings().share_hours))
    session.add(share)
    await session.flush()
    return share


async def open_share(session: AsyncSession, code: str, now: datetime | None = None) -> tuple[TripShare, Trip] | None:
    now = now or utcnow()
    share = await session.scalar(select(TripShare).where(TripShare.code == normalize_code(code)))
    if share is None or share.expires_at <= now:
        return None
    trip = await session.get(Trip, share.trip_id)
    return (share, trip) if trip else None


def share_url(code: str) -> str:
    base = get_settings().public_base_url or ""
    return f"{base}/s/{code}"


def follower_message(n: Notification, lang: str) -> dict:
    """One message as a follower in `lang` sees it: {id, type, priority, text, params, sent_at}."""
    params = dict(n.params or {})
    type_ = params.pop("type", n.rule)
    params.pop("actions", None)  # buttons belong to the owner
    text = n.text
    try:
        if type_ in ("tour_story", "tour_story_near") and params.get("demo_id"):
            p = storyteller.demo_by_id(params["demo_id"])
            if p:
                st = storyteller.demo_story(p, lang)
                type_, text = tour_text_for(lang, st.place, st.short, params.get("side"))
                params["place"] = st.place
                params["then"] = storyteller.then_now(p["id"], lang)
        elif type_ == "etiquette_tip" and params.get("context"):
            t = storyteller.tip(params["context"], lang)
            if t:
                params.update(t)
                text = render("etiquette_tip", lang, title=t["title"], text=t["text"])
        elif type_ not in ("tour_story", "tour_story_near"):
            text = render(type_, lang, **params)
    except (KeyError, IndexError, ValueError):
        text = n.text  # not a template, or params don't fit: keep the owner's text
    return {"id": n.id, "type": type_, "priority": n.priority, "text": text, "params": params, "sent_at": n.sent_at}


class _Lang:
    def __init__(self, lang: str):
        self.language = lang


def tour_text_for(lang: str, place: str, story: str, side: str | None) -> tuple[str, str]:
    return tour_text(_Lang(lang), place, story, side)  # type: ignore[arg-type]


async def follower_feed(session: AsyncSession, trip: Trip, lang: str, since: int = 0) -> list[dict]:
    rows = await session.scalars(
        select(Notification).where(Notification.trip_id == trip.id, Notification.id > since).order_by(Notification.id)
    )
    return [follower_message(n, lang) for n in rows]
