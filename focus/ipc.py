"""One bounded request and response per local connection."""

import json
import socket
import struct
from pathlib import Path

DEFAULT_SOCKET = Path("/run/focus/focus.sock")
REQUEST_LIMIT = 4096
RESPONSE_LIMIT = 65536
SERVER_TIMEOUT = 2
CLIENT_TIMEOUT = 3


def peer_uid(sock: socket.socket) -> int:
    credentials = struct.Struct("iII")
    _, uid, _ = credentials.unpack(
        sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, credentials.size)
    )
    return uid


def encode(message: dict) -> bytes:
    return (
        json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
    )


def request(path: Path, payload: dict) -> dict:
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(CLIENT_TIMEOUT)
        sock.connect(str(path))
        sock.sendall(encode(payload))
        with sock.makefile("rb") as stream:
            line = stream.readline(RESPONSE_LIMIT + 1)
    if len(line) > RESPONSE_LIMIT or not line.endswith(b"\n"):
        raise ValueError("incomplete or oversized daemon response")
    reply = json.loads(line)
    if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
        raise ValueError("invalid daemon response")
    return reply
