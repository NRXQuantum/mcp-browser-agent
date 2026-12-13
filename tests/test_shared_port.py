"""Single shared listener: live view `/` and streamable-HTTP MCP `/mcp` on the same port.

The default two-port layout is covered by test_mcp_protocol/test_web; these tests pin the opt-in
`port == mcp_port` mode and its safety interlock.
"""
import asyncio
import subprocess
import sys

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from conftest import free_port
from mcp_browser_agent.config import Settings
from mcp_browser_agent.mcp_http import BearerGuard, mixed_shared_access_error, shared_port
from mcp_browser_agent.runtime import Runtime
from mcp_browser_agent.web.server import Auth

TOKEN = "proto-token-123456"


def _args(home, port, *extra):
    return ["-m", "mcp_browser_agent", "serve", "--home", home, "--port", str(port), "--mcp-port", str(port),
            "--transport", "streamable-http", "--allow-localhost", "--trusted", "--trusted-scope", "127.0.0.1",
            "--ephemeral", *extra]


def _env():
    import os
    return {**os.environ, "MBA_TOKEN": TOKEN}


def test_shared_port_detection_and_open_access_interlock(tmp_path):
    s = Settings(home=str(tmp_path), port=8766, mcp_port=8766, transport="streamable-http")
    assert shared_port(s)
    assert mixed_shared_access_error(s, external_access=False) is None
    assert mixed_shared_access_error(s, external_access=True) is None          # no live tunnel -> allowed

    s.tunnel_live = True
    msg = mixed_shared_access_error(s, external_access=True)
    assert msg and "--allow-open-shared-mcp" in msg and "two different ports" in msg
    s.allow_open_shared_mcp = True
    assert mixed_shared_access_error(s, external_access=True) is None

    # Reverse-proxy opt-in exposes /mcp to non-loopback peers; token-free MCP is refused for the same reason.
    s.allow_open_shared_mcp = False
    s.tunnel_live = False
    s.allow_remote_mcp = True
    msg = mixed_shared_access_error(s, external_access=True)
    assert msg and "--allow-open-shared-mcp" in msg and "token-free" in msg
    s.allow_open_shared_mcp = True
    assert mixed_shared_access_error(s, external_access=True) is None
    s.allow_open_shared_mcp = False
    s.allow_remote_mcp = False

    s.port, s.mcp_port = 8765, 8766
    assert not shared_port(s)
    assert mixed_shared_access_error(s, external_access=True) is None

    s.transport = "stdio"
    s.port = s.mcp_port = 8766
    assert not shared_port(s)


async def _ok_app(scope, receive, send):
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


def _scope(*, ip="10.0.0.5", host="app.onrender.com", origin=None, auth=f"Bearer {TOKEN}"):
    headers = [(b"host", host.encode())]
    if origin:
        headers.append((b"origin", origin.encode()))
    if auth is not None:
        headers.append((b"authorization", auth.encode()))
    return {"type": "http", "method": "POST", "path": "/mcp", "headers": headers, "client": (ip, 1234)}


async def _status(guard, scope):
    got = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            got.append(msg["status"])

    await guard(scope, receive, send)
    return got[0]


async def test_remote_mcp_guard_for_reverse_proxy():
    auth = Auth(TOKEN, None)
    # Default: a shared listener bound to 0.0.0.0 still refuses non-loopback peers (LAN/tunnel safety).
    assert await _status(BearerGuard(_ok_app, auth, 8766, loopback_only=True), _scope()) == 401
    assert await _status(BearerGuard(_ok_app, auth, 8766, loopback_only=True),
                         _scope(ip="127.0.0.1")) == 401          # unknown forwarded Host still rejected
    assert await _status(BearerGuard(_ok_app, auth, 8766, loopback_only=True),
                         _scope(ip="127.0.0.1", host="localhost:8766")) == 200
    # Reverse-proxy opt-in: proxy peer + forwarded Host allowed; bearer token and Origin rejection stay on.
    guard = BearerGuard(_ok_app, auth, 8766, loopback_only=False, trust_proxy_host=True)
    assert await _status(guard, _scope()) == 200
    assert await _status(guard, _scope(auth=None)) == 401
    assert await _status(guard, _scope(auth="Bearer wrong")) == 401
    assert await _status(guard, _scope(origin="https://evil.test")) == 401


async def test_live_tunnel_refuses_open_shared_port(tmp_path):
    s = Settings(home=str(tmp_path), port=8766, mcp_port=8766, transport="streamable-http",
                 addons=["external-access", "cloudflare-tunnel"])
    rt = Runtime(s)
    with pytest.raises(ValueError, match="token-free"):
        await rt.tunnel.start(target="live")
    s.allow_open_shared_mcp = True
    # the explicit opt-in gets past the interlock (the fake/missing cloudflared then fails later, which is fine)
    assert mixed_shared_access_error(s, True, True) is None


