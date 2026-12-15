"""Core tools: always enabled. Minimal, low-blast-radius set needed to browse at all."""
import asyncio
import json
import re
import time
from typing import Literal

from mcp.server.fastmcp.utilities.types import Image
from playwright.async_api import TimeoutError as PlaywrightTimeout

from ..audit import redact_url
from ..plugins import tool
from ..runtime import ToolError
from ..snapshot import PAGE_STATE_JS, SNAPSHOT_JS


PAY_WORDS = re.compile(r"\b(pay|buy now|purchase|place order|complete order|confirm payment|checkout|"
                       r"delete account|donate|subscribe|transfer|send money|withdraw)\b", re.I)

# Resolves once the DOM has been quiet for `quiet` ms, or at `timeout` ms. Used by wait_until.
DOM_IDLE_JS = """async ([quiet, timeout]) => {
 let resolve, finished = false, a = 0;
 const finish = ok => { if (finished) return; finished = true; observer.disconnect(); clearTimeout(a); clearTimeout(b); resolve(ok); };
 const observer = new MutationObserver(() => { clearTimeout(a); a = setTimeout(() => finish(true), quiet); });
 observer.observe(document.documentElement, {subtree:true, childList:true, attributes:true, characterData:true});
 a = setTimeout(() => finish(true), quiet);
 const b = setTimeout(() => finish(false), timeout);
 await new Promise(r => { resolve = r; });
 return finished && !document.hidden;
}"""

# Text that is visible on screen OR exposed as an accessible name/placeholder/title/alt/value.
# Many real sites (Facebook's composer, icon buttons) put the label in an attribute instead of
# innerText, which is why a plain get_by_text("...") wait timed out.
TEXT_SEEN_JS = """(needle) => {
 const n = String(needle || '').toLowerCase();
 if (!n) return true;
 const vis = el => { try {
   const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
   return r.width > 1 && r.height > 1 && cs.visibility !== 'hidden' && cs.display !== 'none';
 } catch (e) { return false; } };
 const scan = root => {
   let txt = '';
   try { txt = (root.body ? root.body.innerText : (root.innerText || '')) || ''; } catch (e) {}
   if (txt.toLowerCase().includes(n)) return true;
   let els = [];
   try { els = [...root.querySelectorAll('[aria-label],[placeholder],[title],[alt],input,textarea')]; } catch (e) {}
   for (const el of els) {
     if (!vis(el)) continue;
     const vals = [el.getAttribute('aria-label'), el.getAttribute('placeholder'),
                   el.getAttribute('title'), el.getAttribute('alt')];
     const t = (el.type || '').toLowerCase();
     if ((el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') && t !== 'password') vals.push(el.value);
     for (const v of vals) if (v && String(v).toLowerCase().includes(n)) return true;
   }
   return false;
 };
 return scan(document);
}"""


async def _text_seen(page, needle: str) -> bool:
    """True if `needle` is visible in the page or any child frame (attribute labels included)."""
    deadline = time.monotonic() + 2.0
    for frame in page.frames:
        left = deadline - time.monotonic()
        if left <= 0.05:
            break
        try:
            if await asyncio.wait_for(frame.evaluate(TEXT_SEEN_JS, needle), left):
                return True
        except Exception:
            continue          # a frame can be mid-navigation or cross-origin; just retry later
    return False


async def _first_visible(loc, limit: int = 20):
    """Return (first visible locator, total matches), never trusting a hidden first duplicate."""
    try:
        n = await loc.count()
    except Exception:
        return loc, 1
    for i in range(min(n, limit)):
        item = loc.nth(i)
        try:
            if await item.is_visible():
                return item, n
        except Exception:
            continue
    return None, n


async def _selector_visible(page, selector: str):
    """The first visible match for a selector, or a corrective error the agent can act on."""
    chosen, total = await _first_visible(page.locator(selector))
    if chosen is None:
        if total == 0:
            raise ToolError(f"selector {selector!r} matched nothing on {page.url}; "
                            "take a fresh snapshot or check the selector")
        raise ToolError(f"selector {selector!r} matched {total} element(s) but none is visible "
                        f"on {page.url}; take a fresh snapshot or pick a visible match")
    return chosen


