"""Command line: serve | tools | plugins | audit | docs | token."""
from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys

from . import __version__
from .config import load_settings, new_token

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
    s.add_argument("--profile", help="named persistent sandbox profile (default: ephemeral)")
    s.add_argument("--cdp-url", help="connect to an existing Chromium over CDP (a new isolated context is created)")
    s.add_argument("--browser-path", help="path to a Chromium executable (e.g. Termux)")
    s.add_argument("--allow-localhost", action="store_true", help="allow the browser to open loopback dev servers")
    s.add_argument("--allow-domain", action="append", dest="allowed_domains", help="pre-approve a domain (repeatable)")
    s.add_argument("--enable-tools", help="comma list of optional tools/groups to enable, e.g. cookies,forms,downloads")
    s.add_argument("--plugins-dir")
    s.add_argument("--tls-cert"); s.add_argument("--tls-key")
    s.add_argument("--insecure-http-remote", action="store_true", help="DANGEROUS: plain HTTP on a non-loopback host")
    s.add_argument("--allowed-host", action="append", dest="allowed_hosts", help="extra Host header[:port] accepted (tunnels/proxies)")
    s.add_argument("--no-open-hint", action="store_true")
    t = sub.add_parser("tools", help="list tools"); add_common(t)
    pl = sub.add_parser("plugins", help="list / approve / revoke user plugins"); add_common(pl)
    pl.add_argument("action", choices=["list", "approve", "revoke"]); pl.add_argument("file", nargs="?")
    pl.add_argument("--sha256", help="hash you reviewed (approve fails if the file differs)")
    a = sub.add_parser("audit", help="verify the audit-log hash chain / tail it"); add_common(a)
    a.add_argument("action", choices=["verify", "tail"], nargs="?", default="verify")
    d = sub.add_parser("docs", help="write docs/TOOLS.md from the registry"); add_common(d)
    d.add_argument("--out", default="docs/TOOLS.md")
    return ap


def settings_from(args):
    cli = {k: getattr(args, k, None) for k in ("host", "port", "transport", "mcp_port", "profile", "cdp_url", "browser_path",
                                               "plugins_dir", "tls_cert", "tls_key", "home", "allowed_domains", "allowed_hosts")}
    if getattr(args, "trusted", False):
        cli["mode"] = "trusted"
    if getattr(args, "trusted_scope", None):
        cli["trusted_scope"] = args.trusted_scope.split(",")
    if getattr(args, "headed", False):
        cli["headless"] = False
    for flag in ("allow_localhost", "insecure_http_remote"):
        if getattr(args, flag, False):
            cli[flag] = True
    if getattr(args, "enable_tools", None):
        cli["enabled_tools"] = args.enable_tools.split(",")
    return load_settings(args.config, cli)


async def serve(args) -> None:
    import uvicorn
    from .browser import BrowserManager
    from .mcp_server import McpBridge
    from .runtime import Runtime
    from .web.server import Auth, create_app

    settings = settings_from(args)
    rt = Runtime(settings)
    token = settings.token or os.environ.get("MBA_TOKEN") or new_token()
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
    bridge = McpBridge(rt, settings.host if settings.is_loopback_bind else "127.0.0.1", settings.mcp_port)
    bridge.sync()
    auth = Auth(token, password)
    app = create_app(rt, auth, settings.port, tls)
    cfg = uvicorn.Config(app, host=settings.host, port=settings.port, log_level="warning", ssl_certfile=cert, ssl_keyfile=key,
                         ws_max_size=1 << 20, server_header=False)
    web = uvicorn.Server(cfg)
    web.install_signal_handlers = lambda: None
    tasks = [asyncio.ensure_future(web.serve())]
    scheme = "https" if tls else "http"
    log(f"\n  Live view:  {scheme}://{'localhost' if settings.is_loopback_bind else settings.host}:{settings.port}/#token={token}")
    log("  (the token is in the URL fragment: it is never sent to the server nor logged; keep it secret)")
    if password:
        log("  Password login enabled (from env MBA_PASSWORD).")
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
            log(f"  MCP endpoint: http://127.0.0.1:{settings.mcp_port}/mcp  (Authorization: Bearer <token>)\n")
            await run_http(bridge, auth, settings)
    finally:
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
    if args.cmd == "serve":
        try:
            asyncio.run(serve(args))
        except KeyboardInterrupt:
            pass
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
