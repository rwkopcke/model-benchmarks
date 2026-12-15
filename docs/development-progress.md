# Development Progress

## Milestone status

| Milestone | Status | Evidence or scope |
| --- | --- | --- |
| M0a | COMPLETE | User-supplied verification evidence: project-specific junior-coder model override to Amazon Ergo (`openrouter-direct/amazon/ergo-1.0` in `opencode.jsonc`) and verification of the effective agent configuration. |
| M0b | COMPLETE | User-supplied verification evidence: installation and verification of pytest, Ruff, and mypy as development tools; verification of Python 3.14.7; and successful execution of the initial `model-benchmarks` CLI entry point. |
| M0c | COMPLETE | MB-M0C-001 development environment configuration and approved design documentation. Accepted by orchestrator on user authorization in MB-M0D-002. |
| M0d | COMPLETE | Verified Git checkpoint `ca21959` on `benchmark-harness-development` with a clean working tree (user-verified; all five checks passed, 3 smoke tests passed). |
| M1 | IN PROGRESS | Benchmark schemas and artifact storage; approved design and task breakdown below. |
| M2 | PENDING | Direct API adapter with simulated responses. |
| M3 | PENDING | Independent B1 numerical acceptance suite. |
| M4 | PENDING | Restricted execution environment and safety validation. |
| M5 | PENDING | Candidate execution and external judgment. |
| M6 | PENDING | Controlled correction workflow and cost measurement. |
| M7 | PENDING | Comparative reporting. |
| M8 | PENDING | Freeze B1 and establish fresh Ergo baseline. |
| M9 | PENDING | OpenCode adapter for repository-based experiments. |

M0a and M0b are recorded as complete solely on user-supplied verification
evidence; the recorded M0a configuration verification and M0b setup and CLI
checks were not independently rerun during M0c.

## Task record: MB-M0C-001

- Status: COMPLETE — accepted by orchestrator on user authorization (MB-M0D-002)
- Agent: junior-coder
- Configured model: `openrouter-direct/amazon/ergo-1.0`
- Override: none
- Runtime model: not verified (actual junior-coder runtime model unknown)
- Changed/created files:
  - `pyproject.toml`
  - `README.md`
  - `AGENTS.md`
  - `docs/architecture.md`
  - `docs/development-progress.md`
  - `tests/test_smoke.py`

### Verification gate

The initial gate run identified formatting/line-length and mypy issues in the
new smoke test. Those issues were corrected within the authorized test file.
The resulting full gate produced:

| Command | Exit status | Key output |
| --- | ---: | --- |
| `uv run ruff format --check .` | 0 | `6 files already formatted` |
| `uv run ruff check .` | 0 | `All checks passed!` |
| `uv run mypy` | 0 | `Success: no issues found in 2 source files` |
| `uv check` | 0 | `All checks passed!` (experimental-command warning emitted) |
| `uv run pytest -q` | 0 | `3 passed in 0.00s` |

### Orchestrator confirmation

The orchestrator independently re-ran all five gate commands after
implementation and obtained identical results:

| Command | Exit status | Key output |
| --- | ---: | --- |
| `uv run ruff format --check .` | 0 | `6 files already formatted` |
| `uv run ruff check .` | 0 | `All checks passed!` |
| `uv run mypy` | 0 | `Success: no issues found in 2 source files` |
| `uv check` | 0 | `All checks passed!` (experimental warning) |
| `uv run pytest -q` | 0 | `3 passed` |

`uv.lock` SHA-1 remained `d2ffc7ee26e854c7cb66bee45562eb6d2c816cd5` after
these runs. This is orchestrator confirmation, not tester independent
verification; tester independent verification remains pending in M0d.
That independent verification was subsequently completed in MB-M0D-001
Stage 2; see the task record below.

The first `uv check` invocation during M0c incidentally downloaded ty 1.4.0
into uv's tool cache. This was a uv-managed tool-cache download, not a project
dependency installation; `pyproject.toml` dependencies and `uv.lock` were not
changed.

## Task record: MB-M0D-001

- Status: COMPLETE
- Agent: junior-coder
- Configured model: `openrouter-direct/amazon/ergo-1.0`
- Override: none
- Runtime model: not verified (actual junior-coder runtime model unknown)
- Stage 1: Documentation corrections completed:
  - Corrected the M0a and M0b descriptions and supporting evidence sentence.
  - Replaced the `AGENTS.md` execution-safety wording with M4-gated candidate
    execution.
  - Added the M0c orchestrator gate confirmation, `uv.lock` checksum
    confirmation, and ty 1.4.0 tool-cache note.
  - Explicitly recorded that the actual junior-coder runtime model was not
    verified.
- Stage 2: Independent verification by agent `tester`; assessment PASS.
  - Tester configured model: `openai-direct/gpt-6.1-terra`
  - Override: none
  - Runtime model: not verified (actual tester runtime model identity unknown)
  - Accepted by orchestrator on user authorization in MB-M0D-002.
- Verification: Documentation-only; no functional gate commands run.

### Tester independent verification gate

The tester ran the gate from the project root using locked, no-sync, offline
commands and cached ty 1.4.0. These are variants of the standard gate commands
with added flags only.

| Command | Exit status | Key output |
| --- | ---: | --- |
| `uv run --locked --no-sync --offline ruff format --check .` | 0 | `6 files already formatted` |
| `uv run --locked --no-sync --offline ruff check .` | 0 | `All checks passed!` |
| `uv run --locked --no-sync --offline mypy` | 0 | `Success: no issues found in 2 source files` |
| `uv check --locked --no-sync --offline --ty-version 1.4.0` | 0 | `All checks passed!` (experimental-command warning emitted) |
| `uv run --locked --no-sync --offline pytest -q` | 0 | `3 passed in 0.00s` |

Supplementary tester checks:

- Python 3.14.7 was confirmed.
- pytest collected exactly 3 smoke tests from `tests/`.
- `results/` was confirmed git-ignored.
- No downloads or file edits occurred during verification.

### Integrity and defects

- `uv.lock` SHA-1 was unchanged before and after verification:
  `d2ffc7ee26e854c7cb66bee45562eb6d2c816cd5`.
- The original source scaffold was unchanged: `git diff HEAD -- src/` was empty.
- No blocking defects remain; the tester found no blocking or non-blocking
  defects.

M0d is READY FOR GIT CHECKPOINT. Final M0d completion depends on the user
establishing and verifying the Git checkpoint.

## Remaining limitations

- Runtime model identities of all agents remain unverified.
- M0a and M0b rest on user-supplied verification evidence.
- Numerical tolerances are deferred to M3.
- Sandbox validation is deferred to M4.

