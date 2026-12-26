"""Deterministic, local-only source checks for Website Studio.

This module intentionally does not execute HTML, CSS, JavaScript, or network requests.  It
checks only references and a small set of useful source-level accessibility/content signals.
The result is a compact report suitable for persistence in a project response.
"""
from __future__ import annotations

import html
import posixpath
import re
from html.parser import HTMLParser
from urllib.parse import unquote, urlsplit

MAX_ISSUES = 48
MAX_MESSAGE_CHARS = 240
MAX_PATH_CHARS = 100

_HTML_EXTENSIONS = {".html", ".htm"}
_CSS_EXTENSIONS = {".css"}
_LOCAL_REFERENCE_ATTRIBUTES = {"href", "src", "poster", "action"}
_EXTERNAL_SCHEMES = {"http", "https", "//"}
_IGNORED_SCHEMES = {"mailto", "tel", "data", "blob", "javascript", "about", "chrome"}
_DANGEROUS_SCHEMES = {"file"}
_PLACEHOLDER_RE = re.compile(
    r"(?i)(?:lorem\s+ipsum|\b(?:todo|tbd|coming\s+soon)\b|your\s+(?:name|logo|content|text)\s+here|"
    r"example\.com|john\s+doe|company\s+name)"
)
_CSS_URL_RE = re.compile(r"url\(\s*(?P<quote>[\"']?)(?P<value>.*?)(?P=quote)\s*\)", re.I | re.S)
_CSS_IMPORT_RE = re.compile(r"@import\s+(?:(?:url\(\s*)?(?P<quote>[\"'])(?P<value>[^\"']+)(?P=quote)\s*\)?|(?P<bare>[^;\s]+))", re.I)
_SRCSET_DESCRIPTOR_RE = re.compile(r"\s+\d+(?:\.\d+)?[wx]\s*$", re.I)


def _extension(path: str) -> str:
    return posixpath.splitext(path)[1].lower()


def _issue(code: str, path: str, message: str, severity: str = "warning") -> dict:
    return {
        "code": str(code)[:60],
        "path": str(path)[:MAX_PATH_CHARS],
        "message": str(message)[:MAX_MESSAGE_CHARS],
        "severity": severity if severity in {"blocking", "warning"} else "warning",
    }


def _is_external_or_ignored(value: str) -> bool:
    value = value.strip()
    if not value:
        return True
    lowered = value.casefold()
    if lowered.startswith("//"):
        return True
    try:
        parsed = urlsplit(value)
    except ValueError:
        return False
    if parsed.scheme.casefold() in _DANGEROUS_SCHEMES:
        return False
    return parsed.scheme.casefold() in _EXTERNAL_SCHEMES or parsed.scheme.casefold() in _IGNORED_SCHEMES


def _decoded_url_parts(raw: str):
    """Return decoded path/fragment, or ``None`` for non-local URLs.

    Decode before resolving so percent-encoded traversal and fragment ids cannot bypass the
    source check.  Query strings are deliberately discarded for file existence checks.
    """
    raw = html.unescape(str(raw or "")).strip()
    if _is_external_or_ignored(raw):
        return None
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return "", "", "malformed"
    if parsed.scheme.casefold() in _DANGEROUS_SCHEMES:
        return "", "", "unsafe"
    path = unquote(parsed.path or "")
    fragment = unquote(parsed.fragment or "")
    if any(ord(ch) < 32 for ch in path + fragment) or "\\" in path:
        return ("", fragment, "unsafe")
    return path, fragment, "local"


def _resolve_local(owner: str, raw_path: str) -> tuple[str | None, str | None]:
    """Resolve a local URL beneath the virtual site root without touching the filesystem."""
    if raw_path == "":
        return owner, None
    trailing_slash = raw_path.endswith("/")
    if raw_path.startswith("/"):
        candidate = posixpath.normpath(raw_path.lstrip("/"))
    else:
        candidate = posixpath.normpath(posixpath.join(posixpath.dirname(owner), raw_path))
    if candidate in {"", "."}:
        candidate = "index.html"
    if candidate == ".." or candidate.startswith("../"):
        return None, "unsafe_local_reference"
    if trailing_slash and candidate not in {"", "."}:
        # The native preview resolves actual files; it does not synthesize directory
        # index pages for arbitrary /foo/ URLs.
        candidate += "/"
    return candidate, None


def _record_reference(references: list[tuple[str, str, str]], owner: str, raw: str, kind: str) -> None:
    parts = _decoded_url_parts(raw)
    if parts is None:
        return
    path, fragment, state = parts
    if state == "malformed":
        references.append((owner, "", kind + ":malformed"))
        return
    if state != "local":
        references.append((owner, "", kind + ":unsafe"))
        return
    resolved, error = _resolve_local(owner, path)
    if error:
        references.append((owner, "", kind + ":unsafe"))
        return
    references.append((owner, resolved or owner, kind + (":" + fragment if fragment else "")))


