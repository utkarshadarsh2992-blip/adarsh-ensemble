"""Minimal HTTP/1.1 client over asyncio streams with SSRF protection built into the connection itself.

Per request: validate URL -> resolve ONCE -> require every address public -> connect to that exact IP (pinned;
TLS still verifies the certificate against the original hostname) -> repeat for every redirect hop.
No proxies, no cookies, no keep-alive. Bodies are size-capped before and after decompression.
"""
from __future__ import annotations

import asyncio
import re
import ssl
import time
import urllib.parse
import zlib
from collections import OrderedDict
from dataclasses import dataclass, field

from .config import ResearchConfig
from .log import get_logger, safe_url
from .security import UrlBlocked, validate_public_url

log = get_logger("http")
_HEAD_LIMIT = 64 * 1024
_NO_FORWARD = {"host", "connection", "content-length", "transfer-encoding", "cookie", "authorization",
               "proxy-authorization", "accept-encoding"}


class HttpError(RuntimeError):
    """Transport-level failure after retries."""


class ResponseTooLarge(HttpError):
    pass


class TooManyRedirects(HttpError):
    pass


class BadResponse(HttpError):
    pass


@dataclass
class HttpResponse:
    requested_url: str
    final_url: str
    status: int
    headers: dict
    body: bytes
    from_cache: bool = field(default=False, compare=False)

    @property
    def content_type(self) -> str:
        return self.headers.get("content-type", "").split(";")[0].strip().lower()

    @property
    def text(self) -> str:
        m = re.search(r"charset=([\w.\-]+)", self.headers.get("content-type", ""), re.I) or \
            re.search(rb"<meta[^>]+charset=[\"']?([\w.\-]+)", self.body[:2048], re.I)
        enc = (m.group(1).decode() if m and isinstance(m.group(1), bytes) else m.group(1)) if m else "utf-8"
        try:
            return self.body.decode(enc, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


async def _default_connector(ip: str, port: int, ssl_ctx, server_hostname):
    return await asyncio.open_connection(ip, port, ssl=ssl_ctx, server_hostname=server_hostname, limit=_HEAD_LIMIT)


class SafeHttpClient:
    def __init__(self, config: ResearchConfig | None = None, *, resolver=None, connector=None, ssl_context=None):
        self.cfg = config or ResearchConfig()
        self._resolver = resolver              # async (host, port) -> [ip]; default = system DNS
        self._connector = connector or _default_connector
        self._ssl = ssl_context
        self._cache: OrderedDict = OrderedDict()
        self._sem: asyncio.Semaphore | None = None
        self._host_locks: dict = {}
        self._last_start: dict = {}
        self.min_interval: dict = {}           # per-host overrides (robots Crawl-delay)

    def _ssl_ctx(self):
        if self._ssl is None:
            ctx = ssl.create_default_context()
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            self._ssl = ctx
        return self._ssl

    async def close(self) -> None:
        self._cache.clear()

    # ------------------------------------------------------------------ public API
    async def get(self, url: str, **kw) -> HttpResponse:
        return await self.request("GET", url, **kw)

    async def post(self, url: str, data=None, **kw) -> HttpResponse:
        return await self.request("POST", url, data=data, **kw)

    async def request(self, method: str, url: str, *, params=None, data=None, headers=None,
                      max_bytes: int | None = None, use_cache: bool = True) -> HttpResponse:
        method = method.upper()
        if method not in ("GET", "POST"):
            raise ValueError("only GET and POST are supported")
        if params:
            sep = "&" if urllib.parse.urlsplit(url).query else "?"
            url += sep + urllib.parse.urlencode(params)
        body = urllib.parse.urlencode(data).encode() if isinstance(data, dict) else data
        accept = (headers or {}).get("Accept", "")
        key = (url, accept) if method == "GET" and use_cache else None
        if key and key in self._cache:
            expires, cached = self._cache[key]
            if expires > time.monotonic():
                self._cache.move_to_end(key)
                return HttpResponse(cached.requested_url, cached.final_url, cached.status, cached.headers,
                                    cached.body, from_cache=True)
            del self._cache[key]
        if self._sem is None:
            self._sem = asyncio.Semaphore(max(1, self.cfg.concurrency))
        cap = min(max_bytes or self.cfg.max_bytes, self.cfg.max_bytes)
        last: Exception | None = None
        for attempt in range(self.cfg.retries + 1):
            try:
                async with self._sem:
                    resp = await asyncio.wait_for(self._follow(method, url, body, headers, cap),
                                                  self.cfg.request_timeout)
                if resp.status in (429, 503) and attempt < self.cfg.retries:
                    ra = resp.headers.get("retry-after", "")
                    await asyncio.sleep(min(float(ra), 5.0) if ra.isdigit() else 0.5 * 2 ** attempt)
                    continue
                if key and resp.status == 200 and len(resp.body) <= 1_000_000:
                    self._cache[key] = (time.monotonic() + self.cfg.cache_ttl_s, resp)
                    while len(self._cache) > self.cfg.cache_max_entries:
                        self._cache.popitem(last=False)
                return resp
            except (UrlBlocked, HttpError, ssl.SSLCertVerificationError):
                raise                                           # policy / protocol failures are never retried
            except (asyncio.TimeoutError, TimeoutError, OSError, asyncio.IncompleteReadError) as exc:
                last = exc
                log.debug("transient failure %s (%s), attempt %d", safe_url(url), type(exc).__name__, attempt + 1)
                if attempt < self.cfg.retries:
                    await asyncio.sleep(0.3 * 2 ** attempt)
        raise HttpError(f"request failed after retries: {type(last).__name__}: {last}") from last

    # ------------------------------------------------------------------ internals
    async def _polite(self, host: str) -> None:
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            gap = self.min_interval.get(host, self.cfg.min_host_interval_s)
            wait = self._last_start.get(host, 0.0) + gap - time.monotonic()
            if wait > 0:
                await asyncio.sleep(min(wait, 10.0))
            self._last_start[host] = time.monotonic()

    async def _follow(self, method, url, body, headers, cap) -> HttpResponse:
        current, first_scheme = url, None
        for _ in range(self.cfg.max_redirects + 1):
            t = await validate_public_url(current, allow_private=self.cfg.allow_private_ips,
                                          allowed_ports=self.cfg.allowed_ports, resolver=self._resolver)
            first_scheme = first_scheme or t.scheme
            if first_scheme == "https" and t.scheme == "http" and not self.cfg.allow_https_downgrade:
                raise UrlBlocked("redirect from https to http blocked")
            await self._polite(t.host)
            status, hdrs, data = await self._hop(t, method, body, headers, cap)
            if status in (301, 302, 303, 307, 308):
                loc = hdrs.get("location", "")
                if not loc or len(loc) > 2048:
                    raise BadResponse("redirect without a usable Location header")
                current = urllib.parse.urldefrag(urllib.parse.urljoin(current, loc))[0]
                if status == 303 or (status in (301, 302) and method == "POST"):
                    method, body = "GET", None
                continue
            return HttpResponse(url, urllib.parse.urldefrag(current)[0], status, hdrs, data)
        raise TooManyRedirects(f"more than {self.cfg.max_redirects} redirects")

    async def _hop(self, t, method, body, headers, cap):
        tls = t.scheme == "https"
        last: Exception | None = None
        for ip in t.ips[:4]:
            try:
                reader, writer = await asyncio.wait_for(
                    self._connector(ip, t.port, self._ssl_ctx() if tls else None, t.host if tls else None),
                    self.cfg.connect_timeout)
            except ssl.SSLCertVerificationError:
                raise
            except (OSError, asyncio.TimeoutError, TimeoutError) as exc:
                last = exc
                continue
            try:
                return await self._exchange(reader, writer, t, method, body, headers, cap)
            finally:
                writer.close()
                try:
                    await asyncio.wait_for(writer.wait_closed(), 2.0)
                except (OSError, ssl.SSLError, asyncio.TimeoutError, TimeoutError):
                    pass
        raise last or ConnectionError(f"could not connect to {t.host}")

    async def _exchange(self, reader, writer, t, method, body, headers, cap):
        hdr = {"Host": t.host_header, "User-Agent": self.cfg.user_agent,
               "Accept": "text/html,application/xhtml+xml,application/xml,application/json,text/plain;q=0.9,*/*;q=0.5",
               "Accept-Encoding": "gzip, deflate", "Accept-Language": "en-US,en;q=0.8", "Connection": "close"}
        for k, v in (headers or {}).items():
            if re.search(r"[\r\n]", f"{k}{v}") or k.lower() in _NO_FORWARD:
                continue
            hdr[k] = v
        if body is not None:
            hdr["Content-Length"] = str(len(body))
            hdr.setdefault("Content-Type", "application/x-www-form-urlencoded")
        head = f"{method} {t.request_target} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdr.items()) + "\r\n"
        writer.write(head.encode("latin-1", errors="ignore") + (body or b""))
        await writer.drain()
        for _ in range(4):                                      # skip interim 1xx responses
            try:
                raw = await reader.readuntil(b"\r\n\r\n")
            except asyncio.LimitOverrunError:
                raise BadResponse("response headers too large") from None
            status, hdrs = _parse_head(raw)
            if not 100 <= status < 200:
                break
        else:
            raise BadResponse("too many interim responses")
        if status in (301, 302, 303, 307, 308):
            return status, hdrs, b""
        data = await _read_body(reader, hdrs, method, status, cap)
        return status, hdrs, _decompress(data, hdrs.get("content-encoding", ""), cap)


def _parse_head(raw: bytes):
    lines = raw.decode("latin-1").split("\r\n")
    m = re.fullmatch(r"HTTP/1\.[01] (\d{3})(?: .*)?", lines[0])
    if not m:
        raise BadResponse("malformed status line")
    hdrs: dict = {}
    for line in lines[1:]:
        if not line:
            continue
        if line[0] in " \t":
            raise BadResponse("folded header lines are not accepted")
        name, sep, value = line.partition(":")
        if not sep or not name or re.search(r"\s", name):
            raise BadResponse("malformed header line")
        name = name.lower()
        hdrs[name] = f"{hdrs[name]}, {value.strip()}" if name in hdrs else value.strip()
    return int(m.group(1)), hdrs


async def _read_body(reader, hdrs, method, status, cap) -> bytes:
    if method == "HEAD" or status in (204, 304) or 100 <= status < 200:
        return b""
    out = bytearray()
    if "chunked" in hdrs.get("transfer-encoding", "").lower():
        while True:
            try:
                size_line = await reader.readline()
            except (asyncio.LimitOverrunError, ValueError):
                raise BadResponse("chunk header too large") from None
            if not size_line.endswith(b"\n"):
                raise ConnectionError("truncated chunked body")
            try:
                size = int(size_line.split(b";")[0].strip() or b"x", 16)
            except ValueError:
                raise BadResponse("bad chunk size") from None
            if size == 0:
                while (await reader.readline()).strip():        # trailers
                    pass
                return bytes(out)
            if len(out) + size > cap:
                raise ResponseTooLarge(f"response exceeds {cap} bytes")
            out += await reader.readexactly(size)
            await reader.readexactly(2)
    cl = hdrs.get("content-length")
    if cl is not None:
        if len(set(p.strip() for p in cl.split(","))) != 1 or not re.fullmatch(r"\d+", cl.split(",")[0].strip()):
            raise BadResponse("invalid Content-Length")
        n = int(cl.split(",")[0])
        if n > cap:
            raise ResponseTooLarge(f"response exceeds {cap} bytes")
        while len(out) < n:
            piece = await reader.read(min(65536, n - len(out)))
            if not piece:
                raise ConnectionError("truncated body")
            out += piece
        return bytes(out)
    while True:
        piece = await reader.read(65536)
        if not piece:
            return bytes(out)
        out += piece
        if len(out) > cap:
            raise ResponseTooLarge(f"response exceeds {cap} bytes")


def _decompress(data: bytes, encoding: str, cap: int) -> bytes:
    enc = encoding.lower().strip()
    if enc in ("", "identity") or not data:
        return data
    if enc in ("gzip", "x-gzip"):
        attempts = (16 + zlib.MAX_WBITS,)
    elif enc == "deflate":
        attempts = (zlib.MAX_WBITS, -zlib.MAX_WBITS)
    else:
        raise BadResponse(f"unsupported content-encoding: {enc[:20]}")
    err = None
    for wbits in attempts:
        d = zlib.decompressobj(wbits)
        try:
            out = bytearray(d.decompress(data, cap + 1))
            while d.unconsumed_tail and len(out) <= cap:
                out += d.decompress(d.unconsumed_tail, cap + 1 - len(out))
            if len(out) <= cap:
                out += d.flush()
        except zlib.error as exc:
            err = exc
            continue
        if len(out) > cap:
            raise ResponseTooLarge(f"decompressed body exceeds {cap} bytes")
        if not d.eof:
            err = "truncated or invalid compressed stream"
            continue
        return bytes(out)
    raise BadResponse(f"corrupt compressed body: {err}")
