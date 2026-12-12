"""Hybrid features: act batching, verify, macro recorder/export, extract_table."""
import http.server
import threading

import pytest

from conftest import call, make_runtime
from mcp_browser_agent.recorder import DESCRIBE_JS, Recorder
from mcp_browser_agent.runtime import ToolError

PAGE = b"""<html><head><title>Auto Fixture</title></head><body>
<input id=name placeholder="your name" aria-label="Your name">
<input id=pw type=password value="hunter2" aria-label="Password">
<button id=go onclick="document.getElementById('out').textContent='hi:'+document.getElementById('name').value">Go</button>
<div id=out>none</div>
<table><thead><tr><th>Name</th><th>Qty</th></tr></thead><tbody><tr><td>Apple</td><td>3</td></tr><tr><td>Pear | x</td><td>5</td></tr></tbody></table>
<table><thead><tr><th>A</th><th>A</th><th>C</th></tr></thead><tbody><tr><td>1</td><td>2</td></tr></tbody></table>
</body></html>"""


class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        self.wfile.write(PAGE)


@pytest.fixture(scope="module")
def auto_site():
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


@pytest.fixture
async def auto(home, auto_site):
    rt, bm = await make_runtime(home, mode="trusted", trusted_scope=["127.0.0.1"])
    yield rt, auto_site
    await bm.stop()


def test_recorder_unit_masks_secrets_and_renders_asserts():
    r = Recorder()
    r.events.append({"tool": "navigate", "args": {"url": "example.com"}, "desc": None, "ts": 0})
    r.events.append({"tool": "type_text", "args": {"text": {"__secret__": True}, "selector": "#pw"}, "desc": None, "ts": 1})
    r.add_assert("assert_url", regex="example")
    code = r.to_python("pytest", "https://start.test")
    assert 'page.goto("https://start.test")' in code and 'page.goto("https://example.com")' in code
    assert 'os.environ["REPLAY_SECRET_1"]' in code
    assert "expect(page).to_have_url(re.compile(" in code
    compile(code, "gen", "exec")
    compile(r.to_python("script"), "gen", "exec")


def test_recorder_fallback_ref_is_a_comment_not_a_silent_noop():
    r = Recorder()
    r.events.append({"tool": "click", "args": {"ref": "9"}, "desc": None, "ts": 0})
    code = r.to_python("pytest")
    assert '# TODO: ref 9 was not describable' in code
    assert 'page.locator("[data-mba-ref=\\"9\\"]").click()' in code
    compile(code, "gen", "exec")


def test_recorder_masks_secret_args_and_redacts_navigation_urls():
    class Spec:
        def __init__(self, name):
            self.name = name

    r = Recorder()
    r.add(Spec("type_secret"), {"ref": "3", "env_var": "MBA_SECRET_PW", "submit": False},
          {"env_var"}, None)
    r.add(Spec("navigate"), {"url": "https://x.test/?token=abc&q=ok"}, set(), None)
    secret, nav = r.events
    assert secret["args"]["env_var"] == {"__secret__": True}
    assert "abc" not in nav["args"]["url"] and "q=ok" in nav["args"]["url"]
    code = r.to_python("pytest")
    assert "MBA_SECRET_PW" not in code and "token=abc" not in code
    assert 'os.environ["REPLAY_SECRET_1"]' in code


async def test_describe_never_uses_a_password_value_as_a_locator(auto):
    rt, site = auto
    await call(rt, "navigate", url=site)
    page = await rt.browser.active_page()
    d = await page.locator("#pw").evaluate(DESCRIBE_JS)
    assert d["password"] is True
    assert all("hunter2" not in c for c in d["candidates"])


async def test_act_verify_and_macro_export(auto):
    rt, site = auto
    out = await call(rt, "act", steps=[
        {"tool": "navigate", "args": {"url": site}},
        {"tool": "type_text", "args": {"text": "Zed", "selector": "#name"}},
        {"tool": "click_el", "args": {"label": "Go"}},
        {"tool": "verify", "args": {"text": "hi:Zed"}},
    ])
    assert "4 failed" not in out and "0 failed" in out
    assert "PASS" in await call(rt, "verify", url="127.0.0.1")
    assert "PASS" in await call(rt, "verify", title="Auto*")
    assert "FAIL" in await call(rt, "verify", text="nonexistent text")
    assert "PASS" in await call(rt, "verify", selector="tr", count=5)
    code = await call(rt, "macro_export", style="pytest")
    assert ".fill(" in code and "Zed" in code and "expect(" in code
    saved = await call(rt, "macro_export", save_as="flow")
    assert "flow.py" in saved
    with pytest.raises(ToolError):
        await call(rt, "macro_export", start_url="javascript:alert(1)")
    assert "step(s)" in await call(rt, "macro_status")
    await call(rt, "macro_clear")
    assert rt.recorder.events == []


async def test_act_rejects_disallowed_and_stops_on_error(auto):
    rt, site = auto
    with pytest.raises(ToolError):
        await call(rt, "act", steps=[{"tool": "act", "args": {"steps": []}}])
    with pytest.raises(ToolError):
        await call(rt, "act", steps=[{"tool": "eval_js", "args": {"code": "1"}}])
    with pytest.raises(ToolError):
        await call(rt, "act", steps=[{"tool": "press_key", "args": {"key": "a"}}] * 26)
    out = await call(rt, "act", steps=[{"tool": "navigate", "args": {"url": "http://169.254.169.254/"}},
                                       {"tool": "navigate", "args": {"url": site}}])
    assert "FAILED navigate" in out and "skipped" in out


async def test_act_steps_still_hit_the_url_guard_and_failed_steps_are_not_recorded(auto):
    rt, _ = auto
    await call(rt, "act", steps=[{"tool": "navigate", "args": {"url": "http://169.254.169.254/"}}])
    assert not any(e["tool"] == "navigate" for e in rt.recorder.events)


async def test_extract_table_formats(auto):
    rt, site = auto
    await call(rt, "navigate", url=site)
    md = await call(rt, "extract_table")
    assert "| Name | Qty |" in md and "Apple" in md and "Pear \\| x" in md
    assert "Name,Qty" in await call(rt, "extract_table", format="csv")
    assert '"Qty": "5"' in await call(rt, "extract_table", format="json")
    dup = await call(rt, "extract_table", index=2, format="json")
    assert '"A": "1"' in dup and '"A_2": "2"' in dup and '"C": ""' in dup
    with pytest.raises(ToolError):
        await call(rt, "extract_table", index=9)
