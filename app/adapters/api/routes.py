"""REST API for the mobile app. Same trip engine as the bot; only this adapter
differs. The app speaks messages with its own on-device text-to-speech, so
the server sends text only."""

import secrets
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.adapters.api import schemas
from app.adapters.base import OutMessage
from app.db import get_session, session_scope
from app.engine import share
from app.engine import trips as engine
from app.engine.templates import render
from app.geo import haversine
from app.services import storyteller
from app.models import Notification, Trip, User
from app.services import push
from app.services.http import PlaceCandidate, ServiceError

router = APIRouter(prefix="/v1", tags=["app"])
_bearer = HTTPBearer(auto_error=False)


class AppChannel:
    """Messages are already logged in `notifications` (the app pulls them);
    push only wakes the app sooner."""

    async def send(self, user: User, msg: OutMessage) -> bool:
        await push.send(user.device_token, "Menged", msg.text, {"type": msg.type, "priority": msg.priority})
        return False

    async def update_card(self, user, trip, text) -> int | None:
        return None

    async def close_card(self, user, trip, text) -> None:
        return None


async def current_user(
    creds: HTTPAuthorizationCredentials | None = Depends(_bearer),
    session: AsyncSession = Depends(get_session),
) -> User:
    if creds is None:
        raise HTTPException(401, "missing bearer token")
    user = await session.scalar(select(User).where(User.api_token == creds.credentials))
    if user is None:
        raise HTTPException(401, "invalid token")
    return user


async def own_trip(trip_id: int, user: User, session: AsyncSession) -> Trip:
    trip = await session.get(Trip, trip_id)
    if trip is None or trip.user_id != user.id:
        raise HTTPException(404, "trip not found")
    return trip


def trip_out(trip: Trip) -> schemas.TripOut:
    return schemas.TripOut.model_validate(trip, from_attributes=True)


def message_out(n: Notification) -> schemas.MessageOut:
    return schemas.MessageOut(
        id=n.id, type=n.rule, priority=n.priority, text=n.text, params=n.params or {}, sent_at=n.sent_at
    )


# --- Devices & settings ---------------------------------------------------------------
@router.post("/devices", response_model=schemas.DeviceOut)
async def register_device(body: schemas.DeviceIn, session: AsyncSession = Depends(get_session)):
    token = secrets.token_urlsafe(32)
    user = User(
        channel="app",
        device_token=body.device_token,
        api_token=token,
        language=body.language if body.language in ("en", "am") else "en",
        voice_on=True,
    )
    session.add(user)
    await session.flush()
    return schemas.DeviceOut(user_id=user.id, token=token)


@router.get("/me/settings", response_model=schemas.Settings)
async def get_settings_(user: User = Depends(current_user)):
    return schemas.Settings(
        language=user.language, voice_on=user.voice_on, alert_level=user.alert_level, default_mode=user.default_mode
    )


@router.put("/me/settings", response_model=schemas.Settings)
async def put_settings(body: schemas.Settings, user: User = Depends(current_user), session: AsyncSession = Depends(get_session)):
    user = await session.merge(user)
    user.language, user.voice_on, user.alert_level = body.language, body.voice_on, body.alert_level
    user.default_mode = body.default_mode
    return body


# --- Places ------------------------------------------------------------------------------
@router.get("/places/search", response_model=list[schemas.PlaceOut])
async def search_places(q: str = Query(min_length=2), user: User = Depends(current_user)):
    try:
        results = await engine.search_destination(q, user.language, limit=5)
    except ServiceError:
        raise HTTPException(503, "map search unavailable")
    return [schemas.PlaceOut(name=c.name, lat=c.lat, lon=c.lon, detail=c.detail) for c in results]