async def _wait_visible(page, selector: str, timeout_ms: int):
    """Wait for any visible match of `selector` (not just the first, hidden duplicate)."""
    deadline = time.monotonic() + max(1, timeout_ms) / 1000
    last_error = ""
    while True:
        try:
            item, _ = await _first_visible(page.locator(selector))
            if item is not None:
                return item
        except Exception as e:
            last_error = str(e)[:120]
            if any(x in last_error for x in ("Unexpected token", "Unknown engine", "not a valid selector")):
                raise ToolError(f"invalid selector {selector!r}: {last_error}") from None
        if time.monotonic() >= deadline:
            extra = f" ({last_error})" if last_error else ""
            raise ToolError(f"{selector!r} did not become visible within "
                            f"{max(1, timeout_ms) / 1000:g}s{extra}; now at {page.url}")
        await page.wait_for_timeout(100)


async def _fresh_snapshot(page, max_elements: int = 300) -> dict:
    """SNAPSHOT_JS with one retry when a navigation destroys the execution context."""
    try:
        return await page.evaluate(SNAPSHOT_JS, max_elements)
    except Exception as e:
        if "Execution context was destroyed" not in str(e) and "navigation" not in str(e).lower():
            raise
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=5000)
        except Exception:
            pass
        return await page.evaluate(SNAPSHOT_JS, max_elements)


READY_POLL_MS = 150
READY_LOAD_SETTLE_MS = 1500


async def _page_state(page) -> dict:
    """Best-effort visible state; never raises while a navigation replaces the document."""
    try:
        return await page.evaluate(PAGE_STATE_JS)
    except Exception:
        return {"readyState": "loading", "title": "", "textLen": 0, "text": "", "els": 0}


def _has_content(st: dict) -> bool:
    return bool(str(st.get("text") or "").strip()) or int(st.get("els") or 0) > 0


def _is_thin(d: dict) -> bool:
    return not str(d.get("text") or "").strip() and not d.get("els")


async def _wait_page_ready(page, deadline: float) -> tuple[str, dict, float]:
    """Wait until something is visible, then briefly for the document's load event.

    Returns (state, page_state, seconds_waited):
      complete - visible content exists and document.readyState == "complete"
      partial  - visible content exists but the document is still loading
      empty    - nothing visible appeared before the deadline
    """
    t0 = time.monotonic()
    st = await _page_state(page)
    while True:
        if _has_content(st):
            if st.get("readyState") == "complete":
                return "complete", st, time.monotonic() - t0
            left = min(READY_LOAD_SETTLE_MS / 1000, deadline - time.monotonic())
            if left > 0:
                try:
                    await page.wait_for_load_state("load", timeout=int(left * 1000))
                except Exception:
                    pass
                st = await _page_state(page)
            state = "complete" if st.get("readyState") == "complete" else "partial"
            return state, st, time.monotonic() - t0
        if time.monotonic() >= deadline:
            return "empty", st, time.monotonic() - t0
        await page.wait_for_timeout(READY_POLL_MS)
        st = await _page_state(page)


