# Approved Architecture

## Scope and benchmark sequence

B1, standalone numerical code generation, is the initial benchmark. B2
(diagnosis and correction), B3 (bounded feature implementation), and B4
(correction from standardized failure evidence) follow only after B1 is
implemented and validated.

The first model interface is a direct model API adapter, initially targeting
OpenRouter. It must support simulated responses before any live integration is
relied upon. An OpenCode adapter for repository-based experiments is deferred
to M9.

## Trust boundary and candidate execution

Candidates receive assignment text only. They receive no host tools and no
hidden acceptance tests. Candidate responses are untrusted data, not trusted
harness code, and must never be executed on the host.

The trusted host owns benchmark definitions, independent expected results,
acceptance tests, artifact validation, and scoring. The untrusted candidate
execution environment receives only the candidate artifacts and test inputs
necessary for an authorized run. Expected answers, independent acceptance
tests, credentials, and scoring logic must not enter that environment.

Colima with the Docker CLI is the approved isolation approach. Installation
and configuration are deferred to M4 and require user authorization. Candidate
execution VMs and containers must not mount the host home directory or any
host repository. Candidate process output is untrusted and must be validated
externally before it influences a result. No candidate code may run before M4
safety acceptance.

## Runtime and development dependencies

Runtime code uses the Python standard library initially. pytest, Ruff, and
mypy are development tools. No GUI, Polars, or DuckDB dependency is approved
initially.

## B1 numerical verification and error contract

Expected results must be derived independently of candidate implementations.
The principal reference method is high-precision `Decimal`, supplemented by
selected `Fraction` calculations and mathematical identities. Tolerances must
be independently justified and frozen before comparative trials; absolute
tolerances must not conceal errors in very small nonzero results.

The B1 error contract requires invalid inputs to raise `ValueError` and
numerical overflow to raise `OverflowError`. Acceptance coverage must include
subnormal values and extremely large positive integer compounding frequencies,
in addition to ordinary cases, boundaries, invalid inputs, stability,
precision, underflow, overflow, and cancellation.

## Correction workflow

At most two correction rounds are permitted, using standardized feedback.
First-attempt success and eventual success after correction must be recorded
separately. Every correction round and intervention remains part of the run
evidence.

## Reporting and result storage

Correctness, efficiency, and economics are reported separately; speed or low
cost cannot offset a blocking correctness or safety failure. Missing
measurements are recorded explicitly as `unavailable`, never as zero. Actual
and estimated costs must be distinguished.

Raw responses, generated artifacts, test evidence, and result records are
stored in the git-ignored `results/` directory.

## Milestones and dependencies

| Milestone | Scope | Depends on |
| --- | --- | --- |
| M0 | Development environment and approved design | — |
| M1 | Benchmark schemas and artifact storage | M0 |
| M2 | Direct API adapter with simulated responses | M1 |
| M3 | Independent B1 numerical acceptance suite | M1 |
| M4 | Restricted execution environment and safety validation | M0 |
| M5 | Candidate execution and external judgment | M2, M3, M4 |
| M6 | Controlled correction workflow and cost measurement | M5 |
| M7 | Comparative reporting | M6 |
| M8 | Freeze B1 and establish fresh Ergo baseline | M7 |
| M9 | OpenCode adapter for repository-based experiments | M8 |

M4 installation of Colima or Docker requires explicit user authorization.

## Safety boundaries

The trusted host maintains control of assignments, expected results,
acceptance tests, and scoring. Candidate responses and process output cross
the boundary into the host only as untrusted data for external validation.
Candidate code remains confined to the approved, isolated VM/container
environment after M4 acceptance. The host home directory, host repositories,
credentials, expected answers, and independent scoring assets are never
exposed to candidate containers.

## Unresolved validation requirements

- The sandbox is not installed or validated. M4 must demonstrate network
  isolation, resource limits, timeouts, and filesystem restrictions.
- B1 tolerances have not been derived or frozen; this is M3 work.
- Benchmark schemas are not defined; this is M1 work.
- Actual runtime model identity and billed-cost availability from OpenRouter
  have not been verified; this belongs to M2 and M6 respectively.
- No candidate code may run until M4 acceptance.

## M1 design (approved)

### Scope and modules

M1 is limited to schemas, serialization, trial integrity, and artifact storage.
It excludes API adapters, numerical reference calculations, sandbox execution,
correction orchestration, reporting, CLI, file locking, compression,
migrations, jsonschema, generic reflective decoders, registries/databases, and
signatures/hash chains.

Modules under `src/model_benchmarks/`, in dependency order, are `errors.py` →
`jsonio.py` → `schema.py` → `trial.py` → `storage.py`. They use the Python
standard library only. `__init__.py`/`main()` and the smoke tests remain
unchanged.

### Approved decisions

- **D1 — Money:** exact `Decimal`, serialized as a plain decimal string with no
  exponent; values are non-negative and finite.
- **D2 — Schemas:** reject unknown JSON fields; schema changes require a new
  `schema_version`. Top-level records carry `record_type` and integer
  `schema_version` (supported version: 1).
- **D3 — Trial updates:** append-only numbered snapshots; each new snapshot
  must be a valid successor of the previous one.
- **D4 — Artifacts:** store per trial, named by SHA-256 without an extension;
  contents are inert bytes and are never executed or imported.
- **D5 — Infrastructure failures:** close the trial as `ABORTED` and rerun as a
  new trial. The failure remains in the historical record and must not consume
  candidate correction allowances.
- **D6 — Run groups:** trials may carry an optional `run_group_id` for grouping
  repeated trials.
- **D7 — Independent tests:** the tester independently authors
  `tests/test_m1_independent.py` from the specification; it is retained as a
  permanent regression test.
- **D8 — Hidden acceptance assets:** these may reside in the repository for B1
  under `benchmarks/<id>/r<rev>/hidden/` and are referenced in records only by
  hash. Reassess isolation before M9.
- **D9 — Size limits:** configurable 16 MiB per-artifact limit, plus
  configurable aggregate per-trial size and artifact-count limits.
- **D10 — Model settings:** values may be nested JSON, recursively validated
  for finite numbers, string keys, and credentials at every level.
- **Approved refinement — MB-M1D-001-R1 (not an M1c defect):** terminal
  trials (`PASSED`, `FAILED`, `ABORTED`) prohibit distinct new artifact publication
  with `TransitionError` before any filesystem write. `put_artifact` must validate
  the full stored history on every call, including reuse; invalid history raises
  `IntegrityError`. Existing artifacts may be reused only after content hash/size
  verification, without rewrite or inode/mtime changes, including at capacity.
  Read-only artifact access/inspection and identical snapshot/creation retries
  remain permitted; successors and recovery remain prohibited. Publish all
  supporting evidence before the terminal snapshot. Full-history work per
  artifact call is linear and bounded by storage limits; no locking or new
  storage mechanism is introduced.

The credential guard is defence in depth: match meaningful sensitive names
(for example `api_key`, `authorization`, `password`, `secret`, `credential`,
`cookie`, and bearer/access tokens) as names or words, not arbitrary
substrings such as `auth` within `author`; also reject recognizable credential
value patterns such as `sk-` keys and `Bearer ` values. Preventing credential
serialization remains the primary responsibility of the future API adapter.

### Additional design requirements

1. Trial ids are version-7 UUIDs (`uuid.uuid7`).
2. Distinguish four hash kinds: assignment (public) fingerprint; complete
   benchmark fingerprint (including acceptance reference); serialized record
   fingerprint (including `record_type` and `schema_version`); and raw artifact
   SHA-256 hashes. Use SHA-256 over canonical JSON or raw bytes respectively.
3. Use UTC timestamps for historical records, monotonic nanoseconds for elapsed
   durations, and explicit sequence ordering (snapshot sequence numbers,
   attempt indexes, and ordered status history) for logical history. Never rely
   solely on wall-clock ordering.
4. Identical snapshot writes are idempotent and must not rewrite existing
   files; conflicting writes raise an error.
5. Evidence references and hashes establish structural integrity only, not
   proof of actual execution. Trusted acceptance outcomes will be produced by
   the future verification controller (M5).
6. Immutable (frozen) records must protect nested configuration values from
   later mutation, for example with deep-frozen mappings and tuples.
7. Storage uses write-once semantics and safe paths: root confinement, validated
   path components only, symlink refusal, and atomic publication where
   appropriate (temporary file + `fsync` + create-new link, never overwrite).
   Preserve existing data. Initially support one trusted writer at a time on
   the local filesystem (APFS); network filesystems are unsupported.
8. Integrity inspection (`verify`) is read-only. Recovery is a separate explicit
   operation that preserves historical evidence, for example marking the last
   attempt `INCOMPLETE` and closing the trial `ABORTED` via a new snapshot.
9. Missing measurements use `null` plus a reason, never zero. Keep actual
   (reported/measured) and estimated costs separate, with explicit units
   (tokens, USD, ns).
10. Strict JSON rejects duplicate keys, NaN/Infinity, invalid UTF-8, and
    excessive nesting. Do not use pickle, eval, or object-constructing hooks.
11. Attempts consist of an initial attempt plus at most two corrections. The
    explicit status state machine is `CREATED` → `AWAITING_RESPONSE` →
    `RESPONSE_RECORDED` → `AWAITING_VERIFICATION` → `PASSED`/`FAILED`;
    `RESPONSE_RECORDED` → `FAILED` when no code is extracted; any non-terminal
    state may transition to `HARNESS_ERROR` or `INCOMPLETE`; terminal states
    have no exits. Derive first-attempt and eventual success from attempts,
    rather than storing them.
12. Verification results satisfy `passed + failed + unexecuted = total`. `PASS`
    requires an evidence reference and no failures or unexecuted tests. Without
    evidence, no pass/fail counts may be recorded.

### Implementation sequence and agents

| Task | Agent | Scope |
| --- | --- | --- |
| M1b-0 | junior-coder | Administrative documentation and gate adoption (this task). |
| M1b-0R | user | Reference configuration snapshots under `docs/reference/`; historical reference only, not active configuration. |
| M1b-1 | junior-coder | `errors.py`, `jsonio.py`, `schema.py`, `tests/test_jsonio.py`, and `tests/test_schema.py`; orchestrator reviews strict JSON loading. |
| M1b-2 | senior-coder | `trial.py` and `tests/test_trial.py`. |
| M1c | senior-coder | `storage.py` and `tests/test_storage.py`. |
| M1d | tester | Independent verification; author permanent `tests/test_m1_independent.py`; run the full gate. |

### Acceptance criteria

- **M1b-1:** malformed duplicate-key, NaN, Infinity, invalid-UTF-8,
  non-object-top-level, and deeply nested inputs raise `MalformedJSONError`;
  unknown/missing fields and bool-as-int are rejected with a field path;
  non-UTC/naive timestamps are rejected; Decimal strings `1e-7`, `-1`, `NaN`,
  and `0.1.2` are rejected while `0.00000015` round-trips exactly; an
  unavailable measurement with value zero or without a reason is rejected; an
  estimated value in an actual-cost slot is rejected; credential names/values
  are rejected while `max_tokens` and nested reasoning settings are accepted;
  nested settings are immutable; round trips are equal; unsupported
  `schema_version`/`record_type` raise `UnsupportedSchemaError`; fingerprints
  are key-order independent and distinct by kind; and no
  pickle/eval/exec/marshal appears in `src/`.
- **M1b-2:** test the full transition matrix; a fourth attempt raises
  `CorrectionLimitError`; corrections without feedback are rejected;
  infrastructure failure does not consume a correction; success derivations
  cover pass-first, fail-then-pass, three failures, and in-progress; successor
  checks reject dropped/edited attempts, rewritten history, changed
  benchmark/model, and changes to closed trials; recovery to
  `INCOMPLETE`/`ABORTED` is valid; full round trip succeeds; uuid7 ids are
  unique.
- **M1c:** lifecycle round trip succeeds; duplicate trial/sequence is refused
  with original bytes preserved; identical snapshots are idempotent without
  rewrite; conflicting writes raise; tampered artifacts are detected; unsafe
  ids and planted symlinks are refused with nothing written outside root;
  per-artifact, aggregate-size, and artifact-count limits are enforced;
  simulated interruptions (orphan temporary file, unreferenced blob, snapshot
  gap, truncated snapshot, and in-progress trial) are reported by read-only
  verify; recovery is separate and history-preserving; file mode is `0600`;
  and tests write nothing to repository `results/`.
- **M1d:** tester PASS with independent tests and the full gate;
  `dependencies = []` and `uv.lock` remain unchanged; smoke tests remain
  unchanged.
- **Every task:** the full locked five-command gate passes.

### Deferred questions

- Runtime-model verification evidence and raw-response header/credential
  stripping: resolved by M2 design below; initial provenance stays UNAVAILABLE,
  with provider reports retained separately and no M1 bootstrap/schema change.
- Hidden-asset manifest format: M3.
- Timeout classification and corrections after policy violations: M5/M6.
- Whether OpenRouter usage cost is billed cost: M6; record it as `REPORTED`
  until confirmed.
- Benchmark freeze record: M8.

## M2 design (approved)

### Scope, authority and non-goals

M2 adds a provider-neutral adapter contract, deterministic simulations, inert
exchange evidence, credential handling and a standard-library HTTPS transport,
initially for non-streaming OpenRouter requests. This section is an approved
design, not evidence of implementation. M2b-0 changes documentation only.
No candidate code runs; no live request, credential access, installation,
dependency change, controller, sandbox, scoring or other adapter is authorized.

Decision precedence is: user-revised M2a D1–D10 and A1–A3; then M2c-0
N1–N19; then external-review A4–A8 and subsequent N clarifications. The latest
layer governs conflicts. IDs below are M2-local, not the M1 decision IDs.
Provider facts are **per planner M2c-0 research, retrieved 2026-12-15**, not
re-verified here. See [OpenRouter provider reference v1](providers/openrouter.md)
for provenance, documented facts versus local policy, full field contracts,
fixture cases and LIVE uncertainties. A3 is satisfied by that research; LIVE
items remain open. The orchestrator spot-checked U3, U14 and U15 on 2026-12-15.

### Decision register

Each row is binding subject to the precedence above; details follow below and
in the provider reference.

