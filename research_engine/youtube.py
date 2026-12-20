"""YouTube search + transcripts without the YouTube Data API.

Backends, in order: yt-dlp (search/metadata), youtube-transcript-api / yt-dlp subtitles (transcripts), then an HTTP page
parse that runs ONLY when robots.txt allows it. A transcript is text, not video: analysis_level is "transcript" when
captions were read and "metadata_only" otherwise; the engine never claims to have watched a video.
"""
from __future__ import annotations

import asyncio
import json
import re
import urllib.parse

from .http_client import HttpError
from .log import get_logger
from .schemas import SearchHit, SourceRecord, SourceType, VideoRecord
from .textutil import canonical_url, normalize_space, sha256_text

log = get_logger("youtube")
_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")


def parse_video_id(url_or_id: str) -> str | None:
    s = (url_or_id or "").strip()
    if _ID.match(s):
        return s
    p = urllib.parse.urlsplit(s)
    host = (p.hostname or "").lower()
    if host in ("youtu.be", "www.youtu.be"):
        vid = p.path.strip("/").split("/")[0]
    elif host.endswith("youtube.com"):
        q = urllib.parse.parse_qs(p.query)
        vid = (q.get("v") or [""])[0]
        if not vid:
            m = re.match(r"^/(?:embed|shorts|live|v)/([^/?]+)", p.path)
            vid = m.group(1) if m else ""
    else:
        return None
    return vid if _ID.match(vid) else None


def extract_balanced_json(text: str, marker: str = "ytInitialData") -> dict | None:
    """Pull the JSON object assigned to `marker` out of a page, honouring strings/escapes (regex cannot do this)."""
    i = text.find(marker)
    if i < 0:
        return None
    i = text.find("{", i)
    if i < 0:
        return None
    depth, in_str, esc = 0, False, False
    for j in range(i, min(len(text), i + 3_000_000)):
        ch = text[j]
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[i:j + 1])
                except ValueError:
                    return None
    return None


def _runs(node) -> str:
    if isinstance(node, dict):
        if "simpleText" in node:
            return node["simpleText"]
        return "".join(r.get("text", "") for r in node.get("runs", []))
    return ""


def _walk(node, key):
    if isinstance(node, dict):
        if key in node:
            yield node[key]
        for v in node.values():
            yield from _walk(v, key)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v, key)


def _duration(s: str) -> int | None:
    parts = [int(x) for x in re.findall(r"\d+", s or "")]
    if not parts or len(parts) > 3:
        return None
    total = 0
    for p in parts:
        total = total * 60 + p
    return total


def parse_search_results(page: str, limit: int = 5) -> list:
    data = extract_balanced_json(page)
    if not data:
        return []
    out = []
    for v in _walk(data, "videoRenderer"):
        vid = v.get("videoId")
        if not vid or not _ID.match(vid):
            continue
        out.append(VideoRecord(video_id=vid, url=f"https://www.youtube.com/watch?v={vid}", title=normalize_space(_runs(v.get("title"))) or None,
                               channel=normalize_space(_runs(v.get("ownerText"))) or None,
                               published_date=None, duration_seconds=_duration(_runs(v.get("lengthText")))))
        if len(out) >= limit:
            break
    return out


_TS = re.compile(r"(?:(\d+):)?(\d{2}):(\d{2})[.,](\d{3})\s+-->\s+")


def parse_vtt(text: str) -> list:
    """WebVTT/SRT -> [{start, text}] with consecutive duplicate caption lines (auto-captions repeat) removed."""
    segs, cur_start, buf = [], None, []

    def flush():
        nonlocal buf, cur_start
        t = normalize_space(re.sub(r"<[^>]+>", "", " ".join(buf)))
        if cur_start is not None and t and (not segs or segs[-1]["text"] != t):
            segs.append({"start": cur_start, "text": t})
        buf, cur_start = [], None
    for line in text.splitlines():
        m = _TS.match(line.strip())
        if m:
            flush()
            h, mi, s, ms = (int(m.group(1) or 0), int(m.group(2)), int(m.group(3)), int(m.group(4)))
            cur_start = h * 3600 + mi * 60 + s + ms / 1000
        elif line.strip() and cur_start is not None and not line.strip().isdigit():
            buf.append(line.strip())
        elif not line.strip():
            flush()
    flush()
    return segs


def detect_language(text: str) -> str | None:
    sample = text[:2000]
    letters = [c for c in sample if c.isalpha()]
    if len(letters) < 20:
        return None
    if sum(ord(c) < 128 for c in letters) / len(letters) > 0.9:
        return "latin"
    return "non-latin"


def segments_to_text(segs: list) -> str:
    return " ".join(s["text"] for s in segs)


def locator_for_sentence(segs: list, sentence: str) -> str:
    key = normalize_space(sentence)[:40].lower()
    for s in segs:
        seg = s["text"].lower()
        if len(seg) >= 8 and (seg[:25] in key or key[:25] in seg):
            return f"t={int(s['start'])}s"
    return ""


