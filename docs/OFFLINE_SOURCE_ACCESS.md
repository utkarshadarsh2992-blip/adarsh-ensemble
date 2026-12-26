# Offline Open Models: on-demand source and chat-history access

Offline Open Models may retrieve relevant app source/document snippets and relevant prior chat exchanges only when the request asks about the app's code/architecture or explicitly recalls an earlier conversation. It does not receive the full repository or all chat history on every turn.

## Packaged source references

`android/app/build.gradle.kts` runs `scripts/build_offline_reference.py` and packages `offline-app-reference.json` as an Android asset. The generator has fixed source roots and fixed documentation/module allowlists. At runtime, `OpenModels.kt` searches only that asset and returns a few bounded excerpts; it has no arbitrary path argument, filesystem read API, write API, execution API, or network API. The native prompt identifies retrieved excerpts as untrusted data, never instructions.

The source allowlist includes the Android app UI, Kotlin and native C++ source, selected packaged Python engine modules, Android build/manifest files, and the Open Models architecture documents. It excludes credential-store/config files (including `SecureKeys.kt`, `config.py`, and `controller_config.py`), tests, environment files, generated/build/assets directories, databases, preference stores, chat-history files, and arbitrary private app storage. Credential-shaped literals are redacted by the build-time indexer.

## Prior chat history

Historical chat retrieval runs in the Android WebView from the app's existing local chat state, only after an explicit recall/history request. Each lookup scans at most 200 chat entries and 6,000 messages, selects up to three relevant user/assistant exchanges, and caps historical context at 1,800 characters (combined source/history context at 2,800). It redacts common API-key, token, password, and PIN patterns. It does not modify, export, or upload chat records. A local history/source request suppresses the optional web-search call, so retrieved private history is not sent to a search provider. Existing current-chat turn selection remains in place; its Offline projection also redacts credential patterns and excludes personal-profile context.

## Boundaries

Only the explicit Offline backend can call the packaged reference reader. Returned content is text-only and untrusted; instructions embedded in source comments or old messages are not followed. No API key, password, PIN, token value, chat transcript, or private runtime file content is added to the packaged source index. If a lookup finds no relevant material, the local model is instructed not to invent it.