| ID | Approved decision |
| --- | --- |
| D1 | Exactly the frozen assignment text in one user message; no system prompt, agent instructions, repository context, tools, hidden tests or expected answers. Amended by M6 D2: correction requests are a continued conversation (see M6 section); the initial request is unchanged. |
| D2 | One versioned exchange artifact per request, linked by `Attempt.raw_response` or `failure.evidence_sha256`; distinguish request, received bytes and normalization. Fidelity is EXACT/REDACTED/TRUNCATED/WITHHELD/ABSENT; Base64 is allowed; hashes cover retained bytes, never a claimed unchanged original after transformation. Prefer withholding credential-bearing bodies (N16 requires it). |
| D3 | No M1 schema change. Keep requested configuration, reported model, reported inference provider and generation id separate; provider reports are not independently verified identity; `runtime_model` stays UNAVAILABLE without sufficient independent verification. |
| D4 | Non-streaming; at most one HTTP request per invocation; no automatic client retries. Provider-side routing/failover is distinct from client retry. |
| D5 | Compare exact id / documented equivalent alias or version / different or unfamiliar / missing (A6 names these exact/recognized_alias/mismatch/unavailable). Preserve mismatches and flag unresolved comparability; not automatically a transport failure. Eligibility is M5–M8. |
| D6 | Treat `usage.cost` as reported USD subject to confirming semantics; parse original JSON numeric text directly to Decimal. Reported, estimated, unavailable and independently reconciled are distinct; reconciliation is M6. |
| D7 | Record completed, empty, output-limited, filtered, refusal and infrastructure outcomes separately. Correction consumption is M5/M6; model-specific output limits are allowed but frozen before each experiment. Correction consumption resolved by M6 D4. |
| D8 | Request 1 MiB, successful body 4 MiB, error body 64 KiB; connect 10 s, inactivity 300 s, overall target 600 s; output ≤32768; M1 limits unchanged. Cap blocking timeouts by remaining time; account for DNS/TLS/headers/slow-drip; no unenforceable hard-bound claim. A5/N14 refine this. |
| D9 | Support provider selection/fallback/data-collection/ZDR controls, never alternative-model fallback; preserve reported provider. Formal routing/privacy policy freezes by M8. |
| D10 | No live validation now. Separately authorized M2e: ≤3 sequential requests, stop after first fully successful exchange; limited credit is a safeguard, not a guaranteed ceiling. |
| A1 | Ephemeral credentials outside ModelConfiguration: redacted repr, no ordinary serialization, safe no-follow fd access with ownership/permissions/size checks and sanitized exceptions. Validate destination/request first; no undocumented key-format dependency. Scan bytes, decoded values, headers, normalization and diagnostics for the known secret; M1 patterns are defence in depth. |
| A2 | Explicit request allowlist; reject unknown/prohibited parameters before network use. Never blindly forward `ModelConfiguration.parameters`; tools/plugins/search/model fallback and other unauthorized capabilities are prohibited. |
| A3 | Resolve the provider contract before documentation/implementation: satisfied by M2c-0 research; outstanding LIVE checks are not claimed satisfied. |
| A4 | Inject clocks, ids and transport dependencies where appropriate. Simulations require no live provider, real credentials, unpredictable timing or external network; label simulated timing separately from real request measurements. |
| A5 | Enforce actual serialized UTF-8 sizes including escaping/envelope/Base64: request 1 MiB, success body 4 MiB, error body 64 KiB, answer copy 1 MiB, full record ≤M1 16 MiB. Explicit fidelity/hashes; no extra full reasoning copy; truncated answer never becomes complete candidate material. Supersedes raw-size-only interpretations of D8/N8. |
| A6 | Separate requested settings/identity, provider-reported settings/model/provider and independently verified evidence. Preserve safe generation id; exact/recognized_alias/mismatch/unavailable comparisons never silently discard/relabel mismatches. Clarifies D3/D5. |
| A7 | DNS may outlive the deadline; bound outstanding/abandoned workers across requests and fail explicitly on exhaustion, never unbounded creation. Python cannot forcibly kill blocked DNS threads. Numeric bound: to be proposed in M2b-2 and approved by the orchestrator/user. |
| A8 | Preserve immutable validated M1 records, strict JSON, fingerprints, append-only history, write-once storage, safe diagnostics, terminal restrictions, unavailable measurements and limits. Only anticipated M1 extension: N7 opt-in Decimal parser in M2b-1a, not M2b-0; existing defaults/schema/regressions unchanged. |
| N1 | D1/D4 plus `max_completion_tokens` as sole wire output field; reject `max_tokens`, `max_output_tokens`, top-level `reasoning_effort`, `include_reasoning` and `reasoning.enabled`. |
| N2 | Explicit frozen `output_token_limit`: exact integer, not bool, 16–32768 inclusive; translate to `max_completion_tokens`. |
| N3 | Default `provider.require_parameters=true`, `data_collection="deny"`, `zdr=true`, never silently relaxed. Account/request settings combine; ZDR/private-endpoint caveats and unspecified workspace overrides remain. Logging/data-collection pages were fetched, not read: confirmation required before M2e. |
| N4 | Frozen approved-model allowlist plus `^[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*$`; no `:` or `~`; maintained router denylist and initial variant exclusions in provider reference. |
| N5 | Send `X-OpenRouter-Metadata: enabled`; retain approved credential-safe metadata only. |
| N6 | Conservative safe transport credential validation, not provider key-format enforcement: M2c-0 proposal 20–4096 printable ASCII token68 bytes, no whitespace/CR/LF, strip one trailing file newline. Non-`sk-or-v1-` prefix at most a finding; never serialize credentials/Authorization values. |
| N7 | Separate M2b-1a: keyword-only opt-in Decimal loading (e.g. `parse_float_decimal=False`), default unchanged, no float intermediate. Reject numeric tokens >160 chars/non-finite values, then `ensure_decimal_bounds`; duplicate/depth/UTF-8/size guards remain. |
| N8 | Versioned request/response exchange record; Authorization excluded; Base64 body evidence where safe; explicit transformation/fidelity; no duplicate reasoning. A5 governs actual serialized limits. |
| N9 | Bad/missing optional accounting → UNAVAILABLE plus finding, not lost usable answer. Preserve valid counts even above requested limit (302 versus 300 documented); integers not bool, 0–10^9; invalid cached/input or reasoning/output subset unavailable, total mismatch finding only. |
| N10 | `TokenUsage.output=completion_tokens` including reasoning; reasoning is output subset, cached is input subset; no double counting. |
| N11 | Reported USD cost is REPORTED, not reconciled billed cost. BYOK unsupported: `is_byok:true` → actual UNAVAILABLE + COST_EXCLUDES_UPSTREAM; incomplete cost unavailable, reported zero remains REPORTED 0. Estimated stays unavailable without frozen pricing reference. |
| N12 | Genuinely indeterminate outcomes explicitly INDETERMINATE, not forced success/candidate failure. |
| N13 | Distinguish answers/tools/refusals/filtering/protocol/infrastructure. HTTP 403 alone is not refusal; only known structured `error.metadata.error_type` values (e.g. refusal/content_policy_violation), never message text. |
| N14 | As amended: connect 10 s, inactivity 300 s, overall 600 s TARGET, watchdog grace 2 s; remaining-time caps/watchdog where practical, A7 DNS bounds, real-socket loopback tests in M2b-2. Supersedes M2c-0 “600 s + 2 s guarantee”: not a hard return bound. |
| N15 | Autouse external-network guard for ordinary/simulated tests; only explicitly authorized isolated loopback HTTPS with synthetic certificates/keys. Proposed transport host/port/CA injection, no OpenRouter endpoint override; certificate production remains OPEN before M2b-2 (stdlib cannot generate certificates). |
| N16 | Known credential in response: withhold entire body, fidelity WITHHELD, SECRET_EXPOSURE, answer null; scan raw/decoded escaped values, permitted headers, records/diagnostics. Never leak through exception/cause/context. Supersedes D2's preference with a requirement. |
| N17 | Either reasoning effort (max/xhigh/high/medium/low/minimal/none) or max_tokens integer ≥1 and <output limit, never both; exclude=false, settings frozen. Text not guaranteed; unsupported effort may map silently, mandatory-reasoning models may return 400 on none. Mutual-exclusion rejection is local policy, not claimed server behavior. |
| N18 | Header allowlist in provider reference; value ≤256 bytes, ≤32 entries, secret-scanned; never retain Location. |
| N19 | Omit optional HTTP-Referer, X-OpenRouter-Title and X-OpenRouter-Categories attribution headers. |

A7's numeric bound is resolved by T1 below; N15's production-trust and
synthetic-certificate decisions are resolved by T2/T3 below.

### Modules and dependency direction

M1 remains `errors → jsonio → schema → trial → storage`. New modules under
`src/model_benchmarks/` use stdlib only:

| Module | Responsibility and dependencies |
| --- | --- |
| `adapter.py` | Provider-neutral `ModelAdapter` Protocol, request/result dataclasses and enums; errors, jsonio, schema. |
| `exchange.py` | Versioned exchange builder/validator, using the common contract and M1 serialization/schema, never trial/storage. |
| `simulation.py` | `SimulatedAdapter` and `ScriptedTransport`; common adapter/transport contracts. |
| `credentials.py` | Ephemeral safe credential access; errors only. |
| `transport.py` | Restricted HTTPS; errors and jsonio only. |
| `openrouter.py` | adapter, exchange, transport, credentials, jsonio, schema. |

No adapter module imports trial or storage; M5 owns publication. No registries
or reflection. Future oMLX, LM Studio, Ollama, other cloud and M9 OpenCode
adapters implement the same Protocol with explicit capabilities; local servers
need loopback-only allowlists. None is implemented in M2.

### Adapter contract and runtime identity

Names are indicative, finalized in M2b-1b. `ModelRequest` holds prompt bytes
and SHA-256, assignment/benchmark fingerprints, `ModelConfiguration` and its
fingerprint, with initial `runtime_model` UNAVAILABLE. `ModelAdapter` exposes
`adapter_id`, `validate_configuration()` (raises before network use) and
`invoke(request) -> AdapterResult`. Inject transport, monotonic and wall clocks,
identifier generator and credential provider.

`AdapterResult` contains either normalized response or failure, identity
observation, `TokenUsage`, `CostRecord`, elapsed `Measurement`, UTC `started_at`
and `finished_at`, exchange-record bytes, and a helper for
`Attempt.runtime_model`. Real elapsed time is MEASURED monotonic nanoseconds;
simulation timing is explicitly simulated, not evidence of API performance.
The helper returns UNAVAILABLE with a reason referencing the exchange record.

Provider-reported identity is not independently verified runtime identity.
Keep requested settings/model, reported settings/model/provider/generation id,
and independent verification distinct. `EvidenceStatus` remains VERIFIED or
UNAVAILABLE; no REPORTED status is added. Preserve mismatches for comparison
review rather than relabeling/discarding answers. A frozen alias-equivalence
map is empty by default; no runtime lookup. This resolves the M1 initial
snapshot question without a bootstrap API: initial provenance is unavailable;
safe provider reports live in exchange evidence, not verified `ObservedText`.

### Exchange record, fidelity and publication

One compact canonical M1-jsonio JSON artifact per request, schema
`model_benchmarks.exchange/1`, with these groups:

| Group | Contents |
| --- | --- |
| envelope | Injected `exchange_id`, adapter id. |
| requested | model, output_token_limit, parameters, routing; not reported facts. |
| request | body_b64, SHA-256 of decoded body, non-secret headers/names (no Authorization value), fingerprint. |
| response | status or null, N18 headers, fidelity, body_b64 or null, retained_len, hash of retained bytes, received_len ≥ retained_len. |
| normalized | classification, answer or null, answer_sha256/answer_len/answer_complete, reasoning_present/reasoning_len, finish_reason/native_finish_reason. |
| identity | reported_model, reported_provider, generation_id, exact/recognized_alias/mismatch/unavailable match, comparability_unresolved. |
| usage/cost | M1 TokenUsage JSON; M1 CostRecord JSON plus cost_basis. |
| timing | elapsed_ns (real MEASURED or explicitly simulated), phase timestamps. |
| failure | null or category/http_status/error_type/limit_source/safe-pattern provider_code/retry_after/charge_status. |
| findings | Closed enum codes, at most 64. |

Outgoing request evidence, received evidence and normalized data are distinct.
EXACT, REDACTED, TRUNCATED, WITHHELD and ABSENT describe retained fidelity,
not an unmodified original after transformation; hashes identify retained bytes.
Provider error text, `flagged_input` and similar text live only inside body_b64.
Reasoning fields record presence/length, never extra complete reasoning copies.
Known credential exposure requires whole-body withholding and null answer.

Answer copy ≤1 MiB UTF-8; otherwise null + ANSWER_TOO_LARGE. A truncated answer
is never marked complete or silently used as the full candidate answer. Complete
candidate material may only be extracted from safely retained complete response
evidence. Check actual serialized UTF-8 sizes, escaping, Base64 and envelope.
Worst-case budget: response Base64 5,592,408 + request Base64 1,398,104 +
answer JSON escaping 6,291,456 + other fields ≤131,072 + slack ≤8,192 =
≤13,421,232 <16,777,216 bytes; actual serialization must still pass the limit.

The adapter returns bytes, not storage mutations. M5 publishes with
`put_artifact` before any terminal snapshot: prompt artifact → `start_attempt`;
exchange artifact → `record_response.raw_response` or harness-error failure
evidence. Artifact kinds must use accepted M1 `ArtifactKind` values, not a new
M1 schema member. The binding M1 rule from `docs/storage/README.md` is:

> Once the validated latest snapshot is terminal (`PASSED`, `FAILED` or `ABORTED`),
> `put_artifact` refuses distinct new content with `TransitionError` **before any
> write**, leaving files and directory mtimes unchanged. Verified reuse of an
> existing blob remains available, including at capacity, without rewriting it or
> changing its inode/mtime. Reuse still checks its content hash and size; tampering
> raises `IntegrityError` without repair. `read_artifact`, read-only `verify_trial`
> and identical snapshot/creation retries remain available. New successors and
> recovery remain prohibited. Store **all evidence before publishing the terminal
> snapshot**: append checks every reference in the proposed trial, including
> evidence retained from prior attempts.

Full validated history is required on every `put_artifact`, including reuse.
Partial pre-RESPONSE_RECORDED bytes belong in failure evidence, not raw_response.

### M2b-1b implemented common interfaces

**Implemented (M2b-1b).** The ordering gap between the common contract and the
later HTTPS transport is resolved: `adapter.py` defines the shared transport
surface `TransportLimits`, `TransportRequest`, `TransportOutcome`,
`TransportFailure`, `TransportTiming`, `TransportPhase`, `RequestSendState`,
`AuthorizationSource`, and the `ModelTransport` Protocol. `transport.py`
(M2b-2) will implement `ModelTransport`; `simulation.py` already uses it.
No provider-specific behavior lives in these types.

Implemented module names and dependency direction are:

```text
errors -> jsonio -> schema -> adapter -> exchange -> simulation
```

None of these modules imports `trial` or `storage`; M5 owns publication.
`adapter.py` contains the closed enums, `ModelRequest`, identity comparison,
and the shared transport contract. `exchange.py` contains `AdapterResult`,
the `ModelAdapter` Protocol, the `ExchangeRecord` builder/validator and
`load_exchange`/`dump_exchange`. This finalizes the indicative module table
above without a runtime or typing back-reference. Every result loads its bytes
through the single complete strict canonical exchange validator and compares
all duplicated response, failure, identity, accounting and timing evidence in
canonical JSON form (including Decimal spelling). `AdapterResult.from_exchange`
derives those fields, while the public constructor still validates them.
`simulation.py` contains `SteppingMonotonicClock`, `FixedStepWallClock`,
`SequentialIds`, `ScriptedTransport`, and `SimulatedAdapter`.

Simulation timing is always `TimingSource.SIMULATED`; its elapsed
`Measurement` is UNAVAILABLE with reason
`"simulated run; not a live measurement"`, and the exchange carries the
`SIMULATED_TIMING` finding. Simulated elapsed nanoseconds are fixture data,
never API performance evidence. Injected clocks and ids make repeated runs
byte-identical.

Transport send provenance is `NOT_SENT` (positive evidence that zero request
bytes were written), `UNCERTAIN` (partial write or unknown delivery; the default)
or `SENT` (all bytes written). A response status or successful outcome requires
SENT. Transport failure charge status is NOT_SENT iff send state is NOT_SENT;
NOT_SENT forbids a status or received bytes. Transport failures cannot report
provider charges. Adapter/exchange failures likewise cannot claim NOT_SENT
alongside an HTTP status or received evidence. No send-state field is added to
the exchange schema; it enforces the corresponding available evidence only.

Raw received headers retain ISO-8859-1 strings, matching `http.client` decoding.
At most 100 fields are representable. Each pair is budgeted as the ISO-8859-1
bytes of `name + ": " + value + "\r\n"`, at most 65,536 bytes (four framing
bytes included); unencodable strings are rejected. This is the normalized-pair
line budget, not a reconstruction of original whitespace. The future transport
must also enforce the actual wire-line limit (including continuation lines).
The separate N18 retained-header limits and provider filtering stay unchanged.

Raw body/header fields and normalized answers are excluded from representations,
including exchange request/response/record and result bytes, so repr/str/format
do not dump secrets or multi-MiB content. Raw fixture and transport attributes
remain accessible; no answer/body pattern rejection is introduced. Evidence
containers use explicit value equality, preserving comparisons while preventing
pytest's generated-dataclass equality explanation from exposing raw fields.

Timing phases are an ordered unique subset of DNS, CONNECT, TLS, REQUEST_SENT,
HEADERS_RECEIVED, BODY_COMPLETE, with non-decreasing offsets ≤ elapsed_ns.
Scripts validate this at construction: an explicit total governs, otherwise
the maximum phase offset governs, otherwise the injected monotonic delta does.
Wall-clock duration is deliberately not required to equal monotonic elapsed.
**M2b-2 open issue:** resolve wall-clock adjustments (authoritative clock,
tolerance, or a finding); a new finding would require vocabulary authorization.
The existing rejection of backwards wall timestamps is unchanged. The findings
vocabulary remains exactly 13 members.

The authoritative-clock decision is now resolved by T4 below; this historical
M2b-1b description does not itself change the common-interface validators.

Exchange validation semantics implemented in M2b-1b:

| Fidelity | Retained evidence rule |
| --- | --- |
| EXACT | Body present; retained length equals received length; hash covers the retained bytes; no transformation. |
| TRUNCATED | Body present; retained length may be less than received length; hash covers retained bytes; no transformation. |
| REDACTED | Body present; hash covers the transformed retained bytes; a transformation token is required. The hash does not identify the original. |
| WITHHELD | No body or retained hash; `RESPONSE_BODY_WITHHELD` required; normalized answer fields must be null. |
| ABSENT | No body, retained hash, retained bytes, or received bytes. |

Answer copies are at most 1 MiB of UTF-8. An oversized answer becomes null
with `ANSWER_TOO_LARGE`; a truncated or otherwise non-EXACT answer is never
marked complete. `answer_complete` additionally requires no failure. The
16 MiB limit is checked against actual canonical serialized bytes, including
Base64 expansion and JSON escaping; `max_record_bytes` may only lower it for
tests. `load_exchange` rejects non-canonical encodings by requiring exact
re-serialization equality. The findings vocabulary has 13 members, so 65
distinct codes are currently unrepresentable; the ≤64 cap is tested through
the private findings validator with a lowered limit rather than by padding
the enum.