class YouTubeResearcher:
    def __init__(self, cfg, client, robots=None, ytdlp=None, transcript_fn=None):
        self.cfg, self.client, self.robots = cfg, client, robots
        self._ytdlp = ytdlp                    # injectable for tests: callable(query|url, limit) -> list[VideoRecord]
        self._transcript_fn = transcript_fn    # injectable: callable(video_id) -> (segments, language) or raises

    # ------------------------------------------------------------------ search
    async def search(self, query: str, limit: int = 3):
        """Return (videos, failures)."""
        failures = []
        try:
            vids = await asyncio.to_thread(self._ytdlp_search, query, limit)
            if vids:
                return vids, failures
        except Exception as exc:
            failures.append({"provider": "yt-dlp", "error": f"{type(exc).__name__}"})
        url = "https://www.youtube.com/results?" + urllib.parse.urlencode({"search_query": query})
        try:
            if self.robots is not None and not await self.robots.allowed(url):
                failures.append({"provider": "youtube-html", "error": "disallowed by robots.txt (not bypassed)"})
                return [], failures
            r = await self.client.get(url)
            if r.status != 200:
                failures.append({"provider": "youtube-html", "error": f"HTTP {r.status}"})
                return [], failures
            vids = parse_search_results(r.text, limit)
            if not vids:
                failures.append({"provider": "youtube-html", "error": "no results parsed (page layout or consent wall)"})
            return vids, failures
        except HttpError as exc:
            failures.append({"provider": "youtube-html", "error": type(exc).__name__})
            return [], failures

    def _ytdlp_search(self, query, limit):
        if self._ytdlp:
            return self._ytdlp(query, limit)
        import yt_dlp                                                      # optional dependency
        opts = {"quiet": True, "skip_download": True, "extract_flat": True, "noplaylist": True}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch{limit}:{query}", download=False)
        out = []
        for e in (info or {}).get("entries", []):
            vid = e.get("id")
            if vid and _ID.match(vid):
                out.append(VideoRecord(video_id=vid, url=f"https://www.youtube.com/watch?v={vid}", title=e.get("title"),
                                       channel=e.get("channel") or e.get("uploader"), duration_seconds=e.get("duration")))
        return out

    # ------------------------------------------------------------------ transcript
    async def fetch(self, video: VideoRecord) -> VideoRecord:
        errors = []
        try:
            segs, lang = await asyncio.to_thread(self._get_transcript, video.video_id)
        except Exception as exc:
            segs, lang = [], None
            errors.append(f"{type(exc).__name__}: {str(exc)[:120]}")
        if segs:
            video.segments = segs
            video.text = segments_to_text(segs)[: self.cfg.max_text_per_source]
            video.transcript_available, video.analysis_level = True, "transcript"
            video.transcript_source = "captions"
            video.transcript_language = lang or detect_language(video.text)
        else:
            video.transcript_available, video.analysis_level = False, "metadata_only"
            video.transcript_error = "; ".join(errors) or "no transcript available"
        return video

    def _get_transcript(self, vid):
        if self._transcript_fn:
            return self._transcript_fn(vid)
        try:
            from youtube_transcript_api import YouTubeTranscriptApi          # optional; v1.x API
            fetched = YouTubeTranscriptApi().fetch(vid)
            raw = fetched.to_raw_data() if hasattr(fetched, "to_raw_data") else list(fetched)
            segs = [{"start": float(x["start"]), "text": normalize_space(x["text"])} for x in raw if x.get("text")]
            return segs, getattr(fetched, "language_code", None)
        except ImportError:
            pass
        import yt_dlp                                                         # optional fallback: subtitles via VTT
        import tempfile, os
        with tempfile.TemporaryDirectory() as d:
            opts = {"quiet": True, "skip_download": True, "writesubtitles": True, "writeautomaticsub": True,
                    "subtitleslangs": ["en.*", "en"], "subtitlesformat": "vtt", "outtmpl": os.path.join(d, "%(id)s")}
            with yt_dlp.YoutubeDL(opts) as ydl:
                ydl.download([f"https://www.youtube.com/watch?v={vid}"])
            for f in os.listdir(d):
                if f.endswith(".vtt"):
                    with open(os.path.join(d, f), encoding="utf-8", errors="replace") as fh:
                        return parse_vtt(fh.read()), None
        raise RuntimeError("no captions found")


def video_to_source(v: VideoRecord) -> SourceRecord:
    """Transcript text becomes a low-reliability source; with no transcript the source is marked inaccessible."""
    return SourceRecord(url=v.url, canonical_url=canonical_url(v.url), title=v.title, publisher=v.channel,
                        published_date=v.published_date, source_type=SourceType.YOUTUBE, text=v.text,
                        content_hash=sha256_text(v.text) if v.text else None, accessible=bool(v.text),
                        error=None if v.text else (v.transcript_error or "no transcript"),
                        metadata={"analysis_level": v.analysis_level, "channel": v.channel})
