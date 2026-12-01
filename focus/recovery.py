"""Remove focusd's hosts block using the system Python after the service exits."""

import argparse
import os
import sys
from pathlib import Path

from .hosts import HostsError, apply
from .ipc import DEFAULT_SOCKET
from .service_paths import (
    ConfigError,
    check_directory,
    check_production_hosts,
    own_runtime,
)


def cleanup_hosts(hosts_path: Path, runtime: Path) -> None:
    check_directory(runtime, private=False, production=True)
    with own_runtime(runtime):
        check_production_hosts(hosts_path)
        apply(hosts_path, [])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("hosts_path", type=Path)
    args = parser.parse_args(argv)
    try:
        if os.getresuid() != (0, 0, 0):
            raise ConfigError("focusd cleanup requires root")
        cleanup_hosts(args.hosts_path, DEFAULT_SOCKET.parent)
    except (ConfigError, HostsError, OSError) as exc:
        print(f"focusd cleanup: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
