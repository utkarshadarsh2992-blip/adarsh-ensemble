import type {
  FetchLike,
  NewsItem,
  NewsProvider,
  ProviderKey,
  Store,
} from "./types.ts";
import { scoringPrompt } from "./scoring.ts";
import { blockNewsKey, newsKeyBlocked, providerKeys } from "./news-keys.ts";

const PROVIDER_TIMEOUT_MS = 20_000;
const PROVIDER_RESPONSE_MAX_BYTES = 1_000_000;

interface ProviderResponse {
  status: number;
  ok: boolean;
  headers: Headers;
  body: string;
}

async function readProviderBody(response: Response): Promise<string> {
  const reader = response.body?.getReader();
  if (!reader) return "";
  const chunks: Uint8Array[] = [];
  let bytes = 0;
  try {
    while (true) {
      const next = await reader.read();
      if (next.done) break;
      bytes += next.value.byteLength;
      if (bytes > PROVIDER_RESPONSE_MAX_BYTES) {
        try { await reader.cancel(); } catch {}
        throw new Error("Provider response too large");
      }
      chunks.push(next.value);
    }
  } finally {
    reader.releaseLock();
  }
  const body = new Uint8Array(bytes);
  let offset = 0;
  for (const chunk of chunks) {
    body.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return new TextDecoder().decode(body);
}

/** Timeout covers both response headers and consuming the bounded response body. */
async function fetchProviderResponse(
  fetcher: FetchLike,
  input: RequestInfo | URL,
  init: RequestInit,
  timeoutMs: number,
  label: string,
): Promise<ProviderResponse> {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      controller.abort();
      reject(new Error(`${label} timeout`));
    }, timeoutMs);
  });
  const request = (async () => {
    const response = await fetcher(input, { ...init, signal: controller.signal });
    return {
      status: response.status,
      ok: response.ok,
      headers: response.headers,
      body: await readProviderBody(response),
    };
  })();
  try {
    return await Promise.race([request, timeout]);
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
}

export type GroqStage = "scoring" | "review" | "patterns";
export interface GroqOptions {
  model?: string;
  maxTokens?: number;
  fallbackModel?: string;
  timeoutMs?: number;
}

async function availableKeys(
  store: Store,
  provider: NewsProvider,
  now: Date,
): Promise<ProviderKey[]> {
  const rows = await providerKeys(store, provider), out: ProviderKey[] = [];
  for (const row of rows) {
    if (!(await newsKeyBlocked(store, provider, row, now))) out.push(row);
  }
  return out;
}

export async function hasAvailableProviderKey(
  store: Store,
  provider: NewsProvider,
  now = new Date(),
): Promise<boolean> {
  return (await availableKeys(store, provider, now)).length > 0;
}

/** Groq rejected the request as larger than the key's token window (HTTP 413). */
export class GroqTooLargeError extends Error {
  constructor() {
    super("Groq request too large (413)");
    this.name = "GroqTooLargeError";
  }
}
export class GroqHttpError extends Error {
  constructor(readonly status: number) {
    super(`Groq request failed (${status})`);
    this.name = "GroqHttpError";
  }
}

