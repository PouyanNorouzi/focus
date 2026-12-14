"""Talk to the running focus daemon."""

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .calendar import State
from .calendar_check import describe_state
from .ipc import DEFAULT_SOCKET, request

WAYBAR_UNAVAILABLE = {
    "text": "Focus unavailable",
    "alt": "unavailable",
    "class": "unavailable",
    "tooltip": "Could not get status from focusd",
    "title": None,
}


def _local_time(value: str, time_format: str) -> str:
    return datetime.fromisoformat(value).astimezone().strftime(time_format)


def _format_status(reply: dict, *, twelve_hour: bool = False) -> str:
    state_format = "%Y-%m-%d %-I:%M %p" if twelve_hour else "%Y-%m-%d %H:%M"
    override_format = "%Y-%m-%d %-I:%M:%S %p" if twelve_hour else "%Y-%m-%d %H:%M:%S"
    until = datetime.fromisoformat(reply["until"]) if reply["until"] else None
    line = describe_state(
        State(reply["locked"], reply["title"], until), time_format=state_format
    )
    if reply["calendar"] == "cached":
        line += " (cached calendar)"
    elif reply["calendar"] == "unavailable":
        line += " (no calendar data)"
    if reply["youtube_open"]:
        youtube_until = _local_time(reply["youtube_until"], override_format)
        line += f" | YouTube open until {youtube_until}"
    elif reply["youtube_starts"]:
        if "hosts" in reply["errors"]:
            line += " | YouTube override awaiting hosts reconciliation"
        else:
            youtube_starts = _local_time(reply["youtube_starts"], override_format)
            line += f" | YouTube opens at {youtube_starts}"
    if reply["errors"]:
        line += " | enforcement degraded: " + ", ".join(reply["errors"])
    return line


def _format_waybar(reply: dict) -> dict[str, str | None]:
    locked, title = reply["locked"], reply["title"]
    youtube_open, errors = reply["youtube_open"], reply["errors"]
    if (
        type(locked) is not bool
        or type(youtube_open) is not bool
        or (youtube_open and not locked)
        or (title is not None and not isinstance(title, str))
        or reply["calendar"] not in ("live", "cached", "unavailable")
        or not isinstance(errors, list)
        or not all(isinstance(error, str) for error in errors)
    ):
        raise ValueError("invalid status fields")

    today = datetime.now().date()
    times = {}
    for key in ("until", "youtube_starts", "youtube_until"):
        value = reply[key]
        if value is not None:
            stamp = datetime.fromisoformat(value)
            if stamp.tzinfo is None:
                raise ValueError("status time must include a UTC offset")
            local = stamp.astimezone()
            times[key] = local.strftime(
                "%-I:%M %p" if local.date() == today else "%Y-%m-%d %-I:%M %p"
            )

    if locked:
        text = title or "Locked"
        if "until" in times:
            text += f" until {times['until']}"
    else:
        text = title or "Open"
        if "until" in times:
            text += f", locks {times['until']}"
    if youtube_open:
        text += f" (YouTube open until {times['youtube_until']})"
    if errors:
        text += " · degraded"
    state = "locked" if locked else "open"
    return {
        "text": text,
        "alt": state,
        "class": state,
        "tooltip": _format_status(reply, twelve_hour=True),
        # The focus block's title for other front ends. An open state's title
        # is just whatever non-locking event is active, so only report it when
        # locked.
        "title": title if locked else None,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="focus", description=__doc__)
    parser.add_argument("--socket", type=Path, default=DEFAULT_SOCKET)
    commands = parser.add_subparsers(dest="command", required=True)
    status = commands.add_parser(
        "status", help="show the current lock and override times"
    )
    status.add_argument("--json", action="store_true", help="show Waybar JSON")
    on = commands.add_parser("on", help="start or extend a manual lock")
    on.add_argument("minutes", nargs="?", type=int, help="lock duration (default: 60)")
    override = commands.add_parser("override", help="request a YouTube override")
    override.add_argument("category", choices=("youtube",))
    args = parser.parse_args(argv)

    payload = {"command": args.command}
    waybar_json = args.command == "status" and args.json
    if args.command == "on" and args.minutes is not None:
        if args.minutes <= 0:
            parser.error("minutes must be a positive whole number")
        payload["minutes"] = args.minutes
    if args.command == "override":
        try:
            reason = input("Reason (no secrets): ")
        except (EOFError, KeyboardInterrupt):
            print("focus: a reason is required", file=sys.stderr)
            return 1
        payload.update(category=args.category, reason=reason)

    try:
        reply = request(args.socket, payload)
        if not reply["ok"]:
            if waybar_json:
                raise ValueError("status request rejected")
            print(f"focus: {reply['error']}", file=sys.stderr)
            return 1
        print(
            json.dumps(_format_waybar(reply)) if waybar_json else _format_status(reply)
        )
    except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
        if waybar_json:
            print(json.dumps(WAYBAR_UNAVAILABLE))
            return 0
        print("focus: could not get a valid response from focusd", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
