"""Read-only native messaging host for the Zen companion."""

import argparse
import json
import select
import struct
import sys
from pathlib import Path

from .ipc import DEFAULT_SOCKET, request


def browser_state(path: Path) -> str:
    try:
        reply = request(path, {"command": "status"})
    except (OSError, ValueError, RecursionError):
        return "unavailable"
    locked = reply.get("locked")
    youtube_open = reply.get("youtube_open")
    if not reply["ok"] or type(locked) is not bool or type(youtube_open) is not bool:
        return "unavailable"
    return "blocked" if locked and not youtube_open else "allowed"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, default=DEFAULT_SOCKET)
    args = parser.parse_args()
    try:
        while True:
            message = json.dumps({"state": browser_state(args.socket)}).encode()
            sys.stdout.buffer.write(struct.pack("=I", len(message)) + message)
            sys.stdout.buffer.flush()
            # The extension subscribes by opening the port. It sends no commands.
            if select.select([sys.stdin.buffer], [], [], 1)[0]:
                return
    except BrokenPipeError:
        return


if __name__ == "__main__":
    main()
