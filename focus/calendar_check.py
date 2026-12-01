"""Inspect the calendar without a running daemon."""

from __future__ import annotations

import argparse
import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path

from .calendar import State, evaluate
from .calendar_feed import load_cached_calendar, refresh_calendar
from .fetch import write_cache

DEFAULT_CACHE = Path.home() / ".cache" / "focus" / "calendar.ics"


def describe_state(state: State, *, time_format: str = "%Y-%m-%d %H:%M") -> str:
    """Human-readable one-liner: "locked until ..." or "open until ..."."""
    label = "locked" if state.locked else "open"
    if state.until is not None:
        local = state.until.astimezone()
        label += f" until {local.strftime(time_format)}"
    if state.title:
        label += f" ({state.title})"
    return label


async def _check(url: str, cache: Path, now: datetime) -> str:
    snapshot = await refresh_calendar(url, now)
    if snapshot is not None:
        text, events = snapshot
        write_cache(cache, text)
        return describe_state(evaluate(events, now=now))
    events = await load_cached_calendar(cache, now)
    if events is None:
        return "open (no calendar data)"
    return describe_state(evaluate(events, now=now)) + " (cached)"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m focus.calendar_check",
        description="Print the current focus state.",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("FOCUS_CALENDAR_URL"),
        help="iCal URL (default: $FOCUS_CALENDAR_URL; prefer the env var "
        "so the private link does not appear in `ps`)",
    )
    cache_env = os.environ.get("FOCUS_CACHE")
    parser.add_argument(
        "--cache",
        type=Path,
        default=Path(cache_env) if cache_env else DEFAULT_CACHE,
        help="cache file path (default: ~/.cache/focus/calendar.ics)",
    )
    args = parser.parse_args(argv)

    if not args.url:
        parser.error("no calendar URL: pass --url or set FOCUS_CALENDAR_URL")

    print(asyncio.run(_check(args.url, args.cache, datetime.now(UTC))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
