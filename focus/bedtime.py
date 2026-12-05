"""Derive the display phase independently of distraction blocking."""

from collections.abc import Iterable
from datetime import UTC, datetime, timedelta

from .calendar import Event

DEFAULT_WIND_DOWN_TITLES = ("Wind-down",)
DEFAULT_WAKE_TITLES = ("Wake up", "Wake up and get out of bed")
MAX_NIGHT = timedelta(hours=16)


def _matches(event: Event, names: tuple[str, ...]) -> bool:
    if event.all_day:
        return False
    title = event.summary.strip().casefold()
    return any(
        title == name or title.startswith((name + ",", name + ":")) for name in names
    )


def display_phase(
    events: Iterable[Event],
    now: datetime,
    wind_down_titles: tuple[str, ...] = DEFAULT_WIND_DOWN_TITLES,
    wake_titles: tuple[str, ...] = DEFAULT_WAKE_TITLES,
) -> str:
    now = now.astimezone(UTC)
    wind_down_names = tuple(title.casefold() for title in wind_down_titles)
    wake_names = tuple(title.casefold() for title in wake_titles)
    wind_down = None
    wake_times = []
    for event in events:
        start = event.start.astimezone(UTC)
        if _matches(event, wind_down_names) and start <= now:
            end = event.end.astimezone(UTC)
            if wind_down is None or (start, end) > wind_down:
                wind_down = (start, end)
        elif _matches(event, wake_names):
            wake_times.append(start)

    if wind_down is None:
        return "day"
    _, bedtime = wind_down
    if now < bedtime:
        return "wind_down"
    # Skip mornings with no wake marker close enough to belong to this block.
    wake = min(
        (start for start in wake_times if bedtime <= start <= bedtime + MAX_NIGHT),
        default=None,
    )
    return "bedtime" if wake is not None and now < wake else "day"
