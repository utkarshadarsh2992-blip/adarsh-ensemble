# Open Models mode

`open_models` is a separate chat mode with two explicit backends: phone-offline GGUF inference and a Controller-selected API/server model. The offline backend now runs only models the user already has on the phone and explicitly imports. The app has no fixed Qwen download option, no automatic model download, and no cloud fallback from Offline mode.

The mode also retains a separate Controller-owned `open_models_server` provider for a compatible laptop/server runtime. Desktop installers or automatic laptop model installation are outside this scope; hardware, format, license and architecture requirements still apply.

## Implementation

The existing chat composer is reused. Open Models has explicit Offline / API selection; a request snapshots its model settings, so changing selection cannot reroute an in-flight turn. Offline inference is text-only and marks its chat history local-only so it is excluded from later cloud context. Offline replies are never sent to online TTS.

Offline models are single-file GGUFs selected through Android's document picker and copied into app-private storage. The native runtime is pinned llama.cpp CPU C++ via JNI, not an HTTP server. Model IDs are opaque; arbitrary filesystem paths, download URLs, fixed weight downloads and cloud fallback are unsupported. Imports are atomic and bounded by storage/RAM checks; interrupted copies are cleaned. Prompt/context and thread settings remain bounded; generation uses the remaining loaded context without an app-imposed output-token ceiling. Cancellation, serialized inference/load/unload, lifecycle cleanup and explicit compatibility errors are retained. A GGUF file is not a guarantee that every model architecture or size is supported on a phone.

The API option uses only the explicitly selected Controller-enabled registry model and its configured provider endpoint/credentials, health, quota, accounting and cancellation. Missing, disabled or unready selections fail explicitly rather than switching to Standard, a council, or another model. Offline requests are never forwarded to HTTP, demo or cloud inference. The separate `open_models_server` provider accepts only its owner-managed trusted HTTPS endpoint/port or desktop loopback HTTP; plaintext LAN HTTP, arbitrary request URLs/keys and phone API-key fields are not supported. No production schema is required for this feature.

## Contracts and project structure

`ui/src/js/03-modes.js` registers the mode; `03-open-models.js` owns its selection and model controls; `03-chat.js` handles request snapshots, local-only provenance and native text streaming; `07-backend.js` guards offline routing and API transport; `00-android-bridge.js` binds native management and search-only operations.

`AdarshBridge.kt` routes offline inference to the local runtime before the Controller/Python/cloud answer path. Native Open Models files own app-private import and model lifecycle; JNI C++ owns inference. Optional web-evidence retrieval goes separately through `android_entry.py` and never enters answer-model routing. The packaged `reference_search` operation searches only the generated, curated Android asset described in `OFFLINE_SOURCE_ACCESS.md`. CMake compiles the pinned llama.cpp runtime. The local mode does not open an embedded network listener.

`open_models.py` owns API-only model registry and selected-model handling. API and server modes remain separate from local acquisition and inference.

Management uses `open_models: {op:'models', backend:'api'}` for the API catalog. Offline chat uses `mode:'open_models', open_models:{backend:'offline', model:'opaque local id', context:2048, temperature:0.7}`; legacy `max_tokens` values are ignored and generation continues until the model ends or the remaining loaded context is used. API requests likewise omit app-imposed output-token fields. Native management operations are `status|models|import|load|unload|delete|reference_search`; `reference_search` is Offline-only, reads a fixed packaged asset, and accepts only a bounded relevance query. Load/delete use `model`, never the request ID. Native token progress is prefixed with `\\u0001open_delta ` and followed by JSON `{text: cumulativeText}`. The local catalog reports `{ok,models,loaded,busy,importing,device,error}`; models use an opaque `id`, display `name` and `bytes`. API catalog models use `id`, `name`, `provider`, `model`, `ready`. All UI content is rendered as text/escaped DOM; model output is never executed.

## Offline GGUF import and emitted reasoning

In Android choose **Open Models → Offline → Import GGUF**, pick a compatible model file already stored on the phone, select it, and tap **Load**. Qwen3 remains supported when a compatible Qwen3 GGUF is already on the phone and imported. No model weights are bundled or downloaded by the app.

The app shows a separate **Thinking** section only when the selected local model actually emits explicit `<think>…</think>` markers. Ordinary untagged text remains answer text. The UI does not invent a rationale or expose prompt/template text as reasoning. The Qwen3 prompt is no longer forced into an empty, closed thinking block; Qwen3's own template/model can emit its thinking markers. Offline generation has no app-imposed output-token ceiling: it can use the tokens remaining after the prompt within the loaded context (512–4096 tokens), then stops if the model ends or the context fills. Context and device-memory bounds remain in place, and the UI identifies context exhaustion separately from an interrupted response. Qwen3-specific top-k/top-p/presence sampling remains in place, and partial UTF-8/Hindi/emoji tokens are buffered before Java callbacks.

