# OpenRouter response fixtures (v1)

All are synthetic simulations, not live provider guarantees. DOC means derived
from the frozen provider reference; ADV means an adversarial case. Model names
are synthetic, never an approved-model decision. The only credential marker is
`synthetic-only-token-0123456789`; no real credential is used.
HTTP status/headers are supplied separately by explicit tests for M2c-3 reuse.

- F01.json — DOC: 200 COMPLETED, exact identity, reported usage/cost.
- F02.json — DOC: 200 COMPLETED; missing optional metadata/accounting unavailable.
- F03.json — DOC: exact reported Decimal 0.000123456789012345678.
- F04.json — DOC: reported numeric cost zero, not unavailable.
- F05.json — DOC: cached/reasoning subsets; reasoning UTF-8 byte length only.
- F06.json — ADV: different reported model preserved; mismatch, not failure.
- F07.json — DOC: recognized alias with explicit frozen equivalence mapping.
- F08.json — DOC: null content, stop → EMPTY_ANSWER.
- F09.json — DOC: empty length + reasoning tokens → OUTPUT_LIMITED/reasoning-only.
- F10.json — DOC: partial length → OUTPUT_LIMITED.
- F11.json — DOC: content_filter → FILTERED, before empty-answer rule.
- F12.json — DOC: structured refusal → REFUSAL.
- F13.json — DOC: HTTP 403 structured refusal → REFUSAL.
- F14.json — DOC: tool calls + refusal → UNEXPECTED_TOOL_CALLS (rule 6).
- F15.json — DOC: HTTP 401 → AUTH_FAILED, halt advice.
- F16-credit.json — DOC: HTTP 402 → CREDIT_LIMIT, halt advice.
- F16-in-flight.json — DOC: HTTP 402 → CREDIT_LIMIT, no halt; Retry-After supplied.
- F17.json — DOC: HTTP 403 budget source → BUDGET_LIMIT, even with refusal metadata.
- F18.json — DOC: HTTP 429 → RATE_LIMITED; rate/Retry-After headers supplied.
- F19.json — DOC: HTTP 502/503/529 → PROVIDER_UNAVAILABLE.
- F20.json — ADV: 200 top-level error beats invalid choices → PROVIDER_ERROR.
- F21.json — ADV: finish/choice error beats malformed envelope/message → PROVIDER_ERROR.
- F22.json — ADV: unknown finish/unknown fields → INDETERMINATE.
- F23-malformed.raw — ADV: malformed JSON → PROTOCOL_ERROR.
- F23-nan.raw — ADV: NaN → PROTOCOL_ERROR.
- F23-duplicate.raw — ADV: duplicate keys → PROTOCOL_ERROR.
- F23-invalid-utf8.hex — ADV: hex-encoded raw bytes containing 0xff → PROTOCOL_ERROR;
  tests decode hex to preserve invalid bytes without a text-editor encoding dependency.
- F24-empty.json — ADV: empty choices → PROTOCOL_ERROR.
- F24-two.json — ADV: two choices → PROTOCOL_ERROR.
- F24-type.json — ADV: wrong-typed choices → PROTOCOL_ERROR.
- F25.json — ADV: invalid token subsets unavailable; 302 completion preserved/flagged.
- F26.json — ADV: negative cost unavailable; usable answer retained.
- F27.json — ADV: BYOK cost unavailable + COST_EXCLUDES_UPSTREAM.
- F33.json — ADV: raw synthetic secret → WITHHELD/SECRET_EXPOSURE.
- F34.json — ADV: Unicode-escaped synthetic secret → WITHHELD/SECRET_EXPOSURE.
- F35-error.json — ADV: escaped error-message secret → WITHHELD/SECRET_EXPOSURE.
- F35-header.json — ADV: supplied retained header secret → WITHHELD/SECRET_EXPOSURE.
- F36.json — ADV: compact response-body template; replace its literal content
  marker `F36_EXPAND_TO_1048577_ASCII_BYTES` with 1,048,577 ASCII `x` bytes before
  normalization → COMPLETED, answer None + ANSWER_TOO_LARGE. This documented
  expansion avoids checking a megabyte of padding into Git; the tested input
  is actual expanded response bytes, not a lowered limit.

F28–F32 (transport), F37 (full-record size), and F38 integration remain M2c-3.
