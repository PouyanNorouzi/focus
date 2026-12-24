"""Calendar-driven hosts enforcement and the local focus socket."""

import argparse
import asyncio
import json
import os
import pwd
import re
import signal
import stat
import sys
import time
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path

from . import fetch, ipc
from .app_worker import AppWorker
from .bedtime import display_phase
from .blocklist import hosts_for, site_roots
from .calendar_feed import load_cached_calendar, refresh_calendar
from .config import (
    BLOCKLIST_NAME,
    DEFAULT_CONFIG_PATH,
    Config,
    ConfigError,
    load_config,
)
from .hosts import HostsError, apply
from .policy import FocusPolicy, RequestError
from .recovery import cleanup_hosts
from .service_paths import check_directory as _directory
from .service_paths import check_production_hosts as _production_hosts
from .service_paths import own_runtime

DEFAULT_STATE_DIR = Path("/var/lib/focus")
SOCKET_NAME = ipc.DEFAULT_SOCKET.name
CALENDAR_LINK = re.compile(r"https?://\S*(?:\.ics\b|/calendar/ical/)", re.IGNORECASE)

MAX_CLIENTS = 32


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


class FocusDaemon:
    def __init__(
        self,
        config: Config,
        runtime: Path,
        state: Path,
        uid: int,
        gid: int,
        watcher: AppWorker,
        *,
        now=lambda: datetime.now(UTC),
        elapsed=lambda: time.clock_gettime(time.CLOCK_BOOTTIME),
    ):
        self.config = config
        self.socket = runtime / SOCKET_NAME
        self.cache = state / "calendar.ics"
        self.reason_log = state / "overrides.log"
        self.uid = uid
        self.gid = gid
        self.watcher = watcher
        self.now = now
        self.elapsed = elapsed
        self.policy = FocusPolicy(
            config.lock_keywords,
            wait=config.youtube_wait_seconds,
            duration=config.youtube_duration_seconds,
        )
        self.calendar_source = "unavailable"
        # The blocklist is read once, so its error lasts until the next start.
        self.errors: set[str] = {"blocklist"} if config.blocklist_error else set()
        self.wake = asyncio.Event()
        self.clients: set[asyncio.Task] = set()
        self.applied_hosts: tuple[bool, bool] | None = None
        self.hosts_check_at = 0.0

    def _health(self, component: str, healthy: bool) -> None:
        if healthy:
            self.errors.discard(component)
        elif component not in self.errors:
            self.errors.add(component)
            print(f"focusd: {component} enforcement failed", file=sys.stderr)

    def _reconcile_hosts(
        self, now: datetime, elapsed: float, *, force: bool = False
    ) -> None:
        desired = (
            self.policy.status(now).locked,
            self.policy.youtube_open(now, elapsed),
        )
        clock = asyncio.get_running_loop().time()
        if not force and desired == self.applied_hosts and clock < self.hosts_check_at:
            return
        self.hosts_check_at = clock + 1
        try:
            apply(
                self.config.hosts_path,
                hosts_for(*desired, categories=self.config.categories),
            )
        except HostsError:
            self._health("hosts", False)
        else:
            self._health("hosts", True)
        self.applied_hosts = desired

    def _record_reason(self, reason: str, now: datetime) -> None:
        with os.fdopen(
            os.open(
                self.reason_log,
                os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600,
            ),
            "a",
            encoding="utf-8",
        ) as log:
            info = os.fstat(log.fileno())
            if (
                not stat.S_ISREG(info.st_mode)
                or info.st_uid != os.geteuid()
                or info.st_mode & 0o077
            ):
                raise OSError("unsafe reason log")
            log.write(json.dumps({"at": now.isoformat(), "reason": reason}) + "\n")
            log.flush()
            os.fsync(log.fileno())

    def _dispatch(self, payload: object) -> dict:
        if not isinstance(payload, dict):
            raise RequestError("request must be a JSON object")
        command = payload.get("command")
        now, elapsed = self.now(), self.elapsed()
        if command == "status" and payload.keys() == {"command"}:
            pass
        elif command == "on" and payload.keys() <= {"command", "minutes"}:
            minutes = payload.get("minutes")
            if "minutes" in payload and type(minutes) is not int:
                raise RequestError("minutes must be a positive whole number")
            self.policy.manual_on(minutes, now)
            self.wake.set()
        elif (
            command == "override"
            and payload.keys() == {"command", "category", "reason"}
            and payload["category"] == "youtube"
        ):
            reason = payload["reason"]
            if (
                not isinstance(reason, str)
                or not 1 <= len(reason.strip()) <= 500
                or not reason.isprintable()
                or self.config.calendar_url in reason
                or CALENDAR_LINK.search(reason)
            ):
                raise RequestError("enter a short, single-line reason without secrets")
            try:
                self.policy.request_override(
                    reason.strip(),
                    now,
                    lambda text: self._record_reason(text, now),
                    elapsed=elapsed,
                )
            except OSError:
                raise RequestError("could not record the override reason") from None
            self.wake.set()
        else:
            raise RequestError("unsupported command or arguments")

        self._reconcile_hosts(now, elapsed)
        state = self.policy.status(now)
        starts, expires = self.policy.override_window(now, elapsed)
        title = "".join(c for c in (state.title or "") if c.isprintable())[:200]
        youtube_open = (
            self.policy.youtube_open(now, elapsed) and "hosts" not in self.errors
        )
        return {
            "ok": True,
            "locked": state.locked,
            "title": title or None,
            "until": _iso(state.until),
            "calendar": self.calendar_source,
            "display_phase": (
                None
                if self.calendar_source == "unavailable"
                else display_phase(
                    self.policy.events,
                    now,
                    self.config.wind_down_titles,
                    self.config.wake_titles,
                )
            ),
            "youtube_starts": _iso(starts),
            "youtube_until": _iso(expires),
            "youtube_open": youtube_open,
            # Read-only: lets the Zen companion show its block page for the
            # same sites the hosts file blocks right now.
            "blocked_hosts": site_roots(
                hosts_for(state.locked, youtube_open, categories=self.config.categories)
            ),
            "errors": sorted(self.errors),
        }

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        if len(self.clients) >= MAX_CLIENTS:
            writer.close()
            return
        task = asyncio.current_task()
        self.clients.add(task)
        try:
            async with asyncio.timeout(ipc.SERVER_TIMEOUT):
                try:
                    if ipc.peer_uid(writer.get_extra_info("socket")) != self.uid:
                        raise RequestError("unauthorized local user")
                    line = await reader.readline()
                    if len(line) > ipc.REQUEST_LIMIT or not line.endswith(b"\n"):
                        raise ValueError("invalid frame")
                    reply = self._dispatch(json.loads(line))
                except RequestError as exc:
                    reply = {"ok": False, "error": str(exc)}
                except (ValueError, RecursionError):
                    reply = {"ok": False, "error": "invalid or oversized request"}
                writer.write(ipc.encode(reply))
                await writer.drain()
        except OSError:
            pass
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()
            self.clients.discard(task)

    async def _sweep(self) -> None:
        try:
            await self.watcher.sweep()
        except OSError:
            self._health("apps", False)
        else:
            self._health("apps", True)

    async def _enforce(self, stop: asyncio.Event) -> None:
        loop = asyncio.get_running_loop()
        poll = 0.0
        next_sweep = 0.0
        sweep = None
        refresh = None
        interval = self.config.poll_interval_seconds
        try:
            while not stop.is_set():
                self.wake.clear()
                now, elapsed = self.now(), self.elapsed()
                clock = loop.time()
                if refresh is not None and refresh.done():
                    snapshot = refresh.result()
                    refresh = None
                    if snapshot is not None:
                        text, self.policy.events = snapshot
                        fetch.write_cache(self.cache, text)
                        self.calendar_source = "live"
                    elif self.calendar_source == "live":
                        self.calendar_source = "cached"
                if refresh is None and clock >= poll:
                    refresh = asyncio.create_task(
                        refresh_calendar(self.config.calendar_url, now)
                    )
                    refresh.add_done_callback(lambda _: self.wake.set())
                    poll = int(clock) + interval

                self._reconcile_hosts(now, elapsed)
                locked = self.policy.status(now)
                if not locked.locked and sweep is not None:
                    sweep.cancel()
                    await asyncio.gather(sweep, return_exceptions=True)
                    await self.watcher.close()
                    sweep = None
                    next_sweep = 0
                    self._health("apps", True)
                if (
                    locked.locked
                    and clock >= next_sweep
                    and (sweep is None or sweep.done())
                ):
                    sweep = asyncio.create_task(self._sweep())
                    next_sweep = int(clock) + interval

                # Recheck wall time at least once a second for clock jumps.
                delay = 1.0
                starts, expires = self.policy.override_window(now, elapsed)
                deadlines = [
                    locked.until,
                    starts if starts and starts > now else expires,
                ]
                for deadline in deadlines:
                    if deadline is not None:
                        delay = min(delay, max(0, (deadline - now).total_seconds()))
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.wake.wait(), timeout=delay)
        finally:
            tasks = [task for task in (refresh, sweep) if task is not None]
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def run(self, stop: asyncio.Event) -> None:
        with own_runtime(self.socket.parent):
            if self.socket.exists() or self.socket.is_symlink():
                if not stat.S_ISSOCK(self.socket.lstat().st_mode):
                    raise ConfigError("runtime socket path contains another file")
                self.socket.unlink()

            server = None
            stopping = asyncio.create_task(stop.wait())
            try:
                cache = asyncio.create_task(
                    load_cached_calendar(self.cache, self.now())
                )
                try:
                    await asyncio.wait(
                        (cache, stopping), return_when=asyncio.FIRST_COMPLETED
                    )
                    if stop.is_set():
                        return
                    events = cache.result()
                    if events is not None:
                        self.policy.events = events
                        self.calendar_source = "cached"
                finally:
                    if not cache.done():
                        cache.cancel()
                        await asyncio.gather(cache, return_exceptions=True)
                self._reconcile_hosts(self.now(), self.elapsed(), force=True)

                server = await asyncio.start_unix_server(
                    self._handle,
                    self.socket,
                    limit=ipc.REQUEST_LIMIT,
                    backlog=MAX_CLIENTS,
                    start_serving=False,
                )
                if os.geteuid() == 0:
                    os.chown(self.socket, 0, self.gid)
                self.socket.chmod(0o660)
                await server.start_serving()

                enforce = asyncio.create_task(self._enforce(stop))
                try:
                    await asyncio.wait(
                        (enforce, stopping), return_when=asyncio.FIRST_COMPLETED
                    )
                    if enforce.done():
                        enforce.result()
                finally:
                    enforce.cancel()
                    await asyncio.gather(enforce, return_exceptions=True)
            finally:
                stopping.cancel()
                await asyncio.gather(stopping, return_exceptions=True)
                if server is not None:
                    server.close()
                try:
                    apply(self.config.hosts_path, [])
                finally:
                    for client in self.clients:
                        client.cancel()
                    await asyncio.gather(*self.clients, return_exceptions=True)
                    if server is not None:
                        await server.wait_closed()
                        self.socket.unlink(missing_ok=True)
                    await self.watcher.close()