def test_shared_tunnel_origins_include_mcp_tunnel_on_shared_port(tmp_path):
    s = Settings(home=str(tmp_path), port=8766, mcp_port=8766, transport="streamable-http")
    rt = Runtime(s)
    assert rt.tunnel.live_origins() == set()
    rt.tunnel.get("mcp").url = "https://m-shared.trycloudflare.com"
    rt.tunnel.get("live").url = "https://l-shared.trycloudflare.com"
    assert rt.tunnel.live_origins() == {
        "https://m-shared.trycloudflare.com", "http://m-shared.trycloudflare.com",
        "https://l-shared.trycloudflare.com", "http://l-shared.trycloudflare.com"}
    rt.settings.mcp_port = 8767                        # separate ports: the MCP tunnel is not a live-view origin
    assert rt.tunnel.live_origins() == {
        "https://l-shared.trycloudflare.com", "http://l-shared.trycloudflare.com"}


async def test_external_access_refused_while_shared_live_tunnel_runs(tmp_path):
    s = Settings(home=str(tmp_path), port=8766, mcp_port=8766, transport="streamable-http",
                 addons=["cloudflare-tunnel"])
    rt = Runtime(s)
    rt.tunnel.get("live").url = "https://fake-live.trycloudflare.com"
    with pytest.raises(ValueError, match="token-free"):
        rt.addons.install("external-access")
    assert not rt.addons.installed("external-access")
    rt.settings.allow_open_shared_mcp = True
    rt.addons.install("external-access")
    assert rt.addons.installed("external-access")


async def test_one_port_serves_live_view_and_mcp(home, site):
    """One uvicorn listener: `/healthz` + authenticated live view + real MCP client on `/mcp`."""
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen([sys.executable, *_args(home, port)], env=_env(),
                            stderr=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        for _ in range(150):
            try:
                async with httpx.AsyncClient() as c:
                    if (await c.get(base + "/healthz")).status_code == 200:
                        break
            except httpx.TransportError:
                await asyncio.sleep(0.3)
        async with httpx.AsyncClient() as c:
            assert (await c.get(base + "/healthz")).json() == {"ok": True}
            assert (await c.get(base + "/api/state")).status_code == 401             # live-view auth still applies
            assert (await c.post(base + "/mcp", json={})).status_code == 401          # MCP bearer required
            assert (await c.post(base + "/mcp", json={}, headers={"Authorization": "Bearer wrong"})).status_code == 401
            assert (await c.post(base + "/mcp", json={}, headers={"Authorization": f"Bearer {TOKEN}",
                                                                  "Origin": "https://evil.test"})).status_code == 401
            assert (await c.post(base + "/mcp", json={}, headers={"Authorization": f"Bearer {TOKEN}",
                                                                  "Host": "evil.test"})).status_code == 401
        async with streamablehttp_client(f"{base}/mcp", headers={"Authorization": f"Bearer {TOKEN}"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                assert "navigate" in {t.name for t in (await s.list_tools()).tools}
                res = await s.call_tool("navigate", {"url": site})
                assert not res.isError, res
    finally:
        proc.terminate()
        proc.wait(10)


async def test_shared_port_accepts_reverse_proxy_host_with_flag(home):
    """`allow_remote_mcp`: the proxy's forwarded Host passes FastMCP's rebinding check and our BearerGuard.

    A proxy connects from a non-loopback address with its public Host; both layers reject that by default
    (421 "Invalid Host header" from the MCP SDK, 401 from BearerGuard). The opt-in lifts exactly those two,
    while the bearer token and the browser-Origin rejection stay enforced.
    """
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    init = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "proxy-test", "version": "0"}}}
    accept = "application/json, text/event-stream"
    proc = subprocess.Popen([sys.executable, *_args(home, port, "--allow-remote-mcp")], env=_env(),
                            stderr=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        for _ in range(150):
            try:
                async with httpx.AsyncClient() as c:
                    if (await c.get(base + "/healthz")).status_code == 200:
                        break
            except httpx.TransportError:
                await asyncio.sleep(0.3)
        async with httpx.AsyncClient() as c:
            good = {"Host": "app.example.com", "Authorization": f"Bearer {TOKEN}", "Accept": accept}
            r = await c.post(base + "/mcp", json=init, headers=good)
            assert r.status_code == 200, r.text
            # authentication is not relaxed: no token / wrong token are still refused
            r = await c.post(base + "/mcp", json=init, headers={"Host": "app.example.com", "Accept": accept})
            assert r.status_code == 401
            r = await c.post(base + "/mcp", json=init, headers={**good, "Authorization": "Bearer wrong"})
            assert r.status_code == 401
            # a browser page (Origin) is still refused, so DNS rebinding / drive-by stays out
            r = await c.post(base + "/mcp", json=init, headers={**good, "Origin": "https://evil.test"})
            assert r.status_code == 401
    finally:
        proc.terminate()
        proc.wait(10)
