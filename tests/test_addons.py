"""Add-ons (token-free external access, full-control, cloudflare tunnel) and the tunnel command builder."""
import asyncio
import os
import stat
import subprocess
import sys
import textwrap

import httpx
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from conftest import free_port, make_runtime
from mcp_browser_agent import tunnel as tun
from mcp_browser_agent.addons import KNOWN
from mcp_browser_agent.config import Settings, load_or_create_token
from test_web import TOKEN, live  # noqa: F401


def test_tunnel_command_follows_port_and_host_header():
    for port in (8766, 9000, 1, 65535):
        assert tun.tunnel_command("cloudflared", port) == [
            "cloudflared", "tunnel", "--url", f"http://127.0.0.1:{port}", "--http-host-header", f"localhost:{port}", "--no-autoupdate"]


def test_asset_name_matrix():
    assert tun.asset_name("Linux", "x86_64") == ("cloudflared-linux-amd64", False)
    assert tun.asset_name("Linux", "aarch64") == ("cloudflared-linux-arm64", False)     # Termux / Raspberry Pi 64
    assert tun.asset_name("Linux", "armv7l") == ("cloudflared-linux-arm", False)
    assert tun.asset_name("Darwin", "arm64") == ("cloudflared-darwin-arm64.tgz", True)
    assert tun.asset_name("Darwin", "x86_64") == ("cloudflared-darwin-amd64.tgz", True)
    assert tun.asset_name("Windows", "AMD64") == ("cloudflared-windows-amd64.exe", False)
    for bad in (("Plan9", "x86_64"), ("Linux", "riscv64")):
        with pytest.raises(RuntimeError):
            tun.asset_name(*bad)


def test_settings_reject_unknown_addon(home):
    with pytest.raises(Exception):
        Settings(home=home, addons=["nope"])


async def test_addon_install_uninstall_and_gating(home):
    rt, bm = await make_runtime(home)
    try:
        assert not rt.addons.installed("full-control")
        with pytest.raises(ValueError, match="add-on"):
            rt.set_mode("trusted", ["*"], who="live_view")
        rt.addons.install("full-control", who="test")
        rt.set_mode("trusted", ["127.0.0.1"], who="live_view")
        assert rt.mode == "trusted"
        rt.addons.uninstall("full-control", who="test")          # dropping the add-on drops back to SAFE at once
        assert rt.mode == "safe"
        with pytest.raises(ValueError):
            rt.addons.install("bogus")
    finally:
        await bm.stop()


async def test_config_declared_addon_counts_and_cannot_be_removed(home):
    rt, bm = await make_runtime(home, addons=["external-access"])
    try:
        assert rt.addons.installed("external-access")
        with pytest.raises(ValueError, match="config"):
            rt.addons.uninstall("external-access")
    finally:
        await bm.stop()


async def test_agent_has_no_tool_to_touch_addons(env):
    rt, _ = env
    assert not [n for n in rt.registry.specs if "addon" in n or "tunnel" in n]


async def test_api_requires_phrase_and_auth(live):
    async with live.client() as c:
        h = {"Origin": live.origin}
        assert (await c.post("/api/addons", json={"action": "install", "name": "external-access"}, headers=h)).status_code == 401
        await live.login(c)
        r = await c.post("/api/addons", json={"action": "install", "name": "external-access"}, headers=h)
        assert r.status_code == 400 and not live.rt.addons.installed("external-access")
        r = await c.post("/api/addons", json={"action": "install", "name": "external-access", "confirm": "nope"}, headers=h)
        assert r.status_code == 400
        r = await c.post("/api/addons", json={"action": "install", "name": "external-access", "confirm": KNOWN["external-access"].phrase}, headers=h)
        assert r.status_code == 200 and live.rt.addons.installed("external-access")
        # the tunnel cannot be started without its own add-on
        r = await c.post("/api/tunnel", json={"action": "start"}, headers=h)
        assert r.status_code == 400 and "add-on" in r.json()["error"]
        st = (await c.get("/api/state")).json()
        assert "external-access" in st["addons"] and {a["name"] for a in st["addon_info"]} == set(KNOWN)