## Task record: MB-M0D-002

- Status: COMPLETE — accepted by orchestrator; checkpoint `ca21959`.
- Objective: Documentation-only ledger acceptance update for M0c and the
  independent-verification component of M0d.
- Agent: junior-coder
- Configured model: `openrouter-direct/amazon/ergo-1.0`
- Override: none
- Runtime model: not verified (actual junior-coder runtime model unknown)
- Changed file: `docs/development-progress.md`
- Verification: NOT REQUIRED — documentation-only status update.

## M1 planning and task breakdown

- MB-M1A-001 — planner, read-only — APPROVED by the user with amendments.
  The approved standard-library design covers schemas, serialization, trial
  integrity and artifact storage, including strict integrity controls,
  narrowed credential detection, configurable limits and independent
  verification; see `docs/architecture.md`, “M1 design (approved)”.

| Sub-task | Agent | Status | Scope |
| --- | --- | --- | --- |
| M1b-0 (`MB-M1B-000`) | junior-coder | COMPLETE | Accepted by orchestrator; the orchestrator gate re-run passed identically. |
| M1b-0R | user | COMPLETE | Reference configuration snapshots captured by the user; 11 historical reference files under `docs/reference/`, committed in checkpoint `fefff88`; not active configuration. |
| M1b-1 (`MB-M1B-001`) | junior-coder | COMPLETE | Accepted by orchestrator after final R2 re-verification; checkpoint `1c6fadf`. |
| M1b-2 (`MB-M1B-002`) | senior-coder | COMPLETE | Accepted by orchestrator after correction round 1; checkpoint `193a83b`. Subsequent external temporal-artifact finding resolved in MB-M1C-001. |
| M1c (`MB-M1C-001`) | senior-coder | READY FOR VERIFICATION — orchestrator review | Persistent artifact/snapshot storage, filesystem safety, read-only integrity inspection, explicit recovery and temporal-artifact correction. |
| M1d | tester | PENDING | Independent verification and permanent independent regression tests. |

## Task record: MB-M1B-000

- Status: COMPLETE — accepted by orchestrator; the orchestrator re-ran the
  full gate and obtained identical results.
- Objective: Administrative documentation updates, approved M1 design record,
  and adoption of the locked offline development gate.
- Agent: junior-coder
- Configured model: `openrouter-direct/amazon/ergo-1.0`
- Override: none
- Runtime model: not verified
- Starting Git state: branch `benchmark-harness-development`, HEAD `ca21959`,
  clean working tree.
- Changed files:
  - `AGENTS.md`
  - `README.md`
  - `docs/development-progress.md`
  - `docs/architecture.md`
- `uv.lock` SHA-1 before the gate:
  `d2ffc7ee26e854c7cb66bee45562eb6d2c816cd5`.

### Verification gate

Single gate run from the project root; all five commands exited 0.

- Command: `uv run --locked --no-sync --offline ruff format --check .`
  - Exit status: 0
  - Verbatim output:
    ```text
    6 files already formatted
    ```
- Command: `uv run --locked --no-sync --offline ruff check .`
  - Exit status: 0
  - Verbatim output:
    ```text
    All checks passed!
    ```
- Command: `uv run --locked --no-sync --offline mypy`
  - Exit status: 0
  - Verbatim output:
    ```text
    Success: no issues found in 2 source files
    ```
- Command: `uv check --locked --no-sync --offline --ty-version 1.4.0`
  - Exit status: 0
  - Verbatim output:
    ```text
    warning: `uv check` is experimental and may change without warning. Pass `--preview-features check-command` to disable this warning.
    All checks passed!
    ```
- Command: `uv run --locked --no-sync --offline pytest -q`
  - Exit status: 0
  - Verbatim output:
    ```text
    ...                                                                      [100%]
    3 passed in 0.00s
    ```

`uv.lock` SHA-1 after the gate remained
`d2ffc7ee26e854c7cb66bee45562eb6d2c816cd5`.

Final `git status --short`:

```text
 M AGENTS.md
 M README.md
 M docs/architecture.md
 M docs/development-progress.md
```

## Task record: M1b-0R

- Status: COMPLETE
- The user captured reference configuration snapshots. Eleven reference
  documentation files under `docs/reference/` were committed in administrative
  checkpoint `fefff88` on branch `benchmark-harness-development` after
  snapshot integrity checks, user manual credential review, and preliminary
  pattern screening. The working tree was verified clean at the checkpoint.
- These files are historical reference only, not active configuration, and
  were not read or modified by MB-M1B-001.

## Task record: MB-M1B-001

- Status: COMPLETE — accepted by orchestrator after final R2 re-verification
- Objective: M1b-1 typed exceptions, strict JSON handling, and foundational
  data schemas.
- Agent: junior-coder
- Configured model: `openrouter-direct/amazon/ergo-1.0`
- Override: none
- Runtime model: not verified (actual junior-coder runtime model unknown)
- Starting Git state: branch `benchmark-harness-development`, HEAD `fefff88`,
  clean working tree.
- Changed/created files:
  - `src/model_benchmarks/errors.py`
  - `src/model_benchmarks/jsonio.py`
  - `src/model_benchmarks/schema.py`
  - `tests/test_jsonio.py`
  - `tests/test_schema.py`
  - `docs/development-progress.md`
- `uv.lock` SHA-1 before and after the gate:
  `d2ffc7ee26e854c7cb66bee45562eb6d2c816cd5`.

### Historical: orchestrator acceptance

- The orchestrator accepted M1b-1 after correction round 1. The
  orchestrator's independent gate re-run exited 0 for all five commands and
  reported 152 passed; `uv.lock` remained unchanged at SHA-1
  `d2ffc7ee26e854c7cb66bee45562eb6d2c816cd5`.
- This historical acceptance is retained. External static inspection
  subsequently reopened the acceptance assessment; see
  `MB-M1B-001-R2` below.

### Design choices recorded

- Optional fields are always serialized. `opt_*` readers require the key to be
  present and accept explicit JSON `null`; a missing optional key is an error.
- Enum values are lowercase strings except `Unit.USD` (`"USD"`).
  `BenchmarkCategory` uses `"b1"`-`"b4"`. `RecordType` contains only
  `benchmark_definition` and `model_configuration`; M1b-2 must extend it for
  trial records.
- Strict loading accepts exact `bytes` or exact `str` only, rejects a leading
  U+FEFF BOM, requires a top-level JSON object, enforces 16 MiB input,
  64 container levels, and 4300 integer digits by default. Limits are
  keyword-overridable.
