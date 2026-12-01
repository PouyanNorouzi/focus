"""Own the focusd-managed block in a hosts file.

This module will run as root once focusd is installed. Keep it small and
readable: no subprocess, no shell, no network. It only ever edits the lines
between the two marker comments.
"""

from __future__ import annotations

import argparse
import errno
import os
import stat
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from io import StringIO
from pathlib import Path

from .blocklist import BlocklistError, hosts_for, validate_hosts
from .service_paths import ConfigError, check_directory

BEGIN_MARKER = "# >>> focusd managed block — do not edit"
END_MARKER = "# <<< focusd managed block"

_BEGIN_MARKERS = frozenset(
    {BEGIN_MARKER, "# >>> focusd managed block", "# >>> focusd managed block (v1)"}
)


class HostsError(Exception):
    """A hosts file we refuse to touch."""


@dataclass(frozen=True)
class WriteResult:
    """What one reconcile did, and the text it left (or would leave)."""

    changed: bool
    path: Path
    host_count: int
    text: str


def _split_blocks(text: str) -> tuple[list[str], list[list[str]]]:
    """Separate well-formed managed blocks from the surrounding file."""
    kept: list[str] = []
    blocks: list[list[str]] = []
    block: list[str] | None = None
    for line in StringIO(text):
        marker = line.strip(" \t\r\n")
        if marker in _BEGIN_MARKERS:
            if block is not None:
                raise HostsError(
                    "nested managed block begin marker; fix the file by hand"
                )
            block = []
        elif marker == END_MARKER:
            if block is None:
                raise HostsError("stray managed block end marker; fix the file by hand")
            blocks.append(block)
            block = None
        elif block is None:
            kept.append(line)
        else:
            block.append(line)
    if block is not None:
        raise HostsError("managed block has no end marker; fix the file by hand")
    return kept, blocks


def _newline(text: str) -> str:
    """The file's dominant line ending, so the block does not mix styles."""
    crlf = text.count("\r\n")
    return "\r\n" if crlf > text.count("\n") - crlf else "\n"


def render(text: str, hosts: Sequence[str]) -> str:
    """The file's text with exactly one managed block for `hosts`, or none."""
    kept, _ = _split_blocks(text)
    base = "".join(kept)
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
    _, blocks = _split_blocks(text)
    hosts: list[str] = []
    for block in blocks:
        for line in block:
            fields = line.split()
            if len(fields) >= 2 and fields[1] not in hosts:
                hosts.append(fields[1])
    return bool(blocks), hosts


def _read_snapshot(path: Path) -> tuple[str, os.stat_result, dict[str, bytes]]:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError as exc:
        raise HostsError(f"hosts file is missing: {path}") from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise HostsError(f"refusing to open a symlink: {path}") from exc
        raise HostsError(f"cannot open {path}: {exc}") from exc
    try:
        try:
            info = os.fstat(fd)
        except OSError as exc:
            raise HostsError(f"cannot stat {path}: {exc}") from exc
        if not stat.S_ISREG(info.st_mode):
            raise HostsError(f"not a regular file: {path}")
        if os.geteuid() == 0 and (info.st_uid != 0 or info.st_mode & 0o022):
            raise HostsError(
                f"hosts file must be root-owned and writable only by root: {path}"
            )
        try:
            with open(fd, "rb", closefd=False) as handle:
                current = handle.read().decode("utf-8", "surrogateescape")
            attributes = {name: os.getxattr(fd, name) for name in os.listxattr(fd)}
        except OSError as exc:
            raise HostsError(f"cannot read {path}: {exc}") from exc
    finally:
        os.close(fd)
    return current, info, attributes


def _snapshot_key(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_mode,
        info.st_uid,
        info.st_gid,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
    )


def apply(path: Path, hosts: Sequence[str], dry_run: bool = False) -> WriteResult:
    """Make the file's managed block match `hosts`; never write when equal."""
    path = Path(path)
    if isinstance(hosts, (str, bytes)):
        raise HostsError("hosts must be a sequence of hostnames, not a string")
    if not path.is_absolute():
        raise HostsError(f"hosts path must be absolute: {path}")
    if os.geteuid() == 0:
        try:
            check_directory(path.parent, private=False, production=True)
        except (ConfigError, OSError) as exc:
            raise HostsError(f"unsafe hosts directory: {path.parent}") from exc
    # Validate here, not only in the caller: this is the function that will
    # run as root, and a newline in a hostname would inject lines of its own.
    try:
        cleaned = validate_hosts(hosts)
    except BlocklistError as exc:
        raise HostsError(str(exc)) from exc

    for _ in range(3):
        current, info, attributes = _read_snapshot(path)
        desired = render(current, cleaned)
        result = WriteResult(
            changed=desired != current,
            path=path,
            host_count=len(cleaned),
            text=desired,
        )
        if (
            dry_run
            or not result.changed
            or _write_atomic(path, desired, info, attributes)
        ):
            return result
    raise HostsError(f"hosts file kept changing during reconciliation: {path}")


def _write_atomic(
    path: Path, text: str, info: os.stat_result, attributes: dict[str, bytes]
) -> bool:
    """Replace the file if the original snapshot still matches."""
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".focus-hosts-")
        with os.fdopen(fd, "wb") as handle:
            handle.write(text.encode("utf-8", "surrogateescape"))
            handle.flush()
            os.fchown(fd, info.st_uid, info.st_gid)
            os.fchmod(fd, stat.S_IMODE(info.st_mode))
            for name in os.listxattr(fd):
                if name not in attributes:
                    os.removexattr(fd, name)
            for name, value in attributes.items():
                os.setxattr(fd, name, value)
            os.fsync(handle.fileno())
        try:
            current = path.stat(follow_symlinks=False)
        except FileNotFoundError:
            return False
        if _snapshot_key(current) != _snapshot_key(info):
            return False
        os.replace(tmp, path)
        tmp = None
        _fsync_dir(path.parent)
        return True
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

    if os.geteuid() == 0:
        print(
            "the development hosts command requires an unprivileged user",
            file=sys.stderr,
        )
        return 2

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
