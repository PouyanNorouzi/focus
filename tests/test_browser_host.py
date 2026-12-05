import json
import select
import socket
import struct
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest


@pytest.mark.parametrize(
    ("reply", "state"),
    [
        ({"ok": True, "locked": True, "youtube_open": False}, "blocked"),
        ({"ok": True, "locked": True, "youtube_open": True}, "allowed"),
        ({"ok": True, "locked": False, "youtube_open": False}, "allowed"),
        ({"ok": True, "locked": "false", "youtube_open": False}, "unavailable"),
        ({"ok": False}, "unavailable"),
    ],
)
def test_browser_helper_only_queries_status(tmp_path, reply, state):
    def respond():
        connection, _ = server.accept()
        with connection, connection.makefile("rb") as stream:
            assert json.loads(stream.readline()) == {"command": "status"}
            connection.sendall(json.dumps(reply).encode() + b"\n")

    path = tmp_path / "focus.sock"
    with socket.socket(socket.AF_UNIX) as server, ThreadPoolExecutor() as pool:
        server.bind(str(path))
        server.listen()
        server.settimeout(3)
        response = pool.submit(respond)
        with subprocess.Popen(
            [sys.executable, "-m", "focus.browser_host", "--socket", str(path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as process:
            try:
                assert select.select([process.stdout], [], [], 3)[0]
                header = process.stdout.read(4)
                assert len(header) == 4
                (length,) = struct.unpack("=I", header)
                assert json.loads(process.stdout.read(length)) == {"state": state}
                response.result()
            finally:
                process.terminate()