def _ready_report(ctx, url: str, resp, state: str, st: dict, waited: float, note: str = "") -> str:
    status = getattr(resp, "status", None)
    head = f"Loaded {url}" + (f" (status {status})" if status else "")
    head += (f". state: {state} (readyState={st.get('readyState') or '?'}, "
             f"waited {waited:.1f}s)")
    lines = [head]
    title = str(st.get("title") or "").strip()
    if title:
        lines.append(f"title: {ctx.wrap(title, 'page title')}")
    lines.append(f"content: {int(st.get('els') or 0)} interactive elements, "
                 f"{int(st.get('textLen') or 0)} chars of visible text")
    text = str(st.get("text") or "").strip()
    if text:
        lines.append("preview:\n" + ctx.wrap(text[:300], url))
    if note:
        lines.append(note)
    if state == "partial":
        lines.append("The page is still loading; use wait_until(idle_ms=...) or snapshot for the rest. "
                     "Do not send another navigate request.")
    elif state == "empty":
        lines.append("No readable content appeared yet, but the page may still be loading. Use snapshot later "
                     "or wait_until(text=..., timeout=...); do not send another navigate request.")
    return "\n".join(lines)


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
    """Open a URL (http/https only) in the current tab and report what is visible once it renders."""
    if "://" not in url and not url.startswith("about:"):
        url = "https://" + url
    await ctx.check_url(url)
    page = await ctx.page()
    before = page.url
    t0 = time.monotonic()
    # nav_timeout_ms is the hard limit for page operations; ready_timeout_ms is the shorter "open
    # and render something" limit. A server that accepts the connection but never answers must not
    # hold navigate for the full 30 s, so the request gets the render budget plus a small margin.
    render_deadline = t0 + ctx.settings.ready_wait_ms / 1000
    goto_timeout_ms = max(5000, min(ctx.settings.page_timeout_ms,
                                    ctx.settings.ready_wait_ms + 2000))
    try:
        resp = await ctx.browser.goto(page, url, wait_until="domcontentloaded",
                                      timeout=goto_timeout_ms)
    except PlaywrightTimeout:
        now = page.url
        if now.startswith(("http://", "https://")) and now != before and now != "about:blank":
            await ctx.browser.verify_page(page)
            st = await _page_state(page)
            await ctx.browser.verify_page(page)
            state = "empty" if not _has_content(st) else (
                "complete" if st.get("readyState") == "complete" else "partial")
            return _ready_report(ctx, now, None, state, st, time.monotonic() - t0,
                                 note=f"It did not finish loading within {goto_timeout_ms / 1000:.0f}s.")
        raise ToolError(f"navigate timed out after {goto_timeout_ms / 1000:.0f}s "
                        f"and the page is still {now}; the site may be unreachable or blocking") from None
    await ctx.browser.verify_page(page)
    state, st, waited = await _wait_page_ready(page, render_deadline)
    # A client-side redirect or a late navigation may have moved us while waiting; never return
    # content from a URL the hard guard has not re-checked.
    await ctx.browser.verify_page(page)
    ctx.rt.audit.write("page_ready", url=redact_url(page.url), state=state,
                       waited_ms=int(waited * 1000), text_len=int(st.get("textLen") or 0),
                       elements=int(st.get("els") or 0))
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
    return _ready_report(ctx, page.url, resp, state, st, waited)


@tool(group="core", scope="browser.navigate", core=True, security="Reloads the current page; same request guard applies.")
async def reload(ctx, hard: bool = False) -> str:
    """Reload (refresh) the page. hard=True bypasses the HTTP cache."""
    page = await ctx.page()
    try:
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
    except PlaywrightTimeout:
        if page.url.startswith(("http://", "https://")) and page.url != "about:blank":
            return f"Reloaded {page.url}, but it did not finish loading in time (still loading)."
        raise ToolError(f"reload timed out and the page is still {page.url}") from None
    return f"Reloaded {page.url}"


@tool(group="core", scope="browser.navigate", core=True, security="History navigation; target URL re-checked by the request guard.")
async def go_back(ctx) -> str:
    """Navigate back in history."""
    page = await ctx.page()
    before = page.url
    try:
        async with ctx.browser.natural_navigation():
            r = await page.go_back(wait_until="domcontentloaded", timeout=ctx.settings.page_timeout_ms)
    except PlaywrightTimeout:
        if page.url != before and page.url.startswith(("http://", "https://")):
            await ctx.browser.verify_page(page)
            return f"Now at {page.url} (the previous page is still loading)."
        raise ToolError("go_back timed out before the previous page loaded; try wait_until or reload") from None
    return f"Now at {page.url}" if r else "No previous page."


