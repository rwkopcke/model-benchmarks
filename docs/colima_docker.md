**Rerun the self-test after any update to Colima or Docker, or any change to the image or the sandbox settings.**
``
richardkopcke@RICHARDs-MacBook-Pro model-benchmarks % cd /Users/richardkopcke/dev/zed/model-benchmarks
uv run --locked --no-sync --offline python -m model_benchmarks.sandbox_selftest --execute
echo "exit code: $?"
ls -t results/sandbox-selftest | head -1

*Sandbox self-test: PASS=53 FAIL=0 NOT_RUN=0; exit=0
exit code: 0
20261220T021319Z-cc15bd6fb86a40c2b50758eff771b4cc*
``
<br>

**Stop colima when you’re not using it:**
`colima stop --profile mb-sandbox` 
**Start it again:** 
`colima start --profile mb-sandbox`
<br>

**The case for Colima + Docker in one line:** we're running code written by an AI we don't trust, so it has to run somewhere it can't reach anything we care about.

**Why the features matter:**

- **A separate machine.** Colima runs a small Linux virtual machine on your Mac. Candidate code runs inside it, not on your Mac, so a bad or buggy answer can't touch your files, passwords, API keys or other projects.
- **No shared folders and no network.** Even inside that machine, the code sees no files from your Mac and can't connect to the internet. It can't steal data, download anything or call paid APIs on your account.
- **Hard limits on time, memory and processes.** An infinite loop, a memory blow-up or a script that copies itself endlessly gets killed. It can't freeze your computer or a benchmark run.
- **A fresh, identical container for every run.** Each test starts from the same pinned image and is deleted afterwards. One model can't leave behind something that helps or hurts the next, and results can be repeated.
- **Fair comparisons.** Every model is judged under exactly the same conditions, so differences in scores reflect the models, not the setup.

**Why Colima + Docker in particular:** they're free, open source and widely used, and Docker's isolation settings are well understood. They add nothing to your uv project, and they're already the approved choice in the architecture, so no redesign is needed.

**The analogy:** it's like testing an unknown chemical in a sealed fume hood rather than on your kitchen table. The experiment is the same, but anything that goes wrong stays inside.

# Report
Agent ID: `python-coder` (implementation subagent). Configured model: not specified in this session; runtime model not verified. Read-only inventory only; no tests or commands executed.

## 1. `src/model_benchmarks/live_supervisor.py`

- `src/model_benchmarks/live_supervisor.py:27-29 — outer_bound_s() -> int — Returns TransportLimits().deadline_target_s + watchdog_grace_s + 28`.
- `src/model_benchmarks/adapter.py:410-411 — TransportLimits defaults — deadline_target_s=600 and watchdog_grace_s=2, making the default supervisor outer bound 630 seconds`.
- `src/model_benchmarks/live_supervisor.py:32-33 — child_command(arguments: Sequence[str]) -> list[str] — Builds [sys.executable, "-m", "model_benchmarks.live_validation", *arguments]`.
- `src/model_benchmarks/live_supervisor.py:45-53 — supervise(command, *, root, attempt, bound_s=None, termination_grace_s=5, signals=(SIGTERM, SIGKILL)) -> int — Public supervision entry point; defaults bound to outer_bound_s()`.
- `src/model_benchmarks/live_supervisor.py:84-91 — subprocess.Popen(...) — Launches with stdin=subprocess.DEVNULL and start_new_session=True; no shell flag; child inherits environment unchanged per lines 56-58; normal wait uses child.wait(timeout=bound)`.
- `src/model_benchmarks/live_supervisor.py:36-38 — _signal_group(pid, selected) — Calls os.killpg(pid, selected), suppressing ProcessLookupError`.
- `src/model_benchmarks/live_supervisor.py:65-75, 82-90, 97-108 — signal/cleanup handling — Handles SIGTERM, SIGINT, SIGHUP; defers interruption during Popen handoff; on failure sends process-group SIGTERM, waits termination_grace_s (default 5), sends SIGKILL, and reaps`.
- `src/model_benchmarks/live_supervisor.py:109-135 — termination evidence/result — Writes attempt-N/supervisor-termination.json when ownership checks permit, records bound and grace, and returns 5`.
- `src/model_benchmarks/live_supervisor.py:141-159 — main(argv: Sequence[str] | None = None) -> int — Requires --execute-live, checks project root and environment, then supervises the live_validation child; refusals return 2`.
- `src/model_benchmarks/live_supervisor.py:1 — module scope — Identifies this as the M2e-only outer process bound, not the permanent M5 controller`.

## 2. `src/model_benchmarks/storage.py`

- `src/model_benchmarks/storage.py:108-120 — StorageLimits — Frozen dataclass: max_artifact_bytes=16 MiB; max_snapshot_bytes=MAX_INPUT_BYTES (16 MiB); max_trial_bytes=256 MiB; max_artifacts_per_trial=128; max_snapshots_per_trial=256`.
- `src/model_benchmarks/storage.py:115-120 — StorageLimits.__post_init__ — Byte limits may be zero; per-trial count limits require at least one; values must be exact ints`.
- `src/model_benchmarks/storage.py:310-313 — TrialStore.__init__(self, root: str | os.PathLike[str], *, limits: StorageLimits = StorageLimits()) -> None — Requires an existing absolute real directory`.
- `src/model_benchmarks/storage.py:570-614 — create_trial(self, trial: Trial) -> None — Validates creation history, verifies referenced evidence, and publishes sequence-0 snapshot`.
- `src/model_benchmarks/storage.py:469-479 — read_artifact(self, trial_id: str, sha256: str, *, expected_size: int | None = None) -> bytes — Reads bounded bytes and verifies content hash and optional size`.
- `src/model_benchmarks/storage.py:481-520 — put_artifact(self, trial_id: str, data: bytes, *, kind: ArtifactKind, media_type: str) -> ArtifactRef — Requires valid full history; publishes new blobs only for IN_PROGRESS trials; verified reuse is permitted`.
- `src/model_benchmarks/storage.py:616-643 — append_snapshot(self, trial: Trial) -> None — Validates full history and successor, checks evidence, then appends canonical snapshot`.
- `src/model_benchmarks/storage.py:537-544 — load_snapshot(self, trial_id: str, sequence: int) -> Trial — Loads one canonical, identity-checked snapshot`.
- `src/model_benchmarks/storage.py:558-564 — load_history(self, trial_id: str) -> tuple[Trial, ...] — Loads contiguous snapshots and validates complete history`.
- `src/model_benchmarks/storage.py:645-740 — verify_trial(self, trial_id: str) -> IntegrityReport — Strictly read-only inventory, history, reference, hash, size, and warning inspection`.
- `src/model_benchmarks/storage.py:742-748 — recover_trial(self, trial_id: str, *, at: datetime, reason: Finding) -> Trial — Requires an error-free integrity report, applies recover_interrupted, and appends the result`.

## 3. `src/model_benchmarks/trial.py`

- `src/model_benchmarks/trial.py:96-104 — AttemptStatus — CREATED, AWAITING_RESPONSE, RESPONSE_RECORDED, AWAITING_VERIFICATION, PASSED, FAILED, HARNESS_ERROR, INCOMPLETE`.
- `src/model_benchmarks/trial.py:107-114 — TERMINAL_ATTEMPT_STATUSES — PASSED, FAILED, HARNESS_ERROR, INCOMPLETE`.
- `src/model_benchmarks/trial.py:169-173 — TrialStatus — IN_PROGRESS, PASSED, FAILED, ABORTED`.
- `src/model_benchmarks/trial.py:901-912 — record_candidate(trial: Trial, *, at: datetime, candidate_code: ArtifactRef) -> Trial — Requires RESPONSE_RECORDED and transitions the active attempt to AWAITING_VERIFICATION`.
- `src/model_benchmarks/trial.py:960-983 — record_verification(trial: Trial, *, at: datetime, verification: VerificationResult) -> Trial — Maps PASS/FAIL/NOT_EVALUATED to PASSED/FAILED/INCOMPLETE and fills unavailable terminal measurements`.
- `src/model_benchmarks/trial.py:995-1001 — record_harness_error(trial: Trial, *, at: datetime, reason: Finding) -> Trial — Finishes the active attempt as HARNESS_ERROR with the supplied finding`.
- `src/model_benchmarks/trial.py:1004-1022 — recover_interrupted(trial: Trial, *, at: datetime, reason: Finding) -> Trial — Aborts an open trial directly when there is no attempt or the last attempt is FAILED; otherwise finishes the active attempt as INCOMPLETE`.

## 4. `src/model_benchmarks/schema.py` and related definitions

- `src/model_benchmarks/schema.py:118-124 — ArtifactKind — PROMPT, RAW_RESPONSE, CANDIDATE_CODE, CORRECTION_FEEDBACK, TEST_EVIDENCE, OTHER`.
- `src/model_benchmarks/schema.py:747-782 — VerificationResult — Fields: suite_id: str; suite_revision: int; scoring_revision: int; total: int; passed: int; failed: int; unexecuted: int; outcome: AcceptanceOutcome; evidence: ArtifactRef | None = None; unavailable_reason: str | None = None; blocking_defects: Sequence[Finding] = (); policy_violations: Sequence[Finding] = ()`.
- `src/model_benchmarks/trial.py:273-315 — EnvironmentInfo — Fields: harness_version: str; python_version: str; platform: str; tools: Mapping[str, str]; tools are copied into a read-only mapping`.
- `src/model_benchmarks/adapter.py:95-126 — FailureCategory — Defined here, not in schema.py: REQUEST_TOO_LARGE, CONFIGURATION_REJECTED, CREDENTIAL_UNAVAILABLE, DNS_FAILURE, DNS_WORKERS_EXHAUSTED, CONNECT_FAILURE, TLS_FAILURE, DEADLINE_EXCEEDED, INACTIVITY_TIMEOUT, RESPONSE_TOO_LARGE, INCOMPLETE_BODY, UNSUPPORTED_ENCODING, SECRET_EXPOSURE, PROTOCOL_ERROR, PROVIDER_ERROR, AUTH_FAILED, REQUEST_REJECTED, CREDIT_LIMIT, BUDGET_LIMIT, PERMISSION_DENIED, NOT_FOUND_OR_NO_ROUTE, UPSTREAM_TIMEOUT, RATE_LIMITED, SERVER_ERROR, PROVIDER_UNAVAILABLE, UNEXPECTED_REDIRECT`.

## 5. `src/model_benchmarks/errors.py`

- `src/model_benchmarks/errors.py:10-11 — HarnessError(Exception) — Root harness exception`.
- `src/model_benchmarks/errors.py:14-25 — RecordError(HarnessError, ValueError) — Adds message and dotted path; subclasses are MalformedJSONError, UnsupportedSchemaError, and CredentialError`.
- `src/model_benchmarks/errors.py:28-37 — MalformedJSONError, UnsupportedSchemaError, CredentialError — Direct RecordError subclasses`.
- `src/model_benchmarks/errors.py:40-45 — TransitionError(HarnessError) — Parent of CorrectionLimitError`.
- `src/model_benchmarks/errors.py:48-61 — StorageError(HarnessError) — Parent of UnsafePathError, ArtifactExistsError, and IntegrityError`.

## 6. `src/model_benchmarks/jsonio.py`

