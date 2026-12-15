"""Trial lifecycle, state-machine and append-only historical integrity tests."""

import json
import uuid
from collections.abc import Callable, Mapping
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import cast

import pytest

from model_benchmarks.errors import (
    CorrectionLimitError,
    CredentialError,
    MalformedJSONError,
    RecordError,
    TransitionError,
    UnsupportedSchemaError,
)
from model_benchmarks.jsonio import (
    MAX_INPUT_BYTES,
    MAX_PARAMETER_DEPTH,
    JSONValue,
    ObjectReader,
    dumps_canonical,
    dumps_pretty,
)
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
from model_benchmarks.trial import (
    ATTEMPT_TRANSITIONS,
    MAX_CORRECTIONS,
    Attempt,
    AttemptStatus,
    BenchmarkIdentity,
    EnvironmentInfo,
    StatusEvent,
    Trial,
    TrialOutcome,
    TrialStatus,
    corrections_used,
    create_trial,
    derive_outcome,
    dump_trial,
    eventual_success,
    first_attempt_success,
    load_trial,
    new_trial_id,
    record_candidate,
    record_harness_error,
    record_measurements,
    record_no_code,
    record_response,
    record_verification,
    recover_interrupted,
    start_attempt,
    validate_attempt_transition,
    validate_history,
    validate_successor,
)

AT = datetime(2026, 12, 15, tzinfo=UTC)
EARLIER = AT - timedelta(days=1)
TRIAL_ID = "019b22e8-2200-7000-8000-000000000001"
REASON = Finding(code="interrupted", description="Operation interrupted.")


def artifact(kind: ArtifactKind, *, digest: str = "a" * 64) -> ArtifactRef:
    return ArtifactRef(
        sha256=digest, size_bytes=123, kind=kind, media_type="text/plain"
    )


def runtime() -> ObservedText:
    return ObservedText(status=EvidenceStatus.UNAVAILABLE, reason="not exposed")


def environment(*, tools: Mapping[str, str] | None = None) -> EnvironmentInfo:
    return EnvironmentInfo(
        harness_version="0.1",
        python_version="3.14.7",
        platform="darwin",
        tools={} if tools is None else tools,
    )


def model(*, parameters: Mapping[str, object] | None = None) -> ModelConfiguration:
    return ModelConfiguration(
        provider="simulated",
        adapter="direct",
        requested_model="model",
        runtime_model=runtime(),
        parameters={} if parameters is None else parameters,
    )


def definition() -> BenchmarkDefinition:
    return BenchmarkDefinition(
        benchmark_id="b1.numeric",
        revision=1,
        category=BenchmarkCategory.B1,
        title="B1",
        assignment_text="Assignment.",
        requirements=["Use the specified interface."],
        acceptance=AcceptanceReference(
            suite_id="suite.b1",
            suite_revision=1,
            scoring_revision=1,
            hidden_assets_sha256="a" * 64,
        ),
    )


def creation() -> Trial:
    return create_trial(
        trial_id=TRIAL_ID,
        benchmark=BenchmarkIdentity.from_definition(definition()),
        model=model(),
        environment=environment(),
        at=AT,
        run_group_id="group-1",
    )


def verification(
    outcome: AcceptanceOutcome = AcceptanceOutcome.PASS,
) -> VerificationResult:
    incomplete = outcome is AcceptanceOutcome.NOT_EVALUATED
    return VerificationResult(
        suite_id="suite.b1",
        suite_revision=1,
        scoring_revision=1,
        total=1,
        passed=int(outcome is AcceptanceOutcome.PASS),
        failed=int(outcome is AcceptanceOutcome.FAIL),
        unexecuted=int(incomplete),
        outcome=outcome,
        evidence=None if incomplete else artifact(ArtifactKind.TEST_EVIDENCE),
        unavailable_reason="not executed" if incomplete else None,
    )


def started(trial: Trial | None = None) -> Trial:
    previous = creation() if trial is None else trial
    return start_attempt(
        previous,
        at=AT,
        prompt=artifact(ArtifactKind.PROMPT),
        correction_feedback=None
        if not previous.attempts
        else artifact(ArtifactKind.CORRECTION_FEEDBACK),
    )


def responded(trial: Trial | None = None) -> Trial:
    return record_response(
        started() if trial is None else trial,
        at=EARLIER,
        raw_response=artifact(ArtifactKind.RAW_RESPONSE),
    )


def awaiting(trial: Trial | None = None) -> Trial:
    return record_candidate(
        responded() if trial is None else trial,
        at=AT,
        candidate_code=artifact(ArtifactKind.CANDIDATE_CODE),
    )


def finish(trial: Trial, outcome: AcceptanceOutcome) -> Trial:
    return record_verification(
        awaiting(responded(started(trial))), at=AT, verification=verification(outcome)
    )


def failed_trials(count: int) -> Trial:
    trial = creation()
    for _ in range(count):
        trial = finish(trial, AcceptanceOutcome.FAIL)
    return trial


def with_last(trial: Trial, attempt: Attempt) -> Trial:
    return replace(
        trial, sequence=trial.sequence + 1, attempts=(*trial.attempts[:-1], attempt)
    )


def reported_cost(value: str) -> CostRecord:
    return CostRecord(
        actual=Measurement(
            unit=Unit.USD,
            status=MeasurementStatus.REPORTED,
            value=Decimal(value),
            source="provider",
        ),
        estimated=Measurement.unavailable(Unit.USD, "not estimated"),
    )


