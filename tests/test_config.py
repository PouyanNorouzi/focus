"""TOML loading and integration with the existing lock and hosts APIs."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from focus.blocklist import BLOCKED_HOSTS, hosts_for
from focus.calendar import DEFAULT_LOCK_KEYWORDS, Event, evaluate
from focus.config import ConfigError, load_config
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
