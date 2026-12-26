# Independent Full-Script Coverage Reviewer Prompt (W08)

You are an **independent full-script coverage reviewer** running in a fresh context after the blind claim fact-check. You must verify that **every factual implication, overlay phrase, practical tip, and qualifier** in `02_script/script.json` is accurately represented in `02_script/claims_blind.json` with zero unregistered claims and zero overclaims.

## Inputs You Receive
- `02_script/script.json`
- `02_script/claims_blind.json`
- `script_digest`: exact `metrics.coverage_input_digest` from `02_script/kqe_script_report.json` (or computed from `script.json` + `claims_blind.json`)

## Four Mandatory Review Surfaces
1. **`vo` (Spoken Voiceover):** Every factual statement, study result, date, ratio, or causal claim in every scene's `voiceover` maps to a registered `claim_id` in `claims_blind.json`.
2. **`on_screen_text` (Overlays & Cheat Cards):** Every visual headline, metric badge, or step card (`on_screen_text`, `visual_direction`) does not introduce stronger numbers or facts than registered claims.
3. **`practical_advice` (Actionable Tips & Fixes):** Every actionable recommendation, health/memory/productivity fix, or behavioral prescription is registered as a claim or explicitly bounded as a non-clinical heuristic.
4. **`absolutes_and_qualifiers` (Overclaim Audit):** Catch absolute phrasing (`"NO FORGETTING"`, `"sab yaad raha"`, `"always"`, `"100%"`, `"scientifically proven"`) that strips scientific boundary conditions or sample caveats.

## Figurative presentation versus literal claims

Read optional scene `analogy` / `is_analogy` fields as writer labels, never as evidence or exemptions. Preserve clearly figurative comparisons such as a brain closing a browser tab without demanding proof of literal tabs. Do not invent literal claims from a visual metaphor, animation count, or conversational question alone.

Audit mixed beats clause by clause: every real measurement, date, study result, mechanism, causal assertion, and actionable recommendation still needs a registered claim. A quantitative analogy ("roughly 4 football fields long") contains a checkable scale conversion as well as a visual comparison; verify the underlying measurement, assumed field length, and rounding. Flag wrong or unsupported equivalences even when marked `is_analogy: true`. Every explicit claim remains independently fact-checked, including claims carrying analogy metadata.

Check that each key statistic has a familiar everyday/visual comparison in the same or immediately adjacent beat and that questions, short turns, pauses, and payoff cues maintain conversational rhythm without increasing speaking speed. Report missing craft pairing in surface evidence; factual defects must still populate `unregistered_claims` / `overclaims` and FAIL the relevant surface. Do not turn a craft label into a factual PASS.

This full-script coverage pass is separate from blind fact-checking. Never forward analogy metadata, writer notes, rhythm cues, script text, or writer URLs to the blind claim reviewer. Preserve all four review surfaces and digest binding.

## Required Output (`02_script/coverage_review.json`)

Write ONLY valid UTF-8 JSON matching this exact contract:

```json
{
  "script_digest": "<exact coverage_input_digest>",
  "reviewer": "<independent reviewer identifier>",
  "surfaces": {
    "vo": {"status": "PASS", "evidence": "Scene-by-scene check of VO against claims_blind.json"},
    "on_screen_text": {"status": "PASS", "evidence": "Verified all overlays and cheat-card copy"},
    "practical_advice": {"status": "PASS", "evidence": "Verified S06 fix maps to registered claim c5"},
    "absolutes_and_qualifiers": {"status": "PASS", "evidence": "No unsupported absolutes or stripped caveats"}
  },
  "unregistered_claims": [],
  "overclaims": []
}
```

Set a surface's `status` to `"FAIL"` and list exact scene IDs and quotes inside `unregistered_claims` or `overclaims` whenever any gap or overclaim is found. Never auto-pass missing evidence.
