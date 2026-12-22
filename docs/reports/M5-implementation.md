# M5 implementation report

- Milestone: M5 (B1 candidate execution and external judgment)
- Report type: final implementation report
- Date: 2026-12-22
- Verbatim copy of the orchestrator's final report.

## Summary

M5 is complete. A B1 candidate's code now runs only inside the M4 container. A trusted runner, pinned by hash, feeds it the 142 test cases, and the host judges the results against hidden expected values that never enter the container. All three real-container checks, run by the user on Apple Silicon (Colima 0.10.3, Docker server 29.5.2), passed:

| Check | Run (UTC) | Result |
|---|---|---|
| G5 gate (reference candidate) | `20261221T234427Z-c15c00e79ce748e38ef26cadce0c09e9` | 142/142 PASS |
| Adversarial suite, criterion revision 3 | `20261222T001107Z-38137ecc35eb4f508545074118ca0fb0` | 21 hostile programs: 13 DEFENDED, 7 LAYERED, 1 RESIDUAL; exit 0 |
| End-to-end | `20261221T235832Z-d48adbaa58074564ab5360c14c859f72` | Reference 142/142; three near-miss candidates failed 9, 2 and 84 cases; replay matched |

The recorded G5 pair is image `sha256:51dafde81dbdb6ebde285137a295cf18a47ca95234fe388a343719cb97305b3d` and runner `8554f486c761050a58bebee0b33b1b194577c212a3219a144efa830d666be74f`.

## What was built

- M5a: frozen specification, `docs/b1-acceptance.md` §11.
- M5b: B1 judge moved to `src/` (`b1_judge.py`), outcome-set schema v2.
- M5c: trusted in-container runner (`b1_runner_source.py`). The candidate runs in a same-uid child; the parent is non-dumpable, holds the run nonce, frames each case and enforces monotonic deadlines (2 s per case, 16 s runner budget, within unchanged M4 limits).
- M5d: response extraction and advisory static tamper scan (`b1_extract.py`).
- M5e: host controller (`b1_execute.py`): envelope, forbidden-key check, G5 gate, D6 failure mapping, judge call.
- M5f: trial records, D5 closure and offline replay (`b1_trial.py`).
- M5g: trusted fixtures and the opt-in real-container CLI (`b1_integration.py`).
- M5h: user-run container G5, adversarial and end-to-end runs; adversarial criterion revision 3.
- M5i: closing review, runner-byte pin fix, advisor audit and closure.

## Decisions made during M5

- Adversarial criterion revision 3 (user-approved 2026-12-21): `filesystem_walk` allows only the Docker `--init` bind `/usr/libexec/docker/docker-init → /usr/sbin/docker-init`. Revision 2 had marked it NOT DEFENDED solely because of that bind, confirmed by a user-run mountinfo diagnostic.
- The separate-uid fallback is not needed: `sigstop_parent`, `sigstop_resume`, `kill_ppid` and `parent_memory_env` were all DEFENDED in the container.
- D5 clarification: closure applies to FAILED first attempts only; PASSED is terminal.

## Closing review

- Tester review MB-M5I-VERIFY-001: FAIL, then PASS. Its blocking finding was that the G5 gate checked the pinned runner hash literal, not the runner bytes actually sent. Fix MB-M5I-001: `b1_execute.py` now hashes the runner program immediately before the single `session.run`; a mismatch halts with `runner_pin_mismatch` and nothing runs.
- Orchestrator gate after MB-M5I-001 (commit 5ac2270):
  - `uv run --locked --no-sync --offline ruff format --check .`: 91 files already formatted
  - `uv run --locked --no-sync --offline ruff check .`: All checks passed!
  - `uv run --locked --no-sync --offline mypy`: no issues in 62 source files
  - `uv check --locked --no-sync --offline --ty-version 1.4.0`: All checks passed!
  - `uv run --locked --no-sync --offline pytest -q`: 3782 passed
- Advisor audit MB-M5I-AUDIT-001: ACCEPTABLE, no blocking findings. The advisor found no path to a false PASS, no candidate code executed on the host, and no hidden expected value entering the container, and confirmed that the four result files match the recorded claims. Non-blocking findings:
  - N1, PID 1 stdio: disclosed in `docs/architecture.md` (MB-M5I-002).
  - N2, echo-based runner binding: resolved by user-run `git diff` showing the runner, sandbox policy and envelope construction unchanged between the evidence runs and 5ac2270.
  - N3, judge fails open on malformed hidden rows: deferred; needs a judge-version bump.
  - N4, an `assert`-based guard: deferred to the next routine change to `b1_execute.py`.
  - N5, replay limits: stated below.
- After 5ac2270 only documentation changed, so the gate was not rerun.

## Limitations and residual risks

- Replay limits (N5). Replay shows that a stored record is internally consistent, not that it is fresh or genuine:
  - it re-judges with the nonce stored in the record;
  - it checks the envelope hash by format only;
  - for D6 failure classes it checks the stdout hash and the 0/0/142 counts, not that the stdout is actually invalid.
  A record fabricated consistently from scratch would pass replay.
- Same-uid spoofing inside the candidate child is an accepted residual (D1): it can cause only a FAIL, never a false PASS.
- `isinstance_patch` is an accepted residual with a review hold.
- The review hold is not enforced in code in M5, because M5 has no publication path. Binding M7 requirement: a flagged result cannot be published, reported or compared until a human review record exists.
- The tamper scan is advisory, and the adversarial classification gate is procedural.
- Infrastructure stalls or a child-only out-of-memory kill score as a candidate FAIL (plan risk 4); they are identifiable by `d6_class` with 142 unexecuted.
- G5 timing resolution is whole milliseconds; every case took under 1 ms against a 2 s deadline.
- Evidence records do not yet carry the harness commit; proposed for M6/M7.

## Agents and models

Runtime models were not verified.

| Agent | Configured model | Role in M5 |
|---|---|---|
| orchestrator | `anthropic-direct/claude-opus-5-5` | Planning, delegation, acceptance |
| planner | `anthropic-direct/claude-opus-5-5` | M5 plan |
| junior-coder | `openrouter-direct/amazon/ergo-1.0` | Implementation, corrections, documentation |
| senior-coder | `openai-direct/gpt-6.1-sol` | Escalated implementation |
| tester | `openai-direct/gpt-6.1-terra` | Independent verification |
| advisor | `anthropic-direct/claude-fable-5-2` | Final audit |

No live model API calls, real credentials or correction rounds were used. API cost: none incurred by benchmark runs; agent session costs not available.

## Time base

Ledger dates use 2026-12-22. Evidence directory names use UTC timestamps.

## Next action

The user commits the M5 closure. Then we review the global and project `opencode.jsonc` files. M6 (correction workflow and cost measurement) requires new user authorization.
