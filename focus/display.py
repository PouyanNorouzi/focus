"""Apply calendar-driven lighting from the unprivileged Hyprland session."""

import argparse
import json
import os
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import ipc
from .ipc import DEFAULT_SOCKET, request

POLL_SECONDS = 15
TEMPERATURES = {"wind_down": 3000, "bedtime": 2500}
FALLBACK_GAMMA = {"day": 100, "wind_down": 80, "bedtime": 40}
NIGHT_LIGHT_TEMPERATURE = 4000
# Each ddcutil call costs a few tenths of a second of CPU, so a monitor is
# checked when the phase changes and otherwise at most this often.
DDC_CHECK_MINUTES = 5
# Keep the last known phase through this many unknown polls (about a minute),
# so a focusd restart or a failed read at night does not flash daytime.
PHASE_GRACE_POLLS = 4
# Keep a control request well inside the client's 3 s timeout: wait at most
# LOCK_WAIT for the lighting lock, then at most two hyprctl calls.
HYPRCTL_TIMEOUT = 1
LOCK_WAIT = 0.5
ACTIONS = ("on", "off", "toggle")
UNAVAILABLE = {
    "available": False,
    "phase": None,
    "night_light": "off",
    "temperature": None,
    "ddc_unavailable": [],
}
# Desktop shells rely on these keys. Later keys are additions, so a client
# accepts any status that has these.
STATUS_KEYS = {"available", "phase", "night_light", "temperature"}


def effective(phase: str | None) -> str:
    """Lighting treats an unknown phase as daytime."""
    return phase if phase in TEMPERATURES else "day"


def lighting(
    phase: str | None, manual: bool, night_light: int
) -> tuple[str, int | None]:
    """Return the night light state and color temperature (None is neutral)."""
    preset = effective(phase)
    if preset != "day":
        return preset, TEMPERATURES[preset]
    return ("manual", night_light) if manual else ("off", None)


@dataclass(frozen=True)
class Monitor:
    manufacturer: str
    model: str
    serial: str

    @property
    def key(self) -> str:
        return json.dumps([self.manufacturer, self.model, self.serial])

    def ddc(self, *args: str) -> str:
        return command(
            "ddcutil",
            "--noconfig",
            "--brief",
            "--mfg",
            self.manufacturer,
            "--model",
            self.model,
            "--sn",
            self.serial,
            *args,
        )

    def brightness(self) -> int:
        output = self.ddc("getvcp", "10")
        match = re.fullmatch(r"VCP 10 C (\d+) (\d+)", output)
        if not match or not 0 <= int(match[1]) <= int(match[2]) or int(match[2]) == 0:
            raise ValueError("invalid DDC brightness response")
        return int(match[1])

    def set_brightness(self, value: int) -> None:
        self.ddc("setvcp", "10", str(value))


def command(*args: str, timeout: float = 4) -> str:
    result = subprocess.run(
        args, capture_output=True, text=True, timeout=timeout, check=True
    )
    return result.stdout.strip()


def load_settings(
    path: Path,
) -> tuple[tuple[Monitor, ...], dict[str, int], int, int]:
    try:
        with path.open("rb") as handle:
            settings = tomllib.load(handle)
    except FileNotFoundError:
        settings = {}
    levels = {
        "wind_down": settings.get("wind_down_percent", 80),
        "bedtime": settings.get("bedtime_percent", 40),
    }
    if any(
        type(value) is not int or not 1 <= value <= 100 for value in levels.values()
    ):
        raise ValueError("brightness percentages must be integers from 1 to 100")
    if levels["bedtime"] > levels["wind_down"]:
        raise ValueError("bedtime brightness must be at most wind-down brightness")
    night_light = settings.get("night_light_temperature", NIGHT_LIGHT_TEMPERATURE)
    if type(night_light) is not int or not 1000 <= night_light <= 6500:
        raise ValueError("night_light_temperature must be an integer from 1000 to 6500")
    ddc_minutes = settings.get("ddc_check_minutes", DDC_CHECK_MINUTES)
    if type(ddc_minutes) is not int or not 1 <= ddc_minutes <= 60:
        raise ValueError("ddc_check_minutes must be an integer from 1 to 60")
    monitors = []
    entries = settings.get("monitors", [])
    if not isinstance(entries, list):
        raise TypeError("monitors must be an array of tables")
    for entry in entries:
        fields = ("manufacturer", "model", "serial")
        if not isinstance(entry, dict) or any(
            not isinstance(entry.get(field), str)
            or not entry[field].strip()
            or not entry[field].isprintable()
            for field in fields
        ):
            raise ValueError("each monitor needs a manufacturer, model and serial")
        monitors.append(Monitor(*(entry[field].strip() for field in fields)))
    if len(set(monitors)) != len(monitors):
        raise ValueError("duplicate monitor identity")
    return tuple(monitors), levels, night_light, ddc_minutes


