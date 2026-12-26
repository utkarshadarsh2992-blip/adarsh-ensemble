export const PROVIDERS = [
  "groq",
  "openrouter",
  "gemini",
  "nvidia",
  "cloudflare",
  "open_models_server",
] as const;
export type Provider = (typeof PROVIDERS)[number];
export const NAMES: Record<Provider, string> = {
  groq: "Groq",
  openrouter: "OpenRouter",
  gemini: "Gemini",
  nvidia: "NVIDIA",
  cloudflare: "Cloudflare",
  open_models_server: "Laptop / self-hosted",
};
export const HOSTS: Record<Provider, string> = {
  groq: "api.groq.com",
  openrouter: "openrouter.ai",
  gemini: "generativelanguage.googleapis.com",
  nvidia: "integrate.api.nvidia.com",
  cloudflare: "api.cloudflare.com",
  open_models_server: "custom HTTPS host or localhost loopback",
};
export type Model = {
  label: string;
  provider: Provider;
  model: string;
  enabled: boolean;
  extra: Record<string, string>;
};
export const modelIdentity = (model: Model): string => `${model.provider}\u0000${model.model}`;
export type Quality = {
  truthLevel?: "strict" | "balanced" | "creative";
  factCheck?: "off" | "auto" | "always";
  builtInWebSearch?: boolean;
  /** Standard chat may use the non-Groq models of utility:quick (owner order). */
  standardOtherProviders?: boolean;
  standardNoFallback?: boolean;
  audit?: boolean;
  ground?: boolean;
  research?: boolean;
  review?: boolean;
  debate?: boolean;
};
export type Mode = "standard" | "verified" | "physics" | "math" | "business" | "coding";
export type WebsiteTimeouts = {
  callSeconds: number;
  callBudgetSeconds: number;
  generationSeconds: number;
};
export const DEFAULT_WEBSITE_TIMEOUTS: WebsiteTimeouts = {
  callSeconds: 240,
  callBudgetSeconds: 420,
  generationSeconds: 7200,
};
export type WebsiteTeamMode = "2d" | "3d";
export const WEBSITE_TEAM_ROUTES: Record<WebsiteTeamMode, string> = {
  "2d": "feature:website2d",
  "3d": "feature:website3d",
};
export const DEFAULT_WEBSITE_TEAMS: Record<WebsiteTeamMode, readonly string[]> = {
  "2d": ["kimi-k3.1-pro", "laguna-xs-2.1", "glm-5.3-flash", "nemotron-ultra"],
  "3d": ["kimi-k3.1-pro", "laguna-xs-2.1", "glm-5.3-flash", "nemotron-ultra", "nemotron-super-vl", "nemotron-lightning", "nemotron-nano-omni"],
};
const WEBSITE_TEAM_SIZES: Record<WebsiteTeamMode, number> = { "2d": 4, "3d": 7 };
export function websiteTimeoutMaximum(key: keyof WebsiteTimeouts): number {
  return key === "generationSeconds" ? 7200 : 3600;
}
export function timeoutSecondsValid(value: number, maximum = 3600): boolean {
  return Number.isInteger(value) && value >= 5 && value <= maximum;
}
export type Timeouts = {
  modes: Record<Mode, number>;
  modelDefaultSeconds: number;
  models: Record<string, number>;
  website?: WebsiteTimeouts;
};
export type Config = {
  schema_version: 1;
  providers: Record<Provider, { base_url: string }>;
  models: Model[];
  routes: Record<string, string[]>;
  quality: Quality;
  timeouts: Timeouts;
  limits: Partial<
    Record<Provider, { daily_tokens?: number; daily_requests?: number }>
  >;
};
export type ModelUsage = {
  model: string;
  label: string;
  req: number;
  tok: number;
  req_limit: number;
  tok_limit: number;
};
export type UsageProvider = {
  id: Provider;
  name: string;
  req: number;
  tok: number;
  set?: number;
  keys?: {
    slot: number;
    set: boolean;
    generation?: string;
    active?: boolean;
    tracked_since_day?: string;
    req: number;
    tok: number;
    state: string;
    models: ModelUsage[];
  }[];
};
export type Report = {
  day_utc: string;
  sampled_at?: number;
  totals: { req: number; tok: number };
  providers: UsageProvider[];
  features?: Record<string, number>;
  truth?: Record<string, number>;
  days?: {
    day: string;
    req: number;
    tok: number;
    by: Record<string, number>;
  }[];
};
export type Device = {
  id: string;
  name: string;
  last_seen: string | null;
  revoked_at: string | null;
  config_revision: number;
  applied_revision?: number | null;
};
export type State = {
  ok: true;
  revision: number;
  config: Config;
  devices: Device[];
  usage: {
    device_id: string;
    day_utc: string;
    report: Report;
    updated_at: string;
  }[];
  history: {
    revision: number;
    created_at: string;
    actor_id: string;
    reason: string;
  }[];
  next_cursor?: string;
};
export const number = (n: number) => new Intl.NumberFormat("en-IN").format(n);
export function endpointError(provider: Provider, raw: string): string | null {
  try {
    if (
      raw.includes("\\") ||
      /[\s\u0000-\u001f]/.test(raw) ||
      raw.includes("%") ||
      /(?:\/\.\.?\/)/i.test(raw)
    )
      return "Unsafe endpoint path.";
    if (provider === "open_models_server") {
      const u = new URL(raw);
      const authority = raw.match(/^[a-z]+:\/\/([^/]+)/i)?.[1] ?? "";
      if (
        (u.protocol !== "https:" && u.protocol !== "http:") ||
        !u.hostname || u.username || u.password || u.search || u.hash ||
        !/^(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::\d{1,5})?$/.test(authority) ||
        (u.port !== "" && (Number(u.port) < 1 || Number(u.port) > 65535))
      ) return "Laptop / self-hosted endpoint ka URL invalid hai.";
      const host = u.hostname.toLowerCase().replace(/^\[|\]$/g, "");
      if (host.startsWith(".") || host.endsWith(".") || host.includes(".."))
        return "Endpoint host invalid hai.";
      if (u.protocol === "http:" && !["localhost", "127.0.0.1", "::1"].includes(host))
        return "LAN HTTP allowed nahi hai; HTTPS/Tailnet use karo.";
      if (/\/(?:chat\/completions)\/?$/i.test(u.pathname))
        return "Base URL do; chat/completions nahi.";
      return null;
    }
    const u = new URL(raw.replace("{CLOUDFLARE_ACCOUNT_ID}", "LOCAL_ACCOUNT"));
    const authority = raw.match(/^https:\/\/([^/]+)/i)?.[1]?.toLowerCase();
    if (
      u.protocol !== "https:" ||
      u.hostname !== HOSTS[provider] ||
      authority !== HOSTS[provider] ||
      u.username ||
      u.password ||
      u.port ||
      u.search ||
      u.hash
    )
      return `Sirf HTTPS ${HOSTS[provider]} allowed hai.`;
    if (
      raw.endsWith("/chat/completions") ||
      raw.includes("..") ||
      /\{/.test(raw.replace("{CLOUDFLARE_ACCOUNT_ID}", ""))
    )
      return "Base URL do; chat/completions nahi.";
    if (
      provider === "cloudflare" &&
      (raw.split("{CLOUDFLARE_ACCOUNT_ID}").length !== 2 ||
        !raw.includes("/accounts/{CLOUDFLARE_ACCOUNT_ID}/"))
    )
      return "Cloudflare account placeholder zaroori hai; ID app mein rahegi.";
    return null;
  } catch {
    return "Valid HTTPS endpoint chahiye.";
  }
}
export function modelError(m: Model): string | null {
  if (!/^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$/.test(m.label))
    return "Label: 1–60 letters, numbers, dots, hyphens.";
  if (
    !m.model.trim() ||
    m.model.length > 128 ||
    /[\s\u0000-\u001f]/.test(m.model) || !/^[A-Za-z0-9@][A-Za-z0-9._:/@+-]{0,127}$/.test(m.model)
  )
    return "Valid provider model ID chahiye (max 200).";
  if (!PROVIDERS.includes(m.provider)) return "Unsupported provider.";
  return null;
}
export function routeError(
  key: string,
  labels: string[],
  config: Config,
): string | null {
  const teamMode = (Object.keys(WEBSITE_TEAM_ROUTES) as WebsiteTeamMode[])
    .find((mode) => WEBSITE_TEAM_ROUTES[mode] === key);
  if (teamMode) {
    if (labels.length !== WEBSITE_TEAM_SIZES[teamMode])
      return `Choose exactly ${WEBSITE_TEAM_SIZES[teamMode]} Website ${teamMode.toUpperCase()} team models.`;
    if (new Set(labels).size !== labels.length)
      return "Each Website team role needs a different model.";
    const models = labels.map((label) => config.models.find((model) => model.label === label && model.enabled));
    if (models.some((model) => !model))
      return "Every Website team role needs an existing enabled model.";
    if (new Set(models.map((model) => modelIdentity(model!))).size !== models.length)
      return "Every Website team role needs a different provider/model identity.";
    return null;
  }
  if (
    !labels.length ||
    labels.length > 10 ||
    new Set(labels).size !== labels.length
  )
    return "1–10 unique models choose karo.";
  const models = labels.map((l) =>
    config.models.find((m) => m.label === l && m.enabled),
  );
  if (models.some((m) => !m))
    return "Disabled ya missing model chain mein nahi aa sakta.";
  const p = models.map((m) => m!.provider);
  if (
    !["groq", "openrouter", "gemini"].every((id) => p.includes(id as Provider))
  )
    return "Fallback mein Groq, OpenRouter aur Gemini teeno chahiye.";
  if (p[0] === p[1]) return "Pehla fallback primary se alag provider ka ho.";
  return null;
}
export function aggregate(
  state: State | null,
  day = new Date().toISOString().slice(0, 10),
) {
  const reports =
    state?.usage.filter((u) => u.day_utc === day).map((u) => u.report) ?? [];
  const providers = PROVIDERS.map((id) => ({
    id,
    name: NAMES[id],
    req: reports.reduce(
      (s, r) => s + (r.providers.find((p) => p.id === id)?.req ?? 0),
      0,
    ),
    tok: reports.reduce(
      (s, r) => s + (r.providers.find((p) => p.id === id)?.tok ?? 0),
      0,
    ),
  }));
  return {
    reports,
    providers,
    req: reports.reduce((s, r) => s + r.totals.req, 0),
    tok: reports.reduce((s, r) => s + r.totals.tok, 0),
  };
}

export type DetachResult =
  | { ok: true; routes: Record<string, string[]>; changed: string[] }
  | { ok: false; error: string };

/**
 * Remove (or disable) `label` from every route that uses it, so the model can be
 * removed in one step. Each touched chain keeps the app's rules (1-10 unique models,
 * Groq + OpenRouter + Gemini present, first fallback from another provider): when
 * removing the label breaks a rule, another enabled model of the missing provider is
 * added to the end of that chain. The result is returned as full route overrides.
 */
export function detachModelFromRoutes(
  config: Config,
  defaults: Record<string, string[]>,
  label: string,
): DetachResult {
  const after: Config = {
    ...config,
    models: config.models.filter((m) => m.label !== label),
  };
  const keys = new Set([...Object.keys(defaults), ...Object.keys(config.routes)]);
  const routes = { ...config.routes };
  const changed: string[] = [];
  const providerOf = (l: string) => after.models.find((m) => m.label === l)?.provider;
  for (const key of keys) {
    const current = Object.hasOwn(config.routes, key)
      ? config.routes[key]
      : defaults[key];
    if (!current || !current.includes(label)) continue;
    let chain = current.filter((l) => l !== label);
    if ((Object.values(WEBSITE_TEAM_ROUTES) as string[]).includes(key)) {
      const issue = routeError(key, chain, after);
      if (issue) return { ok: false, error: `${key}: ${issue}` };
      routes[key] = chain;
      changed.push(key);
      continue;
    }
    for (let guard = 0; guard < 12; guard++) {
      const issue = routeError(key, chain, after);
      if (!issue) break;
      const have = new Set(chain.map(providerOf));
      const missing = (["groq", "openrouter", "gemini"] as const).find(
        (p) => !have.has(p),
      );
      if (missing) {
        const pick = after.models.find(
          (m) => m.enabled && m.provider === missing && !chain.includes(m.label),
        );
        if (!pick || chain.length >= 10)
          return { ok: false, error: `${key}: ${missing} ka koi enabled model nahi mila.` };
        chain = [...chain, pick.label];
        continue;
      }
      if (chain.length >= 2 && providerOf(chain[0]) === providerOf(chain[1])) {
        const j = chain.findIndex((l, i) => i > 1 && providerOf(l) !== providerOf(chain[0]));
        if (j < 0)
          return { ok: false, error: `${key}: doosre provider ka fallback nahi mila.` };
        chain = [chain[0], chain[j], ...chain.filter((_, i) => i !== 0 && i !== j)];
        continue;
      }
      return { ok: false, error: `${key}: ${issue}` };
    }
    if (routeError(key, chain, after))
      return { ok: false, error: `${key}: chain theek nahi ban payi.` };
    routes[key] = chain;
    changed.push(key);
  }
  return { ok: true, routes, changed };
}
/** Route whose Groq entries drive the direct Standard chat (Groq-only, in order). */
export const STANDARD_ROUTE = "utility:quick";
function quickBase(config: Config, bundled: Record<string, string[]>) {
  const raw = config.routes[STANDARD_ROUTE] ?? bundled[STANDARD_ROUTE] ?? [];
  return raw.filter((label) =>
    config.models.some((m) => m.label === label && m.enabled),
  );
}
/** True when the owner let Standard chat use other providers (needs an explicit utility:quick route). */
export function standardOtherOn(config: Config): boolean {
  return config.quality.standardOtherProviders === true;
}
/** Standard never falls back to another model (always primary only). */
export function standardNoFallbackOn(_config: Config): boolean {
  return true;
}
export function setStandardNoFallback(config: Config, on: boolean): Config {
  const quality = { ...config.quality };
  if (on) quality.standardNoFallback = true;
  else delete quality.standardNoFallback;
  return { ...config, quality };
}
/** Models Standard chat will call, primary first (what the app resolves at runtime). */
export function standardChain(
  config: Config,
  bundled: Record<string, string[]>,
): string[] {
  const explicit = Object.hasOwn(config.routes, STANDARD_ROUTE);
  if (standardOtherOn(config) && explicit) {
    return quickBase(config, bundled).slice(0, 1);
  }
  const groq = (label: string) =>
    config.models.find((m) => m.label === label)?.provider === "groq";
  // Standard calls only its primary Groq model; there is no fallback model.
  return quickBase(config, bundled).filter(groq).slice(0, 1);
}
/** Turn "Standard may use other providers" on/off. On pins the current utility:quick chain as an override. */
export function setStandardOtherProviders(
  config: Config,
  on: boolean,
  bundled: Record<string, string[]>,
): { ok: true; config: Config } | { ok: false; error: string } {
  const quality = { ...config.quality };
  if (on) quality.standardOtherProviders = true;
  else {
    delete quality.standardOtherProviders;
    delete quality.standardNoFallback;
  }
  const routes = { ...config.routes };
  if (on && !Object.hasOwn(routes, STANDARD_ROUTE)) {
    const chain = quickBase(config, bundled);
    const issue = routeError(STANDARD_ROUTE, chain, config);
    if (issue) return { ok: false, error: issue };
    routes[STANDARD_ROUTE] = chain;
  }
  if (!on && !standardChain({ ...config, quality, routes }, bundled).length)
    return { ok: false, error: "Groq-only ke liye utility:quick mein ek enabled Groq model chahiye." };
  return { ok: true, config: { ...config, quality, routes } };
}
/**
 * Make `label` the Standard primary (Groq only, unless other providers are allowed).
 * The utility:quick chain becomes [label, other-provider fallbacks..., same-provider models...]
 * so it keeps the Groq + OpenRouter + Gemini coverage and a different-provider first fallback.
 */
export function setStandardPrimary(
  config: Config,
  label: string,
  bundled: Record<string, string[]>,
): { ok: true; config: Config } | { ok: false; error: string } {
  const model = config.models.find((m) => m.label === label);
  const other = standardOtherOn(config);
  if (!model || !model.enabled || (!other && model.provider !== "groq"))
    return {
      ok: false,
      error: other
        ? "Standard mode ke liye enabled model choose karo."
        : "Standard mode sirf enabled Groq model use karta hai.",
    };
  const providerOf = (l: string) =>
    config.models.find((m) => m.label === l)?.provider;
  const base = quickBase(config, bundled).filter((l) => l !== label);
  let chain = [
    label,
    ...base.filter((l) => providerOf(l) !== model.provider),
    ...base.filter((l) => providerOf(l) === model.provider),
  ];
  for (const need of ["groq", "openrouter", "gemini"] as Provider[]) {
    if (chain.some((l) => providerOf(l) === need)) continue;
    const extra = config.models.find((m) => m.enabled && m.provider === need);
    if (extra) chain.splice(1, 0, extra.label);
  }
  chain = chain.slice(0, 10);
  const next = { ...config, routes: { ...config.routes, [STANDARD_ROUTE]: chain } };
  const issue = routeError(STANDARD_ROUTE, chain, next);
  return issue ? { ok: false, error: issue } : { ok: true, config: next };
}

export const WEBSITE_ROUTE = "feature:website";
export function websiteTeam(
  config: Config,
  bundled: Record<string, string[]>,
  mode: WebsiteTeamMode,
): string[] {
  const key = WEBSITE_TEAM_ROUTES[mode];
  return [...(config.routes[key] ?? bundled[key] ?? DEFAULT_WEBSITE_TEAMS[mode])];
}
/** Change one team role without applying generic fallback coverage or substituting other roles. */
export function setWebsiteTeamMember(
  config: Config,
  mode: WebsiteTeamMode,
  index: number,
  label: string,
  bundled: Record<string, string[]>,
): { ok: true; config: Config } | { ok: false; error: string } {
  const selected = config.models.find((model) => model.label === label && model.enabled);
  if (!selected) return { ok: false, error: "Choose an existing enabled Website team model." };
  const team = websiteTeam(config, bundled, mode);
  if (!Number.isInteger(index) || index < 0 || index >= WEBSITE_TEAM_SIZES[mode] || team.length !== WEBSITE_TEAM_SIZES[mode])
    return { ok: false, error: `Website ${mode.toUpperCase()} team requires ${WEBSITE_TEAM_SIZES[mode]} roles.` };
  if (team.some((existing, role) => role !== index && existing === label))
    return { ok: false, error: "A model can fill only one role in this Website team." };
  team[index] = label;
  return {
    ok: true,
    config: { ...config, routes: { ...config.routes, [WEBSITE_TEAM_ROUTES[mode]]: team } },
  };
}
export function websiteTimeouts(config: Config): WebsiteTimeouts {
  return { ...DEFAULT_WEBSITE_TIMEOUTS, ...config.timeouts.website };
}
export function websiteChain(config: Config, bundled: Record<string, string[]>): string[] {
  return [...(config.routes[WEBSITE_ROUTE] ?? bundled[WEBSITE_ROUTE] ?? [])];
}
/** Change only Website's route; keep enabled fallback coverage and all other settings untouched. */
export function setWebsitePrimary(
  config: Config,
  label: string,
  bundled: Record<string, string[]>,
): { ok: true; config: Config } | { ok: false; error: string } {
  const selected = config.models.find((model) => model.label === label && model.enabled);
  if (!selected) return { ok: false, error: "Choose an enabled Website model." };
  const enabled = config.models.filter((model) => model.enabled);
  const byLabel = new Map(enabled.map((model) => [model.label, model]));
  const existing = websiteChain(config, bundled).filter((item) => item !== label && byLabel.has(item));
  const firstFallback = existing.find((item) => byLabel.get(item)!.provider !== selected.provider)
    ?? enabled.find((model) => model.provider !== selected.provider)?.label;
  const chain = [label];
  if (firstFallback) chain.push(firstFallback);
  for (const provider of ["groq", "openrouter", "gemini"] as Provider[]) {
    if (chain.some((item) => byLabel.get(item)!.provider === provider)) continue;
    const candidate = existing.find((item) => byLabel.get(item)!.provider === provider)
      ?? enabled.find((model) => model.provider === provider)?.label;
    if (candidate) chain.push(candidate);
  }
  for (const item of existing) {
    if (!chain.includes(item) && chain.length < 10) chain.push(item);
  }
  const issue = routeError(WEBSITE_ROUTE, chain, config);
  if (issue) return { ok: false, error: issue };
  return { ok: true, config: { ...config, routes: { ...config.routes, [WEBSITE_ROUTE]: chain } } };
}
