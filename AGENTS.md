# Model Benchmarks — Project Instructions

## Project objective

Develop a reusable, reproducible benchmark harness for
evaluating AI coding models in an OpenCode multi-agent
development architecture.

The principal objective is to identify reliable and
economical models for routine Python implementation.

Follow the applicable global AGENTS.md instructions.

## Environment

- Python 3.14.7, managed by uv.
- Use uv for dependency and environment management.
- Use the Python standard library where practical.
- Use pytest for automated verification.
- Use Polars for tabular analysis when needed.
- Consider DuckDB when persistent analytical queries
  justify its introduction.
- Do not introduce dependencies without authorization.

## Benchmark categories

- B1: Standalone numerical code generation.
- B2: Diagnosis and correction of existing defects.
- B3: Bounded feature implementation.
- B4: Correction using standardized failure evidence.

Implement and validate B1 before expanding to B2-B4.

## Approved architectural decisions

The binding architecture is documented in `docs/architecture.md`.

- Use a direct model API adapter first, initially targeting OpenRouter;
  defer the OpenCode adapter to M9.
- Give candidates assignment text only, with no host tools or hidden
  acceptance tests.
- Treat candidate responses as untrusted and never execute candidate code
  on the host.
- Use Colima and Docker CLI for approved isolation, with no host
  home-directory or repository mounts. Containers receive only necessary
  candidate artifacts and test inputs; expected answers never enter them.
- Require `ValueError` for invalid B1 inputs and `OverflowError` for
  numerical overflow.
- Permit at most two standardized correction rounds.
- Use the Python standard library for runtime dependencies initially.

## Configuration layering

- Global configuration defines roles, prompts, baseline permissions, providers
  and hard-deny policies. This project's `opencode.jsonc` pins a model for every
  agent and adds only narrow allowances.
- An agent without a pinned model silently inherits its parent session's model.
  Before delegating, the orchestrator confirms each target agent has a project
  model (`opencode --standalone debug agents`). If any agent lacks a model, it stops and reports.
- local-explorer is not used in this project.
- The global configuration controls provider access with `policies` (deny `*`,
  then allow `anthropic-direct`, `openai-direct`, `google-direct`,
  `openrouter-direct`, `lmstudio`, `omlx`). Project files may not add provider
  policies. OpenRouter Ergo routing is pinned to Amazon Bedrock with
  `allow_fallbacks: false`.
- Changes to either `opencode.jsonc` require user approval and are applied by an
  authorized coding agent, with a dated backup kept outside the repository.
- Approval triggers are those listed in `docs/Objective.md`; the standing
  development authorization below grants exceptions only within its stated
  scope.

## Experimental independence

- Use identical requirements and acceptance criteria
  for competing models within each benchmark.
- Freeze benchmark assignments and acceptance tests
  before conducting comparative trials.
- Do not permit candidate models to modify their
  independent acceptance tests.
- Do not expose hidden acceptance tests to candidates.
- Keep model-generated tests separate from independent
  acceptance tests.
- Use fresh sessions for independent trials.
- Record correction rounds separately from initial
  attempts.
- Do not change scoring rules after observing results
  without versioning the revised benchmark.

## Numerical verification

Derive expected results independently of candidate code.

Include relevant normal cases, boundary conditions,
invalid inputs, numerical stability, precision,
overflow, underflow, and cancellation.

Specify tolerances explicitly.

Do not use absolute tolerances that conceal errors
in very small nonzero results.

## Execution safety

Treat model-generated code as untrusted.

Never execute untrusted candidate-generated code directly on the host.
Execute candidate code only within the approved restricted execution environment
after M4 safety acceptance.

A temporary directory, Git worktree, or Python virtual
environment alone is not a security sandbox.

Candidate execution must not expose host credentials,
personal files, unrelated repositories, or production
configuration.

Define execution timeouts, resource limits, filesystem
restrictions, and network restrictions.

Do not install sandbox software or modify system security
settings without user authorization.

## Evidence and result integrity

Record, when available:

- Unique run identifier.
- Benchmark identifier and revision.
- Agent and configured model.
- Actual runtime model, if verified.
- Provider and model settings.
- Exact assignment.
- Raw model response.
- Generated implementation.
- Independent test output.
- Passed, failed, and unexecuted test counts.
- Elapsed wall-clock time.
- Token consumption.
- Actual or estimated API cost.
- Correction attempts and human interventions.

