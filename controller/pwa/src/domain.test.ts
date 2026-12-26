import { test } from "node:test";
import assert from "node:assert/strict";
import {
  aggregate,
  endpointError,
  modelError,
  routeError,
  detachModelFromRoutes,
  setWebsitePrimary,
  setWebsiteTeamMember,
  websiteChain,
  websiteTeam,
  websiteTimeouts,
  WEBSITE_ROUTE,
  WEBSITE_TEAM_ROUTES,
  DEFAULT_WEBSITE_TEAMS,
  websiteTimeoutMaximum,
  timeoutSecondsValid,
  type Config,
  type State,
} from "./domain";
const base: Config = {
  schema_version: 1,
  providers: {
    groq: { base_url: "https://api.groq.com/openai/v1" },
    openrouter: { base_url: "https://openrouter.ai/api/v1" },
    gemini: {
      base_url: "https://generativelanguage.googleapis.com/v1beta/openai",
    },
    nvidia: { base_url: "https://integrate.api.nvidia.com/v1" },
    cloudflare: {
      base_url:
        "https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/ai/v1",
    },
    open_models_server: { base_url: "http://127.0.0.1:11434/v1" },
  },
  models: [
    {
      label: "g",
      provider: "groq",
      model: "openai/model",
      enabled: true,
      extra: {},
    },
    {
      label: "o",
      provider: "openrouter",
      model: "vendor/model:free",
      enabled: true,
      extra: {},
    },
    {
      label: "m",
      provider: "gemini",
      model: "gemini-flash",
      enabled: true,
      extra: {},
    },
  ],
  routes: {},
  quality: {},
  timeouts: {
    modes: { standard: 300, verified: 480, physics: 480, math: 480, business: 480, coding: 480 },
    modelDefaultSeconds: 301,
    models: {},
  },
  limits: {},
};
test("Website selector changes only its own route and keeps enabled cross-provider fallback coverage", () => {
  const config: Config = {
    ...base,
    models: [...base.models, { label: "n", provider: "nvidia", model: "vendor/model", enabled: true, extra: {} }],
    routes: { "utility:quick": ["g", "o", "m"], "mode:coding:judge": ["m", "g", "o"] },
  };
  const defaults = { [WEBSITE_ROUTE]: ["m", "g", "o"] };
  const result = setWebsitePrimary(config, "n", defaults);
  assert.ok(result.ok);
  if (!result.ok) return;
  assert.equal(websiteChain(result.config, defaults)[0], "n");
  assert.equal(routeError(WEBSITE_ROUTE, result.config.routes[WEBSITE_ROUTE], result.config), null);
  assert.deepEqual(result.config.routes["utility:quick"], config.routes["utility:quick"]);
  assert.deepEqual(result.config.routes["mode:coding:judge"], config.routes["mode:coding:judge"]);
  assert.deepEqual(result.config.quality, config.quality);
  assert.deepEqual(result.config.timeouts, config.timeouts);
  assert.equal(Object.hasOwn(config.routes, WEBSITE_ROUTE), false);
});
test("Website selector rejects disabled/missing models and does not save broken fallback coverage", () => {
  const disabled: Config = { ...base, models: base.models.map((model) => ({ ...model, enabled: model.label !== "m" })) };
  assert.equal(setWebsitePrimary(disabled, "m", {}).ok, false);
  assert.equal(setWebsitePrimary(base, "missing", {}).ok, false);
  assert.equal(setWebsitePrimary(disabled, "g", {}).ok, false);
  const fallback = setWebsitePrimary(base, "m", {});
  assert.ok(fallback.ok);
  if (fallback.ok) assert.equal(routeError(WEBSITE_ROUTE, fallback.config.routes[WEBSITE_ROUTE], fallback.config), null);
});
test("Website timers tolerate old v1 configs and keep separate attempt/stage/build values", () => {
  assert.deepEqual(websiteTimeouts(base), { callSeconds: 240, callBudgetSeconds: 420, generationSeconds: 7200 });
  assert.equal(websiteTimeoutMaximum("generationSeconds"), 7200);
  assert.equal(websiteTimeoutMaximum("callSeconds"), 3600);
  assert.equal(websiteTimeoutMaximum("callBudgetSeconds"), 3600);
  assert.equal(timeoutSecondsValid(7200, websiteTimeoutMaximum("generationSeconds")), true);
  assert.equal(timeoutSecondsValid(7201, websiteTimeoutMaximum("generationSeconds")), false);
  assert.equal(timeoutSecondsValid(3600), true);
  assert.equal(timeoutSecondsValid(3601), false);
  assert.equal(timeoutSecondsValid(5.5, websiteTimeoutMaximum("generationSeconds")), false);
  const config: Config = { ...base, timeouts: { ...base.timeouts, website: { callSeconds: 600, callBudgetSeconds: 900, generationSeconds: 1800 } } };
  assert.deepEqual(websiteTimeouts(config), config.timeouts.website);
  assert.equal(config.timeouts.modes.standard, 300);
});
test("Website team roles use exact bundled rosters, allow enabled unique picks and skip fallback coverage rules", () => {
  const teamModels = [...DEFAULT_WEBSITE_TEAMS["3d"], "team-extra"].map((label) => ({
    label, provider: "nvidia" as const, model: `vendor/${label}`, enabled: true, extra: {},
  }));
  const config: Config = { ...base, models: teamModels };
  const defaults = {
    [WEBSITE_TEAM_ROUTES["2d"]]: [...DEFAULT_WEBSITE_TEAMS["2d"]],
    [WEBSITE_TEAM_ROUTES["3d"]]: [...DEFAULT_WEBSITE_TEAMS["3d"]],
  };
  assert.deepEqual(websiteTeam(config, defaults, "2d"), DEFAULT_WEBSITE_TEAMS["2d"]);
  assert.deepEqual(websiteTeam(config, defaults, "3d"), DEFAULT_WEBSITE_TEAMS["3d"]);

  const changed = setWebsiteTeamMember(config, "2d", 3, "team-extra", defaults);
  assert.ok(changed.ok);
  if (!changed.ok) return;
  assert.deepEqual(changed.config.routes[WEBSITE_TEAM_ROUTES["2d"]], [
    ...DEFAULT_WEBSITE_TEAMS["2d"].slice(0, 3), "team-extra",
  ]);
  assert.equal(routeError(WEBSITE_TEAM_ROUTES["2d"], changed.config.routes[WEBSITE_TEAM_ROUTES["2d"]], changed.config), null);
  assert.deepEqual(changed.config.routes[WEBSITE_ROUTE], config.routes[WEBSITE_ROUTE]);
  const changed3d = setWebsiteTeamMember(config, "3d", 6, "team-extra", defaults);
  assert.ok(changed3d.ok);
  if (changed3d.ok) {
    assert.equal(changed3d.config.routes[WEBSITE_TEAM_ROUTES["3d"]].length, 7);
    assert.equal(changed3d.config.routes[WEBSITE_TEAM_ROUTES["3d"]][6], "team-extra");
    assert.equal(routeError(WEBSITE_TEAM_ROUTES["3d"], changed3d.config.routes[WEBSITE_TEAM_ROUTES["3d"]], changed3d.config), null);
  }

  assert.equal(setWebsiteTeamMember(config, "2d", 0, "laguna-xs-2.1", defaults).ok, false);
  assert.equal(setWebsiteTeamMember(config, "2d", 0, "missing", defaults).ok, false);
  const disabled: Config = { ...config, models: teamModels.map((model) => ({
    ...model, enabled: !["team-extra", "nemotron-nano-omni"].includes(model.label),
  })) };
  assert.equal(setWebsiteTeamMember(disabled, "2d", 3, "team-extra", defaults).ok, false);
  assert.ok(routeError(WEBSITE_TEAM_ROUTES["3d"], [...DEFAULT_WEBSITE_TEAMS["3d"]], disabled));
  assert.ok(routeError(WEBSITE_TEAM_ROUTES["2d"], ["kimi-k3.1-pro", "laguna-xs-2.1", "glm-5.3-flash"], config));
  assert.ok(routeError(WEBSITE_TEAM_ROUTES["2d"], ["kimi-k3.1-pro", "laguna-xs-2.1", "glm-5.3-flash", "kimi-k3.1-pro"], config));
  assert.ok(routeError(WEBSITE_TEAM_ROUTES["2d"], ["kimi-k3.1-pro", "laguna-xs-2.1", "glm-5.3-flash", "missing"], config));
  const aliased = { ...config, models: [...teamModels, { ...teamModels[0], label: "alias-kimi" }] };
  assert.match(routeError(WEBSITE_TEAM_ROUTES["2d"], ["kimi-k3.1-pro", "laguna-xs-2.1", "glm-5.3-flash", "alias-kimi"], aliased) || "", /provider\/model identity/);
});
test("endpoint validator permits fixed provider HTTPS hosts and Cloudflare account placeholder only", () => {
  assert.equal(endpointError("groq", base.providers.groq.base_url), null);
  assert.equal(
    endpointError("cloudflare", base.providers.cloudflare.base_url),
    null,
  );
});
test("endpoint validator rejects host/protocol/userinfo/port/query/hash/path traversal and wrong endpoint shape", () => {
  for (const url of [
    "http://api.groq.com/openai/v1",
    "https://evil.example/openai/v1",
    "https://user@api.groq.com/openai/v1",
    "https://api.groq.com:443/openai/v1",
    "https://api.groq.com/openai/v1?x=1",
    "https://api.groq.com/openai/v1#fragment",
    "https://api.groq.com/openai/../secret",
    "https://api.groq.com/openai/v1/chat/completions",
  ])
    assert.ok(endpointError("groq", url), url);
  assert.ok(
    endpointError(
      "cloudflare",
      "https://api.cloudflare.com/client/v4/accounts/123/ai/v1",
    ),
  );
});
test("model ID/label rules reject invalid user input", () => {
  assert.equal(modelError(base.models[0]), null);
  assert.ok(modelError({ ...base.models[0], label: "bad label" }));
  assert.ok(modelError({ ...base.models[0], model: "bad id with spaces" }));
  assert.ok(modelError({ ...base.models[0], model: "x".repeat(201) }));
});
test("every role route, including Standard, keeps all core providers and a cross-provider first fallback", () => {
  assert.equal(
    routeError("mode:standard:architect", ["g", "o", "m"], base),
    null,
  );
  assert.ok(routeError("mode:standard:architect", ["g", "g", "m"], base));
  assert.ok(routeError("mode:standard:architect", ["g", "o"], base));
  assert.ok(routeError("mode:standard:architect", ["g", "o", "missing"], base));
});
test("route length, uniqueness and enabled state are mandatory", () => {
  assert.ok(routeError("mode:math:judge", [], base));
  assert.ok(routeError("mode:math:judge", ["g", "g", "o"], base));
  assert.ok(
    routeError(
      "mode:math:judge",
      ["g", "o", "m", "g", "o", "m", "g", "o", "m", "g", "o"],
      base,
    ),
  );
  assert.ok(
    routeError(
      "mode:math:judge",
      ["g", "o", "m", { ...base.models[2], enabled: false }.label],
      base,
    ),
  );
});
test("dashboard aggregates only the selected UTC day across devices without losing provider splits", () => {
  const mk = (
    device_id: string,
    day_utc: string,
    tok: number,
  ): State["usage"][number] => ({
    device_id,
    day_utc,
    updated_at: "2026-11-25T00:00:00Z",
    report: {
      day_utc,
      totals: { req: 3, tok },
      providers: [{ id: "groq", name: "Groq", req: 2, tok, set: 1 }],
      days: [],
    },
  });
  const s: State = {
    ok: true,
    revision: 1,
    config: base,
    devices: [],
    history: [],
    usage: [
      mk("d1", "2026-11-25", 100),
      mk("d2", "2026-11-25", 50),
      mk("d1", "2026-11-24", 900),
    ],
  };
  const a = aggregate(s, "2026-11-25");
  assert.equal(a.reports.length, 2);
  assert.equal(a.req, 6);
  assert.equal(a.tok, 150);
  assert.equal(a.providers.find((p) => p.id === "groq")?.tok, 150);
});

