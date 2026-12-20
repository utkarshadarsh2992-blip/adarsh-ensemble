"""Logging helpers: library-style (no handlers installed on import) with secret redaction.

Named log.py rather than logging.py on purpose: a sibling file called logging.py shadows the standard library
whenever any file in this directory is run as a script (sys.path[0]), and asyncio imports logging.
"""
from __future__ import annotations

import json
import logging
import re
import sys
from urllib.parse import urlsplit, urlunsplit

ROOT = "research_engine"
logging.getLogger(ROOT).addHandler(logging.NullHandler())

_SECRET = re.compile(
    r"(?i)((?:api[_-]?key|access[_-]?token|token|secret|password|passwd|authorization|key)=)[^&\s\"']+"
    r"|\bBearer\s+[A-Za-z0-9._~+/=-]+"
    r"|\b(?:sk-|gsk_|nvapi-|AIza)[A-Za-z0-9._~+/=-]+"
)


def redact(text) -> str:
    return _SECRET.sub(lambda m: (m.group(1) + "[redacted]") if m.group(1) else "[redacted]", str(text))


def safe_url(url) -> str:
    """URL for logs/reports: drop credentials and query values (they can carry tokens)."""
    try:
        p = urlsplit(str(url))
        host = p.hostname or ""
        if p.port:
            host += f":{p.port}"
        return urlunsplit((p.scheme, host, p.path, "?…" if p.query else "", ""))[:300]
    except ValueError:
        return "[unparseable url]"


class RedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        try:
            record.msg = redact(record.getMessage())
            record.args = ()
        except Exception:  # a logging filter must never break the caller
            pass
        return True


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return json.dumps({"ts": self.formatTime(record), "level": record.levelname, "logger": record.name,
                           "msg": record.getMessage()}, ensure_ascii=False)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"{ROOT}.{name}" if not name.startswith(ROOT) else name)


def configure_logging(level: str = "INFO", json_lines: bool = False, stream=None) -> None:
    """For the CLI / standalone server only; embedding apps keep control of their own logging."""
    logger = logging.getLogger(ROOT)
    for h in list(logger.handlers):
        if not isinstance(h, logging.NullHandler):
            logger.removeHandler(h)
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.addFilter(RedactingFilter())
    handler.setFormatter(_JsonFormatter() if json_lines else logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(getattr(logging, str(level).upper(), logging.INFO))
