"""Own the focusd-managed block in a hosts file.

This module will run as root once focusd is installed. Keep it small and
readable: no subprocess, no shell, no network. It only ever edits the lines
between the two marker comments.
"""

from __future__ import annotations

import os
import stat
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

BEGIN_MARKER = "# >>> focusd managed block — do not edit"
END_MARKER = "# <<< focusd managed block"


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
    """Remove every managed block, including an unterminated one."""
    kept: list[str] = []
    inside = False
    for line in text.splitlines(keepends=True):
        marker = line.strip()
        if marker == BEGIN_MARKER:
            inside = True
            continue
        if marker == END_MARKER:
            inside = False
            continue
        if not inside:
            kept.append(line)
    return "".join(kept)


def _newline(text: str) -> str:
    return "\r\n" if "\r\n" in text else "\n"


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
    for line in text.splitlines():
        marker = line.strip()
        if marker == BEGIN_MARKER:
            present = inside = True
            continue
        if marker == END_MARKER:
            inside = False
            continue
        if inside:
            fields = line.split()
            if len(fields) >= 2 and fields[1] not in hosts:
                hosts.append(fields[1])
    return present, hosts


def apply(path: Path, hosts: Sequence[str], dry_run: bool = False) -> WriteResult:
    """Make the file's managed block match `hosts`; never write when equal."""
    path = Path(path)
    if not path.is_absolute():
        raise HostsError(f"hosts path must be absolute: {path}")
    if path.is_symlink():
        raise HostsError(f"refusing to replace a symlink: {path}")
    if not path.exists():
        raise HostsError(f"hosts file does not exist: {path}")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):
        raise HostsError(f"not a regular file: {path}")

    try:
        current = path.read_text(encoding="utf-8", errors="surrogateescape")
    except OSError as exc:
        raise HostsError(f"cannot read {path}: {exc}") from exc

    desired = render(current, hosts)
    result = WriteResult(
        changed=desired != current,
        path=path,
        host_count=len(hosts),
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
        with os.fdopen(
            fd, "w", encoding="utf-8", errors="surrogateescape", newline=""
        ) as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp, stat.S_IMODE(info.st_mode))
        try:
            os.chown(tmp, info.st_uid, info.st_gid)
        except OSError:
            pass
        os.replace(tmp, path)
        tmp = None
    except OSError as exc:
        raise HostsError(f"cannot write {path}: {exc}") from exc
    finally:
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
