# M6 — Planning report

- Milestone: M6 (B1 controlled correction workflow and cost measurement)
- Report type: final planning report (MB-M6-SPEC-001)
- Date: 2026-12-22
- Approval: approved by the user on 2026-12-22 (D1–D11 as recommended; pricing file location `benchmarks/pricing/`).

Verbatim copy of the orchestrator's final report.

---

# MB-M6-SPEC-001: M6 plan (correction workflow and cost measurement)

Read-only planning. No files were changed, no commands were run, and nothing in `benchmarks/b1/r1/hidden/*` was read.

## 1. Objective, requirements, assumptions

**Objective.** Turn the M5 first-attempt pipeline into a full B1 trial: an initial attempt plus at most two corrections, each driven by standardized feedback. Each attempt also gets token and cost measurement. M6 must be built and tested fully offline.

**Mandatory requirements** (from `AGENTS.md` and `docs/architecture.md`):
- At most 2 correction rounds. First-attempt success and eventual success are recorded separately.
- Feedback has identical form across models. It never reveals hidden expected values, tolerances, hidden inputs, runner diagnostics or raw candidate output (`architecture.md:1951`, `b1-acceptance.md` §9 and §11.5).
- Cost states stay distinct: reported, estimated, reconciled and unavailable. A missing value is never recorded as zero (M1 rule 9, M2 D6 and N11).
- No candidate code runs on the host. Agents never run docker or colima. Frozen r1 hidden files never change.
- M5 records must still replay.
- Speed and low cost never compensate for a correctness or safety failure.

**What already exists (verified in source):**
- `trial.py` already enforces most of the trial rules:
  - `MAX_CORRECTIONS = 2`;
  - a correction must carry a `correction_feedback` artifact (`ArtifactKind.CORRECTION_FEEDBACK` exists);
  - only a FAILED attempt may be followed by a correction;
  - the outcomes `PASSED_FIRST_ATTEMPT`, `PASSED_AFTER_CORRECTION`, `FAILED_AFTER_CORRECTIONS` and `INFRASTRUCTURE_FAILURE` are derived;
  - `TokenUsage` and `CostRecord` are stored per attempt (`CostRecord.actual` is REPORTED, MEASURED or UNAVAILABLE; `estimated` is ESTIMATED with a required `pricing_reference`, or UNAVAILABLE).
  - So the trial schema does not need to change.
- `b1_trial.run_b1_trial` takes a recorded response as bytes. **No adapter is connected to the trial loop yet.**
- `ModelRequest` requires the prompt to equal the assignment text. `OpenRouterAdapter.prepare_request` sends exactly one user message (`openrouter.py:361`). **Correction rounds therefore need a change to the adapter contract, which amends M2 D1.**
- A terminal trial refuses new artifacts (M1 R1). Billing reconciliation done after a trial closes therefore cannot be stored inside the trial.

**Assumptions:**
- The runner, image and M4 limits stay unchanged, so the recorded G5 stays valid.
- The OpenRouter generation-stats endpoint is documented (provider reference U20) but has not been verified live.
- M5 pilots are not compared with M6 trials (M5 D5).

**Documentation conflict to fix in M6a:** `architecture.md:1364` puts estimated costs with frozen pricing in M6, but `architecture.md:1366–1368` lists them under M8. Proposed split: M6 builds the mechanism and the pricing-file format; M8 freezes the actual prices used in comparative trials.

## 2. Decisions

All decisions D1–D11 need user approval.

### D1. What the feedback tells the model

| Level | Content | Leakage |
|---|---|---|
| L0 | PASS or FAIL only | none, but too little to act on |
| L1 | L0 + overall pass count (n of 142) + one closed-vocabulary failure type (no code, run disrupted, memory limit, non-stdlib import) | minimal |
| **L2 (recommended)** | L1 + failed-case counts grouped by **public requirement group**, each with plain-language failure kinds | see below |
| L3 | L2 + case IDs or inputs | **rejected**: hidden inputs would let a model hard-code answers |
| L4 | L3 + expected values, ULP distances or tolerances | **rejected** |

