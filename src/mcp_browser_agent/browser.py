"""BrowserManager: isolated Chromium, tab tracking, request guard, screencast, human-like input."""
from __future__ import annotations

import asyncio
import fnmatch
import os
import random
import shutil
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import urljoin
from typing import Any

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from . import files
from .approvals import Denied
from .audit import redact_url
from .runtime import Runtime
from .urlguard import Blocked

SEARCH_ENGINES = {
    "duckduckgo": "https://duckduckgo.com/?q={query}", "google": "https://www.google.com/search?q={query}",
    "bing": "https://www.bing.com/search?q={query}", "brave": "https://search.brave.com/search?q={query}",
    "yandex": "https://yandex.com/search/?text={query}", "startpage": "https://www.startpage.com/do/search?q={query}",
    "ecosia": "https://www.ecosia.org/search?q={query}", "wikipedia": "https://en.wikipedia.org/w/index.php?search={query}",
}
def _on_termux() -> bool:
    """True inside Termux (Python <3.13 reports sys.platform == 'linux')."""
    return sys.platform == "android" or "com.termux" in os.environ.get("PREFIX", "")


def _android_chromium() -> str | None:
    """Return a system Chromium on Termux/Android (Playwright ships no Android browser)."""
    if not _on_termux():
        return None
    for name in ("chromium-browser", "chromium"):
        path = shutil.which(name)
        if path:
            return path
    return None


GET_INFO_JS = """el => { const t=(el.type||'').toLowerCase(), ac=(el.autocomplete||'').toLowerCase();
 const hay=((el.name||'')+' '+(el.id||'')+' '+(el.getAttribute('aria-label')||'')+' '+(el.placeholder||'')).toLowerCase();
 const form=el.form||el.closest('form');
 const pay=/cc-|card|cvv|cvc|iban|routing|account.?number|ssn/.test(ac+' '+hay);
 const hasPw=!!(form&&form.querySelector('input[type=password]'));
 const hasPay=!!(form&&[...form.querySelectorAll('input')].some(i=>/cc-|card|cvv|cvc|iban/.test(((i.autocomplete||'')+' '+(i.name||'')+' '+(i.id||'')).toLowerCase())));
 return {tag:el.tagName.toLowerCase(), type:t, password:t==='password', payment:pay, file:t==='file',
  submit:(t==='submit'||(el.tagName==='BUTTON'&&(t===''||t==='submit'))), hasPw, hasPay,
  text:(el.innerText||el.value||el.getAttribute('aria-label')||'').trim().slice(0,80)}; }"""


