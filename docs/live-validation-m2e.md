# Controlled M2e live validation

## Purpose and scope

M2e only: one explicitly authorized OpenRouter exchange at a time, at most
three attempts across restarts. This is neither a benchmark campaign nor the
permanent M5 controller. Responses are inert evidence, never executed.
Normal application startup and module import do not invoke either entry point.
Deterministic tests use only synthetic credentials and simulated transports;
they never call the production transport's `send` method.

## Commands and operational prerequisites

Run from the project root (the CLI checks `pyproject.toml` project name
`model-benchmarks`). The orchestrator must first approve Phase A findings,
offline verification, independent tester review and the verified local
checkpoint. Before live execution, verify branch/checkpoint, ignored results,
account strict ZDR settings, dedicated non-recurring $0.10 key cap and absence
of a prioritized Parasail BYOK key. Do not inspect credential contents in a
shell. Public information cannot establish account-specific BYOK absence.

```sh
git branch --show-current
git rev-parse HEAD
git check-ignore results/live-validation/m2e/probe
uv run --locked --no-sync --offline ruff format --check .
uv run --locked --no-sync --offline ruff check .
uv run --locked --no-sync --offline mypy
uv check --locked --no-sync --offline --ty-version 1.4.0
uv run --locked --no-sync --offline pytest -q
```

Plan only (nonzero exit, no credential access or network):

```sh
uv run --locked --no-sync --offline python -m model_benchmarks.live_validation --attempt 1
```

Authorized explicit invocation syntax for the runner:

```sh
uv run --locked --no-sync --offline python -m model_benchmarks.live_validation --execute-live --attempt 1
```

**For actual M2e execution, use the separate supervisor, not an unsupervised
runner.** The runner syntax above documents its entry point, not permission
to bypass supervision:

```sh
uv run --locked --no-sync --offline python -m model_benchmarks.live_supervisor --execute-live --attempt 1
```

Only following a recoverable outcome and a new, explicit orchestrator decision:

```sh
uv run --locked --no-sync --offline python -m model_benchmarks.live_supervisor --execute-live --attempt 2 --assessment-file /absolute/path/to/orchestrator-assessment.txt
```

Attempt 3 uses the same syntax with `--attempt 3` and its own assessment.
Assessments must be nonempty UTF-8, at most 8 KiB, without credential patterns.
The full text and SHA-256 are preserved. No automatic retry or resend exists.
The environment must not contain `SSL_CERT_FILE`, `SSL_CERT_DIR`,
`SSLKEYLOGFILE`, `HTTPS_PROXY`, `HTTP_PROXY` or `ALL_PROXY` (case insensitive,
even empty values are refused). The transport ignores proxy configuration,
but this runner additionally refuses it for clarity. Never export a key.

## Frozen configuration

- Requested model: `mistralai/mistral-small-3.2-24b-instruct`; the adapter's
  approved-model set contains only this identifier.
- Predeclared reported-model alias:
  `mistralai/mistral-small-3.2-24b-instruct-2506`.
- Reported provider must be exactly `Parasail` (case sensitive).
- Routing: `only: ["parasail/bf16"]`, `allow_fallbacks: false`,
  `require_parameters: true`, `data_collection: "deny"`, `zdr: true`.
- Exactly one user message: `Reply with exactly: OK`.
- `max_completion_tokens: 16`, `temperature: 0`, `stream: false`.
- No system message, tools, plugins or reasoning controls.
- Credential: the explicit dedicated path `~/.secrets/openrouter-m2e`,
  expanded to an absolute path only on explicit invocation and passed to the
  accepted credential loader. Never passed through environment or argv.
- Results: `results/live-validation/m2e/` under the checked project root.

The accepted `ModelConfiguration`/`ModelRequest` preparation path builds the
request. Before credential access, a self-check compares the prepared body's
canonical bytes with exactly the frozen fields above. Production uses
`RestrictedHTTPSTransport()` and the accepted adapter, without modifications.

## Execution order and durable state

1. Require explicit execution; check project root and environment.
2. Build and self-check the frozen request without consulting credentials.
3. Initialize/check the exclusively owned result directory; acquire a
   nonblocking exclusive `fcntl.flock`, held for the entire run.