def fake_cloudflared(path):
    """A stand-in for cloudflared: records argv, prints a quick-tunnel URL like the real one, then idles."""
    path.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import sys, time
        open({str(path) + '.argv'!r}, 'w').write(' '.join(sys.argv[1:]))
        print('2025-01-01 INF Requesting new quick Tunnel on trycloudflare.com...', flush=True)
        print('2025-01-01 INF |  https://fake-demo-1234.trycloudflare.com  |', flush=True)
        time.sleep(60)
        """))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.mark.skipif(sys.platform == "win32", reason="fake cloudflared uses a POSIX shebang; argv logic is unit-tested")
async def test_tunnel_manager_uses_current_port_and_parses_url(home, tmp_path, monkeypatch):
    fake = fake_cloudflared(tmp_path / "cloudflared")

    async def reachable(host, **kw):
        return True, "HTTP 404"
    monkeypatch.setattr(tun, "wait_for_public_endpoint", reachable)
    rt, bm = await make_runtime(home, transport="streamable-http", addons=["cloudflare-tunnel"], cloudflared_path=str(fake), mcp_port=18123)
    try:
        await rt.tunnel.start(who="test")
        for _ in range(50):
            if rt.tunnel.url:
                break
            await asyncio.sleep(0.1)
        assert rt.tunnel.url == "https://fake-demo-1234.trycloudflare.com" and rt.tunnel.status == "running"
        assert rt.tunnel.public()["mcp_url"].endswith("/mcp")
        assert (tmp_path / "cloudflared.argv").read_text() == "tunnel --url http://127.0.0.1:18123 --http-host-header localhost:18123 --no-autoupdate"
        await rt.tunnel.stop()
        assert rt.tunnel.status == "stopped" and rt.tunnel.url is None
        rt.settings.mcp_port = 18999                     # change the port -> the very next start follows it
        await rt.tunnel.start(who="test")
        for _ in range(50):
            if rt.tunnel.url:
                break
            await asyncio.sleep(0.1)
        assert "18999" in (tmp_path / "cloudflared.argv").read_text()
        await rt.tunnel.stop()
    finally:
        await bm.stop()


async def test_tunnel_requires_http_transport(home, tmp_path):
    rt, bm = await make_runtime(home, addons=["cloudflare-tunnel"], cloudflared_path=str(fake_cloudflared(tmp_path / "cf")))
    try:
        with pytest.raises(ValueError, match="streamable-http"):
            await rt.tunnel.start()
    finally:
        await bm.stop()


@pytest.mark.skipif(sys.platform == "win32", reason="fake cloudflared uses a POSIX shebang; port/Origin logic is unit-tested")
async def test_live_tunnel_target_uses_live_port_and_registers_origin(home, tmp_path, monkeypatch):
    """The opt-in live-view tunnel targets the live-view port, not the MCP port, and declares its browser Origin."""
    fake = fake_cloudflared(tmp_path / "cloudflared")

    async def reachable(host, **kw):
        return True, "HTTP 404"
    monkeypatch.setattr(tun, "wait_for_public_endpoint", reachable)
    rt, bm = await make_runtime(home, transport="streamable-http", addons=["cloudflare-tunnel"],
                                cloudflared_path=str(fake), mcp_port=18123, port=18765)
    try:
        assert rt.tunnel.public()["live_url"] is None and rt.tunnel.live_origins() == set()
        await rt.tunnel.start(who="test", target="live")
        for _ in range(50):
            if rt.tunnel.get("live").url:
                break
            await asyncio.sleep(0.1)
        text = (tmp_path / "cloudflared.argv").read_text()
        assert "18765" in text and "18123" not in text
        pub = rt.tunnel.public()
        assert pub["live_url"] == "https://fake-demo-1234.trycloudflare.com"
        assert rt.tunnel.live_origins() == {"https://fake-demo-1234.trycloudflare.com",
                                            "http://fake-demo-1234.trycloudflare.com"}
        await rt.tunnel.stop(who="test", target="live")
        assert rt.tunnel.live_origins() == set()
        with pytest.raises(ValueError, match="mcp or live"):
            await rt.tunnel.start(who="test", target="bogus")
    finally:
        await rt.tunnel.stop_all()
        await bm.stop()


async def test_live_tunnel_origin_is_accepted_by_web_guard(live):
    """A browser on the opt-in live-view tunnel must pass Origin checks; unrelated origins stay blocked."""
    async with live.client() as c:
        await live.login(c)
        public = "https://fake-demo-1234.trycloudflare.com"
        live.rt.tunnel.get("live").url = public
        h = {"Origin": public}
        assert (await c.post("/api/addons", json={"action": "install", "name": "full-control",
                                                  "confirm": KNOWN["full-control"].phrase}, headers=h)).status_code == 200
        assert (await c.post("/api/addons", json={"action": "install", "name": "full-control"},
                             headers={"Origin": "https://evil.test"})).status_code == 403
        assert (await c.post("/api/tunnel", json={"action": "start", "target": "bogus"}, headers=h)).status_code == 400


async def test_live_tunnel_refuses_tls_live_view(home):
    rt, bm = await make_runtime(home, addons=["cloudflare-tunnel"], transport="streamable-http",
                                tls_cert="/tmp/x.crt", tls_key="/tmp/x.key")
    try:
        with pytest.raises(ValueError, match="SSH tunnel"):
            await rt.tunnel.start(who="test", target="live")
    finally:
        await bm.stop()


async def test_tunnel_reports_missing_cloudflared(home, monkeypatch):
    rt, bm = await make_runtime(home, addons=["cloudflare-tunnel"], transport="streamable-http")
    try:
        monkeypatch.setattr(tun, "find_binary", lambda *a, **k: None)

        def fail(_home):
            raise RuntimeError("download blocked by network policy")
        monkeypatch.setattr(tun, "install_binary", fail)
        with pytest.raises(ValueError, match="network policy"):
            await rt.tunnel.start(who="test")
        assert rt.tunnel.status == "error" and "network policy" in rt.tunnel.error
    finally:
        await bm.stop()


def test_cli_tunnel_print_command_for_mcp_and_live_ports(tmp_path, capsys):
    from mcp_browser_agent.cli import main
    assert main(["tunnel", "--home", str(tmp_path), "--mcp-port", "19111", "--print-command"]) == 0
    mcp = capsys.readouterr().out
    assert "http://127.0.0.1:19111" in mcp and "localhost:19111" in mcp
    assert main(["tunnel", "--home", str(tmp_path), "--port", "19112", "--live", "--print-command"]) == 0
    live = capsys.readouterr().out
    assert "http://127.0.0.1:19112" in live and "localhost:19112" in live


def test_persist_token_is_stable_and_private(home):
    a, b = load_or_create_token(home), load_or_create_token(home)
    assert a == b and len(a) >= 24
    if os.name == "posix":
        assert oct((os.stat(os.path.join(home, "token"))).st_mode & 0o777) == "0o600"


async def test_token_free_mcp_over_http(home, site):
    """external-access add-on: no Authorization header needed, but Host/Origin protections stay on."""
    p, mp = free_port(), free_port()
    cmd = [sys.executable, "-m", "mcp_browser_agent", "serve", "--home", home, "--port", str(p), "--mcp-port", str(mp),
           "--allow-localhost", "--transport", "streamable-http", "--addon", "external-access", "--ephemeral"]
    proc = subprocess.Popen(cmd, env={**os.environ, "MBA_TOKEN": "proto-token-123456"}, stderr=subprocess.PIPE, stdout=subprocess.DEVNULL)
    try:
        url = f"http://127.0.0.1:{mp}/mcp"
        body = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
        hdr = {"Accept": "application/json, text/event-stream"}
        async with httpx.AsyncClient() as c:
            for _ in range(100):
                try:
                    if (await c.post(url, json=body, headers=hdr)).status_code == 200:
                        break
                except httpx.TransportError:
                    await asyncio.sleep(0.3)
            assert (await c.post(url, json=body, headers=hdr)).status_code == 200                         # no token
            assert (await c.post(url, json=body, headers={**hdr, "Origin": "https://evil.test"})).status_code >= 400   # browsers refused
            assert (await c.post(url, json=body, headers={**hdr, "Host": "evil.test"})).status_code >= 400            # rebinding refused
            assert (await c.get(f"http://127.0.0.1:{p}/api/state")).status_code == 401                    # live view still needs sign-in
        async with streamablehttp_client(url) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                assert "navigate" in {t.name for t in (await s.list_tools()).tools}
    finally:
        proc.terminate()
        proc.wait(10)


@pytest.mark.skipif(sys.platform == "win32", reason="fake cloudflared uses a POSIX shebang")
async def test_tunnel_retries_429_and_bad_hostname_then_verifies(home, tmp_path, monkeypatch):
    """429/early exits and an NXDOMAIN assignment are retried; the URL is exposed only after verification."""
    counter = tmp_path / "count"
    fake = tmp_path / "cloudflared"
    fake.write_text(f"""#!{sys.executable}
