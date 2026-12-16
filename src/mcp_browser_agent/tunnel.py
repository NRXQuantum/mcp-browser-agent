"""Public tunnels for the MCP endpoint and (optionally) the live view.

Providers:
  * Cloudflare Quick Tunnel (`cloudflared`): default first choice. Exact argv:
        cloudflared tunnel --url http://127.0.0.1:<port> --http-host-header localhost:<port> --no-autoupdate
    `--http-host-header localhost:<port>` is required because both servers only answer for local Host names
    (DNS-rebinding defence); cloudflared otherwise forwards the public *.trycloudflare.com Host.
  * localhost.run (`ssh`): optional fallback/explicit provider. It forwards the public Host unchanged, and the
    server's Host guard accepts the active verified tunnel hostname dynamically.
        ssh -T ... -R 80:127.0.0.1:<port> nokey@localhost.run

Quick-tunnel provisioning on Cloudflare is best-effort: it can answer HTTP 429 (Tunnelstore rate limit),
cloudflared can exit before printing a URL, and a freshly assigned *.trycloudflare.com hostname can be NXDOMAIN
for a while (or fail to appear). A tunnel is only reported as `running` (and its URL exposed) after its hostname
resolves publicly and the public HTTPS edge answers for it. Failures are retried with a new URL within a bounded
budget. With the default `tunnel_provider: auto`, startup tries Cloudflare briefly and then falls back to
localhost.run if `ssh` is available. `--tunnel-provider cloudflared` or `--tunnel-provider localhost.run` forces one.

By default only the MCP endpoint is published. The authenticated live view is *not* exposed unless the human explicitly
starts its own tunnel (live view -> Add-ons -> "Publish live view" / `mcp-browser-agent tunnel --live`). That second
tunnel still requires the normal live-view sign-in, Host + Origin checks and rate limiting.

cloudflared (c) Cloudflare, Inc., Apache-2.0 - https://github.com/cloudflare/cloudflared - is downloaded unmodified from
the official GitHub releases when it is not already installed (nothing is vendored in this repository).
"""
from __future__ import annotations

import asyncio
import http.client
import ipaddress
import json
import os
import platform
import re
import shutil
import socket
import ssl
import stat
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from .config import mixed_shared_access_error

URL_RE = re.compile(r"https://[a-z0-9][a-z0-9-]*\.trycloudflare\.com")
LOCALHOST_RUN_URL_RE = re.compile(r"https://[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)*\.lhr\.life")
ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
RELEASE = "https://github.com/cloudflare/cloudflared/releases/latest/download/"
TARGETS = ("mcp", "live")
PROVIDER_CHOICES = ("auto", "cloudflared", "localhost.run")

# Quick-tunnel startup/verification policy (seconds). All are module constants so tests can tune them.
TUNNEL_URL_TIMEOUT = 20.0          # cloudflared/ssh must report a URL within this
TUNNEL_VERIFY_TIMEOUT = 130.0      # fresh trycloudflare.com names can take up to ~2 minutes to resolve
TUNNEL_VERIFY_INTERVAL = 2.0
TUNNEL_ATTEMPTS = 5
TUNNEL_RETRY_DELAYS = (2.0, 5.0, 10.0, 20.0)
TUNNEL_TOTAL_TIMEOUT = 240.0       # overall creation/verification budget across attempts
# In auto mode don't spend the whole budget waiting for a broken Cloudflare quick-tunnel hostname:
# try cloudflared briefly, then fall back to localhost.run.
AUTO_CLOUDFLARE_VERIFY_TIMEOUT = 20.0
AUTO_CLOUDFLARE_BUDGET = 45.0
AUTO_CLOUDFLARE_ATTEMPTS = 3
LOCALHOST_RUN_ATTEMPTS = 3
LOCALHOST_RUN_VERIFY_TIMEOUT = 25.0
DOH_URL = "https://1.1.1.1/dns-query"


def tunnel_command(binary: str, port: int) -> list[str]:
    """Exact argv for a quick tunnel to the MCP port (pure function: unit-tested for every port)."""
    port = int(port)
    return [binary, "tunnel", "--url", f"http://127.0.0.1:{port}", "--http-host-header", f"localhost:{port}", "--no-autoupdate"]


