"""Run the process watcher in a separate, non-root process."""

import asyncio
import os
import resource
import socket
import subprocess
import sys
from contextlib import suppress
from pathlib import Path

from .processes import PROC, AppWatcher

SWEEP_TIMEOUT = 10
WORKER_NOFILE = 4096
DROP_PRIVILEGES = (
    "/usr/bin/setpriv",
    "--no-new-privs",
    "--inh-caps=-all",
    "--ambient-caps=-all",
)


def run(uid: int, proc: Path = PROC) -> int:
    if uid <= 0 or os.getresuid() != (uid,) * 3:
        return 1
    identity = Path("/proc/self/status").read_text()
    caps = {
        name: int(value, 16)
        for name, _, value in (line.partition(":") for line in identity.splitlines())
        if name in {"CapInh", "CapPrm", "CapEff", "CapAmb"}
    }
    if len(caps) != 4 or any(caps.values()):
        return 1

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if 0 <= soft < WORKER_NOFILE:
        target = (
            WORKER_NOFILE
            if hard == resource.RLIM_INFINITY
            else min(hard, WORKER_NOFILE)
        )
        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))

    watcher = AppWatcher(uid, proc)
    try:
        while sys.stdin.buffer.read(1) == b"1":
            try:
                watcher.enforce(True)
            except OSError:
                os.write(1, b"0")
            else:
                os.write(1, b"1")
    finally:
        watcher.close()
    return 0


class AppWorker:
    """Parent end of a private channel that requests locked sweeps."""

    def __init__(self, uid: int, gid: int):
        self.uid = uid
        self.gid = gid
        self.process: subprocess.Popen | None = None
        self.channel: socket.socket | None = None

    def _start(self) -> None:
        parent, child = socket.socketpair()
        parent.setblocking(False)
        identity = (
            {"user": self.uid, "group": self.gid, "extra_groups": ()}
            if os.geteuid() == 0
            else {}
        )
        try:
            with child:
                self.process = subprocess.Popen(
                    [
                        *DROP_PRIVILEGES,
                        sys.executable,
                        "-I",
                        "-m",
                        "focus.app_worker",
                        str(self.uid),
                    ],
                    stdin=child,
                    stdout=child,
                    stderr=subprocess.DEVNULL,
                    **identity,
                )
        except BaseException:
            parent.close()
            raise
        self.channel = parent

    async def sweep(self) -> None:
        if self.channel is None:
            self._start()
        channel = self.channel
        loop = asyncio.get_running_loop()
        try:
            async with asyncio.timeout(SWEEP_TIMEOUT):
                await loop.sock_sendall(channel, b"1")
                result = await loop.sock_recv(channel, 1)
            if not result:
                raise OSError("app watcher exited")
        except OSError:
            await self.close()
            raise
        if result != b"1":
            raise OSError("app watcher could not complete its sweep")

    async def close(self) -> None:
        if self.channel is not None:
            self.channel.close()
            self.channel = None
        if self.process is not None:
            process, self.process = self.process, None
            with suppress(ProcessLookupError):
                process.kill()
            await asyncio.to_thread(process.wait)


if __name__ == "__main__":
    raise SystemExit(run(int(sys.argv[1])))