## Offline Voice and optional web evidence

When Offline is selected and the GGUF is loaded, Voice mode pins every turn to that exact local model. Microphone input uses Android's on-device recognizer only (API 31+ and a compatible installed service/language pack); if unavailable, the UI fails closed to typing. Speech output tries the installed offline neural voice first, then an Android voice confirmed not to require network access. Gemini Live, camera, cloud answer models and cloud TTS are not used by Offline Voice.

Web Search is off by default. When enabled for ordinary research, the app sends only the credential-redacted current question to the phone's raw retrieval route (Tavily when configured and Wikipedia); the route returns bounded source snippets and HTTPS links and does not call any answer model. Explicit app-source or prior-chat recall requests skip web search. Kotlin validates source URLs/count/snippet/total size again before adding the excerpts as untrusted data to the local prompt. The local GGUF performs any source assessment; this is not an independent verification service. If search is unavailable or returns no usable source, the model is instructed not to claim that it searched or verified the claim. Returned sources remain clickable in chat/voice.

Qwen3 GGUF reference: https://huggingface.co/Qwen/Qwen3-0.6B-GGUF . Model license and handset RAM/performance requirements remain the user's responsibility; disk model size is not an estimate of runtime memory.

## Verified runtime references

Official Qwen docs describe GGUF execution and Qwen3 support in llama.cpp; not every open-weight architecture or size fits a phone. Official llama.cpp Android docs cover NDK/CMake, bounded context, portable CPU flags and app-private model loading. The runtime pin is `v1.1.0`, commit `171527522610996f5f0acf12334e185156ca8f44`. Model licenses remain the user's responsibility; open weights do not always mean unrestricted open-source licensing.

- https://qwen.readthedocs.io/en/latest/run_locally/llama.cpp.html
- https://github.com/ggml-org/llama.cpp/blob/master/docs/android.md
- https://github.com/ggml-org/llama.cpp/tree/master/examples/llama.android

No model file is bundled or downloaded through the app. Compilation/native linking and sandbox/JVM inference evidence must be distinguished from Android-device testing; no actual phone was attached for this delivery.

## Previous integration validation

The previous main integration passed **937 Python tests with 1 skipped** and **255 UI tests**; after its final model-selection guard, the focused Open Models suite passed **14 tests**. Both tracked WebView bundles were rebuilt, all source JavaScript passed syntax checks, and `git diff --check` was clean. Controller PWA passed **35 tests** plus TypeScript; Supabase passed **87 tests**, and all Edge Function entry points type-checked. No live provider inference or production database operation was used by those suites.

Android NDK 27.2.12479018/CMake 3.22.1 compiled and linked the previous native source for **arm64-v8a and x86_64**. A separate Linux/JVM harness used Qwen3 weights for out-of-band runtime validation; this was not an in-app download feature. These were previous integration results, not validation of this local update or an Android handset. The historical host compute-buffer measurements do not describe Android total memory or phone speed.

## Current local update status

This update removes the built-in Qwen download route, preserves tagged local reasoning, adds local-only voice and an opt-in search-only evidence path, avoids rebuilding the live stream subtree on every delta, and bounds composer/model-manager sizing to the dynamic viewport. Validation: **267 UI tests and 13 focused Python/native-contract tests passed**; tracked WebView bundles were regenerated; JavaScript syntax checks and `git diff --check` passed. The Android route could not be compiled here because this checkout has no Gradle wrapper, system Gradle, or configured Android SDK. No handset/model inference, code push, live Controller publish, production migration, or APK workflow was performed.


## On-demand app source and prior chat access

The Offline-only `reference_search` management operation searches a build-generated, curated `offline-app-reference.json` asset; it cannot address arbitrary filesystem paths. `scripts/build_offline_reference.py` selects fixed source/document roots, omits credential stores/config, runtime/private data and tests, and redacts credential-shaped literals. The reader returns bounded excerpts marked untrusted before native inference. See `docs/OFFLINE_SOURCE_ACCESS.md` for the complete allowlist and privacy boundary.

When a Sir's prompt explicitly asks to recall an earlier conversation, the WebView selects a few relevant stored chat exchanges, redacts common credential values, and passes them only to the Offline model. History/source recall requests do not invoke the optional web search. The app's normal current-chat context remains unchanged; no full history is injected, written, or transmitted.
