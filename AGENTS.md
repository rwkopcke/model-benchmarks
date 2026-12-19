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

## Standing development authorization (through M2d)

- Approved by the user under MB-M2-AUTONOMOUS-001 on 2026-12-16.
- Scope: sequential development of M2 milestones through M2d. This excludes M2e
  live validation, which still requires separate user approval of the live items,
  model, budget and output location. It does not extend to M3 or later.
- Within that scope, the orchestrator may, without per-assignment user approval:
  - formulate sequential bounded assignments;
  - delegate to approved agents by role;
  - set authorized file scopes consistent with the approved architecture;
  - authorize routine corrections and escalation under existing policies;
  - run locked offline verification and non-destructive local checks;
  - accept completed assignments on adequate evidence;
  - create verified local Git checkpoint commits on
    `benchmark-harness-development`;
  - continue to the next authorized assignment.
- This supersedes the earlier requirement for separate user authorization of each
  assignment and local checkpoint, within this scope only.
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

## Development ledger

Maintain docs/development-progress.md in accordance
with the global agent instructions.

Only authorized coding agents may update the ledger.

The orchestrator retains final acceptance authority.