@tool(group="core", scope="browser.navigate", core=True, security="History navigation; target URL re-checked by the request guard.")
async def go_forward(ctx) -> str:
    """Navigate forward in history."""
    page = await ctx.page()
    before = page.url
    try:
        async with ctx.browser.natural_navigation():
            r = await page.go_forward(wait_until="domcontentloaded", timeout=ctx.settings.page_timeout_ms)
    except PlaywrightTimeout:
        if page.url != before and page.url.startswith(("http://", "https://")):
            await ctx.browser.verify_page(page)
            return f"Now at {page.url} (the next page is still loading)."
        raise ToolError("go_forward timed out before the next page loaded; try wait_until or reload") from None
    return f"Now at {page.url}" if r else "No next page."


@tool(group="core", scope="browser.navigate", core=True, security="Stops loading only.")
async def stop_loading(ctx) -> str:
    """Stop the current page load."""
    page = await ctx.page()
    await page.evaluate("window.stop()")
    return "Stopped."


def _short_label(e: dict) -> str:
    """tag/type, the shortest stable description of an element or signature."""
    return f"{e['tag']}{'/' + e['type'] if e.get('type') else ''}"


@tool(group="core", scope="browser.read", core=True,
      security="Output is page-controlled, so it is fenced as untrusted and scanned for injection phrases. Password/card values are never returned.")
async def snapshot(ctx, max_elements: int = 80,
                   mode: Literal["auto", "full", "compact", "diff"] = "auto") -> str:
    """Page title, visible text and numbered interactive elements (mode: auto, full, compact or diff). Use `ref` numbers with click/type_text.

    full = the complete listing, compact = a short listing, diff = only refs added or removed
    since the last snapshot of this document, auto = diff when safe, else compact.
    """
    page = await ctx.page()
    d = await _fresh_snapshot(page, 300)
    if _is_thin(d):
        # A client-rendered app can be briefly blank even after navigate's ready wait. Give it a
        # short bounded chance instead of returning an empty listing that invites another navigate.
        for delay in (300, 600):
            await page.wait_for_timeout(delay)
            try:
                d = await _fresh_snapshot(page, 300)
            except Exception:
                break
            if not _is_thin(d):
                break
    st = await _page_state(page)
    state = ("empty" if not _has_content(st)
             else "complete" if st.get("readyState") == "complete" else "partial")
    if state == "empty" and not _is_thin(d):
        state = "partial"          # snapshot beat the state probe to a just-rendered page
    ctx.browser.remember_refs(page, d["els"])
    els = d["els"]
    baseline = ctx.browser.snapshot_baseline(page) if mode in ("auto", "diff") else None
    lines: list[str] = []

    if mode == "full":
        for e in els[:max(1, min(max_elements, 300))]:
            extra = " ".join(f"{k}={v}" for k, v in e.items()
                             if k in ("href", "value", "sensitive", "checked", "disabled") and v is not None)
            lines.append(f"[{e['ref']}] {e['tag']}{'/' + e['type'] if e['type'] else ''}{'/' + e['role'] if e['role'] else ''}"
                         f" | {e['name']} | {extra}{'' if e['inView'] else ' (offscreen)'}")
        lines = [f"title: {d['title']}",
                 f"scroll: y={d['scroll']['y']} of {d['scroll']['h']} (viewport {d['scroll']['vh']})",
                 "--- elements (ref | tag/type | name | extra) ---", *lines,
                 "--- visible text ---", d["text"]]
    elif baseline is not None:
        current = {int(e["ref"]) for e in els if str(e.get("ref", "")).isdigit()}
        new = [e for e in els if str(e.get("ref", "")).isdigit() and int(e["ref"]) not in baseline]
        gone = sorted(baseline - current)
        sigs = ctx.browser.ref_signatures(page)
        lines = [f"title: {d['title']}",
                 f"{len(current)} interactive elements: +{len(new)} new, -{len(gone)} gone, "
                 f"{len(current & baseline)} unchanged (same refs)."]
        for e in new[:40]:
            lines.append(f"+ [{e['ref']}] {_short_label(e)} | {e['name']}")
        if len(new) > 40:
            lines.append(f"+ ... and {len(new) - 40} more new")
        for ref in gone[:10]:
            sig = sigs.get(ref) or {}
            lines.append(f"- [{ref}] {_short_label(sig) if sig.get('tag') else '?'} | {sig.get('name') or '?'}")
        if len(gone) > 10:
            lines.append(f"- ... and {len(gone) - 10} more gone")
    else:
        if mode == "diff":
            lines.append("(new document: compact listing instead of a diff)")
        limit = max(1, min(max_elements, 40))
        lines += [f"title: {d['title']}",
                  f"scroll: y={d['scroll']['y']} of {d['scroll']['h']} (viewport {d['scroll']['vh']})",
                  "--- elements (ref | tag/type | name) ---"]
        for e in els[:limit]:
            lines.append(f"[{e['ref']}] {_short_label(e)} | {e['name']}{'' if e['inView'] else ' (offscreen)'}")
        if len(els) > limit:
            lines.append(f"... and {len(els) - limit} more (use find_elements to filter)")
        text = d["text"] or ""
        lines += ["--- text ---", text[:800]]
        if len(text) > 800:
            lines.append("(text truncated; use get_text for the full page)")

    state_line = (f"state: {state} (readyState={st.get('readyState') or '?'}, "
                  f"{int(st.get('els') or 0)} interactive elements)")
    if state == "empty":
        hint = ("The page looks blank: no visible text or interactive element yet. It may still be loading; "
                "use wait_until(text=..., idle_ms=...) or wait_for(state='networkidle') instead of navigating again.")
        lines = [state_line, hint, *lines]
    else:
        lines = [state_line, *lines]
    body = "\n".join(lines)
    ctx.browser.remember_shown(page, els)
    return f"url: {page.url}\n" + ctx.wrap(body, page.url)


