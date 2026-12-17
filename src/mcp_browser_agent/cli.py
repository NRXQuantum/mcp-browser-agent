"""Command line: serve | update | tools | plugins | audit | docs | token."""
from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys

from . import __version__
from .config import load_or_create_token, load_settings, new_token

BANNER_TRUSTED = """
##############################################################################
#  WARNING: FULL CONTROL (TRUSTED) MODE                                      #
#  The agent acts WITHOUT per-action confirmation. This REDUCES SAFETY.      #
#  Still enforced: auth, audit log, STOP button, URL/SSRF guards, download   #
#  blocking, sandboxed profile, scope = {scope}
##############################################################################
"""


def log(*a):
    print(*a, file=sys.stderr, flush=True)       # stdout is reserved for the MCP stdio protocol


def add_common(p: argparse.ArgumentParser) -> None:
    p.add_argument("--config", help="YAML config file (or env MBA_CONFIG)")
    p.add_argument("--home", help="data directory (or env MBA_HOME)")


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser("mcp-browser-agent", description="Security-first MCP browser server with live view.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="run the MCP server + live view (default)")
    add_common(s)
    s.add_argument("--host", help="live-view bind address (default 127.0.0.1)")
    s.add_argument("--port", type=int, help="live-view port (default 8765; env MBA_PORT)")
    s.add_argument("--transport", choices=["stdio", "streamable-http"])
    s.add_argument("--mcp-port", type=int, help="port for streamable-http MCP transport")
    s.add_argument("--trusted", action="store_true", help="start in FULL CONTROL mode (explicit opt-in)")
    s.add_argument("--trusted-scope", help="comma list of domain patterns allowed in FULL CONTROL (default: * = any public site)")
    s.add_argument("--headed", action="store_true", help="show the browser window (needs a display)")
    s.add_argument("--profile", help="named persistent sandbox profile (default: 'default'; cookies/logins survive restarts)")
    s.add_argument("--ephemeral", action="store_true", default=None,
                   help="throw-away profile: do not load saved cookies/logins and discard this run's cookies on exit")
    s.add_argument("--reset-profile", action="store_true", default=None,
                   help="delete the profile (its cookies/logins) before starting, then create a clean one")
    s.add_argument("--cdp-url", help="attach to a Chromium already running with --remote-debugging-port "
                                     "(default: a fresh isolated context)")
    s.add_argument("--browser-path", help="path to a Chromium executable (e.g. Termux)")
    s.add_argument("--allow-localhost", action="store_true", default=None,
                   help="allow the browser to open loopback dev servers (default: on)")
    s.add_argument("--tor", action="store_true", default=None,
                   help="route the browser through Tor SOCKS5 at 127.0.0.1 (fail-closed: refuses to start if absent)")
    s.add_argument("--tor-port", type=int, default=None,
                   help="Tor SOCKS5 port for --tor (default 9050; Tor Browser uses 9150)")
    s.add_argument("--tor-vpn", action="store_true", default=None,
                   help="use a device-wide Tor VPN instead of a local SOCKS proxy (no proxy flags; .onion works)")
    s.add_argument("--no-localhost", dest="allow_localhost", action="store_const", const=False, default=None,
                   help="block all loopback dev servers again")
    s.add_argument("--allow-domain", action="append", dest="allowed_domains", help="pre-approve a domain (repeatable)")
    s.add_argument("--enable-tools", help="comma list of optional tools/groups to enable, e.g. cookies,forms,downloads")
    s.add_argument("--plugins-dir")
    s.add_argument("--tls-cert"); s.add_argument("--tls-key")
    s.add_argument("--insecure-http-remote", action="store_true", default=None,
                   help="DANGEROUS: plain HTTP on a non-loopback host")
    s.add_argument("--allowed-host", action="append", dest="allowed_hosts", help="extra Host header[:port] accepted (tunnels/proxies)")
    s.add_argument("--use-existing-context", action="store_true", default=None,
                   help="with --cdp-url, use the browser's real profile/context instead of a fresh isolated one "
                        "(keeps cookies and HUMAN/Cloudflare clearance; the agent can see that profile's logins)")
    s.add_argument("--no-open-hint", action="store_true")
    s.add_argument("--no-human-verification", dest="human_verification", action="store_const", const=False, default=None,
                   help="turn OFF the CAPTCHA/human-check assistance (default: on)")
    s.add_argument("--no-stealth", dest="stealth", action="store_const", const=False, default=None,
                   help="turn OFF the browser-compatibility fixes (webdriver flag, HeadlessChrome UA, ...)")
    s.add_argument("--no-human-mouse", dest="human_mouse", action="store_const", const=False, default=None,
                   help="disable curved/variable-speed agent pointer paths (faster, but robotic)")
    s.add_argument("--user-agent"); s.add_argument("--locale", help="e.g. en-US, bn-BD"); s.add_argument("--timezone", help="e.g. Asia/Dhaka")
    s.add_argument("--browser-channel", help="chromium (new headless), chrome or msedge")
    s.add_argument("--browser-choice", choices=["auto", "brave", "chrome", "chromium", "edge"],
                   help="desktop browser to drive (default: auto-detect; asks when Brave and Chrome/Chromium are both installed)")
    s.add_argument("--no-search-fallback", dest="search_fallback", action="store_const", const=False, default=None,
                   help="do not retry another engine when a search shows a human-verification page")
    s.add_argument("--search-fallback-engine", help="engine to retry after a human check (default: duckduckgo)")
    s.add_argument("--addon", action="append", dest="addons", help="install an add-on for this run (repeatable): external-access, full-control, cloudflare-tunnel")
    s.add_argument("--tunnel", dest="tunnel", action="store_const", const=True, default=None,
                   help="publish the MCP endpoint through a public tunnel (implies streamable-http + the cloudflare-tunnel add-on)")
    s.add_argument("--tunnel-live", dest="tunnel_live", action="store_const", const=True, default=None,
                   help="ALSO publish the authenticated live view (separate tunnel; still requires the live-view sign-in)")
    s.add_argument("--allow-open-shared-mcp", dest="allow_open_shared_mcp", action="store_const", const=True, default=None,
                   help="DANGEROUS: with --tunnel-live + external-access, allow token-free MCP on a shared live-view port")
    s.add_argument("--allow-remote-mcp", dest="allow_remote_mcp", action="store_const", const=True, default=None,
                   help="shared port behind a reverse proxy (e.g. Render): accept /mcp from non-loopback peers and "
                        "their forwarded Host. Bearer token and the Origin rejection stay on")
    s.add_argument("--persist-token", dest="persist_token", action="store_const", const=True, default=None,
                   help="keep one stable live-view token across restarts (<home>/token)")
    s.add_argument("--tunnel-provider", choices=["auto", "cloudflared", "localhost.run"],
                   help="public tunnel provider (default: auto = cloudflared, falling back to localhost.run via ssh)")
    t = sub.add_parser("tools", help="list tools"); add_common(t)
    pl = sub.add_parser("plugins", help="list / approve / revoke user plugins"); add_common(pl)
    pl.add_argument("action", choices=["list", "approve", "revoke"]); pl.add_argument("file", nargs="?")
    pl.add_argument("--sha256", help="hash you reviewed (approve fails if the file differs)")
    a = sub.add_parser("audit", help="verify the audit-log hash chain / tail it"); add_common(a)
    a.add_argument("action", choices=["verify", "tail"], nargs="?", default="verify")
    ad = sub.add_parser("addon", help="list / install / uninstall add-ons (external-access, full-control, cloudflare-tunnel)"); add_common(ad)
    ad.add_argument("action", choices=["list", "install", "uninstall"]); ad.add_argument("name", nargs="?")
    tn = sub.add_parser("tunnel", help="standalone Cloudflare quick tunnel for the MCP port, or --live for the live-view port"); add_common(tn)
    tn.add_argument("--mcp-port", type=int); tn.add_argument("--port", type=int); tn.add_argument("--print-command", action="store_true", help="only print the command")
    tn.add_argument("--live", action="store_true", help="publish the live view port instead of the MCP port")
    tn.add_argument("--tunnel-provider", choices=["auto", "cloudflared", "localhost.run"],
                    help="public tunnel provider (default: auto = cloudflared, falling back to localhost.run via ssh)")
    d = sub.add_parser("docs", help="write docs/TOOLS.md from the registry"); add_common(d)
    d.add_argument("--out", default="docs/TOOLS.md")
    u = sub.add_parser("update", help="check GitHub for a newer version and optionally install it")
    u.add_argument("--check", action="store_true", help="only report whether an update is available")
    u.add_argument("--yes", "-y", action="store_true", help="install without asking for confirmation")
    return ap


def settings_from(args):
    cli = {k: getattr(args, k, None) for k in ("host", "port", "transport", "mcp_port", "profile", "ephemeral", "cdp_url", "browser_path",
                                               "plugins_dir", "tls_cert", "tls_key", "home", "allowed_domains", "allowed_hosts",
                                               "human_verification", "stealth", "human_mouse", "user_agent", "locale", "timezone",
                                               "browser_channel", "browser_choice", "search_fallback", "search_fallback_engine",
                                               "use_existing_context", "tor", "tor_port", "tor_vpn",
                                               "addons", "tunnel", "tunnel_live", "allow_open_shared_mcp", "allow_remote_mcp",
                                               "persist_token", "tunnel_provider")}
    if getattr(args, "tor_port", None) is not None:
        cli["tor"] = True
    if getattr(args, "trusted", False):
        cli["mode"] = "trusted"
    if getattr(args, "trusted_scope", None):
        cli["trusted_scope"] = args.trusted_scope.split(",")
    if getattr(args, "headed", False):
        cli["headless"] = False
    # store_true flags default to False, --no-localhost to None/False; only pass explicit choices.
    for flag in ("allow_localhost", "insecure_http_remote"):
        v = getattr(args, flag, None)
        if v is not None:
            cli[flag] = bool(v)
    if getattr(args, "enable_tools", None):
        cli["enabled_tools"] = args.enable_tools.split(",")
    if cli.get("tunnel") or cli.get("tunnel_live"):   # a tunnel only makes sense for the HTTP transport
        cli["transport"] = "streamable-http"
        cli["addons"] = list(dict.fromkeys((cli.get("addons") or []) + ["cloudflare-tunnel"]))
    return load_settings(args.config, cli)


def _profile_in_use(pdir) -> bool:
    """Best effort: Chromium drops a SingletonLock symlink ('hostname-pid') in the profile it is using."""
    try:
        target = os.readlink(pdir / "SingletonLock")
        os.kill(int(str(target).rsplit("-", 1)[-1]), 0)
        return True
    except (OSError, ValueError):
        return False


def reset_profile(settings) -> None:
    """--reset-profile: delete the resolved profile so the next launch starts with a clean cookie jar.

    This is a deliberate, human-typed command (it throws away saved logins), so it does not ask again.
    """
    if settings.ephemeral:
        log("  [!] --reset-profile ignored: --ephemeral already starts from a throw-away profile.")
        return
    pdir = settings.profile_dir
    if pdir is None or not pdir.exists():
        log(f"  profile {settings.profile_name!r} is already empty; nothing to reset.")
        return
    if _profile_in_use(pdir):
        log(f"  [!] profile {settings.profile_name!r} is in use by a running browser ({pdir}); stop it first.")
        raise SystemExit(2)
    import shutil
    shutil.rmtree(pdir, ignore_errors=True)
    log(f"  profile {settings.profile_name!r} reset: removed {pdir}")


def choose_browser(settings) -> None:
    """Desktop convenience: ask once when Brave and Chrome/Chromium are both installed.

    Termux always uses its system Chromium; an explicit --browser-choice/--browser-path/--cdp-url
    always wins. Non-interactive runs (MCP stdio, services) pick a sensible default silently.
    """
    from .browser import _on_termux, detect_browsers
    if (settings.browser_path or settings.cdp_url or settings.browser_channel
            or settings.browser_choice not in (None, "", "auto")):
        return
    if _on_termux():
        return
    found = detect_browsers()
    names = [n for n in ("brave", "chrome", "chromium") if n in found]
    if "brave" in names and any(n in names for n in ("chrome", "chromium")):
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            settings.browser_choice = "chrome" if "chrome" in names else "chromium"
            return
        others = [n for n in ("chrome", "chromium") if n in names]
        print("Two browsers are available:", file=sys.stderr)
        print("  1) Brave", file=sys.stderr)
        for i, n in enumerate(others, 2):
            print(f"  {i}) {n.title()}", file=sys.stderr)
        try:
            pick = input("Which one should the agent use? [1]: ").strip() or "1"
        except (EOFError, KeyboardInterrupt):
            pick = "1"
        settings.browser_choice = "brave" if pick == "1" else (others[int(pick) - 2] if pick.isdigit() and 1 < int(pick) <= len(others) + 1 else others[0])
    elif len(names) == 1:
        settings.browser_choice = names[0]
    else:
        settings.browser_choice = "auto"


async def start_tunnel(rt, target: str = "mcp") -> None:
    """Start a quick tunnel and print its verified public URL once it serves publicly."""
    label = "live view" if target == "live" else "MCP endpoint"
    try:
        log(f"  Starting public tunnel for the {label} (verifying public DNS/HTTPS; retries 429/bad hostnames; provider={rt.settings.tunnel_provider}) ...")
        await rt.tunnel.start(who="cli", target=target)
        t = rt.tunnel.get(target)
        # cloudflared may hit 429 and retry, and a new trycloudflare.com name can take a couple of minutes to resolve;
        # auto mode then falls back to localhost.run within the overall ~240 s budget.
        for _ in range(620):
            await asyncio.sleep(0.5)
            if t.status in ("running", "error"):
                break
        if t.url and t.status == "running":
            if target == "live":
                log(f"\n  PUBLIC LIVE VIEW:  {t.url}/  (sign-in with the live-view token/password is still required)")
                if rt.settings.transport == "streamable-http" and rt.settings.port == rt.settings.mcp_port:
                    auth_note = "no token needed (external-access add-on)" if rt.addons.installed("external-access") else "send  Authorization: Bearer <token>"
                    log(f"  SAME PORT ALSO SERVES MCP:  {t.url}/mcp   ({auth_note})")
            else:
                auth_note = "no token needed (external-access add-on)" if rt.addons.installed("external-access") else "send  Authorization: Bearer <token>"
                log(f"\n  PUBLIC MCP URL:  {t.url}/mcp   ({auth_note})")
            log(f"  Tunnel command: {' '.join(t.command)}\n")
        else:
            log(f"  [!] tunnel did not start: {t.error or 'timeout'}")
    except ValueError as e:
        log(f"  [!] tunnel: {e}")


async def serve(args) -> None:
    import uvicorn
    from .browser import BrowserManager
    from .mcp_server import McpBridge
    from .runtime import Runtime
    from .web.server import Auth, create_app

    settings = settings_from(args)
    if getattr(args, "reset_profile", False):
        reset_profile(settings)
    choose_browser(settings)
    rt = Runtime(settings)
    from .mcp_http import mixed_shared_access_error, shared_endpoint, shared_port
    shared = shared_port(settings)
    error = mixed_shared_access_error(settings, rt.addons.installed("external-access"))
    if error:
        log(f"  [!] {error}")
        raise SystemExit(2)
    if settings.allow_remote_mcp and not shared:
        log("  [!] allow_remote_mcp is meant for the shared port (port == mcp_port): a separate MCP port stays bound "
            "to 127.0.0.1, so a reverse proxy cannot reach it. Set both ports to the same value.")
    stable = settings.persist_token or rt.addons.installed("external-access")
    token = settings.token or os.environ.get("MBA_TOKEN") or (load_or_create_token(settings.home) if stable else new_token())
    password = settings.password or os.environ.get("MBA_PASSWORD")
    cert, key = settings.tls_cert, settings.tls_key
    if not settings.is_loopback_bind and not (cert and key) and not settings.insecure_http_remote:
        from .tls import ensure_self_signed
        cert, key = ensure_self_signed(settings.home, settings.host)
        log(f"[tls] non-loopback bind: using a self-signed certificate ({cert}). Pin it in your client.")
    if not settings.is_loopback_bind and settings.insecure_http_remote and not (cert and key):
        log("[!!] --insecure-http-remote: live view and token travel in PLAINTEXT. Use an SSH tunnel instead.")
    tls = bool(cert and key)
    bm = BrowserManager(rt)
    await bm.start()
    bridge = McpBridge(rt, settings.host if settings.is_loopback_bind else "127.0.0.1", settings.mcp_port,
                       allow_remote_mcp=settings.allow_remote_mcp)
    bridge.sync()
    auth = Auth(token, password)
    mcp_app = mcp_lifespan = None
    if shared:
        mcp_app, mcp_lifespan = shared_endpoint(bridge, auth, settings, rt,
                                                loopback_only=not settings.is_loopback_bind and not settings.allow_remote_mcp)
    app = create_app(rt, auth, settings.port, tls, mcp_app=mcp_app, mcp_lifespan=mcp_lifespan)
    cfg = uvicorn.Config(app, host=settings.host, port=settings.port, log_level="warning", ssl_certfile=cert, ssl_keyfile=key,
                         ws_max_size=1 << 20, server_header=False)
    web = uvicorn.Server(cfg)
    web.install_signal_handlers = lambda: None
    tasks = [asyncio.ensure_future(web.serve())]
    scheme = "https" if tls else "http"
    log(f"\n  Live view:  {scheme}://{'localhost' if settings.is_loopback_bind else settings.host}:{settings.port}/#token={token}")
    log("  (the token is in the URL fragment: it is never sent to the server nor logged; keep it secret)")
    if shared:
        log(f"  MCP shares this ONE port (single listener): {scheme}://127.0.0.1:{settings.port}/mcp")
    if password:
        log("  Password login enabled (from env MBA_PASSWORD).")
    if settings.cdp_url:
        log("  Profile: the attached Chromium's own profile" if settings.use_existing_context
            else "  Profile: isolated context on the attached Chromium (no saved logins)")
    elif settings.profile_dir:
        log(f"  Profile: {settings.profile_name} (persistent; cookies/logins kept in {settings.profile_dir})")
    else:
        log("  Profile: ephemeral (cookies/logins discarded on exit)")
    log(f"  Mode: {rt.mode.upper()}   Audit log: {settings.audit_log}")
    if rt.mode == "trusted":
        log(BANNER_TRUSTED.format(scope=rt.trusted_scope))
        rt.audit.write("mode_changed", mode="trusted", scope=rt.trusted_scope, by="cli")

    async def watcher():
        while True:
            await asyncio.sleep(2)
            try:
                if rt.registry.scan_plugins() or rt.state.reload():
                    bridge.sync()
                    rt.bus.publish({"t": "tools_changed"})
            except Exception as e:
                log("[watcher]", e)
    tasks.append(asyncio.ensure_future(watcher()))
    try:
        if settings.transport == "stdio":
            log("  MCP transport: stdio (waiting for client)\n")
            await bridge.mcp.run_stdio_async()
        else:
            from .mcp_http import run_http
            where = "same listener as the live view" if shared else "own port"
            if rt.addons.installed("external-access"):
                log(f"  MCP endpoint: http://127.0.0.1:{settings.mcp_port}/mcp  (TOKEN-FREE: external-access add-on is installed; {where})")
                log("  [!] Anyone who can reach this URL can drive the browser. SAFE mode still asks you before sensitive actions.\n")
            else:
                log(f"  MCP endpoint: http://127.0.0.1:{settings.mcp_port}/mcp  (Authorization: Bearer <token>; {where})\n")
            if rt.addons.installed("external-access") and rt.mode == "trusted":
                log("  [!!] Token-free access + FULL CONTROL: nobody is asked about anything. Strongly discouraged.")
            if settings.tunnel:
                tasks.append(asyncio.ensure_future(start_tunnel(rt)))
            if settings.tunnel_live:
                tasks.append(asyncio.ensure_future(start_tunnel(rt, "live")))
            if shared:
                await tasks[0]          # one listener already serves both the live view and /mcp
            else:
                await run_http(bridge, auth, settings, rt)
    finally:
        await rt.tunnel.stop_all()
        rt.audit.write("server_stopped")
        for t in tasks:
            t.cancel()
        web.should_exit = True
        await bm.stop()


def main(argv=None) -> int:
    ap = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0].startswith("-") and argv[0] not in ("-h", "--help", "--version"):
        argv = ["serve"] + argv
    args = ap.parse_args(argv)
    if args.cmd == "update":
        from .update import cmd_update
        return cmd_update(args)
    if args.cmd == "serve":
        try:
            asyncio.run(serve(args))
        except KeyboardInterrupt:
            pass
        except (ValueError, RuntimeError) as e:
            log(f"  [!] {e}")
            return 2
        return 0
    if args.cmd == "tunnel":
        from .tunnel import find_binary, tunnel_command
        s = settings_from(args)
        target = "live" if args.live else "mcp"
        if args.mcp_port:
            s.mcp_port = args.mcp_port
        if args.port:
            s.port = args.port
        if args.print_command:
            port = s.port if target == "live" else s.mcp_port
            print(" ".join(tunnel_command(find_binary(s.home, s.cloudflared_path) or "cloudflared", port)))
            return 0
        from .runtime import Runtime
        s.transport = "streamable-http"
        rt = Runtime(s)

        async def run_tunnel():
            port = s.port if target == "live" else s.mcp_port
            what = "live view" if target == "live" else "MCP"
            log(f"Tunnelling {what} port {port} (start the server separately)")
            await start_tunnel(rt, target)
            t = rt.tunnel.get(target)
            try:
                while t.proc and t.proc.returncode is None:
                    await asyncio.sleep(1)
            finally:
                await t.stop()
        try:
            asyncio.run(run_tunnel())
        except KeyboardInterrupt:
            pass
        return 0
    if args.cmd == "addon":
        from .addons import KNOWN
        from .runtime import Runtime
        rt = Runtime(settings_from(args))
        if args.action == "list":
            for a in rt.addons.public():
                print(f"{'installed' if a['installed'] else 'available':10} {a['name']:18} {a['title']}")
            return 0
        if args.name not in KNOWN:
            print(f"name required; one of: {', '.join(KNOWN)}")
            return 1
        if args.action == "install":
            rt.addons.install(args.name, who="cli")
            print(f"installed {args.name}\n  note: {KNOWN[args.name].warning}")
        else:
            try:
                rt.addons.uninstall(args.name, who="cli")
            except ValueError as e:
                print(e)
                return 1
            print(f"removed {args.name}")
        return 0
    if args.cmd in ("tools", "docs", "plugins", "audit"):
        from .runtime import Runtime
        s = settings_from(args)
        if args.cmd == "audit":
            from .audit import AuditLog, verify
            if args.action == "tail":
                import json
                for r in AuditLog(s.audit_log).tail(50):
                    print(json.dumps(r))
                return 0
            ok, msg = verify(s.audit_log)
            print(("OK: " if ok else "TAMPERED: ") + msg)
            return 0 if ok else 1
        rt = Runtime(s)
        if args.cmd == "tools":
            for sp in sorted(rt.registry.specs.values(), key=lambda x: (x.group, x.name)):
                print(f"{'on ' if rt.registry.is_enabled(sp) else 'off'} {sp.group:16} {sp.name:24} {sp.risk:8} {sp.scope}")
        elif args.cmd == "docs":
            from .docgen import write_docs
            write_docs(rt.registry, args.out)
            print("wrote", args.out)
        else:
            reg = rt.registry
            if args.action == "list":
                for f, h in reg.pending_plugins.items():
                    print(f"PENDING  {f}  sha256={h}")
                for f, h in reg.loaded_plugins.items():
                    print(f"APPROVED {f}  sha256={h}")
                for f, e in reg.plugin_errors.items():
                    print(f"ERROR    {f}  {e}")
            elif args.action == "approve":
                h = reg.pending_plugins.get(args.file or "")
                if not h:
                    print("no such pending plugin"); return 1
                if args.sha256 != h:
                    print(f"Review {s.plugins_dir}/{args.file} then re-run with --sha256 {h}"); return 2
                reg.approve_plugin(args.file); rt.audit.write("plugin_approved", file=args.file, sha256=h, via="cli")
                print("approved")
            else:
                reg.revoke_plugin(args.file or ""); rt.audit.write("plugin_revoked", file=args.file, via="cli"); print("revoked")
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
