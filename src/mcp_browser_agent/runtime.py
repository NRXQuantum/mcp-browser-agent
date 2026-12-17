"""Runtime: the single choke-point every tool call passes through."""
from __future__ import annotations

import asyncio
import collections
import time
from pathlib import Path
from typing import Any, Callable

from . import sanitize
from .approvals import ApprovalQueue, Denied
from .addons import AddonManager
from .audit import AuditLog
from .config import Settings
from .plugins import Registry, ToolSpec
from .recorder import Recorder
from .state import State
from .tunnel import TunnelManager
from .urlguard import Blocked, UrlGuard, is_sensitive_host, match_domain

HIGH_RISK = ("high", "critical")


class ToolError(Exception):
    pass


class EventBus:
    def __init__(self) -> None:
        self.subs: set[asyncio.Queue] = set()
        self.recent: collections.deque = collections.deque(maxlen=300)

    def publish(self, ev: dict) -> None:
        ev.setdefault("ts", time.time())
        if ev.get("t") != "frame":
            self.recent.append(ev)
        for q in list(self.subs):
            if ev.get("t") == "frame":
                while q.qsize() > 2:   # slow viewer: drop stale frames, never block the agent
                    try:
                        q.get_nowait()
                    except asyncio.QueueEmpty:
                        break
            try:
                q.put_nowait(ev)
            except asyncio.QueueFull:
                pass