Never fabricate execution evidence.

Unavailable measurements must be represented explicitly
as unavailable, not zero.

Distinguish estimated costs from actual billed costs.

Do not infer model quality from unexecuted tests.

## Scoring and comparison

Report correctness, efficiency, and economics separately.

Do not allow speed or low cost to compensate for a
blocking correctness or safety failure.

Distinguish first-attempt success from eventual success
after correction.

Use repeated trials when assessing reliability.

Do not compare results across incompatible benchmark
revisions without explicitly identifying the differences.

## Project organization

- src/model_benchmarks/: harness implementation.
- benchmarks/: versioned assignments and fixtures.
- tests/: tests of the harness itself.
- results/: generated benchmark artifacts, excluded from Git.
- docs/: design documentation and development ledger.

Keep the benchmark project independent of the production
compound-interest application.

Do not modify production applications, global agent
definitions, or provider configurations as part of a
benchmark without explicit authorization.

## Development verification

Before reporting implementation complete, execute the
applicable verification gate:

```sh
uv run --locked --no-sync --offline ruff format --check .
uv run --locked --no-sync --offline ruff check .
uv run --locked --no-sync --offline mypy
uv check --locked --no-sync --offline --ty-version 1.4.0
uv run --locked --no-sync --offline pytest -q
```

Provision the environment first with `uv sync --locked`; ty 1.4.0 must already
be in the uv cache. The gate itself performs no sync and no downloads.
`--locked` intentionally fails if `uv.lock` is stale. Changes to tool versions,
including the ty pin, or dependencies require deliberate user authorization.
`uv check` is experimental in uv 0.13.13.

Both type checks are independently required.

Report exact commands and actual results.

Read-only planning and inspection do not require the
implementation verification gate.

## Standing development authorization (M4)

- Approved by the user under MB-M4-AUTH-001 on 2026-12-19; exhausted on M4
  acceptance (superseded by MB-M5-AUTH-001). The earlier authorization
  MB-M2-AUTONOMOUS-001 (2026-12-16, through M2d) is exhausted.
- Scope: sequential development of M4a–M4h (restricted candidate-execution
  environment) under the approved M4 design: Colima + Docker CLI with a
  dedicated `mb-sandbox` profile, digest-pinned `python:3.14.7-slim` arm64
  image run with `--pull=never`, stdin JSON input and bounded stdout/stderr
  output, and the approved resource limits and timeouts recorded in
  `docs/reports/M4-plan.md`.
- Excluded: installing Colima or Docker, creating the Colima profile, pulling
  or loading images, and running the real-runtime self-test. The user performs
  these steps. Executing benchmark candidates and all M5 work also remain
  excluded and require separate user authorization.
- Within that scope, the orchestrator may, without per-assignment user approval:
  - formulate sequential bounded assignments;
  - delegate to approved agents by role;
  - set authorized file scopes consistent with the approved architecture;
  - authorize routine corrections and escalation under existing policies;
  - run locked offline verification and non-destructive local checks;
  - accept completed assignments on adequate evidence;
  - create verified local Git checkpoint commits on
    `benchmark-harness-development` when tool permissions allow; otherwise
    give the user the exact commit commands;
  - continue to the next authorized assignment.
- Conditions:
  - Commits occur only after the full verification gate passes and acceptance.
    Local commits only: never push, merge, rewrite history or commit to a default
    branch.
  - External source reviews occur at major milestone boundaries and for
    consequential defects.
  - All approved architectural and safety boundaries remain in force, including
    Approved architectural decisions, Execution safety, Experimental
    independence, and the Secrets and Credentials rules.
  - New dependencies, tool-version changes, changes to global or provider
    configuration, real credentials, live or external API calls, and new
    architectural decisions still require user approval.
  - Actual OpenCode tool-permission requirements are never bypassed.

## Standing development authorization (M5)

- Approved by the user under MB-M5-AUTH-001 on 2026-12-19; exhausted on M5
  acceptance (superseded by MB-M6-AUTH-001). MB-M4-AUTH-001 is exhausted on
  M4 acceptance.
