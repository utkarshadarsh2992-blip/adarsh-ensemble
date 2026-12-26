import test from 'node:test';
import assert from 'node:assert/strict';
import {
  BUNDLED_ROUTE_CHAINS, DEFAULT_MODELS, DEFAULT_PROVIDERS,
  ControllerFault, sanitizeReport, secureRandomBase64Url, sha256Hex, safeFaultResponse, validateConfig,
} from '../functions/_shared/controller.ts';
import { handleControllerDevice } from '../functions/controller-device/index.ts';

function validConfig() {
  return {
    schema_version: 1,
    providers: structuredClone(DEFAULT_PROVIDERS),
    models: structuredClone(DEFAULT_MODELS),
    routes: {},
    quality: {},
    limits: {},
  };
}

function validReport() {
  return {
    day_utc: new Date().toISOString().slice(0, 10),
    totals: { req: 3, tok: 120 },
    providers: [{
      id: 'groq', name: 'Groq', set: 1, req: 3, tok: 120, limits: 'discarded',
      keys: [{ slot: 1, set: true, state: 'ok', cool_s: 0, req: 3, tok: 120, models: [{
        model: 'openai/gpt-oss-120b', label: 'gpt-oss-120b', req: 3, tok: 120,
        req_limit: 100, tok_limit: 1000, frac: 0.12, out_s: 0, cool_s: 0,
        rpm: 30, tpm: 8000, min_req: 1, min_tok: 50, prompt: 'do not keep me',
      }] }],
    }],
    features: { standard: 2, unknown_feature: 800 },
    days: [{ day: new Date().toISOString().slice(0, 10), req: 3, tok: 120, by: { groq: 3, unsupported: 100 } }],
    truth: { answers: 1, ok: 1, shak: 0, galat: 0 },
    standard: { state: 'ok', left: 0.8 },
    margin: 0.95,
    reserve: 0.8,
    reset_in_s: 100,
    prompt: 'never persist arbitrary extra fields',
  };
}

test('bundled seed and all bundled route defaults validate', () => {
  const config = validConfig();
  const result = validateConfig(config);
  assert.equal(result.schema_version, 1);
  assert.equal(result.models.length, 38);
  assert.equal(Object.keys(result.providers).length, 6);
  assert.deepEqual(result.routes, {});
  assert.deepEqual(result.quality, {});
  assert.deepEqual(result.limits, {});
  assert.deepEqual(result.timeouts.modes, {
    standard: 300, verified: 480, physics: 480, math: 480, business: 480, coding: 480,
  });
  assert.equal(result.timeouts.modelDefaultSeconds, 301);
  assert.deepEqual(result.timeouts.models, {});
  assert.deepEqual(result.timeouts.website, {
    callSeconds: 240, callBudgetSeconds: 420, generationSeconds: 7200,
  });
  assert.equal(Object.keys(BUNDLED_ROUTE_CHAINS).length, 103);
  assert.deepEqual(BUNDLED_ROUTE_CHAINS['feature:website'], [
    'glm-5.3-flash', 'gemini-3.8-flash', 'nemotron-ultra', 'gpt-oss-20b', 'laguna-xs-2.1',
  ]);
  assert.deepEqual(BUNDLED_ROUTE_CHAINS['feature:website2d'], [
    'kimi-k3.1-pro', 'laguna-xs-2.1', 'glm-5.3-flash', 'nemotron-ultra',
  ]);
  assert.deepEqual(BUNDLED_ROUTE_CHAINS['feature:website3d'], [
    'kimi-k3.1-pro', 'laguna-xs-2.1', 'glm-5.3-flash', 'nemotron-ultra',
    'nemotron-super-vl', 'nemotron-lightning', 'nemotron-nano-omni',
  ]);
  assert.equal('standard:single' in BUNDLED_ROUTE_CHAINS, false);
});