@tool(group="core", scope="browser.read", core=True, security="Screenshots may show sensitive on-screen data; returned only to the connected agent.")
async def screenshot(ctx, full_page: bool = False, ref: str = "", scale: float = 1.0,
                     x: float = -1, y: float = -1, width: int = 0, height: int = 0) -> Image:
    """PNG screenshot of the viewport, the full page, one element (ref), or a region.

    `scale` (0.1-1.0) shrinks the image to save tokens; `x,y,width,height` crop a region of the
    page (omit them for the whole viewport). `ref` wins over a region."""
    page = await ctx.page()

    async def grab():
        if ref:
            loc = await ctx.browser.locator(page, ref=ref)
            return await loc.screenshot()
        clip = None
        if width > 0 and height > 0:
            clip = {"x": max(0.0, x), "y": max(0.0, y),
                    "width": max(1, int(width)), "height": max(1, int(height))}
        return await page.screenshot(full_page=False if clip else full_page, clip=clip)
    try:
        data = await grab()
    except PlaywrightTimeout:
        # Heavy anti-bot pages occasionally miss the 30s compositor deadline; one short retry
        # after a settle is usually enough, and otherwise we return a clear next step.
        await page.wait_for_timeout(400)
        try:
            data = await grab()
        except PlaywrightTimeout:
            raise ToolError("screenshot timed out; the page is still painting. Try stop_loading, "
                            "wait_until, or a smaller region/scale.") from None
    scale = min(1.0, max(0.1, float(scale)))
    if scale < 0.999:
        try:
            from io import BytesIO

            from PIL import Image as PILImage
            im = PILImage.open(BytesIO(data))
            resample = getattr(getattr(PILImage, "Resampling", PILImage), "LANCZOS")
            im = im.resize((max(1, int(im.width * scale)), max(1, int(im.height * scale))), resample)
            buf = BytesIO()
            im.save(buf, format="PNG")
            data = buf.getvalue()
        except ImportError:
            raise ToolError("scale needs Pillow (pip install pillow)") from None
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
        if selector and not ref:
            # Text/CSS selectors can match a hidden duplicate first (menus, pre-rendered dialogs).
            # Pick the first *visible* match instead of letting Playwright time out on the hidden one.
            loc = await _selector_visible(page, selector)
        await _guard_element(ctx, await ctx.browser.info(loc), "Click", page.url)
        await ctx.browser.click_locator(page, loc, button, count)
    elif x >= 0 and y >= 0:
        await ctx.browser.click_at(page, x, y, button, count)
    else:
        raise ToolError("give ref, selector or x/y")
    await page.wait_for_timeout(300)
    return f"Clicked. Now at {page.url}"


