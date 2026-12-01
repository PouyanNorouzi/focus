"""Linux app enforcement for an unprivileged desktop-user worker."""

import os
import re
import signal
from collections import defaultdict
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path

PROC = Path("/proc")
LUTRIS_SCRIPTS = {"/usr/bin/lutris", "/usr/share/lutris/bin/lutris-wrapper"}
PYTHON = re.compile(r"/usr/bin/python3(?:\.\d+)?")
PROCESS_GONE = (FileNotFoundError, ProcessLookupError, PermissionError)


@dataclass(frozen=True)
class Process:
    pid: int
    parent_pid: int
    fd: int
    launcher: bool


def _read_file(fd: int, name: str, limit: int = -1) -> str:
    with open(
        name,
        encoding="utf-8",
        errors="replace",
        opener=lambda path, flags: os.open(path, flags, dir_fd=fd),
    ) as file:
        return file.read(limit)


def _owned_by(fd: int, uid: int) -> bool:
    try:
        for line in _read_file(fd, "status").splitlines():
            if line.startswith("Uid:"):
                return line.split()[1:] == [str(uid)] * 4
    except PROCESS_GONE:
        pass
    return False


def _read_stat(fd: int) -> tuple[int, str] | None:
    try:
        stat = _read_file(fd, "stat")
        # Linux comm can contain spaces and closing parentheses.
        name, _, fields = stat.rpartition(")")
        name = name.split("(", 1)[1]
        state, parent, *_ = fields.split()
        if state not in {"Z", "X", "x"}:
            return int(parent), name
    except (*PROCESS_GONE, IndexError, ValueError):
        pass
    return None


def _is_launcher(fd: int, name: str) -> bool:
    if name in {"steam", "lutris"}:
        return True
    wrapper = name in {"lutris-wrapper", "lutris-wrapper:"}
    if not wrapper and not name.startswith("python3"):
        return False
    try:
        executable = os.readlink("exe", dir_fd=fd)
        if not PYTHON.fullmatch(executable):
            return False
        argv = _read_file(fd, "cmdline", 4096).split("\0", 2)
    except PROCESS_GONE:
        return False
    if len(argv) == 3 and argv[1] in LUTRIS_SCRIPTS:
        return True
    # The wrapper sets this process title after it becomes a child subreaper.
    return wrapper and argv[0].startswith("lutris-wrapper: ")


@contextmanager
def scan_processes(proc: Path, uid: int, tracked: dict[int, int]):
    """Yield a snapshot with process-bound descriptors valid inside the context."""
    with ExitStack() as handles:
        descriptors = {}
        for entry in proc.iterdir():
            if not entry.name.isascii() or not entry.name.isdecimal():
                continue
            pid = int(entry.name)
            if pid <= 1:
                continue
            fd = tracked.get(pid)
            if fd is not None and _owned_by(fd, uid) and _read_stat(fd) is not None:
                descriptors[pid] = fd
                continue
            try:
                fd = os.open(entry, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            except PROCESS_GONE:
                continue
            try:
                owned = _owned_by(fd, uid)
            except BaseException:
                os.close(fd)
                raise
            if owned:
                handles.callback(os.close, fd)
                descriptors[pid] = fd
            else:
                os.close(fd)

        snapshot = {}
        # Bind every candidate before reading PPIDs. Then verify liveness after
        # those reads so a recycled parent PID cannot create a false tree edge.
        for pid, fd in descriptors.items():
            stat = _read_stat(fd)
            if stat is not None:
                parent, name = stat
                snapshot[pid] = Process(pid, parent, fd, _is_launcher(fd, name))
        yield {
            pid: process
            for pid, process in snapshot.items()
            if _read_stat(process.fd) is not None
        }


def select_targets(
    snapshot: dict[int, Process], tracked: dict[int, int]
) -> list[Process]:
    children = defaultdict(list)
    pending = []
    for process in snapshot.values():
        if process.parent_pid in snapshot:
            children[process.parent_pid].append(process)
        else:
            pending.append((process, False))

    targets = []
    while pending:
        process, inherited = pending.pop()
        selected = (
            inherited or process.launcher or tracked.get(process.pid) == process.fd
        )
        if selected:
            targets.append(process)
        pending.extend((child, selected) for child in children[process.pid])

    # Reverse the parent-first traversal so descendants are signaled first.
    return targets[::-1]


def terminate_process(fd: int) -> bool:
    """Send SIGTERM using the same process handle used to read metadata."""
    try:
        signal.pidfd_send_signal(fd, signal.SIGTERM)
    except ProcessLookupError:
        return False
    return True


class AppWatcher:
    """Retain verified targets across sweeps within a single lock."""

    def __init__(self, desktop_uid: int, proc: Path = PROC):
        if desktop_uid <= 0:
            raise ValueError("The app watcher requires a non-root desktop UID")
        self._uid = desktop_uid
        self._proc = proc
        self._tracked: dict[int, int] = {}
        self._handles = ExitStack()

    def close(self) -> None:
        """Release retained descriptors at unlock or worker shutdown."""
        self._handles.close()
        self._tracked.clear()

    def enforce(self, locked: bool) -> list[int]:
        """Run one sweep and return the PIDs successfully sent SIGTERM."""
        if not locked:
            self.close()
            return []
        if os.getresuid() != (self._uid,) * 3:
            raise PermissionError("Run the app watcher as the configured desktop user")

        with scan_processes(self._proc, self._uid, self._tracked) as snapshot:
            targets = select_targets(snapshot, self._tracked)
            with ExitStack() as retained:
                tracked = {}
                for process in targets:
                    fd = os.dup(process.fd)
                    retained.callback(os.close, fd)
                    tracked[process.pid] = fd
                self.close()
                self._handles = retained.pop_all()
                self._tracked = tracked

            sent = []
            denied = False
            for pid, fd in tracked.items():
                try:
                    if _owned_by(fd, self._uid) and terminate_process(fd):
                        sent.append(pid)
                except PermissionError:
                    denied = True
            if denied:
                raise PermissionError("could not signal a selected launcher or game")
            return sent
