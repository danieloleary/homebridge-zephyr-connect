"""MCP over stdio. All account access and command safety live in the worker."""

import argparse
from pathlib import Path
from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field, StrictBool

from .cli import runtime_argument
from .models import CommandId, Result, WriteOperation
from .protocol import request

Level = Annotated[int, Field(strict=True, ge=0)]
Minutes = Annotated[int, Field(strict=True, ge=0, le=10)]


def make_server(runtime: Path) -> MCPServer:
    server = MCPServer(
        "Zephyr Connect",
        version="0.2.1",
        website_url="https://olearygood.com/",
        instructions=(
            "Read the hood state when asked. Change a setting only after the user explicitly requests "
            "the exact value and confirms the action. The worker also requires control to be enabled. "
            "An uncertain response may mean the command took effect. Read the hood, tell the user "
            "what was observed, and wait for the user to explicitly acknowledge the specific pending command. Never automatically repeat a write."
        ),
        log_level="WARNING",
    )
    read_hint = ToolAnnotations(read_only_hint=True, open_world_hint=True)
    write_hint = ToolAnnotations(
        read_only_hint=False,
        destructive_hint=True,
        idempotent_hint=False,
        open_world_hint=True,
    )

    @server.tool(annotations=read_hint)
    async def get_hood_status() -> Result:
        """Show the last reported hood state, timestamp, availability, and command readiness from the local worker."""
        return await request(runtime, "status")

    @server.tool(annotations=read_hint)
    async def read_hood() -> Result:
        """Fetch fresh cloud state without clearing the earlier-command barrier. This never actuates the hood."""
        return await request(runtime, "read")

    @server.tool(annotations=read_hint)
    async def get_command_recovery() -> Result:
        """Show the current pending command, including its unique recovery ID."""
        return await request(runtime, "recovery_status")

    @server.tool(
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, open_world_hint=True
        )
    )
    async def acknowledge_hood_command(command_id: CommandId, checked: StrictBool) -> Result:
        """Only after the user checks the actual hood and explicitly requests recovery, acknowledge this exact pending command using its ID. Fetch fresh state. Never actuates the hood."""
        if checked is not True:
            return Result(
                ok=False, outcome="refused", error="Ask the user to check the actual hood first."
            )
        return await request(runtime, "acknowledge", command_id=command_id)

    async def control(operation: WriteOperation, value: int, confirm: bool) -> Result:
        if confirm is not True:
            return Result(
                ok=False,
                outcome="refused",
                error="Request the user's explicit confirmation before changing the hood.",
            )
        return await request(runtime, operation, value)

    @server.tool(annotations=write_hint)
    async def set_fan_speed(level: Level, confirm: StrictBool) -> Result:
        """Set fan speed to a discrete level. Zero turns the fan off. Read capabilities first, use an expressly requested level, and set confirm to true only with the user's approval. An uncertain result requires explicit recovery for its pending command and a new request. Never retry automatically."""
        return await control("fan", level, confirm)

    @server.tool(annotations=write_hint)
    async def set_light_level(level: Level, confirm: StrictBool) -> Result:
        """Set the cooktop light to a discrete level. Zero turns the light off. Read capabilities first and require explicit user confirmation of the level. Report cloud readback and never automatically repeat an uncertain command."""
        return await control("light", level, confirm)

    @server.tool(annotations=write_hint)
    async def set_delay_off(minutes: Minutes, confirm: StrictBool) -> Result:
        """Set delay-off to a whole number of minutes from zero through ten. Zero cancels the timer. Require explicit user confirmation. Readback checks the remaining timer. Never automatically repeat an uncertain command."""
        return await control("delay", minutes * 60, confirm)

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description="Zephyr Connect local stdio MCP server")
    runtime_argument(parser)
    args = parser.parse_args()
    make_server(args.runtime_dir.expanduser().absolute()).run(transport="stdio")


if __name__ == "__main__":
    main()
