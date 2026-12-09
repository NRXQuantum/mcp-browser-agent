"""Core tools: always enabled. Minimal, low-blast-radius set needed to browse at all."""
import re
from typing import Literal

from mcp.server.fastmcp.utilities.types import Image

from ..plugins import tool
from ..runtime import ToolError

SNAPSHOT_JS = """(max) => {
 const sel='a[href],button,input,select,textarea,summary,[role=button],[role=link],[role=checkbox],[role=tab],[role=menuitem],[role=textbox],[role=combobox],[onclick],[contenteditable=""],[contenteditable=true]';
 const root=document.documentElement; let n=parseInt(root.dataset.mbaN||'0'); const out=[];
 for (const el of document.querySelectorAll(sel)) {
  const r=el.getBoundingClientRect(), cs=getComputedStyle(el);
  if (r.width<2||r.height<2||cs.visibility==='hidden'||cs.display==='none') continue;
  let ref=el.getAttribute('data-mba-ref'); if(!ref){ref=String(++n); el.setAttribute('data-mba-ref',ref);}
  const t=(el.type||'').toLowerCase(), ac=(el.autocomplete||'').toLowerCase();
  const hay=((el.name||'')+' '+(el.id||'')).toLowerCase();
  const sens=t==='password'||/cc-|card|cvv|cvc|iban|ssn|otp/.test(ac+' '+hay);
  const name=(el.getAttribute('aria-label')||el.innerText||el.placeholder||el.title||el.alt||(t==='submit'||t==='button'?el.value:'')||el.name||'').trim().replace(/\\s+/g,' ').slice(0,80);
  out.push({ref,tag:el.tagName.toLowerCase(),role:el.getAttribute('role')||'',type:t,name,
   href:el.tagName==='A'?(el.href||'').slice(0,160):undefined, value:(sens||!('value' in el)||t==='file')?undefined:String(el.value||'').slice(0,60),
   sensitive:sens||undefined, checked:el.checked||undefined, disabled:el.disabled||undefined,
   inView:r.bottom>0&&r.top<innerHeight&&r.right>0&&r.left<innerWidth});
  if(out.length>=max) break;
 }
 root.dataset.mbaN=String(n);
 return {title:document.title, text:(document.body?document.body.innerText:'').slice(0,6000), els:out,
   scroll:{y:Math.round(scrollY),h:document.documentElement.scrollHeight,vh:innerHeight}};
}"""

PAY_WORDS = re.compile(r"\b(pay|buy now|purchase|place order|complete order|confirm payment|checkout|"
                       r"delete account|donate|subscribe|transfer|send money|withdraw)\b", re.I)


def _search_query(url: str) -> tuple[str, str] | None:
    """Return (engine, query) for a known search-results URL, including Google's /sorry redirect."""
    from urllib.parse import parse_qs, unquote, urlparse
    u = urlparse(url)
    host = (u.hostname or "").lower()
    params = parse_qs(u.query)
    q = (params.get("q") or params.get("text") or [None])[0]
    if u.path.startswith("/sorry"):
        cont = (params.get("continue") or [None])[0]
        if cont:
            cu = urlparse(unquote(cont))
            q = (parse_qs(cu.query).get("q") or [q])[0] or q
    if not q:
        return None
    if host == "google.com" or host.startswith("www.google.") or host.startswith("google."):
        return "google", q
    if host in ("bing.com", "www.bing.com"):
        return "bing", q
    if host in ("duckduckgo.com", "www.duckduckgo.com"):
        return "duckduckgo", q
    if host == "search.brave.com":
        return "brave", q
    if host == "yandex.com" or host.endswith(".yandex.com"):
        return "yandex", q
    if host in ("startpage.com", "www.startpage.com"):
        return "startpage", q
    if host in ("ecosia.org", "www.ecosia.org"):
        return "ecosia", q
    return None


@tool(group="core", scope="browser.navigate", risk="medium", core=True,
      security="Hard URL guard (scheme/SSRF/private IP) + domain policy: SAFE mode asks for unknown domains.")