@router.get("/places/nearby", response_model=list[schemas.PlaceOut])
async def nearby_places(
    lat: float,
    lon: float,
    kind: str = "restaurant",
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    if kind not in ("restaurant", "food", "cafe"):
        raise HTTPException(400, "supported kinds: restaurant, cafe, food")
    trip = await engine.open_trip(session, user.id)
    places = await engine.nearby_food(session, user, lat, lon, trip)
    return [schemas.PlaceOut(name=p.name, lat=p.lat, lon=p.lon, kind=p.kind, meters=p.meters) for p in places]


@router.get("/where", response_model=schemas.WhereOut)
async def where(lat: float, lon: float, user: User = Depends(current_user), session: AsyncSession = Depends(get_session)):
    trip = await engine.open_trip(session, user.id)
    return schemas.WhereOut(text=await engine.where_am_i(session, user, lat, lon, trip))


# --- Trips ---------------------------------------------------------------------------------
@router.post("/trips", response_model=schemas.TripOut, status_code=201)
async def create_trip(body: schemas.TripIn, user: User = Depends(current_user), session: AsyncSession = Depends(get_session)):
    user = await session.merge(user)
    if body.tour_id is not None:
        dest = engine.tour_destination(body.tour_id)
        if dest is None:
            raise HTTPException(404, "tour not found")
    elif body.destination is not None:
        dest = PlaceCandidate(body.destination.name or "Destination", body.destination.lat, body.destination.lon)
    elif body.destination_query:
        try:
            found = await engine.search_destination(body.destination_query, user.language, limit=1)
        except ServiceError:
            raise HTTPException(503, "map search unavailable")
        if not found:
            raise HTTPException(404, "destination not found")
        dest = found[0]
    else:
        raise HTTPException(422, "destination or destination_query is required")
    start = (body.start.lat, body.start.lon) if body.start else None
    trip = await engine.create_trip(session, user, dest, start=start, mode=body.mode, tour_id=body.tour_id)
    return trip_out(trip)


@router.get("/trips/{trip_id}", response_model=schemas.TripOut)
async def get_trip(trip_id: int, user: User = Depends(current_user), session: AsyncSession = Depends(get_session)):
    return trip_out(await own_trip(trip_id, user, session))


@router.post("/trips/{trip_id}/locations", response_model=schemas.LocationsOut)
async def post_locations(
    trip_id: int, body: schemas.LocationsIn, user: User = Depends(current_user), session: AsyncSession = Depends(get_session)
):
    trip = await own_trip(trip_id, user, session)
    before = await session.scalar(select(func.max(Notification.id)).where(Notification.trip_id == trip.id)) or 0
    async with engine.trip_lock(trip.id):
        for p in body.points:  # the app sends them oldest first
            await engine.add_location(session, trip, p.lat, p.lon, p.accuracy_m, recorded_at=p.recorded_at)
    rows = await session.scalars(
        select(Notification).where(Notification.trip_id == trip.id, Notification.id > before).order_by(Notification.id)
    )
    return schemas.LocationsOut(trip=trip_out(trip), messages=[message_out(n) for n in rows])


@router.get("/trips/{trip_id}/messages", response_model=list[schemas.MessageOut])
async def get_messages(
    trip_id: int,
    since: int = Query(0, description="Return messages with id greater than this"),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    trip = await own_trip(trip_id, user, session)
    rows = await session.scalars(
        select(Notification).where(Notification.trip_id == trip.id, Notification.id > since).order_by(Notification.id)
    )
    return [message_out(n) for n in rows]


@router.post("/trips/{trip_id}/end", response_model=schemas.TripOut)
async def end_trip(trip_id: int, user: User = Depends(current_user), session: AsyncSession = Depends(get_session)):
    trip = await own_trip(trip_id, user, session)
    async with engine.trip_lock(trip.id):
        await engine.end_trip(session, trip, "user")
    return trip_out(trip)



# --- Tour mode --------------------------------------------------------------------------
def tour_out(t: dict, lang: str) -> schemas.TourOut:
    stops = [storyteller.demo_by_id(i) for i in t["stops"]]
    d = sum(haversine(a["lat"], a["lon"], b["lat"], b["lon"]) for a, b in zip(stops, stops[1:])) * 1.2
    return schemas.TourOut(
        id=t["id"],
        title=t["title"].get(lang) or t["title"]["en"],
        summary=t["summary"].get(lang) or t["summary"]["en"],
        stops=[
            schemas.TourStop(id=p["id"], name=(st := storyteller.demo_story(p, lang)).place, lat=p["lat"], lon=p["lon"], story=st.short)
            for p in stops
        ],
        distance_m=round(d),
        minutes=max(1, round(d / 1.3 / 60 + len(stops) * 3)),  # walking + a few minutes per stop
    )


@router.get("/tours", response_model=list[schemas.TourOut])
async def list_tours(user: User = Depends(current_user)):
    return [tour_out(t, user.language) for t in storyteller.tours()]


@router.get("/tours/{tour_id}", response_model=schemas.TourOut)
async def get_tour(tour_id: str, user: User = Depends(current_user)):
    t = storyteller.tour_by_id(tour_id)
    if t is None:
        raise HTTPException(404, "tour not found")
    return tour_out(t, user.language)


@router.post("/tours/{tour_id}/simulate", response_model=schemas.TripOut, status_code=201)
async def simulate_tour(tour_id: str, speedup: float = 8.0, user: User = Depends(current_user)):
    """Demo: walk the tour on a virtual clock through the real engine (no GPS needed).
    Poll /v1/trips/{id}/messages for the stories."""
    from app.demo import simulate

    if storyteller.tour_by_id(tour_id) is None:
        raise HTTPException(404, "tour not found")
    trip_id = await simulate.start_tour(user.id, tour_id, speedup=speedup)
    async with session_scope() as session:
        trip = await session.get(Trip, trip_id)
        return trip_out(trip)


@router.get("/trips/{trip_id}/places/{place_id}/story", response_model=schemas.StoryOut)
async def place_story(trip_id: int, place_id: int, user: User = Depends(current_user), session: AsyncSession = Depends(get_session)):
    """"Tell me more": the long story for a place announced on this trip."""
    place = await engine.tour_place(session, trip_id, place_id, user)
    if place is None or not place.story_short:
        raise HTTPException(404, "no story for this place")
    return schemas.StoryOut(
        place_id=place.id,
        place=place.display_name(user.language),
        short=place.story_short,
        long=place.story_long or place.story_short,
        source=place.story_source or "menged",
        source_url=place.story_url or "",
        credit=render("tour_credit", user.language) if place.story_source == "wikipedia" else None,
    )


@router.get("/what", response_model=schemas.WhatOut)
async def what(
    lat: float,
    lon: float,
    heading: float | None = Query(None, ge=0, le=360, description="Compass heading the phone points to"),
    user: User = Depends(current_user),
    session: AsyncSession = Depends(get_session),
):
    """"What is this?": the named place in front of the user (or nearest without a heading)."""
    trip = await engine.open_trip(session, user.id)
    r = await engine.what_is_this(session, user, lat, lon, heading, trip)
    return schemas.WhatOut(
        text=r.text, name=r.name, source=r.source, source_url=r.url, lat=r.lat, lon=r.lon, distance_m=r.distance_m
    )


# --- Group / ride-share sync ----------------------------------------------------------
@router.post("/trips/{trip_id}/share", response_model=schemas.ShareOut)
async def share_trip(trip_id: int, user: User = Depends(current_user), session: AsyncSession = Depends(get_session)):
    """A link (and short code) friends can open to follow this trip live, in their own language."""
    trip = await own_trip(trip_id, user, session)
    sh = await share.share_trip(session, trip)
    return schemas.ShareOut(code=sh.code, url=share.share_url(sh.code), expires_at=sh.expires_at)


@router.get("/shared/{code}", response_model=schemas.SharedTripOut)
async def shared_trip(
    code: str,
    lang: str = Query("en", pattern="^(en|am)$"),
    since: int = Query(0, description="Only messages with id greater than this"),
    session: AsyncSession = Depends(get_session),
):
    """Follow a shared trip (no account needed). Messages are re-rendered in `lang`."""
    found = await share.open_share(session, code)
    if found is None:
        raise HTTPException(404, "link expired or not found")
    sh, trip = found
    tour = storyteller.tour_by_id(trip.tour_id) if trip.tour_id else None
    return schemas.SharedTripOut(
        code=sh.code,
        status=trip.status,
        mode=trip.mode,
        dest_name=trip.dest_name,
        tour_title=(tour["title"].get(lang) or tour["title"]["en"]) if tour else None,
        distance_left_m=trip.distance_left_m,
        time_left_s=trip.time_left_s,
        last_lat=trip.last_lat,
        last_lon=trip.last_lon,
        expires_at=sh.expires_at,
        ended=trip.ended_at is not None,
        messages=[schemas.MessageOut(**m) for m in await share.follower_feed(session, trip, lang, since)],
    )


# --- Landmarks & tips (stamp passport, etiquette) -------------------------------------
@router.get("/landmarks", response_model=list[schemas.LandmarkOut])
async def landmarks(lang: str = Query("en", pattern="^(en|am)$")):
    """Every place with a hand-written story: the stamps of the passport."""
    return [
        schemas.LandmarkOut(
            id=p["id"],
            name=storyteller.demo_story(p, lang).place,
            lat=p["lat"],
            lon=p["lon"],
            has_then=bool(p.get("then")),
            tip=p.get("tip"),
        )
        for p in storyteller.demo_places()
    ]


@router.get("/tips/{context}", response_model=schemas.TipOut)
async def get_tip(context: str, lang: str = Query("en", pattern="^(en|am)$")):
    t = storyteller.tip(context, lang)
    if t is None:
        raise HTTPException(404, "no tip for this context")
    return schemas.TipOut(**t)


# --- Follower web page (friends without the app) ---------------------------------------
public_router = APIRouter(tags=["share"])
_PAGE = (Path(__file__).parent / "follow.html").read_text(encoding="utf-8")


@public_router.get("/s/{code}", response_class=HTMLResponse, include_in_schema=False)
async def follow_page(code: str):
    return HTMLResponse(_PAGE.replace("__CODE__", share.normalize_code(code)))
