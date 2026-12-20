"""robots.txt policy. 4xx (no file) = allowed; 5xx / network failure = disallowed (conservative); cached per origin."""
from __future__ import annotations

import time
import urllib.parse
import urllib.robotparser

from .http_client import HttpError
from .log import get_logger
from .security import UrlBlocked

log = get_logger("robots")
_TTL = 3600.0


class RobotsChecker:
    def __init__(self, client, user_agent: str, enabled: bool = True):
        self.client, self.ua, self.enabled = client, user_agent, enabled
        self._cache: dict = {}

    async def allowed(self, url: str) -> bool:
        if not self.enabled:
            return True
        p = urllib.parse.urlsplit(url)
        origin = f"{p.scheme}://{p.netloc}"
        entry = self._cache.get(origin)
        if not entry or entry[0] < time.monotonic():
            entry = (time.monotonic() + _TTL, await self._load(origin))
            self._cache[origin] = entry
        parser = entry[1]
        if parser is None:
            return False
        token = self.ua.split("/")[0].split()[0] or "*"
        delay = parser.crawl_delay(token)
        if delay:
            self.client.min_interval[p.hostname or ""] = min(float(delay), 10.0)
        return parser.can_fetch(token, url)

    async def _load(self, origin: str):
        try:
            r = await self.client.get(origin + "/robots.txt", max_bytes=500_000, use_cache=False)
        except UrlBlocked:
            return None
        except HttpError as exc:
            log.info("robots fetch failed for %s: %s", origin, type(exc).__name__)
            return None
        rp = urllib.robotparser.RobotFileParser()
        if 400 <= r.status < 500:
            rp.parse([])
            return rp
        if r.status != 200:
            return None
        rp.parse(r.text.splitlines())
        return rp