def test_creation_and_identity() -> None:
    trial = creation()
    assert trial.sequence == 0
    assert trial.attempts == ()
    assert trial.status is TrialStatus.IN_PROGRESS
    assert trial.closed_at is None
    assert trial.abort_reason is None
    assert trial.benchmark.benchmark_fingerprint == definition().benchmark_fingerprint()
    assert "assignment_text" not in trial.benchmark.to_json_obj()
    assert trial.to_json_obj()["model"] == model().to_json_obj()
    assert trial.record_fingerprint() == creation().record_fingerprint()
    assert derive_outcome(trial) is TrialOutcome.IN_PROGRESS
    assert first_attempt_success(trial) is None
    assert eventual_success(trial) is None
    assert corrections_used(trial) == 0
    validate_history([trial])


@pytest.mark.parametrize(
    "value",
    [
        str(uuid.uuid4()),
        TRIAL_ID.upper(),
        "{" + TRIAL_ID + "}",
        "urn:uuid:" + TRIAL_ID,
        "not-a-uuid",
        "019b22e8-2200-7000-c000-000000000001",
    ],
)
def test_uuid_validation(value: str) -> None:
    with pytest.raises(RecordError, match="UUIDv7"):
        replace(creation(), trial_id=value)


def test_new_uuid7_unique() -> None:
    ids = [new_trial_id() for _ in range(1000)]
    assert len(set(ids)) == len(ids)
    assert all(
        uuid.UUID(value).version == 7
        and str(uuid.UUID(value)) == value
        and uuid.UUID(value).variant == uuid.RFC_4122
        for value in ids
    )


# Independent explicit expectation, not derived from the implementation's table.
EDGES = {
    (AttemptStatus.CREATED, AttemptStatus.AWAITING_RESPONSE),
    (AttemptStatus.CREATED, AttemptStatus.HARNESS_ERROR),
    (AttemptStatus.CREATED, AttemptStatus.INCOMPLETE),
    (AttemptStatus.AWAITING_RESPONSE, AttemptStatus.RESPONSE_RECORDED),
    (AttemptStatus.AWAITING_RESPONSE, AttemptStatus.HARNESS_ERROR),
    (AttemptStatus.AWAITING_RESPONSE, AttemptStatus.INCOMPLETE),
    (AttemptStatus.RESPONSE_RECORDED, AttemptStatus.AWAITING_VERIFICATION),
    (AttemptStatus.RESPONSE_RECORDED, AttemptStatus.FAILED),
    (AttemptStatus.RESPONSE_RECORDED, AttemptStatus.HARNESS_ERROR),
    (AttemptStatus.RESPONSE_RECORDED, AttemptStatus.INCOMPLETE),
    (AttemptStatus.AWAITING_VERIFICATION, AttemptStatus.PASSED),
    (AttemptStatus.AWAITING_VERIFICATION, AttemptStatus.FAILED),
    (AttemptStatus.AWAITING_VERIFICATION, AttemptStatus.HARNESS_ERROR),
    (AttemptStatus.AWAITING_VERIFICATION, AttemptStatus.INCOMPLETE),
}
PATHS = {
    AttemptStatus.CREATED: (AttemptStatus.CREATED,),
    AttemptStatus.AWAITING_RESPONSE: (
        AttemptStatus.CREATED,
        AttemptStatus.AWAITING_RESPONSE,
    ),
    AttemptStatus.RESPONSE_RECORDED: (
        AttemptStatus.CREATED,
        AttemptStatus.AWAITING_RESPONSE,
        AttemptStatus.RESPONSE_RECORDED,
    ),
    AttemptStatus.AWAITING_VERIFICATION: (
        AttemptStatus.CREATED,
        AttemptStatus.AWAITING_RESPONSE,
        AttemptStatus.RESPONSE_RECORDED,
        AttemptStatus.AWAITING_VERIFICATION,
    ),
    AttemptStatus.PASSED: (
        AttemptStatus.CREATED,
        AttemptStatus.AWAITING_RESPONSE,
        AttemptStatus.RESPONSE_RECORDED,
        AttemptStatus.AWAITING_VERIFICATION,
        AttemptStatus.PASSED,
    ),
    AttemptStatus.FAILED: (
        AttemptStatus.CREATED,
        AttemptStatus.AWAITING_RESPONSE,
        AttemptStatus.RESPONSE_RECORDED,
        AttemptStatus.FAILED,
    ),
    AttemptStatus.HARNESS_ERROR: (AttemptStatus.CREATED, AttemptStatus.HARNESS_ERROR),
    AttemptStatus.INCOMPLETE: (AttemptStatus.CREATED, AttemptStatus.INCOMPLETE),
}


def attempt_path(path: tuple[AttemptStatus, ...]) -> Attempt:
    final = path[-1]
    checked = AttemptStatus.AWAITING_VERIFICATION in path
    token = Measurement.unavailable(Unit.TOKENS, "not collected")
    return Attempt(
        index=0,
        status_history=tuple(StatusEvent(status=status, at=AT) for status in path),
        prompt=artifact(ArtifactKind.PROMPT),
        raw_response=(
            artifact(ArtifactKind.RAW_RESPONSE)
            if AttemptStatus.RESPONSE_RECORDED in path
            else None
        ),
        candidate_code=artifact(ArtifactKind.CANDIDATE_CODE) if checked else None,
        verification=(
            verification(
                AcceptanceOutcome.PASS
                if final is AttemptStatus.PASSED
                else AcceptanceOutcome.FAIL
            )
            if checked and final in {AttemptStatus.PASSED, AttemptStatus.FAILED}
            else None
        ),
        failure=REASON,
        tokens=TokenUsage(input=token, output=token, cached=token, reasoning=token),
        cost=reported_cost("1.5"),
        elapsed=Measurement.unavailable(Unit.NANOSECONDS, "not timed"),
        runtime_model=runtime(),
    )