How L2 works:
- Hidden case classes map to public groups written only in terms of the public assignment:
  - G1: general formula, default n and keyword calls (ORD, DEF, KW);
  - G2: zero rates, requirement 5 (ZERO);
  - G3: annual compounding, requirement 6 (ANN);
  - G4: small and subnormal rates, requirement 4 (SMALL, CANC, SUB, NB);
  - G5: very large `periods_per_year`, requirement 8 (LARGEN, LIMIT);
  - G6: large finite results near the float range, requirement 7 (BIG, NEAROV);
  - G7: overflow, requirement 7 (OVF);
  - G8: invalid inputs, requirements 1–3 (INVR, INVT, INVN).
- Judge reason codes map to fixed sentences. `ULP_EXCEEDED` and `NOT_EXACT` both become "inaccurate result", so the tolerance policy is not revealed.
- Execution-failure kinds map as follows:
  - `TIMEOUT` and `BUDGET_EXHAUSTED` become "time limit"; the unpublished 16 s budget is not mentioned;
  - a load `CRASH` becomes "module failed to load", with no exception name;
  - a call `CRASH` and `PROTOCOL_VIOLATION` become "execution disrupted".
- The no-code codes, the M2 response classes (D4) and the R9 violation each get a fixed sentence.
- **Never included:** case IDs, class names, inputs, expected values, d values, tolerances, any string the candidate produced (exception names, stderr, `type_name`), tamper-scan flags (showing them would teach evasion) and per-group totals.

L2 leakage analysis: the model learns which public requirement it is failing, how many hidden cases fail in that group, and a coarse failure kind. That is the purpose of a correction round. The residual risk is probing: comparing counts across the two rounds gives only a few bits of information, so it is accepted.

Identical form across models: the feedback is rendered deterministically from closed vocabularies in a fixed order by a pure function. It contains no model-specific text. Identical judge input produces byte-identical feedback.

### D2. What context the model gets in a correction round

| Option | What is sent | Assessment |
|---|---|---|
| **A (recommended)** | A continued conversation: `[user: assignment, assistant: answer 0, user: feedback 1, (assistant: answer 1, user: feedback 2)]` | Natural for chat models; matches OpenAI-compatible local servers and the later OpenCode sessions |
| B | One fresh message containing the assignment, the previous code and the feedback | Same information, artificial framing |
| C | Assignment and feedback only | Tests regeneration rather than correction |

Rules for option A:
- Prior assistant turns contain the exact normalized answer. Reasoning text is never re-sent; it is not retained (N8).
- An answer that is null (empty, filtered or refused) or larger than 262,144 bytes is replaced by a fixed placeholder.
- Size check: worst case is 3 KB + 2 × 256 KiB + 2 × about 4 KB ≈ 530 KB, under the 1 MiB request limit.
- No system prompt is used.
- The feedback template is frozen as a public r1 file with a pinned hash, like the assignment (M5 D4). The user reviews its text before it is frozen.
- Every turn must be secret-scanned, not only the assignment.
- This amends M2 D1 ("exactly the assignment, one message").

### D3. How a trial ends

| Attempt k result | Next step |
|---|---|
| PASS (including PASS with a review hold) | Trial PASSED. Terminal. |
| FAIL: judged FAIL, no code, R9 violation, D6 candidate FAIL (`runner_disrupted`, `memory_limit`), or a D4 response class | k < 2: correction k+1 with feedback. k = 2: trial FAILED. |
| HARNESS_ERROR or NOT_EVALUATED (infrastructure, M4 refusal, manifest error, adapter infrastructure failure, INDETERMINATE) | Trial ABORTED (INFRASTRUCTURE_FAILURE). The series halts if D6 says halt. Earlier attempts and first-attempt success remain recorded. |
| Credential-like candidate source | ABORTED, NOT_EVALUATED, with a review hold. No correction and no automatic rerun. A human decides. |

- The M5 D5 pilot closure is **not** used for M6 trials.
- The trial protocol (`b1_correction_v1` versus `b1_pilot_v1`) is recorded in `environment.tools` when the trial is created.
- The review hold of the whole trial is set if *any* attempt is flagged.

### D4. Unusual model responses (M2 D7 deferral)

