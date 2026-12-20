"""SQLite research memory. Own tables only (prefix re_), versioned migrations, WAL, one transaction per session save.

Loop-agnostic: plain sqlite3 guarded by a threading.Lock; async callers use asyncio.to_thread. It never touches any
ADARSH table or file; the default database is a separate file.
"""
from __future__ import annotations

import array
import asyncio
import json
import math
import os
import sqlite3
import threading
from contextlib import contextmanager

from .log import get_logger
from .schemas import to_jsonable, utcnow_iso
from .textutil import canonical_url, content_terms, host_of, jaccard, registrable_domain

log = get_logger("memory")

MIGRATIONS = {
    1: """
    CREATE TABLE re_sessions(id TEXT PRIMARY KEY, question TEXT NOT NULL, depth TEXT, created_at TEXT NOT NULL,
                             status TEXT, report_json TEXT, markdown TEXT);
    CREATE TABLE re_sources(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, url TEXT NOT NULL,
                            canonical_url TEXT, title TEXT, published_date TEXT, accessed_at TEXT, source_type TEXT,
                            content_hash TEXT, text TEXT, accessible INTEGER, error TEXT,
                            FOREIGN KEY(session_id) REFERENCES re_sessions(id) ON DELETE CASCADE);
    CREATE TABLE re_claims(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, text TEXT NOT NULL,
                           normalized TEXT, state TEXT, confidence REAL, notes TEXT, evidence_json TEXT,
                           FOREIGN KEY(session_id) REFERENCES re_sessions(id) ON DELETE CASCADE);
    CREATE INDEX re_sources_session ON re_sources(session_id);
    CREATE INDEX re_claims_session ON re_claims(session_id);
    """,
    2: """
    CREATE TABLE re_gaps(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, kind TEXT, detail TEXT, claim TEXT,
                         FOREIGN KEY(session_id) REFERENCES re_sessions(id) ON DELETE CASCADE);
    CREATE TABLE re_reliability(domain TEXT PRIMARY KEY, tier TEXT, n_seen INTEGER DEFAULT 0, n_supporting INTEGER DEFAULT 0,
                                n_disputed INTEGER DEFAULT 0, n_unusable INTEGER DEFAULT 0, updated_at TEXT);
    CREATE TABLE re_embeddings(session_id TEXT NOT NULL, kind TEXT NOT NULL, ref INTEGER, vec BLOB NOT NULL, dim INTEGER NOT NULL,
                               FOREIGN KEY(session_id) REFERENCES re_sessions(id) ON DELETE CASCADE);
    CREATE INDEX re_gaps_session ON re_gaps(session_id);
    """,
}
LATEST = max(MIGRATIONS)


