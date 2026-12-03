import os
import re

from ..plugins import tool
from ..runtime import ToolError
from ._helpers import sandbox_file


@tool(group="forms", scope="forms.write", risk="medium",
      security="Password/payment/file fields are refused here (use type_secret / upload_file, which have their own approvals).")
async def fill_form(ctx, fields: dict[str, str]) -> str:
    """Fill several fields at once: {ref: value}. Refs come from snapshot."""
    page = await ctx.page()
    n = 0
    for ref, value in fields.items():
        loc = await ctx.browser.locator(page, ref=ref)
        info = await ctx.browser.info(loc)
        if info.get("password") or info.get("payment") or info.get("file"):
            raise ToolError(f"field {ref} is sensitive; use type_secret/upload_file")
        if ctx.is_sensitive_site(page.url):
            await ctx.confirm(f"Fill form fields on sensitive-category site {page.url}", risk="high")
        await ctx.browser.click_locator(page, loc)
        await loc.fill(value)
        n += 1
    return f"Filled {n} fields."


@tool(group="forms", scope="forms.write", security="Selects an option in a <select>.")
async def select_option(ctx, ref: str, value: str = "", label: str = "") -> str:
    """Choose a <select> option by value or visible label."""
    loc = await ctx.browser.locator(await ctx.page(), ref=ref)
    await loc.select_option(value=value or None, label=label or None)
    return "Selected."


@tool(group="forms", scope="forms.write", security="Toggles a checkbox/radio.")
async def set_checkbox(ctx, ref: str, checked: bool = True) -> str:
    """Check or uncheck a checkbox/radio."""
    loc = await ctx.browser.locator(await ctx.page(), ref=ref)
    await loc.set_checked(checked)
    return f"checked={checked}"


@tool(group="forms", scope="forms.write", security="Clears one input.")
async def clear_field(ctx, ref: str) -> str:
    """Clear an input."""
    await (await ctx.browser.locator(await ctx.page(), ref=ref)).fill("")
    return "Cleared."


@tool(group="forms", scope="forms.submit", risk="high", security="Submits a form (may send data to a third party). Approval in SAFE mode.")
async def submit_form(ctx, ref: str) -> str:
    """Submit the form containing the element `ref`."""
    page = await ctx.page()
    loc = await ctx.browser.locator(page, ref=ref)
    await loc.evaluate("el => (el.form || el.closest('form')).requestSubmit()")
    await page.wait_for_timeout(500)
    return f"Submitted. Now at {page.url}"


@tool(group="forms", scope="files.upload", risk="critical",
      security="Uploads ONLY files from the sandbox uploads dir (never arbitrary paths, so the agent cannot read the user's files). Executables blocked. Approval in SAFE mode.")
async def upload_file(ctx, ref: str, filename: str) -> str:
    """Attach a file from the sandbox uploads directory to a file input."""
    from .. import files
    p = sandbox_file(ctx.settings.uploads_dir, filename)
    blocked, why = files.classify(p.name, p.read_bytes()[:16], ctx.settings.allow_risky_downloads)
    if blocked:
        raise ToolError(f"upload blocked: {why}")
    page = await ctx.page()
    loc = await ctx.browser.locator(page, ref=ref)
    await loc.set_input_files(str(p))
    return f"Attached {p.name} ({p.stat().st_size} bytes)."


@tool(group="forms", scope="credentials.use", risk="critical",
      security="Types a secret read from an env var named MBA_SECRET_*. The model never sees the value; it is masked in logs and live view. Approval in SAFE mode.")
async def type_secret(ctx, ref: str, env_var: str, submit: bool = False) -> str:
    """Type the value of env var MBA_SECRET_<name> into a field (password-manager hook)."""
    ctx.mark_secret("env_var")
    if not re.fullmatch(r"MBA_SECRET_[A-Z0-9_]{1,40}", env_var):
        raise ToolError("env_var must match MBA_SECRET_[A-Z0-9_]+")
    val = os.environ.get(env_var)
    if val is None:
        raise ToolError("that environment variable is not set")
    page = await ctx.page()
    loc = await ctx.browser.locator(page, ref=ref)
    await ctx.browser.click_locator(page, loc)
    await page.keyboard.press("ControlOrMeta+A")
    await ctx.browser.type_text(page, val, secret=True)
    if submit:
        await page.keyboard.press("Enter")
    return "Typed secret (value not shown)."
