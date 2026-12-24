import asyncio
import json
import os
import signal
import socket
import stat
import subprocess
import sys
import time
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from focus import calendar_feed, daemon, display, fetch, recovery, service_paths
from focus.__main__ import main as cli_main
from focus.config import ConfigError, load_config
from focus.hosts import apply, read_block
from focus.ipc import request

ORIGINAL = "127.0.0.1 localhost\n"
CALENDAR_START = datetime(2026, 11, 28, 18, tzinfo=UTC)


def calendar(start):
    stamp = start.strftime("%Y%m%dT%H%M%SZ")
    return "\r\n".join(
        [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            "BEGIN:VEVENT",
            "UID:recurring-project@example.invalid",
            f"DTSTART:{stamp}",
            "DURATION:PT2M",
            "SUMMARY:Project",
            "RRULE:FREQ=DAILY;COUNT=2",
            "END:VEVENT",
            "END:VCALENDAR",
            "",
        ]
    )


@pytest.fixture
def paths(tmp_path):
    runtime = tmp_path / "run"
    state = tmp_path / "state"
    runtime.mkdir(mode=0o700)
    state.mkdir(mode=0o700)
    hosts = tmp_path / "hosts"
    hosts.write_text(ORIGINAL)
    config = tmp_path / "config.toml"
    config.write_text(
        '[calendar]\nurl = "https://example.invalid/feed.ics"\n'
        f'[hosts]\npath = "{hosts}"\n'
        "[override.youtube]\nwait_seconds = 1\nduration_seconds = 1\n"
    )
    return runtime, state, hosts, config


class FixtureWorker:
    def __init__(self):
        self.sweeps = 0
        self.closed = False

    async def sweep(self):
        self.sweeps += 1
        if self.sweeps == 1:
            raise OSError("worker busy")

    async def close(self):
        self.closed = True


async def eventually(predicate):
    async with asyncio.timeout(4):
        while not predicate():
            await asyncio.sleep(0.01)


def test_cached_bedtime_controls_display_through_status(paths, monkeypatch):
    runtime, state, hosts, config_path = paths
    start = CALENDAR_START.replace(hour=23, minute=59)
    wake = start + timedelta(hours=8)
    text = calendar(start).replace("SUMMARY:Project", "SUMMARY:wInD-DoWn, bed soon")
    text = text.replace(
        "END:VCALENDAR",
        "\r\n".join(
            [
                "BEGIN:VEVENT",
                "UID:morning",
                f"DTSTART:{wake:%Y%m%dT%H%M%SZ}",
                "DURATION:PT30M",
                "RRULE:FREQ=DAILY;COUNT=2",
                "SUMMARY:Wake up: water",
                "END:VEVENT",
                "END:VCALENDAR",
            ]
        ),
    )
    (state / "calendar.ics").write_text(text)
    clock = [start - timedelta(seconds=1)]
    commands = []

    async def unavailable(*_):
        return None

    def command(*args, timeout=None):
        commands.append(args)
        return "ok"

    monkeypatch.setattr(daemon, "refresh_calendar", unavailable)
    monkeypatch.setattr(display, "command", command)

    async def run():
        service = daemon.FocusDaemon(
            load_config(config_path, development=True),
            runtime,
            state,
            os.getuid(),
            os.getgid(),
            FixtureWorker(),
            now=lambda: clock[0],
        )
        stop = asyncio.Event()
        task = asyncio.create_task(service.run(stop))
        controller = display.DisplayController((), {}, state / "brightness.json")
        try:
            await eventually(service.socket.exists)
            for now, color, gamma in (
                (clock[0], ("identity",), "100"),
                (start, ("temperature", "3000"), "80"),
                (start + timedelta(minutes=2), ("temperature", "2500"), "40"),
                (wake, ("identity",), "100"),
                (start + timedelta(days=1), ("temperature", "3000"), "80"),
            ):
                clock[0] = now
                phase = await asyncio.to_thread(display.read_phase, service.socket)
                controller.apply(phase)
                assert commands[-2:] == [
                    ("hyprctl", "hyprsunset", "gamma", gamma),
                    ("hyprctl", "hyprsunset", *color),
                ]
                assert hosts.read_text() == ORIGINAL
        finally:
            stop.set()
            await task

    asyncio.run(run())