@pytest.mark.parametrize("previous", list(AttemptStatus))
@pytest.mark.parametrize("successor", list(AttemptStatus))
def test_full_transition_matrix(
    previous: AttemptStatus, successor: AttemptStatus
) -> None:
    path = (*PATHS[previous], successor)
    if (previous, successor) in EDGES:
        validate_attempt_transition(previous, successor)
        assert attempt_path(path).status is successor
    else:
        with pytest.raises(TransitionError):
            validate_attempt_transition(previous, successor)
        with pytest.raises(TransitionError):
            attempt_path(path)
    assert (successor in ATTEMPT_TRANSITIONS[previous]) == (
        (previous, successor) in EDGES
    )


def test_transition_table_immutable() -> None:
    with pytest.raises(TypeError):
        cast(dict[AttemptStatus, frozenset[AttemptStatus]], ATTEMPT_TRANSITIONS)[
            AttemptStatus.PASSED
        ] = frozenset({AttemptStatus.CREATED})


def test_pass_first_and_full_roundtrip_history() -> None:
    history = [creation()]
    history.append(started(history[-1]))
    history.append(responded(history[-1]))
    history.append(awaiting(history[-1]))
    history.append(
        record_verification(history[-1], at=EARLIER, verification=verification())
    )
    validate_history(history)
    final = history[-1]
    assert final.status is TrialStatus.PASSED
    assert final.closed_at == EARLIER
    assert derive_outcome(final) is TrialOutcome.PASSED_FIRST_ATTEMPT
    assert first_attempt_success(final) is True
    assert eventual_success(final) is True
    assert corrections_used(final) == 0
    restored = load_trial(dump_trial(final))
    assert restored == final
    assert dump_trial(restored) == dump_trial(final)
    assert restored.record_fingerprint() == final.record_fingerprint()
    assert restored.attempts[0].cost is not None
    assert restored.attempts[0].cost.actual.value is None
    assert restored.attempts[0].cost.actual.reason == "not recorded by caller"


def test_fail_then_pass() -> None:
    trial = failed_trials(1)
    assert first_attempt_success(trial) is False
    assert eventual_success(trial) is None
    assert derive_outcome(trial) is TrialOutcome.IN_PROGRESS
    final = finish(trial, AcceptanceOutcome.PASS)
    assert derive_outcome(final) is TrialOutcome.PASSED_AFTER_CORRECTION
    assert first_attempt_success(final) is False
    assert eventual_success(final) is True
    assert corrections_used(final) == 1
    assert dumps_canonical(final.attempts[0].to_json_obj()) == dumps_canonical(
        trial.attempts[0].to_json_obj()
    )


def test_exhausted_corrections() -> None:
    final = failed_trials(3)
    assert MAX_CORRECTIONS == 2
    assert final.status is TrialStatus.FAILED
    assert corrections_used(final) == 2
    assert derive_outcome(final) is TrialOutcome.FAILED_AFTER_CORRECTIONS
    assert first_attempt_success(final) is False
    assert eventual_success(final) is False
    with pytest.raises(CorrectionLimitError):
        started(final)
    with pytest.raises(TransitionError):
        recover_interrupted(final, at=AT, reason=REASON)
    with pytest.raises(RecordError):
        replace(final, status=TrialStatus.ABORTED, abort_reason=REASON)


def test_correction_requires_feedback() -> None:
    with pytest.raises(TransitionError):
        start_attempt(failed_trials(1), at=AT, prompt=artifact(ArtifactKind.PROMPT))
    with pytest.raises(RecordError):
        replace(started().attempts[0], index=1)
    with pytest.raises(TransitionError):
        start_attempt(
            creation(),
            at=AT,
            prompt=artifact(ArtifactKind.PROMPT),
            correction_feedback=artifact(ArtifactKind.CORRECTION_FEEDBACK),
        )


@pytest.mark.parametrize("outcome", list(AcceptanceOutcome))
def test_no_correction_after_nonfailure_terminal(outcome: AcceptanceOutcome) -> None:
    if outcome is AcceptanceOutcome.FAIL:
        trial = record_harness_error(started(), at=AT, reason=REASON)
    else:
        trial = record_verification(
            awaiting(), at=AT, verification=verification(outcome)
        )
    with pytest.raises(TransitionError):
        started(trial)


def test_not_evaluated_never_means_failure() -> None:
    final = record_verification(
        awaiting(), at=AT, verification=verification(AcceptanceOutcome.NOT_EVALUATED)
    )
    assert final.status is TrialStatus.ABORTED
    assert final.attempts[0].status is AttemptStatus.INCOMPLETE
    assert derive_outcome(final) is TrialOutcome.INCOMPLETE_EVALUATION
    assert first_attempt_success(final) is None
    assert eventual_success(final) is None
    assert final.abort_reason == final.attempts[0].failure


def test_harness_error_new_trial_does_not_consume_allowance() -> None:
    trial = started(failed_trials(1))
    used = corrections_used(trial)
    final = record_harness_error(trial, at=AT, reason=REASON)
    assert final.status is TrialStatus.ABORTED
    assert derive_outcome(final) is TrialOutcome.INFRASTRUCTURE_FAILURE
    assert corrections_used(final) == used
    assert eventual_success(final) is None
    rerun = started(replace(creation(), trial_id=new_trial_id()))
    assert rerun.trial_id != final.trial_id
    assert rerun.attempts[0].index == 0
    assert corrections_used(rerun) == 0
    assert final.attempts[0] == trial.attempts[0]


