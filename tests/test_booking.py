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


def test_calendar_weeks_roll_over_at_host_midnight(host):
    profile = host.model_dump(exclude={"days_ahead"})
    profile.update(weeks_ahead=2, show_weekends=False, weekdays=set(range(1, 8)), notice_hours=24)
    schedule = type(host)(**profile)
    now = datetime.fromisoformat("2026-12-30T15:00:00-06:00")
    times = list(schedule.starts(now))
    assert schedule.week_start(now) == date(2026, 12, 28)
    assert times[0] == epoch("2026-12-31T15:00:00-06:00")
    assert times[-1] == epoch("2027-01-15T15:30:00-06:00")
    assert all(datetime.fromtimestamp(t, ZoneInfo(schedule.zone)).weekday() < 5 for t in times)

    # It is already Monday in UTC while the host is still on Sunday.
    before = datetime(2027, 1, 4, 5, 59, tzinfo=UTC)
    after = datetime(2027, 1, 4, 6, 0, tzinfo=UTC)
    assert list(schedule.starts(before))[-1] == times[-1]
    assert list(schedule.starts(after))[-1] == epoch("2027-01-22T15:30:00-06:00")
    schedule.show_weekends = True
    assert list(schedule.starts(now))[-1] == epoch("2027-01-17T15:30:00-06:00")
    schedule.weeks_ahead = 0
    assert list(schedule.starts(now))[-1] == epoch("2027-01-03T15:30:00-06:00")


def test_window_configuration(host):
    assert host.show_weekends and host.weeks_ahead is None
    fields = host.model_dump(exclude={"days_ahead"})
    for args in [{}, {"weeks_ahead": -1}, {"weeks_ahead": 13},
                 {"weeks_ahead": 2, "days_ahead": 30}]:
        with pytest.raises(ValidationError):
            type(host)(**(fields | args))


def test_week_grid_and_booking_boundary(host, monkeypatch):
    import app.main as main

    class Clock(datetime):
        @classmethod
        def now(cls, tz):
            return datetime(2026, 12, 30, 21, tzinfo=UTC).astimezone(tz)

    host.days_ahead, host.weeks_ahead, host.show_weekends = None, 2, False
    monkeypatch.setattr(main, "datetime", Clock)
    monkeypatch.setattr(main, "load_schedule", lambda: host)
    monkeypatch.setattr(main.Google, "busy", lambda *args: [])
    monkeypatch.setattr(main.Google, "event", lambda *args: None)
    headers = {"Authorization": "Bearer " + "a" * 64}
    with TestClient(create_app()) as client:
        page = client.get("/book/").text
        assert 'data-weeks="3"' in page and 'data-weekends="false"' in page
        assert '<span>Sa</span>' not in page and 'id="next"' not in page
        slots = client.get("/book/slots")
        assert slots.headers["X-Booking-Week-Start"] == "2026-12-28"
        assert slots.json()[-1] == epoch("2027-01-15T15:30:00-06:00")
        data = {"name":"Guest", "email":"guest@example.com", "start":epoch("2027-01-18T10:00:00-06:00")}
        assert client.post("/book/meeting", headers=headers, json=data).status_code == 409
        event = {"start": {"dateTime": "2027-01-04T10:00:00-06:00"}}
        monkeypatch.setattr(main.Google, "event", lambda *args: event)
        assert client.put("/book/meeting", headers=headers, json={"start":data["start"]}).status_code == 409