test('Controller accepts bounded mode/model timeouts and normalizes partial v1 values', () => {
  const explicit = {
    ...validConfig(),
    timeouts: {
      modes: { standard: 900, math: 600 },
      modelDefaultSeconds: 240,
      models: { 'gpt-oss-120b': 360 },
      website: { callSeconds: 5, generationSeconds: 7200 },
    },
  };
  const result = validateConfig(explicit);
  assert.equal(result.timeouts.modes.standard, 900);
  assert.equal(result.timeouts.modes.math, 600);
  assert.equal(result.timeouts.modes.coding, 480);
  assert.equal(result.timeouts.modelDefaultSeconds, 240);
  assert.equal(result.timeouts.models['gpt-oss-120b'], 360);
  assert.deepEqual(result.timeouts.website, {
    callSeconds: 5, callBudgetSeconds: 420, generationSeconds: 7200,
  });
  const upperBounds = validateConfig({ ...validConfig(), timeouts: {
    modes: { standard: 3600 }, modelDefaultSeconds: 3600, models: { 'gpt-oss-120b': 3600 },
    website: { callSeconds: 3600, callBudgetSeconds: 3600, generationSeconds: 7200 },
  } });
  assert.equal(upperBounds.timeouts.modes.standard, 3600);
  assert.equal(upperBounds.timeouts.modelDefaultSeconds, 3600);
  assert.equal(upperBounds.timeouts.models['gpt-oss-120b'], 3600);
  assert.deepEqual(upperBounds.timeouts.website, {
    callSeconds: 3600, callBudgetSeconds: 3600, generationSeconds: 7200,
  });

  for (const timeouts of [
    { modes: { unknown: 60 } },
    { modes: { standard: 4 } },
    { modes: { standard: 3601 } },
    { modes: { standard: 30.5 } },
    { modelDefaultSeconds: 0 },
    { modelDefaultSeconds: 3601 },
    { models: { missingModel: 60 } },
    { models: { 'gpt-oss-120b': true } },
    { models: { 'gpt-oss-120b': 3601 } },
    { website: { unknown: 60 } },
    { website: { callSeconds: 4 } },
    { website: { callSeconds: 3601 } },
    { website: { callBudgetSeconds: 3601 } },
    { website: { generationSeconds: 7201 } },
    { website: { callSeconds: 5.5 } },
    { website: { callSeconds: true } },
    { website: { callSeconds: null } },
  ]) {
    assert.throws(() => validateConfig({ ...validConfig(), timeouts }));
  }
});

test('accepts valid partial overrides and only the permitted extra fields', () => {
  const config = validConfig();
  config.routes = {
    'mode:standard:theorist': ['gpt-oss-20b', 'gemini-3.5-flash-lite', 'nemotron-lightning'],
    'mode:verified:architect': ['gemma-4-31b-g', 'gpt-oss-120b', 'nemotron-super-vl', 'gemini-3.1-flash-lite'],
  };
  config.quality = { truthLevel: 'strict', factCheck: 'auto', builtInWebSearch: true, audit: false };
  config.limits = { groq: { daily_tokens: 200000, daily_requests: 1000 } };
  assert.equal(validateConfig(config).routes['mode:standard:theorist'].length, 3);
  const bad = validConfig();
  (bad.models[0].extra as Record<string, unknown>).tools = [];
  assert.throws(() => validateConfig(bad));
});

test('rejects unknown provider hosts, insecure URLs, URL credentials, ports, queries, hashes, traversal, and chat endpoints', () => {
  const invalid = [
    'http://api.groq.com/openai/v1',
    'https://evil.example/openai/v1',
    'https://user@api.groq.com/openai/v1',
    'https://api.groq.com:443/openai/v1',
    'https://api.groq.com/openai/v1?key=x',
    'https://api.groq.com/openai/v1#hash',
    'https://api.groq.com/a/../openai/v1',
    'https://api.groq.com/a/%2e%2e/openai/v1',
    'https://api.groq.com/openai/v1/chat/completions',
  ];
  for (const base_url of invalid) {
    const config = validConfig();
    config.providers.groq.base_url = base_url;
    assert.throws(() => validateConfig(config), `expected rejection: ${base_url}`);
  }
  const cloudflare = validConfig();
  cloudflare.providers.cloudflare.base_url = 'https://api.cloudflare.com/client/v4/accounts/123456/ai/v1';
  assert.throws(() => validateConfig(cloudflare));
});