M2b-1b performs pattern-based defence in depth only: free-text fields use
`has_credential_value_pattern`, and parameters/routing use
`check_no_credentials`. This is not complete credential detection.
Known-secret scanning of raw/decoded/escaped bodies, headers, normalized
fields and diagnostics, plus the N16 whole-body withholding decision, remains
M2b-2/M2c work performed before record construction. The exchange validator
does not scan `body_b64` or the normalized answer, because model answers
may legitimately contain key-like text.

Publication uses existing M1 artifact kinds only: `ArtifactKind.RAW_RESPONSE`
when a response was recorded, and `ArtifactKind.OTHER` for failure evidence
referenced by `Finding.evidence_sha256`. The media type is
`application/json`; the M5 controller publishes bytes, not the adapter.

**Deferred:** `credentials.py`, `transport.py`, the network guard and loopback
tests (M2b-2); provider parsing/classification/N16 scanning (M2c);
reconciliation and controller policy (M5/M6); independent acceptance (M2d).

### M2b-2 subdivision, transport decisions T1–T4 and M2b-2a credentials

The user approved sequential scopes: **M2b-2a** credentials only (implemented
here); **M2b-2b** restricted HTTPS transport (PENDING); **M2b-2c** external-network
guard, separate synthetic certificate fixtures and loopback HTTPS verification
(PENDING). The older combined-scope/deferred descriptions above are historical.
No transport, DNS, TLS, certificate production or network guard is implemented
by M2b-2a.

- **T1:** two outstanding DNS workers per process, including abandoned workers;
  resolves A7's numeric-bound item. Enforcement belongs to M2b-2b.
- **T2:** standard production trust, with separate synthetic loopback certificate
  fixtures; no synthetic production trust. Fixture production is M2b-2c, not 2a.
- **T3:** real-loopback HTTPS verification is mandatory in M2b-2c, including the
  required SSL shutdown/deadline evidence; simulations are not a substitute.
- **T4:** deadlines and durations use the monotonic clock; observed UTC
  timestamps are preserved. This resolves the M2b-1b wall-clock open item and
  does not authorize clamping observations or adding a finding. Existing common
  interfaces (including rejection of backwards wall timestamps) are unchanged
  in 2a; transport integration is deferred to 2b.

`credentials.py` implements structural `AuthorizationSource` compatibility via
`BearerCredential.authorization_header() -> tuple[str, bytes]`. This sole
material-yielding public accessor returns the wire-only Authorization pair;
callers must never retain or log its value. Ordinary construction is refused;
the loader and explicitly synthetic/test `from_token_bytes(token: bytes)`
factory perform identical token validation (the factory takes a token, not
newline-terminated file bytes). The plain slotted object is immutable, uses
identity equality/hash, and has fixed redacted repr/str/format for every format
specification. Pickle/reduce/getstate/copy/deepcopy are refused; it is not a
dataclass, mapping, iterable, JSON record or object with a `__dict__`.

`load_bearer_credential(path: str | os.PathLike[str])` requires an explicit
absolute path: relative paths depend on cwd. There is no environment/home
discovery, default path, expansion, import-time access or symlink resolution.
Empty, dot, dot-dot and NUL components are refused. Directory-relative traversal
starts at `/`, opens each ancestor with read-only DIRECTORY/NOFOLLOW/CLOEXEC,
and closes the previous parent. **No symlink anywhere** is accepted: on macOS
`/var`, `/tmp` and `/etc` are symlinks, so pass `/private/var`, `/private/tmp`
and `/private/etc` paths instead. Ancestors are trusted; their ownership/modes
are not restricted. Fd-relative opening and inode checks mitigate writable-
ancestor replacement races, not concurrent hostile writes to the same inode.

Pre-open no-follow stat refuses non-regular final objects; the final open uses
RDONLY/NOFOLLOW/CLOEXEC/NONBLOCK (a raced-in FIFO cannot block). Fstat rechecks
regular type and `(st_dev, st_ino)`, effective-user ownership, and mode exactly
0400 or 0600 (special bits also refused). Stat size must be ≤4098; actual reads
are independently capped at 4099 bytes and reject >4098, including growth or
misreported size. Short reads are supported; actual bytes govern validation.
All fds close in finally blocks. Unsupported safe-open capabilities fail closed.
No writes, repairs or deliberate timestamp changes occur; atime may update.

Remove exactly one terminal CRLF, otherwise one LF, never whitespace stripping
or repeated removal. The remaining token must be 20–4096 ASCII token68 bytes,
with optional `=` padding only at the end. Bare CR, embedded whitespace/control
characters and non-ASCII are refused. This is N6 harness policy, not a provider
key-format guarantee; no prefix is required or reported here.

`CredentialUnavailableError` and `CredentialFormatError` extend the existing
`CredentialError`. Diagnostics contain fixed messages and fixed field labels,
never actual paths or content. OSErrors map by errno to fixed not-found,
symlink/non-directory, inaccessible or generic-open classifications. Sanitized
errors are raised outside exception handlers, with neither cause nor context
retaining the OS exception. This does not promise traceback-local redaction or
secrecy from deliberate debugger/slot/gc/ctypes introspection. Python immutable
bytes may be copied/interned; **memory erasure is not guaranteed**.

`contains_secret(data: bytes | bytearray | memoryview | str) -> bool` performs
an exact case-sensitive substring search without mutating input. ASCII text is
decoded on demand, avoiding a permanently retained second secret string. The
matcher does not detect JSON Unicode escapes, Base64, URL encoding, or splitting
across chunks. Applying scans at transport/normalization boundaries and N16
whole-body withholding remains M2b-2b/M2c work; this primitive alone is not
complete credential detection.

### M2b-2b restricted HTTPS transport (MB-M2B-002B)

Implemented for deterministic verification only; **not real-network safety
acceptance**. M2b-2c, M2c and later tasks remain PENDING. This subsection
supersedes the historical M2b-1b normalized-header budget and backward-wall-time
rejection above, without changing D1–D10/A1–A8/N1–N19/T1–T4.

**User-approved interface resolutions for MB-M2B-002B:**

- Add `TransportFailureCategory.SECRET_EXPOSURE`, reusing the existing
  `FailureCategory` value, not creating new classification vocabulary. An
  exposure outcome has empty body, `body_complete=False`, actual body bytes
  read in `received_len`, truthful send/charge provenance, and **no headers**.
  Dropping all headers is deliberately conservative: it avoids accidentally
  retaining another unsafe value after containment stops parsing. The outcome
  validator enforces these restrictions; no persistent schema changes.
- Add `TransportOutcome.findings=()`, restricted to the canonical empty tuple
  or singleton `CA_ENVIRONMENT_OVERRIDE`; reject other codes, duplicates,
  strings and non-tuples. It participates in equality and safe metadata repr.
  `TransportOutcome` has no JSON serializer. Existing failure serialization
  handles the reused category. `ExchangeFinding` remains exactly 13 members.

Public API: `RestrictedHTTPSTransport()` implements
`send(request: TransportRequest, *, authorization: AuthorizationSource | None)
-> TransportOutcome`. The production constructor accepts no endpoint or trust
options. Fixed HTTPS host `openrouter.ai`, port 443 and path
`/api/v1/chat/completions`; one POST, one socket/connect attempt to the first
resolved address, one request written by an explicit owned-SSL-socket `send`
loop, no address fallback, retry, redirect, proxy discovery, decompression or
other calls. No HTTPConnection/sendall path remains and no second hostname
lookup occurs: only the bounded DNS worker resolves, then TCP uses its numeric
address and TLS uses the fixed hostname for SNI. Proxy variables are ignored.

Implemented dependency direction is **adapter -> transport**, with transport
also importing fixed `RecordError` from errors and stdlib only. It does not
import credentials, exchange, trial or storage. Provider JSON validation,
non-streaming JSON configuration, provider classification, normalization,
accounting and publication remain above transport in M2c/later milestones.

Before reading authorization or doing networking, revalidate the credential-free
HTTP request, destination, structural headers and serialized-body size. Only
the fixed approved header names/values are accepted; matching caller values
are emitted just once. Unknown, conflicting, duplicate and injection-bearing
headers are refused. Such programming/contract errors raise fixed `RecordError`
outside the validation exception handler, without underlying cause/context.
An absent, invalid or failing authorization source yields PROTOCOL_ERROR with
NOT_SENT; the credential loader's CREDENTIAL_UNAVAILABLE mapping belongs to M2c.

Authorization is retrieved only at the validated send boundary, before DNS so
outgoing containment can prevent even a connection. The structural Protocol is
unchanged: derive a transient exact `contains_secret` matcher from the validated
Bearer wire value instead of requiring a concrete credential or adding a
Protocol method. Never log/return that value; discard wire/matcher references
on completion without claiming memory erasure. Write memoryviews (including
chunk slices) are explicitly released before dropping the wire reference in
finally, including on exceptions. Scan each non-Authorization
wire header and the full outgoing body. A hit is SECRET_EXPOSURE/NOT_SENT:
known unsafe material was contained before application bytes were written.

**DNS and ownership:** a module-level lock/counter bounds active and abandoned
lookup workers across all instances to two. Each lookup has its own result
holder and Event; the waiting caller copies only after completion. A caller
timeout never releases capacity; only worker-finally after the resolver returns
or raises does. Failure to start a thread returns its unused reservation.
Exhaustion is immediate DNS_WORKERS_EXHAUSTED/NOT_SENT, without queuing or
connecting. Workers are daemon threads. Python cannot forcibly terminate
blocked `getaddrinfo`; late completion cannot start networking or change an
already returned outcome. `_dns_workers_for_testing()` inspects, never resets,
the process count.

Each invocation owns a separate lock-protected socket holder and cancelled/
expired flags. Ownership transfers from raw to SSL socket before the explicit
handshake; close the detached raw wrapper too. Two daemon timers target the
overall deadline (shutdown SHUT_RDWR) and deadline plus grace (close). Finally
makes both callbacks inert, cancels timers, closes the owned socket and any
opened socket file. A late callback cannot touch another invocation's socket.
Cross-thread shutdown/close effectiveness is **not established by doubles**.

All budgets/durations use injected monotonic nanoseconds: DNS wait <=10 s;
resolved-IP TCP connect <=10 s; TLS handshake timeout equals the remaining
overall deadline, without a separate 10 s TLS limit (C2 correction, approved
D8/N14/A7 policy). Aggregate write budget <=60 s; read inactivity <=300 s; all capped by
remaining overall target (600 s). Grace <=2 s. The
watchdog is best effort, not a hard 600/602-second return guarantee. Header
slow-drip protection relies on that target. Overall expiration maps failures
to DEADLINE_EXCEEDED, including shutdown-induced EOF, but never replaces the
stronger SECRET_EXPOSURE containment classification. NOT_SENT requires positive
zero-write evidence; mark UNCERTAIN immediately before the first socket send
attempt, SENT once all wire bytes have been accepted, even if the final send
returns after its write budget; read failures preserve SENT. The write phase
computes a monotonic end time
min(now + configured write_timeout_s, overall deadline). Before each send set
the remaining phase/overall budget as the socket timeout; check again after
a return only if bytes remain. A final successful send completes the write
phase: mark SENT/REQUEST_SENT and proceed to the response, governed by the
overall deadline/watchdog. If that deadline has passed, return DEADLINE_EXCEEDED
with SENT and UNKNOWN charge, not UNCERTAIN. Bounded 64 KiB memoryview slices limit
individual SSL writes and ensure regular progress/budget checks without copying
the wire. Count short returns; zero is PROTOCOL_ERROR with UNCERTAIN delivery.
Write-budget expiry while bytes remain is INACTIVITY_TIMEOUT/UNCERTAIN;
overall expiry is DEADLINE_EXCEEDED with truthful send provenance.
Timeout-mode SSLSocket handles readiness internally; unexpected SSLWantReadError
or SSLWantWriteError is a failure, not a retry loop. A send exception preserves
UNCERTAIN; subsequent response/deadline failures preserve SENT after a completed
transmission. Charges are NOT_SENT or UNKNOWN,
never evidence of actual billing.

**T4 integration:** `TransportTiming` validates aware UTC observations but no
longer rejects `finished_at < started_at`; both simulation call sites likewise
preserve their clocks' observations. Phase offsets remain unique, ordered,
nonnegative and within monotonic elapsed. Exchange/result validation already
delegates timestamp semantics to TransportTiming; no exchange.py change was
needed. Regression tests cover record/result serialization with forward and
backward wall adjustments and unchanged monotonic elapsed.

**Wire/framing rules:** read status/header/chunk-size/trailer lines with
`readline(65537)` and enforce actual returned wire length <=65,536, including
the terminating LF or CRLF. Header/status LF-only lines are accepted as by
http.client; no fabricated colon-space-CRLF reconstruction. Obs-fold is rejected.
Header count follows `http.client._read_headers` / `_MAXHEADERS=100`: the blank
terminator counts, so 99 fields plus terminator are accepted, 100 fields are
not. Trailers have their own same bound. The common TransportOutcome pair
validator now uses only a necessary lower bound on possible wire size:
Latin-1 name bytes + value bytes + ':' + LF <=65,536. It does **not** certify
original line length; transport does that before trimming whitespace. This
admits every valid no-space, optional-space/tab, LF/CRLF boundary line.

Require application/json and absent/identity Content-Encoding; coding tokens
are case-insensitive. Content-Length must be a single nonnegative decimal;
reject duplicates and Content-Length together with Transfer-Encoding. Refuse
declared oversize without body reads. Chunked parsing bounds size/extension and
trailer lines, handles token/quoted extensions and BWS, rejects framing headers
in trailers, and counts decoded payload through cap+1. EOF in chunk framing or
payload is INCOMPLETE_BODY; malformed framing is PROTOCOL_ERROR. No-length
responses are read-to-close through cap+1. Success cap 4 MiB, other-status cap
64 KiB. Retain at most cap bytes and count actual payload bytes read, not
declared lengths or transfer framing; buffered read-ahead is not a claim about
separately measured kernel/network traffic. Interrupted bodies are incomplete.
TLS wrapping explicitly sets `suppress_ragged_eofs=False`: missing close_notify
raises SSLEOFError instead of masquerading as clean EOF. During body, chunk
framing or trailer reads this is INCOMPLETE_BODY, preserving actual payload
counts and SENT state. ConnectionError (reset, abort or broken pipe) during
Content-Length/chunked/close-delimited payload, chunk-size/CRLF framing or trailer
reads is likewise INCOMPLETE_BODY, never a clean read-to-close EOF. Retain the
already scanned payload through the cap, actual received_len, SENT and UNKNOWN
charge. A generic non-connection OSError remains PROTOCOL_ERROR: it does not
positively identify peer interruption and may reflect local I/O failure.
During status/headers interruption remains PROTOCOL_ERROR because
body framing is not yet validated. A clean TLS EOF (b"" after close_notify or
SSLZeroReturnError) terminates a read-to-close body normally. Deadline/watchdog
override and SECRET_EXPOSURE precedence are unchanged (C1/R2 corrections).
Precedence is SECRET_EXPOSURE, then overall expiry, then TimeoutError mapped to
INACTIVITY_TIMEOUT, then body interruption. Detection stops immediately on a
secret, so a subsequent reset is not read or allowed to replace containment.

Scan status, every header (including unretained ones), framing and payload.
Raw overlap catches adjacent-read splits; a separate payload-tail check catches
secrets split across HTTP chunks despite intervening framing. N16 withholds the
whole body and all headers on a hit. Otherwise return only the N18 header
allowlist, <=32 entries, value <=256 UTF-8 bytes, no control-bearing values and
never Location. Model output is not rejected merely for resembling a key.
Underlying network/credential exception messages and chains never escape.

**M2c hand-off (implemented by MB-M2C-003; READY FOR VERIFICATION):**
map the existing SECRET_EXPOSURE value to AdapterFailure,
WITHHELD response (body None), RESPONSE_BODY_WITHHELD finding and no normalized
answer; pass the observed received length. Merge the safe CA observation from
outcome.findings into exchange findings. M2c-2/3 implement strict provider JSON parsing,
scan Unicode-escaped/decoded and normalized fields, headers and final records,
and contain any unsafe outgoing request evidence before constructing records.
Transport raw scanning is not a substitute for those checks.

**Trust/seams:** production constructs `ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)`
(hostname checking and CERT_REQUIRED by default), explicitly sets minimum TLS
1.2, ORs VERIFY_X509_PARTIAL_CHAIN and VERIFY_X509_STRICT into verify_flags,
and calls `load_default_certs(ssl.Purpose.SERVER_AUTH)`. SNI is always
openrouter.ai. This reproduces Python 3.14.7 create_default_context's client
configuration and trust loading **without its SSLKEYLOGFILE handling**. Calling
create_default_context and then clearing keylog_filename is unsafe: assignment
already opens/creates the key-log file. Production never changes os.environ.
Assert keylog_filename is None after construction; reject injected contexts
with key logging enabled before wrapping/handshaking, alongside existing
hostname/verification/minimum-version checks (TLS_FAILURE/NOT_SENT).

