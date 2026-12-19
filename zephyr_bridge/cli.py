"""Commissioning commands and explicit one-shot terminal controls."""

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from .protocol import request
from .runtime import DEFAULT_RUNTIME, Refused, runtime_lock


def runtime_argument(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--runtime-dir",
        type=Path,
        default=Path(os.environ.get("ZEPHYR_RUNTIME_DIR", DEFAULT_RUNTIME)),
        help="Private runtime directory (default: ~/.zephyr-connect)",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Zephyr Connect range hood local service")
    runtime_argument(parser)
    commands = parser.add_subparsers(dest="operation", required=True)
    auth = commands.add_parser("authorize", help="Authorize your existing Zephyr Connect account")
    auth.add_argument("--model", help="Exact account-reported model (optional)")
    serve = commands.add_parser("serve", help="Start the single-hood worker")
    serve.add_argument(
        "--allow-control", action="store_true", help="Permit explicit hardware commands"
    )
    commands.add_parser("status", help="Read cached status and availability from the worker")
    commands.add_parser("read", help="Fetch fresh cloud state through the worker")
    dashboard = commands.add_parser("dashboard", help="Open a local read-only status panel")
    dashboard.add_argument(
        "--demo", action="store_true", help="Show synthetic state without a worker"
    )
    dashboard.add_argument("--port", type=int, default=8765, help="Localhost port (default: 8765)")
    for operation, description in (
        ("fan", "Set a discrete fan speed, including zero for off"),
        ("light", "Set a discrete light level, including zero for off"),
        ("delay", "Set delay-off in whole minutes, including zero to cancel"),
    ):
        sub = commands.add_parser(operation, help=description)
        sub.add_argument("value", type=int)
        sub.add_argument(
            "--confirm", action="store_true", required=True, help="Explicitly request this change"
        )
    args = parser.parse_args()
    runtime = args.runtime_dir.expanduser().absolute()
    try:
        if args.operation in ("authorize", "serve"):
            # Upstream exception details may contain account or AWS identifiers. The CLI emits safe messages.
            logging.disable(logging.CRITICAL)
            from .runtime import read_session
            from .vendor import TERMINAL_ERRORS, authorize
            from .worker import serve as run_worker

            try:
                if args.operation == "serve":
                    read_session(
                        runtime
                    )  # Missing authorization fails before cloud or socket setup.
                with runtime_lock(runtime):
                    if args.operation == "authorize":
                        asyncio.run(authorize(runtime, args.model))
                    else:
                        asyncio.run(run_worker(runtime, allow_control=args.allow_control))
            except TERMINAL_ERRORS:
                raise Refused(
                    "Cloud authorization or TLS policy failed. Verify your account locally."
                ) from None
        elif args.operation == "dashboard":
            from .dashboard import run_dashboard

            run_dashboard(runtime, port=args.port, demo=args.demo)
        else:
            value = getattr(args, "value", None)
            if args.operation == "delay" and value is not None:
                value *= 60
            result = asyncio.run(request(runtime, args.operation, value))
            print(result.model_dump_json(indent=2))
            return 0 if result.ok else 1
        return 0
    except Refused as error:
        print(error, file=sys.stderr)
    except (KeyboardInterrupt, EOFError):
        print("Zephyr operation canceled.", file=sys.stderr)
    except Exception as error:
        print(f"Zephyr operation failed ({type(error).__name__}).", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
