"""Own the focusd-managed block in a hosts file.

This module will run as root once focusd is installed. Keep it small and
readable: no subprocess, no shell, no network. It only ever edits the lines
between the two marker comments.
"""

from __future__ import annotations

from collections.abc import Sequence

BEGIN_MARKER = "# >>> focusd managed block — do not edit"
END_MARKER = "# <<< focusd managed block"


class HostsError(Exception):
    """A hosts file we refuse to touch."""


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