4. Check prior state, attempt number, stopping conditions, budget and assessment.
5. Load the credential through `load_bearer_credential`; loading failure
   consumes no attempt. Scan the assessment against that known secret too.
6. Exclusively create `attempt-N/`, fsync its parent, then exclusively write and
   fsync `pre-submission.json` and its directory **before** `adapter.invoke`.
7. Invoke exactly once. Strictly load, serialize with `dump_exchange`, verify
   canonical byte equality, scan safe evidence, exclusively publish and fsync
   `exchange.json`, and verify the published round-trip again.
8. Exclusively publish/fsync the outcome and conservative before/after budget.
   Print only a short fixed diagnostic; never print response text or headers.

Layout — **M2e operational evidence, not a new benchmark record contract**:

```text
results/live-validation/m2e/       # 0700, current owner
  owner.json                     # fixed owner marker, 0600
  lock                           # 0600; OS releases flock on death
  attempt-1/                     # 0700; empty still consumes allowance
    pre-submission.json          # 0600; UTC start, fingerprint, assessment, budget
    exchange.json                # existing model_benchmarks.exchange/1 only
    outcome.json                 # criteria, identities, tokens, cost, stop, budget
    supervisor-termination.json  # only when outer termination occurred
    publication-failure.json    # best-effort stop marker on final publication error
  attempt-2/                     # only after assessment, same layout
  attempt-3/
```

Every JSON file uses the project canonical JSON utilities and exclusive
`O_CREAT|O_EXCL`; existing evidence is never overwritten or repaired. Unknown
entries, symlinks, hard-linked files, wrong ownership or permissions refuse
execution. Existing unmarked roots are never adopted. Ancestors are trusted
local project directories; symlink ancestors are refused. This is not a
defence against a hostile process running as the same user and rewriting
inodes concurrently. Do not manually edit, relocate or delete the state to
reset the allowance. A partial reservation, missing completed outcome,
supervisor/publication-failure record, corrupt evidence or verification
mismatch stops restart.
Recoverable prior outcomes are recomputed from strict exchange evidence.
Restart also reconstructs the complete Decimal budget chain from attempt 1:
each pre-submission `budget_before` and each outcome's `budget_before` and
`budget_after` must match the recomputed canonical values exactly. Changed
balances, authorizations, ceilings or decimal representations refuse restart.

Known secrets and recognizable credential patterns are scanned before writes,
including embedded patterns, decoded JSON strings, normalized answer and
decoded response body (not only its Base64 envelope). Unsafe evidence is
withheld; an outcome records a verification failure and charge unknown.
Filesystem failures can prevent outcome publication: the durable reservation
then blocks all subsequent attempts. If outcome bytes exist but final fsync
or reporting fails, a best-effort exclusive `publication-failure.json` stop
marker is attempted under the run lock; its mere presence blocks restart.
No software can guarantee durable evidence when the storage itself fails:
any exit-4 publication failure requires operator intervention, never retry
based only on apparently complete bytes. No unsafe diagnostic is saved.

## Success, budget and stopping

Each success item is `pass`, `fail` or `unavailable`; unavailable never means
zero. Success requires HTTP success, exact complete evidence, no adapter
failure, `COMPLETED`, normalized answer **exactly** `OK`, authorized reported
model/alias and exact provider, reported integer input/output token counts,
output at most 16, no inconsistent token total, valid exact reported Decimal
cost without BYOK, exchange/1 round-trip and safe publication, and no secret
exposure or CA override. Both main counts must be reported non-negative
integers (not booleans). Every supplied raw `total_tokens` must be an integer
equal to input plus output; supplied `cached_tokens` and `reasoning_tokens`
must be integers in 0..input and 0..output respectively. Validate raw counts
as well as normalized measurements so discarded invalid values cannot pass.
Any token finding blocks success and transient recovery, with one explicitly
approved Correction-1 exception: `TOKEN_ACCOUNTING_INVALID` may denote solely
absent optional total/cached/reasoning counts. It is tolerated only when some
optional count is absent and every supplied count is valid. Missing optional
counts remain unavailable, not fabricated zero. Recoverability requires the
same valid token accounting as success.
Generation identifier is retained when supplied; its absence is explicitly
unavailable and does not fail this conditional requirement.