@pytest.mark.parametrize("locked", [False, True])
def test_reconciles_hosts_after_external_edit(paths, monkeypatch, locked):
    runtime, state, hosts, config_path = paths
    now = CALENDAR_START
    config = load_config(config_path, development=True)
    service = daemon.FocusDaemon(
        config, runtime, state, os.getuid(), os.getgid(), FixtureWorker()
    )
    if locked:
        service.policy.manual_on(1, now)
    edited = ORIGINAL + "192.0.2.10 printer.local\n"

    async def run():
        loop = asyncio.get_running_loop()
        clock = [loop.time()]
        monkeypatch.setattr(loop, "time", lambda: clock[0])
        service._reconcile_hosts(now, 0)
        hosts.write_text(edited)
        if not locked:
            apply(hosts, ["stale.example"])
        clock[0] += 2
        service._reconcile_hosts(now, 2)
        result = hosts.read_text()
        assert result.startswith(edited)
        assert ("www.youtube.com" in result) is locked
        assert "stale.example" not in result

    asyncio.run(run())


def test_socket_requests_during_slow_calendar_fetch(paths, monkeypatch, capsys):
    runtime, state, hosts, config_path = paths
    config = replace(
        load_config(config_path, development=True), poll_interval_seconds=1
    )
    seen = asyncio.Event()
    unblock = asyncio.Event()
    worker = FixtureWorker()
    clock = [CALENDAR_START + timedelta(days=1, seconds=-3)]

    async def slow_fetch(*_):
        seen.set()
        await unblock.wait()

    cache = state / "calendar.ics"
    cache.write_text(calendar(CALENDAR_START))
    monkeypatch.setattr(daemon, "refresh_calendar", slow_fetch)

    async def run():
        service = daemon.FocusDaemon(
            config,
            runtime,
            state,
            os.getuid(),
            os.getgid(),
            worker,
            now=lambda: clock[0],
            elapsed=lambda: (clock[0] - CALENDAR_START).total_seconds(),
        )
        stop = asyncio.Event()
        path = runtime / "focus.sock"
        task = asyncio.create_task(service.run(stop))

        async def send(payload):
            return await asyncio.to_thread(request, path, payload)

        try:
            await eventually(seen.is_set)
            reply = await send({"command": "status"})
            assert reply["ok"] and not reply["locked"]
            assert reply["calendar"] == "cached"
            assert reply["until"] == "2026-11-29T18:00:00+00:00"
            assert reply["blocked_hosts"] == []

            clock[0] += timedelta(seconds=3)
            await eventually(lambda: "youtube.com" in hosts.read_text())
            await eventually(lambda: worker.sweeps >= 1)
            assert (await send({"command": "status"}))["errors"] == ["apps"]
            await eventually(lambda: worker.sweeps >= 2)
            assert (await send({"command": "status"}))["errors"] == []
            assert {"youtube.com", "twitch.tv"} <= set(
                (await send({"command": "status"}))["blocked_hosts"]
            )

            sent = {"command": "override", "category": "youtube", "reason": "Tutorial"}
            assert (await send(sent))["ok"]
            assert not (await send(sent))["ok"]

            clock[0] += timedelta(seconds=1)
            await eventually(lambda: "youtube.com" not in hosts.read_text())
            assert "twitch.tv" in hosts.read_text()
            blocked = (await send({"command": "status"}))["blocked_hosts"]
            assert "youtube.com" not in blocked and "twitch.tv" in blocked

            clock[0] += timedelta(seconds=1)
            await eventually(lambda: "youtube.com" in hosts.read_text())
            assert "twitch.tv" in hosts.read_text()
            assert not (await send({"command": "off"}))["ok"]
            assert not (await send({"command": "on", "minutes": True}))["ok"]
            assert not (await send({"command": "override", "category": "twitch"}))["ok"]
            assert not (await send({**sent, "reason": " "}))["ok"]
            assert not (await send({**sent, "reason": config.calendar_url}))["ok"]
            assert not (
                await send({**sent, "reason": "https://example.invalid/a.ics"})
            )["ok"]

            exit_code = await asyncio.to_thread(
                cli_main, ["--socket", str(path), "status"]
            )
            assert exit_code == 0
            assert "locked" in capsys.readouterr().out
            exit_code = await asyncio.to_thread(
                cli_main, ["--socket", str(path), "status", "--json"]
            )
            assert exit_code == 0
            output = capsys.readouterr()
            status = json.loads(output.out)
            assert status.keys() == {"text", "alt", "class", "tooltip", "title"}
            assert status["alt"] == "locked"
            assert status["class"] == "locked"
            assert status["text"].startswith("Project until ")
            assert "YouTube open" not in status["text"]
            assert "cached calendar" in status["tooltip"]
            assert not output.err

            unblock.set()
            clock[0] += timedelta(minutes=2)
            await eventually(lambda: hosts.read_text() == ORIGINAL)
        finally:
            unblock.set()
            stop.set()
            await task

    asyncio.run(run())
    assert worker.closed
    assert not (runtime / "focus.sock").exists()
    log = state / "overrides.log"
    entry = json.loads(log.read_text())
    assert entry["reason"] == "Tutorial"
    assert log.stat().st_mode & 0o777 == 0o600


