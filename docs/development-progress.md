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
| M1b-1 (`MB-M1B-001`) | junior-coder | REOPENED — READY FOR VERIFICATION — orchestrator review | `errors.py`, `jsonio.py`, `schema.py`, and focused tests; corrections in `MB-M1B-001-R2` await orchestrator review. |
| M1b-2 | senior-coder | PENDING | `trial.py` and focused tests. |
| M1c | senior-coder | PENDING | `storage.py` and focused tests. |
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

- Status: REOPENED — READY FOR VERIFICATION — orchestrator review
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

- Status: REOPENED — READY FOR VERIFICATION — orchestrator review.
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

## Next action

Orchestrator review of reopened M1b-1 (`MB-M1B-001-R2`). M1b-2, M1c, and
M1d remain PENDING.