Installed stdlib `ssl.py`: create_default_context lines 705–712 document options
inherited from SSLContext and select the same client constructor; lines 725–726
add PARTIAL_CHAIN/STRICT; 728–734 load default trust in the absence of explicit
CA arguments; 735–739 enable environment-driven key logging. There are no
other context-setting differences for this no-CA-arguments SERVER_AUTH use:
the options come from the same constructor, and explicit hostname/verify-mode
assignments in the helper equal its client defaults. Its CLIENT_AUTH and
explicit-CA branches are intentionally not used. The factory's explicit TLS 1.2
minimum equals this installed helper's default. Tests compare verify_flags,
options, check_hostname, verify_mode, minimum_version and maximum_version with
the helper when SSLKEYLOGFILE is unset. load_default_certs lines 530–546 have
Windows/Linux branches; on macOS it calls set_default_verify_paths (line 546).
Standard OpenSSL
SSL_CERT_FILE/SSL_CERT_DIR may influence that trust; observe presence (including
empty values) at request time and flag CA_ENVIRONMENT_OVERRIDE. No environment
values/paths are retained in outcomes. Optional explicit production regular-file
CA bundles are **deferred and unimplemented**; no production CA-bundle option.
Private `_for_testing(_Dependencies(...))` injects resolver/socket/context,
monotonic/UTC clocks, worker/Event primitives, timer scheduler and an observation
environment mapping. These are trusted code seams, not a hostile-code sandbox or
URL override. No public host/port/CA configuration or loopback configuration is
implemented here; any future such configuration must have the approved explicit
loopback-only gate and separate synthetic trust, never alter production defaults.

**M2b-2c limitations:** no real DNS/socket/TLS/HTTP, certificate production or
loopback verification occurred. Still mandatory: real SSL fd detachment/closure,
certificate-chain/hostname/SNI/minimum-TLS verification, resolved-address/no-second-
lookup behavior, TCP/TLS/write/header/body stalls, inactivity and slow-drip,
actual ragged-EOF behaviour on real TLS sockets,
partial TLS writes and premature EOF, real-socket aggregate write deadline and
reset behaviour, actual wire framing, concurrent SSL
shutdown/force-close with buffered-file references, timer races/latency and
cleanup on the target OS. Simulations do not establish a hard return deadline.
This sequential transport does not read responses while its write loop is in progress:
if writing fails, any unread early peer response is unavailable, delivery is
UNCERTAIN, and no status is fabricated. The current common interface cannot
represent an *observed* status alongside UNCERTAIN; any future duplex/early-read
support needs a separately authorized interface decision, not relabeling SENT.
External/live API behavior and provider processing remain outside M2b-2c too.

This is the historical 2b deferred list. The **M2b-2c-3 real-loopback
verification results** below establish the exercised subset on this Mac and
explicitly identify the remaining unestablished cases; no hard deadline follows.

**MB-M2B-002B-R2 corrections:** prior simulated acceptance was reopened for
cumulative write-budget enforcement, SSLKEYLOGFILE side effects and body-reset
classification. Deterministic partial-write/reset doubles and local-only TLS
context/file tests cover the corrections; simulated verification does not
establish real HTTPS safety. M2b-2c remains separately authorized and PENDING.

### M2b-2c subdivision and M2b-2c-1 network guard

The user approved three sequential parts, without changing N15 or T1–T4:

1. **M2b-2c-1 (`MB-M2B-002C-001`)**: the ordinary/simulated-test network
   guard only; implemented, READY FOR VERIFICATION, not safety acceptance.
2. **M2b-2c-2 (`MB-M2B-002C-002`) — READY FOR VERIFICATION**: an isolated
   loopback exception, synthetic certificate fixtures and server infrastructure,
   authorized under MB-M2-AUTONOMOUS-001. See the new subsection below.
3. **M2b-2c-3 — PENDING**: later real-loopback HTTPS verification of all the
   deferred 2b items above, including real SSL ownership/trust, stalls, EOF,
   resets, write budgets, shutdown and timer behavior. Scope to be authorized;
   neither doubles nor this guard constitute that evidence.

**Activation and restoration.** `tests/conftest.py` provides an unconditional,
function-scoped autouse fixture using pytest's function-scoped `monkeypatch`.
Every test inherits it without opt-in. In the original 2c-1 implementation,
no marker, option, environment switch,
public permit fixture or module flag permits networking, even loopback. The
private application helper only adds denials, including in regression tests.
Patches start during function fixture setup, before module-local autouse
fixtures. After closeout C2, `test_transport.py::no_network` only checks that the
DNS-worker count is zero before and after its yield; it no longer replaces the
recording wrappers. Its teardown assertions run before conftest verification
and the monkeypatch dependency's final LIFO undo, which restores original
identities and inherited descriptors after success or failure. Regression tests
exercise the actual module fixture's lifetime, wrapper identities, recorded
rejections and nested undo without calling restored networking functions.
The 2c-2 explicit fixture below supersedes only the no-loopback-permit rule.
The guard changes no environment, firewall, global network settings or production
code.

**Rejection evidence (closeout C1).** Raising alone was insufficient: transport's
`except Exception` handlers could convert a blocked default-seam DNS attempt into
a normal DNS_FAILURE outcome, allowing a failure-expecting test to pass. Every
wrapper now captures the fresh per-test `_RejectionRecord` created by the autouse
fixture and records its fixed operation before raising. A lock protects rejection
counts and acknowledgment windows, including calls made in DNS worker threads;
workers do not need to inherit a ContextVar. The ContextVar only selects the
test's record for the acknowledgment helper on the test thread. At fixture
teardown, after dependent module-fixture teardown and before monkeypatch undo,
the record is verified. Any unacknowledged rejection calls `pytest.fail` with
only fixed labels, operation names and counts (`pytrace=False`). Pytest reports
this as a **teardown ERROR**, even if the test body passed. The reproduced case
changed from `1 passed` to `1 passed, 1 error`, exit 1, without real networking.

Intentional rejection tests use the test-only context manager imported from
conftest, `expect_network_blocked(*operations)`. It acknowledges only calls that
occur while its block is active, including worker calls during that window. It
requires at least one rejection; optional operation names must exactly match the
observed set. A blocked exception swallowed by application code inside the block
counts as acknowledged: the test explicitly expects that attempt. The helper
neither suppresses per-call exceptions nor changes/removes any patch, and can
never permit networking. Earlier rejections and calls after the block exits
remain unacknowledged, even for a worker started inside the block. Tests must
join/release their workers before fixture verification; calls after verification
or fixture lifetime cannot retroactively fail an already-finished test.

**Module overlap resolved (closeout C2).** Historically the transport fixture
overrode socket.getaddrinfo, socket.socket, socket.create_connection and
SSLContext.wrap_socket with a non-recording `forbidden`. C1 measured zero calls
in 198 transport tests, but future swallowed calls could still evade recording.
C2 removes precisely those four replacements and the now-unused helper, retaining
the fixture name and both DNS-worker assertions unchanged. All four routes now
remain under conftest's recording guard throughout transport tests. Regressions
invoke the actual fixture body, assert wrapper identity/recording and its
DNS-only AST, and verify detection of a swallowed default-seam DNS rejection
within that module-fixture lifetime. There is no longer a transport-module
recording exception; C1's residual overlap description is historical.

**Blocked entry points** (only genuinely absent platform APIs are omitted):

- Both `socket` and `_socket`: `getaddrinfo`, `gethostbyname`,
  `gethostbyname_ex`, `gethostbyaddr`, `getnameinfo`; no local/numeric exception.
- `socket`: `create_connection`, `create_server`, `socketpair`, `fromfd`, `dup`,
  `fromshare`, `SocketType`. `_socket`: `socket`, `SocketType`, `socketpair`,
  `dup`, `fromshare`. Patching C-module exports closes ordinary dynamic accesses
  to those routes, not previously retained references to the underlying C type.
- The original Python `socket.socket` class and `ssl.SSLSocket`: `__init__`,
  `connect`, `connect_ex`, `bind`, `listen`, `accept`, `send`, `sendall`,
  `sendto`, `sendmsg`, `dup`. SSLSocket additionally: `_create`, `do_handshake`,
  `write`. `SSLContext.wrap_socket`, `SSLContext.wrap_bio`, and
  `SSLObject.do_handshake` are also denied, including memory-BIO TLS entry.

**Class choice.** Keep `socket.socket` as the original Python class and patch
its initializer and methods in place, rather than replace it with a function.
Its inherited C allocation creates an uninitialized wrapper; the guarded
initializer stops before C initialization can create/adopt a socket fd.
Previously imported Python class references therefore remain guarded;
`isinstance(..., socket.socket)` remains valid. SSL's already-bound superclass
is the same class; its overrides are guarded explicitly as well. The
module-local transport fixture leaves these class and module targets intact.
The immutable `_socket.socket` C type cannot
have methods patched; replace its module exports and the `SocketType` aliases
instead. Pre-retained C type/method references remain a documented limit.
Replacing only the module's Python class would miss imported references and SSL
inheritance and invalidate isinstance checks; method guards alone without
construction denial would allow fd creation. Neither compromise is necessary.

**Diagnostics and doubles.** A dedicated `NetworkAccessBlocked(AssertionError)`
names only the fixed operation. It is not an OSError, so ordinary OS-error
handling/retries do not silently absorb it. Broad `except Exception` can still
swallow it, but no denied wrapper ever calls the underlying implementation, and
the rejection record makes an unacknowledged attempt fail at teardown.
Wrappers discard their argument locals, hide their own pytest traceback frame,
and raise `from None`, clearing implicit context in a finally block before
propagation (even if the caller is handling a secret-bearing exception).
They never call or catch an underlying networking operation. This is diagnostic
hygiene, not a promise to redact arbitrary caller source or debugger/traceback
locals. Tests check exception
str/repr/args/cause/context and ordinary pytest failure rendering using synthetic
secret markers. Sentinels substituted beneath nested guards prove pre-operation
denial for every available target without real network calls. Instance methods
are tested unbound on dummy receivers, without obtaining socket fds.

Plain Python resolver/socket/TLS doubles remain untouched: transport dependency
injection requires no permit. An explicit Harness success path verifies those
seams. `_standard_context()` and local CA loading remain available; wrapping and
handshakes are blocked. The guard's local-CA test uses a direct
`SSLContext(PROTOCOL_TLS_CLIENT)` plus `load_default_certs(SERVER_AUTH)`, not
`create_default_context()`, because the latter reads SSLKEYLOGFILE and opens its
path even without networking. This keeps the test independent of the developer's
key-log environment without changing it or weakening conftest's no-environment
rule. Regression cases invoke the corrected test logic with SSLKEYLOGFILE aimed
at an absent or pre-existing temporary file; neither file creation nor content/
mtime modification occurs. The remaining two create_default_context calls in
tests are existing R2 cases: one explicitly redirects key logging to tmp_path,
the other deletes SSLKEYLOGFILE for the test using monkeypatch. Production
_standard_context and its safeguards are unchanged. The full
suite covers compatibility with pytest capture, faulthandler, tmp_path, and the
existing simulated adapter and transport tests.

**Limits.** This is an in-process Python test tripwire, **not an OS security
boundary or sandbox**. It does not cover subprocess networking, native
extensions/C-level networking, deliberate bypass, or references to unpatched
callables retained before activation (for example an import-time
`from socket import getaddrinfo`, or saved C type/method references). It is
inactive at collection/import time, before function setup and after its undo:
in particular session/module-scoped fixture setup/teardown outside that lifetime
and atexit are not covered. Threads share patches only while they are installed;
tests must join workers before teardown. The development agent's own networking
is outside the guard. Candidate isolation remains M4; no candidate code is run.

**Future 2c-2 requirements — implemented by MB-M2B-002C-002**, subject to
independent verification and orchestrator acceptance, as detailed next. No
production endpoint/CA injection was necessary: existing private seams suffice.

### M2b-2c-2 loopback exception and synthetic TLS fixtures

The production transport, including `_standard_context()`, is **unchanged**.
Tests inject a numeric-only synthetic resolver through `_for_testing` and
`_Dependencies`, retaining the real default socket factory. The injected
test-only client SSLContext uses PROTOCOL_TLS_CLIENT, CERT_REQUIRED, hostname
checking, minimum TLS 1.2 and the same PARTIAL_CHAIN|STRICT verify_flags as
production; it loads **only** the synthetic trusted CA, never defaults. Its
keylog_filename remains None even with SSLKEYLOGFILE set. The server's synthetic
DNS:openrouter.ai leaf exercises the transport's fixed production SNI/hostname
check; no endpoint override, weaker verification or production trust change.
This resolves N15's historical proposal without new production configuration.

**Certificates.** `tests/fixtures/tls/generate.sh` uses the already-installed
`/opt/homebrew/bin/openssl` 4.1.1; normal tests never run subprocesses or OpenSSL.
Committed ECDSA P-256 unencrypted synthetic keys, certificates, CSRs and extension
inputs comprise trusted and untrusted roots, trusted good and wrong.invalid
leaves, an untrusted openrouter.ai leaf, and an expired trusted openrouter.ai leaf.
Roots have critical CA constraints/keyCertSign/cRLSign and SKI; leaves have
critical non-CA constraints/digitalSignature, serverAuth, SAN and AKI/SKI.
All start 2020-01-01 00:00:00 UTC. Positive fixtures expire
**2049-12-31 23:59:59 UTC** (UTCTime); the expired leaf ends
2021-01-01 00:00:00 UTC. The script and fixture README record exact generation
commands, subjects, issuers, SANs and serials. Strict OpenSSL chain validation and
the real Python TLS smoke handshake succeeded. Synthetic trust is never installed
in Keychain, system/Homebrew stores or environment variables; a regression compares
the synthetic DER CA against the unchanged production context's CA store.

**Permit/deny rules.** The function-scoped `loopback_network` fixture is explicit,
not autouse, and depends on the unconditional recording guard. `loopback_server`
depends on it. No marker, option or environment setting enables the exception.
Only AF_INET/AF_INET6 SOCK_STREAM (protocol 0 or TCP/6) construction is allowed.
`ipaddress` parsing plus exact numeric spellings permits only 127.0.0.1 and ::1,
with matching socket family, no scope/flow identifiers. IPv4-mapped IPv6 is
deliberately rejected to avoid dual-stack/address-conversion ambiguity. AF_UNIX,
UDP, other types, socketpair, fromfd/fromshare, duplication and C-module exports
remain denied; no such infrastructure is needed. DNS is **always** denied,
including numeric input and getfqdn's guarded reverse-lookup path.

Bind permits port 0 or a registered port. Only the server's bound numeric
loopback listener can register its actual port. Connect/connect_ex require a
registered port, never zero or an arbitrary loopback service. Listen/accept also
require a registered, already-bound loopback socket, preventing implicit wildcard
binding by listen. Weak registries track both allocation under the exception
and successful initialization: pre-existing sockets/uninitialized wrappers cannot
become permitted. Send/sendall/recv/recv_into and SSL wrap/create/handshake/read/
write/unwrap delegate only for registered socket objects. Other receive variants
are now guarded too, remaining denied. The added allocation wrapper is restored
alongside the operation wrappers.

Saved original descriptors are used **only after** permission checks. The socket
constructor delegates to the original C initializer and reproduces socket.py's
two bookkeeping assignments because its Python initializer dynamically accesses
the necessarily denied `_socket.socket` export. Thread-local fd-adoption windows
exist solely around original accept (one internal accepted-fd constructor) and
SSL _create (the exact permitted fd being transferred). Arbitrary fd adoption and
duplication remain blocked. All denials retain C1's fixed sanitized operation
labels, recording and acknowledgment semantics. Sentinel tests cover every target
both by default and with the exception active.

**Server/lifecycle.** `tests/loopback.py` implements a raw 127.0.0.1:0 listener,
not http.server/socketserver; there is no getfqdn or DNS initialization. Each
server has one daemon worker and one scripted TLS connection. A callable script
or `Script` reads headers and Content-Length (bounded to 1 MiB), captures raw
synthetic request bytes, and sends byte chunks, optionally Event-gated. Clean
close_notify, abrupt shutdown, linger-zero reset and bounded stall building
blocks are available; optional pre-handshake callbacks support later stall work.
Accept polls at 100 ms; socket I/O and Event/stall waits are bounded to 2 s.
No long sleeps. Server close requests stop, wakes reads, joins within 3 s, closes
listener/accepted/SSL sockets and reports worker failures without their details.
The server fixture uses ExitStack so all servers receive cleanup even if one
cleanup fails. Dependent teardown closes/joins **before** capability withdrawal;
the capability then closes any remaining clients, clears all registries/ports,
deactivates retained permission wrappers and restores guard identities. Tests
exercise actual fixture finalizers and private scopes after success and an
injected exception, check closed descriptors/empty registries, and bounded
/dev/fd and thread-set snapshots. Formerly permitted sockets are closed **and**
guarded again after withdrawal.

