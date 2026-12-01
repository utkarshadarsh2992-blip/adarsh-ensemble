# Open Models: Laptop / self-hosted server

This is the future-portable provider contract for the existing **Open Models → API** mode. The current product remains mobile-first: this change does not install a desktop app, download a runtime, install model weights, or deploy a server. A laptop/server already running an OpenAI-style `POST /chat/completions` service is configured later by the Controller owner.

The provider ID is exactly `open_models_server` and its display name is **Laptop / self-hosted**. It is a non-core model-registry provider. It does not become a Standard, council, Website, or fallback provider automatically, and it does not rebind those routes. The Open Models catalog exposes only the exact aliases present in the existing Controller model registry; there is no new model-list route and no provider probing/autodiscovery.

## Owner configuration

In the existing Controller Models UI, the owner adds or edits a model-registry alias with:

- provider: `open_models_server`
- label: an ordinary registry alias, for example `laptop-qwen`
- model: the exact server model ID, for example `qwen3.2:latest`, `ollama/qwen3.2:latest`, `meta-llama/Llama-3.1-8B-Instruct`, or the ID returned by the configured server
- enabled: explicitly enabled when the owner wants it in the Open Models catalog

Model IDs are opaque strings accepted by the existing registry grammar, including colon and slash. The server is never asked which models it supports. The alias and exact model ID are sent as configured; there is no fuzzy matching, fallback, or rebinding.

The endpoint is owner-managed in the provider settings. It is a base URL and must not include `/chat/completions`; the transport appends that path. A default loopback URL is present only as a disabled/no-model-safe shape. It makes no calls until the owner configures an enabled registry alias and the endpoint is active.

## Endpoint security

- `https://` custom hostnames, private hostnames/IPs, ports `1–65535`, and base paths are allowed. This is intended for trusted TLS, a VPN, or a Tailnet HTTPS endpoint when a phone reaches a laptop/server.
- Plain `http://` is allowed only for literal loopback hosts: `localhost`, `127.0.0.1`, or `[::1]`.
- LAN HTTP such as `http://192.168.x.x:11434` is rejected. Do not put an API key on plaintext LAN traffic; use trusted HTTPS/VPN instead.
- Userinfo, query strings, fragments, control characters, backslashes, percent-encoded components, parser-ambiguous authorities, invalid ports, dot-segment/path traversal, and a `/chat/completions` suffix are rejected.
- Existing fixed HTTPS host rules for Groq, OpenRouter, Gemini, NVIDIA, and Cloudflare are unchanged.
- Requests cannot override the endpoint or credential from the chat payload. Redirect handling must not forward a credential to a different host; the existing transport keeps redirects disabled.

## Authentication and slots

The credential name is `OPEN_MODELS_SERVER_API_KEY`. It uses the normal three Controller-managed encrypted slots (`OPEN_MODELS_SERVER_API_KEY`, `_2`, `_3`) and is never entered in the Android Open Models UI. The owner can keep the slot genuinely empty for an Ollama-style no-auth server; the implementation does not synthesize a fake key or mark an invented credential as verified. If a key is present, it is sent as the normal Bearer credential.

The optional-auth representation is provider metadata (`optional_auth: true`) plus an endpoint-configured state. A configured no-auth server has slot 1 and is health-ready without a key. Hosted providers remain key-required. Usage/accounting uses an opaque non-secret optional-auth identity tied to the validated endpoint; raw credentials are not persisted in reports.

A later live Controller publish is still required before a paired production device can receive the new provider/credential metadata. No database migration or deployment was performed in this change. Legacy Controller configuration documents remain readable while the new provider is absent.

## Phone versus laptop loopback

`127.0.0.1` and `localhost` always mean the machine making the request:

- On a desktop/Python engine running on the laptop, loopback reaches the laptop's local Ollama/llama.cpp/vLLM service.
- In the Android app, loopback reaches the **phone**, not the laptop. Setting `http://127.0.0.1:11434/v1` on the phone will not reach a laptop on the same Wi-Fi.
- To use a laptop from the phone, expose the service through trusted HTTPS/VPN/Tailnet and configure that HTTPS hostname. Do not switch to LAN HTTP.

This provider supports OpenAI-style chat-completions servers such as Ollama, llama.cpp server, and vLLM when their exact model ID and request compatibility are configured. It does not claim universal architecture, context, quantization, format, VRAM/RAM, throughput, or licensing compatibility. The phone's offline GGUF path and any remote server retain their own hardware and format limits.

## Operational boundary

Open Models API uses the selected registry alias only. Missing/disabled aliases, an unconfigured endpoint, or missing required credentials produce an explicit error; Standard/council fallback is not attempted. Offline phone GGUF mode remains local and never forwards to this provider. No desktop installer, server runtime installation, automatic model download, production migration, Controller publish, or provider call is part of this implementation.
