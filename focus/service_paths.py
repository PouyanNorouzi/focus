"""Shared ownership and path checks for the root service and recovery tool."""

import fcntl
import os
import stat
from contextlib import contextmanager
from pathlib import Path


class ConfigError(ValueError):
    """The service configuration or deployment paths are invalid."""


def check_directory(path: Path, *, private: bool, production: bool = False) -> None:
    if not path.is_absolute() or ".." in path.parts:
        raise ConfigError("service directories must use absolute paths without '..'")
    directories = (*reversed(path.parents), path) if production else (path,)
    for directory in directories:
        info = directory.lstat()
        forbidden = 0o077 if private and directory == path else 0o022
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_mode & forbidden
        ):
            raise ConfigError("unsafe service directory ownership or permissions")


def check_production_hosts(path: Path) -> None:
    check_directory(path.parent, private=False, production=True)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ConfigError(
            "production hosts file must be regular, root-owned, and writable only by root"
        )


@contextmanager
def own_runtime(directory: Path):
    with os.fdopen(
        os.open(
            directory / "focusd.lock",
            os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
            0o600,
        ),
        "rb",
    ) as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ConfigError("daemon lock must be a regular file")
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ConfigError("focusd already owns this runtime directory") from None
        yield
