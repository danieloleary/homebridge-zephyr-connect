"""An explicitly launched, read-only loopback status panel and offline demo."""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path

from aiohttp import web

from .models import Capabilities, HoodState, Result, Snapshot
from .protocol import request as local_request
from .runtime import Refused

ASSETS = Path(__file__).parent / "web"


def demo_result() -> Result:
    return Result(
        ok=True,
        outcome="status",
        available=True,
        snapshot=Snapshot(
            model="Demo hood",
            observed_at=datetime.now(UTC),
            cloud_online=True,
            mqtt_connected=True,
            capabilities=Capabilities(
                max_fan_speed=6,
                max_light_level=3,
                max_grease_filter_hours=60,
                max_charcoal_filter_hours=200,
            ),
            state=HoodState(
                power_on=True,
                fan_speed=2,
                light_level=1,
                delay_remaining_s=240,
                delay_set_s=300,
                grease_used_min=642,
                grease_life_pct=82.2,
                charcoal_used_min=1200,
                charcoal_life_pct=90,
                recirculating=True,
            ),
        ),
    )


def create_app(runtime: Path, *, port: int, demo: bool = False) -> web.Application:
    @web.middleware
    async def local_only(
        request: web.Request,
        handler: Callable[[web.Request], Awaitable[web.StreamResponse]],
    ) -> web.StreamResponse:
        if request.host != f"127.0.0.1:{port}":
            raise web.HTTPForbidden()
        if request.method != "GET":
            raise web.HTTPMethodNotAllowed(request.method, ["GET"])
        response = await handler(request)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
                "Cross-Origin-Resource-Policy": "same-origin",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": (
                    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; "
                    "connect-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
                ),
            }
        )
        return response

    async def status(_request: web.Request) -> web.Response:
        result = demo_result() if demo else await local_request(runtime, "status")
        return web.json_response({"demo": demo, "result": result.model_dump(mode="json")})

    def asset(filename: str) -> Callable[[web.Request], Awaitable[web.FileResponse]]:
        async def handler(_request: web.Request) -> web.FileResponse:
            return web.FileResponse(ASSETS / filename)

        return handler

    app = web.Application(middlewares=[local_only])
    app.router.add_get("/", asset("index.html"), allow_head=False)
    app.router.add_get("/style.css", asset("style.css"), allow_head=False)
    app.router.add_get("/panel.js", asset("panel.js"), allow_head=False)
    app.router.add_get("/icon.png", asset("icon.png"), allow_head=False)
    app.router.add_get("/api/status", status, allow_head=False)
    return app


def run_dashboard(runtime: Path, *, port: int, demo: bool) -> None:
    if not 1024 <= port <= 65535:
        raise Refused("Use a local dashboard port from 1024 to 65535.")
    print(f"Read-only panel at http://127.0.0.1:{port}/", flush=True)
    web.run_app(
        create_app(runtime, port=port, demo=demo),
        host="127.0.0.1",
        port=port,
        access_log=None,
        print=None,
    )
