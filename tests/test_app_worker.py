import asyncio
import os
import signal
import socket
import subprocess
import sys

import pytest

from focus import app_worker


@pytest.mark.skipif(os.geteuid() == 0, reason="requires a non-root worker")
def test_worker_stays_within_descriptor_budget(tmp_path):
    for pid in range(10, 1210):
        entry = tmp_path / str(pid)
        entry.mkdir()
        uid = os.getuid()
        (entry / "status").write_text(f"Uid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
        name, parent = ("steam", 1) if pid == 10 else ("game", 10)
        (entry / "stat").write_text(f"{pid} ({name}) S {parent}\n")

    output = subprocess.run(
        [
            *app_worker.DROP_PRIVILEGES,
            sys.executable,
            "-c",
            (
                "import os, resource, sys; from pathlib import Path; "
                "from focus.app_worker import run; "
                "from focus import processes; "
                "processes.terminate_process = lambda _: True; "
                "resource.setrlimit(resource.RLIMIT_NOFILE, (128, 4096)); "
                "sys.exit(run(os.getuid(), Path(sys.argv[1])))"
            ),
            str(tmp_path),
        ],
        input=b"11",
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert output.returncode == 0, output.stderr.decode()
    assert output.stdout == b"11"


def test_worker_checks_the_entire_uid_tuple(monkeypatch, tmp_path):
    monkeypatch.setattr(os, "getresuid", lambda: (1000, 1000, 0))
    assert app_worker.run(1000, tmp_path) != 0


@pytest.mark.skipif(os.geteuid() == 0, reason="requires a non-root worker")
def test_worker_launches_isolated_module_and_exits_on_eof():
    async def run():
        worker = app_worker.AppWorker(os.getuid(), os.getgid())
        worker._start()
        try:
            # EOF exercises the actual worker entry point without scanning the desktop.
            worker.channel.shutdown(socket.SHUT_WR)
            assert await asyncio.to_thread(worker.process.wait, 4) == 0
        finally:
            await worker.close()

    asyncio.run(run())


def test_worker_timeout_reaps_unresponsive_child(monkeypatch):
    spawn = subprocess.Popen
    children = []

    def stall(_, **kwargs):
        child = spawn([sys.executable, "-c", "import time; time.sleep(60)"], **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(subprocess, "Popen", stall)
    monkeypatch.setattr(app_worker, "SWEEP_TIMEOUT", 0.1)

    async def run():
        worker = app_worker.AppWorker(os.getuid(), os.getgid())
        with pytest.raises(TimeoutError):
            await worker.sweep()
        assert children[0].returncode == -signal.SIGKILL

    asyncio.run(run())
