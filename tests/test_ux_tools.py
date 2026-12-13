"""Reliability tools requested by a real Facebook-page workflow (label clicks, waits, multiline,
stale refs, compact queries, dialog scoping, upload verification)."""
import http.server
import struct
import threading

import pytest

from conftest import PNG, call, make_runtime
from mcp_browser_agent.runtime import ToolError


def png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


PAGE = b"""<html><head><title>UX Fixture</title></head><body>
<h1>Headline</h1>
<div id=out>none</div>
<button id=alpha onclick="document.getElementById('out').textContent='alpha'">Alpha</button>
<button id=edit aria-label="Edit" onclick="document.getElementById('out').textContent='edit'">&#9998;</button>
<input id=composer placeholder="What's on your mind">
<button id=hidden style="display:none" onclick="document.getElementById('out').textContent='hidden'">Visible only</button>
<button id=visible onclick="document.getElementById('out').textContent='visible'">Visible only</button>
<button id=save1 onclick="document.getElementById('out').textContent='main'">Save changes</button>
<button onclick="document.getElementById('out').textContent='generic'">Save without id</button>
<textarea id=post></textarea>
<div id=ce contenteditable="true" style="width:300px;min-height:60px;border:1px solid #999"></div>
<div role="dialog" id="ghost" style="width:0;height:0;overflow:hidden"><button>Ghost action</button></div>
<div role="dialog" aria-label="Save dialog" id="dlg" style="width:320px;height:180px;background:#eee">
  <button id=save2 onclick="document.getElementById('out').textContent='dialog'">Save changes</button>
</div>
</body></html>"""

PAGE2 = b"""<html><head><title>UX Fixture 2</title></head><body>
<div id=out>none</div>
<button id=alpha onclick="document.getElementById('out').textContent='alpha2'">Alpha 2</button>
<button onclick="document.getElementById('out').textContent='generic2'">Save without id</button>
</body></html>"""

SLOW = b"""<html><head><title>Slow</title></head><body><div id=x>loading</div>
<script>setTimeout(() => { document.getElementById('x').textContent = 'Ready now'; }, 300);</script>
</body></html>"""

MULTI = b"""<html><head><title>Multi upload</title></head><body>
<input id=a type=file onchange="document.getElementById('out').textContent='a:'+this.files[0].name">
<input id=b type=file onchange="document.getElementById('out').textContent='b:'+this.files[0].name">
<div id=out>none</div></body></html>"""

LOGIN = b"""<html><head><title>Login</title></head><body>
<form onsubmit="return false"><input name=user><input name=pw type=password>
<button type=submit>Sign in</button></form></body></html>"""

ROUTES = {"/ux": PAGE, "/ux2": PAGE2, "/slow": SLOW, "/multi": MULTI, "/login": LOGIN}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        body = ROUTES.get(self.path.split("?")[0])
        if body is None:
            body, status = b"nope", 404
        else:
            status = 200
        self.send_response(status)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def ux_site():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
async def ux(home):
    rt, bm = await make_runtime(home, mode="trusted", trusted_scope=["127.0.0.1"])
    yield rt, bm
    await bm.stop()


