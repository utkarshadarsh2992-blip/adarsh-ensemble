"""Standard mode: a configured Groq-only model chain that researches by itself.

Only Groq models are ever called, with the user's Groq keys in slot order (GROQ_API_KEY, GROQ_API_KEY_2, GROQ_API_KEY_3).
A key is switched when it hits its limit (429), needs credits / is rejected (401/402/403) or the server fails
(5xx, timeouts, network). No other provider is used: if every Groq key is out, the user gets a clear message.

The model gets two tools in the same request (Groq allows built-in + local tools together on GPT-OSS):
  * `browser_search`  - Groq's built-in web search, run on Groq's side (fast, nothing to execute here).
                        Settings > Built-in web search can switch it off (`web=False`).
  * `wikipedia_search` - a local function tool; we query the Wikipedia API and send the extracts back.
                        Always offered when tools are on, also with web search off.
gpt-oss has no parallel tool calls, so tool calls come one per round; at most MAX_TOOL_ROUNDS local rounds.
Docs: https://console.groq.com/docs/browser-search , https://console.groq.com/docs/tool-use/built-in-tools
"""
from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from dataclasses import replace
from datetime import datetime, timezone

import httpx

import config
import health
import research
import sources as source_research
from llm import _est_tokens, _json, _messages_for_provider, _rate_info, _sem, make_client
from standard_sources import TurnSources

MODEL_LABEL = "gpt-oss-120b"
MAX_TOOL_ROUNDS = 3
MAX_RESPONSE_PARTS = 4
PARTIAL_NOTE = "*Sir, jawab adhura raha. Continue karke baaki hissa le sakte hain.*"
WIKI_RESULTS = 3
WIKI_CHARS = 1200
EVIDENCE_CHARS = 900   # per source: snippet kept for the fact-check (truth.py)
EVIDENCE_ITEMS = 6
BROWSER_TOOL = {"type": "browser_search"}
WIKI_TOOL = {
    "type": "function",
    "function": {
        "name": "wikipedia_search",
        "description": (
            "Search English Wikipedia and return the intro of the best matching articles. Use it for stable facts: "
            "people, places, history, science, definitions, organisations. Use browser_search for news, prices, "
            "scores, releases or anything that changes often."
        ),
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Short search terms, e.g. 'Chandrayaan-3'"}},
            "required": ["query"],
        },
    },
}
# A 400 on a tool combination steps down to the next set on the same key. Wikipedia comes before web-only
# because the user wants Wikipedia research to keep working whatever happens to built-in search.
TOOL_SETS = ([BROWSER_TOOL, WIKI_TOOL], [WIKI_TOOL], [BROWSER_TOOL], [])
TOOL_SETS_NO_WEB = ([WIKI_TOOL], [])  # Settings > Built-in web search: off
_HINT_TAIL = (
    "Search only when it really helps; answer simple or personal questions directly. "
    "Never put the user's private details (names, numbers, notes, reminders) into a search query. "
    "If a numbered [S#] source block is supplied, cite only an ID whose source directly supports that claim; "
    "otherwise do not use [S#]. Never invent source IDs, publishers, authors, titles, DOIs or URLs, and do not create "
    "a separate bibliography."
)
RESEARCH_HINT = (
    "You can research: use wikipedia_search for stable facts and browser_search for current or fast-changing facts. "
    + _HINT_TAIL
)
RESEARCH_HINT_NO_WEB = (
    "You can research with wikipedia_search (stable facts). Live web search is switched off by the user, so for "
    "very recent news, prices or scores say briefly that live web search is off in Settings. " + _HINT_TAIL
)

# The owner-managed self-hosted Qwen aliases are deliberately handled here rather than by the
# normal provider chain: a selected Qwen alias is exact, and must never silently become Gemini,
# OpenRouter, or a different Qwen model.  The config agent supplies OWN_QWEN_LABELS; the provider
# check keeps this code compatible while that config is being applied.
QWEN_PROVIDERS = frozenset({"qwen27", "qwen35"})
QWEN_TOOL_ROUNDS = 3
QWEN_MAX_TOOL_CALLS_PER_ROUND = 2
QWEN_FINAL_RESERVE_S = 15.0
QWEN_HELPER_MAX_S = 60.0
QWEN_SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "research_web",
        "description": (
            "Search public web sources for this question. Use only when evidence would improve the answer; "
            "the app will return bounded source excerpts with clickable metadata. Do not search private history, "
            "source code, API keys, or anything supplied only as hidden context."
        ),
        "parameters": {
            "type": "object",
            "properties": {"query": {"type": "string", "description": "Short public search query"}},
            "required": ["query"],
        },
    },
}
_PRIVATE_QUERY = re.compile(
    r"<ADARSH_PRIVATE_CONTEXT>|\[private|private history|source code|api[_ -]?key|bearer\s+|"
    r"\b(?:password|passcode|secret|access[_ -]?token|refresh[_ -]?token)\b|\bpin\s*[:=]\s*\d+|"
    r"(?:sk-|gsk_|nvapi-|AIza)[A-Za-z0-9._~+/=-]+|```|/home/|/tmp/",
    re.I,
)
_QUERY_CONTEXT = re.compile(
    r"\n\s*(?:\[|<ADARSH_DATA_|<ADARSH_PRIVATE_CONTEXT>|<turn-sources\b|"
    r"\[TURN SOURCES\b|\[Earlier in this chat\b)", re.I,
)
_QUERY_CODE = re.compile(
    r"(?:^|\n)\s*(?:import\s+[\w.]+|from\s+[\w.]+\s+import\b|def\s+\w+\s*\(|class\s+\w+\s*[:(])|"
    r"\b(?:SELECT\s+.+?\s+FROM\b|INSERT\s+INTO\b|DELETE\s+FROM\b|curl\s+(?:-\S+\s+)*https?://)|"
    r"(?:^|\s)(?:[A-Za-z_][A-Za-z0-9_]*\s*=\s*|[{[]\s*[\"']?[A-Za-z_][A-Za-z0-9_-]*[\"']?\s*:)|"
    r"(?:BEGIN (?:RSA|OPENSSH|PRIVATE) KEY|-----BEGIN)", re.I,
)


