from typing import Literal

from ..audit import redact_url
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
      security="Clears only the agent's own navigation log (not Chromium's on-disk history).")
async def clear_history(ctx) -> str:
    """Forget the navigation history log."""
    ctx.browser.history.clear()
    return "History log cleared."


@tool(group="session", scope="session.read",
      security="Read-only heuristic: reads the URL and body text. It never solves or bypasses a "
               "challenge; it only tells the agent to hand control to the human.")
async def session_guard(ctx) -> dict:
    """Is the page blank, a login wall, or a human-verification challenge? Never solves anything.

    Call this after a suspicious empty click or navigation. If `state` is login/challenge, ask
    the human to take over in the live view; do not attempt to log in or solve the challenge."""
    page = await ctx.page()
    info = await page.evaluate("""() => {
      const vis = el => { const r = el.getBoundingClientRect(), s = getComputedStyle(el);
        return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none'; };
      const body = (document.body ? document.body.innerText : '').trim();
      const low = body.toLowerCase().slice(0, 20000);
      const pw = [...document.querySelectorAll('input[type=password]')].some(vis);
      const ch = /(verify (you are|that you are) (a )?human|captcha|checkpoint|unusual traffic|security check|press and hold|are you a robot)/.exec(low);
      const login = /(log ?in|sign ?in|forgot (your )?password|create new account)/.exec(low);
      return {title: document.title, body_len: body.length,
        interactive: document.querySelectorAll('input,button,a[href],select,textarea').length,
        password_field: pw, challenge_words: ch ? ch[0] : '', login_words: login ? login[0] : '',
        body_head: body.slice(0, 300)};
    }""")
    url = page.url
    blank = url in ("", "about:blank") or (info["body_len"] == 0 and info["interactive"] == 0)
    if blank:
        state = "blank"
        hint = "The page is blank. Call recover_page to return to the last good URL, or navigate explicitly."
    elif info["challenge_words"]:
        state = "challenge"
        hint = ("A human-verification challenge is visible. Stop: ask the human to take over in the "
                "live view. Never try to solve or bypass it.")
    elif info["password_field"]:
        state = "login"
        hint = ("A login wall is visible. Ask the human to log in in the live view, then continue. "
                "Do not guess or type stolen credentials.")
    else:
        state = "ok"
        hint = "No blank page, login wall or challenge words detected."
    return {"url": url, "state": state, "blank": blank,
            "password_field": bool(info["password_field"]),
            "challenge_words": info["challenge_words"], "login_words": info["login_words"],
            "last_good_url": redact_url(ctx.browser.last_good_url) if ctx.browser.last_good_url else None,
            "hint": hint}


@tool(group="session", scope="browser.navigate", risk="medium",
      security="Navigates back to the last non-blank http(s) URL; the normal URL guard still applies.")
async def recover_page(ctx) -> str:
    """After a crash/blank tab, go back to the last page that loaded normally."""
    page = await ctx.page()
    if page.url.startswith(("http://", "https://")):
        return f"No recovery needed; already at {page.url}"
    url = ctx.browser.last_good_url
    if not url:
        raise ToolError("no previous page is remembered; navigate explicitly")
    await ctx.check_url(url)
    await ctx.browser.goto(page, url, wait_until="domcontentloaded")
    await ctx.browser.verify_page(page)
    return f"Recovered to {page.url}"
