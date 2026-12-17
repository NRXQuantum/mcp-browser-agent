"""Configuration: defaults < config file (YAML) < environment (MBA_*) < CLI flags."""
from __future__ import annotations

import os
import secrets
import sys
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any


def default_home() -> Path:
    if os.environ.get("MBA_HOME"):
        return Path(os.environ["MBA_HOME"]).expanduser()
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home())) / "mcp-browser-agent"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "mcp-browser-agent"
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "mcp-browser-agent"


@dataclass
class Settings:
    # --- live view / control channel -------------------------------------------------
    host: str = "127.0.0.1"
    port: int = 8765
    allowed_hosts: list[str] = field(default_factory=list)    # extra Host headers accepted
    allowed_origins: list[str] = field(default_factory=list)  # extra Origins accepted
    tls_cert: str | None = None
    tls_key: str | None = None
    insecure_http_remote: bool = False   # DANGEROUS: plain HTTP on a non-loopback host
    password: str | None = None          # optional; prefer env MBA_PASSWORD
    token: str | None = None             # optional fixed token (env MBA_TOKEN); default random
    rate_limit_per_min: int = 600
    # --- MCP transport -----------------------------------------------------------------
    transport: str = "stdio"             # stdio | streamable-http
    mcp_port: int = 8766
    # --- permission model --------------------------------------------------------------
    mode: str = "safe"                   # safe | trusted
    trusted_scope: list[str] = field(default_factory=lambda: ["*"])  # domains in Full Control
    allowed_domains: list[str] = field(default_factory=list)
    blocked_domains: list[str] = field(default_factory=list)
    allow_localhost: bool = True         # permit loopback targets (dev servers); own control ports stay blocked
    approval_timeout: int = 120
    # --- browser -----------------------------------------------------------------------
    headless: bool = True
    profile: str | None = None           # named persistent sandbox profile; None means the "default" one
    ephemeral: bool = False              # throw-away profile: do not load or keep any cookies/logins
    cdp_url: str | None = None           # connect to a remote Chromium (new isolated context by default)
    use_existing_context: bool = False   # CDP: adopt the browser's real profile/context (keeps cookies/clearance)
    browser_path: str | None = None      # custom Chromium executable (e.g. Termux)
    proxy: str | None = None
    tor: bool = False                    # route the browser through Tor SOCKS5 (fail-closed)
    tor_port: int = 9050                 # Tor SOCKS5 port on 127.0.0.1 (Tor Browser uses 9150)
    tor_vpn: bool = False                # use a device-wide Tor VPN (no local proxy); allows .onion
    viewport_width: int = 1280
    viewport_height: int = 800
    default_search_engine: str = "duckduckgo"
    search_fallback: bool = True         # if an engine shows a human check, retry the query on another engine
    search_fallback_engine: str = "duckduckgo"
    # --- browser compatibility (see docs/COMPATIBILITY.md) -------------------------------------
    stealth: bool = True                 # remove obvious automation tells (webdriver flag, HeadlessChrome UA, ...)
    human_mouse: bool = True             # curved, variable-speed agent pointer paths (Bézier + Fitts's law)
    user_agent: str | None = None        # override; default = detected Chromium UA without "Headless"
    locale: str | None = None            # e.g. "en-US", "bn-BD"; default = OS/browser default
    timezone: str | None = None          # IANA id, e.g. "Asia/Dhaka"; default = OS default
    browser_channel: str | None = None   # "chromium" (new headless), "chrome", "msedge" (installed browsers)
    browser_choice: str | None = None    # auto | brave | chrome | chromium | edge (desktop); Termux always uses Chromium
    # --- human verification assistance (CAPTCHA / "are you human" pages) -----------------------
    human_verification: bool = True      # detect challenges, pause the agent, ask YOU to solve them in the live view
    # --- add-ons (separate, human-installed features; see docs/ADDONS.md) -----------------------
    addons: list[str] = field(default_factory=list)  # declaratively installed: external-access, full-control, cloudflare-tunnel
    tunnel: bool = False                 # start the MCP Cloudflare quick tunnel together with the server
    tunnel_live: bool = False            # ALSO publish the authenticated live view (separate, opt-in tunnel)
    allow_open_shared_mcp: bool = False  # DANGEROUS: token-free MCP on a shared port even with --tunnel-live
    allow_remote_mcp: bool = False       # shared port behind a reverse proxy (Render/Fly/nginx): accept /mcp from
                                         # non-loopback peers and their forwarded Host; bearer + Origin rules stay on
    cloudflared_path: str | None = None  # custom cloudflared binary
    tunnel_provider: str = "auto"        # auto | cloudflared | localhost.run (auto tries cloudflared, falls back to localhost.run)
    persist_token: bool = False          # keep one stable live-view token across restarts (stored 0600 in <home>/token)
    # --- tools / plugins / downloads -----------------------------------------------------
    enabled_tools: list[str] = field(default_factory=list)  # tool names or group names
    tools_default_on: bool = True        # every built-in tool is available; opt out per tool/group in the live view
    plugins_dir: str | None = None
    max_download_mb: int = 100
    nav_timeout_ms: int = 30000          # hard page-load limit; raise it for heavy sites (clamped 5-180 s)
    ready_timeout_ms: int = 10000        # how long navigate waits for visible content (also caps the initial request)
    max_upload_mb: int = 25              # one file uploaded by the human through the live view
    uploads_quota_mb: int = 200          # total size of the uploads dir
    allow_risky_downloads: bool = False  # still blocks executables unless true
    max_output_chars: int = 20000
    # --- paths ---------------------------------------------------------------------------
    home: str = ""
    audit_log: str = ""

    def __post_init__(self) -> None:
        self.home = self.home or str(default_home())
        self.audit_log = self.audit_log or str(Path(self.home) / "audit.jsonl")
        self.plugins_dir = self.plugins_dir or str(Path(self.home) / "plugins")
        if self.mode not in ("safe", "trusted"):
            raise ValueError("mode must be 'safe' or 'trusted'")
        if self.transport not in ("stdio", "streamable-http"):
            raise ValueError("transport must be stdio or streamable-http")
        if self.tunnel_provider not in ("auto", "cloudflared", "localhost.run"):
            raise ValueError("tunnel_provider must be auto, cloudflared or localhost.run")
        if self.tor:
            if not 1 <= int(self.tor_port) <= 65535:
                raise ValueError("tor_port must be between 1 and 65535")
            if self.proxy:
                raise ValueError("config sets both proxy and tor; remove proxy or use one of them")
        if self.tor_vpn:
            if self.tor:
                raise ValueError("config sets both tor and tor_vpn; use one of them")
            if self.proxy:
                raise ValueError("config sets both proxy and tor_vpn; remove proxy or use one of them")
        from .addons import KNOWN
        bad = [a for a in self.addons if a not in KNOWN]
        if bad:
            raise ValueError(f"unknown add-on(s) {bad}; known: {sorted(KNOWN)}")

    # derived paths
    @property
    def profiles_dir(self) -> Path:
        return Path(self.home) / "profiles"

    @property
    def profile_name(self) -> str | None:
        """The profile this run will use, or None for a throw-away (ephemeral) run.

        Persistent is the default on every platform: cookies, consent and logins survive restarts.
        `--ephemeral` (or `ephemeral: true`, or env MBA_EPHEMERAL) opts out for one run.
        """
        if self.ephemeral:
            return None
        return self.profile or "default"

    @property
    def profile_dir(self) -> Path | None:
        """On-disk directory of the resolved profile, or None for an ephemeral run."""
        name = self.profile_name
        if name is None:
            return None
        from .files import safe_filename
        return self.profiles_dir / safe_filename(name)

    @property
    def downloads_dir(self) -> Path:
        return Path(self.home) / "downloads"

    @property
    def uploads_dir(self) -> Path:
        return Path(self.home) / "uploads"

    @property
    def data_dir(self) -> Path:
        return Path(self.home) / "data"

    @property
    def is_loopback_bind(self) -> bool:
        return self.host in ("127.0.0.1", "localhost", "::1")

    @property
    def tls_enabled(self) -> bool:
        return bool(self.tls_cert and self.tls_key) or not self.is_loopback_bind and not self.insecure_http_remote

    @property
    def page_timeout_ms(self) -> int:
        """Navigation timeout used by every goto/reload, clamped to a sane 5-180 seconds."""
        return max(5000, min(180000, int(self.nav_timeout_ms or 30000)))

    @property
    def ready_wait_ms(self) -> int:
        """How long navigate waits for visible content, clamped to 1-60 seconds."""
        return max(1000, min(60000, int(self.ready_timeout_ms or 10000)))

    @property
    def tor_socks(self) -> str:
        """Tor SOCKS5 endpoint used by `--tor` (dialled by Chromium, never by the guard)."""
        return f"socks5://127.0.0.1:{int(self.tor_port or 9050)}"

    @property
    def tor_active(self) -> bool:
        """True when traffic is meant to leave through Tor (local SOCKS proxy or a device VPN)."""
        return bool(self.tor or self.tor_vpn)

    def prepare_dirs(self) -> None:
        for p in (self.home, self.downloads_dir, self.uploads_dir, self.data_dir, self.plugins_dir):
            Path(p).mkdir(parents=True, exist_ok=True)
            try:
                os.chmod(p, 0o700)
            except OSError:
                pass

    def public_dict(self) -> dict[str, Any]:
        d = {k: getattr(self, k) for k in (f.name for f in fields(self))}
        for k in ("password", "token"):
            d[k] = "***" if d.get(k) else None
        return d