class Runtime:
    def __init__(self, settings: Settings):
        self.settings = settings
        settings.prepare_dirs()
        self.audit = AuditLog(settings.audit_log)
        self.state = State(Path(settings.home) / "state.json")
        self.bus = EventBus()
        self.approvals = ApprovalQueue(settings.approval_timeout, self.bus.publish, self.audit)
        self.registry = Registry(self.state, settings.plugins_dir)
        self.registry.set_config_enabled(settings.enabled_tools)
        self.registry.set_default_on(settings.tools_default_on)
        self.guard = UrlGuard(settings.allow_localhost, {settings.port, settings.mcp_port},
                              resolve_dns=not settings.tor_active)
        self.mode = settings.mode
        self.trusted_scope = list(settings.trusted_scope)
        self.killed = False
        self.paused = False
        self.takeover = False
        self.human_active = 0          # >0 while the human is touching/typing in the shared view
        self.human_last = 0.0          # last human input time (short grace period)
        self.human_grace_until = 0.0   # let a just-finished verification settle before the agent resumes
        self.tor_vpn_ok = False          # set by the startup probe / navigation check when tor_vpn is on
        self.tor_vpn_detail = ""
        self._tor_vpn_at = 0.0
        self._tor_vpn_last: bool | None = None
        self.verification: dict[str, Any] | None = None   # active human-verification challenge (see verification.py)
        self.inflight: set[asyncio.Future] = set()
        self.allowed_once: set[str] = set()
        self.browser: Any = None
        self._calls = collections.deque(maxlen=2000)
        self.on_tools_changed: Callable[[], None] = lambda: None
        self.recorder = Recorder()      # macro recorder: successful calls only (see recorder.py)
        self.addons = AddonManager(self)
        self.tunnel = TunnelManager(self)
        self.registry.load_builtin()
        self.registry.scan_plugins()

    @property
    def human_verification_enabled(self) -> bool:
        v = self.state.data["prefs"].get("human_verification")
        return self.settings.human_verification if v is None else bool(v)

    def set_human_verification(self, on: bool, who: str = "live_view") -> None:
        self.state.data["prefs"]["human_verification"] = bool(on)
        self.state.save()
        self.audit.write("human_verification_setting", enabled=bool(on), by=who)
        if not on and self.browser and getattr(self.browser, "verifier", None):
            self.browser.verifier.force_clear()
        self.publish_state()

    # -- state helpers ---------------------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        b = self.browser
        return {"mode": self.mode, "trusted_scope": self.trusted_scope, "killed": self.killed,
                "paused": self.paused, "takeover": self.takeover,
                "human_active": self.human_active, "shared": not self.takeover,
                "verification": self.verification,
                "recording": bool(getattr(b, "recording", None)) if b is not None else False,
                "human_verification": self.human_verification_enabled,
                "addons": [n for n in ("external-access", "full-control", "cloudflare-tunnel") if self.addons.installed(n)],
                "buttons": sorted(b.buttons) if b is not None and hasattr(b, "buttons") else [],
                "profile": None if self.settings.cdp_url else self.settings.profile_name,
                "ephemeral": bool(self.settings.ephemeral),
                "tor": bool(self.settings.tor_active),
                "tor_proxy": self.settings.tor_socks if self.settings.tor else None,
                "tor_vpn": bool(self.settings.tor_vpn),
                "tor_vpn_ok": bool(self.tor_vpn_ok) if self.settings.tor_vpn else None}

    def publish_state(self) -> None:
        self.bus.publish({"t": "state", **self.snapshot()})

    def set_mode(self, mode: str, scope: list[str] | None = None, who: str = "user") -> None:
        if mode not in ("safe", "trusted"):
            raise ValueError("bad mode")
        if mode == "trusted" and who != "cli" and not self.addons.installed("full-control"):
            raise ValueError("FULL CONTROL switching is a separate add-on: install 'full-control' "
                             "(live view > Add-ons, or `mcp-browser-agent addon install full-control`), or start with --trusted")
        if mode == "trusted":
            self.trusted_scope = scope or self.trusted_scope or ["*"]
        self.mode = mode
        self.audit.write("mode_changed", mode=mode, scope=self.trusted_scope if mode == "trusted" else None, by=who)
        self.publish_state()

    def kill(self) -> None:
        self.killed = True
        for f in list(self.inflight):
            f.cancel()
        self.approvals.deny_all()
        self._release_inputs()
        self.human_active = 0
        self.audit.write("kill_switch", state="engaged")
        self.publish_state()

    def rearm(self) -> None:
        self.killed = False
        self.audit.write("kill_switch", state="released")
        self.publish_state()

    def set_takeover(self, on: bool) -> None:
        self.takeover = on
        if not on:
            self._release_inputs()
            # Verification is independent of exclusive control now: releasing takeover must
            # not silently dismiss a challenge that is still on screen.
        self.audit.write("takeover", state="started" if on else "ended")
        self.publish_state()

    def _release_inputs(self) -> None:
        """Never leave a mouse button stuck down after STOP / end of takeover."""
        b = self.browser
        if b is not None and getattr(b, "buttons", None):
            try:
                asyncio.ensure_future(b.release_all())
            except RuntimeError:
                pass

    def set_paused(self, on: bool) -> None:
        self.paused = on
        self.audit.write("pause", state=on)
        self.publish_state()

    # -- shared control (human + agent) ------------------------------------------------------
    def human_touch(self, down: bool) -> None:
        """The human pressed/released a finger or mouse button in the live view.

        The agent is not cut off: it simply pauses NEW tool calls while the touch is active and
        resumes as soon as the finger/button is lifted. Input already in flight is never cancelled.
        """
        if down:
            self.human_active += 1
        else:
            self.human_active = max(0, self.human_active - 1)
        self.human_last = time.time()
        self.publish_state()

    def human_activity(self) -> None:
        """Keyboard/wheel activity: hold new agent actions for a very short grace period."""
        self.human_last = time.time()

    def human_grace(self, seconds: float) -> None:
        """Keep the agent waiting briefly after a human action (e.g. a verification hold)."""
        self.human_grace_until = max(self.human_grace_until, time.time() + max(0.0, seconds))

    def human_reset(self) -> None:
        """A live-view connection dropped: never leave the agent paused forever."""
        self.human_active = 0
        self.human_last = 0.0
        self.human_grace_until = 0.0
        self.publish_state()

    # -- domain policy ---------------------------------------------------------------------
    async def authorize_navigation(self, url: str, top_level: bool = True) -> str:
        """Hard guards first (never overridable), then domain policy for the current mode."""
        if self.settings.tor_vpn and top_level:
            await self.require_tor_vpn()
        host = await self.guard.check(url, top_level=top_level)
        if not host or not top_level:
            return host
        d = self.state.data
        s = self.settings
        if match_domain(host, s.blocked_domains) or match_domain(host, d["deny_domains"]):
            raise Blocked(f"domain {host} is on the block list")
        # Loopback dev servers are permitted by UrlGuard when allow_localhost is on; SAFE mode
        # still asks once for a new domain, exactly like any other site.
        if self.mode == "trusted":
            if not match_domain(host, self.trusted_scope):
                raise Blocked(f"domain {host} is outside the Full Control scope {self.trusted_scope}")
            return host
        if (match_domain(host, s.allowed_domains) or match_domain(host, d["allow_domains"])
                or host in self.allowed_once):
            return host
        decision = await self.approvals.request(
            "domain", f"Allow the agent to open {host}?", risk="medium", details={"host": host, "url": url},
            options=["allow_once", "allow_always", "deny"])
        if decision == "allow_always":
            self.state.add("allow_domains", host)
        else:
            self.allowed_once.add(host)
        return host

    # -- Tor VPN (device-wide) ----------------------------------------------------------------
    async def require_tor_vpn(self, max_age: float = 0.0) -> None:
        """Fail closed unless a device-wide Tor VPN answers right now (max_age only avoids re-probing)."""
        if not self.settings.tor_vpn:
            return
        if self.tor_vpn_ok and (time.monotonic() - self._tor_vpn_at) < max_age:
            return
        from .browser import probe_tor_vpn
        ok, detail = await probe_tor_vpn()
        self.set_tor_vpn(ok, detail)
        if not ok:
            raise Blocked(f"Tor VPN is not active ({detail}); start the VPN or use --tor")

    def set_tor_vpn(self, ok: bool, detail: str = "") -> None:
        """Record a probe result; audit only on a transition so repeated probes stay quiet."""
        changed = self._tor_vpn_last is not ok
        self.tor_vpn_ok, self.tor_vpn_detail = bool(ok), detail
        self._tor_vpn_at, self._tor_vpn_last = time.monotonic(), bool(ok)
        if changed:
            self.audit.write("tor", enabled=bool(ok), mode="vpn", detail=detail[:160])

    # -- tool dispatch -----------------------------------------------------------------------
    async def call(self, spec: ToolSpec, kwargs: dict[str, Any]) -> Any:
        ctx = ToolContext(self, spec, kwargs)
        t0, status, err = time.time(), "ok", None
        self.bus.publish({"t": "action", "phase": "start", "tool": spec.name, "risk": spec.risk,
                          "args": ctx.safe_args()})
        try:
            if self.killed:
                raise ToolError("KILL SWITCH is engaged by the user. Stop and tell the user; do not retry.")
            if not self.registry.is_enabled(spec):
                raise ToolError(f"tool {spec.name!r} is disabled. Use request_tool_enable to ask the user.")
            if spec.wait_human:
                await self._wait_for_human()
            now = time.time()
            self._calls.append(now)
            if sum(1 for c in self._calls if now - c < 60) > self.settings.rate_limit_per_min:
                raise ToolError("tool-call rate limit exceeded; slow down")
            if self.mode == "safe" and (spec.risk in HIGH_RISK or spec.confirm):
                await self.approvals.request("action", f"Run {spec.name}?", risk=spec.risk,
                                             details={"tool": spec.name, "scope": spec.scope, "args": ctx.safe_args()})
                ctx.decision = "approved"
            elif self.mode == "trusted":
                ctx.decision = "auto(trusted)"
            rec_desc = await self.recorder.describe(self, spec, kwargs)
            inner = asyncio.ensure_future(spec.fn(ctx, **kwargs))
            self.inflight.add(inner)
            try:
                done, _ = await asyncio.wait({inner}, timeout=spec.timeout + self.settings.approval_timeout)
            except asyncio.CancelledError:
                inner.cancel()
                raise
            finally:
                self.inflight.discard(inner)
            if not done:
                inner.cancel()
                raise ToolError(f"{spec.name} timed out after {spec.timeout}s")
            if inner.cancelled():
                raise ToolError("Action cancelled by the user's kill switch.")
            result = inner.result()
            try:
                self.recorder.add(spec, kwargs, ctx._secret_args, rec_desc)
            except Exception:
                pass   # the recorder is best-effort and must never turn a successful action into an error
            return result
        except (Denied, Blocked) as e:
            status, err = "denied" if isinstance(e, Denied) else "blocked", str(e)
            raise ToolError(err) from None
        except ToolError as e:
            status, err = "error", str(e)
            raise
        except Exception as e:
            status, err = "error", f"{type(e).__name__}: {e}"
            raise ToolError(f"{spec.name} failed: {type(e).__name__}: {str(e)[:400]}") from None
        finally:
            ms = int((time.time() - t0) * 1000)
            self.audit.write("tool_call", tool=spec.name, scope=spec.scope, risk=spec.risk, mode=self.mode,
                             decision=ctx.decision, status=status, error=err, ms=ms, args=ctx.safe_args(),
                             url=ctx.url_hint())
            self.bus.publish({"t": "action", "phase": "end", "tool": spec.name, "status": status,
                              "error": err, "ms": ms})

    async def _wait_for_human(self) -> None:
        deadline = time.time() + 30
        while not self.killed:
            busy = self.paused or self.takeover or bool(self.verification)
            # Shared control: while a finger/button is down, or for a short grace period after
            # the last keystroke/wheel, let the human finish. The agent is never cancelled.
            touching = (self.human_active > 0 or (time.time() - self.human_last < 0.45)
                        or time.time() < self.human_grace_until
                        or bool(getattr(self.browser, "human_buttons", None)))
            if not busy and not touching:
                return
            if time.time() > deadline:
                if self.verification:
                    raise ToolError("The user is completing a human-verification challenge "
                                    f"({self.verification['kind']}). Do NOT try to solve or bypass it; wait, then retry / poll check_verification.")
                if touching and not busy:
                    raise ToolError("The user is interacting with the browser. Wait, then retry.")
                raise ToolError("The user has paused the agent or taken control. Wait, then poll get_status.")
            await asyncio.sleep(0.15)
        raise ToolError("KILL SWITCH is engaged by the user.")


