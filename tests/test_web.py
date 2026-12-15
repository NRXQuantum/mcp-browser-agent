"""Live view / control API: authentication, origin & host checks, rate limits, WebSocket, takeover, UI."""
import asyncio
import base64
import io
import json

import httpx
import pytest
import uvicorn
import websockets
from playwright.async_api import async_playwright

from conftest import PNG, browser_launch_kwargs, call, decide, make_runtime, zip_bytes
from mcp_browser_agent.web.server import Auth, create_app

TOKEN = "test-token-0123456789"


class Live:
    def __init__(self, rt, bm, port):
        self.rt, self.bm, self.port = rt, bm, port
        self.base = f"http://127.0.0.1:{port}"
        self.origin = self.base

    def client(self, **kw):
        return httpx.AsyncClient(base_url=self.base, **kw)

    async def login(self, c):
        r = await c.post("/api/login", json={"secret": TOKEN}, headers={"Origin": self.origin})
        assert r.status_code == 200
        return r


@pytest.fixture
async def live(home, site):
    rt, bm = await make_runtime(home)
    auth = Auth(TOKEN, "pw-for-tests")
    app = create_app(rt, auth, rt.settings.port, False)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=rt.settings.port, log_level="error"))
    task = asyncio.ensure_future(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    yield Live(rt, bm, rt.settings.port)
    server.should_exit = True
    await task
    await bm.stop()


async def test_unauthenticated_access_denied(live):
    async with live.client() as c:
        for path in ("/api/state", "/api/audit"):
            assert (await c.get(path)).status_code == 401
        for path in ("/api/control", "/api/approval", "/api/tools", "/api/plugins", "/api/domains"):
            r = await c.post(path, json={"action": "stop"}, headers={"Origin": live.origin})
            assert r.status_code == 401, path
        assert not live.rt.killed
        assert (await c.get("/healthz")).json() == {"ok": True}


async def test_login_cookie_flags_headers_no_cors(live):
    async with live.client() as c:
        r = await live.login(c)
        sc = r.headers["set-cookie"].lower()
        assert "httponly" in sc and "samesite=strict" in sc
        assert (await c.get("/api/state")).status_code == 200
        idx = await c.get("/")
        assert "frame-ancestors 'none'" in idx.headers["content-security-policy"] and idx.headers["x-frame-options"] == "DENY"
        assert "script-src 'self'" in idx.headers["content-security-policy"] and "unsafe-inline" not in idx.headers["content-security-policy"]
        pre = await c.options("/api/state", headers={"Origin": "https://evil.test", "Access-Control-Request-Method": "GET"})
        assert "access-control-allow-origin" not in pre.headers
    async with live.client() as c2:                     # password alternative works too
        r = await c2.post("/api/login", json={"secret": "pw-for-tests"}, headers={"Origin": live.origin})
        assert r.status_code == 200


async def test_login_wrong_token_and_lockout(live):
    async with live.client() as c:
        for _ in range(8):
            r = await c.post("/api/login", json={"secret": "wrong"}, headers={"Origin": live.origin})
            assert r.status_code == 401
        r = await c.post("/api/login", json={"secret": TOKEN}, headers={"Origin": live.origin})
        assert r.status_code == 429                      # locked even for the right token


async def test_host_header_and_origin_enforced(live):
    async with live.client() as c:
        await live.login(c)
        assert (await c.get("/api/state", headers={"Host": "evil.test"})).status_code == 403       # DNS rebinding
        r = await c.post("/api/control", json={"action": "stop"}, headers={"Origin": "https://evil.test"})
        assert r.status_code == 403                                                              # CSRF
        r = await c.post("/api/control", json={"action": "stop"})
        assert r.status_code == 403                                                              # no Origin
        assert not live.rt.killed
    async with live.client() as c:
        await live.login(c)
        bad = await c.post("/api/control", content="action=stop", headers={"Origin": live.origin, "Content-Type": "text/plain"})
        assert bad.status_code == 400 and not live.rt.killed


async def test_rate_limit(home, site):
    rt, bm = await make_runtime(home, rate_limit_per_min=30)
    auth = Auth(TOKEN, None)
    app = create_app(rt, auth, rt.settings.port, False)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=rt.settings.port, log_level="error"))
    task = asyncio.ensure_future(server.serve())
    while not server.started:
        await asyncio.sleep(0.05)
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{rt.settings.port}") as c:
            codes = [(await c.get("/healthz")).status_code for _ in range(45)]
        assert 429 in codes and codes[0] == 200
    finally:
        server.should_exit = True
        await task
        await bm.stop()


