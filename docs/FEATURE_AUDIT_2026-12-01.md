# Full feature / Controller contract audit — 1 December 2026

## Request and release boundary

Sir requested: “sara feature test kro pwa se backend match kro bug. milega fix kro”. The subsequent instruction authorizes pushing the tested fixes to `main` and triggering its configured APK workflow within 15 minutes, without reducing quality. Existing Website Builder, Open Models, Standard, Council, voice, productivity, Controller, News and security behavior is preserved. User-customized Controller aliases/routes remain authoritative.

## Coverage and confirmed fixes

| Feature area | Evidence-backed fix / result |
| --- | --- |
| Models, routes and timeouts | Regenerated the stale Controller model/default-route snapshots from the existing Python registry and mode plans: 38 model records and all 101 default chains now match. Fixed the masked Website default alias. Added cross-runtime regressions and exact remote-alias authority coverage. No Standard or Open Models model fallback was added. |
| Pairing / sync | Native provider and Website route allowlists now match backend fields. Pairing input matches 16–128 characters and UI states the actual 8-minute expiry. Engine startup consumes config/credential sync staged while Python starts. |
| Credentials / usage | Optional-auth server uses configured slots2/3 correctly; intentional no-auth usage gets an opaque generation. Setup input limits match backend128/512 bounds. Metadata remains write-only/no-key. Server credential writes are disabled when legacy metadata lacks their slots. |
| Website Studio | Meaningful native transport failures survive as bounded secret-scrubbed errors instead of a generic connection message. Plans, drafts, files, previews and exports remain phone-local; no hosting or remote-storage fallback was added. |
| Open Models / Qwen | Persisted Qwen preset reuse re-hashes the actual file, not only metadata/length. Output tokens greater than context are rejected consistently. Offline/API separation, per-turn selections, local-only history, exact API alias and no-cloud/TTS boundaries are retained. |
| Standard / Council / sources | Controller research=false is authoritative over stale phone research-on payloads for prefetch, tools and Council research. Source identities, bounded continuations, PDF/image/context/privacy and selected-primary behavior remain covered. |
| News / briefing / notifications | Managed briefing time is consumed by digest scheduling with a safe News-only fallback. Fixture coverage includes quotas, generation rotation, source trust, dedup and notification contracts; no production notification was sent. |
| Voice / Live / camera / wake | Initial Google Live setup tries the declared endpoint/auth variants for the same selected model, with fast network failure retained. Stop cancels pending natural TTS through HTTP/native bridges. Quiet bridge normal completion remains correct. Camera, wakeword, background and audio lifecycle were traced/tested with fakes/source contracts. |
| Productivity / local UI / updates | Safe “settings calls off” parsing now works. Browser productivity fallback rejects fractional native-integer values and no-op edits. Existing tasks/work/reminders/alarms/notes, privacy gates, navigation and updater contracts were retained. |
| Managed Controller parity | Selectively matched six-provider/domain/credential/Overview/pairing contracts, synced canonical defaults, and preserved/ported the independent dialog-focus fix. No wholesale replacement of the separate managed project. |

## Final validation

- Complete Python suite: **950 passed, 1 skipped**; six existing FastAPI lifecycle deprecation warnings.
- Complete WebView UI suite: **258 passed**, zero failed/cancelled; both tracked HTML bundles rebuilt; source JavaScript syntax clean.
- Repository Controller PWA: **38 passed**, TypeScript and production build passed.
- Separate managed Controller: **39 passed**, TypeScript and production build passed after final canonical JSON synchronization.
- Supabase: **88 passed**; every Edge Function entrypoint typechecked.
- Actual integrated Android Kotlin compile: **BUILD SUCCESSFUL** using the installed Android SDK, Gradle8.9 and Java17; existing deprecation warnings remain.
- `git diff --check` passed. The unchanged C++ runtime retains the earlier both-ABI compilation and real Qwen Linux/JVM inference evidence; this audit did not repeat that native smoke or claim a phone run.

The first final Python run found an old source-contract assertion requiring only the first Live endpoint variant. It was updated to require the corrected same-model variant sweep while retaining the DNS watchdog, network fail-fast and no-model-switch assertions. The complete Python suite was then rerun and passed.

## Source-only credential migration

`supabase/migrations/20261201000000_controller_open_models_credentials.sql` adds optional self-hosted server slot inventory/Vault RPC/device mapping. **It was not applied to production.** A private ephemeral PostgreSQL16 cluster with an explicitly fake Vault API reproduced the old rejection, then passed server slot2 save, metadata/no-secret, paired-device delivery, deletion tombstones, News-scope isolation, service-role grants and preserved CHECK invariants. The fixture is `supabase/tests/fixtures/controller_credentials_migration.sql`. This is not real Vault-encryption acceptance or reconciliation of the live schema.

Production schema pull/reconciliation and generated-diff review must precede any production migration. Functions-only rollout must keep `apply_migrations=false`. Old metadata remains usable; unsupported server-key slots stay unavailable until that schema rollout is reviewed and authorized. No real keys, owner config, user data, provider quota or production notifications were modified for tests.

## Release and outstanding acceptance

The audit commit `72494725cd2f4a6007f1c0d86d0f7f60fcfc28c3` is on GitHub `main`. Android run `46715139581` completed successfully with both build and publish jobs and a non-expired `adarsh-ensemble-apk` artifact. Functions-only run `46790133132` also succeeded for that exact commit; migration history and SQL-apply steps were skipped. Controller checkpoint `f3a5fcf7a72191b64a010a62818837ecba8e633b` was saved and automatic publication submitted; a public HTTP 200 check served its current hashed bundle at [adarshctl-pc68aukk.manus.space](https://adarshctl-pc68aukk.manus.space/).

### Post-audit follow-ups (2 December 2026)

- The reported GLM “model not found” defect came from the initial Controller SQL seed using the wrong NVIDIA model ID and alias (`z-ai/glm-5-3-flash` / `glm-5-3-flash`). NVIDIA’s [official GLM 5.3 Flash API reference](https://build.nvidia.com/z-ai/glm-5-3-flash/apireference) and the app registry use `z-ai/glm-5.3-flash`. The seed typo is corrected and a separate repair migration only appends a revision for the exact untouched initial revision-1 row; it will not supersede an owner-saved revision. Both Controller credential and GLM repair migrations remain **source-only and unapplied** pending the requested production schema pull/reconciliation and review. No real provider request or live config edit was made.
- Open Models now shows reasoning only from explicit provider `reasoning_content`/`reasoning` fields or explicit local `<think>…</think>` output, separately from the answer, including streamed and stopped partial results. The current on-device Qwen3 preset is non-thinking and emits no reasoning; the UI intentionally shows none unless the selected model actually emits it. No reasoning is fabricated and model selection/fallback behavior is unchanged.
- Follow-up validation: complete Python suite **953 passed, 1 skipped**; WebView UI suite **260 passed** and rebuilt bundles passed `node --check`; Supabase suite **88 passed** and all Edge Function entrypoints typechecked; Controller GLM config tests **22 passed**; an isolated PostgreSQL fixture verified seed repair, NULL-reason no-op, owner-revision no-op, and already-correct no-op. No production migration was run.

No attached phone/emulator was available. Actual APK installation, airplane-mode Qwen speed/RAM/thermal behavior, microphone/camera/wakeword/background permissions, notification delivery, real Google Live sockets and authenticated owner/device end-to-end acceptance remain device/live checks. Passing mocked/source/DOM tests does not mean every latent bug is eliminated.