def ssh_tunnel_command(binary: str, port: int, known_hosts: str | None = None) -> list[str]:
    """Exact argv for a localhost.run reverse SSH tunnel to the MCP/live port."""
    port = int(port)
    cmd = [binary, "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new"]
    if known_hosts:
        cmd += ["-o", f"UserKnownHostsFile={known_hosts}"]
    cmd += ["-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3", "-o", "ConnectTimeout=10",
            "-o", "ExitOnForwardFailure=yes", "-R", f"80:127.0.0.1:{port}", "nokey@localhost.run"]
    return cmd


def on_termux() -> bool:
    return sys.platform == "android" or "com.termux" in os.environ.get("PREFIX", "")


def asset_name(system: str | None = None, machine: str | None = None) -> tuple[str, bool]:
    """(release asset, is_tgz) for this OS/CPU. Raises RuntimeError on unsupported platforms."""
    system = (system or platform.system()).lower()
    m = (machine or platform.machine()).lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "x64": "amd64", "aarch64": "arm64", "arm64": "arm64",
            "armv8l": "arm64", "armv7l": "arm", "armv6l": "arm", "arm": "arm", "i386": "386", "i686": "386", "x86": "386"}.get(m)
    if not arch:
        raise RuntimeError(f"unsupported CPU architecture {m!r}; install cloudflared manually")
    if system == "linux":
        return f"cloudflared-linux-{arch}", False
    if system == "darwin":
        if arch not in ("amd64", "arm64"):
            raise RuntimeError("unsupported macOS architecture")
        return f"cloudflared-darwin-{arch}.tgz", True
    if system == "windows":
        if arch not in ("amd64", "386"):
            raise RuntimeError("unsupported Windows architecture (use winget install Cloudflare.cloudflared)")
        return f"cloudflared-windows-{arch}.exe", False
    raise RuntimeError(f"unsupported OS {system!r}; install cloudflared manually")


def local_binary(home: str) -> Path:
    return Path(home) / "bin" / ("cloudflared.exe" if sys.platform == "win32" else "cloudflared")


def find_binary(home: str, custom: str | None = None) -> str | None:
    for c in (custom, os.environ.get("MBA_CLOUDFLARED"), shutil.which("cloudflared"), str(local_binary(home))):
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return str(c)
    return None


def find_ssh() -> str | None:
    for c in (os.environ.get("MBA_SSH"), shutil.which("ssh")):
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return str(c)
    return None


def resolve_providers(choice: str | None) -> list[str]:
    choice = (choice or "auto").strip().lower()
    if choice in ("auto", ""):
        return ["cloudflared", "localhost.run"]
    if choice == "cloudflared":
        return ["cloudflared"]
    if choice in ("localhost.run", "localhost-run", "localhostrun", "lhr"):
        return ["localhost.run"]
    raise ValueError(f"unknown tunnel_provider {choice!r}; use auto, cloudflared or localhost.run")


def _download(url: str, dest: Path) -> None:
    req = urllib.request.Request(url, headers={"User-Agent": "mcp-browser-agent"})
    with urllib.request.urlopen(req, timeout=120) as r, open(dest, "wb") as fh:          # noqa: S310 (fixed https URL)
        shutil.copyfileobj(r, fh)


def install_binary(home: str) -> str:
    """Blocking: obtain cloudflared for this platform. Returns the path. Raises RuntimeError with a human message."""
    if on_termux() and shutil.which("pkg"):
        os.system("pkg install -y cloudflared")                       # noqa: S605 (fixed string; the Termux-documented way)
        found = shutil.which("cloudflared")
        if found:
            return found
    name, tgz = asset_name()
    dest = local_binary(home)
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory() as td:
            tmp = Path(td) / name
            _download(RELEASE + name, tmp)
            if tmp.stat().st_size < 1_000_000:
                raise RuntimeError("download looks truncated")
            if tgz:
                with tarfile.open(tmp) as tf:
                    member = next((m for m in tf.getmembers() if m.isfile() and Path(m.name).name == "cloudflared"), None)
                    if member is None:
                        raise RuntimeError("cloudflared not found in the archive")
                    src = tf.extractfile(member)
                    with open(dest, "wb") as out:
                        shutil.copyfileobj(src, out)
            else:
                shutil.copy(tmp, dest)
        dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IRUSR)
    except Exception as e:
        raise RuntimeError(f"could not download cloudflared ({e}). Install it manually: "
                           "https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/") from e
    return str(dest)


