"""Independent M1 verification; expected behavior is specified before inspection.

Plan: A reject malformed JSON and enforce boundary/canonical round trips;
B preserve exact money, units, UTC, evidence, immutability and independently
hashed identities; C reject credential patterns without exposing values;
D independently derive lifecycle, temporal and append-only invariants;
E confine all synthetic files under tmp_path and refuse links/special objects;
F verify write-once publication, retry identity and failure cleanup;
G check small exact capacity boundaries and accounting;
H verify every evidence type across full history, excluding non-artifact hashes;
I verify read-only inspection, findings, and explicit interruption recovery;
J observe terminal policy without imposing the unapproved refinement;
K compare behavior with documentation and confirm unchanged scope.

Expected outcomes follow approved architecture and ledger clarifications:
two corrections maximum; abort after failure retains first failure with unknown
eventual success; canonical bytes distinguish Decimal representations; file
publication uses create-new link, never overwrite, and inspection never repairs.
Hashes establish structural integrity, not proof of execution.
"""

import errno
import json
import os
import uuid
from collections.abc import MutableMapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from typing import cast

import pytest

from model_benchmarks.errors import (
    ArtifactExistsError,
    CorrectionLimitError,
    CredentialError,
    IntegrityError,
    MalformedJSONError,
    RecordError,
    StorageError,
    TransitionError,
    UnsafePathError,
    UnsupportedSchemaError,
)
from model_benchmarks.jsonio import (
    decode_decimal,
    dumps_canonical,
    encode_decimal,
    encode_timestamp,
    loads_strict,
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
    dump_benchmark,
    dump_model_configuration,
    load_benchmark,
    load_model_configuration,
)
from model_benchmarks.storage import Severity, StorageLimits, TrialStore
from model_benchmarks.trial import (
    Attempt,
    AttemptStatus,
    BenchmarkIdentity,
    EnvironmentInfo,
    Trial,
    TrialOutcome,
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

AT = datetime(2026, 1, 2, tzinfo=UTC)
REASON = Finding(code="stopped", description="Synthetic interruption")


def definition() -> BenchmarkDefinition:
    return BenchmarkDefinition(
        benchmark_id="b1.sample",
        revision=1,
        category=BenchmarkCategory.B1,
        title="Sample",
        assignment_text="Do arithmetic",
        requirements=["Exact"],
        acceptance=AcceptanceReference(
            suite_id="suite",
            suite_revision=1,
            scoring_revision=2,
            hidden_assets_sha256="b" * 64,
        ),
    )


def model() -> ModelConfiguration:
    return ModelConfiguration(
        provider="example",
        adapter="direct",
        requested_model="model",
        parameters={"temperature": 0},
        runtime_model=ObservedText(status=EvidenceStatus.UNAVAILABLE, reason="unknown"),
    )


def initial() -> Trial:
    return create_trial(
        trial_id=new_trial_id(),
        at=AT,
        benchmark=BenchmarkIdentity.from_definition(definition()),
        model=model(),
        environment=EnvironmentInfo(
            harness_version="1", python_version="3.14", platform="test", tools={}
        ),
    )


@pytest.mark.parametrize(
    "data",
    [
        b'{"x":1,"x":2}',
        b'{"x":{"y":1,"y":2}}',
        b'{"x":[{"y":1,"y":2}]}',
        b'{"x":"\xff"}',
        '{"x":"\\ud800"}',
        '{"x":"\ud800"}',
        '{"x":NaN}',
        '{"x":Infinity}',
        '{"x":-Infinity}',
        '{"x":1e400}',
        "[]",
        "null",
        "1",
    ],
)
def test_strict_json_rejects_bad_documents(data: bytes | str) -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict(data)


def test_json_small_boundaries_and_canonical_bytes() -> None:
    # Three containers: outer object, array, nested object.
    assert loads_strict('{"x":[{}]}', max_depth=3) == {"x": [{}]}
    with pytest.raises(MalformedJSONError):
        loads_strict('{"x":[{}]}', max_depth=2)
    assert loads_strict('{"x":999}', max_int_digits=3) == {"x": 999}
    with pytest.raises(MalformedJSONError):
        loads_strict('{"x":1000}', max_int_digits=3)
    expected = b'{"a":"\xc3\xa9","z":[1,true]}'
    assert (
        dumps_canonical({"z": [1, True], "a": "é"}, max_bytes=len(expected)) == expected
    )
    with pytest.raises(RecordError):
        dumps_canonical({"z": [1, True], "a": "é"}, max_bytes=len(expected) - 1)
    assert loads_strict(expected, max_bytes=len(expected)) == {"a": "é", "z": [1, True]}
    with pytest.raises(MalformedJSONError):
        loads_strict(expected, max_bytes=len(expected) - 1)


def test_default_json_depth_and_integer_digit_boundaries() -> None:
    # Outermost object plus 63 arrays makes 64 containers.
    assert loads_strict('{"x":' + "[" * 63 + "0" + "]" * 63 + "}")
    with pytest.raises(MalformedJSONError):
        loads_strict('{"x":' + "[" * 64 + "0" + "]" * 64 + "}")
    assert loads_strict('{"n":' + "9" * 4300 + "}")
    with pytest.raises(MalformedJSONError):
        loads_strict('{"n":' + "9" * 4301 + "}")


def test_all_top_level_records_roundtrip_and_independent_hashes() -> None:
    benchmark = definition()
    config = model()
    trial = initial()
    assert load_benchmark(dump_benchmark(benchmark)) == benchmark
    assert load_model_configuration(dump_model_configuration(config)) == config
    assert load_trial(dump_trial(trial)) == trial
    # Domain-separated wrappers, sorted keys and compact UTF-8 are specified.
    assignment = (
        b'{"content":{"assignment_text":"Do arithmetic","benchmark_id":"b1.sample",'
        b'"category":"b1","requirements":["Exact"],"revision":1,"title":"Sample"},'
        b'"fingerprint_kind":"assignment"}'
    )
    config_bytes = (
        b'{"content":{"adapter":"direct","parameters":{"temperature":0},'
        b'"provider":"example","requested_model":"model"},'
        b'"fingerprint_kind":"model_configuration"}'
    )
    assert benchmark.assignment_fingerprint() == sha256(assignment).hexdigest()
    assert config.configuration_fingerprint() == sha256(config_bytes).hexdigest()
    benchmark_bytes = (
        b'{"content":{"acceptance":{"hidden_assets_sha256":"'
        + b"b" * 64
        + b'","scoring_revision":2,"suite_id":"suite","suite_revision":1},'
        b'"assignment_text":"Do arithmetic","benchmark_id":"b1.sample",'
        b'"category":"b1","requirements":["Exact"],"revision":1,"title":"Sample"},'
        b'"fingerprint_kind":"benchmark"}'
    )
    assert benchmark.benchmark_fingerprint() == sha256(benchmark_bytes).hexdigest()


@pytest.mark.parametrize("bad", ["-1", "-0", "NaN", "sNaN", "Infinity", "1E+999999"])
def test_money_rejects_invalid_or_excessive_decimal(bad: str) -> None:
    with pytest.raises(RecordError):
        encode_decimal(Decimal(bad))


def test_money_precision_and_measurement_zero() -> None:
    assert encode_decimal(Decimal("1.50")) == "1.50"
    assert (
        decode_decimal("0.00000015", "value").as_tuple()
        == Decimal("0.00000015").as_tuple()
    )
    assert encode_decimal(Decimal("9" * 64)) == "9" * 64
    with pytest.raises(RecordError):
        encode_decimal(Decimal("9" * 65))
    with pytest.raises(RecordError):
        decode_decimal("1e-7", "value")
    zero = Measurement(
        unit=Unit.TOKENS, status=MeasurementStatus.MEASURED, value=0, source="test"
    )
    absent = Measurement.unavailable(Unit.TOKENS, "unknown")
    assert zero.value == 0 and absent.value is None
    with pytest.raises(RecordError):
        Measurement(
            unit=Unit.TOKENS,
            status=MeasurementStatus.UNAVAILABLE,
            value=0,
            reason="unknown",
        )


@pytest.mark.parametrize(
    "key",
    [
        "api_key",
        "apiKey",
        "API_KEY",
        "accessToken",
        "client_secret",
        "password",
        "authorization",
        "auth_token",
    ],
)
def test_nested_credential_names_are_rejected_without_value_disclosure(
    key: str,
) -> None:
    secret = "FAKE-sensitive-value-314159"
    with pytest.raises(CredentialError) as exc:
        replace(model(), parameters={"nested": [{key: secret}]})
    assert secret not in str(exc.value)


def test_settings_defensive_copy_and_credential_value() -> None:
    settings = {"nested": [{"max_tokens": 5, "author": "human", "tokenizer": "x"}]}
    config = replace(model(), parameters=settings)
    settings["nested"][0]["max_tokens"] = 7
    assert config.to_json_obj()["parameters"] == {
        "nested": [{"max_tokens": 5, "author": "human", "tokenizer": "x"}]
    }
    with pytest.raises(TypeError):
        cast(MutableMapping[str, object], config.parameters)["nested"] = ()
    secret = "Bearer FAKE-example-314159"
    with pytest.raises(CredentialError) as exc:
        replace(model(), parameters={"nested": [secret]})
    assert secret not in str(exc.value)


def test_timestamp_requires_utc() -> None:
    assert encode_timestamp(AT) == "2026-01-02T00:00:00.000000Z"
    for value in (AT.replace(tzinfo=None), AT.astimezone(timezone(timedelta(hours=1)))):
        with pytest.raises(RecordError):
            encode_timestamp(value)


def test_verification_counts_and_pass_evidence() -> None:
    with pytest.raises(RecordError):
        VerificationResult(
            suite_id="suite",
            suite_revision=1,
            scoring_revision=2,
            total=1,
            passed=1,
            failed=0,
            unexecuted=0,
            outcome=AcceptanceOutcome.PASS,
            unavailable_reason="missing",
        )
    partial = VerificationResult(
        suite_id="suite",
        suite_revision=1,
        scoring_revision=2,
        total=2,
        passed=0,
        failed=0,
        unexecuted=2,
        outcome=AcceptanceOutcome.NOT_EVALUATED,
        unavailable_reason="stopped",
    )
    assert partial.unexecuted == 2


def test_transition_matrix_independent_of_implementation() -> None:
    s = AttemptStatus
    edges = {
        s.CREATED: {s.AWAITING_RESPONSE, s.HARNESS_ERROR, s.INCOMPLETE},
        s.AWAITING_RESPONSE: {s.RESPONSE_RECORDED, s.HARNESS_ERROR, s.INCOMPLETE},
        s.RESPONSE_RECORDED: {
            s.AWAITING_VERIFICATION,
            s.FAILED,
            s.HARNESS_ERROR,
            s.INCOMPLETE,
        },
        s.AWAITING_VERIFICATION: {s.PASSED, s.FAILED, s.HARNESS_ERROR, s.INCOMPLETE},
        s.PASSED: set(),
        s.FAILED: set(),
        s.HARNESS_ERROR: set(),
        s.INCOMPLETE: set(),
    }
    for before in s:
        for after in s:
            if after in edges[before]:
                validate_attempt_transition(before, after)
            else:
                with pytest.raises(TransitionError):
                    validate_attempt_transition(before, after)


def test_recovery_after_failed_attempt_preserves_failure(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    created = initial()
    store.create_trial(created)
    prompt = store.put_artifact(
        created.trial_id, b"prompt", kind=ArtifactKind.PROMPT, media_type="text/plain"
    )
    response = store.put_artifact(
        created.trial_id,
        b"response",
        kind=ArtifactKind.RAW_RESPONSE,
        media_type="text/plain",
    )
    active = start_attempt(created, at=AT, prompt=prompt)
    answered = record_response(active, at=AT - timedelta(days=1), raw_response=response)
    failed = record_no_code(answered, at=AT, reason=REASON)
    for snapshot in (active, answered, failed):
        store.append_snapshot(snapshot)
    saved = dump_trial(failed)
    recovered = store.recover_trial(created.trial_id, at=AT, reason=REASON)
    assert recovered.attempts == failed.attempts
    assert store.load_snapshot(created.trial_id, failed.sequence) == load_trial(saved)
    assert first_attempt_success(recovered) is False
    assert eventual_success(recovered) is None
    assert derive_outcome(recovered) is TrialOutcome.INCOMPLETE_EVALUATION
    assert store.verify_trial(created.trial_id).ok
    with pytest.raises(TransitionError):
        store.recover_trial(created.trial_id, at=AT, reason=REASON)


def test_history_rejects_structurally_valid_rewrites() -> None:
    created = initial()
    with pytest.raises(TransitionError):
        validate_successor(created, replace(created, sequence=1))
    aborted = recover_interrupted(created, at=AT, reason=REASON)
    validate_history((created, aborted))
    assert derive_outcome(aborted) is TrialOutcome.ABORTED_BEFORE_ATTEMPT
    with pytest.raises(TransitionError):
        validate_history((aborted,))
    with pytest.raises(TransitionError):
        validate_successor(aborted, replace(aborted, sequence=2))


def tree_state(root: Path) -> list[tuple[str, int, int, int, bytes | None]]:
    paths = [root, *sorted(root.rglob("*"))]
    return [
        (
            str(p.relative_to(root)),
            p.lstat().st_mode,
            p.lstat().st_ino,
            p.lstat().st_mtime_ns,
            p.read_bytes() if p.is_file() else None,
        )
        for p in paths
    ]


def test_inspection_readonly_on_corrupt_and_orphan_files(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    directory = tmp_path / "trials" / trial.trial_id
    (directory / "artifacts" / ".tmp-orphan").write_bytes(b"incomplete")
    (directory / "snapshots" / "000001.json").write_bytes(b"{")
    before = tree_state(tmp_path)
    report = store.verify_trial(trial.trial_id)
    assert tree_state(tmp_path) == before
    assert any(
        f.code == "orphan_temp" and f.severity is Severity.WARNING
        for f in report.findings
    )
    assert any(
        f.code == "snapshot" and f.severity is Severity.ERROR for f in report.findings
    )
    assert not report.ok


@pytest.mark.parametrize("area", ["trial", "snapshots", "artifacts"])
@pytest.mark.parametrize(
    "filename", ["sk-or-v1-FAKE12345678901234567890", "api_key=FAKE-secret-314159"]
)
def test_inspection_never_discloses_secret_in_unexpected_filenames(
    tmp_path: Path, area: str, filename: str
) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    directory = tmp_path / "trials" / trial.trial_id
    if area != "trial":
        directory = directory / area
    (directory / filename).write_bytes(b"synthetic")
    report = store.verify_trial(trial.trial_id)
    assert not report.ok
    # Invalid names may contain secrets; no diagnostic channel may echo them.
    assert filename not in repr(report)
    assert all(
        filename not in f.path and filename not in f.message for f in report.findings
    )


def test_snapshot_and_artifact_retry_preserve_inode_and_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    def prohibited(*args: object, **kwargs: object) -> None:
        raise AssertionError("rename/replace must not be used")

    monkeypatch.setattr(os, "rename", prohibited)
    monkeypatch.setattr(os, "replace", prohibited)
    trial = initial()
    store = TrialStore(tmp_path)
    store.create_trial(trial)
    ref = store.put_artifact(
        trial.trial_id, b"data", kind=ArtifactKind.PROMPT, media_type="text/plain"
    )
    active = start_attempt(trial, at=AT, prompt=ref)
    store.append_snapshot(active)
    directory = tmp_path / "trials" / trial.trial_id
    artifact = directory / "artifacts" / sha256(b"data").hexdigest()
    snapshot = directory / "snapshots" / "000001.json"
    before = [
        (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns)
        for p in (artifact, snapshot)
    ]
    store.put_artifact(
        trial.trial_id, b"data", kind=ArtifactKind.PROMPT, media_type="text/plain"
    )
    store.append_snapshot(active)
    assert before == [
        (p.read_bytes(), p.stat().st_ino, p.stat().st_mtime_ns)
        for p in (artifact, snapshot)
    ]
    with pytest.raises(ArtifactExistsError):
        store.append_snapshot(
            replace(active, environment=replace(active.environment, platform="changed"))
        )
    assert snapshot.read_bytes() == before[1][0]


def test_small_artifact_count_and_size_limits(tmp_path: Path) -> None:
    store = TrialStore(
        tmp_path, limits=StorageLimits(max_artifact_bytes=4, max_artifacts_per_trial=1)
    )
    trial = initial()
    store.create_trial(trial)
    ref = store.put_artifact(
        trial.trial_id, b"1234", kind=ArtifactKind.OTHER, media_type="text/plain"
    )
    assert (
        store.put_artifact(
            trial.trial_id, b"1234", kind=ArtifactKind.OTHER, media_type="text/plain"
        )
        == ref
    )
    with pytest.raises(StorageError):
        store.put_artifact(
            trial.trial_id, b"12345", kind=ArtifactKind.OTHER, media_type="text/plain"
        )
    with pytest.raises(StorageError):
        store.put_artifact(
            trial.trial_id, b"1", kind=ArtifactKind.OTHER, media_type="text/plain"
        )


def test_symlink_trial_dir_is_refused(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_bytes(b"unchanged")
    before = (
        sentinel.read_bytes(),
        sentinel.stat().st_ino,
        sentinel.stat().st_mtime_ns,
    )
    root = tmp_path / "root"
    root.mkdir()
    (root / "trials").symlink_to(outside, target_is_directory=True)
    with pytest.raises((UnsafePathError, StorageError)):
        TrialStore(root).create_trial(initial())
    assert (
        sentinel.read_bytes(),
        sentinel.stat().st_ino,
        sentinel.stat().st_mtime_ns,
    ) == before


def test_evidence_tampering_append_retry_and_verify(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    prompt = store.put_artifact(
        trial.trial_id, b"prompt", kind=ArtifactKind.PROMPT, media_type="text/plain"
    )
    response = store.put_artifact(
        trial.trial_id,
        b"response",
        kind=ArtifactKind.RAW_RESPONSE,
        media_type="text/plain",
    )
    active = start_attempt(trial, at=AT, prompt=prompt)
    store.append_snapshot(active)
    artifact = tmp_path / "trials" / trial.trial_id / "artifacts" / prompt.sha256
    artifact.write_bytes(b"altered")
    answered = record_response(active, at=AT, raw_response=response)
    with pytest.raises(IntegrityError):
        store.append_snapshot(answered)
    # A retry is a history/byte check, not a new evidence inspection.
    store.append_snapshot(active)
    report = store.verify_trial(trial.trial_id)
    assert any(
        f.code == "artifact" and f.severity is Severity.ERROR for f in report.findings
    )
    assert any(
        f.code == "evidence" and f.severity is Severity.ERROR for f in report.findings
    )


def test_end_to_end_success_and_terminal_retry(tmp_path: Path) -> None:
    trial = initial()
    store = TrialStore(tmp_path)
    store.create_trial(trial)
    prompt = store.put_artifact(
        trial.trial_id, b"prompt", kind=ArtifactKind.PROMPT, media_type="text/plain"
    )
    response = store.put_artifact(
        trial.trial_id,
        b"response",
        kind=ArtifactKind.RAW_RESPONSE,
        media_type="text/plain",
    )
    code = store.put_artifact(
        trial.trial_id,
        b"inert source",
        kind=ArtifactKind.CANDIDATE_CODE,
        media_type="text/plain",
    )
    evidence = store.put_artifact(
        trial.trial_id,
        b"synthetic evidence",
        kind=ArtifactKind.TEST_EVIDENCE,
        media_type="text/plain",
    )
    active = start_attempt(trial, at=AT, prompt=prompt)
    answered = record_response(active, at=AT, raw_response=response)
    ready = record_candidate(answered, at=AT, candidate_code=code)
    result = VerificationResult(
        suite_id="suite",
        suite_revision=1,
        scoring_revision=2,
        total=1,
        passed=1,
        failed=0,
        unexecuted=0,
        outcome=AcceptanceOutcome.PASS,
        evidence=evidence,
    )
    passed = record_verification(ready, at=AT, verification=result)
    for snapshot in (active, answered, ready, passed):
        store.append_snapshot(snapshot)
    assert derive_outcome(passed) is TrialOutcome.PASSED_FIRST_ATTEMPT
    assert first_attempt_success(passed) is True and eventual_success(passed) is True
    assert store.verify_trial(trial.trial_id).ok
    store.append_snapshot(passed)
    assert store.read_artifact(trial.trial_id, prompt.sha256) == b"prompt"
    assert (
        store.put_artifact(
            trial.trial_id, b"prompt", kind=ArtifactKind.PROMPT, media_type="text/plain"
        )
        == prompt
    )
    with pytest.raises(TransitionError):
        store.recover_trial(trial.trial_id, at=AT, reason=REASON)


def pure_attempt(trial: Trial, *, correction: bool = False) -> Trial:
    prompt = make_ref(b"prompt", ArtifactKind.PROMPT)
    feedback = (
        make_ref(b"feedback", ArtifactKind.CORRECTION_FEEDBACK) if correction else None
    )
    return start_attempt(trial, at=AT, prompt=prompt, correction_feedback=feedback)


def pure_answer(trial: Trial) -> Trial:
    return record_response(
        trial, at=AT, raw_response=make_ref(b"response", ArtifactKind.RAW_RESPONSE)
    )


def pure_failed(trial: Trial, *, correction: bool = False) -> Trial:
    return record_no_code(
        pure_answer(pure_attempt(trial, correction=correction)), at=AT, reason=REASON
    )


def pure_ready(trial: Trial, *, correction: bool = False) -> Trial:
    return record_candidate(
        pure_answer(pure_attempt(trial, correction=correction)),
        at=AT,
        candidate_code=make_ref(b"code", ArtifactKind.CANDIDATE_CODE),
    )


def test_corrections_outcomes_and_limit() -> None:
    failed = pure_failed(initial())
    assert first_attempt_success(failed) is False and eventual_success(failed) is None
    with pytest.raises(TransitionError):
        pure_attempt(failed)
    ready = pure_ready(failed, correction=True)
    passed = record_verification(
        ready, at=AT, verification=make_result(AcceptanceOutcome.PASS)
    )
    assert derive_outcome(passed) is TrialOutcome.PASSED_AFTER_CORRECTION
    assert eventual_success(passed) is True and first_attempt_success(passed) is False
    second = pure_failed(failed, correction=True)
    third = pure_failed(second, correction=True)
    assert derive_outcome(third) is TrialOutcome.FAILED_AFTER_CORRECTIONS
    assert eventual_success(third) is False
    with pytest.raises(CorrectionLimitError):
        pure_attempt(third, correction=True)
    with pytest.raises(TransitionError):
        pure_attempt(initial(), correction=True)


def test_interruption_classification_and_suite_mismatch() -> None:
    empty = initial()
    aborted = recover_interrupted(empty, at=AT, reason=REASON)
    assert derive_outcome(aborted) is TrialOutcome.ABORTED_BEFORE_ATTEMPT
    with pytest.raises(RecordError):
        replace(aborted, abort_reason=None)
    failed = pure_failed(empty)
    aborted = recover_interrupted(failed, at=AT, reason=REASON)
    assert aborted.attempts == failed.attempts
    assert derive_outcome(aborted) is TrialOutcome.INCOMPLETE_EVALUATION
    active = pure_attempt(empty)
    interrupted = recover_interrupted(active, at=AT, reason=REASON)
    assert interrupted.attempts[-1].status is AttemptStatus.INCOMPLETE
    assert derive_outcome(interrupted) is TrialOutcome.INCOMPLETE_EVALUATION
    assert eventual_success(interrupted) is None
    error = record_harness_error(active, at=AT, reason=REASON)
    assert derive_outcome(error) is TrialOutcome.INFRASTRUCTURE_FAILURE
    ready = pure_ready(empty)
    result = make_result(AcceptanceOutcome.NOT_EVALUATED)
    unevaluated = record_verification(ready, at=AT, verification=result)
    assert derive_outcome(unevaluated) is TrialOutcome.INCOMPLETE_EVALUATION
    for mismatch in (
        replace(result, suite_id="other"),
        replace(result, suite_revision=2),
        replace(result, scoring_revision=3),
    ):
        with pytest.raises(RecordError):
            record_verification(ready, at=AT, verification=mismatch)


@pytest.mark.parametrize(
    "bad",
    [
        str(uuid.uuid4()),
        "01890f47-1234-7abc-8def-123456789abc".upper(),
        "{01890f47-1234-7abc-8def-123456789abc}",
        "urn:uuid:01890f47-1234-7abc-8def-123456789abc",
        "01890f47-1234-7abc-0def-123456789abc",
    ],
)
def test_invalid_trial_ids_rejected_by_constructor_and_loader(bad: str) -> None:
    trial = initial()
    with pytest.raises(RecordError):
        replace(trial, trial_id=bad)
    obj = trial.to_json_obj()
    obj["trial_id"] = bad
    with pytest.raises(RecordError):
        load_trial(json.dumps(obj))


@pytest.mark.parametrize(
    "field,kind",
    [
        ("raw_response", ArtifactKind.RAW_RESPONSE),
        ("candidate_code", ArtifactKind.CANDIDATE_CODE),
    ],
)
def test_temporal_artifacts_rejected_direct_and_loader(
    field: str, kind: ArtifactKind
) -> None:
    active = pure_attempt(initial())
    artifact = make_ref(b"premature", kind)
    if field == "raw_response":
        with pytest.raises(RecordError):
            replace(active.attempts[0], raw_response=artifact)
    else:
        with pytest.raises(RecordError):
            replace(active.attempts[0], candidate_code=artifact)
    obj = json.loads(dump_trial(active))
    obj["attempts"][0][field] = artifact.to_json_obj()
    with pytest.raises(RecordError):
        load_trial(json.dumps(obj))


def test_partial_response_evidence_is_preserved_and_verified(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    prompt = store.put_artifact(
        trial.trial_id, b"prompt", kind=ArtifactKind.PROMPT, media_type="text/plain"
    )
    partial = store.put_artifact(
        trial.trial_id, b"partial", kind=ArtifactKind.OTHER, media_type="text/plain"
    )
    active = start_attempt(trial, at=AT, prompt=prompt)
    store.append_snapshot(active)
    reason = replace(REASON, evidence_sha256=partial.sha256)
    interrupted = recover_interrupted(active, at=AT, reason=reason)
    assert interrupted.attempts[0].raw_response is None
    assert interrupted.attempts[0].failure == reason
    store.append_snapshot(interrupted)
    assert store.verify_trial(trial.trial_id).ok
    assert load_trial(dump_trial(interrupted)) == interrupted


@pytest.mark.parametrize("correction", [False, True])
def test_feedback_bypass_rejected_direct_and_loader(correction: bool) -> None:
    trial = (
        pure_attempt(pure_failed(initial()), correction=True)
        if correction
        else pure_attempt(initial())
    )
    feedback = (
        None if correction else make_ref(b"feedback", ArtifactKind.CORRECTION_FEEDBACK)
    )
    with pytest.raises(RecordError):
        replace(trial.attempts[-1], correction_feedback=feedback)
    obj = json.loads(dump_trial(trial))
    obj["attempts"][-1]["correction_feedback"] = (
        None if feedback is None else feedback.to_json_obj()
    )
    with pytest.raises(RecordError):
        load_trial(json.dumps(obj))


@pytest.mark.parametrize("field", ["benchmark", "model", "environment", "gap"])
def test_successor_immutable_identity_and_gap(field: str) -> None:
    old = initial()
    new = pure_attempt(old)
    if field == "benchmark":
        new = replace(new, benchmark=replace(new.benchmark, revision=2))
    elif field == "model":
        new = replace(new, model=replace(new.model, parameters={"temperature": 1}))
    elif field == "environment":
        new = replace(new, environment=replace(new.environment, platform="other"))
    else:
        new = replace(new, sequence=new.sequence + 1)
    assert (
        load_trial(dump_trial(new)) == new
    )  # Structurally valid, but not a valid extension.
    with pytest.raises(TransitionError):
        validate_successor(old, new)


def test_successor_rejects_dropped_rewritten_completed_and_reordered() -> None:
    first = pure_failed(initial())
    second = pure_failed(first, correction=True)
    active = pure_attempt(second, correction=True)
    altered = replace(
        active.attempts[0], prompt=make_ref(b"other", ArtifactKind.PROMPT)
    )
    added = replace(
        active.attempts[0], failure=replace(REASON, description="rewritten")
    )
    for attempt in (altered, added):
        new = replace(
            active,
            sequence=active.sequence + 1,
            attempts=(attempt, *active.attempts[1:]),
        )
        with pytest.raises(TransitionError):
            validate_successor(active, new)
    dropped = replace(
        active, sequence=active.sequence + 1, attempts=active.attempts[:-1]
    )
    with pytest.raises(TransitionError):
        validate_successor(active, dropped)
    # Renumbering allows a structurally valid reordered snapshot, not a valid extension.
    swapped = (
        replace(active.attempts[1], index=0, correction_feedback=None),
        replace(
            active.attempts[0],
            index=1,
            correction_feedback=make_ref(b"f", ArtifactKind.CORRECTION_FEEDBACK),
        ),
        active.attempts[2],
    )
    with pytest.raises(TransitionError):
        validate_successor(
            active, replace(active, sequence=active.sequence + 1, attempts=swapped)
        )


def test_completed_verified_failure_cannot_gain_a_finding() -> None:
    failed = record_verification(
        pure_ready(initial()), at=AT, verification=make_result(AcceptanceOutcome.FAIL)
    )
    assert failed.attempts[0].failure is None
    amended = replace(
        failed,
        sequence=failed.sequence + 1,
        attempts=(replace(failed.attempts[0], failure=REASON),),
    )
    assert load_trial(dump_trial(amended)) == amended
    with pytest.raises(TransitionError):
        validate_successor(failed, amended)


@pytest.mark.parametrize("new_amount", ["1.50", "2"])
def test_successor_detects_rewritten_money_representation(new_amount: str) -> None:
    active = pure_attempt(initial())
    unavailable = Measurement.unavailable(Unit.USD, "unknown")
    old_cost = CostRecord(
        actual=Measurement(
            unit=Unit.USD,
            status=MeasurementStatus.REPORTED,
            value=Decimal("1.5"),
            source="source",
        ),
        estimated=unavailable,
    )
    with_cost = record_measurements(active, cost=old_cost)
    new_cost = replace(
        old_cost, actual=replace(old_cost.actual, value=Decimal(new_amount))
    )
    changed = replace(
        with_cost,
        sequence=with_cost.sequence + 1,
        attempts=(replace(with_cost.attempts[0], cost=new_cost),),
    )
    with pytest.raises(TransitionError):
        validate_successor(with_cost, changed)


def test_invalid_roots_are_refused(tmp_path: Path) -> None:
    regular = tmp_path / "file"
    regular.write_bytes(b"x")
    link = tmp_path / "link"
    link.symlink_to(tmp_path, target_is_directory=True)
    for root in (Path("relative"), regular, link):
        with pytest.raises(UnsafePathError):
            TrialStore(root)


@pytest.mark.parametrize(
    "location", ["trial", "snapshots", "artifacts", "snapshot_file", "artifact_file"]
)
def test_symlinks_are_refused_and_sentinel_preserved(
    tmp_path: Path, location: str
) -> None:
    root = tmp_path / "root"
    root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    sentinel = outside / "sentinel"
    sentinel.write_bytes(b"do not touch")
    sentinel_stat = sentinel.stat()
    store = TrialStore(root)
    trial = initial()
    store.create_trial(trial)
    ref = store.put_artifact(
        trial.trial_id, b"prompt", kind=ArtifactKind.PROMPT, media_type="text/plain"
    )
    base = root / "trials" / trial.trial_id
    targets = {
        "trial": base,
        "snapshots": base / "snapshots",
        "artifacts": base / "artifacts",
        "snapshot_file": base / "snapshots" / "000000.json",
        "artifact_file": base / "artifacts" / ref.sha256,
    }
    path = targets[location]
    is_dir = path.is_dir()
    path.rename(tmp_path / "preserved")
    path.symlink_to(outside if is_dir else sentinel, target_is_directory=is_dir)
    with pytest.raises((StorageError, OSError)):
        store.append_snapshot(pure_attempt(trial))
    with pytest.raises((StorageError, OSError)):
        if location in {"artifacts", "artifact_file"}:
            store.read_artifact(trial.trial_id, ref.sha256)
        else:
            store.load_snapshot(trial.trial_id, 0)
    report = store.verify_trial(trial.trial_id)
    assert not report.ok
    assert sentinel.read_bytes() == b"do not touch"
    assert (sentinel.stat().st_ino, sentinel.stat().st_mtime_ns) == (
        sentinel_stat.st_ino,
        sentinel_stat.st_mtime_ns,
    )


def test_managed_opens_are_nofollow_and_directory_relative(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trial = initial()
    store = TrialStore(tmp_path)
    real_open = os.open
    calls: list[tuple[str, int, int | None]] = []

    def observed(
        path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        calls.append((os.fsdecode(path), flags, dir_fd))
        return real_open(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, "open", observed)
    store.create_trial(trial)
    store.put_artifact(
        trial.trial_id, b"artifact", kind=ArtifactKind.OTHER, media_type="text/plain"
    )
    store.load_snapshot(trial.trial_id, 0)
    managed = [
        (name, flags, fd) for name, flags, fd in calls if not os.path.isabs(name)
    ]
    assert managed and any(name == "trials" for name, _, _ in managed)
    assert all(flags & os.O_NOFOLLOW and fd is not None for _, flags, fd in managed)


@pytest.mark.parametrize(
    "where,object_kind",
    [
        ("snapshots", "fifo"),
        ("artifacts", "fifo"),
        ("snapshots", "directory"),
        ("artifacts", "directory"),
    ],
)
def test_special_files_are_refused_without_blocking(
    tmp_path: Path, where: str, object_kind: str
) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    path = (
        tmp_path
        / "trials"
        / trial.trial_id
        / where
        / ("000001.json" if where == "snapshots" else "a" * 64)
    )
    if object_kind == "fifo":
        os.mkfifo(path)
    else:
        path.mkdir()
    report = store.verify_trial(trial.trial_id)
    assert any(
        f.code == "unsafe_object" and f.severity is Severity.ERROR
        for f in report.findings
    )
    with pytest.raises(StorageError):
        store.load_history(trial.trial_id)


@pytest.mark.parametrize("mask", [0o000, 0o077])
def test_owner_only_modes_independent_of_umask(tmp_path: Path, mask: int) -> None:
    trial = initial()
    store = TrialStore(tmp_path)
    old = os.umask(mask)
    try:
        store.create_trial(trial)
        ref = store.put_artifact(
            trial.trial_id, b"blob", kind=ArtifactKind.OTHER, media_type="text/plain"
        )
    finally:
        os.umask(old)
    base = tmp_path / "trials" / trial.trial_id
    for directory in (
        tmp_path / "trials",
        base,
        base / "artifacts",
        base / "snapshots",
    ):
        assert directory.stat().st_mode & 0o777 == 0o700
    for path in (base / "artifacts" / ref.sha256, base / "snapshots" / "000000.json"):
        assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("operation", ["artifact", "snapshot"])
@pytest.mark.parametrize("failure", ["write", "fsync", "link"])
def test_publication_failure_cleans_only_owned_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, failure: str
) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    prompt = store.put_artifact(
        trial.trial_id, b"prompt", kind=ArtifactKind.PROMPT, media_type="text/plain"
    )
    base = tmp_path / "trials" / trial.trial_id
    snapshots = base / "snapshots"
    artifacts = base / "artifacts"
    orphan = artifacts / ".tmp-earlier"
    orphan.write_bytes(b"preserve")
    original = (snapshots / "000000.json").read_bytes()

    def fail(*args: object, **kwargs: object) -> None:
        raise OSError(errno.ENOSPC if failure == "write" else errno.EIO, "injected")

    monkeypatch.setattr(os, failure, fail)
    with pytest.raises((OSError, StorageError)):
        if operation == "artifact":
            store.put_artifact(
                trial.trial_id, b"new", kind=ArtifactKind.OTHER, media_type="text/plain"
            )
        else:
            store.append_snapshot(start_attempt(trial, at=AT, prompt=prompt))
    assert not (artifacts / sha256(b"new").hexdigest()).exists()
    assert not (snapshots / "000001.json").exists()
    assert (snapshots / "000000.json").read_bytes() == original
    assert (artifacts / prompt.sha256).read_bytes() == b"prompt"
    assert orphan.read_bytes() == b"preserve"
    assert sorted(p.name for p in artifacts.glob(".tmp-*")) == [".tmp-earlier"]
    assert list(snapshots.glob(".tmp-*")) == []


def test_duplicate_creation_idempotent_and_conflict(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    path = tmp_path / "trials" / trial.trial_id / "snapshots" / "000000.json"
    before = (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns)
    store.create_trial(trial)
    with pytest.raises(ArtifactExistsError):
        store.create_trial(
            replace(trial, environment=replace(trial.environment, platform="different"))
        )
    assert (path.read_bytes(), path.stat().st_ino, path.stat().st_mtime_ns) == before


def test_snapshot_size_boundary_and_capacity_retries(tmp_path: Path) -> None:
    trial = initial()
    size = len(dump_trial(trial))
    small = tmp_path / "small"
    small.mkdir()
    with pytest.raises(StorageError):
        TrialStore(
            small, limits=StorageLimits(max_snapshot_bytes=size - 1)
        ).create_trial(trial)
    exact = tmp_path / "exact"
    exact.mkdir()
    store = TrialStore(
        exact,
        limits=StorageLimits(
            max_snapshot_bytes=size, max_snapshots_per_trial=1, max_trial_bytes=size
        ),
    )
    store.create_trial(trial)
    store.append_snapshot(trial)
    with pytest.raises(StorageError):
        store.create_trial(
            replace(trial, trial_id=new_trial_id(), run_group_id="larger")
        )
    with pytest.raises(StorageError):
        store.append_snapshot(recover_interrupted(trial, at=AT, reason=REASON))


def test_aggregate_counts_orphans_and_unreferenced_at_exact_capacity(
    tmp_path: Path,
) -> None:
    trial = initial()
    size = len(dump_trial(trial))
    store = TrialStore(
        tmp_path,
        limits=StorageLimits(max_trial_bytes=size + 7, max_artifacts_per_trial=2),
    )
    store.create_trial(trial)
    ref = store.put_artifact(
        trial.trial_id, b"abcd", kind=ArtifactKind.OTHER, media_type="text/plain"
    )
    path = tmp_path / "trials" / trial.trial_id / "artifacts"
    (path / ".tmp-orphan").write_bytes(b"xyz")
    assert store.verify_trial(trial.trial_id).ok
    assert (
        store.put_artifact(
            trial.trial_id, b"abcd", kind=ArtifactKind.OTHER, media_type="text/plain"
        )
        == ref
    )
    store.append_snapshot(trial)
    with pytest.raises(StorageError):
        store.put_artifact(
            trial.trial_id, b"x", kind=ArtifactKind.OTHER, media_type="text/plain"
        )
    (path / ".tmp-orphan").write_bytes(b"xyzz")
    report = store.verify_trial(trial.trial_id)
    assert any(
        f.code == "trial_limit" and f.severity is Severity.ERROR
        for f in report.findings
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_artifact_bytes", True),
        ("max_trial_bytes", -1),
        ("max_snapshot_bytes", 1.0),
        ("max_artifacts_per_trial", 0),
        ("max_snapshots_per_trial", 0),
    ],
)
def test_limits_reject_invalid_inputs(field: str, value: object) -> None:
    with pytest.raises(RecordError):
        StorageLimits(**{field: cast(int, value)})


def test_snapshot_count_limit_independent_of_byte_limits(tmp_path: Path) -> None:
    trial = initial()
    store = TrialStore(tmp_path, limits=StorageLimits(max_snapshots_per_trial=1))
    store.create_trial(trial)
    store.append_snapshot(trial)
    with pytest.raises(StorageError, match="count"):
        store.append_snapshot(recover_interrupted(trial, at=AT, reason=REASON))


def test_oversized_artifact_is_not_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = TrialStore(tmp_path, limits=StorageLimits(max_artifact_bytes=3))
    trial = initial()
    store.create_trial(trial)
    name = sha256(b"abcd").hexdigest()
    target = tmp_path / "trials" / trial.trial_id / "artifacts" / name
    target.write_bytes(b"abcd")
    inode = target.stat().st_ino
    real_read = os.read
    read_inodes: list[int] = []

    def observed(fd: int, count: int) -> bytes:
        read_inodes.append(os.fstat(fd).st_ino)
        return real_read(fd, count)

    monkeypatch.setattr(os, "read", observed)
    report = store.verify_trial(trial.trial_id)
    assert any(
        f.code == "file_limit" and f.severity is Severity.ERROR for f in report.findings
    )
    # Only snapshot reads occur; oversized artifact is rejected by fstat.
    assert inode not in read_inodes


def put(
    store: TrialStore, trial: Trial, data: bytes, kind: ArtifactKind
) -> ArtifactRef:
    return store.put_artifact(trial.trial_id, data, kind=kind, media_type="text/plain")


@pytest.mark.parametrize(
    "category",
    [
        "prompt",
        "raw_response",
        "candidate_code",
        "correction_feedback",
        "verification",
        "blocking",
        "policy",
        "runtime",
        "failure",
        "abort",
    ],
)
def test_each_evidence_category_missing_refused_and_reported(
    tmp_path: Path, category: str
) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    target = put(store, trial, b"unique target", ArtifactKind.OTHER)
    prompt = put(store, trial, b"prompt", ArtifactKind.PROMPT)
    response = put(store, trial, b"response", ArtifactKind.RAW_RESPONSE)
    code = put(store, trial, b"code", ArtifactKind.CANDIDATE_CODE)
    evidence = put(store, trial, b"tests", ArtifactKind.TEST_EVIDENCE)

    def commit(item: Trial) -> Trial:
        store.append_snapshot(item)
        return item

    if category == "abort":
        proposed = recover_interrupted(
            trial, at=AT, reason=replace(REASON, evidence_sha256=target.sha256)
        )
    else:
        proposed = start_attempt(
            trial,
            at=AT,
            prompt=replace(target, kind=ArtifactKind.PROMPT)
            if category == "prompt"
            else prompt,
        )
        if category != "prompt":
            trial = commit(proposed)
            proposed = record_response(
                trial,
                at=AT,
                raw_response=replace(target, kind=ArtifactKind.RAW_RESPONSE)
                if category == "raw_response"
                else response,
            )
            if category not in {"raw_response", "failure"}:
                trial = commit(proposed)
                if category == "correction_feedback":
                    trial = commit(record_no_code(trial, at=AT, reason=REASON))
                    proposed = start_attempt(
                        trial,
                        at=AT,
                        prompt=prompt,
                        correction_feedback=replace(
                            target, kind=ArtifactKind.CORRECTION_FEEDBACK
                        ),
                    )
                else:
                    proposed = record_candidate(
                        trial,
                        at=AT,
                        candidate_code=replace(target, kind=ArtifactKind.CANDIDATE_CODE)
                        if category == "candidate_code"
                        else code,
                    )
                    if category != "candidate_code":
                        trial = commit(proposed)
                        if category == "runtime":
                            observed = ObservedText(
                                status=EvidenceStatus.VERIFIED,
                                value="model",
                                evidence_sha256=target.sha256,
                            )
                            proposed = record_measurements(
                                trial, runtime_model=observed
                            )
                        else:
                            finding = replace(REASON, evidence_sha256=target.sha256)
                            result = replace(
                                make_result(AcceptanceOutcome.FAIL),
                                evidence=replace(
                                    target, kind=ArtifactKind.TEST_EVIDENCE
                                )
                                if category == "verification"
                                else evidence,
                                blocking_defects=(finding,)
                                if category == "blocking"
                                else (),
                                policy_violations=(finding,)
                                if category == "policy"
                                else (),
                            )
                            proposed = record_verification(
                                trial, at=AT, verification=result
                            )
            elif category == "failure":
                trial = commit(proposed)
                proposed = record_no_code(
                    trial, at=AT, reason=replace(REASON, evidence_sha256=target.sha256)
                )
    target_path = tmp_path / "trials" / trial.trial_id / "artifacts" / target.sha256
    target_path.unlink()
    with pytest.raises(IntegrityError):
        store.append_snapshot(proposed)
    snapshot = (
        tmp_path
        / "trials"
        / trial.trial_id
        / "snapshots"
        / f"{proposed.sequence:06}.json"
    )
    snapshot.write_bytes(dump_trial(proposed))
    report = store.verify_trial(trial.trial_id)
    assert any(
        f.code == "evidence" and f.severity is Severity.ERROR for f in report.findings
    )


def test_wrong_ref_size_and_external_fingerprints(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    assert store.verify_trial(
        trial.trial_id
    ).ok  # External benchmark hashes are not artifacts.
    prompt = put(store, trial, b"prompt", ArtifactKind.PROMPT)
    bad = start_attempt(
        trial, at=AT, prompt=replace(prompt, size_bytes=prompt.size_bytes + 1)
    )
    with pytest.raises(IntegrityError):
        store.append_snapshot(bad)
    path = tmp_path / "trials" / trial.trial_id / "snapshots" / "000001.json"
    path.write_bytes(dump_trial(bad))
    assert any(
        f.code == "evidence" for f in store.verify_trial(trial.trial_id).findings
    )


def test_initial_runtime_evidence_bootstrap_is_refused(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    evidence_hash = sha256(b"identity").hexdigest()
    observation = ObservedText(
        status=EvidenceStatus.VERIFIED, value="model", evidence_sha256=evidence_hash
    )
    with pytest.raises(StorageError):
        store.create_trial(
            replace(trial, model=replace(trial.model, runtime_model=observation))
        )


def test_old_attempt_artifact_is_still_checked_after_correction(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    prompt = put(store, trial, b"first prompt", ArtifactKind.PROMPT)
    response = put(store, trial, b"response", ArtifactKind.RAW_RESPONSE)
    feedback = put(store, trial, b"feedback", ArtifactKind.CORRECTION_FEEDBACK)
    second_prompt = put(store, trial, b"second prompt", ArtifactKind.PROMPT)
    active = start_attempt(trial, at=AT, prompt=prompt)
    answered = record_response(active, at=AT, raw_response=response)
    failed = record_no_code(answered, at=AT, reason=REASON)
    correction = start_attempt(
        failed, at=AT, prompt=second_prompt, correction_feedback=feedback
    )
    for snapshot in (active, answered, failed, correction):
        store.append_snapshot(snapshot)
    artifact = tmp_path / "trials" / trial.trial_id / "artifacts" / prompt.sha256
    artifact.write_bytes(b"tampered")
    successor = record_response(correction, at=AT, raw_response=response)
    with pytest.raises(IntegrityError):
        store.append_snapshot(successor)
    assert any(
        f.code == "evidence" for f in store.verify_trial(trial.trial_id).findings
    )


def test_verify_checks_reference_only_in_invalid_older_snapshot(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    prompt = put(store, trial, b"old prompt", ArtifactKind.PROMPT)
    active = start_attempt(trial, at=AT, prompt=prompt)
    store.append_snapshot(active)
    base = tmp_path / "trials" / trial.trial_id
    # Dropping an attempt is invalid history but produces a valid standalone record.
    (base / "snapshots" / "000002.json").write_bytes(
        dump_trial(replace(trial, sequence=2))
    )
    (base / "artifacts" / prompt.sha256).write_bytes(b"changed")
    report = store.verify_trial(trial.trial_id)
    assert any(
        f.code == "history" and f.severity is Severity.ERROR for f in report.findings
    )
    assert any(
        f.code == "evidence" and f.severity is Severity.ERROR for f in report.findings
    )


@pytest.mark.parametrize("active", [False, True])
def test_recovery_preserves_previous_files_and_unknown_success(
    tmp_path: Path, active: bool
) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    if active:
        prompt = put(store, trial, b"prompt", ArtifactKind.PROMPT)
        current = start_attempt(trial, at=AT, prompt=prompt)
        store.append_snapshot(current)
    base = tmp_path / "trials" / trial.trial_id
    before = {
        str(p.relative_to(base)): (
            p.read_bytes(),
            p.stat().st_ino,
            p.stat().st_mtime_ns,
        )
        for p in base.rglob("*")
        if p.is_file()
    }
    recovered = store.recover_trial(trial.trial_id, at=AT, reason=REASON)
    assert eventual_success(recovered) is None
    if active:
        assert recovered.attempts[-1].status is AttemptStatus.INCOMPLETE
        assert derive_outcome(recovered) is TrialOutcome.INCOMPLETE_EVALUATION
    else:
        assert derive_outcome(recovered) is TrialOutcome.ABORTED_BEFORE_ATTEMPT
    after = {
        str(p.relative_to(base)): (
            p.read_bytes(),
            p.stat().st_ino,
            p.stat().st_mtime_ns,
        )
        for p in base.rglob("*")
        if p.is_file()
    }
    for path, state in before.items():
        assert after[path] == state
    assert set(after) - set(before) == {f"snapshots/{recovered.sequence:06}.json"}


@pytest.mark.parametrize("corruption", ["truncated", "missing_artifact"])
def test_recovery_refuses_corruption_and_does_not_modify_tree(
    tmp_path: Path, corruption: str
) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    prompt = put(store, trial, b"prompt", ArtifactKind.PROMPT)
    active = start_attempt(trial, at=AT, prompt=prompt)
    store.append_snapshot(active)
    base = tmp_path / "trials" / trial.trial_id
    if corruption == "truncated":
        (base / "snapshots" / "000001.json").write_bytes(b"{")
    else:
        (base / "artifacts" / prompt.sha256).unlink()
    before = tree_state(tmp_path)
    with pytest.raises(IntegrityError):
        store.recover_trial(trial.trial_id, at=AT, reason=REASON)
    assert tree_state(tmp_path) == before


@pytest.mark.parametrize(
    "case,code",
    [
        ("missing_snapshots", "directory"),
        ("gap", "sequence"),
        ("identity", "snapshot"),
        ("transition", "history"),
        ("empty", "directory"),
        ("active", "in_progress"),
    ],
)
def test_verify_classification_and_readonly_for_each_layout(
    tmp_path: Path, case: str, code: str
) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    base = tmp_path / "trials" / trial.trial_id
    snapshots = base / "snapshots"
    if case == "missing_snapshots":
        snapshots.rename(tmp_path / "preserved_snapshots")
    elif case == "gap":
        (snapshots / "000002.json").write_bytes(dump_trial(replace(trial, sequence=2)))
    elif case == "identity":
        (snapshots / "000000.json").write_bytes(dump_trial(initial()))
    elif case == "transition":
        # Valid standalone record, invalid no-op successor.
        (snapshots / "000001.json").write_bytes(dump_trial(replace(trial, sequence=1)))
    elif case == "empty":
        snapshots.rename(tmp_path / "saved_snapshots")
        (base / "artifacts").rename(tmp_path / "saved_artifacts")
    before = tree_state(tmp_path)
    report = store.verify_trial(trial.trial_id)
    assert tree_state(tmp_path) == before
    expected = Severity.INFO if case == "active" else Severity.ERROR
    assert any(f.code == code and f.severity is expected for f in report.findings)
    assert report.ok is (case == "active")


# Additional expectations: invalid envelopes never load; secret-looking path
# components are not safe diagnostics, regardless of filesystem object type.
@pytest.mark.parametrize(
    "kind", ["orphan_snapshot", "orphan_artifact", "symlink", "directory", "incomplete"]
)
def test_sensitive_unexpected_object_names_are_not_reported(
    tmp_path: Path, kind: str
) -> None:
    trial = initial()
    store = TrialStore(tmp_path)
    store.create_trial(trial)
    base = tmp_path / "trials" / trial.trial_id
    secret = "sk-or-v1-FAKEabcdefghijklmnop123456"
    if kind.startswith("orphan"):
        directory = base / ("snapshots" if kind == "orphan_snapshot" else "artifacts")
        (directory / (".tmp-" + secret)).write_bytes(b"x")
    elif kind == "symlink":
        (base / "artifacts" / secret).symlink_to(tmp_path / "absent")
    elif kind == "directory":
        (base / "snapshots" / secret).mkdir()
    else:
        (base / "snapshots" / "000000.json").unlink()
        (base / secret).write_bytes(b"x")
    report = store.verify_trial(trial.trial_id)
    assert secret not in repr(report)
    assert all(
        secret not in f.path and secret not in f.message for f in report.findings
    )


def test_unexpected_filename_not_echoed_in_operation_exceptions(tmp_path: Path) -> None:
    trial = initial()
    store = TrialStore(tmp_path)
    store.create_trial(trial)
    path = tmp_path / "trials" / trial.trial_id / "artifacts"
    secret = "sk-or-v1-FAKEabcdefghijklmnop123456"
    (path / secret).write_bytes(b"x")
    operations = (
        lambda: store.load_history(trial.trial_id),
        lambda: store.append_snapshot(recover_interrupted(trial, at=AT, reason=REASON)),
        lambda: store.read_artifact(trial.trial_id, "a" * 64),
        lambda: store.recover_trial(trial.trial_id, at=AT, reason=REASON),
    )
    for operation in operations:
        with pytest.raises(StorageError) as exc:
            operation()
        assert secret not in str(exc.value)


@pytest.mark.parametrize("kind", ["benchmark", "model", "trial"])
@pytest.mark.parametrize("mutation", ["unknown", "missing", "type", "version"])
def test_each_loader_rejects_bad_envelope_and_fields(kind: str, mutation: str) -> None:
    if kind == "benchmark":
        obj = definition().to_json_obj()
    elif kind == "model":
        obj = model().to_json_obj()
    else:
        obj = initial().to_json_obj()
    if mutation == "unknown":
        obj["unexpected"] = 1
    elif mutation == "missing":
        del obj["record_type"]
    elif mutation == "type":
        obj["record_type"] = "unsupported"
    else:
        obj["schema_version"] = 99
    load = {
        "benchmark": load_benchmark,
        "model": load_model_configuration,
        "trial": load_trial,
    }[kind]
    expected = (
        UnsupportedSchemaError if mutation in {"type", "version"} else RecordError
    )
    with pytest.raises(expected):
        load(json.dumps(obj))


def test_bool_is_not_an_integer_in_nested_records() -> None:
    obj = definition().to_json_obj()
    obj["revision"] = True
    with pytest.raises(RecordError):
        load_benchmark(json.dumps(obj))
    obj = definition().to_json_obj()
    acceptance = cast(dict[str, object], obj["acceptance"])
    acceptance["suite_revision"] = True
    with pytest.raises(RecordError):
        load_benchmark(json.dumps(obj))


def test_money_units_and_cost_slots() -> None:
    for text in ("-0.00", "1E-999999"):
        with pytest.raises(RecordError):
            encode_decimal(Decimal(text))
    assert encode_decimal(Decimal("1.5")) != encode_decimal(Decimal("1.50"))
    reported = Measurement(
        unit=Unit.USD,
        status=MeasurementStatus.REPORTED,
        value=Decimal("1.50"),
        source="synthetic",
    )
    estimate = Measurement(
        unit=Unit.USD,
        status=MeasurementStatus.ESTIMATED,
        value=Decimal("2"),
        source="synthetic",
    )
    record = CostRecord(actual=reported, estimated=estimate, pricing_reference="table")
    assert record.actual.value == Decimal("1.50") and record.estimated.value == Decimal(
        "2"
    )
    with pytest.raises(RecordError):
        CostRecord(actual=estimate, estimated=estimate, pricing_reference="table")
    with pytest.raises(RecordError):
        TokenUsage(input=reported, output=reported, cached=reported, reasoning=reported)


@pytest.mark.parametrize(
    "digest,size", [("A" * 64, 1), ("abc", 1), ("a" * 64, -1), ("a" * 64, True)]
)
def test_artifact_ref_rejects_invalid_digest_and_size(digest: str, size: int) -> None:
    with pytest.raises(RecordError):
        ArtifactRef(
            sha256=digest,
            size_bytes=size,
            kind=ArtifactKind.OTHER,
            media_type="text/plain",
        )


def make_ref(data: bytes, kind: ArtifactKind) -> ArtifactRef:
    return ArtifactRef(
        sha256=sha256(data).hexdigest(),
        size_bytes=len(data),
        kind=kind,
        media_type="text/plain",
    )


def make_result(outcome: AcceptanceOutcome) -> VerificationResult:
    evidence = make_ref(b"tests", ArtifactKind.TEST_EVIDENCE)
    return VerificationResult(
        suite_id="suite",
        suite_revision=1,
        scoring_revision=2,
        total=2,
        passed=1 if outcome is not AcceptanceOutcome.PASS else 2,
        failed=1 if outcome is AcceptanceOutcome.FAIL else 0,
        unexecuted=1 if outcome is AcceptanceOutcome.NOT_EVALUATED else 0,
        outcome=outcome,
        evidence=evidence,
    )


def test_verification_failure_arithmetic_and_partial_evidence() -> None:
    result = make_result(AcceptanceOutcome.FAIL)
    assert result.failed == 1 and result.passed + result.failed + result.unexecuted == 2
    with pytest.raises(RecordError):
        replace(result, total=3)
    with pytest.raises(RecordError):
        replace(result, passed=2, failed=0)
    partial = make_result(AcceptanceOutcome.NOT_EVALUATED)
    assert partial.evidence is not None and partial.unexecuted == 1
    with pytest.raises(RecordError):
        replace(partial, passed=2, unexecuted=0)


def test_defensive_requirements_and_attempt_collections() -> None:
    reqs = ["original"]
    benchmark = replace(definition(), requirements=reqs)
    reqs.append("mutated")
    assert benchmark.requirements == ("original",)
    with pytest.raises(TypeError):
        cast(MutableMapping[int, str], benchmark.requirements)[0] = "changed"
    attempts: list[Attempt] = []
    trial = replace(initial(), attempts=cast(tuple[Attempt, ...], attempts))
    attempts.append(pure_attempt(initial()).attempts[0])
    assert trial.attempts == ()


@pytest.mark.parametrize("ending", ["passed", "failed", "aborted"])
def test_r2_terminal_latest_controls_artifacts(tmp_path: Path, ending: str) -> None:
    store = TrialStore(tmp_path)
    created = initial()
    store.create_trial(created)
    for data, kind in (
        (b"prompt", ArtifactKind.PROMPT),
        (b"response", ArtifactKind.RAW_RESPONSE),
        (b"feedback", ArtifactKind.CORRECTION_FEEDBACK),
        (b"code", ArtifactKind.CANDIDATE_CODE),
        (b"tests", ArtifactKind.TEST_EVIDENCE),
    ):
        put(store, created, data, kind)
    current = created
    for i in range(3 if ending == "failed" else 1):
        current = pure_attempt(current, correction=i > 0)
        store.append_snapshot(current)
        current = pure_answer(current)
        store.append_snapshot(current)
        if ending == "failed":
            current = record_no_code(current, at=AT, reason=REASON)
            if i == 2:
                break
            store.append_snapshot(current)
        elif ending == "passed":
            current = record_candidate(
                current,
                at=AT,
                candidate_code=make_ref(b"code", ArtifactKind.CANDIDATE_CODE),
            )
            store.append_snapshot(current)
            current = record_verification(
                current, at=AT, verification=make_result(AcceptanceOutcome.PASS)
            )
        else:
            current = recover_interrupted(current, at=AT, reason=REASON)
    # Sequence zero is open; the latest validated snapshot determines policy.
    ref = put(store, created, b"late-open", ArtifactKind.OTHER)
    store.append_snapshot(current)
    assert current.status.value == ending
    before = tree_state(tmp_path)
    with pytest.raises(TransitionError):
        put(store, created, b"new-after-close", ArtifactKind.OTHER)
    assert put(store, created, b"late-open", ArtifactKind.OTHER) == ref
    assert store.read_artifact(created.trial_id, ref.sha256) == b"late-open"
    assert store.verify_trial(created.trial_id).ok
    store.append_snapshot(current)
    store.create_trial(created)
    with pytest.raises(TransitionError):
        store.append_snapshot(replace(current, sequence=current.sequence + 1))
    with pytest.raises(TransitionError):
        store.recover_trial(created.trial_id, at=AT, reason=REASON)
    assert tree_state(tmp_path) == before
    artifact = tmp_path / "trials" / created.trial_id / "artifacts" / ref.sha256
    artifact.write_bytes(b"corrupted")
    damaged = tree_state(tmp_path)
    with pytest.raises(IntegrityError):
        put(store, created, b"late-open", ArtifactKind.OTHER)
    assert tree_state(tmp_path) == damaged


@pytest.mark.parametrize("damage", ["truncated", "gap", "noncanonical", "identity"])
def test_r2_full_history_required_for_new_and_reused_artifact(
    tmp_path: Path, damage: str
) -> None:
    store = TrialStore(tmp_path)
    trial = initial()
    store.create_trial(trial)
    prompt = put(store, trial, b"prompt", ArtifactKind.PROMPT)
    active = start_attempt(trial, at=AT, prompt=prompt)
    store.append_snapshot(active)
    snapshots = tmp_path / "trials" / trial.trial_id / "snapshots"
    latest = snapshots / "000001.json"
    if damage == "truncated":
        latest.write_bytes(b"{")
    elif damage == "gap":
        latest.rename(snapshots / "000002.json")
    elif damage == "noncanonical":
        latest.write_bytes(dump_trial(active) + b" ")
    else:
        latest.write_bytes(dump_trial(replace(active, trial_id=new_trial_id())))
    before = tree_state(tmp_path)
    for data in (b"prompt", b"new"):
        with pytest.raises(IntegrityError):
            put(store, trial, data, ArtifactKind.PROMPT)
        assert tree_state(tmp_path) == before
