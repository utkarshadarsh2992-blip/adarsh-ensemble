import { supabaseStore } from '../_shared/store.ts';
import { json } from '../_shared/types.ts';
import { groq, GroqTooLargeError, tavily, independentSources, hasAvailableProviderKey } from '../_shared/providers.ts';
import { parseScores, scoringPrompt, reviewerResult } from '../_shared/scoring.ts';
import { budget, markBudgetNotices, utcDay, monthKey, alertsSentToday, localDay } from '../_shared/budget.ts';
import { canAlert, logDelivery, htmlEscape, telegram } from '../_shared/alerts.ts';
import { sendFcmDetailed } from '../_shared/fcm.ts';
import type { Store, FetchLike, NewsItem, Settings } from '../_shared/types.ts';
import { auth, authStatus } from '../news-ingest/index.ts';
export { auth, authStatus };
import { safeFunctionError } from '../_shared/diagnostics.ts';
import { warmPatterns } from './warm.ts';

/** Items per scoring run. Small enough that prompt + completion stay well
 * under Groq's free 8k tokens-per-minute window (a 30-item batch with long
 * feed summaries hit HTTP 413 and silently stalled scoring). */
export const SCORE_BATCH = 12;
export const SCORING_HEALTH_KEY = 'news:scoring:health';
const ALERT_RETRY_LIMIT = 3;
const ALERT_RETRY_DELAYS_MS = [5 * 60_000, 15 * 60_000];
const ALERT_RETRY_SCAN_MS = 60 * 60_000;

type Scored = { items: NewsItem[]; scores: ReturnType<typeof parseScores>; tokens: number[]; failed: NewsItem[]; error?: string };
type AlertRetry = { attempts: number; next_at: string | null };

async function saveScoringHealth(store: Store, now: Date, value: Record<string, unknown>) {
  const error = typeof value.error === 'string' ? safeFunctionError(value.error).slice(0, 140) : '';
  try {
    await store.setKV(SCORING_HEALTH_KEY, {
      status: value.status,
      updated_at: now.toISOString(),
      claimed: Number.isSafeInteger(value.claimed) ? value.claimed : 0,
      scored: Number.isSafeInteger(value.scored) ? value.scored : 0,
      error,
    });
  } catch { /* Diagnostic persistence must never stop scoring or alerts. */ }
}

function retryKey(newsId: string): string {
  return `news:alert-retry:${newsId}`;
}

/** Score a claimed batch; on 413 split it in halves until it fits. */
export async function scoreItems(store: Store, fetcher: FetchLike, items: NewsItem[], now: Date): Promise<Scored> {
  const out: Scored = { items: [], scores: [], tokens: [], failed: [] };
  const queue: NewsItem[][] = [items];
  while (queue.length) {
    const part = queue.shift()!;
    try {
      const result = await groq(store, fetcher, scoringPrompt(part), 'scoring', now, { maxTokens: Math.min(2400, 350 + 150 * part.length) });
      const scores = parseScores(result.text, part);
      const tokens = Number(result.usage?.completion_tokens || 0);
      for (let i = 0; i < part.length; i++) {
        out.items.push(part[i]);
        out.scores.push(scores[i]);
        out.tokens.push(tokens);
      }
    } catch (error) {
      if (error instanceof GroqTooLargeError && part.length > 1) {
        const half = Math.ceil(part.length / 2);
        queue.unshift(part.slice(0, half), part.slice(half));
        continue;
      }
      out.error = error instanceof Error ? error.message : String(error);
      out.failed.push(...part, ...queue.flat());
      break;
    }
  }
  return out;
}

export async function dispatchAlert(store: Store, fetcher: FetchLike, item: NewsItem, now: Date): Promise<{ delivered: boolean; telegramError: string; fcmError: string }> {
  const settings = await store.getSettings();
  const day = localDay(now, settings.tz);
  const text = `<b>${htmlEscape(item.title)}</b>\n${(item.points || []).map(htmlEscape).join('\n')}`;
  const chat = String(await store.getKV('telegram:chat_id') || '');
  const telegramDispatch = telegram(fetcher, Deno.env.get('TELEGRAM_BOT_TOKEN') || '', chat, text)
    .catch(() => ({ ok: false, error: 'Telegram dispatch failed' }));
  const fcmDispatch = sendFcmDetailed(store, fetcher, Deno.env.get('FCM_SERVICE_ACCOUNT') || '', item, 'news_alert', 'OPEN_DEBATE')
    .catch(() => ({ sent: 0, attempted: 0, error: 'FCM dispatch failed' }));
  const [telegramResult, fcmResult] = await Promise.all([telegramDispatch, fcmDispatch]);
  const delivered = telegramResult.ok || fcmResult.sent > 0;

  await Promise.allSettled([
    logDelivery(store, item.id, 'telegram', 'alert', telegramResult.ok, telegramResult.error || '', day),
    logDelivery(store, item.id, 'fcm', 'alert', fcmResult.sent > 0, fcmResult.error || '', day),
  ]);
  if (delivered) await store.updateItem(item.id, { alerted_at: now.toISOString(), breaking: true });
  return { delivered, telegramError: telegramResult.error || '', fcmError: fcmResult.error || '' };
}

