"""Own the focusd-managed block in a hosts file.

This module will run as root once focusd is installed. Keep it small and
readable: no subprocess, no shell, no network. It only ever edits the lines
between the two marker comments.
"""

from __future__ import annotations

import argparse
import os
import stat
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from io import StringIO
from pathlib import Path

from .blocklist import BlocklistError, hosts_for, validate_hosts

BEGIN_MARKER = "# >>> focusd managed block — do not edit"
END_MARKER = "# <<< focusd managed block"

# The block is persistent state in a file that survives upgrades, so the
# markers are matched by a stable prefix: rewording the full marker later
# must not turn old entries into unowned, permanently blocking lines.
_BEGIN_PREFIX = "# >>> focusd managed block"
_END_PREFIX = "# <<< focusd managed block"


class HostsError(Exception):
    """A hosts file we refuse to touch."""


@dataclass(frozen=True)
class WriteResult:
    """What one reconcile did, and the text it left (or would leave)."""

    changed: bool
    path: Path
    host_count: int
    text: str


def _strip(text: str) -> str:
    """Remove every managed block; refuse a block with no end marker.

    A begin marker with no end marker means the file was hand-edited or
    truncated. Guessing where our lines stop would delete whatever follows,
    so we refuse and leave the file for a human.
    """
    kept: list[str] = []
    inside = False
    for line in StringIO(text):
        marker = line.strip(" \t\r\n")
        if marker.startswith(_BEGIN_PREFIX):
            inside = True
            continue
        if marker.startswith(_END_PREFIX):
            inside = False
            continue
        if not inside:
            kept.append(line)
    if inside:
        raise HostsError("managed block has no end marker; fix the file by hand")
    return "".join(kept)


def _newline(text: str) -> str:
    """The file's dominant line ending, so the block does not mix styles."""
    crlf = text.count("\r\n")
    return "\r\n" if crlf > text.count("\n") - crlf else "\n"


def render(text: str, hosts: Sequence[str]) -> str:
    """The file's text with exactly one managed block for `hosts`, or none."""
    base = _strip(text)
    if not hosts:
        return base
    newline = _newline(base)
    if base and not base.endswith("\n"):
        base += newline
    lines = [BEGIN_MARKER]
    for host in hosts:
        lines.append(f"0.0.0.0 {host}")
        lines.append(f"::1 {host}")
    lines.append(END_MARKER)
    return base + newline.join(lines) + newline


def read_block(text: str) -> tuple[bool, list[str]]:
    """Whether a managed block is present, and which hosts it names."""
    present = False
    inside = False
    hosts: list[str] = []
    for line in StringIO(text):
        marker = line.strip(" \t\r\n")
        if marker.startswith(_BEGIN_PREFIX):
            present = inside = True
            continue
        if marker.startswith(_END_PREFIX):
            inside = False
            continue
        if inside:
            fields = line.split()
            if len(fields) >= 2 and fields[1] not in hosts:
                hosts.append(fields[1])
    if inside:
        raise HostsError("managed block has no end marker; fix the file by hand")
    return present, hosts


def apply(path: Path, hosts: Sequence[str], dry_run: bool = False) -> WriteResult:
    """Make the file's managed block match `hosts`; never write when equal."""
    path = Path(path)
    if isinstance(hosts, (str, bytes)):
        raise HostsError("hosts must be a sequence of hostnames, not a string")
    if not path.is_absolute():
        raise HostsError(f"hosts path must be absolute: {path}")
    if path.is_symlink():
        raise HostsError(f"refusing to replace a symlink: {path}")
    if not path.exists():
        raise HostsError(f"hosts file does not exist: {path}")
    try:
        info = path.stat()
    except OSError as exc:
        raise HostsError(f"cannot stat {path}: {exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise HostsError(f"not a regular file: {path}")

    # Validate here, not only in the caller: this is the function that will
    # run as root, and a newline in a hostname would inject lines of its own.
    try:
        cleaned = validate_hosts(hosts)
    except BlocklistError as exc:
        raise HostsError(str(exc)) from exc

    try:
        # Bytes, not read_text: universal newline translation would turn a
        # CRLF file into LF and rewrite every line we do not own.
        current = path.read_bytes().decode("utf-8", "surrogateescape")
    except OSError as exc:
        raise HostsError(f"cannot read {path}: {exc}") from exc

    desired = render(current, cleaned)
    result = WriteResult(
        changed=desired != current,
        path=path,
        host_count=len(cleaned),
        text=desired,
    )
    if dry_run or not result.changed:
        return result

    _write_atomic(path, desired, info)
    return result


def _write_atomic(path: Path, text: str, info: os.stat_result) -> None:
    """Replace the file in one step, keeping its mode and owner."""
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".focus-hosts-")
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8", "surrogateescape"))
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, stat.S_IMODE(info.st_mode))
        try:
            os.chown(tmp, info.st_uid, info.st_gid)
        except OSError:
            pass
        os.replace(tmp, path)
        tmp = None
        _fsync_dir(path.parent)
    except OSError as exc:
        raise HostsError(f"cannot write {path}: {exc}") from exc
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _fsync_dir(directory: Path) -> None:
    """Best-effort: make the rename durable, never fail the write for it."""
    try:
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def main(argv: list[str] | None = None) -> int:
    """Development entry point: write the block to a copy, never /etc/hosts."""
    parser = argparse.ArgumentParser(
        prog="focus.hosts",
        description="Development tool: write the focusd hosts block to a copy.",
    )
    parser.add_argument(
        "--path",
        required=True,
        type=Path,
        help="hosts file to edit (a copy; /etc/hosts is refused here)",
    )
    parser.add_argument("--state", required=True, choices=("locked", "open"))
    parser.add_argument(
        "--youtube-open",
        action="store_true",
        help="leave the youtube entries out, as the override does",
    )
    parser.add_argument("--dry-run", action="store_true", help="show, write nothing")
    parser.add_argument(
        "--print", action="store_true", dest="show", help="print the resulting file"
    )
    args = parser.parse_args(argv)

    path = args.path.expanduser()
    if path.resolve() == Path("/etc/hosts").resolve():
        print(
            "refusing to write /etc/hosts; milestone 2 only targets a copy",
            file=sys.stderr,
        )
        return 2

    locked = args.state == "locked"
    try:
        result = apply(path, hosts_for(locked, args.youtube_open), dry_run=args.dry_run)
    except HostsError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    if locked and result.changed:
        verb = "would be written" if args.dry_run else "written"
        line = f"locked: {result.host_count} hosts {verb} to {result.path}"
    elif locked:
        line = f"locked: no change ({result.host_count} hosts) in {result.path}"
    elif result.changed:
        verb = "would be removed" if args.dry_run else "removed"
        line = f"open: block {verb} from {result.path}"
    else:
        line = f"open: no block to remove in {result.path}"
    print(line)
    if args.show:
        # The file may hold bytes that are not valid UTF-8; a preview must
        # never end in a traceback after a successful write.
        print(result.text.encode("utf-8", "backslashreplace").decode("utf-8"), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