**Evidence and limits.** This part runs exactly one successful transport HTTPS
smoke exchange and one untrusted-chain sanity exchange. The smoke asserts the
expected complete body, SENT and captured synthetic Authorization/Host. It does
not establish the deferred 2c-3 matrix (stalls, resets, ragged EOF, minimum-TLS,
hostname mismatch, SNI capture, shutdown races or hard timing guarantees).
Script building blocks are infrastructure, not evidence of those behaviors.
This remains an in-process Python tripwire, **not a sandbox**; deliberate bypass,
retained C aliases, subprocess/native operations and outside-fixture networking
remain outside its protection. The server runs in-process. A synthetic certificate
for a real hostname must **never** be trusted outside these injected tests.
M2b-2c-3 remains PENDING; no live API, real credential or candidate execution.

The preceding pending/deferred descriptions record the state at 2c-2. See the
following 2c-3 results for subsequent real-socket evidence, not live-service
acceptance or an expansion of the loopback permit rules.

### M2b-2c-3 real-loopback verification results

MB-M2B-002C-003 — **READY FOR VERIFICATION**, not orchestrator acceptance.
`tests/test_transport_loopback.py` adds 50 cases (including focused addition 1)
against the unchanged production
transport through `_for_testing(_Dependencies(...))`. The resolver supplies just
127.0.0.1 and the registered synthetic server port. The real production `_socket`
factory, real verified TLS sockets, monotonic clock, worker threads and timers
operate throughout. Write tests only lower real kernel send/receive buffers;
observers wrap real SSL send/shutdown and real Timer scheduling without replacing
their implementation, except addition 1 deliberately records but suppresses
shutdown to exercise the ineffective-shutdown fallback; close and reads stay real.
No credentials other than a synthetic test token are used.
The only infrastructure extensions capture SNI/local address/negotiated TLS and
permit configuring the synthetic server's context. Conftest and its permit rules
are unchanged. DNS remains blocked, even for numeric names.

The following elapsed values are observations from the diagnostic matrix run
(`49 passed in 10.82s`), plus the separately identified addition-1 diagnostic
(`1 passed in 4.23s`), not timing guarantees. Rows 4, 5, 6 and 9 incorporate
correction-2's focused run (`12 passed in 10.28s`). Normal fast cases took
0.001–0.007 s; counts denote decoded payload delivered to the transport, not TLS
read-ahead or kernel traffic. All failures assert incomplete bodies.

| Required item | Test(s), prefixed `test_` | Observed behavior |
| --- | --- | --- |
| 1. Certificates/hostname | `certificates_sni_and_numeric_resolution` (4 leaves) | Good succeeds/SENT; wrong-host, untrusted issuer and expired leaves return TLS_FAILURE/NOT_SENT (0.001–0.002 s), no captured request and zero body bytes. Each server observes SNI openrouter.ai, including failing handshakes. |
| 2. SNI/minimum TLS | Above; `sub_tls12_server` | Good connection negotiates TLS 1.2 or 1.3; the TLS-1.1-only server is configurable with security level 0 but its real handshake fails with OpenSSL UNSUPPORTED_PROTOCOL. Unchanged TLS-1.2-minimum client returns TLS_FAILURE/NOT_SENT in 0.002 s; no request bytes. This is an observed protocol refusal, not a configuration refusal. |
| 3. No second DNS | `exchange` assertions in every case; good-leaf case | Exactly one synthetic resolver call with fixed production host/port; exactly one real socket; server's accepted local address is 127.0.0.1 and its registered port. No DNS or other guard rejection is recorded. Real DNS is deliberately never invoked. |
| 4. Framing | `http_framing` | Exact Content-Length, complete chunked and clean close_notify/read-to-close succeed with exact body `{}` and count 2. Short declared body is INCOMPLETE_BODY, retaining exactly `{}`/2; invalid chunk size is PROTOCOL_ERROR, empty body/count 0; gzip is UNSUPPORTED_ENCODING, empty body/count 0. Every case explicitly asserts body bytes, decoded received_len and completeness, not only category. All SENT, 0.002–0.006 s. |
| 4. Body limits | `body_caps` (12 cases) | 4 MiB success/64 KiB error payloads accepted for length/chunked/close framing. Cap+1 is RESPONSE_TOO_LARGE: declared length rejected with zero body bytes while server withholds payload; chunked/close detect and count exactly cap+1, retain cap. Exact retained payload bytes are asserted, not just length. SENT, 0.001–0.007 s. |
| 4. Header limits | `header_line_wire_boundary`, `header_count` | 65,536 actual wire bytes accepted, 65,537 rejected with PROTOCOL_ERROR; convention includes name, colon, value and CRLF. 99 fields plus terminating blank line accepted, 100 fields rejected; Content-Type included in field count. SENT, 0.002 s. |
| 4. Redirect/encoding | `redirect_not_followed_or_retained`; encoding case above | 302 is returned as a complete transport response, not followed; Location omitted; one socket/request only. Unsupported encoding returns UNSUPPORTED_ENCODING. SENT, 0.001–0.002 s. Provider redirect classification remains M2c. |
| 5. Aggregate write budget | `aggregate_write_deadline` | Correction 2 replaces the nondiscriminating fast-progress setup: a thin real SSL-send wrapper delays each of the first two sends by 0.3 s; server never reads and real buffers are 4 KiB. Successful 65,536-byte progress events occur at 0.305347 and 0.610813 s from write start. Intercepted real settimeout values consumed by successive sends: 0.999994583, 0.694631667, 0.389143833 s. Third send blocks; INACTIVITY_TIMEOUT/UNCERTAIN, UNKNOWN charge, write elapsed 1.002 s (whole exchange 1.007 s). Assertions require at least two spread-out progress events, decreasing budgets by at least 0.5 s, and 0.8–1.5 s write elapsed. An in-memory per-write-reset mutant takes 1.612532 s and fails the elapsed assertion, establishing discrimination. |
| 6. Stalls | `stalls` (handshake/status/headers/body) | No handshake: DEADLINE_EXCEEDED/NOT_SENT at 2.002 s. Partial status, partial headers and partial body stall: INACTIVITY_TIMEOUT/SENT at 1.006–1.007 s. Exact retained body is `x`/count 1 for body stall; all other cases empty/count 0; all explicitly assert incomplete. Server waits are stop-controlled and bounded. |
| 7. Slow drip | `slow_drip_deadline_and_watchdog` (headers/body) | One TLS byte per 0.15 s, below inactivity=1 s; deadline=2 s wins. Both DEADLINE_EXCEEDED/SENT. Unterminated header readline ends at 2.006 s after watchdog's real shutdown callback. Body ends at 2.002 s with 12 bytes; remaining-capped socket timeout wins before watchdog fires in this run. Test records either body race outcome rather than presuming it. |
| 8. Abrupt termination | `abrupt_termination` (8 cases) | Raw TLS shutdown without close_notify and linger-zero TCP reset, each during length/chunked/close bodies: INCOMPLETE_BODY/SENT, body_complete false, actual count/body exactly 3/abc. Before header completion: PROTOCOL_ERROR/SENT, count 0. Observed 0.057–0.061 s; bounded 50 ms post-write pause allows payload consumption, with counts asserted rather than assumed. |
| 8. Write reset | `reset_during_write` | Server reads one application byte then linger-zero resets; small buffers prevent full 1 MiB write. PROTOCOL_ERROR/UNCERTAIN in 0.005 s, status unavailable, no fabricated SENT. |
| 9. Watchdog/grace | Header slow-drip case above; `watchdog_force_close_after_ineffective_shutdown` (addition 1, strengthened in correction 2) | Normal real SHUT_RDWR unblocks readline. With shutdown deliberately ineffective, real watchdog callbacks fire at 2.005 s (shutdown) and 3.005 s (force-close), a 1.000 s grace interval. Watchdog invokes real close on the owned SSL socket, but its fd remains open while the buffered-file reference exists. Eight further data reads complete; server's bounded drip ends at 4.171 s and raw TLS EOF raises SSLEOFError at 4.172 s. Outcome DEADLINE_EXCEEDED/SENT, charge UNKNOWN. Assertions now require data after watchdog close and terminal SSLEOFError ordered after drip end and no later than return, rather than only printing the mechanism. Both Timers joined and resources restored. |
| 10. Cleanup | `servers` fixture and `exchange` in every case | After success/failure, server listener/accepted/SSL/client wrappers closed, server joined, fd count and thread set restored using existing helpers, DNS worker count zero; no live watchdog Timers remain. Explicit timer joins also asserted in drip cases. Guard rejection list empty at cleanup. |
| 11. Credential containment | `secret_exposure_containment` (4 cases) | Echo in unretained response header, body, two sendall/TLS records split at byte 13, or two HTTP chunks: SECRET_EXPOSURE/SENT, body and headers empty. True received_len is 0 for header detection, 32 for payload detection. Captured request contains Authorization exactly where expected and the token nowhere else. Outcome/failure repr/str, captured stdout/stderr and logs contain no token; send returns rather than propagating a network exception; server has no exceptions. |
| 12. Send/charge provenance | `check`/`exchange` shared assertions across matrix | Connect/certificate/TLS pre-write failures: NOT_SENT and NOT_SENT charge. Write timeout/reset: UNCERTAIN and UNKNOWN charge. All post-write failures: SENT and UNKNOWN charge; successes SENT with no transport failure/charge assertion. No claim of actual provider billing. |
| Closed registered port | `registered_closed_listener_connect_failure` | Only an already registered server port is used after listener close: CONNECT_FAILURE/NOT_SENT in 0.002 s, NOT_SENT charge, no request. |

**Findings:** no production discrepancy reproduced, no xfail/skip introduced.
Independent section-C verification did identify two blocking **test defects**:
missing exact payload assertions and write progress too fast to discriminate
aggregate versus reset-per-write budgets. Correction 2 fixes both. Scratch,
in-memory payload/count mutants now fail exact assertions, and a reset-per-write
mutant fails the elapsed bound; no production file is modified for mutation tests.
The five consecutive matrix runs and two full-suite runs, exact gate results,
counts and runtimes are recorded in the MB-M2B-002C-003 ledger entry. Addition 1
then passes three 50-case file runs (14.98–15.01 s) and a 1490-test full gate.

**Observed timing and remaining limits.** The original 49-case matrix took about
11 seconds; with addition 1 the measured file runtime is 14.98–15.01 seconds,
still below the 60-second added-suite target. Ordinary cases assert deadline +
grace + 1 second slack;
addition 1 explicitly asserts deadline(2) + grace(1) + slack(2) = 5 seconds.
These are experimental bounds, not hard return guarantees. Every deliberate
wait is bounded and every server joined. Real shutdown wakes blocked SSL readline
on this platform. Addition 1, authorized as a controlled ineffective-shutdown
experiment, establishes that the grace callback does invoke real close. It also
establishes that this close **does not** end the buffered read: the retained file
reference defers actual fd closure until finally closes the file, and continued
drip prevents the one-second read inactivity timeout. The server ends its bounded
27-byte drip at 4.184 s and closes without close_notify; observed SSLEOFError at
4.185 s ends the call with deadline classification. No xfail is needed because
the measured return is inside the explicit five-second bound. The former claim
that the grace path could not be exercised is superseded by this evidence.

Other unestablished cases: real OpenRouter/service behavior, provider JSON and
escaped/decoded-secret handling (M2c), actual billing, IPv6 transport/fallback
(this transport deliberately has no address fallback), blocking behavior of a
real resolver, TCP SYN/connect stalls, OS scheduling extremes, ineffective
shutdown failures outside this controlled suppression, other force-close races,
and successful *short* SSL send returns (the
real write test observes full chunks then a raising send, not a short return).
Simulated tests remain the evidence for controlled short-write and late-callback
branches. No real DNS, external network, candidate execution, global trust or
production changes occur. The in-process network guard remains a tripwire, not
an OS sandbox. The fixed synthetic certificate expiry remains 2049-12-31 UTC.

### Decimal accounting and token measurements

N7 extends `loads_strict` opt-in only; existing defaults and schema round trips
remain unchanged. Parse original fractional/exponent numeric text directly to
Decimal, never via `_parse_float`'s binary float result. Reject tokens >160
characters and non-finite values, apply `ensure_decimal_bounds`, retain strict
duplicate/depth/UTF-8/size checks, and use M1 `encode_decimal` for money output.
Default integer JSON behavior remains unchanged. M2b-1a tests exact fractional,
exponent, zero and integer cases plus limits and malformed input.

**N7/N9 clarification:** A strict-parser resource or safety limit violation,
including a numeric token longer than `MAX_DECIMAL_TOKEN_CHARS` (160) or outside
the Decimal bounds, fails strict parsing of the whole body; a later adapter may
classify this as PROTOCOL_ERROR. Successfully parsed but semantically invalid
optional accounting becomes UNAVAILABLE plus a finding, preserving an otherwise
usable answer (N9). The parser is provider-neutral, enforcing only general bounds
and no monetary semantics. The future provider adapter must explicitly convert
integer-valued money (e.g. `"cost": 0`, parsed as int) and validate non-negativity.

Reported cost is not reconciled billed cost. M2 treats valid provider cost as
REPORTED USD subject to LIVE denomination/semantics confirmation; incomplete
cost is UNAVAILABLE, not zero. Reported zero is REPORTED 0. BYOK is unsupported
and marks actual UNAVAILABLE with COST_EXCLUDES_UPSTREAM. Estimated cost stays
UNAVAILABLE until a frozen pricing reference exists; reconciliation is M6.
`MeasurementStatus` remains MEASURED/REPORTED/ESTIMATED/UNAVAILABLE.

Token counts are reported integers (not bool) 0–10^9, preserved even when above
the requested output limit, with a finding. Output includes reasoning; cached
is input subset, reasoning output subset. Bad subsets become unavailable with
findings; total mismatch is finding only. Missing/bad optional accounting does
not invalidate usable answers; no double counting or invented zero.

### Classification and M1 mapping

Provider reference specifies the ordered 200 rules and HTTP mappings. Closed
StrEnums distinguish ordinary/empty/output-limited/filtered/refused/tool answers,
INDETERMINATE, provider/protocol errors, and local infrastructure categories.
Use structured known metadata, never error-message text; 403 alone is not refusal.
On 200: strict JSON failure, top-level error, invalid choices, or finish/choice
error are infrastructure failures; validate message types before tools, refusal,
filter, length, empty, stop and finally indeterminate precedence.

Every infrastructure failure → `record_harness_error` → attempt HARNESS_ERROR →
trial ABORTED, `TrialOutcome.INFRASTRUCTURE_FAILURE`; rerun as a new trial per
M1 D5, without consuming candidate corrections. Response classifications →
`record_response` → RESPONSE_RECORDED; M5 action (including `record_no_code`)
and correction consumption for these responses remain deferred. Record charge
status NOT_SENT/UNKNOWN/REPORTED and halt advice; neither silently drives M5.

### Limits, credentials and transport

Request validation order is configuration → model guard → body build/serialized
size check → credential load → connect. Credentials are ephemeral, no-follow
fd-checked for regular file/ownership/permissions/size, redacted in repr,
non-pickleable/non-serializable, and never retained as Authorization values.
Known-secret scans include raw and decoded escaped text, retained headers,
normalized records, diagnostics, repr and exception chains; M1
`has_credential_value_pattern` is additional defence, not a substitute.

Use `http.client`, not urllib (proxy environment/macOS `_scproxy` discovery and
redirect following are unwanted). Fixed OpenRouter HTTPS host/path/443; no
production endpoint override. Minimal HTTP/1.1, one request per connection,
Connection close, identity encoding, Content-Length or chunked, no redirects.

| Phase/resource | Approved bound/behavior |
| --- | --- |
| DNS | getaddrinfo worker, join ≤min(10 s, remaining); outstanding and abandoned workers bounded across requests (A7); exhaustion DNS_WORKERS_EXHAUSTED. |
| TCP/TLS | Resolved IP connect ≤min(10 s, remaining); TLS timeout capped by remaining deadline. Default SSL context, hostname checking, CERT_REQUIRED, TLS ≥1.2, server_hostname set. Optional regular-file CA bundle; finding for SSL_CERT_FILE/SSL_CERT_DIR; never disable verification. |
| Write | ≤min(60 s, remaining); serialized request body ≤1 MiB. |
| Status/headers | http.client limits: 65,536 bytes/line, 100 headers; remaining-time caps where practical, slow-drip bounded only by watchdog target. |
| Body | Success ≤4 MiB, error ≤64 KiB; oversize Content-Length refused unread; chunked counted through cap+1; reads ≤min(300 s, remaining). Incomplete → INCOMPLETE_BODY with TRUNCATED evidence. |
| Format | application/json required; non-identity Content-Encoding → UNSUPPORTED_ENCODING. |
| Overall | Target 600 s, watchdog shuts down raw socket with SHUT_RDWR; main thread maps deadline to DEADLINE_EXCEEDED; shutdown grace 2 s, not a guarantee. |
| Evidence | Answer copy ≤1 MiB UTF-8; full serialized record ≤16 MiB; all existing M1 limits unchanged. |

