"""Run deploy/update-focus in a throwaway checkout against a throwaway install.

The script copy has its system paths moved under tmp_path. The fake sudo logs
its arguments and drops the ownership flags, so nothing privileged runs.
"""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
WRAPPERS = ("focus", "focus-display", "focusd-cleanup")
SYSTEM_PATHS = ("/opt/focus", "/usr/local/bin", "/run/systemd/system")

pytestmark = [
    pytest.mark.skipif(os.geteuid() == 0, reason="the script refuses root"),
    pytest.mark.skipif(
        not Path("/usr/bin/python").exists(), reason="needs the system Python"
    ),
]

FAKE_SUDO = """#!/bin/sh
case "$1" in
    systemctl) ;;
    *) echo "sudo $*" >> "$FAKE_LOG" ;;
esac
if [ "$1" = install ]; then
    shift
    [ "$1" = -D ] && { shift; set -- -D "$@"; }
    exec /usr/bin/python -I -c '
import subprocess, sys
args = " ".join(sys.argv[1:]).replace("-o root -g root ", "").split(" ")
sys.exit(subprocess.call(["/usr/bin/install", *args]))' "$@"
fi
[ "$1" = systemctl ] && export FAKE_VIA_SUDO="sudo "
exec "$@"
"""

# The guard is active unless the override exists, like the real drop-in order.
FAKE_SYSTEMCTL = """#!/bin/sh
echo "${FAKE_VIA_SUDO:-}systemctl $*" >> "$FAKE_LOG"
guard=$FAKE_GUARD
if [ -e "$FAKE_OVERRIDE" ]; then
    guard=no
    touch "$FAKE_LOG.lifted"
fi
if [ "$FAKE_GUARD" = stuck ]; then
    guard=yes
    [ -e "$FAKE_LOG.lifted" ] && guard=no
fi
case "$*" in
    *RefuseManualStop*) echo "$guard" ;;
    *--user*LoadState*) echo "$FAKE_USER_LOAD" ;;
    *LoadState*) echo "$FAKE_SYSTEM_LOAD" ;;
    "try-restart focusd.service")
        [ "$guard" = yes ] && exit 1
        [ "$FAKE_RESTART" = interrupt ] && kill -TERM "$(cat "$FAKE_LOG.pid")"
        [ "$FAKE_RESTART" = fail ] && exit 1
        ;;
esac
exit 0
"""

# Stands in for the venv's Python: "pip install" unpacks the wheel.
FAKE_PYTHON = """#!/bin/sh
site=$(dirname "$0")/../site
case "$*" in
    *sysconfig*) echo "$site" ;;
    *" install "*)
        for wheel; do :; done
        rm -rf "$site"
        mkdir "$site"
        /usr/bin/python -I -m zipfile -e "$wheel" "$site"
        ;;
esac
"""


def write_executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(0o755)


