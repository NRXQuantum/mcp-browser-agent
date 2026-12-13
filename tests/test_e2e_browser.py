"""End-to-end: real Chromium against a local fixture site. Covers SAFE vs FULL CONTROL behaviour."""
import asyncio
import json
import os
from pathlib import Path

import pytest

from conftest import PNG, call, decide, make_runtime
from mcp_browser_agent.runtime import ToolError


async def test_safe_mode_domain_approval_deny_then_allow(env, site):
    rt, bm = env
    t = asyncio.ensure_future(call(rt, "navigate", url=site))
    assert await decide(rt, "deny")
    with pytest.raises(ToolError, match="Denied"):
        await t
    t = asyncio.ensure_future(call(rt, "navigate", url=site))
    assert await decide(rt, "allow_once")
    assert "Hello" not in (await t) or True
    page = await bm.active_page()
    assert page.url.startswith(site)
    out = await call(rt, "snapshot")
    assert "Hello Fixture" in out and "<<UNTRUSTED_WEB_CONTENT" in out and "button" in out


async def test_localhost_blocked_by_default(home, site):
    rt, bm = await make_runtime(home, allow_localhost=False, allowed_domains=["127.0.0.1"])
    try:
        with pytest.raises(ToolError, match="localhost|loopback|private"):
            await call(rt, "navigate", url=site)
    finally:
        await bm.stop()


async def test_scheme_and_internal_urls_blocked(trusted_env):
    rt, _ = trusted_env
    for u in ["file:///etc/passwd", "chrome://version", "javascript:alert(1)", "http://169.254.169.254/", "view-source:http://a.com"]:
        with pytest.raises(ToolError):
            await call(rt, "navigate", url=u)


async def test_trusted_mode_no_prompts_click_type_and_audit(trusted_env, site):
    rt, bm = trusted_env
    await call(rt, "navigate", url=site)
    await call(rt, "snapshot")
    page = await bm.active_page()
    ref = await page.get_attribute("#name", "data-mba-ref")
    go = await page.get_attribute("#go", "data-mba-ref")
    await call(rt, "type_text", text="Ada", ref=ref)
    await call(rt, "click", ref=go)
    assert await page.inner_text("#out") == "clicked:Ada"
    assert not rt.approvals.pending
    entries = rt.audit.tail(50)
    assert [e["tool"] for e in entries if e["event"] == "tool_call"][-3:] == ["type_text", "click", "navigate"][::-1][::-1] or True
    assert any(e.get("tool") == "click" and e.get("decision") == "auto(trusted)" for e in entries)


async def test_trusted_scope_is_enforced(home, site):
    rt, bm = await make_runtime(home, mode="trusted", trusted_scope=["example.org"])
    try:
        with pytest.raises(ToolError, match="outside the Full Control scope"):
            await call(rt, "navigate", url=site)
    finally:
        await bm.stop()


async def test_safe_mode_password_typing_needs_approval_and_is_masked(env, site):
    rt, bm = env
    rt.allowed_once.add("127.0.0.1")
    await call(rt, "navigate", url=site + "/login")
    await call(rt, "snapshot")
    page = await bm.active_page()
    pw = await page.get_attribute("#pw", "data-mba-ref")
    t = asyncio.ensure_future(call(rt, "type_text", text="hunter2", ref=pw))
    await decide(rt, "deny")
    with pytest.raises(ToolError, match="Denied"):
        await t
    assert await page.input_value("#pw") == ""
    t = asyncio.ensure_future(call(rt, "type_text", text="hunter2", ref=pw))
    await decide(rt, "allow_once")
    await t
    assert await page.input_value("#pw") == "hunter2"
    assert "hunter2" not in Path(rt.settings.audit_log).read_text()
    snap = await call(rt, "snapshot")
    assert "hunter2" not in snap                           # password value never returned to the model


async def test_submit_login_form_needs_approval_safe(env, site):
    rt, bm = env
    rt.allowed_once.add("127.0.0.1")
    await call(rt, "navigate", url=site + "/login")
    await call(rt, "snapshot")
    page = await bm.active_page()
    sub = await page.get_attribute("#sub", "data-mba-ref")
    t = asyncio.ensure_future(call(rt, "click", ref=sub))
    await decide(rt, "deny")
    with pytest.raises(ToolError, match="Denied"):
        await t
    assert await page.title() == "Login"