@pytest.mark.parametrize("attempt_count", [0, 1, 2])
def test_recover_without_active_attempt(attempt_count: int) -> None:
    trial = failed_trials(attempt_count)
    before = dumps_canonical(cast(JSONValue, [a.to_json_obj() for a in trial.attempts]))
    final = recover_interrupted(trial, at=EARLIER, reason=REASON)
    validate_successor(trial, final)
    assert final.status is TrialStatus.ABORTED
    assert final.abort_reason == REASON
    assert (
        dumps_canonical(cast(JSONValue, [a.to_json_obj() for a in final.attempts]))
        == before
    )
    assert derive_outcome(final) is (
        TrialOutcome.INCOMPLETE_EVALUATION
        if attempt_count
        else TrialOutcome.ABORTED_BEFORE_ATTEMPT
    )
    assert first_attempt_success(final) is (False if attempt_count else None)
    assert eventual_success(final) is None


@pytest.mark.parametrize("make_trial", [started, responded, awaiting])
def test_recover_active_and_readonly_inspection(
    make_trial: Callable[[], Trial],
) -> None:
    trial = make_trial()
    before = dump_trial(trial)
    derive_outcome(trial)
    first_attempt_success(trial)
    eventual_success(trial)
    corrections_used(trial)
    trial.record_fingerprint()
    load_trial(dump_trial(trial))
    validate_history([creation(), started()])
    assert dump_trial(trial) == before
    final = recover_interrupted(trial, at=EARLIER, reason=REASON)
    validate_successor(trial, final)
    assert final.attempts[-1].status is AttemptStatus.INCOMPLETE
    assert final.attempts[-1].status_history[:-1] == trial.attempts[-1].status_history
    assert final.abort_reason == REASON
    assert dump_trial(trial) == before


def test_abort_reason_invariants() -> None:
    aborted = recover_interrupted(creation(), at=AT, reason=REASON)
    with pytest.raises(RecordError, match="abort reason"):
        replace(aborted, abort_reason=None)
    with pytest.raises(RecordError, match="abort reason"):
        replace(creation(), abort_reason=REASON)


@pytest.mark.parametrize("harness_error", [False, True])
def test_interruption_directly_from_created(harness_error: bool) -> None:
    initial = replace(
        creation(),
        sequence=1,
        attempts=(
            Attempt(
                index=0,
                status_history=(StatusEvent(status=AttemptStatus.CREATED, at=AT),),
            ),
        ),
    )
    close = record_harness_error if harness_error else recover_interrupted
    final = close(initial, at=EARLIER, reason=REASON)
    validate_successor(initial, final)
    assert final.status is TrialStatus.ABORTED
    assert final.attempts[0].prompt is None
    assert final.attempts[0].failure == REASON
    assert first_attempt_success(final) is None


def test_harness_error_before_correction_keeps_initial_result_unknown() -> None:
    final = record_harness_error(started(), at=AT, reason=REASON)
    assert first_attempt_success(final) is None
    assert eventual_success(final) is None
    assert corrections_used(final) == 0
    assert derive_outcome(final) is TrialOutcome.INFRASTRUCTURE_FAILURE


def test_partial_verification_evidence_becomes_incomplete() -> None:
    partial = replace(
        verification(AcceptanceOutcome.NOT_EVALUATED),
        evidence=artifact(ArtifactKind.TEST_EVIDENCE),
        unavailable_reason=None,
    )
    final = record_verification(awaiting(), at=AT, verification=partial)
    assert final.attempts[0].failure is not None
    assert final.abort_reason == final.attempts[0].failure
    assert derive_outcome(final) is TrialOutcome.INCOMPLETE_EVALUATION
    assert eventual_success(final) is None


def test_invalid_operation_statuses() -> None:
    with pytest.raises(TransitionError):
        record_response(
            creation(), at=AT, raw_response=artifact(ArtifactKind.RAW_RESPONSE)
        )
    with pytest.raises(TransitionError):
        record_candidate(
            started(), at=AT, candidate_code=artifact(ArtifactKind.CANDIDATE_CODE)
        )
    with pytest.raises(TransitionError):
        record_verification(responded(), at=AT, verification=verification())
    with pytest.raises(TransitionError):
        record_no_code(awaiting(), at=AT, reason=REASON)
    with pytest.raises(TransitionError):
        started(started())
    with pytest.raises(TransitionError):
        record_measurements(failed_trials(1), cost=reported_cost("1"))


@pytest.mark.parametrize(
    "field,value",
    [("suite_id", "unrelated"), ("suite_revision", 2), ("scoring_revision", 2)],
)
@pytest.mark.parametrize("outcome", list(AcceptanceOutcome))
def test_verification_suite_mismatch(
    field: str, value: str | int, outcome: AcceptanceOutcome
) -> None:
    result = verification(outcome)
    if field == "suite_id":
        result = replace(result, suite_id=cast(str, value))
    elif field == "suite_revision":
        result = replace(result, suite_revision=cast(int, value))
    else:
        result = replace(result, scoring_revision=cast(int, value))
    with pytest.raises(RecordError, match="does not match"):
        record_verification(awaiting(), at=AT, verification=result)


def test_no_code_failure() -> None:
    trial = responded()
    final = record_no_code(trial, at=AT, reason=REASON)
    assert final.status is TrialStatus.IN_PROGRESS
    assert final.attempts[0].status is AttemptStatus.FAILED
    assert final.attempts[0].candidate_code is None
    assert final.attempts[0].verification is None
    validate_successor(trial, final)
    with pytest.raises(RecordError):
        replace(final.attempts[0], failure=None)
    with pytest.raises(RecordError):
        replace(final.attempts[0], candidate_code=artifact(ArtifactKind.CANDIDATE_CODE))
    assert started(final).attempts[-1].index == 1


@pytest.mark.parametrize("field", ["prompt", "raw_response", "candidate_code"])
def test_required_stage_artifacts(field: str) -> None:
    attempt = awaiting().attempts[0]
    with pytest.raises(RecordError):
        if field == "prompt":
            replace(attempt, prompt=None)
        elif field == "raw_response":
            replace(attempt, raw_response=None)
        else:
            replace(attempt, candidate_code=None)


