"""Tests for the blocklist: category data, validation, and selection."""

import pytest

from focus.blocklist import (
    BLOCKED_HOSTS,
    BlocklistError,
    hosts_for,
    site_roots,
    validate_hosts,
)


def test_categories_are_the_agreed_six_in_order():
    assert list(BLOCKED_HOSTS) == [
        "youtube",
        "twitch",
        "netflix",
        "uflix",
        "games",
        "social",
    ]


def test_every_category_has_entries():
    assert all(BLOCKED_HOSTS.values())


def test_no_host_is_listed_in_two_categories():
    flat = [h for hosts in BLOCKED_HOSTS.values() for h in hosts]
    assert len(flat) == len(set(flat))


def test_locked_blocks_everything():
    hosts = hosts_for(locked=True)
    for category in BLOCKED_HOSTS.values():
        assert category[0] in hosts


def test_open_blocks_nothing():
    assert hosts_for(locked=False) == []


def test_youtube_override_drops_only_youtube():
    locked = hosts_for(locked=True)
    overridden = hosts_for(locked=True, youtube_open=True)
    assert "youtube.com" in locked and "youtube.com" not in overridden
    assert "twitch.tv" in overridden
    assert overridden == [h for h in locked if h not in BLOCKED_HOSTS["youtube"]]


def test_youtube_variants_are_listed_by_hand():
    youtube = BLOCKED_HOSTS["youtube"]
    for name in (
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "music.youtube.com",
        "youtu.be",
        "youtube-nocookie.com",
        "youtubei.googleapis.com",
        "i.ytimg.com",
    ):
        assert name in youtube


def test_nytimes_is_never_blocked():
    assert not any("nytimes" in h for h in hosts_for(locked=True))


def test_order_is_category_order_then_list_order():
    assert hosts_for(locked=True)[:2] == list(BLOCKED_HOSTS["youtube"][:2])


def test_validate_lowercases_and_dedupes():
    assert validate_hosts(["YouTube.com", "youtube.com", "b.com"]) == [
        "youtube.com",
        "b.com",
    ]


@pytest.mark.parametrize(
    "bad",
    [
        "localhost",
        "localhost.localdomain",
        "127.0.0.1",
        "0.0.0.0",
        "::1",
        "no-dot",
        "a b.com",
        "*.b.com",
        "b.com/path",
        "#comment",
        "",
    ],
)
def test_validate_rejects_unusable_entries(bad):
    with pytest.raises(BlocklistError):
        validate_hosts([bad])


@pytest.mark.parametrize(
    "bad",
    [
        "a.com\x0bnytimes.com",
        "a.com\x0cnytimes.com",
        "a.com\x1cnytimes.com",
        "a.com\u2028nytimes.com",
        "a.com\xa0b.com",
        "a.com\x00b.com",
        "a.com\udcff",
        "a.com.",
        "localhost.",
    ],
)
def test_validate_rejects_every_whitespace_control_and_trailing_dot(bad):
    with pytest.raises(BlocklistError):
        validate_hosts([bad])


@pytest.mark.parametrize("bad", ["nytimes.com", "www.nytimes.com", "games.nytimes.com"])
def test_validate_never_blocks_nytimes(bad):
    with pytest.raises(BlocklistError, match="nytimes"):
        validate_hosts([bad])


@pytest.mark.parametrize("bad", [123, None, b"a.com", ["a.com"]])
def test_validate_rejects_non_strings(bad):
    with pytest.raises(BlocklistError):
        validate_hosts([bad])


def test_validate_error_names_the_normalized_host():
    with pytest.raises(BlocklistError) as info:
        validate_hosts(["Bad Host.com"])
    assert "bad host.com" in str(info.value)


def test_site_roots_drops_covered_subdomains():
    assert site_roots(
        ["youtube.com", "www.youtube.com", "i.ytimg.com", "x.com", "www.x.com.evil"]
    ) == ["youtube.com", "i.ytimg.com", "x.com", "www.x.com.evil"]


def test_site_roots_of_full_list_still_covers_every_host():
    hosts = hosts_for(True)
    roots = site_roots(hosts)
    assert len(roots) < len(hosts)
    assert all(
        any(host == root or host.endswith("." + root) for root in roots)
        for host in hosts
    )