- These count as candidate FAIL and use up a correction: `EMPTY_ANSWER`, `OUTPUT_LIMITED` (the truncated answer is never treated as code, per A5), `FILTERED`, `REFUSAL` and `UNEXPECTED_TOOL_CALLS`. Each gets a no-code code such as `response_output_limited`.
- `INDETERMINATE` is a harness error, per N12.
- Output limits are frozen for each experiment.

### D5. Reruns after harness errors

- A rerun is a **new trial starting again at attempt 0** (M1 D5).
- Reruns are started by the operator, never automatically.
- A trial slot gets at most 2 reruns; after that it is recorded as unrunnable and escalated.
- Tokens and cost spent in aborted trials are reported separately as **harness overhead**, not as model economics.
- M7 reports aborted-trial counts per model, because harness errors could be correlated with the candidate.

### D6. How cost is measured

Per attempt:
- `actual` is the provider-reported cost (REPORTED) or UNAVAILABLE. Reported 0 stays REPORTED 0, as in N11.
- `estimated` = tokens × frozen price, or UNAVAILABLE.

Frozen pricing reference:
- One JSON file, for example `benchmarks/pricing/<id>.json`, checked with the strict parser.
- Fields: `pricing_id`, `version`, `retrieved_at`, `source_url`, and entries keyed by (adapter, requested model, routed provider) with USD per million tokens as Decimal strings for input, output and cache-read input.
- The record's `pricing_reference` is `"<id>@sha256:<hex>"`.
- **The user supplies or approves the prices**, taken from public pages. An agent may fetch public pages but makes no API calls.

Formula and precision:
- estimate = ((input − cached) × p_in + cached × p_cache + output × p_out) / 10⁶.
- Reasoning tokens are already part of output (N10) and are not counted twice.
- Computed in exact Decimal, with a local context of precision ≥ 60 and `Inexact` trapped. There is no rounding in storage; display rounding is M7.
- If cached tokens are unavailable, or cached > 0 with no cache price, the estimate is UNAVAILABLE.
- An estimate of 0 from zero tokens is a legitimate ESTIMATED 0, because it has a pricing basis.

Totals per trial:
- Computed per attempt, per trial and as cost to first PASS.
- A total is UNAVAILABLE if any part is UNAVAILABLE. A separately labelled `known_partial_sum` (a lower bound) may also be given.
- Input tokens grow across rounds because of D2; this is expected.

Budget guard (for live use later):
- A cumulative cap per run group.
- An attempt whose cost is unavailable is charged at its worst case: input estimate plus `output_token_limit` × p_out.

### D7. Reconciliation with OpenRouter's records

- Reconciliation records are kept in a separate append-only store, `results/cost-reconciliation/`, with record type `cost_reconciliation` v1. Trials are never changed.
- Each record holds: trial_id, attempt index, generation_id, reported cost, generation-stats cost, `equal`/`differs`/`unavailable`, exact absolute and relative difference, retrieval time and an evidence hash.
- The label is "provider-reconciled", **not** "billed". True billing (account activity or invoice) remains unverified.
- M6 builds the parser and the store against recorded fixtures only.
- **Separate user approval is needed for:** the live generation-stats GET, use of the real credential, and any live chat request.

### D8. Versioning and schema changes

| Item | Change |
|---|---|
| Trial `SCHEMA_VERSION` | Stays 1 |
| `b1_trial_artifacts` manifest | v2 (per-attempt entries, `response_form: text` or `exchange`); v1 still readable |
| New record types | `b1_correction_feedback` v1, `cost_reconciliation` v1 |
| Exchange record | Becomes `exchange/2` if the conversation hash cannot fit in `/1`; M6c decides |
| r1 hidden files | Unchanged |
| r1 public files | Gain the feedback policy file, hash-pinned as `B1_R1_FEEDBACK_SHA256` |

- The benchmark fingerprint is unchanged.
- A new "correction protocol v1" identifier is recorded. Changing it after the first comparative trial needs a new protocol version, and comparisons are made only within one version.

### D9. Candidate tests (M5 D7 had said "M6")

Recommendation: **defer running them**. The image has no pytest. Running them would need an image change (reopening M4) or a new trusted mini-runner plus a new G5 run. R10 never uses them for scoring. M6 keeps recording `tests_present` as a rubric fact.

### D10. Live calls

