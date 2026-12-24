"""Check a blocklist file without root, the calendar URL or a running daemon.

Ownership and mode are not checked, because a candidate file still belongs to
the desktop user. focusd checks them on the installed copy.
"""

import argparse
import sys
from pathlib import Path

from .config import ConfigError, load_blocklist


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m focus.blocklist_check", description=__doc__
    )
    parser.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    try:
        categories, listed = load_blocklist(args.file, development=True)
    except ConfigError as exc:
        print(f"invalid: {exc}", file=sys.stderr)
        return 1
    print(f"valid: {sum(map(len, categories.values()))} sites")
    for category, hosts in categories.items():
        note = "" if category in listed else " (not in file, packaged defaults)"
        print(f"  {category}: {len(hosts)}{note}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
