"""Derive the display phase independently of distraction blocking."""

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from .calendar import Event

DEFAULT_SLEEP_TITLES = ("Sleep", "Bedtime")
WIND_DOWN = timedelta(minutes=30)


def display_phase(
    events: Iterable[Event], now: datetime, titles: tuple[str, ...]
) -> str:
    now = now.astimezone(UTC)
    names = {title.strip().casefold() for title in titles}
    phase = "day"
    for event in events:
        if event.all_day or event.summary.strip().casefold() not in names:
            continue
        if event.start <= now < event.end:
            return "bedtime"
        if now < event.start <= now + WIND_DOWN:
            phase = "wind_down"
    return phase
