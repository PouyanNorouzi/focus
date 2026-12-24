"""Load and validate the administrator's focus configuration."""

from __future__ import annotations

import json
import os
import stat
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from os import fstat
from pathlib import Path
from types import MappingProxyType
from urllib.parse import urlsplit

from .bedtime import DEFAULT_WAKE_TITLES, DEFAULT_WIND_DOWN_TITLES
from .blocklist import (
    BLOCKED_HOSTS,
    OVERRIDABLE_CATEGORY,
    BlocklistError,
    site_roots,
    validate_hosts,
)
from .calendar import DEFAULT_LOCK_KEYWORDS
from .ipc import RESPONSE_LIMIT
from .service_paths import ConfigError

DEFAULT_CONFIG_PATH = Path("/etc/focus/config.toml")
# Optional site lists, read from the directory of the config file in use.
BLOCKLIST_NAME = "blocklist.toml"
# Every status reply lists the blocked sites, and clients reject a reply over
# RESPONSE_LIMIT. Half of it leaves room for the other fields.
BLOCKED_HOSTS_BUDGET = RESPONSE_LIMIT // 2


class _MissingFile(ConfigError):
    """The file does not exist, as opposed to being unreadable."""


@dataclass(frozen=True)
class Config:
    calendar_url: str = field(repr=False)
    lock_keywords: tuple[str, ...]
    poll_interval_seconds: int
    hosts_path: Path
    categories: Mapping[str, tuple[str, ...]]
    youtube_wait_seconds: int
    youtube_duration_seconds: int
    desktop_user: str | None = None
    wind_down_titles: tuple[str, ...] = DEFAULT_WIND_DOWN_TITLES
    wake_titles: tuple[str, ...] = DEFAULT_WAKE_TITLES
    # Where `categories` came from, and why blocklist.toml was refused, if it was.
    blocklist_source: str = "the packaged defaults"
    blocklist_error: str | None = None


def _read_toml(
    path: Path, name: str, development: bool, *, forbidden: int, rule: str
) -> dict:
    # Check the same descriptor we parse. Nonblocking open lets us reject a
    # FIFO without waiting for a writer.
    def open_safely(target: str, flags: int) -> int:
        return os.open(target, flags | os.O_NOFOLLOW | os.O_NONBLOCK)

    try:
        with open(path, "rb", opener=open_safely) as handle:
            info = fstat(handle.fileno())
            if not stat.S_ISREG(info.st_mode):
                raise ConfigError(f"{name} must be a regular file")
            if not development and (info.st_uid != 0 or info.st_mode & forbidden):
                raise ConfigError(f"{name} must be {rule}")
            try:
                return tomllib.load(handle)
            except (ValueError, RecursionError):
                raise ConfigError(f"{name} is not valid UTF-8 TOML") from None
    except FileNotFoundError:
        raise _MissingFile(f"{name} does not exist") from None
    except OSError:
        raise ConfigError(f"cannot read {name} as a regular file") from None


def _check_keys(table: dict, name: str, allowed) -> None:
    if table.keys() - set(allowed):
        raise ConfigError(f"{name} contains an unknown key")


def _table(parent: dict, key: str, name: str) -> dict:
    value = parent.get(key, {})
    if not isinstance(value, dict):
        raise ConfigError(f"{name} must be a table")
    return value


def _calendar_url(value: object) -> str:
    if isinstance(value, str) and all(
        char.isprintable() and not char.isspace() for char in value
    ):
        try:
            url = urlsplit(value)
            valid_port = url.port is None or 0 < url.port <= 65535
            if (
                url.scheme == "https"
                and url.hostname
                and "@" not in url.netloc
                and valid_port
            ):
                return value
        except ValueError:
            pass
    raise ConfigError("calendar.url must be an HTTPS URL without user credentials")