async def _visible_locators(loc, limit: int = 12):
    """Visible elements from a locator, capped so a broad text match cannot stall the tool."""
    out = []
    try:
        n = await loc.count()
    except Exception:
        return out
    for i in range(min(n, limit)):
        item = loc.nth(i)
        try:
            if await item.is_visible():
                out.append(item)
        except Exception:
            continue
    return out


async def _nearby_labels(scope, limit: int = 12) -> list[str]:
    """Visible button/link labels, used only to make a failed click_el easy to correct."""
    try:
        names = await scope.locator("button,a,[role=button],[role=link],[role=menuitem],[role=tab]").evaluate_all(
            """els => els.filter(e => {
                 const r = e.getBoundingClientRect(), cs = getComputedStyle(e);
                 return r.width > 1 && r.height > 1 && cs.visibility !== 'hidden' && cs.display !== 'none';
               }).map(e => (e.getAttribute('aria-label') || e.innerText || e.placeholder || e.title || '')
                 .trim().replace(/\\s+/g, ' ').slice(0, 40)).filter(Boolean).slice(0, 40)""")
    except Exception:
        return []
    seen = []
    for name in names:
        if name not in seen:
            seen.append(name)
    return seen[:limit]


@tool(group="core", scope="browser.input", risk="medium", core=True,
      security="Clicks a visible element by its accessible name/role, never by a guessed screen "
               "coordinate. Same password/payment/financial guards as click.")
async def click_el(ctx, label: str = "", role: str = "", selector: str = "", within: str = "",
                   exact: bool = True, nth: int = 0, double: bool = False) -> str:
    """Click by visible label/accessible role (recommended over coordinates).

    `label` matches a button/link/menu/tab/checkbox name; `role` narrows it (button, link, ...).
    `selector` clicks a CSS/text selector instead. `within` scopes the search (use the selector
    returned by visible_dialog). If several visible elements match, the first is used and the
    response says how many matched; pass `nth` to choose another."""
    page = await ctx.page()
    if not (label or role or selector):
        raise ToolError("give label, role or selector")
    scope = page
    if within:
        scope = page.locator(within).first
        try:
            await scope.wait_for(state="visible", timeout=5000)
        except Exception:
            raise ToolError(f"within={within!r} is not visible; call visible_dialog for a fresh scope") from None
    candidates = []
    if selector:
        candidates.append(scope.locator(selector))
    elif role:
        candidates.append(scope.get_by_role(role, name=label or None, exact=exact))
        if label and exact:
            candidates.append(scope.get_by_role(role, name=label, exact=False))
    else:
        # Prefer exact accessible names, then a broader match, then visible text.
        for r in ("button", "link", "menuitem", "tab", "switch", "checkbox", "radio"):
            candidates.append(scope.get_by_role(r, name=label, exact=True))
        for r in ("button", "link"):
            candidates.append(scope.get_by_role(r, name=label, exact=False))
        candidates.append(scope.get_by_text(label, exact=True))
        candidates.append(scope.get_by_text(label, exact=False))
        # Icon buttons and composers often expose the label only as an attribute.
        for attr in ("aria-label", "placeholder", "title"):
            candidates.append(scope.locator(f'[{attr}={json.dumps(label)}]'))

    chosen, matches = None, 0
    for loc in candidates:
        found = await _visible_locators(loc)
        if not found:
            continue
        matches = len(found)
        if nth >= len(found):
            raise ToolError(f"{matches} visible match(es) for {label or role or selector!r}; nth={nth} is out of range")
        chosen = found[nth]
        break
    if chosen is None:
        want = label or role or selector
        hint = ""
        if not selector:
            labels = await _nearby_labels(scope)
            if labels:
                hint = "; " + ctx.wrap("visible labels: " + ", ".join(repr(x) for x in labels), page.url)
        raise ToolError(f"nothing visible matches {want!r}{hint}; take a snapshot "
                        "or pass an exact CSS selector")
    info = await ctx.browser.info(chosen)
    await _guard_element(ctx, info, "Click", page.url)
    await ctx.browser.click_locator(page, chosen, "left", 2 if double else 1)
    await page.wait_for_timeout(250)
    name = (info.get("text") or label or selector)[:60]
    extra = f" ({matches} visible matches, used #{nth})" if matches > 1 else ""
    return f"Clicked {info.get('tag', 'element')} {name!r}{extra}. Now at {page.url}"


