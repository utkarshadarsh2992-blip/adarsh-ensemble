# Website mode

Website is a standalone mode, separate from Coding. Open it from the mode picker or the app drawer. It does not change the selected chat mode, and the existing Coding model route is unchanged.

Static websites only (HTML, CSS, JavaScript, SVG, JSON, text). Generated content is never rendered in the main app WebView. If you open Preview, client-side JavaScript runs inside the separate offline sandbox described below. Nothing is uploaded, hosted or published.

## Flow

Choose **Website** > describe the site > `plan` (optional questions + proposal; you confirm) > `generate` > revise in plain language / view and edit files > **Open preview** (separate sandboxed screen) > **Export ZIP** (to Downloads/Adarsh). The project shows three separate facts: *Generated*, *Previewed*, *Exported*; the last two are recorded only after the preview really opened / ZIP really saved.

## Model routing

`site_builder._route()` reads `config.WEBSITE_BUILDER`, independently of `mode_plans.get("coding").spec("specialist")`. Controller uses the exact route key `feature:website`; the PWA Routing editor shows **Website · builder model**. Its bundled primary is GLM-5.3 Flash (NVIDIA), followed by Gemini 3.8 Flash, Nemotron Ultra, GPT-OSS 20B, and Laguna XS 2.1. The owner can edit this chain separately from every Coding route. Changing `mode:coding:specialist` does not change Website, and changing `feature:website` does not change Coding.

Every call still goes through `llm.chat`, so Controller-disabled models are never called (`llm._enabled_chain`), key slots, rate limits, timeouts and usage accounting remain shared infrastructure. If the Website route is disabled, the build fails with a clear message; the Builder has no provider client or API key of its own. When all models of a chain are disabled, `llm._enabled_chain` may use the Controller's configured `DISABLED_SUBSTITUTES`; it never reaches outside the registry.

## Limits (site_builder.py, all tested)

40 saved files, 200 KB per file, 1 MB total, paths <= 100 chars / 4 levels, whitelist path grammar, extensions `.html .htm .css .js .json .svg .txt .md .webmanifest`, `index.html` required, no duplicates (case-insensitive), no secrets in output. New builds use a compact manifest (at most 6 generated files), then generate each file as raw text in its own bounded model call. A unique completion marker and `finish_reason` check reject truncation; one short retry is allowed per invalid manifest/file. Nothing is written until every file passes validation. Generation/revision has a shared 780 s budget by default (Android request timeout: 900 s); per-model attempt timeout is 240 s and each route call has a 420 s budget. Five versions are kept per project; 50 revisions per project; 30 projects. Stop cancels the model calls.

## Storage

`<files>/engine/sites/<id>/versions/vNNNN/...` + `meta.json`. A version is built in a temp folder, renamed into place, then `meta.json` is replaced atomically. A failed generation/revision never touches the last good version. Re-generating over an existing project needs `confirm_replace` (the old version is kept).

## Preview isolation

The main WebView exposes `AdarshNative` to every frame and its CSP says `frame-src 'none'`, so the preview is NOT an iframe there. The preview is its own screen/WebView: generated JavaScript is enabled, but there is no JS interface, file/content access, or DOM storage. Third-party cookies are disabled; the WebView's first-party cookie policy is unchanged. Network is blocked (`blockNetworkLoads`, every foreign request answered 403, CSP `connect-src 'none'`), files are served from one version folder through `SitePreviewPolicy` (no `..`, no symlinks, allow-listed types). External links open outside only after a tap and a confirmation.

## Storage scope

On Android, projects are app-private to the device. The optional server adapter uses its configured `SITES_DIR`; projects on that route are shared by that backend instance, not partitioned by user. Keep that route owner-only/single-tenant unless per-user authorization and storage are added.

## Tests

`tests/test_site_builder.py`, `tests/test_site_preview_contract.py`, `tests/test_controller_config.py`, `ui/tests/site.test.cjs`, and `controller/pwa/src/domain.test.ts`. Kotlin is covered at source-contract level only; it needs an Android build and a real device to be verified.