- MB-M6-AUTH-001 excludes all live calls.
- An optional later step, MB-M6-LIVE-001 (or folded into M8), would be a small live Ergo correction pilot with reconciliation, budget caps and an outer supervisor. The outer supervisor is the deferred M2e/M5 requirement: "independently enforceable outer execution deadlines and safe recovery".

### D11. Carry-overs

See section 4.

## 3. Sub-milestones

| ID | Deliverable | Depends on | Role | Verification |
|---|---|---|---|---|
| M6a | Spec freeze (docs): M6 section of `architecture.md` (D1–D10, M2 D1 amendment, M6/M8 pricing split); `b1-acceptance.md` §12 feedback policy and group mapping; public `benchmarks/b1/r1/correction-feedback.md` (template and sentences), user-reviewed and hashed; pricing-file format spec | approval | junior-coder (planner draft) | orchestrator + user text review |
| M6b | Carry-overs: N4 explicit raise; `provenance.py` (harness commit and tree state); N3 load-time hidden-vocabulary check | M6a | junior-coder | tester |
| M6c | Conversation requests: `ModelRequest` gains prior turns (assignment still first and hash-checked); OpenRouter and simulation build `messages`; all turns secret-scanned; exchange `/2` if needed | M6a | **senior-coder** (security-reviewed M2 code) | tester; all M2 tests unchanged and passing |
| M6d | `b1_feedback.py`: pure builder from judge report, D6 class, no-code code and response class → structured feedback v1 + rendered bytes | M6a | junior-coder | **tester independent leakage tests** |
| M6e | `costing.py`: pricing loader and validator, exact estimate, per-attempt `CostRecord`, trial totals, worst-case budget guard, reconciliation record schema and offline parser | M6a | junior-coder | tester (numerical) |
| M6f | Correction controller (`b1_correction.py`): adapter invoke → extract → execute → judge → feedback, attempts 0–2, D3/D4 rules, halt, recovery, review hold of the trial, manifest v2, protocol tag | M6b–e | **senior-coder** | tester (state matrix) |
| M6g | Replay v2: re-extract, re-judge, regenerate feedback bytes and compare hashes, recompute estimates; M5 pilot records still replay | M6f | junior-coder (escalate if needed) | tester |
| M6h | `b1_integration --correction-e2e`: scripted simulated adapter, real container, then replay | M6f, M6g | junior-coder; **user runs** | orchestrator reviews evidence |
| M6i | Closing review, ledger, `docs/reports/M6-implementation.md` | M6h | tester, advisor (if approved), junior-coder | — |

**Acceptance criteria:**
- **M6b:**
  - The forbidden-key guard raises an explicit exception, tested.
  - New trial records carry `harness_git_commit` and `harness_git_tree_state` (clean, dirty or unavailable) in `environment.tools`. These come from fixed-argument `git rev-parse HEAD` and `git status --porcelain --untracked-files=no` calls, with no shell, a timeout and a scrubbed environment. M6h evidence carries them too.
  - An unknown `match` rule, row field or expect kind in hidden assets raises `AssetIntegrityError`, so the run becomes a harness error. The frozen r1 assets pass the check.
- **M6c:**
  - An initial request is byte-identical to today's.
  - A correction request has the exact D2 structure. Placeholders are used for null or oversized answers.
  - A synthetic secret in any turn is rejected before anything is sent.
  - The 1 MiB request limit is enforced, and the worst case is tested.
- **M6d:**
  - Output is deterministic and byte-identical for identical inputs.
  - Tester-authored tests load the hidden files in-process and assert, **without printing anything**, that no case ID, class name, input or expected hex/decimal value appears in any rendered feedback across all reason combinations.
  - Candidate-controlled strings (exception names, stderr) are shown never to appear.
  - Scan flags never appear.
  - Every vocabulary member has a sentence (exhaustive test).
- **M6e (reference cases):**
  - 8 input + 2 output tokens at $0.09 / $0.30 per million → exactly `0.00000132`, the M2e value.
  - Zero tokens → ESTIMATED 0 with a pricing reference.
  - Any unavailable part → UNAVAILABLE total, never 0.
  - Cached tokens > 0 with no cache price → UNAVAILABLE.
  - Tokens of 10⁹ with 12-decimal prices are exact, with no `Inexact`.
  - Estimates add up across attempts and increase with tokens.
  - BYOK → actual UNAVAILABLE.
  - A reconciliation fixture with equal and with different costs yields the correct status and an exact difference.
