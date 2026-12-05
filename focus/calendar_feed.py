"""Fetch and expand one calendar snapshot in a process with a total deadline."""

import asyncio
import json
import resource
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import fetch
from .calendar import Event, parse_events

REFRESH_TIMEOUT = 30
CACHE_TIMEOUT = 5
MAX_WORKER_MEMORY = 256 * 1024 * 1024
MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024


def expand(text: str, now: datetime) -> list[Event] | None:
    try:
        events = parse_events(
            text, now - timedelta(days=1), now + timedelta(days=400), strict=True
        )
        return [
            replace(
                event, start=event.start.astimezone(UTC), end=event.end.astimezone(UTC)
            )
            for event in events
        ]
    except Exception:  # noqa: BLE001 - malformed recurrence must preserve the cache
        return None


def _fetch_snapshot(source: str, now: datetime, *, cached: bool = False) -> dict | None:
    text = fetch.read_cache(Path(source)) if cached else fetch.download_calendar(source)
    if text is None:
        return None
    events = expand(text, now)
    if events is None:
        return None
    return {
        "text": None if cached else text,
        "events": [
            [
                event.start.isoformat(),
                event.end.isoformat(),
                event.summary,
                event.uid,
                event.all_day,
            ]
            for event in events
        ],
    }


async def _read_snapshot(
    source: str, now: datetime, *, cached: bool, timeout: float
) -> tuple[str | None, list[Event]] | None:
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
        async with asyncio.timeout(timeout):
            # The private feed URL travels over stdin and never appears in argv.
            output, _ = await child.communicate(
                json.dumps([source, now.isoformat(), cached]).encode()
            )
        if child.returncode:
            return None
        snapshot = json.loads(output)
        if snapshot is None:
            return None
        return snapshot["text"], [
            Event(
                datetime.fromisoformat(start),
                datetime.fromisoformat(end),
                title,
                uid,
                all_day,
            )
            for start, end, title, uid, all_day in snapshot["events"]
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


async def refresh_calendar(url: str, now: datetime) -> tuple[str, list[Event]] | None:
    snapshot = await _read_snapshot(url, now, cached=False, timeout=REFRESH_TIMEOUT)
    if snapshot is not None and snapshot[0] is not None:
        return snapshot


async def load_cached_calendar(path: Path, now: datetime) -> list[Event] | None:
    snapshot = await _read_snapshot(str(path), now, cached=True, timeout=CACHE_TIMEOUT)
    return snapshot[1] if snapshot is not None else None


if __name__ == "__main__":
    soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    if soft == resource.RLIM_INFINITY or soft > MAX_WORKER_MEMORY:
        resource.setrlimit(resource.RLIMIT_AS, (MAX_WORKER_MEMORY, hard))
    source, timestamp, cached = json.load(sys.stdin)
    snapshot = _fetch_snapshot(source, datetime.fromisoformat(timestamp), cached=cached)
    payload = json.dumps(snapshot, ensure_ascii=False).encode()
    if len(payload) > MAX_SNAPSHOT_BYTES:
        raise SystemExit(1)
    sys.stdout.buffer.write(payload)