class BrowserManager:
    def __init__(self, rt: Runtime):
        self.rt = rt
        self.s = rt.settings
        self.pw = None
        self.browser: Browser | None = None
        self.context: BrowserContext | None = None
        self.pages: list[Page] = []
        self.active = 0
        self.cursor = (self.s.viewport_width // 2, self.s.viewport_height // 2)
        self.viewers = 0
        self.last_frame: dict | None = None
        self._cast_page: Page | None = None
        self._cdp = None
        self.search_engines = dict(SEARCH_ENGINES)
        self.engine = self.s.default_search_engine
        self.blocked_patterns: list[str] = []
        self.console: list[dict] = []
        self.errors: list[dict] = []
        self.netlog: list[dict] = []
        self.netlog_on = False
        self.dialogs: list[dict] = []
        self.dialog_policy = "dismiss"
        self.downloads: list[dict] = []
        self.history: list[dict] = []
        self.pinned: set[Page] = set()
        self._tmp_profile: str | None = None
        self.user_keys = 0
        self.user_clicks = 0
        self._closing = False
        rt.browser = self

    # -- lifecycle -------------------------------------------------------------------------
    async def start(self) -> None:
        s = self.s
        self.pw = await async_playwright().start()
        args = ["--disable-extensions", "--disable-sync", "--no-first-run", "--disable-background-networking",
                "--deny-permission-prompts", "--disable-features=Translate,PasswordLeakDetection,AutofillServerCommunication",
                "--password-store=basic", "--disable-save-password-bubble", "--disable-component-update"]
        if _on_termux():
            # Android/Termux: small /dev/shm and an unreliable sandbox namespace.
            args.append("--disable-dev-shm-usage")
            if os.environ.get("MBA_CHROMIUM_NO_SANDBOX", "1").strip().lower() not in ("0", "false", "no", "off"):
                args.append("--no-sandbox")
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            args.append("--no-sandbox")   # Chromium refuses to run as root otherwise
            self.rt.audit.write("warning", msg="running as root: Chromium OS sandbox disabled; prefer a non-root user")
        launch: dict[str, Any] = {"headless": s.headless, "args": args}
        if s.browser_path:
            launch["executable_path"] = s.browser_path
        elif not s.cdp_url:
            system_chromium = _android_chromium()   # Playwright publishes no Android wheel
            if system_chromium:
                launch["executable_path"] = system_chromium
                self.rt.audit.write("browser_path", msg=f"auto-detected Termux Chromium: {system_chromium}")
        if s.proxy:
            launch["proxy"] = {"server": s.proxy}
        ctx_opts: dict[str, Any] = dict(
            viewport={"width": s.viewport_width, "height": s.viewport_height}, accept_downloads=True,
            permissions=[], service_workers="block", ignore_https_errors=False, java_script_enabled=True)
        if s.cdp_url:
            self.browser = await self.pw.chromium.connect_over_cdp(s.cdp_url)
            self.context = await self.browser.new_context(**ctx_opts)  # NEW isolated context, never the default one
        elif s.profile:
            pdir = Path(s.home) / "profiles" / files.safe_filename(s.profile)
            pdir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.context = await self.pw.chromium.launch_persistent_context(str(pdir), **launch, **ctx_opts)
        else:
            self.browser = await self.pw.chromium.launch(**launch)
            self.context = await self.browser.new_context(**ctx_opts)
        await self.context.route("**/*", self._route)
        await self.context.route_web_socket("**/*", self._route_ws)
        self.context.on("page", self._on_page)
        for p in self.context.pages:
            self._on_page(p)
        if not self.pages:
            await self.context.new_page()

    async def stop(self) -> None:
        self._closing = True
        try:
            if self.context:
                await self.context.close()
            if self.browser:
                await self.browser.close()
            if self.pw:
                await self.pw.stop()
        finally:
            if self._tmp_profile:
                shutil.rmtree(self._tmp_profile, ignore_errors=True)

    # -- request guard (defense in depth: every request incl. redirects & subresources) -------
    async def _route(self, route) -> None:
        req = route.request
        try:
            top = req.is_navigation_request() and req.frame.parent_frame is None
            if top:
                await self.rt.authorize_navigation(req.url, top_level=True)
            else:
                await self.rt.guard.check(req.url, top_level=False)
            if self.blocked_patterns and any(fnmatch.fnmatch(req.url, p) for p in self.blocked_patterns):
                raise Blocked("blocked by block_urls rule")
        except (Blocked, Denied) as e:
            self.rt.audit.write("request_blocked", url=req.url, reason=str(e)[:200], kind=req.resource_type)
            self.rt.bus.publish({"t": "blocked", "url": redact_url(req.url), "reason": str(e)[:200]})
            await _safe(route.abort("blockedbyclient"))
            return
        except Exception as e:  # fail closed
            self.rt.audit.write("request_blocked", url=req.url, reason=f"guard error {type(e).__name__}")
            await _safe(route.abort("failed"))
            return
        if self.netlog_on:
            self.netlog.append({"ts": time.time(), "method": req.method, "url": redact_url(req.url), "type": req.resource_type})
            del self.netlog[:-500]
        if req.resource_type == "media":      # streamed media can't be buffered; documented residual gap (see docs/SECURITY_MODEL.md)
            await _safe(route.continue_())
            return
        # Playwright does not re-route redirect hops, so we fetch WITHOUT following redirects, validate
        # every Location ourselves, and let the browser follow it as a fresh (re-validated) request.
        try:
            resp = await route.fetch(max_redirects=0, timeout=30000)
            loc = resp.headers.get("location")
            if 300 <= resp.status < 400 and loc:
                target = urljoin(req.url, loc)
                if top:
                    await self.rt.authorize_navigation(target, top_level=True)
                else:
                    await self.rt.guard.check(target, top_level=False)
            await route.fulfill(response=resp)
        except (Blocked, Denied) as e:
            self.rt.audit.write("request_blocked", url=req.url, reason=f"redirect: {str(e)[:200]}", kind=req.resource_type)
            self.rt.bus.publish({"t": "blocked", "url": redact_url(req.url), "reason": f"redirect: {str(e)[:160]}"})
            await _safe(route.abort("blockedbyclient"))
        except Exception:
            await _safe(route.abort("failed"))

    async def _route_ws(self, ws) -> None:
        try:
            await self.rt.guard.check(ws.url, top_level=False)
        except Blocked as e:
            self.rt.audit.write("request_blocked", url=ws.url, reason=str(e)[:200], kind="websocket")
            await _safe(ws.close(code=1008, reason="blocked"))
            return
        ws.connect_to_server()

    # -- pages -------------------------------------------------------------------------------
    def _on_page(self, page: Page) -> None:
        if page in self.pages:
            return
        self.pages.append(page)
        page.on("close", lambda _p=page: self._on_close(_p))
        page.on("dialog", lambda d: asyncio.ensure_future(self._on_dialog(d)))
        page.on("console", lambda m: self._log(self.console, {"type": m.type, "text": m.text[:500]}))
        page.on("pageerror", lambda e: self._log(self.errors, {"error": str(e)[:500]}))
        page.on("download", lambda d: asyncio.ensure_future(self._on_download(d)))
        page.on("framenavigated", lambda f, _p=page: asyncio.ensure_future(self._on_nav(_p, f)))
        self.active = len(self.pages) - 1
        self.rt.bus.publish({"t": "tabs", "tabs": self.tab_info()})
        if self.viewers:
            asyncio.ensure_future(self._restart_cast())

    def _on_close(self, page: Page) -> None:
        if page in self.pages:
            self.pages.remove(page)
        self.pinned.discard(page)
        self.active = max(0, min(self.active, len(self.pages) - 1))
        if not self.pages and self.context and not self._closing:
            asyncio.ensure_future(self.context.new_page())
        self.rt.bus.publish({"t": "tabs", "tabs": self.tab_info()})
        if self.viewers:
            asyncio.ensure_future(self._restart_cast())

    @staticmethod
    def _log(buf: list, item: dict) -> None:
        item["ts"] = time.time()
        buf.append(item)
        del buf[:-200]

    async def _on_nav(self, page: Page, frame) -> None:
        if frame != page.main_frame:
            return
        url = page.url
        scheme = url.split(":", 1)[0].lower()
        if scheme not in ("http", "https", "about", "chrome-error"):   # fail-safe: never sit on file:/chrome: etc.
            self.rt.audit.write("forbidden_scheme_reset", scheme=scheme)
            await _safe(page.goto("about:blank"))
            return
        self.history.append({"ts": time.time(), "url": redact_url(url)})
        del self.history[:-500]
        self.rt.bus.publish({"t": "nav", "url": redact_url(url), "tabs": self.tab_info()})

    async def _on_dialog(self, d) -> None:
        self.dialogs.append({"type": d.type, "message": d.message[:300], "ts": time.time()})
        del self.dialogs[:-50]
        self.rt.bus.publish({"t": "dialog", "type": d.type, "message": d.message[:200]})
        if d.type == "beforeunload" or self.dialog_policy == "accept":
            await _safe(d.accept())
        else:
            await _safe(d.dismiss())

    async def _on_download(self, d) -> None:
        name = files.safe_filename(d.suggested_filename)
        rec = {"name": name, "url": redact_url(d.url), "status": "pending", "ts": time.time()}
        self.downloads.append(rec)
        try:
            blocked, note = files.classify(name, allow_risky=self.s.allow_risky_downloads)
            if blocked:
                rec.update(status="blocked", note=note)
                await _safe(d.cancel())
                self.rt.audit.write("download_blocked", name=name, reason=note)
                return
            if self.rt.mode == "safe":
                await self.rt.approvals.request("action", f"Save download {name!r} to the sandbox?", risk="high",
                                                details={"name": name, "url": redact_url(d.url), "warning": note})
            dest = files.unique_path(self.s.downloads_dir, name)
            await d.save_as(str(dest))
            head = dest.read_bytes()[:16]
            blocked, note2 = files.classify(name, head, self.s.allow_risky_downloads)
            if blocked:
                dest.unlink(missing_ok=True)
                rec.update(status="blocked", note=note2)
                self.rt.audit.write("download_blocked", name=name, reason=note2)
                return
            os.chmod(dest, 0o600)
            rec.update(status="saved", path=str(dest), size=dest.stat().st_size, note=note or note2)
            self.rt.audit.write("download_saved", name=dest.name, size=rec["size"], warning=note)
        except Denied:
            rec["status"] = "denied"
            await _safe(d.cancel())
        except Exception as e:
            rec.update(status="error", note=str(e)[:200])

    def tab_info(self) -> list[dict]:
        return [{"index": i, "url": redact_url(p.url), "active": i == self.active, "pinned": p in self.pinned}
                for i, p in enumerate(self.pages)]

    def current_url_hint(self) -> str | None:
        return redact_url(self.pages[self.active].url) if self.pages else None

    async def active_page(self) -> Page:
        if not self.pages:
            await self.context.new_page()
        return self.pages[self.active]

    # -- element helpers -----------------------------------------------------------------------
    async def locator(self, page: Page, ref: str | None = None, selector: str | None = None):
        if ref:
            if not str(ref).isdigit():
                raise ValueError("ref must be a number from the latest snapshot")
            sel = f'[data-mba-ref="{int(ref)}"]'
        elif selector:
            sel = selector
        else:
            raise ValueError("provide ref (from snapshot) or selector")
        loc = page.locator(sel).first
        try:
            await loc.wait_for(state="attached", timeout=5000)
        except Exception:
            raise ValueError("element not found; take a fresh snapshot (refs change after navigation)")
        return loc

    async def info(self, loc) -> dict:
        try:
            return await loc.evaluate(GET_INFO_JS)
        except Exception:
            return {}

    # -- human-like input ----------------------------------------------------------------------
    async def move_mouse(self, page: Page, x: float, y: float) -> None:
        cx, cy = self.cursor
        dist = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
        steps = int(max(4, min(35, dist / 30)))
        self.rt.bus.publish({"t": "cursor", "x": x, "y": y, "ms": int(steps * 12)})
        await page.mouse.move(x, y, steps=steps)
        self.cursor = (x, y)

    async def click_at(self, page: Page, x: float, y: float, button: str = "left", count: int = 1) -> None:
        await self.move_mouse(page, x, y)
        self.rt.bus.publish({"t": "click", "x": x, "y": y, "button": button, "count": count})
        await page.mouse.click(x, y, button=button, click_count=count, delay=random.randint(30, 90))

    async def click_locator(self, page: Page, loc, button: str = "left", count: int = 1) -> None:
        await loc.scroll_into_view_if_needed(timeout=5000)
        box = await loc.bounding_box()
        if not box:
            raise ValueError("element has no visible box")
        x = box["x"] + box["width"] * random.uniform(0.3, 0.7)
        y = box["y"] + box["height"] * random.uniform(0.3, 0.7)
        await self.click_at(page, x, y, button, count)

    async def type_text(self, page: Page, text: str, secret: bool = False) -> None:
        self.rt.bus.publish({"t": "keys", "text": "•" * len(text) if secret else text, "secret": secret})
        for ch in text:
            if ch == "\n":
                await page.keyboard.press("Enter")
            else:
                await page.keyboard.type(ch)
            await asyncio.sleep(random.uniform(0.01, 0.045))

    # -- screencast (live view) ----------------------------------------------------------------
    async def viewer_added(self) -> None:
        self.viewers += 1
        if self.viewers == 1:
            await self._restart_cast()
        elif self.last_frame:
            self.rt.bus.publish(self.last_frame)

    async def viewer_removed(self) -> None:
        self.viewers = max(0, self.viewers - 1)
        if self.viewers == 0:
            await self._stop_cast()

    async def _stop_cast(self) -> None:
        if self._cdp:
            await _safe(self._cdp.send("Page.stopScreencast"))
            await _safe(self._cdp.detach())
        self._cdp, self._cast_page = None, None

    async def _restart_cast(self) -> None:
        await self._stop_cast()
        if not self.pages or self.viewers == 0:
            return
        page = self.pages[self.active]
        try:
            cdp = await self.context.new_cdp_session(page)
            cdp.on("Page.screencastFrame", lambda p: asyncio.ensure_future(self._frame(cdp, p)))
            await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 60, "maxWidth": self.s.viewport_width,
                                                     "maxHeight": self.s.viewport_height, "everyNthFrame": 1})
            self._cdp, self._cast_page = cdp, page
        except Exception as e:
            self.rt.audit.write("screencast_error", error=str(e)[:200])

    async def _frame(self, cdp, p: dict) -> None:
        await _safe(cdp.send("Page.screencastFrameAck", {"sessionId": p["sessionId"]}))
        md = p.get("metadata", {})
        self.last_frame = {"t": "frame", "data": p["data"], "w": md.get("deviceWidth", self.s.viewport_width),
                           "h": md.get("deviceHeight", self.s.viewport_height)}
        self.rt.bus.publish(self.last_frame)

    async def switch_tab(self, index: int) -> None:
        if not 0 <= index < len(self.pages):
            raise ValueError("no such tab")
        self.active = index
        await _safe(self.pages[index].bring_to_front())
        self.rt.bus.publish({"t": "tabs", "tabs": self.tab_info()})
        if self.viewers:
            await self._restart_cast()

    # -- user takeover input (from the authenticated live view) ---------------------------------
    async def user_input(self, m: dict) -> None:
        if not self.rt.takeover:
            return
        page = await self.active_page()
        t = m.get("t")
        try:
            if t == "mouse":
                x, y = float(m["x"]), float(m["y"])
                self.cursor = (x, y)
                typ, btn = m.get("type"), m.get("button", "left")
                if btn not in ("left", "right", "middle"):
                    btn = "left"
                if typ == "move":
                    await page.mouse.move(x, y)
                elif typ == "down":
                    await page.mouse.move(x, y)
                    await page.mouse.down(button=btn)
                elif typ == "up":
                    await page.mouse.up(button=btn)
                    self.user_clicks += 1
                elif typ == "wheel":
                    await page.mouse.move(x, y)
                    await page.mouse.wheel(float(m.get("dx", 0)), float(m.get("dy", 0)))
            elif t == "key":
                key = str(m.get("key", ""))[:30]
                if m.get("type") == "down":
                    await page.keyboard.down(key)
                    self.user_keys += 1
                else:
                    await page.keyboard.up(key)
            elif t == "text":
                await page.keyboard.insert_text(str(m.get("text", ""))[:2000])
                self.user_keys += len(str(m.get("text", "")))
        except Exception:
            pass  # bad key names etc. are ignored; never crash the channel


async def _safe(aw) -> Any:
    try:
        return await aw
    except Exception:
        return None