- Scope: sequential development of M5a–M5i (B1 candidate execution and
  external judgment) under the design and decisions D1–D9 in
  `docs/reports/M5-plan.md`: hash-pinned standard-library trusted runner as
  the M4 sandbox program; candidate in a same-uid child with non-dumpable
  parent, parent-held run nonce, per-case framing and monotonic deadlines;
  2 s per case and 16 s runner budget within unchanged M4 limits; host-side
  judging against hidden expected results; outcome-set schema v2; judge in
  `src/`; advisory static tamper scan with mandatory human review of flagged
  results; first-attempt pilot closure; recorded or synthetic responses only.
- Excluded: live or external model API calls and real credentials;
  correction rounds and feedback (M6); changes to M4 limits, container policy,
  image or Colima profile (including the separate-uid fallback); running the
  real-runtime integration (the user performs it); new dependencies or
  tool-version changes; any change to frozen r1 hidden files.
- Within that scope the orchestrator has the same powers as under
  MB-M4-AUTH-001 (bounded assignments, delegation by role, file scopes,
  corrections and escalation, locked offline verification, acceptance, local
  checkpoint commits on `benchmark-harness-development` or paste-ready commit
  commands, continuing to the next assignment).
- Conditions: all conditions of MB-M4-AUTH-001 apply; expected answers never
  enter containers; no candidate code runs on the host; adversarial fixtures
  run only in the container; if container G5 fails, work stops and is
  escalated to the user.

## Standing development authorization (M6)

- Approved by the user under MB-M6-AUTH-001 on 2026-12-22. MB-M5-AUTH-001 is
  exhausted on M5 acceptance.
- Scope: sequential development of M6a–M6i (B1 controlled correction workflow
  and cost measurement) under decisions D1–D11 in
  `docs/reports/M6-plan.md`: L2 standardized feedback by public requirement
  group from closed vocabularies, frozen as a hash-pinned public r1 file
  after user text review; continued-conversation correction requests
  (amending M2 D1) with prior answers verbatim, placeholders for null or
  oversized answers, and every turn secret-scanned; at most two corrections
  with the D3/D4 termination rules; harness-error reruns as new
  operator-initiated trials (at most 2 per slot) with overhead reported
  separately; exact-Decimal estimated cost from a user-approved frozen
  pricing reference; unavailable values propagated, never zero;
  reconciliation records stored separately from trials; trial schema v1
  unchanged, manifest v2, new record types versioned; M5 records still
  replayable; carry-overs N4, harness commit and the N3 load-time asset
  check; recorded, synthetic or scripted-simulated model responses only.
- Excluded: live or external model API calls, including OpenRouter
  generation-stats lookups; real credentials; executing candidate pytest
  tests; changes to M4 limits, container policy, image, Colima profile or
  `RUNNER_SOURCE`; any change to frozen r1 hidden files; a review-record
  schema and any publication, reporting or comparison output (M7);
  additional adapters (local, Anthropic); new dependencies or tool-version
  changes; changes to global or provider configuration; running the
  real-container integration (the user runs it). A live correction and
  reconciliation pilot needs separate authorization (MB-M6-LIVE-001)
  covering model, budget cap, outer supervisor and credential handling.
- Within that scope the orchestrator has the same powers as under
  MB-M5-AUTH-001.
- Conditions: all conditions of MB-M5-AUTH-001 apply. Feedback never contains
  hidden inputs, expected values, tolerances, case IDs, class names, runner
  diagnostics, candidate-produced strings or scan flags. Feedback-leakage
  and cost-numerics tests are independently verified by the tester. The
  feedback text and the pricing values need user approval before freeze.
  Expected answers never enter containers. No candidate code runs on the
  host. If the user-run M6h shows a halt, a false PASS or a replay mismatch,
  work stops and is escalated.

## Final report copies

- From M4 onward, the orchestrator's final planning report and final
  implementation report for each milestone are saved verbatim by junior-coder
  as `docs/reports/<milestone>-plan.md` and
  `docs/reports/<milestone>-implementation.md`.
- Each copy begins with a short header giving the milestone, report type,
  date, and the statement "Verbatim copy of the orchestrator's final report."
  Any later notes go in a separate, clearly labelled section after the
  verbatim text.
- Reports for M0–M3 may later be added as `docs/reports/<milestone>-summary.md`,
  labelled "Reconstructed summary from the development ledger; not a verbatim
  report."
- Report copies must never contain secrets, credentials or hidden acceptance
  test data.

## Development ledger

Maintain docs/development-progress.md in accordance
with the global agent instructions.

Only authorized coding agents may update the ledger.

The orchestrator retains final acceptance authority.