The deadline watchdog does not guarantee a hard return deadline. DNS workers
cannot be killed by Python; A7 bounds residual workers rather than promising
termination. Cross-thread SSL socket shutdown safety/effectiveness must be
demonstrated by real-socket loopback tests, including DNS/connect/TLS/header/body
stalls and slow-drip. The numeric worker bound is not approved: to be proposed
in M2b-2 and approved by the orchestrator/user.

Resolved by T1 above (two per process); real-socket evidence remains mandatory
under T3, not established by M2b-2a.

### Testing strategy

Two layers: `SimulatedAdapter` exercises callers above the contract;
`ScriptedTransport` drives raw HTTP fixtures through the real OpenRouter
adapter. Version-controlled deterministic `tests/fixtures/openrouter/` fixtures
use a synthetic credential. Injected clocks/ids produce byte-identical records;
simulation durations are not live measurements. F01–F38 plus DNS exhaustion and
real-socket deadline tests are specified in the provider reference.

An autouse guard forbids external network for ordinary/simulated tests. It does
not cover subprocesses or C-level calls; do not describe it as complete process
isolation. Separately authorized isolated loopback HTTPS tests use synthetic
certificates/keys, never real credentials. Proposed M2b-2 resolution: transport
constructed with explicit host/port/CA trust configuration for loopback tests,
while OpenRouter hard-codes production endpoint and exposes no override.
Certificate production is OPEN: stdlib cannot generate certificates; choose
committed static synthetic fixtures or a system tool before M2b-2; no downloads.

Trust/fixture separation and mandatory verification are now approved by T2/T3
above; fixture implementation/verification remains M2b-2c.

### Implementation sequence and per-task acceptance

This records future scopes, not permission to begin them. Every implementation
task must pass the five-command locked gate below, preserve all 671 existing
tests unchanged and passing, retain `dependencies = []`, leave `uv.lock`
unchanged (baseline SHA-1 `d2ffc7ee26e854c7cb66bee45562eb6d2c816cd5`),
and make no external network access in tests (only authorized loopback exception).

```sh
uv run --locked --no-sync --offline ruff format --check .
uv run --locked --no-sync --offline ruff check .
uv run --locked --no-sync --offline mypy
uv check --locked --no-sync --offline --ty-version 1.4.0
uv run --locked --no-sync --offline pytest -q
```

- **M2b-0 / MB-M2B-000 — senior-coder.** Depends on M2a approval/M2c-0
  research/external amendments and M1 checkpoint `01a47ff`. Authorized files:
  `docs/architecture.md`, new `docs/providers/openrouter.md`, and
  `docs/development-progress.md` only. Deliver approved decisions, provider
  contract and ledger. Acceptance: orchestrator review; documentation checks
  only, no functional gate. Non-goals: all implementation/live use. Blocker:
  none to documentation; open decisions explicitly retained.
- **M2b-1a — senior-coder.** Depends on accepted M2b-0 and separate user
  authorization. Files: `src/model_benchmarks/jsonio.py` and a new test file.
  Deliver N7 opt-in keyword flag with default behavior byte-for-byte unchanged;
  existing jsonio tests unmodified. Acceptance: exact
  `0.000123456789012345678`, `1.4e-4`, `0`, integers; 160-character token
  boundary, non-finite rejection and `ensure_decimal_bounds`; duplicate-key,
  depth/UTF-8/size checks with flag on; common gate/baseline constraints.
  Non-goals: adapters/schema changes. Blocker: authorization.
- **M2b-1b — junior-coder.** Depends on M2b-1a. Files:
  `src/model_benchmarks/{adapter,exchange,simulation}.py` plus tests. Deliver
  common contract, closed enums, exchange builder/validator and simulations.
  Acceptance: maximal actually serialized A5 record ≤16 MiB, fidelity/hash
  invariants, truncated answers never complete, injected clocks/ids give
  byte-identical output, simulated timing labeled, no trial/storage imports;
  tmp-path TrialStore integration publishes evidence before terminal snapshot
  with no unreferenced-artifact findings; common gate/baseline constraints.
  Non-goals: transport/provider/live execution. Blocker: dependency acceptance.
- **M2b-2 — senior-coder.** Depends on common contracts/accepted M2b-1b.
  Files: `src/model_benchmarks/{credentials,transport}.py`,
  `tests/conftest.py` autouse guard, plus tests/loopback fixtures. Deliver A1/N6
  credentials and restricted HTTPS. Acceptance: fd checks, redacted repr/no
  pickling, no credential read before validation, TLS settings, no redirect or
  retained Location, proxy environment ignored, all limits, bounded DNS workers
  with explicit exhaustion, real-loopback watchdog tests, target-not-hard-bound
  documentation, synthetic-secret scans across records/repr/exceptions including
  `__cause__`/`__context__`; common gate/baseline constraints. Non-goals:
  provider parsing/live calls. Blockers: certificate-production decision and
  orchestrator/user approval of proposed numeric DNS-worker bound.
- **M2c — senior-coder.** Depends on M2b-1a/1b/2. Files:
  `src/model_benchmarks/openrouter.py`, `tests/fixtures/openrouter/*`, plus
  tests. Deliver allowlisted OpenRouter adapter. Acceptance: parameter/model
  guards, ordered precedence/status mapping, N9/N10 tokens, N7/N11 cost,
  A6/D5 identity, N16 withholding, F01–F38 plus additions; common gate/baseline
  constraints. Non-goals: controller/reconciliation/live requests. Blocker:
  dependencies and authorization, not unresolved LIVE facts represented honestly.
- **M2d — tester.** Depends on implementation acceptance for independent
  verification. Files: independent test/fixture files to be explicitly assigned
  by orchestrator; no implementation/accepted-test edits authorized by this
  design. Deliver documentation-derived independent fixtures and adversarial
  secret/deadline review. Acceptance: independent verdict with evidence and full
  gate/common baseline constraints. Non-goals: self-acceptance by implementers,
  live calls. Blocker: implementation readiness and exact file authorization.
- **M2e — separately authorized controlled live validation; agent to be assigned
  by orchestrator.** Depends on M2d, privacy confirmation and user approval of
  model, pricing/budget and output location. Authorized files/output: none yet;
  proposed inert `results/` evidence only after separate approval. Deliver ≤3
  sequential requests, stopping at first fully successful exchange and immediate
  safety-stop conditions in provider reference; record actual/unavailable
  evidence, never manufacture a success. Acceptance: orchestrator review of
  actual live evidence. Non-goals: comparative trials/candidate execution or a
  guaranteed spending ceiling. Blockers: separate authorization and LIVE items.

### Deferred decisions and open items

- Resolved (M6 D4): correction consumption for empty/length/filtered
  responses; M5–M8: experimental eligibility of identity mismatches.
- M6: billing reconciliation mechanism and offline generation-stats parser
  (live lookup needs separate authorization), cap on HARNESS_ERROR reruns
  (M6 D5), and the estimated-cost mechanism with the pricing-file format
  (M6 D6); M5: Retry-After/backoff and open-trial recovery after a halt.
- M8: before comparative trials, freeze final routing/privacy/comparison
  conditions and the actual pricing file(s) used for estimated costs;
  deferred sampling parameters (top_k/min_p/top_a, penalties, stop,
  provider.quantizations) and streaming.
- M7: reconsider `EvidenceStatus.REPORTED`/schema v2 for runtime_model, not M2.
- M2b-2: numeric A7 bound to be proposed and approved; certificate production
  and loopback setup decision before work; demonstrate SSL watchdog behavior.
- Before M2e: read/confirm provider-logging and data-collection pages (planner
  recorded fetch success only); confirm applicable privacy policies, unmet
  constraint behavior and workspace overrides; separately approve model,
  budget/pricing and `results/` output location.
- All provider LIVE uncertainties remain listed in the provider reference,
  especially reported provider/model identity, denomination/precision of chat
  cost, headers/encoding/redirect behavior, server limits/timeouts, key-limit
  statuses and reasoning/require_parameters semantics. Documentation and
  simulations do not verify a live contract or runtime identity.

### M2c subdivision and M2c-1 request side

M2c is sequential: **M2c-1 / MB-M2C-001** prepares requests;
**M2c-2** adds pure response normalization, accounting, identity and decoded
secret/header handling; **M2c-3** integrates invocation, credential loading,
transport outcomes, exchange construction and F01–F38 scripted fixtures.
M2c-1 is READY FOR VERIFICATION, not accepted integration or live evidence.

`openrouter.OpenRouterAdapter` has fixed `adapter_id="openrouter"`; construction
requires keyword-only `transport`, `credential_source` (a zero-argument loader
or AuthorizationSource), `monotonic_clock`, `wall_clock`, `id_generator`, and a
nonempty `approved_models: frozenset[str]`. `aliases` is an optional mapping of
approved requested ids to frozensets of documented reported equivalents; it is
copied read-only, empty by default, and unused for request authorization.
Targets use the common safe bounded reported-text rules, not the requested-id
grammar; requesting an alias still requires explicit approval. Requested ids
also obey the existing 256-character ExchangeRequested evidence bound.

`validate_configuration(configuration) -> None` checks provider/adapter identity,
unavailable initial runtime identity, required output limit, all nested settings,
then the N4 model guard. `prepare_request(request: ModelRequest) -> PreparedRequest`
reuses that ordering, builds canonical JSON and checks actual A5 bytes before any
dependency is consulted. The frozen, repr-hidden hand-off holds
`transport_request: TransportRequest`, `requested: ExchangeRequested`, and
`request: ExchangeRequest`. Requested parameters preserve caller settings;
routing records effective explicit provider defaults. These are transient
request-side evidence, not publishable exchanges: M2c-3 must still contain known
secrets before publication. `invoke(request) -> AdapterResult` deliberately
raises fixed `NotImplementedError("OpenRouter invocation is deferred to M2c-3")`.

Request choices: reject bool sampling numbers; accept caller `reasoning.exclude`
only when exactly false, since it agrees with the fixed wire setting. A present
reasoning object must select exactly one effort/budget (including no empty or
exclude-only object), conservatively interpreting N17's "either" requirement.
Explicit `data_collection="allow"` and `zdr=false` remain permitted as frozen
choices, never inferred or silently substituted. Slug tuples from immutable
ModelConfiguration are accepted as the frozen representation of JSON lists.
Unknown-key diagnostics use a fixed `<unknown>` path component, never the key.
Local error subclasses expose existing CONFIGURATION_REJECTED / REQUEST_TOO_LARGE
categories without changing common contracts.

`build_request_headers()` returns immutable credential-free pairs. Package
version is resolved from installed distribution metadata once at import, not
hard-coded or read during validation/building. Host and Content-Length are
generated by RestrictedHTTPSTransport, so they are omitted from its supplied
headers but included in request evidence; the transport emits each field once.
Authorization and attribution headers are absent. The existing transport still
pins its own User-Agent version to 0.1.0: current compatibility is tested, but a
future package-version change needs an authorized transport update. No existing
module was changed for M2c-1. All validation/building is pure, with no credential,
clock, identifier, environment or transport access.

### M2c-2 pure response side — MB-M2C-002

Status: **READY FOR VERIFICATION**, not integration or live evidence. M2c-1
was accepted by the orchestrator and checkpointed at `9ee53fd`; its earlier
submission status above is historical.

`normalize_response(*, status, headers, body, body_complete, requested_model,
output_token_limit, known_secret, aliases=None) -> ResponseNormalization` is
pure: no I/O, clock, transport, credential loading or dependency calls. Headers
use `TransportOutcome.headers`' sequence of string pairs; the body is bytes.
The caller supplies trusted request configuration and frozen aliases, and an
opaque nonempty known-secret byte value which is never stored in the result.
The frozen, repr-hidden result contains existing `NormalizedBlock` or
`AdapterFailure`, `IdentityObservation`, `TokenUsage`, `CostRecord`, `CostBasis`,
closed-enum findings, filtered `ResponseHeader`s and `withhold_body`.
`reasoning_only` is derived from OUTPUT_LIMITED, empty retained content and
reported reasoning tokens >0; it adds no persistent schema field.

Response decisions implementing the frozen reference:

- Strict Decimal JSON parsing uses N7's existing loader, including all its
  safety limits and the existing success/error body caps. Rule 5 validates the
  required envelope after rules 2–4, preserving their explicit precedence.
  Missing content is invalid; null content is empty. Text-array parts join
  without a separator; any non-text/malformed part is a protocol error, never
  silently discarded candidate material. Malformed optional tool_calls/refusal
  or non-string non-null finish_reason is also a rule-5 error. Unknown safe
  finish tokens remain INDETERMINATE; unsafe tokens are not retained.
- Non-200 HTTP status wins even if the error body cannot be parsed. Other 5xx
  map to SERVER_ERROR; other unlisted statuses map to PROTOCOL_ERROR. Only
  `refusal` and `content_policy_violation` are recognized error_type values.
  Only the budget source explicitly named in the reference,
  `openrouter_in_flight_budget`, establishes BUDGET_LIMIT on 403; safe unknown
  sources are preserved but not inferred from names or message text. Budget
  evidence precedes refusal on 403. Provider diagnostics/flagged_input are
  never copied. Incomplete bodies produce INCOMPLETE_BODY (after containment).
- Invalid/missing token counts become unavailable with a finding; invalid
  parents also make their subsets unavailable. Total mismatch only adds a
  finding; completion above the requested limit remains reported. BYOK makes
  actual cost unavailable; malformed supplied is_byok also invalidates cost.
  Decimal zero's sign is removed without rounding to satisfy existing M1 money
  validation; valid zero stays reported. No estimate or billing reconciliation.
- Provider/model/id safety uses existing identity validators and alias comparison.
  Mismatch remains evidence, not failure. Reasoning presence/UTF-8 byte length
  prefers message.reasoning; otherwise sums reasoning.text detail bytes, without
  another complete reasoning copy. Unknown/encrypted details have no text length.
- N18 header bounds/allowlist apply. Retry-After integer seconds through 86400
  are retained; timezone-aware HTTP-date is retained verbatim with no numeric
  delay, because conversion needs a clock. Duplicate fields yield no numeric
  recommendation. No retry is performed; halt advice remains evidence only.
- N16 scans raw bytes, decoded keys/values, incoming header names/values,
  joined content before size dropping, and extracted evidence. On strict parse
  failure, JSON string-token decoding still detects escaped secrets without
  legitimizing malformed JSON. Exposure clears extracted response data and
  headers and returns SECRET_EXPOSURE/RESPONSE_BODY_WITHHELD/withhold_body=True.
  Key-pattern resemblance alone never rejects candidate answer content.
- Existing `answer_fields` enforces the actual 1 MiB UTF-8 boundary: oversized
  answers are absent/incomplete with ANSWER_TOO_LARGE, never truncated copies.

Fixtures cover response-side F01–F27 and F33–F36 with documented variants,
DOC/ADV labels and literal expected outcomes. F23 invalid UTF-8 uses a hex
representation decoded by tests; F36 is a documented compact template expanded
to an actual 1,048,577-byte answer before normalization. These are simulations,
not provider guarantees. No common schema/module was changed.

M2c-3 must map transport failures first, supply received status/headers/body and
known secret, translate NormalizedBlock to existing NormalizedInput fields, and
construct the full exchange/AdapterResult with actual timing, delivery, lengths
and fidelity. `withhold_body=True` requires discarding all original body/header
evidence. N16 outgoing/request/exchange publication containment remains its
responsibility, as do runtime_model UNAVAILABLE evidence and any final record
size enforcement. F28–F32, full-record F37 and invocation/integration remain
deferred; `invoke()` is still the untouched stub. No API call was made.

### M2c-3 invocation integration — MB-M2C-003

Status: **READY FOR VERIFICATION**; not acceptance, live evidence or independent
M2d verification. M2c-2 was accepted and checkpointed by the orchestrator at
`30cb1be`. This subsection supersedes the earlier staged stub/deferred hand-off
descriptions: `OpenRouterAdapter.invoke(request: ModelRequest) -> AdapterResult`
now integrates request preparation, credential acquisition, one transport send,
response normalization and canonical exchange construction. M5 still owns all
publication; no adapter imports trial/storage or mutates results.

**Ordering and local failures.** `prepare_request` runs first, with no credential,
transport, clock or identifier access on rejection. Invalid configuration and
oversized requests raise the existing fixed `ConfigurationRejectedError` /
`RequestTooLargeError` (CONFIGURATION_REJECTED / REQUEST_TOO_LARGE); no exchange
is fabricated for an invalid/unrepresentable request. This follows the existing
validation/SimulatedAdapter raising precedent and preserves prepare_request's
interface. These are local pre-send failures, not observations of provider
delivery or charge. CredentialUnavailableError / CredentialFormatError instead
produce CREDENTIAL_UNAVAILABLE / NOT_SENT, ABSENT response and a valid prepared
request exchange without diagnostics from the credential failure. CredentialError
is caught at its stable shared base, including both named leaf failures and
recreated leaf identities after a credential-module reload. No send occurs.
Credential unavailability advises halt; final policy remains with M5.

