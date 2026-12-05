import { test } from "node:test";
import assert from "node:assert/strict";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import Website from "./components/Website";
import Timeouts from "./components/Timeouts";
import bundled from "./bundled.json";
import type { Config } from "./domain";

const config = bundled as Config;
const props = { config, onChange: (_next: Config) => {}, editable: false };

test("Controller Website page visibly includes an independent enabled-model selector and all Website timers", () => {
  const html = renderToStaticMarkup(createElement(Website, props));
  assert.match(html, /aria-label="Website primary model"/);
  assert.match(html, /Website model/);
  assert.match(html, /Website model attempt/);
  assert.match(html, /Website AI stage/);
  assert.match(html, /Website build \/ revision/);
  assert.match(html, /Standard and Coding models stay unchanged/);
  assert.match(html, /Website 2d team role 4 model/);
  assert.match(html, /Website 3d team role 7 model/);
  assert.match(html, /4 distinct roles/);
  assert.match(html, /7 distinct roles/);
  assert.match(html, /value="7200"/);
  assert.match(html, /max="7200"/);
  assert.match(html, /Team rosters are independent of the Website fallback route/);
});

test("Timeouts renders Website controls even for an older config with no Website timer object", () => {
  const old: Config = { ...config, timeouts: { ...config.timeouts, website: undefined } };
  const html = renderToStaticMarkup(createElement(Timeouts, { ...props, config: old }));
  assert.match(html, /Website timeouts/);
  assert.match(html, /value="240"/);
  assert.match(html, /value="420"/);
  assert.match(html, /value="7200"/);
  assert.match(html, /AI calls 5–3600 sec · total build 5–7200 sec/);
  assert.match(html, /Mode timeouts/);
  assert.match(html, /Model call timeouts/);
});

test("Website teams visibly flag an unavailable bundled member without silently replacing it", () => {
  const unavailable: Config = {
    ...config,
    models: config.models.map((model) => model.label === "nemotron-nano-omni"
      ? { ...model, enabled: false } : model),
  };
  const html = renderToStaticMarkup(createElement(Website, { ...props, config: unavailable }));
  assert.match(html, /nemotron-nano-omni · unavailable/);
  assert.match(html, /Every Website team role needs an existing enabled model\./);
  // It appears only as the current unavailable option, never as an enabled choice.
  assert.equal((html.match(/value="nemotron-nano-omni"/g) ?? []).length, 1);
});

test("Website role selectors hide alternate labels for a provider/model already assigned to another role", () => {
  const first = config.models.find((model) => model.label === "kimi-k3.1-pro")!;
  const aliased: Config = { ...config, models: [...config.models, { ...first, label: "kimi-alias" }] };
  const html = renderToStaticMarkup(createElement(Website, { ...props, config: aliased }));
  const roleTwo = html.match(/<select aria-label="Website 2d team role 2 model"[\s\S]*?<\/select>/)?.[0] ?? "";
  assert.doesNotMatch(roleTwo, /value="kimi-alias"/);
});
