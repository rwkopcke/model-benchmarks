# M4 — Final planning report

- Milestone: M4 (restricted candidate-execution environment)
- Report type: planning (design review)
- Date: 2026-12-19
- Verbatim copy of the orchestrator's final report.

---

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

---

## Later notes (not part of the verbatim report)

- 2026-12-19: The user approved the full bundle (MB-M4-AUTH-001), including
  the report-folder permission. The user also approved, and applied
  personally, additional `opencode.jsonc` allowances: edit access for the
  approved M4 files, `AGENTS.md`, `docs/architecture.md` and
  `docs/reports/*`, plus the five locked offline verification commands. The
  user reported keeping a backup outside the repository. The user will
  install Colima, Docker and the Python image only when the real-runtime
  self-test (M4g) needs them.
