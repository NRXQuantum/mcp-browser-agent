from ..plugins import tool
from ..runtime import ToolError


@tool(group="tabs_extra", scope="tabs.write", risk="medium", security="Opens the same URL (re-guarded) in a new tab.")
async def duplicate_tab(ctx, index: int = -1) -> str:
    """Duplicate a tab."""
    b = ctx.browser
    src = b.pages[b.active if index < 0 else index]
    await ctx.check_url(src.url) if src.url != "about:blank" else None
    p = await b.context.new_page()
    await b.goto(p, src.url, wait_until="domcontentloaded")
    return "Duplicated."


@tool(group="tabs_extra", scope="tabs.write", security="Logical pin flag (prevents close_other_tabs from closing it).")
async def pin_tab(ctx, index: int, pinned: bool = True) -> str:
    """Pin/unpin a tab."""
    p = ctx.browser.pages[index]
    (ctx.browser.pinned.add if pinned else ctx.browser.pinned.discard)(p)
    return f"pinned={pinned}"


@tool(group="tabs_extra", scope="tabs.write", security="Reorders the agent's tab list only.")
async def move_tab(ctx, index: int, new_index: int) -> str:
    """Move a tab in the list."""
    b = ctx.browser
    if not (0 <= index < len(b.pages) and 0 <= new_index < len(b.pages)):
        raise ToolError("bad index")
    active = b.pages[b.active]
    b.pages.insert(new_index, b.pages.pop(index))
    b.active = b.pages.index(active)
    return "Moved."


@tool(group="tabs_extra", scope="tabs.write", risk="medium", security="Closes tabs except active and pinned.")
async def close_other_tabs(ctx) -> str:
    """Close all tabs except the active and pinned ones."""
    b = ctx.browser
    keep = b.pages[b.active]
    for p in list(b.pages):
        if p is not keep and p not in b.pinned:
            await p.close()
    return "Closed others."