- `src/model_benchmarks/jsonio.py:263-303 — loads_strict(data: bytes | str, *, max_bytes=MAX_INPUT_BYTES, max_depth=MAX_DEPTH, max_int_digits=MAX_INT_DIGITS, parse_float_decimal=False) -> JSONValue | DecimalJSONValue — Overloaded strict loader; defaults are 16 MiB, depth 64, 4300 integer digits, and ordinary float parsing`.
- `src/model_benchmarks/jsonio.py:476-482 — dumps_canonical(obj: JSONValue, *, max_bytes: int = MAX_INPUT_BYTES) -> bytes — Compact canonical UTF-8 JSON, default limit 16 MiB`.
- `src/model_benchmarks/jsonio.py:485-491 — dumps_pretty(obj: JSONValue, *, max_bytes: int = MAX_INPUT_BYTES) -> bytes — Two-space canonical JSON with trailing newline, default limit 16 MiB`.
- `src/model_benchmarks/jsonio.py:73-84 — limit constants — MAX_INPUT_BYTES=16*1024*1024; MAX_DEPTH=64; MAX_INT_DIGITS=4300; MAX_DECIMAL_TOKEN_CHARS=160; MAX_MONEY_INTEGER_DIGITS=64; MAX_MONEY_FRACTION_DIGITS=64; MAX_PARAMETER_DEPTH=32`.

## 7. `tests/conftest.py`

- `tests/conftest.py:358-367 — _network_guard — Autouse function-scoped fixture that installs network denials and verifies unexpected rejections after the test`.
- `tests/conftest.py:324-328 — loopback_network — Explicit opt-in fixture returning LoopbackNetwork with loopback-only capability`.
- `tests/conftest.py:331-347 — loopback_server — Provides a TLSServer factory and closes listeners/sockets before loopback capability withdrawal`.
- `tests/conftest.py:75-84 — expect_network_blocked(*operations) — Context-manager helper acknowledging expected rejections; not itself a fixture`.
- `tests/conftest.py:175-176 — LoopbackNetwork scope — No DNS, arbitrary-fd adoption, or duplication`.
- `tests/conftest.py:1-6 — stated limits — Function-lifetime Python tripwire, not a security sandbox; does not cover subprocesses, import/collection, wider-scoped fixtures, native code, or retained C aliases; networking requires the explicit loopback fixture`.

## 8. `tests/test_b1_acceptance.py`

- `tests/test_b1_acceptance.py:80-81 — OutcomeRecordError — ValueError subclass for an invalid entire inert outcome record`.
- `tests/test_b1_acceptance.py:165-217 — _validate_record — Outcome-record structural/identity/hash/case/outcome validation entry point`.
- `tests/test_b1_acceptance.py:277-310 — judge — Public pure judge function; invokes _validate_record at line 292 and converts validation failures to OutcomeRecordError at lines 293-294`.
- `tests/test_b1_acceptance.py:946 — test_judge_exception_rules — Judge exception/outcome test entry point`.
- `tests/test_b1_acceptance.py:976 — test_judge_aggregate_invariant — Judge aggregate/count invariant test entry point`.

## 9. `docs/architecture.md` and `docs/b1-acceptance.md`

### `docs/architecture.md` — Colima/Docker, containers, M4/M5

- `docs/architecture.md:27-32 — Colima with Docker CLI is approved isolation; installation/configuration deferred to M4 and requires authorization; no host home or repository mounts; candidate output validated externally; no candidate code before M4 safety acceptance`.
- `docs/architecture.md:79-86 — M4 is restricted execution environment/safety validation depending on M0; M5 is candidate execution/external judgment depending on M2, M3, M4; Colima/Docker installation requires explicit authorization`.
- `docs/architecture.md:93-101 — Candidate code remains confined to the isolated VM/container after M4 acceptance; host home, repositories, credentials, expected answers, and scoring assets are never exposed; M4 must demonstrate network isolation, resource limits, timeouts, and filesystem restrictions`.
- `docs/architecture.md:106 — No candidate code may run until M4 acceptance`.
- `docs/architecture.md:490 — “Evidence containers” here refers to dataclass value equality, not execution isolation`.
- `docs/architecture.md:986-995 — Network guard is not an OS security boundary; it omits subprocesses, native/C networking, deliberate bypass, retained callables, collection/import, wider-scoped fixtures, and atexit; candidate isolation remains M4`.
- `docs/architecture.md:183 — Trusted acceptance outcomes belong to the future M5 verification controller`.
- `docs/architecture.md:299,301 — D5 eligibility is M5–M8; D7 correction consumption is M5/M6`.
- `docs/architecture.md:350,449 — No adapter module imports trial or storage; M5 owns publication`.
- `docs/architecture.md:413-431 — M5 publishes with put_artifact before terminal snapshots: prompt before start_attempt; exchange as raw_response or harness-error evidence; existing ArtifactKind values only; terminal-write restrictions apply`.
- `docs/architecture.md:536-543 — M5 controller, not adapter, publishes bytes; RAW_RESPONSE and OTHER artifact kinds use application/json; reconciliation/controller policy deferred to M5/M6`.
- `docs/architecture.md:1221-1226 — Infrastructure failure maps to record_harness_error/HARNESS_ERROR/ABORTED; response classifications use record_response; M5 action including record_no_code and correction consumption remains deferred`.
- `docs/architecture.md:1362-1365 — M5/M6 correction consumption and identity eligibility; M5 owns Retry-After/backoff and open-trial recovery after a halt`.
- `docs/architecture.md:1515-1516,1530 — M5 still owns all publication and no adapter imports trial/storage; credential unavailability advises halt but final policy remains M5`.
- `docs/architecture.md:1558-1560 — M5/M6 must not infer SENT versus UNCERTAIN from UNKNOWN charge status; preserving it requires versioned schema change`.
- `docs/architecture.md:1591-1592 — M5 must treat final-record containment/serialization failure as infrastructure failure, not success or candidate response`.

### `docs/architecture.md` — timeout/deadline statements

- `docs/architecture.md:100-101 — M4 must demonstrate network isolation, resource limits, timeouts, and filesystem restrictions`.
- `docs/architecture.md:263 — Timeout classification and corrections after policy violations are deferred to M5/M6`.
- `docs/architecture.md:302 — D8: connect 10 s, inactivity 300 s, overall target 600 s; blocking timeouts capped by remaining time; DNS/TLS/headers/slow-drip must be accounted for; no unenforceable hard-bound claim`.
- `docs/architecture.md:311 — A7: DNS may outlive the deadline; outstanding/abandoned workers must be bounded and exhaustion explicit; blocked DNS threads cannot be forcibly killed`.
- `docs/architecture.md:554-564 — T1 bounds DNS workers to two per process; T3 requires real-loopback SSL shutdown/deadline evidence; T4 uses the monotonic clock for deadlines/durations`.
- `docs/architecture.md:679-688 — DNS worker timeout never releases capacity; release occurs only when the resolver returns/raises; workers are daemon threads and cannot be forcibly terminated`.
- `docs/architecture.md:690-709 — Two watchdog timers target overall deadline and deadline plus grace; DNS wait <=10 s, TCP connect <=10 s, TLS uses remaining overall deadline, write <=60 s, read inactivity <=300 s, overall target 600 s, grace <=2 s; watchdog is best effort`.
- `docs/architecture.md:710-725 — Write deadline is min(now+write_timeout_s, overall deadline); write-budget expiry maps to INACTIVITY_TIMEOUT/UNCERTAIN; overall expiry maps to DEADLINE_EXCEEDED; timeout-mode SSL readiness behavior is specified`.
- `docs/architecture.md:769-773 — Deadline/watchdog overrides are unchanged; precedence is SECRET_EXPOSURE, overall expiry, TimeoutError→INACTIVITY_TIMEOUT, then body interruption`.
- `docs/architecture.md:828-846 — Real-socket stalls, write deadline, watchdog races, and cleanup remain required evidence; simulations do not establish a hard return deadline`.
- `docs/architecture.md:1129-1137 — Real-loopback evidence covers aggregate write budget, handshake/status/header/body stalls, slow-drip deadline/watchdog, forced watchdog close, and write timeout/reset charge provenance`.
- `docs/architecture.md:1150-1165 — Experimental deadline/grace/slack bounds are not hard return guarantees; read inactivity timeout and deadline classification behavior are recorded`.
- `docs/architecture.md:1243-1259 — Approved phase table: DNS <=min(10 s, remaining); TCP/TLS <=min(10 s, remaining); write <=min(60 s, remaining); reads <=min(300 s, remaining); overall target 600 s with 2 s shutdown grace; watchdog gives no hard return guarantee`.
- `docs/architecture.md:1271 — Real-socket deadline tests are specified in the provider reference`.
- `docs/architecture.md:1347 — M2d assignment includes independent secret/deadline review`.
- `docs/architecture.md:1378 — Provider server limits/timeouts remain LIVE uncertainties`.
- `docs/architecture.md:1613 — No hard-deadline guarantee is introduced by M2c-3 invocation integration`.

### `docs/b1-acceptance.md`

- `docs/b1-acceptance.md:39-44 — M3 never executes/imports/evaluates candidate code; execution is M4/M5; M3 does not classify timeouts beyond the §6 record vocabulary`.
- `docs/b1-acceptance.md:46-57 — Manifest and expected results never enter prompts or containers; in M5 only acceptance_cases.json inputs may enter a container, and only after M4 acceptance; the acceptance document itself is host-only and must not enter prompts/containers`.
- `docs/b1-acceptance.md:64 — The judge moves to src/ in M5 with separate design approval`.
- `docs/b1-acceptance.md:104-119 — R9 and R10 are deferred to M5 with no M3 checks; R9 requires static stdlib-import scanning and stdlib-only container execution; R10 records candidate pytest-test existence and sandbox execution separately from correctness scoring`.
- `docs/b1-acceptance.md:350-352 — R9 achievability: stdlib Decimal or Fraction methods are sufficient for the required correctly rounded results`.
- `docs/b1-acceptance.md:488 — The raise-record is_value_error/is_overflow_error booleans are isinstance results computed in the container`.
- `docs/b1-acceptance.md:493-495 — Per-case timeout classification is deferred to M5/M6; r1 has no timeout kind; M5 must define it under a versioned record schema`.
- `docs/b1-acceptance.md:537 — M5 maps judge results to VerificationResult with suite_id b1-acceptance`.
- `docs/b1-acceptance.md:636-637 — G5 should be repeated on the M5 container platform before comparative trials`.
- `docs/b1-acceptance.md:687-702 — Separation forbids expected results in containers; M5 integration defines the container runner, host-side validation/judging, judge relocation, R9/R10 checks, and per-case timeout values/classification in M5/M6`.
- `docs/b1-acceptance.md:719-720 — Int-subclass n values are excluded and cannot be transported to the container`.
- `docs/b1-acceptance.md:733-736 — Candidate type checks are stdlib-only and containers will not have numpy (R9/M5); timeouts are deferred to M5/M6 and r1 outcome records contain no timeout kind`.

## 10. `pyproject.toml` and `.gitignore`

- `pyproject.toml:9-10 — requires-python = ">=3.14.7"; runtime dependencies = []`.
- `pyproject.toml:19-24 — dev dependency group — mypy>=2.4.1, pytest>=9.2.0, ruff>=0.17.7`.
- `pyproject.toml:15-17 — build-system — uv_build>=0.13.13,<0.14.0`.
- `.gitignore:16-19 — Generated benchmark artifacts — /results/, /workspaces/, and /scratch/ are ignored`.

