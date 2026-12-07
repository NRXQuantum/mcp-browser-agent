"""Human-verification assistance.

Sites sometimes show a CAPTCHA / "are you human?" challenge. This module only DETECTS such pages. It never tries to
solve, bypass or farm them out: when one appears the agent pauses and the live view shows a small badge so YOU can
solve it with mouse/keyboard/touch (shared control). When the challenge disappears the agent resumes automatically.

Detection is deliberately conservative to avoid false positives on ordinary pages:
  * visible challenge iframes (reCAPTCHA / hCaptcha / Cloudflare Turnstile / Arkose) of a realistic size,
  * known interstitial URLs/titles (Google /sorry, Cloudflare "Just a moment...", PerimeterX "Press & Hold"),
  * text markers only on SHORT pages (a long article that merely mentions "captcha" is not a challenge).
"""
from __future__ import annotations

import asyncio
import time
from typing import Any

DETECT_JS = r"""() => {
  const host = location.hostname.toLowerCase(), path = location.pathname.toLowerCase(), href = location.href.toLowerCase();
  const title = (document.title || '').toLowerCase();
  const text = ((document.body && document.body.innerText) || '').slice(0, 4000).toLowerCase();
  const visible = (el, minW, minH) => { const r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    return r.width >= minW && r.height >= minH && cs.visibility !== 'hidden' && cs.display !== 'none' && cs.opacity !== '0'; };
  if (/(^|\.)google\.[a-z.]+$/.test(host) && path.startsWith('/sorry'))
    return {kind: 'google-unusual-traffic', hint: 'Google asks you to verify you are human.'};
  // HUMAN/PerimeterX's full-page block ("It needs a human touch"). #px-captcha is the
  // challenge container; the js.px-cloud.net sensor frame also appears on normal pages, so
  // never use that alone as the signal. The container can say "Loading challenge" before the
  // iframe becomes visible, and the user still needs to know to wait/hold.
  if (document.querySelector('#px-captcha') || title.includes('it needs a human touch') ||
      href.includes('px-captcha') ||
      [...document.querySelectorAll('iframe')].some(f => /captcha\.px-cdn\.net|perimeterx\.net/i.test(f.src || '')))
    return {kind: 'px-challenge', hint: 'HUMAN/PerimeterX check: press and hold the button until it finishes (often 8-10 seconds).'};
  if (href.includes('__cf_chl') || title === 'just a moment...' || title === 'attention required! | cloudflare' ||
      text.includes('checking if the site connection is secure') || text.includes('verify you are human by completing'))
    return {kind: 'cloudflare-challenge', hint: 'A Cloudflare check is waiting. Complete it, then it continues.'};
  const frames = [...document.querySelectorAll('iframe')];
  for (const f of frames) {
    const s = (f.src || '').toLowerCase();
    if (s.includes('google.com/recaptcha') || s.includes('recaptcha.net/recaptcha')) {
      if (s.includes('bframe') ? visible(f, 100, 100) : visible(f, 200, 60))
        return {kind: 'recaptcha', hint: 'Solve the reCAPTCHA.'};
    }
    if (s.includes('hcaptcha.com') && visible(f, 100, 50)) return {kind: 'hcaptcha', hint: 'Solve the hCaptcha.'};
    if (s.includes('challenges.cloudflare.com') && visible(f, 100, 50)) return {kind: 'turnstile', hint: 'Complete the Cloudflare check.'};
    if ((s.includes('arkoselabs.com') || s.includes('funcaptcha')) && visible(f, 100, 100)) return {kind: 'arkose', hint: 'Solve the puzzle.'};
  }
  const wantsHold = text.length < 2500 && (text.includes('press & hold') || text.includes('press and hold'));
  if (wantsHold)
    return {kind: 'human-check', hint: 'Press and hold the button until it finishes (often 8-10 seconds).'};
  if (text.length < 2500 && (text.includes('are you a robot') ||
      text.includes("i'm not a robot") || text.includes('verify you are human') || text.includes('confirm you are human') ||
      text.includes('unusual traffic from your computer') || text.includes('it needs a human touch') ||
      title.includes('captcha') || title.includes('are you a human') ||
      title.includes('human verification')))
    return {kind: 'human-check', hint: 'The site wants to confirm you are human.'};
  return null;
}"""


async def detect(page: Any) -> dict[str, str] | None:
    """Run the detector in the main frame. Never raises (a navigating page simply returns None)."""
    try:
        url = page.url
        if url.split(":", 1)[0].lower() not in ("http", "https"):
            return None
        return await asyncio.wait_for(page.evaluate(DETECT_JS), 3)
    except Exception:
        return None


class VerificationMonitor:
    """Watches the active page; drives pause/takeover + notifications through the Runtime."""

    def __init__(self, rt: Any, browser: Any):
        self.rt, self.bm = rt, browser
        self._task: asyncio.Task | None = None
        self._dismissed: tuple[str, str] | None = None     # (kind, url) the user chose to skip
        self._clear_streak = 0

    def start(self) -> None:
        if not self._task:
            self._task = asyncio.ensure_future(self._loop())

    def stop(self) -> None:
        if self._task:
            self._task.cancel()
            self._task = None

    def nudge(self) -> None:
        """Called on load/navigation: check soon instead of waiting for the next poll."""
        asyncio.get_running_loop().call_later(0.6, lambda: asyncio.ensure_future(self.check()))

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(2.0)
            try:
                await self.check()
            except Exception:
                pass

    async def check(self) -> None:
        rt = self.rt
        if not rt.human_verification_enabled or self.bm._closing or not self.bm.pages:
            if rt.verification and not rt.human_verification_enabled:
                self._cleared("disabled")
            return
        page = self.bm.pages[self.bm.active]
        found = await detect(page)
        cur = rt.verification
        if found and not cur:
            key = (found["kind"], self.bm.current_url_hint() or "")
            if self._dismissed == key:
                return
            self._dismissed = None
            self._raise(found, page.url)
        elif found and cur:
            self._clear_streak = 0
        elif not found and cur:
            self._clear_streak += 1
            if self._clear_streak >= 2:                   # two clean polls: avoids flicker between challenge steps
                self._cleared("solved")

    def _raise(self, found: dict[str, str], url: str) -> None:
        from .audit import redact_url
        rt = self.rt
        self._clear_streak = 0
        rt.verification = {"kind": found["kind"], "hint": found["hint"], "url": redact_url(url), "since": time.time()}
        rt.audit.write("human_verification", state="needed", kind=found["kind"], url=redact_url(url))
        # No automatic takeover: shared control already lets the human interact, and the agent
        # waits because rt.verification is set. The badge is deliberately small.
        rt.bus.publish({"t": "verification", "state": "needed", **rt.verification})
        rt.publish_state()

    def _cleared(self, why: str) -> None:
        rt = self.rt
        if not rt.verification:
            return
        rt.audit.write("human_verification", state="cleared", reason=why)
        rt.verification = None
        rt.bus.publish({"t": "verification", "state": "cleared", "reason": why})
        rt.publish_state()

    def user_skipped(self) -> None:
        """The user released control while the challenge was still showing: stop nagging for this page."""
        v = self.rt.verification
        if v:
            self._dismissed = (v["kind"], v["url"])
            self._cleared("skipped")

    def force_clear(self) -> None:
        self._cleared("disabled")
