# Website Studio

Website is a dedicated workspace, separate from Coding and chat. Open **Website** from the mode picker or app drawer. It does not change your selected chat mode. Sites are static HTML, CSS, JavaScript, SVG, JSON and text; this feature does not add a server, public hosting or publishing.

## Build, preview and refine

The redesigned workspace uses a concise composer, a saved-project library and conversation-style build/result items rather than a long form with explanatory paragraphs. Describe the website, review its proposal, optionally choose answers or type a custom answer, then build. Questions remain optional. The result leads to **Preview**; **Refine**, **Files** and **Export** remain available without putting source code ahead of the rendered website.

The app's existing blue/teal theme is reused in both light and dark modes. The execution indicator honors reduced motion. Draft autosaves, project-list refreshes and progress callbacks update only their relevant status areas, not focused form controls. Unsaved file edits, deletion, replacement and leaving during a build retain their existing confirmation rules.

Generated, Previewed and Exported are separate facts. Opening the project is not proof that its preview was opened or that a ZIP was saved. Preview/export markers are recorded only after those actions happen.

## Real build steps

The build appears as an ADARSH conversation item with elapsed time, a current step and a collapsible execution history. Steps come from actual engine callbacks: planning, design/file planning, writing or repairing each file, checking assembled source and saving. Starting a later engine stage completes the previous active step; success, failure or Stop ends the active step accordingly. A failed step stays failed. There are no fabricated percentages, hidden-reasoning transcripts or invented browser/visual checks.

The bounded timeline is saved inside the phone workspace. Older schema-1 drafts with only the last stage still open. A job that was running when its UI session was lost is marked interrupted, with only its active steps failed; completed steps remain completed. Check saved projects before retrying, because the native engine may have finished while the UI was unavailable. This is recovery, not automatic resumption.

Failures remain visible with a useful reason rather than silently resetting the screen. Retry reuses the exact previous request only while its inputs are unchanged. Briefs, planning answers, edits and the last good project are kept on failure. A malformed success response is treated as an error, not a completed website.

## Website design and implementation quality

A build now plans a coherent design and file specification, not just a list of files. The generation prompts cover information hierarchy, real content, shared typography/colour/spacing, responsive layouts and consistent interaction hooks. They discourage generic repeated-card layouts, fabricated reviews or statistics, placeholder copy and pretending a static form has a working server. User-specified style and supplied facts take precedence.

HTML, CSS and JavaScript generation share a bounded cross-file reference set, including generated shared styles/scripts and existing revision targets. This helps selectors, navigation, filenames and event hooks agree. A larger but still bounded file-output allowance gives useful layouts more room; strict completion markers and existing model/time/size limits still apply.

Before saving an AI build/revision, the assembled site receives deterministic source checks for local file references and fragment targets, with concise notes for basic HTML/content/accessibility omissions. Concrete blocking defects receive a bounded targeted repair of at most two source files, followed by another check. Remaining blocking defects fail the operation before atomic save; the last good version remains available. Warnings do not all become blockers: a minimal valid site is not rejected for lacking a prescribed number of sections or a particular aesthetic.

The optional project quality report is explicitly scoped to **source**. Its notes can be expanded in Studio; there is no invented visual-quality score. These checks do not execute JavaScript, render screenshots, validate real form delivery, test a database/login backend, certify security or prove a website looks good. Static analysis and better model specifications improve consistency but do not guarantee a professional result from every provider/brief. Review the actual native preview and refine it when needed.

## Phone-local storage and privacy

The Android engine stores immutable project versions at `<files>/engine/sites/<id>/versions/vNNNN/...`, alongside `meta.json`. The current draft, plan, answers, revision conversation, unsaved file edit, error and job/timeline are stored in app-private `<files>/engine/sites/.workspace.json`. Workspace writes are debounced, serialized and atomic; there is no Website content in WebView localStorage. The workspace is limited to 500 KB and its conversation log to 40 entries. Saved projects are limited to 30, with five retained versions each. One current unfinished workspace is restored, not an unlimited collection of unfinished drafts.

**Storage is local; generation is online.** The necessary brief, selected answers and code context are sent to the configured provider APIs. Provider handling/retention is outside this app's local-storage guarantee. Website storage operations never go to the HTTP chat server or Controller. The native transport takes priority even if a remote chat endpoint is configured. Browser/HTTP Website operations fail closed with `local_only`; old server-side Website files are not deleted or migrated automatically.

Android backups are disabled for app-private data. Export creates a ZIP on the device; it does not upload it. Clearing app storage or uninstalling can remove Website data, so export important projects first. No Controller deployment or production SQL migration is needed for this redesign.

## Model routing and time budgets

Every generation call goes through `llm.chat` using `config.WEBSITE_BUILDER`, Controller route `feature:website`. It is independent of Coding and Standard chat. The owner can change Website models, fallback order and budgets in the Controller's Website screen. Disabled-model rules, provider key slots, quota/rate checks and usage accounting use the existing shared infrastructure. This update does not replace the owner's model configuration.

Defaults remain 240 seconds per attempt, 420 seconds per stage/route call and 780 seconds for the complete generation/revision. Controller Website settings override these defaults; model-specific timeouts also cap attempts. Android's outer guard is the greater of its default 900 seconds and the configured operation budget plus 30 seconds. Stop cancels model calls. Source repairs share the original total deadline; they do not restart the clock. More time cannot guarantee success if a model is unavailable, out of quota or returns invalid output.

## Reliable output and atomic versions

New builds request a compact JSON design/manifest with at most six generated files. Each file is generated separately as raw text with a unique final completion marker. Manifests retain strict model completion checks. Nonempty token-limit file responses reach the marker validator so one bounded retry can regenerate a shorter complete file; they are never accepted as partial content. Missing markers, trailing content, empty files and invalid JSON files are rejected. A manifest/file gets at most one format/completion repair within the shared deadline, independently of the bounded source-defect repair pass.

All files must pass storage validation: at most 40 saved files, 200 KB per file, 1 MB total, relative paths of at most 100 characters/four levels, allowlisted static extensions, no duplicate paths or path traversal, `index.html` required, no recognized API keys or environment secrets. A version is built in a temporary folder, renamed into place, and its metadata replaced atomically. Failed generation or revision does not overwrite the last good version. Rebuild requires explicit replacement confirmation. Provider errors are classified without returning raw exception text or credentials.

## Preview isolation

Generated content is never rendered inside the main app page. Its CSP still forbids frames. Preview opens in the separate `SitePreviewActivity` WebView, where client-side JavaScript runs with no native JavaScript interface, file/content access or DOM storage. Network loads and foreign requests are blocked. Files are served only from one validated version folder, with traversal and symlinks refused. Third-party cookies are disabled; the first-party cookie policy is unchanged. External links open outside only after a tap and confirmation. Preview restrictions can make external resources unavailable; the project warns about those files. This update does not silently enable network assets or publish a website.

## Verification boundaries

Python Website generation, source-quality, local-only and preview-contract tests run alongside the existing routing/security suite. UI tests cover pure state, async transport, DOM focus/cursor/scroll and navigation races. `ui/tests/site-python-contract.test.cjs` exercises the actual Python phone-file schema from JavaScript with fake model responses, including multiple generated files, timeline persistence/interruption, and rejection of a broken revision without losing version 1.

Tests use fake model transports. Local browser rendering of Studio, when performed to debug its reported UI defect, uses clearly identified test project/progress data; it is not a visual check of a real model-generated website. Real-provider success, a new signed APK and real-phone runtime behavior remain separate checks. Passing sandbox tests does not establish those outcomes.