- **M6f:**
  - A full matrix test with a fake session and the simulated adapter, covering pass-first, fail-fail-pass, fail-fail-fail, no-code then pass, output-limited, a harness error in round 2 (ABORTED, first-attempt result kept), a credential hold, and halt propagation.
  - A fourth attempt is impossible.
  - Feedback artifacts are stored before each correction and before the terminal snapshot.
- **M6g:** M5 evidence and synthetic M5 records replay. Corrected trials replay with matching feedback hashes.
- **M6h:** The user runs three scripted flows: benign_naive → benign_inf → reference (PASSED_AFTER_CORRECTION); three benign failures (FAILED_AFTER_CORRECTIONS); no code → reference. All replay with no mismatches. No new G5 run is needed because the runner and image are unchanged.
- **Every task:** the locked five-command gate passes, `dependencies = []`, `uv.lock` unchanged.

## 4. Carry-over dispositions

1. **Harness commit:** M6b. Recorded in `environment.tools`, so no schema change, plus the integration evidence. Recommend that M8 refuses comparative runs on a dirty tree.
2. **N4 (`assert` in `b1_execute.py`):** M6b. An explicit raise, since M6 touches nearby code anyway. `python -O` would otherwise remove the guard.
3. **N3 (judge fails open):** recommend doing it in M6b as a **load-time hidden-asset vocabulary check**. This closes the fail-open path (an unknown `match` rule currently falls through to PASS, `b1_judge.py:444–461`) without changing `_verdict`, so `JUDGE_VERSION` stays 2 and M5 replay is unaffected. The `_verdict` `else: raise` hardening and the version bump to 3 are deferred to the M8 freeze. *Alternative:* bump the judge to version 3 now and add judge-2/3 equivalence handling in replay. This is more work and gains nothing for the frozen assets.
4. **Review-record schema:** M6 does **not** add it. It belongs in M7 with its enforcement, to avoid building a schema nothing uses yet. M6 must persist per-attempt flags, compute the review hold of the whole trial, and create no publication, report or comparison output. Any M6 summary function is internal and returns the hold flag.
5. **N5 (replay checks consistency, not freshness):** M6 does not change this and repeats the disclosure. Replay v2 adds feedback-hash and cost-recomputation consistency, which is still not freshness. Signed or external evidence would be a new architecture decision and is not proposed.

## 5. Risks and open questions

1. **Feedback that is too helpful or too vague** shapes what "correction ability" means. The user's text review in M6a is the key control. After the first comparative trial the template is frozen.
2. **The adapter change touches security-reviewed M2 code**, hence senior-coder plus tester, with all M2 regression tests unchanged.
3. **Selection bias from harness-error reruns.** Mitigated by reporting aborts per model.
4. **Generation-stats semantics are unverified live.** The "reconciled" label must not be read as "billed".
5. **Growing context cost** in correction rounds penalizes verbose models. This is a real economic effect, reported per round.
6. **Open:** should the pricing file live under `benchmarks/` (versioned with benchmarks) or `docs/`? The recommendation is `benchmarks/pricing/`.
7. **Open:** the exact numbers for the per-run-group budget cap are set only when live use is authorized.

## 6. Forward-compatibility notes (not M6 scope)

- **Helps:**
  - The controller depends only on the `ModelAdapter` protocol, never on `OpenRouterAdapter`.
  - The `messages` conversation format is the OpenAI-compatible format that LM Studio and oMLX use.
  - The pricing key includes the adapter and routed provider, not only an OpenRouter model name.
  - Cost-basis handling uses closed enums with exhaustive matching, so adding a new basis forces explicit handling.
- **Local models (LM Studio, oMLX):**
  - They need a loopback-only transport allowlist, which M2 noted needs approval.
  - They need a distinct cost basis such as `LOCAL_NO_API_CHARGE`. This must never be stored as REPORTED 0 or as UNAVAILABLE; energy or hardware cost is out of scope.
  - Their token counts may be missing or use a different tokenizer, so they are labelled and cross-tokenizer comparisons flagged.
  - **Milestone:** a post-M9 "additional adapters" milestone (M10).
