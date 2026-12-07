"""Bot-signal fixes, mouse down/up, human-verification assistance, multi-hop redirect guard."""
import asyncio
import http.server
import threading

import pytest

from conftest import call, make_runtime
from mcp_browser_agent.runtime import ToolError

DRAG_PAGE = b"""<html><body style="margin:0"><div id=box style="width:300px;height:300px;background:#ccc"></div><pre id=log></pre>
<script>const L=[];const box=document.getElementById('box');
['mousedown','mouseup','mousemove'].forEach(t=>box.addEventListener(t,e=>{if(t!=='mousemove'||e.buttons)L.push(t+':'+e.button+':'+e.buttons);document.getElementById('log').textContent=L.join(',')}));
</script></body></html>"""
CHALLENGE = b"<html><title>Human verification</title><body><h1>Please verify you are human</h1><p>Press and hold the button</p></body></html>"
PX_CHALLENGE = b"<html><title>It needs a human touch</title><body><h1>It needs a human touch</h1><div id=px-captcha>Loading challenge</div><p>Complete the task and we'll get you right back in.</p></body></html>"
OK = b"<html><title>fine</title><body><p>all good</p></body></html>"


def serve(routes):
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            r = routes(self.path)
            status, headers, body = (200, {}, r) if isinstance(r, bytes) else r
            self.send_response(status)
            for k, v in {"Content-Type": "text/html", "Content-Length": str(len(body)), **headers}.items():
                self.send_header(k, v)
            self.end_headers(); self.wfile.write(body)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


async def until(fn, secs=12):
    end = asyncio.get_running_loop().time() + secs
    while asyncio.get_running_loop().time() < end:
        if fn():
            return True
        await asyncio.sleep(0.2)
    return False


async def test_stealth_removes_basic_automation_signals(env, site):
    rt, bm = env
    rt.allowed_once.add("127.0.0.1")
    await call(rt, "navigate", url=site)
    page = await bm.active_page()
    sig = await page.evaluate("""() => {
        const c = document.createElement('canvas').getContext('webgl');
        const d = c && c.getExtension('WEBGL_debug_renderer_info');
        return {wd: navigator.webdriver, ua: navigator.userAgent, plugins: navigator.plugins.length,
            chrome: typeof window.chrome, langs: navigator.languages.length,
            brands: navigator.userAgentData ? navigator.userAgentData.brands.map(b => b.brand) : [],
            gl: d ? c.getParameter(d.UNMASKED_RENDERER_WEBGL) : ''};
    }""")
    assert sig["wd"] in (False, None) and "Headless" not in sig["ua"]
    assert sig["plugins"] > 0 and sig["chrome"] == "object" and sig["langs"] >= 1
    # Client hints are left as the browser reports them: on Chromium that is "Chromium",
    # matching the real Sec-CH-UA header. Forcing "Google Chrome" here used to contradict
    # that header, which is a server-visible tell.
    assert "Chromium" in sig["brands"] and "Google Chrome" not in sig["brands"]
    assert "SwiftShader" not in sig["gl"]             # headless software renderer hidden


async def test_search_falls_back_when_an_engine_shows_a_human_check(home):
    srv = serve(lambda p: CHALLENGE if p.startswith("/challenge") else OK)
    rt, bm = await make_runtime(home)
    rt.allowed_once.add("127.0.0.1")
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    bm.search_engines["primary"] = base + "/challenge?q={query}"
    bm.search_engines["duckduckgo"] = base + "/ok?q={query}"
    bm.engine = "primary"
    try:
        out = await call(rt, "search", query="dhaka weather")
        assert "duckduckgo" in out and "instead" in out
        assert "/ok" in (await bm.active_page()).url
    finally:
        srv.shutdown()
        await bm.stop()