def _srcset_candidates(raw: str) -> list[str]:
    """Extract ordinary srcset URLs while consuming comma-containing data URLs safely."""
    parts = str(raw or "").split(",")
    out = []
    index = 0
    while index < len(parts):
        segment = parts[index].strip()
        index += 1
        if not segment:
            continue
        token = segment.split(None, 1)[0]
        if token.casefold().startswith("data:"):
            while index < len(parts):
                tail = parts[index].strip()
                index += 1
                if _SRCSET_DESCRIPTOR_RE.search(tail):
                    break
            continue
        if token.startswith("<"):
            continue
        out.append(token)
    return out


class _HTMLCollector(HTMLParser):
    def __init__(self, path: str):
        super().__init__(convert_charrefs=True)
        self.path = path
        self.references: list[tuple[str, str, str]] = []
        self.ids: set[str] = set()
        self.has_title = False
        self.lang = False
        self.has_viewport = False
        self.nav_depth = 0
        self.nav_links = 0
        self._label_for: set[str] = set()
        self.controls: list[dict] = []
        self._active_buttons: list[int] = []
        self._label_depth = 0
        self._style_depth = 0

    def handle_starttag(self, tag, attrs):
        attrs_dict = {str(k).casefold(): str(v or "") for k, v in attrs}
        tag = tag.casefold()
        if attrs_dict.get("id"):
            # HTML ids are literal strings. URL fragments are decoded separately.
            self.ids.add(attrs_dict["id"])
        if tag == "html" and attrs_dict.get("lang", "").strip():
            self.lang = True
        if tag == "meta" and attrs_dict.get("name", "").casefold() == "viewport":
            self.has_viewport = True
        if tag == "title":
            self.has_title = True
        if tag == "nav":
            self.nav_depth += 1
        if self.nav_depth and tag == "a":
            self.nav_links += 1
        if tag == "label" and attrs_dict.get("for"):
            self._label_for.add(attrs_dict["for"])
        if tag == "label":
            self._label_depth += 1
        if tag == "style":
            self._style_depth += 1
        if tag in {"input", "select", "textarea", "button"}:
            control_id = attrs_dict.get("id")
            hidden = bool(attrs_dict.get("hidden")) or attrs_dict.get("type", "").casefold() == "hidden"
            row = {"id": control_id, "aria": bool(attrs_dict.get("aria-label") or attrs_dict.get("aria-labelledby")),
                   "hidden": hidden, "tag": tag, "text": bool(attrs_dict.get("title")),
                   "wrapped_label": self._label_depth > 0}
            self.controls.append(row)
            if tag == "button":
                self._active_buttons.append(len(self.controls) - 1)
        for attr in _LOCAL_REFERENCE_ATTRIBUTES:
            if attr in attrs_dict:
                _record_reference(self.references, self.path, attrs_dict[attr], attr)
        if "srcset" in attrs_dict:
            for value in _srcset_candidates(attrs_dict["srcset"]):
                _record_reference(self.references, self.path, value, "srcset")
        if "style" in attrs_dict:
            for match in _CSS_URL_RE.finditer(attrs_dict["style"]):
                _record_reference(self.references, self.path, match.group("value"), "inline_css_url")

    def handle_endtag(self, tag):
        tag = tag.casefold()
        if tag == "nav" and self.nav_depth:
            self.nav_depth -= 1
        if tag == "label" and self._label_depth:
            self._label_depth -= 1
        if tag == "style" and self._style_depth:
            self._style_depth -= 1
        if tag == "button" and self._active_buttons:
            self._active_buttons.pop()

    def handle_data(self, data):
        if self._style_depth:
            for match in _CSS_URL_RE.finditer(data):
                _record_reference(self.references, self.path, match.group("value"), "inline_css_url")
        if data.strip() and self._active_buttons:
            self.controls[self._active_buttons[-1]]["text"] = True

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag.casefold() == "nav":
            self.handle_endtag(tag)


def _parse_html(path: str, content: str) -> tuple[_HTMLCollector, list[dict]]:
    collector = _HTMLCollector(path)
    try:
        collector.feed(content)
        collector.close()
    except Exception:
        # A malformed page should not make auditing execute or crash.  References collected
        # before the parser stopped remain useful and the page can receive a warning.
        return collector, [_issue("html_parse", path, "The HTML could not be fully parsed; source checks are partial.")]
    return collector, []


def _quality_issue_sort(row: dict) -> tuple[int, str, str, str]:
    return (0 if row["severity"] == "blocking" else 1, row["path"], row["code"], row["message"])


