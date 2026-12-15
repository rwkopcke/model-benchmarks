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
  stripping: M2.
- Hidden-asset manifest format: M3.
- Timeout classification and corrections after policy violations: M5/M6.
- Whether OpenRouter usage cost is billed cost: M6; record it as `REPORTED`
  until confirmed.
- Benchmark freeze record: M8.