def read_phase(path: Path) -> str | None:
    """Return focusd's display phase, or None when it is unknown."""
    try:
        reply = request(path, {"command": "status"})
        phase = reply.get("display_phase")
        if reply["ok"] and phase in ("day", "wind_down", "bedtime"):
            return phase
    except (OSError, ValueError, RecursionError):
        pass
    return None


def load_saved(path: Path) -> dict[str, int] | None:
    """Return saved brightness, or None if the file was corrupt.

    A corrupt file is moved aside, not fatal.
    """
    try:
        saved = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except ValueError:  # Invalid JSON or not UTF-8.
        saved = None
    if isinstance(saved, dict) and all(
        type(value) is int and value >= 0 for value in saved.values()
    ):
        return saved
    # Refusing to start would leave dimmed monitors dimmed and the control
    # socket unserved, so keep the file for inspection and start empty.
    aside = path.with_name(path.name + ".invalid")
    path.replace(aside)
    print(f"focus-display: invalid saved brightness moved to {aside}", file=sys.stderr)
    return None


class DisplayController:
    def __init__(
        self,
        monitors: tuple[Monitor, ...],
        levels: dict[str, int],
        state_path: Path,
        night_light: int = NIGHT_LIGHT_TEMPERATURE,
        ddc_minutes: int = DDC_CHECK_MINUTES,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.monitors = monitors
        self.levels = levels
        self.state_path = state_path
        self.night_light_temperature = night_light
        # Manual night light lives in memory only and never survives a restart.
        self.phase: str | None = None
        self.unknown_polls = 0
        self.manual = False
        self.hardware = False
        # Serializes phase, manual and Hyprsunset writes between the poll loop
        # and the control socket thread. DDC calls run outside it.
        self.lock = threading.Lock()
        saved = load_saved(state_path)
        self.saved = saved or {}
        # A corrupt state file may have held the daytime brightness of
        # monitors that are dimmed now. Until the next day phase, a monitor
        # with nothing saved is left alone instead of taking its current,
        # possibly dimmed, level as its daytime brightness.
        self.baseline_lost = saved is None
        self.failures: set[str] = set()
        # Per monitor: when DDC may next be used, and whether the last attempt
        # dimmed it in hardware. Only the poll thread uses these.
        self.ddc_interval = ddc_minutes * 60
        self.clock = clock
        self.next_ddc: dict[str, float] = {}
        self.dimmed: dict[str, bool] = {}

    def save(self, values: dict[str, int]) -> None:
        self.state_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", dir=self.state_path.parent, delete=False
        ) as handle:
            temporary = Path(handle.name)
            try:
                json.dump(values, handle)
                handle.flush()
                os.fsync(handle.fileno())
                temporary.replace(self.state_path)
            finally:
                temporary.unlink(missing_ok=True)
        self.saved = values

    def reconcile_monitor(self, monitor: Monitor, phase: str) -> bool:
        key = monitor.key
        if phase == "day":
            if key in self.saved:
                monitor.set_brightness(self.saved[key])
                self.save(
                    {name: value for name, value in self.saved.items() if name != key}
                )
            return False

        if key not in self.saved and self.baseline_lost:
            return False
        current = monitor.brightness()
        if key not in self.saved:
            self.save(self.saved | {key: current})
        baseline = self.saved[key]
        # Keep nonzero brightness nonzero, even at the lowest hardware setting.
        target = max(int(baseline > 0), round(baseline * self.levels[phase] / 100))
        if target != current:
            monitor.set_brightness(target)
        return True

    def report(self, key: str, message: str) -> None:
        if key not in self.failures:
            print(f"focus-display: {message}", file=sys.stderr)
            self.failures.add(key)

    def apply(self, phase: str | None, force_ddc: bool = False) -> None:
        if phase is not None:
            self.unknown_polls = 0
        elif self.phase is not None and self.unknown_polls < PHASE_GRACE_POLLS:
            self.unknown_polls += 1
            phase = self.phase
        # A phase change uses DDC at once. Otherwise each monitor is checked
        # at most every ddc_interval, so brightness changed with the monitor's
        # own buttons, or DDC coming back, is noticed that much later.
        force_ddc |= effective(phase) != effective(self.phase)
        now = self.clock()
        for monitor in self.monitors:
            key = monitor.key
            if not force_ddc and now < self.next_ddc.get(key, now):
                continue
            self.next_ddc[key] = now + self.ddc_interval
            try:
                self.dimmed[key] = self.reconcile_monitor(monitor, effective(phase))
            except (OSError, ValueError, subprocess.SubprocessError):
                self.dimmed[key] = False
                self.report(key, f"brightness control unavailable for {monitor.model}")
            else:
                self.failures.discard(key)
        if effective(phase) == "day":
            self.baseline_lost = False
        hardware = any(self.dimmed.get(monitor.key) for monitor in self.monitors)
        with self.lock:
            # Any change of lighting phase ends manual night light, so the day
            # after a wake event starts neutral. An unknown phase counts as day.
            if effective(phase) != effective(self.phase):
                self.manual = False
            self.phase = phase
            self.hardware = hardware
            self.apply_color()

    def apply_color(self, manual: bool | None = None) -> bool:
        """Write Hyprsunset settings. Call with the lock held."""
        if manual is None:
            manual = self.manual
        _, temperature = lighting(self.phase, manual, self.night_light_temperature)
        color = (
            ("identity",) if temperature is None else ("temperature", str(temperature))
        )
        gamma = 100 if self.hardware else FALLBACK_GAMMA[effective(self.phase)]
        try:
            # Gamma first: a manual change never changes gamma, so if either
            # call fails the screen keeps its previous color temperature.
            for args in (("gamma", str(gamma)), color):
                reply = command("hyprctl", "hyprsunset", *args, timeout=HYPRCTL_TIMEOUT)
                if reply != "ok":
                    raise ValueError("hyprsunset rejected display settings")
        except (OSError, ValueError, subprocess.SubprocessError):
            self.report("hyprsunset", "Hyprsunset control unavailable")
            return False
        self.failures.discard("hyprsunset")
        return True

    def status(self) -> dict:
        # Read without the lock so status never waits on a Hyprsunset write.
        phase, manual = self.phase, self.manual
        night_light, temperature = lighting(phase, manual, self.night_light_temperature)
        return {
            "available": "hyprsunset" not in self.failures,
            "phase": phase,
            "night_light": night_light,
            "temperature": temperature,
            # Monitors whose last DDC call failed. They keep their brightness,
            # and gamma stays neutral while any other monitor dims through DDC.
            "ddc_unavailable": [
                monitor.model
                for monitor in self.monitors
                if monitor.key in self.failures
            ],
        }

    def night_light(self, action: str) -> dict:
        """Change manual night light now. On any error nothing is changed."""
        if not self.lock.acquire(timeout=LOCK_WAIT):
            return {"ok": False, "error": "busy", "status": self.status()}
        try:
            if effective(self.phase) != "day":
                error = "calendar_preset"
            else:
                manual = not self.manual if action == "toggle" else action == "on"
                # Record the change only once Hyprsunset has accepted it, so
                # status never shows a state that was not applied.
                if self.apply_color(manual):
                    self.manual = manual
                    return {"ok": True, "status": self.status()}
                error = "hyprsunset_unavailable"
            return {"ok": False, "error": error, "status": self.status()}
        finally:
            self.lock.release()


