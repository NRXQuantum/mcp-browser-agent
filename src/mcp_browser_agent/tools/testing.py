import json

from ..plugins import tool
from ..runtime import ToolError


@tool(group="testing", scope="debug.read", security="Console text is page-controlled: untrusted fence.")
async def console_messages(ctx, clear: bool = False) -> str:
    """Recent console messages."""
    out = ctx.wrap("\n".join(f"[{m['type']}] {m['text']}" for m in ctx.browser.console[-100:]) or "(none)", "console")
    if clear:
        ctx.browser.console.clear()
    return out


@tool(group="testing", scope="debug.read", security="Page error text: untrusted fence.")
async def page_errors(ctx) -> str:
    """Uncaught JS exceptions."""
    return ctx.wrap("\n".join(e["error"] for e in ctx.browser.errors[-50:]) or "(none)", "pageerrors")


@tool(group="testing", scope="debug.read", security="Reads navigation timing.")
async def performance_metrics(ctx) -> dict:
    """Navigation timing and paint metrics."""
    return await (await ctx.page()).evaluate("""() => { const n = performance.getEntriesByType('navigation')[0] || {};
        const p = Object.fromEntries(performance.getEntriesByType('paint').map(e => [e.name, Math.round(e.startTime)]));
        return {domContentLoaded: Math.round(n.domContentLoadedEventEnd||0), load: Math.round(n.loadEventEnd||0), ttfb: Math.round(n.responseStart||0), ...p}; }""")


@tool(group="testing", scope="debug.read", risk="medium", timeout=120,
      security="Issues GET requests to up to 30 page links, each URL-guarded and domain-policy checked; no bodies are returned.")
async def check_links(ctx, limit: int = 20) -> str:
    """Report HTTP status of links on the page."""
    page = await ctx.page()
    hrefs = await page.eval_on_selector_all("a[href]", "els => [...new Set(els.map(a => a.href).filter(h => h.startsWith('http')))]")
    out = []
    for h in hrefs[:min(limit, 30)]:
        try:
            await ctx.check_url(h)
            r = await ctx.browser.context.request.head(h, max_redirects=0, timeout=10000)
            out.append(f"{r.status} {h}")
        except Exception as e:
            out.append(f"ERR {h} ({str(e)[:60]})")
    return ctx.wrap("\n".join(out), page.url)


@tool(group="testing", scope="debug.read", security="Assertion helper; text result only.")
async def assert_text(ctx, text: str, present: bool = True) -> str:
    """Assert that text is (not) on the page."""
    body = await (await ctx.page()).inner_text("body")
    ok = (text.lower() in body.lower()) == present
    if not ok:
        raise ToolError(f"ASSERTION FAILED: text {'missing' if present else 'present'}")
    return "PASS"


@tool(group="testing", scope="debug.read", security="Assertion helper.")
async def assert_visible(ctx, selector: str, visible: bool = True) -> str:
    """Assert that an element is (not) visible."""
    v = await (await ctx.page()).locator(selector).first.is_visible()
    if v != visible:
        raise ToolError("ASSERTION FAILED")
    return "PASS"


@tool(group="testing", scope="debug.read", security="Reads viewport/scroll info.")
async def viewport_info(ctx) -> dict:
    """Viewport size, scroll position and device pixel ratio."""
    return await (await ctx.page()).evaluate("() => ({w: innerWidth, h: innerHeight, scrollY, dpr: devicePixelRatio, ua: navigator.userAgent})")
