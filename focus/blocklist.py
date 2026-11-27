"""The hosts we block, by category, and how to select them for a state.

The data lives here until the config milestone moves it into the root-owned
TOML file. Every variant is listed by hand because hosts files have no
wildcards. `youtube` is the only category an override may drop.
"""

from __future__ import annotations

import ipaddress
from collections.abc import Iterable

BLOCKED_HOSTS: dict[str, tuple[str, ...]] = {
    "youtube": (
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtube-nocookie.com",
        "www.youtube-nocookie.com",
        "youtu.be",
        "www.youtu.be",
        "youtube.googleapis.com",
        "youtubei.googleapis.com",
        "ytimg.com",
        "www.ytimg.com",
        "i.ytimg.com",
        "s.ytimg.com",
        "yt3.ggpht.com",
        "yt4.ggpht.com",
        "googlevideo.com",
        "redirector.googlevideo.com",
    ),
    "twitch": (
        "twitch.tv",
        "www.twitch.tv",
        "m.twitch.tv",
        "player.twitch.tv",
        "clips.twitch.tv",
        "dashboard.twitch.tv",
        "assets.twitch.tv",
        "static.twitchcdn.net",
        "ttvnw.net",
        "jtvnw.net",
    ),
    "netflix": (
        "netflix.com",
        "www.netflix.com",
        "nflxvideo.net",
        "nflximg.net",
        "nflxext.com",
        "nflxso.net",
    ),
    "uflix": ("uflix.cc", "www.uflix.cc"),
    "games": (
        "squaredle.app",
        "www.squaredle.app",
        "worldle.teuteuf.fr",
        "globle-game.com",
        "www.globle-game.com",
    ),
    "social": (
        "x.com",
        "www.x.com",
        "twitter.com",
        "www.twitter.com",
        "mobile.twitter.com",
        "instagram.com",
        "www.instagram.com",
        "facebook.com",
        "www.facebook.com",
        "m.facebook.com",
        "reddit.com",
        "www.reddit.com",
        "old.reddit.com",
        "tiktok.com",
        "www.tiktok.com",
        "threads.net",
        "www.threads.net",
        "bsky.app",
        "www.bsky.app",
        "snapchat.com",
        "www.snapchat.com",
        "pinterest.com",
        "www.pinterest.com",
        "tumblr.com",
        "www.tumblr.com",
    ),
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

# Characters that would make the line mean something else (or nothing).
_BAD_CHARS = frozenset(" \t\r\n#/*?:")


class BlocklistError(ValueError):
    """A hostname that cannot safely go into a hosts file."""


def validate_hosts(hosts: Iterable[str]) -> list[str]:
    """Lowercase, strip and dedupe hostnames, rejecting unusable entries."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in hosts:
        host = raw.strip().casefold()
        if not host or any(char in _BAD_CHARS for char in host):
            raise BlocklistError(f"unusable hostname in blocklist: {raw!r}")
        if "." not in host:
            raise BlocklistError(f"unusable hostname in blocklist: {raw!r}")
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            raise BlocklistError(f"unusable hostname in blocklist: {raw!r}")
        if host in _LOCAL_NAMES:
            raise BlocklistError(f"unusable hostname in blocklist: {raw!r}")
        if host not in seen:
            seen.add(host)
            cleaned.append(host)
    return cleaned


def hosts_for(locked: bool, youtube_open: bool = False) -> list[str]:
    """The hostnames to block right now, in category then list order."""
    if not locked:
        return []
    hosts: list[str] = []
    for category, entries in BLOCKED_HOSTS.items():
        if youtube_open and category == OVERRIDABLE_CATEGORY:
            continue
        hosts.extend(entries)
    return validate_hosts(hosts)