async def test_mode_switch_requires_confirm_phrase_and_is_audited(live):
    async with live.client() as c:
        await live.login(c)
        h = {"Origin": live.origin}
        assert (await c.post("/api/control", json={"action": "mode", "mode": "trusted"}, headers=h)).status_code == 400
        assert live.rt.mode == "safe"
        body = {"action": "mode", "mode": "trusted", "confirm": "ENABLE FULL CONTROL", "scope": ["127.0.0.1"]}
        r = await c.post("/api/control", json=body, headers=h)            # separate add-on not installed -> refused
        assert r.status_code == 400 and "add-on" in r.json()["error"] and live.rt.mode == "safe"
        live.rt.addons.install("full-control", who="test")
        r = await c.post("/api/control", json=body, headers=h)
        assert r.status_code == 200 and live.rt.mode == "trusted" and live.rt.trusted_scope == ["127.0.0.1"]
        assert (await c.post("/api/control", json={"action": "mode", "mode": "safe"}, headers=h)).status_code == 200
        assert live.rt.mode == "safe"
        assert [e["mode"] for e in live.rt.audit.tail(20) if e["event"] == "mode_changed"] == ["trusted", "safe"]


async def test_approval_via_api_and_kill_switch(live, site):
    rt = live.rt
    async with live.client() as c:
        await live.login(c)
        h = {"Origin": live.origin}
        t = asyncio.ensure_future(call(rt, "navigate", url=site))
        for _ in range(50):
            st = (await c.get("/api/state")).json()
            if st["approvals"]:
                break
            await asyncio.sleep(0.1)
        a = st["approvals"][0]
        assert a["kind"] == "domain" and "allow_always" in a["options"]
        assert (await c.post("/api/approval", json={"id": a["id"], "decision": "allow_always"}, headers=h)).status_code == 200
        await t
        assert "127.0.0.1" in rt.state.data["allow_domains"]
        # approvals can't be resolved with a made-up decision
        t = asyncio.ensure_future(call(rt, "new_tab", url=site + "/page2"))
        await asyncio.sleep(0.5)
        assert (await c.post("/api/approval", json={"id": "nope", "decision": "allow_once"}, headers=h)).status_code == 404
        await t
        assert (await c.post("/api/control", json={"action": "stop"}, headers=h)).status_code == 200
        assert rt.killed
        assert (await c.get("/api/state")).json()["killed"] is True


async def test_uploads_api_auth_types_limits_and_delete(live):
    rt = live.rt
    up = {"Origin": live.origin, "X-File-Name": "pic.png", "Content-Type": "image/png"}
    async with live.client() as c:
        assert (await c.post("/api/uploads", content=PNG, headers=up)).status_code == 401
        await live.login(c)
        r = await c.post("/api/uploads", content=PNG, headers=up)
        assert r.status_code == 200, r.text
        meta = r.json()["upload"]
        assert meta["kind"] == "image" and meta["width"] == 1 and meta["name"] == "pic.png"
        st = (await c.get("/api/uploads")).json()
        assert st["uploads"][0]["name"] == "pic.png" and st["max_mb"] >= 1 and st["used"] == len(PNG)
        raw = await c.get("/api/uploads/raw/pic.png")
        assert raw.status_code == 200 and raw.content == PNG and raw.headers["content-type"].startswith("image/png")
        # active content and extension/content mismatches are refused
        for name, body in (("evil.html", b"<html>hi</html>"), ("script.png", b"<script>alert(1)</script>"),
                           ("fake.mp4", PNG)):
            r = await c.post("/api/uploads", content=body, headers={**up, "X-File-Name": name})
            assert r.status_code == 415, name
        # a clean .zip is accepted (Gmail attachments); a zip carrying an executable is not
        zup = {**up, "Content-Type": "application/zip"}
        r = await c.post("/api/uploads", content=zip_bytes({"notes.txt": b"hello"}),
                         headers={**zup, "X-File-Name": "bundle.zip"})
        assert r.status_code == 200, r.text
        assert r.json()["upload"]["kind"] == "archive"
        r = await c.post("/api/uploads", content=zip_bytes({"tool.exe": b"MZ\x90"}),
                         headers={**zup, "X-File-Name": "evil.zip"})
        assert r.status_code == 415
        # traversal is flattened into the uploads dir, never escaped
        r = await c.post("/api/uploads", content=PNG, headers={**up, "X-File-Name": "..%2F..%2Fescape.png"})
        assert r.status_code == 200 and r.json()["upload"]["name"] == "escape.png"
        assert not (rt.settings.uploads_dir.parent / "escape.png").exists()
        assert (rt.settings.uploads_dir / "escape.png").is_file()
        # per-file limit is enforced before parsing
        rt.settings.max_upload_mb = 1
        r = await c.post("/api/uploads", content=PNG + b"0" * (2 * 1024 * 1024), headers=up)
        assert r.status_code == 413
        rt.settings.max_upload_mb = 25
        # the human can delete; the file and its preview disappear, bad names are rejected
        assert (await c.post("/api/uploads/delete", json={"name": "pic.png"}, headers={"Origin": live.origin})).status_code == 200
        assert (await c.get("/api/uploads/raw/pic.png")).status_code == 404
        assert (await c.post("/api/uploads/delete", json={"name": "../state.json"},
                             headers={"Origin": live.origin})).status_code == 404


