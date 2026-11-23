"""Tour mode: stories about places passed, ready-made tours, "What is this?"."""

from httpx import ASGITransport, AsyncClient

from app.db import session_scope
from app.demo import simulate
from app.engine import trips as engine
from app.main import app
from app.models import User
from app.services import overpass, storyteller, wikipedia
from app.services.http import PlaceCandidate
from tests.conftest import DEST, START, T0, lat_at
from tests.helpers import drive, make_user, notifications, sent_types

WIKI_TEXT = (
    "The Lion of Judah is a statue in Addis Ababa. It stands near the railway station. "
    "It was a symbol of the monarchy. A fourth sentence here."
)


def _wiki(monkeypatch):
    calls = []

    async def summary(tag):
        calls.append(tag)
        return {"title": "Lion", "extract": WIKI_TEXT, "url": "https://en.wikipedia.org/wiki/Lion", "lang": "en"}

    monkeypatch.setattr(wikipedia, "summary", summary)
    return calls


async def _start(user_id: int, mode: str) -> int:
    async with session_scope() as s:
        user = await s.get(User, user_id)
        trip = await engine.create_trip(s, user, PlaceCandidate("Bole Medhanialem", *DEST), now=T0, mode=mode)
        return trip.id


async def test_tour_trip_tells_a_sourced_story_once_with_side(db, channel, scenario, monkeypatch):
    calls = _wiki(monkeypatch)
    scenario.places[0].wikipedia = "en:Lion of Judah (monument)"
    tid = await _start(await make_user(), "tour")
    await drive(tid)

    types = await sent_types(tid)
    assert types.count("tour_story") == 1
    assert "new_place" not in types  # the story replaces the plain "passing X"
    story = next(n for n in await notifications(tid) if n.rule == "tour_story")
    # Driving north; the landmark is slightly east → on the right.
    assert story.text.startswith("🏛 On your right is Lion of Judah.")
    # No API key: the first two sentences of Wikipedia, unchanged, credited.
    assert "It stands near the railway station." in story.text
    assert "A fourth sentence" not in story.text
    assert story.text.endswith("— Source: Wikipedia")
    assert story.params["source"] == "wikipedia" and story.params["has_more"] is True
    assert [a["id"].split(":")[1] for a in story.params["actions"]] == ["more", "skip"]
    assert calls == ["en:Lion of Judah (monument)"]  # fetched once, up front


async def test_commute_trip_is_unchanged(db, channel, scenario, monkeypatch):
    calls = _wiki(monkeypatch)
    scenario.places[0].wikipedia = "en:Lion"
    tid = await _start(await make_user(), "commute")
    await drive(tid)
    types = await sent_types(tid)
    assert "new_place" in types and "tour_story" not in types
    assert calls == []  # no story lookups for commuters


async def test_place_without_story_is_not_announced_in_tour_mode(db, channel, scenario, monkeypatch):
    _wiki(monkeypatch)  # the scenario place has no wikipedia tag and no demo story
    tid = await _start(await make_user(), "tour")
    await drive(tid)
    assert "tour_story" not in await sent_types(tid)


async def test_hand_written_story_wins_over_wikipedia(monkeypatch):
    calls = _wiki(monkeypatch)
    s = await storyteller.story_for("Meskel Square", 9.0106, 38.7613, "en", "en:Meskel Square")
    assert s.source == "menged" and "Meskel festival" in s.short and calls == []
    am = await storyteller.story_for("መስቀል አደባባይ", 9.0106, 38.7613, "am")
    assert am.place == "መስቀል አደባባይ" and "መስቀል" in am.short