def test_service_rejects_other_peer_uid_and_oversize_request(paths):
    runtime, state, _, config_path = paths
    config = load_config(config_path, development=True)

    async def run(uid, check):
        service = daemon.FocusDaemon(
            config, runtime, state, uid, os.getgid(), FixtureWorker()
        )
        stop = asyncio.Event()
        path = runtime / "focus.sock"
        task = asyncio.create_task(service.run(stop))
        try:
            await eventually(path.exists)
            await asyncio.to_thread(check, path)
            assert not task.done()
        finally:
            stop.set()
            await task

    def connect(path):
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.settimeout(3)
        client.connect(str(path))
        return client

    def oversized(path):
        with connect(path) as client:
            client.sendall(b" " * 5000 + b"\n")
            reply = json.loads(client.makefile("rb").readline())
        assert reply == {"ok": False, "error": "invalid or oversized request"}

    def other_user(path):
        # focusd refuses a wrong-UID peer before reading anything. A client
        # that sends nothing always receives the refusal.
        with connect(path) as client:
            reply = json.loads(client.makefile("rb").readline())
        assert reply == {"ok": False, "error": "unauthorized local user"}
        # A client that sends a request races the close: it may get the
        # refusal, or find the connection closed while sending or reading.
        try:
            reply = request(path, {"command": "status"})
        except (BrokenPipeError, ConnectionResetError):
            return
        assert reply == {"ok": False, "error": "unauthorized local user"}

    asyncio.run(run(os.getuid(), oversized))
    asyncio.run(run(os.getuid() + 1, other_user))