- Credential names are split on non-alphanumerics and camelCase boundaries and
  checked against the documented token/pair rules; values are checked against
  a small documented pattern set. Errors contain only the path and match
  category, never the offending value.
- Fingerprints use domain-separated wrappers: `assignment`, `benchmark`, and
  `model_configuration` content wrappers; record fingerprints hash the full
  serialized record including the envelope. `configuration_fingerprint`
  excludes runtime identity; `assignment_fingerprint` excludes acceptance.
- A non-string or unsupported `schema_version` (including boolean and string
  values) raises `UnsupportedSchemaError`, as do unknown or mismatched
  `record_type` values.
- `requirements` accepts a list or tuple and is stored as a tuple. Parameters
  are deep-frozen into `MappingProxyType` mappings and tuples. Parameter input
  accepts mappings plus lists and tuples so an already-frozen record can be
  rebuilt (including via `dataclasses.replace`); tuples serialize as JSON
  arrays. Parameter nesting is capped at `MAX_PARAMETER_DEPTH = 32`, below
  `MAX_DEPTH = 64`, leaving headroom for the record envelope and fingerprint
  wrappers so every accepted structure can round-trip.

### Verification gate

Single gate run from the project root; all five commands exited 0.

- Command: `uv run --locked --no-sync --offline ruff format --check .`
  - Exit status: 0
  - Verbatim output:
    ```text
    20 files already formatted
    ```
- Command: `uv run --locked --no-sync --offline ruff check .`
  - Exit status: 0
  - Verbatim output:
    ```text
    All checks passed!
    ```
- Command: `uv run --locked --no-sync --offline mypy`
  - Exit status: 0
  - Verbatim output:
    ```text
    Success: no issues found in 7 source files
    ```
- Command: `uv check --locked --no-sync --offline --ty-version 1.4.0`
  - Exit status: 0
  - Verbatim output:
    ```text
    warning: `uv check` is experimental and may change without warning. Pass `--preview-features check-command` to disable this warning.
    All checks passed!
    ```
- Command: `uv run --locked --no-sync --offline pytest -q`
  - Exit status: 0
  - Verbatim output:
    ```text
    ........................................................................ [ 47%]
    ......................................................................   [ 94%]
    ........                                                                 [100%]
    152 passed in 0.04s
    ```

Test counts: 152 collected, 152 passed, 0 failed, 0 skipped. The 149 new
M1b-1 tests are in `tests/test_jsonio.py` and `tests/test_schema.py`; the 3
pre-existing smoke tests remain unchanged.

### Correction round 1 — orchestrator review findings and fixes

- Finding 1 (re-freezing frozen values): parameter freezing now accepts exact
  `list` and `tuple` inputs, so `dataclasses.replace` and construction from an
  existing record's frozen `parameters` succeed with equal parameters and
  configuration fingerprints. Tuples serialize as JSON arrays.
- Finding 2 (construction/serialization depth consistency): added
  `MAX_PARAMETER_DEPTH = 32` in `jsonio.py`, enforced during parameter
  freezing. Exactly 32 parameter containers construct and round-trip through
  dump/load; 33 are rejected at construction. The lower limit leaves headroom
  under `MAX_DEPTH = 64` for the record envelope and fingerprint wrappers.
- Finding 3 (canonical hex): `AcceptanceReference.hidden_assets_sha256` now
  uses the same 64-lowercase-hex rule as other SHA-256 fields; uppercase is
  rejected. Removed the unused uppercase-permitting helper/regex.
- Finding 4 (timestamp input type): `encode_timestamp` now raises
  `RecordError` for non-`datetime` input, including `date` and strings, rather
  than leaking `AttributeError`.
- Finding 5 (bearer key token): any key token equal to `bearer` is now
  credential-like (`bearer`, `bearer_token`, `BearerToken`, and bearer in any
  other position). The docstring was clarified; no other guard broadening.
- Finding 6 (Decimal equality versus fingerprint): documented that USD
  Decimals preserve their exact representation; numerically equal values such
  as `1.5` and `1.50` compare equal but serialize and fingerprint differently.
  Added tests asserting the differing serialized forms and exact round trips.
  Values are not normalized.

The full five-command gate was re-run after these corrections; the results
above are the correction-round gate results.

### Remaining issues

- Independent acceptance verification and permanent independent regression
  tests remain pending in M1d.
- Runtime model identity remains unverified.
- No M1b-2, M1c, or M1d implementation was started.

### Reopened acceptance assessment — MB-M1B-001-R2

- Status: COMPLETE — accepted by orchestrator after re-verification. The
  historical reopening and correction evidence are preserved below.
- Origin: external static inspection after the historical acceptance reopened
  three blocking findings: (1) construction/serialization/loading consistency
  for UTF-8 strings, integer digits, and encoded output size; (2) unbounded
  Decimal expansion; and (3) VerificationResult outcome consistency. Focused
  corrections also covered whitespace-only required explanations, credential
  key redaction in error paths, and the `schema_version` docstring.
- Correction assignment: agent junior-coder; configured model
  `openrouter-direct/amazon/ergo-1.0`; override none; runtime model not
  verified.
- Changed files in this round:
  - `src/model_benchmarks/jsonio.py`
  - `src/model_benchmarks/schema.py`
  - `tests/test_jsonio.py`
  - `tests/test_schema.py`
  - `docs/development-progress.md`
  - `src/model_benchmarks/errors.py` was not changed in this round.
- Corrections implemented:
  - Added shared UTF-8 and integer-digit validation, exact encoded-byte dump
    limits, top-level pretty-size validation, and documented the
    constructed-implies-dumpable-implies-loadable invariant.
  - Added `MAX_MONEY_INTEGER_DIGITS = 64` and
    `MAX_MONEY_FRACTION_DIGITS = 64`; Decimal tuple checks now precede
    fixed-point formatting and apply to encoding, decoding, and Measurement
    construction.
  - Enforced TEST_EVIDENCE-only evidence, FAIL failure-basis requirements,
    and NOT_EVALUATED partial/empty execution semantics. The docstring states
    that NOT_EVALUATED is not a candidate correctness failure and structural
    validity is not proof of execution.
  - Required non-whitespace Measurement.reason, ObservedText.reason,
    VerificationResult.unavailable_reason, and Finding.description.
  - Redacted credential-like parameter keys before child-path construction or
    recursion; moved shared credential value-pattern detection to jsonio and
    redacted value-pattern keys in duplicate/unknown-field paths.
  - Corrected the `_consume_envelope` docstring from "non-string" to
    "non-integer" for `schema_version`.
- Existing test assertions modified: none. The `make_artifact` test helper
  gained an optional keyword-only `kind` argument with the existing default,
  preserving all prior calls.