async def test_what_is_this_uses_the_compass(db, channel):
    uid = await make_user()
    here = (9.0104, 38.7621)  # between Meskel Square (west) and the Red Terror museum (east)
    async with session_scope() as s:
        user = await s.get(User, uid)
        east = await engine.what_is_this(s, user, *here, heading=90)
        west = await engine.what_is_this(s, user, *here, heading=270)
        nearest = await engine.what_is_this(s, user, *here)
        nothing = await engine.what_is_this(s, user, 8.80, 38.60)
    assert east.name == "Red Terror Martyrs' Memorial Museum" and east.source == "menged"
    assert west.name == "Meskel Square" and "September" in west.text
    assert nearest.name in ("Meskel Square", "Red Terror Martyrs' Memorial Museum")
    assert nothing.name is None and "can't find" in nothing.text


async def test_tour_api(db, channel, fake_services, monkeypatch):
    _wiki(monkeypatch)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        h = {"Authorization": f"Bearer {(await c.post('/v1/devices', json={})).json()['token']}"}

        tours = (await c.get("/v1/tours", headers=h)).json()
        assert {t["id"] for t in tours} == {"piazza_heritage", "arat_to_sidist_kilo", "meskel_square_loop"}
        assert all(5 <= len(t["stops"]) <= 8 and t["stops"][0]["story"] for t in tours)
        assert (await c.get("/v1/tours/nope", headers=h)).status_code == 404

        r = await c.put("/v1/me/settings", headers=h, json={"language": "en", "voice_on": True, "alert_level": "normal", "default_mode": "tour"})
        assert r.json()["default_mode"] == "tour"

        stops = tours[2]["stops"]
        r = await c.post("/v1/trips", headers=h, json={"tour_id": "meskel_square_loop", "start": {"lat": stops[0]["lat"] - 0.001, "lon": stops[0]["lon"]}})
        assert r.status_code == 201, r.text
        trip = r.json()
        assert trip["mode"] == "tour" and trip["tour_id"] == "meskel_square_loop" and trip["dest_name"] == "Lion of Judah monument"
        msgs = (await c.get(f"/v1/trips/{trip['id']}/messages", headers=h)).json()
        assert msgs[0]["type"] == "tour_started" and "5 stops" in msgs[0]["text"]

        # Default mode applies to an ordinary trip too.
        r = await c.post("/v1/trips", headers=h, json={"destination": {"lat": DEST[0], "lon": DEST[1]}, "start": {"lat": START[0], "lon": START[1]}})
        assert r.json()["mode"] == "tour"

        r = await c.get("/v1/what", headers=h, params={"lat": 9.0104, "lon": 38.7621, "heading": 90})
        assert r.json()["name"] == "Red Terror Martyrs' Memorial Museum"


async def test_simulated_walking_tour_tells_every_stop(db, channel, fake_services, monkeypatch):
    uid = await make_user()

    started = []
    real_walk = simulate._walk

    async def no_walk(*args, **kwargs):  # run the walk inline below instead
        started.append(args)

    monkeypatch.setattr(simulate, "_walk", no_walk)
    tid = await simulate.start_tour(uid, "arat_to_sidist_kilo")
    async with session_scope() as s:
        trip = await s.get(engine.Trip, tid)
        t0 = trip.created_at
    await real_walk(tid, 60, t0, sleep=False)

    stories = [n for n in await notifications(tid) if n.rule in ("tour_story", "tour_story_near")]
    names = [n.params["place"] for n in stories]
    assert len(names) == 5 and len(set(names)) == 5, names
    assert names[0] == "Arat Kilo" and names[-1] == "Addis Ababa University, Sidist Kilo"
    assert all(n.params["source"] == "menged" for n in stories)
    assert (await sent_types(tid))[-1] == "arrived"


def test_overpass_keeps_wikipedia_tags():
    places = overpass._parse(
        [{"type": "node", "id": 1, "lat": 9.0, "lon": 38.7, "tags": {"name": "X", "tourism": "museum", "wikipedia": "en:X", "wikidata": "Q1"}}]
    )
    assert places[0].wikipedia == "en:X" and places[0].wikidata == "Q1"
