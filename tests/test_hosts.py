"""Tests for the hosts-file writer: the marked block, and applying it."""

import os
import stat
from pathlib import Path

import pytest

from focus.hosts import (
    BEGIN_MARKER,
    END_MARKER,
    HostsError,
    apply,
    main,
    read_block,
    render,
)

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


def test_render_refuses_an_unterminated_block():
    text = BASE + BEGIN_MARKER + "\n0.0.0.0 a.com\nkeep-after\n"
    with pytest.raises(HostsError, match="end marker"):
        render(text, [])


@pytest.mark.parametrize(
    "suffix",
    [
        END_MARKER + "\n",
        BEGIN_MARKER
        + "\n192.0.2.10 printer.local\n"
        + BEGIN_MARKER
        + "\n"
        + END_MARKER
        + "\n",
    ],
)
def test_apply_refuses_malformed_markers(tmp_path, suffix):
    target = tmp_path / "hosts"
    original = BASE + suffix
    target.write_text(original)
    with pytest.raises(HostsError, match="marker"):
        apply(target, [])
    with pytest.raises(HostsError, match="marker"):
        read_block(original)
    assert target.read_text() == original


def test_marker_prefix_lookalikes_are_unrelated_comments():
    text = BASE + "# >>> focusd managed blocklist note\n192.0.2.10 printer.local\n"
    assert render(text, []) == text
    assert read_block(text) == (False, [])


def test_matching_comments_with_similar_wording_are_not_managed():
    text = (
        BASE
        + "# >>> focusd managed block examples\n"
        + "192.0.2.10 printer.local\n"
        + "# <<< focusd managed block examples\n"
    )
    assert render(text, []) == text
    assert read_block(text) == (False, [])


def test_development_hosts_command_refuses_root(tmp_path, monkeypatch, capsys):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    assert main(["--path", str(target), "--state", "locked"]) == 2
    assert "unprivileged" in capsys.readouterr().err
    assert target.read_text() == BASE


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


# --- apply: writing the file ---------------------------------------------