def test_idle_connections_are_bounded_without_delaying_hosts(paths, monkeypatch):
    runtime, state, hosts, config_path = paths
    path = runtime / "focus.sock"
    (state / "calendar.ics").write_text(calendar(CALENDAR_START))
    clock = [CALENDAR_START - timedelta(seconds=10)]
    monkeypatch.setattr(daemon, "MAX_CLIENTS", 2)

    async def run():
        service = daemon.FocusDaemon(
            load_config(config_path, development=True),
            runtime,
            state,
            os.getuid(),
            os.getgid(),
            FixtureWorker(),
            now=lambda: clock[0],
        )
        stop = asyncio.Event()
        task = asyncio.create_task(service.run(stop))
        writers = []
        try:
            await eventually(path.exists)
            for _ in range(2):
                _, writer = await asyncio.open_unix_connection(path)
                writers.append(writer)
            await eventually(lambda: len(service.clients) == 2)
            reader, writer = await asyncio.open_unix_connection(path)
            writers.append(writer)
            assert await asyncio.wait_for(reader.read(1), timeout=0.5) == b""
            clock[0] = CALENDAR_START
            await eventually(lambda: "twitch.tv" in hosts.read_text())
        finally:
            for writer in writers:
                writer.close()
            stop.set()
            await task

    asyncio.run(run())


@pytest.mark.skipif(
    os.geteuid() == 0, reason="development mode requires a non-root user"
)
def test_crash_restart_removes_stale_block_and_socket(paths):
    runtime, state, hosts, config_path = paths
    path = runtime / "focus.sock"
    # Replace network and process sweeps so this only exercises the temp runtime.
    command = [
        sys.executable,
        "-c",
        (
            "import sys; from focus import daemon; "
            "from unittest.mock import AsyncMock; "
            "daemon.refresh_calendar = AsyncMock(return_value=None); "
            "daemon.AppWorker.sweep = AsyncMock(); "
            "sys.exit(daemon.main(sys.argv[1:]))"
        ),
        "--development",
        "--config",
        str(config_path),
        "--runtime-dir",
        str(runtime),
        "--state-dir",
        str(state),
    ]

    def wait_ready(child):
        until = time.monotonic() + 5
        while time.monotonic() < until:
            assert child.poll() is None
            try:
                reply = request(path, {"command": "status"})
            except OSError:
                time.sleep(0.02)
            else:
                if reply["ok"]:
                    return reply
        pytest.fail("daemon never opened its socket")

    with subprocess.Popen(command) as first:
        try:
            assert not wait_ready(first)["locked"]
            result = request(path, {"command": "on"})
            assert result["ok"] and result["locked"]
            assert read_block(hosts.read_text())[0]
            duplicate = subprocess.run(
                command, capture_output=True, text=True, timeout=5, check=False
            )
            assert duplicate.returncode == 1
            assert "already owns" in duplicate.stderr
            assert read_block(hosts.read_text())[0]
        finally:
            first.kill()
            first.wait(timeout=5)

    assert path.exists()
    assert read_block(hosts.read_text())[0]
    with subprocess.Popen(command) as second:
        try:
            reply = wait_ready(second)
            assert not reply["locked"] and reply["calendar"] == "unavailable"
            assert hosts.read_text() == ORIGINAL
        finally:
            second.terminate()
            assert second.wait(timeout=5) == 0

    assert not path.exists()
    assert hosts.read_text() == ORIGINAL


@pytest.mark.parametrize(
    "original, replacement",
    [
        ("FREQ=DAILY", "FREQ=INVALID"),
        ("RRULE:FREQ=DAILY;COUNT=2", "RRULE:"),
        ("RRULE:FREQ=DAILY;COUNT=2", "RRULE:FREQ"),
        ("RRULE:FREQ=DAILY;COUNT=2", "RRULE:FREQ=DAILY;COUNT"),
        ("RRULE:FREQ=DAILY;COUNT=2", "RRULE:FREQ=DAILY;\r\n COUNT"),
        ("RRULE:FREQ=DAILY;COUNT=2", "RRULE:FREQ=DAILY;COUNT=2;COUNT=400"),
        ("DURATION:PT2M", "DURATION:-PT2M"),
        ("DURATION:PT2M", "DTEND:20261128T175900Z"),
    ],
)
def test_invalid_calendar_preserves_last_good_cache(
    paths, monkeypatch, original, replacement
):
    _, state, _, _ = paths
    cache = state / "calendar.ics"
    good = calendar(CALENDAR_START)
    cache.write_text(good)
    candidate = good.replace(original, replacement)
    monkeypatch.setattr(fetch, "_download", lambda _: candidate)
    assert (
        calendar_feed._fetch_snapshot("https://example.invalid", CALENDAR_START) is None
    )
    assert cache.read_bytes() == good.encode()


