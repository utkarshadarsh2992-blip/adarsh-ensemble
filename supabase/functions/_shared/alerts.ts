import type { FetchLike, NewsItem, Store, Settings, AlertLog } from './types.ts';

const CHANNEL_TIMEOUT_MS = 5_000;

export const htmlEscape = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

export function splitTelegram(s: string, max = 3800): string[] {
  const out: string[] = [];
  let rest = s;
  while (rest.length > max) {
    let at = rest.lastIndexOf('\n', max);
    if (at < 100) at = rest.lastIndexOf(' ', max);
    if (at < 100) at = max;
    out.push(rest.slice(0, at));
    rest = rest.slice(at).trimStart();
  }
  if (rest) out.push(rest);
  return out;
}

export async function fetchWithTimeout(fetcher: FetchLike, input: RequestInfo | URL, init: RequestInit, timeoutMs = CHANNEL_TIMEOUT_MS, label = 'Request'): Promise<Response> {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const timeout = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      controller.abort();
      reject(new Error(`${label} timeout`));
    }, timeoutMs);
  });
  try {
    return await Promise.race([
      fetcher(input, { ...init, signal: controller.signal }),
      timeout,
    ]);
  } finally {
    if (timer !== undefined) clearTimeout(timer);
  }
}

function telegramDescription(value: unknown): string {
  if (typeof value !== 'string') return '';
  return value
    .replace(/[\u0000-\u001f\u007f]/g, ' ')
    .replace(/bot\d+:[A-Za-z0-9_-]+/gi, '[redacted]')
    .replace(/[A-Za-z0-9_-]{32,}/g, '[redacted]')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 120);
}

export async function telegram(fetcher: FetchLike, token: string, chat: string, text: string, _now = Date.now()): Promise<{ ok: boolean; error?: string }> {
  if (!token || !chat) return { ok: false, error: 'Telegram not configured' };
  const chunks = splitTelegram(text);
  if (chunks.length > 6) return { ok: false, error: 'Telegram message too long' };
  const deadline = Date.now() + 10_000;
  for (let i = 0; i < chunks.length; i++) {
    if (i) {
      if (deadline - Date.now() <= 1100) return { ok: false, error: 'Telegram timeout' };
      await new Promise((resolve) => setTimeout(resolve, 1100));
    }
    const remainingMs = deadline - Date.now();
    if (remainingMs <= 0) return { ok: false, error: 'Telegram timeout' };
    let response: Response;
    try {
      response = await fetchWithTimeout(fetcher, `https://api.telegram.org/bot${token}/sendMessage`, {
        method: 'POST',
        headers: { 'content-type': 'application/json' },
        body: JSON.stringify({ chat_id: chat, text: chunks[i], parse_mode: 'HTML' }),
      }, Math.min(CHANNEL_TIMEOUT_MS, remainingMs), 'Telegram');
    } catch (error) {
      return { ok: false, error: error instanceof Error && error.message === 'Telegram timeout' ? 'Telegram timeout' : 'Telegram network error' };
    }
    if (!response.ok) return { ok: false, error: `Telegram HTTP ${response.status}` };
    let payload: unknown;
    try {
      payload = await response.json();
    } catch {
      return { ok: false, error: 'Telegram returned invalid JSON' };
    }
    if (!payload || typeof payload !== 'object' || (payload as { ok?: unknown }).ok !== true) {
      const result = payload && typeof payload === 'object' ? payload as { error_code?: unknown; description?: unknown } : {};
      const code = Number.isInteger(result.error_code) ? ` ${result.error_code}` : '';
      const description = telegramDescription(result.description);
      return { ok: false, error: `Telegram API error${code}${description ? `: ${description}` : ''}` };
    }
  }
  return { ok: true };
}

export function alertThreshold(settings: Settings, alertsToday: number): number {
  return settings.alert_min_score + (alertsToday >= 3 ? 1 : 0);
}

export function canAlert(item: NewsItem, settings: Settings, alertsToday: number): boolean {
  return alertsToday < settings.alerts_per_day && item.score !== null && item.score >= alertThreshold(settings, alertsToday) && item.verified === 'confirmed' && !item.state_media;
}

export async function logDelivery(store: Store, newsId: string | null, channel: 'telegram' | 'fcm', kind: AlertLog['kind'], ok: boolean, error: string, day: string) {
  await store.addAlert({ news_id: newsId, channel, kind, ok, error, sent_at: new Date().toISOString(), day_local: day });
}
