import json
import subprocess
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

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

    def command(tool, *args, timeout=None):
        if "detect" in args:
            return ""  # No bus found: select by identity.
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
    assert controller.status()["ddc_unavailable"] == []

    unavailable.add("B")
    clock = [0.0]
    restarted = display.DisplayController(
        monitors, levels, state, clock=lambda: clock[0]
    )
    restarted.apply("bedtime")
    assert brightness == {"A": 20, "B": 60}
    assert compositor[-2] == ("hyprsunset", "gamma", "100")
    # The monitor that keeps its brightness is reported, not compensated.
    assert restarted.status()["ddc_unavailable"] == ["Two"]
    unavailable.add("A")
    clock[0] += restarted.ddc_interval
    restarted.apply("bedtime")
    assert compositor[-2] == ("hyprsunset", "gamma", "40")
    assert restarted.status()["ddc_unavailable"] == ["One", "Two"]

    unavailable.remove("A")
    restarted.apply("day")
    assert brightness == {"A": 50, "B": 60}
    assert len(restarted.brightness.saved) == 1
    assert restarted.status()["ddc_unavailable"] == ["Two"]
    unavailable.clear()
    clock[0] += restarted.ddc_interval
    restarted.apply("day")
    assert brightness == {"A": 50, "B": 75}
    assert not restarted.brightness.saved
    assert restarted.status()["ddc_unavailable"] == []
    assert compositor[-2:] == [
        ("hyprsunset", "gamma", "100"),
        ("hyprsunset", "identity"),
    ]


def test_ddc_is_used_on_phase_changes_and_then_at_most_every_interval(
    tmp_path, monkeypatch
):
    monitors = (display.Monitor("DEL", "One", "A"), display.Monitor("AUS", "Two", "B"))
    brightness = {"A": 50, "B": 80}
    ddc = []
    unavailable = set()

    def command(tool, *args, timeout=None):
        if "detect" in args:
            return ""  # No bus found: select by identity.
        if tool == "hyprctl":
            return "ok"
        serial = args[args.index("--sn") + 1]
        ddc.append((serial, args[-2] if args[-2] == "getvcp" else args[-3]))
        if serial in unavailable:
            raise OSError("no DDC")
        if args[-2:] == ("getvcp", "10"):
            return f"VCP 10 C {brightness[serial]} 100"
        brightness[serial] = int(args[-1])
        return ""

    monkeypatch.setattr(display, "command", command)
    clock = [1000.0]
    levels = {"wind_down": 80, "bedtime": 40}
    lights = display.DisplayController(
        monitors, levels, tmp_path / "b.json", ddc_minutes=5, clock=lambda: clock[0]
    )
    assert lights.ddc_interval == 300

    lights.apply("wind_down")
    assert brightness == {"A": 40, "B": 64}
    ddc.clear()
    # Polls within the interval leave DDC alone.
    for _ in range(19):
        clock[0] += 15
        lights.apply("wind_down")
    assert ddc == []

    # A phase change uses DDC at once.
    clock[0] += 15
    lights.apply("bedtime")
    assert brightness == {"A": 20, "B": 32}
    ddc.clear()

    # A change made with the monitor's buttons is corrected at the next check.
    brightness["A"] = 70
    unavailable.add("B")
    clock[0] += display.DDC_CHECK_MINUTES * 60 - 1
    lights.apply("bedtime")
    assert ddc == [] and brightness["A"] == 70
    clock[0] += 1
    lights.apply("bedtime")
    assert brightness["A"] == 20
    assert ddc == [("A", "getvcp"), ("A", "setvcp"), ("B", "getvcp")]
    assert lights.status()["ddc_unavailable"] == ["Two"]

    # A failed monitor is retried at the same pace and stays reported meanwhile.
    ddc.clear()
    unavailable.clear()
    clock[0] += 15
    lights.apply("bedtime")
    assert ddc == []
    assert lights.status()["ddc_unavailable"] == ["Two"]
    # Gamma stays neutral: monitor A is still dimmed in hardware.
    assert lights.hardware
    clock[0] += 300
    lights.apply("bedtime")
    assert lights.status()["ddc_unavailable"] == []

    # Waking restores at once. A shutdown forces DDC even within the interval.
    lights.apply("day")
    assert brightness == {"A": 50, "B": 80}
    assert not lights.brightness.saved
    lights.save({monitors[0].key: 60})
    clock[0] += 15
    lights.apply("day")
    assert brightness["A"] == 50
    lights.apply("day", force_ddc=True)
    assert brightness["A"] == 60


def test_ddc_check_minutes_setting(tmp_path):
    config = tmp_path / "display.toml"
    assert display.load_settings(config)[3] == display.DDC_CHECK_MINUTES
    config.write_text("ddc_check_minutes = 2\n")
    assert display.load_settings(config)[3] == 2
    for value in ("0", "61", "2.5", '"5"', "true"):
        config.write_text(f"ddc_check_minutes = {value}\n")
        with pytest.raises(ValueError, match="ddc_check_minutes"):
            display.load_settings(config)


@pytest.mark.parametrize(
    "content",
    [
        b"{bad",
        b"\xff\xfe",
        b"[1, 2]",
        b'{"k": -1}',
        b'{"k": "50"}',
        b'{"k": true}',
        b'{"k": 1.5}',
    ],
)
def test_corrupt_saved_brightness_is_moved_aside(tmp_path, capsys, content):
    state = tmp_path / "brightness.json"
    state.write_bytes(content)
    old = tmp_path / "brightness.json.invalid"
    old.write_text("an older invalid file")
    levels = {"wind_down": 80, "bedtime": 40}

    lights = display.DisplayController((), levels, state)

    assert lights.brightness.saved == {}
    assert not state.exists()
    assert old.read_bytes() == content
    assert f"invalid saved brightness moved to {old}" in capsys.readouterr().err
    # A later save starts a fresh, valid file.
    lights.save({"k": 50})
    assert display.DisplayController((), levels, state).brightness.saved == {"k": 50}
    assert not capsys.readouterr().err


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


# The status keys for manual night light warmth at the default settings, and
# contrast with no shell-visible monitor.
WARMTH = {
    "night_light_temperature": 4000,
    "night_light_range": {"min": 2500, "max": 6000},
    "contrast": {},
}


class FakeHyprsunset:
    """Record hyprctl calls; DDC calls would fail the test."""

    def __init__(self):
        self.calls = []
        self.reachable = True
        self.rejects = set()
        self.watch = None
        self.socket_seen = []

    def __call__(self, tool, *args, timeout=None):
        assert tool == "hyprctl", "night light must not touch DDC"
        assert timeout == display.HYPRCTL_TIMEOUT
        if self.watch:
            self.socket_seen.append(self.watch.exists())
        if not self.reachable:
            raise OSError("no hyprsunset")
        if args[1] in self.rejects:
            return "error"
        self.calls.append(args[1:])
        return "ok"

    @property
    def color(self):
        return [call for call in self.calls if call[0] != "gamma"][-1]

    @property
    def gamma(self):
        return [call for call in self.calls if call[0] == "gamma"][-1]


@pytest.fixture
def hyprsunset(monkeypatch):
    fake = FakeHyprsunset()
    monkeypatch.setattr(display, "command", fake)
    return fake


def controller(tmp_path, temperature=4000):
    levels = {"wind_down": 80, "bedtime": 40}
    return display.DisplayController((), levels, tmp_path / "b.json", temperature)


def test_manual_night_light_during_day_changes_only_temperature(tmp_path, hyprsunset):
    lights = controller(tmp_path)
    lights.apply("day")
    assert lights.status() == {
        "available": True,
        "phase": "day",
        "night_light": "off",
        "temperature": None,
        "ddc_unavailable": [],
        "brightness": {},
        **WARMTH,
    }
    assert lights.night_light("on")["ok"]
    assert hyprsunset.color == ("temperature", "4000")
    assert hyprsunset.gamma == ("gamma", "100")
    assert lights.status()["night_light"] == "manual"
    assert lights.status()["temperature"] == 4000
    assert lights.night_light("toggle")["status"]["night_light"] == "off"
    assert hyprsunset.color == ("identity",)
    lights.night_light("toggle")
    lights.apply("day")
    assert hyprsunset.color == ("temperature", "4000")
    lights.night_light("off")
    assert hyprsunset.color == ("identity",)


def test_calendar_preset_wins_and_refuses_manual(tmp_path, hyprsunset):
    lights = controller(tmp_path)
    lights.apply("day")
    lights.night_light("on")
    lights.apply("wind_down")
    assert hyprsunset.color == ("temperature", "3000")
    assert lights.status() == {
        "available": True,
        "phase": "wind_down",
        "night_light": "wind_down",
        "temperature": 3000,
        "ddc_unavailable": [],
        "brightness": {},
        **WARMTH,
    }
    for action in display.ACTIONS:
        reply = lights.night_light(action)
        assert not reply["ok"]
        assert reply["status"]["night_light"] == "wind_down"
    assert hyprsunset.color == ("temperature", "3000")
    lights.apply("bedtime")
    assert lights.status()["night_light"] == "bedtime"
    assert lights.status()["temperature"] == 2500
    assert not lights.night_light("off")["ok"]
    assert hyprsunset.color == ("temperature", "2500")