def _is_qwen_spec(spec: config.ModelSpec | None) -> bool:
    if spec is None:
        return False
    provider = config.OWN_QWEN_PROVIDER_BY_LABEL.get(config.base_label(str(spec.label)))
    return bool(provider and spec.provider == provider and spec.model == config.OWN_QWEN_MODELS[provider])


def _provider_disabled(provider: str) -> bool:
    disabled = getattr(config, "DISABLED_PROVIDERS", frozenset()) or frozenset()
    return str(provider) in {str(x) for x in disabled}


def _groq_helper_enabled() -> bool:
    disabled = getattr(config, "DISABLED_LABELS", frozenset()) or frozenset()
    spec = config.REGISTRY.get(MODEL_LABEL)
    return (MODEL_LABEL not in disabled and not _provider_disabled("groq") and spec is not None
            and spec.provider == "groq" and spec.model == "openai/gpt-oss-120b")


def research_hint(web: bool = True) -> str:
    return RESEARCH_HINT if web else RESEARCH_HINT_NO_WEB


_LIVE_QUESTION = re.compile(
    r"<\s*(?:news|pattern)\b|\b(?:latest|newest|today|yesterday|recently|breaking news|"
    r"up.to.date|price|prices|pricing|weather|live score)\b|"
    r"\bcurrent\s+(?:ai\s+|llm\s+)?(?:version|release|news|price|status|president|model|rate)\b|"
    r"ताज़ा|ताजा|वर्तमान|मौसम", re.I
)
_NOW_WORD = re.compile(r"\b(?:aaj|abhi|filhal|now|currently)\b|आज|अभी", re.I)
_NOW_TOPIC = re.compile(r"\b(?:models?|news|khabar|prices?|weather|mausam|status|updates?|scores?|"
                        r"launch|stocks?|shares?|kaun|kahan|kahaan|president|rates?)\b|"
                        r"मॉडल|खबर|दाम|कीमत|समाचार|कहाँ|स्थिति|स्कोर", re.I)


def needs_live_research(question: str) -> bool:
    question = str(question or "")
    return bool(_LIVE_QUESTION.search(question) or (_NOW_WORD.search(question) and _NOW_TOPIC.search(question)))


def _freshness_note(question: str, tools: bool, web: bool) -> str:
    today = datetime.now(timezone.utc).date().isoformat()
    note = (f"Current calendar date (UTC): {today}. The clock is not evidence that facts are up to date. "
            "Do not invent a training cutoff or put 'data updated to 2024' (or any year) above the answer. "
            "Training memory and sources retrieved in this turn are different. Check publication dates and direct "
            "support before presenting a current claim; do not call a result verified merely because it was fetched. ")
    if tools and needs_live_research(question):
        note += ("This question needs live information. Search before answering, in BOTH short and deep styles; "
                 "do not substitute an old remembered answer or a cutoff disclaimer for doing the search. "
                 if tools and web else
                 "Live research is unavailable for this turn. Say you cannot verify the current answer; do not guess. ")
    return note


def _public_question(messages: list[dict]) -> str:
    # Older direct callers may not supply an explicit public question. Never search their appended context.
    text = next((str(m.get("content") or "") for m in reversed(messages) if m.get("role") == "user"), "")
    return re.split(r"\n\n(?:\[|<ADARSH_DATA_)", text, maxsplit=1)[0].strip()[:2000]


def _live_unavailable(tools: bool, web: bool) -> str:
    reason = "Is turn mein relevant live source nahi mila" if tools and web else "Is turn mein live web research off hai"
    return (f"Sir, {reason}, isliye latest jaankari verify nahi kar paaya. "
            "Purane training data ko current update bata kar jawab nahi dunga. Dobara search karein ya official source ka link bhejein.")


def _continuation_messages(original: list[dict], pool: TurnSources, tail: str) -> list[dict]:
    """Do not replay all full answer parts into the next TPM-limited request."""
    msgs = [dict(m) for m in original]
    for msg in msgs:
        if msg.get("role") == "user":
            msg["content"] = str(msg.get("content") or "").rsplit("\n\n[TURN SOURCES —", 1)[0]
    msgs.append({"role": "assistant", "content": tail[-2500:]})
    msgs.append({"role": "user", "content": "Previous answer tail only is shown to keep context bounded. "
                 "Continue from exactly where it stopped, without repeating the answer. Finish the requested parts."
                 + pool.block()})
    return msgs


_CITE_RE = re.compile(r"\u3010[^\u3011]{0,60}\u3011")  # 【1†L3-L9】 markers from browser_search
_THINK_RE = re.compile(r"<think>.*?(?:</think>|$)", re.DOTALL)


class StandardError(Exception):
    """No Groq key could answer. `message` is shown to the user as is (Hinglish)."""


def _standard_chain_labels() -> tuple[str, ...]:
    labels = getattr(config, "STANDARD_CHAIN_LABELS", (MODEL_LABEL,)) or (MODEL_LABEL,)
    labels = (labels,) if isinstance(labels, str) else tuple(labels)
    disabled = getattr(config, "DISABLED_LABELS", frozenset()) or frozenset()
    enabled = tuple(label for label in labels if config.base_label(str(label)) not in disabled) or labels
    # Standard never falls back to another model: only the primary answers, with the full time budget.
    return enabled[:1]


def _base_spec(label: str | None = None, *, allow_other: bool = False) -> config.ModelSpec:
    """Base Standard model, defaulting to the configured primary; a used label may include a key slot."""
    label = label or (_standard_chain_labels() or (MODEL_LABEL,))[0]
    _, sep, tail = str(label).rpartition("#")
    slot = int(tail) if sep and tail.isdigit() else 0
    base_label = config.base_label(str(label))
    spec = config.REGISTRY.get(base_label)
    if spec is None or (spec.provider != "groq" and not allow_other and
                         not getattr(config, "STANDARD_OTHER_PROVIDERS", False) and not _is_qwen_spec(spec)):
        raise StandardError(f"Standard chain model {base_label!r} is not a configured Groq model.")
    if slot:
        spec = config.keyed(spec, slot)
    return replace(spec, role="standard", fallbacks=())