test('open_models_server accepts HTTPS custom hosts and loopback HTTP, but never LAN HTTP or unsafe URL parts', () => {
  for (const base_url of [
    'https://laptop.example.test/v1',
    'https://tailnet.example.test:8443/openai/v1',
    'http://127.0.0.1:11434/v1',
    'http://[::1]:8080/v1',
  ]) {
    const config = validConfig();
    config.providers.open_models_server.base_url = base_url;
    config.models.push({ label: 'laptop-qwen', provider: 'open_models_server', model: 'ollama/qwen3.2:latest', enabled: true, extra: {} });
    const result = validateConfig(config);
    assert.equal(result.providers.open_models_server.base_url, base_url);
    assert.equal(result.models.at(-1)?.model, 'ollama/qwen3.2:latest');
  }
  for (const base_url of [
    'http://192.168.1.20:11434/v1',
    'https://user:pass@laptop.example/v1',
    'https://laptop.example:65536/v1',
    'https://laptop.example/v1?key=secret',
    'https://laptop.example/openai/../v1',
    'https://laptop.example/v1/chat/completions',
  ]) {
    const config = validConfig();
    config.providers.open_models_server.base_url = base_url;
    assert.throws(() => validateConfig(config), `expected rejection: ${base_url}`);
  }
});

test('all Standard and nonstandard role routes require core providers and a different-provider first fallback', () => {
  const standard = validConfig();
  standard.routes = { 'mode:standard:architect': ['gemini-3.8-flash', 'gpt-oss-120b'] };
  assert.throws(() => validateConfig(standard));
  const missingCore = validConfig();
  missingCore.routes = { 'mode:math:judge': ['gpt-oss-120b', 'qwen3.8-27b', 'nemotron-ultra'] };
  assert.throws(() => validateConfig(missingCore));
  const sameProviderFirstFallback = validConfig();
  sameProviderFirstFallback.routes = { 'utility:quick': ['gpt-oss-120b', 'gpt-oss-20b', 'nemotron-ultra', 'gemini-3.8-flash'] };
  assert.throws(() => validateConfig(sameProviderFirstFallback));
  const duplicate = validConfig();
  duplicate.routes = { 'utility:quick': ['gpt-oss-120b', 'gpt-oss-120b', 'nemotron-ultra', 'gemini-3.8-flash'] };
  assert.throws(() => validateConfig(duplicate));
});

test('Website team routes require exact enabled distinct rosters but not fallback provider coverage', () => {
  const config = validConfig();
  const team2d = ['kimi-k3.1-pro', 'laguna-xs-2.1', 'glm-5.3-flash', 'nv-nemotron-ultra'];
  const team3d = ['kimi-k3.1-pro', 'laguna-xs-2.1', 'glm-5.3-flash', 'nemotron-ultra',
    'nemotron-super-vl', 'nemotron-lightning', 'nemotron-nano-omni'];
  config.routes = { 'feature:website2d': team2d, 'feature:website3d': team3d };
  assert.deepEqual(validateConfig(config).routes, config.routes);

  // Legacy v1 docs may omit team overrides; unavailable defaults are handled by Website build preflight.
  const legacy = validConfig();
  legacy.models = legacy.models.filter((model) => model.label !== 'nemotron-nano-omni');
  assert.deepEqual(validateConfig(legacy).routes, {});
  const legacyDisabled = validConfig();
  legacyDisabled.models = legacyDisabled.models.map((model) => model.label === 'nemotron-nano-omni'
    ? { ...model, enabled: false } : model);
  assert.doesNotThrow(() => validateConfig(legacyDisabled));

  for (const routes of [
    { 'feature:website2d': team2d.slice(0, 3) },
    { 'feature:website2d': [...team2d.slice(0, 3), team2d[0]] },
    { 'feature:website2d': [...team2d.slice(0, 3), 'not-in-registry'] },
    { 'feature:website3d': Array(7).fill('kimi-k3.1-pro') },
  ]) {
    assert.throws(() => validateConfig({ ...validConfig(), routes }));
  }
  const disabled = validConfig();
  disabled.models = disabled.models.map((model) => model.label === 'glm-5.3-flash'
    ? { ...model, enabled: false } : model);
  disabled.routes = { 'feature:website2d': team2d };
  assert.throws(() => validateConfig(disabled));
});