export async function attemptAlert(store: Store, fetcher: FetchLike, item: NewsItem, settings: Settings, now: Date, priorAttempts: number): Promise<boolean> {
  const day = localDay(now, settings.tz);
  if (!canAlert(item, settings, await alertsSentToday(store, day))) return false;
  if (!(await store.claimAlert(item.id, day))) return false;

  let delivered = false;
  try {
    delivered = (await dispatchAlert(store, fetcher, item, now)).delivered;
    if (delivered) {
      await store.deleteKV(retryKey(item.id));
      return true;
    }
  } catch {
    // A send or persistence failure is retried through the same bounded path.
  }

  const attempts = Math.min(ALERT_RETRY_LIMIT, Math.max(0, priorAttempts) + 1);
  const delay = ALERT_RETRY_DELAYS_MS[Math.min(attempts - 1, ALERT_RETRY_DELAYS_MS.length - 1)];
  const retry: AlertRetry = {
    attempts,
    next_at: attempts < ALERT_RETRY_LIMIT ? new Date(now.getTime() + delay).toISOString() : null,
  };
  try { await store.setKV(retryKey(item.id), retry); } catch { /* Claim release still permits a future recovery attempt. */ }
  try { await store.releaseAlert(item.id, day); } catch { /* The atomic claim expires only through explicit release; keep request isolated. */ }
  return false;
}

/** Revisit only previously failed alerts; never replay ordinary scored items. */
export async function retryFailedAlerts(store: Store, fetcher: FetchLike, now = new Date(), suppliedSettings?: Settings): Promise<number> {
  const settings = suppliedSettings || await store.getSettings();
  const day = localDay(now, settings.tz);
  const since = new Date(now.getTime() - ALERT_RETRY_SCAN_MS).toISOString();
  const candidates = await store.listItems({ status: 'scored', since, limit: 1000 });
  let sent = 0;

  for (const item of candidates) {
    if (item.alerted_at) continue;
    const raw = await store.getKV(retryKey(item.id));
    if (!raw || typeof raw !== 'object') continue;
    const retry = raw as Partial<AlertRetry>;
    const attempts = Number(retry.attempts);
    const nextAt = typeof retry.next_at === 'string' ? Date.parse(retry.next_at) : Number.NaN;
    if (!Number.isInteger(attempts) || attempts < 1 || attempts >= ALERT_RETRY_LIMIT || !Number.isFinite(nextAt) || nextAt > now.getTime()) continue;
    if (!canAlert(item, settings, await alertsSentToday(store, day))) continue;
    if (await attemptAlert(store, fetcher, item, settings, now, attempts)) sent++;
  }
  return sent;
}

