"""Tests for the calendar logic: parsing, recurrence, overlap, and fetch fallback."""

import http.client
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from focus.calendar import DEFAULT_LOCK_KEYWORDS, Event, State, evaluate, parse_events
from focus.calendar_check import describe_state, main
from focus.fetch import fetch_calendar


def dt(*args, **kwargs):
    """Shorthand for a UTC-aware datetime."""
    return datetime(*args, tzinfo=UTC)


def ev(start, end, summary):
    return Event(start=start, end=end, summary=summary)


def ical(*lines):
    """Wrap the given event lines into a minimal VCALENDAR."""
    return (
        "\r\n".join(
            [
                "BEGIN:VCALENDAR",
                "VERSION:2.0",
                "PRODID:-//Test//EN",
                *lines,
                "END:VCALENDAR",
            ]
        )
        + "\r\n"
    )


# --- evaluate: lock / open decision --------------------------------------


def test_locks_when_locking_event_is_active():
    events = [ev(dt(2026, 1, 5, 10, 0), dt(2026, 1, 5, 11, 0), "Project")]
    state = evaluate(events, now=dt(2026, 1, 5, 10, 30))
    assert state.locked is True
    assert state.title == "Project"
    assert state.until == dt(2026, 1, 5, 11, 0)


def test_open_when_only_non_locking_event_is_active():
    events = [ev(dt(2026, 1, 5, 10, 0), dt(2026, 1, 5, 11, 0), "Breakfast")]
    state = evaluate(events, now=dt(2026, 1, 5, 10, 30))
    assert state.locked is False
    assert state.title == "Breakfast"
    assert state.until is None


def test_open_with_no_events():
    state = evaluate([], now=dt(2026, 1, 5, 10, 30))
    assert state.locked is False
    assert state.title is None
    assert state.until is None


def test_keyword_match_is_case_insensitive():
    events = [ev(dt(2026, 1, 5, 10, 0), dt(2026, 1, 5, 11, 0), "PROJECT WORK")]
    state = evaluate(events, now=dt(2026, 1, 5, 10, 30))
    assert state.locked is True


def test_keyword_substring_anywhere_in_title():
    events = [ev(dt(2026, 1, 5, 10, 0), dt(2026, 1, 5, 11, 0), "French lesson")]
    state = evaluate(events, now=dt(2026, 1, 5, 10, 30))
    assert state.locked is True


def test_overlap_any_locking_block_wins():
    events = [
        ev(dt(2026, 1, 5, 9, 0), dt(2026, 1, 5, 12, 0), "Lunch"),
        ev(dt(2026, 1, 5, 10, 0), dt(2026, 1, 5, 11, 0), "French"),
    ]
    state = evaluate(events, now=dt(2026, 1, 5, 10, 30))
    assert state.locked is True
    assert state.title == "French"
    assert state.until == dt(2026, 1, 5, 11, 0)


def test_overlap_two_locking_blocks_lock_until_the_latest_end():
    events = [
        ev(dt(2026, 1, 5, 10, 0), dt(2026, 1, 5, 11, 0), "Project"),
        ev(dt(2026, 1, 5, 10, 30), dt(2026, 1, 5, 12, 0), "Workout"),
    ]
    state = evaluate(events, now=dt(2026, 1, 5, 10, 45))
    assert state.locked is True
    assert state.until == dt(2026, 1, 5, 12, 0)


def test_lock_until_includes_a_later_overlapping_locking_block():
    events = [
        ev(dt(2026, 1, 5, 10, 0), dt(2026, 1, 5, 11, 0), "Project"),
        ev(dt(2026, 1, 5, 10, 30), dt(2026, 1, 5, 12, 0), "Workout"),
    ]
    # At 10:00 only the first block is active, but the second keeps the lock
    # on until 12:00, so "until when" must report the end of the whole run.
    state = evaluate(events, now=dt(2026, 1, 5, 10, 0))
    assert state.locked is True
    assert state.until == dt(2026, 1, 5, 12, 0)


