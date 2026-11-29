import type { FetchLike, Store, NewsItem } from './types.ts';
import { fetchWithTimeout } from './alerts.ts';

const FCM_TIMEOUT_MS = 5_000;
const b64 = (x: Uint8Array | string) => {
  const s = typeof x === 'string' ? x : Array.from(x).map((c) => String.fromCharCode(c)).join('');
  return btoa(s).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
};
const bytes = (s: string) => new TextEncoder().encode(s);

export function fcmPayload(item: Partial<NewsItem>, type: 'news_alert' | 'digest' | 'budget' | 'test', action: 'OPEN_NEWS' | 'OPEN_DEBATE' | 'OPEN_BUDGET' = 'OPEN_NEWS') {
  return {
    message: {
      token: '',
      android: { priority: 'HIGH' },
      data: {
        type,
        news_id: String(item.id || ''),
        title: String(item.title || ''),
        body: (item.points || []).join(' '),
        tag: String(item.tag || 'WORLD'),
        score: String(item.score || ''),
        state_media: item.state_media ? '1' : '0',
        action,
      },
    },
  };
}

export async function serviceToken(saJson: string, now = Math.floor(Date.now() / 1000)): Promise<string> {
  const sa = JSON.parse(saJson);
  const header = b64(JSON.stringify({ alg: 'RS256', typ: 'JWT' }));
  const claim = b64(JSON.stringify({ iss: sa.client_email, scope: 'https://www.googleapis.com/auth/firebase.messaging', aud: 'https://oauth2.googleapis.com/token', iat: now, exp: now + 3600 }));
  const keyText = sa.private_key.replace(/\\n/g, '\n');
  const key = await crypto.subtle.importKey('pkcs8', pem(keyText), { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' }, false, ['sign']);
  const sig = await crypto.subtle.sign('RSASSA-PKCS1-v1_5', key, bytes(`${header}.${claim}`));
  return `${header}.${claim}.${b64(new Uint8Array(sig))}`;
}

function pem(p: string): ArrayBuffer {
  const raw = atob(p.replace(/-----[^-]+-----/g, '').replace(/\s/g, ''));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0)).buffer;
}

function safeErrorCode(value: unknown): string {
  return typeof value === 'string' && /^[A-Z][A-Z0-9_]{0,63}$/.test(value) ? value : '';
}

async function httpError(label: string, response: Response): Promise<string> {
  let code = '';
  try {
    const body = await response.clone().json();
    code = safeErrorCode(body?.error?.status);
  } catch {
    // Status code is still useful when upstream returned a non-JSON response.
  }
  return `${label} HTTP ${response.status}${code ? ` (${code})` : ''}`;
}

export async function getAccessToken(store: Store, fetcher: FetchLike, saJson: string): Promise<string> {
  const cached = await store.getKV('fcm:access');
  if (cached && typeof cached === 'object' && Number((cached as { exp?: unknown }).exp) > Date.now() / 1000 + 60) {
    return String((cached as { token?: unknown }).token || '');
  }
  const jwt = await serviceToken(saJson);
  const response = await fetchWithTimeout(fetcher, 'https://oauth2.googleapis.com/token', {
    method: 'POST',
    headers: { 'content-type': 'application/x-www-form-urlencoded' },
    body: `grant_type=urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Ajwt-bearer&assertion=${encodeURIComponent(jwt)}`,
  }, FCM_TIMEOUT_MS, 'FCM OAuth');
  if (!response.ok) throw new Error(await httpError('FCM OAuth', response));
  const payload = await response.json();
  if (typeof payload?.access_token !== 'string' || !payload.access_token) throw new Error('FCM OAuth response invalid');
  await store.setKV('fcm:access', { token: payload.access_token, exp: Math.floor(Date.now() / 1000) + Number(payload.expires_in || 3600) });
  return payload.access_token;
}

export interface FcmDeliveryReport {
  sent: number;
  attempted: number;
  error: string;
}

export async function sendFcmDetailed(
  store: Store,
  fetcher: FetchLike,
  saJson: string,
  item: Partial<NewsItem>,
  type: 'news_alert' | 'digest' | 'budget' | 'test',
  action: 'OPEN_NEWS' | 'OPEN_DEBATE' | 'OPEN_BUDGET' = 'OPEN_NEWS',
): Promise<FcmDeliveryReport> {
  if (!saJson) return { sent: 0, attempted: 0, error: 'FCM not configured' };

  let sa: { project_id?: unknown };
  try {
    sa = JSON.parse(saJson);
    if (typeof sa?.project_id !== 'string' || !sa.project_id.trim()) return { sent: 0, attempted: 0, error: 'FCM service account invalid' };
  } catch {
    return { sent: 0, attempted: 0, error: 'FCM service account invalid' };
  }

  let token: string;
  let devices;
  try {
    token = await getAccessToken(store, fetcher, saJson);
    devices = await store.getDevices();
  } catch (error) {
    const message = error instanceof Error ? error.message : '';
    const safe = /^FCM OAuth HTTP \d+(?: \([A-Z0-9_]+\))?$/.test(message) || message === 'FCM OAuth timeout'
      ? message
      : 'FCM authorization failed';
    return { sent: 0, attempted: 0, error: safe };
  }
  if (!devices.length) return { sent: 0, attempted: 0, error: 'No FCM device' };

  const results = await Promise.all(devices.map(async (device) => {
    const payload = fcmPayload(item, type, action);
    payload.message.token = device.fcm_token;
    try {
      const response = await fetchWithTimeout(fetcher, `https://fcm.googleapis.com/v1/projects/${encodeURIComponent(sa.project_id as string)}/messages:send`, {
        method: 'POST',
        headers: { authorization: `Bearer ${token}`, 'content-type': 'application/json' },
        body: JSON.stringify(payload),
      }, FCM_TIMEOUT_MS, 'FCM');
      if (response.ok) return { sent: true, error: '' };
      const error = await httpError('FCM', response);
      if (response.status === 404 || response.status === 410) {
        try { await store.removeDevice(device.device_id); } catch { /* A stale-token cleanup must not hide delivery status. */ }
      }
      return { sent: false, error };
    } catch (error) {
      const timedOut = error instanceof Error && error.message === 'FCM timeout';
      return { sent: false, error: timedOut ? 'FCM timeout' : 'FCM network error' };
    }
  }));
  const sent = results.filter((result) => result.sent).length;
  const failures = [...new Set(results.filter((result) => !result.sent).map((result) => result.error))];
  return {
    sent,
    attempted: devices.length,
    error: failures.length ? failures.slice(0, 3).join('; ') : '',
  };
}

export async function sendFcm(
  store: Store,
  fetcher: FetchLike,
  saJson: string,
  item: Partial<NewsItem>,
  type: 'news_alert' | 'digest' | 'budget' | 'test',
  action: 'OPEN_NEWS' | 'OPEN_DEBATE' | 'OPEN_BUDGET' = 'OPEN_NEWS',
): Promise<number> {
  return (await sendFcmDetailed(store, fetcher, saJson, item, type, action)).sent;
}
