"""One newline-delimited JSON request per private Unix socket connection."""

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from .models import Operation, ReadOperation, Result, WriteOperation
from .runtime import Refused, check_private

MAX_REQUEST_BYTES = 4096
MAX_RESPONSE_BYTES = 16384
REQUEST_TIMEOUT_SECONDS = 100
WRITE_OPERATIONS = ("fan", "light", "delay")


@dataclass(frozen=True, slots=True)
class ReadRequest:
    op: ReadOperation


@dataclass(frozen=True, slots=True)
class WriteRequest:
    op: WriteOperation
    value: int


def unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def decode_request(message: bytes) -> ReadRequest | WriteRequest:
    if len(message) > MAX_REQUEST_BYTES or not message.endswith(b"\n"):
        raise Refused("Send one newline-terminated JSON request.")
    try:
        data = json.loads(message, object_pairs_hook=unique_keys)
    except (ValueError, UnicodeError, RecursionError):
        raise Refused("Invalid local JSON request.") from None
    if not isinstance(data, dict):
        raise Refused("Invalid local JSON request.")
    op = data.get("op")
    if op in ("status", "read") and set(data) == {"op"}:
        return ReadRequest(op)
    if (
        op in WRITE_OPERATIONS
        and set(data) == {"op", "value", "confirm"}
        and type(data["value"]) is int
        and data["confirm"] is True
    ):
        return WriteRequest(op, data["value"])
    raise Refused("Use a supported operation and explicitly confirm each integer setting.")


def unavailable(operation: Operation, *, attempted: bool = False) -> Result:
    if operation in WRITE_OPERATIONS and attempted:
        return Result(
            ok=False,
            outcome="uncertain",
            needs_read=True,
            written=None,
            error="Command outcome uncertain. Read current state before making another request.",
        )
    return Result(ok=False, outcome="refused", error="The private Zephyr worker is unavailable.")


async def request(runtime: Path, operation: Operation, value: int | None = None) -> Result:
    """Call the service once. A lost reply to a write is an uncertain outcome."""
    writer: asyncio.StreamWriter | None = None
    attempted = False
    try:
        check_private(runtime, kind="directory")
        check_private(runtime / "hood.sock", kind="socket")
        async with asyncio.timeout(3):
            reader, writer = await asyncio.open_unix_connection(
                runtime / "hood.sock", limit=MAX_RESPONSE_BYTES
            )
        payload: dict[str, str | int | bool] = {"op": operation}
        if value is not None:
            payload.update(value=value, confirm=True)
        attempted = True
        async with asyncio.timeout(REQUEST_TIMEOUT_SECONDS):
            writer.write(json.dumps(payload).encode() + b"\n")
            await writer.drain()
            reply = await reader.readline()
        if not reply.endswith(b"\n") or len(reply) > MAX_RESPONSE_BYTES:
            return unavailable(operation, attempted=attempted)
        return Result.model_validate_json(reply)
    except (OSError, TimeoutError, ValueError, Refused, ValidationError):
        return unavailable(operation, attempted=attempted)
    finally:
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