class Install:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.checkout = tmp_path / "checkout"
        self.root = tmp_path / "root"
        self.pending = self.root / "opt/focus/update-pending"
        self.override = (
            self.root / "run/systemd/system/focusd.service.d/70-update-focus.conf"
        )
        self.log = tmp_path / "log"
        deploy = self.checkout / "deploy"
        deploy.mkdir(parents=True)
        for name in WRAPPERS:
            shutil.copy2(REPO / "deploy" / name, deploy / name)
        script = (REPO / "deploy/update-focus").read_text()
        for path in SYSTEM_PATHS:
            assert path in script
            script = script.replace(path, f"{self.root}{path}")
            (self.root / path[1:]).mkdir(parents=True)
        # Lets a fake signal the script itself.
        script = script.replace("set -eu\n", 'set -eu\necho $$ > "$FAKE_LOG.pid"\n', 1)
        write_executable(deploy / "update-focus", script)
        (self.checkout / "pyproject.toml").write_text(
            '[build-system]\nrequires = ["setuptools"]\n'
            'build-backend = "setuptools.build_meta"\n'
            '[project]\nname = "focus"\nversion = "0"\n'
            '[project.scripts]\nfocus = "focus:main"\n'
            '[tool.setuptools]\npackages = ["focus"]\n'
        )
        self.package = self.checkout / "focus"
        self.package.mkdir()
        (self.package / "__init__.py").write_text("")
        (self.package / "old.py").write_text("")
        write_executable(self.root / "opt/focus/venv/bin/python", FAKE_PYTHON)
        write_executable(tmp_path / "bin/sudo", FAKE_SUDO)
        write_executable(tmp_path / "bin/systemctl", FAKE_SYSTEMCTL)

    def update(self, guard="no", system="loaded", user="loaded", restart="ok"):
        self.log.write_text("")
        Path(f"{self.log}.lifted").unlink(missing_ok=True)
        stage = self.tmp / "stage"
        stage.mkdir(exist_ok=True)
        result = subprocess.run(
            [str(self.checkout / "deploy/update-focus")],
            env={
                "PATH": f"{self.tmp / 'bin'}:/usr/bin:/bin",
                "HOME": str(self.tmp),
                "TMPDIR": str(stage),
                "FAKE_LOG": str(self.log),
                "FAKE_OVERRIDE": str(self.override),
                "FAKE_GUARD": guard,
                "FAKE_SYSTEM_LOAD": system,
                "FAKE_USER_LOAD": user,
                "FAKE_RESTART": restart,
            },
            check=False,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert list(stage.iterdir()) == []
        log = self.log.read_text().replace(str(self.root), "").splitlines()
        # Only the calls that change something.
        return result, [line for line in log if " show " not in line]


@pytest.fixture
def install(tmp_path):
    """An install that matches its checkout."""
    install = Install(tmp_path)
    result, _ = install.update()
    assert result.returncode == 0, result.stderr
    return install


OVERRIDE = "/run/systemd/system/focusd.service.d/70-update-focus.conf"
RELOAD = "sudo systemctl daemon-reload"
RESTART = "sudo systemctl try-restart focusd.service"
RESTART_DISPLAY = "systemctl --user try-restart focus-display.service"
REMOVE_OVERRIDE = f"sudo rm -f -- {OVERRIDE}"
REMOVE_PENDING = "sudo rm -f -- /opt/focus/update-pending"


def test_first_update_installs_everything_and_restarts_both_services(tmp_path):
    install = Install(tmp_path)
    result, log = install.update()

    assert result.returncode == 0, result.stderr
    owned = "sudo install -o root -g root -m"
    assert log[0] == f"{owned} 0644 /dev/null /opt/focus/update-pending"
    assert "install --no-index --no-deps --force-reinstall" in log[1]
    assert log[1].endswith("focus-0-py3-none-any.whl")
    assert log[2] == "sudo /opt/focus/venv/bin/python -I -m pip check"
    assert log[3].startswith(f"{owned} 0600 ")
    assert log[3].endswith("focus-0-py3-none-any.whl /opt/focus/recovery.whl")
    assert log[4:] == [
        f"{owned} 0755 deploy/focusd-cleanup /opt/focus/focusd-cleanup",
        f"{owned} 0755 deploy/focus /usr/local/bin/focus",
        f"{owned} 0755 deploy/focus-display /usr/local/bin/focus-display",
        RESTART,
        RESTART_DISPLAY,
        REMOVE_PENDING,
    ]
    assert not install.pending.exists()


def test_unchanged_checkout_changes_nothing(install):
    cache = install.root / "opt/focus/venv/site/focus/__pycache__"
    cache.mkdir()
    (cache / "old.pyc").write_text("")

    result, log = install.update(guard="yes")

    assert result.returncode == 0, result.stderr
    assert "Already up to date" in result.stdout
    assert log == []


def test_changed_wrapper_installs_only_that_file(install):
    (install.checkout / "deploy/focus").write_text("#!/bin/sh\n# changed\n")

    result, log = install.update(guard="yes")

    assert result.returncode == 0, result.stderr
    assert log == [
        "sudo install -o root -g root -m 0755 deploy/focus /usr/local/bin/focus"
    ]


@pytest.mark.parametrize("change", ["edit", "add", "remove", "metadata", "script"])
def test_changed_package_is_installed_and_restarted(install, change):
    project = install.checkout / "pyproject.toml"
    if change == "edit":
        (install.package / "old.py").write_text("x = 1\n")
    elif change == "add":
        (install.package / "new.py").write_text("")
    elif change == "remove":
        (install.package / "old.py").unlink()
        # Left by an earlier in-tree build. It must not reach the wheel.
        stale = install.checkout / "build/lib/focus"
        stale.mkdir(parents=True)
        (stale / "old.py").write_text("")
    elif change == "metadata":
        project.write_text(project.read_text().replace('"0"', '"1"'))
    else:
        project.write_text(project.read_text().replace("focus:main", "focus:run"))

    result, log = install.update()

    assert result.returncode == 0, result.stderr
    assert any(line.endswith("/opt/focus/recovery.whl") for line in log)
    assert not any("/usr/local/bin" in line for line in log)
    assert log[-3:] == [RESTART, RESTART_DISPLAY, REMOVE_PENDING]
    assert install.update()[1] == []


def test_guard_is_lifted_only_around_the_focusd_restart(install):
    (install.package / "new.py").write_text("")

    result, log = install.update(guard="yes")

    assert result.returncode == 0, result.stderr
    assert log[-7].startswith("sudo install -D -o root -g root -m 0644 ")
    assert log[-7].endswith(f" {OVERRIDE}")
    assert log[-6:] == [
        RELOAD,
        RESTART,
        REMOVE_OVERRIDE,
        RELOAD,
        RESTART_DISPLAY,
        REMOVE_PENDING,
    ]
    assert not install.override.exists()


@pytest.mark.parametrize(("restart", "code"), [("fail", 1), ("interrupt", 143)])
def test_failed_restart_restores_guard_and_the_next_run_retries(install, restart, code):
    (install.package / "new.py").write_text("")

    result, log = install.update(guard="yes", restart=restart)

    assert result.returncode == code
    assert log[-3:] == [RESTART, REMOVE_OVERRIDE, RELOAD]
    assert not install.override.exists()
    assert install.pending.exists()

    result, log = install.update(guard="yes")
    assert result.returncode == 0, result.stderr
    assert RESTART in log
    assert not install.pending.exists()


def test_guard_that_does_not_come_back_is_an_error(install):
    (install.package / "new.py").write_text("")

    result, _ = install.update(guard="stuck")

    assert result.returncode == 1
    assert "could not restore the focusd stop guard" in result.stderr
    assert install.pending.exists()


def test_leftover_override_is_removed(install):
    install.override.parent.mkdir(parents=True, exist_ok=True)
    install.override.write_text("[Unit]\nRefuseManualStop=no\n")

    result, log = install.update(guard="yes")

    assert result.returncode == 0, result.stderr
    assert log == [REMOVE_OVERRIDE, RELOAD]


def test_units_that_are_not_installed_are_not_restarted(install):
    (install.package / "new.py").write_text("")

    result, log = install.update(system="not-found", user="not-found")

    assert result.returncode == 0, result.stderr
    assert not any("try-restart" in line for line in log)
    assert not install.pending.exists()
