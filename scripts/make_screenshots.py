"""Capture README screenshots of the live view while a scripted 'agent' drives the browser (Linux-tested)."""
import asyncio, http.server, pathlib, sys, tempfile, threading
sys.path.insert(0, "tests")
import uvicorn
from playwright.async_api import async_playwright
from mcp_browser_agent.browser import BrowserManager
from mcp_browser_agent.config import Settings
from mcp_browser_agent.runtime import Runtime
from mcp_browser_agent.web.server import Auth, create_app

PAGE = b"""<html><title>Demo Shop</title><body style="font:16px sans-serif;margin:30px;background:#f4f6fb">
<h1>Demo Shop</h1><p>A local page used for the screenshots.</p><input id=q placeholder="Search products" style="padding:8px;width:260px">
<button id=go style="padding:8px 16px">Search</button><ul><li>Blue widget - $9</li><li>Red widget - $12</li></ul>
<form onsubmit="return false"><input type=password placeholder="password" id=pw style="padding:8px"><button id=login style="padding:8px">Log in</button></form></body></html>"""

class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers(); self.wfile.write(PAGE)

async def main():
    out = pathlib.Path("docs/screenshots"); out.mkdir(parents=True, exist_ok=True)
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H); threading.Thread(target=srv.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{srv.server_address[1]}"
    home = tempfile.mkdtemp()
    s = Settings(home=home, allow_localhost=True, port=18765, mcp_port=18766, approval_timeout=60, allowed_domains=["127.0.0.1"])
    rt = Runtime(s); bm = BrowserManager(rt); await bm.start()
    server = uvicorn.Server(uvicorn.Config(create_app(rt, Auth("shot-token", None), s.port, False), host="127.0.0.1", port=s.port, log_level="error"))
    task = asyncio.ensure_future(server.serve())
    while not server.started: await asyncio.sleep(0.05)
    call = lambda n, **k: rt.call(rt.registry.specs[n], k)
    async with async_playwright() as pw:
        b = await pw.chromium.launch(args=["--no-sandbox"]); pg = await b.new_page(viewport={"width": 1500, "height": 880})
        await pg.goto(f"http://127.0.0.1:{s.port}/#token=shot-token"); await pg.wait_for_selector("#app:not(.hidden)")
        await call("navigate", url=site); await call("snapshot")
        page = await bm.active_page()
        q = await page.get_attribute("#q", "data-mba-ref"); pw_ref = await page.get_attribute("#pw", "data-mba-ref")
        await call("type_text", text="blue widget", ref=q)
        await asyncio.sleep(1.2); await pg.screenshot(path=str(out / "live-view-safe.png"))
        t = asyncio.ensure_future(call("type_text", text="secret", ref=pw_ref))   # SAFE mode: password needs approval
        await asyncio.sleep(1.0); await pg.screenshot(path=str(out / "approval-prompt.png"))
        for a in list(rt.approvals.pending.values()): rt.approvals.resolve(a.id, "deny")
        try: await t
        except Exception: pass
        await pg.click("#btnTake"); await asyncio.sleep(0.5); await pg.screenshot(path=str(out / "takeover.png"))
        await pg.click("#btnTake")
        rt.set_mode("trusted", ["127.0.0.1"]); await asyncio.sleep(0.5)
        await pg.click("#navtabs button >> nth=2"); await asyncio.sleep(0.5); await pg.screenshot(path=str(out / "full-control-tools.png"))
        await b.close()
    server.should_exit = True; await task; await bm.stop(); srv.shutdown()
asyncio.run(main())
