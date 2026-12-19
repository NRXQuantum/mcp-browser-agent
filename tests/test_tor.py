"""Tor mode: `--tor` uses a loopback SOCKS5 proxy, fails closed, and skips local DNS in the guard."""
from __future__ import annotations

import asyncio
import select
import socket
import socketserver
import threading
import time
from urllib.parse import urlsplit

import pytest

from conftest import call, free_port, make_runtime
from mcp_browser_agent.browser import (
    chromium_base_args,
    probe_tor_socks,
    probe_tor_vpn,
    tor_chromium_args,
)
from mcp_browser_agent.config import Settings, load_settings
from mcp_browser_agent.runtime import ToolError
from mcp_browser_agent.urlguard import Blocked, UrlGuard


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("socks client closed")
        buf += chunk
    return buf


class SocksHandler(socketserver.BaseRequestHandler):
    def handle(self):
        sock = self.request
        try:
            ver, nmethods = _recv_exact(sock, 2)
            if ver != 5:
                return
            _recv_exact(sock, nmethods)
            sock.sendall(b"\x05\x00")
            ver, cmd, _rsv, atyp = _recv_exact(sock, 4)
            if ver != 5 or cmd != 1:
                sock.sendall(b"\x05\x07\x00\x01\x00\x00\x00\x00\x00\x00")
                return
            if atyp == 1:
                host = socket.inet_ntoa(_recv_exact(sock, 4))
            elif atyp == 3:
                n = _recv_exact(sock, 1)[0]
                host = _recv_exact(sock, n).decode("ascii", "replace")
            elif atyp == 4:
                host = socket.inet_ntop(socket.AF_INET6, _recv_exact(sock, 16))
            else:
                return
            port = int.from_bytes(_recv_exact(sock, 2), "big")
            self.server.targets.append((atyp, host, port))
            upstream = socket.create_connection(("127.0.0.1", self.server.upstream_port), timeout=5)
            try:
                sock.sendall(b"\x05\x00\x00\x01\x7f\x00\x00\x01" + port.to_bytes(2, "big"))
                while True:
                    ready, _, _ = select.select([sock, upstream], [], [], 10)
                    if not ready:
                        return
                    for src in ready:
                        data = src.recv(65536)
                        if not data:
                            return
                        (upstream if src is sock else sock).sendall(data)
            finally:
                upstream.close()
        except (OSError, EOFError):
            return


class SocksServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, upstream_port: int):
        self.upstream_port = upstream_port
        self.targets: list[tuple[int, str, int]] = []
        super().__init__(("127.0.0.1", 0), SocksHandler)


@pytest.fixture
def socks_proxy(site):
    srv = SocksServer(int(urlsplit(site).port))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


async def test_tor_fails_closed_when_socks_port_is_unreachable(home):
    port = free_port()
    t0 = time.monotonic()
    with pytest.raises(RuntimeError, match="Tor is required"):
        await probe_tor_socks(port)
    assert time.monotonic() - t0 < 2
    # The browser manager refuses before launching Chromium (no direct fallback).
    with pytest.raises(RuntimeError, match="Tor is required"):
        await make_runtime(home, tor=True, tor_port=port)


async def test_probe_tor_socks_rejects_a_non_socks_listener():
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    try:
        with pytest.raises(RuntimeError, match="Tor is required"):
            await probe_tor_socks(srv.getsockname()[1], timeout=1)
    finally:
        srv.close()


async def test_tor_routes_loopback_and_hostnames_through_socks5(home, site, socks_proxy):
    proxy_port = socks_proxy.server_address[1]
    site_port = int(urlsplit(site).port)
    rt, bm = await make_runtime(home, tor=True, tor_port=proxy_port, mode="trusted",
                                trusted_scope=["127.0.0.1", "tor-test.invalid"])
    try:
        out = await call(rt, "navigate", url=site + "/")
        assert "Hello Fixture" in out
        # Loopback was not bypassed: Chromium asked the proxy for 127.0.0.1:<site port>.
        assert any(host == "127.0.0.1" and port == site_port for _atyp, host, port in socks_proxy.targets)
        status = await call(rt, "get_status")
        assert status["tor"] is True
        assert status["tor_proxy"] == f"socks5://127.0.0.1:{proxy_port}"
        # The hostname is resolved by the SOCKS5 proxy (remote DNS), not by a local lookup.
        out2 = await call(rt, "navigate", url=f"http://tor-test.invalid:{site_port}/")
        assert "Hello Fixture" in out2
        assert any(atyp == 3 and host == "tor-test.invalid" for atyp, host, _port in socks_proxy.targets)
    finally:
        await bm.stop()


async def test_url_guard_tor_mode_does_not_resolve_dns_locally(monkeypatch):
    async def fail(*a, **kw):
        raise AssertionError("local DNS lookup attempted in Tor mode")
    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop.__class__, "getaddrinfo", fail)
    g = UrlGuard(allow_localhost=True, resolve_dns=False)
    assert await g.check("https://tor-test.invalid/") == "tor-test.invalid"
    with pytest.raises(Blocked):
        await g.check("http://192.168.1.1/")
    with pytest.raises(Blocked):
        await g.check("http://printer.local/")
    with pytest.raises(Blocked):
        await g.check("http://metadata.google.internal/")


