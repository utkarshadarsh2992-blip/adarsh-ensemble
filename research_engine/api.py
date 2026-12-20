"""Async job manager + Starlette routes (start, status, SSE stream, report, citations, cancel, sessions).

Starlette is imported lazily so the rest of the package works without it. Authentication is fail-closed: a request is refused
unless an `auth` callable accepts it or the configured API key matches (constant-time compare).
"""
from __future__ import annotations

import asyncio
import hmac
import json
import time
import uuid
from dataclasses import dataclass, field

from .config import ResearchConfig, enabled
from .engine import ResearchCancelled, ResearchEngine
from .log import get_logger
from .schemas import EvidenceRelation, ProgressEvent

log = get_logger("api")
TERMINAL = {"completed", "failed", "cancelled"}
MAX_BODY = 16_384


@dataclass
class Job:
    id: str
    question: str
    depth: str
    status: str = "queued"
    created: float = field(default_factory=time.time)
    events: list = field(default_factory=list)
    report: object = None
    error: str | None = None
    task: object = None
    cancel: bool = False
    cond: object = None

    def summary(self) -> dict:
        return {"job_id": self.id, "status": self.status, "question": self.question, "depth": self.depth,
                "events": len(self.events), "error": self.error, "session_id": getattr(self.report, "session_id", None)}


class JobManager:
    def __init__(self, engine: ResearchEngine):
        self.engine, self.cfg = engine, engine.cfg
        self.jobs: dict = {}

    def active(self) -> int:
        return sum(j.status in ("queued", "running") for j in self.jobs.values())

    def start(self, question: str, depth: str = "standard") -> Job:
        if self.active() >= self.cfg.max_active_jobs:
            raise RuntimeError("too many active research jobs")
        job = Job(uuid.uuid4().hex[:16], " ".join(str(question).split())[:1000], str(depth)[:20])
        job.cond = asyncio.Condition()
        self.jobs[job.id] = job
        job.task = asyncio.get_running_loop().create_task(self._run(job))
        while len(self.jobs) > self.cfg.max_jobs_kept:                  # forget the oldest finished jobs (sessions stay in the db)
            old = next((j for j in self.jobs.values() if j.status in TERMINAL), None)
            if old is None:
                break
            del self.jobs[old.id]
        return job

    async def _push(self, job, ev):
        async with job.cond:
            job.events.append(ev)
            job.cond.notify_all()

    async def _run(self, job: Job):
        loop = asyncio.get_running_loop()
        pending: list = []

        def progress(ev: ProgressEvent):
            pending.append(loop.create_task(self._push(job, ev)))
        job.status = "running"
        final = "failed"
        try:
            job.report = await self.engine.run(job.question, job.depth, session_id=job.id, progress=progress,
                                               cancelled=lambda: job.cancel)
            final = "completed"
        except (ResearchCancelled, asyncio.CancelledError):
            final = "cancelled"
        except Exception as exc:
            log.error("job failed: %s", type(exc).__name__)
            final, job.error = "failed", f"{type(exc).__name__}: {str(exc)[:200]}"
        finally:
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            await self._push(job, ProgressEvent(final, job.error or final))
            async with job.cond:                        # terminal status is published AFTER the last event so streams see both
                job.status = final
                job.cond.notify_all()

    def cancel(self, job_id: str) -> bool:
        j = self.jobs.get(job_id)
        if not j or j.status in TERMINAL:
            return False
        j.cancel = True
        if j.task and not j.task.done():
            j.task.cancel()
        return True

    async def stream(self, job: Job, keepalive: float = 15.0):
        i = 0
        while True:
            while i < len(job.events):
                ev = job.events[i]
                i += 1
                yield f"id: {i}\nevent: {ev.stage}\ndata: {json.dumps(ev.to_dict(), ensure_ascii=False)}\n\n"
            if job.status in TERMINAL and i >= len(job.events):
                return
            async with job.cond:
                try:
                    await asyncio.wait_for(job.cond.wait_for(lambda: len(job.events) > i or job.status in TERMINAL), keepalive)
                except asyncio.TimeoutError:
                    pass
            if i >= len(job.events) and job.status not in TERMINAL:
                yield ": keep-alive\n\n"


def citations_of(report) -> list:
    out, seen = [], {}
    for s in report.sources:
        seen[s.url] = {"n": len(seen) + 1, "url": s.url, "title": s.title, "accessed_at": s.accessed_at,
                       "published_date": s.published_date, "accessible": s.accessible}
    for c in report.claims:
        for e in c.evidence:
            if e.relation is EvidenceRelation.MENTIONS:
                continue
            out.append({"claim": c.text, "state": c.state.value, "source_url": e.source_url, "quote": e.quote,
                        "relation": e.relation.value, "locator": e.locator, "source_ref": seen.get(e.source_url, {}).get("n")})
    return out