- **Anthropic Haiku:** needs a native Anthropic adapter or OpenRouter routing, plus a global provider-configuration change with user approval. Belongs in M10.
- **local-explorer evaluation:** this is a repository-exploration task, so it needs M9's OpenCode adapter and a new benchmark category (beyond B1–B4). That is a scope decision at M9.
- **junior-coder comparison:** fits B1–B4 through the direct adapter. M6 makes it harder for none of the models listed.

## 7. Proposed MB-M6-AUTH-001

> ## Standing development authorization (M6)
>
> - Approved by the user under MB-M6-AUTH-001 on <date>. MB-M5-AUTH-001 is exhausted on M5 acceptance.
> - Scope: sequential development of M6a–M6i (B1 controlled correction workflow and cost measurement) under decisions D1–D11 in `docs/reports/M6-plan.md`: L2 standardized feedback by public requirement group from closed vocabularies, frozen as a hash-pinned public r1 file after user text review; continued-conversation correction requests (amending M2 D1) with prior answers verbatim, placeholders for null or oversized answers, and every turn secret-scanned; at most two corrections with the D3/D4 termination rules; harness-error reruns as new operator-initiated trials (at most 2 per slot) with overhead reported separately; exact-Decimal estimated cost from a user-approved frozen pricing reference; unavailable values propagated, never zero; reconciliation records stored separately from trials; trial schema v1 unchanged, manifest v2, new record types versioned; M5 records still replayable; carry-overs N4, harness commit and the N3 load-time asset check; recorded, synthetic or scripted-simulated model responses only.
> - Excluded: live or external model API calls, including OpenRouter generation-stats lookups; real credentials; executing candidate pytest tests; changes to M4 limits, container policy, image, Colima profile or `RUNNER_SOURCE`; any change to frozen r1 hidden files; a review-record schema and any publication, reporting or comparison output (M7); additional adapters (local, Anthropic); new dependencies or tool-version changes; changes to global or provider configuration; running the real-container integration (the user runs it). A live correction and reconciliation pilot needs separate authorization (MB-M6-LIVE-001) covering model, budget cap, outer supervisor and credential handling.
> - Within that scope the orchestrator has the same powers as under MB-M5-AUTH-001.
> - Conditions: all conditions of MB-M5-AUTH-001 apply. Feedback never contains hidden inputs, expected values, tolerances, case IDs, class names, runner diagnostics, candidate-produced strings or scan flags. Feedback-leakage and cost-numerics tests are independently verified by the tester. The feedback text and the pricing values need user approval before freeze. Expected answers never enter containers. No candidate code runs on the host. If the user-run M6h shows a halt, a false PASS or a replay mismatch, work stops and is escalated.

## 8. Files read and limits

**Read:**
- `AGENTS.md` (project and global; from context);
- `docs/architecture.md`: lines 40–439, 1179–1378, 1760–1983;
- `docs/b1-acceptance.md`: lines 100–169, 460–559, 660–952;
- `docs/reports/M5-plan.md` and `docs/reports/M5-implementation.md`;
- ledger lines 4550–4679 and 5088–5553;
- `docs/providers/openrouter.md` (grep only);
- `benchmarks/b1/r1/assignment.md`;
- `trial.py`: lines 1–100, 540–1022;
- `schema.py`: lines 381–590;
- `b1_trial.py`: lines 60–499;
- `b1_execute.py`: lines 60–119;
- `adapter.py`: lines 940–1139 plus enums;
- `openrouter.py`: lines 340–489;
- greps of `b1_judge.py`, `exchange.py` and `simulation.py`.

**Not inspected:**
- `storage.py`, `exchange.py` validator details (whether `/1` can carry a conversation hash; deferred to M6c), `simulation.py` internals, `b1_extract.py` and the tests;
- hidden files and adversarial fixtures (excluded by rule).

No live facts were verified, including the generation-stats endpoint fields and current Ergo pricing.

## 9. Agent

planner, task MB-M6-SPEC-001. Configured model `anthropic-direct/claude-opus-5-5`; runtime model not independently verified (self-reported Claude Opus 5.5).