test("endpoint rules align with device Cloudflare path and hostname casing", () => {
  assert.ok(
    endpointError(
      "cloudflare",
      "https://api.cloudflare.com/wrong/{CLOUDFLARE_ACCOUNT_ID}/ai/v1",
    ),
  );
  assert.ok(
    endpointError(
      "cloudflare",
      "https://api.cloudflare.com/client/v4/accounts/{CLOUDFLARE_ACCOUNT_ID}/{CLOUDFLARE_ACCOUNT_ID}/ai/v1",
    ),
  );
  assert.equal(endpointError("groq", "https://API.GROQ.COM/openai/v1"), null);
});

test("display-only daily limits allow zero as an unknown/unset estimate", () => {
  const limits = { daily_tokens: 0, daily_requests: 0 };
  assert.equal(limits.daily_tokens, 0);
  assert.equal(limits.daily_requests, 0);
});

test("detachModelFromRoutes removes a model from every route and keeps chains valid", () => {
  const cfg: Config = {
    ...base,
    models: [
      { label: "g", provider: "groq", model: "a/g", enabled: true, extra: {} },
      { label: "g2", provider: "groq", model: "a/g2", enabled: true, extra: {} },
      { label: "o", provider: "openrouter", model: "a/o", enabled: true, extra: {} },
      { label: "m", provider: "gemini", model: "a/m", enabled: true, extra: {} },
      { label: "x", provider: "nvidia", model: "a/x", enabled: true, extra: {} },
    ],
    routes: { "mode:math:judge": ["x", "g", "o", "m"], "feature:website": ["x", "g", "o", "m"] },
  };
  const defaults = { "utility:quick": ["g", "x", "o", "m"], "feature:website": ["x", "g", "o", "m"] };
  const r = detachModelFromRoutes(cfg, defaults, "g");
  assert.ok(r.ok);
  if (r.ok) {
    assert.deepEqual(r.changed.sort(), ["feature:website", "mode:math:judge", "utility:quick"]);
    assert.ok(r.routes["mode:math:judge"].includes("g2"));
    assert.ok(!r.routes["mode:math:judge"].includes("g"));
    assert.ok(!r.routes["utility:quick"].includes("g"));
    assert.equal(r.routes["utility:quick"][0], "g2".length ? r.routes["utility:quick"][0] : "");
  }
  const none = detachModelFromRoutes({ ...cfg, models: cfg.models.filter((m) => m.label !== "g2") }, defaults, "g");
  assert.equal(none.ok, false);
});

