"""Fetch the calendar iCal text, falling back to a validated cached copy."""

from __future__ import annotations

import http.client
import os
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import icalendar

_DEFAULT_TIMEOUT = 15


@dataclass(frozen=True)
class FetchResult:
    """A usable calendar body and whether it came from the cache."""

    text: str
    from_cache: bool


def _is_calendar(text: str) -> bool:
    """True only for a feed that parses and has usable VEVENTs."""
    text = text.lstrip("\ufeff")
    if "BEGIN:VCALENDAR" not in text.upper():
        return False
    try:
        calendar = icalendar.Calendar.from_ical(text)
    except Exception:  # noqa: BLE001 - any parse failure means "not a calendar"
        return False
    # A VEVENT without DTSTART makes recurrence expansion raise KeyError later.
    return all(event.get("DTSTART") is not None for event in calendar.walk("VEVENT"))


def _download(url: str) -> str | None:
    try:
        with urllib.request.urlopen(url, timeout=_DEFAULT_TIMEOUT) as response:
            return response.read().decode("utf-8")
    except (OSError, ValueError, http.client.HTTPException):
        return None


def _read_cache(cache_path: Path | None) -> str | None:
    if cache_path is None:
        return None
    try:
        text = cache_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    return text.lstrip("\ufeff") if _is_calendar(text) else None


def _write_cache(cache_path: Path | None, text: str) -> None:
    """Atomically replace the cache; a write failure never breaks live state."""
    if cache_path is None:
        return
    tmp = None
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=cache_path.parent, prefix=".calendar-")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(tmp, 0o600)
        os.replace(tmp, cache_path)
        tmp = None
    except OSError:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def fetch_calendar(url: str, cache_path: Path | None = None) -> FetchResult | None:
    """Download a calendar; fall back to a validated cached copy on failure.

    Returns None when neither the network nor a cached copy is usable, which
    callers interpret as "stay open".
    """
    text = _download(url)
    if text is not None:
        text = text.lstrip("\ufeff")
    if text is not None and _is_calendar(text):
        _write_cache(cache_path, text)
        return FetchResult(text=text, from_cache=False)

    cached = _read_cache(cache_path)
    if cached is not None:
        return FetchResult(text=cached, from_cache=True)
    return None