def _desktop_identity(config: Config, development: bool) -> tuple[int, int]:
    if development and os.getresuid() != (os.getuid(),) * 3:
        raise ConfigError("development mode requires an unprivileged account")
    try:
        if config.desktop_user is not None:
            account = pwd.getpwnam(config.desktop_user)
        elif development:
            account = pwd.getpwuid(os.getuid())
        else:
            raise ConfigError("apps.desktop_user is required in production")
    except KeyError:
        raise ConfigError("desktop user does not exist") from None
    if account.pw_uid == 0 or (development and account.pw_uid != os.getuid()):
        raise ConfigError("the app watcher requires the non-root desktop account")
    return account.pw_uid, account.pw_gid


async def _run_service(service: FocusDaemon) -> None:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stop.set)
    try:
        await service.run(stop)
    finally:
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.remove_signal_handler(sig)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="focusd", description=__doc__)
    parser.add_argument("--development", action="store_true")
    parser.add_argument("--config", type=Path)
    parser.add_argument("--runtime-dir", type=Path)
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--service-hosts-path", type=Path)
    parser.add_argument("--cleanup-hosts", action="store_true")
    args = parser.parse_args(argv)
    if args.development and None in (args.config, args.runtime_dir, args.state_dir):
        parser.error("development requires --config, --runtime-dir, and --state-dir")
    if args.development and (args.cleanup_hosts or args.service_hosts_path is not None):
        parser.error("systemd hosts options require production mode")
    if args.cleanup_hosts and args.service_hosts_path is None:
        parser.error("--cleanup-hosts requires --service-hosts-path")
    try:
        if not args.development and os.getresuid() != (0, 0, 0):
            raise ConfigError("production focusd requires root")
        runtime = args.runtime_dir or ipc.DEFAULT_SOCKET.parent
        if args.cleanup_hosts:
            cleanup_hosts(args.service_hosts_path, runtime)
            return 0

        config_path = args.config or DEFAULT_CONFIG_PATH
        if not args.development:
            _directory(config_path.parent, private=False, production=True)
        config = load_config(config_path, development=args.development)
        if config.blocklist_error is not None:
            print(
                f"focusd: {BLOCKLIST_NAME} refused: {config.blocklist_error}",
                file=sys.stderr,
            )
        print(f"focusd: site lists from {config.blocklist_source}", file=sys.stderr)
        if args.development:
            system_hosts = Path("/etc/hosts")
            if config.hosts_path.resolve() == system_hosts.resolve() or (
                config.hosts_path.exists() and config.hosts_path.samefile(system_hosts)
            ):
                raise ConfigError("development requires a temporary hosts file")
        else:
            if (
                args.service_hosts_path is not None
                and config.hosts_path != args.service_hosts_path
            ):
                raise ConfigError("hosts.path must match the systemd hosts path")
            _production_hosts(config.hosts_path)
        state = args.state_dir or DEFAULT_STATE_DIR
        _directory(runtime, private=args.development, production=not args.development)
        _directory(state, private=True, production=not args.development)
        uid, gid = _desktop_identity(config, args.development)
        service = FocusDaemon(config, runtime, state, uid, gid, AppWorker(uid, gid))
        asyncio.run(_run_service(service))
    except (ConfigError, HostsError) as exc:
        print(f"focusd: {exc}", file=sys.stderr)
        return 1
    except (OSError, RuntimeError):
        print("focusd: could not run or clean up the service", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