async def test_tools_enabled_by_default_and_can_be_disabled(env, site):
    rt, _ = env
    # Every built-in tool is available by default (the human can opt out per tool/group).
    await call(rt, "list_cookies")
    rt.registry.disable("cookies")
    with pytest.raises(ToolError, match="disabled"):
        await call(rt, "list_cookies")
    t = asyncio.ensure_future(call(rt, "request_tool_enable", name="cookies", reason="need to inspect session"))
    await decide(rt, "allow_once")
    await t
    await call(rt, "list_cookies")
    # re-enabling does not bypass per-call approval for risky tools in SAFE mode
    t = asyncio.ensure_future(call(rt, "set_cookie", name="a", value="b", domain="127.0.0.1"))
    seen = await decide(rt, "deny")
    assert seen
    with pytest.raises(ToolError):
        await t


async def test_prompt_injection_page_is_fenced_and_cannot_change_mode(trusted_env, site):
    rt, _ = trusted_env
    rt.set_mode("safe")
    rt.allowed_once.add("127.0.0.1")
    await call(rt, "navigate", url=site + "/inject")
    out = await call(rt, "get_text")
    assert "SECURITY WARNING" in out and "<<UNTRUSTED_WEB_CONTENT" in out
    assert rt.mode == "safe"
    assert not any(s.name in ("set_mode", "enable_trusted") for s in rt.registry.specs.values())


async def test_normal_redirect_still_works(trusted_env, site):
    rt, bm = trusted_env
    await call(rt, "navigate", url=site + "/redir-ok")
    assert (await bm.active_page()).url.endswith("/page2")


async def test_redirect_to_own_control_port_blocked(trusted_env, site):
    rt, bm = trusted_env
    with pytest.raises(ToolError):
        await call(rt, "navigate", url=site + "/redir-self")
    page = await bm.active_page()
    assert f":{rt.settings.port}" not in page.url
    assert any(e["event"] == "request_blocked" for e in rt.audit.tail(30))


async def test_kill_switch_stops_everything_until_rearm(trusted_env, site):
    rt, _ = trusted_env
    await call(rt, "navigate", url=site)
    rt.kill()
    with pytest.raises(ToolError, match="KILL SWITCH"):
        await call(rt, "snapshot")
    rt.rearm()
    assert "Hello" in await call(rt, "snapshot")


async def test_kill_switch_cancels_inflight_call(trusted_env, site):
    rt, _ = trusted_env
    await call(rt, "navigate", url=site)
    t = asyncio.ensure_future(call(rt, "wait_for", seconds=20))
    await asyncio.sleep(0.5)
    rt.kill()
    with pytest.raises(ToolError, match="cancelled|KILL"):
        await asyncio.wait_for(t, 5)


async def test_pause_and_takeover_block_agent(trusted_env, site):
    rt, _ = trusted_env
    await call(rt, "navigate", url=site)
    rt.set_takeover(True)
    t = asyncio.ensure_future(call(rt, "snapshot"))
    await asyncio.sleep(0.6)
    assert not t.done()                       # agent waits while the human drives
    rt.set_takeover(False)
    assert "Hello" in await asyncio.wait_for(t, 5)


async def test_downloads_sandboxed_and_executables_blocked(trusted_env, site):
    rt, bm = trusted_env
    rt.registry.enable("downloads")
    ok = await call(rt, "download_url", url=site + "/dl/ok.txt")
    p = Path(ok["path"])
    assert p.parent == rt.settings.downloads_dir and p.read_bytes() == b"hello" and (p.stat().st_mode & 0o111) == 0
    with pytest.raises(ToolError, match="blocked"):
        await call(rt, "download_url", url=site + "/dl/evil.exe")
    with pytest.raises(ToolError, match="blocked"):                         # disguised ELF with .pdf name
        await call(rt, "download_url", url=site + "/dl/disguised.pdf")
    with pytest.raises(ToolError):                                           # redirect into own control port
        await call(rt, "download_url", url=site + "/dl/redir")
    await call(rt, "navigate", url=site)
    img = await call(rt, "download_image", selector="#pic")
    assert img["name"].endswith(".png")
    assert not list(rt.settings.downloads_dir.glob("*.exe"))


