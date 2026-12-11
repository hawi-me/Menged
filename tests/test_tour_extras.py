"""Then-vs-Now photos, etiquette tips, shared (followed) trips, landmarks."""

from datetime import timedelta

from httpx import ASGITransport, AsyncClient

from app.db import session_scope
from app.demo import simulate
from app.engine import share
from app.engine import trips as engine
from app.main import app
from app.models import User
from app.services import overpass, storyteller
from app.services.http import PlaceCandidate
from tests.conftest import DEST, T0
from tests.helpers import drive, make_user, notifications, sent_types


async def _walk_tour(monkeypatch, tour_id: str, lang: str = "en") -> int:
    uid = await make_user()
    if lang != "en":
        async with session_scope() as s:
            (await s.get(User, uid)).language = lang
    real_walk = simulate._walk

    async def no_walk(*args, **kwargs):
        pass

    monkeypatch.setattr(simulate, "_walk", no_walk)
    tid = await simulate.start_tour(uid, tour_id)
    async with session_scope() as s:
        t0 = (await s.get(engine.Trip, tid)).created_at
    await real_walk(tid, 60, t0, sleep=False)
    return tid


async def test_then_vs_now_rides_on_tour_stories_with_credit(db, channel, fake_services, monkeypatch):
    tid = await _walk_tour(monkeypatch, "piazza_heritage")
    stories = {n.params["demo_id"]: n for n in await notifications(tid) if n.rule.startswith("tour_story")}
    then = stories["st_george"].params["then"]
    assert then["year"] == 1934 and "Mittelholzer" in then["then"]["author"]
    assert then["then"]["license"] == "Public domain" and then["then"]["url"].startswith("https://")
    assert then["now"]["license"] and then["now"]["page"].startswith("https://commons.wikimedia.org/")
    # Places without an old photo carry no `then`.
    assert any(n.params["then"] is None for n in stories.values())


async def test_church_tip_once_in_tour_mode(db, channel, fake_services, monkeypatch):
    tid = await _walk_tour(monkeypatch, "piazza_heritage")
    tips = [n for n in await notifications(tid) if n.rule == "etiquette_tip"]
    contexts = [n.params["context"] for n in tips]
    assert contexts.count("church") == 1, contexts
    church = next(n for n in tips if n.params["context"] == "church")
    assert "shoes" in church.text and church.text.startswith("💡 Local tip")


async def test_no_tips_when_commuting(db, channel, scenario):
    scenario.places[0].tip = "church"
    uid = await make_user()
    async with session_scope() as s:
        user = await s.get(User, uid)
        tid = (await engine.create_trip(s, user, PlaceCandidate("Bole", *DEST), now=T0, mode="commute")).id
    await drive(tid)
    assert "etiquette_tip" not in await sent_types(tid)


async def test_tip_near_a_mosque_from_osm_in_tour_mode(db, channel, scenario):
    scenario.places[0].tip = "mosque"
    uid = await make_user()
    async with session_scope() as s:
        user = await s.get(User, uid)
        tid = (await engine.create_trip(s, user, PlaceCandidate("Bole", *DEST), now=T0, mode="tour")).id
    await drive(tid)
    assert (await sent_types(tid)).count("etiquette_tip") == 1


def test_overpass_tip_context():
    def tip(tags):
        return overpass._parse([{"type": "node", "id": 1, "lat": 9, "lon": 38, "tags": {"name": "X", **tags}}])[0].tip

    assert tip({"amenity": "place_of_worship", "religion": "christian"}) == "church"
    assert tip({"amenity": "place_of_worship", "religion": "muslim"}) == "mosque"
    assert tip({"amenity": "marketplace"}) == "market"
    assert tip({"amenity": "cafe"}) == "coffee"
    assert tip({"tourism": "museum"}) is None


def test_every_tip_and_then_has_both_languages():
    for ctx in ("church", "mosque", "market", "restaurant", "coffee"):
        assert storyteller.tip(ctx, "am")["text"] != storyteller.tip(ctx, "en")["text"]
    withthen = [p for p in storyteller.demo_places() if p.get("then")]
    assert len(withthen) >= 4
    for p in withthen:
        assert set(p["then"]["text"]) == {"en", "am"}
        assert all(p["then"][k]["author"] and p["then"][k]["license"] for k in ("then", "now"))


async def test_shared_trip_followed_in_another_language(db, channel, fake_services, monkeypatch):
    tid = await _walk_tour(monkeypatch, "meskel_square_loop")
    async with session_scope() as s:
        trip = await s.get(engine.Trip, tid)
        (await s.get(User, trip.user_id)).api_token = "owner-token"
    trip = {"id": tid}
    h = {"Authorization": "Bearer owner-token"}
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        sh = (await c.post(f"/v1/trips/{trip['id']}/share", headers=h)).json()
        assert len(sh["code"]) == 6 and sh["url"].endswith("/s/" + sh["code"])
        assert (await c.post(f"/v1/trips/{trip['id']}/share", headers=h)).json()["code"] == sh["code"]  # reused

        en = (await c.get(f"/v1/shared/{sh['code']}", params={"lang": "en"})).json()  # no auth needed
        am = (await c.get(f"/v1/shared/{sh['code'].lower()}", params={"lang": "am"})).json()
        assert en["mode"] == "tour" and en["tour_title"] and am["tour_title"] != en["tour_title"]
        story_en = next(m for m in en["messages"] if m["type"].startswith("tour_story"))
        story_am = next(m for m in am["messages"] if m["type"].startswith("tour_story"))
        assert story_en["params"]["demo_id"] == story_am["params"]["demo_id"] == "unity_park"
        assert "Unity Park" in story_en["text"] and story_am["text"] != story_en["text"]
        assert any("\u1200" <= ch <= "\u137f" for ch in story_am["text"])  # Ethiopic script
        assert "actions" not in story_am["params"]  # the owner's buttons are not shared
        started_am = next(m for m in am["messages"] if m["type"] == "tour_started")
        assert "ቦታዎች" in started_am["text"]
        last = am["messages"][-1]["id"]
        assert (await c.get(f"/v1/shared/{sh['code']}", params={"lang": "am", "since": last})).json()["messages"] == []

        assert (await c.get("/v1/shared/ZZZZZZ")).status_code == 404
        page = await c.get(f"/s/{sh['code']}")
        assert page.status_code == 200 and sh["code"] in page.text and "<html" in page.text

        # Other users can't share my trip.
        other = {"Authorization": f"Bearer {(await c.post('/v1/devices', json={})).json()['token']}"}
        assert (await c.post(f"/v1/trips/{trip['id']}/share", headers=other)).status_code == 404


async def test_expired_share_is_gone(db, channel, scenario):
    uid = await make_user()
    async with session_scope() as s:
        user = await s.get(User, uid)
        trip = await engine.create_trip(s, user, PlaceCandidate("Bole", *DEST), now=T0)
        sh = await share.share_trip(s, trip, now=T0)
        code = sh.code
        assert await share.open_share(s, code, now=T0 + timedelta(hours=1)) is not None
        assert await share.open_share(s, code, now=T0 + timedelta(hours=13)) is None


async def test_landmarks_and_tips_api(db):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        marks = (await c.get("/v1/landmarks", params={"lang": "am"})).json()
        assert len(marks) == 16 and any(m["has_then"] for m in marks)
        assert next(m for m in marks if m["id"] == "meskel_square")["name"] == "መስቀል አደባባይ"
        tip = (await c.get("/v1/tips/coffee")).json()
        assert tip["icon"] == "coffee" and "three rounds" in tip["text"]
        assert (await c.get("/v1/tips/nope")).status_code == 404
