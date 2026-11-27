"""Tests for the hosts-file writer: the marked block, and applying it."""

from focus.hosts import BEGIN_MARKER, END_MARKER, read_block, render

BASE = "127.0.0.1\tlocalhost\n::1\t\tlocalhost\n"


def test_render_appends_the_block():
    out = render(BASE, ["youtube.com", "twitch.tv"])
    assert out.startswith(BASE)
    assert out.splitlines()[-6:] == [
        BEGIN_MARKER,
        "0.0.0.0 youtube.com",
        "::1 youtube.com",
        "0.0.0.0 twitch.tv",
        "::1 twitch.tv",
        END_MARKER,
    ]


def test_render_is_idempotent():
    once = render(BASE, ["a.com"])
    assert render(once, ["a.com"]) == once


def test_render_removes_the_block_when_open():
    locked = render(BASE, ["a.com"])
    assert render(locked, []) == BASE


def test_render_keeps_content_after_the_block():
    text = (
        BASE + BEGIN_MARKER + "\n0.0.0.0 a.com\n" + END_MARKER + "\n# trailing note\n"
    )
    out = render(text, ["b.com"])
    assert "# trailing note" in out
    assert "0.0.0.0 a.com" not in out


def test_render_removes_two_blocks():
    block = BEGIN_MARKER + "\n0.0.0.0 a.com\n" + END_MARKER + "\n"
    out = render(BASE + block + block, [])
    assert out == BASE


def test_render_strips_an_unterminated_block_to_eof():
    text = BASE + BEGIN_MARKER + "\n0.0.0.0 a.com\n0.0.0.0 b.com\n"
    assert render(text, []) == BASE


def test_render_drops_a_stray_end_marker():
    assert render(BASE + END_MARKER + "\n", []) == BASE


def test_render_adds_a_newline_when_the_file_has_none():
    out = render("127.0.0.1 localhost", ["a.com"])
    assert out.startswith("127.0.0.1 localhost\n" + BEGIN_MARKER + "\n")


def test_render_keeps_crlf():
    out = render("127.0.0.1 localhost\r\n", ["a.com"])
    assert out.endswith("0.0.0.0 a.com\r\n::1 a.com\r\n" + END_MARKER + "\r\n")
    assert out.count("\n") == out.count("\r\n")


def test_render_preserves_non_utf8_round_trip():
    text = "127.0.0.1 localhost\n\udcff\udcfe\n"
    out = render(text, ["a.com"])
    assert text in out


def test_read_block_reports_presence_and_hosts():
    present, hosts = read_block(render(BASE, ["a.com", "b.com"]))
    assert present is True
    assert hosts == ["a.com", "b.com"]


def test_read_block_on_a_plain_file():
    assert read_block(BASE) == (False, [])


def test_render_empty_hosts_on_a_plain_file_is_a_no_op():
    assert render(BASE, []) == BASE
