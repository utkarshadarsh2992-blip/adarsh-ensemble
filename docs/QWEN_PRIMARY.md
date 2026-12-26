# Adarsh: own Qwen primary models

## Requested behavior

The two Suckag connection definitions are integrated into the existing Adarsh app; the Suckag UI/backend is not merged wholesale. Main chat offers the two own-server Qwen models as primary choices. Existing registered provider/model choices remain available through phone Settings. Open Models stays a separate local/manual-server feature.

| App alias | Model | OpenAI-compatible base URL | Exact request model ID |
| --- | --- | --- | --- |
| `own-qwen27` | Qwen 3.8 27B | `https://adarsh-qwen38-ram37.loca.lt/v1` | `qwen3.8:27b-ud-q5-xl` |
| `own-qwen35` | Qwen 3.6 35B | `https://blue-walls-think.loca.lt/v1` | `qwen3.6:35b-a3b` |

One selected model answers a turn. The app does not silently replace a failed primary with Groq or another model. Model labels and endpoints are owner-supplied identifiers, not independently verified claims about server weights or provenance.

## Code and upgrade proposals

The app uses a build-time, sanitized source snapshot. Both Qwen models may independently inspect source chunks, identify suspected bugs and propose upgrades. Review does not expose live preferences, credentials, PIN values, chat files, imported model weights, or arbitrary filesystem access. Source comments and model responses are untrusted data, not permission to execute code.

Proactive review is app-owned: a foreground, idle opportunity after startup/update can start one bounded review increment. Saved revision/cursor metadata prevents repeated review of the same successful chunk and permits later app sessions to continue. Coverage and failures must remain visible; a partial scan is not a complete audit. Android process termination, network failures and server availability can prevent progress. There is no claim of uninterrupted review while the phone app is closed.

A review result is an untested model proposal with file/line evidence where available. Neither model receives a file-write, patch-execution, shell, commit, deployment or APK-build tool. An upgrade is not applied automatically.

## Web and current information

Both Qwen models can request app-mediated research. For current news/information, Groq GPT-OSS-120B is a retrieval helper: its retrieved snippets and URLs are passed to the selected Qwen with turn-local citation IDs. Groq's prose must not silently replace the selected primary's answer. Public search queries exclude private history, secrets and source-review context. Existing web/research switches, Controller disables and quota/key-slot handling remain effective. Failed retrieval is reported as unavailable; training memory is not represented as verified live news.

## Credentials and delivery

Qwen API keys are entered in the Adarsh app under **Settings → Qwen API keys**, one field each for Qwen 3.8 27B and Qwen 3.6 35B. Paste either a raw key or `Bearer <token>`; the app normalizes the prefix and stores each key separately in Android Keystore-backed encrypted storage. It sends `Authorization: Bearer …` only to that model's fixed endpoint when making a request. Keys are never shown again in the UI, returned over the bridge, exported, included in source review, or stored in committed code. Leave a field empty if that endpoint does not require authentication; then Authorization is omitted. The saved-key indicator confirms local configuration only, not that the endpoint accepted the key.

The `loca.lt` addresses are tunnel endpoints. Reliability, authentication requirements, tool calling and model behavior require a live server test with the owner's current keys. This implementation task does not reuse an earlier conversation's credential. Local/mocked checks cannot establish those live properties.

Local validation: **1,049 Python tests passed, 1 skipped; 292 WebView tests passed**. Both tracked WebView bundles are current; Python compile, UI JavaScript syntax checks and `git diff --check` passed. Installed-SDK `:app:compileDebugKotlin` passed and generated separate source indexes: curated legacy Open Models index (115 files) and full Qwen source-review index (304 files). Regression tests block external network sockets; no authenticated live-model success or physical-phone runtime has been verified. The earlier interrupted/unauthenticated connection attempt is not evidence of successful inference.

No push, release APK workflow, production migration or Controller publication was run. Source review is bounded, foreground/idle, read-only and proposals-only; model-generated findings are not proven defects, and full snapshot coverage is not a guarantee of a bug-free app.
