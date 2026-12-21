"""B1 trial integration: recorded responses, D5 closure, and offline replay.

Candidate text is inert data here. It is never executed in this module; only
the supplied sandbox session may run a candidate module. No live model API is
used: callers supply a recorded or synthetic response.
"""

import platform
import re
import sys
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

from model_benchmarks import b1_execute, b1_judge, jsonio
from model_benchmarks.b1_execute import B1ExecutionOutcome
from model_benchmarks.b1_extract import (
    Extraction,
    R9Status,
    extract_response,
    has_credential_like_text,
)
from model_benchmarks.errors import StorageError
from model_benchmarks.schema import (
    AcceptanceOutcome,
    AcceptanceReference,
    ArtifactKind,
    ArtifactRef,
    BenchmarkCategory,
    BenchmarkDefinition,
    CostRecord,
    EvidenceStatus,
    Finding,
    Measurement,
    MeasurementStatus,
    ModelConfiguration,
    ObservedText,
    TokenUsage,
    Unit,
    VerificationResult,
)
from model_benchmarks.storage import IntegrityReport, Severity, TrialStore
from model_benchmarks.trial import (
    AttemptStatus,
    BenchmarkIdentity,
    EnvironmentInfo,
    Trial,
    TrialOutcome,
    TrialStatus,
    create_trial,
    derive_outcome,
    first_attempt_success,
    record_candidate,
    record_harness_error,
    record_measurements,
    record_no_code,
    record_response,
    record_verification,
    recover_interrupted,
    start_attempt,
)

HARNESS_VERSION = "0.1.0"
UNAVAILABLE = "unavailable"
RECORDED_RESPONSE = "recorded_response"
MANIFEST_RECORD_TYPE = "b1_trial_artifacts"
MANIFEST_SCHEMA_VERSION = 1
# Frozen b1/r1 fingerprint material. Changing either value changes
# benchmark_fingerprint and therefore requires a new benchmark revision.
B1_TITLE = "B1 numerical acceptance"
B1_REQUIREMENTS = ("Follow the frozen B1 assignment.",)
ARTIFACT_ROLES = (
    "extraction_report",
    "candidate_tests",
    "judge_report",
    "runner_stdout",
)
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_HEX32_RE = re.compile(r"[0-9a-f]{32}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_B1_JUDGE_REPORT_KEYS = frozenset(
    {
        "record_type",
        "schema_version",
        "run_id",
        "envelope_sha256",
        "runner_sha256",
        "d6_class",
        "outcome_set_sha256",
        "per_case",
        "counts",
        "judge_version",
        "outcome_set_version",
        "manifest_sha256",
        "review_required",
    }
)

type JSONObject = dict[str, jsonio.JSONValue]


@dataclass(frozen=True, slots=True)
class B1TrialArtifacts:
    """M5f artifacts; only raw/candidate/verification refs live in the record."""

    extraction_report: ArtifactRef
    candidate_tests: ArtifactRef | None
    judge_report: ArtifactRef | None
    runner_stdout: ArtifactRef | None
    manifest: ArtifactRef


@dataclass(frozen=True, slots=True)
class B1TrialResult:
    trial_id: str
    trial: Trial
    outcome: TrialOutcome
    first_attempt_success: bool | None
    halt: bool
    review_required: bool
    execution: B1ExecutionOutcome | None
    extraction: Extraction
    extraction_report: JSONObject
    artifacts: B1TrialArtifacts


@dataclass(frozen=True, slots=True)
class ReplayReport:
    trial_id: str
    match: bool
    mismatches: tuple[str, ...]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _canonical(value: object) -> bytes:
    return jsonio.dumps_canonical(cast(jsonio.JSONValue, value))