async def test_plugin_approval_needs_matching_hash(live):
    from pathlib import Path
    rt = live.rt
    f = Path(rt.settings.plugins_dir) / "p.py"
    f.write_text('from mcp_browser_agent.plugins import tool\n@tool(group="p", scope="x.y", security="demo")\nasync def p_tool(ctx) -> str:\n    return "ok"\n')
    rt.registry.scan_plugins()
    async with live.client() as c:
        await live.login(c)
        h = {"Origin": live.origin}
        r = await c.post("/api/plugins", json={"action": "approve", "file": "p.py", "sha256": "0" * 64}, headers=h)
        assert r.status_code == 400 and "p_tool" not in rt.registry.specs
        good = rt.registry.pending_plugins["p.py"]
        assert (await c.post("/api/plugins", json={"action": "approve", "file": "p.py", "sha256": good}, headers=h)).status_code == 200
        assert "p_tool" in rt.registry.specs and rt.registry.is_enabled(rt.registry.specs["p_tool"])
        assert await call(rt, "p_tool") == "ok"


async def _ws(live, cookie, origin=None):
    return await websockets.connect(f"ws://127.0.0.1:{live.port}/ws", additional_headers={"Cookie": cookie, "Origin": origin or live.origin})


async def test_websocket_auth_origin_frames_and_takeover(live, site):
    rt, bm = live.rt, live.bm
    rt.allowed_once.add("127.0.0.1")
    with pytest.raises(Exception):
        await websockets.connect(f"ws://127.0.0.1:{live.port}/ws", additional_headers={"Origin": live.origin})   # no cookie
    async with live.client() as c:
        r = await live.login(c)
        cookie = "mba_session=" + c.cookies["mba_session"]
    with pytest.raises(Exception):
        await _ws(live, cookie, origin="https://evil.test")                                                      # cross-site WS hijack
    ws = await _ws(live, cookie)
    hello = json.loads(await ws.recv())
    assert hello["t"] == "hello" and hello["state"]["mode"] == "safe"
    await call(rt, "navigate", url=site)
    await call(rt, "snapshot")
    page = await bm.active_page()
    go = await page.get_attribute("#go", "data-mba-ref")
    kinds = set()
    task = asyncio.ensure_future(call(rt, "click", ref=go))

    async def drain(seconds):
        end = asyncio.get_running_loop().time() + seconds
        while asyncio.get_running_loop().time() < end and not {"frame", "cursor", "click"} <= kinds:
            try:
                kinds.add(json.loads(await asyncio.wait_for(ws.recv(), 1))["t"])
            except asyncio.TimeoutError:
                break

    await drain(25)                                                   # frames + cursor + click can queue up under load
    await task
    await drain(10)                                                   # a slow click may finish after the first window
    assert {"frame", "cursor", "click"} <= kinds                      # live view saw frames, pointer and click
    # shared control: the human's mouse/keyboard work without an explicit takeover
    box = await page.locator("#go").bounding_box()
    cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
    await page.evaluate("document.getElementById('out').textContent=''")
    for typ in ("move", "down", "up"):
        await ws.send(json.dumps({"t": "mouse", "type": typ, "x": cx, "y": cy}))
    for _ in range(20):
        if await page.inner_text("#out") == "clicked:":
            break
        await asyncio.sleep(0.1)
    assert await page.inner_text("#out") == "clicked:"
    await page.evaluate("document.getElementById('out').textContent=''")
    # explicit takeover: the agent is held back while the human drives
    async with live.client() as c:
        c.cookies.set("mba_session", cookie.split("=")[1])
        assert (await c.post("/api/control", json={"action": "takeover_on"}, headers={"Origin": live.origin})).status_code == 200
    agent = asyncio.ensure_future(call(rt, "snapshot"))
    await asyncio.sleep(0.5)
    assert not agent.done()
    inp = await page.locator("#name").bounding_box()
    ix, iy = inp["x"] + 10, inp["y"] + 5
    for typ in ("move", "down", "up"):
        await ws.send(json.dumps({"t": "mouse", "type": typ, "x": ix, "y": iy}))
    for ch in "Bob":
        await ws.send(json.dumps({"t": "key", "type": "down", "key": ch}))
        await ws.send(json.dumps({"t": "key", "type": "up", "key": ch}))
    for typ in ("move", "down", "up"):
        await ws.send(json.dumps({"t": "mouse", "type": typ, "x": cx, "y": cy}))
    for _ in range(30):
        if await page.inner_text("#out") == "clicked:Bob":
            break
        await asyncio.sleep(0.1)
    assert await page.inner_text("#out") == "clicked:Bob"
    assert "Bob" not in open(rt.settings.audit_log).read()           # user keystrokes are never logged
    rt.set_takeover(False)
    out = await asyncio.wait_for(agent, 5)          # resumed agent gets a diff, so only the summary is guaranteed
    assert "interactive elements:" in out and "url:" in out
    await ws.close()