def shared_port(settings: Settings) -> bool:
    """True when the MCP endpoint rides on the live-view listener instead of its own port."""
    return settings.transport == "streamable-http" and int(settings.port) == int(settings.mcp_port)


def mixed_shared_access_error(settings: Settings, external_access: bool, live_requested: bool | None = None) -> str | None:
    """Refuse the combination that silently turns the public live-view URL into token-free MCP.

    `external-access` removes the bearer requirement. A live-view tunnel publishes the whole shared port, including
    `/mcp`, so unless the human explicitly opts in we stop before opening it and suggest separate ports.
    `allow_remote_mcp` (reverse proxy such as Render) exposes `/mcp` to every non-loopback peer, so it is refused
    while the endpoint is token-free for the same reason.
    `live_requested` defaults to the startup flag (`tunnel_live`); runtime callers pass whether a live tunnel is
    already running / is being started.
    """
    if not shared_port(settings):
        return None
    if external_access and settings.allow_remote_mcp and not settings.allow_open_shared_mcp:
        return (
            "refusing: allow_remote_mcp exposes /mcp to non-loopback peers, and the external-access add-on makes "
            "/mcp token-free, so anyone who knows the URL could drive the browser. Remove external-access, keep the "
            "bearer token (MBA_TOKEN), or set allow_open_shared_mcp / pass --allow-open-shared-mcp if you really "
            "accept that risk."
        )
    live = settings.tunnel_live if live_requested is None else live_requested
    if external_access and live and not settings.allow_open_shared_mcp:
        return (
            "refusing: port and mcp_port are the same, the external-access add-on makes /mcp token-free, and a "
            "live-view tunnel would publish that same port. Anyone with the live-view URL could drive the browser. "
            "Use two different ports (--port / --mcp-port), remove external-access, stop the live tunnel, or set "
            "allow_open_shared_mcp / pass --allow-open-shared-mcp if you really accept that risk."
        )
    return None