def test_folded_recurrence_is_accepted(monkeypatch):
    text = calendar(CALENDAR_START).replace(";COUNT=2", ";\r\n COUNT=2")
    monkeypatch.setattr(fetch, "_download", lambda _: text)
    snapshot = calendar_feed._fetch_snapshot("https://example.invalid", CALENDAR_START)
    assert snapshot is not None
    assert [event[0] for event in snapshot["events"]] == [
        "2026-11-28T18:00:00+00:00",
        "2026-11-29T18:00:00+00:00",
    ]


def test_refresh_times_out_reaps_child_and_accepts_next_snapshot(tmp_path, monkeypatch):
    feed = tmp_path / "calendar.ics"
    feed.write_text(calendar(CALENDAR_START))
    spawn = asyncio.create_subprocess_exec
    children = []

    async def first_stalls(*args, **kwargs):
        if not children:
            args = (sys.executable, "-c", "import time; time.sleep(60)")
        child = await spawn(*args, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", first_stalls)

    async def run():
        monkeypatch.setattr(calendar_feed, "REFRESH_TIMEOUT", 0.1)
        assert (
            await calendar_feed.refresh_calendar(feed.as_uri(), CALENDAR_START) is None
        )
        assert children[0].returncode == -signal.SIGKILL

        monkeypatch.setattr(calendar_feed, "REFRESH_TIMEOUT", 5)
        snapshot = await calendar_feed.refresh_calendar(feed.as_uri(), CALENDAR_START)
        assert snapshot is not None
        _, events = snapshot
        assert [event.start for event in events] == [
            CALENDAR_START,
            CALENDAR_START + timedelta(days=1),
        ]

    asyncio.run(run())


@pytest.mark.parametrize("bad_mode", [stat.S_IFDIR | 0o777, stat.S_IFLNK | 0o755])
def test_production_rejects_unsafe_ancestors(monkeypatch, bad_mode):
    path = Path("/protected/subdir")
    monkeypatch.setattr(
        Path,
        "lstat",
        lambda p: SimpleNamespace(
            st_uid=os.geteuid(),
            st_mode=bad_mode if p == path.parent else stat.S_IFDIR | 0o700,
        ),
    )
    with pytest.raises(ConfigError, match="unsafe service directory"):
        daemon._directory(path, private=True, production=True)


def test_development_refuses_hosts_path_resolving_to_system_file(paths):
    runtime, state, hosts, config_path = paths
    hosts.unlink()
    hosts.symlink_to("/etc/hosts")
    assert (
        daemon.main(
            [
                "--development",
                "--config",
                str(config_path),
                "--runtime-dir",
                str(runtime),
                "--state-dir",
                str(state),
            ]
        )
        == 1
    )


def test_startup_reapplies_valid_cached_lock(paths, monkeypatch):
    runtime, state, hosts, config_path = paths
    apply(hosts, ["stale.example"])
    (state / "calendar.ics").write_text(calendar(CALENDAR_START))

    async def failed_fetch(*_):
        return None

    monkeypatch.setattr(daemon, "refresh_calendar", failed_fetch)

    async def run():
        service = daemon.FocusDaemon(
            load_config(config_path, development=True),
            runtime,
            state,
            os.getuid(),
            os.getgid(),
            FixtureWorker(),
            now=lambda: CALENDAR_START,
        )
        stop = asyncio.Event()
        task = asyncio.create_task(service.run(stop))
        try:
            await eventually((runtime / "focus.sock").exists)
            file = hosts.read_text()
            assert "twitch.tv" in file
            assert "stale.example" not in file
        finally:
            stop.set()
            await task

    asyncio.run(run())
    assert hosts.read_text() == ORIGINAL


def test_cached_calendar_timeout_reaps_child(tmp_path, monkeypatch):
    spawn = asyncio.create_subprocess_exec
    children = []

    async def stalled(*_, **kwargs):
        child = await spawn(
            sys.executable, "-c", "import time; time.sleep(60)", **kwargs
        )
        children.append(child)
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", stalled)
    monkeypatch.setattr(calendar_feed, "CACHE_TIMEOUT", 0.1, raising=False)
    assert (
        asyncio.run(
            calendar_feed.load_cached_calendar(
                tmp_path / "calendar.ics", CALENDAR_START
            )
        )
        is None
    )
    assert children[0].returncode == -signal.SIGKILL


@pytest.mark.parametrize("uid, mode", [(1000, 0o644), (0, 0o664), (0, 0o646)])
def test_production_hosts_requires_trusted_file(monkeypatch, uid, mode):
    calls = []
    path = Path("/etc/hosts")
    monkeypatch.setattr(
        service_paths, "check_directory", lambda parent, **_: calls.append(parent)
    )
    monkeypatch.setattr(
        Path,
        "lstat",
        lambda _: SimpleNamespace(st_uid=uid, st_mode=stat.S_IFREG | mode),
    )
    with pytest.raises(ConfigError, match="root-owned"):
        daemon._production_hosts(path)
    assert calls == [path.parent]


@pytest.fixture
def systemd_args(paths, monkeypatch):
    runtime, state, hosts, config = paths
    monkeypatch.setattr(os, "getresuid", lambda: (0, 0, 0))

    # Treat the pytest sandbox as a trusted root-owned deployment tree.
    def trusted_directory(*args, **kwargs):
        pass

    monkeypatch.setattr(daemon, "_directory", trusted_directory)
    monkeypatch.setattr(recovery, "check_directory", trusted_directory)
    monkeypatch.setattr(service_paths, "check_directory", trusted_directory)
    original_lstat = Path.lstat

    def root_owned(path):
        info = original_lstat(path)
        return SimpleNamespace(st_uid=0, st_mode=info.st_mode)

    monkeypatch.setattr(Path, "lstat", root_owned)
    return [
        "--config",
        str(config),
        "--state-dir",
        str(state),
        "--runtime-dir",
        str(runtime),
        "--service-hosts-path",
        str(hosts),
    ]


def test_systemd_cleanup_preserves_outside_lines_with_invalid_config(
    paths, systemd_args
):
    _, _, hosts, config = paths
    original = b"127.0.0.1 localhost\r\n# preserve \xff\r\n"
    hosts.write_bytes(original)
    apply(hosts, ["stale.example"])
    config.write_text("invalid TOML")

    assert daemon.main([*systemd_args, "--cleanup-hosts"]) == 0
    assert hosts.read_bytes() == original
    assert daemon.main([*systemd_args, "--cleanup-hosts"]) == 0
    assert hosts.read_bytes() == original


def test_systemd_start_rejects_mismatched_hosts_path(
    paths, systemd_args, monkeypatch, capsys
):
    _, _, hosts, config = paths
    other = hosts.with_name("other")
    other.write_text(ORIGINAL)
    config.write_text(config.read_text().replace(str(hosts), str(other)))
    monkeypatch.setattr(
        daemon, "load_config", lambda path, **_: load_config(path, development=True)
    )

    assert daemon.main(systemd_args) == 1
    assert "must match" in capsys.readouterr().err
    assert hosts.read_text() == other.read_text() == ORIGINAL


def test_systemd_cleanup_rejects_symlink(paths, systemd_args):
    _, _, hosts, _ = paths
    actual = hosts.rename(hosts.with_name("actual"))
    apply(actual, ["stale.example"])
    before = actual.read_bytes()
    hosts.symlink_to(actual)

    assert daemon.main([*systemd_args, "--cleanup-hosts"]) == 1
    assert actual.read_bytes() == before


def test_systemd_cleanup_refuses_owned_runtime(paths, systemd_args, capsys):
    runtime, _, hosts, _ = paths
    apply(hosts, ["stale.example"])
    with daemon.own_runtime(runtime):
        assert daemon.main([*systemd_args, "--cleanup-hosts"]) == 1
    assert "already owns" in capsys.readouterr().err
    assert "stale.example" in hosts.read_text()


def test_systemd_cleanup_surfaces_unterminated_block(paths, systemd_args, capsys):
    _, _, hosts, _ = paths
    broken = ORIGINAL + "# >>> focusd managed block\n"
    hosts.write_text(broken)

    assert daemon.main([*systemd_args, "--cleanup-hosts"]) == 1
    assert "no end marker" in capsys.readouterr().err
    assert hosts.read_text() == broken


def test_recovery_entry_point_loads_without_calendar_dependencies():
    code = (
        "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
        "runpy.run_module('focus.recovery', run_name='__main__')"
    )
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            "-c",
            code,
            str(Path(daemon.__file__).parents[1]),
            "--help",
        ],
        capture_output=True,
        check=False,
        text=True,
        timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert "hosts_path" in result.stdout


