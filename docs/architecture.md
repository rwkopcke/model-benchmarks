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
