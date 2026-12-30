import os
import tomllib
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from threading import Lock
from time import monotonic
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, EmailStr, Field, HttpUrl, model_validator

ROOT = Path(__file__).resolve().parents[1]


class Schedule(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    site: HttpUrl
    email: EmailStr
    title: str
    description: str
    zone: str
    duration: int = Field(ge=5, le=480)
    notice_hours: int = Field(ge=0)
    days_ahead: int | None = Field(default=None, ge=1, le=90)
    weeks_ahead: int | None = Field(default=None, ge=0, le=12)
    show_weekends: bool = True
    weekdays: set[int]
    opens: time
    closes: time
    closed_dates: set[date]

    @model_validator(mode="after")
    def check_hours(self):
        ZoneInfo(self.zone)
        if (self.days_ahead is None) == (self.weeks_ahead is None):
            raise ValueError("Set exactly one of days_ahead or weeks_ahead")
        if self.opens >= self.closes or not self.weekdays <= set(range(1, 8)):
            raise ValueError("Use ISO weekdays and a same-day time range")
        return self

    def week_start(self, now: datetime) -> date:
        today = now.astimezone(ZoneInfo(self.zone)).date()
        return today - timedelta(days=today.weekday())

    def starts(self, now: datetime):
        zone = ZoneInfo(self.zone)
        first = now.astimezone(zone).date()
        earliest = now + timedelta(hours=self.notice_hours)
        step = timedelta(minutes=self.duration)
        days = self.days_ahead
        if self.weeks_ahead is not None:
            stop = self.week_start(now) + timedelta(weeks=self.weeks_ahead + 1)
            days = (stop - first).days
        for offset in range(days):
            day = first + timedelta(days=offset)
            if not self.show_weekends and day.weekday() >= 5:
                continue
            if day.isoweekday() not in self.weekdays or day in self.closed_dates:
                continue
            cursor = datetime.combine(day, self.opens, zone).astimezone(UTC)
            end = datetime.combine(day, self.closes, zone).astimezone(UTC)
            while cursor + step <= end:
                if cursor >= earliest and cursor.astimezone(zone).date() == day:
                    yield int(cursor.timestamp())
                cursor += step


def load_schedule():
    path = Path(os.getenv("BOOKING_PROFILE", ROOT / "profile.example.toml"))
    with path.open("rb") as source:
        return Schedule.model_validate(tomllib.load(source))


def openings(starts, duration, busy):
    """Exclude partial overlaps. Calendar intervals have an exclusive end."""
    intervals = sorted((datetime.fromisoformat(item["start"]).timestamp(),
                        datetime.fromisoformat(item["end"]).timestamp()) for item in busy)
    cursor = 0
    for start in starts:
        while cursor < len(intervals) and intervals[cursor][1] <= start:
            cursor += 1
        if cursor == len(intervals) or intervals[cursor][0] >= start + duration * 60:
            yield start


class RecentWrites:
    """Bridge the delay between a Calendar write and its visibility in free/busy."""

    def __init__(self):
        self.lock = Lock()
        self.holds = {}

    def claim(self, start, key):
        with self.lock:
            now = monotonic()
            owner, expiry = self.holds.get(start, (None, 0))
            if expiry > now and owner != key:
                return False
            # Keep the hold after a timeout too. The same guest can reconcile immediately.
            self.holds[start] = (key, now + 90)
            return True

    def release(self, start, key):
        with self.lock:
            if self.holds.get(start, (None,))[0] == key:
                del self.holds[start]

    def active(self):
        with self.lock:
            now = monotonic()
            self.holds = {k: v for k, v in self.holds.items() if v[1] > now}
            return set(self.holds)