def _strings(value: object, name: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ConfigError(f"{name} must be a nonempty array of strings")
    if any(not isinstance(item, str) or not item.strip() for item in value):
        raise ConfigError(f"{name} must contain only nonblank strings")
    return tuple(item.strip() for item in value)


def _seconds(table: dict, key: str, section: str, default: int) -> int:
    value = table.get(key, default)
    if type(value) is not int or value <= 0:
        raise ConfigError(f"{section}.{key} must be a positive integer")
    return value


def _hosts_path(value: object) -> Path:
    if not isinstance(value, str) or "\0" in value or not Path(value).is_absolute():
        raise ConfigError("hosts.path must be an absolute path")
    return Path(value)


def _desktop_user(apps: dict) -> str | None:
    if "desktop_user" not in apps:
        return None
    user = apps["desktop_user"]
    if (
        not isinstance(user, str)
        or not user
        or any(not char.isprintable() or char.isspace() or char == ":" for char in user)
    ):
        raise ConfigError("apps.desktop_user must be a local account name")
    return user


def _categories(table: dict) -> Mapping[str, tuple[str, ...]]:
    _check_keys(table, "categories", BLOCKED_HOSTS)
    categories = {}
    seen = set()
    for category, defaults in BLOCKED_HOSTS.items():
        name = f"categories.{category}"
        entries = _strings(table[category], name) if category in table else defaults
        try:
            hosts = validate_hosts(entries)
        except BlocklistError:
            raise ConfigError(
                f"{name} contains a forbidden or unusable hostname"
            ) from None
        if category == OVERRIDABLE_CATEGORY and set(hosts).difference(defaults):
            raise ConfigError(f"{name} must use reviewed YouTube hostnames")
        if seen.intersection(hosts):
            raise ConfigError(f"{name} contains a hostname already in another category")
        seen.update(hosts)
        categories[category] = tuple(hosts)
    roots = site_roots([host for hosts in categories.values() for host in hosts])
    if len(json.dumps(roots)) > BLOCKED_HOSTS_BUDGET:
        raise ConfigError(
            "categories list too many sites to fit in a status reply; "
            "list parent domains instead of each subdomain"
        )
    return MappingProxyType(categories)


def load_blocklist(
    path: Path, *, development: bool = False
) -> tuple[Mapping[str, tuple[str, ...]], frozenset[str]]:
    """Load a blocklist file: every category, and the names the file lists.

    Categories the file leaves out get their packaged defaults. Outside
    development the file must be root-owned and writable only by root. It
    holds nothing private, so others may read it.
    """
    data = _read_toml(
        path,
        "blocklist",
        development,
        forbidden=0o022,
        rule="root-owned and writable only by root (0644)",
    )
    _check_keys(data, "blocklist", ("categories",))
    table = _table(data, "categories", "categories")
    if not table:
        # Most likely a truncated file, so don't quietly use the defaults.
        raise ConfigError("blocklist must list at least one category")
    return _categories(table), frozenset(table)


def load_config(
    path: Path = DEFAULT_CONFIG_PATH, *, development: bool = False
) -> Config:
    """Load settings from a private root file or an explicit development file."""
    if development and path == DEFAULT_CONFIG_PATH:
        raise ConfigError("development mode requires a separate configuration path")
    data = _read_toml(
        path,
        "configuration",
        development,
        forbidden=0o077,
        rule="root-owned and private (0600)",
    )
    _check_keys(
        data, "configuration", ("calendar", "hosts", "categories", "override", "apps")
    )

    calendar = _table(data, "calendar", "calendar")
    _check_keys(
        calendar,
        "calendar",
        (
            "url",
            "lock_keywords",
            "poll_interval_seconds",
            "wind_down_titles",
            "wake_titles",
        ),
    )
    hosts = _table(data, "hosts", "hosts")
    _check_keys(hosts, "hosts", ("path",))
    override = _table(data, "override", "override")
    _check_keys(override, "override", (OVERRIDABLE_CATEGORY,))
    youtube = _table(override, OVERRIDABLE_CATEGORY, "override.youtube")
    _check_keys(youtube, "override.youtube", ("wait_seconds", "duration_seconds"))
    apps = _table(data, "apps", "apps")
    _check_keys(apps, "apps", ("desktop_user",))

    categories = _categories(_table(data, "categories", "categories"))
    source = (
        f"[categories] in {path.name}"
        if data.get("categories")
        else "the packaged defaults"
    )
    blocklist_error = None
    try:
        categories, _ = load_blocklist(
            path.with_name(BLOCKLIST_NAME), development=development
        )
    except _MissingFile:
        pass
    except ConfigError as exc:
        # Refusing to start would lift all blocking. Keep the lists above;
        # focusd reports the error.
        blocklist_error = str(exc)
    else:
        if data.get("categories"):
            source = f"{BLOCKLIST_NAME}, ignoring {source}"
        else:
            source = BLOCKLIST_NAME

    return Config(
        calendar_url=_calendar_url(calendar.get("url")),
        lock_keywords=(
            _strings(calendar["lock_keywords"], "calendar.lock_keywords")
            if "lock_keywords" in calendar
            else DEFAULT_LOCK_KEYWORDS
        ),
        poll_interval_seconds=_seconds(
            calendar, "poll_interval_seconds", "calendar", 60
        ),
        hosts_path=_hosts_path(hosts.get("path", "/etc/hosts")),
        categories=categories,
        youtube_wait_seconds=_seconds(youtube, "wait_seconds", "override.youtube", 300),
        youtube_duration_seconds=_seconds(
            youtube, "duration_seconds", "override.youtube", 1800
        ),
        desktop_user=_desktop_user(apps),
        wind_down_titles=_strings(
            calendar.get("wind_down_titles", list(DEFAULT_WIND_DOWN_TITLES)),
            "calendar.wind_down_titles",
        ),
        wake_titles=_strings(
            calendar.get("wake_titles", list(DEFAULT_WAKE_TITLES)),
            "calendar.wake_titles",
        ),
        blocklist_source=source,
        blocklist_error=blocklist_error,
    )