def test_open_until_the_next_locking_block_starts():
    events = [ev(dt(2026, 1, 5, 14, 0), dt(2026, 1, 5, 15, 0), "Project")]
    state = evaluate(events, now=dt(2026, 1, 5, 12, 0))
    assert state.locked is False
    assert state.until == dt(2026, 1, 5, 14, 0)


def test_open_reports_current_title_and_when_it_locks():
    events = [
        ev(dt(2026, 1, 5, 10, 0), dt(2026, 1, 5, 13, 0), "Flex"),
        ev(dt(2026, 1, 5, 14, 0), dt(2026, 1, 5, 15, 0), "Project"),
    ]
    state = evaluate(events, now=dt(2026, 1, 5, 11, 0))
    assert state.locked is False
    assert state.title == "Flex"
    assert state.until == dt(2026, 1, 5, 14, 0)


def test_event_end_is_not_locked():
    events = [ev(dt(2026, 1, 5, 10, 0), dt(2026, 1, 5, 11, 0), "Project")]
    state = evaluate(events, now=dt(2026, 1, 5, 11, 0))
    assert state.locked is False


def test_default_keywords_include_the_four_locking_blocks():
    assert set(DEFAULT_LOCK_KEYWORDS) == {"job search", "french", "project", "workout"}


# --- parse_events: iCal text + recurrence --------------------------------


def test_parse_single_event():
    text = ical(
        "BEGIN:VEVENT",
        "UID:1@test",
        "SUMMARY:Project",
        "DTSTART:20260105T100000Z",
        "DTEND:20260105T110000Z",
        "END:VEVENT",
    )
    events = parse_events(text, dt(2026, 1, 5, 0, 0), dt(2026, 1, 6, 0, 0), tz=UTC)
    assert len(events) == 1
    assert events[0].start == dt(2026, 1, 5, 10, 0)
    assert events[0].end == dt(2026, 1, 5, 11, 0)
    assert events[0].summary == "Project"


def test_parse_recurring_event_expands_occurrences():
    text = ical(
        "BEGIN:VEVENT",
        "UID:2@test",
        "SUMMARY:French",
        "DTSTART:20260105T090000Z",
        "DTEND:20260105T100000Z",
        "RRULE:FREQ=WEEKLY;COUNT=3",
        "END:VEVENT",
    )
    events = parse_events(text, dt(2026, 1, 1, 0, 0), dt(2026, 2, 1, 0, 0), tz=UTC)
    starts = [e.start for e in events]
    assert len(events) == 3
    assert dt(2026, 1, 5, 9, 0) in starts
    assert dt(2026, 1, 12, 9, 0) in starts
    assert dt(2026, 1, 19, 9, 0) in starts


def test_parse_recurring_event_is_locked_at_a_later_occurrence():
    text = ical(
        "BEGIN:VEVENT",
        "UID:3@test",
        "SUMMARY:Workout",
        "DTSTART:20260105T180000Z",
        "DTEND:20260105T190000Z",
        "RRULE:FREQ=WEEKLY",
        "END:VEVENT",
    )
    events = parse_events(text, dt(2026, 1, 1, 0, 0), dt(2026, 3, 1, 0, 0), tz=UTC)
    # Jan 5 2026 is a Monday, so the weekly event still occurs on Jan 26.
    state = evaluate(events, now=dt(2026, 1, 26, 18, 30))
    assert state.locked is True
    assert state.title == "Workout"


def test_parse_all_day_event_becomes_midnight():
    text = ical(
        "BEGIN:VEVENT",
        "UID:4@test",
        "SUMMARY:Project",
        "DTSTART;VALUE=DATE:20260105",
        "DTEND;VALUE=DATE:20260106",
        "END:VEVENT",
    )
    events = parse_events(text, dt(2026, 1, 1, 0, 0), dt(2026, 2, 1, 0, 0), tz=UTC)
    assert len(events) == 1
    assert events[0].start == dt(2026, 1, 5, 0, 0)
    assert events[0].end == dt(2026, 1, 6, 0, 0)