def test_phase_change_resets_manual_night_light(tmp_path, hyprsunset):
    lights = controller(tmp_path)
    lights.apply("day")
    lights.night_light("on")
    # Losing focusd or its calendar is not a phase change, during the grace
    # or after it.
    for _ in range(display.PHASE_GRACE_POLLS + 1):
        lights.apply(None)
        assert lights.status()["night_light"] == "manual"
    assert lights.status()["phase"] is None
    lights.apply("day")
    assert lights.status()["night_light"] == "manual"
    lights.apply("wind_down")
    lights.apply("bedtime")
    lights.apply("day")
    assert lights.status()["night_light"] == "off"
    assert hyprsunset.color == ("identity",)
    lights.night_light("on")
    lights.apply("bedtime")
    # The last phase is held briefly, then an unknown phase counts as day.
    for _ in range(display.PHASE_GRACE_POLLS + 1):
        lights.apply(None)
    assert lights.status() == {
        "available": True,
        "phase": None,
        "night_light": "off",
        "temperature": None,
        "ddc_unavailable": [],
        "brightness": {},
        **WARMTH,
    }


def test_unknown_phase_holds_last_phase_then_restores_day(tmp_path, monkeypatch):
    monitor = display.Monitor("DEL", "One", "A")
    brightness = [50]
    writes = []
    compositor = []

    def command(tool, *args, timeout=None):
        if "detect" in args:
            return ""  # No bus found: select by identity.
        if tool == "hyprctl":
            compositor.append(args[1:])
            return "ok"
        if args[-2:] == ("getvcp", "10"):
            return f"VCP 10 C {brightness[0]} 100"
        brightness[0] = int(args[-1])
        writes.append(brightness[0])
        return ""

    monkeypatch.setattr(display, "command", command)
    state = tmp_path / "brightness.json"
    levels = {"wind_down": 80, "bedtime": 40}
    lights = display.DisplayController((monitor,), levels, state)
    lights.apply("bedtime")
    assert writes == [20]
    saved = state.read_text()
    bedtime = {
        "available": True,
        "phase": "bedtime",
        "night_light": "bedtime",
        "temperature": 2500,
        "ddc_unavailable": [],
        "brightness": {},
        **WARMTH,
    }

    # focusd restarting: reads fail, the bedtime preset stays in place.
    for _ in range(display.PHASE_GRACE_POLLS):
        compositor.clear()
        lights.apply(None)
        assert lights.status() == bedtime
        assert compositor == [("gamma", "100"), ("temperature", "2500")]
    assert writes == [20]
    assert state.read_text() == saved
    assert lights.night_light("on")["error"] == "calendar_preset"

    # A known phase starts the grace over.
    lights.apply("bedtime")
    for _ in range(display.PHASE_GRACE_POLLS):
        lights.apply(None)
    assert lights.status() == bedtime
    assert writes == [20]

    # focusd stays down: lighting ends up neutral and brightness is restored.
    lights.apply(None)
    assert lights.status() == {
        "available": True,
        "phase": None,
        "night_light": "off",
        "temperature": None,
        "ddc_unavailable": [],
        "brightness": {},
        **WARMTH,
    }
    assert writes == [20, 50]
    assert compositor[-2:] == [("gamma", "100"), ("identity",)]
    assert json.loads(state.read_text()) == {}


def test_hyprsunset_failure_reports_unavailable(tmp_path, hyprsunset):
    lights = controller(tmp_path)
    hyprsunset.reachable = False
    lights.apply("day")
    assert lights.status()["available"] is False
    # A change that cannot be applied is reported and leaves nothing changed.
    reply = lights.night_light("on")
    assert reply == {
        "ok": False,
        "error": "hyprsunset_unavailable",
        "status": {
            "available": False,
            "phase": "day",
            "night_light": "off",
            "temperature": None,
            "ddc_unavailable": [],
            "brightness": {},
            **WARMTH,
        },
    }
    lights.apply("day")
    assert hyprsunset.calls == []
    hyprsunset.reachable = True
    assert lights.night_light("on")["ok"]
    assert lights.status()["available"] is True


@pytest.mark.parametrize("rejected", ["gamma", "temperature"])
def test_partly_failed_toggle_leaves_screen_unchanged(tmp_path, hyprsunset, rejected):
    lights = controller(tmp_path)
    lights.apply("day")
    hyprsunset.rejects.add(rejected)
    reply = lights.night_light("on")
    assert reply["error"] == "hyprsunset_unavailable"
    assert reply["status"]["night_light"] == "off"
    assert hyprsunset.color == ("identity",)
    assert hyprsunset.gamma == ("gamma", "100")


def test_status_never_shows_a_change_in_flight(tmp_path, monkeypatch):
    entered, release = threading.Event(), threading.Event()

    def command(tool, *args, timeout=None):
        entered.set()
        assert release.wait(5)
        raise OSError("hyprsunset hung")

    monkeypatch.setattr(display, "command", command)
    lights = controller(tmp_path)
    toggle = threading.Thread(target=lights.night_light, args=("on",))
    toggle.start()
    try:
        assert entered.wait(5)
        assert lights.status()["night_light"] == "off"
    finally:
        release.set()
        toggle.join()
    assert lights.status()["night_light"] == "off"


def test_busy_companion_refuses_without_change(tmp_path, hyprsunset, monkeypatch):
    monkeypatch.setattr(display, "LOCK_WAIT", 0.01)
    lights = controller(tmp_path)
    lights.apply("day")
    with lights.lock:
        assert lights.night_light("on")["error"] == "busy"
    assert lights.status()["night_light"] == "off"
    assert hyprsunset.color == ("identity",)


def test_old_night_light_temperature_is_kept_within_range(tmp_path, capsys):
    config = tmp_path / "display.toml"
    for value, used in ((1000, 2500), (2000, 2500), (6500, 6000), (6000, 6000)):
        config.write_text(f"night_light_temperature = {value}\n")
        assert display.load_settings(config)[2] == used
        err = capsys.readouterr().err
        assert (f"using {used}" in err) == (value != used)


def test_night_light_temperature_setting(tmp_path):
    config = tmp_path / "display.toml"
    assert display.load_settings(config)[2] == 4000
    config.write_text("night_light_temperature = 3500\n")
    assert display.load_settings(config)[2] == 3500
    for value in ("900", "7000", "4000.0", '"4000"', "true"):
        config.write_text(f"night_light_temperature = {value}\n")
        with pytest.raises(ValueError):
            display.load_settings(config)


def test_dispatch_accepts_only_known_requests(tmp_path, hyprsunset):
    lights = controller(tmp_path)
    lights.apply("day")
    for line in (
        b"",
        b"not json",
        b'{"command": "on"}',
        b'{"command": "override", "action": "youtube"}',
        b'{"command": "night_light", "action": "dim"}',
        b'{"command": "night_light", "action": "on", "temperature": 1000}',
        b'{"command": "status", "extra": 1}',
        b"[" * 4000,
    ):
        assert display.dispatch(line, lights) == {
            "ok": False,
            "error": "unsupported_request",
        }
    assert lights.status()["night_light"] == "off"


def test_control_socket_end_to_end(tmp_path, hyprsunset, capsys):
    path = tmp_path / "run/focus/display.sock"
    lights = controller(tmp_path)
    lights.apply("day")
    server = display.open_control(path)
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    with pytest.raises(OSError, match="already running"):
        display.open_control(path)

    stopping = threading.Event()
    worker = threading.Thread(
        target=display.serve, args=(server, lights, stopping.is_set)
    )
    worker.start()
    control = ["--control", str(path)]
    try:
        assert display.main([*control, "night-light", "toggle"]) == 0
        # Applied before the reply, not at the next poll.
        assert hyprsunset.color == ("temperature", "4000")
        out = json.loads(capsys.readouterr().out)
        assert out == {
            "available": True,
            "phase": "day",
            "night_light": "manual",
            "temperature": 4000,
            "ddc_unavailable": [],
            "brightness": {},
            **WARMTH,
        }
        assert display.main([*control, "status", "--json"]) == 0
        assert json.loads(capsys.readouterr().out) == out
        assert display.main([*control, "status"]) == 0
        assert capsys.readouterr().out == "night light manual at 4000 K, phase day\n"
        assert display.main([*control, "night-light", "off"]) == 0
        assert json.loads(capsys.readouterr().out)["night_light"] == "off"

        lights.apply("bedtime")
        assert display.main([*control, "night-light", "on"]) == 2
        captured = capsys.readouterr()
        assert json.loads(captured.out)["night_light"] == "bedtime"
        assert "calendar lighting is active" in captured.err

        lights.apply("day")
        hyprsunset.reachable = False
        assert display.main([*control, "night-light", "on"]) == 3
        captured = capsys.readouterr()
        assert json.loads(captured.out)["night_light"] == "off"
        assert "Hyprsunset is unavailable" in captured.err
    finally:
        stopping.set()
        worker.join()
        server.close()

    # A stale socket from a crashed companion is replaced.
    display.open_control(path).close()


