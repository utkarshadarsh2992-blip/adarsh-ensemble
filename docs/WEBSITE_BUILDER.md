# Website Builder

Website is a dedicated workspace, separate from Coding and chat. Open **Website** from the mode picker or app drawer. It does not change your selected chat mode. Websites are static HTML, CSS, JavaScript, SVG, JSON and text; this feature does not add a server, public hosting or publishing.

## Build and refine

Start with a brief, review the proposed pages and visual direction, then choose optional tap-to-select answers or type your own. **Skip questions / use proposal** builds without those answers. A successful build opens the saved project with change requests, Files, Preview and ZIP export. Generated, Previewed and Exported are separate facts; preview/export markers are recorded only after those actions actually happen.

The activity panel shows actual engine stages: planning, creating the file manifest, writing or repairing file N/total, validating and saving. Elapsed time is not a fabricated completion percentage. A failure remains visible with its reason; it does not silently reset the screen. Retry reuses the previous request while its inputs are unchanged. Briefs, planning answers, edits and the last good project are kept on failure. A malformed success response is treated as an error, not as a completed site.

## Phone-local storage and privacy

The Android engine stores project versions at `<files>/engine/sites/<id>/versions/vNNNN/...`, alongside `meta.json`. The current draft, plan, answers, revision conversation, unsaved file edit, error and latest job metadata are stored in the fixed app-private `<files>/engine/sites/.workspace.json`. Workspace writes are debounced, serialized and atomic; there is no Website content in WebView localStorage. The workspace is limited to 500 KB and its activity log to 40 entries. Saved projects are limited to 30, with five retained file versions each.

Phone drafts flush before generation and when leaving the Website screen. Restarting the workspace restores its draft and reopens the saved project when available. A job that was running when its UI session was lost is reported as interrupted, not silently resumed. Check saved projects before retrying: the native engine may have finished while the screen was unavailable. This implementation stores one current workspace draft, not an unlimited collection of unfinished drafts.

**Storage is local, generation is online.** The necessary brief, selected answers and code context are sent to the configured provider APIs to generate or revise a site. Provider handling/retention is outside this app's local-storage guarantee. Website storage operations never go to the HTTP chat server or Controller. The native transport always takes priority, even if a remote chat endpoint is configured. Browser/HTTP Website operations fail closed with `local_only`; old server-side Website files are not deleted or migrated automatically.

Android backups are disabled for app-private data. Export creates a ZIP on the device; it does not upload it. Clearing app storage or uninstalling can remove Website data, so export important projects first. No Controller or production SQL migration is needed for this update.

## Model routing and time budgets

Every generation call goes through `llm.chat` using `config.WEBSITE_BUILDER`, Controller route `feature:website`. It is independent of Coding. The owner can change Website models, fallback order and budgets in the Controller's Website screen. Disabled models, provider key slots, quota/rate checks and usage accounting use the existing shared infrastructure. The Controller's configured disabled-model substitutes, if any, remain subject to registry validation.

Defaults are 240 seconds per model attempt, 420 seconds per stage/route call and 780 seconds for the complete generation/revision. Controller Website settings override these defaults; model-specific timeouts also cap each attempt. Android's outer guard is the greater of its default 900 seconds and the configured operation budget plus 30 seconds, so it does not prematurely clip a longer configured Website budget. Stop requests cancel model calls. More time cannot guarantee a valid result if a model is unavailable, out of quota or produces invalid output.

## Reliable output and validation

New builds first request a compact JSON manifest with at most six generated files. Each file is generated separately as raw text with a unique final completion marker. Manifests retain strict model completion checks. File calls allow nonempty token-limit responses to reach the marker validator so a single bounded repair can regenerate a shorter, complete file. Missing markers, trailing content, empty files and invalid JSON files are rejected. This does not accept or save truncated output. A manifest/file gets at most one repair; the total generation deadline still applies.

All files must pass validation before a version is saved: at most 40 saved files, 200 KB per file, 1 MB total, relative paths of at most 100 characters/four levels, allowlisted static extensions, no duplicate paths or path traversal, `index.html` required, no recognized API keys or environment secrets. A version is built in a temporary folder, renamed into place, and its metadata replaced atomically. A failed generation or revision does not overwrite the last good version. Rebuild requires explicit replacement confirmation. Provider failure messages are classified without returning raw exception text or credentials.

## Preview isolation

Generated content is never rendered inside the main app page. Its CSP still forbids frames. Preview opens in the separate `SitePreviewActivity` WebView, where client-side JavaScript runs with no native JavaScript interface, file/content access or DOM storage. Network loads and foreign requests are blocked. Files are served only from one validated version folder, with path traversal and symlinks refused. Third-party cookies are disabled; the first-party cookie policy is unchanged. External links open outside only after a tap and confirmation. Preview restrictions can make external resources unavailable; the project warns about those files.

## Verification

Regression coverage lives in `tests/test_site_builder.py`, `tests/test_site_local_only.py`, `tests/test_site_preview_contract.py`, `ui/tests/site.test.cjs`, `ui/tests/site-transport.test.cjs`, `ui/tests/site-dom.test.cjs` and `ui/tests/site-python-contract.test.cjs`, alongside existing Controller/routing suites. Tests use fake model transports. The cross-language contract uses actual Python phone-file storage; DOM tests check focus, cursor and navigation races. Real-provider success, a fresh APK build and real-phone runtime behavior are separate checks; passing sandbox tests does not establish those outcomes.
