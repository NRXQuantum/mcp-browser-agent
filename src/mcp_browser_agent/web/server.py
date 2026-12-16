"""Authenticated live-view & control API (Starlette). Deny-by-default.

Defences: random token -> HttpOnly SameSite=Strict session cookie, Host allow-list (DNS-rebinding),
Origin check on every state-changing request and WebSocket (CSRF / cross-site WS hijacking), per-IP rate
limiting + login lockout, strict CSP, no CORS, JSON-only control API.
"""
from __future__ import annotations

import asyncio
import collections
from contextlib import asynccontextmanager
import hmac
import io
import json
import secrets
import time
from pathlib import Path
from urllib.parse import unquote

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from .. import __version__, files
from ..addons import KNOWN
from ..runtime import Runtime

STATIC = Path(__file__).parent / "static"
COOKIE = "mba_session"
SESSION_TTL = 8 * 3600
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
       "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
SEC_HEADERS = {"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
               "Referrer-Policy": "no-referrer", "Cache-Control": "no-store", "Cross-Origin-Resource-Policy": "same-origin",
               "Cross-Origin-Opener-Policy": "same-origin", "Permissions-Policy": "camera=(), microphone=(), geolocation=()"}


class Auth:
    def __init__(self, token: str, password: str | None):
        self.token, self.password = token, password
        self.sessions: dict[str, float] = {}
        self.fails: dict[str, list[float]] = collections.defaultdict(list)

    def locked(self, ip: str) -> bool:
        now = time.time()
        self.fails[ip] = [t for t in self.fails[ip] if now - t < 300]
        return len(self.fails[ip]) >= 8

    def login(self, secret: str, ip: str) -> str | None:
        if self.locked(ip):
            return None
        ok = hmac.compare_digest(secret.encode(), self.token.encode())
        if self.password:
            ok = ok or hmac.compare_digest(secret.encode(), self.password.encode())
        if not ok:
            self.fails[ip].append(time.time())
            return None
        sid = secrets.token_urlsafe(32)
        self.sessions[sid] = time.time() + SESSION_TTL
        return sid

    def valid(self, sid: str | None) -> bool:
        exp = self.sessions.get(sid or "")
        if exp and exp > time.time():
            return True
        self.sessions.pop(sid or "", None)
        return False

    def check_bearer(self, header: str | None) -> bool:
        if not header or not header.lower().startswith("bearer "):
            return False
        return hmac.compare_digest(header[7:].strip().encode(), self.token.encode())


class RateLimiter:
    def __init__(self, per_min: int):
        self.per_min = per_min
        self.hits: dict[str, collections.deque] = collections.defaultdict(collections.deque)

    def allow(self, key: str) -> bool:
        now, q = time.time(), self.hits[key]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self.per_min:
            return False
        q.append(now)
        return True


def allowed_hosts(rt: Runtime, port: int) -> set[str]:
    s = rt.settings
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}", f"{s.host}:{port}"}
    hosts |= {h.lower() for h in s.allowed_hosts}
    return hosts


