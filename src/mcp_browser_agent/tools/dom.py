import re

from ..plugins import tool
from ..runtime import ToolError

BAD_JS = re.compile(r"\b(eval|importScripts|WebSocket|EventSource|sendBeacon|XMLHttpRequest)\b|new\s+Function|import\s*\(|chrome\.|__proto__|fetch\s*\(", re.I)


@tool(group="dom", scope="browser.read", security="Returns page-controlled data, fenced as untrusted.")
async def query_all(ctx, selector: str, limit: int = 30) -> str:
    """Text, tag and key attributes of elements matching a CSS selector."""
    page = await ctx.page()
    rows = await page.eval_on_selector_all(selector, """(els, n) => els.slice(0, n).map(e => ({tag: e.tagName.toLowerCase(),
        text: (e.innerText||'').trim().slice(0,120), id: e.id, cls: String(e.className).slice(0,60), href: e.href}))""", min(limit, 200))
    return ctx.wrap("\n".join(str(r) for r in rows) or "(no matches)", page.url)


@tool(group="dom", scope="browser.read", security="Reads links only; untrusted fence.")
async def extract_links(ctx, contains: str = "", limit: int = 100) -> str:
    """All links on the page (optionally filtered by substring)."""
    page = await ctx.page()
    links = await page.eval_on_selector_all("a[href]", "els => els.map(a => [a.innerText.trim().slice(0,80), a.href])")
    rows = [f"{t} -> {h}" for t, h in links if contains.lower() in h.lower() and h.startswith("http")][:limit]
    return ctx.wrap("\n".join(rows) or "(none)", page.url)


@tool(group="dom", scope="browser.read", security="Reads tables only; untrusted fence.")
async def extract_tables(ctx, limit: int = 5) -> str:
    """Tables as TSV text."""
    page = await ctx.page()
    tabs = await page.eval_on_selector_all("table", """(ts, n) => ts.slice(0,n).map(t => [...t.rows].slice(0,100).map(r =>
        [...r.cells].map(c => c.innerText.trim().replace(/\\s+/g,' ')).join('\\t')).join('\\n'))""", limit)
    return ctx.wrap("\n\n".join(tabs) or "(no tables)", page.url)


@tool(group="dom", scope="browser.read", security="Reads headings only.")
async def extract_headings(ctx) -> str:
    """h1-h4 outline."""
    page = await ctx.page()
    hs = await page.eval_on_selector_all("h1,h2,h3,h4", "els => els.slice(0,100).map(h => h.tagName + ' ' + h.innerText.trim().slice(0,120))")
    return ctx.wrap("\n".join(hs) or "(none)", page.url)


@tool(group="dom", scope="browser.read", security="Reads one attribute (value could be sensitive, e.g. hidden inputs); untrusted fence.")
async def get_attribute(ctx, name: str, ref: str = "", selector: str = "") -> str:
    """Read an attribute of an element."""
    page = await ctx.page()
    loc = await ctx.browser.locator(page, ref=ref or None, selector=selector or None)
    info = await ctx.browser.info(loc)
    if info.get("password") and name.lower() == "value":
        raise ToolError("password values are never exposed")
    return ctx.wrap(str(await loc.get_attribute(name)), page.url)


@tool(group="dom", scope="browser.read", risk="medium",
      security="Raw HTML may include hidden injection text and inline secrets (CSRF tokens); fenced, size-limited.")
async def get_html(ctx, selector: str = "html") -> str:
    """Outer HTML of an element (truncated)."""
    page = await ctx.page()
    return ctx.wrap(await page.locator(selector).first.evaluate("e => e.outerHTML"), page.url)


@tool(group="dom", scope="browser.read", security="Adds a temporary outline to an element (DOM style change only).")
async def highlight_element(ctx, ref: str = "", selector: str = "") -> str:
    """Outline an element in red so the watching human can see it."""
    loc = await ctx.browser.locator(await ctx.page(), ref=ref or None, selector=selector or None)
    await loc.evaluate("e => { e.style.outline='3px solid red'; setTimeout(()=>e.style.outline='', 4000); }")
    return "Highlighted."


@tool(group="dom", scope="browser.read", security="Metadata only; untrusted fence.")
async def page_metadata(ctx) -> str:
    """Title, canonical URL, description, Open Graph tags."""
    page = await ctx.page()
    d = await page.evaluate("""() => ({title: document.title, canonical: (document.querySelector('link[rel=canonical]')||{}).href,
        meta: [...document.querySelectorAll('meta[name],meta[property]')].slice(0,40).map(m => (m.name||m.getAttribute('property'))+': '+(m.content||'').slice(0,160))})""")
    return ctx.wrap(str(d), page.url)


@tool(group="dom", scope="browser.read", security="Accessibility tree text; untrusted fence.")
async def accessibility_tree(ctx) -> str:
    """ARIA snapshot of the page body."""
    page = await ctx.page()
    return ctx.wrap(await page.locator("body").aria_snapshot(), page.url)


@tool(group="dom", scope="browser.read", security="Heuristic main-content extraction; untrusted fence.")
async def reader_mode(ctx) -> str:
    """Main article text without nav/ads (heuristic)."""
    page = await ctx.page()
    t = await page.evaluate("""() => { const c = document.querySelector('article, main, [role=main]') || document.body;
        return [...c.querySelectorAll('h1,h2,h3,p,li,pre,blockquote')].map(e => e.innerText.trim()).filter(Boolean).join('\\n\\n'); }""")
    return ctx.wrap(t, page.url)


@tool(group="dom", scope="js.evaluate", risk="critical", timeout=30, name="run_page_script",
      security="Runs a short JavaScript expression in the current page and returns its JSON result. A pattern guard blocks eval/network APIs/import/chrome.* (a speed bump, not a sandbox). Output is fenced and size-limited. Approval in SAFE mode.")
async def evaluate_js(ctx, expression: str) -> str:
    """Run a short JavaScript expression in the current page and return its result."""
    if len(expression) > 5000:
        raise ToolError("expression too long")
    if BAD_JS.search(expression):
        raise ToolError("expression uses a blocked API (eval/Function/import/fetch/WebSocket/XHR/chrome.*)")
    page = await ctx.page()
    return ctx.wrap(str(await page.evaluate(expression)), page.url)
