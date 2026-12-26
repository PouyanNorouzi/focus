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
    sh) echo "sudo sh" >> "$FAKE_LOG" ;;
    *) echo "sudo $*" >> "$FAKE_LOG" ;;
esac
if [ "$1 $2 $3 $4 $5" = "install -o root -g root" ]; then
    shift 5
    exec /usr/bin/install "$@"
fi
export FAKE_VIA_SUDO="sudo "
exec "$@"
"""

# FAKE_STATE files hold what systemd has loaded: focusd's state, and whether
# the override applied at the last reload.
FAKE_SYSTEMCTL = """#!/bin/sh
echo "${FAKE_VIA_SUDO:-}systemctl $*" >> "$FAKE_LOG"
loaded="$FAKE_STATE.override"
guard=$FAKE_GUARD
[ "$guard" = stuck ] && guard=yes
[ -e "$loaded" ] && guard=no
case "$*" in
    *RefuseManualStop*) echo "$guard" ;;
    *NeedDaemonReload*)
        [ -e "$loaded" ] && [ ! -e "$FAKE_OVERRIDE" ] && echo yes || echo no ;;
    *ActiveState*) cat "$FAKE_STATE" ;;
    *--user*LoadState*)
        [ "$FAKE_USER_LOAD" = unreachable ] && exit 1
        echo "$FAKE_USER_LOAD"
        ;;
    daemon-reload)
        if [ -e "$FAKE_OVERRIDE" ]; then
            touch "$loaded"
        elif [ "$FAKE_GUARD" != stuck ]; then
            rm -f "$loaded"
        fi
        ;;
    "restart focusd.service")
        [ "$guard" = yes ] && exit 1
        echo active > "$FAKE_STATE"
        case "$FAKE_RESTART" in
            interrupt) kill -TERM "$PPID" "$(cat "$FAKE_LOG.pid")" ;;
            fail) echo failed > "$FAKE_STATE"; exit 1 ;;
            crash) echo activating > "$FAKE_STATE" ;;
        esac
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
        write_executable(tmp_path / "bin/sleep", "#!/bin/sh\n")
        self.state = tmp_path / "state"
        self.state.write_text("active\n")
        self.loaded_override = tmp_path / "state.override"

    def update(self, guard="no", user="loaded", restart="ok"):
        self.log.write_text("")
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
                "FAKE_STATE": str(self.state),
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
RESTART = "sudo systemctl restart focusd.service"
RESTART_DISPLAY = "systemctl --user try-restart focus-display.service"
REMOVE_OVERRIDE = f"sudo rm -f -- {OVERRIDE}"
REMOVE_PENDING = "sudo rm -f -- /opt/focus/update-pending"


def test_first_update_installs_everything_and_restarts_both_services(tmp_path):
    install = Install(tmp_path)
    result, log = install.update()

    assert result.returncode == 0, result.stderr
    owned = "sudo install -o root -g root -m"
    assert log[0].startswith(f"{owned} 0644 ")
    assert log[0].endswith("/pending /opt/focus/update-pending")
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
    assert log[-6:] == [
        "sudo sh",
        RELOAD,
        RESTART,
        RELOAD,
        RESTART_DISPLAY,
        REMOVE_PENDING,
    ]
    assert not install.override.exists()
    assert not install.loaded_override.exists()


@pytest.mark.parametrize(
    ("restart", "code"), [("fail", 1), ("crash", 1), ("interrupt", 143)]
)
@pytest.mark.parametrize("guard", ["yes", "no"])
def test_failed_restart_keeps_the_guard_and_the_next_run_retries(
    install, guard, restart, code
):
    (install.package / "new.py").write_text("")

    result, log = install.update(guard=guard, restart=restart)

    assert result.returncode == code
    assert RESTART in log
    assert not install.override.exists()
    assert not install.loaded_override.exists()
    assert install.pending.read_text() == "yes\n"

    # The unit can end up dead. The rerun must start it again.
    install.state.write_text("failed\n")
    result, log = install.update(guard=guard)
    assert result.returncode == 0, result.stderr
    assert RESTART in log
    assert install.state.read_text() == "active\n"
    assert not install.pending.exists()


def test_guard_that_does_not_come_back_is_an_error(install):
    (install.package / "new.py").write_text("")

    result, _ = install.update(guard="stuck")

    assert result.returncode == 1
    assert "could not restore the focusd stop guard" in result.stderr
    assert install.pending.exists()


@pytest.mark.parametrize("on_disk", [True, False])
def test_leftover_override_is_removed(install, on_disk):
    install.loaded_override.touch()
    if on_disk:
        install.override.parent.mkdir(parents=True, exist_ok=True)
        install.override.write_text("[Unit]\nRefuseManualStop=no\n")

    result, log = install.update(guard="yes")

    assert result.returncode == 0, result.stderr
    assert log == [REMOVE_OVERRIDE, RELOAD]
    assert not install.override.exists()
    assert not install.loaded_override.exists()


def test_stopped_or_missing_units_are_left_alone(install):
    (install.package / "new.py").write_text("")
    install.state.write_text("inactive\n")

    result, log = install.update(guard="yes", user="not-found")

    assert result.returncode == 0, result.stderr
    assert not any("restart" in line for line in log)
    assert not install.pending.exists()


def test_unreachable_user_session_leaves_the_update_pending(install):
    (install.package / "new.py").write_text("")

    result, log = install.update(user="unreachable")

    assert result.returncode == 1
    assert RESTART in log
    assert install.pending.exists()
    assert RESTART_DISPLAY in install.update()[1]
    assert not install.pending.exists()
