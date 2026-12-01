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
  assert.match(html, /value="780"/);
});

test("Timeouts renders Website controls even for an older config with no Website timer object", () => {
  const old: Config = { ...config, timeouts: { ...config.timeouts, website: undefined } };
  const html = renderToStaticMarkup(createElement(Timeouts, { ...props, config: old }));
  assert.match(html, /Website timeouts/);
  assert.match(html, /value="240"/);
  assert.match(html, /value="420"/);
  assert.match(html, /value="780"/);
  assert.match(html, /Mode timeouts/);
  assert.match(html, /Model call timeouts/);
});