def _cos(a, b) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na, nb = math.sqrt(sum(x * x for x in a)), math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class ResearchMemory:
    def __init__(self, path: str = "", embed_fn=None):
        self.path = path or ":memory:"
        self.embed_fn = embed_fn                      # optional sync callable(text)->list[float]; vector memory is opt-in
        self._lock = threading.RLock()
        self._shared = None
        if self.path != ":memory:":
            d = os.path.dirname(os.path.abspath(self.path))
            os.makedirs(d, exist_ok=True)
        self.migrate()

    @contextmanager
    def _db(self):
        with self._lock:
            if self.path == ":memory:":
                if self._shared is None:
                    self._shared = sqlite3.connect(":memory:", check_same_thread=False)
                    self._shared.execute("PRAGMA foreign_keys=ON")
                conn, close = self._shared, False
            else:
                conn, close = sqlite3.connect(self.path, timeout=15, check_same_thread=False), True
                conn.execute("PRAGMA foreign_keys=ON")
                try:
                    conn.execute("PRAGMA journal_mode=WAL")
                except sqlite3.DatabaseError:
                    pass
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                if close:
                    conn.close()

    # ------------------------------------------------------------------ migrations
    def version(self) -> int:
        with self._db() as c:
            c.execute("CREATE TABLE IF NOT EXISTS re_meta(key TEXT PRIMARY KEY, value TEXT)")
            row = c.execute("SELECT value FROM re_meta WHERE key='schema_version'").fetchone()
            return int(row["value"]) if row else 0

    def migrate(self) -> int:
        cur = self.version()
        for v in range(cur + 1, LATEST + 1):
            with self._db() as c:                     # one transaction per step: a failure leaves the previous version intact
                for stmt in filter(None, (s.strip() for s in MIGRATIONS[v].split(";"))):
                    c.execute(stmt)
                c.execute("INSERT OR REPLACE INTO re_meta VALUES('schema_version', ?)", (str(v),))
            log.info("research memory migrated to v%s", v)
        return LATEST

    # ------------------------------------------------------------------ writes
    def save_session(self, session_id: str, report, sources: list, status: str = "completed") -> None:
        rep = to_jsonable(report)
        rep_light = {k: v for k, v in rep.items() if k != "sources"}
        with self._db() as c:
            c.execute("DELETE FROM re_sessions WHERE id=?", (session_id,))
            c.execute("INSERT INTO re_sessions VALUES(?,?,?,?,?,?,?)",
                      (session_id, rep["question"], rep["depth"], rep.get("generated_at") or utcnow_iso(), status,
                       json.dumps(rep_light, ensure_ascii=False), rep.get("markdown", "")))
            for s in sources:
                c.execute("INSERT INTO re_sources(session_id,url,canonical_url,title,published_date,accessed_at,source_type,"
                          "content_hash,text,accessible,error) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                          (session_id, s.url, s.canonical_url, s.title, s.published_date, s.accessed_at,
                           getattr(s.source_type, "value", str(s.source_type)), s.content_hash, s.text,
                           int(s.accessible), s.error))
            for cl in rep.get("claims", []):
                c.execute("INSERT INTO re_claims(session_id,text,normalized,state,confidence,notes,evidence_json) VALUES(?,?,?,?,?,?,?)",
                          (session_id, cl["text"], cl["normalized"], cl["state"], cl["confidence"], cl.get("notes"),
                           json.dumps(cl["evidence"], ensure_ascii=False)))
            for g in rep.get("gaps", []):
                c.execute("INSERT INTO re_gaps(session_id,kind,detail,claim) VALUES(?,?,?,?)",
                          (session_id, g["kind"], g["detail"], g.get("claim", "")))
            self._record_reliability(c, rep, sources)
            if self.embed_fn:
                for i, cl in enumerate(rep.get("claims", [])):
                    self._store_vec(c, session_id, "claim", i, cl["text"])

    def _record_reliability(self, c, rep, sources):
        assess = rep.get("assessments", {})
        support_urls, disputed_urls = set(), set()
        for cl in rep.get("claims", []):
            for e in cl["evidence"]:
                if cl["state"] in ("VERIFIED", "PARTIALLY_VERIFIED") and e["relation"] == "supports":
                    support_urls.add(canonical_url(e["source_url"]))
                if cl["state"] == "DISPUTED":
                    disputed_urls.add(canonical_url(e["source_url"]))
        for s in sources:
            dom = registrable_domain(host_of(s.url)) or "unknown"
            tier = (assess.get(canonical_url(s.url)) or {}).get("tier", "web")
            c.execute("INSERT OR IGNORE INTO re_reliability(domain,tier,updated_at) VALUES(?,?,?)", (dom, tier, utcnow_iso()))
            c.execute("UPDATE re_reliability SET n_seen=n_seen+1, n_supporting=n_supporting+?, n_disputed=n_disputed+?, "
                      "n_unusable=n_unusable+?, tier=?, updated_at=? WHERE domain=?",
                      (int(canonical_url(s.url) in support_urls), int(canonical_url(s.url) in disputed_urls),
                       int(not s.accessible), tier, utcnow_iso(), dom))

    def _store_vec(self, c, session_id, kind, ref, text):
        try:
            vec = list(self.embed_fn(text))
        except Exception as exc:
            log.warning("embedding failed: %s", type(exc).__name__)
            return
        c.execute("INSERT INTO re_embeddings VALUES(?,?,?,?,?)",
                  (session_id, kind, ref, array.array("f", vec).tobytes(), len(vec)))

    def delete_session(self, session_id: str) -> bool:
        with self._db() as c:
            return c.execute("DELETE FROM re_sessions WHERE id=?", (session_id,)).rowcount > 0

    # ------------------------------------------------------------------ reads
    def get_session(self, session_id: str) -> dict | None:
        with self._db() as c:
            r = c.execute("SELECT * FROM re_sessions WHERE id=?", (session_id,)).fetchone()
            if not r:
                return None
            out = dict(r)
            out["report"] = json.loads(out.pop("report_json") or "{}")
            out["sources"] = [dict(x) for x in c.execute(
                "SELECT url,canonical_url,title,published_date,accessed_at,source_type,content_hash,accessible,error "
                "FROM re_sources WHERE session_id=? ORDER BY id", (session_id,))]
            return out

    def list_sessions(self, limit: int = 20) -> list:
        with self._db() as c:
            return [dict(r) for r in c.execute(
                "SELECT id,question,depth,created_at,status FROM re_sessions ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (max(1, min(int(limit), 200)),))]

    def source_text(self, session_id: str, url: str) -> str | None:
        with self._db() as c:
            r = c.execute("SELECT text FROM re_sources WHERE session_id=? AND canonical_url=?",
                          (session_id, canonical_url(url))).fetchone()
            return r["text"] if r else None

    def reliability(self, domain: str) -> dict | None:
        with self._db() as c:
            r = c.execute("SELECT * FROM re_reliability WHERE domain=?", (domain,)).fetchone()
            return dict(r) if r else None

    def find_related(self, question: str, limit: int = 3, exclude: str | None = None) -> list:
        """Earlier sessions on a similar question: term overlap, and cosine similarity when embeddings are enabled."""
        q = content_terms(question)
        with self._db() as c:
            rows = c.execute("SELECT id,question,created_at FROM re_sessions").fetchall()
            scored = []
            for r in rows:
                if r["id"] == exclude:
                    continue
                score = jaccard(q, content_terms(r["question"]))
                if score > 0:
                    scored.append((score, r))
            if self.embed_fn:
                try:
                    qv = list(self.embed_fn(question))
                except Exception:
                    qv = None
                if qv:
                    best: dict = {}
                    for e in c.execute("SELECT session_id,vec,dim FROM re_embeddings WHERE kind='claim'"):
                        if e["session_id"] != exclude and e["dim"] == len(qv):
                            v = array.array("f")
                            v.frombytes(e["vec"])
                            best[e["session_id"]] = max(best.get(e["session_id"], 0.0), _cos(qv, v))
                    byid = {r["id"]: r for r in rows}
                    for sid, sc in best.items():
                        if sc >= 0.6 and sid in byid:
                            scored.append((sc, byid[sid]))
            seen, out = set(), []
            for score, r in sorted(scored, key=lambda t: -t[0]):
                if score >= 0.3 and r["id"] not in seen:
                    seen.add(r["id"])
                    out.append({"session_id": r["id"], "question": r["question"], "created_at": r["created_at"],
                                "similarity": round(score, 2)})
            return out[:limit]

    # ------------------------------------------------------------------ async wrappers
    async def asave(self, *a, **kw):
        return await asyncio.to_thread(self.save_session, *a, **kw)

    async def arelated(self, *a, **kw):
        return await asyncio.to_thread(self.find_related, *a, **kw)

    async def aget(self, *a, **kw):
        return await asyncio.to_thread(self.get_session, *a, **kw)

    async def alist(self, *a, **kw):
        return await asyncio.to_thread(self.list_sessions, *a, **kw)