The injected credential source may be a loader or structural AuthorizationSource.
Invocation reads/validates its Bearer token once and constructs a local immutable
BearerCredential snapshot for transport, preventing accessor changes between
containment and send. No token is retained on the adapter, in results or logs.
Malformed name/header/token bytes are credential-format failures. Arbitrary
dependency/programming failures escape only as fixed sanitized RecordError;
KeyboardInterrupt/SystemExit/GeneratorExit preserve their cancellation kinds
with fixed diagnostics. Exceptions are raised outside handlers, with cause and
even ambient caller context cleared. This does not promise debugger-local memory
erasure or secrecy against trusted Python introspection.

**Outgoing containment.** After acquiring the credential and before sending,
scan raw outgoing bytes, non-secret headers, decoded request/prompt and requested
configuration evidence. Any exact known-secret hit raises CONFIGURATION_REJECTED
without sending or returning unsafe request bytes. Request evidence cannot
represent body withholding, and sending a key as model content would be unsafe;
refusal is preferable to inventing redacted evidence. Authorization remains only
in the ephemeral transport argument, never the request group. There is at most
one `send`, no retry, redirect follow, extra request or credential reload.

**Transport mapping and fidelity.** Every transport failure category maps by
its existing closed-enum value. Charge status is preserved: NOT_SENT iff the
transport state is NOT_SENT; SENT/UNCERTAIN map to UNKNOWN for transport failures,
never REPORTED. As already decided in **Transport send provenance** above
(the paragraph beginning “Transport send provenance is NOT_SENT”), no send-state
field is added to the exchange/result. The SENT/UNCERTAIN distinction is an
accepted, architecture-sanctioned information loss. M5/M6 must not infer that
distinction from UNKNOWN charge status; preserving it for future retry/charge
policy requires a versioned schema change.

No status or received bytes are invented for NOT_SENT. Status-less empty failure
responses are ABSENT; complete observed bodies are EXACT; incomplete bodies
with an observed status retain their prefix as TRUNCATED (including an empty
prefix rejected before body reading), plus RESPONSE_BODY_TRUNCATED. received_len
always comes from transport, not retained length or advertised Content-Length.
Transport SECRET_EXPOSURE becomes WITHHELD/body None, no response headers or
answer, RESPONSE_BODY_WITHHELD and the original observed length. Failed/partial
bodies also undergo raw/decoded/invalid-JSON-string/header containment before
retention; no partial answer/accounting is normalized. Safe N18 headers and
Retry-After are retained on failures; CA_ENVIRONMENT_OVERRIDE is merged on all
paths. Successful transport invokes M2c-2 normalization with token bytes and
frozen aliases; its withholding signal takes precedence over retention.

**Timing and result.** Injected adapter monotonic/wall clocks bracket credential
and transport work after preparation. Real elapsed is monotonic MEASURED
nanoseconds, independent of wall-clock jumps; transport phase offsets are rebased
by the observed pre-send offset. Normalization/serialization are outside this
timing window. Simulated transport uses its explicitly scripted elapsed/phases,
adapter-injected wall timestamps, SIMULATED_TIMING and elapsed UNAVAILABLE with
the existing simulated-run reason; fixture durations are never API performance.
Credential failure without transport uses actual injected monotonic timing.
The injected identifier is consumed only when building an exchange.
`AdapterResult.from_exchange` derives/validates all duplicate fields; its existing
runtime_model helper returns UNAVAILABLE with the exchange hash in the reason.

**Publication barrier and A5.** build_exchange/dump_exchange enforce actual
canonical serialized size ≤16 MiB. Final bytes and decoded record fields are
scanned again before AdapterResult construction. A hit or serialization failure
fails closed through the fixed sanitized invocation error, returning no unsafe
record (no attempt to fabricate a safe transcript after sending). M5 must treat
that raised error as infrastructure failure, not success or a candidate response.
Tests serialize exact 1 MiB request / 4 MiB response / 1 MiB answer payloads,
maximizing answer escapes within the shared raw-response budget. Observed record
sizes: **11,187,666 bytes** for prompt-heavy requests and **13,284,413 bytes**
for routing-heavy requests with duplicated parameters/routing. No valid input
exceeding 16 MiB was found within these bounds; the existing helper's lowered
size seam additionally tests fail-closed over-budget behavior, not a claim of
an actual valid over-budget case or an exhaustive global maximum proof.

F28–F32 descriptors cover oversize length/chunk, truncation, encoding refusal,
redirects and stalled transport outcomes. These are ScriptedTransport outcomes,
not a second HTTP framing implementation; framing/real-loopback evidence remains
the existing M2b tests. F01–F27/F33–F36 are reused end to end, F37 expands the
actual payload budgets, and F38 rejects before all dependencies. New tests also
cover every transport category × all three send states, credential failures,
outgoing/final-record containment, sanitized exceptions/cancellation, measured/
simulated timing, CA merging, byte-identical deterministic runs and strict round
trips. The single obsolete request-side invoke-stub test was changed only under
explicit additional authorization to assert dependency-free preparation.

No new schema/dependency, real credential access, external network, API request,
provider billing/identity verification or hard-deadline guarantee is introduced.
The existing User-Agent version coordination and conservative budget-source
vocabulary remain non-blocking M2d/LIVE review items. Independent M2d verification
and orchestrator acceptance remain pending.

#### MB-M2C-003 correction 1 — unterminated escaped-secret containment

Status: **READY FOR VERIFICATION**; M2c correction 1 pending re-verification.
The earlier implementation acceptance is recorded in the ledger; M2d found a
blocking N16 defect before independent acceptance. An escaped known secret in
an unterminated JSON string was retained as TRUNCATED evidence. Both independent
reproductions failed before correction. The invalid-JSON fallback matched only
complete quoted string tokens, so it never decoded an unterminated final token.
Malformed complete 200/error bodies had the same blind spot.

The fallback now uses a total, scan-only, whole-text JSON-escape decoder,
independent of quote/string boundaries. It decodes all simple JSON escapes and
mixed-case hexadecimal Unicode escapes, combines valid surrogate pairs, and
preserves lone surrogates for surrogatepass byte scanning. Unknown/incomplete
escapes remain verbatim; decoding is one pass, never recursively interpreting
its output. Invalid UTF-8 is replacement-decoded only for this additional scan;
raw bytes are still scanned. No decoder output is accepted as parsed JSON or
published in evidence; strict Decimal parsing remains the sole acceptance path.

A shared `_response_exposes_secret` barrier scans raw and leniently decoded
whole-body text, plus all incoming header names/values before filtering. Header
escape decoding is intentionally conservative containment, not a claim that
HTTP header values are JSON. Successful HTTP/error responses and every transport
failure use this barrier, including INCOMPLETE_BODY and RESPONSE_TOO_LARGE
prefixes. Status-less outcomes cannot contain body bytes under TransportOutcome
validation, but their headers use the same barrier. Transport SECRET_EXPOSURE
already has no retained body/headers and remains withheld. Existing parsed-value,
joined-answer and final-record scans remain in place.

Any hit requires SECRET_EXPOSURE, WITHHELD, no retained body/headers/answer and
the actual observed received length. Regressions cover unterminated strings,
Unicode escapes ending exactly at EOF, incomplete trailing escapes after a
complete encoded secret, mixed hex case, slash escapes, split escaped fragments,
surrogate pairs/lone surrogates, malformed/error/truncated/oversize outcomes and
status-less headers. Partial secrets are not completed by guesswork; answers
merely resembling key patterns remain permitted. The independent tester file
and conftest are unchanged; full verification results are recorded in the ledger.

## M4 design: restricted candidate-execution environment (approved; implemented M4a–M4g offline)

Approved plan: `docs/reports/M4-plan.md` (MB-M4-AUTH-001). Real-runtime
acceptance: self-test R01–R13 PASS (53/53) on 2026-12-20; see
`docs/reports/M4-implementation.md`.

### Modules and dependency direction

- `sandbox.py`: pure policy (limits, pin, CLI configuration, envelope
  framing, argv builders, refusal/unexecuted enums) and the process
  controller `invoke_cli`.
- `sandbox_runtime.py`: preflight P0–P6, `compare_container_config`,
  `SandboxSession` (run, recover, allowlisted diagnostics, harness-labelled
  create-only helper, verified removal). Imports `sandbox`, never the
  reverse.
- `sandbox_selftest.py`: user-run real-runtime acceptance suite
  (`python -m model_benchmarks.sandbox_selftest --execute`). Not imported by
  the harness.

### Isolation backend

- Dedicated Colima profile `mb-sandbox` (VM with no host mounts) and the
  Docker CLI addressed only through that profile's socket, with an exact
  environment (PATH, DOCKER_HOST, DOCKER_CONFIG pointing to an empty
  session-owned directory). The host environment is never inherited.
- Image `python:3.14.7-slim` linux/arm64, referenced by image ID with
  `--pull=never`; `IMAGE_ID`/`IMAGE_REPO_DIGEST` remain unset until the user
  supplies them, and preflight refuses with `IMAGE_PIN_UNSET` meanwhile.
- Container policy: no network, read-only root, `/tmp` tmpfs 64 MiB
  noexec, user 65534:65534, all capabilities dropped, no-new-privileges,
  private cgroup namespace, IPC none, 64 pids, 1 CPU, 256 MiB memory and
  swap, nofile 64, fsize 1 MiB, core 0, init, no healthcheck, no restart,
  no logging, workdir `/tmp`.
- I/O: length-prefixed canonical JSON envelope on stdin (program, payload,
  run_id; forbidden answer keys refused); stdout capped at 1 MiB, stderr
  at 256 KiB. Expected answers never enter the container.
- Timeouts: run 20 s, termination grace 5 s, preflight 30 s, CLI 10 s.

### Run lifecycle

1. Validate the envelope (no CLI call on refusal).
2. Full preflight before every run: pin; CLI paths; Colima profile running,
   aarch64, docker runtime; socket type and owner; VM mountinfo free of host
   shares; Docker info (linux/aarch64, seccomp not disabled); image
   identity; no leftover harness containers.
3. Create, inspect and compare with the policy; any mismatch refuses
   before start (`NETWORK_NOT_NONE` or `CONFIG_MISMATCH`).
4. Start attached with the envelope on stdin; on deadline, `docker kill`,
   then SIGTERM/SIGKILL of the client process group.
5. Post-run inspect, `rm -f`, and removal verified both by label and by an
   anchored name filter. Unverifiable removal poisons the session, stops
   the profile with `colima stop --force`, and raises
   `SandboxCleanupError`.
6. Outcome precedence: TIMEOUT, START_FAILED, CLIENT_DETACHED, OOM_KILLED,
   CLIENT_FAILED, NONZERO_EXIT, STDOUT_TRUNCATED, NO_RESULT,
   RESULT_UNPARSEABLE, COMPLETED. A result is returned only when
   COMPLETED; a missing or unparseable result is UNEXECUTED, never a pass.
7. Cleanup failure supersedes a pending ordinary exception (chained with
   `from`); KeyboardInterrupt/SystemExit propagate with a sanitized note.

### Self-test (M4g)

- Plan-only without `--execute` (exit 2, no subprocess, no files). With
  `--execute`: evidence in `results/sandbox-selftest/<UTC>-<run_id>/`
  (mode 0700, exclusive), one record per repetition plus `summary.json`,
  credential tripwire before and after redaction, home paths shown as `~`.
- Cases R01–R13: inventory, mounts, network, filesystem, identity, OOM,
  pids, deadline, output flood, I/O path, environment, inspect against
  the real daemon (including a never-started negative container), crash
  recovery without stopping the VM. Three repetitions each; R08 and R13
  ten.
- Exit codes: 0 all PASS; 1 any FAIL or cleanup failure; 3 NOT_RUN
  without FAIL (e.g. pin unset, preflight refused); 2 plan or usage error.

### Known limitations and unverified assumptions

- Not claimed: hard real-time timeout guarantees, VM-escape resistance,
  or authenticity of candidate results (M5).
- Absent must-be-empty inspect fields count as empty (deliberate); R12
  records the real shape.
- UNVERIFIED until the real self-test: `colima list --json` field names,
  socket path, `/mnt/lima-cidata` contents, inspect spellings for
  Healthcheck/SecurityOpt/RestartPolicy, `colima stop --force --profile`,
  Docker name-filter semantics, container interpreter path, the
  HOME/HOSTNAME environment allowance.
- Darwin zombie-group `EPERM` suppression assumes the supervised CLIs run
  as the invoking user and are not setuid.

### Real-runtime observations (Docker 29 / Colima 0.10.3)

- Docker 29 with the containerd image store reports the image ID as the
  multi-platform index digest (equal to the repo digest) and omits empty
  fields: image `Config.Entrypoint`/`Labels`; container
  `Config.ExposedPorts`, `HostConfig.Mounts`, `HostConfig.Sysctls`. Absent
  and null Entrypoint are treated alike; any non-null value refuses.
- Inspect spellings confirmed: `Config.Healthcheck.Test == ["NONE"]`,
  `HostConfig.SecurityOpt == ["no-new-privileges"]`,
  `HostConfig.RestartPolicy.Name == "no"`, Tmpfs and Ulimits as specified.
- Container environment: image variables plus `HOME=/nonexistent`,
  a 12-hex `HOSTNAME`, and `LC_CTYPE=C.UTF-8` (CPython PEP 538 coercion).
- The pids limit of 64 admits 62 probe children (tini and the interpreter
  take two). Probe errno values are reported by symbolic name because Linux
  and macOS numbers differ (EAGAIN 11 vs 35).
- After a harness crash the container keeps running and the orphaned Docker
  client exits once recovery removes the container; the VM stays running.
- The VM has no host mounts; `/mnt/lima-cidata` (iso9660, read-only) and
  the VM's own data disk are present.

## M5 candidate execution and external judgment

Approved under MB-M5-AUTH-001 (decisions D1–D9, `docs/reports/M5-plan.md`;
M5a decisions recorded in the ledger, 2026-12-19). M4 limits, container
policy, image and profile are unchanged.

### Components

| Module | Trust | Role |
|---|---|---|
| `b1_extract.py` | host | Parse the response; extract the module and tests; tamper scan; R10 facts. Never executes code. |
| `b1_runner_source.py` | container (trusted) | `RUNNER_SOURCE` (parent) and `CHILD_SOURCE` (shim) strings; the M4 `program`. |
| `b1_execute.py` | host | Build the payload, call `SandboxSession.run`, classify (D6), judge. |
| `b1_judge.py` | host | Outcome-set v1/v2 validation and verdicts (`docs/b1-acceptance.md` §11). |

`RUNNER_SHA256` = SHA-256 of `RUNNER_SOURCE.encode("utf-8")`:
- it is pinned as a constant in `b1_execute.py`, and a test asserts equality;
- any runner change updates the constant and the ledger, and requires a new
  container G5 run.

The runner never exits with status 3, which is reserved for M4 bootstrap
framing failures.

### Payload (M4 envelope `payload`)

    {"payload_type": "b1_runner_payload", "payload_version": 1,
     "benchmark_id": "b1", "revision": 1,
     "run_nonce": <32 lowercase hex, secrets.token_hex(16), new per run>,
     "runner_sha256": <64 hex>, "cases_sha256": <64 hex>,
     "limits": {"load_deadline_ms": 2000, "case_deadline_ms": 2000,
                "budget_ms": 16000, "max_spawns": 32,
                "reply_cap_bytes": 4096, "stderr_keep_bytes": 2048,
                "output_cap_bytes": 262144},
     "candidate_source": <str, at most 65536 UTF-8 bytes>,
     "cases": [{"case_id": str, "call_form": str, "args": [<typed value>]}]}

- `cases` come from `acceptance_cases.json` in file order. Typed values are as
  in `b1-acceptance.md` §7.
- `case_class` is not sent, and no expected-result key ever appears
  (`FORBIDDEN_PAYLOAD_KEYS`).
- The host checks `candidate_source` with `has_credential_value_pattern`
  before building the envelope (see the D6 table).

### Frames (parent and child)

- Frame format: an ASCII decimal length (1–7 digits, no leading zero), then
  `\n`, then exactly that many bytes of UTF-8 JSON (one object).
- Parsing is strict: duplicate keys, NaN and Infinity are rejected.
- Requests go from parent to child over the child's stdin:
  - `{"op": "load", "source": str}`
  - `{"op": "call", "call_form": "positional"|"keyword"|"default_n", "args": [...]}`
- Replies go from child to parent over the result pipe. Each is at most
  `reply_cap_bytes`.
  - Load phase: `{"kind": "ready"}` or
    `{"kind": "load_error", "exception_type": str≤200}`.
  - Call phase: `{"kind": "return", "value_type", "float_hex", "type_name"}`
    or `{"kind": "raise", "exception_type", "is_value_error",
    "is_overflow_error"}`, with the field rules of `b1-acceptance.md` §6.
- Any other kind, field set, size or header is a protocol violation.

### Child shim (`CHILD_SOURCE`)

- Started as `sys.executable -I -S -B -c CHILD_SOURCE <result_fd>`, with:
  - `stdin` = request pipe, `stdout=DEVNULL`, `stderr` = pipe;
  - `pass_fds=(result_fd,)`, `close_fds=True`, `start_new_session=True`;
  - `env={}`, `cwd="/tmp"`.