@pytest.mark.parametrize("field", ["tokens", "cost", "elapsed", "runtime_model"])
def test_terminal_measurements_required(field: str) -> None:
    attempt = failed_trials(1).attempts[0]
    with pytest.raises(RecordError):
        if field == "tokens":
            replace(attempt, tokens=None)
        elif field == "cost":
            replace(attempt, cost=None)
        elif field == "elapsed":
            replace(attempt, elapsed=None)
        else:
            replace(attempt, runtime_model=None)


def test_attempt_consistency_and_kind_checks() -> None:
    attempt = started().attempts[0]
    for kind in (ArtifactKind.RAW_RESPONSE, ArtifactKind.OTHER):
        with pytest.raises(RecordError):
            replace(attempt, prompt=artifact(kind))
    with pytest.raises(RecordError):
        replace(attempt, elapsed=Measurement.unavailable(Unit.TOKENS, "wrong unit"))
    with pytest.raises(RecordError):
        replace(attempt, verification=verification())
    with pytest.raises(TransitionError):
        replace(attempt, status_history=())
    with pytest.raises(TransitionError):
        replace(
            attempt,
            status_history=(
                StatusEvent(status=AttemptStatus.AWAITING_RESPONSE, at=AT),
            ),
        )
    with pytest.raises(RecordError):
        replace(attempt, index=3)
    with pytest.raises(RecordError):
        replace(attempt, index=True)
    passed = finish(creation(), AcceptanceOutcome.PASS).attempts[0]
    with pytest.raises(RecordError):
        replace(passed, verification=verification(AcceptanceOutcome.FAIL))
    with pytest.raises(RecordError):
        replace(passed, verification=None)
    incomplete = recover_interrupted(started(), at=AT, reason=REASON).attempts[0]
    with pytest.raises(RecordError):
        replace(incomplete, failure=None)


def test_atomic_closure_invariants() -> None:
    passed = finish(creation(), AcceptanceOutcome.PASS)
    with pytest.raises(RecordError):
        replace(passed, status=TrialStatus.IN_PROGRESS, closed_at=None)
    with pytest.raises(RecordError):
        replace(passed, closed_at=None)
    with pytest.raises(RecordError):
        replace(failed_trials(1), status=TrialStatus.FAILED, closed_at=AT)
    with pytest.raises(RecordError):
        replace(failed_trials(3), status=TrialStatus.IN_PROGRESS, closed_at=None)
    with pytest.raises(RecordError):
        replace(creation(), closed_at=AT)
    with pytest.raises(RecordError):
        replace(
            started(), status=TrialStatus.ABORTED, closed_at=AT, abort_reason=REASON
        )


def test_nonmonotonic_timestamps_and_invalid_timestamp_inputs() -> None:
    trial = responded()
    assert trial.attempts[0].status_history[-1].at < trial.created_at
    with pytest.raises(RecordError):
        replace(trial, created_at=AT.replace(tzinfo=None))
    with pytest.raises(RecordError):
        StatusEvent(
            status=AttemptStatus.CREATED,
            at=AT.astimezone(timezone(timedelta(hours=1))),
        )


def test_measurements_set_once_null_to_set_and_finish_preserves() -> None:
    trial = started()
    cost = reported_cost("1.50")
    token = Measurement(
        unit=Unit.TOKENS, status=MeasurementStatus.REPORTED, value=10, source="provider"
    )
    usage = TokenUsage(input=token, output=token, cached=token, reasoning=token)
    elapsed = Measurement(
        unit=Unit.NANOSECONDS,
        status=MeasurementStatus.MEASURED,
        value=12,
        source="monotonic clock",
    )
    updated = record_measurements(
        trial, cost=cost, tokens=usage, elapsed=elapsed, runtime_model=runtime()
    )
    validate_successor(trial, updated)
    assert trial.attempts[0].cost is None
    final = record_harness_error(updated, at=AT, reason=REASON)
    assert final.attempts[0].cost is cost
    assert final.attempts[0].tokens is usage
    assert final.attempts[0].elapsed is elapsed
    with pytest.raises(TransitionError):
        record_measurements(updated, cost=reported_cost("2"))
    with pytest.raises(TransitionError):
        record_measurements(updated)


def test_successor_rejects_decimal_representation_edit_despite_equality() -> None:
    trial = record_measurements(started(), cost=reported_cost("1.5"))
    edited = replace(trial.attempts[0], cost=reported_cost("1.50"))
    assert edited == trial.attempts[0]
    assert dumps_canonical(edited.to_json_obj()) != dumps_canonical(
        trial.attempts[0].to_json_obj()
    )
    with pytest.raises(TransitionError, match="set-once"):
        validate_successor(trial, with_last(trial, edited))


def test_successor_rejects_measurement_artifact_edits_and_value_to_null() -> None:
    trial = record_measurements(started(), cost=reported_cost("1.5"))
    for edited in (
        replace(trial.attempts[0], cost=reported_cost("2")),
        replace(trial.attempts[0], cost=None),
        replace(
            trial.attempts[0], prompt=artifact(ArtifactKind.PROMPT, digest="b" * 64)
        ),
    ):
        with pytest.raises(TransitionError):
            validate_successor(trial, with_last(trial, edited))


