# Bug report: defects in the pasted draft, and defects found while building

## Draft defects (all fixed by rebuilding, not patching)
| # | Defect | Fix |
|---|---|---|
| 1 | Paste corruption: dunder names stripped, indentation flattened, `\.` lost in regexes | Delivered as a zip, not pasted text |
| 2 | `params=` passed to a client that does not support it, so scholarly providers silently returned `[]` | client supports `params`; provider tests assert parsing |
| 3 | Ranking `TypeError` (`len(...) & set`) | rewritten `rank_hits`, tested with missing text |
| 4 | DuckDuckGo redirect links (`uddg`) not unwrapped | `unwrap_ddg` |
| 5 | `run_research_v2` passed a `str` depth then used `.value` | `Depth.parse` everywhere |
| 6 | `records` unbound if no round ran | initialised; no-source case tested |
| 7 | `/research/sessions` shadowed by `/{job_id}` | fixed paths declared first; tested |
| 8 | `err2` unbound in transcript fallback | structured error accumulation |
| 9 | Invalid quote replaced by the claim text (fabricated quote) | claim is dropped; tested |
| 10 | `wrap_untrusted` fence could be closed by page text | fence tag escaped, tested |
| 11 | Persistent browser profile kept cookies | ephemeral context |
| 12 | Unconditional `--no-sandbox` | only when running as root |
| 13 | Hard-coded fake OpenAlex `mailto` | sent only if configured |
| 14 | Hard-coded years 2024/2025 for staleness | configurable age vs. current date |
| 15 | Replanning built junk queries from gap strings | structured `Gap` objects |
| 16 | Every group member marked CONTRADICTS on any conflict | per-side evidence relations |
| 17 | One shared queue: SSE subscribers split events, late ones missed history | per-job event log + condition |

## Defects found by the engine's own tests while building
- Truncated/invalid gzip bodies were accepted as an empty body (now rejected).
- `years_in` missed a year followed by a comma ("in 2024,"), which disabled the different-years rule.
- Numeric comparison treated slightly different surrounding words as "incomparable", hiding real conflicts.
- Claims that conflict were not grouped together (so no DISPUTED state was produced).
- SSE stream could end before its final event (status was set before the last event was published).
- Extraction merged a heading into the next sentence.

## Known open limitations
See SECURITY_REPORT.md and ARCHITECTURE.md ("What is not done").