def clean(text: str) -> str:
    text = _THINK_RE.sub("", text or "")
    text = _CITE_RE.sub("", text)
    text = re.sub(r"[ \t]+([.,;:!?])", r"\1", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def _client() -> httpx.AsyncClient:
    return make_client()


async def _wikipedia(client: httpx.AsyncClient, query: str) -> tuple[str, list[dict]]:
    query = " ".join(str(query or "").split())[:200]
    if not query:
        return json.dumps({"error": "empty query"}), []
    try:
        hits = await research._wikipedia(client, query, WIKI_RESULTS, WIKI_CHARS)
    except Exception:  # research helpers already swallow HTTP errors; this is belt and braces
        hits = []
    if not hits:
        return json.dumps({"query": query, "results": [], "note": "No Wikipedia article found."}), []
    rows = [{"title": h.get("title", "").removeprefix("Wikipedia: "), "url": h.get("url", ""), "extract": h.get("text", "")}
            for h in hits[:WIKI_RESULTS]]
    return json.dumps({"query": query, "results": rows}, ensure_ascii=False), [
        {"title": "Wikipedia: " + r["title"], "url": r["url"], "text": str(r["extract"] or "")[:EVIDENCE_CHARS]}
        for r in rows if r["url"]]


def _browser_sources(msg: dict) -> tuple[int, list[dict]]:
    """How many built-in searches ran, and the pages they returned (Groq puts them in message.executed_tools).
    Each page keeps a short snippet of what the model read ("text"): the fact-check compares the answer with it."""
    n, out = 0, []
    for t in msg.get("executed_tools") or []:
        if not isinstance(t, dict):
            continue
        n += 1
        args = t.get("arguments") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {"query": args}
        query = ""
        if isinstance(args, dict):
            value = args.get("query") or args.get("queries") or args.get("search_query") or ""
            query = " ".join(str(q) for q in value)[:200] if isinstance(value, list) else str(value)[:200]
        res = (t.get("search_results") or {}).get("results") if isinstance(t.get("search_results"), dict) else None
        for r in res or []:
            if isinstance(r, dict) and str(r.get("url", "")).startswith("https://"):
                snippet = " ".join(str(r.get("content") or r.get("snippet") or "").split())[:EVIDENCE_CHARS]
                out.append({"title": str(r.get("title") or r["url"])[:120], "url": str(r["url"])[:500],
                            "text": snippet, "_query": query})
    return n, out


def _split_evidence(sources: list[dict]) -> tuple[list[dict], list[dict]]:
    """Unique sources (title + url, for the Sources block) and the evidence snippets (for truth.check)."""
    seen, uniq, evidence = set(), [], []
    for s in sources:
        if s["url"] in seen:
            continue
        seen.add(s["url"])
        uniq.append({"title": s["title"], "url": s["url"]})
        if s.get("text"):
            evidence.append({"title": s["title"], "url": s["url"], "text": s["text"]})
    return uniq[:6], evidence[:EVIDENCE_ITEMS]


async def _answer_one(messages: list[dict], *, model_label: str = MODEL_LABEL, selected_model: bool = False,
                      tools: bool = True, web: bool = True,
                      max_tokens: int | None = None, effort: str = "low", temperature: float = 0.6,
                      budget: float | None = None, supplied_sources: list[dict] | None = None,
                      source_pool: TurnSources | None = None, public_question: str = "") -> dict:
    """Run the Groq-only agent. Returns {"text", "used", "searches", "wiki", "sources", "evidence", "secs"};
    evidence = short snippets of what the tools returned (for truth.check);
    raises StandardError when no Groq key could answer. `web=False` keeps Wikipedia but never sends browser_search."""
    base = _base_spec(model_label, allow_other=selected_model)
    public_question = public_question or _public_question(messages)
    source_pool = source_pool or TurnSources(public_question)
    live_required = tools and needs_live_research(public_question)
    if base.provider != "groq":
        return await _answer_other(base, messages, max_tokens=max_tokens, temperature=temperature, budget=budget,
                                   supplied_sources=supplied_sources, tools=tools, web=web,
                                   source_pool=source_pool, public_question=public_question,
                                   strict_single=selected_model)
    prov = config.PROVIDERS["groq"]
    slots = prov.slots()
    if not slots:
        raise StandardError("Standard mode sirf Groq se chalta hai: Settings > API keys mein kam se kam ek Groq key daalo.")
    t0 = time.monotonic()
    mode_budget = config.mode_timeout("standard")
    budget = mode_budget if budget is None else min(float(budget), mode_budget)
    deadline = t0 + budget
    msgs = [dict(m) for m in messages]
    reasons: dict[str, str] = {}
    searches, wiki_queries, sources = 0, [], list(supplied_sources or [])
    tool_sets = TOOL_SETS if web else TOOL_SETS_NO_WEB
    tool_idx = 0 if tools else len(tool_sets) - 1
    rounds, forced = 0, False
    response_parts: list[str] = []
    continuation_parts = 0
    live_retry = False
    last_answer_spec = base

    def finish_result(incomplete: bool = False) -> dict:
        secs = time.monotonic() - t0
        answer_text = clean("\n\n".join(response_parts))
        if live_required and not source_pool.has_live_text():
            answer_text = _live_unavailable(tools, web)
        elif incomplete:
            answer_text += "\n\n" + PARTIAL_NOTE
        answer_text, uniq = source_pool.finish(answer_text)
        health.trace_add(base, last_answer_spec, True, messages=messages, output=answer_text, secs=secs)
        return {"text": answer_text, "used": last_answer_spec.label, "searches": searches, "wiki": wiki_queries,
                "sources": uniq, "evidence": source_pool.evidence(), "secs": round(secs, 1), "incomplete": incomplete,
                "freshness": {"requested": live_required, "status": "sources-retrieved" if source_pool.has_live_text()
                              else ("unavailable" if live_required else "not-requested")}}

    async with _client() as client:
        for slot in slots:
            spec = config.keyed(base, slot)
            ok, why = health.available(spec)
            if not ok:
                reasons[spec.label] = why
                continue
            api_key = prov.key(slot)
            headers = {"Authorization": f"Bearer {api_key}"}
            switch_key = False
            while not switch_key:
                left = deadline - time.monotonic()
                if left < 3:
                    reasons[spec.label] = "time budget used up"
                    break
                remote_extra = (getattr(config, "REMOTE_MODEL_EXTRAS", {}) or {}).get(spec.label, {})
                payload = {"model": spec.model, "messages": msgs,
                           "reasoning_effort": remote_extra.get("reasoning_effort", effort),
                           "temperature": temperature}
                if remote_extra.get("reasoning_format") in ("hidden", "raw", "parsed"):
                    payload["reasoning_format"] = remote_extra["reasoning_format"]
                tool_list = tool_sets[tool_idx] if rounds < MAX_TOOL_ROUNDS else []
                if tool_list:
                    payload["tools"] = tool_list  # tool_choice left at Groq's default ("auto")
                rpm, tpm = config.rpm_limit(spec), config.tpm_limit(spec)
                reservation_id = uuid.uuid4().hex
                api_key = prov.key(slot)
                account_snapshot = {name: prov._need(name, slot) for name in prov.needs}
                accounting_context = health.capture_request_context(spec, api_key, account_snapshot)
                reservation_key = health.request_window_key(spec, accounting_context)
                reserved = False
                request_noted = False
                def close_reservation(actual_tokens: int | None = None) -> None:
                    nonlocal reserved
                    if not reserved:
                        return
                    if request_noted:
                        health.settle_slot(reservation_key, reservation_id, 0 if actual_tokens is None else actual_tokens)
                    else:
                        health.cancel_reservation(reservation_key, reservation_id)
                    health.finish_reservation(reservation_id)
                    reserved = False

                if rpm or tpm:
                    prompt_tokens = _est_tokens(msgs)
                    guard = int(tpm * 0.9) if tpm else 0
                    if tpm and prompt_tokens >= guard:
                        reasons[spec.label] = (f"single request too big (prompt ~{prompt_tokens} tokens, "
                                               f"Groq guard {guard}/{tpm} tokens/min)")
                        break
                    # TPM preflight reserves known prompt usage only; actual completion
                    # usage is recorded from the provider response after the request.
                    need = prompt_tokens
                    if tpm:
                        need = min(need, guard)
                    got, wait = health.reserve_slot(reservation_key, rpm, int(tpm * 0.9), need,
                                                    min(getattr(config, "STANDARD_RL_MAX_WAIT_S", 60.0),
                                                        max(0.0, left - 5)),
                                                    reservation_id=reservation_id,
                                                    accounting_context=accounting_context)
                    if not got:
                        used_req, used_tok = health._minute(reservation_key, time.time())
                        limits = []
                        if rpm:
                            limits.append(f"{used_req}/{rpm} requests")
                        if tpm:
                            limits.append(f"{used_tok}/{int(tpm * 0.9)} tokens")
                        detail = ", ".join(limits) or "last 60s"
                        wait_note = f"; free in {int(wait + 0.999)}s" if wait else ""
                        reasons[spec.label] = (f"Groq key {slot} ka 60s token/request window full "
                                               f"(last 60s: {detail}{wait_note})")
                        break
                    reserved = True
                    if wait:
                        try:
                            await asyncio.sleep(wait)
                        except BaseException:
                            health.cancel_reservation(reservation_key, reservation_id)
                            raise
                try:
                    async with _sem("groq"):
                        remaining = deadline - time.monotonic()
                        if remaining <= 0:
                            reasons[spec.label] = "time budget used up"
                            close_reservation()
                            break
                        attempt_timeout = max(0.001, min(config.model_timeout(spec), remaining))
                        health.note_request(spec, accounting_context)
                        request_noted = True
                        async with asyncio.timeout(attempt_timeout):
                            r = await client.post(f"{prov.url_for(slot)}/chat/completions", json=payload,
                                                  headers=headers, timeout=attempt_timeout)
                except (httpx.HTTPError, TimeoutError) as e:
                    close_reservation()
                    health.provider_error("groq", slot)
                    health.fail(spec, 30)
                    reasons[spec.label] = ("request deadline exceeded" if isinstance(e, TimeoutError)
                                           else f"network error: {type(e).__name__}")
                    break  # server down / unreachable: next key
                except BaseException:
                    close_reservation()
                    raise
                data = _json(r)
                code = r.status_code
                actual_tokens = None
                if code == 200 and isinstance(data, dict) and data.get("choices"):
                    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
                    value = usage.get("total_tokens")
                    if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0:
                        actual_tokens = int(value)
                close_reservation(actual_tokens)
                if code == 200:
                    try:
                        choice = data["choices"][0]
                        msg = choice.get("message") or {}
                        finish = choice.get("finish_reason")
                    except (KeyError, IndexError, TypeError, AttributeError):
                        health.fail(spec, 30)
                        reasons[spec.label] = "malformed response"
                        break
                    n, found = _browser_sources(msg)
                    searches += n
                    sources += found
                    # Browser's native citations are not assumed to be our S IDs. Read rows share the pool,
                    # but only IDs explicitly supplied in our prompt/tool output can resolve inline [S#].
                    browser_rows = source_pool.add(found, live=True, native_read=True)
                    calls = msg.get("tool_calls") or []
                    if calls and tools and rounds < MAX_TOOL_ROUNDS:
                        rounds += 1
                        msgs.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
                        for c in calls:
                            fn = (c.get("function") or {}) if isinstance(c, dict) else {}
                            try:
                                args = json.loads(fn.get("arguments") or "{}")
                            except (TypeError, ValueError):
                                args = {}
                            if fn.get("name") == "wikipedia_search":
                                q = str((args or {}).get("query") or "")
                                wiki_queries.append(q[:80])
                                out, found = await _wikipedia(client, q)
                                sources += found
                                admitted = source_pool.add(found, query=q)
                                out = json.dumps({"query": q, "results": []}, ensure_ascii=False) + source_pool.block(admitted)
                            else:
                                out = json.dumps({"error": f"unknown tool {fn.get('name')!r}"})
                            msgs.append({"role": "tool", "tool_call_id": str(c.get("id") or ""), "content": out})
                        if browser_rows:
                            msgs.append({"role": "user", "content": "Browser sources for this turn:" + source_pool.block(browser_rows)})
                        continue
                    text = clean(msg.get("content") or "")
                    # Strip guesses against IDs not yet supplied before a later context block makes those IDs visible.
                    text = source_pool.finish(text)[0]
                    if text:
                        last_answer_spec = spec
                    if (text and live_required and tools and web and not source_pool.has_live_text()
                            and not live_retry and any(t.get("type") == "browser_search" for t in tool_list)):
                        # Short style must not silently accept a memory-only first draft. One bounded retry,
                        # same primary model/key/time/quota accounting; never another model/provider.
                        live_retry = True
                        msgs.append({"role": "assistant", "content": text})
                        msgs.append({"role": "user", "content": "Latest answer abhi verify nahi hua. Use browser_search now "
                                     "for the original question and check relevant dated sources before answering. "
                                     "If no relevant live evidence is available, say so, without a remembered latest answer."
                                     + source_pool.block(browser_rows)})
                        continue
                    if text and finish == "length" and continuation_parts < MAX_RESPONSE_PARTS:
                        response_parts.append(text)
                        continuation_parts += 1
                        msgs = _continuation_messages(messages, source_pool, text)
                        continue
                    if not text:
                        if calls and not forced:  # tool rounds used up but the model still wants tools: once more, no tools
                            forced, rounds = True, MAX_TOOL_ROUNDS
                            msgs.append({"role": "user", "content": "Ab bina tools ke seedha jawab do."})
                            continue
                        health.fail(spec, 15)
                        reasons[spec.label] = "empty answer"
                        break
                    response_parts.append(text)
                    usage = data.get("usage") or {}
                    health.success(spec, int(usage.get("total_tokens") or (_est_tokens(msgs) + len(text) // 3)))
                    return finish_result(incomplete=finish == "length")
                if code == 429:
                    wait, daily = _rate_info(r, data)
                    health.rate_limited(spec, wait, daily)
                    reasons[spec.label] = "rate limited" + (" (daily quota)" if daily else "")
                    break
                if code in (401, 402, 403):
                    health.cooldown_key(spec, 3600)
                    reasons[spec.label] = {401: "auth failed", 402: "credits required", 403: "forbidden"}[code]
                    break
                if code == 404:
                    health.cooldown(spec, 6 * 3600)
                    reasons[spec.label] = "model not found"
                    raise StandardError("Groq par gpt-oss-120b abhi mil nahi raha (HTTP 404). Thodi der baad try karo.")
                if code in (400, 413, 422):
                    if tool_idx < len(tool_sets) - 1:
                        tool_idx += 1  # this tool combination was refused: same key, fewer tools
                        continue
                    health.fail(spec, 60)
                    reasons[spec.label] = f"bad request (HTTP {code})"
                    break
                health.provider_error("groq", slot)  # exhaust configured Groq keys before the provider breaker opens
                health.fail(spec, 30)
                reasons[spec.label] = f"HTTP {code}"
                break
    if response_parts:
        return finish_result(incomplete=True)
    health.trace_add(base, base, False, messages=messages, secs=time.monotonic() - t0, skips=reasons)
    detail = "; ".join(f"key {k.split('#')[1] if '#' in k else '1'}: {v}" for k, v in reasons.items())
    raise StandardError("Sir, Groq ki teeno keys se jawab nahi aaya" + (f" ({detail})" if detail else "") +
                        ". Standard mode sirf Groq use karta hai; thodi der baad try karo ya Settings mein aur Groq key daalo.")


def _safe_public_query(query: str, public_question: str) -> str:
    """Keep model-created searches on the public-question side of the provider boundary."""
    def candidate(value: object) -> str:
        # Split before whitespace normalization: flattening first can turn a source/history boundary
        # into ordinary query text and leak it to the public search provider.
        text = _QUERY_CONTEXT.split(str(value or ""), maxsplit=1)[0].strip()
        if not text or _PRIVATE_QUERY.search(text) or _QUERY_CODE.search(text) or len(text) > 500:
            return ""
        return " ".join(text.split()).strip()[:200]

    safe_query = candidate(query)
    if safe_query:
        return safe_query
    # A rejected model query may fall back to the explicit public question, but that fallback
    # must pass exactly the same checks. Unsafe/private turns fail closed rather than being sent.
    return candidate(public_question)


def _evidence_rows(result: dict) -> list[dict]:
    """Turn a helper result into only retrieved evidence; helper prose is intentionally ignored."""
    evidence = result.get("evidence") if isinstance(result, dict) else []
    sources = result.get("sources") if isinstance(result, dict) else []
    by_url = {str(s.get("url")): s for s in sources or [] if isinstance(s, dict)}
    rows = []
    for item in evidence or []:
        if not isinstance(item, dict) or not str(item.get("url", "")).startswith("https://"):
            continue
        meta = by_url.get(str(item.get("url")), {})
        rows.append({"title": str(item.get("title") or meta.get("title") or item["url"])[:160],
                     "url": str(item["url"])[:500], "text": str(item.get("text") or "")[:EVIDENCE_CHARS]})
    return rows


async def _groq_research_helper(query: str, *, source_pool: TurnSources, budget: float | None,
                                require_browser: bool = False) -> list[dict]:
    """Use pinned Groq gpt-oss-120b only as a browser-search evidence retriever.

    The returned rows are source excerpts, never the helper's prose answer.  The explicit model label and
    selected_model=True are important: no Groq alias/provider fallback is permitted for this helper.
    """
    if not _groq_helper_enabled():
        return []
    helper_pool = TurnSources(query)
    prompt = [
        {"role": "system", "content": (
            "You are a retrieval-only helper. Use browser_search for the public query, then return a compact "
            "evidence note with direct source facts. Do not answer from memory, do not include private context, "
            "and do not provide a general assistant answer."
        )},
        {"role": "user", "content": "Public query: " + query},
    ]
    try:
        result = await _answer_one(prompt, model_label=MODEL_LABEL, selected_model=True, tools=True, web=True,
                                   max_tokens=700, effort="low", temperature=0.0, budget=budget,
                                   source_pool=helper_pool, public_question=query)
    except (StandardError, asyncio.TimeoutError, httpx.HTTPError):
        return []
    if require_browser and not result.get("searches"):
        return []  # A remembered answer or Wikipedia-only lookup is not a browser-search result.
    return _evidence_rows(result)


async def _qwen_public_search(client: httpx.AsyncClient, query: str, *, live: bool) -> list[dict]:
    """App-mediated public lookup for a Qwen function call; no model prose is involved."""
    try:
        # Stable questions are still arbitrary public-web requests: try Tavily first, then use
        # Wikipedia as the no-key/stable fallback when Tavily is unavailable or empty.
        found = await research._tavily(client, query, 3, EVIDENCE_CHARS)
        if found:
            return found
        return await research._wikipedia(client, query, WIKI_RESULTS, WIKI_CHARS)
    except Exception:
        return []


async def _answer_qwen(base: config.ModelSpec, messages: list[dict], *, max_tokens: int, temperature: float,
                       budget: float | None, supplied_sources: list[dict] | None, tools: bool = True,
                       web: bool = True, source_pool: TurnSources | None = None, public_question: str = "") -> dict:
    """Strict OpenAI-compatible Qwen path with bounded, model-initiated app research."""
    t0 = time.monotonic()
    mode_budget = config.mode_timeout("standard")
    budget = mode_budget if budget is None else min(float(budget), mode_budget)
    deadline = t0 + float(budget)
    raw_question = public_question or _public_question(messages)
    question = _safe_public_query(raw_question, raw_question)
    source_pool = source_pool or TurnSources(question)
    # Keep direct Qwen calls behind the same provider-boundary sanitizer as llm._try_model. It
    # removes only explicitly marked private context for non-approved providers and preserves the
    # public question and source/provenance blocks.
    msgs = _messages_for_provider([dict(m) for m in messages], base.provider)
    tool_hint = (" For this selected Qwen, the only supported research function is research_web. "
                 "Earlier generic mentions of browser_search or wikipedia_search describe app internals, "
                 "not callable functions. Use research_web only for public queries when it is offered.")
    if msgs and msgs[0].get("role") == "system":
        msgs[0]["content"] = str(msgs[0].get("content") or "") + tool_hint
    else:
        msgs.insert(0, {"role": "system", "content": tool_hint.strip()})
    searches, wiki_queries, rounds, model_calls = 0, [], 0, 0
    helper_attempted = False
    forced = False
    last_spec = base
    reasons: dict[str, str] = {}
    research_enabled = bool(getattr(config, "RESEARCH_ENABLED", True))
    live_required = needs_live_research(raw_question)
    prov = config.PROVIDERS.get(base.provider)
    if prov is None or not _is_qwen_spec(base):
        raise StandardError(f"{base.label} is not an owner-managed Qwen alias.")
    if _provider_disabled(base.provider) or config.base_label(base.label) in (getattr(config, "DISABLED_LABELS", ()) or ()):
        raise StandardError(f"{base.label} is disabled.")
    slots = prov.slots()
    if not slots:
        raise StandardError(f"{base.label} ke liye self-hosted Qwen endpoint/key configured nahi hai.")

    def finish(text: str, incomplete: bool = False) -> dict:
        text = clean(text)
        if live_required and not source_pool.has_live_text():
            text = _live_unavailable(tools, web)
        elif incomplete:
            text += "\n\n" + PARTIAL_NOTE
        text, uniq = source_pool.finish(text)
        return {"text": text, "used": last_spec.label, "searches": searches, "wiki": wiki_queries,
                "sources": uniq, "evidence": source_pool.evidence(), "secs": round(time.monotonic() - t0, 1),
                "incomplete": incomplete,
                "freshness": {"requested": live_required, "status": "sources-retrieved" if source_pool.has_live_text()
                              else ("unavailable" if live_required else "not-requested")}}

    async with _client() as client:
        while time.monotonic() < deadline and model_calls < QWEN_TOOL_ROUNDS + 3:
            tool_list = [QWEN_SEARCH_TOOL] if tools and web and question and research_enabled and rounds < QWEN_TOOL_ROUNDS else []
            payload = {"model": base.model, "messages": msgs,
                       "temperature": temperature, "stream": False}
            if tool_list:
                payload["tools"] = tool_list
            response = None
            for slot in slots:
                spec = config.keyed(base, slot)
                last_spec = spec
                ok, why = health.available(spec)
                if not ok:
                    reasons[spec.label] = why
                    continue
                remaining = deadline - time.monotonic()
                if remaining <= 0.001:
                    break
                api_key = prov.key(slot)
                headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
                headers["Bypass-Tunnel-Reminder"] = "1"
                try:
                    async with _sem(base.provider):
                        health.note_request(spec, health.capture_request_context(spec, api_key, {}))
                        async with asyncio.timeout(min(config.model_timeout(spec), remaining)):
                            response = await client.post(
                                f"{prov.url_for(slot)}/chat/completions", json=payload, headers=headers,
                                timeout=min(config.model_timeout(spec), remaining), follow_redirects=False)
                except (httpx.HTTPError, TimeoutError) as exc:
                    health.provider_error(base.provider, slot)
                    health.fail(spec, 30)
                    reasons[spec.label] = type(exc).__name__
                    continue
                data = _json(response)
                if response.status_code == 200 and isinstance(data, dict) and data.get("choices"):
                    health.success(spec, int((data.get("usage") or {}).get("total_tokens") or 0))
                    break
                code = response.status_code
                reasons[spec.label] = f"HTTP {code}"
                if code == 429:
                    health.rate_limited(spec, *_rate_info(response, data))
                elif code in (401, 402, 403):
                    health.cooldown_key(spec, 3600)
                else:
                    health.fail(spec, 30)
                response = None
            if response is None or response.status_code != 200:
                raise StandardError(f"{base.label} se jawab nahi aaya (strict Qwen path): {reasons}")
            model_calls += 1
            try:
                msg = (data["choices"][0].get("message") or {})
                finish_reason = data["choices"][0].get("finish_reason")
            except (KeyError, IndexError, TypeError, AttributeError):
                raise StandardError(f"{base.label} ka malformed response.")
            raw_calls = msg.get("tool_calls") or []
            calls, call_ids = [], set()
            for i, raw_call in enumerate(raw_calls if isinstance(raw_calls, list) else []):
                row = raw_call if isinstance(raw_call, dict) else {}
                fn = row.get("function") if isinstance(row.get("function"), dict) else {}
                name = fn.get("name") if isinstance(fn.get("name"), str) and row.get("type", "function") == "function" else "invalid_tool"
                call_id = str(row.get("id") or f"qwen-call-{model_calls}-{i + 1}")
                if call_id in call_ids:
                    call_id = f"qwen-call-{model_calls}-{i + 1}"
                call_ids.add(call_id)
                arguments = fn.get("arguments")
                calls.append({"id": call_id, "type": "function", "function": {
                    "name": name, "arguments": arguments if isinstance(arguments, str) else json.dumps(arguments)}})
            if calls:
                can_execute = bool(tool_list and rounds < QWEN_TOOL_ROUNDS)
                if can_execute:
                    rounds += 1
                msgs.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": calls})
                for call_index, call in enumerate(calls):
                    call_id = (str(call.get("id") or f"qwen-call-{rounds}-{call_index + 1}")
                               if isinstance(call, dict) else f"qwen-call-{rounds}-{call_index + 1}")
                    if not can_execute:
                        error = {"error": "not executed: research tool round limit reached or tools are disabled"}
                        msgs.append({"role": "tool", "tool_call_id": call_id,
                                     "content": json.dumps(error, ensure_ascii=False)})
                        continue
                    fn = call.get("function") if isinstance(call, dict) else None
                    if not isinstance(fn, dict) or fn.get("name") != "research_web":
                        error = {"error": "not executed: unsupported tool; expected research_web"}
                        msgs.append({"role": "tool", "tool_call_id": call_id,
                                     "content": json.dumps(error, ensure_ascii=False)})
                        continue
                    raw_args = fn.get("arguments")
                    try:
                        args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
                    except (TypeError, ValueError):
                        args = None
                    if not isinstance(args, dict):
                        error = {"error": "not executed: arguments must be a JSON object"}
                        msgs.append({"role": "tool", "tool_call_id": call_id,
                                     "content": json.dumps(error, ensure_ascii=False)})
                        continue
                    raw_query = args.get("query")
                    if not isinstance(raw_query, str) or not raw_query.strip():
                        error = {"error": "not executed: query must be a non-empty string"}
                        msgs.append({"role": "tool", "tool_call_id": call_id,
                                     "content": json.dumps(error, ensure_ascii=False)})
                        continue
                    query = _safe_public_query(raw_query, question)
                    if not query:
                        error = {"error": "not executed: query failed the public-data safety checks"}
                        msgs.append({"role": "tool", "tool_call_id": call_id,
                                     "content": json.dumps(error, ensure_ascii=False)})
                        continue
                    if call_index >= QWEN_MAX_TOOL_CALLS_PER_ROUND:
                        error = {"error": "not executed: per-round research call limit reached"}
                        msgs.append({"role": "tool", "tool_call_id": call_id,
                                     "content": json.dumps(error, ensure_ascii=False)})
                        continue
                    found: list[dict] = []
                    if query and tools and web and research_enabled:
                        query_live = needs_live_research(query)
                        live_required = live_required or query_live
                        if live_required and not helper_attempted and _groq_helper_enabled():
                            helper_attempted = True
                            remaining = max(0.0, deadline - time.monotonic())
                            reserve = min(remaining, max(QWEN_FINAL_RESERVE_S,
                                                         min(config.model_timeout(base), QWEN_FINAL_RESERVE_S * 2)))
                            helper_budget = min(QWEN_HELPER_MAX_S, remaining - reserve)
                            if helper_budget > 0.1:
                                found = await _groq_research_helper(query, source_pool=source_pool,
                                                                    budget=helper_budget)
                        available = deadline - time.monotonic() - QWEN_FINAL_RESERVE_S
                        if not found and available > 0.1:
                            try:
                                async with asyncio.timeout(min(20.0, available)):
                                    found = await _qwen_public_search(client, query, live=live_required)
                            except TimeoutError:
                                found = []
                        if found:
                            searches += 1
                            # This is the exact public query the model requested; the normal topical gate is
                            # intentionally bypassed so a valid result is actually delivered back to that model.
                            # Wikipedia may be a useful stable fallback, but it is not evidence for a current claim.
                            live_evidence = (live_required and any(str(s.get("via", "web")).lower() != "wikipedia"
                                                                    for s in found))
                            admitted = source_pool.add(found, live=live_evidence, query=query, relevant=False)
                            if admitted and not any(str(s.get("via", "")).lower() == "web" for s in found):
                                wiki_queries.append(query[:80])
                        else:
                            admitted = []
                    else:
                        admitted = []
                    result = {"query": query, "results": [{"title": s.get("title"), "url": s.get("url"),
                                                               "extract": s.get("text")} for s in found]}
                    result_text = json.dumps(result, ensure_ascii=False) + source_pool.block(admitted)
                    msgs.append({"role": "tool", "tool_call_id": call_id,
                                 "content": result_text})
                continue
            text = clean(msg.get("content") or "")
            if live_required and tools and web and question and research_enabled and not source_pool.has_live_text() and not helper_attempted:
                helper_attempted = True
                remaining = max(0.0, deadline - time.monotonic())
                reserve = min(remaining, max(QWEN_FINAL_RESERVE_S,
                                             min(config.model_timeout(base), QWEN_FINAL_RESERVE_S * 2)))
                helper_budget = min(QWEN_HELPER_MAX_S, remaining - reserve)
                found = (await _groq_research_helper(question, source_pool=source_pool, budget=helper_budget)
                         if _groq_helper_enabled() and helper_budget > 0.1 else [])
                if found:
                    admitted = source_pool.add(found, live=True, native_read=True, relevant=False)
                    msgs.append({"role": "assistant", "content": text})
                    msgs.append({"role": "user", "content": "Verify the current answer using these retrieved sources. "
                                 "Rewrite the answer and cite direct support with [S#]." + source_pool.block(admitted)})
                    continue
            if text:
                return finish(text, incomplete=str(finish_reason).lower() == "length")
            if not forced:
                forced = True
                rounds = QWEN_TOOL_ROUNDS
                msgs.append({"role": "user", "content": "Ab available tools ke bina seedha jawab do."})
                continue
            break
    raise StandardError(f"{base.label} ne khaali jawab diya.")


async def _answer_other(base: config.ModelSpec, messages: list[dict], *, max_tokens: int, temperature: float,
                        budget: float | None, supplied_sources: list[dict] | None, tools: bool = True,
                        web: bool = True, source_pool: TurnSources | None = None, public_question: str = "",
                        strict_single: bool = False) -> dict:
    """Owner-managed non-Groq Standard models; Qwen gets function tools, other providers retain the old path."""
    import content_agent
    if content_agent.supports(base.label):
        return await content_agent.answer(base, messages, tools=tools, web=web, temperature=temperature,
                                          budget=budget, source_pool=source_pool,
                                          public_question=public_question)
    if _is_qwen_spec(base):
        return await _answer_qwen(base, messages, max_tokens=max_tokens, temperature=temperature, budget=budget,
                                  supplied_sources=supplied_sources, tools=tools, web=web,
                                  source_pool=source_pool, public_question=public_question)
    import llm
    t0 = time.monotonic()
    mode_budget = config.mode_timeout("standard")
    budget = mode_budget if budget is None else min(float(budget), mode_budget)
    msgs = [dict(m) for m in messages]
    sources, wiki_queries = list(supplied_sources or []), []
    user_i = next((i for i in range(len(msgs) - 1, -1, -1) if msgs[i].get("role") == "user"), None)
    question = " ".join((public_question or _public_question(msgs)).split())[:200]
    source_pool = source_pool or TurnSources(question)
    live_required = tools and needs_live_research(question)
    searches = 0
    async with _client() as client:
        if tools and question and user_i is not None:
            if live_required and web:
                found = await research._tavily(client, question, 3, EVIDENCE_CHARS)
                searches = int(bool(found))
                admitted = source_pool.add(found, live=True)
            elif not live_required:
                _, found = await _wikipedia(client, question)
                admitted = source_pool.add(found)
                if admitted:
                    wiki_queries.append(question[:80])
            else:
                found, admitted = [], []
            if found:
                sources += found
                msgs[user_i]["content"] = str(msgs[user_i].get("content") or "") + source_pool.block(admitted)
        try:
            remaining = max(0.001, budget - (time.monotonic() - t0))
            if strict_single:
                result = await llm.chat_single(client, replace(base, fallbacks=()), msgs,
                                               temperature=temperature, max_tokens=None,
                                               budget=remaining, include_reasoning=False)
                text = result.get("text", "") if isinstance(result, dict) else result
            else:
                text = await llm.chat(client, replace(base, fallbacks=()), msgs, temperature=temperature,
                                      max_tokens=None, budget=max(5.0, remaining), timeout=None)
        except llm.LLMError as exc:
            raise StandardError(f"{base.label} ({base.provider}) se jawab nahi aaya: {str(exc)[:200]}") from exc
    text = clean(text)
    if not text:
        raise StandardError(f"{base.label} ({base.provider}) ne khaali jawab diya.")
    if live_required and not source_pool.has_live_text():
        text = _live_unavailable(tools, web)
    text, uniq = source_pool.finish(text)
    return {"text": text, "used": base.label, "searches": searches, "wiki": wiki_queries, "sources": uniq,
            "evidence": source_pool.evidence(), "secs": round(time.monotonic() - t0, 1),
            "freshness": {"requested": live_required, "status": "sources-retrieved" if source_pool.has_live_text()
                          else ("unavailable" if live_required else "not-requested")}}


async def answer(messages: list[dict], *, tools: bool = True, web: bool = True, max_tokens: int | None = None,
                 effort: str = "low", temperature: float = 0.6, budget: float | None = None,
                 question: str | None = None, candidate_sources: list[dict] | None = None,
                 model_label: str | None = None) -> dict:
    """Answer with the Standard primary model only (no model fallback)."""
    turn_messages = [dict(m) for m in messages]
    user_text = str(question) if question is not None else _public_question(turn_messages)
    source_pool = TurnSources(user_text)
    labels = (model_label,) if model_label is not None else (_standard_chain_labels() or (MODEL_LABEL,))
    import content_agent
    owner_turn = labels[0] in config.OWN_QWEN_LABELS or content_agent.supports(labels[0])
    permit_fetch = tools and (not owner_turn or (web and getattr(config, "RESEARCH_ENABLED", True)
                                                 and bool(_safe_public_query(user_text, ""))))
    if tools:
        source_pool.add(candidate_sources or [], kind="candidate")
    supplied_sources = await source_research.fetch_supplied_news_sources(user_text, limit=3) if permit_fetch else []
    source_pool.add(supplied_sources, relevant=False, live=True)
    note = _freshness_note(user_text, tools, web)
    if turn_messages and turn_messages[0].get("role") == "system":
        turn_messages[0]["content"] = str(turn_messages[0].get("content") or "") + "\n" + note
    else:
        turn_messages.insert(0, {"role": "system", "content": note})
    block = source_pool.block()
    if block:
        for i in range(len(turn_messages) - 1, -1, -1):
            if turn_messages[i].get("role") == "user":
                turn_messages[i]["content"] = str(turn_messages[i].get("content") or "") + block
                break
        else:
            turn_messages.append({"role": "user", "content": block})
    failures = []
    for label in labels:
        try:
            return await _answer_one(turn_messages, model_label=label, tools=tools, web=web, max_tokens=max_tokens,
                                     selected_model=model_label is not None,
                                     effort="medium" if needs_live_research(user_text) else effort,
                                     temperature=temperature, budget=budget, supplied_sources=supplied_sources,
                                     source_pool=source_pool, public_question=user_text)
        except StandardError as exc:
            failures.append(f"{label}: {str(exc)[:220]}")
    lead = ("Content model se jawab nahi aaya; primary/allowed reciprocal keys unavailable. "
            if content_agent.supports(labels[0]) else "Standard model se jawab nahi aaya (fallback band hai). ")
    raise StandardError(lead + "; ".join(failures)[:700])


def sources_block(sources: list[dict], limit: int = 4) -> str:
    rows = [s for s in sources if s.get("url", "").startswith("https://")][:limit]
    if not rows:
        return ""
    return "\n\n**Sources**\n" + "\n".join(f"- [{s['title']}]({s['url']})" for s in rows)
