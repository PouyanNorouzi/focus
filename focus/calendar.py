"""Parse an iCal feed and decide whether we are locked or open right now."""

from __future__ import annotations

import os
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import icalendar
import recurring_ical_events
from icalendar.parser import Contentlines

# Title keywords that mean "lock". Matching is case-insensitive substring.
DEFAULT_LOCK_KEYWORDS = ("job search", "french", "project", "workout")


@dataclass(frozen=True)
class Event:
    """A single concrete calendar event (an occurrence, not a series)."""

    start: datetime
    end: datetime
    summary: str
    uid: str | None = None
    all_day: bool = False


@dataclass(frozen=True)
class State:
    """The decision for a moment in time."""

    locked: bool
    title: str | None
    until: datetime | None


def _system_tz() -> tzinfo:
    """Resolve the machine's timezone with DST rules, when possible."""
    name = os.environ.get("TZ")
    if name:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    try:
        target = Path("/etc/localtime").resolve()
        parts = target.parts
        if "zoneinfo" in parts:
            return ZoneInfo("/".join(parts[parts.index("zoneinfo") + 1 :]))
    except (OSError, ZoneInfoNotFoundError, ValueError):
        pass
    # Last resort: a fixed offset for the current instant (no DST rules).
    return datetime.now().astimezone().tzinfo or UTC


def _calendar_tz(calendar, tz: tzinfo | None) -> tzinfo:
    """Prefer an explicit tz, then the calendar's, then the machine's."""
    if tz is not None:
        return tz
    name = calendar.get("X-WR-TIMEZONE")
    if name:
        try:
            return ZoneInfo(str(name))
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return _system_tz()


def _as_datetime(value, tz: tzinfo) -> datetime | None:
    """Coerce an iCal DTSTART/DTEND value into a tz-aware datetime."""
    if value is None:
        return None
    raw = getattr(value, "dt", value)
    if isinstance(raw, datetime):
        if raw.tzinfo is None:
            raw = raw.replace(tzinfo=tz)
        return raw
    if isinstance(raw, date):
        return datetime.combine(raw, time.min, tzinfo=tz)
    return None


def _validate_recurrence_lines(text: str) -> None:
    # The property parser can drop incomplete rule parts without reporting an error.
    for line in Contentlines.from_ical(text):
        if line.partition(":")[0].partition(";")[0].upper() != "RRULE":
            continue
        _, _, rule = line.parts()
        fields: set[str] = set()
        for part in rule.split(";"):
            name, separator, value = part.partition("=")
            name = name.upper()
            if not separator or not name or not value or "=" in value or name in fields:
                raise ValueError("invalid recurrence rule part")
            fields.add(name)
        if "FREQ" not in fields:
            raise ValueError("recurrence rule requires a frequency")


def _validate_event_sources(calendar: icalendar.Calendar, tz: tzinfo) -> None:
    for component in calendar.walk("VEVENT"):
        duration = getattr(component.get("DURATION"), "dt", None)
        if isinstance(duration, timedelta) and duration < timedelta(0):
            raise ValueError("event duration is negative")

        start = _as_datetime(component.get("DTSTART"), tz)
        end = _as_datetime(component.get("DTEND"), tz)
        if (
            start is not None
            and end is not None
            and end.astimezone(UTC) < start.astimezone(UTC)
        ):
            raise ValueError("event end precedes its start")


def parse_events(
    ical_text: str,
    window_start: datetime,
    window_end: datetime,
    tz: tzinfo | None = None,
    *,
    strict: bool = False,
) -> list[Event]:
    """Parse iCal text and expand recurrences into concrete events in a window."""
    text = ical_text.lstrip("\ufeff")
    if strict:
        _validate_recurrence_lines(text)
    calendar = icalendar.Calendar.from_ical(text)
    tz = _calendar_tz(calendar, tz)
    if strict:
        # Expansion can normalize malformed source events into valid-looking ones.
        _validate_event_sources(calendar, tz)
    query = recurring_ical_events.of(calendar, skip_bad_series=not strict)

    events: list[Event] = []
    for component in query.between(window_start, window_end):
        status = component.get("STATUS")
        if status is not None and str(status).casefold() == "cancelled":
            continue
        start = _as_datetime(component.get("DTSTART"), tz)
        end = _as_datetime(component.get("DTEND"), tz)
        if start is None or end is None or end <= start:
            continue
        uid = component.get("UID")
        start_value = component.decoded("DTSTART")
        events.append(
            Event(
                start,
                end,
                str(component.get("SUMMARY", "")),
                str(uid) if uid else None,
                not isinstance(start_value, datetime),
            )
        )

    events.sort(key=lambda e: (e.start, e.end))
    return events


def event_locks(summary: str, keywords: Iterable[str] = DEFAULT_LOCK_KEYWORDS) -> bool:
    """True when the title matches any locking keyword (case-insensitive)."""
    folded = summary.casefold()
    return any(keyword.casefold() in folded for keyword in keywords)


def evaluate(
    events: Sequence[Event],
    lock_keywords: Iterable[str] = DEFAULT_LOCK_KEYWORDS,
    now: datetime | None = None,
) -> State:
    """Decide locked/open at `now` and when that state changes."""
    if now is None:
        now = datetime.now(UTC)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=UTC)

    active = [e for e in events if e.start <= now < e.end]
    locking_all = [e for e in events if event_locks(e.summary, lock_keywords)]
    locking = [e for e in active if event_locks(e.summary, lock_keywords)]

    if locking:
        until = max(e.end for e in locking)
        # Extend through any later locking block that overlaps the locked run,
        # so "until" is when the lock actually lifts, not just this block.
        extended = True
        while extended:
            extended = False
            for e in locking_all:
                if e.start <= until and e.end > until:
                    until = e.end
                    extended = True
        title = max(locking, key=lambda e: e.end).summary
        return State(locked=True, title=title, until=until)

    title = max(active, key=lambda e: e.end).summary if active else None
    future_locks = [e for e in locking_all if e.start >= now]
    until = min(e.start for e in future_locks) if future_locks else None
    return State(locked=False, title=title, until=until)
