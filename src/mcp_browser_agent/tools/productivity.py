import json
import re
import time
from urllib.parse import quote

from ..plugins import tool
from ..runtime import ToolError


def _store(ctx, name):
    return ctx.settings.data_dir / f"{name}.json"


def _load(ctx, name, default):
    try:
        return json.loads(_store(ctx, name).read_text())
    except (OSError, ValueError):
        return default


def _save(ctx, name, obj):
    p = _store(ctx, name)
    p.write_text(json.dumps(obj, indent=1))
    p.chmod(0o600)


@tool(group="productivity", scope="bookmarks.write", security="Stores URL+title (query secrets redacted) in a local 0600 file.")
async def bookmark_add(ctx, title: str = "") -> str:
    """Bookmark the current page."""
    from ..audit import redact_url
    page = await ctx.page()
    b = _load(ctx, "bookmarks", [])
    b.append({"title": title or (await page.title())[:100], "url": redact_url(page.url), "ts": time.time()})
    _save(ctx, "bookmarks", b[-500:])
    return "Bookmarked."


@tool(group="productivity", scope="bookmarks.read", security="Reads local bookmarks; titles are page-derived so fenced.")
async def bookmark_list(ctx) -> str:
    """List bookmarks."""
    return ctx.wrap("\n".join(f"{i}: {b['title']} - {b['url']}" for i, b in enumerate(_load(ctx, "bookmarks", []))) or "(none)", "bookmarks")


@tool(group="productivity", scope="bookmarks.write", risk="medium", security="Opens a bookmark through the normal navigation guard.")
async def bookmark_open(ctx, index: int) -> str:
    """Open bookmark #index."""
    from .core import navigate
    b = _load(ctx, "bookmarks", [])
    if not 0 <= index < len(b):
        raise ToolError("no such bookmark")
    return await navigate(ctx, b[index]["url"])


@tool(group="productivity", scope="history.read", security="Session navigation log (redacted URLs); untrusted fence.")
async def history_list(ctx, limit: int = 50) -> str:
    """Recent navigations in this session."""
    return ctx.wrap("\n".join(h["url"] for h in ctx.browser.history[-limit:]) or "(none)", "history")


@tool(group="productivity", scope="drafts.write", security="Saves text drafts locally. Refuses text that looks like card numbers or passwords.")
async def draft_save(ctx, name: str, text: str) -> str:
    """Save a form draft by name."""
    if re.search(r"\b(?:\d[ -]?){13,19}\b", text) or re.search(r"pass(word)?\s*[:=]", text, re.I):
        raise ToolError("draft looks like it contains secrets; refusing to store it")
    d = _load(ctx, "drafts", {})
    d[name[:60]] = text[:20000]
    _save(ctx, "drafts", d)
    return "Saved."


@tool(group="productivity", scope="drafts.read", security="Reads a local draft.")
async def draft_load(ctx, name: str) -> str:
    """Load a draft."""
    d = _load(ctx, "drafts", {})
    if name not in d:
        raise ToolError("no such draft")
    return d[name]


@tool(group="productivity", scope="browser.navigate", risk="medium",
      security="Sends the page URL to translate.google.com (third party) - domain policy applies.")
async def translate_page(ctx, target_language: str = "en") -> str:
    """Open a Google-Translate view of the current page."""
    from .core import navigate
    if not re.fullmatch(r"[a-zA-Z-]{2,8}", target_language):
        raise ToolError("bad language code")
    page = await ctx.page()
    return await navigate(ctx, f"https://translate.google.com/translate?sl=auto&tl={target_language}&u={quote(page.url, safe='')}")