def test_tor_cli_config_and_conflicts(tmp_path, monkeypatch):
    from mcp_browser_agent.cli import build_parser, settings_from
    for var in ("MBA_TOR", "MBA_TOR_PORT", "MBA_CONFIG"):
        monkeypatch.delenv(var, raising=False)
    base = ["serve", "--home", str(tmp_path)]
    s = settings_from(build_parser().parse_args(base + ["--tor"]))
    assert s.tor and s.tor_port == 9050 and s.tor_socks == "socks5://127.0.0.1:9050"
    s2 = settings_from(build_parser().parse_args(base + ["--tor-port", "9150"]))
    assert s2.tor and s2.tor_port == 9150
    assert Settings(home=str(tmp_path)).tor is False
    assert Settings(home=str(tmp_path), tor=True, tor_port=9150).tor_socks == "socks5://127.0.0.1:9150"
    with pytest.raises(ValueError, match="proxy"):
        Settings(home=str(tmp_path), tor=True, proxy="http://127.0.0.1:8080")
    with pytest.raises(ValueError, match="tor_port"):
        Settings(home=str(tmp_path), tor=True, tor_port=70000)


def test_tor_chromium_flags_disable_udp_quic_and_prefetch():
    args = tor_chromium_args()
    assert "--disable-quic" in args
    assert "--dns-prefetch-disable" in args
    assert any("disable_non_proxied_udp" in a for a in args)


def test_tor_modes_disable_https_first_upgrades(tmp_path):
    """Chromium 158 upgrades http://*.onion to HTTPS and reports ERR_BLOCKED_BY_CLIENT."""
    def features(**kw):
        args = chromium_base_args(Settings(home=str(tmp_path), **kw))
        return next(a for a in args if a.startswith("--disable-features="))

    assert "HttpsFirstBalancedMode" in features(tor=True).split(",")
    assert "HttpsFirstBalancedMode" in features(tor_vpn=True).split(",")
    # Ordinary mode keeps Chromium's default feature set untouched.
    assert "HttpsFirstBalancedMode" not in features().split(",")


def test_tor_vpn_cli_config_and_validation(tmp_path, monkeypatch):
    from mcp_browser_agent.cli import build_parser, settings_from
    for var in ("MBA_TOR", "MBA_TOR_VPN", "MBA_TOR_PORT", "MBA_CONFIG"):
        monkeypatch.delenv(var, raising=False)
    base = ["serve", "--home", str(tmp_path)]
    s = settings_from(build_parser().parse_args(base + ["--tor-vpn"]))
    assert s.tor_vpn is True and s.tor is False and s.tor_active is True
    assert Settings(home=str(tmp_path)).tor_active is False
    with pytest.raises(ValueError, match="tor_vpn"):
        Settings(home=str(tmp_path), tor=True, tor_vpn=True)
    with pytest.raises(ValueError, match="proxy"):
        Settings(home=str(tmp_path), tor_vpn=True, proxy="http://127.0.0.1:8080")
    cfg = tmp_path / "torvpn.yaml"
    cfg.write_text("tor_vpn: true\n", encoding="utf-8")
    assert load_settings(config_file=str(cfg)).tor_active is True
    monkeypatch.setenv("MBA_TOR_VPN", "1")
    assert load_settings().tor_vpn is True


async def test_probe_tor_vpn_requires_onion_resolution(monkeypatch):
    loop = asyncio.get_running_loop()

    async def resolves(*a, **kw):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80))]

    monkeypatch.setattr(loop, "getaddrinfo", resolves)
    assert await probe_tor_vpn() == (True, "127.0.0.1")

    async def fails(*a, **kw):
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")

    monkeypatch.setattr(loop, "getaddrinfo", fails)
    ok, detail = await probe_tor_vpn()
    assert ok is False and "did not resolve" in detail

    async def empty(*a, **kw):
        return []

    monkeypatch.setattr(loop, "getaddrinfo", empty)
    ok, detail = await probe_tor_vpn()
    assert ok is False and "no address" in detail

    async def slow(*a, **kw):
        await asyncio.sleep(1)

    monkeypatch.setattr(loop, "getaddrinfo", slow)
    ok, detail = await probe_tor_vpn(timeout=0.05)
    assert ok is False and "TimeoutError" in detail


async def test_tor_vpn_startup_fails_closed_without_a_vpn(home, monkeypatch):
    async def down():
        return False, "duckduckgo.onion did not resolve (gaierror)"

    monkeypatch.setattr("mcp_browser_agent.browser.probe_tor_vpn", down)
    with pytest.raises(RuntimeError, match="Tor VPN"):
        await make_runtime(home, tor_vpn=True)


async def test_tor_vpn_refuses_navigation_when_vpn_drops(home, site, monkeypatch):
    state = {"ok": True}

    async def probe():
        return (True, "127.0.0.1") if state["ok"] else (False, "onion lookup failed")

    monkeypatch.setattr("mcp_browser_agent.browser.probe_tor_vpn", probe)
    rt, bm = await make_runtime(home, tor_vpn=True, mode="trusted",
                                trusted_scope=["127.0.0.1", "tor-vpn.invalid"])
    try:
        status = await call(rt, "get_status")
        assert status["tor"] is True and status["tor_vpn"] is True and status["tor_vpn_ok"] is True
        assert status["tor_proxy"] is None
        out = await call(rt, "navigate", url=site + "/")
        assert "Hello Fixture" in out
        assert rt.guard.resolve_dns is False          # hostnames are not looked up locally
        state["ok"] = False
        with pytest.raises(ToolError, match="Tor VPN"):
            await call(rt, "navigate", url=site + "/page2")
        status = await call(rt, "get_status")
        assert status["tor_vpn_ok"] is False
    finally:
        await bm.stop()
