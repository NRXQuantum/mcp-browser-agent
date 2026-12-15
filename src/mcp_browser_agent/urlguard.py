"""URL / SSRF guard and domain policy. Deny-by-default; every decision is explainable."""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import time
from urllib.parse import urlsplit

TOP_SCHEMES = {"http", "https"}
SUB_SCHEMES = {"http", "https", "data", "blob", "ws", "wss"}
BLOCKED_SUFFIXES = (".local", ".internal", ".localdomain", ".lan", ".home", ".corp", ".intranet")
METADATA_HOSTS = {"metadata.google.internal", "metadata", "instance-data"}

SENSITIVE_HOSTS = [re.compile(p, re.I) for p in (
    r"(^|\.)paypal\.", r"(^|\.)stripe\.com$", r"(^|\.)venmo\.com$", r"(^|\.)wise\.com$", r"(^|\.)coinbase\.com$",
    r"(^|\.)binance\.com$", r"bank", r"(^|\.)chase\.com$", r"(^|\.)wellsfargo\.com$", r"(^|\.)americanexpress\.com$",
    r"(^|\.)mail\.google\.com$", r"(^|\.)accounts\.google\.com$", r"(^|\.)outlook\.(live|office|office365)\.com$",
    r"(^|\.)login\.microsoftonline\.com$", r"(^|\.)mail\.yahoo\.com$", r"(^|\.)proton\.me$", r"(^|\.)icloud\.com$",
    r"(^|\.)facebook\.com$", r"(^|\.)instagram\.com$", r"(^|\.)x\.com$", r"(^|\.)twitter\.com$",
    r"(^|\.)linkedin\.com$", r"(^|\.)tiktok\.com$", r"(^|\.)reddit\.com$", r"(^|\.)github\.com$",
    r"(^|\.)amazon\.[a-z.]+$", r"(^|\.)checkout\.", r"(^|\.)pay\.",
)]


class Blocked(Exception):
    """Raised when a URL or action violates a hard (non-overridable) guard."""


def normalize_host(host: str) -> str:
    host = (host or "").strip().lower().rstrip(".")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    try:
        return host.encode("idna").decode("ascii")
    except UnicodeError:
        raise Blocked(f"invalid host name {host!r}")


def _legacy_ip(host: str):
    """Catch decimal/hex/octal/short IPv4 spellings that browsers accept (http://2130706433/)."""
    if re.fullmatch(r"[0-9a-fx.]+", host) and (host.replace(".", "").isdigit() or "0x" in host or host.count(".") < 3):
        try:
            return ipaddress.IPv4Address(socket.inet_aton(host))
        except OSError:
            return None
    return None


def _check_ip(ip, allow_localhost: bool) -> None:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.is_loopback and allow_localhost:
        return
    if not ip.is_global:
        raise Blocked(f"address {ip} is private/loopback/link-local/reserved (SSRF protection)")
    if str(ip) in ("169.254.169.254", "100.100.100.200", "fd00:ec2::254"):
        raise Blocked("cloud metadata address blocked")


class UrlGuard:
    def __init__(self, allow_localhost: bool = False, self_ports: set[int] | None = None,
                 resolve_dns: bool = True):
        self.allow_localhost = allow_localhost
        self.self_ports = set(self_ports or ())
        # Tor mode: hostnames are resolved by the SOCKS proxy, never by the local resolver
        # (a local lookup for every visited host is a DNS leak). Literal IPs and internal
        # host names are still rejected; loopback bypass is disabled on the browser side.
        self.resolve_dns = resolve_dns
        self._dns: dict[str, tuple[float, list[str]]] = {}

    async def _resolve(self, host: str) -> list[str]:
        hit = self._dns.get(host)
        if hit and time.time() - hit[0] < 30:
            return hit[1]
        loop = asyncio.get_running_loop()
        # Mobile networks drop the first lookup surprisingly often. A single short retry
        # keeps a transient resolver hiccup from turning into a blocked action; a genuinely
        # unknown host still fails closed after the second attempt.
        last: Exception | None = None
        for attempt in range(2):
            try:
                infos = await asyncio.wait_for(loop.getaddrinfo(host, None, type=socket.SOCK_STREAM), 8)
                addrs = sorted({i[4][0].split("%")[0] for i in infos})
                self._dns[host] = (time.time(), addrs)
                return addrs
            except (socket.gaierror, asyncio.TimeoutError) as e:
                last = e
                if attempt == 0:
                    await asyncio.sleep(0.25)
        raise Blocked(f"cannot resolve host {host!r}: {last}")

    async def check(self, url: str, *, top_level: bool = True) -> str:
        """Validate `url`; return its normalised host. Raises Blocked."""
        if url == "about:blank":
            return ""
        try:
            p = urlsplit(url)
            port = p.port
        except ValueError:
            raise Blocked("malformed URL")
        scheme = (p.scheme or "").lower()
        if scheme not in (TOP_SCHEMES if top_level else SUB_SCHEMES):
            raise Blocked(f"scheme {scheme or '(none)'!r} is not allowed")
        if scheme in ("data", "blob"):
            return ""
        if p.username or p.password:
            raise Blocked("credentials embedded in URL are blocked (phishing/SSRF vector)")
        if not p.hostname:
            raise Blocked("URL has no host")
        host = normalize_host(p.hostname)
        if host in METADATA_HOSTS or host.endswith(BLOCKED_SUFFIXES):
            raise Blocked(f"host {host!r} is an internal name")
        eff_port = port or (443 if scheme in ("https", "wss") else 80)
        legacy = _legacy_ip(host)
        literal = legacy
        if literal is None:
            try:
                literal = ipaddress.ip_address(host)
            except ValueError:
                literal = None
        if literal is not None:
            if str(literal) in ("0.0.0.0", "::"):
                raise Blocked(f"address {literal} is a DNS sinkhole/blocked answer for {host!r} (not a real server)")
            _check_ip(literal, self.allow_localhost)
            addrs = [str(literal)]
        else:
            if host == "localhost" or host.endswith(".localhost"):
                if not self.allow_localhost:
                    raise Blocked("localhost access is disabled (enable allow_localhost for dev servers)")
            if self.resolve_dns:
                addrs = await self._resolve(host)
                for a in addrs:
                    if a in ("0.0.0.0", "::"):
                        raise Blocked(f"address {a} is a DNS sinkhole/blocked answer for {host!r} (not a real server)")
                    _check_ip(ipaddress.ip_address(a), self.allow_localhost)
            else:
                addrs = []
        if self.allow_localhost and eff_port in self.self_ports and any(
                ipaddress.ip_address(a).is_loopback for a in addrs):
            raise Blocked("the agent may not reach this server's own control/live-view ports")
        return host


def is_loopback_host(host: str) -> bool:
    """True for localhost / 127.0.0.0/8 / ::1 (including legacy IPv4 spellings)."""
    try:
        h = normalize_host(host)
    except Blocked:
        return False
    if h == "localhost" or h.endswith(".localhost"):
        return True
    ip = _legacy_ip(h)
    if ip is None:
        try:
            ip = ipaddress.ip_address(h)
        except ValueError:
            return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def match_domain(host: str, patterns: list[str]) -> bool:
    """`example.com` = exact; `*.example.com` = any subdomain; `*` = everything."""
    host = host.lower()
    for pat in patterns:
        pat = pat.lower().strip()
        if pat == "*" or pat == host:
            return True
        if pat.startswith("*.") and host.endswith(pat[1:]) and host != pat[2:]:
            return True
    return False


def is_sensitive_host(host: str) -> bool:
    return any(rx.search(host) for rx in SENSITIVE_HOSTS)
