"""Private on-disk state, single worker ownership, and crash-safe writes."""

import hashlib
import json
import os
import pwd
import re
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal
from uuid import uuid4

from pydantic import Field, ValidationError

from .models import Contract, ModelName, PendingCommand, WriteOperation
from .private_files import Refused as Refused
from .private_files import atomic_json as atomic_json
from .private_files import check_private as check_private
from .private_files import private_directory, sync_directory
from .private_files import runtime_lock as runtime_lock

DEFAULT_RUNTIME = Path.home() / ".zephyr-connect"


class Binding(Contract):
    thing_name: Annotated[str, Field(min_length=1)]
    model: ModelName
    mac: Annotated[str, Field(pattern=r"^(?:[0-9a-f]{2}:){5}[0-9a-f]{2}$")]


class Session(Contract):
    schema_version: Literal[1] = 1
    binding: Binding = Field(repr=False)
    tokens: dict[str, str | float] = Field(repr=False)


def read_session(runtime: Path) -> Session:
    path = runtime / "session.json"
    try:
        check_private(runtime, kind="directory")
        check_private(path)
        if path.stat().st_size > 65_536:
            raise Refused("The saved session is invalid. Reconnect in settings.", "session_invalid")
        saved = Session.model_validate_json(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise Refused(
            "Connect your account in Homebridge plugin settings first.", "no_account"
        ) from None
    except (ValidationError, UnicodeError):
        raise Refused(
            "The saved account session is invalid. Reconnect in settings.", "session_invalid"
        ) from None
    return saved


def pending_exists(runtime: Path) -> bool:
    marker = runtime / "pending.json"
    return marker.exists() or marker.is_symlink()


def read_pending(runtime: Path) -> PendingCommand | None:
    if not pending_exists(runtime):
        return None
    marker = runtime / "pending.json"
    check_private(marker)
    try:
        return PendingCommand.model_validate_json(marker.read_text(encoding="utf-8"))
    except ValidationError:
        raise Refused(
            "An earlier command needs recovery before control can resume.", "pending_conflict"
        ) from None


def migrate_pending(runtime: Path) -> None:
    if not pending_exists(runtime):
        return
    marker = runtime / "pending.json"
    check_private(marker)
    # 0.1.0 recorded only the existence of an uncertain write. Require all
    # possible affected fields before explicitly acknowledging that marker.
    if marker.read_text(encoding="utf-8").strip().replace(" ", "") == '{"schema_version":1}':
        atomic_json(
            marker, PendingCommand(id=uuid4().hex, operation="unknown").model_dump(mode="json")
        )
    read_pending(runtime)


def mark_pending(
    runtime: Path, operation: WriteOperation, value: int, command_id: str
) -> PendingCommand:
    pending = PendingCommand(id=command_id, operation=operation, value=value)
    atomic_json(runtime / "pending.json", pending.model_dump(mode="json"))
    return pending


def confirm_pending(runtime: Path, pending: PendingCommand) -> None:
    atomic_json(
        runtime / "pending.json",
        pending.model_copy(update={"confirmed": True}).model_dump(mode="json"),
    )


def journal_for(binding: Binding, root: Path | None = None) -> Path:
    base = root or Path(pwd.getpwuid(os.getuid()).pw_dir) / ".zephyr-connect-owners"
    return base / hashlib.sha256(binding.mac.encode()).hexdigest()


@contextmanager
def binding_owner(binding: Binding, runtime: Path, *, root: Path | None = None) -> Iterator[Path]:
    journal = journal_for(binding, root)
    private_directory(journal.parent)
    try:
        with runtime_lock(journal):
            if pending_exists(runtime) and runtime != journal:
                migrate_pending(runtime)
                old = read_pending(runtime)
                current = read_pending(journal)
                if current and current != old:
                    raise Refused(
                        "Two unresolved command journals need recovery.", "pending_conflict"
                    )
                if old and current is None:
                    atomic_json(journal / "pending.json", old.model_dump(mode="json"))
                clear_pending(runtime)
            migrate_pending(journal)
            yield journal
    except Refused as error:
        if error.code == "busy":
            raise Refused("Another worker owns control of this hood.", "binding_busy") from None
        raise


def clear_pending(runtime: Path) -> None:
    if pending_exists(runtime):
        marker = runtime / "pending.json"
        check_private(marker)
        marker.unlink()
        sync_directory(runtime)


def write_health(runtime: Path, code: str) -> None:
    atomic_json(
        runtime / "health.json", {"code": code, "updated_at": datetime.now(UTC).isoformat()}
    )


def account_revision(runtime: Path) -> str | None:
    path = runtime / "authorization.json"
    try:
        check_private(path)
        if path.stat().st_size > 256:
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        revision = data.get("revision") if isinstance(data, dict) else None
        return (
            revision
            if isinstance(revision, str) and re.fullmatch(r"[0-9a-f]{32}", revision)
            else None
        )
    except (OSError, ValueError, Refused):
        return None
