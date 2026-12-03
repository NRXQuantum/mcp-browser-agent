from urllib.parse import quote_plus

from ..plugins import tool
from ..runtime import ToolError


@tool(group="search_engines", scope="search.config", security="Changes only which built-in https template `search` uses.")
async def set_search_engine(ctx, engine: str) -> str:
    """Switch the default engine (duckduckgo, google, bing, brave, yandex, startpage, ecosia, wikipedia, or custom)."""
    b = ctx.browser
    if engine.lower() not in b.search_engines:
        raise ToolError(f"unknown engine; known: {sorted(b.search_engines)}")
    b.engine = engine.lower()
    return f"Default search engine: {b.engine}"


@tool(group="search_engines", scope="search.read", security="Read-only.")
async def list_search_engines(ctx) -> dict:
    """Known engines and the current default."""
    return {"current": ctx.browser.engine, "engines": ctx.browser.search_engines}


@tool(group="search_engines", scope="search.config", risk="medium",
      security="Custom template must be https and contain {query}; host still goes through URL guard/domain policy when used.")
async def add_search_engine(ctx, name: str, url_template: str) -> str:
    """Add a custom engine, e.g. https://example.org/s?q={query}."""
    if not url_template.startswith("https://") or "{query}" not in url_template or len(url_template) > 300:
        raise ToolError("template must be https:// and contain {query}")
    await ctx.rt.guard.check(url_template.replace("{query}", "x"))
    ctx.browser.search_engines[name.lower()[:30]] = url_template
    return "Added."


@tool(group="search_engines", scope="browser.navigate", risk="medium", security="Builds site:<domain> query; normal guard applies.")
async def site_search(ctx, site: str, query: str) -> str:
    """Search within one website using the default engine ('site:' operator)."""
    from .core import search
    return await search(ctx, f"site:{site} {query}")


@tool(group="search_engines", scope="browser.read", security="Find-in-page; untrusted fence.")
async def search_in_page(ctx, text: str, limit: int = 10) -> str:
    """Find occurrences of text on the current page with surrounding context."""
    page = await ctx.page()
    body = await page.inner_text("body")
    out, low, i = [], body.lower(), 0
    while len(out) < limit and (i := low.find(text.lower(), i)) != -1:
        out.append("…" + body[max(0, i - 60): i + len(text) + 60].replace("\n", " ") + "…")
        i += len(text)
    return ctx.wrap("\n".join(out) or "(not found)", page.url)
