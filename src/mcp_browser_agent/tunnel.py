"""Cloudflare quick tunnels for the MCP endpoint and (optionally) the live view.

The command is always derived from the CURRENT port, so changing the port (config / env / --mcp-port / --port) changes
the tunnel automatically:

    cloudflared tunnel --url http://127.0.0.1:<port> --http-host-header localhost:<port>

`--http-host-header localhost:<port>` is required: both servers only answer for Host `localhost:<port>` /
`127.0.0.1:<port>` (DNS-rebinding protection) and cloudflared would otherwise forward the public *.trycloudflare.com host.

By default only the MCP endpoint is published. The authenticated live view is *not* exposed unless the human explicitly
starts its own tunnel (live view -> Add-ons -> "Publish live view" / `mcp-browser-agent tunnel --live`). That second
tunnel still requires the normal live-view sign-in, Host + Origin checks and rate limiting.

cloudflared (c) Cloudflare, Inc., Apache-2.0 - https://github.com/cloudflare/cloudflared - is downloaded unmodified from
the official GitHub releases when it is not already installed (nothing is vendored in this repository).
"""
from __future__ import annotations

import asyncio
import os
import platform
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .config import mixed_shared_access_error

URL_RE = re.compile(r"https://[a-z0-9][a-z0-9-]*\.trycloudflare\.com")
RELEASE = "https://github.com/cloudflare/cloudflared/releases/latest/download/"
TARGETS = ("mcp", "live")


def tunnel_command(binary: str, port: int) -> list[str]:
    """Exact argv for a quick tunnel to the MCP port (pure function: unit-tested for every port)."""
    port = int(port)
    return [binary, "tunnel", "--url", f"http://127.0.0.1:{port}", "--http-host-header", f"localhost:{port}", "--no-autoupdate"]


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
                shutil.copyfile(tmp, dest)
        dest.chmod(dest.stat().st_mode | stat.S_IXUSR | stat.S_IRUSR)
    except Exception as e:
        raise RuntimeError(f"could not download cloudflared ({e}). Install it manually: "
                           "https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/") from e
    return str(dest)


class _Tunnel:
    """One cloudflared quick tunnel. `port` is read from settings on every access (never cached)."""

    def __init__(self, rt: Any, target: str):
        self.rt, self.target = rt, target
        self.proc: asyncio.subprocess.Process | None = None
        self.url: str | None = None
        self.status = "stopped"          # stopped | installing | starting | running | error
        self.error: str | None = None
        self.command: list[str] = []
        self._reader: asyncio.Task | None = None
        self.log: list[str] = []

    @property
    def port(self) -> int:
        return int(self.rt.settings.mcp_port if self.target == "mcp" else self.rt.settings.port)

    def public(self) -> dict[str, Any]:
        base = self.url
        s = self.rt.settings
        shared = s.transport == "streamable-http" and int(s.port) == int(s.mcp_port)
        return {"target": self.target, "status": self.status, "url": base,
                "mcp_url": (base + "/mcp") if base and (self.target == "mcp" or shared) else None,
                "live_url": base if self.target == "live" else None, "error": self.error, "port": self.port,
                "command": " ".join(tunnel_command("cloudflared", self.port)),
                "binary": find_binary(self.rt.settings.home, self.rt.settings.cloudflared_path),
                "transport": self.rt.settings.transport}

    def _publish(self) -> None:
        self.rt.bus.publish({"t": "tunnel", **self.rt.tunnel.public()})

    async def start(self, who: str = "cli") -> dict[str, Any]:
        if self.proc and self.proc.returncode is None:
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
        self.error, self.url, self.log = None, None, []
        binary = find_binary(self.rt.settings.home, self.rt.settings.cloudflared_path)
        if not binary:
            self.status = "installing"
            self._publish()
            try:
                async with self.rt.tunnel.install_lock:          # two tunnels = install once, never two downloads
                    binary = find_binary(self.rt.settings.home, self.rt.settings.cloudflared_path)
                    if not binary:
                        binary = await asyncio.to_thread(install_binary, self.rt.settings.home)
            except RuntimeError as e:
                self.status, self.error = "error", str(e)
                self._publish()
                raise ValueError(str(e)) from None
        self.command = tunnel_command(binary, self.port)
        self.status = "starting"
        self._publish()
        self.rt.audit.write("tunnel_start", target=self.target, port=self.port, by=who)
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *self.command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
                stdin=asyncio.subprocess.DEVNULL)
        except OSError as e:
            self.status, self.error = "error", f"could not start cloudflared: {e}"
            self._publish()
            raise ValueError(self.error) from None
        self._reader = asyncio.ensure_future(self._read(self.proc))
        return self.public()

    async def _read(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout
        try:
            while True:
                raw = await proc.stdout.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", "replace").rstrip()
                self.log = (self.log + [line])[-60:]
                m = URL_RE.search(line)
                if m and not self.url:
                    self.url = m.group(0)
                    self.status = "running"
                    self.rt.audit.write("tunnel_url", target=self.target, host=self.url.split("//", 1)[1], port=self.port)
                    self._publish()
        finally:
            rc = await proc.wait()
            if self.proc is proc:
                if self.status != "stopped":
                    died = rc not in (0, None) and not self.url
                    self.status = "error" if died else "stopped"
                    self.error = (self.log[-1] if self.log else f"cloudflared exited with {rc}") if died else None
                self.url = None
                self._publish()

    async def stop(self, who: str = "cli") -> None:
        proc, self.proc = self.proc, None
        self.status = "stopped"
        if proc and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), 5)
            except Exception:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
            self.rt.audit.write("tunnel_stop", target=self.target, by=who)
        self.url = None
        self._publish()


class TunnelManager:
    """Runs/stops the cloudflared quick tunnels and publishes their state to the live view.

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