@tool(group="core", scope="browser.input", risk="medium", core=True, secret_args=("text",),
      security="The text argument is masked in audit/live view unless the target is proven non-sensitive. Typing into password/payment fields needs approval in SAFE mode; use type_secret so secrets never pass through the model.")
async def type_text(ctx, text: str, ref: str = "", selector: str = "", clear: bool = True, submit: bool = False) -> str:
    """Type text (human-paced) into an element, or into the focused element if no ref/selector."""
    page = await ctx.page()
    if ref or selector:
        loc = await ctx.browser.locator(page, ref=ref or None, selector=selector or None)
        if selector and not ref:
            loc = await _selector_visible(page, selector)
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


@tool(group="core", scope="browser.input", risk="medium", core=True, secret_args=("text",),
      security="Same guards as type_text; the text is masked on password/payment fields. "
               "Uses real newlines instead of pressing Enter, so a post editor does not submit early.")
async def type_multiline(ctx, text: str, ref: str = "", selector: str = "",
                         method: Literal["auto", "insert", "shift_enter"] = "auto",
                         clear: bool = True, submit: bool = False) -> str:
    """Type text with real line breaks and emoji (for posts, comments, textareas).

    `method=auto` uses Shift+Enter for contenteditable editors (Facebook/X-style) and literal
    insertText for normal textareas/inputs; force `insert` or `shift_enter` if a site misbehaves.
    `submit=True` presses Enter once at the very end."""
    page = await ctx.page()
    loc = None
    if ref or selector:
        loc = await ctx.browser.locator(page, ref=ref or None, selector=selector or None)
        if selector and not ref:
            loc = await _selector_visible(page, selector)
        info = await ctx.browser.info(loc)
        await _guard_element(ctx, info, "Type into", page.url)
        await ctx.browser.click_locator(page, loc)
        if clear:
            await page.keyboard.press("ControlOrMeta+A")
            await page.keyboard.press("Delete")
        editable = bool(await loc.evaluate("el => !!el.isContentEditable"))
    else:
        info = await page.evaluate("""() => { const el=document.activeElement||{}; const t=(el.type||'').toLowerCase();
            const hay=((el.name||'')+(el.id||'')+(el.autocomplete||'')).toLowerCase();
            return {password:t==='password', payment:/cc-|card|cvv|cvc|iban/.test(hay),
                    editable:!!(el.isContentEditable)}; }""")
        await _guard_element(ctx, info, "Type", page.url)
        editable = bool(info.get("editable"))
    secret = bool(info.get("password") or info.get("payment"))
    if not secret:
        ctx.reveal("text")
    how = "shift_enter" if method == "auto" and editable else ("insert" if method == "auto" else method)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    ctx.emit({"t": "keys", "text": "•" * len(text) if secret else text[:300], "secret": secret})
    if how == "insert":
        await page.keyboard.insert_text(text)
    else:
        for i, line in enumerate(lines):
            if i:
                await page.keyboard.press("Shift+Enter")
            if line:
                await page.keyboard.insert_text(line)
            await page.wait_for_timeout(10)
    if submit:
        await page.keyboard.press("Enter")
    return f"Typed {len(lines)} line(s), {len(text)} characters (method={how})."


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
    notes = []
    if selector:
        await _wait_visible(page, selector, ms)
    if text:
        deadline = time.monotonic() + ms / 1000
        while not await _text_seen(page, text):
            if time.monotonic() >= deadline:
                try:
                    have = ctx.wrap((await page.inner_text("body"))[:200] + "…", page.url)
                except Exception:
                    have = "(no text yet)"
                raise ToolError(f"wait_for: text {text!r} was not visible within {timeout}s; "
                                f"now at {page.url}; page says {have!r}") from None
            await page.wait_for_timeout(150)
    if state:
        try:
            await page.wait_for_load_state(state, timeout=ms)
        except PlaywrightTimeout:
            if state == "networkidle":
                # Ad/analytics beacons can keep a page "busy" forever. If the document itself is
                # ready, report that instead of a misleading timeout.
                try:
                    ready = await page.evaluate("document.readyState")
                except Exception:
                    ready = "?"
                if ready in ("interactive", "complete"):
                    notes.append(f"network did not go idle; document is {ready}")
                else:
                    raise ToolError(f"wait_for: page did not reach {state} within {timeout}s; "
                                    f"now at {page.url}") from None
            else:
                raise ToolError(f"wait_for: page did not reach {state} within {timeout}s; "
                                f"now at {page.url}") from None
    if seconds:
        await page.wait_for_timeout(int(min(seconds, 30) * 1000))
    return "Done waiting." + (f" ({'; '.join(notes)})" if notes else "")