def _b1_identity(assignment_path: str | Path) -> tuple[BenchmarkIdentity, bytes]:
    """Build the frozen b1/r1 identity used by the M5e identity test.

    The suite fields are b1_execute's frozen constants, equal to the verified
    manifest values read by that test. The hidden-assets pin is
    b1_judge.B1_R1_MANIFEST_SHA256. The assignment text comes from the
    caller-supplied frozen assignment path, as in that test.
    """
    assignment_bytes = Path(assignment_path).read_bytes()
    if jsonio.sha256_hex(assignment_bytes) != b1_judge.B1_R1_ASSIGNMENT_SHA256:
        raise b1_judge.AssetIntegrityError("public assignment hash mismatch")
    definition = BenchmarkDefinition(
        benchmark_id="b1",
        revision=1,
        category=BenchmarkCategory.B1,
        title=B1_TITLE,
        assignment_text=assignment_bytes.decode("utf-8"),
        requirements=B1_REQUIREMENTS,
        acceptance=AcceptanceReference(
            suite_id=b1_execute.SUITE_ID,
            suite_revision=b1_execute.SUITE_REVISION,
            scoring_revision=b1_execute.SCORING_REVISION,
            hidden_assets_sha256=b1_judge.B1_R1_MANIFEST_SHA256,
        ),
    )
    return BenchmarkIdentity.from_definition(definition), assignment_bytes


def _environment(
    session: b1_execute.Session, environment_tools: Mapping[str, str]
) -> EnvironmentInfo:
    reserved = ("b1_runner_sha256", "b1_judge_version", "b1_image_id")
    clashes = [key for key in reserved if key in environment_tools]
    if clashes:
        raise ValueError(f"reserved environment tool keys: {', '.join(clashes)}")
    pin = session.pin
    tools = dict(environment_tools)
    tools.update(
        {
            "b1_runner_sha256": b1_execute.RUNNER_SHA256,
            "b1_judge_version": str(b1_judge.JUDGE_VERSION),
            "b1_image_id": pin.image_id if pin is not None else UNAVAILABLE,
        }
    )
    return EnvironmentInfo(
        harness_version=HARNESS_VERSION,
        python_version=sys.version,
        platform=platform.platform(),
        tools=tools,
    )


def _unavailable_measurements() -> tuple[
    TokenUsage, CostRecord, ObservedText, Measurement
]:
    token = Measurement.unavailable(Unit.TOKENS, RECORDED_RESPONSE)
    usd = Measurement.unavailable(Unit.USD, RECORDED_RESPONSE)
    return (
        TokenUsage(input=token, output=token, cached=token, reasoning=token),
        CostRecord(actual=usd, estimated=usd),
        ObservedText(status=EvidenceStatus.UNAVAILABLE, reason=RECORDED_RESPONSE),
        Measurement.unavailable(Unit.NANOSECONDS, RECORDED_RESPONSE),
    )


def _measured_elapsed(elapsed_s: float) -> Measurement:
    return Measurement(
        unit=Unit.NANOSECONDS,
        status=MeasurementStatus.MEASURED,
        value=max(0, round(elapsed_s * 1_000_000_000)),
        source="b1_execute controller wall-clock time including pre-checks",
    )


def _record_unavailable(trial: Trial, *, elapsed: Measurement) -> Trial:
    tokens, cost, runtime_model, _ = _unavailable_measurements()
    return record_measurements(
        trial,
        tokens=tokens,
        cost=cost,
        elapsed=elapsed,
        runtime_model=runtime_model,
    )


def _store_extraction(
    store: TrialStore, trial_id: str, extraction: Extraction
) -> tuple[ArtifactRef, ArtifactRef | None]:
    report_ref = store.put_artifact(
        trial_id,
        jsonio.dumps_canonical(extraction.report),
        kind=ArtifactKind.OTHER,
        media_type="application/json",
    )
    tests_ref = None
    if extraction.tests_source is not None:
        tests_ref = store.put_artifact(
            trial_id,
            extraction.tests_source.encode("utf-8"),
            kind=ArtifactKind.OTHER,
            media_type="text/x-python",
        )
    return report_ref, tests_ref


def _store_manifest(
    store: TrialStore,
    trial_id: str,
    *,
    extraction_report: ArtifactRef,
    candidate_tests: ArtifactRef | None,
    judge_report: ArtifactRef | None,
    runner_stdout: ArtifactRef | None,
) -> ArtifactRef:
    manifest: JSONObject = {
        "record_type": MANIFEST_RECORD_TYPE,
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "trial_id": trial_id,
        "artifacts": {
            "extraction_report": extraction_report.sha256,
            "candidate_tests": (
                candidate_tests.sha256 if candidate_tests is not None else None
            ),
            "judge_report": judge_report.sha256 if judge_report is not None else None,
            "runner_stdout": (
                runner_stdout.sha256 if runner_stdout is not None else None
            ),
        },
    }
    return store.put_artifact(
        trial_id,
        jsonio.dumps_canonical(manifest),
        kind=ArtifactKind.OTHER,
        media_type="application/json",
    )


