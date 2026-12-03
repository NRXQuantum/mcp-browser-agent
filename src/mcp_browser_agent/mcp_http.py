"""Streamable-HTTP MCP transport behind bearer-token auth, bound to loopback only."""
from __future__ import annotations

import uvicorn


class BearerGuard:
    def __init__(self, app, auth, port: int):
        self.app, self.auth = app, auth
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            h = {k.decode().lower(): v.decode("latin1") for k, v in scope["headers"]}
            ok = self.auth.check_bearer(h.get("authorization")) and h.get("host", "").lower() in self.hosts and "origin" not in h
            if not ok:
                await send({"type": "http.response.start", "status": 401, "headers": [(b"content-length", b"0")]})
                await send({"type": "http.response.body", "body": b""})
                return
        elif scope["type"] != "lifespan":
            return
        await self.app(scope, receive, send)


async def run_http(bridge, auth, settings) -> None:
    app = bridge.mcp.streamable_http_app()
    guarded = BearerGuard(app, auth, settings.mcp_port)
    cfg = uvicorn.Config(guarded, host="127.0.0.1", port=settings.mcp_port, log_level="warning", server_header=False)
    await uvicorn.Server(cfg).serve()
