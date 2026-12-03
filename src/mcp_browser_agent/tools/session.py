from typing import Literal

from ..plugins import tool
from ..runtime import ToolError


@tool(group="session", scope="session.write", risk="medium", security="Clears Chromium HTTP cache of the sandbox only.")
async def clear_cache(ctx) -> str:
    """Clear the browser cache."""
    cdp = await ctx.browser.context.new_cdp_session(await ctx.page())
    await cdp.send("Network.clearBrowserCache")
    return "Cache cleared."


@tool(group="session", scope="session.write", risk="high",
      security="Clears cookies/storage/cache for the CURRENT origin only (logs you out of that site). Approval in SAFE mode.")
async def clear_site_data(ctx) -> str:
    """Wipe cookies, storage and cache for the current site."""
    page = await ctx.page()
    origin = "/".join(page.url.split("/")[:3])
    cdp = await ctx.browser.context.new_cdp_session(page)
    await cdp.send("Storage.clearDataForOrigin", {"origin": origin, "storageTypes": "all"})
    return f"Cleared data for {origin}"


@tool(group="session", scope="session.read", security="Dialog texts are page-controlled: untrusted fence.")
async def get_dialogs(ctx) -> str:
    """Recent alert/confirm/prompt dialogs (all auto-handled)."""
    return ctx.wrap("\n".join(f"{d['type']}: {d['message']}" for d in ctx.browser.dialogs) or "(none)", "dialogs")


@tool(group="session", scope="session.write", risk="medium", security="Accepting confirm() dialogs can trigger page actions; default is dismiss.")
async def set_dialog_policy(ctx, policy: Literal["dismiss", "accept"]) -> str:
    """How alert/confirm/prompt dialogs are answered."""
    ctx.browser.dialog_policy = policy
    return f"policy={policy}"


@tool(group="session", scope="session.write", risk="medium",
      security="Clears only the agent's own navigation log (not browser history on disk; ephemeral profiles keep none).")
async def clear_history(ctx) -> str:
    """Forget the navigation history log."""
    ctx.browser.history.clear()
    return "History log cleared."
