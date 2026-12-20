# Security report

## Controls implemented (each has a test in `tests/test_re_security_http.py` unless noted)
- **SSRF**: only http/https; no userinfo; ports 80/443/8080/8443; numeric/octal/hex/short IPv4 hosts rejected; localhost/.internal/.local names blocked;
  every resolved address must be public; IPv4-mapped, 6to4, NAT64 and Teredo forms are unwrapped/blocked; cloud metadata addresses blocked.
- **DNS rebinding**: DNS is resolved once, validated, and the TCP connection is made to that validated IP, while TLS verifies the original hostname
  (tested with a resolver that flips to 127.0.0.1 after validation, and with a real TLS server: right IP + wrong certificate name fails).
- **Redirects**: every hop is re-validated (private IP, file://, gopher://, https->http downgrade all blocked); capped at 5; no connection is made to a blocked hop.
- **Resource limits**: body size cap enforced while reading, chunked, and after gzip/deflate (decompression-bomb test); wall-clock timeout per request; header/line limits; malformed headers, duplicate Content-Length, folded headers, unknown encodings rejected.
- **Request hygiene**: no cookies, no proxies, no credentials forwarded, CR/LF header injection blocked.
- **Prompt-injection / markup**: fetched text is data. It is never executed or used as instructions (no LLM in the pipeline); the optional `wrap_untrusted` fence cannot be closed by page text; the report escapes Markdown/HTML (`<script>` test).
- **XML**: arXiv XML containing DOCTYPE/ENTITY is refused. **SQL**: parameterised queries only.
- **Secrets**: logger redacts keys/tokens and strips URL credentials/query values; the engine needs no API keys; API compares keys in constant time.
- **API**: fail-closed auth (no key configured => 401, not open), 16 KB request body cap, max concurrent jobs, disabled engine => 404.
- **Politeness/legality**: robots.txt honoured for page reads and DuckDuckGo scraping (4xx = allowed, 5xx/error = disallowed); per-host spacing and Crawl-delay; CAPTCHAs, login walls and paywalls are reported as "not read", never bypassed. Scholarly JSON APIs are used as documented APIs (robots.txt is not consulted for them).
- **Playwright (opt-in, default off)**: ephemeral context, service workers blocked, WebSocket/EventSource disabled via init script, downloads off, every sub-request re-issued through the safe client; `--no-sandbox` only when running as root.
- Source scan test forbids `verify=False`, `CERT_NONE`, `shell=True`, `eval/exec`, `pickle`, `os.system`.

- **Service (`service.py`)**: loopback bind by default, refuses a non-loopback bind without a key, constant-time Bearer check, 16 KB header / 256 KB body caps, no chunked bodies, single concurrent run by default, hard time cap per answer (tests in `test_re_service.py`). It is plain HTTP: put it behind HTTPS if it is reachable from another machine.

## Not verified / residual risk
- Playwright path was **not executed** (no browser in the build environment); its routing code is untested beyond import/compile.
- Live DuckDuckGo/YouTube/scholarly API responses were **not** exercised; parsers were tested against hand-written fixtures. Layout changes can break them (failures are reported in `provider_failures`, not hidden).
- The pinned-IP client speaks HTTP/1.1 only and does not use system proxies.
- The `asgi.py` wrapper and the two hook patches were verified by patch dry-run + compile only; running them needs ADARSH's dependencies (httpx, fastapi) which were absent. `tests/test_re_integration_live.py` covers them and must be run in your environment.
- Quality tiers and verification are heuristics; a coordinated set of independent-looking low-quality sites can still produce PARTIALLY_VERIFIED. Treat states as triage, not truth.
- Dependency vulnerability scanning was not possible offline; the core has no third-party dependencies.
