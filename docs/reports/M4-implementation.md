# M4 implementation report

- Milestone: M4 (restricted candidate-execution environment)
- Report type: final implementation report
- Date: 2026-12-20
- Verbatim copy of the orchestrator's final report.

## Summary

M4 is complete. Untrusted candidate code can now run inside a Docker container on a dedicated Colima VM, `mb-sandbox`, under the approved policy. The real-runtime self-test passed every check: 53 of 53 repetitions across R01–R13, on 2026-12-20. Evidence: `results/sandbox-selftest/20261220T021319Z-cc15bd6fb86a40c2b50758eff771b4cc/`.

## What was built

- `src/model_benchmarks/sandbox.py`:
  - policy constants and limits;
  - the image pin;
  - CLI configuration with an exact environment;
  - the length-prefixed JSON envelope;
  - argv builders;
  - the `invoke_cli` process controller: own process group, bounded capture, deadline then SIGTERM/SIGKILL, verified reaping.
- `src/model_benchmarks/sandbox_runtime.py`:
  - preflight P0–P6, run before every run;
  - comparison of the container configuration against the policy;
  - `SandboxSession` run and recovery, with removal verified by label and by name;
  - session poisoning and a forced VM stop when cleanup cannot be verified.
- `src/model_benchmarks/sandbox_selftest.py`: the user-run real-runtime suite R01–R13, with an `--execute` opt-in, private evidence directories and a credential tripwire.
- Tests:
  - `tests/test_sandbox_policy.py`
  - `tests/test_sandbox_controller.py`
  - `tests/test_sandbox_runtime.py`
  - `tests/test_sandbox_selftest.py`
  - the fake Docker/Colima CLI and fixtures in `tests/fixtures/sandbox/`
- Docs:
  - the M4 section of `docs/architecture.md`
  - ledger entries in `docs/development-progress.md`

## Tasks, agents and models

Runtime models were not verified for any task.

| Task | Agent | Configured model | Independent verification |
|---|---|---|---|
| MB-M4-GOV-001 | junior-coder | openrouter-direct/amazon/ergo-1.0 | not required (governance docs) |
| MB-M4-SPEC-001 | planner | as configured | n/a |
| MB-M4A-001 policy, argv, envelope | junior-coder | openrouter-direct/amazon/ergo-1.0 | as recorded in ledger |
| MB-M4B-001 controller | senior-coder | openai-direct/gpt-6.1-sol | tester (openai-direct/gpt-6.1-terra): PASS after 2 corrections |
| MB-M4C-001 preflight, lifecycle | senior-coder | openai-direct/gpt-6.1-sol | tester: PASS after 2 corrections |
| MB-M4D-001 self-test | senior-coder | openai-direct/gpt-6.1-sol | tester: PASS after 2 corrections |
| MB-M4-PIN-001 image pin | junior-coder | openrouter-direct/amazon/ergo-1.0 | waived: two constants plus their test; validated by real run |
| MB-M4-FIX-001 absent Entrypoint | senior-coder | openai-direct/gpt-6.1-sol | waived: orchestrator diff review and gate rerun; validated by real run |
| MB-M4-FIX-002 errno names, R11 env values | senior-coder | openai-direct/gpt-6.1-sol | waived: orchestrator review and gate rerun; validated by real run |

## Real-runtime runs (user-executed)

1. `20261220T003017Z-…`: exit 3, all NOT_RUN. Preflight refused `image_mismatch`, because Docker 29 omits the empty image `Entrypoint` and preflight required it present and null. Fixed in MB-M4-FIX-001.
2. `20261220T004908Z-…`: exit 1, PASS 47 / FAIL 6. Both failures were self-test evaluator defects, not sandbox defects:
   - R07 compared the container's Linux EAGAIN (11) with the host's macOS value (35);
   - R11 did not allow `LC_CTYPE=C.UTF-8`, which CPython sets inside the container.
   Fixed in MB-M4-FIX-002.
3. `20261220T021319Z-cc15bd6fb86a40c2b50758eff771b4cc`: exit 0, PASS 53 / FAIL 0 / NOT_RUN 0, 238 s.

Environment: Colima 0.10.3 (lima 2.3.1), Docker CLI 29.10.2, Docker server 29.5.2, image `python:3.14.7-slim` linux/arm64 pinned to `sha256:51dafde81dbdb6ebde285137a295cf18a47ca95234fe388a343719cb97305b3d`.

## Verification gate (final, orchestrator, 2026-12-20)

- `uv run --locked --no-sync --offline ruff format --check .`: 73 files already formatted
- `uv run --locked --no-sync --offline ruff check .`: All checks passed!
- `uv run --locked --no-sync --offline mypy`: Success: no issues found in 48 source files
- `uv check --locked --no-sync --offline --ty-version 1.4.0`: All checks passed!
- `uv run --locked --no-sync --offline pytest -q`: 3343 passed in 86.28 s

## Confirmed by the real run (previously UNVERIFIED)

- `colima list --json` field names.
- Socket path `~/.colima/mb-sandbox/docker.sock`.
- No host mounts in the VM.
- The `colima ssh` mountinfo read.
- Container interpreter `/usr/local/bin/python3` (3.14.7, aarch64).
- Inspect spellings for Healthcheck, SecurityOpt, RestartPolicy, Tmpfs and Ulimits.
- Docker 29 omits several empty fields, which confirms the absent-equals-empty decision.
- The anchored name filter works.
- No network.
- Read-only root.
- `/tmp` tmpfs: 64 MiB cap, noexec.
- fsize limit enforced.
- uid/gid 65534 with zero capabilities, NoNewPrivs and seccomp.
- OOM kill.
- pids limit.
- Deadline kill: 10 of 10.
- Output truncation.
- Envelope round trip.
- Environment: image variables plus HOME, HOSTNAME and LC_CTYPE only.
- Crash recovery without stopping the VM: 10 of 10; the orphaned client exited.

## Remaining limitations (non-blocking)

- Not claimed: hard real-time timeout guarantees, VM-escape resistance, or authenticity of candidate results (M5).
- `colima stop --force` on cleanup failure was not exercised.
- `/mnt/lima-cidata` contents were not inspected.
- The R13 time bound (320 s) is generous; observed runs took about 1 s.
- Darwin zombie-group EPERM suppression assumes the CLIs are not setuid.
- The offline test suite takes about 86 s (it was about 39 s before M4).
- The self-test must be rerun after any change to Colima, Docker, the image or the sandbox configuration. Changing the image pin requires user approval.
- Costs are unavailable.

## Next action

M5 (B1 integration through the sandbox, outcome authenticity, timeout outcome kind) requires separate user authorization.