def test_parse_skips_cancelled_event():
    text = ical(
        "BEGIN:VEVENT",
        "UID:5@test",
        "SUMMARY:Project",
        "STATUS:CANCELLED",
        "DTSTART:20260105T100000Z",
        "DTEND:20260105T110000Z",
        "END:VEVENT",
    )
    events = parse_events(text, dt(2026, 1, 1, 0, 0), dt(2026, 2, 1, 0, 0), tz=UTC)
    assert events == []


def test_all_day_event_uses_the_calendar_timezone():
    text = ical(
        "X-WR-TIMEZONE:Europe/Amsterdam",
        "BEGIN:VEVENT",
        "UID:6@test",
        "SUMMARY:Project",
        "DTSTART;VALUE=DATE:20260701",
        "DTEND;VALUE=DATE:20260702",
        "END:VEVENT",
    )
    events = parse_events(text, dt(2026, 6, 1, 0, 0), dt(2026, 8, 1, 0, 0))
    assert len(events) == 1
    assert events[0].start == datetime(
        2026, 7, 1, 0, 0, tzinfo=ZoneInfo("Europe/Amsterdam")
    )


# --- describe_state ------------------------------------------------------


def test_describe_state_keeps_the_title_when_there_is_no_until():
    state = State(locked=False, title="Flex", until=None)
    assert describe_state(state) == "open (Flex)"


# --- fetch_calendar: failure fallback ------------------------------------

GOOD = "BEGIN:VCALENDAR\nEND:VCALENDAR\n"


def test_fetch_falls_back_to_cache_on_failure(tmp_path):
    cache = tmp_path / "calendar.ics"
    cache.write_text(GOOD)
    # Nothing is listening on this port, so the request fails fast.
    result = fetch_calendar("http://127.0.0.1:1/calendar.ics", cache_path=cache)
    assert result is not None
    assert result.text == GOOD
    assert result.from_cache is True


def test_fetch_returns_none_when_failure_and_no_cache(tmp_path):
    cache = tmp_path / "missing.ics"
    result = fetch_calendar("http://127.0.0.1:1/calendar.ics", cache_path=cache)
    assert result is None


def test_fetch_success_writes_cache(tmp_path):
    src = tmp_path / "feed.ics"
    src.write_text(GOOD)
    cache = tmp_path / "calendar.ics"
    result = fetch_calendar(src.as_uri(), cache_path=cache)
    assert result is not None
    assert result.text == GOOD
    assert result.from_cache is False
    assert cache.read_text() == GOOD


def test_oversized_feed_uses_last_good_cache(tmp_path, monkeypatch):
    cache = tmp_path / "cache.ics"
    cache.write_text(GOOD)
    feed = tmp_path / "feed.ics"
    feed.write_text(GOOD + "\n" * 64)
    monkeypatch.setattr("focus.fetch.MAX_CALENDAR_BYTES", 64, raising=False)
    result = fetch_calendar(feed.as_uri(), cache_path=cache)
    assert result is not None and result.from_cache
    assert cache.read_text() == GOOD


def test_diagnostic_does_not_cache_invalid_recurrence(tmp_path, capsys):
    now = datetime.now(UTC)
    start = (now - timedelta(minutes=5)).strftime("%Y%m%dT%H%M%SZ")
    calendar = ical(
        "BEGIN:VEVENT",
        "UID:x@test",
        f"DTSTART:{start}",
        "DURATION:PT1H",
        "SUMMARY:Project",
        "RRULE:FREQ=DAILY;COUNT=2",
        "END:VEVENT",
    )
    cache = tmp_path / "cache.ics"
    cache.write_text(calendar)
    bad = tmp_path / "bad.ics"
    bad.write_text(calendar.replace("FREQ=DAILY", "FREQ=INVALID"))
    assert main(["--url", bad.as_uri(), "--cache", str(cache)]) == 0
    output = capsys.readouterr().out
    assert output.startswith("locked until") and "(cached)" in output
    assert cache.read_bytes() == calendar.encode()