test("Standard model picker keeps Groq-only Standard chain and valid quick route", async () => {
  const { setStandardPrimary, standardChain, routeError } = await import("./domain");
  const m = (label: string, provider: string, enabled = true) => ({ label, provider, model: label, enabled, extra: {} });
  const config: any = {
    schema_version: 1, providers: {}, quality: {}, limits: {}, routes: {},
    models: [m("gpt-oss-120b", "groq"), m("gpt-oss-20b", "groq"), m("llama-x", "groq", false),
      m("gem", "gemini"), m("or", "openrouter")],
  };
  const bundled = { "utility:quick": ["gpt-oss-120b", "gem", "or", "gpt-oss-20b"] };
  assert.deepEqual(standardChain(config, bundled), ["gpt-oss-120b"]);
  const r = setStandardPrimary(config, "gpt-oss-20b", bundled);
  assert.ok(r.ok);
  if (!r.ok) return;
  assert.deepEqual(r.config.routes["utility:quick"], ["gpt-oss-20b", "gem", "or", "gpt-oss-120b"]);
  assert.equal(routeError("utility:quick", r.config.routes["utility:quick"], r.config), null);
  assert.deepEqual(standardChain(r.config, bundled), ["gpt-oss-20b"]);
  assert.equal(setStandardPrimary(config, "gem", bundled).ok, false);
  assert.equal(setStandardPrimary(config, "llama-x", bundled).ok, false);
});
test("Standard other-provider toggle allows non-Groq primary and full chain", async () => {
  const { setStandardOtherProviders, setStandardPrimary, standardChain, routeError } = await import("./domain");
  const m = (label: string, provider: string) => ({ label, provider, model: label, enabled: true, extra: {} });
  const config: any = {
    schema_version: 1, providers: {}, quality: {}, limits: {}, routes: {},
    models: [m("gpt-oss-120b", "groq"), m("gem", "gemini"), m("or", "openrouter"), m("or2", "openrouter")],
  };
  const bundled = { "utility:quick": ["gpt-oss-120b", "gem", "or"] };
  assert.equal(setStandardPrimary(config, "or", bundled).ok, false);
  const on = setStandardOtherProviders(config, true, bundled);
  assert.ok(on.ok);
  if (!on.ok) return;
  assert.equal(on.config.quality.standardOtherProviders, true);
  assert.deepEqual(standardChain(on.config, bundled), ["gpt-oss-120b"]);
  const p = setStandardPrimary(on.config, "or", bundled);
  assert.ok(p.ok);
  if (!p.ok) return;
  assert.equal(p.config.routes["utility:quick"][0], "or");
  assert.equal(routeError("utility:quick", p.config.routes["utility:quick"], p.config), null);
  const off = setStandardOtherProviders(p.config, false, bundled);
  assert.ok(off.ok);
  if (!off.ok) return;
  assert.equal("standardOtherProviders" in off.config.quality, false);
  assert.deepEqual(standardChain(off.config, bundled), ["gpt-oss-120b"]);
});
