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
| M1b-0 (`MB-M1B-000`) | junior-coder | READY FOR VERIFICATION — orchestrator review | Administrative documentation and locked offline gate adoption (this task). |
| M1b-0R | user | PENDING | User-captured reference configuration snapshots under `docs/reference/`; historical reference material only, not active configuration. |
| M1b-1 | junior-coder | PENDING | `errors.py`, `jsonio.py`, `schema.py`, and focused tests. |
| M1b-2 | senior-coder | PENDING | `trial.py` and focused tests. |
| M1c | senior-coder | PENDING | `storage.py` and focused tests. |
| M1d | tester | PENDING | Independent verification and permanent independent regression tests. |

## Task record: MB-M1B-000

- Status: READY FOR VERIFICATION — orchestrator review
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

## Next action

Orchestrator review of M1b-0, then the user step M1b-0R, then M1b-1.