Normalization is **only the accepted exchange normalizer**: text content is
retained, text parts concatenate in order; no extra stripping, case-folding or
punctuation removal. ` OK` and `OK\n` are not successes. Raw response and
normalized content remain in safe exchange evidence for review.

Authorization is Decimal `$0.10` total. Account each attempt at the exact
reported cost when valid and not BYOK; otherwise reserve Decimal `$0.01`.
Before each new attempt require remaining budget at least `$0.01`.
Decimal sums/subtractions use an isolated 200-digit context, sufficient for
three accepted monetary values (up to 64 integer and 64 fractional digits),
so caller context cannot round a near-boundary expenditure into permission.

Ceiling derivation using posted Parasail BF16 pricing: 1,000 prompt tokens at
$0.09/M plus 16 output tokens at $0.30/M = about **$0.0000948**. The $0.01
ceiling is over 100 times this amount. A more typical 20 input + 16 output
estimate is $0.0000066. These are conservative planning estimates, not hard
billing guarantees. Reported cost is not independently reconciled billing.

| Condition | Action |
| --- | --- |
| Full success | Stop, finished |
| Three existing attempt directories | Refuse further attempt |
| Prior success/stop, incomplete outcome, unknown unsuccessful charge, unsafe or corrupt evidence, insufficient budget | Stop/refuse |
| AUTH_FAILED, PERMISSION_DENIED, CREDIT_LIMIT, BUDGET_LIMIT | Stop |
| TLS_FAILURE, any unexpected certificate/trust exception, CA_ENVIRONMENT_OVERRIDE, SECRET_EXPOSURE | Stop |
| Model/provider mismatch | Stop |
| NOT_FOUND_OR_NO_ROUTE, REQUEST_REJECTED | Stop; possible privacy/parameter routing conflict |
| Missing/invalid cost or is_byok=true | Stop; account ceiling, never claim success |
| RATE_LIMITED, PROVIDER_UNAVAILABLE, SERVER_ERROR, UPSTREAM_TIMEOUT | Only potentially recoverable with non-UNKNOWN charge, valid reported cost and token accounting, no halt advice, mismatch or safety finding; fresh assessment still mandatory |
| Any other failure, incomplete success criterion, unexpected exception or verification failure | Stop |

Local `ConfigurationRejectedError` and `RequestTooLargeError` arise before
send in the accepted adapter: record `not_sent`, stop, conservatively account
the ceiling anyway. Other raised errors record charge `unknown` and stop.
No response is fabricated if invoke raises; exchange evidence is unavailable.

Exit codes: **0** success; **2** refused before consuming an attempt;
**3** consumed, unsuccessful, assessment potentially permissible;
**4** consumed, unsuccessful, stop required; **5** supervisor termination.

## Outer supervision and limitations

The supervisor starts `[sys.executable, "-m",
"model_benchmarks.live_validation", ...same arguments]` in a new session,
with stdin disconnected and environment inherited unchanged. Its wait bound
is derived from `TransportLimits().deadline_target_s` (600 seconds) plus
`watchdog_grace_s` (2 seconds) plus 28 seconds startup/publication margin:
**630 seconds**. At expiry it sends SIGTERM to the process group, waits up to
5 seconds, sends SIGKILL to remaining group members even if the leader already
exited, and reaps the child. Before spawning, the supervisor installs handlers
for SIGTERM, SIGINT and SIGHUP. These enter the same cleanup and unknown-charge
stop path; a signal during the Popen handle handoff is deferred until the child
handle is acquired. Further catchable signals are ignored during cleanup so
they cannot abort escalation, reaping or evidence publication. Previous
handlers are restored afterwards, including after spawn failure. These
handlers require supervision on the main thread. Thus the
nominal outer termination window is
630 + up to 5 seconds plus OS signaling/reaping/publication overhead, not an
assertion that every host scheduling or filesystem operation is bounded.

When an attempt directory exists, exclusively write its
`supervisor-termination.json` with `potentially charged / unknown` and stop
required. If no reservation exists, print the sanitized notice only: **no
root-level termination record is allowed**. Failure to publish that record
does not permit retry; preserve partial state and escalate. No retry occurs.
SIGKILL of the supervisor itself cannot be handled. In that case the operator
must manually terminate the dedicated child's process group (SIGTERM followed
by SIGKILL if necessary). The durable attempt reservation still blocks retry
when no completed outcome exists; never assume that killing the supervisor
also killed its child or cancelled a provider charge.

