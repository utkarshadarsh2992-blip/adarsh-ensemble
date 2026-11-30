import { assert, assertEquals, assertFalse } from "https://deno.land/std@0.224.0/assert/mod.ts";
import { MemoryStore } from "../functions/_shared/store.ts";
import { fetchFeed, normalizeUrl, sha256 } from "../functions/_shared/parser.ts";
import { groq, independentSources, tavily } from "../functions/_shared/providers.ts";
import { splitTelegram, telegram } from "../functions/_shared/alerts.ts";
import { run as ingest } from "../functions/news-ingest/index.ts";
import { attemptAlert, retryFailedAlerts } from "../functions/news-score/index.ts";

const feed: any = {
  id: "audit-v2-feed",
  url: "https://feed.test/rss",
  kind: "rss",
  grp: "audit",
  region: "US",
  tag_hint: "AI",
  state_media: false,
  every_min: 5,
  active: true,
  fail_count: 0,
  name: "audit feed",
};
const rss = '<rss><channel><item><title>OpenAI frontier model release</title><link>https://publisher.test/audit-v2-item</link><description>AI model research release</description></item></channel></rss>';

Deno.test("audit_v2_news_ingestion: oversized feed streams are stopped at the byte cap", async () => {
  let pulls = 0;
  let cancelled = false;
  const body = new ReadableStream<Uint8Array>({
    pull(controller) {
      pulls++;
      controller.enqueue(new Uint8Array(1_000_000));
    },
    cancel() {
      cancelled = true;
    },
  });
  const result = await fetchFeed(feed, async () => new Response(body, { status: 200 }), 10);
  assertEquals(result.status, 413);
  assertEquals(result.error, "Feed too large");
  assertEquals(result.items.length, 0);
  assert(pulls <= 4, `reader pulled ${pulls} MiB chunks`);
  assertEquals(cancelled, true);
});

Deno.test("audit_v2_news_ingestion: trailing-dot private host aliases are rejected", async () => {
  for (const url of ["https://localhost./rss", "https://metadata.google.internal./feed", "https://inside.localhost./rss"]) {
    const result = await fetchFeed({ ...feed, url }, async () => {
      throw new Error("unsafe URL must be rejected before fetch");
    });
    assertEquals(result.error, "Feed URL rejected");
  }
});

Deno.test("audit_v2_news_ingestion: failed item persistence releases its URL claim for the next poll", async () => {
  const store = new MemoryStore();
  store.feeds = [{ ...feed }];
  const now = new Date("2026-11-29T12:00:00.000Z");
  const itemUrl = "https://publisher.test/audit-v2-item";
  const hash = await sha256(normalizeUrl(itemUrl));
  const insert = store.insertItem.bind(store);
  let failOnce = true;
  (store as any).insertItem = async (value: any) => {
    if (failOnce) {
      failOnce = false;
      throw new Error("simulated transient insert failure");
    }
    return await insert(value);
  };
  const fetcher: typeof fetch = async () => new Response(rss, { status: 200 });

  let rejected = false;
  try {
    await ingest(store, fetcher, now);
  } catch {
    rejected = true;
  }
  assertEquals(rejected, true);
  assertEquals(await store.seen(hash), false);

  const recovered = await ingest(store, fetcher, new Date(now.getTime() + 5 * 60_000));
  assertEquals(recovered.items, 1);
  assertEquals(store.items.length, 1);
  assertEquals(await store.seen(hash), true);
});

Deno.test("audit_v2_news_alerts: distinct concurrent reservations cannot exceed the daily cap", async () => {
  const store = new MemoryStore();
  const day = "2026-11-29";
  const results = await Promise.all([
    store.claimAlert("audit-item-a", day, 1),
    store.claimAlert("audit-item-b", day, 1),
  ]);
  assertEquals(results.filter(Boolean).length, 1);
  const winner = results[0] ? "audit-item-a" : "audit-item-b";
  await store.addAlert({
    news_id: winner,
    channel: "telegram",
    kind: "alert",
    ok: true,
    error: "",
    sent_at: new Date().toISOString(),
    day_local: day,
  });
  assertFalse(await store.claimAlert(winner, day, 1));
  assertFalse(await store.claimAlert("audit-item-c", day, 1));
});

