"""Read-only native messaging host for the Zen companion."""

import argparse
import json
import select
import struct
import sys
from pathlib import Path

from .ipc import DEFAULT_SOCKET, request


def blocked_hosts(path: Path) -> list[str] | None:
    """The sites focusd blocks right now, or None if its status is unknown."""
    try:
        reply = request(path, {"command": "status"})
    except (OSError, ValueError, RecursionError):
        return None
    hosts = reply.get("blocked_hosts")
    if (
        not reply["ok"]
        or not isinstance(hosts, list)
        or not all(isinstance(host, str) for host in hosts)
    ):
        return None
    return hosts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--socket", type=Path, default=DEFAULT_SOCKET)
    # The browser passes the manifest path and the add-on ID as arguments.
    args, _ = parser.parse_known_args()
    try:
        while True:
            message = json.dumps({"blocked": blocked_hosts(args.socket)}).encode()
            sys.stdout.buffer.write(struct.pack("=I", len(message)) + message)
            sys.stdout.buffer.flush()
            # The extension subscribes by opening the port. It sends no commands.
            if select.select([sys.stdin.buffer], [], [], 1)[0]:
                return
    except BrokenPipeError:
        return


if __name__ == "__main__":
    main()
