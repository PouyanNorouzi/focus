"""TOML loading and integration with the existing lock and hosts APIs."""

import os
import re
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from focus.blocklist import BLOCKED_HOSTS, hosts_for
from focus.blocklist_check import main as check_main
from focus.calendar import DEFAULT_LOCK_KEYWORDS, Event, evaluate
from focus.config import ConfigError, load_blocklist, load_config
from focus.hosts import apply

URL = "https://calendar.example.invalid/secret-token/basic.ics"
CALENDAR = f'[calendar]\nurl = "{URL}"\n'


@pytest.fixture
def config_path(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(CALENDAR, encoding="utf-8")
    return path


def test_defaults(config_path):
    config = load_config(config_path, development=True)
    assert config.calendar_url == URL
    assert URL not in repr(config)
    assert config.lock_keywords == DEFAULT_LOCK_KEYWORDS
    assert config.poll_interval_seconds == 60
    assert config.hosts_path == Path("/etc/hosts")
    assert config.categories == BLOCKED_HOSTS
    assert config.youtube_wait_seconds == 300
    assert config.youtube_duration_seconds == 1800


@pytest.mark.parametrize(
    ("extra", "field"),
    [
        ("[", "TOML"),
        ("url = 1", "TOML"),
        ("poll_interval_seconds = " + "9" * 5000, "TOML"),
        ("[unexpected]", "unknown"),
        ('lock_keywords = [" "]', "lock_keywords"),
        ("lock_keywords = []", "lock_keywords"),
        ('lock_keywords = "project"', "lock_keywords"),
        ("poll_interval_seconds = true", "poll_interval_seconds"),
        ("poll_interval_seconds = 0", "poll_interval_seconds"),
        ('[hosts]\npath = "relative"', "hosts.path"),
        ("[override.twitch]", "unknown"),
        ("[override.youtube]\nwait_seconds = -1", "wait_seconds"),
        ("[override.youtube]\nduration_seconds = 2.5", "duration_seconds"),
        ('[categories]\nunknown = ["valid.example"]', "unknown"),
        ("[categories]\nsocial = []", "categories.social"),
        ('[categories]\nsocial = ["*.example.com"]', "categories.social"),
        ('[categories]\nsocial = ["games.nytimes.com"]', "categories.social"),
        ('[categories]\nsocial = [" Twitch.TV "]', "categories.social"),
        ('[categories]\nyoutube = ["twitch.tv"]', "categories.youtube"),
        ('[categories]\nyoutube = ["unreviewed.example"]', "categories.youtube"),
        (f'[categories]\nsocial = ["{URL}"]', "categories.social"),
    ],
)
def test_invalid_values_are_reported_without_input(config_path, extra, field):
    config_path.write_text(CALENDAR + extra, encoding="utf-8")
    with pytest.raises(ConfigError, match=field) as error:
        load_config(config_path, development=True)
    assert URL not in str(error.value)


@pytest.mark.parametrize("url", ["", "http://example.invalid/key", "https:///secret"])
def test_invalid_calendar_url(config_path, url):
    config_path.write_text(f'[calendar]\nurl = "{url}"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match=r"calendar\.url"):
        load_config(config_path, development=True)


def test_rejects_symlink_and_nonregular_file(config_path, tmp_path):
    link = tmp_path / "link.toml"
    link.symlink_to(config_path)
    for path in (link, tmp_path, tmp_path / "missing.toml"):
        with pytest.raises(ConfigError):
            load_config(path, development=True)


@pytest.mark.parametrize(
    ("uid", "mode", "accepted"),
    [(0, 0o600, True), (0, 0o400, True), (1000, 0o600, False), (0, 0o640, False)],
)
def test_production_ownership_and_mode(config_path, monkeypatch, uid, mode, accepted):
    monkeypatch.setattr(
        "focus.config.fstat",
        lambda fd: SimpleNamespace(st_uid=uid, st_mode=0o100000 | mode),
    )
    if accepted:
        assert load_config(config_path).calendar_url == URL
    else:
        with pytest.raises(ConfigError, match="root-owned"):
            load_config(config_path)


def test_example_loads_after_url_is_set(config_path):
    example = Path(__file__).resolve().parents[1] / "focus" / "config.example.toml"
    config_path.write_text(
        example.read_text(encoding="utf-8").replace('url = ""', f'url = "{URL}"'),
        encoding="utf-8",
    )
    config = load_config(config_path, development=True)
    assert config.categories == BLOCKED_HOSTS
    assert config.lock_keywords == DEFAULT_LOCK_KEYWORDS
    assert config.poll_interval_seconds == 60
    assert config.youtube_wait_seconds == 300
    assert config.youtube_duration_seconds == 1800


def test_config_accepts_desktop_account(config_path):
    config_path.write_text(CALENDAR + '[apps]\ndesktop_user = "desktop"\n')
    config = load_config(config_path, development=True)
    assert config.desktop_user == "desktop"


def test_config_drives_calendar_and_temporary_hosts(config_path, tmp_path):
    hosts_path = tmp_path / "hosts"
    original = "127.0.0.1 localhost\n"
    hosts_path.write_text(original, encoding="utf-8")
    config_path.write_text(
        CALENDAR
        + 'lock_keywords = [" Deep Work "]\npoll_interval_seconds = 45\n'
        + f'[hosts]\npath = "{hosts_path}"\n'
        + "[override.youtube]\nwait_seconds = 180\nduration_seconds = 900\n"
        + '[categories]\nuflix = [" Mirror.Example ", "mirror.example"]\n',
        encoding="utf-8",
    )
    config = load_config(config_path, development=True)
    assert config.hosts_path == hosts_path
    assert config.poll_interval_seconds == 45
    assert config.youtube_wait_seconds == 180
    assert config.youtube_duration_seconds == 900
    assert config.categories["uflix"] == ("mirror.example",)

    now = datetime(2026, 11, 28, 12, tzinfo=UTC)
    event = Event(now, now + timedelta(hours=1), "DEEP WORK session")
    state = evaluate([event], lock_keywords=config.lock_keywords, now=now)
    assert state.locked
    apply(config.hosts_path, hosts_for(state.locked, categories=config.categories))
    assert "0.0.0.0 youtube.com" in hosts_path.read_text(encoding="utf-8")

    hosts = hosts_for(state.locked, youtube_open=True, categories=config.categories)
    apply(config.hosts_path, hosts)
    assert "0.0.0.0 youtube.com" not in hosts_path.read_text(encoding="utf-8")
    assert "0.0.0.0 mirror.example" in hosts_path.read_text(encoding="utf-8")
    assert "0.0.0.0 twitch.tv" in hosts_path.read_text(encoding="utf-8")

    state = evaluate([event], lock_keywords=config.lock_keywords, now=event.end)
    assert not state.locked
    apply(config.hosts_path, hosts_for(state.locked, categories=config.categories))
    assert hosts_path.read_text(encoding="utf-8") == original


def test_blocklist_must_fit_in_a_status_reply(config_path):
    def social(hosts):
        listed = ", ".join(f'"{host}"' for host in hosts)
        config_path.write_text(CALENDAR + f"[categories]\nsocial = [{listed}]\n")
        return load_config(config_path, development=True)

    # Subdomains of a listed site are not sent, so they don't count.
    many = ["example.com"] + [f"s{n}.example.com" for n in range(3000)]
    assert len(social(many).categories["social"]) == 3001
    with pytest.raises(ConfigError, match="categories list too many sites"):
        social([f"site-number-{n}.example" for n in range(3000)])


ROOT = Path(__file__).resolve().parents[1]
OLD_TABLE = '[categories]\nsocial = ["old.example"]\n'


@pytest.fixture
def blocklist(config_path):
    return config_path.with_name("blocklist.toml")


@pytest.mark.parametrize("table", ["", OLD_TABLE])
def test_blocklist_file_replaces_config_categories(config_path, blocklist, table):
    config_path.write_text(CALENDAR + table)
    blocklist.write_text(
        '[categories]\nuflix = [" New.Example ", "new.example"]\n', encoding="utf-8"
    )
    config = load_config(config_path, development=True)
    assert config.categories == BLOCKED_HOSTS | {"uflix": ("new.example",)}
    assert config.blocklist_error is None
    assert config.blocklist_source == (
        "blocklist.toml, ignoring [categories] in config.toml"
        if table
        else "blocklist.toml"
    )


def test_missing_blocklist_file_changes_nothing(config_path):
    config = load_config(config_path, development=True)
    assert config.blocklist_source == "the packaged defaults"
    config_path.write_text(CALENDAR + OLD_TABLE)
    config = load_config(config_path, development=True)
    assert config.categories["social"] == ("old.example",)
    assert config.blocklist_source == "[categories] in config.toml"
    assert config.blocklist_error is None


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("", "at least one category"),
        ("[categories]\n", "at least one category"),
        ("[", "TOML"),
        ("x = " + "[" * 100_000, "TOML"),
        ("categories = 1", "must be a table"),
        (CALENDAR, "unknown"),
        ('[categories]\nunknown = ["a.example"]', "unknown"),
        ("[categories]\nsocial = []", "categories.social"),
        ('[categories]\nsocial = ["games.nytimes.com"]', "categories.social"),
        ('[categories]\nsocial = ["twitch.tv"]', "already in another"),
        ('[categories]\nyoutube = ["unreviewed.example"]', "reviewed YouTube"),
        (f'[categories]\nsocial = ["{URL}"]', "categories.social"),
    ],
)
def test_broken_blocklist_falls_back_and_is_reported(
    config_path, blocklist, capsys, text, reason
):
    config_path.write_text(CALENDAR + OLD_TABLE)
    blocklist.write_text(text)
    config = load_config(config_path, development=True)
    assert config.categories["social"] == ("old.example",)
    assert config.blocklist_source == "[categories] in config.toml"
    assert reason in config.blocklist_error
    assert URL not in config.blocklist_error

    assert check_main([str(blocklist)]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert reason in output.err
    assert URL not in output.err


@pytest.mark.parametrize("kind", ["symlink", "dangling", "directory", "fifo"])
def test_nonregular_blocklist_is_refused_not_missing(
    config_path, blocklist, tmp_path, kind
):
    if kind == "directory":
        blocklist.mkdir()
    elif kind == "fifo":
        os.mkfifo(blocklist)
    else:
        target = tmp_path / "target.toml"
        blocklist.symlink_to(target)
        if kind == "symlink":
            target.write_text(OLD_TABLE)
    config = load_config(config_path, development=True)
    assert "regular file" in config.blocklist_error
    assert config.categories == BLOCKED_HOSTS


@pytest.mark.parametrize(
    ("uid", "mode", "accepted"),
    [
        (0, 0o644, True),
        (0, 0o600, True),
        (1000, 0o644, False),
        (0, 0o664, False),
        (0, 0o646, False),
    ],
)
def test_production_blocklist_ownership_and_mode(
    config_path, blocklist, monkeypatch, uid, mode, accepted
):
    blocklist.write_text(OLD_TABLE)
    trusted = blocklist.stat().st_ino

    def fake_fstat(fd):
        if os.fstat(fd).st_ino == trusted:
            return SimpleNamespace(st_uid=uid, st_mode=0o100000 | mode)
        return SimpleNamespace(st_uid=0, st_mode=0o100600)

    monkeypatch.setattr("focus.config.fstat", fake_fstat)
    config = load_config(config_path)
    if accepted:
        assert config.blocklist_error is None
        assert config.categories["social"] == ("old.example",)
    else:
        assert "root-owned" in config.blocklist_error
        assert config.categories == BLOCKED_HOSTS


def test_example_blocklist_matches_the_packaged_defaults():
    categories, listed = load_blocklist(
        ROOT / "deploy" / "blocklist.example.toml", development=True
    )
    assert categories == BLOCKED_HOSTS
    assert listed == BLOCKED_HOSTS.keys()


def test_check_command_reports_valid_missing_and_usage(blocklist, capsys):
    blocklist.write_text(OLD_TABLE)
    assert check_main([str(blocklist)]) == 0
    output = capsys.readouterr().out
    assert output.startswith("valid: ")
    assert "  social: 1\n" in output
    assert "  twitch: 10 (not in file, packaged defaults)\n" in output

    assert check_main([str(blocklist.with_name("absent.toml"))]) == 1
    assert "does not exist" in capsys.readouterr().err
    with pytest.raises(SystemExit) as error:
        check_main([])
    assert error.value.code == 2


def test_documented_awk_command_extracts_only_the_categories(config_path, blocklist):
    guide = (ROOT / "docs" / "install.md").read_text(encoding="utf-8")
    program = re.search(r"sudo awk '([^']+)'", guide).group(1)
    example = (ROOT / "focus" / "config.example.toml").read_text(encoding="utf-8")
    table = example[example.index("[categories]") :]
    config_path.write_text(OLD_TABLE + CALENDAR + "[apps]\n")
    for text, expected in (
        (config_path.read_text(), OLD_TABLE),
        (CALENDAR + table, table),
    ):
        config_path.write_text(text)
        result = subprocess.run(
            ["awk", program, config_path], capture_output=True, check=True, text=True
        )
        assert result.stdout == expected
        blocklist.write_text(result.stdout)
        load_blocklist(blocklist, development=True)
