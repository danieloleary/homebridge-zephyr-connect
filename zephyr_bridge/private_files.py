"""Private filesystem operations shared by bootstrap, settings, and the worker."""

import fcntl
import json
import os
import stat
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any


class Refused(Exception):
    """A locally rejected request with a fixed, public-safe explanation."""

    def __init__(self, message: str, code: str = "service_error") -> None:
        super().__init__(message)
        self.code = code


def check_private(path: Path, *, kind: str = "file") -> None:
    info = path.lstat()
    expected = {"file": stat.S_ISREG, "directory": stat.S_ISDIR, "socket": stat.S_ISSOCK}[kind]
    if not expected(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Refused("The connection files must be private to their OS user.", "storage_error")


def private_directory(path: Path) -> None:
    path.mkdir(mode=0o700, exist_ok=True)
    check_private(path, kind="directory")


def sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def atomic_json(path: Path, value: Any) -> None:
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=path.parent, prefix=".zephyr-", delete=False
    ) as handle:
        temporary = Path(handle.name)
        try:
            json.dump(value, handle, allow_nan=False, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
            os.replace(temporary, path)
            sync_directory(path.parent)
        finally:
            temporary.unlink(missing_ok=True)


@contextmanager
def runtime_lock(runtime: Path, *, name: str = "owner.lock", wait: float = 0) -> Iterator[None]:
    private_directory(runtime)
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
    with os.fdopen(os.open(runtime / name, flags, 0o600), "r+") as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise Refused("The runtime lock must be a private regular file.", "storage_error")
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise Refused(
                        "The hood connection is busy. Try again shortly.", "busy"
                    ) from None
                time.sleep(0.1)
        yield


def setup_active(runtime: Path) -> bool:
    """Unlike a marker file, a lease releases even when a settings process dies."""
    try:
        with runtime_lock(runtime, name="setup.lock"):
            return False
    except Refused as error:
        if error.code != "busy":
            raise
        return True
