from contextlib import asynccontextmanager
from datetime import UTC, datetime
from hashlib import sha256
from html import escape
from pathlib import Path
from threading import Lock
from typing import Annotated
from uuid import uuid4

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, EmailStr, Field

from .google import Google, Unavailable, iso
from .schedule import RecentWrites, load_schedule, openings

HERE = Path(__file__).parent
templates = Jinja2Templates(directory=HERE)


class Choice(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    start: int = Field(strict=True, gt=0, lt=2**40)


class Reservation(Choice):
    name: str = Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")
    email: EmailStr
    note: str = Field(default="", max_length=500)


def identity(authorization: Annotated[str, Header(pattern=r"^Bearer [0-9a-f]{64}$")]):
    return sha256(authorization[7:].encode()).hexdigest()


Key = Annotated[str, Depends(identity)]


def bounds(start, duration):
    return {"start": {"dateTime": iso(start)}, "end": {"dateTime": iso(start + duration * 60)}}


def conference():
    return {"createRequest": {"requestId": uuid4().hex,
                              "conferenceSolutionKey": {"type": "hangoutsMeet"}}}


def invitation(profile, data, key):
    return {
        "id": key, "summary": f"{profile.title} with {profile.name}",
        "visibility": "private", "guestsCanInviteOthers": False,
        "description": escape(data.name + "\n" + data.note),
        "attendees": [{"email": str(data.email), "displayName": data.name}],
        "extendedProperties": {"private": {"booking": key}},
        "conferenceData": conference(),
        **bounds(data.start, profile.duration),
    }


def seconds(event, field):
    return int(datetime.fromisoformat(event[field]["dateTime"]).timestamp())


def receipt(event):
    url = event.get("hangoutLink", "")
    ready = url.startswith("https://meet.google.com/")
    return JSONResponse({"start": seconds(event, "start"), "end": seconds(event, "end"),
                         "meet": url if ready else None}, status_code=200 if ready else 202)


def create_app():
    profile = load_schedule()
    google = Google(profile.email)
    recent = RecentWrites()
    writes = Lock()  # One process per host. Serialize the final free/busy check and mutation.

    @asynccontextmanager
    async def lifespan(app):
        yield
        google.client.close()

    app = FastAPI(openapi_url=None, lifespan=lifespan)

    def failed(request, exc):
        return JSONResponse({"detail": "Google Calendar couldn’t verify this request. Please retry."},
                            status_code=503)

    for error in (Unavailable, httpx.HTTPError, OSError, KeyError, ValueError):
        app.add_exception_handler(error, failed)

    @app.middleware("http")
    async def protect(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
        )
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        field = exc.errors()[0]["loc"][-1]
        message = {"email": "Enter a valid email address.", "name": "Enter your name.",
                   "note": "Keep your note to 500 characters."}.get(field, "Check your booking details.")
        return JSONResponse({"detail": message, "field": field}, status_code=422)

    @app.get("/")
    @app.get("/book")
    def home():
        return RedirectResponse("/book/", status_code=308)

    @app.get("/book/")
    def page(request: Request):
        return templates.TemplateResponse(request=request, name="index.html", context={"host": profile})

    @app.get("/book/style.css")
    def style():
        return FileResponse(HERE / "style.css")

    @app.get("/book/booking.js")
    def script():
        return FileResponse(HERE / "booking.js")

    @app.get("/book/slots")
    def slots(response: Response):
        now = datetime.now(UTC)
        if profile.weeks_ahead is not None:
            response.headers["X-Booking-Week-Start"] = profile.week_start(now).isoformat()
        starts = list(profile.starts(now))
        if not starts:
            return []
        busy = google.busy(starts[0], starts[-1] + profile.duration * 60)
        held = recent.active()
        return [t for t in openings(starts, profile.duration, busy) if t not in held]

    def claim_slot(start, key):
        if start in profile.starts(datetime.now(UTC)):
            busy = google.busy(start, start + profile.duration * 60)
            if not busy and recent.claim(start, key):
                return
        raise HTTPException(409, "That time is no longer available. Choose another time.")

    def current(key):
        event = google.event(key)
        if not event:
            raise HTTPException(404, "This booking link is invalid or has been cancelled.")
        return event

    @app.get("/book/meeting")
    def details(key: Key):
        return receipt(current(key))

    @app.post("/book/meeting")
    def reserve(data: Reservation, key: Key):
        if data.email.casefold() == profile.email.casefold():
            raise HTTPException(422, "Use your own email address.")
        with writes:
            event = google.event(key)
            if not event:
                claim_slot(data.start, key)
                event = google.insert(invitation(profile, data, key))
            return receipt(event)

    @app.post("/book/meeting/conference")
    def retry_conference(key: Key):
        with writes:
            event = current(key)
            upcoming(event)
            if (event.get("conferenceData", {}).get("createRequest", {})
                  .get("status", {}).get("statusCode") == "failure"):
                event = google.update(event, {"conferenceData": conference()})
            return receipt(event)

    def upcoming(event):
        if seconds(event, "start") <= datetime.now(UTC).timestamp():
            raise HTTPException(410, "This meeting has already started.")

    @app.put("/book/meeting")
    def move(data: Choice, key: Key):
        with writes:
            event = current(key)
            upcoming(event)
            previous = seconds(event, "start")
            if previous != data.start:
                claim_slot(data.start, key)
                event = google.update(event, bounds(data.start, profile.duration))
                recent.release(previous, key)
            return receipt(event)

    @app.delete("/book/meeting", status_code=204)
    def cancel(key: Key):
        with writes:
            event = google.event(key)
            if event:
                upcoming(event)
                google.delete(event)
                recent.release(seconds(event, "start"), key)

    return app
