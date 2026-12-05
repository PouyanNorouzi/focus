"""The hosts we block, by category, and how to select them for a state.

The default lists come from the packaged TOML example. Every variant is
listed by hand because hosts files have no
wildcards. `youtube` is the only category an override may drop.
"""

from __future__ import annotations

import ipaddress
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from importlib.resources import files

with files(__package__).joinpath("config.example.toml").open("rb") as example:
    BLOCKED_HOSTS = {
        category: tuple(hosts)
        for category, hosts in tomllib.load(example)["categories"].items()
    }

OVERRIDABLE_CATEGORY = "youtube"

# A hosts entry for these would break the machine itself.
_LOCAL_NAMES = frozenset(
    {
        "localhost",
        "localhost.localdomain",
        "broadcasthost",
        "ip6-localhost",
        "ip6-loopback",
    }
)

# AGENTS.md: NYT games are handled by LeechBlock, because blocking the news
# to reach the games is worse. The writer enforces it too: this code will run
# as root, and a bad list must not be able to block the news.
_NEVER_BLOCK = ("nytimes.com",)

# Characters that would make the line mean something else (or nothing).
_BAD_CHARS = frozenset(" \t\r\n#/*?:")


class BlocklistError(ValueError):
    """A hostname that cannot safely go into a hosts file."""


def validate_hosts(hosts: Iterable[str]) -> list[str]:
    """Lowercase, strip and dedupe hostnames, rejecting unusable entries."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in hosts:
        if not isinstance(raw, str):
            raise BlocklistError(f"unusable hostname in blocklist: {raw!r}")
        host = raw.strip().casefold()
        # isprintable() covers every control character, lone surrogate and
        # non-ASCII whitespace; isspace() covers the printable space.
        if not host or any(
            char.isspace() or not char.isprintable() or char in _BAD_CHARS
            for char in host
        ):
            raise BlocklistError(f"unusable hostname in blocklist: {host!r}")
        if host.endswith(".") or "." not in host:
            raise BlocklistError(f"unusable hostname in blocklist: {host!r}")
        if any(host == name or host.endswith("." + name) for name in _NEVER_BLOCK):
            raise BlocklistError(f"refusing to block {host!r}: never block nytimes.com")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise BlocklistError(f"unusable hostname in blocklist: {host!r}")
        if host in _LOCAL_NAMES:
            raise BlocklistError(f"unusable hostname in blocklist: {host!r}")
        if host not in seen:
            seen.add(host)
            cleaned.append(host)
    return cleaned


def hosts_for(
    locked: bool,
    youtube_open: bool = False,
    *,
    categories: Mapping[str, Sequence[str]] | None = None,
) -> list[str]:
    """The hostnames to block right now, in category then list order."""
    if not locked:
        return []
    hosts: list[str] = []
    blocklist = BLOCKED_HOSTS if categories is None else categories
    for category, entries in blocklist.items():
        if youtube_open and category == OVERRIDABLE_CATEGORY:
            continue
        hosts.extend(entries)
    return validate_hosts(hosts)


def site_roots(hosts: Sequence[str]) -> list[str]:
    """Drop hosts that are subdomains of another listed host.

    The browser companion matches a listed host and all its subdomains, so
    `www.youtube.com` adds nothing once `youtube.com` is listed. This keeps
    the status reply small.
    """
    listed = set(hosts)
    return [
        host
        for host in hosts
        if not any(host.endswith("." + other) for other in listed)
    ]
