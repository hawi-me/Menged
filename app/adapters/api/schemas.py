"""Request and response bodies for the mobile app API (/v1)."""

from datetime import datetime

from pydantic import BaseModel, Field


class DeviceIn(BaseModel):
    device_token: str | None = Field(None, description="FCM registration token, if push is used")
    language: str = "en"


class DeviceOut(BaseModel):
    user_id: int
    token: str


class Point(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    name: str | None = None


class TripIn(BaseModel):
    destination: Point | None = Field(None, description="A place picked from /v1/places/search")
    destination_query: str | None = Field(None, description="Free text; the best search match is used")
    start: Point | None = Field(None, description="Current position; routes the trip immediately")
    mode: str | None = Field(None, pattern="^(commute|tour)$", description="Default: the user's default_mode")
    tour_id: str | None = Field(None, description="A ready-made walking tour from /v1/tours")


class TripOut(BaseModel):
    id: int
    status: str
    mode: str = "commute"
    tour_id: str | None = None
    dest_name: str
    dest_lat: float
    dest_lon: float
    start_name: str | None
    distance_m: float | None
    duration_s: float | None
    distance_left_m: float | None
    time_left_s: float | None
    current_street: str | None
    route_line: str | None
    started_at: datetime | None
    ended_at: datetime | None


class LocationIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    accuracy_m: float | None = None
    recorded_at: datetime | None = None


class LocationsIn(BaseModel):
    points: list[LocationIn] = Field(min_length=1, max_length=100)


class MessageOut(BaseModel):
    id: int
    type: str
    priority: str
    text: str
    params: dict
    sent_at: datetime


class LocationsOut(BaseModel):
    trip: TripOut
    messages: list[MessageOut]


class PlaceOut(BaseModel):
    name: str
    lat: float
    lon: float
    detail: str = ""
    kind: str | None = None
    meters: int | None = None


class Settings(BaseModel):
    language: str = Field("en", pattern="^(en|am)$")
    voice_on: bool = True
    alert_level: str = Field("normal", pattern="^(quiet|normal|chatty)$")
    default_mode: str = Field("commute", pattern="^(commute|tour)$")


class WhereOut(BaseModel):
    text: str


class TourStop(BaseModel):
    id: str
    name: str
    lat: float
    lon: float
    story: str


class TourOut(BaseModel):
    id: str
    title: str
    summary: str
    stops: list[TourStop]
    distance_m: float
    minutes: int


class StoryOut(BaseModel):
    place_id: int
    place: str
    short: str
    long: str
    source: str  # menged | wikipedia
    source_url: str = ""
    credit: str | None = None  # text to show on screen, e.g. "Source: Wikipedia"


class WhatOut(BaseModel):
    text: str
    name: str | None = None
    source: str | None = None
    source_url: str = ""
    lat: float | None = None
    lon: float | None = None
    distance_m: float | None = None


class ShareOut(BaseModel):
    code: str
    url: str
    expires_at: datetime


class SharedTripOut(BaseModel):
    code: str
    status: str
    mode: str
    dest_name: str
    tour_title: str | None = None
    distance_left_m: float | None = None
    time_left_s: float | None = None
    last_lat: float | None = None
    last_lon: float | None = None
    expires_at: datetime
    ended: bool
    messages: list[MessageOut]


class LandmarkOut(BaseModel):
    id: str
    name: str
    lat: float
    lon: float
    has_then: bool
    tip: str | None = None


class TipOut(BaseModel):
    context: str
    icon: str
    title: str
    text: str
