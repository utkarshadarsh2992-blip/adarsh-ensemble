"""ResearchEngine: plan -> search -> read -> extract -> verify -> replan (bounded rounds) -> report -> memory."""
from __future__ import annotations

import asyncio
import time
import uuid

from .browser import PageReader, source_from_hit
from .config import Depth, ResearchConfig, budget_for
from .extractor import extract_claims
from .http_client import SafeHttpClient
from .log import get_logger
from .memory import ResearchMemory
from .planner import make_plan, replan
from .report import build_markdown
from .robots import RobotsChecker
from .schemas import EvidenceState, ProgressEvent, ResearchReport
from .search import SearchHub
from .textutil import canonical_url
from .verifier import Verifier
from .youtube import YouTubeResearcher, locator_for_sentence, video_to_source

log = get_logger("engine")
MAX_QUESTION = 1000


class ResearchCancelled(Exception):
    pass


class ResearchEngine:
    def __init__(self, cfg: ResearchConfig | None = None, *, client=None, memory=None, hub=None, reader=None,
                 youtube=None, verifier=None):
        self.cfg = cfg or ResearchConfig.from_env()
        self.client = client or SafeHttpClient(self.cfg)
        self.robots = RobotsChecker(self.client, self.cfg.user_agent, self.cfg.respect_robots)
        self.memory = memory if memory is not None else ResearchMemory(self.cfg.db_path)
        self.hub = hub or SearchHub(self.client, self.cfg, self.robots)
        self.reader = reader or PageReader(self.cfg, self.client, self.robots)
        self.youtube = youtube if youtube is not None else (
            YouTubeResearcher(self.cfg, self.client, self.robots) if self.cfg.enable_youtube else None)
        self.verifier = verifier or Verifier(self.cfg)

    async def run(self, question: str, depth="standard", session_id: str | None = None, progress=None,
                  cancelled=None) -> ResearchReport:
        question = " ".join(str(question or "").split())[:MAX_QUESTION]
        if len(question) < 3:
            raise ValueError("question is too short")
        depth = Depth.parse(depth)
        budget = budget_for(depth)
        sid = session_id or uuid.uuid4().hex[:16]
        t0 = time.monotonic()

        def emit(stage, message, **data):
            if progress:
                try:
                    progress(ProgressEvent(stage, message, data))
                except Exception:
                    pass

        def check():
            if cancelled and cancelled():
                raise ResearchCancelled()

        plan = make_plan(question, depth, budget)
        emit("plan", f"{len(plan.search_queries)} queries, {len(plan.sub_questions)} sub-questions", plan=plan.to_dict())
        sources, videos, failures, candidates = [], [], [], []
        seen_urls, tried = set(), set()
        claims, gaps, assess = [], [], {}
        related = await self.memory.arelated(question, 3, sid)
        queries = list(plan.search_queries)
        rounds = 0
        kind = "academic" if depth is Depth.ACADEMIC or plan.notes == "academic" else "general"
        for rnd in range(budget.max_rounds):
            check()
            rounds += 1
            tried.update(q.lower() for q in queries)
            emit("search", f"round {rnd + 1}: searching", queries=queries)
            hits, fails = await self.hub.search(queries, kind, per_provider=max(3, budget.max_sources // 3),
                                                preferences=plan.source_preferences)
            failures += fails
            fresh = []
            for h in hits:
                key = canonical_url(h.url)
                if key not in seen_urls:
                    seen_urls.add(key)
                    fresh.append(h)
            fresh = fresh[:budget.max_sources][:budget.max_pages]
            check()
            emit("read", f"reading {len(fresh)} results")
            sem = asyncio.Semaphore(self.cfg.concurrency)

            async def read_one(h):
                async with sem:
                    s = source_from_hit(h, self.cfg.max_text_per_source)
                    if s is not None and h.provider != "wikipedia" and h.provider != "duckduckgo":
                        return s
                    try:
                        return await asyncio.wait_for(self.reader.read(h), self.cfg.request_timeout * 2)
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        log.warning("read failed: %s", type(exc).__name__)
                        return s
            new_sources = [s for s in await asyncio.gather(*(read_one(h) for h in fresh)) if s is not None]
            for s in new_sources:
                k = canonical_url(s.url)
                if k not in {canonical_url(x.url) for x in sources}:
                    sources.append(s)
                    if s.accessible:
                        candidates += extract_claims(s, question + " " + " ".join(plan.sub_questions), limit=5)
            check()
            if rnd == 0 and self.youtube and budget.max_videos and plan.youtube_queries:
                emit("video", "searching YouTube")
                vids, vf = await self.youtube.search(plan.youtube_queries[0], budget.max_videos)
                failures += vf
                for v in vids[:budget.max_videos]:
                    v = await self.youtube.fetch(v)
                    videos.append(v)
                    s = video_to_source(v)
                    sources.append(s)
                    if s.accessible:
                        segs = v.segments
                        candidates += extract_claims(s, question, 3, lambda sent, segs=segs: locator_for_sentence(segs, sent))
            emit("verify", f"verifying {len(candidates)} candidate claims")
            claims, gaps, assess = self.verifier.verify(candidates, [s for s in sources if s.accessible], question,
                                                        plan.sub_questions, plan.time_sensitive)
            good = sum(c.state in (EvidenceState.VERIFIED, EvidenceState.PARTIALLY_VERIFIED) for c in claims)
            blocking = [g for g in gaps if g.kind in ("conflict", "uncovered_subquestion", "no_sources")]
            if time.monotonic() - t0 > budget.deadline_s:
                emit("deadline", "time budget reached; reporting what was found")
                break
            if good >= budget.min_good_claims and not blocking:
                break
            if rnd + 1 >= budget.max_rounds:
                break
            queries = replan(plan, gaps, budget, tried)
            if not queries:
                break
            emit("replan", f"{len(queries)} follow-up queries for {len(gaps)} gaps", queries=queries)
        rep = ResearchReport(question=question, depth=depth.value, plan=plan, sources=sources, videos=videos, claims=claims,
                             gaps=gaps, assessments=assess, provider_failures=failures, related_sessions=related, session_id=sid,
                             method_notes=f"{rounds} round(s); heuristic planner; providers: "
                                          f"{', '.join(sorted(getattr(self.hub, 'providers', {}))) or 'custom'}; "
                                          f"robots.txt {'respected' if self.cfg.respect_robots else 'NOT enforced (configured)'}.")
        rep.markdown = build_markdown(rep)
        try:
            await self.memory.asave(sid, rep, sources)
        except Exception as exc:                                  # a storage failure must not lose the finished report
            log.error("saving session failed: %s", type(exc).__name__)
            rep.provider_failures.append({"provider": "memory", "error": f"save failed: {type(exc).__name__}"})
        emit("done", "report ready", session_id=sid)
        return rep