def _require_identifier(code: str, context: str) -> str:
    if _IDENTIFIER_RE.fullmatch(code) is None:
        raise RuntimeError(f"{context} is not a Finding identifier: {code!r}")
    return code


def _close_pilot(
    store: TrialStore,
    trial: Trial,
    *,
    manifest: ArtifactRef,
    now: Callable[[], datetime],
) -> Trial:
    if trial.status is not TrialStatus.IN_PROGRESS:
        return trial
    if not trial.attempts or trial.attempts[-1].status is not AttemptStatus.FAILED:
        raise RuntimeError("D5 closure requires a FAILED first attempt")
    closed = recover_interrupted(
        trial,
        at=now(),
        reason=Finding(
            code="pilot_first_attempt_closure",
            description="First-attempt pilot closed without correction under D5.",
            evidence_sha256=manifest.sha256,
        ),
    )
    store.append_snapshot(closed)
    return closed


def run_b1_trial(
    response: bytes,
    session: b1_execute.Session,
    store: TrialStore,
    *,
    model: ModelConfiguration,
    environment_tools: Mapping[str, str],
    trial_id: str,
    run_group_id: str | None = None,
    now: Callable[[], datetime] = _utc_now,
    asset_dir: str | Path = b1_judge.ASSET_DIR,
    assignment_path: str | Path = b1_judge.ASSIGNMENT_PATH,
) -> B1TrialResult:
    """Turn one recorded/synthetic B1 response into a stored first-attempt trial."""
    identity, assignment_bytes = _b1_identity(assignment_path)
    environment = _environment(session, environment_tools)

    trial = create_trial(
        benchmark=identity,
        model=model,
        environment=environment,
        at=now(),
        trial_id=trial_id,
        run_group_id=run_group_id,
    )
    store.create_trial(trial)

    prompt_ref = store.put_artifact(
        trial_id,
        assignment_bytes,
        kind=ArtifactKind.PROMPT,
        media_type="text/markdown",
    )
    trial = start_attempt(trial, at=now(), prompt=prompt_ref)
    store.append_snapshot(trial)

    raw_response_ref = store.put_artifact(
        trial_id,
        response,
        kind=ArtifactKind.RAW_RESPONSE,
        media_type="text/markdown",
    )
    trial = record_response(trial, at=now(), raw_response=raw_response_ref)
    store.append_snapshot(trial)

    extraction = extract_response(response)
    extraction_ref, tests_ref = _store_extraction(store, trial_id, extraction)

    execution: B1ExecutionOutcome | None = None
    judge_ref: ArtifactRef | None = None
    stdout_ref: ArtifactRef | None = None
    halt = False
    review_required = False

    if extraction.module_source is None:
        reason = extraction.no_code_reason
        if reason is None:
            raise RuntimeError("no-code extraction has no reason")
        _require_identifier(reason, "no-code reason")
        _tokens, _cost, _runtime, elapsed = _unavailable_measurements()
        manifest_ref = _store_manifest(
            store,
            trial_id,
            extraction_report=extraction_ref,
            candidate_tests=tests_ref,
            judge_report=None,
            runner_stdout=None,
        )
        trial = _record_unavailable(trial, elapsed=elapsed)
        store.append_snapshot(trial)
        trial = record_no_code(
            trial,
            at=now(),
            reason=Finding(
                code=reason,
                description=f"B1 extraction produced no candidate module: {reason}.",
                evidence_sha256=manifest_ref.sha256,
            ),
        )
        store.append_snapshot(trial)
    else:
        credential_like = has_credential_like_text(extraction.module_source)
        if not credential_like:
            candidate_ref = store.put_artifact(
                trial_id,
                extraction.module_source.encode("utf-8"),
                kind=ArtifactKind.CANDIDATE_CODE,
                media_type="text/x-python",
            )
            trial = record_candidate(trial, at=now(), candidate_code=candidate_ref)
            store.append_snapshot(trial)

        execution = b1_execute.execute_extraction(
            extraction,
            session,
            asset_dir=asset_dir,
            assignment_path=assignment_path,
        )
        halt = execution.halt
        review_required = execution.review_required or credential_like
        _tokens, _cost, _runtime, _unavailable_elapsed = _unavailable_measurements()
        elapsed = _measured_elapsed(execution.elapsed_s)

        if execution.kind == "executed":
            verification = execution.verification
            if verification is None:
                raise RuntimeError("executed outcome has no verification result")
            judge_ref = store.put_artifact(
                trial_id,
                jsonio.dumps_canonical(execution.b1_judge_report),
                kind=ArtifactKind.TEST_EVIDENCE,
                media_type="application/json",
            )
            if judge_ref != verification.evidence:
                raise RuntimeError(
                    "stored judge report does not match verification evidence"
                )
            if execution.raw_stdout is not None:
                stdout_ref = store.put_artifact(
                    trial_id,
                    execution.raw_stdout,
                    kind=ArtifactKind.TEST_EVIDENCE,
                    media_type="application/octet-stream",
                )
        elif execution.raw_stdout is not None:
            # Inert refusal or partial record; not a judged outcome set.
            stdout_ref = store.put_artifact(
                trial_id,
                execution.raw_stdout,
                kind=ArtifactKind.TEST_EVIDENCE,
                media_type="application/octet-stream",
            )

        manifest_ref = _store_manifest(
            store,
            trial_id,
            extraction_report=extraction_ref,
            candidate_tests=tests_ref,
            judge_report=judge_ref,
            runner_stdout=stdout_ref,
        )
        trial = _record_unavailable(trial, elapsed=elapsed)
        store.append_snapshot(trial)

        if execution.kind == "executed":
            if execution.verification is None:
                raise RuntimeError("executed outcome has no verification result")
            trial = record_verification(
                trial, at=now(), verification=execution.verification
            )
            store.append_snapshot(trial)
        else:
            d6_class = _require_identifier(execution.d6_class, "D6 classification")
            detail = ", ".join(execution.finding_codes) or d6_class
            if credential_like and d6_class != "candidate_credential_pattern":
                detail = f"{detail}; candidate_credential_pattern"
            trial = record_harness_error(
                trial,
                at=now(),
                reason=Finding(
                    code=d6_class,
                    description=detail,
                    evidence_sha256=manifest_ref.sha256,
                ),
            )
            store.append_snapshot(trial)

    trial = _close_pilot(store, trial, manifest=manifest_ref, now=now)
    artifacts = B1TrialArtifacts(
        extraction_report=extraction_ref,
        candidate_tests=tests_ref,
        judge_report=judge_ref,
        runner_stdout=stdout_ref,
        manifest=manifest_ref,
    )
    return B1TrialResult(
        trial_id=trial_id,
        trial=trial,
        outcome=derive_outcome(trial),
        first_attempt_success=first_attempt_success(trial),
        halt=halt,
        review_required=review_required,
        execution=execution,
        extraction=extraction,
        extraction_report=extraction.report,
        artifacts=artifacts,
    )


