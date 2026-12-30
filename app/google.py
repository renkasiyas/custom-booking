import json
import os
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from time import monotonic

import httpx

API = "https://www.googleapis.com/calendar/v3"
EVENTS = "/calendars/primary/events"
SCOPES = ["https://www.googleapis.com/auth/calendar." + scope
          for scope in ("calendars.readonly", "freebusy", "events.owned")]


class Unavailable(Exception):
    pass


def iso(seconds):
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def verify(client, token, host):
    response = client.get(API + "/calendars/primary", headers={"Authorization": "Bearer " + token})
    if not response.is_success:
        raise Unavailable("Cannot verify primary calendar")
    calendar = response.json()
    if calendar["id"].casefold() != host.casefold():
        raise Unavailable("Wrong primary calendar")
    if "hangoutsMeet" not in calendar.get("conferenceProperties", {}).get("allowedConferenceSolutionTypes", []):
        raise Unavailable("Google Meet unavailable on this calendar")


class Google:
    def __init__(self, email):
        self.email = email
        self.client = httpx.Client(timeout=8)
        self.lock = Lock()
        self.expires = 0

    def access_token(self):
        with self.lock:
            if monotonic() < self.expires:
                return self.token
            path = os.getenv("BOOKING_CREDENTIALS")
            if not path:
                raise Unavailable("Missing BOOKING_CREDENTIALS")
            credentials = json.loads(Path(path).read_text())
            fields = {k: credentials[k] for k in ("client_id", "client_secret", "refresh_token")}
            result = self.client.post("https://oauth2.googleapis.com/token",
                                      data={**fields, "grant_type": "refresh_token"})
            if not result.is_success:
                raise Unavailable("Cannot refresh calendar access")
            data = result.json()
            verify(self.client, data["access_token"], self.email)
            self.token = data["access_token"]
            self.expires = monotonic() + data["expires_in"] - 90
            return self.token

    def call(self, method, route, *, etag=None, **kwargs):
        headers = {"Authorization": "Bearer " + self.access_token()}
        if etag:
            headers["If-Match"] = etag
        response = self.client.request(method, API + route, headers=headers, **kwargs)
        if response.status_code == 401:
            self.expires = 0
        if response.status_code in (404, 410) and method in ("GET", "DELETE"):
            return None
        if not response.is_success:
            raise Unavailable(f"Calendar returned {response.status_code}")
        if method != "DELETE":
            return response.json()

    def busy(self, start, end):
        result = self.call("POST", "/freeBusy", json={
            "timeMin": iso(start), "timeMax": iso(end), "items": [{"id": "primary"}],
        })["calendars"]["primary"]
        if result.get("errors"):
            raise Unavailable("Cannot verify availability")
        return result["busy"]

    def event(self, uid):
        event = self.call("GET", EVENTS + "/" + uid)
        if not event or event["status"] == "cancelled":
            return None
        if event.get("extendedProperties", {}).get("private", {}).get("booking") != uid:
            raise Unavailable("Unknown calendar event")
        return event

    def insert(self, body):
        return self.call("POST", EVENTS, json=body,
                         params={"conferenceDataVersion": 1, "sendUpdates": "all"})

    def update(self, event, changes):
        return self.call("PATCH", EVENTS + "/" + event["id"], json=changes, etag=event["etag"],
                         params={"conferenceDataVersion": 1, "sendUpdates": "all"})

    def delete(self, event):
        self.call("DELETE", EVENTS + "/" + event["id"], etag=event["etag"],
                  params={"sendUpdates": "all"})
