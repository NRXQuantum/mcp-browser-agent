from typing import Literal

from ..plugins import tool
from ..runtime import ToolError


@tool(group="interaction", scope="browser.input", risk="medium", security="Pointer/keyboard inside the sandboxed page only.")
async def drag_and_drop(ctx, from_ref: str, to_ref: str) -> str:
    """Drag one element onto another (human-like pointer path)."""
    page = await ctx.page()
    a = await ctx.browser.locator(page, ref=from_ref)
    b = await ctx.browser.locator(page, ref=to_ref)
    ba, bb = await a.bounding_box(), await b.bounding_box()
    if not ba or not bb:
        raise ToolError("element not visible")
    await ctx.browser.move_mouse(page, ba["x"] + ba["width"] / 2, ba["y"] + ba["height"] / 2, ba["width"])
    await page.mouse.down()
    await ctx.browser.move_mouse(page, bb["x"] + bb["width"] / 2, bb["y"] + bb["height"] / 2, bb["width"])
    await page.mouse.up()
    return "Dragged."


@tool(group="interaction", scope="browser.input", security="Moves the pointer only.")
async def mouse_move(ctx, x: float, y: float) -> str:
    """Move the pointer to viewport coordinates."""
    await ctx.browser.move_mouse(await ctx.page(), x, y)
    return "Moved."


@tool(group="interaction", scope="browser.input", security="Key chord inside the page; cannot reach OS shortcuts.")
async def hotkey(ctx, keys: list[str]) -> str:
    """Press a chord, e.g. ['ControlOrMeta','F'] or ['Shift','Tab']."""
    await (await ctx.page()).keyboard.press("+".join(keys))
    ctx.emit({"t": "keys", "text": "⌨ " + "+".join(keys), "secret": False})
    return "Pressed."


@tool(group="interaction", scope="browser.input", security="Focus only.")
async def focus_element(ctx, ref: str = "", selector: str = "") -> str:
    """Focus an element."""
    loc = await ctx.browser.locator(await ctx.page(), ref=ref or None, selector=selector or None)
    await loc.focus()
    return "Focused."


@tool(group="interaction", scope="browser.input", security="Scroll only.")
async def scroll_into_view(ctx, ref: str = "", selector: str = "") -> str:
    """Scroll an element into view."""
    loc = await ctx.browser.locator(await ctx.page(), ref=ref or None, selector=selector or None)
    await loc.scroll_into_view_if_needed()
    return "Scrolled."


@tool(group="interaction", scope="browser.input", security="Pointer wheel only.")
async def mouse_wheel(ctx, dx: float = 0, dy: float = 300) -> str:
    """Raw wheel event at the current pointer position."""
    await (await ctx.page()).mouse.wheel(dx, dy)
    return "Wheeled."


@tool(group="interaction", scope="browser.input", risk="medium",
      security="Presses (and HOLDS) a mouse button inside the sandboxed page. Auto-released on STOP / end of takeover; "
               "pair every mouse_down with mouse_up.")
async def mouse_down(ctx, x: float = -1, y: float = -1, button: Literal["left", "right", "middle"] = "left") -> str:
    """Press and hold a mouse button (at x,y if given, else at the current pointer position). Release with mouse_up."""
    page = await ctx.page()
    await ctx.browser.mouse_down(page, x if x >= 0 else None, y if y >= 0 else None, button)
    return f"{button} button is DOWN at {round(ctx.browser.cursor[0])},{round(ctx.browser.cursor[1])}. Call mouse_up to release."


@tool(group="interaction", scope="browser.input", risk="medium", security="Releases a mouse button inside the sandboxed page.")
async def mouse_up(ctx, x: float = -1, y: float = -1, button: Literal["left", "right", "middle"] = "left") -> str:
    """Release a held mouse button (optionally moving to x,y first - e.g. to drop at a target)."""
    page = await ctx.page()
    await ctx.browser.mouse_up(page, x if x >= 0 else None, y if y >= 0 else None, button)
    return f"{button} button released at {round(ctx.browser.cursor[0])},{round(ctx.browser.cursor[1])}."


@tool(group="interaction", scope="browser.input", risk="medium",
      security="Press-move-release with the left button inside the page (drag by coordinates, e.g. sliders/canvas).")
async def drag_by_coordinates(ctx, from_x: float, from_y: float, to_x: float, to_y: float, hold_ms: int = 150) -> str:
    """Press at (from_x, from_y), move with a human-like path, hold briefly, release at (to_x, to_y)."""
    import asyncio
    page = await ctx.page()
    b = ctx.browser
    await b.mouse_down(page, from_x, from_y, "left")
    try:
        await b.move_mouse(page, to_x, to_y)
        await asyncio.sleep(max(0, min(hold_ms, 5000)) / 1000)
    finally:
        await b.mouse_up(page, to_x, to_y, "left")
    return "Dragged."


@tool(group="interaction", scope="browser.input", security="Releases held mouse buttons only (safety net).")
async def release_all_inputs(ctx) -> str:
    """Release every mouse button that is still held down."""
    await ctx.browser.release_all()
    return "All mouse buttons released."
