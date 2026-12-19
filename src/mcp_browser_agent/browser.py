"""BrowserManager: isolated Chromium, tab tracking, request guard, screencast, human-like input."""
from __future__ import annotations

import asyncio
import fnmatch
import math
import os
import random
import shutil
import socket
import sys
import tempfile
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urljoin, urlparse
from typing import Any

from playwright.async_api import Browser, BrowserContext, Page, async_playwright

from . import files
from .approvals import Denied
from .audit import redact_url
from .runtime import Runtime
from .snapshot import REF_RESOLVE_JS
from .urlguard import Blocked
from .verification import VerificationMonitor, detect

SEARCH_ENGINES = {
    "duckduckgo": "https://duckduckgo.com/?q={query}", "google": "https://www.google.com/search?q={query}",
    "bing": "https://www.bing.com/search?q={query}", "brave": "https://search.brave.com/search?q={query}",
    "yandex": "https://yandex.com/search/?text={query}", "startpage": "https://www.startpage.com/do/search?q={query}",
    "ecosia": "https://www.ecosia.org/search?q={query}", "wikipedia": "https://en.wikipedia.org/w/index.php?search={query}",
}


# Chromium flags for Tor mode: no non-proxied WebRTC UDP, no QUIC (UDP bypasses a SOCKS proxy),
# no DNS prefetch (avoids hostname leaks before the proxied request).
TOR_CHROMIUM_ARGS = (
    "--disable-quic",
    "--dns-prefetch-disable",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
)
TOR_CDP_ENV = "MBA_TOR_CDP"      # set by the Termux launcher after it applies the same flags
# Chromium 158's HTTPS-First Balanced Mode upgrades http://<name>.onion to HTTPS. Onion
# services are plain HTTP (Tor already encrypts the hop), so the upgrade fails TLS and
# Chromium surfaces "ERR_BLOCKED_BY_CLIENT". Turn it off for both Tor modes.
TOR_HTTPS_FIRST_FEATURE = "HttpsFirstBalancedMode"


def tor_chromium_args() -> list[str]:
    return list(TOR_CHROMIUM_ARGS)


def chromium_base_args(s: Any) -> list[str]:
    """Baseline Chromium flags for the agent's own browser launch."""
    disabled_features = "Translate,PasswordLeakDetection,AutofillServerCommunication"
    if s.tor or s.tor_vpn:
        disabled_features += "," + TOR_HTTPS_FIRST_FEATURE
    return ["--disable-extensions", "--disable-sync", "--no-first-run", "--disable-background-networking",
            f"--disable-features={disabled_features}",
            "--password-store=basic", "--disable-save-password-bubble", "--disable-component-update",
            "--enable-unsafe-swiftshader", "--force-color-profile=srgb", "--force-device-scale-factor=1",
            f"--window-size={s.viewport_width},{s.viewport_height}"]


# One of the longest-lived onion sites; only Tor's DNSPort resolves .onion names (RFC 7686),
# so a successful lookup is a strong signal that the device's DNS goes through Tor.
TOR_VPN_CHECK_HOST = "duckduckgogg42xjoc72x3sjasowoarfbgcmvfimaftt6twagswzczad.onion"


async def probe_tor_vpn(timeout: float = 4.0) -> tuple[bool, str]:
    """Fail closed unless a device-wide Tor VPN is resolving names through Tor.

    Checks that the system resolver returns an address for a .onion hostname. No browser
    proxy is involved: when the VPN is up the OS routes this lookup through Tor's DNSPort.
    """
    loop = asyncio.get_running_loop()
    try:
        infos = await asyncio.wait_for(
            loop.getaddrinfo(TOR_VPN_CHECK_HOST, 80, family=socket.AF_UNSPEC, proto=socket.IPPROTO_TCP),
            timeout)
    except (OSError, asyncio.TimeoutError) as e:
        # Android's resolver raises socket.gaierror (an OSError) for unknown .onion names.
        return False, f"{TOR_VPN_CHECK_HOST} did not resolve ({type(e).__name__})"
    addrs = sorted({info[4][0] for info in infos if info[4]})
    if not addrs:
        return False, f"{TOR_VPN_CHECK_HOST} resolved to no address"
    return True, addrs[0]


async def probe_tor_socks(port: int, timeout: float = 2.0) -> None:
    """Fail closed unless a SOCKS5 endpoint answers at 127.0.0.1:<port>."""
    endpoint = f"127.0.0.1:{int(port)}"
    writer = None
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", int(port)), timeout)
        writer.write(b"\x05\x01\x00")          # SOCKS5, one method: no authentication
        await writer.drain()
        reply = await asyncio.wait_for(reader.readexactly(2), timeout)
        if reply != b"\x05\x00":
            raise RuntimeError(f"Tor SOCKS5 proxy at {endpoint} refused no-auth handshake")
    except RuntimeError:
        raise
    except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, EOFError, ValueError) as e:
        raise RuntimeError(
            f"Tor is required but no SOCKS5 proxy is reachable at {endpoint} "
            f"({type(e).__name__}). Start Tor/Orbot or pass --tor-port; refusing to connect directly.") from e
    finally:
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass


def blocked_event(url: str, reason: str, top_level: bool = False) -> dict:
    """Activity-feed event for a blocked request.

    Subresources whose DNS answer is a sinkhole address (0.0.0.0 / ::) are grouped into one
    "tracker/ad requests" line instead of flooding the feed (common with a DNS ad-blocker).
    The audit log still records every single blocked request.
    """
    if not top_level and (reason.startswith("address 0.0.0.0 is ") or reason.startswith("address :: is ")):
        return {"t": "blocked_group", "category": "sinkhole", "count": 1,
                "host": (urlparse(url).hostname or "")}
    return {"t": "blocked", "url": redact_url(url), "reason": reason[:200]}


# -- human-like pointer paths ---------------------------------------------------------------
# The agent must not teleport the mouse in a perfectly straight line: sites can score mouse
# trajectories (constant speed, no curvature, no correction). This is an independent Python
# implementation of the ideas popularised by Xetera/ghost-cursor (MIT):
#   * a cubic Bézier path with random control points on one side of the straight line,
#   * Fitts's law to choose more steps for longer / smaller targets,
#   * occasional overshoot + correction on long moves,
#   * small jitter, variable step timing and micro-pauses.
# https://github.com/Xetera/ghost-cursor  (MIT, © Xetera)
# WindMouse (GPLv3) was deliberately not copied; this project is MIT.
def _bezier_point(p0: tuple[float, float], p1: tuple[float, float],
                  p2: tuple[float, float], p3: tuple[float, float], t: float) -> tuple[float, float]:
    mt = 1.0 - t
    a, b, c, d = mt * mt * mt, 3 * mt * mt * t, 3 * mt * t * t, t * t * t
    return (p0[0] * a + p1[0] * b + p2[0] * c + p3[0] * d,
            p0[1] * a + p1[1] * b + p2[1] * c + p3[1] * d)


def _curve_points(start: tuple[float, float], end: tuple[float, float], steps: int,
                  rng, curvature: float = 1.0) -> list[tuple[float, float]]:
    sx, sy = start
    ex, ey = end
    dx, dy = ex - sx, ey - sy
    dist = math.hypot(dx, dy)
    if dist < 1.0:
        return [end]
    ux, uy = dx / dist, dy / dist
    nx, ny = -uy, ux                                  # unit normal (curve side)
    spread = min(180.0, max(2.0, dist * rng.uniform(0.06, 0.20) * curvature))
    side = -1.0 if rng.random() < 0.5 else 1.0
    # Both control points stay on ONE side; two-sided wobble looks robotic.
    t1, t2 = rng.uniform(0.15, 0.40), rng.uniform(0.60, 0.85)
    o1, o2 = spread * rng.uniform(0.35, 1.0), spread * rng.uniform(0.25, 0.85)
    c1 = (sx + dx * t1 + nx * side * o1, sy + dy * t1 + ny * side * o1)
    c2 = (sx + dx * t2 + nx * side * o2, sy + dy * t2 + ny * side * o2)
    pts: list[tuple[float, float]] = []
    steps = max(4, steps)
    for i in range(1, steps + 1):
        p = _bezier_point(start, c1, c2, end, i / steps)
        if i < steps:                                 # never jitter the final landing point
            p = (p[0] + rng.uniform(-0.8, 0.8), p[1] + rng.uniform(-0.8, 0.8))
        pts.append(p)
    pts[-1] = end
    return pts