# User-level control socket. It accepts only status and night_light requests
# from the same user and never touches focusd or its root socket.


def default_control() -> Path | None:
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    return Path(runtime) / "focus/display.sock" if runtime else None


def open_control(path: Path) -> socket.socket:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.exists() or path.is_symlink():
        if not stat.S_ISSOCK(path.lstat().st_mode):
            raise OSError(f"{path} exists and is not a socket")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as probe:
            try:
                probe.connect(str(path))
            except ConnectionRefusedError:
                path.unlink()
            else:
                raise OSError("another focus-display is already running")
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(str(path))
        path.chmod(0o600)
        server.listen(4)
        server.settimeout(1)
    except OSError:
        server.close()
        raise
    return server


def dispatch(line: bytes, controller: DisplayController) -> dict:
    try:
        payload = json.loads(line) if len(line) <= ipc.REQUEST_LIMIT else None
    except (ValueError, RecursionError):
        payload = None
    if payload == {"command": "status"}:
        return {"ok": True, "status": controller.status()}
    if (
        isinstance(payload, dict)
        and payload.keys() == {"command", "action"}
        and payload["command"] == "night_light"
        and payload["action"] in ACTIONS
    ):
        return controller.night_light(payload["action"])
    return {"ok": False, "error": "unsupported_request"}


