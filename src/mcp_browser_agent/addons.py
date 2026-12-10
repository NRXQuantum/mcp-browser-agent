"""Add-ons: separate, human-installed features that widen what the server allows.

An add-on is *not* an agent tool and *not* a quarantined user plugin. It is a built-in capability switch that only a
human can flip: from the CLI (`mcp-browser-agent addon install NAME`), from the authenticated live view (typed
confirmation phrase), or declaratively (config `addons:` / env `MBA_ADDONS`). The agent has no tool that can touch them.

  external-access    token-free MCP endpoint (for Claude/Gemini/ChatGPT connectors that cannot send a header)
  full-control       permits the runtime SAFE -> FULL CONTROL switch (live view / API)
  cloudflare-tunnel  one-click public HTTPS URL for the MCP endpoint (and, opt-in, the live view) through a Cloudflare quick tunnel
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class AddonInfo:
    name: str
    title: str
    summary: str
    warning: str
    phrase: str          # typed confirmation required in the live view (never required for the CLI: the CLI *is* the human)


KNOWN: dict[str, AddonInfo] = {
    "external-access": AddonInfo(
        "external-access", "Token-free external access",
        "The MCP endpoint accepts connections WITHOUT a bearer token, so any MCP client (Claude, Gemini, ...) can connect "
        "to the URL alone. The live view keeps its own sign-in.",
        "Anyone who learns the MCP URL can drive this browser (SAFE mode still asks YOU before sensitive actions). "
        "Only share the URL with yourself; stop the tunnel when you are done.",
        "ENABLE TOKEN-FREE ACCESS"),
    "full-control": AddonInfo(
        "full-control", "Full Control switch",
        "Adds the ability to switch from SAFE mode to FULL CONTROL while the server runs (live view button / API). "
        "Without it the server stays in SAFE mode unless you start it with --trusted.",
        "In FULL CONTROL the agent acts without per-action approval (hard URL guards, audit log and STOP stay active).",
        "INSTALL FULL CONTROL"),
    "cloudflare-tunnel": AddonInfo(
        "cloudflare-tunnel", "Cloudflare tunnel (use MCP from anywhere)",
        "One click publishes the MCP endpoint at a public https://*.trycloudflare.com URL through the free Cloudflare "
        "quick tunnel, with the correct Host header for whatever port you configured. cloudflared is downloaded "
        "automatically when missing.",
        "This makes the MCP endpoint reachable from the internet. Combine it with the bearer token (default) or the "
        "token-free add-on knowingly. Publishing the live view is a separate, explicit opt-in that still requires the "
        "live-view sign-in, Host/Origin checks and rate limiting.",
        "ENABLE PUBLIC TUNNEL"),
}


class AddonManager:
    """State lives in state.json (human-only file); config/env can additionally declare add-ons."""

    def __init__(self, rt: Any):
        self.rt = rt

    def _declared(self) -> set[str]:
        return set(self.rt.settings.addons)

    def installed(self, name: str) -> bool:
        if name not in KNOWN:
            return False
        return name in self._declared() or name in self.rt.state.data["addons"]

    def install(self, name: str, who: str = "cli") -> None:
        if name not in KNOWN:
            raise ValueError(f"unknown add-on {name!r}; known: {sorted(KNOWN)}")
        if name == "external-access":
            from .config import mixed_shared_access_error
            live = self.rt.tunnel.get("live")
            running = bool(live.url or live.status in ("starting", "running"))
            err = mixed_shared_access_error(self.rt.settings, True, running)
            if err:
                raise ValueError(err)
        d = self.rt.state.data["addons"]
        if name not in d:
            d[name] = {"installed_at": int(time.time()), "by": who}
            self.rt.state.save()
        self.rt.audit.write("addon_installed", addon=name, by=who)
        self.rt.publish_state()

    def uninstall(self, name: str, who: str = "cli") -> None:
        if name not in KNOWN:
            raise ValueError(f"unknown add-on {name!r}")
        if name in self._declared():
            raise ValueError(f"{name} is declared in config/env (addons); remove it there")
        if self.rt.state.data["addons"].pop(name, None) is not None:
            self.rt.state.save()
        if name == "full-control" and self.rt.mode == "trusted":
            self.rt.set_mode("safe", who=who)         # losing the add-on drops back to SAFE immediately
        self.rt.audit.write("addon_removed", addon=name, by=who)
        self.rt.publish_state()

    def public(self) -> list[dict[str, Any]]:
        out = []
        for n, a in KNOWN.items():
            out.append({"name": n, "title": a.title, "summary": a.summary, "warning": a.warning, "phrase": a.phrase,
                        "installed": self.installed(n), "managed_by_config": n in self._declared()})
        return out