async def test_live_view_seeds_real_frames_and_reconnect_does_not_stay_white(live, site):
    """Every (re)connect gets a real frame at once, even on a page that is not repainting.

    Regression: a phone that sleeps without closing its socket leaves `viewers` stale, so a
    reconnect inherited a wedged cast and the live view showed a white box until the page
    happened to paint again. `viewer_added` now restarts the cast and seeds a screenshot.
    """
    Image = pytest.importorskip("PIL.Image")

    def luma(data: str) -> float:
        img = Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")
        px = list(img.getdata())
        return sum((r * 299 + g * 587 + b * 114) / 1000 for r, g, b in px) / len(px)

    async def next_dark_frame(ws, seconds):
        end = asyncio.get_running_loop().time() + seconds
        while asyncio.get_running_loop().time() < end:
            try:
                ev = json.loads(await asyncio.wait_for(ws.recv(), 1))
            except asyncio.TimeoutError:
                continue
            if ev.get("t") == "frame" and luma(ev["data"]) < 150:
                return ev
        return None

    async with live.client() as c:
        await live.login(c)
        cookie = "mba_session=" + c.cookies["mba_session"]

    ws = await _ws(live, cookie)
    assert json.loads(await ws.recv())["t"] == "hello"
    live.rt.allowed_once.add("127.0.0.1")
    await call(live.rt, "navigate", url=site + "/color")
    frame = await next_dark_frame(ws, 25)
    assert frame, "live view never produced a frame of the dark test page"
    assert (frame["w"], frame["h"]) == (1280, 800)

    # A second viewer joins a static page with no cached frame: it must still get real pixels.
    live.bm.last_frame = None
    ws2 = await _ws(live, cookie)
    assert json.loads(await ws2.recv())["t"] == "hello"
    seeded = await next_dark_frame(ws2, 10)
    assert seeded, "reconnect on a static page produced no frame (stuck/white live view)"
    assert luma(seeded["data"]) < 150
    await ws2.close()
    await ws.close()