@tool(group="core", scope="browser.read", core=True, security="Waits only; never writes to the page.")
async def wait_until(ctx, text: str = "", url_contains: str = "", selector: str = "",
                     idle_ms: int = 0, timeout: float = 15) -> str:
    """Wait until all given conditions hold, then optionally for a quiet DOM.

    Conditions: visible text, URL part and/or visible selector; `idle_ms` waits for no DOM
    changes for that long. One primitive for "is the page ready?"; returns as soon as it is true."""
    if not (text or url_contains or selector or idle_ms):
        raise ToolError("give at least one of text, url_contains, selector, idle_ms")
    page = await ctx.page()
    t0 = time.monotonic()
    deadline = t0 + min(max(float(timeout), 0.5), 60)
    if selector:
        left = max(1, int((deadline - time.monotonic()) * 1000))
        await _wait_visible(page, selector, left)
    while True:
        text_ok = True
        if text:
            text_ok = await _text_seen(page, text)
        url_ok = (not url_contains) or url_contains in page.url
        if text_ok and url_ok:
            break
        if time.monotonic() >= deadline:
            try:
                have = ctx.wrap((await page.inner_text("body"))[:200] + "…", page.url)
            except Exception:
                have = "(no text yet)"
            looked = "visible text or an aria-label/placeholder/title/value" if text else "the given conditions"
            raise ToolError(f"wait_until timed out after {timeout}s looking for {looked} "
                            f"(text={text!r}, url~={url_contains!r}); at {page.url}; "
                            f"page says {have!r}")
        await page.wait_for_timeout(100)
    quiet = True
    if idle_ms:
        remaining = max(100, int((deadline - time.monotonic()) * 1000))
        try:
            quiet = bool(await page.evaluate(DOM_IDLE_JS, [min(max(int(idle_ms), 100), 5000), remaining]))
        except Exception:
            # A navigation during the idle check destroys the context; retry once now that the
            # new document has had a moment to settle.
            await page.wait_for_timeout(250)
            remaining = max(100, int((deadline - time.monotonic()) * 1000))
            try:
                quiet = bool(await page.evaluate(DOM_IDLE_JS, [min(max(int(idle_ms), 100), 5000), remaining]))
            except Exception:
                quiet = False
    took = time.monotonic() - t0
    note = "" if quiet else " DOM was still changing at the deadline."
    return f"Matched in {took:.1f}s.{note} Now at {page.url}"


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
    page = await ctx.page()
    return {**rt.snapshot(), "url": ctx.browser.current_url_hint(), "tabs": ctx.browser.tab_info(),
            "blank": page.url in ("", "about:blank"),
            "last_good_url": redact_url(ctx.browser.last_good_url) if ctx.browser.last_good_url else None,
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