def audit_site(files: dict[str, str]) -> dict:
    """Audit a validated static file mapping without filesystem or runtime access.

    Blocking issues are concrete local-reference failures or unsafe local paths.  Metadata,
    accessibility, navigation, and placeholder findings are warnings so a minimal valid site
    is not rejected merely for being minimal.
    """
    if not isinstance(files, dict):
        files = {}
    paths = {str(path) for path in files}
    ids_by_page: dict[str, set[str]] = {}
    collectors: dict[str, _HTMLCollector] = {}
    issues: list[dict] = []
    references: list[tuple[str, str, str]] = []

    for path in sorted(paths):
        content = files.get(path)
        if not isinstance(content, str):
            continue
        ext = _extension(path)
        if ext in _HTML_EXTENSIONS:
            collector, parser_issues = _parse_html(path, content)
            collectors[path] = collector
            ids_by_page[path] = collector.ids
            references.extend(collector.references)
            issues.extend(parser_issues)
            lowered = content.casefold()
            if not re.search(r"<title(?:\s[^>]*)?>\s*[^<\s][^<]*</title\s*>", lowered):
                issues.append(_issue("missing_title", path, "Add a concise document title.", "warning"))
            if not collector.lang:
                issues.append(_issue("missing_lang", path, "Declare the document language on <html lang=\"…\">.", "warning"))
            if not collector.has_viewport:
                issues.append(_issue("missing_viewport", path, "Add a responsive viewport meta tag.", "warning"))
            if collector.nav_depth or ("<nav" in lowered and collector.nav_links == 0):
                issues.append(_issue("empty_navigation", path, "The navigation has no static links.", "warning"))
            controls_without_label = sum(1 for control in collector.controls
                                         if not control["hidden"] and not control["aria"]
                                         and not control["wrapped_label"]
                                         and not (control["id"] and control["id"] in collector._label_for)
                                         and not (control["tag"] == "button" and control["text"]))
            if controls_without_label:
                issues.append(_issue("missing_label", path, "Label form controls with <label>, aria-label, or aria-labelledby.", "warning"))
            if _PLACEHOLDER_RE.search(content):
                issues.append(_issue("placeholder_copy", path, "Replace placeholder copy with user-provided content or an honest empty state.", "warning"))
        elif ext in _CSS_EXTENSIONS:
            for match in _CSS_URL_RE.finditer(content):
                _record_reference(references, path, match.group("value"), "css_url")
            for match in _CSS_IMPORT_RE.finditer(content):
                value = match.group("value") or match.group("bare") or ""
                if value and not value.casefold().startswith("url("):
                    _record_reference(references, path, value, "css_import")
            if _PLACEHOLDER_RE.search(content):
                issues.append(_issue("placeholder_copy", path, "Replace placeholder copy with user-provided content or an honest empty state.", "warning"))
        elif ext == ".js" and _PLACEHOLDER_RE.search(content):
            issues.append(_issue("placeholder_copy", path, "Replace placeholder copy with user-provided content or an honest empty state.", "warning"))

    for owner, target, kind in references:
        if kind.endswith(":malformed"):
            issues.append(_issue("malformed_reference", owner, "A URL reference could not be parsed safely; it was not resolved.", "warning"))
            continue
        if kind.endswith(":unsafe"):
            issues.append(_issue("unsafe_local_reference", owner, "A local reference escapes the static site root.", "blocking"))
            continue
        fragment = ""
        if ":" in kind:
            _, fragment = kind.split(":", 1)
        if target not in paths:
            issues.append(_issue("missing_local_reference", owner, f"Local {kind.split(':', 1)[0]} reference does not resolve to {target}.", "blocking"))
            continue
        if fragment and _extension(target) in _HTML_EXTENSIONS and fragment not in ids_by_page.get(target, set()):
            issues.append(_issue("missing_fragment", owner, f"Fragment #{fragment} is not present in {target}.", "blocking"))

    # Keep a deterministic compact report.  Deduplicate repeated srcset/CSS findings.
    unique = {}
    for row in issues:
        key = (row["code"], row["path"], row["message"], row["severity"])
        unique[key] = row
    ordered = sorted(unique.values(), key=_quality_issue_sort)[:MAX_ISSUES]
    blocking = sum(1 for row in ordered if row["severity"] == "blocking")
    return {
        "scope": "source",
        "issues": ordered,
        "blocking": blocking,
        "warnings": len(ordered) - blocking,
        "checkedFiles": len(paths),
    }


# Small aliases keep the module convenient for callers and tests without exposing any runtime evaluator.
auditor = audit_site
check_site = audit_site

__all__ = ["audit_site", "auditor", "check_site", "MAX_ISSUES"]