def _doh_lookup(host: str) -> list[str]:
    """Resolve A records for a public tunnel host via DoH (avoids local negative DNS caches)."""
    try:
        url = f"{DOH_URL}?name={quote(host)}&type=A"
        req = urllib.request.Request(url, headers={"accept": "application/dns-json", "user-agent": "mcp-browser-agent"})
        with urllib.request.urlopen(req, timeout=6) as r:          # noqa: S310 (fixed https URL, literal IP)
            data = json.load(r)
        if data.get("Status") != 0:
            return []
        ips: list[str] = []
        for ans in data.get("Answer") or []:
            if ans.get("type") != 1:
                continue
            try:
                ip = str(ipaddress.ip_address(str(ans.get("data", ""))))
            except ValueError:
                continue
            if ip not in ips:
                ips.append(ip)
        return ips
    except Exception:
        return []


def _probe_http(host: str, ips: list[str], timeout: float = 6.0) -> int | None:
    """HTTPS GET / against a resolved edge IP with the tunnel hostname as SNI/Host.

    Returns the HTTP status, or None if no connection/TLS/response succeeded. Connecting to the resolved IP directly
    avoids local resolver negative caching while still verifying the public hostname's certificate and route.
    """
    ctx = ssl.create_default_context()
    for ip in ips[:4]:
        raw = None
        conn = None
        try:
            raw = socket.create_connection((ip, 443), timeout=timeout)
            tls = ctx.wrap_socket(raw, server_hostname=host)
            raw = None  # now owned by tls/conn
            conn = http.client.HTTPConnection(host, 443, timeout=timeout)
            conn.sock = tls
            conn.request("GET", "/", headers={"Host": host, "User-Agent": "mcp-browser-agent", "Connection": "close"})
            resp = conn.getresponse()
            status = resp.status
            try:
                resp.read(1)
            except Exception:
                pass
            resp.close()
            return status
        except Exception:
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
            elif raw is not None:
                try:
                    raw.close()
                except Exception:
                    pass
    return None


async def wait_for_public_endpoint(host: str, *, timeout: float | None = None, interval: float | None = None,
                                   is_alive: Any = None) -> tuple[bool, str]:
    """Wait until `host` resolves via DoH and the public HTTPS edge answers for it.

    Returns (ready, detail). HTTP 530 means Cloudflare has no working tunnel route for the host yet; any other HTTP
    response (including 401/404/502 from the local origin) proves the public edge reached the tunnel.
    `is_alive`, when given, is polled so a dead tunnel process ends verification early.
    """
    timeout = TUNNEL_VERIFY_TIMEOUT if timeout is None else timeout
    interval = TUNNEL_VERIFY_INTERVAL if interval is None else interval
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, timeout)
    last_error = f"DNS for {host} did not resolve yet"
    while True:
        if is_alive is not None and not is_alive():
            return False, "tunnel process exited while waiting for the tunnel to become reachable"
        ips = await asyncio.to_thread(_doh_lookup, host)
        if ips:
            status = await asyncio.to_thread(_probe_http, host, ips)
            if status is None:
                last_error = f"HTTPS request to {host} failed (DNS: {', '.join(ips)})"
            elif status == 530:
                last_error = f"Cloudflare returned HTTP 530 for {host} (tunnel route not ready)"
            else:
                return True, f"HTTP {status}"
        remaining = deadline - loop.time()
        if remaining <= 0:
            return False, last_error
        await asyncio.sleep(min(interval, remaining))


