"""SSRF defence: URL syntax rules, IP classification, DNS validation. Used for EVERY request and EVERY redirect hop.

DNS rebinding is closed in http_client.py: the addresses validated here are the addresses connected to (pinned);
the hostname is never resolved a second time.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import urllib.parse
from dataclasses import dataclass, field

MAX_URL_LEN = 2048
ALLOWED_SCHEMES = ("http", "https")
BLOCKED_HOSTS = frozenset({"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback", "metadata",
                           "metadata.google.internal", "instance-data", "kubernetes.default", "broadcasthost"})
BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".localdomain", ".home.arpa", ".lan", ".intranet",
                    ".corp", ".private")
# Cloud metadata / control endpoints that are not caught by "is_global" alone.
METADATA_IPS = frozenset(ipaddress.ip_address(a) for a in (
    "169.254.169.254", "169.254.170.2", "168.63.129.16", "100.100.100.200", "192.0.0.192", "fd00:ec2::254"))
_NUMERIC_HOST = re.compile(r"^(0x[0-9a-f]+|\d+)(\.(0x[0-9a-f]+|\d+)){0,3}$", re.I)


class UrlBlocked(ValueError):
    """The URL or the address it resolves to is not allowed. Never retried."""


def classify_ip(ip) -> str | None:
    """None if `ip` is a public unicast address, else a short reason. Looks through IPv4-in-IPv6 encodings."""
    try:
        addr = ipaddress.ip_address(str(ip).split("%")[0])
    except ValueError:
        return "not an ip address"
    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped:
            return classify_ip(addr.ipv4_mapped)
        if addr.teredo is not None:
            return "teredo tunnel address"
        if addr.sixtofour is not None:
            inner = classify_ip(addr.sixtofour)
            return f"6to4 embeds {inner}" if inner else None
        if addr in ipaddress.ip_network("64:ff9b::/96"):                # NAT64: judge the embedded IPv4
            inner = classify_ip(ipaddress.IPv4Address(addr.packed[-4:]))
            return f"nat64 embeds {inner}" if inner else None
        if addr in ipaddress.ip_network("64:ff9b:1::/48"):
            return "local-use nat64 prefix"
    if addr in METADATA_IPS:
        return "cloud metadata address"
    for attr, why in (("is_loopback", "loopback"), ("is_link_local", "link-local"), ("is_multicast", "multicast"),
                      ("is_unspecified", "unspecified"), ("is_reserved", "reserved"), ("is_private", "private")):
        if getattr(addr, attr):
            return why
    if not addr.is_global:
        return "not globally routable"                                  # CGNAT 100.64/10, benchmarking, documentation, ...
    return None


@dataclass
class Target:
    url: str
    scheme: str
    host: str                 # IDNA/ASCII, lowercase, no trailing dot
    port: int
    request_target: str       # path + query, as sent on the request line
    ips: list = field(default_factory=list)

    @property
    def default_port(self) -> bool:
        return self.port == (443 if self.scheme == "https" else 80)

    @property
    def host_header(self) -> str:
        h = f"[{self.host}]" if ":" in self.host else self.host
        return h if self.default_port else f"{h}:{self.port}"


def parse_target(url: str, *, allowed_ports=(80, 443, 8080, 8443)) -> Target:
    """Syntax checks only (no DNS)."""
    if not isinstance(url, str) or not url.strip():
        raise UrlBlocked("empty url")
    url = url.strip()
    if len(url) > MAX_URL_LEN:
        raise UrlBlocked("url too long")
    if re.search(r"[\x00-\x20\x7f\\]", url):
        raise UrlBlocked("control characters, spaces or backslashes in url")
    p = urllib.parse.urlsplit(url)
    scheme = p.scheme.lower()
    if scheme not in ALLOWED_SCHEMES:
        raise UrlBlocked(f"scheme not allowed: {scheme or '(none)'}")
    if "@" in p.netloc:
        raise UrlBlocked("credentials in url are not allowed")
    try:
        port = p.port or (443 if scheme == "https" else 80)
    except ValueError:
        raise UrlBlocked("invalid port") from None
    if allowed_ports is not None and port not in allowed_ports:
        raise UrlBlocked(f"port not allowed: {port}")
    host = (p.hostname or "").lower().rstrip(".")
    if not host:
        raise UrlBlocked("missing host")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        if _NUMERIC_HOST.match(host):
            raise UrlBlocked("non-canonical numeric ip literal") from None
        try:
            host = host.encode("idna").decode("ascii")
        except UnicodeError:
            raise UrlBlocked("invalid hostname") from None
        if host in BLOCKED_HOSTS or host.endswith(BLOCKED_SUFFIXES):
            raise UrlBlocked(f"hostname blocked: {host}")
    target = (p.path or "/") + (f"?{p.query}" if p.query else "")
    return Target(url=url, scheme=scheme, host=host, port=port, request_target=target)


async def system_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise UrlBlocked(f"dns resolution failed for {host}: {exc}") from None
    seen: list[str] = []
    for info in infos:
        ip = info[4][0].split("%")[0]
        if ip not in seen:
            seen.append(ip)
    return seen


async def validate_public_url(url: str, *, allow_private: bool = False, allowed_ports=(80, 443, 8080, 8443),
                              resolver=None) -> Target:
    """Syntax + DNS. EVERY resolved address must be public (one private record poisons the whole answer)."""
    t = parse_target(url, allowed_ports=allowed_ports)
    try:
        ipaddress.ip_address(t.host)
        ips = [t.host]
    except ValueError:
        ips = await (resolver or system_resolver)(t.host, t.port)
    if not ips:
        raise UrlBlocked(f"no addresses for {t.host}")
    if not allow_private:
        for ip in ips:
            why = classify_ip(ip)
            if why:
                raise UrlBlocked(f"{t.host} resolves to a blocked address ({why})")
    t.ips = list(ips)
    return t


_FENCE = re.compile(r"</?\s*untrusted_content\s*>", re.I)


def wrap_untrusted(text: str, limit: int = 14000) -> str:
    """Fence web text before it reaches a model; a page cannot close the fence itself."""
    return "<untrusted_content>\n" + _FENCE.sub("[removed tag]", str(text)[:limit]) + "\n</untrusted_content>"