async def test_human_touch_holds_new_agent_actions_until_release(live, site):
    """Shared control queues the human gesture: the agent waits while a finger/button is down."""
    rt, bm = live.rt, live.bm
    rt.allowed_once.add("127.0.0.1")
    await call(rt, "navigate", url=site)
    async with live.client() as c:
        await live.login(c)
        cookie = "mba_session=" + c.cookies["mba_session"]
    ws = await _ws(live, cookie)
    await ws.recv()                                                     # hello
    await ws.send(json.dumps({"t": "human", "active": True}))
    await asyncio.sleep(0.2)
    agent = asyncio.ensure_future(call(rt, "snapshot"))
    await asyncio.sleep(0.5)
    assert not agent.done()                                             # finger is still down
    await ws.send(json.dumps({"t": "human", "active": False}))
    assert "Hello Fixture" in await asyncio.wait_for(agent, 5)          # released -> agent continues
    await ws.close()


async def until(pg, js, timeout=10):
    # page.wait_for_function() evals a string, which our strict CSP (correctly) forbids; poll with evaluate instead
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if await pg.evaluate(js):
            return
        await asyncio.sleep(0.1)
    raise AssertionError("timeout waiting for: " + js)


async def test_live_view_ui_in_real_browser(live, site, tmp_path):
    """Open the actual live-view page, log in with the URL-fragment token, watch the agent, take over."""
    rt, bm = live.rt, live.bm
    rt.allowed_once.add("127.0.0.1")
    rt.addons.install("full-control", who="test")
    async with async_playwright() as pw:
        b = await pw.chromium.launch(args=["--no-sandbox"], **browser_launch_kwargs())
        pg = await b.new_page(viewport={"width": 1500, "height": 900})
        await pg.goto(f"{live.base}/#token={TOKEN}")
        await pg.wait_for_selector("#app:not(.hidden)")
        assert "#token" not in pg.url                                        # fragment scrubbed from the address bar
        assert (await pg.inner_text("#modeBadge")).strip() == "SAFE"
        await pg.evaluate("() => { handle({ t: 'blocked_group', count: 2 }); handle({ t: 'blocked_group', count: 3 }); }")
        await until(pg, '() => ' + "document.getElementById('panel').innerText.includes('blocked 5 tracker/ad requests')")
        assert (await pg.inner_text("#panel")).count("tracker/ad request") == 1
        await call(rt, "navigate", url=site)
        await until(pg, '() => ' + "document.getElementById('screen').src.startsWith('data:image/jpeg')")
        await call(rt, "snapshot")
        go = await (await bm.active_page()).get_attribute("#go", "data-mba-ref")
        await call(rt, "click", ref=go)
        await until(pg, '() => ' + "document.getElementById('panel').innerText.includes('click')")
        await pg.click("#btnTake")
        await until(pg, '() => ' + "document.getElementById('status').innerText.includes('YOU')")
        box = await pg.locator("#screen").bounding_box()
        vp = bm.pages[bm.active].viewport_size
        target = await (await bm.active_page()).locator("#name").bounding_box()
        await pg.mouse.click(box["x"] + (target["x"] + 5) / vp["width"] * box["width"], box["y"] + (target["y"] + 5) / vp["height"] * box["height"])
        remote = await bm.active_page()
        for _ in range(30):                                                    # wait for the queued click to set focus
            if await remote.evaluate("document.activeElement && document.activeElement.id") == "name":
                break
            await asyncio.sleep(0.1)
        await pg.keyboard.type("Zed")
        for _ in range(30):                                                    # let the last remote keystroke arrive
            if await remote.input_value("#name") == "Zed":
                break
            await asyncio.sleep(0.1)
        assert await remote.input_value("#name") == "Zed"                      # real takeover through the UI
        await pg.click("#btnStop")
        await until(pg, '() => ' + "document.getElementById('status').innerText.includes('STOPPED')")
        assert rt.killed
        # Full Control modal requires the confirmation phrase
        await pg.click("#btnStop")                                              # re-arm
        await pg.click("#btnMode")
        await pg.fill("#modalBox input >> nth=0", "127.0.0.1")
        pg.once("dialog", lambda d: asyncio.ensure_future(d.accept()))
        await pg.click("#modalBox button.danger")                               # no phrase -> rejected
        await asyncio.sleep(0.5)
        assert rt.mode == "safe"
        await pg.fill("#modalBox input >> nth=1", "ENABLE FULL CONTROL")
        await pg.click("#modalBox button.danger")
        await until(pg, '() => ' + "document.getElementById('modeBadge').innerText.includes('FULL')")
        assert (await pg.is_visible("#banner")) and rt.mode == "trusted"
        await b.close()
