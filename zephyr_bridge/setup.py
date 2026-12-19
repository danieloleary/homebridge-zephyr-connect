"""Homebridge settings' private, bounded process protocol. No terminal prompts."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .private_files import Refused, check_private, runtime_lock, sync_directory

if TYPE_CHECKING:
    from .runtime import Binding

MAX_MESSAGE = 4096


def emit(event: str, **details: Any) -> None:
    print(json.dumps({"event": event, **details}, allow_nan=False), flush=True)


def read_message() -> dict[str, Any]:
    line = sys.stdin.buffer.readline(MAX_MESSAGE + 1)
    if not line or len(line) > MAX_MESSAGE or not line.endswith(b"\n"):
        raise Refused("Account connection canceled.", "cancelled")
    try:
        data = json.loads(line)
    except (ValueError, UnicodeError, RecursionError):
        raise Refused("Invalid account request.", "invalid_request") from None
    if not isinstance(data, dict):
        raise Refused("Invalid account request.", "invalid_request")
    return data


async def authorize_ui(runtime: Path) -> None:
    from .runtime import write_health
    from .vendor import authorize

    data = read_message()
    email, password = data.get("email"), data.get("password")
    if (
        set(data) != {"email", "password"}
        or not isinstance(email, str)
        or not 0 < len(email.strip()) <= 254
        or not isinstance(password, str)
        or not 0 < len(password) <= 512
    ):
        raise Refused("Enter your Zephyr Connect email and password.", "invalid_request")

    async def choose(bindings: Sequence[Binding]) -> Binding:
        emit(
            "choices",
            choices=[
                {"id": index, "model": binding.model, "mac_suffix": binding.mac[-8:].upper()}
                for index, binding in enumerate(bindings)
            ],
        )
        answer = await asyncio.to_thread(read_message)
        index = answer.get("id")
        if (
            set(answer) != {"id", "confirm"}
            or answer.get("confirm") is not True
            or type(index) is not int
            or not 0 <= index < len(bindings)
        ):
            raise Refused("Confirm the selected hood first.", "cancelled")
        return bindings[index]

    await authorize(runtime, email.strip(), password, choose)
    write_health(runtime, "starting")
    emit("authorized")


def sign_out(runtime: Path) -> None:
    # The managed worker has released its owner lease before this executes,
    # so a late refresh cannot recreate the removed session.
    for name in ("session.json", "authorization.json", "state.json", "health.json"):
        path = runtime / name
        try:
            check_private(path)
            path.unlink()
        except FileNotFoundError:
            pass
    sync_directory(runtime)
    emit("signed_out")


def main() -> int:
    os.umask(0o077)
    logging.disable(logging.CRITICAL)
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("operation", choices=("authorize", "sign-out"))
    args = parser.parse_args()
    try:
        # The separate setup lease requests a managed worker shutdown. It
        # remains held through confirmation, cancellation, or sign-out.
        with runtime_lock(args.runtime, name="setup.lock"), runtime_lock(args.runtime, wait=25):
            if args.operation == "authorize":
                asyncio.run(authorize_ui(args.runtime))
            else:
                sign_out(args.runtime)
        return 0
    except Exception as error:
        if args.operation == "authorize":
            from .vendor import connection_error

            code = connection_error(error, signing_in=True)
        else:
            code = error.code if isinstance(error, Refused) else "storage_error"
        emit("error", code=code)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