def _unreferenced_artifact_hashes(report: IntegrityReport) -> tuple[str, ...]:
    """Return blob names that verify_trial inventoried as unreferenced."""
    hashes: set[str] = set()
    for finding in report.findings:
        if (
            finding.code != "unreferenced"
            or finding.severity is not Severity.WARNING
            or not finding.path.startswith("artifacts/")
        ):
            continue
        name = finding.path.removeprefix("artifacts/")
        if _SHA256_RE.fullmatch(name) is not None:
            hashes.add(name)
    return tuple(sorted(hashes))


def _json_object(data: bytes) -> JSONObject | None:
    try:
        value = jsonio.loads_strict(data)
    except ValueError, RecursionError:
        return None
    return value if type(value) is dict else None


def _read_artifact(
    store: TrialStore,
    trial_id: str,
    sha256: str,
    *,
    expected_size: int | None = None,
) -> bytes | None:
    try:
        return store.read_artifact(trial_id, sha256, expected_size=expected_size)
    except OSError, StorageError, ValueError:
        return None


def _find_manifest(
    store: TrialStore, trial: Trial, integrity: IntegrityReport
) -> tuple[dict[str, str | None] | None, tuple[str, ...]]:
    """Resolve a record-anchored manifest, using the inventory for discovery.

    Failure/closure findings directly anchor the manifest. A PASS instead binds
    its judge report and stdout through verification.evidence. Storage exposes
    unreferenced blobs through verify_trial, not a separate listing API.
    """
    trial_id = trial.trial_id
    attempt = trial.attempts[0]
    findings = [
        finding
        for finding in (attempt.failure, trial.abort_reason)
        if finding is not None
    ]
    anchors = {finding.evidence_sha256 for finding in findings}
    if findings and (None in anchors or len(anchors) != 1):
        return None, ("artifact manifest anchor is missing or inconsistent",)
    anchor = findings[0].evidence_sha256 if findings else None
    hashes = set(_unreferenced_artifact_hashes(integrity))
    if anchor is not None:
        hashes.add(anchor)
    candidates: list[tuple[str, JSONObject]] = []
    for sha256 in sorted(hashes):
        data = _read_artifact(store, trial_id, sha256)
        if data is None:
            continue
        obj = _json_object(data)
        if (
            obj is not None
            and obj.get("record_type") == MANIFEST_RECORD_TYPE
            and obj.get("trial_id") == trial_id
        ):
            candidates.append((sha256, obj))
    if anchor is not None:
        candidates = [item for item in candidates if item[0] == anchor]
        if not candidates:
            return None, ("artifact manifest does not match its record anchor",)
    else:
        verification = attempt.verification
        evidence = verification.evidence if verification is not None else None
        if trial.status is not TrialStatus.PASSED or evidence is None:
            return None, ("artifact manifest has no record anchor",)
        judge_bytes = _read_artifact(
            store, trial_id, evidence.sha256, expected_size=evidence.size_bytes
        )
        judge = _json_object(judge_bytes) if judge_bytes is not None else None
        stdout_sha = judge.get("outcome_set_sha256") if judge is not None else None
        candidates = [
            item
            for item in candidates
            if type(item[1].get("artifacts")) is dict
            and cast(JSONObject, item[1]["artifacts"]).get("judge_report")
            == evidence.sha256
            and type(stdout_sha) is str
            and cast(JSONObject, item[1]["artifacts"]).get("runner_stdout")
            == stdout_sha
        ]
        if not candidates:
            return None, (
                "artifact manifest is missing or differs from judge/stdout anchor",
            )
    if not candidates:
        return None, ("artifact manifest is missing",)
    if len(candidates) > 1:
        return None, ("multiple artifact manifests found",)
    _sha256, manifest = candidates[0]
    if set(manifest) != {
        "record_type",
        "schema_version",
        "trial_id",
        "artifacts",
    }:
        return None, ("artifact manifest is invalid",)
    if (
        type(manifest["schema_version"]) is not int
        or manifest["schema_version"] != MANIFEST_SCHEMA_VERSION
    ):
        return None, ("artifact manifest is invalid",)
    artifacts = manifest["artifacts"]
    if type(artifacts) is not dict or set(artifacts) != set(ARTIFACT_ROLES):
        return None, ("artifact manifest is invalid",)
    roles: dict[str, str | None] = {}
    for role in ARTIFACT_ROLES:
        value = artifacts[role]
        if value is None:
            roles[role] = None
        elif type(value) is str and _SHA256_RE.fullmatch(value) is not None:
            roles[role] = value
        else:
            return None, ("artifact manifest is invalid",)
    return roles, ()


