from typing import Literal

from ..plugins import tool
from ..runtime import ToolError


@tool(group="emulation", scope="emulation.write", security="Resizes viewport (bounded 200..4000).")
async def set_viewport(ctx, width: int, height: int) -> str:
    """Resize the viewport."""
    if not (200 <= width <= 4000 and 200 <= height <= 4000):
        raise ToolError("size out of range")
    await (await ctx.page()).set_viewport_size({"width": width, "height": height})
    return "Viewport set."


@tool(group="emulation", scope="emulation.write", security="Opens nothing; emulates a known Playwright device descriptor on a NEW tab.")
async def emulate_device(ctx, device: str = "iPhone 13") -> str:
    """Open a new tab emulating a device (viewport, UA, touch). Cookies are not shared across contexts, so this opens a blank tab."""
    d = ctx.browser.pw.devices.get(device)
    if not d:
        raise ToolError(f"unknown device; examples: {list(ctx.browser.pw.devices)[:10]}")
    page = await ctx.browser.context.new_page()
    cdp = await ctx.browser.context.new_cdp_session(page)
    await cdp.send("Emulation.setUserAgentOverride", {"userAgent": d["user_agent"]})
    await cdp.send("Emulation.setDeviceMetricsOverride", {"width": d["viewport"]["width"], "height": d["viewport"]["height"],
                                                          "deviceScaleFactor": d.get("device_scale_factor", 1), "mobile": d.get("is_mobile", False)})
    return f"Emulating {device} in tab {ctx.browser.pages.index(page)}."


@tool(group="emulation", scope="emulation.write", risk="medium", security="Changes UA string for the current tab only (may defeat bot checks; no privilege gain).")
async def set_user_agent(ctx, user_agent: str) -> str:
    """Override the User-Agent of the current tab."""
    if len(user_agent) > 300 or "\n" in user_agent:
        raise ToolError("invalid UA")
    cdp = await ctx.browser.context.new_cdp_session(await ctx.page())
    await cdp.send("Emulation.setUserAgentOverride", {"userAgent": user_agent})
    return "UA set."


@tool(group="emulation", scope="emulation.write", security="Media feature emulation.")
async def set_color_scheme(ctx, scheme: Literal["light", "dark", "no-preference"] = "dark") -> str:
    """Dark/light mode."""
    await (await ctx.page()).emulate_media(color_scheme=scheme)
    return f"scheme={scheme}"


@tool(group="emulation", scope="emulation.write", security="CSS zoom on the page root.")
async def zoom(ctx, action: Literal["in", "out", "reset"] = "in") -> str:
    """Zoom in/out/reset (steps of 10%)."""
    page = await ctx.page()
    z = await page.evaluate("""a => { const r = document.documentElement; let z = parseFloat(r.style.zoom||'1');
        z = a==='reset' ? 1 : Math.max(0.3, Math.min(3, z + (a==='in' ? 0.1 : -0.1))); r.style.zoom = z; return z; }""", action)
    return f"zoom={round(z, 2)}"