Deno.test("audit_v2_news_alerts: due retry is found even after its news row is older than one hour", async () => {
  const store = new MemoryStore();
  const now = new Date("2026-11-29T12:00:00.000Z");
  await store.setKV("telegram:chat_id", "audit-chat");
  const item = await store.insertItem({
    title: "Confirmed AI launch older than retry scan window",
    points: ["Independent reports confirm the launch"],
    score: 9,
    verified: "confirmed",
    state_media: false,
    status: "scored",
    created_at: new Date(now.getTime() - 2 * 60 * 60_000).toISOString(),
  });
  await store.setKV(`news:alert-retry:${item.id}`, {
    attempts: 1,
    next_at: new Date(now.getTime() - 1).toISOString(),
  });
  const oldToken = Deno.env.get("TELEGRAM_BOT_TOKEN");
  const oldFcm = Deno.env.get("FCM_SERVICE_ACCOUNT");
  Deno.env.set("TELEGRAM_BOT_TOKEN", "audit-test-token");
  Deno.env.delete("FCM_SERVICE_ACCOUNT");
  let sends = 0;
  const fetcher: typeof fetch = async (input) => {
    assert(String(input).includes("api.telegram.org"));
    sends++;
    return new Response(JSON.stringify({ ok: true, result: { message_id: 1 } }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  };
  try {
    assertEquals(await retryFailedAlerts(store, fetcher, now), 1);
    assertEquals(sends, 1);
    assertEquals((await store.getItem(item.id))?.alerted_at, now.toISOString());
    assertEquals(await store.listAlertRetries(1000), []);
  } finally {
    if (oldToken === undefined) Deno.env.delete("TELEGRAM_BOT_TOKEN");
    else Deno.env.set("TELEGRAM_BOT_TOKEN", oldToken);
    if (oldFcm === undefined) Deno.env.delete("FCM_SERVICE_ACCOUNT");
    else Deno.env.set("FCM_SERVICE_ACCOUNT", oldFcm);
  }
});

Deno.test("audit_v2_news_verification: publisher subdomains do not count as independent sources", () => {
  assertEquals(independentSources([
    { url: "https://news.bbc.co.uk/story" },
    { url: "https://world.bbc.co.uk/story" },
  ], "https://source.example/item", []), 1);
  assertEquals(independentSources([
    { url: "https://news.bbc.co.uk/story" },
    { url: "https://apnews.com/story" },
  ], "https://source.example/item", []), 2);
  assertEquals(independentSources([
    { url: "https://wire.tass.com/story" },
    { url: "https://apnews.com/story" },
  ], "https://source.example/item", ["tass.com"]), 1);
});

Deno.test("audit_v2_news_providers: Tavily 429 cooldown expires without waiting for daily reset", async () => {
  const store = new MemoryStore();
  store.setProviderKeys("tavily", [
    { slot: 1, key: "audit-tavily-one", generation: "audit-tv1" },
    { slot: 2, key: "audit-tavily-two", generation: "audit-tv2" },
  ]);
  const seen: string[] = [];
  let first429 = true;
  const fetcher: typeof fetch = async (_input, init) => {
    const authorization = new Headers(init?.headers).get("authorization") || "";
    seen.push(authorization);
    if (authorization === "Bearer audit-tavily-one" && first429) {
      first429 = false;
      return new Response("rate limited", { status: 429 });
    }
    return new Response(JSON.stringify({ results: [] }), { status: 200 });
  };
  const now = new Date("2026-11-29T12:00:00.000Z");
  await tavily(store, fetcher, "query", now);
  await tavily(store, fetcher, "query", now);
  await tavily(store, fetcher, "query", new Date(now.getTime() + 60_000));
  assertEquals(seen, [
    "Bearer audit-tavily-one",
    "Bearer audit-tavily-two",
    "Bearer audit-tavily-two",
    "Bearer audit-tavily-one",
  ]);
});

Deno.test("audit_v2_news_alerts: exhausted retries are removed instead of occupying the bounded queue", async () => {
  const store = new MemoryStore();
  const firstAt = new Date("2026-11-29T12:00:00.000Z");
  await store.setKV("telegram:chat_id", "audit-chat");
  const item = await store.insertItem({
    title: "Confirmed AI alert whose provider keeps failing",
    points: ["Confirmed report"],
    score: 9,
    verified: "confirmed",
    state_media: false,
    status: "scored",
    created_at: firstAt.toISOString(),
  });
  const oldToken = Deno.env.get("TELEGRAM_BOT_TOKEN");
  const oldFcm = Deno.env.get("FCM_SERVICE_ACCOUNT");
  Deno.env.set("TELEGRAM_BOT_TOKEN", "audit-test-token");
  Deno.env.delete("FCM_SERVICE_ACCOUNT");
  let sends = 0;
  const fetcher: typeof fetch = async () => {
    sends++;
    return new Response(JSON.stringify({ ok: false, error_code: 503, description: "temporary failure" }), {
      status: 200,
      headers: { "content-type": "application/json" },
    });
  };
  try {
    assertEquals(await attemptAlert(store, fetcher, item, store.settings, firstAt, 0), false);
    assertEquals(await retryFailedAlerts(store, fetcher, new Date(firstAt.getTime() + 5 * 60_000)), 0);
    assertEquals(await retryFailedAlerts(store, fetcher, new Date(firstAt.getTime() + 20 * 60_000)), 0);
    assertEquals(sends, 3);
    assertEquals(await store.getKV(`news:alert-retry:${item.id}`), undefined);
    assertEquals(await store.listAlertRetries(1000), []);
  } finally {
    if (oldToken === undefined) Deno.env.delete("TELEGRAM_BOT_TOKEN");
    else Deno.env.set("TELEGRAM_BOT_TOKEN", oldToken);
    if (oldFcm === undefined) Deno.env.delete("FCM_SERVICE_ACCOUNT");
    else Deno.env.set("FCM_SERVICE_ACCOUNT", oldFcm);
  }
});

Deno.test("audit_v2_news_providers: stalled Groq and Tavily transports abort after the configured timeout", async () => {
  const store = new MemoryStore();
  store.setProviderKeys("groq", [{ slot: 1, key: "audit-groq", generation: "audit-g1" }]);
  store.setProviderKeys("tavily", [{ slot: 1, key: "audit-tavily", generation: "audit-t1" }]);
  const seenAborts: string[] = [];
  const stalled: typeof fetch = (_input, init) => new Promise((_resolve, reject) => {
    const signal = init?.signal;
    if (signal) signal.addEventListener("abort", () => {
      seenAborts.push("aborted");
      reject(new DOMException("Request aborted", "AbortError"));
    }, { once: true });
  });
  const now = new Date("2026-11-29T12:00:00.000Z");
  for (const request of [
    () => groq(store, stalled, "prompt", "scoring", now, { timeoutMs: 10 }),
    () => tavily(store, stalled, "query", now, 10),
  ]) {
    let rejected = false;
    try { await request(); } catch { rejected = true; }
    assertEquals(rejected, true);
  }
  const bodyStalled: typeof fetch = async (_input, init) => {
    const signal = init?.signal;
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        signal?.addEventListener("abort", () => {
          seenAborts.push("body-aborted");
          controller.error(new DOMException("Body aborted", "AbortError"));
        }, { once: true });
      },
    });
    return new Response(body, { status: 200 });
  };
  const bodyStore = new MemoryStore();
  bodyStore.setProviderKeys("tavily", [{ slot: 1, key: "audit-tavily-body", generation: "audit-t-body" }]);
  let bodyRejected = false;
  try { await tavily(bodyStore, bodyStalled, "query", now, 10); } catch { bodyRejected = true; }
  assertEquals(bodyRejected, true);
  assertEquals(seenAborts.length, 3);
});