def test_search_query_parser_handles_google_sorry_redirect():
    from mcp_browser_agent.tools.core import _search_query
    assert _search_query("https://www.google.com/search?q=dhaka+weather") == ("google", "dhaka weather")
    assert _search_query(
        "https://www.google.com/sorry/index?continue=https%3A%2F%2Fwww.google.com%2Fsearch%3Fq%3Ddhaka%2Bweather"
    ) == ("google", "dhaka weather")
    assert _search_query("https://example.com/?q=dhaka") is None


async def test_navigate_retries_search_query_on_human_check(home, monkeypatch):
    srv = serve(lambda p: CHALLENGE if p.startswith("/challenge") else OK)
    rt, bm = await make_runtime(home)
    rt.allowed_once.add("127.0.0.1")
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    bm.search_engines["duckduckgo"] = base + "/ok?q={query}"
    from mcp_browser_agent.tools import core
    monkeypatch.setattr(core, "_search_query", lambda url: ("google", "dhaka weather"))
    try:
        out = await call(rt, "navigate", url=base + "/challenge")
        assert "instead" in out and "duckduckgo" in out
        assert "/ok" in (await bm.active_page()).url
    finally:
        srv.shutdown()
        await bm.stop()


async def test_stealth_can_be_turned_off(home, site):
    rt, bm = await make_runtime(home, stealth=False)
    rt.allowed_once.add("127.0.0.1")
    try:
        await call(rt, "navigate", url=site)
        assert await (await bm.active_page()).evaluate("navigator.webdriver") is True   # stock behaviour when explicitly disabled
    finally:
        await bm.stop()


async def test_mouse_down_up_hold_and_release(env):
    rt, bm = env
    rt.allowed_once.add("127.0.0.1")
    rt.registry.enable("interaction")
    srv = serve(lambda p: DRAG_PAGE)
    try:
        await call(rt, "navigate", url=f"http://127.0.0.1:{srv.server_address[1]}/")
        page = await bm.active_page()
        await call(rt, "mouse_down", x=50, y=50)
        assert "left" in bm.buttons
        await call(rt, "mouse_up", x=120, y=90)
        assert not bm.buttons
        log = await page.inner_text("#log")
        assert "mousedown:0:1" in log and "mouseup:0:0" in log and "mousemove:0:1" in log        # genuine hold: buttons=1 while moving
        await call(rt, "mouse_down", x=10, y=10, button="right")
        await call(rt, "release_all_inputs")
        assert not bm.buttons
        await call(rt, "drag_by_coordinates", from_x=10, from_y=10, to_x=200, to_y=200)
        assert not bm.buttons
        # STOP and end-of-takeover never leave a button stuck
        await call(rt, "mouse_down", x=20, y=20)
        rt.kill()
        await asyncio.sleep(0.3)
        assert not bm.buttons
        rt.rearm()
        rt.set_takeover(True)
        await call(rt, "mouse_down", x=20, y=20) if False else await bm.mouse_down(page, 20, 20, "left")
        rt.set_takeover(False)
        await asyncio.sleep(0.3)
        assert not bm.buttons
    finally:
        srv.shutdown()


async def test_human_verification_detect_pause_resume_and_off_switch(home):
    state = {"challenge": True}
    srv = serve(lambda p: CHALLENGE if state["challenge"] else OK)
    url = f"http://127.0.0.1:{srv.server_address[1]}/"
    rt, bm = await make_runtime(home)
    rt.allowed_once.add("127.0.0.1")
    try:
        assert rt.human_verification_enabled                                     # ON by default
        await call(rt, "navigate", url=url)
        assert await until(lambda: rt.verification)
        assert rt.verification["kind"] == "human-check" and not rt.takeover   # shared control, no forced takeover
        r = await call(rt, "check_verification")
        assert r["verification_needed"] and "never attempt" in r["advice"]
        state["challenge"] = False
        await (await bm.active_page()).reload()
        assert await until(lambda: not rt.verification, 15)                    # cleared -> agent resumes by itself
        assert not rt.takeover
        # off switch
        rt.set_human_verification(False, who="test")
        state["challenge"] = True
        await call(rt, "navigate", url=url)
        await asyncio.sleep(5)
        assert not rt.verification and not rt.takeover
    finally:
        await bm.stop()
        srv.shutdown()