import os, sys, time
p = {str(counter)!r}
n = int(open(p).read()) if os.path.exists(p) else 0
n += 1
open(p, "w").write(str(n))
print("2026-12-15 INF Requesting new quick Tunnel on trycloudflare.com...", flush=True)
if n == 1:
    print("quick tunnel provisioning failed with status 429: [10000] Tunnelstore request failed", flush=True)
    sys.exit(1)
if n == 2:
    print("2026-12-15 INF |  https://bad-host-1234.trycloudflare.com  |", flush=True)
    time.sleep(60)
print("2026-12-15 INF |  https://good-host-4321.trycloudflare.com  |", flush=True)
time.sleep(60)
""")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(tun, "TUNNEL_RETRY_DELAYS", (0.01,))
    monkeypatch.setattr(tun, "TUNNEL_URL_TIMEOUT", 3.0)
    monkeypatch.setattr(tun, "TUNNEL_TOTAL_TIMEOUT", 15.0)
    seen = []

    async def verify(host, **kw):
        seen.append(host)
        if host.startswith("bad-host"):
            return False, f"DNS for {host} did not resolve yet"
        return True, "HTTP 404"

    monkeypatch.setattr(tun, "wait_for_public_endpoint", verify)
    rt, bm = await make_runtime(home, transport="streamable-http", addons=["cloudflare-tunnel"],
                                cloudflared_path=str(fake), tunnel_provider="cloudflared", mcp_port=18123)
    try:
        pub = await rt.tunnel.start(who="test")
        assert pub["status"] == "starting" and pub["url"] is None
        for _ in range(200):
            if rt.tunnel.status in ("running", "error"):
                break
            await asyncio.sleep(0.05)
        assert rt.tunnel.status == "running", rt.tunnel.error
        assert rt.tunnel.url == "https://good-host-4321.trycloudflare.com"
        assert rt.tunnel.public()["mcp_url"] == "https://good-host-4321.trycloudflare.com/mcp"
        assert rt.tunnel.error is None
        assert seen == ["bad-host-1234.trycloudflare.com", "good-host-4321.trycloudflare.com"]
        assert counter.read_text() == "3"
        assert any("429" in line for line in rt.tunnel.log)
    finally:
        await rt.tunnel.stop(who="test")
        await bm.stop()
    assert rt.tunnel.status == "stopped" and rt.tunnel.url is None


@pytest.mark.skipif(sys.platform == "win32", reason="fake cloudflared uses a POSIX shebang")
async def test_tunnel_reports_actionable_error_after_retries(home, tmp_path, monkeypatch):
    """If every attempt is rate-limited, keep the real cloudflared cause in the error and expose no URL."""
    fake = tmp_path / "cloudflared"
    fake.write_text(f"""#!{sys.executable}