async def test_click_el_uses_the_visible_dialog_and_reports_ambiguity(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    dialogs = await call(rt, "visible_dialog")
    assert 'data-mba-dialog="1"' in dialogs and "Ghost action" not in dialogs
    sel = '[data-mba-dialog="1"]'
    await call(rt, "click_el", label="Save changes", within=sel)
    page = await rt.browser.active_page()
    assert (await page.text_content("#out")) == "dialog"

    await page.evaluate("document.getElementById('out').textContent='none'")
    msg = await call(rt, "click_el", label="Save changes")
    assert "2 visible matches" in msg
    assert (await page.text_content("#out")) == "main"


async def test_stale_ref_is_revived_only_by_a_unique_signature(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    await call(rt, "snapshot")
    page = await rt.browser.active_page()
    ref = await page.get_attribute("#alpha", "data-mba-ref")
    # A small re-render replaces the node and drops the temporary ref attribute.
    await page.evaluate("document.getElementById('out').textContent='none'")
    await page.evaluate("""() => { const old = document.getElementById('alpha');
        const box = document.createElement('div');
        box.innerHTML = '<button id=alpha onclick="document.getElementById(\\'out\\').textContent=\\'alpha\\'">Alpha</button>';
        old.replaceWith(box.firstChild); }""")
    assert await page.get_attribute("#alpha", "data-mba-ref") is None
    out = await call(rt, "click", ref=ref)
    assert "Clicked" in out
    assert (await page.text_content("#out")) == "alpha"


async def test_wait_until_text_and_timeout(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/slow")
    out = await call(rt, "wait_until", text="Ready now", idle_ms=100, timeout=5)
    assert "Matched" in out
    with pytest.raises(ToolError, match="timed out"):
        await call(rt, "wait_until", text="__never__", timeout=0.6)


async def test_wait_for_and_until_see_placeholder_and_aria_label(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    assert "Done waiting" in await call(rt, "wait_for", text="What's on your mind", timeout=2)
    assert "Done waiting" in await call(rt, "wait_for", text="Edit", timeout=2)
    assert "Matched" in await call(rt, "wait_until", text="What's on your mind", timeout=2)
    assert "Matched" in await call(rt, "wait_until", selector="#composer", timeout=2)


async def test_click_el_falls_back_to_placeholder_and_aria_label(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    msg = await call(rt, "click_el", label="What's on your mind")
    assert "Clicked" in msg
    page = await rt.browser.active_page()
    assert await page.evaluate("document.activeElement && document.activeElement.id") == "composer"
    await call(rt, "click_el", label="Edit", role="button")
    assert (await page.text_content("#out")) == "edit"


async def test_click_prefers_the_visible_text_match(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    # The first "Visible only" button is display:none; clicking it used to time out.
    msg = await call(rt, "click", selector="text=Visible only")
    assert "Clicked" in msg
    page = await rt.browser.active_page()
    assert (await page.text_content("#out")) == "visible"


async def test_ref_from_before_navigation_recovers_only_a_strong_identity(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    await call(rt, "snapshot")
    page = await rt.browser.active_page()
    strong = await page.get_attribute("#alpha", "data-mba-ref")
    await call(rt, "navigate", url=ux_site + "/ux2")
    await call(rt, "click", ref=strong)                 # id=alpha is a unique strong identity
    assert (await page.text_content("#out")) == "alpha2"

    # Re-snapshot on /ux2, then try a ref that only had a generic label: never clicked blindly.
    await call(rt, "snapshot")
    weak2 = await page.get_by_role("button", name="Save without id", exact=True).get_attribute("data-mba-ref")
    await call(rt, "navigate", url=ux_site + "/ux")
    with pytest.raises(ToolError, match="before a navigation"):
        await call(rt, "click", ref=weak2)
    assert (await page.text_content("#out")) == "none"


async def test_missing_upload_lists_allowed_names(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    (rt.settings.uploads_dir / "known.png").write_bytes(PNG)
    with pytest.raises(ToolError, match="available: known.png"):
        await call(rt, "upload_file", filename="missing.png", selector="#composer")


async def test_type_multiline_keeps_newlines_and_emoji(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    text = "line one\nline two 💡\n\nlast"
    await call(rt, "type_multiline", selector="#post", text=text)
    page = await rt.browser.active_page()
    assert (await page.input_value("#post")) == text
    await call(rt, "type_multiline", selector="#ce", text="first\nsecond 🚀")
    inner = await page.inner_text("#ce")
    assert "first" in inner and "second" in inner and "🚀" in inner


async def test_upload_refuses_ambiguous_inputs_and_verifies_attachment(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/multi")
    (rt.settings.uploads_dir / "photo.png").write_bytes(PNG)
    with pytest.raises(ToolError, match="visible file inputs"):
        await call(rt, "upload_file", filename="photo.png")
    msg = await call(rt, "upload_file", filename="photo.png", selector="#b")
    assert "verified" in msg
    page = await rt.browser.active_page()
    assert (await page.evaluate("document.getElementById('b').files[0].name")) == "photo.png"
    assert (await page.text_content("#out")) == "b:photo.png"


async def test_find_elements_and_page_digest_are_compact(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    found = await call(rt, "find_elements", role="button", name="Alpha")
    assert '"name":"Alpha"' in found and '"ref":' in found
    digest = await call(rt, "page_digest")
    assert "Headline" in digest and "Save changes" in digest and "post" in digest


async def test_session_guard_detects_login_and_recovers_a_blank_tab(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/login")
    assert (await call(rt, "session_guard"))["state"] == "login"
    await call(rt, "navigate", url="about:blank")
    guard = await call(rt, "session_guard")
    assert guard["state"] == "blank" and guard["last_good_url"].endswith("/login")
    assert "Recovered" in await call(rt, "recover_page")
    assert (await rt.browser.active_page()).url.endswith("/login")


async def test_screenshot_region_and_scale(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    shot = await call(rt, "screenshot", x=0, y=0, width=100, height=50)
    assert png_size(shot.data) == (100, 50)
    small = await call(rt, "screenshot", x=0, y=0, width=100, height=50, scale=0.5)
    assert png_size(small.data) == (50, 25)


async def test_snapshot_full_keeps_headers(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    out = await call(rt, "snapshot", mode="full")
    assert "--- elements (ref | tag/type | name | extra) ---" in out
    assert "--- visible text ---" in out


async def test_snapshot_auto_is_compact_then_diff(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    first = await call(rt, "snapshot")
    assert "--- elements (ref | tag/type | name) ---" in first
    assert "unchanged" not in first

    page = await rt.browser.active_page()
    await page.evaluate("""() => {
        const b = document.createElement('button');
        b.textContent = 'Brand new';
        document.body.appendChild(b);
        const a = document.querySelector('#alpha');
        if (a) a.remove();
    }""")
    second = await call(rt, "snapshot")
    assert "unchanged (same refs)" in second
    assert "+ [" in second and "- [" in second
    assert "--- visible text ---" not in second
    assert "(new document" not in second


async def test_snapshot_diff_falls_back_after_navigation(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    await call(rt, "snapshot")
    await call(rt, "navigate", url=ux_site + "/ux2")
    out = await call(rt, "snapshot")
    assert "unchanged" not in out
    assert "--- elements (ref | tag/type | name) ---" in out


async def test_snapshot_compact_is_shorter_than_full(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    full = await call(rt, "snapshot", mode="full")
    compact = await call(rt, "snapshot", mode="compact")
    assert len(compact) < len(full)
    assert "--- visible text ---" not in compact


async def test_snapshot_refs_stay_usable_after_diff(ux, ux_site):
    rt, _ = ux
    await call(rt, "navigate", url=ux_site + "/ux")
    await call(rt, "snapshot", mode="full")
    page = await rt.browser.active_page()
    ref = await page.get_attribute("#visible", "data-mba-ref")
    diff = await call(rt, "snapshot")
    assert "unchanged (same refs)" in diff
    out = await call(rt, "click", ref=ref)
    assert "Clicked" in out
    assert await page.text_content("#out") == "visible"