- Focused verification command:
  `uv run --locked --no-sync --offline pytest -q tests/test_jsonio.py tests/test_schema.py`
  — exit 0, 187 passed.
- Full verification gate (all five commands exited 0):
  - `uv run --locked --no-sync --offline ruff format --check .` —
    `20 files already formatted`
  - `uv run --locked --no-sync --offline ruff check .` —
    `All checks passed!`
  - `uv run --locked --no-sync --offline mypy` —
    `Success: no issues found in 7 source files`
  - `uv check --locked --no-sync --offline --ty-version 1.4.0` —
    `All checks passed!` (experimental warning emitted)
  - `uv run --locked --no-sync --offline pytest -q` — `190 passed`.
- Full-suite test counts: 190 collected, 190 passed, 0 failed, 0 skipped.
  A `--durations=5` run showed no test over 1 s; the two slowest were the
  top-level 16 MiB boundary tests at approximately 0.34 s each.
- `uv.lock` SHA-1 after the gate remained
  `d2ffc7ee26e854c7cb66bee45562eb6d2c816cd5`, unchanged.
- Final `git status --short`:
  ```text
   M docs/development-progress.md
  ?? src/model_benchmarks/errors.py
  ?? src/model_benchmarks/jsonio.py
  ?? src/model_benchmarks/schema.py
  ?? tests/test_jsonio.py
  ?? tests/test_schema.py
  ```
- Remaining issues: independent M1d verification is still required; the
  runtime model identity remains unverified; M1b-2, M1c, and M1d remain
  PENDING; no unresolved rule conflict or ambiguity was found in the R2
  corrections.

### Final R2 assessment and checkpoint

- Orchestrator accepted R2 after re-verification: its probe confirmed all R2
  findings resolved, and its full five-command gate re-run exited 0 for all
  commands, with 190 tests passed. `uv.lock` SHA-1 remained
  `d2ffc7ee26e854c7cb66bee45562eb6d2c816cd5`. This assessment is recorded on
  orchestrator authorization, not represented as independent senior-coder
  acceptance verification.
- No existing assertions were modified; `make_artifact` gained an optional
  keyword-only `kind` argument, preserving previous calls.
- M1b-1 was committed at `1c6fadf` on `benchmark-harness-development`.
  MB-M1B-002 independently verified that HEAD and a clean working tree at start.
- The credential-pattern match reported during M1b-1 staging was an intentional
  synthetic test fixture with obviously fake values, not a real credential.

## Task record: MB-M1B-002

- Status: COMPLETE — accepted by orchestrator after correction round 1;
  checkpoint `193a83b`. Historical implementation/correction evidence below
  is preserved.
- Objective: M1b-2 trial records, attempt history, state transitions, derived
  outcomes and append-only historical integrity validation.
- Agent: senior-coder.
- Configured model: `openai-direct/gpt-6.1-sol`; override: none.
- Runtime model: not verified.
- Starting state: HEAD `1c6fadf`, branch `benchmark-harness-development`, clean
  working tree verified with `git status --short --branch`.
- Changed/created files: `src/model_benchmarks/trial.py`,
  `tests/test_trial.py`, `src/model_benchmarks/schema.py` (only the RecordType
  trial member and associated docstring sentence), and this ledger.
- Existing source, test assertions, dependencies and configuration otherwise
  unchanged. No installs, downloads, credentials, API requests, candidate
  execution, Git commits or branch changes.

### Orchestrator clarification and design choices

- Initial implementation paused on the conflict between recovering an open
  trial awaiting correction and ABORTED's originally restricted last-attempt
  states. No files were changed during that pause. Orchestrator chose
  alternative B: add `abort_reason: Finding | None`, required iff ABORTED;
  permit ABORTED after fewer than three FAILED attempts. Recovery preserves
  those completed FAILED attempts byte-identically. Recovery of an active
  attempt appends INCOMPLETE and closes ABORTED; zero-attempt recovery simply
  closes ABORTED. Exhausted trials are already FAILED and cannot recover.
- ABORTED after FAILED with allowance remaining derives INCOMPLETE_EVALUATION;
  eventual success is unknown. First-attempt success is False as soon as
  attempt zero is FAILED, even during corrections/after abortion; True for a
  PASSED initial attempt, otherwise unknown. Zero-attempt abortion has the
  separate ABORTED_BEFORE_ATTEMPT outcome.
- Run groups use the existing identifier grammar. Model configuration embeds
  its full envelope and is immutable, including its initial runtime field;
  per-attempt runtime observations are separate. Environment tools are copied
  into a guarded, read-only string mapping and serialize sorted.
- Enums serialize lowercase. StatusEvent tuple order and snapshot sequence,
  not wall-clock monotonicity, determine history. Caller supplies UTC times and
  trial IDs; only `new_trial_id()` reads the UUID generator. Elapsed values
  require ns; the future controller must use `time.monotonic_ns`.
- No dangling terminal attempts: finishing/closing is atomic. Non-terminal
  measurement nulls mean not yet recorded; values are set-once. Terminal
  helpers preserve provided measurements and fill only absent ones with
  explicit UNAVAILABLE records (reason: `not recorded by caller`), never
  invented zeroes. All optional fields serialize as explicit nulls.
- Verification PASS/FAIL must match the final attempt state; NOT_EVALUATED is
  permitted only for INCOMPLETE/HARNESS_ERROR after verification was reached.
  Suite identity/revisions must match the benchmark acceptance reference.
- Trial construction checks the full pretty-serialized byte/depth limits;
  fully embedded model parameters at their allowed depth still round-trip.

### Public interface and successor contract

- Records/enums: BenchmarkIdentity, EnvironmentInfo, StatusEvent, Attempt,
  Trial, AttemptStatus, TrialStatus, TrialOutcome; MAX_CORRECTIONS = 2 and an
  immutable explicit ATTEMPT_TRANSITIONS table.
- Serialization/identity: new_trial_id, dump_trial, load_trial,
  Trial.record_fingerprint; nested records have explicit object readers.
- Pure transitions: create_trial, start_attempt, record_response,
  record_candidate, record_measurements, record_verification, record_no_code,
  record_harness_error, recover_interrupted. Each update returns a new snapshot,
  increments sequence by exactly one, and calls validate_successor.
- Inspection: derive_outcome, first_attempt_success, eventual_success,
  corrections_used, validate_attempt_transition, validate_successor,
  validate_history. No implicit transitions or recovery.