def test_fetch_does_not_overwrite_cache_with_non_calendar_response(tmp_path):
    cache = tmp_path / "calendar.ics"
    cache.write_text(GOOD)
    html = tmp_path / "login.html"
    html.write_text("<html>Sign in</html>")

    result = fetch_calendar(html.as_uri(), cache_path=cache)

    assert result is not None
    assert result.from_cache is True
    assert cache.read_text() == GOOD  # the last good copy survives


def test_fetch_returns_none_for_non_calendar_without_cache(tmp_path):
    html = tmp_path / "login.html"
    html.write_text("<html>Sign in</html>")
    cache = tmp_path / "missing.ics"
    result = fetch_calendar(html.as_uri(), cache_path=cache)
    assert result is None


def test_fetch_ignores_a_corrupt_cache(tmp_path):
    cache = tmp_path / "calendar.ics"
    cache.write_text("<html>oops</html>")
    result = fetch_calendar("http://127.0.0.1:1/calendar.ics", cache_path=cache)
    assert result is None


def test_fetch_treats_an_incomplete_read_as_failure(tmp_path, monkeypatch):
    cache = tmp_path / "calendar.ics"
    cache.write_text(GOOD)

    def broken(*args, **kwargs):
        raise http.client.IncompleteRead(b"")

    monkeypatch.setattr("focus.fetch.urllib.request.urlopen", broken)
    result = fetch_calendar("http://example.test/calendar.ics", cache_path=cache)
    assert result is not None
    assert result.from_cache is True


def test_fetch_ignores_a_non_utf8_cache(tmp_path):
    cache = tmp_path / "calendar.ics"
    cache.write_bytes(b"\xff\xfe\x00BEGIN:VCALENDAR")
    result = fetch_calendar("http://127.0.0.1:1/calendar.ics", cache_path=cache)
    assert result is None


def test_fetch_does_not_cache_a_feed_missing_dtstart(tmp_path):
    cache = tmp_path / "calendar.ics"
    cache.write_text(GOOD)
    bad = tmp_path / "bad.ics"
    bad.write_text(
        ical(
            "BEGIN:VEVENT",
            "UID:x@test",
            "SUMMARY:Project",
            "DTEND:20260105T110000Z",
            "END:VEVENT",
        )
    )

    result = fetch_calendar(bad.as_uri(), cache_path=cache)

    assert result is not None
    assert result.from_cache is True
    assert cache.read_text() == GOOD


def test_fetch_accepts_a_bom_prefixed_feed(tmp_path):
    src = tmp_path / "feed.ics"
    src.write_text("\ufeff" + GOOD)
    cache = tmp_path / "calendar.ics"
    result = fetch_calendar(src.as_uri(), cache_path=cache)
    assert result is not None
    assert result.from_cache is False
    assert result.text == GOOD


def test_main_fails_open_on_a_malformed_feed(tmp_path, capsys):
    bad = tmp_path / "bad.ics"
    bad.write_text(
        ical(
            "BEGIN:VEVENT",
            "UID:x@test",
            "SUMMARY:Project",
            "DTEND:20260105T110000Z",
            "END:VEVENT",
        )
    )
    code = main(["--url", bad.as_uri(), "--cache", str(tmp_path / "missing.ics")])
    assert code == 0
    assert capsys.readouterr().out.strip() == "open (no calendar data)"


def test_main_uses_the_cache_when_the_feed_is_malformed(tmp_path, capsys):
    bad = tmp_path / "bad.ics"
    bad.write_text(
        ical(
            "BEGIN:VEVENT",
            "UID:x@test",
            "SUMMARY:Project",
            "DTEND:20260105T110000Z",
            "END:VEVENT",
        )
    )
    cache = tmp_path / "calendar.ics"
    cache.write_text(GOOD)
    code = main(["--url", bad.as_uri(), "--cache", str(cache)])
    assert code == 0
    assert capsys.readouterr().out.strip() == "open (cached)"