_LISTS = {"allowed_hosts", "allowed_origins", "trusted_scope", "allowed_domains", "blocked_domains", "enabled_tools", "addons"}
_BOOLS = {"headless", "allow_localhost", "insecure_http_remote", "allow_risky_downloads", "stealth", "human_mouse",
          "use_existing_context", "human_verification", "tunnel", "tunnel_live", "allow_open_shared_mcp",
          "allow_remote_mcp", "persist_token", "search_fallback", "tools_default_on", "ephemeral", "tor", "tor_vpn"}
_INTS = {"port", "mcp_port", "rate_limit_per_min", "approval_timeout", "viewport_width", "viewport_height",
         "max_download_mb", "nav_timeout_ms", "ready_timeout_ms", "max_upload_mb", "uploads_quota_mb", "max_output_chars",
         "tor_port"}


def _coerce(name: str, v: Any) -> Any:
    if name in _LISTS and isinstance(v, str):
        return [x.strip() for x in v.split(",") if x.strip()]
    if name in _BOOLS and isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    if name in _INTS and isinstance(v, str):
        return int(v)
    return v


def load_settings(config_file: str | None = None, cli: dict[str, Any] | None = None) -> Settings:
    names = {f.name for f in fields(Settings)}
    merged: dict[str, Any] = {}
    path = config_file or os.environ.get("MBA_CONFIG")
    if path:
        import yaml
        with open(path, encoding="utf-8") as fh:
            data = yaml.safe_load(fh) or {}
        unknown = set(data) - names
        if unknown:
            raise ValueError(f"unknown config keys: {sorted(unknown)}")
        merged.update(data)
    for n in names:
        env = os.environ.get("MBA_" + n.upper())
        if env is not None:
            merged[n] = env
    for k, v in (cli or {}).items():
        if v is not None and k in names:
            merged[k] = v
    return Settings(**{k: _coerce(k, v) for k, v in merged.items()})


def new_token() -> str:
    return secrets.token_urlsafe(32)


def load_or_create_token(home: str) -> str:
    """Stable live-view token kept in <home>/token (0600). Used with persist_token / the external-access add-on."""
    p = Path(home) / "token"
    try:
        t = p.read_text("utf-8").strip()
        if len(t) >= 32:
            return t
    except OSError:
        pass
    t = new_token()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(t, encoding="utf-8")
    try:
        os.chmod(p, 0o600)       # best effort on Windows (ACLs are inherited from the per-user APPDATA folder)
    except OSError:
        pass
    return t
