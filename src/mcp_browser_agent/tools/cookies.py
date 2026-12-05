import json
import time

from .. import files
from ..plugins import tool
from ..runtime import ToolError

FIELDS = ("name", "domain", "path", "secure", "httpOnly", "sameSite", "expires")


def _dir(ctx):
    d = ctx.settings.data_dir / "cookie-exports"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    return d


@tool(group="cookies", scope="cookies.read", risk="medium",
      security="Only the sandbox profile's cookies. Values are redacted unless include_values=True, which needs approval in SAFE mode.")
async def list_cookies(ctx, domain: str = "", include_values: bool = False) -> str:
    """List cookies (names/flags; values hidden by default)."""
    if include_values:
        await ctx.confirm("Reveal cookie VALUES (session secrets) to the agent", risk="critical")
    cs = await ctx.browser.context.cookies()
    rows = []
    for c in cs:
        if domain and domain.lower() not in c["domain"].lower():
            continue
        r = {k: c.get(k) for k in FIELDS}
        r["value"] = c["value"] if include_values else "***"
        rows.append(r)
    return ctx.wrap(json.dumps(rows[:200], indent=1), "cookies")


@tool(group="cookies", scope="cookies.write", risk="critical",
      security="Writes a cookie (session fixation / login-state tampering risk). Domain must pass URL guard + domain policy. Approval in SAFE mode.")
async def set_cookie(ctx, name: str, value: str, domain: str, path: str = "/", secure: bool = True,
                     http_only: bool = False, same_site: str = "Lax", expires_in_days: float = 0) -> str:
    """Create/overwrite a cookie in the sandbox profile."""
    ctx.mark_secret("value")
    await ctx.check_url(f"https://{domain.lstrip('.')}/")
    c = {"name": name, "value": value, "domain": domain, "path": path, "secure": secure, "httpOnly": http_only,
         "sameSite": same_site}
    if expires_in_days:
        c["expires"] = time.time() + expires_in_days * 86400
    await ctx.browser.context.add_cookies([c])
    return "Cookie set."


@tool(group="cookies", scope="cookies.write", risk="high", security="Deletes matching cookies (can log sessions out). Approval in SAFE mode.")
async def delete_cookie(ctx, name: str, domain: str = "") -> str:
    """Delete cookies by name (and optionally domain)."""
    kw = {"name": name}
    if domain:
        kw["domain"] = domain
    await ctx.browser.context.clear_cookies(**kw)
    return "Deleted."


@tool(group="cookies", scope="cookies.write", risk="high", security="Clears ALL sandbox cookies. Approval in SAFE mode.")
async def clear_cookies(ctx) -> str:
    """Remove every cookie from the sandbox profile."""
    await ctx.browser.context.clear_cookies()
    return "All cookies cleared."


@tool(group="cookies", scope="cookies.export", risk="critical", name="save_session",
      security="Saves the sandbox profile's cookies to a private 0600 file in the agent's data dir. The values are never returned to the model. Approval in SAFE mode.")
async def export_cookies(ctx, filename: str = "cookies.json") -> str:
    """Save the current browser session (cookies) to a private local file."""
    dest = files.unique_path(_dir(ctx), filename if filename.endswith(".json") else filename + ".json")
    files.write_private(dest, json.dumps(await ctx.browser.context.cookies()).encode())
    return f"Exported to {dest}"


@tool(group="cookies", scope="cookies.write", risk="critical", name="restore_session",
      security="Restores cookies ONLY from the agent's own cookie-exports dir; every cookie's domain is checked against the URL guard and domain policy. Approval in SAFE mode.")
async def import_cookies(ctx, filename: str) -> str:
    """Restore a saved browser session (cookies) from a private local file."""
    p = (_dir(ctx) / files.safe_filename(filename)).resolve()
    if not files.inside(_dir(ctx), p) or not p.is_file():
        raise ToolError("file must exist in the cookie-exports directory")
    cs = json.loads(p.read_text())
    if not isinstance(cs, list) or len(cs) > 500:
        raise ToolError("invalid cookie file")
    ok = []
    for c in cs:
        await ctx.check_url(f"https://{str(c.get('domain', '')).lstrip('.')}/")
        ok.append({k: c[k] for k in ("name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite") if k in c})
    await ctx.browser.context.add_cookies(ok)
    return f"Imported {len(ok)} cookies."
