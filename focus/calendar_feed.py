"""Fetch and expand one calendar snapshot in a process with a total deadline."""

import asyncio
import json
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from . import fetch
from .calendar import Event, parse_events

REFRESH_TIMEOUT = 30


def expand(text: str, now: datetime) -> list[Event] | None:
    try:
        events = parse_events(text, now - timedelta(days=1), now + timedelta(days=400))
        return [
            replace(
                event, start=event.start.astimezone(UTC), end=event.end.astimezone(UTC)
            )
            for event in events
        ]
    except Exception:  # noqa: BLE001 - malformed recurrence must preserve the cache
        return None


def _fetch_snapshot(url: str, now: datetime) -> dict | None:
    text = fetch.download_calendar(url)
    if text is None:
        return None
    events = expand(text, now)
    if events is None:
        return None
    return {
        "text": text,
        "events": [
            [event.start.isoformat(), event.end.isoformat(), event.summary, event.uid]
            for event in events
        ],
    }


async def refresh_calendar(url: str, now: datetime) -> tuple[str, list[Event]] | None:
    try:
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-I",
            "-m",
            "focus.calendar_feed",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return None
    try:
        async with asyncio.timeout(REFRESH_TIMEOUT):
            # The private feed URL travels over stdin and never appears in argv.
            output, _ = await child.communicate(
                json.dumps([url, now.isoformat()]).encode()
            )
        if child.returncode:
            return None
        snapshot = json.loads(output)
        if snapshot is None:
            return None
        return snapshot["text"], [
            Event(
                datetime.fromisoformat(start), datetime.fromisoformat(end), title, uid
            )
            for start, end, title, uid in snapshot["events"]
        ]
    except (OSError, ValueError, KeyError, TypeError):
        return None
    finally:
        if child.returncode is None:
            try:
                child.kill()
            except ProcessLookupError:
                pass
            # Drain any final bytes so asyncio can close the pipe and reap it.
            await child.communicate()


if __name__ == "__main__":
    url, timestamp = json.load(sys.stdin)
    json.dump(_fetch_snapshot(url, datetime.fromisoformat(timestamp)), sys.stdout)