def test_successor_rejects_event_removal_reordering_and_rewriting() -> None:
    trial = awaiting()
    attempt = trial.attempts[0]
    shortened = replace(
        attempt, status_history=attempt.status_history[:-1], candidate_code=None
    )
    with pytest.raises(TransitionError, match="append-only"):
        validate_successor(trial, with_last(trial, shortened))
    rewritten = replace(
        attempt,
        status_history=(
            replace(attempt.status_history[0], at=EARLIER),
            *attempt.status_history[1:],
        ),
    )
    with pytest.raises(TransitionError, match="append-only"):
        validate_successor(trial, with_last(trial, rewritten))
    with pytest.raises(TransitionError):
        replace(
            attempt,
            status_history=(
                attempt.status_history[0],
                attempt.status_history[2],
                attempt.status_history[1],
                attempt.status_history[3],
            ),
        )
    with pytest.raises(TransitionError):
        replace(
            attempt,
            status_history=(attempt.status_history[0], *attempt.status_history[2:]),
        )


def test_successor_rejects_dropped_reordered_and_edited_previous_attempts() -> None:
    trial = failed_trials(2)
    with pytest.raises(TransitionError):
        validate_successor(
            trial,
            replace(trial, sequence=trial.sequence + 1, attempts=trial.attempts[:1]),
        )
    # Both snapshots are structurally valid, but historical contents are swapped.
    first = replace(
        trial.attempts[0],
        raw_response=artifact(ArtifactKind.RAW_RESPONSE, digest="b" * 64),
    )
    original = replace(trial, attempts=(first, trial.attempts[1]))
    swapped = replace(
        original,
        sequence=original.sequence + 1,
        attempts=(
            replace(first, raw_response=trial.attempts[1].raw_response),
            replace(trial.attempts[1], raw_response=first.raw_response),
        ),
    )
    with pytest.raises(TransitionError):
        validate_successor(original, swapped)
    with pytest.raises(RecordError):
        replace(trial, attempts=tuple(reversed(trial.attempts)))
    appended = started(trial)
    edited = replace(appended, attempts=(first, *appended.attempts[1:]))
    with pytest.raises(TransitionError):
        validate_successor(trial, edited)


@pytest.mark.parametrize("attempt_count", [1, 2])
@pytest.mark.parametrize("abort", [False, True])
def test_terminal_failed_attempt_cannot_gain_failure(
    attempt_count: int, abort: bool
) -> None:
    trial = failed_trials(attempt_count)
    attempt = trial.attempts[-1]
    assert trial.status is TrialStatus.IN_PROGRESS
    assert attempt.status is AttemptStatus.FAILED
    assert attempt.failure is None
    rewritten = with_last(trial, replace(attempt, failure=REASON))
    if abort:
        rewritten = replace(
            rewritten,
            status=TrialStatus.ABORTED,
            closed_at=AT,
            abort_reason=REASON,
        )
    with pytest.raises(TransitionError, match="historical attempt changed"):
        validate_successor(trial, rewritten)

    recovered = recover_interrupted(trial, at=AT, reason=REASON)
    validate_successor(trial, recovered)
    assert recovered.status is TrialStatus.ABORTED
    assert recovered.abort_reason == REASON
    for before, after in zip(trial.attempts, recovered.attempts, strict=True):
        assert dumps_canonical(before.to_json_obj()) == dumps_canonical(
            after.to_json_obj()
        )


def test_successor_rejects_rewrite_of_previous_last_during_append() -> None:
    trial = failed_trials(1)
    successor = started(trial)
    bad = replace(
        successor,
        attempts=(
            replace(trial.attempts[0], cost=reported_cost("2")),
            successor.attempts[1],
        ),
    )
    with pytest.raises(TransitionError):
        validate_successor(trial, bad)


@pytest.mark.parametrize(
    "field",
    ["trial_id", "run_group_id", "benchmark", "model", "environment", "created_at"],
)
def test_successor_identity_metadata_immutable(field: str) -> None:
    trial = started()
    successor = responded(trial)
    if field == "trial_id":
        bad = replace(successor, trial_id=new_trial_id())
    elif field == "run_group_id":
        bad = replace(successor, run_group_id="other")
    elif field == "benchmark":
        bad = replace(successor, benchmark=replace(trial.benchmark, revision=2))
    elif field == "model":
        bad = replace(successor, model=model(parameters={"temperature": 0.5}))
    elif field == "environment":
        bad = replace(successor, environment=environment(tools={"uv": "other"}))
    else:
        bad = replace(successor, created_at=EARLIER)
    with pytest.raises(TransitionError, match="immutable trial field"):
        validate_successor(trial, bad)


@pytest.mark.parametrize("delta", [0, 2, -1])
def test_successor_sequence_errors(delta: int) -> None:
    trial = started()
    with pytest.raises(TransitionError, match="sequence"):
        validate_successor(
            trial, replace(responded(trial), sequence=trial.sequence + delta)
        )


def test_successor_rejects_noop_and_append_without_failure() -> None:
    trial = started()
    with pytest.raises(TransitionError, match="no-op"):
        validate_successor(trial, replace(trial, sequence=trial.sequence + 1))
    # A valid new snapshot may contain a finished first attempt and a correction,
    # but it cannot hide that completion in the same snapshot as the append.
    after_failure = started(finish(creation(), AcceptanceOutcome.FAIL))
    with pytest.raises(TransitionError):
        validate_successor(trial, replace(after_failure, sequence=trial.sequence + 1))


@pytest.mark.parametrize(
    "terminal", [TrialStatus.PASSED, TrialStatus.FAILED, TrialStatus.ABORTED]
)
def test_terminal_trial_has_no_successor(terminal: TrialStatus) -> None:
    if terminal is TrialStatus.PASSED:
        trial = finish(creation(), AcceptanceOutcome.PASS)
    elif terminal is TrialStatus.FAILED:
        trial = failed_trials(3)
    else:
        trial = recover_interrupted(started(), at=AT, reason=REASON)
    with pytest.raises(TransitionError, match="terminal"):
        validate_successor(trial, replace(trial, sequence=trial.sequence + 1))
    with pytest.raises(TransitionError):
        record_response(trial, at=AT, raw_response=artifact(ArtifactKind.RAW_RESPONSE))


