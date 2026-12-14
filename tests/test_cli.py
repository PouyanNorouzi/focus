import json
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from focus import __main__ as cli


@pytest.fixture
def status_reply(monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 11, 29, 16, 0, tzinfo=UTC).astimezone(tz)

    with monkeypatch.context() as patch:
        patch.setenv("TZ", "Etc/GMT+8")
        patch.setattr(cli, "datetime", FixedDatetime)
        time.tzset()
        try:
            yield {
                "ok": True,
                "locked": True,
                "title": "Project <notes> & café",
                "until": "2026-11-29T17:30:00-08:00",
                "calendar": "live",
                "youtube_starts": None,
                "youtube_until": None,
                "youtube_open": False,
                "errors": [],
            }
        finally:
            patch.undo()
            time.tzset()


@pytest.mark.parametrize(
    ("changes", "text", "css_class", "tooltip_content"),
    [
        (
            {},
            "Project <notes> & café until 5:30 PM",
            "locked",
            "locked until 2026-11-29 5:30 PM (Project <notes> & café)",
        ),
        (
            {"locked": False, "title": "Flex", "until": "2026-11-30T08:15:00+00:00"},
            "Flex, locks 2026-11-30 12:15 AM",
            "open",
            "open until 2026-11-30 12:15 AM (Flex)",
        ),
        (
            {"locked": False, "title": None, "until": None, "calendar": "unavailable"},
            "Open",
            "open",
            "no calendar data",
        ),
        (
            {"title": None, "youtube_starts": "2026-11-29T16:05:00-08:00"},
            "Locked until 5:30 PM",
            "locked",
            "YouTube opens at 2026-11-29 4:05:00 PM",
        ),
        (
            {
                "title": "Project",
                "youtube_open": True,
                "youtube_until": "2026-11-29T16:50:00-08:00",
            },
            "Project until 5:30 PM (YouTube open until 4:50 PM)",
            "locked",
            "YouTube open until 2026-11-29 4:50:00 PM",
        ),
        (
            {
                "title": "Project",
                "errors": ["hosts"],
                "calendar": "cached",
                "youtube_starts": "2026-11-29T16:00:00-08:00",
            },
            "Project until 5:30 PM · degraded",
            "locked",
            (
                "(cached calendar) | YouTube override awaiting hosts reconciliation"
                " | enforcement degraded: hosts"
            ),
        ),
    ],
)
def test_waybar_status(
    monkeypatch, capsys, status_reply, changes, text, css_class, tooltip_content
):
    def request(path, payload):
        assert path == Path("/tmp/example-focus.sock")
        assert payload == {"command": "status"}
        return status_reply | changes

    monkeypatch.setattr(cli, "request", request)
    assert cli.main(["--socket", "/tmp/example-focus.sock", "status", "--json"]) == 0
    output = capsys.readouterr()
    assert not output.err
    (line,) = output.out.splitlines()
    reply = json.loads(line)
    assert reply.keys() == {"text", "alt", "class", "tooltip", "title"}
    assert reply["title"] == (
        changes.get("title", "Project <notes> & café")
        if css_class == "locked"
        else None
    )
    assert reply["text"] == text
    assert reply["class"] == css_class
    assert reply["alt"] == css_class
    assert tooltip_content in reply["tooltip"]


@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError(),
        TimeoutError(),
        {"ok": False, "error": "internal detail"},
        {"ok": True},
        {"locked": "false"},
        {"until": "invalid"},
        {
            "locked": False,
            "youtube_open": True,
            "youtube_until": "2026-11-29T16:50:00-08:00",
        },
    ],
)
def test_waybar_status_unavailable(monkeypatch, capsys, status_reply, failure):
    def request(*_):
        if isinstance(failure, OSError):
            raise failure
        return failure if "ok" in failure else status_reply | failure

    monkeypatch.setattr(cli, "request", request)
    assert cli.main(["status", "--json"]) == 0
    output = capsys.readouterr()
    assert not output.err
    (line,) = output.out.splitlines()
    assert json.loads(line) == {
        "text": "Focus unavailable",
        "alt": "unavailable",
        "class": "unavailable",
        "tooltip": "Could not get status from focusd",
        "title": None,
    }