export async function run(store: Store, fetcher: FetchLike = fetch, now = new Date()) {
  const settings = await store.getSettings();
  const notices = await markBudgetNotices(store, now);
  const currentBudget = await budget(store, now);
  const out = { claimed: 0, scored: 0, verified: 0, alerts: 0, stopped: false, budget_notices: notices };
  await saveScoringHealth(store, now, { status: 'running' });
  if (notices.warn || notices.stop) await dispatchBudget(store, fetcher, notices.stop ? '100%' : '80%', now);

  // Previously verified items can retry delivery even when model scoring is stopped.
  out.alerts += await retryFailedAlerts(store, fetcher, now, settings);
  if (currentBudget.groq.state === 'stopped') {
    out.stopped = true;
    await saveScoringHealth(store, now, { status: 'blocked', error: 'Groq daily scoring budget exhausted' });
    return out;
  }

  const claimed = await store.claimBatch(SCORE_BATCH);
  out.claimed = claimed.length;
  if (!claimed.length) {
    await saveScoringHealth(store, now, { status: 'idle' });
    return out;
  }
  const scored = await scoreItems(store, fetcher, claimed, now);
  (out as any).error = scored.error;
  if (scored.failed.length) {
    for (const item of scored.failed) await store.updateItem(item.id, { status: 'new' });
    out.stopped = true;
  }
  await saveScoringHealth(store, now, {
    status: scored.failed.length ? 'blocked' : 'ok',
    claimed: out.claimed,
    scored: scored.items.length,
    error: scored.error || '',
  });

  for (let i = 0; i < scored.items.length; i++) {
    const item = scored.items[i];
    const score = scored.scores[i];
    await store.updateItem(item.id, { ...score, status: 'scored', scored_at: now.toISOString(), tokens: scored.tokens[i], breaking: false });
    out.scored++;
    if (score.score < 8 || item.state_media) continue;

    let verified: 'confirmed' | 'partly' | 'unconfirmed' | 'state-only' = 'unconfirmed';
    let why = '';
    try {
      if (!(await hasAvailableProviderKey(store, 'tavily', now))) {
        why = 'Tavily keys unavailable';
        throw new Error('tavily-keys-unavailable');
      }
      if (!(await store.claimTavily(utcDay(now), monthKey(now), 2, settings.tavily_day_cap, settings.tavily_month_cap))) {
        why = 'Tavily quota full';
        throw new Error('tavily-quota');
      }
      const query = `Verify this news independently: ${item.title}. Original: ${item.url}`;
      const result = await tavily(store, fetcher, query, now);
      await store.bumpUsage({ day: utcDay(now), provider: 'tavily', model: 'search-advanced', stage: 'verify', calls: 1, tokens_in: 2 });
      const independentCount = independentSources(result.results, item.url, ['tass.com', 'xinhuanet.com', 'cgtn.com', 'globaltimes.cn', 'ria.ru', 'sputniknews.com']);
      if (item.state_media && independentCount === 0) verified = 'state-only';
      else if (independentCount >= 2) {
        const review = await groq(store, fetcher, `Review news. Return JSON only with verified confirmed|partly|unconfirmed|contradicted, points two short Roman Hinglish points, why one line. News: ${item.title}; sources: ${JSON.stringify(result.results || [])}`, 'review', now);
        const reviewer = reviewerResult(review.text);
        verified = reviewer.verified === 'confirmed' ? 'confirmed' : reviewer.verified === 'partly' ? 'partly' : 'unconfirmed';
        why = reviewer.why;
        if (reviewer.points.length) await store.updateItem(item.id, { points: reviewer.points });
      } else if (independentCount === 0 && item.state_media) verified = 'state-only';
      else verified = 'partly';
    } catch {
      verified = 'unconfirmed';
    }

    await store.updateItem(item.id, { verified, why, breaking: false });
    if (verified === 'confirmed') out.verified++;
    const fresh = await store.getItem(item.id);
    if (!fresh || !canAlert(fresh, settings, await alertsSentToday(store, localDay(now, settings.tz)))) continue;
    if (await attemptAlert(store, fetcher, fresh, settings, now, 0)) out.alerts++;
  }
  return out;
}

async function dispatchBudget(store: Store, fetcher: FetchLike, level: string, now: Date) {
  const settings = await store.getSettings();
  const day = localDay(now, settings.tz);
  const text = `<b>Adarsh AI budget ${level}</b>\nGroq daily limit ${level} par hai. Scoring ruk sakti hai; pehle se verified alerts jaari rahenge.`;
  const chat = String(await store.getKV('telegram:chat_id') || '');
  const telegramDispatch = telegram(fetcher, Deno.env.get('TELEGRAM_BOT_TOKEN') || '', chat, text)
    .catch(() => ({ ok: false, error: 'Telegram dispatch failed' }));
  const fcmDispatch = sendFcmDetailed(store, fetcher, Deno.env.get('FCM_SERVICE_ACCOUNT') || '', { title: `AI budget ${level}`, points: ['Scoring budget notice'], tag: 'WORLD', state_media: false }, 'budget', 'OPEN_BUDGET')
    .catch(() => ({ sent: 0, attempted: 0, error: 'FCM dispatch failed' }));
  const [telegramResult, fcmResult] = await Promise.all([telegramDispatch, fcmDispatch]);
  await Promise.allSettled([
    logDelivery(store, null, 'telegram', 'budget', telegramResult.ok, telegramResult.error || '', day),
    logDelivery(store, null, 'fcm', 'budget', fcmResult.sent > 0, fcmResult.error || '', day),
  ]);
}

if (import.meta.main) Deno.serve(async (req) => {
  const authCode = authStatus(req);
  if (authCode !== 200) return json({ ok: false, error: authCode === 503 ? 'server not configured' : 'Cron auth galat' }, authCode);
  try {
    const store = supabaseStore();
    const out = await run(store);
    const patterns = await warmPatterns(req, store);
    return json({ ok: true, ...out, ...(patterns ? { patterns } : {}) });
  } catch (error) {
    const safeError = safeFunctionError(error);
    console.error('[news-score] failed:', safeError);
    return json({ ok: false, error: safeError }, 500);
  }
});
