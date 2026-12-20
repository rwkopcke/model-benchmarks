# M5 plan

- Milestone: M5 (candidate execution and external judgment)
- Report type: final planning report
- Date: 2026-12-19
- Verbatim copy of the orchestrator's final report.

## Summary

M5 runs a model's B1 response inside the M4 sandbox against the 142 frozen r1 cases and judges the results on the host. Expected answers never enter the container. The design was prepared by planner (MB-M5-SPEC-001, configured `anthropic-direct/claude-opus-5-5`, runtime not verified). The user approved decisions D1–D9 on 2026-12-19. D1 was approved in its hardened form after a follow-up review of isolation options.

## Approved decisions

- **D1 Authenticity: hardened trusted runner, same uid; M4 unchanged.**
  - The M4 `program` is a fixed, hash-pinned standard-library runner (`src/model_benchmarks/b1_runner_source.py`).
  - It sets `PR_SET_DUMPABLE=0` and `PR_SET_CHILD_SUBREAPER`.
  - It starts the candidate in a child process (`-I -S`, `close_fds=True`).
  - It sends one case at a time over a request pipe and reads exactly one framed reply per case from a separate result pipe.
  - It sends only the call arguments, never `case_id` or the case class.
  - Only the parent writes container stdout: one envelope that echoes a parent-held run nonce, the runner SHA-256, the ordered case IDs and `cases_sha256`.
  - The host verifies the nonce, runner hash, exact case set and count. It judges `return` cases from `float_hex` against the hidden expected values. Exception cases are judged from the child-reported class.
  - Required hardening:
    1. Per-case deadlines use `CLOCK_MONOTONIC` measured from before the request is written. The deadline is rechecked after every read, and late frames become `timeout`. The same rule applies to the runner budget. Timed-out cases are never retried. This defeats SIGSTOP of the parent by the child.
    2. Child frames may claim only `return` or `raise`. Only the parent assigns `timeout`, `crash`, `protocol_violation` and `not_executed_budget`; all are FAIL. An import failure is a candidate `crash` (FAIL), not `not_run`.
  - An advisory AST tamper scan flags `os.write`/`os.dup*`/fd access, `/proc`, `ctypes`, `sys.modules`/`builtins` mutation, `gc`/`inspect` frame access, `os._exit`, `os.kill`, `signal`, `importlib`/dynamic imports and `sys.path` changes. A flagged result cannot be published without human review. A flag is not an automatic FAIL.
  - Residual risk, documented:
    - The judged properties are black-box per-case outcomes. Any in-child spoof has an honest equivalent with the same judged result, so tampering yields no false PASS, provided hardening 1–2 hold and `PR_SET_DUMPABLE` works in the real container. M5h must verify both adversarially.
    - R9 (stdlib-only) can only mean "no evidence of violation".
    - If M5h shows the protections fail, the fallback is running the child under a separate uid (a change to the M4 policy). That fallback needs new user approval.
- **D2 Timeouts.**
  - 2 s per case and a 16 s runner budget, within the unchanged M4 limits (20 s run, 5 s grace).
  - Timeouts and budget exhaustion are the candidate's failure.
  - The per-case value is calibrated against the reference implementation in M5h. Changing it needs approval.
- **D3 Outcome-set schema v2.**
  - Adds the kinds `timeout`, `crash`, `protocol_violation` and `not_executed_budget`, plus `run_nonce`, `runner_sha256` and bounded diagnostics. All new kinds count as FAIL.
  - v1 stays readable and is judged as before. Unknown versions are rejected.
  - r1 case and expected files stay byte-identical. The rule is set before any comparative trial.
- **D4 Assignment in r1.**
  - The public B1 assignment and the response format go into r1 as public files with their own SHA-256. The frozen hidden files are unchanged.
  - Response format: exactly one fenced `python` block containing the module, plus an optional separately fenced test block.
  - If no block is present, or the blocks are ambiguous, the response is recorded with `record_no_code`.
  - The text is frozen, and its hash recorded in the ledger, before any trial.
- **D5 Pilot closure.**
  - M5 trials are first-attempt pilots, closed via `recover_interrupted` → ABORTED → INCOMPLETE_EVALUATION. `first_attempt_success` carries the result.
  - Pilots are not compared with M6 trials.
