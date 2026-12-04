"""Streamable-HTTP MCP transport, bound to loopback only.

Default: bearer-token auth. With the `external-access` add-on installed the bearer token is NOT required (so MCP clients
that cannot send headers - Claude/Gemini connectors - work from a bare URL). Protections that stay on in both modes:
  * Host allow-list (`localhost:<port>`, `127.0.0.1:<port>`, `[::1]:<port>` + --allowed-host): DNS-rebinding defence.
    cloudflared must therefore forward `--http-host-header localhost:<port>` (see tunnel.py).
  * Requests carrying an `Origin` header are rejected: browsers always send it, so no web page (including one inside the
    sandboxed browser) can drive the endpoint cross-site. MCP clients are not browsers and do not send it.
  * A global request rate limit when open (behind a tunnel every request arrives from 127.0.0.1, so per-IP is useless).
  * SAFE mode approvals, kill switch, audit log and URL guards are independent of how the client connected.
"""
from __future__ import annotations

import uvicorn

from .web.server import RateLimiter


class BearerGuard:
    def __init__(self, app, auth, port: int, open_access=lambda: False, extra_hosts=(), per_min: int = 600):
        self.app, self.auth, self.open_access = app, auth, open_access
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"} | {h.lower() for h in extra_hosts}
        self.limiter = RateLimiter(per_min)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            h = {k.decode().lower(): v.decode("latin1") for k, v in scope["headers"]}
            opened = bool(self.open_access())
            ok = h.get("host", "").lower() in self.hosts and "origin" not in h
            if ok:
                ok = self.limiter.allow("mcp") if opened else self.auth.check_bearer(h.get("authorization"))
            if not ok:
                await send({"type": "http.response.start", "status": 401, "headers": [(b"content-length", b"0")]})
                await send({"type": "http.response.body", "body": b""})
                return
        elif scope["type"] != "lifespan":
            return
        await self.app(scope, receive, send)


async def run_http(bridge, auth, settings, rt=None) -> None:
    app = bridge.mcp.streamable_http_app()
    open_access = (lambda: rt.addons.installed("external-access")) if rt is not None else (lambda: False)
    guarded = BearerGuard(app, auth, settings.mcp_port, open_access, settings.allowed_hosts, settings.rate_limit_per_min)
    cfg = uvicorn.Config(guarded, host="127.0.0.1", port=settings.mcp_port, log_level="warning", server_header=False)
    await uvicorn.Server(cfg).serve()