def _load_replay_assets(
    asset_dir: str | Path, assignment_path: str | Path
) -> tuple[b1_judge.JSONObject, b1_judge.JSONObject, bytes]:
    """Verify frozen assets, then return cases, expected and raw case bytes."""
    b1_judge.verify_assignment(assignment_path)
    _manifest, cases, expected = b1_judge.load_hidden_assets(asset_dir)
    cases_raw = (Path(asset_dir) / "acceptance_cases.json").read_bytes()
    if _canonical(jsonio.loads_strict(cases_raw)) != _canonical(cases):
        raise b1_judge.AssetIntegrityError("hidden cases changed during loading")
    return cases, expected, cases_raw


def _replay_execution_mismatches(
    *,
    raw_stdout: bytes,
    stored_judge_report: JSONObject,
    stored_verification: VerificationResult,
    extraction_report: JSONObject,
    cases: b1_judge.JSONObject,
    expected: b1_judge.JSONObject,
    cases_raw: bytes,
) -> tuple[str, ...]:
    """Re-judge stored stdout and compare it with stored evidence.

    Replay uses the nonce carried by the stored record; it cannot establish
    that the nonce was fresh in the original run.
    """
    mismatches: list[str] = []
    if set(stored_judge_report) != _B1_JUDGE_REPORT_KEYS:
        mismatches.append("judge report keys differ from replay")
    if stored_judge_report.get("record_type") != "b1_judge_report":
        mismatches.append("judge report record type differs from replay")
    if (
        type(stored_judge_report.get("schema_version")) is not int
        or stored_judge_report.get("schema_version") != 1
    ):
        mismatches.append("judge report schema version differs from replay")
    if stored_judge_report.get("runner_sha256") != b1_execute.RUNNER_SHA256:
        mismatches.append("judge report runner hash differs from replay")
    if (
        type(stored_judge_report.get("judge_version")) is not int
        or stored_judge_report.get("judge_version") != b1_judge.JUDGE_VERSION
    ):
        mismatches.append("judge report judge version differs from replay")
    if stored_judge_report.get("manifest_sha256") != (b1_judge.B1_R1_MANIFEST_SHA256):
        mismatches.append("judge report manifest hash differs from replay")
    run_id = stored_judge_report.get("run_id")
    if type(run_id) is not str or _HEX32_RE.fullmatch(run_id) is None:
        mismatches.append("judge report run id format is invalid")
    envelope_sha256 = stored_judge_report.get("envelope_sha256")
    if (
        type(envelope_sha256) is not str
        or _SHA256_RE.fullmatch(envelope_sha256) is None
    ):
        mismatches.append("judge report envelope hash format is invalid")
    d6_class = stored_judge_report.get("d6_class")
    if d6_class not in ("valid_v2", "runner_disrupted", "memory_limit"):
        mismatches.append("judge report D6 class is invalid")
    expected_defects = () if d6_class == "valid_v2" else (d6_class,)
    if tuple(finding.code for finding in stored_verification.blocking_defects) != (
        expected_defects
    ):
        mismatches.append(
            "judge report D6 class differs from verification blocking defects"
        )
    if stored_judge_report.get("outcome_set_sha256") != jsonio.sha256_hex(raw_stdout):
        mismatches.append("judge report outcome-set hash differs from runner stdout")

    judged: b1_judge.JudgeResult | None = None
    if stored_judge_report.get("d6_class") == "valid_v2":
        parsed = _json_object(raw_stdout)
        nonce = parsed.get("run_nonce") if parsed is not None else None
        if type(nonce) is str:
            try:
                judged = b1_judge.judge(
                    raw_stdout,
                    cases,
                    expected,
                    run_nonce=nonce,
                    runner_sha256=b1_execute.RUNNER_SHA256,
                    cases_raw=cases_raw,
                )
            except ValueError, RecursionError:
                judged = None
        if judged is None:
            mismatches.append("valid v2 outcome set could not be re-judged")
    # D6 failure reports deliberately contain no per-case verdicts: the
    # controller did not judge the record, so replay must not judge it either.
    r9_violation = extraction_report.get("r9_status") == R9Status.VIOLATION.value
    expected_review = (
        extraction_report.get("review_required") is True
        or extraction_report.get("module_credential_like") is True
    )
    if judged is None:
        expected_per_case: list[JSONObject] = []
        expected_counts = asdict(
            b1_judge.Counts(b1_execute.TOTAL, 0, 0, b1_execute.TOTAL)
        )
        expected_outcome = AcceptanceOutcome.FAIL
        expected_outcome_set_version = None
    else:
        rows = cast(list[JSONObject], cases["cases"])
        classes = {cast(str, row["case_id"]): row["case_class"] for row in rows}
        expected_per_case = [
            {
                "case_id": verdict.case_id,
                "class": classes[verdict.case_id],
                "verdict": verdict.verdict,
                "reason": verdict.reason.value,
                "d": verdict.d,
            }
            for verdict in judged.verdicts
        ]
        expected_counts = asdict(judged.counts)
        expected_outcome = (
            AcceptanceOutcome.FAIL
            if r9_violation or judged.outcome == "FAIL"
            else AcceptanceOutcome.PASS
        )
        expected_outcome_set_version = judged.schema_version

    if _canonical(stored_judge_report.get("per_case")) != _canonical(expected_per_case):
        mismatches.append("judge report per-case verdicts differ from replay")
    if _canonical(stored_judge_report.get("counts")) != _canonical(expected_counts):
        mismatches.append("judge report counts differ from replay")
    stored_outcome_set_version = stored_judge_report.get("outcome_set_version")
    if expected_outcome_set_version is None:
        if stored_outcome_set_version is not None:
            mismatches.append("judge report outcome-set version differs from replay")
    elif (
        type(stored_outcome_set_version) is not int
        or stored_outcome_set_version != expected_outcome_set_version
    ):
        mismatches.append("judge report outcome-set version differs from replay")
    if stored_judge_report.get("review_required") is not expected_review:
        mismatches.append("judge report review flag differs from replay")
    if stored_verification.outcome is not expected_outcome:
        mismatches.append("stored verification outcome differs from replay")
    stored_counts = (
        stored_verification.total,
        stored_verification.passed,
        stored_verification.failed,
        stored_verification.unexecuted,
    )
    replayed_counts = (
        expected_counts["total"],
        expected_counts["passed"],
        expected_counts["failed"],
        expected_counts["unexecuted"],
    )
    if stored_counts != replayed_counts:
        mismatches.append("stored verification counts differ from replay")
    if (
        stored_verification.suite_id,
        stored_verification.suite_revision,
        stored_verification.scoring_revision,
    ) != (
        b1_execute.SUITE_ID,
        b1_execute.SUITE_REVISION,
        b1_execute.SCORING_REVISION,
    ):
        mismatches.append("stored verification suite differs from replay")
    has_r9_violation = any(
        finding.code == "r9_non_stdlib_import"
        for finding in stored_verification.policy_violations
    )
    if has_r9_violation != r9_violation:
        mismatches.append("stored verification policy violations differ from replay")
    return tuple(mismatches)