export async function groq(
  store: Store,
  fetcher: FetchLike,
  prompt: string,
  stage: GroqStage,
  now = new Date(),
  options: GroqOptions = {},
): Promise<{ text: string; usage: any; model: string; finish?: string }> {
  const primary = options.model || "openai/gpt-oss-20b";
  const maxTokens = options.maxTokens || 700;
  const models = [
    primary,
    ...(options.fallbackModel && options.fallbackModel !== primary
      ? [options.fallbackModel]
      : []),
  ];
  const keys = await providerKeys(store, "groq");
  const transientThisCall = new Set<string>();
  for (const [modelIndex, model] of models.entries()) {
    const candidates: ProviderKey[] = [];
    for (const key of keys) {
      const identity = `${key.slot}:${key.generation}`;
      // Permit the configured fallback model once after a transient failure;
      // the cooldown still suppresses this generation in later invocations.
      if (modelIndex > 0 && transientThisCall.has(identity)) {
        candidates.push(key);
      } else if (!(await newsKeyBlocked(store, "groq", key, now))) {
        candidates.push(key);
      }
    }
    if (!candidates.length) break;
    for (const key of candidates) {
      const identity = `${key.slot}:${key.generation}`;
      const settings = await store.getSettings();
      const reservationId = crypto.randomUUID();
      // UTF-8 bytes are a conservative input-token ceiling; maxTokens is the
      // configured completion ceiling, with small request-format headroom.
      const reservedTokens = new TextEncoder().encode(prompt).byteLength + maxTokens + 256;
      if (!(await store.claimGroqReservation(
        reservationId,
        now.toISOString().slice(0, 10),
        reservedTokens,
        settings.groq_tokens_cap,
        settings.groq_calls_cap,
      ))) throw new Error("Groq daily budget reached");
      let retainReservation = false;
      try {
      let response: ProviderResponse;
      try {
        response = await fetchProviderResponse(
          fetcher,
          "https://api.groq.com/openai/v1/chat/completions",
          {
            method: "POST",
            headers: {
              authorization: `Bearer ${key.key}`,
              "content-type": "application/json",
            },
            body: JSON.stringify({
              model,
              messages: [{ role: "user", content: prompt }],
              reasoning_effort: "low",
              max_completion_tokens: maxTokens,
              temperature: .2,
            }),
          },
          options.timeoutMs || PROVIDER_TIMEOUT_MS,
          "Groq",
        );
      } catch {
        await blockNewsKey(store, "groq", key, "cooldown", now);
        transientThisCall.add(identity);
        continue;
      }
      if (response.status === 413) {
        // Request bigger than the per-minute token window: the key is fine,
        // the caller must shrink the batch.
        throw new GroqTooLargeError();
      }
      if (response.status === 429 || response.status === 402) {
        let detail = "";
        detail = response.body;
        const retryAfter = Number(response.headers.get("retry-after") || "");
        const perMinute = response.status === 429 &&
          (/per minute|\(TPM\)|\(RPM\)/i.test(detail) ||
            (Number.isFinite(retryAfter) && retryAfter > 0 && retryAfter <= 120));
        await blockNewsKey(store, "groq", key, perMinute ? "cooldown" : "daily", now);
        if (perMinute) transientThisCall.add(identity);
        continue;
      }
      if (response.status === 401 || response.status === 403) {
        await blockNewsKey(store, "groq", key, "auth", now);
        continue;
      }
      if (response.status >= 500) {
        await blockNewsKey(store, "groq", key, "cooldown", now);
        transientThisCall.add(identity);
        continue;
      }
      if (!response.ok) {
        throw new GroqHttpError(response.status);
      }
      let payload: any;
      try {
        payload = JSON.parse(response.body);
      } catch {
        await blockNewsKey(store, "groq", key, "cooldown", now);
        transientThisCall.add(identity);
        continue;
      }
      const usage = payload.usage || {};
      try {
        await store.bumpUsage({
          day: now.toISOString().slice(0, 10),
          provider: "groq",
          model,
          stage,
          calls: 1,
          tokens_in: usage.prompt_tokens || 0,
          tokens_out: usage.completion_tokens || 0,
        });
      } catch {
        // The upstream call succeeded; do not retry it if usage persistence fails.
        retainReservation = true;
        throw new Error("Groq usage accounting failed");
      }
      return {
        text: String(payload.choices?.[0]?.message?.content || ""),
        usage,
        model,
        finish: String(payload.choices?.[0]?.finish_reason || ""),
      };
      } finally {
        if (!retainReservation) {
          try { await store.releaseGroqReservation(reservationId); } catch { /* Keep any uncertain reservation until day rollover. */ }
        }
      }
    }
  }
  throw new Error("Groq keys unavailable");
}

