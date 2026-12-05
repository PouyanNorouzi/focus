"""Apply calendar-driven lighting from the unprivileged Hyprland session."""

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

from .ipc import DEFAULT_SOCKET, request

POLL_SECONDS = 15
TEMPERATURES = {"wind_down": 3000, "bedtime": 2500}
FALLBACK_GAMMA = {"day": 100, "wind_down": 80, "bedtime": 40}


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


def command(*args: str) -> str:
    result = subprocess.run(args, capture_output=True, text=True, timeout=4, check=True)
    return result.stdout.strip()


def load_settings(path: Path) -> tuple[tuple[Monitor, ...], dict[str, int]]:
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
    return tuple(monitors), levels


def read_phase(socket: Path) -> str:
    try:
        reply = request(socket, {"command": "status"})
        phase = reply.get("display_phase")
        if reply["ok"] and phase in ("wind_down", "bedtime"):
            return phase
    except (OSError, ValueError, RecursionError):
        pass
    return "day"


class DisplayController:
    def __init__(
        self, monitors: tuple[Monitor, ...], levels: dict[str, int], state_path: Path
    ):
        self.monitors = monitors
        self.levels = levels
        self.state_path = state_path
        try:
            self.saved = json.loads(state_path.read_text())
        except FileNotFoundError:
            self.saved = {}
        if not isinstance(self.saved, dict) or any(
            type(value) is not int or value < 0 for value in self.saved.values()
        ):
            raise ValueError("invalid saved brightness")
        self.failures: set[str] = set()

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

    def apply(self, phase: str) -> None:
        hardware = False
        for monitor in self.monitors:
            try:
                hardware |= self.reconcile_monitor(monitor, phase)
            except (OSError, ValueError, subprocess.SubprocessError):
                self.report(
                    monitor.key, f"brightness control unavailable for {monitor.model}"
                )
            else:
                self.failures.discard(monitor.key)

        color = (
            ("identity",)
            if phase == "day"
            else ("temperature", str(TEMPERATURES[phase]))
        )
        gamma = 100 if hardware else FALLBACK_GAMMA[phase]
        try:
            for args in (color, ("gamma", str(gamma))):
                if command("hyprctl", "hyprsunset", *args) != "ok":
                    raise ValueError("hyprsunset rejected display settings")
        except (OSError, ValueError, subprocess.SubprocessError):
            self.report("hyprsunset", "Hyprsunset control unavailable")
        else:
            self.failures.discard("hyprsunset")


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
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        parser.error("run within the unprivileged Hyprland session")
    try:
        monitors, levels = load_settings(args.config)
        controller = DisplayController(monitors, levels, args.state)
    except (OSError, ValueError, TypeError) as exc:
        print(f"focus-display: {exc}", file=sys.stderr)
        return 1

    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        while not stopping:
            controller.apply(read_phase(args.socket))
            for _ in range(POLL_SECONDS):
                if stopping:
                    break
                time.sleep(1)
    finally:
        controller.apply("day")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