def test_no_append_after_terminal_attempt_in_constructor() -> None:
    passed = finish(creation(), AcceptanceOutcome.PASS)
    second = started(failed_trials(1)).attempts[1]
    with pytest.raises(RecordError):
        replace(passed, attempts=(*passed.attempts, second))
    with pytest.raises(RecordError):
        replace(started(), attempts=(replace(second, index=2),))


def test_recursive_immutability_and_caller_mutation() -> None:
    tools = {"uv": "0.13.13"}
    settings: dict[str, object] = {"reasoning": {"levels": ["high"]}}
    trial = replace(
        creation(),
        environment=environment(tools=tools),
        model=model(parameters=settings),
    )
    events = [StatusEvent(status=AttemptStatus.CREATED, at=AT)]
    attempt = Attempt(index=0, status_history=cast(tuple[StatusEvent, ...], events))
    attempts = [attempt]
    trial = replace(trial, sequence=1, attempts=cast(tuple[Attempt, ...], attempts))
    before = dump_trial(trial)
    tools["uv"] = "changed"
    cast(dict[str, object], settings["reasoning"])["levels"] = ["low"]
    events.append(StatusEvent(status=AttemptStatus.AWAITING_RESPONSE, at=AT))
    attempts.clear()
    assert dump_trial(trial) == before
    with pytest.raises(TypeError):
        cast(dict[str, str], trial.environment.tools)["uv"] = "changed"
    with pytest.raises(TypeError):
        cast(dict[str, object], trial.model.parameters)["extra"] = 1
    nested = cast(dict[str, object], trial.model.parameters["reasoning"])
    with pytest.raises(TypeError):
        nested["extra"] = 1
    assert isinstance(nested["levels"], tuple)
    assert isinstance(trial.attempts, tuple)
    assert isinstance(trial.attempts[0].status_history, tuple)
    with pytest.raises(FrozenInstanceError):
        trial.__setattr__("sequence", 999)
    with pytest.raises(FrozenInstanceError):
        trial.attempts[0].status_history[0].__setattr__("at", EARLIER)


@pytest.mark.parametrize(
    "tools",
    [
        {"api_key": "obviously-fake"},
        {"tool": "Bearer intentionally-fake"},
        {"tool": cast(str, 1)},
        {"": "1"},
    ],
)
def test_environment_tools_validation(tools: dict[str, str]) -> None:
    with pytest.raises(RecordError):
        environment(tools=tools)


def test_environment_credential_error_redaction_and_sorted_tools() -> None:
    with pytest.raises(CredentialError) as caught:
        environment(tools={"api_key": "obviously-fake"})
    assert "api_key" not in str(caught.value)
    assert "obviously-fake" not in str(caught.value)
    obj = environment(tools={"z": "2", "a": "1"}).to_json_obj()
    assert list(cast(dict[str, JSONValue], obj["tools"])) == ["a", "z"]


def nested_object(
    obj: dict[str, JSONValue], path: tuple[str | int, ...]
) -> dict[str, JSONValue]:
    current: JSONValue = obj
    for key in path:
        current = (
            cast(list[JSONValue], current)[key]
            if isinstance(key, int)
            else cast(dict[str, JSONValue], current)[key]
        )
    return cast(dict[str, JSONValue], current)


@pytest.mark.parametrize(
    "path",
    [
        (),
        ("benchmark",),
        ("benchmark", "acceptance"),
        ("model",),
        ("model", "runtime_model"),
        ("environment",),
        ("attempts", 0),
        ("attempts", 0, "status_history", 0),
        ("attempts", 0, "prompt"),
        ("attempts", 0, "verification"),
        ("attempts", 0, "cost"),
        ("attempts", 0, "cost", "actual"),
        ("attempts", 0, "tokens"),
        ("attempts", 0, "runtime_model"),
        ("abort_reason",),
        ("attempts", 0, "failure"),
    ],
)
@pytest.mark.parametrize("missing", [False, True])
def test_unknown_missing_nested_fields(
    path: tuple[str | int, ...], missing: bool
) -> None:
    # HARNESS_ERROR after AWAITING_VERIFICATION can retain NOT_EVALUATED evidence.
    final = record_verification(
        awaiting(), at=AT, verification=verification(AcceptanceOutcome.NOT_EVALUATED)
    )
    obj = final.to_json_obj()
    nested = nested_object(obj, path)
    if missing:
        del nested[next(iter(nested))]
    else:
        nested["unexpected"] = 1
    with pytest.raises(RecordError):
        load_trial(dumps_canonical(obj))


@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", 2),
        ("schema_version", True),
        ("schema_version", "1"),
        ("record_type", "benchmark_definition"),
        ("record_type", "unknown"),
    ],
)
def test_unsupported_envelope(field: str, value: JSONValue) -> None:
    obj = creation().to_json_obj()
    obj[field] = value
    with pytest.raises(UnsupportedSchemaError):
        load_trial(dumps_canonical(obj))


def test_nested_model_envelope_fully_validated() -> None:
    obj = creation().to_json_obj()
    nested_object(obj, ("model",))["schema_version"] = 2
    with pytest.raises(UnsupportedSchemaError):
        load_trial(dumps_canonical(obj))


def test_pretty_size_boundary_and_failure_size() -> None:
    base = replace(creation(), environment=replace(environment(), platform="a"))
    overhead = len(dump_trial(base)) - 1
    target = MAX_INPUT_BYTES - overhead
    limit = replace(base, environment=replace(environment(), platform="a" * target))
    data = dump_trial(limit)
    assert len(data) == MAX_INPUT_BYTES
    restored = load_trial(data)
    assert restored == limit
    assert dump_trial(restored) == data
    with pytest.raises(RecordError, match="byte limit"):
        replace(base, environment=replace(environment(), platform="a" * (target + 1)))
    with pytest.raises(RecordError, match="byte limit"):
        record_harness_error(
            started(),
            at=AT,
            reason=Finding(code="large", description="a" * MAX_INPUT_BYTES),
        )


