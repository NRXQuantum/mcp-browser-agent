"""Real MCP clients talking to a real server subprocess (stdio and streamable-HTTP)."""
import asyncio
import os
import subprocess
import sys

import httpx
import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamablehttp_client

from conftest import free_port


def args(home, port, mcp_port, *extra):
    return ["-m", "mcp_browser_agent", "serve", "--home", home, "--port", str(port), "--mcp-port", str(mcp_port),
            "--allow-localhost", "--ephemeral", *extra]


def env(**kw):
    e = {**os.environ, "MBA_TOKEN": "proto-token-123456"}
    e.update(kw)
    return e


async def test_stdio_roundtrip(home, site):
    params = StdioServerParameters(command=sys.executable, args=args(home, free_port(), free_port(), "--trusted",
                                   "--trusted-scope", "127.0.0.1", "--enable-tools", "cookies"), env=env())
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = {t.name: t for t in (await s.list_tools()).tools}
            assert {"navigate", "snapshot", "click", "type_text", "search", "reload"} <= set(tools)
            # All built-in tools are on by default; risky-sounding names are kept plain.
            assert "list_cookies" in tools and "run_page_script" in tools and "download_url" in tools
            assert "[risk:" not in tools["navigate"].description and "url" in tools["navigate"].inputSchema["properties"]
            assert "mcp_ctx_" not in tools["click"].inputSchema["properties"]
            res = await s.call_tool("navigate", {"url": site})
            assert not res.isError, res
            res = await s.call_tool("snapshot", {})
            txt = res.content[0].text
            assert "Hello Fixture" in txt and "UNTRUSTED_WEB_CONTENT" in txt
            shot = await s.call_tool("screenshot", {})
            assert shot.content[0].type == "image"
            bad = await s.call_tool("navigate", {"url": "file:///etc/passwd"})
            assert bad.isError and "scheme" in bad.content[0].text
            script = await s.call_tool("run_page_script", {"expression": "1+1"})
            assert not script.isError and "2" in script.content[0].text


async def test_http_transport_requires_bearer(home, site):
    p, mp = free_port(), free_port()
    proc = subprocess.Popen([sys.executable, *args(home, p, mp, "--transport", "streamable-http", "--trusted", "--trusted-scope", "127.0.0.1")],
                            env=env(), stderr=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        url = f"http://127.0.0.1:{mp}/mcp"
        for _ in range(100):
            try:
                async with httpx.AsyncClient() as c:
                    if (await c.post(url, json={})).status_code == 401:
                        break
            except httpx.TransportError:
                await asyncio.sleep(0.3)
        async with httpx.AsyncClient() as c:
            assert (await c.post(url, json={})).status_code == 401
            assert (await c.post(url, json={}, headers={"Authorization": "Bearer wrong"})).status_code == 401
            assert (await c.post(url, json={}, headers={"Authorization": "Bearer proto-token-123456", "Origin": "https://evil.test"})).status_code == 401
        async with streamablehttp_client(url, headers={"Authorization": "Bearer proto-token-123456"}) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                assert "navigate" in {t.name for t in (await s.list_tools()).tools}
                res = await s.call_tool("navigate", {"url": site})
                assert not res.isError
        # live view is up on its own port and requires auth
        async with httpx.AsyncClient() as c:
            assert (await c.get(f"http://127.0.0.1:{p}/api/state")).status_code == 401
    finally:
        proc.terminate()
        proc.wait(10)


def test_refuses_plain_http_remote_without_flag_uses_tls(home):
    from mcp_browser_agent.config import Settings
    s = Settings(home=home, host="0.0.0.0")
    assert s.tls_enabled and not s.is_loopback_bind
    assert not Settings(home=home).tls_enabled


async def test_non_loopback_bind_generates_self_signed_tls(home):
    from mcp_browser_agent.tls import ensure_self_signed
    cert, key = ensure_self_signed(home, "192.0.2.10")
    if os.name != "nt":  # Windows only tracks the read-only bit
        assert oct(os.stat(key).st_mode)[-3:] == "600"
    assert b"BEGIN CERTIFICATE" in open(cert, "rb").read()