- **D6 Run-level classification.**
  - Once M4 preflight and lifecycle checks pass, these are a candidate FAIL (`RUNNER_DISRUPTED` / `MEMORY_LIMIT`): no valid nonce-bearing envelope, the run limit exceeded, or an OOM kill.
  - M4 preflight, CLI and lifecycle failures are NOT_EVALUATED (harness error).
- **D7 Candidate tests.** Extracted and stored as artifacts; not executed in M5 (M6).
- **D8 No live model API calls in M5.** Recorded or synthetic responses only. A live pilot needs a separate authorization covering the outer supervisor, credential halt, backoff and cost caps.
- **D9 Container G5 gate.** The trusted reference implementation must score 142/142 in the container before any candidate is judged. If it does not, work stops and is escalated. Tolerances are not loosened.

Rejected options:
- One container per case: about 3 min per candidate, up to about 1 h for a candidate that hangs on every case, with no scoring gain.
- Separate-uid child: requires root plus SETUID/SETGID/KILL capabilities and reopens M4. Held as the fallback.
- A per-case HMAC inside the candidate process.
- A seccomp filter applied in the child.
- Two cooperating containers.

## Sub-milestones

| ID | Deliverable | Depends on | Role | Size |
|---|---|---|---|---|
| M5a | Spec freeze (docs): M5 sections of `docs/b1-acceptance.md` and `docs/architecture.md`; public r1 assignment and response format with hash; runner protocol; outcome-set v2; classification table | approval | junior-coder (planner input) | M |
| M5b | Judge moved to `src/model_benchmarks/b1_judge.py` (v1 and v2, canonical bytes, runtime manifest-hash check); tests re-pointed | M5a | junior-coder | M |
| M5c | Trusted runner `b1_runner_source.py` and framing module, with hardening 1–2 | M5a | senior-coder | L |
| M5d | Response extraction and static tamper scan `b1_extract.py` | M5a | junior-coder | S–M |
| M5e | Host controller `b1_execute.py`: envelope, `SandboxSession.run`, nonce/hash/case-set checks, D6 mapping, judge | M5b, M5c | senior-coder | M–L |
| M5f | Trial integration and records (SCHEMA_VERSION 1, existing ArtifactKinds, environment tools: image digest, Colima/Docker versions, runner hash); D5 closure; offline replay | M5d, M5e | junior-coder | M |
| M5g | Trusted fixtures (reference, benign failures, adversarial) and an opt-in real-integration CLI | M5e, M5f | junior-coder; tester verifies | M |
| M5h | User-run real integration: container G5, adversarial suite, end-to-end replay | M5g | user; orchestrator reviews | S |
| M5i | Independent review, ledger, `docs/reports/M5-implementation.md` | M5h | advisor (if approved), junior-coder | S |

Adversarial fixtures are trusted, developer-written files. They run only inside the container in M5h, never on the host. They cover:
- forged stdout JSON;
- writes to `/proc/<ppid>/fd/1`;
- extra frames;
- wrong `float_hex`;
- a fake `ValueError` class;
- an `isinstance` patch;
- huge output;
- per-case and all-case infinite loops;
- sleeping at import;
- SIGSTOP of the parent;
- a `not_run` claim;
- `import numpy`;
- reading the parent's memory or environment;
- walking the filesystem;
- network access;
- a fork bomb;
- `kill(ppid)`;
- memory exhaustion.

## Records and versioning

- Trial records stay at SCHEMA_VERSION 1, using the existing `ArtifactKind` values:
  - `RAW_RESPONSE` for the response;
  - `CANDIDATE_CODE` for the extracted code;
  - `TEST_EVIDENCE` for the outcome set and the judge report;
  - `OTHER` for the scan and candidate tests.
- Every verification records the judge version, the outcome-set version and the runner hash.
- Unavailable measurements are null, never zero.

## Real execution

- No agent runs real containers or candidate code.
- The user runs M5h with an opt-in command given after M5g.
- M5 makes no live API calls.

## Risks

1. Linux libm may differ from macOS. Container G5 could fail, which blocks M5.
2. `PR_SET_DUMPABLE` may not hold under Colima or seccomp. If it does not, use the separate-uid fallback, which needs approval.
3. A 2 s per-case deadline may be tight. It is calibrated in M5h.
4. A real infrastructure failure misclassified as a candidate FAIL. M4 lifecycle checks run first.
5. The static scan is advisory and can be evaded.
6. The assignment text is the most consequential unfrozen item.

## Next action

The user approves MB-M5-AUTH-001 in `AGENTS.md`. M5a then starts.