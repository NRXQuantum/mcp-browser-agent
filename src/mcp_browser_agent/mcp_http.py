"""Streamable-HTTP MCP transport, bound to loopback only (two ports by default).

Default: bearer-token auth. With the `external-access` add-on installed the bearer token is NOT required (so MCP clients
that cannot send headers - Claude/Gemini connectors - work from a bare URL). Protections that stay on in both modes:
  * Host allow-list (`localhost:<port>`, `127.0.0.1:<port>`, `[::1]:<port>` + --allowed-host): DNS-rebinding defence.
    cloudflared must therefore forward `--http-host-header localhost:<port>` (see tunnel.py).
  * Requests carrying an `Origin` header are rejected: browsers always send it, so no web page (including one inside the
    sandboxed browser) can drive the endpoint cross-site. MCP clients are not browsers and do not send it.
  * A global request rate limit when open (behind a tunnel every request arrives from 127.0.0.1, so per-IP is useless).
  * SAFE mode approvals, kill switch, audit log and URL guards are independent of how the client connected.

Shared-port mode (`port == mcp_port`, `transport: streamable-http`): the live-view server serves both `/` and `/mcp`
from ONE uvicorn listener (no second bind). `shared_endpoint()` returns the guarded ASGI endpoint plus the MCP session
manager lifespan for `web.server.create_app`. In that mode the endpoint also rejects non-loopback clients directly, so
binding the live view to 0.0.0.0 does not expose MCP on the LAN (a tunnel still works: cloudflared connects from
127.0.0.1). A reverse proxy (Render/Fly/nginx) connects from its own address and forwards its public Host header, so
`allow_remote_mcp` lifts those two checks for an explicit opt-in; the bearer token and Origin rejection still apply.
See `mixed_shared_access_error()` for the token-free + live-tunnel guard.
"""
from __future__ import annotations

import uvicorn

from .config import mixed_shared_access_error, shared_port
from .web.server import RateLimiter

_LOOPBACK = {"127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"}


class BearerGuard:
    def __init__(self, app, auth, port: int, open_access=lambda: False, extra_hosts=(), per_min: int = 600,
                 loopback_only: bool = False, trust_proxy_host: bool = False, host_allowed=None):
        self.app, self.auth, self.open_access = app, auth, open_access
        self.host_allowed = host_allowed
        self.hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"} | {h.lower() for h in extra_hosts}
        self.limiter = RateLimiter(per_min)
        self.loopback_only = loopback_only
        self.trust_proxy_host = trust_proxy_host

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            h = {k.decode().lower(): v.decode("latin1") for k, v in scope["headers"]}
            opened = bool(self.open_access())
            ip = (scope.get("client") or ("?", 0))[0]
            # trust_proxy_host (allow_remote_mcp): a reverse proxy forwards its public Host. The Host allow-list
            # cannot know that name in advance, so accept it; Origin rejection still stops browser/DNS-rebinding
            # requests and the bearer token is still required unless external-access opened the endpoint.
            host = h.get("host", "").lower()
            host_ok = (self.trust_proxy_host or host in self.hosts
                       or bool(self.host_allowed and self.host_allowed(host)))
            ok = host_ok and "origin" not in h
            if ok and self.loopback_only:
                # Shared port: the live view may bind 0.0.0.0, but MCP stays local (tunnels arrive from 127.0.0.1).
                ok = ip in _LOOPBACK
            if ok:
                ok = self.limiter.allow("mcp") if opened else self.auth.check_bearer(h.get("authorization"))
            if not ok:
                await send({"type": "http.response.start", "status": 401, "headers": [(b"content-length", b"0")]})
                await send({"type": "http.response.body", "body": b""})
                return
        elif scope["type"] != "lifespan":
            return
        await self.app(scope, receive, send)


def shared_endpoint(bridge, auth, settings, rt=None, loopback_only: bool = False):
    """(guarded ASGI endpoint for /mcp, lifespan context-manager factory) for the shared listener."""
    mcp_app = bridge.mcp.streamable_http_app()
    endpoint = next((r.endpoint for r in mcp_app.routes if getattr(r, "path", None) == "/mcp"), None)
    if endpoint is None:                       # custom streamable_http_path: single transport route is first
        endpoint = mcp_app.routes[0].endpoint
    open_access = (lambda: rt.addons.installed("external-access")) if rt is not None else (lambda: False)
    guarded = BearerGuard(endpoint, auth, settings.mcp_port, open_access, settings.allowed_hosts,
                          settings.rate_limit_per_min, loopback_only=loopback_only,
                          trust_proxy_host=settings.allow_remote_mcp,
                          host_allowed=(rt.tunnel.host_allowed if rt is not None else None))
    return guarded, bridge.mcp.session_manager.run


async def run_http(bridge, auth, settings, rt=None) -> None:
    app = bridge.mcp.streamable_http_app()
    open_access = (lambda: rt.addons.installed("external-access")) if rt is not None else (lambda: False)
    guarded = BearerGuard(app, auth, settings.mcp_port, open_access, settings.allowed_hosts,
                          settings.rate_limit_per_min, trust_proxy_host=settings.allow_remote_mcp,
                          host_allowed=(rt.tunnel.host_allowed if rt is not None else None))
    cfg = uvicorn.Config(guarded, host="127.0.0.1", port=settings.mcp_port, log_level="warning", server_header=False)
    await uvicorn.Server(cfg).serve()