- validate_successor raises TransitionError, not storage IntegrityError. The
  previous trial must be open and sequence increase by exactly one. Trial ID,
  run group, benchmark, full model, environment and creation time must have
  identical canonical serialized bytes. Attempts stay equal in number or gain
  exactly one; earlier attempts cannot change. Appending requires a previous
  FAILED last attempt (or no attempts) and preserves all previous attempts.
  Only the non-terminal last attempt may extend: prior events are a byte-identical
  prefix, every non-null field stays byte-identical, and only null fields may
  become set. Terminal attempts are immutable forever (enforced in correction
  round 1 below). Constructors enforce legal edges and closure. Terminal trials
  have no successors; sequence-only no-op snapshots are rejected. Same-sequence
  idempotent storage writes remain M1c's responsibility. Comparisons use
  canonical bytes, never dataclass equality (including Decimal 1.5 vs 1.50).
  validate_history requires nonempty history starting with empty/open sequence
  zero, then validates each consecutive pair.

### Tests and actual verification

- Added 183 typed tests/cases, including the complete independent 8×8 transition
  matrix; lifecycle/outcome/recovery cases; orchestrator clarification cases;
  UUIDv7, immutable caller-input copying, suite mismatch, hostile/missing nested
  JSON, envelope checks, pretty-size/depth boundaries, canonical Decimal edits,
  history tampering and full byte-identical round trips.
- Tool preflight: Python 3.14.7, uv 0.13.13, Ruff 0.17.7, mypy 2.4.1, pytest
  9.2.0; `uv check` available and cached ty 1.4.0 successfully used offline.
- First focused command:
  `uv run --locked --no-sync --offline pytest -q tests/test_trial.py` — exit 0,
  `178 passed in 0.67s` (before five additional boundary/operation cases).
- Intermediate checks: `uv run --locked --no-sync --offline ruff check .`
  initially exited 1 (import ordering and two SIM102 findings); fixed only in
  the new module. `uv run --locked --no-sync --offline mypy` initially exited 1
  (nine diagnostics caused by reused loop-variable types); distinct local
  names corrected these. No failing behavioral tests or changed expectations.
- Final focused command:
  `uv run --locked --no-sync --offline pytest -q tests/test_trial.py --durations=5`
  — exit 0, `183 passed in 0.69s`; slowest case was the size boundary at 0.43 s.
- Final required gate, from project root (all exited 0):

| Exact command | Exit | Verbatim key output |
| --- | ---: | --- |
| `uv run --locked --no-sync --offline ruff format --check .` | 0 | `22 files already formatted` |
| `uv run --locked --no-sync --offline ruff check .` | 0 | `All checks passed!` |
| `uv run --locked --no-sync --offline mypy` | 0 | `Success: no issues found in 9 source files` |
| `uv check --locked --no-sync --offline --ty-version 1.4.0` | 0 | `All checks passed!` (standard experimental-command warning) |
| `uv run --locked --no-sync --offline pytest -q` | 0 | `373 passed in 1.38s` |

- Test counts: 373 collected, 373 passed, 0 failed, 0 skipped; new trial tests:
  183 collected/passed, 0 failed/skipped. Existing 190 tests remain passing.
- Supplementary command:
  `uv run --locked --no-sync --offline pytest -q --durations=5` — exit 0,
  `373 passed in 1.40s`; no test exceeded 1 s. Slowest: trial pretty-size
  boundary 0.42 s; existing benchmark/model size boundaries 0.34 s each.
- `shasum uv.lock` unchanged:
  `d2ffc7ee26e854c7cb66bee45562eb6d2c816cd5  uv.lock`.
- Scope check: only the four authorized files changed; schema diff contains
  only TRIAL and the associated docstring sentence. No docs/reference files
  were read or modified.

### Correction round 1 — terminal attempt integrity

- Status remains READY FOR VERIFICATION — orchestrator review.
- Agent: senior-coder; configured model `openai-direct/gpt-6.1-sol`; override
  none; runtime model not verified. Branch remains
  `benchmark-harness-development`, HEAD `1c6fadf`. Previous implementation
  changes were preserved; no commits.
- Finding independently reproduced: the last attempt was treated as extendable
  whenever no new attempt was appended, even when already terminal. A verified
  FAILED attempt with null failure could therefore gain a new failure after
  completion, either leaving the trial open or closing it ABORTED.
- Fix: validate_successor now requires byte-identical preservation of every
  terminal attempt, including the previous last attempt. Only a non-terminal
  last attempt can receive append-only extensions. Module contract updated.
- Added four regression cases: one/two FAILED attempts, each with the successor
  remaining IN_PROGRESS or closing ABORTED. Each case rejects null-to-Finding
  rewriting and verifies that recover_interrupted still succeeds with all
  attempts byte-identical. Adding verification to a no-code FAILED attempt is
  already unconstructible under the existing Attempt invariants.
- Documentation: corrections_used explicitly counts correction attempts started
  within this trial, including HARNESS_ERROR/INCOMPLETE. D5 reruns are separate
  trials with fresh allowances; their allowance is not reduced.
- Changed this round: `src/model_benchmarks/trial.py`, `tests/test_trial.py`,
  and this ledger. `schema.py` and all existing assertions remain unchanged
  from the reviewed implementation.
- Pre-fix reproduction:
  `uv run --locked --no-sync --offline pytest -q tests/test_trial.py -k terminal_failed_attempt_cannot_gain_failure`
  — exit 1, `4 failed, 183 deselected in 0.09s`; each failed because
  TransitionError was not raised.
- Post-fix focused verification:
  `uv run --locked --no-sync --offline pytest -q tests/test_trial.py --durations=5`
  — exit 0, `187 passed in 0.67s`; no test exceeded 1 s (slowest size-boundary
  test: 0.42 s).
- Full required gate after the correction:

| Exact command | Exit | Verbatim key output |
| --- | ---: | --- |
| `uv run --locked --no-sync --offline ruff format --check .` | 0 | `22 files already formatted` |
| `uv run --locked --no-sync --offline ruff check .` | 0 | `All checks passed!` |
| `uv run --locked --no-sync --offline mypy` | 0 | `Success: no issues found in 9 source files` |
| `uv check --locked --no-sync --offline --ty-version 1.4.0` | 0 | `All checks passed!` (standard experimental-command warning) |
| `uv run --locked --no-sync --offline pytest -q` | 0 | `377 passed in 1.41s` |

- Counts: 377 collected/passed, 0 failed/skipped; trial tests 187 passed,
  including the four new regression cases. Prior gate evidence is retained
  above as historical implementation evidence.
- `uv.lock` SHA-1 unchanged:
  `d2ffc7ee26e854c7cb66bee45562eb6d2c816cd5`.
