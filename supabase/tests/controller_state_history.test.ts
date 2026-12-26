import { assertEquals, assertThrows } from 'https://deno.land/std@0.224.0/assert/mod.ts';
import { DEFAULT_MODELS, DEFAULT_PROVIDERS, sanitizeReport, sanitizeStoredReport } from '../functions/_shared/controller.ts';
import { handleControllerAdmin } from '../functions/controller-admin/index.ts';

function dayAgo(days: number): string {
  return new Date(Date.parse(new Date().toISOString().slice(0, 10) + 'T00:00:00Z') - days * 86_400_000).toISOString().slice(0, 10);
}
function report() {
  return {
    day_utc: dayAgo(12), totals: { req: 2, tok: 100 }, providers: [], features: { standard: 2 },
    days: [{ day: dayAgo(18), req: 1, tok: 50, by: {} }, { day: dayAgo(12), req: 2, tok: 100, by: {} }],
    truth: { answers: 1, ok: 1, shak: 0, galat: 0 }, standard: { state: 'unknown', left: 0 },
    margin: 0.9, reserve: 0.8, reset_in_s: 0, prompt: 'PRIVATE-EXTRA-DO-NOT-EMIT',
  };
}

Deno.test('stored snapshot trims expired nested history without rewriting the report or loosening uploads', () => {
  const stored = report();
  const before = JSON.stringify(stored);
  assertThrows(() => sanitizeReport(stored));
  const clean = sanitizeStoredReport(stored, stored.day_utc);
  assertEquals(clean.days, [stored.days[1]]);
  assertEquals(clean.totals, stored.totals);
  assertEquals('prompt' in clean, false);
  assertEquals(JSON.stringify(stored), before);
});

Deno.test('stored history still rejects row-day mismatches, future dates, invalid counters and malformed history', () => {
  const stored = report();
  assertThrows(() => sanitizeStoredReport(stored, dayAgo(11)));
  assertThrows(() => sanitizeStoredReport({ ...stored, days: [{ ...stored.days[1], day: dayAgo(-1) }] }, stored.day_utc));
  assertThrows(() => sanitizeStoredReport({ ...stored, totals: { req: -1, tok: 0 } }, stored.day_utc));
  assertThrows(() => sanitizeStoredReport({ ...stored, days: [{ ...stored.days[0], day: '2026-99-99' }] }, stored.day_utc));
  assertThrows(() => sanitizeStoredReport({ ...stored, days: [stored.days[0], stored.days[0]] }, stored.day_utc));
  assertThrows(() => sanitizeStoredReport({ ...stored, day_utc: dayAgo(14) }, dayAgo(14)));
});

Deno.test('authenticated state handler returns 200 for an aged valid snapshot and performs only reads', async () => {
  const originalFetch = globalThis.fetch;
  const envNames = ['SUPABASE_URL', 'SUPABASE_ANON_KEY', 'SUPABASE_SERVICE_ROLE_KEY', 'ALLOWED_ORIGINS'];
  const originalEnv = envNames.map(name => Deno.env.get(name));
  const owner = '11111111-1111-4111-8111-111111111111';
  const stored = report();
  const requests: string[] = [];
  Deno.env.set('SUPABASE_URL', 'https://controller-test.invalid');
  Deno.env.set('SUPABASE_ANON_KEY', 'unit-placeholder-publishable-key');
  Deno.env.set('SUPABASE_SERVICE_ROLE_KEY', 'unit-placeholder-service-key');
  Deno.env.set('ALLOWED_ORIGINS', 'https://controller-ui.invalid');
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const request = new Request(input, init);
    const url = new URL(request.url);
    assertEquals(request.method, 'GET');
    requests.push(url.pathname);
    let body: unknown;
    if (url.pathname === '/auth/v1/user') body = { id: owner, email: 'owner@example.invalid', email_confirmed_at: '2026-01-01T00:00:00Z' };
    else if (url.pathname.endsWith('/controller_admins')) body = { user_id: owner, email: 'owner@example.invalid' };
    else if (url.pathname.endsWith('/controller_config_revisions') && url.searchParams.get('select') === 'revision,config') body = { revision: 22, config: {
      schema_version: 1, providers: DEFAULT_PROVIDERS, models: DEFAULT_MODELS, routes: {}, quality: {}, limits: {},
    }};
    else if (url.pathname.endsWith('/controller_config_revisions')) body = [];
    else if (url.pathname.endsWith('/controller_devices')) body = [];
    else if (url.pathname.endsWith('/controller_usage_snapshots')) body = [{ device_id: owner, day_utc: stored.day_utc, report: stored, updated_at: stored.day_utc + 'T12:00:00Z' }];
    else throw new Error('Unexpected external test request: ' + url.pathname);
    return new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } });
  };
  try {
    const response = await handleControllerAdmin(new Request('https://controller-test.invalid/functions/v1/controller-admin', {
      method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: 'Bearer unit-placeholder-owner-token', Origin: 'https://controller-ui.invalid' },
      body: JSON.stringify({ action: 'state' }),
    }));
    assertEquals(response.status, 200);
    const body = await response.json();
    assertEquals(body.ok, true);
    assertEquals(body.revision, 22);
    assertEquals(body.usage[0].report.days, [stored.days[1]]);
    assertEquals(JSON.stringify(body).includes('PRIVATE-EXTRA-DO-NOT-EMIT'), false);
    assertEquals(response.headers.get('Access-Control-Allow-Origin'), 'https://controller-ui.invalid');
    assertEquals(requests.length, 6);
  } finally {
    globalThis.fetch = originalFetch;
    envNames.forEach((name, index) => originalEnv[index] === undefined ? Deno.env.delete(name) : Deno.env.set(name, originalEnv[index]!));
  }
});
