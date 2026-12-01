# Website Builder (Coding mode > Build website)

Static websites only (HTML, CSS, JavaScript, SVG, JSON, text). Generated content is never rendered in the main app WebView. If you open Preview, client-side JavaScript runs inside the separate offline sandbox described below. Nothing is uploaded, hosted or published.

## Flow
Coding mode > **Build website** (starter chip, and a drawer entry that exists only in Coding mode) > describe the site >
`plan` (optional questions + proposed pages/look, you confirm) > `generate` > revise in plain language / view and edit files >
**Open preview** (separate sandboxed screen) > **Export ZIP** (to Downloads/Adarsh). The project shows three separate facts:
*Generated*, *Previewed*, *Exported*; the last two are recorded only after the preview really opened / the ZIP really saved.

## Model routing (no new provider code)
`site_builder._route()` = `mode_plans.get("coding").spec("specialist")`: the Coding mode's configured specialist route, which the
Controller can re-point. Every call goes through `llm.chat`, so Controller-disabled models are never called (`llm._enabled_chain`),
key slots, rate limits, timeouts and usage accounting are the existing ones. If the whole route is disabled the build fails with a
clear message; no model is hard-coded here. Nemotron/Kimi are used only if the Controller has them enabled in that route.
Note (existing behaviour of `llm._enabled_chain`): when every model of a chain is disabled, llm falls back to the Controller's own
`DISABLED_SUBSTITUTES` list (registry models the owner configured). It never reaches outside the registry.

## Limits (site_builder.py, all tested)
40 files, 200 KB per file, 1 MB total, paths <= 100 chars / 4 levels, whitelist path grammar, extensions
`.html .htm .css .js .json .svg .txt .md .webmanifest`, `index.html` required, no duplicates (case-insensitive), no secrets in output.
One model call + at most ONE repair call per action; 5 versions kept per project; 50 revisions per project; 30 projects.
Per-attempt timeout 240 s, per-call budget 420 s, whole action 900 s (`ANDROID_SITE_TIMEOUT_S`). Stop cancels the model calls.

## Storage
`<files>/engine/sites/<id>/versions/vNNNN/...` + `meta.json`. A version is built in a temp folder, renamed into place, then
`meta.json` is replaced atomically. A failed generation/revision never touches the last good version. Re-generating over an
existing project needs `confirm_replace` (the old version is kept).

## Preview isolation
The main WebView exposes `AdarshNative` to every frame and its CSP says `frame-src 'none'`, so the preview is NOT an iframe there.
`SitePreviewActivity` is its own screen/WebView: generated client-side JavaScript is enabled, but there is no JS interface, file/content access, or DOM storage. Third-party cookies are disabled; the WebView's first-party cookie policy is unchanged. Network is blocked (`blockNetworkLoads`, every foreign request answered 403, CSP `connect-src 'none'`), files are served from one version folder through `SitePreviewPolicy` (no `..`, no symlinks, allow-listed types). External links open outside only after a tap and a confirmation.

## Storage scope
On Android, projects are app-private to the device. The optional server adapter uses its configured `SITES_DIR`; projects on that route are shared by that backend instance, not partitioned by user. Keep that route owner-only/single-tenant unless per-user authorization and storage are added.

## Tests
`tests/test_site_builder.py`, `tests/test_site_preview_contract.py`, `ui/tests/site.test.cjs` (plain node, no jsdom needed).
Kotlin is covered at source-contract level only; it needs an Android build and a real device to be verified.
