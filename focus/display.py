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
from dataclasses import dataclass, field
from pathlib import Path
from time import monotonic

from . import ipc
from .ipc import DEFAULT_SOCKET, request

POLL_SECONDS = 15
TEMPERATURES = {"wind_down": 3000, "bedtime": 2500}
FALLBACK_GAMMA = {"day": 100, "wind_down": 80, "bedtime": 40}
NIGHT_LIGHT_TEMPERATURE = 4000
# The manual night light warmth a shell may choose, in kelvin: from barely
# warm to as warm as bedtime.
NIGHT_LIGHT_MIN = 2500
NIGHT_LIGHT_MAX = 6000
SYSFS = Path("/sys")
# After detect finds no bus for a monitor, it is selected by identity for this
# long before detect runs again, so an asleep monitor doesn't cost two calls.
DETECT_RETRY_SECONDS = 300
# Each ddcutil call costs about a tenth of a second of CPU (a few tenths when
# the bus must be found again), so a monitor is checked when the phase changes
# and otherwise at most this often.
DDC_CHECK_MINUTES = 5
# Monitors with an output name are also read this often, so shells see
# changes made with the monitor's own buttons. Reads never correct anything.
BRIGHTNESS_READ_SECONDS = 30
# Keep the last known phase through this many unknown polls (about a minute),
# so a focusd restart or a failed read at night does not flash daytime.
PHASE_GRACE_POLLS = 4
# Keep a control request well inside the client's 3 s timeout: wait at most
# LOCK_WAIT for the lighting lock, then at most two hyprctl calls.
HYPRCTL_TIMEOUT = 1
LOCK_WAIT = 0.5
ACTIONS = ("on", "off", "toggle")
# VCP feature codes: luminance (brightness) and contrast.
BRIGHTNESS = "10"
CONTRAST = "12"
DDC_ERRORS = (OSError, ValueError, subprocess.SubprocessError)
UNAVAILABLE = {
    "available": False,
    "phase": None,
    "night_light": "off",
    "temperature": None,
    "ddc_unavailable": [],
    "brightness": {},
    "night_light_temperature": None,
    "night_light_range": None,
    "contrast": {},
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


@dataclass
class Route:
    """Where a monitor was found: its I2C bus, and what sysfs showed then."""

    bus: str
    adapter: tuple[str, bytes]
    edid_path: Path
    edid: bytes

    def current(self) -> bool:
        """True while the bus has the same adapter and the connector the same EDID.

        A cable swap or unplug changes the EDID, and renumbered buses change
        the adapter, so the bus is never used for another monitor.
        """
        try:
            return (
                adapter(self.bus) == self.adapter
                and self.edid_path.read_bytes() == self.edid
            )
        except OSError:
            return False


def adapter(bus: str) -> tuple[str, bytes]:
    """Return where an I2C bus sits in the device tree, and its name.

    Names can repeat (every DP MST port is "DPMST"), but an MST bus sits
    under its connector, so the path tells them apart.
    """
    device = SYSFS / f"bus/i2c/devices/i2c-{bus}"
    return os.path.realpath(device, strict=True), (device / "name").read_bytes()


def find_route(identity: str) -> Route | None:
    """Find a monitor's bus with one ddcutil detect, or None if not found.

    identity is "MFG:MODEL:SERIAL", as detect prints it on the Monitor line.
    """
    try:
        output = command("ddcutil", "--noconfig", "detect", "--brief")
    except (OSError, subprocess.SubprocessError):
        return None
    found = []
    for block in re.split(r"\n\s*\n", output):
        if not block.startswith("Display "):
            continue  # Invalid displays and other notes.
        fields = dict(
            line.strip().split(":", 1) for line in block.splitlines() if ":" in line
        )
        if fields.get("Monitor", "").strip() == identity:
            found.append(fields)
    if len(found) != 1:
        return None
    bus = re.fullmatch(r"/dev/i2c-(\d+)", found[0].get("I2C bus", "").strip())
    connector = found[0].get("DRM connector", "").strip()
    if not bus or not re.fullmatch(r"[\w-]+", connector):
        return None
    edid_path = SYSFS / f"class/drm/{connector}/edid"
    try:
        found_adapter, edid = adapter(bus[1]), edid_path.read_bytes()
    except OSError:
        return None
    return Route(bus[1], found_adapter, edid_path, edid) if edid else None


@dataclass
class Monitor:
    manufacturer: str
    model: str
    serial: str
    # Hyprland output name, such as DP-1. Only monitors with one are shown to
    # and set by desktop shells.
    output: str | None = None
    # The bus found for this monitor, and when detect may run again after it
    # found none. Only a thread holding the monitor's DDC lock uses these.
    route: Route | None = field(default=None, compare=False, repr=False)
    detect_after: float = field(default=0.0, compare=False, repr=False)

    @property
    def key(self) -> str:
        return json.dumps([self.manufacturer, self.model, self.serial])

    def ddc(self, *args: str, keep_route_on_err: bool = False) -> str:
        """Run ddcutil for this monitor and return its output.

        With keep_route_on_err, a reply of only "VCP xx ERR" keeps the bus:
        the monitor's bus answered, it only refused that feature.
        """
        if self.route is not None and not self.route.current():
            self.route = None
        if self.route is None and monotonic() >= self.detect_after:
            self.route = find_route(f"{self.manufacturer}:{self.model}:{self.serial}")
            if self.route is None:
                self.detect_after = monotonic() + DETECT_RETRY_SECONDS
        if self.route is None:
            # Not found by detect: select by identity, which probes every bus.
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
        try:
            # Selecting by bus and skipping the start-up checks makes a call
            # about four times faster than selecting by identity.
            return command(
                "ddcutil",
                "--noconfig",
                "--brief",
                "--bus",
                self.route.bus,
                "--skip-ddc-checks",
                *args,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            if not (keep_route_on_err and refused(exc)):
                self.route = None  # Detect again on the next call.
            raise

    def read(self, code: str, keep_route_on_err: bool = False) -> tuple[int, int]:
        """Return the current and maximum raw value of a continuous VCP feature."""
        output = self.ddc("getvcp", code, keep_route_on_err=keep_route_on_err)
        match = re.fullmatch(rf"VCP {code} C (\d+) (\d+)", output)
        if not match or not 0 <= int(match[1]) <= int(match[2]) or int(match[2]) == 0:
            raise ValueError(f"invalid DDC response for VCP {code}")
        return int(match[1]), int(match[2])

    def write(self, code: str, value: int, verify: bool = True) -> None:
        """Set a raw VCP value. With verify, ddcutil reads it back.

        Pass the flag either way: ddcutil 3.0.3 stopped verifying by default.
        """
        self.ddc("--verify" if verify else "--noverify", "setvcp", code, str(value))

    def brightness(self) -> tuple[int, int]:
        """Return the current and maximum raw DDC brightness."""
        return self.read(BRIGHTNESS)

    def contrast(self) -> tuple[int, int] | None:
        """Return the current and maximum raw contrast, or None if it has none.

        ddcutil prints "VCP 12 ERR" both for a feature the monitor lacks and
        for a failed call, so a brightness read tells them apart: if the
        monitor still answers that, it has no contrast control.
        """
        try:
            return self.read(CONTRAST, keep_route_on_err=True)
        except subprocess.CalledProcessError as exc:
            if not refused(exc):
                raise
        self.brightness()  # Raises if the monitor stopped answering.
        return None


def refused(exc: BaseException) -> bool:
    """True if ddcutil reached the monitor and it refused the feature."""
    return isinstance(exc, subprocess.CalledProcessError) and bool(
        re.fullmatch(r"VCP [0-9A-F]{2} ERR", (exc.stdout or "").strip())
    )


def command(*args: str, timeout: float = 4) -> str:
    result = subprocess.run(
        args, capture_output=True, text=True, timeout=timeout, check=True
    )
    return result.stdout.strip()


def load_settings(
    path: Path,
) -> tuple[tuple[Monitor, ...], dict[str, int], int, int, int, dict[str, int] | None]:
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
    # Exact contrast percents for the night phases. Without them the calendar
    # leaves contrast alone.
    contrast = {
        phase: settings.get(f"{phase}_contrast") for phase in ("wind_down", "bedtime")
    }
    if all(value is None for value in contrast.values()):
        contrast = None
    elif any(
        type(value) is not int or not 1 <= value <= 100 for value in contrast.values()
    ):
        raise ValueError(
            "wind_down_contrast and bedtime_contrast must both be integers "
            "from 1 to 100"
        )
    elif contrast["bedtime"] > contrast["wind_down"]:
        raise ValueError("bedtime contrast must be at most wind-down contrast")
    night_light = settings.get("night_light_temperature", NIGHT_LIGHT_TEMPERATURE)
    if type(night_light) is not int or not 1000 <= night_light <= 6500:
        raise ValueError("night_light_temperature must be an integer from 1000 to 6500")
    # Values from before shells could choose the warmth are still accepted,
    # but kept within the range a shell can choose from.
    chosen = min(max(night_light, NIGHT_LIGHT_MIN), NIGHT_LIGHT_MAX)
    if chosen != night_light:
        print(
            f"focus-display: night_light_temperature {night_light} is outside "
            f"{NIGHT_LIGHT_MIN} to {NIGHT_LIGHT_MAX}; using {chosen}",
            file=sys.stderr,
        )
        night_light = chosen
    ddc_minutes = settings.get("ddc_check_minutes", DDC_CHECK_MINUTES)
    if type(ddc_minutes) is not int or not 1 <= ddc_minutes <= 60:
        raise ValueError("ddc_check_minutes must be an integer from 1 to 60")
    read_seconds = settings.get("brightness_read_seconds", BRIGHTNESS_READ_SECONDS)
    if type(read_seconds) is not int or not 5 <= read_seconds <= 300:
        raise ValueError("brightness_read_seconds must be an integer from 5 to 300")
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
        output = entry.get("output")
        if output is not None and (
            not isinstance(output, str)
            or not output.strip()
            or not output.isprintable()
        ):
            raise ValueError("a monitor output must be a name such as DP-1")
        monitors.append(
            Monitor(
                *(entry[field].strip() for field in fields),
                output.strip() if output else None,
            )
        )
    if len({monitor.key for monitor in monitors}) != len(monitors):
        raise ValueError("duplicate monitor identity")
    outputs = [monitor.output for monitor in monitors if monitor.output]
    if len(set(outputs)) != len(outputs):
        raise ValueError("duplicate monitor output")
    return tuple(monitors), levels, night_light, ddc_minutes, read_seconds, contrast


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


def load_saved(path: Path, name: str = "brightness") -> dict[str, int] | None:
    """Return saved brightness or contrast, or None if the file was corrupt.

    A corrupt or unreadable file is moved aside, not fatal, so later saves
    can write a new one.
    """
    try:
        saved = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    except OSError as exc:  # Wrong owner or mode, a directory, and so on.
        print(f"focus-display: saved {name} unreadable: {exc}", file=sys.stderr)
        saved = None
    except ValueError:  # Invalid JSON or not UTF-8.
        saved = None
    if isinstance(saved, dict) and all(
        type(value) is int and value >= 0 for value in saved.values()
    ):
        return saved
    # Refusing to start would leave dimmed monitors dimmed and the control
    # socket unserved, so keep the file for inspection and start empty.
    aside = path.with_name(path.name + ".invalid")
    try:
        path.replace(aside)
    except OSError as exc:
        print(f"focus-display: invalid saved {name} kept: {exc}", file=sys.stderr)
    else:
        print(f"focus-display: invalid saved {name} moved to {aside}", file=sys.stderr)
    return None


def load_night_light(path: Path, default: int) -> int:
    """Return the saved manual night light warmth, or default if none.

    A corrupt or out-of-range file is moved aside, and a file that can't be
    read is ignored: the saved value is only a preference, so it must never
    stop the companion and its bedtime lighting.
    """
    try:
        saved = json.loads(path.read_text())
    except FileNotFoundError:
        return default
    except OSError as exc:
        print(f"focus-display: saved night light ignored: {exc}", file=sys.stderr)
        return default
    except (ValueError, RecursionError):  # Invalid JSON, nesting or not UTF-8.
        saved = None
    if isinstance(saved, dict) and saved.keys() == {"temperature"}:
        value = saved["temperature"]
        if type(value) is int and NIGHT_LIGHT_MIN <= value <= NIGHT_LIGHT_MAX:
            return value
    aside = path.with_name(path.name + ".invalid")
    try:
        path.replace(aside)
    except OSError as exc:
        print(f"focus-display: invalid saved night light kept: {exc}", file=sys.stderr)
    else:
        print(
            f"focus-display: invalid saved night light moved to {aside}",
            file=sys.stderr,
        )
    return default


def write_json(path: Path, value: dict) -> None:
    """Replace path with value atomically."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle)
            handle.flush()
            os.fsync(handle.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


class Feature:
    """What the companion tracks for one DDC setting: brightness or contrast."""

    def __init__(self, code: str, name: str, path: Path, levels: dict[str, int] | None):
        self.code = code
        self.name = name
        # Brightness levels are percents of each monitor's daytime level;
        # contrast levels are exact percents. None: the calendar leaves it alone.
        self.levels = levels
        self.path = path
        saved = load_saved(path, name)
        # Each monitor's level from before wind-down, until it is restored.
        self.saved = saved or {}
        # A corrupt state file may have held the daytime level of monitors
        # that are dimmed now. Until the next day phase, a monitor with
        # nothing saved is left alone instead of taking its current, possibly
        # dimmed, level as its daytime level.
        self.baseline_lost = saved is None
        # Last known raw level (None when unknown) and the monitor's maximum,
        # from the latest DDC read or write.
        self.current: dict[str, int | None] = {}
        self.maximum: dict[str, int] = {}
        # A shell's lower setting during wind-down or bedtime, in memory
        # only. It ends at the next change of lighting phase.
        self.night_targets: dict[str, int] = {}
        # The latest accepted shell value not yet written. Writers take it.
        self.pending: dict[str, int] = {}
        # Contrast only: whether each monitor has it (missing: not known yet).
        self.supported: dict[str, bool] = {}

    def failure(self, key: str) -> str:
        """The failures entry for this setting on a monitor.

        Brightness uses the monitor key, which status lists in ddc_unavailable.
        """
        return key if self.code == BRIGHTNESS else f"{self.name} {key}"


class DisplayController:
    def __init__(
        self,
        monitors: tuple[Monitor, ...],
        levels: dict[str, int],
        state_path: Path,
        night_light: int = NIGHT_LIGHT_TEMPERATURE,
        ddc_minutes: int = DDC_CHECK_MINUTES,
        read_seconds: int = BRIGHTNESS_READ_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        contrast_levels: dict[str, int] | None = None,
    ):
        self.monitors = monitors
        self.levels = levels
        self.state_path = state_path
        # The manual warmth a shell chose survives restarts; until a shell
        # chooses one, the configured temperature is used.
        self.night_light_path = state_path.with_name("night-light.json")
        self.night_light_temperature = load_night_light(
            self.night_light_path, night_light
        )
        # Whether manual night light is on lives in memory only and never
        # survives a restart.
        self.phase: str | None = None
        self.unknown_polls = 0
        self.manual = False
        self.hardware = False
        # Serializes phase, manual and Hyprsunset writes between the poll loop
        # and the control socket thread. DDC calls run outside it.
        self.lock = threading.Lock()
        self.brightness = Feature(BRIGHTNESS, "brightness", state_path, levels)
        self.contrast = Feature(
            CONTRAST, "contrast", state_path.with_name("contrast.json"), contrast_levels
        )
        self.features = (self.brightness, self.contrast)
        self.failures: set[str] = set()
        # Per monitor: when DDC may next be used, and whether the last attempt
        # dimmed it in hardware. Only the poll thread uses these.
        self.ddc_interval = ddc_minutes * 60
        self.clock = clock
        self.next_ddc: dict[str, float] = {}
        self.dimmed: dict[str, bool] = {}
        # Shell brightness and contrast, per monitor key. Each monitor's DDC
        # calls hold its own lock, so the poll thread and its writer never
        # overlap.
        self.outputs = {m.output: m for m in monitors if m.output}
        self.ddc_locks = {m.key: threading.Lock() for m in monitors}
        self.save_lock = threading.Lock()
        self.read_interval = read_seconds
        self.next_read: dict[str, float] = {}
        self.wake = threading.Condition()

    def save(self, values: dict[str, int], feature: Feature | None = None) -> None:
        feature = feature or self.brightness
        write_json(feature.path, values)
        feature.saved = values

    def remember(self, feature: Feature, key: str, value: int) -> None:
        with self.save_lock:
            self.save(feature.saved | {key: value}, feature)

    def forget(self, feature: Feature, key: str) -> None:
        with self.save_lock:
            if key in feature.saved:
                self.save({k: v for k, v in feature.saved.items() if k != key}, feature)

    def preset_limit(self, feature: Feature, key: str, phase: str) -> int | None:
        """Raw level the phase sets, or None if not known."""
        maximum = feature.maximum.get(key)
        if phase == "day" or feature.levels is None:
            return maximum
        baseline = feature.saved.get(key)
        if baseline is None:
            return None
        if feature.code == BRIGHTNESS:
            # Keep nonzero brightness nonzero, even at the lowest setting.
            return max(int(baseline > 0), round(baseline * feature.levels[phase] / 100))
        if maximum is None:
            return None
        # The configured contrast, but never more than the daytime contrast.
        return min(baseline, round(maximum * feature.levels[phase] / 100))

    def store_level(self, feature: Feature, key: str, value: int | None) -> None:
        """Record a DDC result, unless a shell value is waiting to be written.

        Call with ddc_locks[key] held. A shell value accepted during the DDC
        call is still pending then, since writers pop it only under that lock,
        and it must stay in the status.
        """
        with self.wake:
            if key not in feature.pending:
                feature.current[key] = value

    def read_level(self, feature: Feature, monitor: Monitor) -> int | None:
        """Read a level and record it. None: the monitor lacks contrast.

        Call with the monitor's DDC lock held.
        """
        key = monitor.key
        if feature.code == BRIGHTNESS:
            reading = monitor.brightness()
        else:
            reading = monitor.contrast()
            feature.supported[key] = reading is not None
        if reading is None:
            self.store_level(feature, key, None)
            return None
        value, feature.maximum[key] = reading
        self.store_level(feature, key, value)
        return value

    def reconcile_monitor(self, monitor: Monitor, phase: str) -> bool:
        """Apply the phase's brightness; True if it dims in hardware."""
        return self.reconcile(self.brightness, monitor, phase)

    def reconcile(self, feature: Feature, monitor: Monitor, phase: str) -> bool:
        key = monitor.key
        with self.ddc_locks[key]:
            if phase == "day":
                if key in feature.saved:
                    monitor.write(feature.code, feature.saved[key])
                    self.store_level(feature, key, feature.saved[key])
                    self.forget(feature, key)
                return False

            if feature.levels is None or (
                key not in feature.saved and feature.baseline_lost
            ):
                return False
            current = self.read_level(feature, monitor)
            if current is None:
                return False  # No contrast control.
            if key not in feature.saved:
                self.remember(feature, key, current)
            target = self.preset_limit(feature, key, phase)
            # A shell may have set it lower, never higher.
            target = min(target, feature.night_targets.get(key, target))
            if target != current:
                monitor.write(feature.code, target)
                self.store_level(feature, key, target)
            return True

    def refresh(self) -> None:
        """Read shell-visible monitors when due. Reads never correct anything."""
        now = self.clock()
        for monitor in self.outputs.values():
            key = monitor.key
            with self.wake:
                waiting = any(key in f.pending for f in self.features)
            if waiting or now < self.next_read.get(key, now):
                continue
            self.next_read[key] = now + self.read_interval
            with self.ddc_locks[key]:
                failed = None
                for feature in self.features:
                    if failed is None:
                        try:
                            self.read_level(feature, monitor)
                            continue
                        except DDC_ERRORS:
                            failed = feature
                            self.report(
                                feature.failure(key),
                                f"{feature.name} control unavailable for "
                                f"{monitor.model}",
                            )
                    # Unknown now. Contrast is not read if brightness failed.
                    # A pending shell value is kept: its writer reports the
                    # level unknown if its own write fails too.
                    self.store_level(feature, key, None)

    def set_brightness(self, output: str, percent: int) -> dict:
        return self.set_level(self.brightness, output, percent)

    def set_contrast(self, output: str, percent: int) -> dict:
        return self.set_level(self.contrast, output, percent)

    def set_level(self, feature: Feature, output: str, percent: int) -> dict:
        """Accept a shell value; a writer thread applies it."""
        monitor = self.outputs.get(output)
        if monitor is None:
            return {"ok": False, "error": "unknown_output", "status": self.status()}
        if not self.lock.acquire(timeout=LOCK_WAIT):
            return {"ok": False, "error": "busy", "status": self.status()}
        try:
            key = monitor.key
            phase = effective(self.phase)
            maximum = feature.maximum.get(key)
            limit = self.preset_limit(feature, key, phase)
            if feature.supported.get(key) is False:
                error = "unsupported"
            elif maximum is None or limit is None:
                error = f"{feature.name}_unknown"
            elif percent > round(limit * 100 / maximum):
                error = "above_limit"
            else:
                raw = min(limit, round(percent * maximum / 100))
                if phase != "day":
                    feature.night_targets[key] = raw
                with self.wake:
                    feature.pending[key] = raw
                    feature.current[key] = raw
                    self.wake.notify_all()
                return {"ok": True, "status": self.status()}
            return {"ok": False, "error": error, "status": self.status()}
        finally:
            self.lock.release()

    def write_pending(self, monitor: Monitor) -> None:
        key = monitor.key
        with self.ddc_locks[key]:
            failed = False
            for feature in self.features:
                with self.wake:
                    raw = feature.pending.pop(key, None)
                if raw is None:
                    continue
                if failed:
                    # The monitor just failed a write. Trying again would
                    # wait for another DDC timeout and bus search.
                    feature.current[key] = None
                    continue
                # A shell write skips the read-back (the next read shows the
                # real level), unless it replaces a saved daytime level: only
                # a verified write may forget that.
                verify = effective(self.phase) == "day" and key in feature.saved
                try:
                    monitor.write(feature.code, raw, verify=verify)
                except DDC_ERRORS:
                    feature.current[key] = None
                    self.report(
                        feature.failure(key),
                        f"{feature.name} control unavailable for {monitor.model}",
                    )
                    failed = True
                    continue
                self.failures.discard(feature.failure(key))
                # A value set by day replaces a restore that has not happened yet.
                if verify:
                    self.forget(feature, key)

    def writer(self, monitor: Monitor, stopping: Callable[[], bool]) -> None:
        """Write the latest accepted values for one monitor until stopping."""
        key = monitor.key
        while not stopping():
            with self.wake:
                self.wake.wait_for(
                    lambda: any(key in f.pending for f in self.features) or stopping(),
                    timeout=1,
                )
            self.write_pending(monitor)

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
        changed = effective(phase) != effective(self.phase)
        force_ddc |= changed
        if changed:
            # A shell's lower setting lasts only until the phase changes.
            with self.lock, self.wake:
                for feature in self.features:
                    feature.night_targets.clear()
                    feature.pending.clear()
        now = self.clock()
        for monitor in self.monitors:
            key = monitor.key
            if not force_ddc and now < self.next_ddc.get(key, now):
                continue
            self.next_ddc[key] = now + self.ddc_interval
            try:
                self.dimmed[key] = self.reconcile_monitor(monitor, effective(phase))
            except DDC_ERRORS:
                self.dimmed[key] = False
                self.brightness.current[key] = None
                self.contrast.current[key] = None
                self.report(key, f"brightness control unavailable for {monitor.model}")
                # At night contrast waits for the next check: trying it now
                # would wait for another DDC timeout and bus search before the
                # color changes. By day (and when stopping) a saved contrast
                # is still restored, since nothing else would restore it.
                if effective(phase) != "day":
                    continue
            else:
                self.failures.discard(key)
            failure = self.contrast.failure(key)
            try:
                self.reconcile(self.contrast, monitor, effective(phase))
            except DDC_ERRORS:
                self.contrast.current[key] = None
                self.report(
                    failure, f"contrast control unavailable for {monitor.model}"
                )
            else:
                self.failures.discard(failure)
        if effective(phase) == "day":
            for feature in self.features:
                feature.baseline_lost = False
        hardware = any(self.dimmed.get(monitor.key) for monitor in self.monitors)
        with self.lock:
            # Any change of lighting phase ends manual night light, so the day
            # after a wake event starts neutral. An unknown phase counts as day.
            if effective(phase) != effective(self.phase):
                self.manual = False
            self.phase = phase
            self.hardware = hardware
            self.apply_color()

    def apply_color(
        self,
        manual: bool | None = None,
        night_light: int | None = None,
        gamma: bool = True,
    ) -> bool:
        """Write Hyprsunset settings. Call with the lock held.

        manual and night_light replace the current values for this write.
        Without gamma only the color is written, for a change of warmth.
        """
        if manual is None:
            manual = self.manual
        if night_light is None:
            night_light = self.night_light_temperature
        _, temperature = lighting(self.phase, manual, night_light)
        color = (
            ("identity",) if temperature is None else ("temperature", str(temperature))
        )
        level = 100 if self.hardware else FALLBACK_GAMMA[effective(self.phase)]
        calls = [("gamma", str(level)), color] if gamma else [color]
        try:
            # Gamma first: a manual change never changes gamma, so if either
            # call fails the screen keeps its previous color temperature.
            for args in calls:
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
            # Shell-visible monitors by output name. percent is null when
            # unknown; limit is the most a set may ask for (null: no set now).
            "brightness": {
                output: self.level(self.brightness, monitor.key, effective(phase))
                for output, monitor in self.outputs.items()
            },
            # The manual warmth, used whenever manual night light is on, and
            # the range a shell may choose it from.
            "night_light_temperature": self.night_light_temperature,
            "night_light_range": {"min": NIGHT_LIGHT_MIN, "max": NIGHT_LIGHT_MAX},
            # Like brightness, plus supported: false when the monitor has no
            # contrast control, null until it has been read.
            "contrast": {
                output: self.contrast_level(monitor.key, effective(phase))
                for output, monitor in self.outputs.items()
            },
        }

    def contrast_level(self, key: str, phase: str) -> dict:
        supported = self.contrast.supported.get(key)
        if supported is False:
            return {"supported": False, "percent": None, "limit": None}
        return {"supported": supported, **self.level(self.contrast, key, phase)}

    def level(self, feature: Feature, key: str, phase: str) -> dict:
        current, maximum = feature.current.get(key), feature.maximum.get(key)
        limit = self.preset_limit(feature, key, phase)
        if maximum is None:
            free = phase == "day" or feature.levels is None
            return {"percent": None, "limit": 100 if free else None}
        return {
            "percent": None if current is None else round(current * 100 / maximum),
            "limit": None if limit is None else round(limit * 100 / maximum),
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

    def set_night_light_temperature(self, kelvin: int) -> dict:
        """Choose the manual warmth. It never turns night light on or off.

        While manual night light is on the new warmth is applied before the
        reply. On any error nothing is saved, and nothing is changed unless
        the screen could be changed but not put back.
        """
        if not self.lock.acquire(timeout=LOCK_WAIT):
            return {"ok": False, "error": "busy", "status": self.status()}
        try:
            previous = self.night_light_temperature
            if effective(self.phase) != "day":
                error = "calendar_preset"
            elif not NIGHT_LIGHT_MIN <= kelvin <= NIGHT_LIGHT_MAX:
                error = "out_of_range"
            elif self.manual and not self.apply_color(night_light=kelvin, gamma=False):
                error = "hyprsunset_unavailable"
            else:
                try:
                    write_json(self.night_light_path, {"temperature": kelvin})
                except OSError as exc:
                    print(
                        f"focus-display: night light not saved: {exc}", file=sys.stderr
                    )
                    # Put the screen back, so the reply matches what is kept.
                    # If that fails too, the screen shows the new value, so
                    # status does as well, though it is not saved.
                    if self.manual and not self.apply_color(
                        night_light=previous, gamma=False
                    ):
                        self.night_light_temperature = kelvin
                    error = "state_unavailable"
                else:
                    self.night_light_temperature = kelvin
                    return {"ok": True, "status": self.status()}
            return {"ok": False, "error": error, "status": self.status()}
        finally:
            self.lock.release()


# User-level control socket. It accepts only status, night light, night light
# temperature, brightness and contrast requests from the same user and never
# touches focusd or its root socket.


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
    if (
        isinstance(payload, dict)
        and payload.keys() == {"command", "kelvin"}
        and payload["command"] == "night_light_temperature"
        and type(payload["kelvin"]) is int
    ):
        return controller.set_night_light_temperature(payload["kelvin"])
    if (
        isinstance(payload, dict)
        and payload.keys() == {"command", "output", "percent"}
        and payload["command"] == "brightness"
        and isinstance(payload["output"], str)
        and type(payload["percent"]) is int
        and 0 <= payload["percent"] <= 100
    ):
        return controller.set_brightness(payload["output"], payload["percent"])
    if (
        isinstance(payload, dict)
        and payload.keys() == {"command", "output", "percent"}
        and payload["command"] == "contrast"
        and isinstance(payload["output"], str)
        and type(payload["percent"]) is int
        and 0 <= payload["percent"] <= 100
    ):
        return controller.set_contrast(payload["output"], payload["percent"])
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
    elif status.get("night_light_temperature") is not None:
        line += f" (manual {status['night_light_temperature']} K)"
    line += f", phase {status['phase'] or 'unknown'}"
    if not status["available"]:
        line += " (unavailable)"
    if status.get("ddc_unavailable"):
        line += "; no DDC brightness for " + ", ".join(
            map(str, status["ddc_unavailable"])
        )
    levels = status.get("brightness")
    if isinstance(levels, dict) and levels:
        line += "; brightness " + ", ".join(
            f"{output} {level.get('percent')}%"
            if isinstance(level, dict) and level.get("percent") is not None
            else f"{output} unknown"
            for output, level in levels.items()
        )
    contrast = status.get("contrast")
    if isinstance(contrast, dict) and contrast:
        line += "; contrast " + ", ".join(
            f"{output} {level.get('percent')}%"
            if isinstance(level, dict) and level.get("percent") is not None
            else f"{output} none"
            if isinstance(level, dict) and level.get("supported") is False
            else f"{output} unknown"
            for output, level in contrast.items()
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
    "out_of_range": "temperature is outside night_light_range; night light unchanged",
    "state_unavailable": "could not save the temperature; night light unchanged",
}


def set_night_light(path: Path | None, action: str) -> int:
    """Exit 0 on success, 1 if unreachable, 2 during a preset, 3 if unchanged."""
    return night_light_reply(ask(path, {"command": "night_light", "action": action}))


def set_night_light_temperature(path: Path | None, kelvin: str) -> int:
    """Exit 0 if set, 1 if unreachable, 2 during a preset, 3 if unchanged."""
    if not re.fullmatch(r"\d{1,5}", kelvin):
        print(
            "focus-display: temperature must be a whole number of kelvin",
            file=sys.stderr,
        )
        return 3
    payload = {"command": "night_light_temperature", "kelvin": int(kelvin)}
    return night_light_reply(ask(path, payload))


def night_light_reply(reply: dict | None) -> int:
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


BRIGHTNESS_REFUSALS = {
    "above_limit": "calendar lighting is active; brightness can only go down",
    "unknown_output": "no DDC monitor is configured for that output",
    "brightness_unknown": "brightness is not known yet; unchanged",
    "busy": "companion is busy; brightness unchanged",
}


CONTRAST_REFUSALS = {
    "above_limit": "calendar lighting is active; contrast can only go down",
    "unknown_output": "no DDC monitor is configured for that output",
    "contrast_unknown": "contrast is not known yet; unchanged",
    "unsupported": "this monitor has no contrast control",
    "busy": "companion is busy; contrast unchanged",
}


def set_brightness(path: Path | None, output: str, percent: str) -> int:
    """Exit 0 if accepted, 1 if unreachable, 2 above the preset limit, else 3."""
    return set_level(path, "brightness", BRIGHTNESS_REFUSALS, output, percent)


def set_contrast(path: Path | None, output: str, percent: str) -> int:
    """Exit 0 if accepted, 1 if unreachable, 2 above the preset limit,
    4 if the monitor has no contrast control, else 3."""
    return set_level(path, "contrast", CONTRAST_REFUSALS, output, percent)


def set_level(
    path: Path | None, name: str, refusals: dict, output: str, percent: str
) -> int:
    if not re.fullmatch(r"\d{1,3}", percent) or int(percent) > 100:
        print(
            f"focus-display: {name} must be a whole percent from 0 to 100",
            file=sys.stderr,
        )
        return 3
    reply = ask(path, {"command": name, "output": output, "percent": int(percent)})
    if reply is None:
        print(json.dumps(UNAVAILABLE))
        print("focus-display: companion unavailable", file=sys.stderr)
        return 1
    print(json.dumps(reply["status"]))
    if reply["ok"]:
        return 0
    error = reply.get("error")
    message = refusals.get(error, f"request refused; {name} unchanged")
    print(f"focus-display: {message}", file=sys.stderr)
    return {"above_limit": 2, "unsupported": 4}.get(error, 3)


def run(args: argparse.Namespace) -> int:
    try:
        settings = load_settings(args.config)
        monitors, levels, night_light, ddc_minutes, read_seconds, contrast = settings
        controller = DisplayController(
            monitors,
            levels,
            args.state,
            night_light,
            ddc_minutes,
            read_seconds,
            contrast_levels=contrast,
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
    writers = [
        threading.Thread(
            target=controller.writer, args=(monitor, lambda: stopping), daemon=True
        )
        for monitor in controller.outputs.values()
    ]
    for writer in writers:
        writer.start()
    try:
        while not stopping:
            controller.apply(read_phase(args.socket))
            for _ in range(POLL_SECONDS):
                if stopping:
                    break
                controller.refresh()
                time.sleep(1)
    finally:
        stopping = True
        # Remove the path while this socket still answers, so a companion
        # starting now cannot have its new socket deleted by this one.
        args.control.unlink(missing_ok=True)
        worker.join()
        server.close()
        for writer in writers:
            writer.join()
        controller.manual = False
        for feature in controller.features:
            feature.night_targets.clear()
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
    warmth = commands.add_parser(
        "night-light-temperature", help="choose the manual night light warmth"
    )
    warmth.add_argument("kelvin", help="whole kelvin within night_light_range")
    brightness = commands.add_parser("brightness", help="set a monitor's brightness")
    brightness.add_argument("output", help="output name, such as DP-1")
    brightness.add_argument("percent", help="whole percent from 0 to 100")
    contrast = commands.add_parser("contrast", help="set a monitor's contrast")
    contrast.add_argument("output", help="output name, such as DP-1")
    contrast.add_argument("percent", help="whole percent from 0 to 100")
    args = parser.parse_args(argv)
    if os.geteuid() == 0:
        parser.error("run within the unprivileged Hyprland session")
    if args.action == "status":
        return show_status(args.control, args.json)
    if args.action == "night-light":
        return set_night_light(args.control, args.mode)
    if args.action == "night-light-temperature":
        return set_night_light_temperature(args.control, args.kelvin)
    if args.action == "brightness":
        return set_brightness(args.control, args.output, args.percent)
    if args.action == "contrast":
        return set_contrast(args.control, args.output, args.percent)
    return run(args)


if __name__ == "__main__":
    raise SystemExit(main())