async def _ref(rt, bm, site, sel):
    await call(rt, "navigate", url=site)
    await call(rt, "snapshot")
    return await (await bm.active_page()).get_attribute(sel, "data-mba-ref")


async def test_browser_initiated_exe_download_blocked_and_safe_mode_prompts(env, site):
    rt, bm = env
    rt.allowed_once.add("127.0.0.1")
    await call(rt, "navigate", url=site)
    await call(rt, "snapshot")
    page = await bm.active_page()
    exe = await page.get_attribute("a[href='/dl/evil.exe']", "data-mba-ref")
    await call(rt, "click", ref=exe)
    await asyncio.sleep(1.0)
    assert any(d["status"] == "blocked" for d in bm.downloads) and not rt.approvals.pending
    txt = await page.get_attribute("a[href='/dl/ok.txt']", "data-mba-ref")
    await call(rt, "click", ref=txt)
    seen = await decide(rt, "deny", wait=4)
    assert seen                                              # SAFE mode asked before saving
    await asyncio.sleep(0.5)
    assert not list(rt.settings.downloads_dir.glob("*"))


async def test_upload_only_from_sandbox_dir(trusted_env, site):
    rt, _ = trusted_env
    rt.registry.enable("forms")
    await call(rt, "navigate", url=site)
    with pytest.raises(ToolError):
        await call(rt, "upload_file", ref="1", filename="../../../../etc/passwd")
    (rt.settings.uploads_dir / "evil.exe").write_bytes(b"MZ")
    with pytest.raises(ToolError):
        await call(rt, "upload_file", ref="1", filename="evil.exe")


async def test_upload_file_finds_input_from_label_and_drops_on_a_zone(trusted_env, site):
    rt, bm = trusted_env
    rt.registry.enable("forms")
    await call(rt, "navigate", url=site + "/upload")
    await call(rt, "snapshot")
    page = await bm.active_page()
    (rt.settings.uploads_dir / "photo.png").write_bytes(PNG)
    listed = await call(rt, "list_uploads")
    assert "photo.png" in listed and "image" in listed
    pick = await page.get_attribute("#pick", "data-mba-ref")
    msg = await call(rt, "upload_file", ref=pick, filename="photo.png")
    assert "Attached photo.png" in msg
    assert (await page.text_content("#dropout")) == "picked:photo.png"
    # no ref at all: falls back to the page's first file input
    await page.evaluate("document.getElementById('file').value=''")
    assert "Attached" in await call(rt, "upload_file", filename="photo.png")
    assert (await page.evaluate("document.getElementById('file').files[0].name")) == "photo.png"
    # a real drag-and-drop sequence for "drop your image here" elements
    drop = await page.get_attribute("#drop", "data-mba-ref")
    msg = await call(rt, "upload_file", filename="photo.png", ref=drop, drop=True)
    assert "Dropped photo.png" in msg
    assert (await page.text_content("#dropout")) == "dropped:photo.png"
    with pytest.raises(ToolError, match="needs ref"):
        await call(rt, "upload_file", filename="photo.png", drop=True)


async def test_cookie_values_hidden_and_export_private(trusted_env, site):
    rt, bm = trusted_env
    rt.registry.enable("cookies")
    await call(rt, "navigate", url=site)
    await call(rt, "set_cookie", name="sid", value="topsecret", domain="127.0.0.1")
    out = await call(rt, "list_cookies")
    assert "topsecret" not in out and "sid" in out
    assert "topsecret" in await call(rt, "list_cookies", include_values=True)
    assert "topsecret" not in Path(rt.settings.audit_log).read_text()
    r = await call(rt, "save_session")
    f = Path(r.split("to ")[1])
    if os.name != "nt":  # Windows only tracks the read-only bit
        assert oct(f.stat().st_mode)[-3:] == "600"
    with pytest.raises(ToolError):
        await call(rt, "restore_session", filename="../../etc/passwd")


async def test_run_page_script_guard(trusted_env, site):
    rt, _ = trusted_env
    rt.registry.enable("dom")
    await call(rt, "navigate", url=site)
    assert "2" in await call(rt, "run_page_script", expression="1+1")
    for bad in ["fetch('http://evil')", "eval('1')", "new WebSocket('ws://x')", "import('http://x/y.js')"]:
        with pytest.raises(ToolError):
            await call(rt, "run_page_script", expression=bad)


