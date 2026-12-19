"""Private on-disk state, single worker ownership, and crash-safe writes."""

import fcntl
import json
import os
import stat
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import Field, ValidationError

from .models import Contract, ModelName

DEFAULT_RUNTIME = Path.home() / ".zephyr-connect"


class Refused(Exception):
    """A locally rejected request with a public-safe explanation."""


class Binding(Contract):
    thing_name: Annotated[str, Field(min_length=1)]
    model: ModelName
    mac: Annotated[str, Field(pattern=r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$")]


class Session(Contract):
    schema_version: Literal[1] = 1
    binding: Binding
    tokens: dict[str, str | float]


def check_private(path: Path, *, kind: str = "file") -> None:
    info = path.lstat()
    expected = {"file": stat.S_ISREG, "directory": stat.S_ISDIR, "socket": stat.S_ISSOCK}[kind]
    if not expected(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise Refused("The runtime, session, and socket must be private to their OS user.")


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


def read_session(runtime: Path) -> Session:
    path = runtime / "session.json"
    try:
        check_private(runtime, kind="directory")
        check_private(path)
        saved = Session.model_validate_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Refused("Authorize your Zephyr Connect account locally first.") from None
    except (ValidationError, UnicodeError):
        raise Refused("The saved account session is invalid. Reauthorize locally.") from None
    return saved


@contextmanager
def runtime_lock(runtime: Path) -> Iterator[None]:
    runtime.mkdir(mode=0o700, exist_ok=True)
    check_private(runtime, kind="directory")
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC
    with os.fdopen(os.open(runtime / "owner.lock", flags, 0o600), "r+") as lock:
        info = os.fstat(lock.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise Refused("The runtime lock must be a private regular file.")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused("Stop the existing Zephyr worker before using this runtime.") from None
        yield


def pending_exists(runtime: Path) -> bool:
    marker = runtime / "pending.json"
    return marker.exists() or marker.is_symlink()


def mark_pending(runtime: Path) -> None:
    atomic_json(runtime / "pending.json", {"schema_version": 1})


def clear_pending(runtime: Path) -> None:
    if pending_exists(runtime):
        marker = runtime / "pending.json"
        check_private(marker)
        marker.unlink()
        sync_directory(runtime)
