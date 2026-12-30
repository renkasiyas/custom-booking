from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.main import Reservation, create_app, identity, invitation
from app.schedule import load_schedule, openings


@pytest.fixture
def host(monkeypatch):
    monkeypatch.delenv("BOOKING_PROFILE", raising=False)
    return load_schedule()


def epoch(text):
    return int(datetime.fromisoformat(text).timestamp())


def test_hours_and_notice(host):
    now = datetime(2027, 1, 8, 14, 1, tzinfo=UTC)  # Friday 08:01 in Monterrey
    host.days_ahead = 4
    starts = list(host.starts(now))
    assert len(starts) == 11 + 12
    assert starts[0] == epoch("2027-01-08T10:30:00-06:00")
    assert starts[10] == epoch("2027-01-08T15:30:00-06:00")
    assert starts[11] == epoch("2027-01-11T10:00:00-06:00")
    assert starts[-1] == epoch("2027-01-11T15:30:00-06:00")
    host.closed_dates.add(date(2027, 1, 11))
    assert list(host.starts(now)) == starts[:11]


def test_host_local_hours_across_dst(host):
    host.zone = "America/New_York"
    host.days_ahead = 4
    times = list(host.starts(datetime(2027, 3, 12, 10, tzinfo=UTC)))
    assert times[0] == epoch("2027-03-12T10:00:00-05:00")
    assert times[12] == epoch("2027-03-15T10:00:00-04:00")
    assert datetime.fromtimestamp(times[12], ZoneInfo(host.zone)).hour == 10


def test_overlap_and_adjacent_times():
    start = epoch("2027-01-04T10:00:00-06:00")
    times = [start + i * 1800 for i in range(6)]
    intervals = [
        {"start": "2027-01-04T18:00:00Z", "end": "2027-01-04T18:30:00Z"},
        {"start": "2027-01-04T10:42:00-06:00", "end": "2027-01-04T11:12:00-06:00"},
    ]
    assert list(openings(times, 30, intervals)) == [times[0], times[3], times[5]]


def test_invite_payload(host):
    token = "1" * 64
    key = identity("Bearer " + token)
    data = Reservation(start=epoch("2027-01-04T10:00:00-06:00"), name=" Guest ",
                       email="guest@example.com", note="<b>note</b>")
    event = invitation(host, data, key)
    assert event["id"] == key and token not in str(event)
    assert event["attendees"] == [{"displayName": "Guest", "email": "guest@example.com"}]
    assert event["conferenceData"]["createRequest"]["conferenceSolutionKey"]["type"] == "hangoutsMeet"
    assert event["start"]["dateTime"] == "2027-01-04T16:00:00+00:00"
    assert event["end"]["dateTime"] == "2027-01-04T16:30:00+00:00"
    assert "<b>" not in event["description"]
    assert event["visibility"] == "private" and not event["guestsCanInviteOthers"]


@pytest.mark.parametrize("field,value", [
    ("email", "invalid"), ("name", " "), ("name", "a\nb"), ("note", "a"*501),
    ("start", "2027-01-01"), ("duration", 120),
])
def test_request_contract(field, value):
    with pytest.raises(ValidationError):
        Reservation.model_validate({"name":"Guest", "email":"guest@example.com", "start":1, field:value})


def test_no_credentials_fails_closed(host, monkeypatch):
    monkeypatch.delenv("BOOKING_CREDENTIALS", raising=False)
    with TestClient(create_app()) as c:
        page = c.get("/book/")
        assert host.name in page.text and host.zone in page.text
        assert page.headers["referrer-policy"] == "no-referrer"
        assert "no-store" in page.headers["cache-control"]
        assert c.get("/book/booking.js").status_code == c.get("/book/style.css").status_code == 200
        assert c.get("/book/slots").status_code == 503
        assert c.get("/book/meeting").status_code == 422
        headers = {"Authorization": "Bearer " + "f"*64}
        data = {"name":"Guest", "email":"guest@example.com", "start":1}
        for method, route, payload in [
            ("GET","meeting",None), ("POST","meeting",data),
            ("PUT","meeting",{"start":1}), ("DELETE","meeting",None),
            ("POST","meeting/conference",None),
        ]:
            result = c.request(method, "/book/" + route, headers=headers, json=payload)
            assert result.status_code == 503 and "guest@" not in result.text
        data["email"] = "invalid@example"
        result = c.post("/book/meeting", headers=headers, json=data)
        assert result.status_code == 422 and data["email"] not in result.text


def test_simultaneous_claims_and_retry():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    from app.schedule import RecentWrites

    recent = RecentWrites()
    start = 1800000000
    together = Barrier(2)

    def claim(key):
        together.wait(timeout=5)
        return recent.claim(start, key)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(claim, ["one", "two"]))
    assert sorted(results) == [False, True]
    owner, other = ("one", "two") if results[0] else ("two", "one")
    assert recent.claim(start, owner)
    recent.release(start, other)
    assert recent.active() == {start}
    recent.release(start, owner)
    assert recent.claim(start, other)


def test_standalone_page(host, monkeypatch):
    monkeypatch.delenv("BOOKING_CREDENTIALS", raising=False)
    with TestClient(create_app()) as client:
        for route in ["/", "/book"]:
            response = client.get(route)
            assert response.url.path == "/book/"
            assert str(host.site) in response.text
        assert "/assets/" not in client.get("/book/style.css").text
        assert client.get("/profile.example.toml").status_code == 404