- No unresolved correction-round blocker. Orchestrator review and independent
  M1d verification remain required; M1c and M1d remain PENDING.

### Remaining limitations

- Orchestrator review and independent M1d acceptance verification remain
  pending; senior-coder does not authorize COMPLETE status.
- Storage and its write-once/security checks are M1c (PENDING). API provenance,
  execution evidence, runtime model identity, trusted controller behavior and
  monotonic timing are not established by structural schemas; deferred to
  their approved milestones. No unresolved specification conflict remains
  after the recorded clarification.

### Orchestrator acceptance and external follow-up

- Orchestrator accepted MB-M1B-002 after correction round 1. Its independent
  five-command gate re-run exited 0 for all checks, 377 tests passed, and
  `uv.lock` remained unchanged. External static inspection followed.
- M1b-2 was committed at `193a83b`; MB-M1C-001 verified that HEAD, the branch
  `benchmark-harness-development`, and a clean tracked/untracked working tree
  at the start. Ignored, pre-existing directories are not Git changes.
- External follow-up found missing reverse temporal artifact invariants:
  raw_response/candidate_code could precede their corresponding stages.
  MB-M1C-001 addresses this narrow issue. Orchestrator decision: partial or
  interrupted response bytes before RESPONSE_RECORDED are preserved as an
  artifact referenced through failure.evidence_sha256 on INCOMPLETE or
  HARNESS_ERROR, never as raw_response. Existing finishing/recovery field
  preservation and the transition table remain unchanged.

## Task record: MB-M1C-001

- Status: READY FOR VERIFICATION — orchestrator review. M1d remains PENDING.
- Agent: senior-coder; configured model `openai-direct/gpt-6.1-sol`; override
  none; runtime model not verified.
- Scope: M1c persistent storage, append-only snapshots, safe filesystem access,
  read-only verification, explicit recovery, and the focused temporal-artifact
  validation correction described above.
- Starting checkpoint: `193a83b`, branch `benchmark-harness-development`, clean
  working tree verified. Python 3.14.7 and uv 0.13.13 verified; the locked offline
  tools and cached ty 1.4.0 were available. No sync, installation or download.
- Changed/created files:
  - `src/model_benchmarks/storage.py`
  - `tests/test_storage.py`
  - `src/model_benchmarks/trial.py` (module contract and two reverse invariants)
  - `tests/test_trial.py` (nine new cases and two fixture corrections)
  - `docs/storage/README.md` (authorization-history correction in supplemental
    round below; user-authorized by that round)
  - `docs/development-progress.md`
- No dependencies, configuration, lockfile, other source/tests, or reference
  documents were modified. No API requests, credentials, candidate execution,
  container operations, commits, branch changes or locking were performed.

### Public interfaces and implementation choices

- `TrialStore(root, limits=StorageLimits())`: existing absolute real directory;
  lazy `trials/<UUIDv7>/{snapshots,artifacts}` layout. Managed paths are validated
  components accessed through directory fds with no-follow opens. Files are
  nonblocking-opened and fstat-checked, then bounded-read and length-checked.
  New directories/files are 0700/0600, even under restrictive umasks; existing
  objects are never chmodded. This platform additionally verified support for
  no-follow, dir-fd-relative chmod before using it on newly created directories.
- `create_trial`, `append_snapshot`, `load_snapshot`, `load_history` provide
  canonical, identity-checked snapshots and full-history successor validation.
  `put_artifact` accepts exact bytes and requires snapshot zero; `read_artifact`
  checks content hash and optional expected size. All snapshot evidence locations
  are enumerated by `iter_evidence_refs`, including hash-only evidence. External
  hidden-asset hashes and benchmark fingerprints are deliberately excluded.
- Frozen `StorageLimits`: 16 MiB/artifact, jsonio's 16 MiB/snapshot, 256 MiB/trial,
  128 committed artifacts, 256 snapshots. Defaults bound routine inert evidence
  and inspection work; they are configurable, not scoring policy. Byte limits
  allow zero; counts require positive exact integers (not bool). Aggregate bytes
  include unreferenced files and orphan temps; identical retries consume zero
  new capacity and preserve inode/mtime at exact limits. Capacity refusal uses
  StorageError; snapshot conflicts ArtifactExistsError; artifact corruption
  IntegrityError; invalid argument records RecordError; unsafe IDs/paths
  UnsafePathError; illegal transitions TransitionError.
- Publication: exclusive 0600 random temp, full write, file fsync, close,
  create-new hard link, own-temp unlink, best-effort directory fsync. Never
  replace/rename final evidence. A crash may leave orphan temps or complete
  unreferenced blobs, never partially visible final bytes. Durability is limited
  to macOS fsync; F_FULLFSYNC is not used.
- `verify_trial` returns frozen IntegrityReport/IntegrityFinding with Severity,
  relative paths, fixed messages, `ok`, latest_status/latest_outcome when
  determinable. It opens only read-only and does not mutate/repair anything.
  Missing/empty/incomplete layouts, bad history/canonical bytes/identities,
  unsafe objects, invalid references/hashes/sizes and capacity violations are
  ERROR; orphan temps/unreferenced artifacts WARNING; valid open trial INFO.
  Enumeration stops at sum(count limits)+64 entries per directory, reporting
  excess. Unique content reads are bounded by the aggregate byte budget; files
  exceeding their own limits are not read.
- `recover_trial(trial_id, at=..., reason=...)` requires an ERROR-free report,
  calls recover_interrupted and appends normally. Warnings do not block or cause
  deletion. Active attempts become INCOMPLETE; completed FAILED attempts remain
  byte-identical; the trial closes ABORTED with appropriate unknown eventual
  success. Terminal/repeated recovery raises TransitionError; retrying the
  identical snapshot append is idempotent. Reason evidence is checked normally.
- Trust assumptions: root and ancestors trusted, one trusted writer, local APFS;
  no network filesystem, privileged/concurrent hostile modification protection,
  or authenticity guarantee. Hashes validate structure, not actual execution.
  Artifact kind/media_type are record metadata, not independently stored.
  Full-history appends cost linear historical work; limits bound storage and
  inspection rather than provide a concurrency/security sandbox.

### Temporal-artifact correction and tests

- Root cause: constructors required evidence after reaching a stage without
  rejecting evidence before reaching it. Constructor/load/helper invariants now
  reject raw_response unless RESPONSE_RECORDED is in history, and candidate_code
  unless AWAITING_VERIFICATION is in history. Prompt at CREATED and correction
  feedback semantics remain legal and unchanged. No evidence-discarding fix.
