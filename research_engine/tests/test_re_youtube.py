import json

from research_engine.config import ResearchConfig
from research_engine.schemas import VideoRecord
from research_engine.tests.helpers import http_bytes, local_cfg, raw_server, run
from research_engine.youtube import (YouTubeResearcher, extract_balanced_json, locator_for_sentence, parse_search_results,
                                     parse_video_id, parse_vtt, video_to_source)

PAGE = ('<script>var ytInitialData = ' + json.dumps({"contents": [{"videoRenderer": {
    "videoId": "dQw4w9WgXcQ", "title": {"runs": [{"text": "Widgets } { explained"}]},
    "ownerText": {"runs": [{"text": "Chan"}]}, "lengthText": {"simpleText": "12:34"}}},
    {"videoRenderer": {"videoId": "bad id"}}]}) + ';</script><script>other()</script>')


def test_video_ids():
    for u in ("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=5", "https://youtu.be/dQw4w9WgXcQ?x=1",
              "https://www.youtube.com/shorts/dQw4w9WgXcQ", "dQw4w9WgXcQ"):
        assert parse_video_id(u) == "dQw4w9WgXcQ"
    for u in ("https://evil.com/watch?v=dQw4w9WgXcQ", "https://www.youtube.com/watch?v=short", ""):
        assert parse_video_id(u) is None


def test_ytinitialdata_balanced_braces_with_braces_in_strings():
    vids = parse_search_results(PAGE)
    assert len(vids) == 1 and vids[0].title == "Widgets } { explained" and vids[0].duration_seconds == 754
    assert extract_balanced_json("nothing") is None and extract_balanced_json("ytInitialData = {broken") is None


def test_vtt_parsing_dedups_and_timestamps():
    vtt = "WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nHello <c>world</c>\n\n00:00:03.000 --> 00:00:05.000\nHello world\n\n00:01:05.500 --> 00:01:07.000\nSecond line\n"
    segs = parse_vtt(vtt)
    assert segs == [{"start": 1.0, "text": "Hello world"}, {"start": 65.5, "text": "Second line"}]
    assert locator_for_sentence(segs, "Second line here") == "t=65s"


def test_transcript_success_and_metadata_only_fallback():
    segs = [{"start": 0.0, "text": "Widgets reached 42% adoption in 2024 worldwide."}]
    y = YouTubeResearcher(ResearchConfig(), None, transcript_fn=lambda v: (segs, "en"))
    v = run(y.fetch(VideoRecord("dQw4w9WgXcQ", "https://www.youtube.com/watch?v=dQw4w9WgXcQ")))
    assert v.analysis_level == "transcript" and v.transcript_language == "en"
    s = video_to_source(v)
    assert s.accessible and s.metadata["analysis_level"] == "transcript"

    def boom(_):
        raise RuntimeError("TranscriptsDisabled")
    v2 = run(YouTubeResearcher(ResearchConfig(), None, transcript_fn=boom).fetch(VideoRecord("dQw4w9WgXcQ", "u")))
    assert v2.analysis_level == "metadata_only" and "TranscriptsDisabled" in v2.transcript_error
    assert not video_to_source(v2).accessible


def test_search_prefers_ytdlp_then_html_and_respects_robots():
    found = [VideoRecord("dQw4w9WgXcQ", "u", title="t")]
    y = YouTubeResearcher(ResearchConfig(), None, ytdlp=lambda q, n: found)
    assert run(y.search("x"))[0] == found

    def nope(q, n):
        raise ImportError("no yt_dlp")

    class Robots:
        def __init__(self, ok): self.ok = ok
        async def allowed(self, url): return self.ok

    class Client:
        async def get(self, url):
            class R: status, text = 200, PAGE
            return R
    vids, fails = run(YouTubeResearcher(ResearchConfig(), Client(), Robots(True), ytdlp=nope).search("x"))
    assert len(vids) == 1 and fails[0]["provider"] == "yt-dlp"
    vids, fails = run(YouTubeResearcher(ResearchConfig(), Client(), Robots(False), ytdlp=nope).search("x"))
    assert vids == [] and any("robots" in f["error"] for f in fails)