test('Website team routes reject different labels for the same provider/model identity', () => {
  const config = validConfig();
  const primary = config.models.find((model) => model.label === 'kimi-k3.1-pro')!;
  const alias = config.models.find((model) => model.label === 'laguna-xs-2.1')!;
  alias.provider = primary.provider;
  alias.model = primary.model;
  config.routes = { 'feature:website2d': ['kimi-k3.1-pro', 'laguna-xs-2.1', 'glm-5.3-flash', 'nemotron-ultra'] };
  assert.throws(() => validateConfig(config), (error: any) =>
    error?.details?.invalid_routes?.some((row: any) => row.reason === 'duplicate-model-identity'));
});

test('unused disabled models are permitted, but removed bundled references fail with actionable route labels', () => {
  const config = validConfig();
  config.models = config.models.map((model) => model.label === 'nemotron-nano-omni' ? { ...model, enabled: false } : model);
  assert.doesNotThrow(() => validateConfig(config));
  config.models = config.models.filter((model) => model.label !== 'nemotron-ultra');
  assert.throws(() => validateConfig(config), (error: any) => {
    const routes = error?.details?.invalid_routes as Array<Record<string, unknown>> | undefined;
    return Array.isArray(routes) && routes.some((route) => route.reason === 'unavailable-model' &&
      (route.unavailable_labels as string[] | undefined)?.includes('nemotron-ultra'));
  });
});

test('report sanitizer emits only whitelisted aggregate fields and known provider/features', () => {
  const clean = sanitizeReport(validReport());
  assert.equal(clean.day_utc, new Date().toISOString().slice(0, 10));
  assert.equal('prompt' in clean, false);
  const providers = clean.providers as Array<Record<string, unknown>>;
  assert.equal(providers[0].name, 'Groq');
  assert.equal('limits' in providers[0], false);
  const keys = providers[0].keys as Array<Record<string, unknown>>;
  const models = keys[0].models as Array<Record<string, unknown>>;
  assert.equal('prompt' in models[0], false);
  assert.deepEqual(clean.features, { standard: 2 });
  const days = clean.days as Array<Record<string, unknown>>;
  assert.deepEqual(days[0].by, { groq: 3 });
});

test('report rejects invalid dates, unbounded counters, invalid providers and excessive history', () => {
  const invalidDate = validReport();
  invalidDate.day_utc = '2026-99-99';
  assert.throws(() => sanitizeReport(invalidDate));
  const tooLarge = validReport();
  tooLarge.totals.req = 1_000_000_000_001;
  assert.throws(() => sanitizeReport(tooLarge));
  const unknownProvider = validReport();
  (unknownProvider.providers[0] as Record<string, unknown>).id = 'arbitrary';
  assert.throws(() => sanitizeReport(unknownProvider));
});

test('report preserves separate opaque key generations and snapshot timestamps without accepting credentials', () => {
  const report = validReport();
  const old = { ...report.providers[0].keys[0], generation: 'a'.repeat(32), active: false };
  const current = { ...old, generation: 'b'.repeat(32), active: true, req: 1, tok: 12,
    tracked_since_day: report.day_utc, api_key: 'never-copy-this' };
  (report.providers[0] as Record<string, unknown>).keys = [old, current];
  const clean = sanitizeReport({ ...report, sampled_at: 1234567890000 });
  const keys = (clean.providers as any[])[0].keys;
  assert.equal(keys.length, 2);
  assert.equal(keys[1].generation, current.generation);
  assert.equal(keys[1].active, true);
  assert.equal(keys[1].tok, 12);
  assert.equal('api_key' in keys[1], false);
  assert.equal(clean.sampled_at, 1234567890000);
  (report.providers[0] as Record<string, unknown>).keys = [current, { ...current, generation: 'c'.repeat(32) }];
  assert.throws(() => sanitizeReport(report), 'two current keys cannot occupy the same slot');
  (report.providers[0] as Record<string, unknown>).keys = [{ ...current, generation: 'gsk_secret' }];
  assert.throws(() => sanitizeReport(report), 'the generation field only accepts a fixed opaque ID');
});

