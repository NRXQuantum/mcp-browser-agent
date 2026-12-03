"""Example user plugin. Copy to <home>/plugins/, then approve its exact hash:
    mcp-browser-agent plugins list
    mcp-browser-agent plugins approve hello_plugin.py --sha256 <hash shown>
(or approve it in the live view -> plugins tab). Editing the file re-quarantines it.
A plugin is trusted Python code running in the server process: only approve code you have read."""
from mcp_browser_agent.plugins import tool


@tool(group="hello", scope="demo.read", risk="low",
      security="Read-only: returns the page title. Output is page-derived, so it is fenced as untrusted.")
async def page_title_upper(ctx) -> str:
    """Return the current page title in upper case."""
    page = await ctx.page()
    return ctx.wrap((await page.title()).upper(), page.url)
