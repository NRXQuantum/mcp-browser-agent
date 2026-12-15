"""navigate must report rendered content, not an empty shell that was still loading.

Two regressions are covered:
  * a client-rendered page whose text appears after DOMContentLoaded;
  * a page that never finishes loading: report partial content (or empty) instead of hanging.
snapshot gets one short empty-document retry so the model does not re-navigate by habit.
"""
import http.server
import threading
import time

import pytest

from conftest import PNG, call, make_runtime

SLOW = b"""<html><head><title>Slow</title></head><body><div id=out></div>
<script>setTimeout(() => {
  document.getElementById('out').innerHTML = '<h1>Ready after delay</h1><button id=go>Go</button>';
  document.title = 'Slow ready';
}, 800);</script></body></html>"""

PARTIAL = b"""<html><head><title>Partial</title></head><body>
<h1>Partial heading</h1><img src="/hang.png" width=40 height=40></body></html>"""

BLANK = b"""<html><head><title>Blank</title></head><body>
<img src="/hang.png" width=40 height=40></body></html>"""


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/hang.png":
            time.sleep(8)          # keep the document's load event pending
            body, ctype, status = PNG, "image/png", 200
        else:
            body = {"/slow": SLOW, "/partial": PARTIAL, "/blank": BLANK}.get(p)
            ctype, status = "text/html", (200 if body is not None else 404)
            body = body if body is not None else b"nope"
        try:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


class Server(http.server.ThreadingHTTPServer):
    daemon_threads = True


@pytest.fixture(scope="module")
def ready_site():
    srv = Server(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


async def test_navigate_waits_for_delayed_content(trusted_env, ready_site):
    rt, _ = trusted_env
    out = await call(rt, "navigate", url=ready_site + "/slow")
    assert "state: complete" in out
    assert "Ready after delay" in out
    assert "state: empty" not in out


async def test_navigate_reports_partial_when_a_resource_hangs(home, ready_site):
    rt, bm = await make_runtime(home, mode="trusted", trusted_scope=["127.0.0.1"],
                                ready_timeout_ms=1200, nav_timeout_ms=5000)
    try:
        out = await call(rt, "navigate", url=ready_site + "/partial")
        assert "state: partial" in out
        assert "Partial heading" in out
    finally:
        await bm.stop()


async def test_navigate_reports_empty_instead_of_hanging_on_a_blank_page(home, ready_site):
    rt, bm = await make_runtime(home, mode="trusted", trusted_scope=["127.0.0.1"],
                                ready_timeout_ms=1200, nav_timeout_ms=5000)
    try:
        t0 = time.monotonic()
        out = await call(rt, "navigate", url=ready_site + "/blank")
        assert "state: empty" in out
        assert "do not send another navigate" in out.lower()
        assert time.monotonic() - t0 < 4.0      # the soft limit, not nav_timeout_ms (5 s) or more
    finally:
        await bm.stop()


async def test_snapshot_retries_a_briefly_blank_document(trusted_env):
    rt, bm = trusted_env
    page = await bm.active_page()
    await page.set_content("<html><body></body></html>")
    await page.evaluate("""() => setTimeout(() => {
        document.body.innerHTML = '<h1>Late content</h1><button>Act</button>';
    }, 250)""")
    out = await call(rt, "snapshot")
    assert "Late content" in out

    await page.set_content("<html><body></body></html>")
    empty = await call(rt, "snapshot")
    assert "state: empty" in empty
    assert "looks blank" in empty