def test_stop_cancels_startup_cache_and_reconciles_hosts(paths, monkeypatch):
    runtime, state, hosts, config_path = paths
    apply(hosts, ["stale.example"])
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def stalled(*_):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    monkeypatch.setattr(daemon, "load_cached_calendar", stalled, raising=False)

    async def run():
        service = daemon.FocusDaemon(
            load_config(config_path, development=True),
            runtime,
            state,
            os.getuid(),
            os.getgid(),
            FixtureWorker(),
        )
        stop = asyncio.Event()
        task = asyncio.create_task(service.run(stop))
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=3)
        assert cancelled.is_set()

    asyncio.run(run())
    assert hosts.read_text() == ORIGINAL
    assert not (runtime / "focus.sock").exists()


def test_broken_blocklist_still_blocks_and_reports_degraded(paths):
    runtime, state, hosts, config_path = paths
    blocklist = config_path.with_name("blocklist.toml")
    statuses = []
    for text in ('[categories]\nuflix = ["mirror.example"]\n', ""):
        blocklist.write_text(text)
        service = daemon.FocusDaemon(
            load_config(config_path, development=True),
            runtime,
            state,
            os.getuid(),
            os.getgid(),
            FixtureWorker(),
            now=lambda: CALENDAR_START,
        )
        service.policy.manual_on(1, CALENDAR_START)

        async def status(service=service):
            return service._dispatch({"command": "status"})

        statuses.append(asyncio.run(status()))
        assert ("0.0.0.0 mirror.example" in hosts.read_text()) is bool(text)
        assert "0.0.0.0 twitch.tv" in hosts.read_text()
    valid, broken = statuses
    assert valid["errors"] == []
    assert broken["errors"] == ["blocklist"]
    assert "uflix.cc" in broken["blocked_hosts"]
    assert valid.keys() == broken.keys()


@pytest.mark.parametrize("broken", [False, True])
def test_start_names_the_blocklist_source(paths, monkeypatch, capsys, broken):
    runtime, state, _, config_path = paths
    config_path.with_name("blocklist.toml").write_text(
        "" if broken else '[categories]\nuflix = ["mirror.example"]\n'
    )

    async def started(_):
        pass

    monkeypatch.setattr(daemon, "_run_service", started)
    args = ["--development", "--config", str(config_path)]
    args += ["--runtime-dir", str(runtime), "--state-dir", str(state)]
    assert daemon.main(args) == 0
    output = capsys.readouterr().err
    assert ("blocklist.toml refused: " in output) is broken
    source = "the packaged defaults" if broken else "blocklist.toml"
    assert f"focusd: site lists from {source}\n" in output
    assert "example.invalid" not in output
    assert "mirror.example" not in output