def test_cli_reports_unavailable_without_companion(tmp_path, capsys):
    control = ["--control", str(tmp_path / "missing.sock")]
    assert display.main([*control, "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == display.UNAVAILABLE
    assert display.main([*control, "night-light", "toggle"]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out) == display.UNAVAILABLE
    assert "unavailable" in captured.err


def test_toggle_is_answered_during_a_slow_poll(tmp_path, monkeypatch, capsys):
    monitor = display.Monitor("DEL", "One", "A")
    state = tmp_path / "b.json"
    state.write_text(json.dumps({monitor.key: 50}))
    ddc_started, release = threading.Event(), threading.Event()
    colors = []

    def command(tool, *args, timeout=None):
        if tool == "ddcutil":
            ddc_started.set()
            assert release.wait(5)
            return ""
        colors.append(args[1:])
        return "ok"

    monkeypatch.setattr(display, "command", command)
    levels = {"wind_down": 80, "bedtime": 40}
    lights = display.DisplayController((monitor,), levels, state)
    path = tmp_path / "display.sock"
    server = display.open_control(path)
    stopping = threading.Event()
    worker = threading.Thread(
        target=display.serve, args=(server, lights, stopping.is_set)
    )
    worker.start()
    # The poll restores saved brightness and blocks in DDC.
    poll = threading.Thread(target=lights.apply, args=("day",))
    poll.start()
    try:
        assert ddc_started.wait(5)
        started = time.monotonic()
        assert display.main(["--control", str(path), "night-light", "on"]) == 0
        assert time.monotonic() - started < 1
        assert colors[-2:] == [("gamma", "100"), ("temperature", "4000")]
        assert json.loads(capsys.readouterr().out)["night_light"] == "manual"
    finally:
        release.set()
        poll.join()
        stopping.set()
        worker.join()
        server.close()
    assert colors[-1] == ("temperature", "4000")


def test_serve_survives_accept_errors(tmp_path, hyprsunset, monkeypatch, capsys):
    class Server:
        calls = 0

        def accept(self):
            self.calls += 1
            if self.calls == 1:
                raise OSError(24, "Too many open files")
            raise TimeoutError

    monkeypatch.setattr(display, "time", SimpleNamespace(sleep=lambda _: None))
    server = Server()
    display.serve(server, controller(tmp_path), lambda: server.calls >= 3)
    assert server.calls == 3
    assert "control socket error" in capsys.readouterr().err


def test_shutdown_removes_socket_then_restores_neutral(
    tmp_path, hyprsunset, monkeypatch, capsys
):
    path = tmp_path / "display.sock"
    hyprsunset.watch = path
    polls = iter(range(2))

    def read_phase(_):
        if next(polls) == 0:
            return "day"
        assert display.main(["--control", str(path), "night-light", "on"]) == 0
        assert hyprsunset.color == ("temperature", "4000")
        raise KeyboardInterrupt

    monkeypatch.setattr(display, "read_phase", read_phase)
    monkeypatch.setattr(display, "POLL_SECONDS", 0)
    monkeypatch.setattr(display.signal, "signal", lambda *_: None)
    with pytest.raises(KeyboardInterrupt):
        display.main(
            [
                "--control",
                str(path),
                "--config",
                str(tmp_path / "none.toml"),
                "--state",
                str(tmp_path / "b.json"),
            ]
        )
    assert hyprsunset.color == ("identity",)
    assert hyprsunset.gamma == ("gamma", "100")
    # The toggle ran while the socket existed; the restore ran after unlink.
    assert hyprsunset.socket_seen[:4] == [True] * 4
    assert hyprsunset.socket_seen[-2:] == [False, False]
    assert not path.exists()


def test_client_accepts_status_with_the_original_keys(monkeypatch, capsys):
    path = Path("/run/user/example/focus/display.sock")
    original = {
        "available": True,
        "phase": "bedtime",
        "night_light": "bedtime",
        "temperature": 2500,
    }
    replies = []
    monkeypatch.setattr(display, "request", lambda *_: replies.pop(0))

    # A companion from before ddc_unavailable existed is still reachable.
    replies.append({"ok": True, "status": original})
    assert display.show_status(path, as_json=True) == 0
    assert json.loads(capsys.readouterr().out) == original

    replies.append({"ok": True, "status": original | {"ddc_unavailable": ["Two"]}})
    assert display.show_status(path, as_json=False) == 0
    assert capsys.readouterr().out == (
        "night light bedtime at 2500 K, phase bedtime; no DDC brightness for Two\n"
    )

    # A status missing an original key is not trusted.
    replies.append({"ok": True, "status": {"available": True}})
    assert display.show_status(path, as_json=True) == 0
    assert json.loads(capsys.readouterr().out) == display.UNAVAILABLE


def saved_warmth(tmp_path):
    return json.loads((tmp_path / "night-light.json").read_text())


def test_warmth_set_while_off_is_kept_without_turning_on(tmp_path, hyprsunset):
    lights = controller(tmp_path)
    lights.apply("day")
    calls = len(hyprsunset.calls)
    reply = lights.set_night_light_temperature(3500)
    assert reply == {"ok": True, "status": lights.status()}
    assert reply["status"]["night_light"] == "off"
    assert reply["status"]["temperature"] is None
    assert reply["status"]["night_light_temperature"] == 3500
    assert len(hyprsunset.calls) == calls
    assert saved_warmth(tmp_path) == {"temperature": 3500}
    assert lights.night_light("on")["status"]["temperature"] == 3500
    assert hyprsunset.color == ("temperature", "3500")


def test_warmth_set_while_on_is_applied_with_one_call(tmp_path, hyprsunset):
    lights = controller(tmp_path)
    lights.apply("day")
    lights.night_light("on")
    calls = len(hyprsunset.calls)
    for kelvin in (display.NIGHT_LIGHT_MIN, display.NIGHT_LIGHT_MAX, 4200):
        reply = lights.set_night_light_temperature(kelvin)
        assert reply["ok"]
        assert reply["status"]["night_light"] == "manual"
        assert reply["status"]["temperature"] == kelvin
    # Only the color changes: gamma is not written again.
    assert hyprsunset.calls[calls:] == [
        ("temperature", "2500"),
        ("temperature", "6000"),
        ("temperature", "4200"),
    ]
    # Polls keep the chosen warmth.
    lights.apply("day")
    assert hyprsunset.color == ("temperature", "4200")


def test_warmth_is_locked_during_presets(tmp_path, hyprsunset):
    lights = controller(tmp_path)
    lights.apply("day")
    lights.set_night_light_temperature(3500)
    for phase, preset in (("wind_down", "3000"), ("bedtime", "2500")):
        lights.apply(phase)
        reply = lights.set_night_light_temperature(5000)
        assert reply["error"] == "calendar_preset"
        assert reply["status"]["night_light"] == phase
        assert reply["status"]["night_light_temperature"] == 3500
        assert hyprsunset.color == ("temperature", preset)
    assert saved_warmth(tmp_path) == {"temperature": 3500}
    # The chosen warmth outlasts the phase changes; only on/off resets.
    lights.apply("day")
    assert lights.status()["night_light"] == "off"
    assert lights.night_light("on")["status"]["temperature"] == 3500


def test_out_of_range_warmth_is_refused(tmp_path, hyprsunset):
    lights = controller(tmp_path)
    lights.apply("day")
    lights.night_light("on")
    calls = len(hyprsunset.calls)
    for kelvin in (0, 2499, 6001, 20000):
        reply = lights.set_night_light_temperature(kelvin)
        assert reply["error"] == "out_of_range"
        assert reply["status"]["night_light_temperature"] == 4000
    assert len(hyprsunset.calls) == calls
    assert not (tmp_path / "night-light.json").exists()


def test_warmth_unchanged_when_hyprsunset_is_down(tmp_path, hyprsunset):
    lights = controller(tmp_path)
    lights.apply("day")
    lights.night_light("on")
    hyprsunset.reachable = False
    reply = lights.set_night_light_temperature(3000)
    assert reply["error"] == "hyprsunset_unavailable"
    assert reply["status"]["available"] is False
    assert reply["status"]["temperature"] == 4000
    assert not (tmp_path / "night-light.json").exists()
    # While off, Hyprsunset is not needed to choose the warmth.
    hyprsunset.reachable = True
    lights.night_light("off")
    hyprsunset.reachable = False
    assert lights.set_night_light_temperature(3000)["ok"]


def test_unsaved_warmth_is_put_back(tmp_path, hyprsunset, monkeypatch, capsys):
    lights = controller(tmp_path)
    lights.apply("day")
    lights.night_light("on")

    def fail(*_):
        raise OSError("disk full")

    monkeypatch.setattr(display, "write_json", fail)
    reply = lights.set_night_light_temperature(3000)
    assert reply["error"] == "state_unavailable"
    assert reply["status"]["temperature"] == 4000
    assert hyprsunset.calls[-2:] == [("temperature", "3000"), ("temperature", "4000")]
    assert "not saved: disk full" in capsys.readouterr().err

    # If the screen can't be put back either, status shows what it shows.
    real = display.command

    def revert_fails(*args, timeout=None):
        if args[-1] == "4000":
            raise OSError("no hyprsunset")
        return real(*args, timeout=timeout)

    monkeypatch.setattr(display, "command", revert_fails)
    reply = lights.set_night_light_temperature(3000)
    assert reply["error"] == "state_unavailable"
    assert reply["status"]["temperature"] == 3000
    assert reply["status"]["night_light_temperature"] == 3000
    assert hyprsunset.color == ("temperature", "3000")
    assert not (tmp_path / "night-light.json").exists()


def test_busy_companion_keeps_warmth(tmp_path, hyprsunset, monkeypatch):
    monkeypatch.setattr(display, "LOCK_WAIT", 0.01)
    lights = controller(tmp_path)
    lights.apply("day")
    with lights.lock:
        assert lights.set_night_light_temperature(3000)["error"] == "busy"
    assert lights.status()["night_light_temperature"] == 4000


def test_warmth_survives_a_restart(tmp_path, hyprsunset):
    lights = controller(tmp_path)
    lights.apply("day")
    lights.night_light("on")
    lights.set_night_light_temperature(3300)
    lights.manual = False
    lights.apply("day", force_ddc=True)  # What a shutdown does.
    assert hyprsunset.color == ("identity",)
    restarted = controller(tmp_path, temperature=5000)
    restarted.apply("day")
    assert restarted.status()["night_light"] == "off"
    assert restarted.status()["night_light_temperature"] == 3300


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[3300]",
        "[" * 100000,
        '{"temperature": "3300"}',
        '{"temperature": 3300.0}',
        '{"temperature": true}',
        '{"temperature": 2400}',
        '{"temperature": 3300, "extra": 1}',
        b"\xff",
    ],
)
def test_invalid_saved_warmth_is_moved_aside(tmp_path, capsys, content):
    path = tmp_path / "night-light.json"
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content)
    lights = controller(tmp_path, temperature=4500)
    assert lights.status()["night_light_temperature"] == 4500
    assert not path.exists()
    assert (tmp_path / "night-light.json.invalid").exists()
    assert "invalid saved night light" in capsys.readouterr().err