async def navigate(ctx, url: str) -> str:
    """Open a URL (http/https only) in the current tab."""
    if "://" not in url and not url.startswith("about:"):
        url = "https://" + url
    await ctx.check_url(url)
    page = await ctx.page()
    resp = await ctx.browser.goto(page, url, wait_until="domcontentloaded")
    await ctx.browser.verify_page(page)
    from ..verification import detect
    found = await detect(page)
    if found:
        b = ctx.browser
        info = _search_query(page.url)
        fallback = (b.s.search_fallback_engine or "duckduckgo").lower()
        if info and b.s.search_fallback and info[0] != fallback and fallback in b.search_engines:
            b.rt.audit.write("search_fallback", from_engine=info[0], to_engine=fallback,
                             reason=found["kind"], via="navigate")
            result = await search(ctx, info[1], engine=fallback)
            return f"{info[0]} showed a human-verification page; retried the query on {fallback} instead. {result}"
    return f"Loaded {page.url} (status {resp.status if resp else '?'}). Title: {ctx.wrap(await page.title(), 'title')}"


@tool(group="core", scope="browser.navigate", core=True, security="Reloads the current page; same request guard applies.")
async def reload(ctx, hard: bool = False) -> str:
    """Reload (refresh) the page. hard=True bypasses the HTTP cache."""
    page = await ctx.page()
    if hard:
        cdp = await ctx.browser.context.new_cdp_session(page)
        try:
            await cdp.send("Network.setCacheDisabled", {"cacheDisabled": True})
            async with ctx.browser.natural_navigation():
                await page.reload(wait_until="domcontentloaded", timeout=ctx.settings.page_timeout_ms)
            await cdp.send("Network.setCacheDisabled", {"cacheDisabled": False})
        finally:
            await cdp.detach()
    else:
        async with ctx.browser.natural_navigation():
            await page.reload(wait_until="domcontentloaded", timeout=ctx.settings.page_timeout_ms)
    return f"Reloaded {page.url}"


@tool(group="core", scope="browser.navigate", core=True, security="History navigation; target URL re-checked by the request guard.")
async def go_back(ctx) -> str:
    """Navigate back in history."""
    page = await ctx.page()
    async with ctx.browser.natural_navigation():
        r = await page.go_back(wait_until="domcontentloaded", timeout=ctx.settings.page_timeout_ms)
    return f"Now at {page.url}" if r else "No previous page."


@tool(group="core", scope="browser.navigate", core=True, security="History navigation; target URL re-checked by the request guard.")
async def go_forward(ctx) -> str:
    """Navigate forward in history."""
    page = await ctx.page()
    async with ctx.browser.natural_navigation():
        r = await page.go_forward(wait_until="domcontentloaded", timeout=ctx.settings.page_timeout_ms)
    return f"Now at {page.url}" if r else "No next page."


@tool(group="core", scope="browser.navigate", core=True, security="Stops loading only.")
async def stop_loading(ctx) -> str:
    """Stop the current page load."""
    page = await ctx.page()
    await page.evaluate("window.stop()")
    return "Stopped."


@tool(group="core", scope="browser.read", core=True,
      security="Output is page-controlled, so it is fenced as untrusted and scanned for injection phrases. Password/card values are never returned.")
async def snapshot(ctx, max_elements: int = 80) -> str:
    """Page title, visible text and numbered interactive elements. Use `ref` numbers with click/type_text."""
    page = await ctx.page()
    d = await page.evaluate(SNAPSHOT_JS, max(1, min(max_elements, 300)))
    lines = [f"title: {d['title']}", f"scroll: y={d['scroll']['y']} of {d['scroll']['h']} (viewport {d['scroll']['vh']})",
             "--- elements (ref | tag/type | name | extra) ---"]
    for e in d["els"]:
        extra = " ".join(f"{k}={v}" for k, v in e.items()
                         if k in ("href", "value", "sensitive", "checked", "disabled") and v is not None)
        lines.append(f"[{e['ref']}] {e['tag']}{'/' + e['type'] if e['type'] else ''}{'/' + e['role'] if e['role'] else ''}"
                     f" | {e['name']} | {extra}{'' if e['inView'] else ' (offscreen)'}")
    lines += ["--- visible text ---", d["text"]]
    return f"url: {page.url}\n" + ctx.wrap("\n".join(lines), page.url)


@tool(group="core", scope="browser.read", core=True, security="Screenshots may show sensitive on-screen data; returned only to the connected agent.")
async def screenshot(ctx, full_page: bool = False, ref: str = "") -> Image:
    """PNG screenshot of the viewport, the full page, or one element (ref)."""
    page = await ctx.page()
    if ref:
        loc = await ctx.browser.locator(page, ref=ref)
        data = await loc.screenshot()
    else:
        data = await page.screenshot(full_page=full_page)
    return Image(data=data, format="png")