import sys
print("2026-12-15 INF Requesting new quick Tunnel on trycloudflare.com...", flush=True)
print("quick tunnel provisioning failed with status 429: [10000] Tunnelstore request failed", flush=True)
sys.exit(1)
""")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(tun, "TUNNEL_ATTEMPTS", 2)
    monkeypatch.setattr(tun, "TUNNEL_RETRY_DELAYS", (0.01,))
    monkeypatch.setattr(tun, "TUNNEL_URL_TIMEOUT", 3.0)
    monkeypatch.setattr(tun, "TUNNEL_TOTAL_TIMEOUT", 10.0)
    rt, bm = await make_runtime(home, transport="streamable-http", addons=["cloudflare-tunnel"],
                                cloudflared_path=str(fake), tunnel_provider="cloudflared", mcp_port=18123)
    try:
        await rt.tunnel.start(who="test")
        for _ in range(200):
            if rt.tunnel.status in ("running", "error"):
                break
            await asyncio.sleep(0.05)
        assert rt.tunnel.status == "error"
        assert rt.tunnel.url is None and rt.tunnel.public()["mcp_url"] is None
        assert "after 2 attempt(s)" in (rt.tunnel.error or "")
        assert "429" in (rt.tunnel.error or "") and "Tunnelstore" in (rt.tunnel.error or "")
        assert rt.tunnel.proc is None
    finally:
        await bm.stop()


async def test_wait_for_public_endpoint_requires_dns_and_working_route(monkeypatch):
    state = {"dns": 0, "http": 0}

    def doh(host):
        state["dns"] += 1
        return [] if state["dns"] == 1 else ["104.16.230.132"]

    def probe(host, ips, timeout=6.0):
        state["http"] += 1
        return 530 if state["http"] == 1 else 401

    monkeypatch.setattr(tun, "_doh_lookup", doh)
    monkeypatch.setattr(tun, "_probe_http", probe)
    ok, detail = await tun.wait_for_public_endpoint("demo.trycloudflare.com", timeout=2.0, interval=0.01)
    assert ok and detail == "HTTP 401"
    assert state == {"dns": 3, "http": 2}

    # NXDOMAIN until timeout is not reported as ready
    monkeypatch.setattr(tun, "_doh_lookup", lambda host: [])
    ok, detail = await tun.wait_for_public_endpoint("missing.trycloudflare.com", timeout=0.05, interval=0.01)
    assert not ok and "did not resolve" in detail

    # DNS present but Cloudflare edge still has no tunnel route (HTTP 530) is not ready
    monkeypatch.setattr(tun, "_doh_lookup", lambda host: ["104.16.230.132"])
    monkeypatch.setattr(tun, "_probe_http", lambda host, ips, timeout=6.0: 530)
    ok, detail = await tun.wait_for_public_endpoint("stale.trycloudflare.com", timeout=0.05, interval=0.01)
    assert not ok and "HTTP 530" in detail



def test_settings_reject_unknown_tunnel_provider(home):
    with pytest.raises(ValueError, match="tunnel_provider"):
        Settings(home=home, tunnel_provider="ngrok")


async def test_auto_tunnel_falls_back_to_localhost_run_and_accepts_its_host(home, tmp_path, monkeypatch):
    """Cloudflare 429 -> localhost.run via ssh; the verified public Host is accepted only while running."""
    fake_cf = tmp_path / "cloudflared"
    fake_cf.write_text(f"""#!{sys.executable}