def test_unreadable_saved_warmth_does_not_stop_the_companion(
    tmp_path, capsys, monkeypatch
):
    path = tmp_path / "night-light.json"
    path.mkdir()
    lights = controller(tmp_path, temperature=4500)
    assert lights.status()["night_light_temperature"] == 4500
    assert path.is_dir()
    assert "saved night light ignored" in capsys.readouterr().err

    # A corrupt file that can't be moved aside is kept and ignored.
    path.rmdir()
    path.write_text("not json")

    def refuse(*_):
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "replace", refuse)
    lights = controller(tmp_path, temperature=4500)
    assert lights.status()["night_light_temperature"] == 4500
    assert path.read_text() == "not json"
    assert "invalid saved night light kept" in capsys.readouterr().err


def test_warmth_dispatch_and_cli(tmp_path, hyprsunset, capsys):
    lights = controller(tmp_path)
    lights.apply("day")
    for line in (
        b'{"command": "night_light_temperature"}',
        b'{"command": "night_light_temperature", "kelvin": "3000"}',
        b'{"command": "night_light_temperature", "kelvin": 3000.0}',
        b'{"command": "night_light_temperature", "kelvin": true}',
        b'{"command": "night_light_temperature", "kelvin": 3000, "on": true}',
        b'{"command": "night_light_temperature", "temperature": 3000}',
    ):
        assert display.dispatch(line, lights) == {
            "ok": False,
            "error": "unsupported_request",
        }
    reply = display.dispatch(
        b'{"command": "night_light_temperature", "kelvin": 3000}', lights
    )
    assert reply["ok"] and reply["status"]["night_light_temperature"] == 3000

    path = tmp_path / "display.sock"
    server = display.open_control(path)
    stopping = threading.Event()
    worker = threading.Thread(
        target=display.serve, args=(server, lights, stopping.is_set)
    )
    worker.start()
    control = ["--control", str(path)]
    try:
        assert display.main([*control, "night-light-temperature", "3500"]) == 0
        assert json.loads(capsys.readouterr().out) == lights.status()
        assert display.main([*control, "status"]) == 0
        assert capsys.readouterr().out == (
            "night light off (manual 3500 K), phase day\n"
        )
        display.main([*control, "night-light", "on"])
        capsys.readouterr()
        assert display.main([*control, "night-light-temperature", "2800"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["temperature"] == 2800
        assert hyprsunset.color == ("temperature", "2800")

        for argument in ("abc", "-3000", "3000.5", "", "123456"):
            assert display.main([*control, "night-light-temperature", argument]) == 3
            captured = capsys.readouterr()
            assert captured.out == ""
            assert "whole number of kelvin" in captured.err

        assert display.main([*control, "night-light-temperature", "7000"]) == 3
        captured = capsys.readouterr()
        assert json.loads(captured.out)["night_light_temperature"] == 2800
        assert "outside night_light_range" in captured.err

        lights.apply("bedtime")
        assert display.main([*control, "night-light-temperature", "3000"]) == 2
        captured = capsys.readouterr()
        assert json.loads(captured.out)["night_light"] == "bedtime"
        assert "calendar lighting is active" in captured.err

        lights.apply("day")
        lights.night_light("on")
        hyprsunset.reachable = False
        assert display.main([*control, "night-light-temperature", "3000"]) == 3
        assert "Hyprsunset is unavailable" in capsys.readouterr().err
    finally:
        stopping.set()
        worker.join()
        server.close()

    assert display.main([*control, "night-light-temperature", "3000"]) == 1
    captured = capsys.readouterr()
    assert json.loads(captured.out) == display.UNAVAILABLE
    assert display.UNAVAILABLE["night_light_temperature"] is None
    assert display.UNAVAILABLE["night_light_range"] is None


class FakeDDC:
    """Two monitors whose DDC brightness lives in `values` (max 200 for B).

    Contrast lives in `contrasts` (max 100 for A, 50 for B); a monitor in
    `no_contrast` answers it like ddcutil does for a missing feature. `calls`
    lists brightness calls and `contrast_calls` contrast calls.

    A is on bus 4 at card0-DP-1 and B on bus 5 at card0-HDMI-A-1. `wire`
    writes the matching sysfs files under `sysfs`. Like DP MST ports, both
    adapters have the same name and sit under their connectors.
    """

    def __init__(self, sysfs):
        self.values = {"A": 50, "B": 150}
        self.maxima = {"A": 100, "B": 200}
        self.contrasts = {"A": 75, "B": 40}
        self.contrast_maxima = {"A": 100, "B": 50}
        self.no_contrast = set()
        self.unavailable = set()
        self.calls = []
        self.contrast_calls = []
        self.argv = []
        self.detects = 0
        self.sysfs = sysfs
        self.buses = {"4": "A", "5": "B"}
        self.connectors = {"A": "card0-DP-1", "B": "card0-HDMI-A-1"}
        self.identities = {"A": "DEL:One:A", "B": "AUS:Two:B"}
        # One-shot (operation, callback) run during that DDC call, to stand in
        # for a shell request arriving while the call is in progress.
        self.during = None
        self.wire()

    def wire(self):
        for bus, serial in self.buses.items():
            device = self.sysfs / f"devices/{self.connectors[serial]}/i2c-{bus}"
            device.mkdir(parents=True, exist_ok=True)
            (device / "name").write_text("DPMST\n")
            link = self.sysfs / f"bus/i2c/devices/i2c-{bus}"
            link.parent.mkdir(parents=True, exist_ok=True)
            link.unlink(missing_ok=True)
            link.symlink_to(device)
        for serial, connector in self.connectors.items():
            edid = self.sysfs / f"class/drm/{connector}/edid"
            edid.parent.mkdir(parents=True, exist_ok=True)
            edid.write_bytes(b"edid " + serial.encode())

    def detect(self):
        self.detects += 1
        blocks = [
            f"Display {number}\n"
            f"   I2C bus:          /dev/i2c-{bus}\n"
            f"   DRM connector:    {self.connectors[serial]}\n"
            f"   Monitor:          {self.identities[serial]}"
            for number, (bus, serial) in enumerate(self.buses.items(), 1)
        ]
        blocks.append(
            "Invalid display\n"
            "   I2C bus:          /dev/i2c-9\n"
            "   DRM connector:    card0-DP-2\n"
            "   Monitor:          DEL:One:A"
        )
        return "\n\n".join(blocks)

    def __call__(self, tool, *args, timeout=None):
        if tool == "hyprctl":
            return "ok"
        if "detect" in args:
            return self.detect()
        self.argv.append(args)
        if "--bus" in args:
            serial = self.buses[args[args.index("--bus") + 1]]
        else:
            serial = args[args.index("--sn") + 1]
        operation = "getvcp" if args[-2] == "getvcp" else "setvcp"
        code = args[-1] if operation == "getvcp" else args[-2]
        if code == "12":
            return self.contrast(serial, operation, args)
        self.calls.append((serial, operation))
        if self.during and self.during[0] == operation:
            callback, self.during = self.during[1], None
            callback()
        if serial in self.unavailable:
            raise OSError("no DDC")
        if operation == "getvcp":
            return f"VCP 10 C {self.values[serial]} {self.maxima[serial]}"
        self.values[serial] = int(args[-1])
        return ""

    def contrast(self, serial, operation, args):
        self.contrast_calls.append((serial, operation))
        if serial in self.unavailable:
            raise OSError("no DDC")
        if serial in self.no_contrast:
            raise subprocess.CalledProcessError(1, "ddcutil", "VCP 12 ERR\n", "")
        if operation == "getvcp":
            return f"VCP 12 C {self.contrasts[serial]} {self.contrast_maxima[serial]}"
        self.contrasts[serial] = int(args[-1])
        return ""


SCREENS = (
    display.Monitor("DEL", "One", "A", "DP-1"),
    display.Monitor("AUS", "Two", "B", "HDMI-A-1"),
)


@pytest.fixture
def ddc(monkeypatch, tmp_path):
    fake = FakeDDC(tmp_path / "sys")
    monkeypatch.setattr(display, "command", fake)
    monkeypatch.setattr(display, "SYSFS", fake.sysfs)
    # SCREENS is shared, so each test starts with no bus found.
    for monitor in SCREENS:
        monkeypatch.setattr(monitor, "route", None)
        monkeypatch.setattr(monitor, "detect_after", 0.0)
    return fake


def screens(tmp_path, clock=None):
    levels = {"wind_down": 80, "bedtime": 40}
    clock = clock or [0.0]
    return display.DisplayController(
        SCREENS, levels, tmp_path / "b.json", read_seconds=30, clock=lambda: clock[0]
    )


def write_all(lights):
    for monitor in SCREENS:
        lights.write_pending(monitor)


def test_brightness_settings(tmp_path):
    config = tmp_path / "display.toml"
    settings = display.load_settings(config)
    assert settings[4] == display.BRIGHTNESS_READ_SECONDS == 30
    config.write_text(
        "brightness_read_seconds = 10\n"
        '[[monitors]]\nmanufacturer = "DEL"\nmodel = "One"\nserial = "A"\n'
        'output = " DP-1 "\n'
        '[[monitors]]\nmanufacturer = "AUS"\nmodel = "Two"\nserial = "B"\n'
    )
    monitors, *_, read_seconds, _ = display.load_settings(config)
    assert read_seconds == 10
    assert [m.output for m in monitors] == ["DP-1", None]
    for value in ("4", "301", "30.0", '"30"', "true"):
        config.write_text(f"brightness_read_seconds = {value}\n")
        with pytest.raises(ValueError, match="brightness_read_seconds"):
            display.load_settings(config)
    one = '[[monitors]]\nmanufacturer = "DEL"\nmodel = "One"\nserial = "{}"\n'
    for extra in ('output = ""\n', "output = 1\n", 'output = "a\\tb"\n'):
        config.write_text(one.format("A") + extra)
        with pytest.raises(ValueError, match="output"):
            display.load_settings(config)
    config.write_text(
        one.format("A") + 'output = "DP-1"\n' + one.format("B") + 'output = "DP-1"\n'
    )
    with pytest.raises(ValueError, match="duplicate monitor output"):
        display.load_settings(config)
    config.write_text(one.format("A") + 'output = "DP-1"\n' + one.format("A"))
    with pytest.raises(ValueError, match="duplicate monitor identity"):
        display.load_settings(config)


def test_brightness_is_read_on_schedule(tmp_path, ddc):
    clock = [1000.0]
    lights = screens(tmp_path, clock)
    lights.apply("day")
    assert lights.status()["brightness"] == {
        "DP-1": {"percent": None, "limit": 100},
        "HDMI-A-1": {"percent": None, "limit": 100},
    }
    lights.refresh()
    assert lights.status()["brightness"] == {
        "DP-1": {"percent": 50, "limit": 100},
        "HDMI-A-1": {"percent": 75, "limit": 100},
    }
    # A change made with the monitor's buttons shows up at the next read.
    ddc.values["A"] = 70
    ddc.calls.clear()
    clock[0] += 29
    lights.refresh()
    assert ddc.calls == []
    clock[0] += 1
    lights.refresh()
    assert ddc.calls == [("A", "getvcp"), ("B", "getvcp")]
    assert lights.status()["brightness"]["DP-1"]["percent"] == 70
    # A failed read makes the level unknown and is reported; nothing is set.
    ddc.unavailable.add("B")
    clock[0] += 30
    lights.refresh()
    status = lights.status()
    assert status["brightness"]["HDMI-A-1"]["percent"] is None
    assert status["ddc_unavailable"] == ["Two"]
    assert all(call[1] == "getvcp" for call in ddc.calls)


def test_set_during_read_is_kept(tmp_path, ddc):
    clock = [1000.0]
    lights = screens(tmp_path, clock)
    lights.apply("day")
    lights.refresh()

    # A set accepted while the scheduled read runs stays in the status.
    ddc.during = ("getvcp", lambda: lights.set_brightness("DP-1", 30))
    clock[0] += 30
    lights.refresh()
    assert lights.status()["brightness"]["DP-1"]["percent"] == 30
    write_all(lights)
    assert ddc.values["A"] == 30
    assert lights.status()["brightness"]["DP-1"]["percent"] == 30
    # With nothing pending, reads show the monitor's level again.
    ddc.values["A"] = 45
    clock[0] += 30
    lights.refresh()
    assert lights.status()["brightness"]["DP-1"]["percent"] == 45

    # A failed read keeps it too, and is still reported.
    ddc.unavailable.add("A")
    ddc.during = ("getvcp", lambda: lights.set_brightness("DP-1", 60))
    clock[0] += 30
    lights.refresh()
    assert lights.status()["brightness"]["DP-1"]["percent"] == 60
    assert lights.status()["ddc_unavailable"] == ["One"]
    ddc.unavailable.clear()
    write_all(lights)
    assert ddc.values["A"] == 60
    assert lights.status()["brightness"]["DP-1"]["percent"] == 60
    assert lights.status()["ddc_unavailable"] == []


def test_set_during_dimming_is_kept(tmp_path, ddc):
    lights = screens(tmp_path)
    lights.apply("bedtime")
    assert ddc.values["A"] == 20
    # The monitor's buttons brightened it, so the next check dims it again,
    # and a shell set arrives during that write.
    ddc.values["A"] = 60
    ddc.during = ("setvcp", lambda: lights.set_brightness("DP-1", 10))
    lights.apply("bedtime", force_ddc=True)
    assert lights.status()["brightness"]["DP-1"]["percent"] == 10
    write_all(lights)
    assert ddc.values["A"] == 10
    assert lights.status()["brightness"]["DP-1"]["percent"] == 10


def test_brightness_set_by_day(tmp_path, ddc):
    lights = screens(tmp_path)
    lights.apply("day")
    assert lights.set_brightness("DP-1", 30)["error"] == "brightness_unknown"
    assert lights.set_brightness("DP-2", 30)["error"] == "unknown_output"
    lights.refresh()

    # Accepted values show at once; only the latest is written.
    for percent in (40, 35, 30):
        reply = lights.set_brightness("HDMI-A-1", percent)
        assert reply["ok"]
        assert reply["status"]["brightness"]["HDMI-A-1"]["percent"] == percent
    ddc.calls.clear()
    write_all(lights)
    assert ddc.calls == [("B", "setvcp")]
    assert ddc.values["B"] == 60
    # Reads wait until a pending value is written.
    assert lights.set_brightness("DP-1", 100)["ok"]
    ddc.calls.clear()
    lights.clock = lambda: 10**6
    lights.refresh()
    assert ddc.calls == [("B", "getvcp")]
    write_all(lights)
    assert ddc.values["A"] == 100

    # A value set by day replaces a restore that failed earlier.
    lights.save({SCREENS[0].key: 50})
    assert lights.set_brightness("DP-1", 80)["ok"]
    write_all(lights)
    assert ddc.values["A"] == 80
    assert lights.brightness.saved == {}

    # A failed write is reported and the level becomes unknown.
    ddc.unavailable.add("A")
    assert lights.set_brightness("DP-1", 20)["ok"]
    write_all(lights)
    assert lights.status()["ddc_unavailable"] == ["One"]
    assert lights.status()["brightness"]["DP-1"] == {"percent": None, "limit": 100}
    ddc.unavailable.clear()
    assert lights.set_brightness("DP-1", 20)["ok"]
    write_all(lights)
    assert lights.status()["ddc_unavailable"] == []
    assert ddc.values["A"] == 20


def test_brightness_only_goes_down_during_presets(tmp_path, ddc):
    clock = [0.0]
    lights = screens(tmp_path, clock)
    lights.apply("day")
    lights.apply("wind_down")
    assert ddc.values == {"A": 40, "B": 120}
    assert lights.status()["brightness"] == {
        "DP-1": {"percent": 40, "limit": 40},
        "HDMI-A-1": {"percent": 60, "limit": 60},
    }
    reply = lights.set_brightness("DP-1", 41)
    assert reply["error"] == "above_limit"
    write_all(lights)
    assert ddc.values["A"] == 40
    assert lights.set_brightness("DP-1", 25)["ok"]
    assert lights.set_brightness("HDMI-A-1", 60)["ok"]
    write_all(lights)
    assert ddc.values == {"A": 25, "B": 120}
    # The dimmer value is kept by the next check and can go back up to the limit.
    clock[0] += lights.ddc_interval
    lights.apply("wind_down")
    assert ddc.values["A"] == 25
    assert lights.status()["brightness"]["DP-1"] == {"percent": 25, "limit": 40}
    assert lights.set_brightness("DP-1", 40)["ok"]
    write_all(lights)
    assert ddc.values["A"] == 40
    assert lights.set_brightness("DP-1", 10)["ok"]
    write_all(lights)

    # The next phase starts from its own preset, then waking restores the day.
    lights.apply("bedtime")
    assert ddc.values == {"A": 20, "B": 60}
    assert lights.status()["brightness"]["DP-1"] == {"percent": 20, "limit": 20}
    assert lights.set_brightness("DP-1", 5)["ok"]
    write_all(lights)
    assert ddc.values["A"] == 5
    lights.apply("day")
    assert ddc.values == {"A": 50, "B": 150}
    assert lights.status()["brightness"]["DP-1"] == {"percent": 50, "limit": 100}
    assert lights.brightness.night_targets == {}

    # A preset without a known baseline accepts no set.
    ddc.unavailable.add("B")
    lights.apply("wind_down")
    assert lights.status()["brightness"]["HDMI-A-1"] == {"percent": None, "limit": None}
    assert lights.set_brightness("HDMI-A-1", 10)["error"] == "brightness_unknown"


def test_phase_change_drops_unwritten_brightness(tmp_path, ddc):
    lights = screens(tmp_path)
    lights.apply("day")
    lights.refresh()
    assert lights.set_brightness("DP-1", 90)["ok"]
    lights.apply("wind_down")
    write_all(lights)
    assert ddc.values["A"] == 40


def test_brightness_dispatch_and_cli(tmp_path, ddc, capsys, monkeypatch):
    lights = screens(tmp_path)
    lights.apply("day")
    lights.refresh()
    for line in (
        b'{"command": "brightness", "output": "DP-1"}',
        b'{"command": "brightness", "output": "DP-1", "percent": 101}',
        b'{"command": "brightness", "output": "DP-1", "percent": -1}',
        b'{"command": "brightness", "output": "DP-1", "percent": 50.0}',
        b'{"command": "brightness", "output": "DP-1", "percent": true}',
        b'{"command": "brightness", "output": 1, "percent": 50}',
        b'{"command": "brightness", "output": "DP-1", "percent": 5, "x": 1}',
    ):
        assert display.dispatch(line, lights)["error"] == "unsupported_request"

    path = tmp_path / "display.sock"
    server = display.open_control(path)
    stopping = threading.Event()
    threads = [
        threading.Thread(target=display.serve, args=(server, lights, stopping.is_set))
    ] + [
        threading.Thread(target=lights.writer, args=(monitor, stopping.is_set))
        for monitor in SCREENS
    ]
    for thread in threads:
        thread.start()
    control = ["--control", str(path)]
    try:
        assert display.main([*control, "brightness", "DP-1", "45"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["brightness"]["DP-1"] == {"percent": 45, "limit": 100}
        for _ in range(100):
            if ddc.values["A"] == 45:
                break
            time.sleep(0.01)
        assert ddc.values["A"] == 45
        assert display.main([*control, "status"]) == 0
        assert capsys.readouterr().out == (
            "night light off (manual 4000 K), phase day; "
            "brightness DP-1 45%, HDMI-A-1 75%; contrast DP-1 75%, HDMI-A-1 80%\n"
        )

        lights.apply("bedtime")
        assert display.main([*control, "brightness", "DP-1", "45"]) == 2
        captured = capsys.readouterr()
        assert json.loads(captured.out)["brightness"]["DP-1"]["limit"] == 18
        assert "can only go down" in captured.err

        assert display.main([*control, "brightness", "DP-3", "10"]) == 3
        assert "no DDC monitor" in capsys.readouterr().err
        for bad in ("101", "-5", "4.5", "x", ""):
            assert display.main([*control, "brightness", "DP-1", bad]) == 3
            assert "whole percent" in capsys.readouterr().err
        monkeypatch.setattr(display, "LOCK_WAIT", 0.01)
        with lights.lock:
            assert display.main([*control, "brightness", "DP-1", "10"]) == 3
        assert "busy" in capsys.readouterr().err
    finally:
        stopping.set()
        for thread in threads:
            thread.join()
        server.close()

    assert display.main([*control, "brightness", "DP-1", "10"]) == 1
    assert json.loads(capsys.readouterr().out) == display.UNAVAILABLE


def test_corrupt_state_at_night_keeps_the_dimmed_level_out_of_saved(
    tmp_path, monkeypatch, capsys
):
    monitor = display.Monitor("DEL", "One", "A")
    brightness = [40]  # Already dimmed to bedtime when the companion restarts.
    writes, compositor = [], []

    def command(tool, *args, timeout=None):
        if "detect" in args:
            return ""  # No bus found: select by identity.
        if tool == "hyprctl":
            compositor.append(args[1:])
            return "ok"
        if args[-2:] == ("getvcp", "10"):
            return f"VCP 10 C {brightness[0]} 100"
        brightness[0] = int(args[-1])
        writes.append(brightness[0])
        return ""

    monkeypatch.setattr(display, "command", command)
    state = tmp_path / "brightness.json"
    state.write_text("{corrupt")
    levels = {"wind_down": 80, "bedtime": 40}
    clock = [0.0]
    lights = display.DisplayController(
        (monitor,), levels, state, clock=lambda: clock[0]
    )
    lights.apply("bedtime")
    clock[0] += lights.ddc_interval
    lights.apply("bedtime")
    # The monitor is left alone and gamma dims instead.
    assert writes == [] and not state.exists()
    assert compositor[-2] == ("gamma", "40")

    # Daytime clears the loss; the next night saves a real daytime level.
    lights.apply("day")
    brightness[0] = 90
    lights.apply("wind_down")
    assert writes == [72]
    assert lights.brightness.saved == {monitor.key: 90}
    lights.apply("day")
    assert brightness[0] == 90
    assert "invalid saved brightness" in capsys.readouterr().err


def test_bus_is_found_once_then_used(ddc):
    monitor = SCREENS[0]
    for _ in range(3):
        assert monitor.brightness() == (50, 100)
    assert ddc.detects == 1
    for args in ddc.argv:
        assert args[:5] == ("--noconfig", "--brief", "--bus", "4", "--skip-ddc-checks")
        assert "--sn" not in args


def test_changed_edid_or_adapter_finds_the_bus_again(ddc):
    monitor = SCREENS[0]
    monitor.brightness()
    # The cables are swapped: A is now on bus 5 behind the HDMI connector.
    ddc.buses = {"4": "B", "5": "A"}
    ddc.connectors = {"A": "card0-HDMI-A-1", "B": "card0-DP-1"}
    ddc.wire()
    assert monitor.brightness() == (50, 100)
    assert ddc.detects == 2
    assert ddc.argv[-1][3] == "5"
    monitor.brightness()
    assert ddc.detects == 2
    # Renumbered buses: another adapter now has bus 5.
    (ddc.sysfs / "bus/i2c/devices/i2c-5/name").write_text("adapter 9\n")
    monitor.brightness()
    assert ddc.detects == 3


def test_renumbered_buses_with_the_same_name_find_the_bus_again(ddc):
    monitor = SCREENS[0]
    monitor.brightness()
    # A dock is replugged and its MST buses come back the other way round:
    # same connectors, same EDIDs, same adapter names.
    ddc.buses = {"4": "B", "5": "A"}
    ddc.wire()
    assert monitor.brightness() == (50, 100)
    assert ddc.detects == 2
    assert ddc.argv[-1][3] == "5"


def test_failed_bus_call_finds_the_bus_again(ddc):
    monitor = SCREENS[0]
    monitor.brightness()
    ddc.unavailable.add("A")
    with pytest.raises(OSError):
        monitor.brightness()
    assert monitor.route is None
    ddc.unavailable.clear()
    assert monitor.brightness() == (50, 100)
    assert ddc.detects == 2


def test_monitor_missing_from_detect_is_selected_by_identity(ddc, monkeypatch):
    clock = [1000.0]
    monkeypatch.setattr(display, "monotonic", lambda: clock[0])
    monitor = display.Monitor("DEL", "Renamed", "A")
    assert monitor.brightness() == (50, 100)
    assert ddc.detects == 1
    assert monitor.route is None
    args = ddc.argv[-1]
    assert args[2:8] == ("--mfg", "DEL", "--model", "Renamed", "--sn", "A")
    assert "--bus" not in args
    # Detect runs again only after the retry interval.
    clock[0] += display.DETECT_RETRY_SECONDS - 1
    monitor.brightness()
    assert ddc.detects == 1
    clock[0] += 1
    monitor.brightness()
    assert ddc.detects == 2


def test_invalid_and_duplicate_displays_give_no_bus(ddc):
    # The invalid display also reports DEL:One:A; only the valid one counts.
    assert display.find_route("DEL:One:A").bus == "4"
    ddc.identities["B"] = "DEL:One:A"
    assert display.find_route("DEL:One:A") is None
    assert display.find_route("DEL:Nothing:X") is None


def test_only_shell_writes_skip_verification(tmp_path, ddc):
    lights = screens(tmp_path)
    lights.apply("wind_down")
    writes = [args for args in ddc.argv if "setvcp" in args]
    assert writes and all("--verify" in args for args in writes)
    ddc.argv.clear()
    assert lights.set_brightness("DP-1", 30)["ok"]
    write_all(lights)
    assert [args[-4:] for args in ddc.argv] == [("--noverify", "setvcp", "10", "30")]
    ddc.argv.clear()
    lights.apply("day")
    assert [args[-4:] for args in ddc.argv if "setvcp" in args] == [
        ("--verify", "setvcp", "10", "50"),
        ("--verify", "setvcp", "10", "150"),
    ]


def test_shell_write_replacing_a_saved_level_is_verified(tmp_path, ddc):
    lights = screens(tmp_path)
    lights.apply("wind_down")
    # The morning restore fails, so A's daytime level stays saved.
    ddc.unavailable.add("A")
    lights.apply("day")
    ddc.unavailable.clear()
    key = SCREENS[0].key
    assert lights.brightness.saved[key] == 50
    ddc.argv.clear()
    assert lights.set_brightness("DP-1", 70)["ok"]
    write_all(lights)
    assert ddc.argv[-1][-4:] == ("--verify", "setvcp", "10", "70")
    assert key not in lights.brightness.saved
    # Nothing saved is left to lose, so the next shell write skips it.
    assert lights.set_brightness("DP-1", 60)["ok"]
    write_all(lights)
    assert ddc.argv[-1][-4:] == ("--noverify", "setvcp", "10", "60")


def test_failed_verified_write_keeps_the_saved_level(tmp_path, ddc, monkeypatch):
    lights = screens(tmp_path)
    lights.apply("wind_down")
    ddc.unavailable.add("A")
    lights.apply("day")
    ddc.unavailable.clear()
    key = SCREENS[0].key

    # The write fails its read-back, so the saved level is kept for a retry.
    def refuse(tool, *args, timeout=None):
        if "--verify" in args:
            raise OSError("verification failed")
        return ddc(tool, *args, timeout=timeout)

    monkeypatch.setattr(display, "command", refuse)
    assert lights.set_brightness("DP-1", 70)["ok"]
    write_all(lights)
    assert lights.brightness.saved[key] == 50


def contrast_screens(tmp_path, clock=None, contrast=None):
    clock = clock or [0.0]
    return display.DisplayController(
        SCREENS,
        {"wind_down": 80, "bedtime": 40},
        tmp_path / "b.json",
        read_seconds=30,
        clock=lambda: clock[0],
        contrast_levels=contrast,
    )


def test_contrast_settings(tmp_path):
    config = tmp_path / "display.toml"
    assert display.load_settings(config)[5] is None
    config.write_text("wind_down_contrast = 60\nbedtime_contrast = 30\n")
    assert display.load_settings(config)[5] == {"wind_down": 60, "bedtime": 30}
    for text in (
        "wind_down_contrast = 60\n",
        "bedtime_contrast = 30\n",
        "wind_down_contrast = 0\nbedtime_contrast = 0\n",
        "wind_down_contrast = 101\nbedtime_contrast = 30\n",
        'wind_down_contrast = "60"\nbedtime_contrast = 30\n',
        "wind_down_contrast = 60.0\nbedtime_contrast = 30\n",
        "wind_down_contrast = true\nbedtime_contrast = 1\n",
    ):
        config.write_text(text)
        with pytest.raises(ValueError, match="_contrast"):
            display.load_settings(config)
    config.write_text("wind_down_contrast = 30\nbedtime_contrast = 31\n")
    with pytest.raises(ValueError, match="at most wind-down contrast"):
        display.load_settings(config)


def test_contrast_is_read_with_brightness(tmp_path, ddc):
    clock = [1000.0]
    lights = contrast_screens(tmp_path, clock)
    lights.apply("day")
    unread = {"supported": None, "percent": None, "limit": 100}
    assert lights.status()["contrast"] == {"DP-1": unread, "HDMI-A-1": unread}
    lights.refresh()
    assert lights.status()["contrast"] == {
        "DP-1": {"supported": True, "percent": 75, "limit": 100},
        "HDMI-A-1": {"supported": True, "percent": 80, "limit": 100},
    }
    # A change made with the monitor's buttons shows up at the next read.
    ddc.contrasts["A"] = 60
    clock[0] += 30
    lights.refresh()
    assert lights.status()["contrast"]["DP-1"]["percent"] == 60
    # The calendar leaves contrast alone when no levels are configured.
    ddc.contrast_calls.clear()
    lights.apply("bedtime")
    assert ddc.contrast_calls == []
    assert lights.status()["contrast"]["DP-1"] == {
        "supported": True,
        "percent": 60,
        "limit": 100,
    }
    lights.apply("day")
    assert ddc.contrast_calls == []
    assert not (tmp_path / "contrast.json").exists()


def test_monitor_without_contrast(tmp_path, ddc):
    clock = [1000.0]
    lights = contrast_screens(tmp_path, clock)
    ddc.no_contrast.add("B")
    lights.apply("day")
    lights.refresh()
    status = lights.status()
    assert status["contrast"]["HDMI-A-1"] == {
        "supported": False,
        "percent": None,
        "limit": None,
    }
    assert status["contrast"]["DP-1"]["supported"] is True
    # Not a DDC failure: brightness still works and nothing is reported.
    assert status["ddc_unavailable"] == []
    assert status["brightness"]["HDMI-A-1"]["percent"] == 75
    reply = lights.set_contrast("HDMI-A-1", 50)
    assert reply["error"] == "unsupported"
    # The refusal keeps the bus, so no detect runs again.
    detects = ddc.detects
    clock[0] += 30
    lights.refresh()
    assert ddc.detects == detects
    # A monitor that gains contrast (another mode, or another monitor on
    # the same output) shows it at the next read.
    ddc.no_contrast.clear()
    clock[0] += 30
    lights.refresh()
    assert lights.status()["contrast"]["HDMI-A-1"]["supported"] is True


def test_monitor_that_stops_answering(tmp_path, ddc):
    clock = [1000.0]
    lights = contrast_screens(tmp_path, clock)
    lights.apply("day")
    lights.refresh()
    # ddcutil says ERR for contrast, but brightness fails too: a DDC failure.
    ddc.unavailable.add("B")
    with pytest.raises(OSError):
        SCREENS[1].contrast()
    clock[0] += 30
    lights.refresh()
    status = lights.status()
    assert status["contrast"]["HDMI-A-1"] == {
        "supported": True,
        "percent": None,
        "limit": 100,
    }
    assert status["ddc_unavailable"] == ["Two"]


def test_contrast_set_by_shell(tmp_path, ddc):
    lights = contrast_screens(tmp_path)
    lights.apply("day")
    assert lights.set_contrast("DP-1", 30)["error"] == "contrast_unknown"
    assert lights.set_contrast("DP-2", 30)["error"] == "unknown_output"
    lights.refresh()
    for percent in (70, 66, 60):
        reply = lights.set_contrast("HDMI-A-1", percent)
        assert reply["ok"]
        assert reply["status"]["contrast"]["HDMI-A-1"]["percent"] == percent
    ddc.contrast_calls.clear()
    ddc.argv.clear()
    write_all(lights)
    # Only the latest value is written, without a read-back.
    assert ddc.contrast_calls == [("B", "setvcp")]
    assert ddc.argv[-1][-4:] == ("--noverify", "setvcp", "12", "30")
    assert ddc.contrasts["B"] == 30
    # Brightness and contrast set together are both written.
    assert lights.set_brightness("DP-1", 20)["ok"]
    assert lights.set_contrast("DP-1", 40)["ok"]
    write_all(lights)
    assert (ddc.values["A"], ddc.contrasts["A"]) == (20, 40)
    # A failed write makes the contrast unknown, without listing the monitor
    # in ddc_unavailable, which is about brightness.
    ddc.unavailable.add("A")
    assert lights.set_contrast("DP-1", 50)["ok"]
    write_all(lights)
    status = lights.status()
    assert status["contrast"]["DP-1"]["percent"] is None
    assert status["ddc_unavailable"] == []


def test_calendar_contrast(tmp_path, ddc):
    clock = [0.0]
    lights = contrast_screens(tmp_path, clock, {"wind_down": 60, "bedtime": 30})
    saved = tmp_path / "contrast.json"
    lights.apply("day")
    assert ddc.contrast_calls == []
    lights.apply("wind_down")
    # A goes to 60 of 100. B is at 40 of 50 (80%) and goes to 60% of 50.
    assert ddc.contrasts == {"A": 60, "B": 30}
    assert json.loads(saved.read_text()) == {SCREENS[0].key: 75, SCREENS[1].key: 40}
    assert lights.status()["contrast"]["DP-1"] == {
        "supported": True,
        "percent": 60,
        "limit": 60,
    }
    # A shell may go lower, never higher, and the lower value is kept.
    assert lights.set_contrast("DP-1", 61)["error"] == "above_limit"
    assert lights.set_contrast("DP-1", 50)["ok"]
    write_all(lights)
    assert ddc.contrasts["A"] == 50
    clock[0] += lights.ddc_interval
    lights.apply("wind_down")
    assert ddc.contrasts["A"] == 50
    # The monitor's buttons raised it, so the next check lowers it again.
    ddc.contrasts["B"] = 50
    clock[0] += lights.ddc_interval
    lights.apply("wind_down")
    assert ddc.contrasts["B"] == 30

    lights.apply("bedtime")
    assert ddc.contrasts == {"A": 30, "B": 15}
    ddc.argv.clear()
    lights.apply("day")
    assert ddc.contrasts == {"A": 75, "B": 40}
    assert ("--verify", "setvcp", "12", "75") in [args[-4:] for args in ddc.argv]
    assert json.loads(saved.read_text()) == {}
    assert lights.status()["contrast"]["DP-1"]["limit"] == 100


def test_calendar_never_raises_contrast(tmp_path, ddc):
    lights = contrast_screens(tmp_path, contrast={"wind_down": 60, "bedtime": 30})
    ddc.contrasts["A"] = 50
    lights.apply("wind_down")
    assert ddc.contrasts["A"] == 50
    assert lights.status()["contrast"]["DP-1"]["limit"] == 50
    lights.apply("bedtime")
    assert ddc.contrasts["A"] == 30


def test_calendar_contrast_skips_monitors_without_it(tmp_path, ddc):
    lights = contrast_screens(tmp_path, contrast={"wind_down": 60, "bedtime": 30})
    ddc.no_contrast.add("B")
    lights.apply("wind_down")
    assert ddc.contrasts == {"A": 60, "B": 40}
    assert lights.status()["contrast"]["HDMI-A-1"]["supported"] is False
    assert lights.status()["ddc_unavailable"] == []
    assert lights.status()["brightness"]["HDMI-A-1"]["percent"] == 60
    lights.apply("day")
    assert ddc.contrasts == {"A": 75, "B": 40}


def test_contrast_restore_after_a_failed_morning(tmp_path, ddc):
    lights = contrast_screens(tmp_path, contrast={"wind_down": 60, "bedtime": 30})
    lights.apply("wind_down")
    ddc.unavailable.add("A")
    lights.apply("day")
    ddc.unavailable.clear()
    key = SCREENS[0].key
    assert lights.contrast.saved[key] == 75
    # The saved level survives a restart and is restored then.
    restarted = contrast_screens(tmp_path, contrast={"wind_down": 60, "bedtime": 30})
    restarted.apply("day")
    assert ddc.contrasts["A"] == 75
    assert key not in restarted.contrast.saved
    # A value a shell sets by day replaces a restore that has not happened.
    lights.apply("wind_down")
    ddc.unavailable.add("A")
    lights.apply("day")
    ddc.unavailable.clear()
    lights.refresh()
    assert lights.set_contrast("DP-1", 90)["ok"]
    write_all(lights)
    assert ddc.contrasts["A"] == 90
    assert key not in lights.contrast.saved


def test_corrupt_saved_contrast_is_moved_aside(tmp_path, capsys):
    state = tmp_path / "contrast.json"
    state.write_text("{bad")
    levels = {"wind_down": 80, "bedtime": 40}
    lights = display.DisplayController((), levels, tmp_path / "b.json")
    assert lights.contrast.saved == {} and lights.contrast.baseline_lost
    assert (tmp_path / "contrast.json.invalid").exists()
    assert "invalid saved contrast" in capsys.readouterr().err


def test_contrast_dispatch_and_cli(tmp_path, ddc, capsys, monkeypatch):
    lights = contrast_screens(tmp_path, contrast={"wind_down": 60, "bedtime": 30})
    lights.apply("day")
    lights.refresh()
    for line in (
        b'{"command": "contrast", "output": "DP-1"}',
        b'{"command": "contrast", "output": "DP-1", "percent": 101}',
        b'{"command": "contrast", "output": "DP-1", "percent": -1}',
        b'{"command": "contrast", "output": "DP-1", "percent": 50.0}',
        b'{"command": "contrast", "output": "DP-1", "percent": true}',
        b'{"command": "contrast", "output": 1, "percent": 50}',
        b'{"command": "contrast", "output": "DP-1", "percent": 5, "x": 1}',
    ):
        assert display.dispatch(line, lights)["error"] == "unsupported_request"

    path = tmp_path / "display.sock"
    server = display.open_control(path)
    stopping = threading.Event()
    threads = [
        threading.Thread(target=display.serve, args=(server, lights, stopping.is_set))
    ] + [
        threading.Thread(target=lights.writer, args=(monitor, stopping.is_set))
        for monitor in SCREENS
    ]
    for thread in threads:
        thread.start()
    control = ["--control", str(path)]
    try:
        assert display.main([*control, "contrast", "DP-1", "45"]) == 0
        out = json.loads(capsys.readouterr().out)
        assert out["contrast"]["DP-1"] == {
            "supported": True,
            "percent": 45,
            "limit": 100,
        }
        for _ in range(100):
            if ddc.contrasts["A"] == 45:
                break
            time.sleep(0.01)
        assert ddc.contrasts["A"] == 45

        lights.apply("bedtime")
        assert display.main([*control, "contrast", "DP-1", "45"]) == 2
        captured = capsys.readouterr()
        assert json.loads(captured.out)["contrast"]["DP-1"]["limit"] == 30
        assert "can only go down" in captured.err

        lights.contrast.supported[SCREENS[1].key] = False
        assert display.main([*control, "contrast", "HDMI-A-1", "10"]) == 4
        assert "no contrast control" in capsys.readouterr().err
        assert display.main([*control, "contrast", "DP-3", "10"]) == 3
        assert "no DDC monitor" in capsys.readouterr().err
        for bad in ("101", "-5", "4.5", "x", ""):
            assert display.main([*control, "contrast", "DP-1", bad]) == 3
            assert "contrast must be a whole percent" in capsys.readouterr().err
        monkeypatch.setattr(display, "LOCK_WAIT", 0.01)
        with lights.lock:
            assert display.main([*control, "contrast", "DP-1", "10"]) == 3
        assert "busy" in capsys.readouterr().err
        lights.contrast.supported[SCREENS[1].key] = None
        assert display.main([*control, "status"]) == 0
        assert capsys.readouterr().out.endswith("; contrast DP-1 30%, HDMI-A-1 30%\n")
    finally:
        stopping.set()
        for thread in threads:
            thread.join()
        server.close()

    assert display.main([*control, "contrast", "DP-1", "10"]) == 1
    assert json.loads(capsys.readouterr().out) == display.UNAVAILABLE
    assert display.UNAVAILABLE["contrast"] == {}


def test_describe_contrast_states():
    status = dict(display.UNAVAILABLE, available=True, phase="day")
    status["contrast"] = {
        "DP-1": {"supported": True, "percent": 75, "limit": 100},
        "HDMI-A-1": {"supported": False, "percent": None, "limit": None},
        "DP-2": {"supported": None, "percent": None, "limit": 100},
    }
    assert display.describe(status).endswith(
        "; contrast DP-1 75%, HDMI-A-1 none, DP-2 unknown"
    )


def test_failed_monitor_is_not_tried_again_for_contrast(tmp_path, ddc):
    lights = contrast_screens(tmp_path, contrast={"wind_down": 60, "bedtime": 30})
    lights.apply("day")
    lights.refresh()
    # A shell write: brightness fails, so contrast is dropped, not tried.
    ddc.unavailable.add("A")
    ddc.contrast_calls.clear()
    assert lights.set_brightness("DP-1", 20)["ok"]
    assert lights.set_contrast("DP-1", 40)["ok"]
    write_all(lights)
    assert ddc.contrast_calls == []
    assert lights.status()["contrast"]["DP-1"]["percent"] is None
    # A phase change: brightness fails, so contrast waits for the next check.
    lights.apply("wind_down")
    assert ("A", "getvcp") not in ddc.contrast_calls
    assert ("B", "setvcp") in ddc.contrast_calls
    assert lights.status()["contrast"]["DP-1"]["percent"] is None
    ddc.unavailable.clear()
    lights.apply("wind_down", force_ddc=True)
    assert ddc.contrasts["A"] == 60


def test_unreadable_saved_levels_are_moved_aside(tmp_path, ddc, capsys):
    (tmp_path / "b.json").mkdir()
    (tmp_path / "contrast.json").mkdir()
    contrast = {"wind_down": 60, "bedtime": 30}
    lights = contrast_screens(tmp_path, contrast=contrast)
    assert lights.brightness.baseline_lost and lights.contrast.baseline_lost
    err = capsys.readouterr().err
    assert "saved contrast unreadable" in err
    assert "invalid saved contrast moved to" in err
    assert (tmp_path / "contrast.json.invalid").is_dir()
    assert (tmp_path / "b.json.invalid").is_dir()
    # After a day phase, the next night can save and dim again.
    lights.apply("day")
    lights.apply("wind_down")
    assert ddc.values["A"] == 40 and ddc.contrasts["A"] == 60
    assert lights.status()["ddc_unavailable"] == []
    assert json.loads((tmp_path / "contrast.json").read_text())


def test_saved_levels_that_cannot_be_moved_are_kept(tmp_path, capsys):
    (tmp_path / "contrast.json").mkdir()
    (tmp_path / "contrast.json.invalid").write_text("")  # A dir can't go here.
    levels = {"wind_down": 80, "bedtime": 40}
    lights = display.DisplayController((), levels, tmp_path / "b.json")
    assert lights.contrast.saved == {} and lights.contrast.baseline_lost
    assert "invalid saved contrast kept" in capsys.readouterr().err


def test_contrast_is_restored_when_brightness_restore_fails(tmp_path, ddc, monkeypatch):
    lights = contrast_screens(tmp_path, contrast={"wind_down": 60, "bedtime": 30})
    lights.apply("wind_down")
    assert ddc.contrasts["A"] == 60

    # The monitor answers, but its brightness write fails (for example a
    # picture mode that locks brightness).
    def refuse(tool, *args, timeout=None):
        selected = args[args.index("--bus") + 1] if "--bus" in args else None
        if "setvcp" in args and "10" in args and selected == "4":  # Monitor A.
            raise OSError("brightness locked")
        return ddc(tool, *args, timeout=timeout)

    monkeypatch.setattr(display, "command", refuse)
    lights.apply("day")
    assert ddc.contrasts["A"] == 75
    assert SCREENS[0].key not in lights.contrast.saved
    assert lights.status()["ddc_unavailable"] == ["One"]