Deno.test("audit_v2_news_providers: concurrent Groq requests reserve daily calls before sending", async () => {
  const store = new MemoryStore();
  store.setProviderKeys("groq", [{ slot: 1, key: "audit-groq", generation: "audit-g1" }]);
  store.settings.groq_tokens_cap = 1000;
  store.settings.groq_calls_cap = 1;
  let calls = 0;
  const fetcher: typeof fetch = async () => {
    calls++;
    await new Promise((resolve) => setTimeout(resolve, 15));
    return new Response(JSON.stringify({
      choices: [{ message: { content: "ok" }, finish_reason: "stop" }],
      usage: { prompt_tokens: 3, completion_tokens: 4 },
    }), { status: 200 });
  };
  const now = new Date("2026-11-29T12:00:00.000Z");
  const outcomes = await Promise.allSettled([
    groq(store, fetcher, "first", "scoring", now, { maxTokens: 100 }),
    groq(store, fetcher, "second", "scoring", now, { maxTokens: 100 }),
  ]);
  assertEquals(outcomes.filter((x) => x.status === "fulfilled").length, 1);
  assertEquals(calls, 1);
  assertEquals(store.usage.reduce((n, x) => n + x.calls, 0), 1);
  assertEquals(store.groqReservations.size, 0);
});

Deno.test("audit_v2_news_providers: oversized token reservation stops before contacting Groq", async () => {
  const store = new MemoryStore();
  store.setProviderKeys("groq", [{ slot: 1, key: "audit-groq", generation: "audit-g1" }]);
  store.settings.groq_tokens_cap = 100;
  let calls = 0;
  let rejected = false;
  try {
    await groq(store, async () => {
      calls++;
      return new Response("unexpected", { status: 200 });
    }, "prompt", "scoring", new Date("2026-11-29T12:00:00.000Z"), { maxTokens: 100 });
  } catch {
    rejected = true;
  }
  assertEquals(rejected, true);
  assertEquals(calls, 0);
  assertEquals(store.groqReservations.size, 0);
});

Deno.test("audit_v2_news_alerts: over-limit Telegram message is rejected before any partial send", async () => {
  const message = "x".repeat(3800 * 6 + 1);
  assertEquals(splitTelegram(message).length, 7);
  let calls = 0;
  const result = await telegram(async () => {
    calls++;
    return new Response(JSON.stringify({ ok: true }), { status: 200 });
  }, "audit-test-token", "audit-chat", message);
  assertEquals(result.ok, false);
  assertEquals(result.error, "Telegram message too long");
  assertEquals(calls, 0);
});