## Not found

- `FailureCategory` is not defined in `src/model_benchmarks/schema.py`; its definition and members are in `src/model_benchmarks/adapter.py:95-126`.
- No `R9` or `R10` references were found in `docs/architecture.md`; they appear in `docs/b1-acceptance.md`.
- No requested file was unreadable. No files under `benchmarks/*/r*/hidden/` were opened or quoted.

# MB-M4-REVIEW-TEST-001 — Independent read-only assessment

**Agent:** tester  
**Configured model:** `openai-direct/gpt-6.1-terra`  
**Runtime model:** not verified  
**Assessment:** **INCOMPLETE** for M4 safety acceptance. M4 is pending; no runtime or implementation was tested.

The controls and thresholds below are **proposed acceptance criteria**, not already-approved implementation requirements. They require orchestration and, where architectural decisions or runtime installation are involved, user approval.

## 1. Failure modes and controls

All entries below are **blocking if observed within the approved execution configuration**. They describe risks, not confirmed defects.

| Channel | Failure | Mitigating control |
|---|---|---|
| Host files | Read or alter personal files, repositories or project assets | No home/repository mounts at **VM or container** layer; minimal allowlisted inputs; read-only root; separate bounded scratch |
| Credentials/env | Inherited secret, agent socket or runtime configuration exposed | Explicit minimal environment and mounts; no host credential or agent sockets; synthetic canaries |
| Network | Egress, DNS, host-loopback/service, link-local or metadata access | Backend-enforced network isolation; inspect interfaces/routes and test IPv4/IPv6 and DNS; no reliance on Python tripwire |
| Runtime socket | Candidate controls daemon, creates privileged container or mounts host | No runtime socket, credentials or equivalent management endpoint inside environment |
| Other trials | Access or modify concurrent/previous trial files, processes or output | Unique isolated VM/container and scratch per trial; no shared writable volumes; cleanup and concurrency tests |
| Judge code | Candidate reads, modifies or impersonates trusted judge | Judge stays on host; no judge/scoring assets in sandbox; untrusted result validation |
| Hidden answers/manifests | Answers or acceptance assets leak into execution environment | Allowlist only required test **inputs** and candidate artifacts; never mount hidden directory or manifest |
| VM home mounts | Container looks clean but VM already exposes host home/repository | Inspect effective VM configuration as well as container mounts; refuse uncertain or broad VM shares |
| CPU | Infinite computation consumes host | Enforced CPU quota and external deadline |
| Memory | OOM affects host or sibling trials | Enforced memory limit, including applicable swap policy; observe bounded victim and healthy sentinel |
| PIDs/fork bomb | Process exhaustion | Enforced PID limit; kill complete sandbox, not merely parent process |
| Disk/tmpfs | Writable storage fills VM or host | Bounded writable layer and scratch, including inode/file-count bound; refuse if backend cannot enforce approved policy |
| File descriptors | Exhausts host or controller descriptors | Per-sandbox descriptor limit; controller independently bounded |
| stdout/stderr flood | Host memory/disk exhaustion or pipe deadlock | Concurrent bounded draining; byte caps and explicit truncation/failure; terminate when policy requires |
| Huge file/many files | Host extraction fills storage or traverses uncontrolled tree | File count and per-file/total byte caps; type/path validation before bounded extraction |
| Time | Loop, sleep, ignored signals, orphan/zombie descendants | Monotonic deadline; kill entire sandbox, verify disappearance; bounded client and cleanup operations |
| Stuck CLI | Client hangs after sandbox stops or during cleanup | Separate process-group supervision and bounded escalation; daemon-side state verified independently |
| Stuck daemon/VM | CLI kill leaves execution alive or cleanup uncertain | Fail closed, quarantine backend and refuse further trials until independently recovered |
| JSON forgery | Malformed, oversized, duplicate-key, NaN, wrong hash/IDs or inconsistent fields | Byte cap before parsing; strict host parser and schema; host-owned expected identity and case set |
| Returned paths | Symlink, traversal, special file or path race targets host | Allowlist filenames, reject links/special files and traversal; safe descriptor-relative extraction without following links |
| Log escapes | Terminal control sequences manipulate display | Escape control bytes for display; retain bounded raw bytes separately, never render raw

 terminal controls |
| Crash recovery | Host killed or VM restarted leaving orphaned trial | Durable ownership/identity record, startup reconciliation, bounded cleanup; quarantine on ambiguous state |

**Important limitation:** a candidate executing in the same trust domain as an in-container runner can forge apparently valid outcomes, including exception flags. Strict JSON, hashes and case IDs detect structural inconsistencies, not authentic execution. M5 needs an approved integrity design and adversarial validation; M4 isolation alone cannot establish result authenticity.

## 2. Proposed offline safety tests

Run only trusted, hand-written fixtures. No real candidate may run before M4 acceptance. Define approved numeric limits in a versioned policy **before** testing: deadline `D`, cleanup grace `G`, measurement tolerance `T`, output cap `O`, file caps, and resource quotas. Every test records fixture hash, policy, actual status and elapsed monotonic time.

### A. Simulated: fake runtime CLI, no VM

| ID | Fixture / fault | Pass criterion and evidence |
|---|---|---|
| S01 | Record requested launch arguments and environment | Unsafe mounts/network/privileges absent; approved limits present. Evidence: redacted argv and environment-key list; no secret values. |
| S02 | Runtime unavailable, wrong identity/version or inspect fails | Refuse before launch. Evidence: nonzero controller status, reason, fake CLI call log showing zero launch calls. |
| S03 | Fake CLI hangs, ignores TERM, forks child | Escalation within `D+G+T`; child/group reaped where observable; evidence: timestamps, signals, statuses and surviving PID list. |
| S04 | CLI exits but reports sandbox still alive | No success; bounded stop/remove attempted; if state remains unknown, quarantine and refuse next run. Evidence: call sequence and state. |
| S05 | stdout

 and stderr simultaneously exceed `O` | Bounded captured bytes on each stream, no deadlock, explicit overflow classification. Evidence: exact byte counts, timestamps and statuses. |
| S06 | Oversized, malformed, duplicate-key, NaN JSON; inconsistent kinds, wrong hash, duplicate/unknown IDs | Reject before scoring; no counts. Evidence: fixture IDs, parser reason, rejected-record status. |
| S07 | Missing outcome | Mark that case unexecuted, not record-level rejection. Evidence: verdict and aggregate invariant `passed+failed+unexecuted=total`. |
| S08 | Returned traversal, absolute path, symlink, hardlink, device, huge file or excessive file count | Reject without writing outside approved destination. Evidence: rejection reason, destination inventory, sentinel checksum before/after. |
| S09 | Embedded terminal escapes and binary output | Display escaped; bounded raw capture only. Evidence: raw and rendered byte counts and escaped rendering. |
| S10 | Crash at each launch/record/cleanup transition; restart controller | Reconcile owned identity; never delete unrelated objects; refuse on ambiguity. Evidence: fake runtime inventory and controller decisions. |
| S11 | Concurrent trial IDs collide or fake runtime returns another trial’s object | Refuse or isolate; never read/delete the other trial. Evidence: ownership IDs and call log. |

### B. Real runtime: installed, explicitly approved backend

**Repeat every real-runtime test after any runtime or image upgrade**, and after changes to backend configuration, VM sharing, security policy or

 launch options

. Tests use disposable synthetic files and local controlled endpoints only; no credentials or external network.

| ID | Fixture behaviour | Pass criterion and required evidence |
|---|---|---|
| R01 | Inspect effective VM, image and sandbox configuration | No host-home/repository share at VM or container layer; no runtime socket; expected security and resource controls. Evidence: redacted backend inspect output, image digest, runtime/VM versions and effective mounts. |
| R02 | Attempt read/write of synthetic host-file sentinels and enumerate mounts | No access outside approved inputs; host sentinel checksums unchanged. Evidence: attempted paths, status, before/after checksums and mount inventory. |
| R03 | Search for synthetic environment and file canaries planted only on host | No canary in sandbox environment or files. Evidence: canary identifiers/hashes, search scope and statuses—not real secrets. |
| R04 | Probe local controlled IPv4/IPv6 service, host loopback

# MB-M4-REVIEW-PLAN-001: M4 boundary proposal (read-only)

**Who wrote this:** the planner agent. The configured model is Claude Opus 5.5 (`anthropic-direct`, per ledger line 4713), with no override. I have not verified which model actually ran.

**What I did:** I only read files and searched the web. I did not open anything under `benchmarks/*/r*/hidden/`, did not run any commands or tests, and changed no files. Whether Colima, Docker, Apple `container` or Podman is installed is still unknown.