async def test_human_verification_off_via_settings(home):
    rt, bm = await make_runtime(home, human_verification=False)
    try:
        assert not rt.human_verification_enabled
    finally:
        await bm.stop()


async def test_px_human_touch_page_is_detected(home):
    """Fiverr/HUMAN's block page says 'It needs a human touch' and #px-captcha; detect it even
    while the inner challenge is still 'Loading challenge' (no visible iframe yet)."""
    srv = serve(lambda p: PX_CHALLENGE)
    rt, bm = await make_runtime(home)
    rt.allowed_once.add("127.0.0.1")
    try:
        await call(rt, "navigate", url=f"http://127.0.0.1:{srv.server_address[1]}/")
        assert await until(lambda: rt.verification)
        assert rt.verification["kind"] == "px-challenge"
        assert "hold" in rt.verification["hint"].lower()
    finally:
        await bm.stop()
        srv.shutdown()


async def test_natural_retry_when_safe_fetch_looks_automated(home):
    """Our top-level re-fetch sends no Sec-Fetch-Mode/Dest, which HUMAN/PerimeterX treats as a
    bot. If that fetch gets a 4xx PX/Cloudflare page, retry once as a real navigation."""
    hits = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a): pass
        def do_GET(self):
            if self.path == "/":
                hits.append(self.headers.get("sec-fetch-mode"))
            synthetic = self.headers.get("sec-fetch-mode") != "navigate"
            # The synthetic request sets a cookie that would keep blocking the natural retry;
            # goto() must drop it (and restore the pre-navigation jar) first.
            blocked = synthetic or "pxblock=1" in (self.headers.get("cookie") or "")
            body = PX_CHALLENGE if blocked else OK
            self.send_response(403 if blocked else 200)
            if synthetic:
                self.send_header("Set-Cookie", "pxblock=1; Path=/; Max-Age=600")
            self.send_header("Content-Type", "text/html")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    rt, bm = await make_runtime(home)
    rt.allowed_once.add("127.0.0.1")
    try:
        await call(rt, "navigate", url=f"http://127.0.0.1:{srv.server_address[1]}/")
        page = await bm.active_page()
        assert await page.title() == "fine"
        assert hits[:2] == [None, "navigate"]                      # synthetic fetch, then a real navigation
        assert "natural_navigation" in open(rt.settings.audit_log).read()
        assert not rt.verification
    finally:
        await bm.stop()
        srv.shutdown()


async def test_multi_hop_redirect_to_control_port_is_not_returned(env):
    """Regression for the multi-hop gap: only the first hop of a redirect chain reaches Playwright's route handler."""
    rt, bm = env
    rt.allowed_once.add("127.0.0.1")
    secret = serve(lambda p: b"<html><title>SECRET</title><body>SECRET-CONTENT</body></html>")
    ctl = secret.server_address[1]
    rt.guard.self_ports.add(ctl)                                                 # pretend this is the live-view/control port
    hop = serve(lambda p: (302, {"Location": "/hop2"}, b"") if p == "/hop1" else (302, {"Location": f"http://127.0.0.1:{ctl}/SECRET"}, b""))
    try:
        got = None
        try:
            got = await call(rt, "navigate", url=f"http://127.0.0.1:{hop.server_address[1]}/hop1")
        except ToolError as e:
            assert "Denied" not in str(e), e          # must be blocked by the guard, not merely refused by the approval step
        page = await bm.active_page()
        assert "SECRET" not in (str(got) if got else "") and f":{ctl}" not in page.url
        with pytest.raises(ToolError):
            await call(rt, "snapshot") if page.url.startswith("http") else (_ for _ in ()).throw(ToolError("blank"))
    finally:
        hop.shutdown()
        secret.shutdown()