def test_apply_locks_and_unlocks_round_trip(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    first = apply(target, ["a.com"])
    assert first.changed is True and first.host_count == 1
    assert BEGIN_MARKER in target.read_text()
    second = apply(target, [])
    assert second.changed is True
    assert target.read_text() == BASE


def test_apply_twice_does_not_rewrite(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    apply(target, ["a.com"])
    before = target.stat().st_ino, target.stat().st_mtime_ns
    result = apply(target, ["a.com"])
    assert result.changed is False
    assert (target.stat().st_ino, target.stat().st_mtime_ns) == before


def test_apply_open_on_a_plain_file_is_a_no_op(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    assert apply(target, []).changed is False
    assert target.read_text() == BASE


def test_apply_dry_run_writes_nothing(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    result = apply(target, ["a.com"], dry_run=True)
    assert result.changed is True and BEGIN_MARKER in result.text
    assert target.read_text() == BASE


def test_apply_touches_nothing_else(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    other = tmp_path / "other"
    other.write_text("keep me")
    apply(target, ["a.com"])
    assert other.read_text() == "keep me"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["hosts", "other"]


def test_apply_preserves_the_mode(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    target.chmod(0o644)
    apply(target, ["a.com"])
    assert target.stat().st_mode & 0o777 == 0o644


def test_apply_preserves_extended_attributes(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    os.setxattr(target, "user.focus-test", b"preserve")
    for entries in (["a.com"], []):
        apply(target, entries)
        assert os.getxattr(target, "user.focus-test") == b"preserve"


def test_apply_leaves_file_intact_if_ownership_cannot_be_set(tmp_path, monkeypatch):
    target = tmp_path / "hosts"
    target.write_text(BASE)

    def deny_chown(*_):
        raise PermissionError("cannot preserve ownership")

    monkeypatch.setattr(os, "fchown", deny_chown)
    with pytest.raises(HostsError, match="cannot preserve ownership"):
        apply(target, ["a.com"])
    assert target.read_text() == BASE
    assert list(tmp_path.iterdir()) == [target]


def test_apply_preserves_non_utf8_bytes(tmp_path):
    target = tmp_path / "hosts"
    target.write_bytes(b"127.0.0.1 localhost\n\xff\xfe\n")
    apply(target, ["a.com"])
    data = target.read_bytes()
    assert data.startswith(b"127.0.0.1 localhost\n\xff\xfe\n")


def test_apply_refuses_a_symlink(tmp_path):
    real = tmp_path / "real"
    real.write_text(BASE)
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(HostsError, match="symlink"):
        apply(link, ["a.com"])
    assert real.read_text() == BASE


def test_apply_refuses_a_missing_file(tmp_path):
    target = tmp_path / "missing"
    with pytest.raises(HostsError):
        apply(target, ["a.com"])
    assert not target.exists()


def test_apply_refuses_a_relative_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "hosts").write_text(BASE)
    with pytest.raises(HostsError):
        apply(Path("hosts"), ["a.com"])


# --- main: the development entry point -----------------------------------


def test_cli_refuses_etc_hosts(tmp_path, monkeypatch, capsys):
    def explode(*args, **kwargs):
        raise AssertionError("apply must not be called for /etc/hosts")

    monkeypatch.setattr("focus.hosts.apply", explode)
    code = main(["--path", "/etc/hosts", "--state", "locked"])
    assert code == 2
    assert "refusing" in capsys.readouterr().err


def test_cli_applies_to_a_copy(tmp_path, capsys):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    assert main(["--path", str(target), "--state", "locked"]) == 0
    assert BEGIN_MARKER in target.read_text()
    assert "written" in capsys.readouterr().out


def test_cli_open_removes_the_block(tmp_path, capsys):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    main(["--path", str(target), "--state", "locked"])
    assert main(["--path", str(target), "--state", "open"]) == 0
    assert target.read_text() == BASE


def test_cli_dry_run_leaves_the_file_alone(tmp_path, capsys):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    code = main(["--path", str(target), "--state", "locked", "--dry-run", "--print"])
    assert code == 0
    assert target.read_text() == BASE
    assert BEGIN_MARKER in capsys.readouterr().out


def test_cli_reports_a_missing_file(tmp_path, capsys):
    assert main(["--path", str(tmp_path / "missing"), "--state", "locked"]) == 1
    assert "missing" in capsys.readouterr().err


def test_cli_youtube_open_drops_youtube(tmp_path, capsys):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    main(["--path", str(target), "--state", "locked", "--youtube-open"])
    present, hosts = read_block(target.read_text())
    assert present and "youtube.com" not in hosts and "twitch.tv" in hosts


# --- apply: the file contract the render tests cannot reach --------------


def test_apply_preserves_crlf(tmp_path):
    target = tmp_path / "hosts"
    original = b"127.0.0.1 localhost\r\n::1 localhost\r\n"
    target.write_bytes(original)
    apply(target, ["a.com"])
    data = target.read_bytes()
    assert data.startswith(original)
    assert data.count(b"\n") == data.count(b"\r\n")
    apply(target, [])
    assert target.read_bytes() == original


def test_apply_round_trip_without_a_trailing_newline(tmp_path):
    target = tmp_path / "hosts"
    target.write_bytes(b"127.0.0.1 localhost")
    apply(target, ["a.com"])
    data = target.read_bytes()
    assert data.startswith(b"127.0.0.1 localhost\n" + BEGIN_MARKER.encode())
    apply(target, [])
    assert target.read_bytes() == b"127.0.0.1 localhost\n"


def test_apply_refuses_a_hostname_that_would_inject_lines(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    with pytest.raises(HostsError):
        apply(target, ["a.com\n0.0.0.0 nytimes.com"])
    assert target.read_text() == BASE


def test_apply_refuses_a_bare_string_of_hosts(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    with pytest.raises(HostsError):
        apply(target, "youtube.com")
    assert target.read_text() == BASE


def test_apply_dedupes_before_counting(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    result = apply(target, ["a.com", "a.com"])
    assert result.host_count == 1
    assert target.read_text().count("0.0.0.0 a.com") == 1


def test_apply_leaves_the_file_alone_when_the_replace_fails(tmp_path, monkeypatch):
    target = tmp_path / "hosts"
    original = b"127.0.0.1 localhost\n"
    target.write_bytes(original)

    def boom(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("focus.hosts.os.replace", boom)
    with pytest.raises(HostsError):
        apply(target, ["a.com"])
    assert target.read_bytes() == original
    assert sorted(p.name for p in tmp_path.iterdir()) == ["hosts"]


@pytest.mark.parametrize("save_by_rename", [False, True])
def test_apply_retries_with_an_external_edit(tmp_path, monkeypatch, save_by_rename):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    edited = BASE + "192.0.2.10 printer.local\n"
    real_fsync = os.fsync
    saved = False

    def save_during_write(fd):
        nonlocal saved
        if not saved and stat.S_ISREG(os.fstat(fd).st_mode):
            saved = True
            if save_by_rename:
                update = target.with_name("editor-save")
                update.write_text(edited)
                update.replace(target)
            else:
                target.write_text(edited)
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", save_during_write)
    assert apply(target, ["a.com"]).text == render(edited, ["a.com"])
    assert target.read_text() == render(edited, ["a.com"])
    assert list(tmp_path.iterdir()) == [target]


def test_apply_cleans_up_when_the_mode_change_fails(tmp_path, monkeypatch):
    target = tmp_path / "hosts"
    original = b"127.0.0.1 localhost\n"
    target.write_bytes(original)

    def boom(*args, **kwargs):
        raise OSError(1, "Operation not permitted")

    monkeypatch.setattr("focus.hosts.os.fchmod", boom)
    with pytest.raises(HostsError):
        apply(target, ["a.com"])
    assert target.read_bytes() == original
    assert sorted(p.name for p in tmp_path.iterdir()) == ["hosts"]


# --- hardening: the deferred minors --------------------------------------


def test_render_uses_the_majority_newline():
    out = render("a\nb\nc\r\n", ["x.com"])
    assert out.endswith(
        BEGIN_MARKER + "\n0.0.0.0 x.com\n::1 x.com\n" + END_MARKER + "\n"
    )


def test_render_recognises_a_reworded_marker():
    text = BASE + "# >>> focusd managed block (v1)\n0.0.0.0 a.com\n" + END_MARKER + "\n"
    assert render(text, []) == BASE


def test_apply_refuses_a_directory(tmp_path):
    with pytest.raises(HostsError, match="not a regular file"):
        apply(tmp_path, ["a.com"])


def test_apply_survives_a_directory_fsync_failure(tmp_path, monkeypatch):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    real_fsync = os.fsync

    def flaky(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            raise OSError(5, "Input/output error")
        return real_fsync(fd)

    monkeypatch.setattr("focus.hosts.os.fsync", flaky)
    result = apply(target, ["a.com"])
    assert result.changed is True
    assert BEGIN_MARKER in target.read_text()


def test_cli_reports_no_change(tmp_path, capsys):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    main(["--path", str(target), "--state", "locked"])
    capsys.readouterr()
    assert main(["--path", str(target), "--state", "locked"]) == 0
    out = capsys.readouterr().out
    assert "no change" in out
    assert "written" not in out


def test_cli_print_survives_non_utf8_bytes(tmp_path, capsys):
    target = tmp_path / "hosts"
    target.write_bytes(b"127.0.0.1 localhost\n\xff\xfe\n")
    code = main(["--path", str(target), "--state", "locked", "--dry-run", "--print"])
    assert code == 0
    assert "\\udcff" in capsys.readouterr().out


def test_apply_refuses_bytes_instead_of_a_sequence(tmp_path):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    with pytest.raises(HostsError):
        apply(target, b"youtube.com")
    assert target.read_text() == BASE


def test_read_block_refuses_an_unterminated_block():
    text = BASE + BEGIN_MARKER + "\n0.0.0.0 a.com\nkeep-after\n"
    with pytest.raises(HostsError, match="end marker"):
        read_block(text)


def test_marker_after_vertical_tab_is_part_of_the_same_line():
    text = BASE + "# note\v" + BEGIN_MARKER + "\n127.0.0.1 local.test\n"
    assert render(text, []) == text
    assert read_block(text) == (False, [])


def test_cli_dry_run_open_does_not_claim_removal(tmp_path, capsys):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    main(["--path", str(target), "--state", "locked"])
    capsys.readouterr()
    assert main(["--path", str(target), "--state", "open", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "would be removed" in out
    assert "block removed" not in out
    assert BEGIN_MARKER in target.read_text()


def test_apply_leaves_the_file_alone_when_the_write_fails(tmp_path, monkeypatch):
    target = tmp_path / "hosts"
    original = b"127.0.0.1 localhost\n"
    target.write_bytes(original)
    real_fsync = os.fsync

    def flaky(fd):
        if stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(5, "Input/output error")
        return real_fsync(fd)

    monkeypatch.setattr("focus.hosts.os.fsync", flaky)
    with pytest.raises(HostsError):
        apply(target, ["a.com"])
    assert target.read_bytes() == original
    assert sorted(p.name for p in tmp_path.iterdir()) == ["hosts"]


def test_apply_reports_a_stat_failure_as_hosts_error(tmp_path, monkeypatch):
    target = tmp_path / "hosts"
    target.write_text(BASE)
    real_fstat = os.fstat

    def flaky(fd):
        if os.readlink(f"/proc/self/fd/{fd}") == str(target):
            raise OSError(5, "Input/output error")
        return real_fstat(fd)

    monkeypatch.setattr(os, "fstat", flaky)
    with pytest.raises(HostsError, match="cannot stat"):
        apply(target, ["a.com"])