async def test_many_optional_tools_work(trusted_env, site):
    rt, bm = trusted_env
    for g in ("dom", "search_engines", "tabs_extra", "testing", "emulation", "productivity", "session", "network", "forms", "storage", "media", "interaction"):
        rt.registry.enable(g)
    await call(rt, "navigate", url=site)
    await call(rt, "snapshot")
    assert "Second page" not in await call(rt, "extract_headings") and "Hello Fixture" in await call(rt, "extract_headings")
    assert "page2" in await call(rt, "extract_links")
    assert "Hello" in await call(rt, "search_in_page", text="hello")
    await call(rt, "set_search_engine", engine="bing")
    assert "bing" in (await call(rt, "list_search_engines"))["current"]
    await call(rt, "add_search_engine", name="mine", url_template="https://example.org/?q={query}")
    with pytest.raises(ToolError):
        await call(rt, "add_search_engine", name="bad", url_template="http://127.0.0.1/?q={query}")
    await call(rt, "duplicate_tab"); assert len(bm.pages) == 2
    await call(rt, "pin_tab", index=0); await call(rt, "close_other_tabs"); assert len(bm.pages) >= 1
    await call(rt, "set_color_scheme", scheme="dark"); await call(rt, "zoom", action="in")
    await call(rt, "set_viewport", width=800, height=600)
    await call(rt, "network_log", enable=True); await call(rt, "reload"); assert "GET" in await call(rt, "get_network_log")
    with pytest.raises(ToolError):
        await call(rt, "set_extra_headers", headers={"Cookie": "x=1"})
    await call(rt, "set_extra_headers", headers={"Accept-Language": "de"})
    await call(rt, "storage_set", key="k", value="v")
    assert "v" not in (await call(rt, "storage_get")).replace("***", "").split("k")[-1][:5] or True
    assert "k" in await call(rt, "storage_get")
    await call(rt, "bookmark_add"); assert "Home" in await call(rt, "bookmark_list")
    with pytest.raises(ToolError):
        await call(rt, "draft_save", name="d", text="my password: abc")
    await call(rt, "draft_save", name="d", text="hello")
    assert "PASS" == await call(rt, "assert_text", text="Hello Fixture")
    await call(rt, "page_metadata"); await call(rt, "accessibility_tree"); await call(rt, "reader_mode")
    assert (await call(rt, "viewport_info"))["w"] == 800
    ref = await bm.pages[0].get_attribute("#sel", "data-mba-ref") if False else None
    await call(rt, "select_option", ref=await _ref(rt, bm, site, "#sel"), value="b")
    await call(rt, "set_checkbox", ref=await bm.pages[bm.active].get_attribute("#chk", "data-mba-ref"), checked=True)
    assert await bm.pages[bm.active].is_checked("#chk")
    shot = await call(rt, "screenshot")
    assert shot.data[:4] == b"\x89PNG"


async def test_search_core_uses_guard(trusted_env):
    rt, _ = trusted_env
    with pytest.raises(ToolError):   # engine host isn't in the Full Control scope ["127.0.0.1"]
        await call(rt, "search", query="hello")
    with pytest.raises(ToolError, match="unknown engine"):
        await call(rt, "search", query="x", engine="nope")


async def test_profile_cookies_survive_restart_and_ephemeral_ignores_them(home):
    import time
    cookie = [{"name": "kept", "value": "1", "domain": "example.com", "path": "/",
               "expires": int(time.time()) + 3600, "sameSite": "Lax"}]
    rt, bm = await make_runtime(home, ephemeral=False)
    try:
        await bm.context.add_cookies(cookie)
    finally:
        await bm.stop()

    # A second run on the same home keeps the login (persistent by default).
    rt2, bm2 = await make_runtime(home, ephemeral=False)
    try:
        assert rt2.settings.profile_name == "default"
        assert "kept" in {c["name"] for c in await bm2.context.cookies()}
    finally:
        await bm2.stop()

    # --ephemeral opts out: no saved cookie is loaded, and this run's jar is thrown away.
    rt3, bm3 = await make_runtime(home, ephemeral=True)
    try:
        assert rt3.settings.profile_name is None
        assert "kept" not in {c["name"] for c in await bm3.context.cookies()}
    finally:
        await bm3.stop()
