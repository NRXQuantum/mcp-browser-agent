import fnmatch

from ..plugins import tool
from ..runtime import ToolError

_FORBIDDEN = {"host", "cookie", "authorization", "proxy-authorization", "origin", "referer", "content-length", "connection"}


@tool(group="network", scope="network.observe", security="Logs method/URL (query secrets redacted)/type only; no bodies or headers.")
async def network_log(ctx, enable: bool = True, clear: bool = False) -> str:
    """Start/stop request monitoring."""
    ctx.browser.netlog_on = enable
    if clear:
        ctx.browser.netlog.clear()
    return f"Network log {'on' if enable else 'off'}."


@tool(group="network", scope="network.observe", security="Redacted request list; untrusted fence.")
async def get_network_log(ctx, limit: int = 100, contains: str = "") -> str:
    """Recorded requests."""
    rows = [f"{r['method']} {r['type']} {r['url']}" for r in ctx.browser.netlog if contains in r["url"]][-limit:]
    return ctx.wrap("\n".join(rows) or "(empty)", "network")


@tool(group="network", scope="network.control", risk="medium", security="Aborts matching requests (can only reduce what loads).")
async def block_urls(ctx, patterns: list[str]) -> str:
    """Block requests matching glob patterns, e.g. ['*://*.doubleclick.net/*']."""
    ctx.browser.blocked_patterns.extend(p[:200] for p in patterns[:50])
    return f"{len(ctx.browser.blocked_patterns)} rules active."


@tool(group="network", scope="network.control", security="Removes block rules.")
async def unblock_urls(ctx) -> str:
    """Clear all block rules."""
    ctx.browser.blocked_patterns.clear()
    return "Cleared."


@tool(group="network", scope="network.control", risk="high",
      security="Adds headers to every request. Host/Cookie/Authorization/Origin/Referer are forbidden to prevent credential injection or request forgery. Approval in SAFE mode.")
async def set_extra_headers(ctx, headers: dict[str, str]) -> str:
    """Set extra HTTP headers (e.g. Accept-Language)."""
    for k in headers:
        if k.lower() in _FORBIDDEN or k.lower().startswith(("sec-", "proxy-")):
            raise ToolError(f"header {k!r} is not allowed")
    await ctx.browser.context.set_extra_http_headers(headers)
    return "Headers set."


@tool(group="network", scope="network.control", security="Emulates slow network via CDP.")
async def throttle_network(ctx, preset: str = "slow3g") -> str:
    """Throttle: slow3g | fast3g | offline | none."""
    presets = {"slow3g": (400, 50 * 1024, 20 * 1024), "fast3g": (150, 180 * 1024, 84 * 1024), "offline": (0, 0, 0), "none": (0, -1, -1)}
    if preset not in presets:
        raise ToolError(f"preset must be one of {list(presets)}")
    lat, down, up = presets[preset]
    cdp = await ctx.browser.context.new_cdp_session(await ctx.page())
    await cdp.send("Network.enable")
    await cdp.send("Network.emulateNetworkConditions", {"offline": preset == "offline", "latency": lat, "downloadThroughput": down, "uploadThroughput": up})
    return f"Throttle: {preset} (applies to the current tab)."