class _Tunnel:
    """One public tunnel. `port` is read from settings on every access (never cached)."""

    def __init__(self, rt: Any, target: str):
        self.rt, self.target = rt, target
        self.proc: asyncio.subprocess.Process | None = None
        self.url: str | None = None
        self.status = "stopped"          # stopped | installing | starting | running | error
        self.error: str | None = None
        self.provider: str | None = None
        self.command: list[str] = []
        self._task: asyncio.Task | None = None
        self._cloudflared: str | None = None
        self.log: list[str] = []

    @property
    def port(self) -> int:
        return int(self.rt.settings.mcp_port if self.target == "mcp" else self.rt.settings.port)

    def public(self) -> dict[str, Any]:
        base = self.url
        s = self.rt.settings
        shared = s.transport == "streamable-http" and int(s.port) == int(s.mcp_port)
        cmd = " ".join(self.command) if self.command else " ".join(tunnel_command("cloudflared", self.port))
        binary = (find_ssh() if self.provider == "localhost.run"
                  else find_binary(s.home, s.cloudflared_path))
        return {"target": self.target, "status": self.status, "url": base, "provider": self.provider,
                "mcp_url": (base + "/mcp") if base and (self.target == "mcp" or shared) else None,
                "live_url": base if self.target == "live" else None, "error": self.error, "port": self.port,
                "command": cmd, "binary": binary, "transport": s.transport}

    def _publish(self) -> None:
        self.rt.bus.publish({"t": "tunnel", **self.rt.tunnel.public()})

    def _last_log_line(self) -> str:
        for line in reversed(self.log):
            if any(k in line for k in ("ERR", "failed", "429", "rror", "Permission denied", "timed out")):
                return line
        return self.log[-1] if self.log else ""

    async def _terminate(self, proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), 4)
        except (ProcessLookupError, asyncio.TimeoutError, Exception):
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await asyncio.wait_for(proc.wait(), 2)
            except Exception:
                pass

    async def _pump(self, proc: asyncio.subprocess.Process, state: dict[str, Any]) -> None:
        assert proc.stdout
        try:
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                line = ANSI_RE.sub("", raw.decode("utf-8", "replace")).rstrip()
                self.log = (self.log + [line])[-100:]
                m = state["url_re"].search(line)
                if m and not state.get("url"):
                    state["url"] = m.group(0)
                    state["event"].set()
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        finally:
            state["event"].set()

    async def _wait_for_url(self, proc: asyncio.subprocess.Process, state: dict[str, Any],
                            timeout: float) -> tuple[str | None, str | None]:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.0, timeout)
        while True:
            if state.get("url"):
                return state["url"], None
            if proc.returncode is not None:
                return None, f"process exited with {proc.returncode}: {self._last_log_line()}"
            remaining = deadline - loop.time()
            if remaining <= 0:
                tail = f": {self._last_log_line()}" if self.log else ""
                return None, f"no public URL reported within {timeout:.0f}s{tail}"
            try:
                await asyncio.wait_for(state["event"].wait(), timeout=min(remaining, 0.5))
            except asyncio.TimeoutError:
                pass
            if state["event"].is_set() and not state.get("url"):
                await asyncio.sleep(min(0.1, max(0.0, remaining)))

    async def _retry_pause(self, attempt: int, provider_deadline: float, delays: tuple[float, ...]) -> None:
        delay = delays[min(attempt - 1, len(delays) - 1)]
        remaining = provider_deadline - asyncio.get_running_loop().time()
        if remaining > 0:
            await asyncio.sleep(min(delay, remaining))

    def _provider_cmd(self, provider: str) -> list[str]:
        if provider == "cloudflared":
            assert self._cloudflared
            return tunnel_command(self._cloudflared, self.port)
        ssh = find_ssh()
        if not ssh:
            raise RuntimeError("ssh not found for localhost.run tunnel (Termux: pkg install openssh)")
        known = os.path.join(str(self.rt.settings.home), "known_hosts")
        try:
            os.makedirs(str(self.rt.settings.home), exist_ok=True)
        except OSError:
            pass
        return ssh_tunnel_command(ssh, self.port, known)

    async def _run(self) -> None:
        loop = asyncio.get_running_loop()
        overall_deadline = loop.time() + TUNNEL_TOTAL_TIMEOUT
        try:
            providers = resolve_providers(getattr(self.rt.settings, "tunnel_provider", "auto"))
        except ValueError as e:
            self.status, self.error = "error", str(e)
            self._publish()
            return
        auto = getattr(self.rt.settings, "tunnel_provider", "auto") in (None, "", "auto")
        provider_errors: list[str] = []
        try:
            for provider in providers:
                if overall_deadline - loop.time() <= 0:
                    provider_errors.append(f"{provider}: retry budget exhausted")
                    break
                if provider == "cloudflared":
                    attempts = AUTO_CLOUDFLARE_ATTEMPTS if auto else TUNNEL_ATTEMPTS
                    url_timeout = TUNNEL_URL_TIMEOUT if not auto else min(TUNNEL_URL_TIMEOUT, 15.0)
                    verify_timeout = AUTO_CLOUDFLARE_VERIFY_TIMEOUT if auto else TUNNEL_VERIFY_TIMEOUT
                    budget = AUTO_CLOUDFLARE_BUDGET if auto else TUNNEL_TOTAL_TIMEOUT
                    delays = TUNNEL_RETRY_DELAYS if not auto else (1.0, 3.0, 5.0)
                    url_re = URL_RE
                else:
                    attempts = LOCALHOST_RUN_ATTEMPTS
                    url_timeout = TUNNEL_URL_TIMEOUT
                    verify_timeout = LOCALHOST_RUN_VERIFY_TIMEOUT
                    budget = TUNNEL_TOTAL_TIMEOUT
                    delays = (2.0, 5.0)
                    url_re = LOCALHOST_RUN_URL_RE
                if provider == "localhost.run" and not find_ssh():
                    provider_errors.append("localhost.run: ssh not found (Termux: pkg install openssh)")
                    continue
                try:
                    cmd = self._provider_cmd(provider)
                except RuntimeError as e:
                    provider_errors.append(f"{provider}: {e}")
                    continue
                provider_deadline = min(overall_deadline, loop.time() + budget)
                last_error = f"{provider} did not start"
                attempts_used = 0
                switch_provider = False
                while attempts_used < attempts:
                    remaining = provider_deadline - loop.time()
                    if remaining <= 0:
                        last_error = f"{last_error} (retry budget exhausted)"
                        break
                    attempts_used += 1
                    self.provider = provider
                    self.command = cmd
                    try:
                        proc = await asyncio.create_subprocess_exec(
                            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                            stdin=asyncio.subprocess.DEVNULL)
                    except OSError as e:
                        last_error = f"could not start {provider}: {e}"
                    else:
                        self.proc = proc
                        state: dict[str, Any] = {"url": None, "event": asyncio.Event(), "url_re": url_re}
                        pump = asyncio.ensure_future(self._pump(proc, state))
                        try:
                            candidate, why = await self._wait_for_url(
                                proc, state, min(url_timeout, max(0.1, provider_deadline - loop.time())))
                            if not candidate:
                                last_error = why or f"{provider} did not report a URL"
                            else:
                                host = urlsplit(candidate).hostname or ""
                                ok, detail = await wait_for_public_endpoint(
                                    host,
                                    timeout=min(verify_timeout, max(0.1, provider_deadline - loop.time())),
                                    is_alive=lambda p=proc: p.returncode is None)
                                if ok and proc.returncode is None:
                                    self.provider = provider
                                    self.command = cmd
                                    self.url = candidate
                                    self.status = "running"
                                    self.error = None
                                    self.rt.audit.write("tunnel_url", target=self.target, host=host, port=self.port,
                                                        provider=provider)
                                    self._publish()
                                    rc = await proc.wait()
                                    # Reached only when the tunnel process exits on its own (stop() cancels us).
                                    self.url = None
                                    self.proc = None
                                    self.status = "error"
                                    self.error = (f"{provider} exited after the tunnel was ready (exit {rc}): "
                                                  f"{self._last_log_line()}")
                                    self._publish()
                                    return
                                if not ok:
                                    last_error = f"{candidate} did not become reachable: {detail}"
                                    # In auto mode a Cloudflare hostname that never resolves should not burn the
                                    # whole budget: fall back to localhost.run right away.
                                    if auto and provider == "cloudflared" and len(providers) > 1:
                                        switch_provider = True
                                else:
                                    last_error = (f"process exited before {candidate} became reachable: "
                                                  f"{self._last_log_line()}")
                        finally:
                            if proc.returncode is None:
                                await self._terminate(proc)
                            if not pump.done():
                                try:
                                    await asyncio.wait_for(asyncio.shield(pump), 1)
                                except Exception:
                                    pump.cancel()
                                    try:
                                        await pump
                                    except Exception:
                                        pass
                            if self.proc is proc:
                                self.proc = None
                    if switch_provider:
                        break
                    if attempts_used < attempts and provider_deadline - loop.time() > 0:
                        await self._retry_pause(attempts_used, provider_deadline, delays)
                prefix = f"{provider}: " if len(providers) > 1 else ""
                tried = f" after {attempts_used} attempt(s)" if attempts_used > 1 else ""
                provider_errors.append(f"{prefix}{last_error}{tried}")
                if overall_deadline - loop.time() <= 0:
                    break
            if self.status != "stopped":
                self.url = None
                self.proc = None
                self.status = "error"
                self.error = "could not start tunnel: " + "; ".join(provider_errors)
                self._publish()
        except asyncio.CancelledError:
            raise
        finally:
            proc, self.proc = self.proc, None
            if proc and proc.returncode is None:
                await self._terminate(proc)

    async def start(self, who: str = "cli") -> dict[str, Any]:
        if (self._task and not self._task.done()) or (self.proc and self.proc.returncode is None):
            return self.public()
        if self.target == "mcp" and self.rt.settings.transport != "streamable-http":
            raise ValueError("the MCP tunnel publishes the MCP HTTP endpoint: start the server with --transport streamable-http")
        s = self.rt.settings
        if self.target == "live":
            err = mixed_shared_access_error(s, self.rt.addons.installed("external-access"), True)
            if err:
                raise ValueError(err)
        if self.target == "live" and s.tls_enabled:
            raise ValueError("the live-view tunnel connects to http://127.0.0.1; this server uses TLS on the live view. "
                             "Use an SSH tunnel, or keep the live view on loopback with plain HTTP")
        try:
            providers = resolve_providers(getattr(s, "tunnel_provider", "auto"))
        except ValueError as e:
            self.status, self.error = "error", str(e)
            self._publish()
            raise ValueError(str(e)) from None
        self.error, self.url, self.log = None, None, []
        self.provider = None
        self._cloudflared = None
        if "cloudflared" in providers:
            binary = find_binary(s.home, s.cloudflared_path)
            if not binary:
                self.status = "installing"
                self._publish()
                try:
                    async with self.rt.tunnel.install_lock:          # two tunnels = install once, never two downloads
                        binary = find_binary(s.home, s.cloudflared_path)
                        if not binary:
                            binary = await asyncio.to_thread(install_binary, s.home)
                except RuntimeError as e:
                    self.status, self.error = "error", str(e)
                    self._publish()
                    raise ValueError(str(e)) from None
            self._cloudflared = binary
        if providers == ["localhost.run"] and not find_ssh():
            self.status = "error"
            self.error = "ssh not found for localhost.run tunnel (Termux: pkg install openssh)"
            self._publish()
            raise ValueError(self.error)
        if self._cloudflared:
            self.command = tunnel_command(self._cloudflared, self.port)
        self.status = "starting"
        self._publish()
        self.rt.audit.write("tunnel_start", target=self.target, port=self.port, who=who)
        self._task = asyncio.ensure_future(self._run())
        return self.public()

    async def stop(self, who: str = "cli") -> None:
        task, self._task = self._task, None
        self.status = "stopped"
        self.url = None
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass
            self.rt.audit.write("tunnel_stop", target=self.target, by=who)
        proc, self.proc = self.proc, None
        if proc and proc.returncode is None:
            await self._terminate(proc)
        self._publish()