def build_app(engine: ResearchEngine | None = None, auth=None, allow_anonymous: bool = False):
    """Return a Starlette app exposing the research routes at its root (mount it under /api/research)."""
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse, PlainTextResponse, StreamingResponse
    from starlette.routing import Route

    state = {"engine": engine, "mgr": None}

    def mgr() -> JobManager:
        if state["mgr"] is None:
            eng = state["engine"] or ResearchEngine(ResearchConfig.from_env())
            state["engine"], state["mgr"] = eng, JobManager(eng)
        return state["mgr"]

    def authorized(req: Request) -> bool:
        if auth is not None:
            return bool(auth(req))
        key = (state["engine"].cfg.api_key if state["engine"] else ResearchConfig.from_env().api_key)
        if not key:
            return allow_anonymous
        got = req.headers.get("x-api-key") or req.headers.get("authorization", "").removeprefix("Bearer ").strip()
        return hmac.compare_digest(got.encode(), key.encode())

    def guard(handler):
        async def wrapped(req: Request):
            if not enabled():
                return JSONResponse({"error": "research engine is disabled"}, status_code=404)
            if not authorized(req):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            try:
                return await handler(req)
            except Exception as exc:
                log.error("handler error: %s", type(exc).__name__)
                return JSONResponse({"error": "internal error"}, status_code=500)
        return wrapped

    def job_or_404(req):
        j = mgr().jobs.get(req.path_params["job_id"])
        return j

    async def start(req: Request):
        raw = b""
        async for chunk in req.stream():
            raw += chunk
            if len(raw) > MAX_BODY:
                return JSONResponse({"error": "request too large"}, status_code=413)
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            return JSONResponse({"error": "invalid JSON"}, status_code=400)
        q = body.get("question") if isinstance(body, dict) else None
        if not isinstance(q, str) or len(q.strip()) < 3:
            return JSONResponse({"error": "'question' (string, 3+ chars) is required"}, status_code=422)
        depth = body.get("depth", "standard")
        if depth not in ("quick", "standard", "deep", "academic"):
            return JSONResponse({"error": "depth must be quick|standard|deep|academic"}, status_code=422)
        try:
            job = mgr().start(q, depth)
        except RuntimeError:
            return JSONResponse({"error": "too many active jobs; try again later"}, status_code=429)
        return JSONResponse(job.summary(), status_code=202)

    async def status(req):
        j = job_or_404(req)
        return JSONResponse(j.summary()) if j else JSONResponse({"error": "no such job"}, status_code=404)

    async def stream(req):
        j = job_or_404(req)
        if not j:
            return JSONResponse({"error": "no such job"}, status_code=404)
        return StreamingResponse(mgr().stream(j), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    async def report(req):
        j = job_or_404(req)
        if not j:
            stored = await mgr().engine.memory.aget(req.path_params["job_id"])
            if not stored:
                return JSONResponse({"error": "no such job"}, status_code=404)
            if req.query_params.get("format") == "md":
                return PlainTextResponse(stored["markdown"], media_type="text/markdown; charset=utf-8")
            return JSONResponse({"status": stored["status"], "report": stored["report"], "markdown": stored["markdown"]})
        if j.status not in TERMINAL:
            return JSONResponse(j.summary(), status_code=409)
        if j.report is None:
            return JSONResponse(j.summary(), status_code=410)
        if req.query_params.get("format") == "md":
            return PlainTextResponse(j.report.markdown, media_type="text/markdown; charset=utf-8")
        return JSONResponse(j.report.to_dict())

    async def cites(req):
        j = job_or_404(req)
        if not j:
            return JSONResponse({"error": "no such job"}, status_code=404)
        if j.report is None:
            return JSONResponse(j.summary(), status_code=409)
        return JSONResponse({"citations": citations_of(j.report)})

    async def cancel(req):
        ok = mgr().cancel(req.path_params["job_id"])
        return JSONResponse({"cancelled": ok}, status_code=200 if ok else 409)

    async def sessions(req):
        try:
            limit = int(req.query_params.get("limit", "20"))
        except ValueError:
            limit = 20
        return JSONResponse({"sessions": await mgr().engine.memory.alist(limit)})

    async def session(req):
        s = await mgr().engine.memory.aget(req.path_params["sid"])
        return JSONResponse(s) if s else JSONResponse({"error": "no such session"}, status_code=404)

    async def health(req):
        return JSONResponse({"enabled": enabled(), "version": "1.0.0"})

    routes = [  # fixed paths are declared BEFORE the {job_id} routes so they are never shadowed
        Route("/health", health, methods=["GET"]),
        Route("/research", guard(start), methods=["POST"]),
        Route("/research/sessions", guard(sessions), methods=["GET"]),
        Route("/research/sessions/{sid}", guard(session), methods=["GET"]),
        Route("/research/{job_id}", guard(status), methods=["GET"]),
        Route("/research/{job_id}/stream", guard(stream), methods=["GET"]),
        Route("/research/{job_id}/report", guard(report), methods=["GET"]),
        Route("/research/{job_id}/citations", guard(cites), methods=["GET"]),
        Route("/research/{job_id}/cancel", guard(cancel), methods=["POST"]),
    ]
    return Starlette(routes=routes)