def test_max_parameter_depth_embedded_roundtrip_and_excess_loader_depth() -> None:
    params: object = "leaf"
    for _ in range(MAX_PARAMETER_DEPTH):
        params = {"level": params}
    trial = replace(creation(), model=model(parameters=cast(dict[str, object], params)))
    assert dump_trial(load_trial(dump_trial(trial))) == dump_trial(trial)
    # Raw malformed loader inputs bypass the serializer's own depth guard.
    with pytest.raises(MalformedJSONError, match="nesting"):
        load_trial('{"x":' * 65 + "null" + "}" * 65)
    with pytest.raises(MalformedJSONError):
        load_trial(b"x" * (MAX_INPUT_BYTES + 1))


def test_strict_loader_and_explicit_nulls() -> None:
    obj = creation().to_json_obj()
    assert obj["closed_at"] is None
    assert obj["abort_reason"] is None
    assert started().attempts[0].to_json_obj()["cost"] is None
    with pytest.raises(MalformedJSONError):
        load_trial(b'{"trial_id":"one","trial_id":"two"}')
    with pytest.raises(MalformedJSONError):
        load_trial(b"[]")
    with pytest.raises(MalformedJSONError):
        load_trial(b'{"x": NaN}')
    with pytest.raises(MalformedJSONError):
        load_trial(b"\xff")
    assert load_trial(json.dumps(obj)) == creation()


def test_validate_history_bad_start_gap_and_complete_correction_lifecycle() -> None:
    with pytest.raises(TransitionError):
        validate_history([])
    with pytest.raises(TransitionError):
        validate_history([started()])
    with pytest.raises(TransitionError):
        validate_history([replace(creation(), sequence=1)])
    with pytest.raises(TransitionError):
        validate_history([creation(), responded()])
    history = [creation()]
    for outcome in [AcceptanceOutcome.FAIL, AcceptanceOutcome.PASS]:
        history.append(started(history[-1]))
        history.append(responded(history[-1]))
        history.append(awaiting(history[-1]))
        history.append(
            record_verification(history[-1], at=AT, verification=verification(outcome))
        )
    validate_history(history)
    validate_history([load_trial(dump_trial(t)) for t in history])


def test_nested_record_roundtrips() -> None:
    identity = BenchmarkIdentity.from_definition(definition())
    assert (
        BenchmarkIdentity.from_json_obj(ObjectReader(identity.to_json_obj()))
        == identity
    )
    env = environment(tools={"uv": "0.13.13"})
    assert EnvironmentInfo.from_json_obj(ObjectReader(env.to_json_obj())) == env
    assert dumps_pretty(creation().to_json_obj()) == dump_trial(creation())


@pytest.mark.parametrize(
    "stage", [AttemptStatus.CREATED, AttemptStatus.AWAITING_RESPONSE]
)
@pytest.mark.parametrize("field", ["raw_response", "candidate_code"])
def test_artifact_cannot_precede_stage(stage: AttemptStatus, field: str) -> None:
    attempt = attempt_path(PATHS[stage])
    ref = artifact(
        ArtifactKind.RAW_RESPONSE
        if field == "raw_response"
        else ArtifactKind.CANDIDATE_CODE
    )
    with pytest.raises(RecordError, match="precedes"):
        if field == "raw_response":
            replace(attempt, raw_response=ref)
        else:
            replace(attempt, candidate_code=ref)
    trial = replace(creation(), sequence=1, attempts=(attempt,))
    obj = trial.to_json_obj()
    nested_object(obj, ("attempts", 0))[field] = ref.to_json_obj()
    with pytest.raises(RecordError, match="precedes"):
        load_trial(dumps_pretty(obj))


@pytest.mark.parametrize("harness_error", [False, True])
@pytest.mark.parametrize("after_response", [False, True])
def test_interrupted_artifact_stage_and_partial_evidence(
    harness_error: bool, after_response: bool
) -> None:
    close = record_harness_error if harness_error else recover_interrupted
    partial = replace(REASON, evidence_sha256="b" * 64)
    previous = responded() if after_response else started()
    final = close(previous, at=AT, reason=partial)
    assert load_trial(dump_trial(final)) == final
    assert final.attempts[0].failure == partial
    field = "candidate_code" if after_response else "raw_response"
    kind = ArtifactKind.CANDIDATE_CODE if after_response else ArtifactKind.RAW_RESPONSE
    with pytest.raises(RecordError, match="precedes"):
        if after_response:
            replace(final.attempts[0], candidate_code=artifact(kind))
        else:
            replace(final.attempts[0], raw_response=artifact(kind))
    obj = final.to_json_obj()
    nested_object(obj, ("attempts", 0))[field] = artifact(kind).to_json_obj()
    with pytest.raises(RecordError, match="precedes"):
        load_trial(dumps_pretty(obj))


def test_prepared_prompt_at_created_roundtrips() -> None:
    attempt = Attempt(
        index=0,
        status_history=(StatusEvent(status=AttemptStatus.CREATED, at=AT),),
        prompt=artifact(ArtifactKind.PROMPT),
    )
    trial = replace(creation(), sequence=1, attempts=(attempt,))
    assert load_trial(dump_trial(trial)) == trial
    response = responded()
    with pytest.raises(RecordError, match="precedes"):
        replace(
            response.attempts[0], candidate_code=artifact(ArtifactKind.CANDIDATE_CODE)
        )