class ToolContext:
    """What a tool function receives: safe helpers only (no shell, no raw settings secrets)."""

    def __init__(self, rt: Runtime, spec: ToolSpec, kwargs: dict[str, Any]):
        self.rt, self.spec, self.kwargs = rt, spec, kwargs
        self.decision = "allowed"
        self._secret_args: set[str] = set(spec.secret_args)   # masked in logs/live view until a tool proves otherwise

    @property
    def browser(self):
        return self.rt.browser

    @property
    def settings(self) -> Settings:
        return self.rt.settings

    @property
    def mode(self) -> str:
        return self.rt.mode

    async def page(self):
        page = await self.rt.browser.active_page()
        await self.rt.browser.verify_page(page)       # never act on / read a page that ended up somewhere forbidden
        return page

    def mark_secret(self, *argnames: str) -> None:
        self._secret_args.update(argnames)

    def reveal(self, *argnames: str) -> None:
        self._secret_args.difference_update(argnames)

    def safe_args(self) -> dict[str, Any]:
        return {k: ("***" if k in self._secret_args else v) for k, v in self.kwargs.items()}

    def url_hint(self) -> str | None:
        try:
            return self.rt.browser.current_url_hint()
        except Exception:
            return None

    def wrap(self, text: str, source: str = "page") -> str:
        return sanitize.wrap_untrusted(text, source, self.settings.max_output_chars)

    async def confirm(self, summary: str, *, risk: str = "high", details: dict | None = None) -> None:
        """Dynamic confirmation (e.g. password field). SAFE mode asks the human; TRUSTED does not."""
        if self.rt.mode == "safe":
            await self.rt.approvals.request("action", summary, risk=risk, details=details or {})
            self.decision = "approved"

    def emit(self, ev: dict) -> None:
        self.rt.bus.publish(ev)

    async def check_url(self, url: str) -> str:
        return await self.rt.authorize_navigation(url)

    def is_sensitive_site(self, url: str) -> bool:
        from urllib.parse import urlsplit
        return is_sensitive_host(urlsplit(url).hostname or "")
