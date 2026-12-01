import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from focus import processes

UID = 1000


def write_process(proc, pid, name, parent, *, uid=UID, state="S", args=(), exe=None):
    directory = proc / str(pid)
    directory.mkdir(exist_ok=True)
    fields = [state, str(parent), *(["0"] * 17), "100"]
    (directory / "stat").write_text(f"{pid} ({name}) " + " ".join(fields))
    (directory / "status").write_text(f"Uid:\t{uid}\t{uid}\t{uid}\t{uid}\n")
    if args:
        (directory / "cmdline").write_bytes(
            b"\0".join(os.fsencode(a) for a in args) + b"\0"
        )
    if exe:
        (directory / "exe").symlink_to(exe)
    return directory


def order_scan(monkeypatch, proc, *, reverse=False):
    iterdir = Path.iterdir

    def ordered(path):
        entries = iterdir(path)
        return iter(sorted(entries, reverse=reverse)) if path == proc else entries

    monkeypatch.setattr(Path, "iterdir", ordered)


@pytest.fixture
def watcher(tmp_path, monkeypatch, request):
    monkeypatch.setattr(processes.os, "getresuid", lambda: (UID,) * 3)
    watcher = processes.AppWatcher(UID, tmp_path)
    request.addfinalizer(watcher.close)
    return watcher


@pytest.fixture
def sent(monkeypatch):
    sent = []

    def send(fd, sig):
        assert sig == signal.SIGTERM
        sent.append(int(Path(os.readlink(f"/proc/self/fd/{fd}")).name))

    monkeypatch.setattr(processes.signal, "pidfd_send_signal", send)
    return sent


def test_nested_launchers_and_deep_descendants_stop_child_first(
    tmp_path, watcher, sent, monkeypatch
):
    write_process(tmp_path, 11, "lutris", 10)
    write_process(tmp_path, 10, "steam", 1)
    write_process(tmp_path, 12, "wrapper ) name", 11)
    write_process(tmp_path, 13, "game", 12)
    write_process(tmp_path, 20, "steam-other", 1)
    write_process(tmp_path, 21, "game", 20)
    (tmp_path / "30").mkdir()
    order_scan(monkeypatch, tmp_path, reverse=True)

    assert watcher.enforce(False) == []
    assert watcher.enforce(True) == [13, 12, 11, 10]
    assert sent == [13, 12, 11, 10]


def test_only_the_desktop_users_launcher_trees_are_selected(tmp_path, watcher, sent):
    write_process(tmp_path, 10, "steam", 1)
    write_process(tmp_path, 11, "helper", 10, uid=0)
    write_process(tmp_path, 12, "apparently unrelated", 11)
    write_process(tmp_path, 20, "lutris", 1, uid=1001)
    write_process(tmp_path, 21, "other account's game", 20, uid=1001)
    write_process(tmp_path, 30, "game", 10)

    assert watcher.enforce(True) == [30, 10]
    assert sent == [30, 10]


def test_locked_sweep_rejects_a_privileged_caller(tmp_path, watcher, sent, monkeypatch):
    write_process(tmp_path, 10, "steam", 1)
    monkeypatch.setattr(processes.os, "getresuid", lambda: (0, UID, 0))

    with pytest.raises(PermissionError):
        watcher.enforce(True)
    assert sent == []


def test_recognizes_lutris_entry_point_and_detached_wrapper(tmp_path, watcher, sent):
    python = "/usr/bin/python3.14"
    write_process(
        tmp_path, 10, "python3", 1, exe=python, args=["python3", "/usr/bin/lutris"]
    )
    write_process(
        tmp_path, 20, "lutris-wrapper:", 1, exe=python, args=["lutris-wrapper: game"]
    )
    write_process(tmp_path, 21, "game", 20)
    write_process(
        tmp_path,
        30,
        "python3",
        1,
        exe=python,
        args=["python3", "/usr/share/lutris/bin/lutris-wrapper"],
    )
    write_process(
        tmp_path, 40, "python3", 1, exe=python, args=["python3", "/tmp/lutris"]
    )
    write_process(
        tmp_path,
        50,
        "python3",
        1,
        exe=python,
        args=["python3", "/tmp/editor", "/usr/bin/lutris"],
    )
    write_process(
        tmp_path,
        60,
        "python3",
        1,
        exe="/usr/bin/bash",
        args=["python3", "/usr/bin/lutris"],
    )

    assert set(watcher.enforce(True)) == {10, 20, 21, 30}
    assert set(sent) == {10, 20, 21, 30}
    assert sent.index(21) < sent.index(20)