def human_mouse_path(start: tuple[float, float], end: tuple[float, float], target_width: float = 100.0,
                     bounds: tuple[float, float] | None = None,
                     rng: random.Random | None = None) -> list[tuple[float, float]]:
    """Return a plausible human-ish path from `start` to `end` as (x, y) points.

    `target_width` is the clickable width (Fitts's law). `bounds` is the viewport (w, h) so
    overshoot/jitter cannot leave the page. Pass a seeded `random.Random` for deterministic tests.
    """
    rng = rng or random
    dist = math.hypot(end[0] - start[0], end[1] - start[1])
    if dist < 1.5:
        return [end]
    width = max(4.0, min(float(target_width or 100.0), 1200.0))
    difficulty = math.log2(max(1.0, dist) / width + 1.0)
    steps = int(max(10, min(64, round(8 + difficulty * 10))))
    curvature = min(1.0, max(0.30, width / 180.0))    # small targets get a tighter approach

    def clamp(p: tuple[float, float]) -> tuple[float, float]:
        if not bounds:
            return p
        return (min(max(1.0, p[0]), max(1.0, bounds[0] - 2.0)),
                min(max(1.0, p[1]), max(1.0, bounds[1] - 2.0)))

    pts: list[tuple[float, float]]
    if dist > 480 and rng.random() < 0.55:
        # Long moves often overshoot a little, then correct. Keep the correction short.
        ux, uy = (end[0] - start[0]) / dist, (end[1] - start[1]) / dist
        over_dist = min(90.0, max(16.0, dist * 0.12)) * rng.uniform(0.55, 1.0)
        lateral = over_dist * rng.uniform(-0.35, 0.35)
        over = clamp((end[0] + ux * over_dist - uy * lateral,
                      end[1] + uy * over_dist + ux * lateral))
        if math.hypot(over[0] - end[0], over[1] - end[1]) > 4.0:
            first = max(8, int(steps * 0.72))
            pts = (_curve_points(start, over, first, rng, curvature)
                   + _curve_points(over, end, max(6, steps - first), rng, curvature))
        else:
            pts = _curve_points(start, end, steps, rng, curvature)
    else:
        pts = _curve_points(start, end, steps, rng, curvature)
    return [clamp(p) for p in pts] or [clamp(end)]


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


_BROWSER_NAMES = {
    "brave": ("brave-browser", "brave", "brave-browser-stable"),
    "chrome": ("google-chrome", "google-chrome-stable", "chrome"),
    "chromium": ("chromium", "chromium-browser"),
    "edge": ("microsoft-edge", "microsoft-edge-stable", "msedge"),
}

