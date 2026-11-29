"""Talk to the running focus daemon."""

import argparse
import sys
from datetime import datetime
from pathlib import Path

from .calendar import State
from .calendar_check import describe_state
from .ipc import DEFAULT_SOCKET, request


def _local_time(value: str) -> str:
    return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S")


def _format_status(reply: dict) -> str:
    until = datetime.fromisoformat(reply["until"]) if reply["until"] else None
    line = describe_state(State(reply["locked"], reply["title"], until))
    if reply["calendar"] == "cached":
        line += " (cached calendar)"
    elif reply["calendar"] == "unavailable":
        line += " (no calendar data)"
    if reply["youtube_open"]:
        line += f" | YouTube open until {_local_time(reply['youtube_until'])}"
    elif reply["youtube_starts"]:
        if "hosts" in reply["errors"]:
            line += " | YouTube override awaiting hosts reconciliation"
        else:
            line += f" | YouTube opens at {_local_time(reply['youtube_starts'])}"
    if reply["errors"]:
        line += " | enforcement degraded: " + ", ".join(reply["errors"])
    return line


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="focus", description=__doc__)
    parser.add_argument("--socket", type=Path, default=DEFAULT_SOCKET)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("status", help="show the current lock and override times")
    on = commands.add_parser("on", help="start or extend a manual lock")
    on.add_argument("minutes", nargs="?", type=int, help="lock duration (default: 60)")
    override = commands.add_parser("override", help="request a YouTube override")
    override.add_argument("category", choices=("youtube",))
    args = parser.parse_args(argv)

    payload = {"command": args.command}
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
            print(f"focus: {reply['error']}", file=sys.stderr)
            return 1
        print(_format_status(reply))
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        print("focus: could not get a valid response from focusd", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
