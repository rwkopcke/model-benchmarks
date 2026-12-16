# OpenRouter provider reference v1

**ASSUMPTION — provenance:** This reference transcribes the approved design
and provider facts **per planner M2c-0 research, retrieved 2026-12-15**. It is
not a fresh provider verification. The orchestrator spot-checked U3, U14 and
U15 on 2026-12-15, confirming the shared reasoning/completion budget,
completion tokens including reasoning, effort/max_tokens “not both”, cost
“in credits”, and deprecated `usage.include`. LIVE items remain unresolved.

**HARNESS POLICY — A3/A8:** This is a versioned contract/design, not implemented
behavior or authorization for network use. Authority is user-revised M2a
D1–D10/A1–A3, then M2c-0 N1–N19, then external-review A4–A8 and N
clarifications; latest wins. See [approved M2 architecture](../architecture.md#m2-design-approved).
Every substantive paragraph/table row below is tagged DOCUMENTED (with U-ref),
HARNESS POLICY (decision), ASSUMPTION, or LIVE. A DOCUMENTED statement reports
the research, not a guarantee independently tested by this task.

## Endpoint and authentication

**DOCUMENTED — U1/U6:** Chat completions use
`POST https://openrouter.ai/api/v1/chat/completions` with Bearer authentication.
Docs describe `sk-or-v1-` plus 64 hex keys; JWTs are also accepted.

**HARNESS POLICY — A1/N6:** Fixed scheme/host/path/port 443. Validate destination
and complete request before reading credentials. Ephemeral credentials are
separate from ModelConfiguration, redacted in repr, non-pickleable and not
ordinarily serializable. No-follow safe file access validates ownership,
permissions, regular-file type and size on the opened fd; sanitize exceptions
including cause/context. No brittle undocumented key-format checks.

**HARNESS POLICY — N6:** M2c-0 conservative validation proposal: 20–4096 bytes,
printable ASCII token68 characters, no whitespace/CR/LF; strip one trailing
file newline. A prefix other than `sk-or-v1-` yields at most a non-blocking
finding. This is local safe-transport validation, not a provider key guarantee.

**HARNESS POLICY — D1/D4/N5/N19:** Send Authorization Bearer (never retain its
value), Content-Type application/json, Accept application/json,
Accept-Encoding identity, Content-Length, Connection close,
User-Agent `model-benchmarks/<version>`, X-OpenRouter-Metadata enabled.
Omit HTTP-Referer, X-OpenRouter-Title and X-OpenRouter-Categories. No streaming,
automatic retries, tools or alternative-model fallback; one HTTP request per
invocation. Provider-side fallback is not a client retry.

## Request contract and full allowlist

**HARNESS POLICY — A2/N1/N2/A5:** Explicit allowlist, never blind forwarding of
`ModelConfiguration.parameters`. Unknown keys at every level are rejected.
Canonical UTF-8 JSON; serialized request body ≤1 MiB. Validate configuration →
model guard → body build/size → credential load → connect. Required/fixed
fields are harness-generated where indicated, not arbitrary caller input.

| Name | Type and rule | Required/optional | Translation | Interactions | Initial M2 |
| --- | --- | --- | --- | --- | --- |
| prompt/messages | **HARNESS POLICY D1/N1:** frozen assignment text, one string user message | Required | `messages:[{"role":"user","content":text}]` | No system/agent/context/hidden tests/answers; prompt bytes/hash retained separately | Yes |
| model | **HARNESS POLICY N4:** frozen approved id; grammar and denylist below | Required | `model` | No automatic routing, suffix or alias escape | Yes |
| output_token_limit | **HARNESS POLICY N2:** integer not bool, 16–32768 | Required, frozen | `max_completion_tokens` | Sole wire output-limit field; includes reasoning | Yes |
| stream | **HARNESS POLICY D4/N1:** false | Required, fixed | `stream:false` | Caller cannot set stream/options | Yes |
| temperature | **HARNESS POLICY A2:** finite number 0–2 | Optional, omitted if unset | Same name | Freeze before comparative trial | Yes |
| top_p | **HARNESS POLICY A2:** finite number >0 and ≤1 | Optional | Same name | Freeze before comparative trial | Yes |
| seed | **HARNESS POLICY A2:** integer not bool, 0..2^63−1 | Optional | Same name | Requested setting is not proof of provider compliance | Yes |
| reasoning.effort | **HARNESS POLICY N17:** max/xhigh/high/medium/low/minimal/none | Optional | Nested reasoning.effort | Exclusive with reasoning.max_tokens; frozen | Yes |
| reasoning.max_tokens | **HARNESS POLICY N17:** integer not bool, ≥1 and <output_token_limit | Optional | Same nested field | Exclusive with effort | Yes |
| reasoning.exclude | **HARNESS POLICY N17:** false | Fixed if reasoning configured | Same nested field | No assumption text will be returned | Yes |
| provider.require_parameters | **HARNESS POLICY N3:** true | Required, fixed | Same nested field | Never silently relax | Yes |
| provider.data_collection | **HARNESS POLICY N3/D9:** documented allow/deny control; default deny | Required default | Same nested field | Explicit settings frozen; never silently relax deny | Yes |
| provider.zdr | **HARNESS POLICY N3/D9:** bool; default true | Required default | Same nested field | Explicit settings frozen; never silently relax true | Yes |
| provider.only | **HARNESS POLICY A2/D9:** unique 1–16-slug list if present | Optional | Same nested field | No overlap with ignore; slug grammar below | Yes |
| provider.ignore | **HARNESS POLICY A2/D9:** unique 1–16-slug list if present | Optional | Same nested field | No overlap with only | Yes |
| provider.order | **HARNESS POLICY A2/D9:** unique 1–16-slug list if present | Optional | Same nested field | allow_fallbacks=false caveat below | Yes |
| provider.allow_fallbacks | **HARNESS POLICY D9:** bool, default true | Defaulted | Same nested field | Provider fallback permitted; model fallback prohibited | Yes |
| X-OpenRouter-Metadata | **HARNESS POLICY N5:** enabled | Required header | Not a JSON field | Retain only safe approved metadata | Yes |
| Authorization | **HARNESS POLICY A1/N6:** safe ephemeral token | Required header | Bearer token | Loaded only after request validation; never serialized | Yes |
| top_k, min_p, top_a | **HARNESS POLICY A2:** deferred sampling controls | Not allowed | None | Require approval before use | No |
| frequency_penalty, presence_penalty, repetition_penalty, stop | **HARNESS POLICY A2:** deferred sampling controls | Not allowed | None | Require approval before use | No |
| provider.quantizations | **HARNESS POLICY A2:** deferred | Not allowed | None | Require approval before use | No |

**HARNESS POLICY — N4/D9:** Model grammar is
`^[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*$`, no `:` or `~`, plus an
explicit frozen approved-id allowlist. Maintained router denylist as of
2026-12-15: `openrouter/auto`, `openrouter/auto-code`, `openrouter/free`,
`openrouter/pareto-code`, `openrouter/fusion`, `nvidia/switchyard`,
`typesafe/jev-router`. Initial M2 rejects variants `:free`, `:batch`,
`:thinking`, `:extended`, `:nitro`, `:floor`, `:exacto`, `:online`.
Provider slugs use `^[a-z0-9-]+(/[a-z0-9-]+){0,3}$`.

**DOCUMENTED — U1/U3/U8/U14:** Provider docs describe sampling, routing,
reasoning and output controls. `max_completion_tokens` shares the budget with
reasoning; the OpenAPI spec marks `max_tokens` deprecated. Reasoning guidance
also refers to max_tokens “or” max_completion_tokens, and says effort and
reasoning max_tokens are “not both”.

**HARNESS POLICY — N1/N17:** Reject legacy/conflicting aliases locally.
Mutual-exclusion enforcement is harness policy, not a documented guarantee
that the server rejects both fields. Do not equate require_parameters with
independent verification of effective settings.

## Prohibited fields and capabilities

**HARNESS POLICY — A2/N1/N4/N19:** Reject the following before credential read
or socket creation, including unknown keys at any level:

| Group | Rejected names |
| --- | --- |
| **HARNESS POLICY A2:** tools | tools, tool_choice, parallel_tool_calls, deferred_tools, stop_server_tools_when |
| **HARNESS POLICY A2/N4:** search/model routing | plugins (all), :online, models, route, router slugs, ~ aliases, : variants |
| **HARNESS POLICY A2:** output features | response_format, prediction, logprobs, top_logprobs, logit_bias, modalities, image_config |
| **HARNESS POLICY D4/A2:** streaming/debug | caller stream, stream_options, debug, trace |
| **HARNESS POLICY A2:** cache/session/user metadata | cache_control, prompt_cache_key, prompt_cache_options, session_id, user, metadata |
| **HARNESS POLICY A2:** service/routing extras | service_tier, provider.sort, max_price, preferred_min_throughput, preferred_max_latency, enforce_distillable_text, options, tee |
| **HARNESS POLICY N1/N17:** output/reasoning aliases | max_tokens, max_output_tokens, reasoning_effort, include_reasoning, reasoning.enabled, reasoning.mode, reasoning.context, reasoning.summary |
| **HARNESS POLICY A2:** accounting request | usage (including usage.include) |

**DOCUMENTED — U15:** `usage.include` is deprecated; accounting is not enabled
by forwarding a caller-supplied usage option.

## Response fields and evidence

| Field | Treatment |
| --- | --- |
| id | **HARNESS POLICY A6:** preserve generation id only if `^[0-9A-Za-z_-]{1,128}$`. |
| object | **HARNESS POLICY N13:** must be `chat.completion`. |
| created | **HARNESS POLICY N13:** integer, not bool. |
| model | **HARNESS POLICY D3/A6:** required reported model, never automatically verified identity. |
| provider | **LIVE — U1/U2:** absent from OpenAPI schema, example display name only; preserve bounded verbatim value safely, never map to slug or verify it. |
| choices | **HARNESS POLICY N13:** exactly one entry, index 0, assistant role. |
| message.content | **HARNESS POLICY D7/N13:** string, joined array of text parts, or null→empty; wrong types protocol error. |
| reasoning/reasoning_details | **HARNESS POLICY N8/A5:** record presence/length only, no extra complete reasoning copy. |
| refusal/tool_calls | **HARNESS POLICY N13:** structured classification inputs, not message-text inference. |
| finish_reason | **DOCUMENTED — U1/U2:** stop, length, content_filter, tool_calls, error or null; unknown handled as indeterminate by local policy. |
| native_finish_reason | **HARNESS POLICY N13:** bounded token, retained safely. |
| unknown fields | **HARNESS POLICY N8:** ignore for normalization; bytes remain in safely retained raw evidence. |

**HARNESS POLICY — D2/N8/A5:** One canonical JSON artifact,
`schema:"model_benchmarks.exchange/1"`, keeps requested configuration,
outgoing body bytes, response bytes and normalized fields distinct. Base64
retains exact bytes where safe. Explicit EXACT/REDACTED/TRUNCATED/WITHHELD/
ABSENT fidelity; hashes cover only retained bytes, never a fictional original.
Fields and serialized-size budget are specified in the architecture.

**HARNESS POLICY — A5/N16:** Successful body ≤4 MiB, error body ≤64 KiB,
extracted answer copy ≤1 MiB UTF-8, entire actual serialized record ≤16 MiB,
including escaping/Base64/envelope. Oversize answer copy is null with
ANSWER_TOO_LARGE, never an implicitly complete truncation. Complete candidate
material can only come from safe complete response evidence. If a known secret
appears, withhold the entire body, set WITHHELD/SECRET_EXPOSURE and answer null.
Scan raw bytes, decoded values (including Unicode escapes), allowed headers,
normalized records and diagnostics. Never leak exceptions or their chains.
Provider error text/flagged_input live only in body_b64, not copied diagnostics.

## Ordered 200-response precedence

**HARNESS POLICY — N12/N13/N16:** N16 secret containment overrides publication
of any unsafe body/answer. Otherwise first matching rule wins:

| Order | Condition | Result |
| --- | --- | --- |
| 1 | **HARNESS POLICY N7/N13:** invalid strict JSON: UTF-8, duplicates, depth, oversized numeric token | PROTOCOL_ERROR; infrastructure |
| 2 | **HARNESS POLICY N13:** top-level error | PROVIDER_ERROR; infrastructure |
| 3 | **HARNESS POLICY N13:** choices missing, empty, >1 or invalid shape | PROTOCOL_ERROR; infrastructure |
| 4 | **HARNESS POLICY N13:** finish_reason error or choice.error | PROVIDER_ERROR; infrastructure |
| 5 | **HARNESS POLICY N13:** wrong-typed required message fields | PROTOCOL_ERROR; infrastructure |
| 6 | **HARNESS POLICY N13:** non-empty tool_calls or finish tool_calls | UNEXPECTED_TOOL_CALLS; response |
| 7 | **HARNESS POLICY N13:** non-empty refusal | REFUSAL; response |
| 8 | **HARNESS POLICY N13:** content_filter | FILTERED; response |
| 9 | **HARNESS POLICY D7/N10:** length | OUTPUT_LIMITED; reasoning-only flag if empty content and reasoning tokens >0 |
| 10 | **HARNESS POLICY D7:** empty/whitespace content | EMPTY_ANSWER; response |
| 11 | **HARNESS POLICY D7:** stop | COMPLETED; response |
| 12 | **HARNESS POLICY N12:** otherwise | INDETERMINATE; response |

**HARNESS POLICY — N13/A8:** All protocol/provider infrastructure failures
(including rule 5) use the M1 infrastructure path below; rules 6–12 are
response classifications, not correctness judgments. Required object/model/
created/index/role validation still applies; no malformed required envelope is
accepted merely because an answer string exists.

## HTTP and error mapping

**DOCUMENTED — U4/U5/U19:** Research describes HTTP errors, structured
`error.metadata.error_type` and budget metadata. Provider text is not a stable
classification contract; key-limit 402/403 distinctions still need LIVE checks.

**HARNESS POLICY — N13:** Use only known documented enum error_type values
(e.g. refusal/content_policy_violation). If error.code differs from status,
HTTP status wins plus finding. HTTP 403 alone does not establish refusal.

| HTTP condition | Classification | Halt advised |
| --- | --- | --- |
| **HARNESS POLICY N13:** 401 | AUTH_FAILED | yes |
| **HARNESS POLICY N13:** 400/413/422 | REQUEST_REJECTED | no |
| **HARNESS POLICY N13:** 402 | CREDIT_LIMIT | yes, except limit_source=openrouter_in_flight_budget |
| **HARNESS POLICY N13:** 403 + budget limit_source | BUDGET_LIMIT | yes |
| **HARNESS POLICY N13:** 403 + error_type=refusal | REFUSAL | — |
| **HARNESS POLICY N13:** 403 + content_policy_violation | FILTERED | — |
| **HARNESS POLICY N13:** other 403 | PERMISSION_DENIED | yes |
| **HARNESS POLICY N13:** 404 | NOT_FOUND_OR_NO_ROUTE | — |
| **HARNESS POLICY N13:** 408/524 | UPSTREAM_TIMEOUT | — |
| **HARNESS POLICY N13:** 429 | RATE_LIMITED | — |
| **HARNESS POLICY N13:** 500 | SERVER_ERROR | — |
| **HARNESS POLICY N13:** 502/503/529 | PROVIDER_UNAVAILABLE | — |
| **HARNESS POLICY N13:** 3xx | UNEXPECTED_REDIRECT | — |
| **HARNESS POLICY N13:** 1xx | PROTOCOL_ERROR | — |

**HARNESS POLICY — D4/N13:** Closed StrEnum categories, never message-text
matching. Local failures: DNS_FAILURE, DNS_WORKERS_EXHAUSTED, CONNECT_FAILURE,
TLS_FAILURE, DEADLINE_EXCEEDED, INACTIVITY_TIMEOUT, RESPONSE_TOO_LARGE,
INCOMPLETE_BODY, UNSUPPORTED_ENCODING, SECRET_EXPOSURE, PROTOCOL_ERROR;
before sending: REQUEST_TOO_LARGE, CONFIGURATION_REJECTED,
CREDENTIAL_UNAVAILABLE. Charge status is NOT_SENT/UNKNOWN/REPORTED. Record
Retry-After (seconds ≤86400 or HTTP-date) and rate-limit headers only; no retry.
Halt advice is evidence, M5 decides action.

**HARNESS POLICY — A8/D7 (M1 D5):** Every infrastructure failure maps through
`record_harness_error` to attempt HARNESS_ERROR, trial ABORTED and
`TrialOutcome.INFRASTRUCTURE_FAILURE`; rerun a fresh trial without consuming
candidate correction allowance. Responses map to `record_response` /
RESPONSE_RECORDED. M5 decisions such as record_no_code and M5/M6 correction
consumption are deferred. Publish the exchange via put_artifact as raw_response
or failure.evidence_sha256 before any terminal snapshot. M1 prohibits distinct
new terminal-trial artifacts, permits only verified existing reuse without
rewrite, and validates full history on every put_artifact; see the exact rule
quoted in the architecture and `docs/storage/README.md`.

## Reasoning and token accounting

**DOCUMENTED — U14/U15:** Completion tokens include reasoning tokens;
max_completion_tokens shares their budget. Research reports effort levels may
silently map to nearest supported level; mandatory-reasoning models may reject
none with 400. Returned reasoning text is not guaranteed.

**HARNESS POLICY — N9/N10/N17:** Either effort
(max/xhigh/high/medium/low/minimal/none) or reasoning.max_tokens (integer ≥1
and <output limit), never both; reasoning.exclude=false; freeze settings.
`TokenUsage.output=completion_tokens`, reasoning subset of output, cached subset
of input; do not double count. Accept integer counts not bool in 0–10^9.
Invalid/missing optional counts → UNAVAILABLE plus finding, usable answer stays.
cached>prompt or reasoning>completion invalidates only that subset; total
mismatch gives finding only. Preserve valid completion counts above requested
limit and flag them, never discard them.

**DOCUMENTED — U15:** The researched example reports completion_tokens 302
with an output limit of 300; exceeding the request is not grounds to erase
otherwise valid reported accounting.

## Cost and exact Decimal parsing

**DOCUMENTED — U15/U16/U17:** Usage accounting describes cost “in credits”,
BYOK exclusions and zero-completion insurance. The 1 credit = 1 USD statement
was documented for credits endpoints only, not independently confirmed for
chat responses by this task.

**HARNESS POLICY — D6/N7/N11:** Reported cost is not reconciled billed cost.
Treat valid usage.cost as REPORTED USD subject to LIVE semantics/denomination
confirmation. Parse money directly from original JSON numeric text to Decimal,
never through float. N7 extends loads_strict with keyword-only opt-in flag
(e.g. parse_float_decimal=False), default unchanged; token length ≤160,
finite value then ensure_decimal_bounds; strict duplicates/depth/UTF-8/size
checks retained, encode_decimal for output. This extension is M2b-1a only.

**HARNESS POLICY — N7/N9:** A strict-parser resource or safety limit violation,
including a >160-character or out-of-bounds numeric token, fails strict parsing
of the whole body; a later adapter may classify this as PROTOCOL_ERROR.
Successfully parsed but semantically invalid optional accounting becomes
UNAVAILABLE plus a finding, without discarding an otherwise usable answer.
The parser is provider-neutral: only general bounds, no monetary semantics.
The future provider adapter explicitly converts integer-valued money (e.g.
`"cost": 0`, parsed as int) and validates non-negativity.

**HARNESS POLICY — N11:** BYOK unsupported; is_byok:true sets actual cost
UNAVAILABLE plus COST_EXCLUDES_UPSTREAM. Incomplete/malformed cost unavailable,
never zero; provider-reported zero is REPORTED 0, including free/insurance
cases. estimated remains UNAVAILABLE without a frozen pricing_reference.
Keep reported/estimated/unavailable/reconciled distinct; reconciliation and
generation-stats lookup are M6, not extra requests during an M2 invocation.

## Identity and routing

**HARNESS POLICY — D3/D5/A6:** Provider-reported identity is not independently
verified runtime identity. Separate requested model/settings, reported model/
settings/provider, generation id and independently verified evidence. Initial
ModelConfiguration.runtime_model and Attempt.runtime_model stay UNAVAILABLE
with a reason referencing exchange evidence, not a new EvidenceStatus or M1
bootstrap mechanism. Identity match: exact/recognized_alias/mismatch/unavailable;
recognized aliases require frozen documented equivalence map (empty default,
no runtime lookup). Preserve unexpected models and flag comparability unresolved;
never silently relabel/discard them or automatically call mismatch transport
failure. Eligibility is deferred to M5–M8.

**DOCUMENTED — U8/U9/U10/U11/U12/U13:** Provider routing, model fallback,
variants, alias resolution, routers and metadata are separate provider features.

**HARNESS POLICY — D9/N4/N5:** Only explicit approved plain model ids; no
alternative-model fallback or routers. Provider only/ignore/order and fallback
controls are allowlisted. Preserve safe reported provider verbatim, not as a
verified slug. Request X-OpenRouter-Metadata enabled; no live lookup to fill
missing identity. Routing/comparison conditions freeze before M8 trials.

## Privacy controls and limits of assurances

**HARNESS POLICY — N3/D9:** Default require_parameters=true,
data_collection=deny, zdr=true. Never silently relax them. Freeze explicit
routing/privacy/comparison settings before comparative trials in M8; confirm
applicable provider policies before M2e, not after observing results.

**DOCUMENTED — U8/U18:** Per planner research, account-level settings combine
with request settings; ZDR permits in-memory implicit caching and endpoints
with safety retention unless the account is ZDR-only. allow_fallbacks:false
with order still leaves private endpoints eligible. These are limits on privacy
assurances, not proof of a specific request's treatment.

**LIVE:** Workspace/enterprise override rules are unspecified. Provider-logging
and data-collection pages were not read by the planner: only fetch success was
recorded. Their contents and the applicable policies must be confirmed before
M2e; no assurance is inferred from successful retrieval.

## Response-header allowlist

**HARNESS POLICY — N18/A1/N16:** Retain only Content-Type, Content-Length,
Content-Encoding, Transfer-Encoding, Date, Retry-After, X-RateLimit-Limit,
X-RateLimit-Remaining and X-RateLimit-Reset. Maximum 32 entries and 256 bytes
per value, all known-secret scanned. Never retain Location, Authorization or
unapproved metadata. Unsafe values must not enter records/diagnostics.

## Transport and deadline limitations

**HARNESS POLICY — D8/N14/A7:** Stdlib http.client, not urllib (unwanted proxy
environment/macOS _scproxy discovery and redirects). DNS getaddrinfo in bounded
worker, join min(10 s, remaining); TCP to resolved IP min(10 s, remaining);
TLS remaining-time cap, default context/check_hostname/CERT_REQUIRED/TLS ≥1.2,
server_hostname set. Optional regular-file CA bundle; flag SSL_CERT_FILE or
SSL_CERT_DIR, never disable verification. Request write min(60 s, remaining),
body reads min(300 s, remaining). Cap every blocking operation's timeout by
remaining deadline where practical; account explicitly for TLS/header parsing.

**HARNESS POLICY — D8/N14:** http.client header limits are 65,536 bytes/line
and 100 headers; slow-drip header protection relies on watchdog target.
Oversize Content-Length refused unread; chunked body counted to cap+1;
incomplete body INCOMPLETE_BODY with TRUNCATED fidelity. Require
application/json and identity Content-Encoding. Minimal HTTP/1.1, one request/
connection, Content-Length or chunked, no redirect, keep-alive or decompression.

**HARNESS POLICY — N14 as amended/A7:** Overall target 600 s; watchdog calls
shutdown(SHUT_RDWR) on raw socket, main thread maps to DEADLINE_EXCEEDED;
shutdown grace 2 s. The deadline watchdog does not guarantee a hard return
deadline. This supersedes M2c-0's “600 s + 2 s guarantee”. DNS threads cannot
be forcibly killed by Python; bound all outstanding/abandoned workers across
requests, explicit DNS_WORKERS_EXHAUSTED on exhaustion, no unbounded creation.
Numeric bound: to be proposed in M2b-2 and approved by the orchestrator/user.
Cross-thread SSL shutdown behavior requires real-socket loopback evidence.

## Deterministic fixtures and network restrictions

**HARNESS POLICY — A4/N15:** SimulatedAdapter tests callers; ScriptedTransport
feeds raw HTTP into real OpenRouter normalization. Inject clocks, ids and
transport for repeatable byte-identical evidence; label simulated timing as
simulated, not measured API performance. Fixtures are version-controlled under
tests/fixtures/openrouter/ with synthetic credential. DOC means derived from
documentation; ADV means adversarial. Both are simulations, not live evidence;
the matrix mixes DOC response cases and ADV faults, without claiming every
synthetic behavior is a provider guarantee.

| Fixture | Scenario and expected outcome |
| --- | --- |
| F01–F05 | **HARNESS POLICY N7/N9/N11 (DOC):** full COMPLETED/exact identity/REPORTED tokens+cost; missing optional metadata; exact 0.000123456789012345678; reported cost 0; cached/reasoning counts. |
| F06–F07 | **HARNESS POLICY D5/A6 (DOC/ADV):** different model → mismatch/unresolved, not failure; recognized alias via frozen equivalence map. |
| F08–F14 | **HARNESS POLICY D7/N13 (DOC):** empty stop→EMPTY_ANSWER; empty length+reasoning→OUTPUT_LIMITED/reasoning-only; partial length→OUTPUT_LIMITED; content_filter→FILTERED; refusal→REFUSAL; 403 structured refusal→REFUSAL; tools→UNEXPECTED_TOOL_CALLS. |
| F15–F19 | **HARNESS POLICY N13 (DOC):** 401; 402 credit and in-flight with Retry-After; 403 budget; 429 rate headers; 502/503/529 mapping. |
| F20–F22 | **HARNESS POLICY N12/N13 (DOC/ADV):** 200 error-only; finish error; unknown finish/unknown fields→INDETERMINATE. |
| F23–F27 | **HARNESS POLICY N7/N9/N11 (ADV):** malformed JSON/NaN/duplicate/invalid UTF-8; empty/two/wrong-typed choices; bad tokens including above-limit preserved+finding; bad cost; is_byok. |
| F28–F32 | **HARNESS POLICY D8/N14 (ADV):** Content-Length/chunk oversize; truncated; gzip; 301/307; DNS/connect/TLS/header/body stalls. |
| F33–F35 | **HARNESS POLICY A1/N16 (ADV):** raw secret, Unicode-escaped content secret, error/header secret→WITHHELD/SECRET_EXPOSURE; no exception-chain leak. |
| F36–F38 | **HARNESS POLICY A2/A5/N4 (ADV):** answer >1 MiB; maximal actual record ≤16 MiB; prohibited parameter/router/variant rejected before credential read/socket. |
| Additions | **HARNESS POLICY A7/N14/N15 (ADV):** cross-request DNS worker exhaustion and real-loopback HTTPS deadline/slow-drip/shutdown behavior. |

**HARNESS POLICY — N15/A4:** Autouse guard forbids external network in ordinary
and simulated tests; does not cover subprocesses or C-level calls. Only
explicitly authorized isolated loopback HTTPS tests may use sockets with
synthetic keys/certificates. Proposed M2b-2 resolution: explicit host/port/CA
trust on transport construction for tests; OpenRouter endpoint remains fixed
without override. OPEN: stdlib cannot generate certificates; choose committed
static synthetic fixtures or a system tool before M2b-2, no downloads.

## Controlled live validation (M2e; not authorized now)

**HARNESS POLICY — D10/A1/N3:** Separate user authorization for model,
pricing/budget and output location (proposed results/) is required. At most
3 sequential requests, stop after first fully successful exchange. Stop
immediately on AUTH/CREDIT/BUDGET/PERMISSION errors, SECRET_EXPOSURE, TLS
failure, redirect or protocol error suggesting a harness defect. No candidate
execution. A dedicated limited-credit key is stored by the user at
`~/.secrets/...`, mode 600; do not read it during this documentation task.

**DOCUMENTED — U5/U6:** Per-key limits can overshoot; limited credit is not a
guaranteed spending ceiling.

**HARNESS POLICY — D6/D10:** Distinguish configured limit, estimated cost,
reported cost, reconciled charge and absence of guaranteed ceiling. Observe
provider presence, pinned-id equality, chat cost precision/USD, headers,
require_parameters behavior, router metadata and unmet privacy constraints;
record actual/unavailable evidence honestly, not assumed success. Privacy-page
confirmation must precede requests. M2d independent verification precedes M2e.

## LIVE / unverified items

| Item | Required controlled check or unresolved fact |
| --- | --- |
| **LIVE:** provider | Presence and relation of display name to provider slugs; never infer mapping. |
| **LIVE:** model | Equality to pinned requested id. |
| **LIVE:** cost | Precision and USD denomination on chat responses; credits-endpoint equivalence alone is insufficient. |
| **LIVE:** HTTP | Request-id headers, compression, charset, redirects, server 413 threshold and timeout. |
| **LIVE:** privacy | Status for unmet data_collection/zdr, workspace overrides, applicable provider policies. |
| **LIVE:** reasoning | require_parameters with reasoning, silent effort mapping; effective settings not independently proved. |
| **LIVE:** limits | 402 versus 403 for key limits. |
| **LIVE:** max_tokens | OpenAPI deprecation versus reasoning guide's max_tokens “or” max_completion_tokens budget language. |
| **LIVE:** effort plus max_tokens | Docs say “not both”; local rejection is policy, not a verified server rejection. |
| **LIVE:** unread pages | Provider-logging/data-collection pages: fetched successfully but not read; confirm before M2e. |

## Source URL list

**DOCUMENTED — U1–U20 (source index):** The following URLs identify the planner
M2c-0 research, retrieved 2026-12-15, not new accesses by this task. U3/U14/U15
were additionally spot-checked by the orchestrator on that date.

| Ref | URL |
| --- | --- |
| U1 | https://openrouter.ai/docs/api/api-reference/chat/create-a-chat-completion.md |
| U2 | https://openrouter.ai/docs/api_reference/overview.md |
| U3 | https://openrouter.ai/docs/api_reference/parameters.md |
| U4 | https://openrouter.ai/docs/api_reference/errors-and-debugging.md |
| U5 | https://openrouter.ai/docs/api_reference/limits.md |
| U6 | https://openrouter.ai/docs/api_reference/authentication.md |
| U7 | https://openrouter.ai/docs/api_reference/versioning.md |
| U8 | https://openrouter.ai/docs/guides/routing/provider-selection.md |
| U9 | https://openrouter.ai/docs/guides/routing/model-fallbacks.md |
| U10 | https://openrouter.ai/docs/guides/routing/model-variants/overview.md |
| U11 | https://openrouter.ai/docs/guides/features/latest-resolution.md |
| U12 | https://openrouter.ai/docs/guides/routing/routers/overview.md |
| U13 | https://openrouter.ai/docs/guides/routing/routers/router-metadata.md |
| U14 | https://openrouter.ai/docs/guides/best-practices/reasoning-tokens.md |
| U15 | https://openrouter.ai/docs/cookbook/administration/usage-accounting.md |
| U16 | https://openrouter.ai/docs/guides/overview/auth/byok.md |
| U17 | https://openrouter.ai/docs/guides/features/zero-completion-insurance.md |
| U18 | https://openrouter.ai/docs/guides/features/zdr.md |
| U19 | https://openrouter.ai/docs/api_reference/debugging.md |
| U20 | https://openrouter.ai/docs/api/api-reference/generations/get-request-&-usage-metadata-for-a-generation.md |

## Revision log

**HARNESS POLICY — A3/A8:** v1, 2026-12-15, MB-M2B-000: initial approved
contract transcription, with external amendments, source provenance and LIVE
items preserved. Documentation only; pending orchestrator review, no provider
re-verification, implementation or live authorization.