def test_surviving_game_is_tracked_until_unlock(tmp_path, watcher, sent):
    write_process(tmp_path, 10, "steam", 1)
    write_process(tmp_path, 11, "game", 10)
    assert watcher.enforce(True) == [11, 10]

    write_process(tmp_path, 10, "steam", 1, state="Z")
    write_process(tmp_path, 11, "game", 1)
    write_process(tmp_path, 12, "new child", 11)
    assert watcher.enforce(True) == [12, 11]

    assert watcher.enforce(False) == []
    assert watcher.enforce(True) == []
    assert sent == [11, 10, 12, 11]


def test_signal_uses_original_descriptor_when_pid_path_is_replaced(
    tmp_path, watcher, monkeypatch
):
    directory = write_process(tmp_path, 10, "steam", 1)
    old_inode = directory.stat().st_ino

    def send(fd, sig):
        directory.rename(tmp_path / "old-process")
        write_process(tmp_path, 10, "editor", 1)
        assert os.fstat(fd).st_ino == old_inode
        assert os.fstat(fd).st_ino != directory.stat().st_ino
        raise ProcessLookupError

    monkeypatch.setattr(processes.signal, "pidfd_send_signal", send)
    assert watcher.enforce(True) == []


def test_reused_pid_does_not_inherit_game_tracking(tmp_path, watcher, sent):
    launcher = write_process(tmp_path, 10, "steam", 1)
    game = write_process(tmp_path, 11, "game", 10)
    assert watcher.enforce(True) == [11, 10]

    write_process(tmp_path, 10, "steam", 1, state="Z")
    write_process(tmp_path, 11, "game", 1, state="Z")
    launcher.rename(tmp_path / "old-launcher")
    game.rename(tmp_path / "old-game")
    write_process(tmp_path, 11, "editor", 1)

    assert watcher.enforce(True) == []
    assert sent == [11, 10]


def test_parent_that_exits_during_scan_does_not_qualify_new_child(
    tmp_path, watcher, sent, monkeypatch
):
    launcher = write_process(tmp_path, 10, "steam", 1)
    write_process(tmp_path, 11, "editor", 10)
    order_scan(monkeypatch, tmp_path)
    open_file = os.open

    def open_during_exit(path, flags, *args, dir_fd=None):
        if (
            path == "stat"
            and not (tmp_path / "old-launcher").exists()
            and os.readlink(f"/proc/self/fd/{dir_fd}") == str(tmp_path / "11")
        ):
            write_process(tmp_path, 10, "steam", 1, state="Z")
            launcher.rename(tmp_path / "old-launcher")
            write_process(tmp_path, 10, "unrelated replacement", 1)
        return open_file(path, flags, *args, dir_fd=dir_fd)

    monkeypatch.setattr(processes.os, "open", open_during_exit)
    assert watcher.enforce(True) == []
    assert sent == []


@pytest.mark.parametrize("error", [PermissionError, ProcessLookupError])
def test_per_target_signal_error_allows_sweep_to_continue(
    tmp_path, watcher, monkeypatch, error
):
    write_process(tmp_path, 10, "steam", 1)
    write_process(tmp_path, 11, "helper", 10)
    attempted = []

    def send(fd, sig):
        assert sig == signal.SIGTERM
        pid = int(Path(os.readlink(f"/proc/self/fd/{fd}")).name)
        attempted.append(pid)
        if pid == 11:
            raise error

    monkeypatch.setattr(processes.signal, "pidfd_send_signal", send)
    if error is PermissionError:
        with pytest.raises(PermissionError, match="selected"):
            watcher.enforce(True)
    else:
        assert watcher.enforce(True) == [10]
    assert attempted == [11, 10]


def test_proc_directory_handle_can_signal_a_disposable_child():
    with subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"]
    ) as child:
        try:
            fd = os.open(f"/proc/{child.pid}", os.O_RDONLY | os.O_DIRECTORY)
            try:
                assert processes.terminate_process(fd)
                assert child.wait(timeout=5) == -signal.SIGTERM
            finally:
                os.close(fd)
        finally:
            if child.poll() is None:
                child.kill()