def handle(conn: socket.socket, controller: DisplayController) -> None:
    conn.settimeout(ipc.SERVER_TIMEOUT)
    try:
        if ipc.peer_uid(conn) != os.getuid():
            return
        with conn.makefile("rb") as stream:
            line = stream.readline(ipc.REQUEST_LIMIT + 1)
        conn.sendall(ipc.encode(dispatch(line, controller)))
    except OSError:
        pass


def serve(
    server: socket.socket,
    controller: DisplayController,
    stopping: Callable[[], bool],
) -> None:
    """Answer control requests on their own thread until stopping."""
    while not stopping():
        try:
            conn, _ = server.accept()
        except TimeoutError:
            continue
        except OSError as exc:
            # Never let a socket error end the companion and reset lighting.
            controller.report("control", f"control socket error: {exc}")
            time.sleep(1)
            continue
        controller.failures.discard("control")
        with conn:
            handle(conn, controller)


def ask(path: Path | None, payload: dict) -> dict | None:
    """Return the companion's reply, or None if it is unreachable."""
    if path is None:
        return None
    try:
        reply = request(path, payload)
    except (OSError, ValueError, RecursionError):
        return None
    status = reply.get("status")
    if not isinstance(status, dict) or not STATUS_KEYS <= status.keys():
        return None
    return reply


def describe(status: dict) -> str:
    line = f"night light {status['night_light']}"
    if status["temperature"] is not None:
        line += f" at {status['temperature']} K"
    line += f", phase {status['phase'] or 'unknown'}"
    if not status["available"]:
        line += " (unavailable)"
    if status.get("ddc_unavailable"):
        line += "; no DDC brightness for " + ", ".join(
            map(str, status["ddc_unavailable"])
        )
    return line


def show_status(path: Path | None, as_json: bool) -> int:
    reply = ask(path, {"command": "status"})
    status = reply["status"] if reply else UNAVAILABLE
    print(json.dumps(status) if as_json else describe(status))
    return 0


REFUSALS = {
    "calendar_preset": "calendar lighting is active; night light follows it",
    "hyprsunset_unavailable": "Hyprsunset is unavailable; night light unchanged",
    "busy": "companion is busy; night light unchanged",
}


def set_night_light(path: Path | None, action: str) -> int:
    """Exit 0 on success, 1 if unreachable, 2 during a preset, 3 if unchanged."""
    reply = ask(path, {"command": "night_light", "action": action})
    if reply is None:
        print(json.dumps(UNAVAILABLE))
        print("focus-display: companion unavailable", file=sys.stderr)
        return 1
    print(json.dumps(reply["status"]))
    if reply["ok"]:
        return 0
    error = reply.get("error")
    message = REFUSALS.get(error, "request refused; night light unchanged")
    print(f"focus-display: {message}", file=sys.stderr)
    return 2 if error == "calendar_preset" else 3


def run(args: argparse.Namespace) -> int:
    try:
        monitors, levels, night_light, ddc_minutes = load_settings(args.config)
        controller = DisplayController(
            monitors, levels, args.state, night_light, ddc_minutes
        )
        if args.control is None:
            raise ValueError("XDG_RUNTIME_DIR is not set; pass --control")
        server = open_control(args.control)
    except (OSError, ValueError, TypeError) as exc:
        print(f"focus-display: {exc}", file=sys.stderr)
        return 1

    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    worker = threading.Thread(
        target=serve, args=(server, controller, lambda: stopping), daemon=True
    )
    worker.start()
    try:
        while not stopping:
            controller.apply(read_phase(args.socket))
            for _ in range(POLL_SECONDS):
                if stopping:
                    break
                time.sleep(1)
    finally:
        stopping = True
        # Remove the path while this socket still answers, so a companion
        # starting now cannot have its new socket deleted by this one.
        args.control.unlink(missing_ok=True)
        worker.join()
        server.close()
        controller.manual = False
        controller.apply("day", force_ddc=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, default=DEFAULT_SOCKET)
    config_home = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    parser.add_argument(
        "--config", type=Path, default=config_home / "focus/display.toml"
    )
    parser.add_argument(
        "--state", type=Path, default=state_home / "focus/brightness.json"
    )
    parser.add_argument("--control", type=Path, default=default_control())
    commands = parser.add_subparsers(dest="action")
    status = commands.add_parser("status", help="show the night light state")
    status.add_argument("--json", action="store_true")
    night_light = commands.add_parser("night-light", help="change manual night light")
    night_light.add_argument("mode", choices=ACTIONS)
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        parser.error("run within the unprivileged Hyprland session")
    if args.action == "status":
        return show_status(args.control, args.json)
    if args.action == "night-light":
        return set_night_light(args.control, args.mode)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