async def _guard_element(ctx, info: dict, action: str, url: str) -> None:
    if info.get("password"):
        await ctx.confirm(f"{action} a PASSWORD field on {url}", risk="critical")
    elif info.get("payment") or info.get("hasPay") and info.get("submit"):
        await ctx.confirm(f"{action} a PAYMENT field/form on {url}", risk="critical")
    elif info.get("submit") and info.get("hasPw"):
        await ctx.confirm(f"Submit a login/password form on {url}", risk="high")
    elif info.get("file"):
        raise ToolError("file inputs are handled by the opt-in upload_file tool (sandbox files only)")
    elif PAY_WORDS.search(info.get("text", "")) and action == "Click":
        await ctx.confirm(f"Click a button that looks financial/destructive: {info['text']!r} on {url}", risk="high")
    elif ctx.is_sensitive_site(url) and action != "Click":
        await ctx.confirm(f"{action} on a sensitive-category site ({url})", risk="high")


@tool(group="core", scope="browser.input", risk="medium", core=True,
      security="Moves a real mouse pointer. SAFE mode asks before password/payment/financial-looking targets. Native file pickers are not reachable.")
async def click(ctx, ref: str = "", selector: str = "", x: float = -1, y: float = -1,
                button: Literal["left", "right", "middle"] = "left", double: bool = False) -> str:
    """Click an element (ref from snapshot, or CSS/text selector) or raw viewport coordinates x,y."""
    page = await ctx.page()
    count = 2 if double else 1
    if ref or selector:
        loc = await ctx.browser.locator(page, ref=ref or None, selector=selector or None)
        await _guard_element(ctx, await ctx.browser.info(loc), "Click", page.url)
        await ctx.browser.click_locator(page, loc, button, count)
    elif x >= 0 and y >= 0:
        await ctx.browser.click_at(page, x, y, button, count)
    else:
        raise ToolError("give ref, selector or x/y")
    await page.wait_for_timeout(300)
    return f"Clicked. Now at {page.url}"


@tool(group="core", scope="browser.input", risk="medium", core=True, secret_args=("text",),
      security="The text argument is masked in audit/live view unless the target is proven non-sensitive. Typing into password/payment fields needs approval in SAFE mode; use type_secret so secrets never pass through the model.")
async def type_text(ctx, text: str, ref: str = "", selector: str = "", clear: bool = True, submit: bool = False) -> str:
    """Type text (human-paced) into an element, or into the focused element if no ref/selector."""
    page = await ctx.page()
    if ref or selector:
        loc = await ctx.browser.locator(page, ref=ref or None, selector=selector or None)
        info = await ctx.browser.info(loc)
        await _guard_element(ctx, info, "Type into", page.url)
        await ctx.browser.click_locator(page, loc)
        if clear:
            await page.keyboard.press("ControlOrMeta+A")
            await page.keyboard.press("Delete")
    else:
        info = await page.evaluate("""() => { const el=document.activeElement||{}; const t=(el.type||'').toLowerCase();
            const hay=((el.name||'')+(el.id||'')+(el.autocomplete||'')).toLowerCase();
            return {password:t==='password', payment:/cc-|card|cvv|cvc|iban/.test(hay)}; }""")
        await _guard_element(ctx, info, "Type", page.url)
    secret = bool(info.get("password") or info.get("payment"))
    if not secret:
        ctx.reveal("text")
    await ctx.browser.type_text(page, text, secret=secret)
    if submit:
        await page.keyboard.press("Enter")
    return f"Typed {len(text)} characters."


@tool(group="core", scope="browser.input", risk="medium", core=True,
      security="Single key or chord (e.g. Enter, Control+L). Same page sandbox; no OS-level keystrokes.")
async def press_key(ctx, key: str) -> str:
    """Press a key or combo, e.g. 'Enter', 'Tab', 'ControlOrMeta+A', 'PageDown'."""
    page = await ctx.page()
    ctx.emit({"t": "keys", "text": f"⌨ {key}", "secret": False})
    await page.keyboard.press(key)
    return f"Pressed {key}."


@tool(group="core", scope="browser.input", core=True, security="Scrolling only.")
async def scroll(ctx, direction: Literal["up", "down", "left", "right", "top", "bottom"] = "down", amount: int = 600) -> str:
    """Scroll the page by `amount` pixels (or to top/bottom)."""
    page = await ctx.page()
    if direction == "top":
        await page.evaluate("window.scrollTo(0,0)")
    elif direction == "bottom":
        await page.evaluate("window.scrollTo(0,document.documentElement.scrollHeight)")
    else:
        dx = {"left": -amount, "right": amount}.get(direction, 0)
        dy = {"up": -amount, "down": amount}.get(direction, 0)
        await page.mouse.move(*ctx.browser.cursor)
        await page.mouse.wheel(dx, dy)
    await page.wait_for_timeout(200)
    return f"Scrolled {direction}."