class Guard:
    """Pure-ASGI middleware: Host allow-list, Origin check, rate limit, security headers."""

    def __init__(self, app, rt: Runtime, auth: Auth, port: int, tls: bool, mcp_route: bool = False):
        self.app, self.rt, self.auth, self.tls = app, rt, auth, tls
        self.mcp_route = mcp_route
        self.hosts = allowed_hosts(rt, port)
        scheme = "https" if tls else "http"
        self.origins = {f"{scheme}://{h}" for h in self.hosts} | set(rt.settings.allowed_origins)
        self.limiter = RateLimiter(rt.settings.rate_limit_per_min)

    def allowed_origin(self, origin: str | None) -> bool:
        """Static origins plus the *current* origin of an opt-in live-view tunnel (changes at runtime)."""
        if not origin:
            return False
        return origin in self.origins or origin in self.rt.tunnel.live_origins()

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        path = scope.get("path") or ""
        if self.mcp_route and (path == "/mcp" or path.startswith("/mcp/")):
            # Shared-port mode: the MCP transport has its own BearerGuard (token/Origin/Host/rate limit).
            # The browser CSRF rule must not apply here: MCP clients are not browsers and send no Origin.
            return await self.app(scope, receive, send)
        hdr = {k.decode().lower(): v.decode("latin1") for k, v in scope["headers"]}
        ip = (scope.get("client") or ("?", 0))[0]
        reason = None
        host = hdr.get("host", "").lower()
        if host not in self.hosts and not self.rt.tunnel.host_allowed(host):
            reason = "bad host"
        elif scope["type"] == "websocket" and not self.allowed_origin(hdr.get("origin")):
            reason = "bad origin"
        elif scope["type"] == "http" and scope["method"] not in ("GET", "HEAD", "OPTIONS") and not self.allowed_origin(hdr.get("origin")):
            reason = "bad origin"
        elif scope["type"] == "http" and not self.limiter.allow(ip):
            reason = "rate limited"
        if reason:
            self.rt.audit.write("web_rejected", reason=reason, ip=ip, path=scope.get("path"))
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
                return
            body = json.dumps({"error": reason}).encode()
            code = 429 if reason == "rate limited" else 403
            await send({"type": "http.response.start", "status": code, "headers": [
                (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
            await send({"type": "http.response.body", "body": body})
            return

        async def send_h(msg):
            if msg["type"] == "http.response.start":
                h = list(msg.get("headers", []))
                h += [(k.lower().encode(), v.encode()) for k, v in SEC_HEADERS.items()]
                msg = {**msg, "headers": h}
            await send(msg)
        await self.app(scope, receive, send_h)


def create_app(rt: Runtime, auth: Auth, port: int, tls: bool, mcp_app=None, mcp_lifespan=None) -> Starlette:
    """Build the live-view app.

    With `mcp_app` (shared-port mode) `/mcp` is served by the same listener; `mcp_lifespan` is the MCP session-manager
    context manager that must run for the lifetime of the app. With separate ports both stay None and `mcp_http.run_http`
    keeps the current behaviour.
    """
    def authed(request) -> bool:
        return auth.valid(request.cookies.get(COOKIE))

    def deny() -> JSONResponse:
        return JSONResponse({"error": "unauthorized"}, status_code=401)

    async def static_file(request: Request):
        name = request.path_params.get("name", "index.html")
        p = (STATIC / name).resolve()
        if STATIC.resolve() not in p.parents or not p.is_file():
            return Response("not found", status_code=404)
        ct = {".html": "text/html; charset=utf-8", ".js": "text/javascript", ".css": "text/css"}.get(p.suffix, "application/octet-stream")
        return Response(p.read_bytes(), media_type=ct)

    async def healthz(request):
        return JSONResponse({"ok": True})

    async def login(request: Request):
        ip = request.client.host if request.client else "?"
        try:
            body = await request.json()
            secret = str(body.get("secret", ""))
        except Exception:
            return JSONResponse({"error": "bad request"}, status_code=400)
        if auth.locked(ip):
            rt.audit.write("login_locked", ip=ip)
            return JSONResponse({"error": "too many attempts; try later"}, status_code=429)
        sid = auth.login(secret, ip)
        if not sid:
            rt.audit.write("login_failed", ip=ip)
            await asyncio.sleep(0.5)
            return JSONResponse({"error": "invalid credentials"}, status_code=401)
        rt.audit.write("login_ok", ip=ip)
        r = JSONResponse({"ok": True})
        r.set_cookie(COOKIE, sid, httponly=True, samesite="strict", secure=tls, max_age=SESSION_TTL, path="/")
        return r

    async def logout(request: Request):
        auth.sessions.pop(request.cookies.get(COOKIE, ""), None)
        r = JSONResponse({"ok": True})
        r.delete_cookie(COOKIE, path="/")
        return r

    def full_state() -> dict:
        reg = rt.registry
        return {**rt.snapshot(), "url": rt.browser.current_url_hint() if rt.browser else None,
                "tabs": rt.browser.tab_info() if rt.browser else [],
                "approvals": [a.public() for a in rt.approvals.pending.values()],
                "tools": [{"name": s.name, "group": s.group, "risk": s.risk, "scope": s.scope, "core": s.core,
                           "enabled": reg.is_enabled(s), "security": s.security, "source": s.source}
                          for s in sorted(reg.specs.values(), key=lambda s: (s.group, s.name))],
                "groups": reg.groups(), "enabled_groups": rt.state.data["enabled_groups"],
                "pending_plugins": reg.pending_plugins, "loaded_plugins": reg.loaded_plugins,
                "plugin_errors": reg.plugin_errors,
                "domains": {"allow": sorted(set(rt.settings.allowed_domains) | set(rt.state.data["allow_domains"])),
                            "deny": sorted(set(rt.settings.blocked_domains) | set(rt.state.data["deny_domains"]))},
                "viewport": [rt.settings.viewport_width, rt.settings.viewport_height],
                "addon_info": rt.addons.public(), "tunnel": rt.tunnel.public(),
                "mcp_transport": rt.settings.transport, "stealth": rt.settings.stealth,
                "version": __version__}

    async def state(request: Request):
        return JSONResponse(full_state()) if authed(request) else deny()

    async def audit_tail(request: Request):
        return JSONResponse(rt.audit.tail(150)) if authed(request) else deny()

    async def body_json(request: Request) -> dict:
        if "application/json" not in request.headers.get("content-type", ""):
            raise ValueError("JSON required")
        d = await request.json()
        if not isinstance(d, dict):
            raise ValueError("object required")
        return d

    async def control(request: Request):
        if not authed(request):
            return deny()
        try:
            d = await body_json(request)
            a = d.get("action")
            if a == "pause":
                rt.set_paused(True)
            elif a == "resume":
                rt.set_paused(False)
                if rt.takeover:
                    rt.set_takeover(False)
            elif a == "stop":
                rt.kill()
            elif a == "rearm":
                rt.rearm()
                rt.set_paused(False)
            elif a == "takeover_on":
                rt.set_takeover(True)
            elif a == "takeover_off":
                rt.set_takeover(False)
            elif a == "verification_skip":
                rt.browser.verifier.user_skipped()
            elif a == "release_buttons":
                await rt.browser.release_all()
            elif a == "mode":
                mode = d.get("mode")
                if mode == "trusted":
                    if d.get("confirm") != "ENABLE FULL CONTROL":
                        raise ValueError('type "ENABLE FULL CONTROL" to confirm')
                    scope = d.get("scope") or ["*"]
                    if not isinstance(scope, list) or not all(isinstance(x, str) and 0 < len(x) < 200 for x in scope):
                        raise ValueError("scope must be a list of domain patterns")
                    rt.set_mode("trusted", scope, who="live_view")
                elif mode == "safe":
                    rt.set_mode("safe", who="live_view")
                else:
                    raise ValueError("bad mode")
            else:
                raise ValueError("unknown action")
            return JSONResponse({"ok": True, **rt.snapshot()})
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    async def approval(request: Request):
        if not authed(request):
            return deny()
        try:
            d = await body_json(request)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        ok = rt.approvals.resolve(str(d.get("id")), str(d.get("decision")))
        return JSONResponse({"ok": ok}, status_code=200 if ok else 404)

    async def tools(request: Request):
        if not authed(request):
            return deny()
        try:
            d = await body_json(request)
            name, act = str(d.get("name", "")), d.get("action")
            if act == "enable":
                rt.registry.enable(name)
            elif act == "disable":
                rt.registry.disable(name)
            else:
                raise ValueError("bad action")
            rt.audit.write("tool_enabled" if act == "enable" else "tool_disabled", name=name, via="live_view")
            rt.on_tools_changed()
            return JSONResponse({"ok": True})
        except (ValueError, KeyError) as e:
            return JSONResponse({"error": f"{e}"}, status_code=400)

    async def plugins(request: Request):
        if not authed(request):
            return deny()
        try:
            d = await body_json(request)
            f = str(d.get("file", ""))
            if d.get("action") == "approve":
                if d.get("sha256") != rt.registry.pending_plugins.get(f):
                    raise ValueError("hash mismatch: the file changed since you looked at it")
                rt.registry.approve_plugin(f)
                rt.audit.write("plugin_approved", file=f, sha256=d.get("sha256"), via="live_view")
            elif d.get("action") == "revoke":
                rt.registry.revoke_plugin(f)
                rt.audit.write("plugin_revoked", file=f, via="live_view")
            else:
                raise ValueError("bad action")
            rt.on_tools_changed()
            return JSONResponse({"ok": True})
        except (ValueError, KeyError) as e:
            return JSONResponse({"error": f"{e}"}, status_code=400)

    async def domains(request: Request):
        if not authed(request):
            return deny()
        try:
            d = await body_json(request)
            dom = str(d.get("domain", "")).lower().strip()
            if not dom or len(dom) > 200 or "/" in dom or (dom == "*" and d.get("action") == "allow"):
                raise ValueError("invalid domain pattern")
            act = d.get("action")
            key = {"allow": "allow_domains", "deny": "deny_domains", "remove_allow": "allow_domains", "remove_deny": "deny_domains"}.get(act)
            if not key:
                raise ValueError("bad action")
            (rt.state.add if act in ("allow", "deny") else rt.state.remove)(key, dom)
            rt.audit.write("domain_policy", action=act, domain=dom, via="live_view")
            return JSONResponse({"ok": True})
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    async def addons_api(request: Request):
        if not authed(request):
            return deny()
        try:
            d = await body_json(request)
            name, act = str(d.get("name", "")), d.get("action")
            info = KNOWN.get(name)
            if not info:
                raise ValueError("unknown add-on")
            if act == "install":
                if d.get("confirm") != info.phrase:
                    raise ValueError(f'type "{info.phrase}" to confirm')
                rt.addons.install(name, who="live_view")
            elif act == "uninstall":
                rt.addons.uninstall(name, who="live_view")
            else:
                raise ValueError("bad action")
            return JSONResponse({"ok": True, "addon_info": rt.addons.public()})
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    async def tunnel_api(request: Request):
        if not authed(request):
            return deny()
        try:
            d = await body_json(request)
            act = d.get("action")
            target = d.get("target", "mcp")
            if target not in ("mcp", "live"):
                raise ValueError("target must be mcp or live")
            if act == "start":
                if not rt.addons.installed("cloudflare-tunnel"):
                    raise ValueError("install the 'cloudflare-tunnel' add-on first")
                await rt.tunnel.start(who="live_view", target=target)
            elif act == "stop":
                await rt.tunnel.stop(who="live_view", target=target)
            else:
                raise ValueError("bad action")
            return JSONResponse({"ok": True, "tunnel": rt.tunnel.public()})
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    async def settings_api(request: Request):
        if not authed(request):
            return deny()
        try:
            d = await body_json(request)
            if "human_verification" in d:
                if not isinstance(d["human_verification"], bool):
                    raise ValueError("boolean required")
                rt.set_human_verification(d["human_verification"], who="live_view")
            else:
                raise ValueError("nothing to change")
            return JSONResponse({"ok": True, **rt.snapshot()})
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)

    # -- human file uploads ------------------------------------------------------------------
    def uploads_public() -> dict:
        s = rt.settings
        items, used = [], 0
        if s.uploads_dir.is_dir():
            for p in sorted(s.uploads_dir.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
                if not p.is_file() or p.name.startswith("."):
                    continue
                m = files.upload_meta(p)
                m["mtime"] = int(p.stat().st_mtime)
                used += m["size"]
                items.append(m)
        return {"uploads": items, "used": used,
                "max_mb": s.max_upload_mb, "quota_mb": s.uploads_quota_mb}

    def audit_upload(event: str, name: str, **kw) -> None:
        try:
            rt.audit.write(event, name=name, by="live_view", **kw)
        except Exception:
            pass
        rt.bus.publish({"t": "uploads", "action": event})

    async def uploads_api(request: Request):
        if not authed(request):
            return deny()
        if request.method == "GET":
            return JSONResponse(uploads_public())
        s = rt.settings
        limit = max(1, int(s.max_upload_mb)) * 1024 * 1024
        try:
            declared = int(request.headers.get("content-length") or 0)
        except ValueError:
            declared = 0
        if declared > limit:
            return JSONResponse({"error": f"file is larger than {s.max_upload_mb} MB"}, status_code=413)
        name = unquote(request.headers.get("x-file-name") or "")
        if not name:
            return JSONResponse({"error": "missing X-File-Name"}, status_code=400)
        body = bytearray()
        try:
            async for chunk in request.stream():
                body += chunk
                if len(body) > limit:
                    return JSONResponse({"error": f"file is larger than {s.max_upload_mb} MB"}, status_code=413)
        except Exception:
            return JSONResponse({"error": "upload interrupted"}, status_code=400)
        if not body:
            return JSONResponse({"error": "empty file"}, status_code=400)
        try:
            blob = bytes(body)
            kind, mime = files.sniff_upload(name, blob[:4096], data=blob)
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=415)
        if kind == "image":
            try:
                from PIL import Image
                with Image.open(io.BytesIO(body)) as im:   # header only; no pixels are decoded
                    if im.width * im.height > 50_000_000:
                        return JSONResponse({"error": "image is too large (more than 50 megapixels)"}, status_code=415)
            except ImportError:
                pass
            except Exception:
                return JSONResponse({"error": "corrupt or unsupported image header"}, status_code=415)
        quota = max(1, int(s.uploads_quota_mb)) * 1024 * 1024
        used = sum(p.stat().st_size for p in s.uploads_dir.iterdir() if p.is_file()) if s.uploads_dir.is_dir() else 0
        if used + len(body) > quota:
            return JSONResponse({"error": f"uploads quota is full ({s.uploads_quota_mb} MB); delete some files first"},
                                status_code=413)
        safe = files.safe_filename(name, "upload")
        dest = files.unique_path(s.uploads_dir, safe)
        try:
            files.write_private(dest, bytes(body))
        except FileExistsError:
            return JSONResponse({"error": "a file with that name already exists"}, status_code=409)
        rt.audit.write("upload_received", name=dest.name, size=len(body), kind=kind, by="live_view")
        rt.bus.publish({"t": "uploads", "action": "added", "name": dest.name})
        meta = files.upload_meta(dest)
        return JSONResponse({"ok": True, "upload": meta})

    async def upload_delete(request: Request):
        if not authed(request):
            return deny()
        try:
            d = await body_json(request)
            name = str(d.get("name", ""))
        except ValueError as e:
            return JSONResponse({"error": str(e)}, status_code=400)
        p = (rt.settings.uploads_dir / files.safe_filename(name, "")).resolve()
        if not files.inside(rt.settings.uploads_dir, p) or not p.is_file():
            return JSONResponse({"error": "no such upload"}, status_code=404)
        p.unlink()
        audit_upload("upload_deleted", p.name)
        return JSONResponse({"ok": True})

    async def upload_raw(request: Request):
        if not authed(request):
            return deny()
        name = request.path_params.get("name", "")
        p = (rt.settings.uploads_dir / files.safe_filename(name, "")).resolve()
        if not files.inside(rt.settings.uploads_dir, p) or not p.is_file():
            return Response("not found", status_code=404)
        meta = files.upload_meta(p)
        if meta["kind"] != "image":
            return Response("not found", status_code=404)
        return Response(p.read_bytes(), media_type=meta["mime"],
                        headers={"Content-Disposition": f'inline; filename="{p.name}"',
                                 "X-Content-Type-Options": "nosniff",
                                 "Cache-Control": "private, max-age=120"})

    async def ws(sock: WebSocket):
        sid = sock.cookies.get(COOKIE)
        if not auth.valid(sid):          # Host/Origin were already enforced by Guard
            await sock.close(code=1008)
            return
        await sock.accept()
        q: asyncio.Queue = asyncio.Queue(maxsize=400)
        rt.bus.subs.add(q)
        rt.audit.write("viewer_connected")
        await rt.browser.viewer_added()
        limiter = RateLimiter(6000)
        try:
            await sock.send_json({"t": "hello", "state": full_state(), "recent": list(rt.bus.recent)[-80:]})

            async def pump():
                while True:
                    ev = await q.get()
                    await sock.send_text(json.dumps(ev))

            async def recv():
                while True:
                    m = json.loads(await sock.receive_text())
                    if not auth.valid(sid):
                        await sock.close(code=1008)
                        return
                    if not isinstance(m, dict) or not limiter.allow("ws"):
                        continue
                    if m.get("t") == "human":                 # finger/button down or lifted
                        rt.human_touch(bool(m.get("active")))
                    elif m.get("t") in ("mouse", "key", "text", "focus_query"):
                        await rt.browser.user_input(m)
            tasks = [asyncio.ensure_future(pump()), asyncio.ensure_future(recv())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for t in pending:
                t.cancel()
            for t in done:
                if not t.cancelled():
                    t.exception()   # consume (client disconnects are normal)
        except (WebSocketDisconnect, json.JSONDecodeError, RuntimeError):
            pass
        finally:
            rt.bus.subs.discard(q)
            rt.human_reset()               # a dropped connection must not leave the agent paused
            await rt.browser.viewer_removed()

    routes = [
        Route("/", static_file), Route("/static/{name}", static_file), Route("/healthz", healthz),
        Route("/api/login", login, methods=["POST"]), Route("/api/logout", logout, methods=["POST"]),
        Route("/api/state", state), Route("/api/audit", audit_tail),
        Route("/api/control", control, methods=["POST"]), Route("/api/approval", approval, methods=["POST"]),
        Route("/api/tools", tools, methods=["POST"]), Route("/api/plugins", plugins, methods=["POST"]),
        Route("/api/domains", domains, methods=["POST"]), Route("/api/addons", addons_api, methods=["POST"]),
        Route("/api/tunnel", tunnel_api, methods=["POST"]), Route("/api/settings", settings_api, methods=["POST"]),
        Route("/api/uploads", uploads_api, methods=["GET", "POST"]),
        Route("/api/uploads/delete", upload_delete, methods=["POST"]),
        Route("/api/uploads/raw/{name}", upload_raw),
        WebSocketRoute("/ws", ws),
    ]
    if mcp_app is not None:
        routes.append(Route("/mcp", endpoint=mcp_app))

    @asynccontextmanager
    async def lifespan(app):
        if mcp_lifespan is None:
            yield
        else:
            async with mcp_lifespan():
                yield

    app = Starlette(routes=routes, lifespan=lifespan)
    return Guard(app, rt, auth, port, tls, mcp_route=mcp_app is not None)  # type: ignore[return-value]
