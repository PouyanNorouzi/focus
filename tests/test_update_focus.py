"""Run deploy/update-focus in a throwaway checkout with fake sudo and systemctl.

The fakes only record their arguments, so nothing privileged runs.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
DEPLOY_FILES = ("update-focus", "focus", "focus-display", "focusd-cleanup")

pytestmark = [
    pytest.mark.skipif(os.geteuid() == 0, reason="the script refuses root"),
    pytest.mark.skipif(
        not Path("/usr/bin/python").exists(), reason="needs the system Python"
    ),
]

FAKE_SUDO = """#!/bin/sh
echo "sudo $*" >> "$FAKE_LOG"
"""

FAKE_SYSTEMCTL = """#!/bin/sh
echo "systemctl $*" >> "$FAKE_LOG"
case "$*" in
    *RefuseManualStop*) echo "$FAKE_GUARD" ;;
    *--user*LoadState*) echo "$FAKE_USER_LOAD" ;;
    *LoadState*) echo "$FAKE_SYSTEM_LOAD" ;;
esac
"""


def write_executable(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o755)


def run_update(tmp_path: Path, guard="no", system_load="loaded", user_load="loaded"):
    checkout = tmp_path / "checkout"
    (checkout / "deploy").mkdir(parents=True)
    for name in DEPLOY_FILES:
        shutil.copy2(REPO / "deploy" / name, checkout / "deploy" / name)
    (checkout / "deploy" / "update-focus").chmod(0o755)
    (checkout / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["setuptools"]\n'
        'build-backend = "setuptools.build_meta"\n'
        '[project]\nname = "focus"\nversion = "0"\n'
        '[tool.setuptools]\npackages = ["focus"]\n'
    )
    (checkout / "focus").mkdir()
    (checkout / "focus" / "__init__.py").write_text("")

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_executable(bin_dir / "sudo", FAKE_SUDO)
    write_executable(bin_dir / "systemctl", FAKE_SYSTEMCTL)
    log = tmp_path / "log"
    log.touch()

    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path),
        "FAKE_LOG": str(log),
        "FAKE_GUARD": guard,
        "FAKE_SYSTEM_LOAD": system_load,
        "FAKE_USER_LOAD": user_load,
    }
    result = subprocess.run(
        [str(checkout / "deploy" / "update-focus")],
        env=env,
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    return result, log.read_text().splitlines()


def test_update_installs_everything_and_restarts_both_services(tmp_path):
    result, log = run_update(tmp_path)

    assert result.returncode == 0, result.stderr
    sudo = [line for line in log if line.startswith("sudo ")]
    assert "install --no-index --no-deps --force-reinstall" in sudo[0]
    assert sudo[0].endswith("focus-0-py3-none-any.whl")
    assert sudo[1] == "sudo /opt/focus/venv/bin/python -I -m pip check"
    assert sudo[2].startswith("sudo install -o root -g root -m 0600 ")
    assert sudo[2].endswith("focus-0-py3-none-any.whl /opt/focus/recovery.whl")
    install = "sudo install -o root -g root -m 0755"
    assert sudo[3:] == [
        f"{install} deploy/focusd-cleanup /opt/focus/focusd-cleanup",
        f"{install} deploy/focus /usr/local/bin/focus",
        f"{install} deploy/focus-display /usr/local/bin/focus-display",
        "sudo systemctl try-restart focusd.service",
    ]
    # The user service restarts as the invoking user, after the install.
    assert log[-1] == "systemctl --user try-restart focus-display.service"
    assert not any("--user" in line for line in sudo)


def test_active_stop_guard_stops_before_any_change(tmp_path):
    result, log = run_update(tmp_path, guard="yes")

    assert result.returncode == 1
    assert "stop guard is active" in result.stderr
    assert "emergency-stop-and-maintenance" in result.stderr
    assert not any(line.startswith("sudo ") for line in log)
    assert not any("try-restart" in line for line in log)


def test_update_skips_restart_of_units_that_are_not_installed(tmp_path):
    result, log = run_update(tmp_path, system_load="not-found", user_load="not-found")

    assert result.returncode == 0, result.stderr
    assert any("/usr/local/bin/focus-display" in line for line in log)
    assert not any("try-restart" in line for line in log)