import sys
print("2026-12-15 INF Requesting new quick Tunnel on trycloudflare.com...", flush=True)
print("quick tunnel provisioning failed with status 429: [10000] Tunnelstore request failed", flush=True)
sys.exit(1)
""")
    fake_cf.chmod(fake_cf.stat().st_mode | stat.S_IXUSR)
    fake_ssh = tmp_path / "ssh"
    fake_ssh.write_text(f"""#!{sys.executable}
import sys, time
print("** your connection id is test **", flush=True)
print("abc123def456.app.lhr.life tunneled with tls termination, https://abc123def456.app.lhr.life", flush=True)
time.sleep(60)
""")
    fake_ssh.chmod(fake_ssh.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("MBA_SSH", str(fake_ssh))
    monkeypatch.setattr(tun, "AUTO_CLOUDFLARE_ATTEMPTS", 1)
    monkeypatch.setattr(tun, "AUTO_CLOUDFLARE_BUDGET", 5.0)
    monkeypatch.setattr(tun, "TUNNEL_URL_TIMEOUT", 3.0)
    monkeypatch.setattr(tun, "LOCALHOST_RUN_ATTEMPTS", 1)
    seen = []

    async def verify(host, **kw):
        seen.append(host)
        return True, "HTTP 200"

    monkeypatch.setattr(tun, "wait_for_public_endpoint", verify)
    rt, bm = await make_runtime(home, transport="streamable-http", addons=["cloudflare-tunnel"],
                                cloudflared_path=str(fake_cf), tunnel_provider="auto", mcp_port=18123)
    try:
        await rt.tunnel.start(who="test")
        for _ in range(200):
            if rt.tunnel.status in ("running", "error"):
                break
            await asyncio.sleep(0.05)
        assert rt.tunnel.status == "running", rt.tunnel.error
        assert rt.tunnel.url == "https://abc123def456.app.lhr.life"
        assert rt.tunnel.public()["provider"] == "localhost.run"
        assert rt.tunnel.public()["mcp_url"] == "https://abc123def456.app.lhr.life/mcp"
        assert seen == ["abc123def456.app.lhr.life"]
        assert rt.tunnel.host_allowed("abc123def456.app.lhr.life")
        assert not rt.tunnel.host_allowed("evil.example")
    finally:
        await rt.tunnel.stop(who="test")
        await bm.stop()
    assert rt.tunnel.status == "stopped" and rt.tunnel.url is None
    assert not rt.tunnel.host_allowed("abc123def456.app.lhr.life")


async def test_bearer_guard_uses_dynamic_tunnel_host_allowlist():
    from mcp_browser_agent.mcp_http import BearerGuard

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    g = BearerGuard(app, None, 8766, open_access=lambda: True,
                    host_allowed=lambda h: h == "abc.lhr.life")
    sent = []

    async def send(msg):
        sent.append(msg)

    scope = {"type": "http", "method": "POST", "path": "/mcp", "headers": [(b"host", b"abc.lhr.life")],
             "client": ("127.0.0.1", 1234)}
    await g(scope, None, send)
    assert sent[0]["status"] == 200
    sent.clear()
    scope["headers"] = [(b"host", b"evil.lhr.life")]
    await g(scope, None, send)
    assert sent[0]["status"] == 401


def test_tunnel_provider_cli_and_config(tmp_path, monkeypatch):
    from mcp_browser_agent.cli import build_parser, settings_from
    for var in ("MBA_TUNNEL_PROVIDER", "MBA_CONFIG"):
        monkeypatch.delenv(var, raising=False)
    base = ["serve", "--home", str(tmp_path)]
    assert settings_from(build_parser().parse_args(base)).tunnel_provider == "auto"
    s = settings_from(build_parser().parse_args(base + ["--tunnel-provider", "localhost.run"]))
    assert s.tunnel_provider == "localhost.run"
    assert Settings(home=str(tmp_path), tunnel_provider="cloudflared").tunnel_provider == "cloudflared"