- Existing assertions modified: none. The transition-matrix helper now supplies
  raw_response only after its stage; the event-shortening fixture also removes
  candidate_code when removing AWAITING_VERIFICATION. Both previously constructed
  states the new requirements intentionally make invalid; their original
  transition/history assertions are preserved.
- Nine new trial cases cover construction and load_trial rejection, interrupted
  INCOMPLETE/HARNESS_ERROR evidence, candidate extraction timing, and prepared
  prompts. Existing full lifecycle/state-machine coverage remains passing.
- Ninety-six storage cases cover lifecycle/corrections, exact Decimal "1.50",
  canonical bytes, every evidence location (missing refused/reported; restored
  accepted), corruption, identity/history rewriting, safe IDs, six planted
  symlink locations and substitution during open, FIFO/directory refusal,
  publication collisions/interruption/own-temp cleanup, boundary/count/aggregate
  limits including orphans/unreferenced data, read-only inspection, recovery,
  outside-root preservation, existing modes and umasks 000/777.
  Existing incomplete trial directories are refused without creating children
  or reinitializing evidence; a dedicated regression checks recursive equality.

### Execution clarification and intermediate verification

**Correction — supplemental round:** the two original bullets are retained here
as historical wording, not as the corrected authorization account:

> The first focused run found a pre-existing empty repository `results/`
> directory dated December 13. No storage test body ran: 196 trial cases passed,
> 85 storage fixture setup errors. This directory was not created by this task.
> An initially authorized `rmdir results; ...pytest...` command was rejected by
> the tool permission layer: NOT RUN, with no bypass or subsequent removal.
>
> User clarification superseded the original absence requirement: leave
> pre-existing results untouched; storage tests must be isolated and independent
> of its existence. The module guard now checks that any pre-existing results
> tree stays unchanged, rather than requiring absence. All storage fixture data
> uses tmp_path. The empty directory remains unchanged; its presence is not an
> unauthorized modification. The same clarification authorized the storage README.

- Corrected facts, supplied/verified by orchestrator in the supplemental
  assignment: `results/` pre-existed M1c, is empty and ignored by
  `.gitignore:13:/results/`, and has birth time 2026-12-13 21:09:38. It was created
  during M0, between `d5c4dca` and `ca21959`. No implementation or test operation
  in this assignment created or modified it. This round independently reconfirmed
  its birth time, ignore rule and empty listing; the M0 commit interval is
  orchestrator-supplied evidence, not independently reconstructed by senior-coder.
- The original assignment's claim that results did not exist was an orchestrator
  error: an empty `ls results` output was misread as absence. That false premise
  caused the original absence guard to fail (196 trial cases passed, 85 storage
  fixture setup errors). Directory presence was not an unauthorized modification.
- Senior-coder proposed `rmdir results` solely to satisfy that mistaken absence
  requirement and unblock the tests. The question tool returned the option label
  `Remove empty directory` to the question asking permission for `rmdir` on the
  pre-existing empty directory. The phrase "initially authorized" referred to
  that answer, not shell-execution permission. The user rejected the subsequent
  combined shell command `rmdir results; uv run --locked --no-sync --offline pytest
  -q tests/test_trial.py tests/test_storage.py --durations=5`; it is **NOT RUN**.
  No rejection was bypassed and no removal occurred. Separate authorization is
  required for any future removal or modification.
- Source of the earlier "user clarification": after the rejection, senior-coder
  asked through `functions.question`: "After running `rmdir results` in the
  project root yourself, confirm whether I should continue." The tool returned
  the following answer as user-provided free text, quoted verbatim:

  > The pre-existing results/ directory should remain untouched.
  >
  > Continue implementation and verification without removing it.
  >
  > All storage tests must use isolated temporary directories and must not depend on the existence or absence of the project's results/ directory.
  >
  > If an existing test requires results/ to be absent, correct the test's isolation assumptions.
  >
  > Do not classify the presence of a pre-existing empty results/ directory as an unauthorized modification.
  >
  > Continue M1c, including the newly authorized docs/storage/README.md. All other requirements and restrictions remain in effect.

- There was therefore an actual question-tool answer in senior-coder's context;
  it was not inferred from permission rejection or empty shell output. Its
  wording is preserved precisely, including the README clause. Authorship
  outside the tool response was not independently verified. The supplemental
  user instruction now establishes the authorization accounting: the README
  was created before user authorization and is authorized by this supplemental
  round. The earlier ledger wording "additionally authorized during execution"
  and "The same clarification authorized the storage README" is corrected on
  that authority; the contrary wording received through the question tool is
  retained above, not silently erased or denied.
- The unchanged test guard now compares any pre-existing results tree before
  and after the module instead of requiring absence. All storage fixture writes
  use tmp_path. This supplemental round changes no source or test files and
  leaves the pre-existing empty results directory untouched.

- Next focused run: 280 passed, one test failed because temporary-file cleanup
  legitimately changes the containing directory mtime. Corrected only that new
  test's expectation: previous evidence bytes/modes/inodes/mtimes stay unchanged;
  the temp directory may change mtime. Read-only verification tests still require
  complete recursive equality including directory mtimes.
- Initial lint/type checks reported six Ruff findings, 17 mypy diagnostics
  (dynamic dataclass keyword typing in tests), and three ty deprecated
  contextmanager-Iterator annotations (exit 1). Fixed explicitly, without
  ignore/noqa comments, dependency changes or altered existing assertions.
- Focused verification after fixes and final boundary cases:
  `uv run --locked --no-sync --offline pytest -q tests/test_trial.py tests/test_storage.py --durations=5`
  — exit 0, `292 passed in 1.71s` (196 trial, 96 storage; no failures/skips).
- A first complete gate passed with 481 cases. Final contract inspection then
  tightened creation to refuse pre-existing incomplete trial directories, rather
  than silently initializing them. Added its regression, re-ran focused tests,
  and re-ran all five gate commands; the final results follow.

### Final implementation verification

All five required commands ran from the project root and exited 0:

| Exact command | Exit | Verbatim key output |
| --- | ---: | --- |
| `uv run --locked --no-sync --offline ruff format --check .` | 0 | `25 files already formatted` |
| `uv run --locked --no-sync --offline ruff check .` | 0 | `All checks passed!` |
| `uv run --locked --no-sync --offline mypy` | 0 | `Success: no issues found in 11 source files` |
| `uv check --locked --no-sync --offline --ty-version 1.4.0` | 0 | `All checks passed!` (standard experimental-command warning) |
| `uv run --locked --no-sync --offline pytest -q` | 0 | `482 passed in 2.44s` |