class TunnelManager:
    """Runs/stops the public tunnels and publishes their state to the live view.

    `mcp` is the default target. `live` is always explicit (opt-in) because it makes the control channel reachable
    from the internet; it keeps token authentication, Host/Origin checks and rate limiting.
    """

    def __init__(self, rt: Any):
        self.rt = rt
        self._tunnels: dict[str, _Tunnel] = {name: _Tunnel(rt, name) for name in TARGETS}
        self.install_lock = asyncio.Lock()

    # -- backward-compatible MCP attributes (existing tests / callers) --------------------------
    @property
    def proc(self):
        return self._tunnels["mcp"].proc

    @property
    def url(self) -> str | None:
        return self._tunnels["mcp"].url

    @property
    def status(self) -> str:
        return self._tunnels["mcp"].status

    @property
    def error(self) -> str | None:
        return self._tunnels["mcp"].error

    @property
    def command(self) -> list[str]:
        return self._tunnels["mcp"].command

    @property
    def log(self) -> list[str]:
        return self._tunnels["mcp"].log

    @property
    def port(self) -> int:
        return self._tunnels["mcp"].port

    def public(self) -> dict[str, Any]:
        mcp = self._tunnels["mcp"].public()
        live = self._tunnels["live"].public()
        return {**mcp, "mcp_url": mcp.get("mcp_url") or live.get("mcp_url"), "live_url": live.get("live_url"),
                "targets": {"mcp": mcp, "live": live}}

    def get(self, target: str = "mcp") -> _Tunnel:
        if target not in self._tunnels:
            raise ValueError(f"unknown tunnel target {target!r}; use mcp or live")
        return self._tunnels[target]

    def live_origins(self) -> set[str]:
        """Exact browser Origin(s) of the live-view tunnel, accepted by the live-view CSRF guard (empty when stopped).

        On a shared port the MCP tunnel also serves the live view, so its origin is accepted as well.
        """
        s = self.rt.settings
        shared = s.transport == "streamable-http" and int(s.port) == int(s.mcp_port)
        urls = [self._tunnels["live"].url, self._tunnels["mcp"].url if shared else None]
        origins: set[str] = set()
        for url in urls:
            if not url:
                continue
            host = urlsplit(url).hostname
            if host:
                origins |= {f"https://{host}", f"http://{host}"}
        return origins

    def _active_host(self, tunnel: _Tunnel) -> str | None:
        if not tunnel.url or tunnel.status != "running":
            return None
        host = urlsplit(tunnel.url).hostname
        return host.lower() if host else None

    def mcp_hosts(self) -> set[str]:
        """Public hostnames whose active tunnel currently routes to the MCP endpoint."""
        s = self.rt.settings
        shared = s.transport == "streamable-http" and int(s.port) == int(s.mcp_port)
        hosts: set[str] = set()
        for name, serves in (("mcp", True), ("live", shared)):
            if serves:
                host = self._active_host(self._tunnels[name])
                if host:
                    hosts.add(host)
        return hosts

    def host_allowed(self, host_header: str) -> bool:
        """Accept the Host header of an active public tunnel (for providers like SSH that preserve it)."""
        host = (host_header or "").strip().lower()
        if host.endswith(":443"):
            host = host[:-4]
        return host in self.mcp_hosts() or host in {
            h for t in self._tunnels.values() if (h := self._active_host(t))}

    def _publish(self) -> None:
        self.rt.bus.publish({"t": "tunnel", **self.public()})

    async def start(self, who: str = "cli", target: str = "mcp") -> dict[str, Any]:
        if target not in self._tunnels:
            raise ValueError(f"unknown tunnel target {target!r}; use mcp or live")
        return await self._tunnels[target].start(who=who)

    async def stop(self, who: str = "cli", target: str = "mcp") -> None:
        if target not in self._tunnels:
            raise ValueError(f"unknown tunnel target {target!r}; use mcp or live")
        await self._tunnels[target].stop(who=who)

    async def stop_all(self, who: str = "cli") -> None:
        await asyncio.gather(*(t.stop(who=who) for t in self._tunnels.values()), return_exceptions=True)