# Common desktop install locations (the launcher/PATH may not include them).
_BROWSER_PATHS = {
    "brave": ("/usr/bin/brave-browser", "/opt/brave.com/brave/brave",
              "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
              r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe"),
    "chrome": ("/usr/bin/google-chrome", "/opt/google/chrome/chrome",
               "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
               r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    "chromium": ("/usr/bin/chromium", "/usr/bin/chromium-browser", "/snap/bin/chromium",
                 "/Applications/Chromium.app/Contents/MacOS/Chromium"),
    "edge": ("/usr/bin/microsoft-edge", "/opt/microsoft/msedge/msedge",
             "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
             r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
}


def detect_browsers() -> dict[str, str]:
    """Installed Chromium-family browsers, by simple name. Termux reports its system Chromium."""
    found: dict[str, str] = {}
    seen: set[str] = set()
    for name, binaries in _BROWSER_NAMES.items():
        for b in binaries:
            path = shutil.which(b)
            if path:
                real = os.path.realpath(path)
                if real not in seen:
                    found[name] = path
                    seen.add(real)
                break
    for name, paths in _BROWSER_PATHS.items():
        if name in found:
            continue
        for p in paths:
            if os.path.isfile(p) and os.access(p, os.X_OK):
                real = os.path.realpath(p)
                if real not in seen:
                    found[name] = p
                    seen.add(real)
                break
    android = _android_chromium()
    if android and "chromium" not in found:
        found["chromium"] = android
    return found


def pick_browser(choice: str | None, detected: dict[str, str]) -> str | None:
    """Resolve an explicit choice or a sensible default. None means Playwright's bundled Chromium."""
    if choice and choice not in ("auto", ""):
        return detected.get(choice)
    if _on_termux():
        return detected.get("chromium")
    # Desktop: use whichever real browser is installed (the CLI asks when both Brave and
    # Chrome/Chromium are present and no explicit choice was made).
    for name in ("chrome", "chromium", "brave", "edge"):
        if name in detected:
            return detected[name]
    return None


def _full_chromium_available(pw) -> bool:
    try:
        return Path(pw.chromium.executable_path).exists()
    except Exception:
        return False


def _exe_version(exe: str | None) -> str | None:
    """`chrome --version` -> '159.0.8154.6' (no browser launch needed)."""
    import re
    import subprocess
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=10).stdout
        m = re.search(r"(\d+\.\d+\.\d+\.\d+)", out)
        return m.group(1) if m else None
    except Exception:
        return None


# Compatibility fixes for the obvious automation tells (own code; ideas from the public
# puppeteer-extra-plugin-stealth list, MIT, (c) berstend, and the patchright project, Apache-2.0;
# no third-party code copied). Each patch is a no-op when the browser already behaves like normal
# Chrome, so the full "chromium" channel (new headless) is barely touched.
STEALTH_JS = """(() => {
  const def = (o, k, v) => { try { Object.defineProperty(o, k, v); } catch (e) {} };
  const nativeToString = Function.prototype.toString;
  const patched = new WeakSet();
  const mark = (fn, name) => { try { patched.add(fn); Object.defineProperty(fn, 'name', { value: name, configurable: true }); } catch (e) {} return fn; };
  try {
    Function.prototype.toString = mark(function toString() {
      if (patched.has(this)) return 'function ' + (this.name || '') + '() { [native code] }';
      return nativeToString.call(this);
    }, 'toString');
  } catch (e) {}

  if (navigator.webdriver === true)
    def(Navigator.prototype, 'webdriver', { get: mark(() => false, 'get webdriver'), configurable: true });

  if (!window.chrome) {
    def(window, 'chrome', { value: { app: { isInstalled: false }, runtime: {}, loadTimes() {}, csi() {} }, configurable: true, writable: true });
  }
  // Headless Chromium leaves chrome.runtime undefined on ordinary pages; a normal Chrome
  // exposes it (with an undefined id outside extensions). Some bot checks look for it.
  try {
    if (window.chrome && !window.chrome.runtime) {
      const noop = mark(function noop() {}, 'noop');
      def(window.chrome, 'runtime', { value: {
        id: undefined,
        connect: mark(function connect() { throw new Error('Could not establish connection. Receiving end does not exist.'); }, 'connect'),
        sendMessage: mark(function sendMessage() { throw new Error('Could not establish connection. Receiving end does not exist.'); }, 'sendMessage'),
        getManifest: mark(function getManifest() { return {}; }, 'getManifest'),
        onConnect: { addListener: noop, removeListener: noop, hasListener: () => false },
        onMessage: { addListener: noop, removeListener: noop, hasListener: () => false },
      }, configurable: true });
    }
  } catch (e) {}

  try {
    if (navigator.plugins.length === 0 && typeof PluginArray !== 'undefined') {
      const mk = (name, desc, fn) => { const p = Object.create(Plugin.prototype);
        def(p, 'name', { value: name }); def(p, 'description', { value: desc }); def(p, 'filename', { value: fn }); def(p, 'length', { value: 0 }); return p; };
      const list = [['PDF Viewer', 'Portable Document Format'], ['Chrome PDF Viewer', 'Portable Document Format'],
        ['Chromium PDF Viewer', 'Portable Document Format'], ['Microsoft Edge PDF Viewer', 'Portable Document Format'],
        ['WebKit built-in PDF', 'Portable Document Format']].map(([n, d]) => mk(n, d, 'internal-pdf-viewer'));
      const arr = Object.create(PluginArray.prototype);
      list.forEach((p, i) => def(arr, i, { value: p, enumerable: true }));
      def(arr, 'length', { value: list.length });
      def(arr, 'item', { value: (i) => list[i] || null }); def(arr, 'namedItem', { value: (n) => list.find(p => p.name === n) || null });
      def(Navigator.prototype, 'plugins', { get: mark(() => arr, 'get plugins'), configurable: true });
    }
  } catch (e) {}

  try {
    if (!navigator.languages || navigator.languages.length === 0) {
      const lang = navigator.language || 'en-US';
      def(Navigator.prototype, 'languages', { get: mark(() => [lang], 'get languages'), configurable: true });
    }
  } catch (e) {}

  // Do NOT rewrite navigator.userAgentData. A Chromium build normally reports
  // brands ["Chromium", ...] and the HTTP Sec-CH-UA header says the same. Injecting
  // "Google Chrome" here used to disagree with that real header, which is itself an
  // easy server-side automation signal. The launcher's Chrome-style UA string is what a
  // normal Chromium build sends anyway, so leaving client hints untouched is consistent.

  // Sites often request a WebGL context with failIfMajorPerformanceCaveat:true, which returns
  // null on SwiftShader and then reads as "no WebGL" (a bot signal). Keep the software context.
  try {
    const gc = HTMLCanvasElement.prototype.getContext;
    def(HTMLCanvasElement.prototype, 'getContext', { value: mark(function getContext(type, attrs) {
      if (attrs && attrs.failIfMajorPerformanceCaveat)
        attrs = Object.assign({}, attrs, { failIfMajorPerformanceCaveat: false });
      return gc.call(this, type, attrs);
    }, 'getContext'), configurable: true, writable: true });
  } catch (e) {}

  // Headless Chromium falls back to SwiftShader; report a plausible desktop GPU instead,
  // but keep a real hardware GPU untouched.
  try {
    const glVals = { 37445: 'Google Inc. (Intel)', 37446: 'ANGLE (Intel, Mesa Intel(R) UHD Graphics 620 (KBL GT2), OpenGL 4.6)' };
    const soft = (r) => typeof r === 'string' && /swiftshader|llvmpipe|software/i.test(r);
    for (const C of [window.WebGLRenderingContext, window.WebGL2RenderingContext]) {
      if (!C || !C.prototype.getParameter) continue;
      const gp = C.prototype.getParameter;
      def(C.prototype, 'getParameter', { value: mark(function getParameter(p) {
        const real = gp.apply(this, arguments);
        if (p === 37446 && soft(real)) return glVals[37446];
        if (p === 37445 && soft(gp.call(this, 37446))) return glVals[37445];
        return real;
      }, 'getParameter'), configurable: true, writable: true });
    }
  } catch (e) {}

  try {
    const q = navigator.permissions && navigator.permissions.query;
    if (q && typeof Notification !== 'undefined') {
      navigator.permissions.query = mark(function query(d) {
        return (d && d.name === 'notifications')
          ? Promise.resolve({ state: Notification.permission === 'default' ? 'prompt' : Notification.permission, onchange: null })
          : q.apply(this, arguments);
      }, 'query');
    }
  } catch (e) {}

  // Headless Chromium reports Notification.permission as "denied" even though the user was
  // never asked; a real Chrome starts at "default". Keep the usual first-visit state.
  try {
    if (typeof Notification !== 'undefined' && Notification.permission === 'denied')
      def(Notification, 'permission', { get: mark(() => 'default', 'get permission'), configurable: true });
  } catch (e) {}

  // Playwright normally keeps its bindings in an isolated world, but some builds leak these
  // globals into the page. They are not needed by our automation path, and a page can read
  // them as an automation signal.
  try {
    for (const k of ['__playwright__binding__', '__playwright__binding__controller__', '__pw_manual', '__pwInitScripts'])
      delete window[k];
  } catch (e) {}
})();"""

FOCUS_JS = """() => { let el = document.activeElement; while (el && el.shadowRoot && el.shadowRoot.activeElement) el = el.shadowRoot.activeElement;
 if (!el || el === document.body) return null; const tag = el.tagName.toLowerCase(), t = (el.type || '').toLowerCase();
 const textual = !['checkbox','radio','button','submit','reset','file','range','color','image','hidden'].includes(t);
 const editable = (tag === 'input' && textual) || tag === 'textarea' || el.isContentEditable === true;
 if (!editable) return tag === 'iframe' ? {frame: true} : null;
 const im = (el.getAttribute('inputmode') || '').toLowerCase() || ({email:'email', tel:'tel', url:'url', number:'numeric', search:'search'}[t] || 'text');
 return {editable: true, tag, type: t, inputmode: im, secret: t === 'password', multiline: tag !== 'input'}; }"""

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
        self._owns_context = True
        self.pages: list[Page] = []
        self.active = 0
        self.cursor = (0.0, 0.0)                 # CDP's actual initial pointer position
        self.viewers = 0
        self.last_frame: dict | None = None
        self._cast_page: Page | None = None
        self._cdp = None
        self._cast_lock = asyncio.Lock()        # serialise start/stop: overlapping restarts used to detach a fresh session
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
        self.last_good_url: str | None = None    # last non-blank http(s) page, for recover_page
        self._page_gen: dict[Page, int] = {}              # per-tab generation (a nav in tab B must not stale tab A's refs)
        self._ref_current: dict[int, dict] = {}           # latest refs handed out on _ref_current_page
        self._ref_current_page: Page | None = None
        self._ref_current_gen = -1
        self._ref_current_url = ""                        # catches a navigation event that has not fired yet
        self._shown: dict[Page, tuple[int, str, set[int]]] = {}  # per-tab: generation, url, refs last shown
        self._recover_seq = 0                             # high, collision-free refs for cross-navigation recovery
        self.pinned: set[Page] = set()
        self.user_keys = 0
        self.user_clicks = 0
        self.recording = None                   # active screen recording (tools/media.py), or None
        self.buttons: set[str] = set()          # mouse buttons currently held down (agent or user)
        self.human_buttons: set[str] = set()    # subset held by the human (keeps the agent waiting)
        self._hold_task: asyncio.Task | None = None
        self._hold_pos: tuple[float, float] | None = None
        self._hold_button: str | None = None
        self._hold_page: Page | None = None
        self._screen_sessions: dict[Page, Any] = {}
        self.detected_browsers: dict[str, str] = {}
        self.verifier = VerificationMonitor(rt, self)
        self._natural_nav: str | None = None   # URL/"*" whose next top-level request skips route.fetch
        self._closing = False
        rt.browser = self

    # -- lifecycle -------------------------------------------------------------------------
    async def start(self) -> None:
        s = self.s
        if s.tor:
            if s.cdp_url and os.environ.get(TOR_CDP_ENV) != "1":
                raise RuntimeError(
                    "--tor cannot configure an already-running --cdp-url browser; start Chromium without "
                    "--cdp-url, or let the Termux launcher start it with --tor")
            await probe_tor_socks(s.tor_port)
            self.rt.audit.write("tor", enabled=True, socks=f"127.0.0.1:{int(s.tor_port)}")
        if s.tor_vpn:
            ok, detail = await probe_tor_vpn()
            self.rt.set_tor_vpn(ok, detail)
            if not ok:
                raise RuntimeError(
                    f"--tor-vpn requires a device-wide Tor VPN, but the Tor lookup failed ({detail}); "
                    "start the VPN (e.g. Orbot VPN mode) or use --tor")
        if _on_termux():
            # Playwright's Node driver refuses to compute its browser cache path on Android.
            # The system Chromium is used directly (or over CDP), so no bundled browser is needed.
            os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", "0")
        self.pw = await async_playwright().start()
        self.detected_browsers = detect_browsers()
        if self.detected_browsers:
            self.rt.audit.write("browsers_detected", browsers=sorted(self.detected_browsers))
        # Keep the launch as close to a normal desktop Chrome as possible. In particular:
        #  * no --deny-permission-prompts / permissions=[] (that made Notification.permission "denied"),
        #  * SwiftShader WebGL stays available (a missing WebGL context is an easy bot signal),
        #  * a real window size and sRGB colour profile.
        args = chromium_base_args(s)
        if s.tor:
            args.extend(tor_chromium_args())
        if _on_termux():
            # Android/Termux: small /dev/shm and an unreliable sandbox namespace.
            args.append("--disable-dev-shm-usage")
            if os.environ.get("MBA_CHROMIUM_NO_SANDBOX", "1").strip().lower() not in ("0", "false", "no", "off"):
                args.append("--no-sandbox")
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            args.append("--no-sandbox")   # Chromium refuses to run as root otherwise
            self.rt.audit.write("warning", msg="running as root: Chromium OS sandbox disabled; prefer a non-root user")
        if s.stealth:
            args.append("--disable-blink-features=AutomationControlled")   # navigator.webdriver stays false like a normal Chrome
        launch: dict[str, Any] = {"headless": s.headless, "args": args}
        if s.stealth:
            launch["ignore_default_args"] = ["--enable-automation"]         # drops the "controlled by automated software" flag
        if s.browser_path:
            launch["executable_path"] = s.browser_path
        elif not s.cdp_url:
            picked = pick_browser(s.browser_choice, self.detected_browsers)
            if picked:
                launch["executable_path"] = picked
                self.rt.audit.write("browser_path", msg=f"using {s.browser_choice or 'auto-detected'} browser: {picked}")
            elif s.browser_channel:
                launch["channel"] = s.browser_channel
            elif s.stealth and s.headless and _full_chromium_available(self.pw):
                launch["channel"] = "chromium"      # "new headless": real Chrome code path (plugins, window.chrome, ...)
        if s.tor:
            launch["proxy"] = {"server": s.tor_socks, "bypass": "<-loopback>"}
        elif s.proxy:
            launch["proxy"] = {"server": s.proxy}
        # Service workers are allowed: blocking them is both a strong automation signal and
        # breaks many challenge/consent flows. Permissions are left at the browser default
        # (headless Chromium still never grants camera/mic/geolocation without a prompt).
        ctx_opts: dict[str, Any] = dict(
            viewport={"width": s.viewport_width, "height": s.viewport_height}, accept_downloads=True,
            service_workers="allow", ignore_https_errors=False, java_script_enabled=True)
        if s.locale:
            ctx_opts["locale"] = s.locale
        if s.timezone:
            ctx_opts["timezone_id"] = s.timezone
        if s.user_agent:
            ctx_opts["user_agent"] = s.user_agent
        if s.cdp_url:
            self.browser = await self.pw.chromium.connect_over_cdp(s.cdp_url)
            if s.use_existing_context and self.browser.contexts:
                # Use the browser's REAL profile instead of an empty incognito-style context.
                # This is what keeps cookies, logins and HUMAN/Cloudflare clearance across runs.
                # Opt-in: the agent can then see whatever is logged into that profile.
                self.context = self.browser.contexts[0]
                self._owns_context = False
                self.rt.audit.write("cdp_context", mode="existing")
            else:
                self._apply_ua(ctx_opts, self.browser.version)
                self.context = await self.browser.new_context(**ctx_opts)  # isolated, never the default one
        elif s.profile_dir:
            pdir = s.profile_dir
            pdir.mkdir(parents=True, exist_ok=True, mode=0o700)
            self.rt.audit.write("profile", mode="persistent", name=s.profile_name, path=str(pdir))
            self._apply_ua(ctx_opts, _exe_version(launch.get("executable_path") or self.pw.chromium.executable_path))
            self.context = await self._launch(lambda kw: self.pw.chromium.launch_persistent_context(str(pdir), **kw), launch, ctx_opts)
        else:
            self.rt.audit.write("profile", mode="ephemeral")
            self.browser = await self._launch(lambda kw: self.pw.chromium.launch(**kw), launch, {})
            self._apply_ua(ctx_opts, self.browser.version)
            self.context = await self.browser.new_context(**ctx_opts)
        if s.stealth:
            await self.context.add_init_script(STEALTH_JS)
        await self.context.route("**/*", self._route)
        await self.context.route_web_socket("**/*", self._route_ws)
        self.context.on("page", self._on_page)
        for p in self.context.pages:
            self._on_page(p)
        if not self.pages:
            await self.context.new_page()
        # Chromium starts with the pointer at (0,0). Move it to an arbitrary "home" position
        # with the same curved path we use later, before a real site can observe a teleport.
        if s.human_mouse:
            await self.move_mouse(self.pages[self.active],
                                  round(s.viewport_width * random.uniform(0.30, 0.70), 1),
                                  round(s.viewport_height * random.uniform(0.35, 0.75), 1), 160)
        for page in self.pages:
            await self._apply_screen_metrics(page)
        self.verifier.start()

    async def _launch(self, fn, launch: dict, extra: dict):
        """Launch; if the preferred channel is unavailable fall back to Playwright's default Chromium."""
        try:
            return await fn({**launch, **extra})
        except Exception as e:
            if "channel" not in launch or self.s.browser_channel:
                raise
            self.rt.audit.write("warning", msg=f"channel {launch['channel']!r} unavailable, using default Chromium: {str(e)[:120]}")
            launch = {k: v for k, v in launch.items() if k != "channel"}
            return await fn({**launch, **extra})

    def _apply_ua(self, ctx_opts: dict, version: str | None) -> None:
        """Default UA = a normal Chrome UA (no 'HeadlessChrome'); an explicit user_agent setting always wins."""
        if ctx_opts.get("user_agent") or not self.s.stealth or not self.s.headless or not version:
            return
        major = str(version).split(".")[0]
        plat = {"win32": "Windows NT 10.0; Win64; x64", "darwin": "Macintosh; Intel Mac OS X 10_15_7"}.get(
            sys.platform, "X11; Linux x86_64")
        ctx_opts["user_agent"] = f"Mozilla/5.0 ({plat}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"

    async def stop(self) -> None:
        self._closing = True
        self.verifier.stop()
        if self.recording is not None:
            try:
                self.recording.stop()
                await self.recording.cancel()
            except Exception:
                pass
        if self.context and self._owns_context:
            await self.context.close()
        if self.browser:
            await self.browser.close()
        if self.pw:
            await self.pw.stop()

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
            self.rt.bus.publish(blocked_event(req.url, str(e), top_level=top))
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
        if not top:
            # Subresources are passed through untouched. Re-fetching every request through
            # route.fetch() adds latency and is itself an automation tell on some sites.
            await _safe(route.continue_())
            return
        if self._natural_nav and self._nav_matches(req.url):
            # A deliberate natural retry (see BrowserManager.goto): route.fetch() sends no
            # Sec-Fetch-Mode/Dest/Site and uses a different HTTP stack, which HUMAN/PerimeterX
            # treats as automation. Let Chromium perform a real navigation instead. Redirect
            # hops are still validated by _on_request; see docs/SECURITY_MODEL.md.
            await _safe(route.continue_())
            return
        if self.s.tor or self.s.proxy:
            # route.fetch() runs in Playwright's own request stack. When the browser was started
            # with a command-line proxy (notably the Termux launcher + --tor over CDP) that stack
            # does not inherit the browser proxy, so a synthetic fetch would leak the real IP.
            # Native navigation stays inside Chromium's proxy; redirect hops are still checked in
            # _on_request before they are followed.
            await _safe(route.continue_())
            return
        # Non-idempotent top-level navigations (a form POST, e.g. a login submit) must reach the
        # server exactly once and with Chromium's real headers. route.fetch() replays the body but
        # sends no Sec-Fetch-Mode/Dest, and servers that bind the response to a real navigation
        # answer differently: Facebook's login POST then omits the cryptedUid hand-off and the
        # 2FA step dies with "Sorry, something went wrong" / "Missing cryptedUid". Redirect hops
        # are native anyway and are still authorised in _on_request before content is returned.
        if req.method not in ("GET", "HEAD"):
            await _safe(route.continue_())
            return
        # Playwright does not re-route redirect hops, so top-level navigations are fetched
        # WITHOUT following redirects: validate every Location ourselves, then let the browser
        # follow it as a fresh (re-validated) request. This closes the multi-hop redirect gap
        # into the agent's own control/live-view ports.
        before = await self.context.cookies() if self.context else []
        try:
            resp = await route.fetch(max_redirects=0, timeout=self.s.page_timeout_ms)
            loc = resp.headers.get("location")
            if 300 <= resp.status < 400 and loc:
                target = urljoin(req.url, loc)
                await self.rt.authorize_navigation(target, top_level=True)
            if resp.status == 400:
                # Some sites (e.g. Facebook) reject the synthetic re-fetch stack itself with a
                # bare HTTP 400 + "Sorry, something went wrong" page, even for a GET that the
                # browser loads fine (link clicks, JS navigations, goto's safe re-fetch). Drop
                # the cookies that response set, then let Chromium perform the navigation with
                # the headers a real browser sends.
                await self._restore_domain_cookies(req.url, before)
                self.rt.audit.write("natural_navigation", url=redact_url(req.url), reason="http-400")
                await _safe(route.continue_())
                return
            await route.fulfill(response=resp)
        except (Blocked, Denied) as e:
            self.rt.audit.write("request_blocked", url=req.url, reason=f"redirect: {str(e)[:200]}", kind=req.resource_type)
            self.rt.bus.publish({"t": "blocked", "url": redact_url(req.url), "reason": f"redirect: {str(e)[:160]}"})
            await _safe(route.abort("blockedbyclient"))
        except Exception:
            await _safe(route.abort("failed"))

    def _nav_matches(self, url: str) -> bool:
        want = self._natural_nav
        if not want:
            return False
        if want == "*":
            return True
        return url.split("#", 1)[0].rstrip("/") == want.split("#", 1)[0].rstrip("/")

    @asynccontextmanager
    async def natural_navigation(self):
        """Let the next top-level navigation happen in Chromium itself (history/reload)."""
        self._natural_nav = "*"
        try:
            yield
        finally:
            self._natural_nav = None

    async def _infra_challenge(self, page: Page, resp: Any) -> str | None:
        """Return the kind for a 4xx HUMAN/PerimeterX or Cloudflare interstitial, not an app-level CAPTCHA."""
        if resp is None or resp.status < 400:
            return None
        try:
            found = await detect(page)
        except Exception:
            return None
        return found["kind"] if found and found.get("kind") in ("px-challenge", "cloudflare-challenge") else None

    async def _restore_domain_cookies(self, url: str, before: list[dict]) -> None:
        """Undo cookies a synthetic challenge response added (e.g. PX's _pxhd), keeping the
        site's pre-navigation cookies (logins) intact."""
        host = (urlparse(url).hostname or "").lower()
        if not host:
            return

        def match(domain: str | None) -> bool:
            d = (domain or "").lstrip(".").lower()
            return bool(d) and (host == d or host.endswith("." + d))

        keys = ("name", "value", "domain", "path", "expires", "httpOnly", "secure", "sameSite")
        keep = [{k: c[k] for k in keys if k in c} for c in before if match(c.get("domain"))]
        domains = {(c.get("domain") or "").lower() for c in await self.context.cookies() if match(c.get("domain"))}
        for domain in domains:
            try:
                await self.context.clear_cookies(domain=domain)
            except Exception:
                pass
        if keep:
            try:
                await self.context.add_cookies(keep)
            except Exception as e:
                self.rt.audit.write("warning", msg=f"cookie restore failed: {str(e)[:120]}")

    async def goto(self, page: Page, url: str, **kwargs: Any) -> Any:
        """Navigate; if our safe re-fetch itself triggers an infrastructure challenge, retry once
        as a real Chromium navigation. The first request still went through the redirect guard,
        and the challenge response was final (not a redirect), so the retry starts from a URL we
        already validated.

        Some sites (e.g. Facebook) answer the synthetic re-fetch stack with a bare HTTP 400 and an
        "Error / Sorry, something went wrong" page instead of a PX/Cloudflare challenge. Treat that
        as a rejected synthetic request too: restore the cookie jar and retry once as a natural
        navigation, which is what a human browser sends.
        """
        kwargs.setdefault("timeout", self.s.page_timeout_ms)
        before = await self.context.cookies() if self.context else []
        resp = await page.goto(url, **kwargs)
        target = page.url
        if not target.startswith(("http://", "https://")):
            return resp
        reason = await self._infra_challenge(page, resp)
        if not reason and resp is not None and resp.status == 400:
            reason = "http-400"
        if not reason:
            return resp
        # A PX/Cloudflare block often sets a cookie that marks this session as blocked, and an
        # anti-bot 400 may do the same. The synthetic request created it, so drop it (and restore
        # the pre-navigation jar) before the natural retry.
        await self._restore_domain_cookies(target, before)
        self.rt.audit.write("natural_navigation", url=redact_url(target), reason=reason)
        self._natural_nav = target
        try:
            return await page.goto(target, **kwargs)
        finally:
            self._natural_nav = None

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
        page.on("framenavigated", lambda f, _p=page: self._nav_event(_p, f))
        page.on("request", lambda r, _p=page: self._on_request(_p, r))
        page.on("load", lambda _p=page: self.verifier.nudge())
        self.active = len(self.pages) - 1
        asyncio.ensure_future(self._apply_screen_metrics(page))
        self.rt.bus.publish({"t": "tabs", "tabs": self.tab_info()})
        if self.viewers:
            asyncio.ensure_future(self._restart_cast())

    def _on_close(self, page: Page) -> None:
        self._screen_sessions.pop(page, None)
        self._page_gen.pop(page, None)
        self._shown.pop(page, None)
        if self._ref_current_page is page:
            self._ref_current_page = None
            self._ref_current = {}
            self._ref_current_gen = -1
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

    def _nav_event(self, page: Page, frame) -> None:
        """Synchronous half of framenavigated: bump the ref generation before scheduling work."""
        if frame == page.main_frame:
            self._page_gen[page] = self._page_gen.get(page, 0) + 1
        asyncio.ensure_future(self._on_nav(page, frame))

    async def _on_nav(self, page: Page, frame) -> None:
        if frame != page.main_frame:
            return
        url = page.url
        scheme = url.split(":", 1)[0].lower()
        if scheme not in ("http", "https", "about", "chrome-error"):   # fail-safe: never sit on file:/chrome: etc.
            self.rt.audit.write("forbidden_scheme_reset", scheme=scheme)
            await _safe(page.goto("about:blank"))
            return
        if scheme in ("http", "https"):
            self.last_good_url = url
        self.history.append({"ts": time.time(), "url": redact_url(url)})
        del self.history[:-500]
        asyncio.ensure_future(self._apply_screen_metrics(page))
        self.rt.bus.publish({"t": "nav", "url": redact_url(url), "tabs": self.tab_info()})

    # -- redirect-chain enforcement ---------------------------------------------------------------------
    # Playwright routes only the FIRST request of a redirect chain, so hops 2..n never reach _route (reproduced: public ->
    # public -> 127.0.0.1:<control port>). Every hop still raises a `request` event, so we validate it there and tear the
    # navigation down; verify_page() re-checks the final URL before any tool returns page content.
    def _on_request(self, page: Page, req) -> None:
        if req.redirected_from is None or self._closing:
            return
        asyncio.ensure_future(self._check_hop(page, req))

    async def _check_hop(self, page: Page, req) -> None:
        top = req.is_navigation_request() and req.frame.parent_frame is None
        try:
            if top:
                await self.rt.authorize_navigation(req.url, top_level=True)
            else:
                await self.rt.guard.check(req.url, top_level=False)
        except (Blocked, Denied) as e:
            self.rt.audit.write("request_blocked", url=req.url, reason=f"redirect chain: {str(e)[:200]}", kind=req.resource_type)
            self.rt.bus.publish({"t": "blocked", "url": redact_url(req.url), "reason": f"redirect chain: {str(e)[:160]}"})
            if top:
                await _safe(page.evaluate("window.stop()"))
                await _safe(page.goto("about:blank"))
        except Exception:
            pass

    async def verify_page(self, page: Page) -> None:
        """Hard-guard the page's current top-level URL (never returns content of a forbidden location)."""
        url = page.url
        if url.split(":", 1)[0].lower() not in ("http", "https"):
            return
        try:
            await self.rt.guard.check(url, top_level=True)
        except Blocked as e:
            self.rt.audit.write("request_blocked", url=url, reason=f"final url: {str(e)[:200]}", kind="navigation")
            await _safe(page.goto("about:blank"))
            raise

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
    def remember_refs(self, page: Page, els: list[dict]) -> None:
        """Keep the signature each ref was handed out for, so a small re-render can be healed."""
        keys = ("tag", "type", "role", "name", "href", "id")
        sigs = {int(e["ref"]): {k: e.get(k) for k in keys}
                for e in els if str(e.get("ref", "")).isdigit()}
        gen = self._page_gen.get(page, 0)
        if self._ref_current_page is page and self._ref_current_gen == gen and self._ref_current_url == page.url:
            # Ref numbers only grow on one document, so merging keeps older refs usable
            # after a second snapshot/find_elements call.
            self._ref_current = {**self._ref_current, **sigs}
        else:
            self._ref_current = sigs
        self._ref_current_page = page
        self._ref_current_gen = gen
        self._ref_current_url = page.url

    def snapshot_baseline(self, page: Page) -> set[int] | None:
        """Refs last shown for this tab, or None when the document changed since."""
        entry = self._shown.get(page)
        if entry is None:
            return None
        gen, url, refs = entry
        if gen != self._page_gen.get(page, 0) or url != page.url:
            return None
        return set(refs)

    def remember_shown(self, page: Page, els: list[dict]) -> None:
        """Record which refs a snapshot listed, so the next one can be a diff."""
        refs = {int(e["ref"]) for e in els if str(e.get("ref", "")).isdigit()}
        self._shown[page] = (self._page_gen.get(page, 0), page.url, refs)

    def ref_signatures(self, page: Page) -> dict[int, dict]:
        """Copy of the remembered ref signatures for this page's current document."""
        if (self._ref_current_page is not page
                or self._ref_current_gen != self._page_gen.get(page, 0)
                or self._ref_current_url != page.url):
            return {}
        return {ref: dict(sig) for ref, sig in self._ref_current.items()}

    async def _revive_ref(self, page: Page, ref: int, *, across_nav: bool = False) -> str | None:
        """Re-attach `ref` to the unique element that still matches its recorded signature.

        Returns the ref value actually attached, or None. Across a navigation we require a
        strong identity (id or href) so a generic label such as "Save changes" can never
        silently target a different record on the new page.
        """
        if self._ref_current_page is not page:
            return None
        sig = self._ref_current.get(ref)
        if not sig:
            return None
        if across_nav:
            if self._ref_current_gen == self._page_gen.get(page, 0) and self._ref_current_url == page.url:
                return None
            if not (sig.get("id") or sig.get("href")):
                return None
            attach = str(900_000_000 + self._recover_seq)
            self._recover_seq += 1
        else:
            if self._ref_current_gen != self._page_gen.get(page, 0) or self._ref_current_url != page.url:
                return None
            attach = str(ref)
        try:
            found = await page.evaluate(REF_RESOLVE_JS, [ref, sig, attach])
        except Exception:
            return None
        if isinstance(found, dict) and found.get("ambiguous"):
            names = ", ".join(repr(n) for n in found["ambiguous"])
            raise ValueError(f"ref {ref} is stale and now matches more than one element ({names}); "
                             "take a fresh snapshot and pick the exact one")
        return attach if isinstance(found, dict) and found.get("ok") else None

    async def locator(self, page: Page, ref: str | None = None, selector: str | None = None):
        if ref:
            if not str(ref).isdigit():
                raise ValueError("ref must be a number from the latest snapshot")
            num = int(ref)
            sel = f'[data-mba-ref="{num}"]'
            stale = (self._ref_current_page is not page
                     or self._ref_current_gen != self._page_gen.get(page, 0)
                     or self._ref_current_url != page.url)
            if stale:
                # The snapshot was taken before a navigation. Resolve only a unique, strong
                # identity; otherwise ask for a fresh snapshot instead of clicking a guess.
                attach = await self._revive_ref(page, num, across_nav=True)
                if attach:
                    loc = page.locator(f'[data-mba-ref="{attach}"]').first
                    try:
                        await loc.wait_for(state="attached", timeout=3000)
                    except Exception:
                        pass
                    else:
                        return loc
                raise ValueError(f"ref {ref} is from before a navigation (or was never issued on "
                                 f"this page); take a fresh snapshot (refs are page-specific)") from None
        elif selector:
            sel = selector
        else:
            raise ValueError("provide ref (from snapshot) or selector")
        loc = page.locator(sel).first
        try:
            await loc.wait_for(state="attached", timeout=5000)
        except Exception:
            # A re-rendered widget can drop its data-mba-ref attribute while the element is
            # still there. Re-attach it only on a unique signature match (never guess).
            if ref and (attach := await self._revive_ref(page, num)):
                loc = page.locator(f'[data-mba-ref="{attach}"]').first
                try:
                    await loc.wait_for(state="attached", timeout=3000)
                except Exception:
                    pass
                else:
                    return loc
            where = repr(selector) if selector else f"ref {ref}"
            raise ValueError(f"{where} not found on the current page (now {page.url}); "
                             "if the page navigated or re-rendered, take a fresh snapshot") from None
        return loc

    async def info(self, loc) -> dict:
        try:
            return await loc.evaluate(GET_INFO_JS)
        except Exception:
            return {}

    # -- human-like input ----------------------------------------------------------------------
    # -- screen metrics ---------------------------------------------------------------------
    async def _apply_screen_metrics(self, page: Page) -> None:
        """Make the reported screen plausible for a real desktop.

        Headless Chromium reports an 800x600 screen while the window is 1280x800. A screen
        smaller than the viewport is an easy automation signal (and HUMAN/PerimeterX reads it),
        so keep the real viewport but describe a normal 1920x1080 desktop around it. This is a
        compatibility shim, not a CAPTCHA bypass. External --cdp-url browsers are left alone
        unless they are the launcher's own profile (Termux).
        """
        if self.s.cdp_url and not _on_termux():
            return
        if not self.context or page.is_closed():
            return
        try:
            cdp = self._screen_sessions.get(page)
            if cdp is None:
                cdp = await self.context.new_cdp_session(page)
                self._screen_sessions[page] = cdp
            size = page.viewport_size
            if size:
                w, h = int(size["width"]), int(size["height"])
            else:
                wh = await asyncio.wait_for(page.evaluate("() => [innerWidth, innerHeight]"), 2)
                w, h = int(wh[0]), int(wh[1])
            w = max(320, min(3840, w or self.s.viewport_width))
            h = max(240, min(2160, h or self.s.viewport_height))
            await cdp.send("Emulation.setDeviceMetricsOverride", {
                "width": w, "height": h, "deviceScaleFactor": 1, "mobile": False,
                "screenWidth": max(1920, w), "screenHeight": max(1080, h),
            })
        except Exception as e:
            self.rt.audit.write("warning", msg=f"screen emulation failed: {str(e)[:120]}")

    # -- human press & hold -----------------------------------------------------------------
    def _human_busy(self) -> bool:
        # Also stop agent pointer work as soon as a challenge is showing: the human needs the
        # button/cursor to stay where they put it while they solve it.
        return bool(self.rt.human_active > 0 or self.human_buttons or self.rt.verification)

    async def _human_approach(self, page: Page, x: float, y: float) -> None:
        """Walk the pointer to a verification button instead of teleporting onto it.

        The hold gesture is scored on the approach as well as the hold itself. A single
        CDP mouse move from the old position is a very clean straight teleport; this short
        eased path (with a slight bow and timing jitter) is what a hand normally produces.
        """
        cx, cy = self.cursor
        dist = math.hypot(x - cx, y - cy)
        if dist < 2.0:
            await _safe(page.mouse.move(x, y))
            self.cursor = (x, y)
            return
        steps = max(4, min(12, int(dist / 30)))
        duration = min(0.34, max(0.11, 0.09 + dist / 1800))
        nx, ny = -(y - cy) / max(dist, 1.0), (x - cx) / max(dist, 1.0)
        bow = random.uniform(-0.12, 0.12) * min(dist * 0.25, 24.0)
        for i in range(1, steps + 1):
            t = i / steps
            ease = t * t * (3 - 2 * t)
            px = cx + (x - cx) * ease + nx * bow * math.sin(math.pi * t)
            py = cy + (y - cy) * ease + ny * bow * math.sin(math.pi * t)
            await _safe(page.mouse.move(px, py))
            self.cursor = (px, py)
            if i < steps:
                await asyncio.sleep(duration / steps * random.uniform(0.65, 1.35))
        await _safe(page.mouse.move(x, y))
        self.cursor = (x, y)

    def _stop_hold_motion(self) -> None:
        task = self._hold_task
        self._hold_task = None
        self._hold_pos = None
        self._hold_button = None
        self._hold_page = None
        if task and not task.done():
            task.cancel()

    def _start_hold_motion(self, page: Page, x: float, y: float, button: str) -> None:
        if not self.rt.verification or button != "left":
            return
        self._stop_hold_motion()
        self._hold_pos = (x, y)
        self._hold_button = button
        self._hold_page = page
        self._hold_task = asyncio.ensure_future(self._hold_loop(page, button))

    async def _hold_loop(self, page: Page, button: str) -> None:
        """Tiny, irregular drift while a human holds a verification button.

        HUMAN/PerimeterX scores micro-movements during the hold. A perfectly still pointer
        (or one that moves on a fixed 25 ms grid) is a clean automation signal; a hand
        trembles, pauses and drifts by a pixel or two. The button is never released here
        except by the 30 s safety net, so the human remains in control.
        """
        start = time.monotonic()
        phase = random.uniform(0, math.tau)
        drift = random.uniform(0.5, 1.6)
        while not self._closing and not self.rt.killed:
            if self._hold_button != button or button not in self.buttons:
                return
            if time.monotonic() - start > 30.0:
                # Do not let release_all() cancel THIS task (that would abort the release).
                self._hold_task = None
                self._hold_button = None
                self._hold_pos = None
                self._hold_page = None
                await self.release_all()
                return
            await asyncio.sleep(random.uniform(0.045, 0.17))
            if random.random() < 0.10:                    # a real hand pauses now and then
                await asyncio.sleep(random.uniform(0.08, 0.22))
            bx, by = self._hold_pos or self.cursor
            t = time.monotonic() - start
            nx = bx + math.sin(t * 1.9 + phase) * drift + random.uniform(-0.3, 0.3)
            ny = by + math.cos(t * 1.4 + phase) * drift * 0.7 + random.uniform(-0.3, 0.3)
            await _safe(page.mouse.move(nx, ny))
            self.cursor = (nx, ny)

    async def move_mouse(self, page: Page, x: float, y: float, target_width: float = 100.0) -> None:
        if self._human_busy():
            return
        cx, cy = self.cursor
        dist = math.hypot(x - cx, y - cy)
        if not self.s.human_mouse or dist < 1.5:
            if dist >= 1.5:
                steps = int(max(4, min(35, dist / 30)))
                self.rt.bus.publish({"t": "cursor", "x": x, "y": y, "ms": int(steps * 12)})
                await page.mouse.move(x, y, steps=steps)
            self.cursor = (x, y)
            return
        vp = page.viewport_size
        bounds = (float(vp["width"]), float(vp["height"])) if vp else None
        pts = human_mouse_path((cx, cy), (x, y), target_width, bounds=bounds)
        # Duration grows with distance and target difficulty, then the path is spread over it.
        duration = min(1.05, max(0.16, 0.10 + dist / 1300
                                    + 0.08 * math.log2(dist / max(4.0, min(target_width, 1200.0)) + 1.0)))
        self.rt.bus.publish({"t": "cursor", "x": x, "y": y, "ms": int(duration * 1000)})
        for i, p in enumerate(pts):
            if self.rt.killed or self._human_busy():
                return
            await page.mouse.move(p[0], p[1])
            self.cursor = p
            if i < len(pts) - 1:
                dt = duration / len(pts) * random.uniform(0.65, 1.35)
                if i and random.random() < 0.05:          # occasional tiny hesitation
                    dt += random.uniform(0.015, 0.045)
                await asyncio.sleep(dt)
        if not self.rt.killed:
            await page.mouse.move(x, y)
            self.cursor = (x, y)

    async def click_at(self, page: Page, x: float, y: float, button: str = "left", count: int = 1,
                       target_width: float = 100.0) -> None:
        await self.move_mouse(page, x, y, target_width)
        if self.rt.killed or self._human_busy():
            return
        await asyncio.sleep(random.uniform(0.025, 0.08))   # short settle before the press
        self.rt.bus.publish({"t": "click", "x": x, "y": y, "button": button, "count": count})
        await page.mouse.click(x, y, button=button, click_count=count, delay=random.randint(30, 90))

    async def click_locator(self, page: Page, loc, button: str = "left", count: int = 1) -> None:
        try:
            if not await loc.is_visible():
                raise ValueError("element is not visible (hidden or zero-size); "
                                 "take a fresh snapshot or pick a visible match")
        except ValueError:
            raise
        except Exception:
            pass
        await loc.scroll_into_view_if_needed(timeout=5000)
        box = await loc.bounding_box()
        if not box:
            raise ValueError("element has no visible box")
        x = box["x"] + box["width"] * random.uniform(0.3, 0.7)
        y = box["y"] + box["height"] * random.uniform(0.3, 0.7)
        await self.click_at(page, x, y, button, count, box["width"])

    async def mouse_down(self, page: Page, x: float | None = None, y: float | None = None, button: str = "left") -> None:
        if button not in ("left", "right", "middle"):
            raise ValueError("button must be left, right or middle")
        if x is not None and y is not None:
            await self.move_mouse(page, x, y)
        if button in self.buttons:
            return
        await page.mouse.down(button=button)
        self.buttons.add(button)
        self.rt.bus.publish({"t": "mouse_state", "buttons": sorted(self.buttons), "action": "down", "button": button,
                             "x": self.cursor[0], "y": self.cursor[1]})
        self.rt.publish_state()

    async def mouse_up(self, page: Page, x: float | None = None, y: float | None = None, button: str = "left") -> None:
        if button not in ("left", "right", "middle"):
            raise ValueError("button must be left, right or middle")
        if x is not None and y is not None:
            await self.move_mouse(page, x, y)
        await page.mouse.up(button=button)
        self.buttons.discard(button)
        self.rt.bus.publish({"t": "mouse_state", "buttons": sorted(self.buttons), "action": "up", "button": button,
                             "x": self.cursor[0], "y": self.cursor[1]})
        self.rt.publish_state()

    async def release_all(self) -> None:
        """Release every held button on the active page (STOP / end of takeover / tab switch safety net)."""
        self._stop_hold_motion()
        held = sorted(self.buttons)
        if not held:
            return
        try:
            page = await self.active_page()
            for b in held:
                await _safe(page.mouse.up(button=b))
        finally:
            self.buttons.clear()
            self.human_buttons.clear()
            self.rt.bus.publish({"t": "mouse_state", "buttons": [], "action": "release_all"})
            self.rt.publish_state()

    async def report_focus(self, page: Page) -> None:
        """Tell the live view whether an editable field has focus (so touch devices can open the on-screen keyboard)."""
        info = None
        try:
            for fr in page.frames[:8]:
                r = await asyncio.wait_for(fr.evaluate(FOCUS_JS), 2)
                if r and r.get("editable"):
                    info = r
                    break
        except Exception:
            info = None
        self.rt.bus.publish({"t": "focus", "editable": bool(info), **(info or {})})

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
        # Every (re)connect gets a fresh cast plus one immediate frame. A phone that sleeps without
        # closing its socket leaves `viewers` stale, so a reconnect used to inherit a wedged cast
        # (observed as a permanently white live view); restarting heals it. Restarts are serialised
        # by _cast_lock so two overlapping ones cannot detach each other's fresh CDP session.
        await self._restart_cast()

    async def viewer_removed(self) -> None:
        self.viewers = max(0, self.viewers - 1)
        if self.viewers == 0:
            # The last viewer left mid-gesture (backgrounded phone, lost tunnel): release any
            # button the human was holding so the agent cannot wait forever on a stuck press.
            if self.human_buttons:
                await self.release_all()
            await self._stop_cast()

    async def _stop_cast(self) -> None:
        async with self._cast_lock:
            await self._stop_cast_locked()

    async def _stop_cast_locked(self) -> None:
        if self._cdp:
            await _safe(self._cdp.send("Page.stopScreencast"))
            await _safe(self._cdp.detach())
        self._cdp, self._cast_page = None, None

    async def _restart_cast(self) -> None:
        async with self._cast_lock:
            await self._stop_cast_locked()
            if not self.pages or self.viewers == 0:
                return
            page = self.pages[self.active]
            cdp = None
            try:
                cdp = await self.context.new_cdp_session(page)
                cdp.on("Page.screencastFrame", lambda p: asyncio.ensure_future(self._frame(cdp, p)))
                await cdp.send("Page.startScreencast", {"format": "jpeg", "quality": 60,
                                                         "maxWidth": self.s.viewport_width,
                                                         "maxHeight": self.s.viewport_height, "everyNthFrame": 1})
                self._cdp, self._cast_page = cdp, page
            except Exception as e:
                self.rt.audit.write("screencast_error", error=str(e)[:200])
                if cdp is not None:
                    await _safe(cdp.detach())
                return
            # Chromium's first screencast frame can be blank (taken before the next paint), and a
            # static page may not paint again for a while. Seed the viewer with a real screenshot so
            # the live view never sits on a white box; the cast replaces it on the next change.
            shot = await _safe(cdp.send("Page.captureScreenshot", {"format": "jpeg", "quality": 60}))
            if shot and shot.get("data") and self._cdp is cdp:
                self.last_frame = {"t": "frame", "data": shot["data"], "w": self.s.viewport_width,
                                   "h": self.s.viewport_height}
                self.rt.bus.publish(self.last_frame)

    async def _frame(self, cdp, p: dict) -> None:
        await _safe(cdp.send("Page.screencastFrameAck", {"sessionId": p["sessionId"]}))
        if cdp is not self._cdp:
            return                      # late frame from a cast that has since been replaced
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
        # Shared control: the human may click/type at any time (except after STOP). The agent
        # pauses new tool calls while the touch is active (see Runtime._wait_for_human).
        if self.rt.killed:
            return
        self.rt.human_activity()
        page = await self.active_page()
        t = m.get("t")
        try:
            if t == "mouse":
                x, y = float(m["x"]), float(m["y"])
                typ, btn = m.get("type"), m.get("button", "left")
                if btn not in ("left", "right", "middle"):
                    btn = "left"
                if typ == "move":
                    # While a verification hold is active the tiny tremor task owns the
                    # pointer; ignore the finger's sub-pixel noise so it cannot flatten
                    # the movement into a perfectly fixed position.
                    if self._hold_button == btn and self._hold_pos:
                        if math.hypot(x - self._hold_pos[0], y - self._hold_pos[1]) < 2.5:
                            return
                        self._hold_pos = (x, y)
                    await page.mouse.move(x, y)
                    self.cursor = (x, y)
                elif typ == "down":
                    if btn in self.buttons:              # a hold that survived pointercancel
                        self._stop_hold_motion()
                        await _safe(page.mouse.up(button=btn))
                        self.buttons.discard(btn)
                        self.human_buttons.discard(btn)
                    if btn == "left" and self.rt.verification:
                        await self._human_approach(page, x, y)
                        await asyncio.sleep(random.uniform(0.02, 0.07))
                    else:
                        await page.mouse.move(x, y)
                        self.cursor = (x, y)
                    if self.rt.killed:
                        return
                    await page.mouse.down(button=btn, click_count=max(1, min(3, int(m.get("count", 1)))))
                    self.buttons.add(btn)
                    self.human_buttons.add(btn)
                    self._start_hold_motion(page, x, y, btn)
                    self.rt.publish_state()
                elif typ == "up":
                    self._stop_hold_motion()
                    await page.mouse.up(button=btn, click_count=max(1, min(3, int(m.get("count", 1)))))
                    self.cursor = (x, y)
                    self.buttons.discard(btn)
                    self.human_buttons.discard(btn)
                    self.user_clicks += 1
                    if self.rt.verification:
                        self.rt.human_grace(1.5)         # let the challenge finalise before the agent resumes
                    self.rt.publish_state()
                    await asyncio.sleep(0.12)           # let the page move focus before we look at it
                    await self.report_focus(page)
                elif typ == "wheel":
                    await page.mouse.move(x, y)
                    await page.mouse.wheel(float(m.get("dx", 0)), float(m.get("dy", 0)))
            elif t == "key":
                key = str(m.get("key", ""))[:30]
                ty = m.get("type")
                if ty == "down":
                    await page.keyboard.down(key)
                    self.user_keys += 1
                elif ty == "press":                      # soft keyboards: Backspace/Enter/arrows arrive as one event
                    await page.keyboard.press(key)
                    self.user_keys += 1
                else:
                    await page.keyboard.up(key)
                if key in ("Tab", "Enter") and ty in ("up", "press"):
                    await asyncio.sleep(0.1)
                    await self.report_focus(page)
            elif t == "text":
                text = str(m.get("text", ""))[:2000]
                # keyboard.type() fires real key events for characters on the layout and falls back to text insertion for
                # everything else (Bengali, Arabic, CJK, emoji, IME results); long pastes use a single insertion.
                if len(text) > 200:
                    await page.keyboard.insert_text(text)
                else:
                    await page.keyboard.type(text)
                self.user_keys += len(text)
            elif t == "focus_query":
                await self.report_focus(page)
        except Exception:
            pass  # bad key names etc. are ignored; never crash the channel


async def _safe(aw) -> Any:
    try:
        return await aw
    except Exception:
        return None