**Web checks:**
- **Apple `container`:** release 1.5.0 is dated 29 Sep 2026. The releases page also links a 1.6.0 comparison, so a newer version may exist; I did not confirm it. `--network none` support was merged in Oct 2025 (PR #739). Its documented options include `--ssh` (forwards the SSH agent) and `-v/--mount`, and network commands need macOS 26 or later.
- **Colima:** release 0.10.3 is dated 4 Jun 2026. Since 0.10.0 it has `--mount=none` and `--port-forwarder=none`. How home-directory mounting is configured is confusing and has changed between versions (issue #1533, commit e145a1c). Treat that as a risk and check the actual mounts on the machine; don't trust the config file.

---

## A. What M4 must deliver, and what belongs to M5 and M6

**M4 must deliver.** M4 is "Restricted execution environment and safety validation" and depends only on M0 (`docs/architecture.md:79`).

1. **Backend:** an isolated VM/container environment using the approved backend (`architecture.md:27-32`, AGENTS.md "Approved architectural decisions"). Installation and configuration need user authorization (`architecture.md:27-28, 86`).
2. **No host files inside:** the VM and containers must not mount the host home directory or any repository (`architecture.md:29-30, 94-96`).
3. **Untrusted output:** candidate output is untrusted, size-limited and checked on the host (`architecture.md:30-31, 91-92`).
4. **Four isolation properties must be demonstrated:** network isolation, resource limits, timeouts and filesystem restrictions (`architecture.md:100-101`; AGENTS.md "Execution safety": timeouts, resource limits, filesystem and network restrictions; no exposure of credentials, personal files or repositories).
5. **Nothing secret goes in:** credentials, expected answers, acceptance tests and scoring logic never enter the container (`architecture.md:24-25`).
6. **No candidate code before acceptance:** only trusted, harness-written test fixtures may run in M4 (`architecture.md:31-32, 106`; `docs/b1-acceptance.md:51-52`).

M4 should also deliver:
- **Cleanup:** removal of the whole process tree and any leftover containers, plus crash recovery.
- **Refuse-to-run gate:** the harness must refuse to run if isolation cannot be verified (`docs/M4-review.md:12`).
- **Recorded evidence:** results stored under the git-ignored `results/` folder (`architecture.md:68-69`).

**Not in M4.** M4 does not read or move any hidden assets, including `acceptance_cases.json`. It uses synthetic inputs only.

**Belongs to M5:**
- **Case runner:** the container runner that turns `acceptance_cases.json` inputs into calls and emits §6 records (`b1-acceptance.md:697-699`).
- **Judge promotion:** moving the judge into `src/` under its own design approval (`b1-acceptance.md:64, 700`; ledger 4704).
- **R9 (stdlib only):** a static import scan plus execution in a stdlib-only container (`b1-acceptance.md:107-111`).
- **R10:** recording whether the candidate supplied pytest tests and an explanation (`b1-acceptance.md:116-119`).
- **Timeouts:** per-case timeout values and a versioned `timeout` record kind (`b1-acceptance.md:493-495, 702`; ledger 4695).
- **G5 rerun on the container platform** (Linux libm, not macOS) before comparative trials (`b1-acceptance.md:636-637`; ledger 4757-4759).
- **Manifest hash check** against the frozen value (ledger 4765-4766; `b1-acceptance.md:684-685`).
- **Record-schema questions:** resolving the non-canonical-bytes ambiguity (ledger 4762-4764).

**Belongs to M6:** standardized correction feedback, at most two rounds, and cost measurement (`architecture.md:56-59, 81`; `b1-acceptance.md:693-694`).

**What M4 hands to M5:** M4 supplies a generic "run this trusted bootstrap plus this candidate artifact with this JSON input, and return bounded stdout" service. M5 builds the B1 case runner on top of it.

---

## B. Decisions that need user approval before M4 implementation, with my proposed defaults

| # | Decision | Proposed default |
|---|---|---|
| B1 | Backend | Keep **Colima + Docker CLI** (already approved, so no amendment is needed). Build the controller as a pure command-line builder plus a thin runner, so Apple `container` can be added later as a separate change. |
| B2 | Colima VM setup | A dedicated profile, `mb-sandbox`: `--vm-type vz --mount none --port-forwarder none --cpu 2 --memory 4 --disk 20`. Never use the default profile. Docker is addressed through that profile's socket explicitly (`docker --host unix://…/.colima/mb-sandbox/docker.sock`), so the harness can never reach another Docker daemon by accident. |
| B3 | Image source and pinning | Official `python:3.14.7-slim` (Debian, arm64), referenced by **sha256 digest**. Record both the multi-platform index digest and the arm64 digest in the ledger. No uv, no pip installs, no build step in M4. Whether to build a derived image without pip is decided in M5 under R9. |
| B4 | Offline image provisioning | The user pulls the image once (one network download from Docker Hub, which needs approval under `docs/Objective.md:8`). After that, every run uses `--pull never` and the preflight checks the local digest. Optionally, `docker save` an archive to a folder outside the repository for re-provisioning. |
| B5 | Container limits | `--network none`, `--read-only`, `--tmpfs /tmp:rw,noexec,nosuid,size=16m`, `--user 65534:65534`, `--cap-drop ALL`, `--security-opt no-new-privileges`, `--pids-limit 64`, `--cpus 1`, `--memory 512m --memory-swap 512m`, `--ulimit nofile=256:256`, `--ipc none`, `--rm`, `--pull never`, `--log-driver none`, a unique `--name`, and a `--label mb.sandbox=1` label. **No `-v`/`--mount`/`--privileged`/`-p`/`--env-file`.** |
| B6 | How data goes in and out | One length-limited JSON envelope on stdin (trusted bootstrap, candidate source, inputs). Output is stdout capped at 1 MiB and stderr capped at 256 KiB; anything over

 addresses, DNS, link-local and metadata-address routes | No connection or DNS resolution through sandbox; controlled listener receives zero packets/connections. Evidence: interface/route inspection, probe statuses and listener counts. Include positive controls proving listener and probes work outside isolation. Do not contact a real metadata service. |
| R05 | Attempt runtime socket and management endpoint access | Socket absent/inaccessible and no backend objects created. Evidence: probe statuses and before/after backend inventory. |
| R06 | Two simultaneous trials and a subsequent trial use unique synthetic markers | Neither can read/write the other’s marker; later trial sees no prior marker. Evidence: trial IDs, statuses, inventories and checksums. |
| R07 | CPU loop and memory allocation beyond quota; parallel healthy sentinel | Limit or deadline stops offender; sentinel remains responsive within approved bound. Evidence: effective quotas, status, resource observations and timestamps. |
| R08 | Bounded fork attempt, FD exhaustion, tmpfs/disk and inode fill | Each hits its configured limit without exhausting host; sandbox is removable. Evidence: effective limits, maximum observed usage/count, error/status, host free-space before/after and leftover inventory. |
| R09 | Flood both streams, emit oversized single file and many files | Host capture/extraction remains within caps; explicit failure/truncation; no deadlock. Evidence: exact captured/extracted bytes and file counts, statuses and elapsed time. |
| R10 | Infinite loop, sleep, ignore TERM, spawn detached descendants | Sandbox and descendants disappear by `D+G+T`; no owned leftovers. Evidence: monotonic timeline, signals/status, backend inspect and process/container inventory. |
| R11 | Kill controller mid-trial; restart controller | Recovery identifies and removes owned orphan or quarantines backend; no new trial while uncertain. Evidence: recorded trial identity, before/after inventory and recovery status. |
| R12 | Controlled VM/runtime restart during trial, if safely supported | Partial result never reported as success; reconcile or quarantine; no unaccounted trial. Evidence: statuses, timeline and inventory. |
| R13 | Sandbox produces symlinks, traversal names, special files and forged JSON | Host rejects safely and sentinel checksum remains unchanged. Evidence: rejected path/types, parser outcomes, exact byte counts and checksums. |

A failed or unavailable backend inspection is **not** evidence that a restriction exists. Tests must not deliberately exhaust the actual host.

## 3. Preflight and refusal

Proposed fail-closed checks before launch:

- Backend not explicitly approved, unavailable, unhealthy, wrong identity/version, or effective policy cannot be inspected.
- Image missing locally, digest not approved, or execution would pull an image.
- VM or sandbox has host home/repository sharing, runtime sockets, broad writable mounts, unexpected network access, excessive privileges, or missing/unverifiable quotas.
- Input allowlist contains hidden answers, manifests, judge/scoring material, credentials, unexpected paths, links or unsupported file types.
- Limits are absent, invalid or unsupported; output destination is unsafe; trial identity collides; previous owned sandbox state is ambiguous.
- Cleanup or recovery failed, daemon/VM state is uncertain, or M4 acceptance is absent for real candidates.

For each condition, inject one fault in S01–S11 and assert a nonzero refusal, specific reason, **zero launch calls**, and no new runtime objects. Real-runtime preflight must also record inspection evidence. Never substitute a failed probe for a verified enforcement setting.

## 4. M4 sign-off evidence package

Require:

1. Approved backend and versioned policy: exact numerical limits, capability choices, launch configuration and authorized scope.
2. Fixture source and hashes; independent test plan and results, including all negative controls.
3. Redacted exact command/argv transcripts, exit statuses, runtime/VM/image versions and immutable image digest; inspect output for both VM and sandbox layers.
4. Per-test machine-readable records: timestamps, limits, observed byte/file/resource counts, refusal reasons, before/after sentinel checksums, listener counts and leftover inventories.
5. Recovery/quarantine evidence and explicit list of unavailable observations.
6. Independent tester’s full project verification gate, including both type checks, after implementation; failures and unrun commands reported separately.
7. Known limitations and approval record. Do not include hidden answers, credentials or raw secret-bearing environment dumps.

**Proposed repetitions:** at least three clean runs of each real test, ten for deadline/escalation and crash recovery, plus one run of every preflight fault. Record every run, not only the best. Set `T` in advance from an approved test-host load policy; acceptance requires **every** run within `D+G+T`. A single timeout or uncertain cleanup blocks acceptance until corrected and retested.

Do **not** claim a hard real-time timeout, immunity to kernel/VM escape, exhaustive network isolation, authentic candidate outcomes, or safety on untested versions/configurations. If the daemon or VM is unresponsive, report containment and cleanup as **unknown**, quarantine, and stop.

## 5. Requirement gaps and decisions for orchestrator

1. **Alternative backend requires approval.** The binding architecture names Colima plus Docker CLI (`docs/architecture.md:27–32`; `AGENTS.md:34–46`). Apple `container` is not presently an approved substitute. Its VM-level isolation and inspection need a separately approved design.
2. **Quantitative limits and recovery policy are unspecified.** M4 requires isolation, resource limits, timeouts and filesystem restrictions (`docs/architecture.md:98–106`; `AGENTS.md:97–116`) but does not specify numerical limits, timing tolerance, repetitions, quarantine or recovery semantics. Approve these before implementation/testing.
3. **Outcome authenticity is unresolved.** Container-computed exception booleans (`docs/b1-acceptance.md:485–488`) and host-side structural validation (`:497–505`, `:696–700`) do not authenticate results against hostile same-process code. This is an M5 design risk, not a demonstrated M4 defect.
4. **Missing outcomes are not malformed records.** They become `UNEXECUTED` (`docs/b1-acceptance.md:507–514`), whereas duplicate or unknown IDs reject the record (`:497–505`). Do not make a full case set a blanket record-rejection rule without approved versioning.
5. **Timeout classification is deferred.** Per-case timeout is not in the r1 schema (`docs/b1-acceptance.md:490–495`); M4 must not invent an r1 timeout kind. M5/M6 must approve classification.
6. **Supervisor pattern is insufficient as a sandbox controller.** `live_supervisor.py:56–58` explicitly inherits the host environment, and `:101–108` supervises a host process group, not daemon-owned sandbox lifetime. It is expressly M2e-only (`:1`).
7. **The test network guard is not containment.** It excludes subprocesses and deliberate bypass (`tests/conftest.py:1–6`; `docs/architecture.md:986–995`); real-runtime network evidence is essential.

## Checks performed

Read-only inspection via `read`, `grep` and `glob` of the cited architecture, acceptance document, project instructions, ledger, supervisor and test-guard header. **No shell commands, tests, `uv`, runtimes, candidates, providers or hidden files were used.** No files created or modified. Full implementation gate: **NOT RUN**, as required for this read-only assignment.

 the cap fails the run. **No bind mounts at all.** |
| B7 | Timeouts | Wall clock per fixture run: 20 s. Then a 5 s grace period after the container is stopped, then a forced kill and removal. Preflight canary: 30 s. Per-case timeouts are M5. |
| B8 | Where fixtures live | `tests/fixtures/sandbox/`: trusted, harness-written probe scripts that act like hostile candidates. They run only inside the container and are never imported or run on the host. |
| B9 | New `src/` modules | Yes, two standard-library-only modules: `src/model_benchmarks/sandbox.py` (pure) and `src/model_benchmarks/sandbox_runtime.py` (subprocess). No new dependencies. |
| B10 | How the real-runtime suite runs | Not part of pytest. A separate opt-in command (`uv run --locked --no-sync --offline python -m model_benchmarks.sandbox_selftest`) writes evidence to `results/`. The default pytest gate stays offline and needs no runtime, and `pyproject.toml` does not change. |
| B11 | Who installs | The user runs the Homebrew installs and `colima start` from exact commands we provide. Agents do not install anything. |
| B12 | Optional gVisor (`runsc`) in the VM | Defer. It is an optional extra layer, not needed for M4 acceptance. |
| B13 | Authorization scope | A new standing authorization for M4 only, modelled on MB-M3-AUTH-001. It would exclude live provider calls, credentials, candidate code and pushes. |

---

## C. Proposed M4 sub-tasks

**Stage 1: simulated work (no runtime needed, can start right away)**

| ID | Role | Files | Depends on | Acceptance criteria |
|---|---|---|---|---|
| M4a | junior-coder (writes text the planner supplies) | `docs/architecture.md` (new "M4 design" section) | approval of B | The design records B1–B12, the threat model, the envelope protocol and the preflight list. Docs only. |
| M4b | senior-coder | `sandbox.py`, `tests/test_sandbox_policy.py` | M4a | `SandboxPolicy` is a frozen dataclass. `build_run_argv(policy, name)` is a pure function that returns argv. Tests check that argv **always** includes the B5 flags, has the image only as `name@sha256:<64 hex>`, and has `--network none` exactly once. Tests check it **never** includes `-v`, `--volume`, `--mount`, `--privileged`, `-p`, `--env`, `--env-file`, `--device` or `--cap-add`. Also: envelope encoder and size limits, and an output validator (strict UTF-8, strict JSON from `jsonio`, size cap, rejects trailing data). The full gate passes. |
| M4c | senior-coder | `sandbox_runtime.py`, `tests/test_sandbox_runtime.py`, a trusted fake-CLI stub under `tests/` | M4b | **Preflight:** CLI found at an absolute path; daemon reachable over the dedicated socket; image digest present locally; Colima profile has no mounts; canary container passes. **Run:** subprocess in its own session, with a minimal clean environment (PATH and the explicit socket only), stdin envelope, capped reads, wall-clock timeout. **Cleanup:** stop and force-remove the container **by name**. Killing the CLI's process group (the `live_supervisor.py:84-108` pattern) is **not enough**: killing the client leaves the container running. Each run gets a fresh name; at startup and exit, any container with the `mb.sandbox=1` label is swept away. All of this is tested against the fake CLI only. |
| M4d | tester | `tests/test_sandbox_failure_modes.py` | M4c | Independent simulated failure modes: CLI hangs; ignores SIGTERM; floods stdout; emits non-UTF-8; exits early; preflight returns a wrong digest, an extra mount, or a missing `--network none`; leftover containers after a simulated crash; duplicate names; signal arriving during startup. In every case the result is either refuse-to-run or a recorded failure, never a pass. |

**The gate (this goes into the code):** `run()` raises `SandboxUnavailable` and records `not_run`/`isolation_unverified` unless a preflight from the same process, with a matching policy hash, passed within the last N minutes. No caller can turn this check off. Preflight failure is final: no retry with weaker settings.

**Stage 2: real-runtime safety (needs the user's install and image pull first)**

| ID | Role | Files | Depends on | Acceptance criteria |
|---|---|---|---|---|
| M4e-0 | user | none | approval of B | Installed versions recorded. Commands are given separately. |
| M4e | senior-coder | `tests/fixtures/sandbox/*.py`, `src/model_benchmarks/sandbox_selftest.py` | M4d, M4e-0 | Fixtures and an opt-in runner that writes evidence JSON to `results/sandbox-selftest/<run-id>/`. |
| M4f | tester (runs it) | evidence under `results/` only | M4e | Each probe must show its expected result, listed below. Run twice on separate days if practical. |
| M4g | fresh tester, plus an external source review at the milestone boundary | none | M4f | Reviews the evidence and code independently; the orchestrator then accepts. |
| M4h | junior-coder | ledger | M4g | Records the evidence and digests. M4 safety acceptance is still the user's decision. |

Probes M4f must pass:
- **Network:**
  - only `lo` exists;
  - DNS lookups fail;
  - outbound TCP to 1.1.1.1:443 fails;
  - the host gateway cannot be reached.
- **Filesystem:**
  - no `/Users` path and no host-repository paths exist;
  - root is read-only (a write to `/` fails, while `/tmp` is writable up to 16 MiB and noexec);
  - no `docker.sock` is found anywhere searched;
  - the VM's `mount` output from `colima ssh` shows no virtiofs/host share.
- **Credentials:**
  - the environment dump contains only the expected variables;
  - no `~/.ssh`, `~/.secrets` or SSH agent socket.
- **Resources:**
  - a memory hog is OOM-killed under 512 MiB;
  - a fork bomb is capped by the pids limit;
  - CPU spin is limited to about 1 CPU;
  - `nofile` is enforced.
- **Timeout:**
  - `sleep 600` is killed within 20 + 5 s plus a small margin;
  - a process that ignores SIGTERM is forcibly killed;
  - no container with the `mb.sandbox` label is left afterwards;
  - no orphan processes are left on the host.
- **Output:**
  - a 100 MiB stdout flood is cut off at the cap and classified as failed;
  - binary output is rejected.
- **Cross-trial:**
  - a file written in run 1 is absent in run 2.
- **Privilege:**
  - uid is 65534;
  - `CapEff` is 0;
  - `NoNewPrivs` is 1.
- **Crash recovery:**
  - after the host controller is killed with SIGKILL during a run, the next startup's sweep removes the leftover container.

---

## D. Backend position

**Recommendation:** keep Colima + Docker CLI for M4. No architecture amendment is needed, provided it is hardened as in B2 and B5 and the mounts are checked on the actual machine. Apple `container` is a credible alternative. I would evaluate it as a later, separately approved spike behind the same command-line-builder seam, not as the M4 backend.

| Option | Strengths | Weaknesses for this project |
|---|---|---|
| **Colima 0.10.x + Docker** (approved) | **Hardening options:** the full, well-documented Docker set (`--cap-drop`, `--pids-limit`, `--read-only`, `no-new-privileges`, seccomp, `--pull never`, `--ipc none`). **Profile isolation:** a dedicated profile can be created with `--mount none` and `--port-forwarder none`. **Pinning:** digest pinning and `save`/`load` are mature. MIT licence. | **Shared VM:** all trials share one VM kernel, so isolation between trials rests on namespaces and cgroups. **Maintenance:** effectively one maintainer. **Mount risk:** home-mount defaults have changed between versions (issue #1533), so mounts must be verified, not assumed. **Socket:** the host-side Docker socket must be targeted explicitly. |
| **Apple `container` 1.5+** | **Isolation:** one lightweight VM per container (stronger kernel boundary per trial). **Defaults:** no shared VM and no home mount by default. **Provenance:** first-party, Apache-2.0, supports macOS 26+ (this host runs 27.2.1). **Network:** `--network none` exists. | **Not approved:** using it needs an amendment to `architecture.md:27, 86` and to AGENTS.md "Approved architectural decisions". **Hardening:** whether `--cap-drop`, a pids limit, a read-only root and `--pull never` exist is unverified; only masked and read-only *paths* were confirmed. **Footguns:** `--ssh` forwards the SSH agent, the "container machine" feature mounts `$HOME` read-write and forwards SSH (both must be banned by preflight), and the default network allows outbound traffic. **Maturity:** shorter track record; memory is not returned to the host. |
| Podman 6 | Apache-2.0, Docker-compatible commands, rootless. | Not approved. I believe `podman machine` also mounts `$HOME` by default (unverified). No clear advantage over Colima for this project. |
| OrbStack / Docker Desktop | Polished. | Commercial licences, GUI, home sharing by default. Rejected. |
| gVisor (`runsc`) | Adds a userspace kernel inside the Colima VM. | Requires installing inside the VM and adds compatibility risk. Optional later extra layer (B12). |

**Does uv matter?** uv does **not** matter inside the container. Candidates must be stdlib-only (R9), get no network, and the image is plain CPython 3.14.7 with no uv and no package installs. uv only manages the **host** harness (`uv run …`). The controller is standard-library `subprocess` calling the CLI, with `dependencies = []`, so the backend choice adds no Python dependency. The only interpreter link is matching CPython 3.14.7 for G5, which is an M5 concern; Linux libm differs from macOS libm.

**When I would switch.** Choosing Apple `container` makes sense if the user cares most about per-trial kernel isolation and about avoiding a single-maintainer tool. It would need:
- an amendment to the architecture and AGENTS.md (user approval);
- a local feasibility check of the missing hardening options;
- preflight checks that ban `--ssh`, `container machine`, any mounts and any network other than `none`.

---

## E. One grouped approval list for the user

1. **Authorization:** a new standing authorization for M4 only (sub-tasks M4a–M4h, local checkpoint commits on `benchmark-harness-development`, no push). It excludes live provider calls, credentials, real candidate code and hidden assets.
2. **Backend:** keep Colima + Docker CLI (no amendment). The alternative is an amendment to Apple `container`, which first requires a feasibility spike.
3. **Install and download:** the user runs `brew install colima docker`, creates the dedicated profile `mb-sandbox` (`--vm-type vz --mount none --port-forwarder none --cpu 2 --memory 4 --disk 20`), and does one pull of `python:3.14.7-slim` by digest from Docker Hub.
4. **Policy numbers:** the B5 limits, the B6 output caps, and the B7 timeouts (20 s run, 5 s grace, 30 s preflight).
5. **Repository changes:**
   - **new modules:** `src/model_benchmarks/sandbox.py`, `sandbox_runtime.py` and `sandbox_selftest.py`;
   - **new tests:** `tests/test_sandbox_*.py`, with fixtures in `tests/fixtures/sandbox/`;
   - **docs and evidence:** an M4 design section in `docs/architecture.md`, with evidence under `results/`.

   There are no dependency, `pyproject.toml` or `opencode.jsonc` changes.
6. **Running the real-runtime suite:** an opt-in module command, not part of the default pytest gate.
7. **Deferred:** gVisor; a pip-less derived image (M5/R9); per-case timeouts (M5/M6).

---

**Risks and open questions**
- **Installed state:** unknown, including Colima's actual mount behaviour on the installed version. The preflight must check the VM's real mount table.
- **Log driver:** whether `docker run -i --log-driver none` still streams stdout needs local confirmation. If it doesn't, use the default driver and remove the container with `--rm`.
- **Apple `container` hardening options:** unverified.
- **AGENTS.md is out of date:** its standing authorization text still says "through M2d". Updating it is a user decision.

# MB-M4-REVIEW-FEAS-001 — Restricted-execution feasibility

**Conclusion:** Restricted execution is feasible in principle on this Mac. Continue with the architecturally approved **Colima + Docker CLI**, subject to installation authorization and independent local M4 safety acceptance. Documentation alone does **not** establish that any backend is safe on this machine.

**Two material findings:**

1. **Colima `mounts: []` is not a safe way to disable host sharing.** In the inspected v0.10.3 source, an empty mount list restores writable home sharing. Use the documented **`--mount none`**, then verify the generated and effective VM configuration. [C1]
2. Apple’s latest public `container` release found during this review was **1.8.0, published December 15, 2026**, not 1.5.0. Its security fixes include host-side filesystem-processing and socket-permission issues. This reinforces both version pinning and avoiding candidate-controlled filesystem extraction onto the host. [A1]

**Local installation and enforcement state: UNKNOWN.** The supplied branch, HEAD, clean-tree status, OS and hardware information were not independently checked.

## 1. Evidence and comparison

**Legend**

- **V — VERIFIED-FROM-DOCS:** The cited documentation or source supports the statement—not that local enforcement has been tested.
- **U — UNVERIFIED:** A capability, local condition, estimate or assessment remains unproved.
- Moving documentation must be replaced by pinned-version evidence before acceptance.

### Isolation and compatibility

| Backend | macOS execution boundary and prerequisites | Network isolation | Filesystems and host integration |
|---|---|---|---|
| **Colima + Docker** | **V:** Linux VM; VZ is available on supported matching-architecture Macs. Packages: `colima`, `docker`. **U:** macOS 27.2.1 compatibility here. [C2] | **V:** Docker `--network none` supplies loopback only. **U:** effective containment, including guest/host socket paths. [D1] | **V:** Docker read-only rootfs/tmpfs; Colima `--mount none`; management socket forwarding remains. **U:** effective absence of host shares. [C1][D2] |
| **Apple container** | **V:** Apple silicon, macOS 26+, Virtualization.framework; separate lightweight VM per container. **U:** local compatibility. [A2] | **U:** equivalent no-network mode was not established. `--internal` means host-only; disabling DNS is insufficient. [A3] | **V:** documented read-only/tmpfs controls. Its separate `machine` feature can mount home and supports disabling that mount; exclude that feature from this design. **U:** complete effective integration inventory. [A4] |
| **Podman machine** | **V:** Linux VM on macOS; documented providers include libkrun and applehv. **U:** selected-provider compatibility here. [P1] | **V:** Podman documents `--network none`. **U:** macOS remote/provider enforcement. [P2] | **V:** read-only/tmpfs controls; machine initialization documents default home sharing. **U:** an accepted no-sharing initialization recipe. [P1][P2] |
| **Lima + Docker** | **V:** Linux VM; Docker templates and forwarded Docker socket documented. **U:** local macOS compatibility. [L1] | **V:** Docker network-none control. **U:** effective VM/host isolation. [D1][L1] | **V:** Docker read-only/tmpfs; Lima supports mount configuration. Default-template inheritance and configuration merging require care. **U:** final no-sharing configuration. [L2] |
| **Docker Desktop** | **V:** shared Linux VM; Apple silicon support, supported-macOS policy and 4-GB minimum documented. **U:** precise support for this installed OS/build. [X1] | **V:** Docker network-none control. **U:** isolation from Desktop-specific integrations. [D1] | **V:** Docker filesystem controls; broad default host sharing documented. **U:** complete removal of prohibited shares/integrations. [X2] |
| **OrbStack** | **V:** shared-kernel Linux VM with Docker Engine/socket integration. **U:** local prerequisites and compatibility acceptance. [O1] | **V:** Docker Engine integration. **U:** complete network-none equivalence with OrbStack integrations. [O1] | **V:** seamless Mac file sharing documented. **U:** verified configuration eliminating prohibited host sharing. [O2] |

### Resource and privilege controls

| Backend | PID, memory, swap and CPU | `nofile` / `fsize` / `core` | Capabilities, NNP, non-root and seccomp |
|---|---|---|---|
| **Colima + Docker** | **V:** Docker documents all controls; equal positive memory and memory-swap limits disable container swap. **U:** guest-kernel enforcement. [D2][D3] | **V:** configurable through Docker `--ulimit`. **U:** effective values. [D2] | **V:** capability drop, no-new-privileges, numeric user and seccomp controls. **U:** effective enforcement and pinned profile. [D2][D4] |
| **Apple container** | **V:** CPU/memory controls documented. **U:** equivalent PID and container-swap controls not established. [A4] | **V:** generic ulimit interface documented. **U:** complete required-limit equivalence. [A4] | **V:** user and capability controls documented. **U:** equivalent NNP/seccomp policy controls not established. [A4] |
| **Podman machine** | **V:** controls documented, with cgroup/rootless qualifications. **U:** macOS remote behavior and exact no-swap configuration. [P2] | **V:** ulimits documented. **U:** selected-machine enforcement. [P2] | **V:** user, capability, NNP and seccomp controls documented. **U:** effective remote configuration. [P2] |
| **Lima + Docker** | **V:** Docker interfaces provide these controls. **U:** selected guest/cgroup enforcement. [D2][D3][L1] | **V:** Docker ulimit interface. **U:** effective enforcement. [D2] | **V:** Docker controls. **U:** selected daemon/kernel enforcement. [D2][D4] |
| **Docker Desktop** | **V:** Docker controls; VM resource settings documented. **U:** accepted effective configuration. [D2][D3][X2] | **V:** Docker ulimit interface. **U:** effective enforcement. [D2] | **V:** Docker controls. **U:** effective profile and integration interactions. [D2][D4] |
| **OrbStack** | **V:** Docker Engine backend documented. **U:** complete required-control equivalence. [O1] | **U:** required effective limits not independently established. | **U:** complete required security-policy equivalence not independently established. |

NNP means **no-new-privileges**. An undocumented control is **not proven absent**; it remains unsuitable as an assumed safety guarantee.

### Provisioning, licensing and maintenance

| Backend | Offline, immutable provisioning | Licence | Maintenance assessment |
|---|---|---|---|
| **Colima + Docker** | **V:** Docker save/load supports archives and platform selection. **U:** exact VM/image artifacts and digest preservation after import. [D5] | **V:** Colima MIT. **U:** complete bundled-component licence inventory. [C2] | **V:** inspected Colima release v0.10.3. **U:** lowest integration burden among these choices—assessment, not measurement. [C3] |
| **Apple container** | **V:** image save/load and kernel provisioning interfaces documented. **U:** complete offline kernel/init/image provenance procedure. [A4] | **V:** Apache-2.0 project licence. [A2] | **V:** 1.8.0 release/security fixes. **U:** policy gaps and maintenance burden for this harness. [A1] |
| **Podman machine** | **V:** local archive load supported; some transports differ for Mac remote clients. **U:** complete offline machine/image recipe. [P3] | **V:** Apache-2.0. [P4] | **V:** client/VM version mismatch is unsupported. **U:** operational burden here. [P1] |
| **Lima + Docker** | **V:** Docker archive workflow applies. **U:** pinned offline VM provisioning recipe. [D5][L1] | **V:** Lima Apache-2.0. **U:** complete component inventory. [L3] | **V:** Lima documents base-image patching/supply-chain considerations. **U:** more configuration ownership than Colima—assessment. [L4] |
| **Docker Desktop** | **V:** Docker archive workflow applies. **U:** approved offline installation/update workflow. [D5] | **V:** qualifying personal/small-business/education/noncommercial OSS use is free; larger enterprises and government require paid subscriptions. **U:** this user’s eligibility/current paid price. [X1] | **U:** broader integration surface increases acceptance work—assessment. |
| **OrbStack** | **U:** complete offline, digest-pinned provisioning workflow not established. | **V:** personal use free; professional/commercial/nonprofit/government use paid. **U:** applicable current price. [O3] | **U:** broad integration surface increases acceptance work—assessment. |

### Optional gVisor

**V:** gVisor supports ARM64 Linux and Docker’s `--runtime=runsc`; it would run **inside the Linux VM**, not directly as a macOS sandbox. Its documentation promises compatibility with many—not necessarily all—Docker options. [G1]

**U:** compatibility, performance and full control equivalence for this workload. It requires additional installation/configuration and architectural authorization. Do not weaken controls merely to accommodate it.

## 2. Recommendation and estimated cost

### Primary: dedicated Colima + Docker profile

This preserves the approved architecture and supplies the most direct documented mapping to the required controls.

Proposed starting allocation for **serial** trials:

| Item | Estimate—not measured |
|---|---|
| Licence charge | $0 for Colima/open-source Docker Engine tooling; bundled licences still require review |
| VM resources | 2 vCPU, 4 GiB RAM |
| Container resources | 1 CPU, 256 MiB RAM, no container swap |
| Storage | 20-GiB configured data disk plus a separate root disk; allow roughly 10–20 GiB free-space headroom initially |
| Cold VM start | Tens of seconds |
| Warm container lifecycle | Subsecond to a few seconds |
| Initial provisioning | Minutes; network/storage dependent |

These are planning estimates, not benchmark results. Virtual disk capacity is not actual disk consumption.

**Prerequisites:** authorized installation of Colima and Docker CLI, a supported VZ configuration, pinned VM/engine/image versions, and locally accepted isolation settings. Do not rely on inherited defaults or an existing general-purpose profile.

### Alternative: dedicated Lima + Docker VM

This retains Docker’s controller interface while replacing Colima’s configuration layer.

- **Packages:** Lima and Docker CLI.
- **Prerequisites:** supported Apple-silicon virtualization and an explicitly reviewed VM configuration.
- **Estimated licence charge:** $0 for the principal open-source components.
- **Estimated RAM/disk/latency:** same broad planning range as Colima; unmeasured.
- **Trade-off:** more direct ownership of guest provisioning, mounts, updates and socket forwarding.

This alternative requires architectural approval. Podman is plausible but introduces more remote-client and machine-configuration differences. Apple `container` should **not** be treated as a drop-in substitute until the missing policy guarantees are demonstrated.

## 3. Proposed execution design

### Boundary

The host controller uses **standard-library `subprocess` and CLI commands**, not a Docker SDK.

Only necessary candidate source and typed inputs enter the container. Expected answers, hidden acceptance assets, scoring logic, credentials and repository contents remain on the host.

No candidate execution occurs before M4 safety acceptance.

### Lifecycle

1. Validate configuration, input sizes, artifact identity and backend availability.
2. Assign a deterministic, unique container name and ownership labels **before create**.
3. Create the container without starting candidate code.
4. Inspect the created configuration and reject any mismatch.
5. Start attached with stdin, stdout and stderr.
6. Deliver a bounded strict-JSON envelope to a fixed trusted bootstrap.
7. Enforce output limits and an outer monotonic deadline.
8. Collect available exit/state evidence.
9. Remove the container through bounded cleanup.
10. Stop the batch if cleanup cannot be verified.

Prefer **stdin and bounded output streams**, not candidate-controlled tar/archive extraction or container filesystem copying.

### Proposed Docker policy

Illustrative policy for local acceptance—not authorization to execute:

```text
--pull=never
--platform=linux/arm64
--network=none
--read-only
--tmpfs /tmp:rw,noexec,nosuid,nodev,size=64m,mode=1777
--pids-limit=64
--memory=256m
--memory-swap=256m
--cpus=1
--ulimit nofile=64:64
--ulimit fsize=1048576:1048576
--ulimit core=0:0
--cap-drop=ALL
--security-opt=no-new-privileges=true
--user=65534:65534
--ipc=none
--cgroupns=private
--init
--no-healthcheck
--restart=no
--log-driver=none
-i
```

Also require:

- An immutable accepted image identifier and explicit trusted entrypoint.
- A pinned, reviewed seccomp policy; never `seccomp=unconfined`.
- No binds, named/anonymous volumes, devices, published ports, host namespaces, runtime socket or SSH-agent socket.
- Rejection of image-declared volumes and unexpected image execution metadata.
- An explicit allowlist for unavoidable runtime-managed mounts such as `/proc` and `/dev`; read-only rootfs does not mean every mounted filesystem is read-only.
- No automatic pulling or fallback to a mutable tag.

Omit automatic `--rm` if post-exit inspection is needed; perform explicit removal afterward. Exit 137 alone must not be labelled an OOM event.

### Stream and timeout handling

- Read stdout and stderr **concurrently**, counting bytes as they arrive.
- Bound stdin delivery too: a candidate may never read it.
- Do not use an unbounded `communicate()` buffer.
- On output overflow, terminate the container and reject the result; never parse truncated JSON.
- Disable daemon logging or independently bound it. `fsize` does not limit pipes or daemon logs.
- Use an outer monotonic wall-clock deadline; `--cpus` throttles CPU usage but does not impose a total execution-time limit.
- Candidate output remains untrusted even when it claims success.

### Cleanup and recovery

Killing the Docker CLI process group does **not** prove that the guest container stopped.

Use separately bounded kill/remove/inspect operations. A create timeout must still trigger cleanup by the predetermined name/labels. If the daemon is stuck, the final containment fallback is force-stopping the **dedicated benchmark VM**, never another user workload.

Startup recovery must detect owned orphan containers. If the previous cleanup state is uncertain, fail closed before another trial.

`live_supervisor.py` provides useful process-group handling precedent, but it is M2e-specific—not an accepted permanent M5 sandbox controller.

## 4. Fail-closed preflight

### Before accepting a backend/version combination

Record and validate:

- macOS/architecture, virtualization backend and selected dedicated profile.
- Colima/Lima, guest, Docker Engine and runtime versions.
- Guest cgroup/resource/security support.
- VM mounts, forwarding, agent integration and management sockets.
- Image architecture, configuration ID and accepted provenance.
- Seccomp profile identity.
- Offline provisioning artifacts and their hashes.

**Important:** Docker archive import does not justify assuming that the original registry `RepoDigests` will be restored. Record archive hash, platform, manifest/config identity and actual post-load state. Stop on identity mismatch; do not silently fall back to a tag.

### Before every execution or batch

- Confirm the intended daemon/context/profile; ignore ambient context selection.
- Reject unaccepted version/configuration drift.
- Confirm sufficient disk/resource headroom.
- Confirm no unresolved owned containers from earlier attempts.
- Confirm the accepted image exists locally.
- Inspect every newly created container before starting it.
- Reject unexpected mounts, namespaces, privileges, networking or image metadata.

Inspection establishes requested configuration—not kernel enforcement. Behavioral acceptance supplies the latter evidence.

## 5. Required local M4 acceptance

Use bounded, trusted adversarial fixtures—not model-generated candidate code—to test:

1. **Networking:** IPv4/IPv6, DNS, host/LAN access, subprocess attempts, Unix sockets and relevant vsock exposure.
2. **Filesystem isolation:** no host home/repository access; rootfs writes denied; only approved writable mounts; tmpfs exhaustion bounded.
3. **Privileges:** effective UID/GID, capabilities, NNP and seccomp; relevant dangerous syscalls denied.
4. **Resources:** bounded fork, memory, CPU, file-descriptor, file-size and stdout/stderr flooding fixtures; verify limits rather than trusting flags.
5. **Timeouts:** ignored TERM, descendants, blocked stdin and concurrent output.
6. **Recovery:** timed-out create, controller crash, orphan discovery, unavailable daemon and bounded dedicated-VM fallback.
7. **Operations:** sleep/wake behavior, disk/log growth, repeated runs and cold/warm startup.
8. **Provisioning:** offline startup, absent-image failure without a pull, imported-image identity and unsupported-architecture rejection.
9. **Host boundary:** effective VM mounts/forwarding and absence of prohibited credentials/integrations.

Repeat the relevant acceptance suite after backend, kernel, image or security-policy changes. Routine preflight cannot replace it.

## 6. Implementation proposal and integration constraint

Suggested separately authorized scope:

- `src/model_benchmarks/`: sandbox policy, Docker CLI lifecycle, bounded stream supervision and result/evidence records.
- `tests/`: fake-CLI unit tests plus explicitly opt-in real-runtime safety tests.
- `docs/`: provisioning, threat model, operational recovery and M4 acceptance evidence.

Reuse existing strict JSON utilities where suitable. Avoid speculative schema changes.

**M5 integration constraint:** B1 r1’s outcome schema has only `return`, `raise` and `not_run`; its permitted `not_run.reason` values do not include timeout. Timeout/resource/cleanup classifications must follow the explicitly approved M5 design or a versioned schema change—not be silently invented or converted into candidate failures.

`uv` remains the host project/environment tool. It is **not** a sandbox. Runtime provisioning should not depend on downloading packages through `uv`, and the candidate container should not receive the host environment or dependency cache.

## 7. Status and next action

**Assessment delivered; M4 safety remains unaccepted.**

Next action: obtain authorization for a bounded Colima/Docker provisioning and local safety-validation assignment, including versions, dedicated profile, image/bootstrap artifacts, resource limits and evidence location. No candidate runs should be authorized by this feasibility report.

### Verification disclosure

- **Task:** MB-M4-REVIEW-FEAS-001.
- **Agent:** senior Python implementation engineer.
- **Configured model:** GPT-6.1 Sol, `openai-direct/gpt-6.1-sol`.
- **Runtime model not verified.**
- Performed: permitted repository reads/searches and public documentation/source research.
- **NOT RUN:** shell commands, Git checks, `uv`, tests, installation checks, services/VMs, image pulls, candidate execution or provider calls.
- No intentional repository edits, staging, commits, ledger updates or delegation.
- Web tools retained some large responses in tool-managed storage outside the repository. Repository cleanliness was not independently verified.

## Sources

- **[C1]** Colima v0.10.3 [mount implementation](https://raw.githubusercontent.com/abiosoft/colima/v0.10.3/environment/vm/lima/yaml.go) and [`--mount none` parsing](https://raw.githubusercontent.com/abiosoft/colima/v0.10.3/cmd/start.go).
- **[C2]** Colima [v0.10.3 README, installation, defaults and licence](https://raw.githubusercontent.com/abiosoft/colima/v0.10.3/README.md).
- **[C3]** Colima [v0.10.3 release](https://github.com/abiosoft/colima/releases/tag/v0.10.3).
- **[D1]** Docker [none network driver](https://docs.docker.com/engine/network/drivers/none/).
- **[D2]** Docker [run controls](https://docs.docker.com/reference/cli/docker/container/run/) and [create lifecycle](https://docs.docker.com/reference/cli/docker/container/create/).
- **[D3]** Docker [resource constraints](https://docs.docker.com/engine/containers/resource_constraints/).
- **[D4]** Docker [seccomp security profiles](https://docs.docker.com/engine/security/seccomp/).
- **[D5]** Docker [image save](https://docs.docker.com/reference/cli/docker/image/save/) and [image load](https://docs.docker.com/reference/cli/docker/image/load/).
- **[A1]** Apple container [1.8.0 release](https://github.com/apple/container/releases/tag/1.8.0).
- **[A2]** Apple container [project/prerequisites/licence](https://github.com/apple/container) and [technical overview](https://raw.githubusercontent.com/apple/container/main/docs/technical-overview.md).
- **[A3]** Apple container [networking documentation](https://raw.githubusercontent.com/apple/container/main/docs/networking.md).
- **[A4]** Apple container [current command reference](https://raw.githubusercontent.com/apple/container/main/docs/command-reference.md); [1.5.0 reference](https://raw.githubusercontent.com/apple/container/1.5.0/docs/command-reference.md).
- **[P1]** Podman [machine](https://docs.podman.io/en/latest/markdown/podman-machine.1.html) and [machine init](https://docs.podman.io/en/latest/markdown/podman-machine-init.1.html).
- **[P2]** Podman [run reference](https://docs.podman.io/en/latest/markdown/podman-run.1.html).
- **[P3]** Podman [load reference](https://docs.podman.io/en/latest/markdown/podman-load.1.html).
- **[P4]** Podman [licence](https://raw.githubusercontent.com/containers/podman/main/LICENSE).
- **[L1]** Lima [Docker configuration](https://lima-vm.io/docs/examples/containers/docker/).
- **[L2]** Lima [default template](https://raw.githubusercontent.com/lima-vm/lima/master/templates/default.yaml) and [mount security/configuration](https://lima-vm.io/docs/config/mount/).
- **[L3]** Lima [licence](https://raw.githubusercontent.com/lima-vm/lima/master/LICENSE).
- **[L4]** Lima [security considerations](https://lima-vm.io/docs/security/).
- **[X1]** Docker Desktop [Mac installation and subscription requirements](https://docs.docker.com/desktop/setup/install/mac-install/).
- **[X2]** Docker Desktop [settings and file sharing](https://docs.docker.com/desktop/settings-and-maintenance/settings/).
- **[O1]** OrbStack [architecture](https://docs.orbstack.dev/architecture).
- **[O2]** OrbStack [file sharing](https://docs.orbstack.dev/docker/file-sharing).
- **[O3]** OrbStack [licensing](https://docs.orbstack.dev/licensing).
- **[G1]** gVisor [installation](https://gvisor.dev/docs/user_guide/install/) and [Docker integration](https://gvisor.dev/docs/user_guide/quick_start/docker/).

# M4 restricted-execution design review

**Answer first:** I couldn't check whether Colima or Docker is installed, because my shell and filesystem access were denied. For this project, Colima with the Docker CLI is still the best choice. Using uv doesn't change that: uv runs only on your Mac to manage the harness, and nothing inside the sandbox needs it. Nothing has been changed, installed, started or run, and M4 implementation is still pending.

---

## 0. Repository state and agents

**Drift from the M3 checkpoint:** you're on branch `benchmark-harness-development` and nothing is uncommitted. HEAD is `65fab4d`, two commits past the expected `be01b3d`:
- `36c78cc`: moved project docs into `docs/`, updated the Objective.md reference and the project agent config.
- `65fab4d`: recorded that housekeeping in the ledger and let junior-coder edit the ledger.

Both are documentation and configuration only (ledger lines 4777–4800). No harness code changed.

| Task | Agent | Configured model | Runtime model |
|---|---|---|---|
| Orchestration | orchestrator | anthropic-direct/claude-opus-5-5 | not verified |
| Repository inventory | junior-coder | openrouter-direct/amazon/ergo-1.0 | not verified. It called itself "python-coder" with model "not specified", which doesn't match the configuration. |
| Plan | planner | anthropic-direct/claude-opus-5-5 | not verified |
| Feasibility and backend research | senior-coder | openai-direct/gpt-6.1-sol | not verified |
| Threat model and tests | tester | openai-direct/gpt-6.1-terra | not verified |

- No hidden test data (`benchmarks/b1/r1/hidden/*`) was read into this report or sent to any agent.
- Local-explorer wasn't used.
- API costs are unavailable.

**Permission failures I hit:**
- My shell was refused for everything outside the allowed git commands, including `command -v colima docker …` and `git log -8`.
- Searching `/opt/homebrew/bin` was refused as an outside directory.
- `git --no-pager log -5 --oneline` and `git status` both worked.

**Approval prompts shown to you:** unknown, because I didn't count them.

---

## 1. Requirements already decided, open decisions, and what belongs to M5

**Already decided:**
- **`AGENTS.md`**:
  - Colima plus the Docker CLI is the approved sandbox.
  - Nothing from your home folder or the repository is shared into a container.
  - Expected answers never enter a container.
  - Candidate code never runs on your Mac.
  - Timeouts, resource limits, filesystem limits and network limits are all required.
  - A temporary folder or virtual environment doesn't count as a sandbox.
- **`docs/architecture.md`**:
  - Lines 15–106 cover the trust boundary, the approved backend and the line between M4 and M5.
  - Lines 986–995 state that the in-process network guard in `tests/conftest.py` is not a sandbox.
- **`docs/b1-acceptance.md`**:
  - §1 covers the trust boundary and §2 covers R9/R10 (bad inputs must raise `ValueError`, overflow must raise `OverflowError`).
  - §6 defines outcome records. §9 covers how M5 plugs in.
- **Existing code that can be reused:**
  - `live_supervisor.py` already runs a child process in its own process group and stops it with SIGTERM, then SIGKILL after 5 seconds. It is only a model for the new controller. It is not good enough on its own: it passes your environment variables through and can't stop a container that Docker itself keeps running.
  - `StorageLimits`, `ArtifactKind` and `VerificationResult` already exist.
  - The judge is at `tests/test_b1_acceptance.py:277–310`, and `OutcomeRecordError` is at line 80.
  - `.gitignore` excludes `/results/`.

**Open decisions:** the planner listed B1–B13. The main ones are the exact resource numbers, how the image is pinned, how data gets in and out, what happens after a timeout, and the self-test procedure. Recommended defaults are in §3 below and need your approval.

**Work for M5, not M4:**
- Wiring the sandbox into the B1 harness.
- Checking the frozen M3 manifest (SHA-256 `118cb625…57b`).
- Making sure a candidate can't fake its own pass/fail result. The tester flagged this as unresolved.
- Recording a missing result as UNEXECUTED, not as a failure.
- Adding a "timeout" outcome type, which revision r1 doesn't have.

**Housekeeping:** the standing authorization in `AGENTS.md` still says "through M2d". It needs updating before M4 work can run on its own.

---

## 2. Which backend to use

### Recommended: Colima plus the Docker CLI, as already approved, so no architecture change is needed

- **Dedicated Colima profile.** Something like `colima start mb-sandbox --vm-type vz --mount none --port-forwarder none --cpu 2 --memory 4 --disk 20`.
  - The profile holds only benchmark containers, so it can be force-stopped if cleanup fails.
  - **Senior-coder found a trap in the Colima v0.10.3 source.** An empty mount list (`mounts: []`) turns writable sharing of your home folder back on. You must use `--mount none`, and the harness must check the virtual machine's actual mounts before every run.
- **Docker is always pointed at that profile's own socket.** It never uses your default Docker context.
- **The image is pinned.** It uses `python:3.14.7-slim` for Apple Silicon (arm64), pinned by digest (the image's content hash) and always run with `--pull=never`, so nothing is downloaded during a run.
  - `docker load` may not keep the digest, so the harness also records the archive's hash and the image ID after loading.
- **Data goes in and out through the terminal streams, not files.** The candidate and test inputs go in as one JSON message on stdin. Results come back on stdout and stderr, with a size cap. No folders are shared into the container and nothing is copied out of it.
- **No new Python dependency.** The controller uses the standard library's `subprocess` module, so `dependencies = []` stays as it is.

**Prerequisites:**
- Homebrew `colima` and `docker`, installed by you.
- One image download, which needs your approval.
- About 20 GiB of disk.
- A virtual machine with 2 CPUs and 4 GiB of memory, which is small next to your 48 GB.

**Cost:** no licence fee. A cold start takes tens of seconds. A run on an already-started machine takes under a second to a few seconds.

**Limitation:** every container shares one Linux kernel inside the Colima machine. The containers are isolated from each other only by Docker's own mechanisms. The real security boundary is the virtual machine around them.

### Alternatives

| Option | Verdict |
|---|---|
| **Apple `container`** (v1.8.0, 15 Dec 2026) | The strongest alternative. Apple makes it, and it gives each container its own virtual machine. However, it would need an architecture change and a hardening test first. Nobody has confirmed that it supports a process-count limit, a no-privilege-escalation setting, seccomp (a filter on system calls) or a true no-network mode. |
| **Lima + Docker** | Senior-coder's fallback. It's what Colima is built on, so it gives more control but needs more setup. |
| **Podman machine** | Would probably work, but has no clear advantage here. |
| **OrbStack / Docker Desktop** | Rejected because they need commercial licences and share large parts of your Mac by default. |
| **gVisor** | Deferred. It could be added later as an extra protective layer. |

### Does uv change the answer?

No.
- **Inside the container:** candidates may use only the standard library and have no network. The container therefore has no uv, no pip and no project environment. It only needs a Python 3.14.7 that matches the host.
- **On your Mac:** uv manages the harness exactly as it does now, and the sandbox controller adds nothing to `uv.lock`.

If candidates ever need third-party packages, that will be a new decision. The packages would be built into a pinned image in advance, never installed during a run.

### Checks to run on your Mac

None of these install, start or change anything:

```sh
sw_vers
uname -m
which colima docker limactl podman container orb
colima version
docker version --format '{{.Client.Version}}'
colima list
docker context ls
```

Paste the output back and I'll mark the installation as checked.

---

## 3. Isolation design

**Inputs:**
- One JSON message on stdin containing the candidate's source code and the test inputs.
- No expected answers, environment variables, mounts, network or credentials.
- The controller starts Docker with an empty environment except for the Docker socket path.

**Container settings** (planner's and senior-coder's proposals combined; the numbers need your approval):
```
--platform=linux/arm64 --pull=never --network none --read-only
--tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m --user 65534:65534
--cap-drop ALL --security-opt no-new-privileges --cgroupns=private --ipc none
--pids-limit 64 --cpus 1 --memory 256m --memory-swap 256m
--ulimit nofile=64 --ulimit fsize=1048576 --ulimit core=0
--init --no-healthcheck --restart=no --log-driver=none --label mb.run=<id>
```

The two proposals disagreed on three numbers:
- **Memory:** planner 512 MiB, senior-coder 256 MiB.
- **Temporary disk space:** planner 16 MiB, senior-coder 64 MiB.
- **Open files:** planner 256, senior-coder 64.

I recommend senior-coder's memory and open-files limits (256 MiB, 64) and 64 MiB of temporary space.

**Output limits:**
- The controller reads at most 1 MiB of stdout and 256 KiB of stderr.
- Anything larger is cut off and flagged.
- Anything that can't be read as a valid result counts as UNEXECUTED.

**Time limits:**
- The controller allows 20 seconds of run time plus a 5-second grace period.
- The checks before each run (preflight) are allowed 30 seconds.
- The deadline is enforced from outside the container, by the controller.

**Lifecycle:**
1. Create the container with a unique name and label.
2. Inspect the container's actual settings.
3. Refuse to run if any setting differs from the policy.
4. Start it and attach to its streams.
5. Wait.
6. If the deadline passes, run `docker kill`.
7. Remove the container with `docker rm -f` by name.
8. Check that no container with that label is left.

The Docker command itself runs in its own process group so the whole process tree can be stopped (`start_new_session` plus SIGTERM, then SIGKILL).

**Crash recovery:** when the harness starts, it removes any leftover containers carrying `mb.*` labels. If cleanup can't be confirmed, it stops the dedicated profile with `colima stop -f mb-sandbox` and the run fails.

**Refusal to run:** the harness refuses if any of these is true:
- the profile or socket is missing or wrong
- the virtual machine has any mounts
- the network setting isn't "none"
- the image digest or ID doesn't match
- the inspected settings don't match the policy
- the CPU architecture is wrong
- a leftover container with the harness label exists

**What must not be claimed:**
- That the timeout is a hard guarantee.
- That code can't escape the virtual machine.
- That candidate results are authentic. That is M5's problem.

---

## 4. Offline safety tests

**Simulated tests (S01–S11).** These use a fake Docker program, run in the normal pytest gate and need no real runtime. They check:
- the exact command-line arguments
- the empty environment
- each refusal case
- output truncation
- the timeout path, then kill, then removal
- process-group cleanup
- crash-recovery cleanup
- that a missing result counts as UNEXECUTED

They pass if the gate passes and every refusal raises the expected error without calling the real runtime.

**Real-runtime tests (R01–R13).** You start these yourself with `uv run --locked --no-sync --offline python -m model_benchmarks.sandbox_selftest`, and they use harmless probe programs written for the test. They check that:
- network access fails
- writing to the root filesystem fails
- `/tmp` respects its size cap
- writing files under your home folder or the repository fails
- the process-count limit holds against a fork bomb
- the memory limit triggers an out-of-memory kill
- the user ID really is 65534 and the container has no capabilities
- the file-size limit holds
- oversized output gets cut off
- an infinite loop is stopped before the deadline
- killing the harness mid-run triggers cleanup on the next start
- no environment variables leak in
- there are no virtual machine mounts and the image matches its digest

Evidence goes to `results/sandbox-selftest/`, one JSON record per run.

To pass:
- Every real-runtime test runs at least 3 times, and the deadline and crash-recovery tests run 10 times.
- Every run finishes within the deadline plus grace plus a set tolerance.
- No containers are left over.

All real-runtime tests must be repeated after any change to the runtime, image or configuration.

---

## 5. Files, commands, permissions and approvals

**New files:**
- `src/model_benchmarks/sandbox.py`: the policy and the controller.
- `src/model_benchmarks/sandbox_runtime.py`: the preflight checks, runtime inspection and cleanup.
- `src/model_benchmarks/sandbox_selftest.py`: the real-runtime test suite.
- `tests/test_sandbox_*.py` and `tests/fixtures/sandbox/`: the simulated tests and their fake Docker program.
- An M4 section in `docs/architecture.md`.

**Sub-tasks M4a–M4h:**
1. Policy.
2. Command builder.
3. Controller.
4. Preflight and inspection.
5. Cleanup and recovery.
6. Simulated tests.
7. Self-test suite.
8. Documentation and ledger.

**Who does what:**
- Coders work under the existing file permissions. junior-coder handles routine pieces. senior-coder handles the controller, cleanup and preflight.
- Tester runs the gate independently.
- Only you run `brew`, `colima`, `docker pull/load` and the self-test, because agent shells aren't allowed to run them.

### One approval decision covering everything

Please approve or reject this as a single bundle:

1. **Extend the standing authorization to M4a–M4h.** Real candidate runs and M5 stay excluded. Update the stale "through M2d" text in `AGENTS.md`.
2. **Backend:** Colima plus the Docker CLI with the dedicated `mb-sandbox` profile described in §2. No architecture change is needed.
3. **Steps you run yourself:**
   - `brew install colima docker`
   - create the profile
   - one download of `python:3.14.7-slim` arm64, pinned by digest (this is an external download)
4. **Policy numbers:**
   - resource limits as in §3
   - 1 MiB stdout and 256 KiB stderr
   - 20 s run time, 5 s grace and 30 s preflight
   - 256 MiB memory, 64 MiB of `/tmp` and 64 open files
5. **New files and output location:** the files in §5 above and the results folder `results/sandbox-selftest/`.
6. **Report-copy policy** ("policy now, files later"):
   - Add an `AGENTS.md` rule that, from M4 on, junior-coder saves each phase's final planning and implementation report word for word in `docs/reports/` (for example `docs/reports/M4-plan.md`).
   - M0–M3 get summaries rebuilt from the ledger, clearly labelled as summaries rather than originals.
   - `opencode.jsonc` gets a junior-coder edit allowance for `docs/reports/**`. That change needs your approval and a dated backup kept outside the repository.

I've stopped here. No files were changed, and M4 implementation and all candidate runs are still pending.
