"""One newline-delimited JSON request per private Unix socket connection."""

import asyncio
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import ValidationError

from .models import Operation, ReadOperation, Result, WriteOperation
from .runtime import Refused, check_private

MAX_REQUEST_BYTES = 4096
MAX_RESPONSE_BYTES = 16384
READ_TIMEOUT_SECONDS = 30
WRITE_TIMEOUT_SECONDS = 8
WRITE_OPERATIONS = ("fan", "light", "delay")
ID_PATTERN = re.compile(r"[0-9a-f]{32}")


@dataclass(frozen=True, slots=True)
class ReadRequest:
    op: ReadOperation


@dataclass(frozen=True, slots=True)
class WriteRequest:
    op: WriteOperation
    value: int
    command_id: str


@dataclass(frozen=True, slots=True)
class RecoveryRequest:
    op: Literal["receipt", "acknowledge"]
    command_id: str


def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def decode_request(message: bytes) -> ReadRequest | WriteRequest | RecoveryRequest:
    if len(message) > MAX_REQUEST_BYTES or not message.endswith(b"\n"):
        raise Refused("Send one newline-terminated JSON request.")
    try:
        data = json.loads(message, object_pairs_hook=unique_keys)
    except (ValueError, UnicodeError, RecursionError):
        raise Refused("Invalid local JSON request.") from None
    if not isinstance(data, dict):
        raise Refused("Invalid local JSON request.")
    op = data.get("op")
    if op in ("status", "read", "recovery_status") and set(data) == {"op"}:
        return ReadRequest(op)
    raw_id = data.get("id")
    command_id = raw_id if isinstance(raw_id, str) and ID_PATTERN.fullmatch(raw_id) else None
    if (
        op in WRITE_OPERATIONS
        and set(data) in ({"op", "value", "confirm"}, {"op", "value", "confirm", "id"})
        and type(data["value"]) is int
        and data["confirm"] is True
        and ("id" not in data or command_id is not None)
    ):
        return WriteRequest(op, data["value"], command_id or uuid4().hex)
    if op == "receipt" and set(data) == {"op", "id"} and command_id is not None:
        return RecoveryRequest(op, command_id)
    if (
        op == "acknowledge"
        and set(data) == {"op", "id", "checked"}
        and data["checked"] is True
        and command_id is not None
    ):
        return RecoveryRequest(op, command_id)
    raise Refused("Use a supported operation and explicitly confirm each integer setting.")


def unavailable(operation: Operation, *, attempted: bool = False) -> Result:
    if operation in WRITE_OPERATIONS and attempted:
        return Result(
            ok=False,
            outcome="uncertain",
            needs_read=True,
            written=None,
            error="Command outcome uncertain. Review the hood in plugin settings.",
        )
    return Result(ok=False, outcome="refused", error="The private Zephyr worker is unavailable.")


async def exchange(runtime: Path, payload: dict[str, str | int | bool], budget: float) -> Result:
    writer: asyncio.StreamWriter | None = None
    try:
        check_private(runtime, kind="directory")
        check_private(runtime / "hood.sock", kind="socket")
        async with asyncio.timeout(budget):
            reader, writer = await asyncio.open_unix_connection(
                runtime / "hood.sock", limit=MAX_RESPONSE_BYTES
            )
            writer.write(json.dumps(payload).encode() + b"\n")
            await writer.drain()
            reply = await reader.readline()
        if not reply.endswith(b"\n") or len(reply) > MAX_RESPONSE_BYTES:
            raise ValueError("Invalid reply")
        return Result.model_validate_json(reply)
    finally:
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass


async def request(
    runtime: Path, operation: Operation, value: int | None = None, *, command_id: str | None = None
) -> Result:
    """A confirmed write is acknowledged once; a lost reply is never replayed."""
    payload: dict[str, str | int | bool] = {"op": operation}
    write = operation in WRITE_OPERATIONS
    if write and value is not None:
        command_id = uuid4().hex
        payload.update(value=value, confirm=True, id=command_id)
    elif operation == "acknowledge" and command_id:
        payload.update(id=command_id, checked=True)
    attempted = False
    try:
        deadline = asyncio.get_running_loop().time() + (
            WRITE_TIMEOUT_SECONDS if write else READ_TIMEOUT_SECONDS
        )
        check_private(runtime, kind="directory")
        check_private(runtime / "hood.sock", kind="socket")
        attempted = True
        result = await exchange(runtime, payload, deadline - asyncio.get_running_loop().time())
        if (
            write
            and result.outcome == "confirmed"
            and result.confirmed
            and result.needs_read
            and command_id
        ):
            receipt = await exchange(
                runtime,
                {"op": "receipt", "id": command_id},
                deadline - asyncio.get_running_loop().time(),
            )
            if not receipt.ok or receipt.needs_read:
                return unavailable(operation, attempted=True)
            result.needs_read = False
        return result
    except (OSError, TimeoutError, ValueError, Refused, ValidationError):
        return unavailable(operation, attempted=attempted)