@tool(group="core", scope="browser.input", core=True, security="Hover only; may reveal menus.")
async def hover(ctx, ref: str = "", selector: str = "") -> str:
    """Move the pointer over an element."""
    page = await ctx.page()
    loc = await ctx.browser.locator(page, ref=ref or None, selector=selector or None)
    await loc.scroll_into_view_if_needed(timeout=5000)
    box = await loc.bounding_box()
    await ctx.browser.move_mouse(page, box["x"] + box["width"] / 2, box["y"] + box["height"] / 2, box["width"])
    return "Hovered."


@tool(group="core", scope="browser.read", core=True, security="Waits only (max 30s each).")
async def wait_for(ctx, selector: str = "", text: str = "", seconds: float = 0,
                   state: Literal["", "load", "domcontentloaded", "networkidle"] = "", timeout: float = 15) -> str:
    """Wait for a selector, visible text, a load state, or a fixed number of seconds (max 30)."""
    page = await ctx.page()
    ms = int(min(timeout, 30) * 1000)
    if selector:
        await page.locator(selector).first.wait_for(timeout=ms)
    if text:
        await page.get_by_text(text).first.wait_for(timeout=ms)
    if state:
        await page.wait_for_load_state(state, timeout=ms)
    if seconds:
        await page.wait_for_timeout(int(min(seconds, 30) * 1000))
    return "Done waiting."


@tool(group="core", scope="browser.read", core=True, security="Page text is untrusted; fenced and scanned.")
async def get_text(ctx, ref: str = "", selector: str = "") -> str:
    """Visible text of the page or of one element."""
    page = await ctx.page()
    if ref or selector:
        loc = await ctx.browser.locator(page, ref=ref or None, selector=selector or None)
        t = await loc.inner_text()
    else:
        t = await page.inner_text("body")
    return ctx.wrap(t, page.url)


@tool(group="core", scope="tabs.read", core=True, security="Lists tab URLs (secrets in query strings are redacted).")
async def list_tabs(ctx) -> list:
    """List open tabs."""
    return ctx.browser.tab_info()


@tool(group="core", scope="tabs.write", risk="medium", core=True, security="Opens a tab; URL goes through the same guard/policy.")
async def new_tab(ctx, url: str = "about:blank") -> str:
    """Open a new tab, optionally at a URL."""
    if url != "about:blank":
        await ctx.check_url(url if "://" in url else "https://" + url)
    page = await ctx.browser.context.new_page()
    if url != "about:blank":
        target = url if "://" in url else "https://" + url
        await ctx.browser.goto(page, target, wait_until="domcontentloaded")
        await ctx.browser.verify_page(page)
    return f"Opened tab {ctx.browser.pages.index(page)}"


@tool(group="core", scope="tabs.write", core=True, security="Switches the active tab.")
async def switch_tab(ctx, index: int) -> str:
    """Make tab `index` active."""
    try:
        await ctx.browser.switch_tab(index)
    except ValueError as e:
        raise ToolError(str(e))
    return f"Active tab: {index}"


@tool(group="core", scope="tabs.write", core=True, security="Closes a tab (not the last one).")
async def close_tab(ctx, index: int = -1) -> str:
    """Close tab `index` (default: active)."""
    b = ctx.browser
    i = b.active if index < 0 else index
    if len(b.pages) <= 1:
        raise ToolError("won't close the last tab")
    await b.pages[i].close()
    return "Closed."


@tool(group="core", scope="browser.navigate", risk="medium", core=True,
      security="Builds a search URL from a fixed https template; query is URL-encoded. Domain policy applies to the engine host.")
