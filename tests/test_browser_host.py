import json
import select
import socket
import struct
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest


@pytest.mark.parametrize(
    ("reply", "blocked"),
    [
        (
            {"ok": True, "blocked_hosts": ["youtube.com", "x.com"]},
            ["youtube.com", "x.com"],
        ),
        ({"ok": True, "blocked_hosts": []}, []),
        ({"ok": True, "locked": True}, None),
        ({"ok": True, "blocked_hosts": "youtube.com"}, None),
        ({"ok": True, "blocked_hosts": [1]}, None),
        ({"ok": False}, None),
    ],
)
def test_browser_helper_only_queries_status(tmp_path, reply, blocked):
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
        # The browser appends the manifest path and the add-on ID.
        with subprocess.Popen(
            [
                sys.executable,
                "-m",
                "focus.browser_host",
                "--socket",
                str(path),
                "/home/user/.mozilla/native-messaging-hosts/focus_browser.json",
                "focus-youtube@focus.local",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        ) as process:
            try:
                assert select.select([process.stdout], [], [], 3)[0]
                header = process.stdout.read(4)
                assert len(header) == 4
                (length,) = struct.unpack("=I", header)
                assert json.loads(process.stdout.read(length)) == {"blocked": blocked}
                response.result()
            finally:
                process.terminate()
