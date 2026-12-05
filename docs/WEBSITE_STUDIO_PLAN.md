# Website Studio — chat workflow and quality upgrade

## Scope

Redesign the existing Android Website Builder completely, with professional presentation and less explanatory text. Show actual build steps like normal AI chat, not a fabricated reasoning transcript or a percentage. Improve generated website design and implementation quality; do not equate a change of framework with quality. Keep prior local-first privacy, cancellation, recovery, versioning, preview isolation and Controller Website routing.

## Product and design

Use the app's established blue/teal technical palette, with a quieter editorial workspace: a compact brand/header, generous spacing, clear typography and a chat-style composer. Home combines a concise prompt entry/primary new-project action and a project library. The brief/plan flow uses short headings and optional questions rather than explanatory paragraphs. Project results lead to the rendered preview action, with source files and export as secondary actions. The generated website itself remains isolated in the existing native preview, never an iframe in the main WebView.

The active build is a conversation item with elapsed time and a vertical execution timeline. Show actual stages received from the engine (design/file plan, file writing/repair, code checks, saving). Completed/failed/cancelled states correspond to real transitions. Older steps can collapse after completion; keep current work visible. Preserve steps in the phone workspace so reopening does not erase the visible work. No private chain-of-thought or invented browsing/testing is shown. Animate only a small current-step indicator; honor reduced motion.

Keep copy actionable: “Describe your website”, “Build”, “Preview”, “Refine”, “Files”, “Export”. Put detailed storage/online-generation explanations in a small expandable information area; keep essential errors and local storage failures explicit. Website data remains phone-private; required prompt/code goes to the configured model APIs.

## Generation quality

Replace the minimal file-only planning prompt with a coherent design brief embedded in its manifest: visual direction, colour/type/spacing rules, section hierarchy, actual copy intent, responsive behavior and interaction contracts. Avoid generic filler, fake testimonials/metrics and decorative repeated cards as universal defaults. Preserve user-specified styles and facts. Use complete separate HTML/CSS/JS files where useful rather than compressing all design into a tiny index file. Do not impose an app-side output-token ceiling; keep model/context boundaries, provider quotas, routes, timeouts, response-size safety and strict completion markers distinct.

Share a bounded consistent reference set between generated files, including shared CSS/JS and existing revision targets, so selectors, navigation, class names and event handlers agree. Inspect the assembled static site for broken local references, fragment targets, basic HTML metadata/accessibility and obvious placeholders. Run a bounded targeted repair for concrete blocking defects, then re-check before atomic save. Report these as source checks—not visual screenshot tests, security certification or proof that a backend/form submitted successfully. A design-quality model pass is optional only within the existing shared deadline and a strict bounded budget; do not introduce unbounded generation loops.

This update does not silently add public hosting, a database/login backend, external network in native preview, or new image-provider uploads. React is not required for a polished static site. Important unsupported backend functionality must remain honest rather than mocked as a real service.

## Existing project structure

`site_builder.py` owns Website calls, normalization, atomic project/workspace storage and progress. A small `site_quality.py` may own static source checks. `ui/src/js/04-site.js` and `ui/src/css/site.css` own the redesigned state/view and execution timeline; `04-views.js` remains the existing app shell. `tests/test_site_builder.py` and dedicated quality tests cover generation contracts; `ui/tests/site*.cjs` cover state, DOM and actual JS/Python persistence. `ui/build.py` creates both tracked WebView bundles. The separate managed Controller PWA is not part of this redesign.

## Delivery boundary

Implement and validate in the existing `adarsh-audit-fixes-website-builder` working branch. The previous push/APK authorization was fulfilled for commit `6c0ca95`; keep this new update local for review unless fresh delivery is requested. No Controller deployment or production migrations.
