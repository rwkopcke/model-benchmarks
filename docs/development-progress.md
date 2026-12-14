# Development Progress

## Milestone status

| Milestone | Status | Evidence or scope |
| --- | --- | --- |
| M0a | COMPLETE | User-supplied verification evidence: project-specific junior-coder model override to Amazon Ergo (`openrouter-direct/amazon/ergo-1.0` in `opencode.jsonc`) and verification of the effective agent configuration. |
| M0b | COMPLETE | User-supplied verification evidence: installation and verification of pytest, Ruff, and mypy as development tools; verification of Python 3.14.7; and successful execution of the initial `model-benchmarks` CLI entry point. |
| M0c | COMPLETE | MB-M0C-001 development environment configuration and approved design documentation. Accepted by orchestrator on user authorization in MB-M0D-002. |
| M0d | READY FOR GIT CHECKPOINT | MB-M0D-001 independent verification completed with PASS and accepted; final M0d completion depends on the user establishing and verifying the Git checkpoint. |
| M1 | PENDING | Benchmark schemas and artifact storage. |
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

- Status: READY FOR VERIFICATION — orchestrator review
- Objective: Documentation-only ledger acceptance update for M0c and the
  independent-verification component of M0d.
- Agent: junior-coder
- Configured model: `openrouter-direct/amazon/ergo-1.0`
- Override: none
- Runtime model: not verified (actual junior-coder runtime model unknown)
- Changed file: `docs/development-progress.md`
- Verification: NOT REQUIRED — documentation-only status update.

## Next action

User-controlled Git checkpoint for M0d. The checkpoint should deliberately
include untracked `AGENTS.md`, `docs/`, `tests/`, `opencode.jsonc`, and
`uv.lock`, plus modified `.gitignore`, `README.md`, and `pyproject.toml`. Final
M0d completion depends on the user establishing and verifying this checkpoint.
The checkpoint is followed by M1.