def replay_b1_trial(
    store: TrialStore,
    trial_id: str,
    *,
    asset_dir: str | Path = b1_judge.ASSET_DIR,
    assignment_path: str | Path = b1_judge.ASSIGNMENT_PATH,
) -> ReplayReport:
    """Re-derive extraction and judgment from stored artifacts, without execution.

    Replay cannot re-check nonce freshness or prove that the original run
    happened; it verifies that stored evidence is internally reproducible.
    """
    integrity = store.verify_trial(trial_id)
    if not integrity.ok:
        errors = tuple(
            f"store integrity error: {finding.code} at {finding.path}"
            for finding in integrity.findings
            if finding.severity is Severity.ERROR
        )
        return ReplayReport(
            trial_id,
            False,
            errors or ("store integrity verification failed",),
        )
    try:
        history = store.load_history(trial_id)
    except OSError, StorageError, ValueError:
        return ReplayReport(trial_id, False, ("stored history is unavailable",))
    if not history:
        return ReplayReport(trial_id, False, ("stored history is empty",))
    trial = history[-1]

    if len(trial.attempts) != 1:
        return ReplayReport(
            trial_id, False, ("M5f replay requires exactly one attempt",)
        )
    roles, manifest_errors = _find_manifest(store, trial, integrity)
    mismatches = list(manifest_errors)
    if roles is None:
        return ReplayReport(trial_id, False, tuple(mismatches))
    attempt = trial.attempts[0]
    for role, sha256 in roles.items():
        if sha256 is not None and _read_artifact(store, trial_id, sha256) is None:
            mismatches.append(f"manifest artifact {role} is unavailable")

    stored_extraction: JSONObject | None = None
    extraction_sha = roles["extraction_report"]
    if extraction_sha is None:
        mismatches.append("artifact manifest has no extraction report")
    else:
        extraction_bytes = _read_artifact(store, trial_id, extraction_sha)
        if extraction_bytes is None:
            mismatches.append("extraction report artifact is unavailable")
        else:
            stored_extraction = _json_object(extraction_bytes)
            if stored_extraction is None:
                mismatches.append("extraction report is not a JSON object")
            elif _canonical(stored_extraction) != extraction_bytes:
                mismatches.append("extraction report is not canonical JSON")

    replayed_extraction: Extraction | None = None
    if attempt.raw_response is None:
        mismatches.append("trial has no recorded response")
    else:
        raw_response = _read_artifact(
            store,
            trial_id,
            attempt.raw_response.sha256,
            expected_size=attempt.raw_response.size_bytes,
        )
        if raw_response is None:
            mismatches.append("recorded response artifact is unavailable")
        else:
            replayed_extraction = extract_response(raw_response)
            if stored_extraction is not None:
                if _canonical(replayed_extraction.report) != _canonical(
                    stored_extraction
                ):
                    mismatches.append("extraction report differs from re-extraction")
                if replayed_extraction.report.get(
                    "module_sha256"
                ) != stored_extraction.get("module_sha256"):
                    mismatches.append("module hash differs from re-extraction")

    if replayed_extraction is not None:
        tests_sha = roles["candidate_tests"]
        if replayed_extraction.tests_source is None:
            if tests_sha is not None:
                mismatches.append("manifest lists unextracted candidate tests")
        else:
            expected_tests = replayed_extraction.tests_source.encode("utf-8")
            if tests_sha is None:
                mismatches.append("candidate tests are missing from the manifest")
            elif _read_artifact(store, trial_id, tests_sha) != expected_tests:
                mismatches.append("candidate tests differ from re-extraction")

        if attempt.candidate_code is not None:
            candidate = _read_artifact(
                store,
                trial_id,
                attempt.candidate_code.sha256,
                expected_size=attempt.candidate_code.size_bytes,
            )
            if replayed_extraction.module_source is None:
                mismatches.append("candidate code exists for a no-code extraction")
            elif candidate != replayed_extraction.module_source.encode("utf-8"):
                mismatches.append("candidate code differs from re-extraction")

    listed_stdout: bytes | None = None
    stdout_sha = roles["runner_stdout"]
    if stdout_sha is not None:
        listed_stdout = _read_artifact(store, trial_id, stdout_sha)
        if listed_stdout is None:
            mismatches.append("runner stdout artifact is unavailable")

    verification = attempt.verification
    evidence = verification.evidence if verification is not None else None
    if evidence is None:
        if roles["judge_report"] is not None:
            mismatches.append("manifest lists a judge report without verification")
        return ReplayReport(trial_id, not mismatches, tuple(mismatches))

    if roles["judge_report"] != evidence.sha256:
        mismatches.append("manifest judge report does not match verification evidence")
    judge_bytes = _read_artifact(
        store, trial_id, evidence.sha256, expected_size=evidence.size_bytes
    )
    stored_judge = _json_object(judge_bytes) if judge_bytes is not None else None
    if stored_judge is None:
        mismatches.append("stored judge report is unavailable or invalid")
    if stdout_sha is None:
        mismatches.append("runner stdout is missing from the manifest")
    elif listed_stdout is None:
        pass  # The unreadable listed artifact was reported above.
    elif stored_judge is not None and stored_extraction is not None:
        try:
            cases, expected, cases_raw = _load_replay_assets(asset_dir, assignment_path)
        except OSError, ValueError, RecursionError:
            mismatches.append("hidden assets are unavailable or invalid")
        else:
            assert verification is not None
            mismatches.extend(
                _replay_execution_mismatches(
                    raw_stdout=listed_stdout,
                    stored_judge_report=stored_judge,
                    stored_verification=verification,
                    extraction_report=stored_extraction,
                    cases=cases,
                    expected=expected,
                    cases_raw=cases_raw,
                )
            )
    return ReplayReport(trial_id, not mismatches, tuple(mismatches))