test('random pairing code/token sizes are URL-safe and token has 256 bits; SHA-256 is hex', async () => {
  const code = secureRandomBase64Url(24);
  const token = secureRandomBase64Url(32);
  assert.equal(code.length, 32);
  assert.equal(token.length, 43);
  assert.match(code, /^[A-Za-z0-9_-]+$/);
  assert.match(token, /^[A-Za-z0-9_-]+$/);
  assert.match(await sha256Hex(token), /^[0-9a-f]{64}$/);
});

test('Cloudflare requires the same local account path as the native adapter', () => {
  for (const base_url of [
    'https://api.cloudflare.com/wrong/{CLOUDFLARE_ACCOUNT_ID}/ai/v1',
    'https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/{CLOUDFLARE_ACCOUNT_ID}/ai/v1',
  ]) {
    const config = validConfig();
    config.providers.cloudflare.base_url = base_url;
    assert.throws(() => validateConfig(config));
  }
  const config = validConfig();
  config.providers.groq.base_url = 'https://API.GROQ.COM/openai/v1';
  assert.doesNotThrow(() => validateConfig(config));
});

test('historical unavailable Standard quota is honest unknown, not a fake live balance', () => {
  const report = validReport();
  report.standard = { state: 'unknown', left: 0 };
  assert.deepEqual(sanitizeReport(report).standard, { state: 'unknown', left: 0 });
});

test('complete key ledgers are explicit, timestamped and generation-aware; legacy reports remain compatible', () => {
  const report = validReport();
  const complete = { ...report, sampled_at: Date.now(), providers: report.providers.map((provider) => ({
    ...provider, keys_complete: true, keys: provider.keys.map((key) => ({ ...key, active: true, generation: 'a'.repeat(32) })),
  })) };
  assert.equal((sanitizeReport(complete).providers as any[])[0].keys_complete, true);
  assert.throws(() => sanitizeReport({ ...complete, sampled_at: undefined }));
  assert.throws(() => sanitizeReport({ ...complete, providers: [{ ...complete.providers[0], keys: report.providers[0].keys }] }));
  assert.equal('keys_complete' in (sanitizeReport(report).providers as any[])[0], false);
});

test('device CORS reflects only configured controller origins', async () => {
  const previous = Deno.env.get('ALLOWED_ORIGINS');
  Deno.env.set('ALLOWED_ORIGINS', 'https://adarshctl-pc68aukk.manus.space,capacitor://localhost');
  try {
    const evil = await handleControllerDevice(new Request('https://example.test', {
      method: 'OPTIONS', headers: { origin: 'https://evil.example' },
    }));
    assert.equal(evil.status, 204);
    assert.equal(evil.headers.get('access-control-allow-origin'), null);
    const allowed = await handleControllerDevice(new Request('https://example.test', {
      method: 'OPTIONS', headers: { origin: 'capacitor://localhost' },
    }));
    assert.equal(allowed.headers.get('access-control-allow-origin'), 'capacitor://localhost');
  } finally {
    if (previous === undefined) Deno.env.delete('ALLOWED_ORIGINS');
    else Deno.env.set('ALLOWED_ORIGINS', previous);
  }
});

test('pairing cooldown has a bounded, non-internal error message', async () => {
  const response = safeFaultResponse(new ControllerFault(429, 'rate_limited'));
  assert.equal(response.status, 429);
  const body = await response.json();
  assert.equal(body.error.code, 'rate_limited');
  assert.match(body.error.message, /Pairing code limit/);
});
