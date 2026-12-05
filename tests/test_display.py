from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from focus import display
from focus.bedtime import display_phase
from focus.calendar import Event
from focus.calendar_feed import expand


def test_sleep_selection_across_dst_after_calendar_edit():
    day = datetime(2026, 11, 1, tzinfo=UTC)
    data = """BEGIN:VCALENDAR
VERSION:2.0
BEGIN:VEVENT
UID:night
DTSTART;TZID=America/Vancouver:20261031T230000
DTEND;TZID=America/Vancouver:20261031T234500
RRULE:FREQ=DAILY;COUNT=3
EXDATE;TZID=America/Vancouver:20261102T230000
SUMMARY:Wind-down, bed by 11:45
END:VEVENT
BEGIN:VEVENT
UID:night
RECURRENCE-ID;TZID=America/Vancouver:20261101T230000
DTSTART;TZID=America/Vancouver:20261101T220000
DTEND;TZID=America/Vancouver:20261101T224500
SUMMARY:Wind-down
END:VEVENT
BEGIN:VEVENT
UID:morning
DTSTART;TZID=America/Vancouver:20261101T073000
DURATION:PT30M
RRULE:FREQ=DAILY;COUNT=3
SUMMARY:Wake up and get out of bed: water
END:VEVENT
BEGIN:VEVENT
UID:all-day
DTSTART;VALUE=DATE:20261102
DTEND;VALUE=DATE:20261104
SUMMARY:Wind-down
END:VEVENT
END:VCALENDAR
"""
    events = expand(data, day)
    assert events is not None

    def phase(d, hour, minute=0):
        now = datetime(2026, 11, d, hour, minute, tzinfo=ZoneInfo("America/Vancouver"))
        return display_phase(events, now)

    assert phase(1, 1, 30) == "bedtime"
    assert phase(1, 7, 30) == "day"
    assert phase(1, 21, 59) == "day"
    assert phase(1, 22) == "wind_down"
    assert phase(1, 22, 45) == "bedtime"
    assert phase(2, 7, 30) == "day"
    assert phase(2, 23) == "day"


def test_ddc_brightness_recovery(tmp_path, monkeypatch):
    monitors = (display.Monitor("DEL", "One", "A"), display.Monitor("AUS", "Two", "B"))
    brightness = {"A": 50, "B": 75}
    writes = []
    unavailable = set()
    compositor = []

    def command(tool, *args):
        if tool == "hyprctl":
            compositor.append(args)
            return "ok"
        serial = args[args.index("--sn") + 1]
        if serial in unavailable:
            raise OSError("disconnected")
        if args[-2:] == ("getvcp", "10"):
            return f"VCP 10 C {brightness[serial]} 100"
        assert args[-3:-1] == ("setvcp", "10")
        brightness[serial] = int(args[-1])
        writes.append((serial, brightness[serial]))
        return ""

    monkeypatch.setattr(display, "command", command)
    state = tmp_path / "brightness.json"
    levels = {"wind_down": 80, "bedtime": 40}
    controller = display.DisplayController(monitors, levels, state)
    controller.apply("wind_down")
    controller.apply("wind_down")
    assert writes == [("A", 40), ("B", 60)]

    unavailable.add("B")
    restarted = display.DisplayController(monitors, levels, state)
    restarted.apply("bedtime")
    assert brightness == {"A": 20, "B": 60}
    assert compositor[-1] == ("hyprsunset", "gamma", "100")
    unavailable.add("A")
    restarted.apply("bedtime")
    assert compositor[-1] == ("hyprsunset", "gamma", "40")

    unavailable.remove("A")
    restarted.apply("day")
    assert brightness == {"A": 50, "B": 60}
    assert len(restarted.saved) == 1
    unavailable.clear()
    restarted.apply("day")
    assert brightness == {"A": 50, "B": 75}
    assert not restarted.saved
    assert compositor[-2:] == [
        ("hyprsunset", "identity"),
        ("hyprsunset", "gamma", "100"),
    ]


def test_wind_down_without_matching_wake_returns_to_day():
    start = datetime(2026, 12, 4, 23, tzinfo=UTC)
    end = start + timedelta(minutes=45)
    wind_down = Event(start, end, "Evening")
    distant = Event(
        end + timedelta(days=1), end + timedelta(days=1, hours=1), "Wake up"
    )
    lookalike = Event(start, end, "Evening plans")
    assert display_phase([lookalike], start, ("Evening",)) == "day"
    assert display_phase([wind_down], start, ("Evening",)) == "wind_down"
    assert display_phase([wind_down, distant], end, ("Evening",)) == "day"