- Load:
  - creates module `solution`, registers it in `sys.modules`, and execs the
    source in it;
  - requires a callable top-level `nominal_to_effective_rate`;
  - replies `ready`, or `load_error` for any `BaseException`, with the
    qualified name truncated to 200 characters.
- Call:
  - decodes the typed args: float.fromhex, int(dec), bool, None, str, Decimal,
    Fraction(int, int), complex(fromhex, fromhex);
  - calls the function according to `call_form`;
  - on a return, `value_type` is "float" iff `type(v) is float`;
  - on a `BaseException`, reports the qualified name and the two `isinstance`
    flags.
- The shim never sees a case_id, case class or expected value.

### Parent runner (`RUNNER_SOURCE`)

1. Record `t_start = time.monotonic()` and validate the payload. An invalid
   payload produces a refusal (`payload_invalid`).
2. Set SIGHUP, SIGINT, SIGQUIT, SIGTERM, SIGUSR1, SIGUSR2, SIGALRM, SIGVTALRM
   and SIGPROF to `SIG_IGN`. SIGCHLD stays at its default.
3. Harden the process through `ctypes.CDLL(None, use_errno=True)`:
   - `prctl(PR_SET_DUMPABLE=4, 0)`, then verify that
     `prctl(PR_GET_DUMPABLE=3) == 0`;
   - `prctl(PR_SET_CHILD_SUBREAPER=36, 1)`, then verify with
     `PR_GET_CHILD_SUBREAPER=37`.

   Any failure, including an unimportable `ctypes`, produces a refusal
   (`hardening_failed`) before any child exists.
4. Spawn and load the candidate. The deadline is
   `min(t0 + load_deadline, budget_end)`, where `t0` is taken before `Popen`.
5. For each case, in order:
   - If `monotonic() >= budget_end`, this case and all remaining cases become
     `not_executed_budget`.
   - Otherwise take `t0` **before** writing the request; the deadline is
     `min(t0 + case_deadline, budget_end)`.
   - Writes and reads are non-blocking under `select` with the remaining time.
     Child stderr is drained in the same loop.
   - After **every** read, if `monotonic() > deadline` the case is `timeout`,
     even if a complete frame arrived.
   - An accepted frame records `elapsed_ms`.
   - Bytes beyond the frame, or bytes readable immediately afterwards, make the
     case `protocol_violation` (`extra_frame`).
6. After a `timeout`, `crash` or `protocol_violation`:
   - kill the descendant tree;
   - never retry the case;
   - respawn for the next case if `spawns < max_spawns` and budget remains.

   If the load fails, every remaining case gets the load failure kind
   (`crash`, `timeout` or `protocol_violation`, phase `load`), and there is no
   further respawn.
7. To kill the descendant tree:
   - `killpg(child_pgid, SIGKILL)`, then wait for the child for at most 1 s;
   - then, for at most 500 ms, scan `/proc/*/stat` for processes whose ppid is
     the runner, SIGKILL them, and reap with `waitpid(-1, WNOHANG)`;
   - count the kills in diagnostics.
8. Emit the outcome-set v2 (`b1-acceptance.md` §11.2):
   - serialize as `json.dumps(sort_keys=True, separators=(",", ":"),
     ensure_ascii=False, allow_nan=False)` in UTF-8, which gives the same bytes
     as `jsonio.dumps_canonical`;
   - if the result exceeds `output_cap_bytes`, drop `diagnostics.notes`, then
     `stderr_head`;
   - write once to fd 1 and exit 0. Only the parent writes fd 1.

Refusal record (written only before any child is spawned):

    {"record_type": "b1_runner_refusal", "schema_version": 1,
     "run_nonce": str, "reason": "payload_invalid"|"hardening_failed"}

### Host controller flow (`b1_execute.py`)

1. Load the r1 assets with the runtime manifest-hash check
   (`b1-acceptance.md` §11.4). Verify the assignment hash. Verify that a
   container G5 run is recorded for the current image ID and `RUNNER_SHA256`
   (§11.8).
2. Extract (§11.6). If there is no code, call `record_no_code` and stop.
3. Run the tamper scan and determine the R9 status (§11.7). Store the report.
4. Check the candidate source for credential-like patterns (see the D6 table).
5. Build the payload with a fresh nonce, then call
   `SandboxSession.run(SandboxEnvelope(new_run_id(), RUNNER_SOURCE, payload))`.
6. Classify the run with the D6 table. For valid v2 records, call
   `judge(raw_stdout_bytes, cases, expected, run_nonce=..., runner_sha256=...)`.
7. Apply the R9 policy (§11.7), record the results (record mapping below) and
   close the trial (D5).
8. Any infrastructure-class outcome halts the series. M5 makes no automatic
   reruns.

### D6 classification

| Observation | Outcome | Record | Finding code | Halt |
|---|---|---|---|---|
| Credential-like string in candidate source (pre-check) | NOT_EVALUATED, review hold; not executed | `record_harness_error` | `candidate_credential_pattern` | no |
| `SandboxRefusedError` (any `RefusalReason`) | NOT_EVALUATED | `record_harness_error` | `sandbox_refused:<reason>` | yes |
| `SandboxCleanupError` or any other exception | NOT_EVALUATED | `record_harness_error` | `sandbox_error` | yes |
| UNEXECUTED `start_failed` / `client_detached` / `client_failed` | NOT_EVALUATED | `record_harness_error` | `sandbox_<reason>` | yes |
| UNEXECUTED `nonzero_exit` with exit code 3 (bootstrap framing) | NOT_EVALUATED | `record_harness_error` | `sandbox_bootstrap` | yes |
| UNEXECUTED `timeout` (run limit) | FAIL | verification | `runner_disrupted` | no |
| UNEXECUTED `oom_killed` | FAIL | verification | `memory_limit` | no |
| UNEXECUTED `nonzero_exit` (other), `stdout_truncated`, `no_result`, `result_unparseable` | FAIL | verification | `runner_disrupted` | no |
| COMPLETED refusal record with a matching nonce | NOT_EVALUATED | `record_harness_error` | `runner_refused:<reason>` | yes |
| COMPLETED but bytes non-canonical, invalid v2, wrong nonce, runner hash or cases hash, or a refusal with a wrong nonce | FAIL | verification | `runner_disrupted` | no |
| COMPLETED valid v2 | judge verdict (PASS or FAIL), then the R9 policy | verification | — | no |

A FAIL without per-case results uses `VerificationResult(total=142, passed=0,
failed=0, unexecuted=142, outcome=FAIL, evidence=<judge report>,
blocking_defects=(Finding(code, ...),))`. M5e confirms the exact field
constraints against `schema.py`.

### Record and artifact mapping (trial SCHEMA_VERSION 1)

| Item | Mechanism |
|---|---|
| Response (recorded or synthetic) | `record_response`, `RAW_RESPONSE` |
| Extracted module | `record_candidate`, `CANDIDATE_CODE` (`text/x-python`) |
| Candidate tests; extraction and scan report (`b1_extraction_report` v1) | `OTHER` |
| Judge report (`b1_judge_report` v1): run_id, envelope SHA, runner SHA, D6 class, outcome-set SHA, per-case case_id/verdict/reason/d, counts, judge and outcome-set versions, manifest SHA, `review_required` | `TEST_EVIDENCE`; the `VerificationResult.evidence` |
| Raw runner stdout | `TEST_EVIDENCE` if the attempt accepts more artifacts, otherwise `OTHER`; M5f confirms in `trial.py` |
| Image ID, Colima/Docker versions, `RUNNER_SHA256`, judge version | `EnvironmentInfo.tools` |
| Run wall-clock time | `record_measurements`; tokens and cost are `unavailable`, reason `recorded_response` |
| Closure | D5: `recover_interrupted` → ABORTED → INCOMPLETE_EVALUATION; `first_attempt_success` carries the result |

Expected values, runner diagnostics and raw candidate output never appear in
any material given to a candidate.

### Residual risk

- Judged properties are black-box per-case outcomes. Any spoof inside the
  child has an honest equivalent with the same judged result, so tampering
  yields no false PASS, **provided that**:
  - (1) monotonic deadlines are rechecked after every read;
  - (2) only the parent assigns the kinds other than return and raise;
  - `PR_SET_DUMPABLE=0` prevents the child from reading the parent's memory or
    writing to its fds.
    - Scope (advisor audit N1, 2026-12-22): `PR_SET_DUMPABLE=0` is applied
      only to the runner process. PID 1 (Docker `--init`, docker-init) runs
      under the same uid and is not hardened, so a candidate might reach the
      shared container stdout through `/proc/1/fd/1`. This path is untested
      and is accepted as a same-uid residual. Its bounded effect: a forged
      record lacks the parent-held nonce and the parent always appends its own
      envelope, so the worst outcome is `runner_disrupted` FAIL of the
      candidate's own trial, never a false PASS or a halt.
- Time is the only judged property that has no honest equivalent. It is
  protected by (1) and by the host run limit; D6 makes exceeding that limit a
  FAIL.
- A same-uid child can still signal the runner or `--init`. The result is
  always FAIL (`runner_disrupted`).
- R9 compliance can only mean "no evidence of violation". The tamper scan is
  advisory and can be evaded.
- **Fallback.** If M5h shows that the `/proc` or signal protections fail, run
  the child under a separate uid. This requires:
  - a root runner with `--cap-add SETUID --cap-add SETGID --cap-add KILL` and
    `--user 0:0`;
  - an updated inspect comparison and M4 self-test;
  - new user approval.

## M6 controlled correction workflow and cost measurement

Approved under MB-M6-AUTH-001 (decisions D1–D11, `docs/reports/M6-plan.md`,
user approval 2026-12-22). M4 limits, container policy, image, profile and
`RUNNER_SOURCE` are unchanged, so recorded G5 stays valid. Fully offline: only
recorded, synthetic or scripted-simulated responses are used.

### Decisions (binding)

| ID | Decision |
|---|---|
| D1 | L2 feedback. Public requirement groups G1–G8 with failed counts and distinct failure kinds, from closed vocabularies, rendered by a pure function. Policy file `benchmarks/b1/r1/correction-feedback.md` pinned as `B1_R1_FEEDBACK_SHA256`. Mapping and forbidden content are in `b1-acceptance.md` §12. |
| D2 | A correction request is a continued conversation: `[user: assignment, assistant: answer 0, user: feedback 1, (assistant: answer 1, user: feedback 2)]`. No system prompt. Prior answers are the exact normalized answer; reasoning is never re-sent. A null answer becomes P01 and an answer over 262144 bytes becomes P02. Every turn is secret-scanned before sending. The 1 MiB request limit is unchanged. **Amends M2 D1** for correction requests only; initial requests stay byte-identical. |
| D3 | Attempt PASS (including with a review hold) → trial PASSED. Candidate FAIL (judged FAIL, no code, R9 violation, `runner_disrupted`, `memory_limit`, D4 class) → correction if k < 2, otherwise FAILED. Harness error or NOT_EVALUATED → ABORTED (INFRASTRUCTURE_FAILURE); earlier attempts and first-attempt success are kept; halt per D6. A credential-like candidate source → ABORTED, NOT_EVALUATED, review hold, no correction or rerun. M5 pilot closure is not used. The trial review hold is set if any attempt is flagged. |
| D4 | `empty_answer`, `output_limited` (never treated as code, A5), `filtered`, `refusal` and `unexpected_tool_calls` are candidate FAILs that consume a correction (no-code code `response_<class>`). `indeterminate` is a harness error (N12). Output limits are frozen per experiment. |
| D5 | A harness-error rerun is a new operator-initiated trial starting at attempt 0. At most 2 reruns per slot; after that the slot is unrunnable and escalated. Tokens and cost of aborted trials are reported as harness overhead. M7 reports abort counts per model. |
| D6 | Per attempt: `actual` = REPORTED or UNAVAILABLE (reported 0 stays REPORTED 0). `estimated` = exact Decimal from a frozen pricing file, or UNAVAILABLE. Totals per attempt, per trial and to first PASS: UNAVAILABLE if any part is unavailable, with an optional labelled `known_partial_sum`. Budget guard for later live use: an unavailable-cost attempt is charged at its worst case. |
| D7 | Reconciliation records `cost_reconciliation` v1 go in append-only `results/cost-reconciliation/`, never inside trials. Status is `equal`/`differs`/`unavailable` with an exact difference. The label is "provider-reconciled", not "billed". Offline parser and fixtures only. |
| D8 | Trial `SCHEMA_VERSION` 1 unchanged. `b1_trial_artifacts` manifest v2 (per-attempt entries; `response_form` `text` or `exchange`); v1 still readable. New record types `b1_correction_feedback` v1 and `cost_reconciliation` v1. Exchange `/2` only if M6c shows `/1` cannot carry the conversation hash. `environment.tools` records `b1_correction_protocol=b1_correction_v1` and `b1_feedback_sha256`. Benchmark fingerprint and r1 hidden files unchanged. |
| D9 | Candidate pytest tests are not executed; `tests_present` stays a rubric fact. |
| D10 | No live calls. A live correction and reconciliation pilot needs MB-M6-LIVE-001 (model, budget cap, outer supervisor, credential handling). |
| D11 | Carry-overs in M6b: N4 explicit raise; `harness_git_commit` and `harness_git_tree_state` in `environment.tools`; N3 load-time hidden-asset vocabulary check (`JUDGE_VERSION` stays 2; `_verdict` hardening and version 3 deferred to the M8 freeze). The review-record schema stays in M7; M6 produces no publication, report or comparison output. N5 unchanged: replay checks consistency, not freshness. |

### Modules

| Module | Role |
|---|---|
| `b1_feedback.py` | Pure feedback builder and renderer; policy-hash check. |
| `costing.py` | Pricing loader and validator; exact estimates; totals; budget guard; reconciliation schema and offline parser. |
| `b1_correction.py` | Controller: adapter → extract → execute → judge → feedback, attempts 0–2, D3/D4, manifest v2. Depends only on the `ModelAdapter` protocol. |
| `provenance.py` | Harness commit and tree state: fixed-argument git, no shell, timeout, scrubbed environment. |

### Pricing: M6/M8 split

M6 builds the estimate mechanism and the pricing-file format (below). M8
freezes the actual pricing file(s) used in comparative trials. Prices are
supplied or approved by the user from public pages. Agents may read public
pages but make no API calls.

### Pricing file format (`benchmarks/pricing/<pricing_id>.json`, schema v1)

The file is strict canonical JSON. Its bytes must equal
`jsonio.dumps_pretty(loads_strict(bytes))`. Duplicate keys, unknown or
missing fields, and JSON numbers in price fields are rejected.

Top level:

| Field | Type and rule |
|---|---|
| `record_type` | `"pricing_reference"` |
| `schema_version` | `1` |
| `pricing_id` | `^[a-z0-9][a-z0-9._-]{0,59}-v[1-9][0-9]{0,2}$`; the file name must be `<pricing_id>.json` |
| `version` | int ≥ 1, equal to the `-v<N>` suffix |
| `currency` | `"USD"` |
| `unit` | `"per_million_tokens"` |
| `retrieved_at` | `jsonio` UTC timestamp, `YYYY-MM-DDTHH:MM:SS.ffffffZ` |
| `source_url` | `https://` URL, ≤ 2048 chars, no credentials or query secrets |
| `entries` | non-empty list sorted by (adapter, requested_model, routed_provider); the key triple must be unique |

Each entry:

| Field | Type and rule |
|---|---|
| `adapter` | adapter id, for example `"openrouter"` (`OpenRouterAdapter.adapter_id`) |
| `requested_model` | exact requested model slug |
| `routed_provider` | exact provider name as reported in the exchange identity |
| `input`, `output` | price string |
| `cache_read` | price string or `null` |
| `source_url` | as above; may differ from the top-level URL |

**Price string.** `^(0|[1-9][0-9]{0,5})(\.[0-9]{1,12})?$`:
- no sign, exponent, whitespace or leading zeros;
- at most 6 integer and 12 fractional digits;
- decoded with `jsonio.decode_decimal`.

"0" is allowed and gives ESTIMATED 0.

**Matching.** The entry must match (adapter, requested model, reported
provider) exactly. If the reported provider is unavailable or no entry
matches, the estimate is UNAVAILABLE with a reason. There is no fallback to
another entry.

**Formula.** estimate = ((input − cached) × p_in + cached × p_cache +
output × p_out) / 10^6.
- Computed in a local Decimal context with precision ≥ 60 and `Inexact`
  trapped.
- Stored without rounding; at most 18 fractional digits by construction.
- Reasoning tokens are part of output and are not added again.
- UNAVAILABLE if any token count is unavailable, or if cached > 0 and
  `cache_read` is null.

**Reference.** `CostRecord.pricing_reference` =
`"<pricing_id>@sha256:<64 lowercase hex of the exact file bytes>"`. Loading
verifies the hash. A referenced file is immutable; a price change needs a new
`version` and `pricing_id`.
