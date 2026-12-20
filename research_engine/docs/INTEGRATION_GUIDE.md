# Integration guide (nothing here modifies an existing ADARSH file)

## Why a separate service
ADARSH already has an owner-configured "Open Models" self-hosted server: any OpenAI-compatible base URL
(`GET /models`, `POST /chat/completions`). The app stores that URL itself (Engine.kt -> `set_open_models_server_url`). The Research Engine
service speaks exactly that protocol, so ADARSH can use it through its **existing** extension point: no Gradle, Kotlin, Python or CI file changes.
I checked the real rules in the original code: `config.validate_open_models_server_url` accepts `http://127.0.0.1:PORT/v1` and any `https://` URL;
it rejects plain-HTTP LAN addresses (e.g. `http://192.168.x.x`). Model ids must match `[A-Za-z0-9@][A-Za-z0-9._:/@+-]*` (ours do).
ADARSH appends an "[Earlier in this chat, context only]" block to the message; the service removes it so only your question is researched.

## 1. Install the add-on (touches nothing that exists)
```
python setup_research_engine.py /path/to/adarsh-ensemble-main --dry-run
python setup_research_engine.py /path/to/adarsh-ensemble-main
python -m research_engine selfcheck
python -m pytest research_engine/tests -q
```
(Or skip the install and just run `python -m research_engine.service` from the unzipped folder: the engine is self-contained.)

## 2. Run the service
```
python -m research_engine.service
# -> Research Engine service ready: http://127.0.0.1:8765/v1   models: adarsh-research-quick, -standard, -deep, -academic
```
Settings (environment): `RESEARCH_SERVICE_PORT` (8765), `RESEARCH_SERVICE_KEY` (optional Bearer key), `RESEARCH_SERVICE_BUDGET_S` (240, hard cap; ADARSH's Standard answer budget is 300 s),
`RESEARCH_SERVICE_MAX_JOBS` (1), plus `RESEARCH_ENGINE_*` from `.env.research.example`. `RESEARCH_ENGINE=1` is not needed for the service.
Safety: loopback-only by default; it refuses to start on any other address unless a key is set.

## 3. Connect ADARSH (in the app, no code change)
Open Models -> self-hosted server -> URL `http://127.0.0.1:8765/v1` -> choose model `adarsh-research-standard` (or quick/deep/academic) -> ask a question.
- **Phone-only (Android):** run the service on the same phone (e.g. Termux with Python; the core is standard-library only) and use the loopback URL above.
- **PC / server:** run it there behind an HTTPS reverse proxy and give ADARSH the `https://` URL (set a key). Plain-HTTP LAN URLs are rejected by ADARSH by design.
- **Not verified:** that the installed APK accepts loopback HTTP on a real phone (the manifest sets `usesCleartextTraffic="false"`; ADARSH's Python HTTP client is not the Android HTTP stack, so it should work, but I could not test it). If it does not, use the HTTPS route. I also could not run ADARSH's own client against the service here (no httpx); the wire contract was checked against ADARSH's source and tested with raw sockets.

## 4. Other zero-touch options
- CLI: `python -m research_engine ask "question" --depth quick --out report.md`
- API next to ADARSH's server: `uvicorn research_engine.asgi:app` (imports ADARSH `main.app` read-only, adds `/api/research/*`, reuses ADARSH auth).

## 5. Deep integration later (NOT applied, needs your explicit approval)
Patch files in `research_engine/integration/` add a `deep_research` request key inside the app (chat/Android hooks, Gradle include, CI step).
They are only needed if you want the research engine to run **inside** the APK process; the service route does not need them.
Android limitation: the APK only packages the Python files listed in `android/app/build.gradle.kts`, so putting `research_engine/` inside the APK requires editing that existing Gradle file. That is why the in-app route is not done; use the separate service.
To apply later: `git checkout -b research-engine; patch -p1 --dry-run < research_engine/integration/01-chat-adapter-hook.patch` (then without `--dry-run`).

## 6. Disable / remove
Stop the service (Ctrl-C) and clear the URL in the app. Delete the `research_engine/` folder. Its only writes are its own SQLite file (`RESEARCH_ENGINE_DB`, `re_` tables).
