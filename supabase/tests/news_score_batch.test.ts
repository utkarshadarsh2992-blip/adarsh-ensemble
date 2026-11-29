import { assert, assertEquals } from "https://deno.land/std@0.224.0/assert/mod.ts";
import { MemoryStore } from "../functions/_shared/store.ts";
import { run as runScore, SCORE_BATCH } from "../functions/news-score/index.ts";
import { compactText, scoringPrompt, SUMMARY_CHARS } from "../functions/_shared/scoring.ts";
import { groq } from "../functions/_shared/providers.ts";

const now = new Date("2026-11-29T03:00:00.000Z");
const scoredResponse = (n: number) =>
  new Response(JSON.stringify({
    choices: [{
      message: {
        content: JSON.stringify(Array.from({ length: n }, () => ({ score: 3, tag: "AI", points: ["a", "b"] }))),
      },
      finish_reason: "stop",
    }],
    usage: { prompt_tokens: 10, completion_tokens: 20 },
  }));

Deno.test("long feed summaries are stripped of HTML and capped in the scoring prompt", () => {
  const long = "<p>" + "word ".repeat(2000) + "</p>";
  const c = compactText(long, SUMMARY_CHARS);
  assert(c.length <= SUMMARY_CHARS);
  assert(!c.includes("<p>"));
  const prompt = scoringPrompt(Array.from({ length: SCORE_BATCH }, (_, i) => ({
    id: String(i), title: "T" + i, raw_summary: long, source: "S", kind: "rss",
  })) as any);
  // ~4 chars/token: stay far below Groq's free 8k TPM window.
  assert(prompt.length < 16000, `prompt too big: ${prompt.length}`);
});

Deno.test("HTTP 413 splits the batch instead of silently stalling scoring", async () => {
  const store = new MemoryStore();
  store.setProviderKeys("groq", [{ slot: 1, key: "k1", generation: "g1" }]);
  for (let i = 0; i < 4; i++) await store.insertItem({ title: "Item " + i, status: "new" });
  const sizes: number[] = [];
  const result = await runScore(store, async (_url, init) => {
    const body = JSON.parse(String((init as RequestInit).body));
    const n = (String(body.messages[0].content).match(/"title"/g) || []).length;
    sizes.push(n);
    if (n > 2) return new Response('{"error":{"message":"Request too large"}}', { status: 413 });
    return scoredResponse(n);
  }, now);
  assertEquals(result.scored, 4);
  assertEquals(result.stopped, false);
  assertEquals(sizes, [4, 2, 2]);
  // 413 is a size problem, not a dead key: nothing should be blocked.
  assertEquals([...store.kv.keys()].filter((k) => String(k).includes("key_block")).length, 0);
});

Deno.test("a tokens-per-minute 429 only cools the key down instead of blocking it for the day", async () => {
  const store = new MemoryStore();
  store.setProviderKeys("groq", [{ slot: 1, key: "k1", generation: "g1" }]);
  let failed = false;
  try {
    await groq(store, async () =>
      new Response('{"error":{"message":"Rate limit reached on tokens per minute (TPM)"}}', { status: 429 }), "x", "scoring", now);
  } catch {
    failed = true;
  }
  assert(failed);
  const blocks = [...store.kv.values()].map((v) => JSON.stringify(v));
  assert(blocks.some((v) => v.includes('"cooldown"')), JSON.stringify(blocks));
  assert(!blocks.some((v) => v.includes('"daily"')));
});