async def search(ctx, query: str, engine: str = "") -> str:
    """Web search with the current engine (or a named one: duckduckgo, google, bing, brave, yandex, startpage...)."""
    from urllib.parse import quote_plus
    from ..verification import detect
    b = ctx.browser
    name = (engine or b.engine).lower()
    if name not in b.search_engines:
        raise ToolError(f"unknown engine {name!r}; known: {sorted(b.search_engines)}")
    names = [name]
    fallback = (b.s.search_fallback_engine or "duckduckgo").lower()
    if b.s.search_fallback and fallback != name and fallback in b.search_engines:
        names.append(fallback)
    challenge = None
    for i, engine_name in enumerate(names):
        url = b.search_engines[engine_name].format(query=quote_plus(query[:500]))
        await ctx.check_url(url)
        page = await ctx.page()
        await b.goto(page, url, wait_until="domcontentloaded")
        await ctx.browser.verify_page(page)
        found = await detect(page)
        if not found:
            if engine_name != name:
                b.rt.audit.write("search_fallback", from_engine=name, to_engine=engine_name, reason=challenge or "challenge")
                return (f"{name} showed a human-verification page; searched {engine_name} for {query!r} instead. "
                        f"Now at {page.url}. Use snapshot to read results.")
            return f"Searched {engine_name} for {query!r}. Now at {page.url}. Use snapshot to read results."
        challenge = found["kind"]
        if i + 1 < len(names):
            continue
        return (f"{engine_name} returned a human-verification page ({challenge}). The agent never solves CAPTCHAs; "
                f"complete it in the live view or choose another engine. Now at {page.url}.")
    return f"No search engine was available for {query!r}."


@tool(group="core", scope="meta.read", core=True, security="Read-only listing of tools and their state.")
async def list_tools(ctx) -> list:
    """All tools with group, risk, scope and whether each is enabled."""
    return [{"name": s.name, "group": s.group, "risk": s.risk, "scope": s.scope, "enabled": ctx.rt.registry.is_enabled(s)}
            for s in sorted(ctx.rt.registry.specs.values(), key=lambda s: (s.group, s.name))]


@tool(group="core", scope="meta.request", risk="medium", core=True,
      security="Only ASKS. A human must approve in the live view (SAFE mode). Plugin code from the plugins dir can never be enabled this way; only hash-approval by the user does that.")
async def request_tool_enable(ctx, name: str, reason: str) -> str:
    """Ask the user to enable an optional tool or group (see list_tools). Returns after the user decides."""
    reg = ctx.rt.registry
    specs = [s for s in reg.specs.values() if s.name == name or s.group == name]
    if not specs:
        raise ToolError("unknown tool or group")
    if all(reg.is_enabled(s) for s in specs):
        return "Already enabled."
    if any(s.source != "builtin" and s.name not in ctx.rt.state.data["enabled_tools"] and
           s.group not in ctx.rt.state.data["enabled_groups"] for s in specs):
        raise ToolError("plugin tools must be approved by the user through the CLI/live view, not requested by the agent")
    risk = max((s.risk for s in specs), key=lambda r: ("low", "medium", "high", "critical").index(r))
    # Enabling requires a human even in TRUSTED mode only for high/critical risk groups' *first* use? No: in TRUSTED the
    # user already accepted full control, so we enable without a prompt but we always audit.
    if ctx.mode == "safe":
        await ctx.rt.approvals.request("tool", f"Enable tool/group {name!r}? Reason: {reason[:200]}", risk=risk,
                                       details={"tools": [s.name for s in specs],
                                                "security": {s.name: s.security for s in specs}})
    reg.enable(name)
    ctx.rt.on_tools_changed()
    ctx.rt.audit.write("tool_enabled", name=name, via="agent_request", mode=ctx.mode)
    return f"Enabled {name}. Re-list the tools to see them."


@tool(group="core", scope="meta.read", core=True, security="Read-only status.")
async def get_status(ctx) -> dict:
    """Mode, kill-switch/pause/takeover state, URL and tabs. Poll this when told the user has control."""
    rt = ctx.rt
    return {**rt.snapshot(), "url": ctx.browser.current_url_hint(), "tabs": ctx.browser.tab_info(),
            "search_engine": ctx.browser.engine}


@tool(group="core", scope="meta.read", core=True, wait_human=False,
      security="Read-only. Reports whether a CAPTCHA/human-check is waiting for the USER; the agent can never solve it.")
async def check_verification(ctx, wait_seconds: float = 0) -> dict:
    """Report whether a human-verification challenge (CAPTCHA, 'are you human?') is showing.

    If so, the USER is solving it in the live view: do not try to solve or bypass it. wait_seconds (max 120) waits for
    the user to finish."""
    import asyncio
    rt = ctx.rt
    end = asyncio.get_running_loop().time() + max(0.0, min(float(wait_seconds), 120.0))
    while rt.verification and not rt.killed and asyncio.get_running_loop().time() < end:
        await asyncio.sleep(0.5)
    v = rt.verification
    return {"verification_needed": bool(v), "challenge": v, "assist_enabled": rt.human_verification_enabled,
            "advice": ("The user has been alerted and is solving it. Wait and poll again; never attempt to solve it." if v
                       else "No challenge detected.")}