export async function tavily(
  store: Store,
  fetcher: FetchLike,
  query: string,
  now = new Date(),
  timeoutMs = PROVIDER_TIMEOUT_MS,
): Promise<any> {
  const keys = await availableKeys(store, "tavily", now);
  for (const key of keys) {
    let response: ProviderResponse;
    try {
      response = await fetchProviderResponse(fetcher, "https://api.tavily.com/search", {
        method: "POST",
        headers: {
          authorization: `Bearer ${key.key}`,
          "content-type": "application/json",
        },
        body: JSON.stringify({
          api_key: key.key,
          query,
          search_depth: "advanced",
          max_results: 8,
        }),
      }, timeoutMs, "Tavily");
    } catch {
      await blockNewsKey(store, "tavily", key, "cooldown", now);
      continue;
    }
    // Tavily documents 432 (key/plan limit) and 433 (PayGo spending limit).
    if ([402, 429, 432, 433].includes(response.status)) {
      // HTTP 429 is a temporary rate limit; payment/plan limits last until the
      // configured daily reset. Do not strand a healthy slot for the whole day.
      await blockNewsKey(store, "tavily", key, response.status === 429 ? "cooldown" : "daily", now);
      continue;
    }
    if (response.status === 401 || response.status === 403) {
      await blockNewsKey(store, "tavily", key, "auth", now);
      continue;
    }
    if (response.status >= 500) {
      await blockNewsKey(store, "tavily", key, "cooldown", now);
      continue;
    }
    if (!response.ok) {
      throw new Error(`Tavily request failed (${response.status})`);
    }
    try {
      return JSON.parse(response.body);
    } catch {
      await blockNewsKey(store, "tavily", key, "cooldown", now);
    }
  }
  throw new Error("Tavily keys unavailable");
}

export function independentSources(
  results: any[],
  original: string,
  stateDomains: string[],
): number {
  let domain = "";
  try {
    domain = registrableHost(new URL(original).hostname);
  } catch {}
  const seen = new Set<string>();
  for (const x of results || []) {
    try {
      const hostname = new URL(x.url).hostname.toLowerCase().replace(/\.$/, "");
      const d = registrableHost(hostname);
      if (d !== domain && !stateDomains.some((s) => hostWithin(hostname, s))) seen.add(d);
    } catch {}
  }
  return seen.size;
}

// Compact public-suffix exceptions for common multi-label registries. Counting
// a site's subdomains independently can otherwise turn one publisher into two
// apparent confirmations (e.g. news.bbc.co.uk and world.bbc.co.uk).
const MULTI_LABEL_SUFFIXES = new Set([
  "ac.uk", "co.uk", "gov.uk", "org.uk", "com.au", "edu.au", "gov.au", "net.au", "org.au",
  "co.in", "com.in", "firm.in", "net.in", "org.in", "com.br", "net.br", "org.br",
  "com.cn", "net.cn", "org.cn", "com.hk", "com.sg", "co.jp", "ne.jp", "or.jp",
  "co.kr", "or.kr", "com.mx", "com.my", "com.nz", "co.nz", "org.nz", "co.za", "org.za",
  "com.ar", "com.id", "co.id", "com.ph", "com.th", "com.tr", "com.tw", "com.ua", "com.ru",
  "com.sa", "com.ae",
]);

function registrableHost(hostname: string): string {
  const host = hostname.toLowerCase().replace(/\.$/, "");
  if (host.startsWith("[") || /^\d+(?:\.\d+){3}$/.test(host)) return host;
  const labels = host.split(".").filter(Boolean);
  if (labels.length <= 2) return host;
  const suffix = labels.slice(-2).join(".");
  return MULTI_LABEL_SUFFIXES.has(suffix) ? labels.slice(-3).join(".") : suffix;
}

function hostWithin(hostname: string, domain: string): boolean {
  const host = hostname.toLowerCase().replace(/\.$/, "");
  const suffix = domain.toLowerCase().replace(/^\.+|\.+$/g, "");
  return host === suffix || host.endsWith(`.${suffix}`);
}
export { scoringPrompt };
