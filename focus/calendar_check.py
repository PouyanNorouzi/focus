"""Inspect the calendar without a running daemon."""

from __future__ import annotations

import argparse
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .calendar import State, evaluate, parse_events
from .fetch import fetch_calendar

DEFAULT_CACHE = Path.home() / ".cache" / "focus" / "calendar.ics"

# How far ahead to expand recurring events when looking for the next lock.
_LOOKAHEAD_DAYS = 400


def describe_state(state: State) -> str:
    """Human-readable one-liner: "locked until ..." or "open until ..."."""
    label = "locked" if state.locked else "open"
    if state.until is not None:
        local = state.until.astimezone()
        label += f" until {local.strftime('%Y-%m-%d %H:%M')}"
    if state.title:
        label += f" ({state.title})"
    return label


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

    result = fetch_calendar(args.url, cache_path=args.cache)
    if result is None:
        print("open (no calendar data)")
        return 0

    now = datetime.now(UTC)
    try:
        events = parse_events(
            result.text, now - timedelta(days=1), now + timedelta(days=_LOOKAHEAD_DAYS)
        )
    except Exception:  # noqa: BLE001 - a bad feed must fail open, never crash
        # A malformed feed must never crash the caller; stay open instead.
        print("open (no calendar data)")
        return 0

    line = describe_state(evaluate(events, now=now))
    if result.from_cache:
        line += " (cached)"
    print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
