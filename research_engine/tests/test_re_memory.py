import asyncio
import sqlite3

from research_engine.memory import LATEST, MIGRATIONS, ResearchMemory
from research_engine.schemas import (ClaimRecord, EvidenceItem, EvidenceState, Gap, ResearchPlan, ResearchReport,
                                     SourceRecord)
from research_engine.textutil import canonical_url


def make(q="What is the adoption rate of widgets?"):
    s = SourceRecord(url="https://www.nih.gov/a", canonical_url=canonical_url("https://www.nih.gov/a"), title="A", text="body text")
    c = ClaimRecord(text="Rate was 42%.", normalized="rate", state=EvidenceState.VERIFIED, confidence=0.8,
                    evidence=[EvidenceItem(source_url=s.url, quote="Rate was 42%.")])
    r = ResearchReport(question=q, depth="standard", plan=ResearchPlan(intent="x"), claims=[c], gaps=[Gap("stale", "d", "Rate was 42%.")],
                       assessments={s.canonical_url: {"tier": "official", "score": 0.88}}, markdown="# md")
    return r, [s]


def test_roundtrip_persistence_across_instances(tmp_path):
    db = str(tmp_path / "m.db")
    r, srcs = make()
    ResearchMemory(db).save_session("s1", r, srcs)
    m2 = ResearchMemory(db)                                  # new object, same file: data persisted
    got = m2.get_session("s1")
    assert got["question"].startswith("What is") and got["report"]["claims"][0]["state"] == "VERIFIED"
    assert got["sources"][0]["url"] == "https://www.nih.gov/a" and m2.source_text("s1", "https://nih.gov/a/") == "body text"
    assert m2.list_sessions()[0]["id"] == "s1"
    rel = m2.reliability("nih.gov")
    assert rel["n_seen"] == 1 and rel["n_supporting"] == 1 and rel["tier"] == "official"


def test_resave_replaces_and_delete_cascades(tmp_path):
    m = ResearchMemory(str(tmp_path / "m.db"))
    r, s = make()
    m.save_session("s1", r, s)
    m.save_session("s1", r, s)
    with m._db() as c:
        assert c.execute("SELECT COUNT(*) FROM re_claims").fetchone()[0] == 1
    assert m.delete_session("s1") and m.get_session("s1") is None
    with m._db() as c:
        assert c.execute("SELECT COUNT(*) FROM re_sources").fetchone()[0] == 0


def test_migration_from_v1_keeps_existing_data(tmp_path):
    db = str(tmp_path / "old.db")
    con = sqlite3.connect(db)
    for stmt in filter(None, (x.strip() for x in MIGRATIONS[1].split(";"))):
        con.execute(stmt)
    con.execute("CREATE TABLE re_meta(key TEXT PRIMARY KEY, value TEXT)")
    con.execute("INSERT INTO re_meta VALUES('schema_version','1')")
    con.execute("INSERT INTO re_sessions VALUES('old','old question about widgets','standard','2025-01-01',NULL,'{}','m')")
    con.commit(); con.close()
    m = ResearchMemory(db)
    assert m.version() == LATEST and m.get_session("old")["question"].startswith("old question")
    with m._db() as c:
        assert c.execute("SELECT name FROM sqlite_master WHERE name='re_gaps'").fetchone()


def test_find_related_and_isolation(tmp_path):
    m = ResearchMemory(str(tmp_path / "m.db"))
    r, s = make("What is the adoption rate of widgets worldwide?")
    m.save_session("a", r, s)
    assert m.find_related("widget adoption rate globally")[0]["session_id"] == "a"
    assert m.find_related("history of the roman empire") == []
    assert m.find_related("widget adoption rate", exclude="a") == []
    with m._db() as c:
        names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
    assert all(n.startswith("re_") for n in names if not n.startswith("sqlite_"))


def test_embeddings_optional_and_async_wrappers(tmp_path):
    vocab = ["widget", "adoption", "rate", "roman"]
    emb = lambda t: [float(w in t.lower()) for w in vocab]
    m = ResearchMemory(str(tmp_path / "v.db"), embed_fn=emb)
    r, s = make()
    asyncio.run(m.asave("a", r, s))
    assert asyncio.run(m.arelated("widget rate", exclude=None))
    assert asyncio.run(m.aget("a")) and asyncio.run(m.alist())
    bad = ResearchMemory(str(tmp_path / "b.db"), embed_fn=lambda t: 1 / 0)       # a failing embedder never breaks saving
    bad.save_session("a", r, s)
    assert bad.get_session("a")


def test_in_memory_mode():
    m = ResearchMemory("")
    r, s = make()
    m.save_session("x", r, s)
    assert m.get_session("x")