The **transport deadline is a target, not a hard return bound**. This separate
M2e supervisor supplies process-group termination for the dedicated operation;
it is not the permanent M5 controller. Provider-reported identity does not
independently verify actual runtime identity, HTTPS does not independently
establish provider retention compliance, and the account/key cap is not a
guaranteed hard billing ceiling. Account-specific BYOK remains an operator
check; `usage.is_byok=true` is a mandatory stop, not a billing-cap guarantee.

Deferred M5 requirement (verbatim):

Before unattended comparative benchmark campaigns, establish independently enforceable outer execution deadlines and safe recovery for provider invocations.

## Phase A public preflight (2026-12-17T03:08–03:20Z)

The following are **orchestrator-recorded findings**, not new retrievals by
the Phase B implementation agent:

- GET <https://openrouter.ai/api/v1/models/mistralai/mistral-small-3.2-24b-instruct/endpoints>
  (retrieved 2026-12-17T03:09Z): model available; endpoint tag
  `parasail/bf16`, provider_name `Parasail`, name
  `Parasail | mistralai/mistral-small-3.2-24b-instruct-2506`, quantization
  `bf16`, status 0, context 131072, max_completion_tokens 32768, pricing
  prompt 0.00000009/token ($0.09/M), completion 0.0000003/token ($0.30/M),
  input_cache_read 0.00000005; supported_parameters include `max_tokens`
  and `temperature`.
- GET <https://openrouter.ai/api/v1/endpoints/zdr> (retrieved
  2026-12-17T03:09Z; 1133 entries): the `parasail/bf16` entry for this model
  is present with `safety_retention: false` (strict ZDR, not Safety Retention).
- <https://openrouter.ai/docs/api/reference/parameters> and
  <https://openrouter.ai/docs/api/api-reference/chat/send-chat-completion-request>:
  `max_completion_tokens` is an accepted request field; `max_tokens` is
  documented as “deprecated, use max_completion_tokens” and “shares max_tokens
  semantics”; “some providers enforce a minimum of 16”. The catalog's
  `max_tokens` label denotes the same output-limit capability — no
  contradiction; residual uncertainty: the catalog does not list
  `max_completion_tokens` by name, mitigated by `require_parameters` semantics
  being evaluated by OpenRouter on its own canonical parameter.
- <https://openrouter.ai/docs/guides/routing/provider-selection>:
  `require_parameters` (default false), when true, routes only to providers
  supporting all parameters; `allow_fallbacks`; `data_collection: "deny"`;
  `zdr` boolean; `only` = provider slugs. Endpoint-specific slugs such as
  `parasail/bf16` are supported (“Targeting Specific Provider Endpoints”).
  Slug matches the adapter's `provider.only` pattern.
- <https://openrouter.ai/docs/guides/features/zdr> and
  <https://openrouter.ai/docs/guides/privacy/provider-logging>: request-level
  `zdr` is OR'ed with account settings; account “ZDR only” excludes Safety
  Retention; implicit in-memory prompt caching is not considered retention
  (`parasail/bf16` supports_implicit_caching true — noted).
- <https://openrouter.ai/docs/guides/overview/auth/byok> and
  <https://openrouter.ai/docs/guides/routing/private-endpoints>: a prioritized
  BYOK key for a named provider is tried before shared capacity; BYOK spend is
  billed by the provider (5% fee on OpenRouter credits) and could sit outside
  the key credit cap; private endpoints are an Enterprise add-on and `only`
  restricts them. Absence of a Parasail BYOK key on the account cannot be
  verified from public data; mitigation: responses report `usage.is_byok`;
  the adapter marks `is_byok=true` as `COST_EXCLUDES_UPSTREAM` with cost
  unavailable, which this runner treats as not-successful and stop_required.
- <https://openrouter.ai/docs/api/reference/limits>: per-key credit caps
  return 402 (`limit_source` metadata); key's own limit once spent can produce
  403 budget errors.
- Conservative estimate: approximately 20 prompt + at most 16 output tokens
  costs about $0.0000066 per attempt; well below $0.10.