- Counts: 482 collected/passed, zero failed/skipped; 105 additional cases versus
  the accepted M1b-2 checkpoint. Independent acceptance verification remains M1d.
- `uv run --locked --no-sync --offline pytest -q --durations=5` — exit 0,
  `482 passed in 2.44s`. Slowest: trial byte boundary 0.42 s; model and benchmark
  size boundaries 0.34/0.34 s; storage correction lifecycle 0.10 s; runtime-model
  evidence coverage 0.07 s. No test exceeded one second.
- `shasum uv.lock` — exit 0:
  `d2ffc7ee26e854c7cb66bee45562eb6d2c816cd5  uv.lock` (unchanged).
- `ls results` — exit 0, empty output; the pre-existing empty directory remains
  untouched as clarified. No test writes repository results.
- `git status --short` before the ledger-only update showed only the authorized
  trial/test modifications and untracked storage module/test/README. Final
  status adds this ledger modification. `git diff --stat` omits untracked new
  files by Git design; they are listed explicitly above.

### Remaining limitations and approved next action

- No unresolved implementation blocker. Orchestrator review is required; this
  record does not authorize COMPLETE status. M1d independent verification and
  permanent independent regression tests remain PENDING.
- Runtime model identity remains unverified. Provenance stripping/verification,
  trusted controller execution evidence, numerical acceptance and sandbox safety
  retain their M2–M6 assignments. No candidate code was executed.
- Initial model provenance normally remains unavailable: put_artifact requires
  sequence zero, while verified initial model evidence would need to pre-exist
  it. There is intentionally no new public pre-creation artifact-bootstrap API;
  per-attempt runtime observations can carry evidence after normal publication.
- No automatic cleanup, recovery, garbage collection, locking/concurrency,
  migrations, signatures, compression or database was introduced. Filesystem
  assumptions and fsync limits are documented in the module and storage README.

### Supplemental round — results accounting and operational documentation

- Status remains READY FOR VERIFICATION — orchestrator review; M1d PENDING.
- Agent: senior-coder; configured model `openai-direct/gpt-6.1-sol`; override
  none; runtime model not verified. Branch `benchmark-harness-development`,
  HEAD `193a83b`; all prior working changes preserved.
- Orchestrator reported no blocking defects in storage.py or the trial.py
  correction. This is orchestrator-supplied review evidence, not independent
  acceptance by senior-coder.
- Authorized changes this round: only `docs/storage/README.md` and this ledger.
  Source modules and all tests were left byte-identical to the round's start,
  confirmed with before/after `git hash-object` for storage.py, trial.py,
  test_storage.py and test_trial.py. No dependency/configuration changes,
  downloads, installs, candidate execution, commits or branch changes.
- Corrected the execution/authorization account above without erasing the prior
  wording; preserved both actual question-tool answers and distinguished them
  from the rejected shell permission. The README's pre-authorization creation
  and current supplemental user authorization are recorded explicitly. No
  results removal/modification was attempted in this round.
- Expanded the README against actual source: layout/IDs, canonical Decimal
  preservation, idempotent retries versus sequence-only successors, all eleven
  evidence locations, filesystem modes/no-follow access, publication/durability,
  configurable accounting and read bounds, every current finding code and
  non-destructive investigation steps, explicit recovery cases, public API
  example and operational limitations. It documents terminal artifact writes,
  permanently refused incomplete creation directories and the deferred M2
  creation-evidence bootstrap problem.
- Accuracy qualification: only file-publication interruption is covered by the
  orphan-temp guarantee. The complete lifecycle can also retain complete
  unreferenced artifacts or incomplete creation directories. The README states
  this explicitly rather than promising that all interruption residue is temps.
  No code change was needed or made.
- The README example was exercised through
  `uv run --locked --no-sync --offline python -` (example supplied on stdin,
  with an additional absolute-root assertion and success message): exit 0,
  `README example passed (temporary root only)`. Only disposable temporary
  fixture data was created; no candidate/model/API execution occurred.
- Required focused command:
  `uv run --locked --no-sync --offline pytest -q tests/test_trial.py tests/test_storage.py --durations=5`
  — exit 0, `292 passed in 1.68s`; 196 trial and 96 storage cases, zero
  failures/skips. Slowest: trial byte boundary 0.42 s, storage lifecycle 0.10 s,
  runtime-model evidence case 0.07 s; remaining top-five cases 0.05 s each.
- Initial supplemental full gate: README Python-example formatting caused
  `ruff format --check .` to exit 1 (`1 file would be reformatted, 24 files
  already formatted`); the other four commands exited 0, with 482 tests passed.
  Corrected only that README code block and repeated the full gate:

| Exact command | Exit | Verbatim key output |
| --- | ---: | --- |
| `uv run --locked --no-sync --offline ruff format --check .` | 0 | `25 files already formatted` |
| `uv run --locked --no-sync --offline ruff check .` | 0 | `All checks passed!` |
| `uv run --locked --no-sync --offline mypy` | 0 | `Success: no issues found in 11 source files` |
| `uv check --locked --no-sync --offline --ty-version 1.4.0` | 0 | `All checks passed!` (standard experimental-command warning) |
| `uv run --locked --no-sync --offline pytest -q` | 0 | `482 passed in 2.43s` |

- Full counts: 482 collected/passed, zero failed/skipped; no tests added or
  changed in this supplemental round. All required checks ran.
- `shasum uv.lock` — exit 0:
  `d2ffc7ee26e854c7cb66bee45562eb6d2c816cd5  uv.lock` (unchanged).
- `git diff --check` — exit 0, no output.
- `git status --short` — exit 0, same paths as the round's start:
  ```text
   M docs/development-progress.md
   M src/model_benchmarks/trial.py
   M tests/test_trial.py
  ?? docs/storage/
  ?? src/model_benchmarks/storage.py
  ?? tests/test_storage.py
  ```
  Source/test entries above are preserved initial-round changes, not additional
  supplemental modifications.
- `ls -la results` — exit 0, unchanged empty directory:
  ```text
  total 0
  drwxr-xr-x   2 richardkopcke  staff   64 Dec 13 21:09 .
  drwxr-xr-x  19 richardkopcke  staff  608 Dec 13 21:55 ..
  ```
  Before/after stat also matched: birth 2026-12-13 21:09:38, inode 27209322,
  mode drwxr-xr-x, mtime 1797214178. The directory was neither removed nor
  modified. There is no README inside it.
- Remaining issues: no supplemental implementation blocker; previously
  documented limitations remain. Next action is orchestrator review and M1d
  independent acceptance, not self-authorized COMPLETE status.

## Next action

Orchestrator review of MB-M1C-001, then M1d independent acceptance verification.
