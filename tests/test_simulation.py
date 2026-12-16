"""Deterministic simulation, scripted transport, and M1 integration tests."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from model_benchmarks.adapter import (
    MAX_ANSWER_BYTES,
    AdapterFailure,
    ChargeStatus,
    CostBasis,
    ExchangeFinding,
    FailureCategory,
    Fidelity,
    ModelRequest,
    RequestSendState,
    ResponseClassification,
    TimingSource,
    TransportFailure,
    TransportFailureCategory,
    TransportPhase,
    TransportRequest,
    compare_identity,
)
from model_benchmarks.errors import RecordError, TransitionError
from model_benchmarks.exchange import (
    build_exchange,
    dump_exchange,
    load_exchange,
)
from model_benchmarks.jsonio import sha256_hex
from model_benchmarks.schema import (
    AcceptanceReference,
    ArtifactKind,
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
)
from model_benchmarks.simulation import (
    ExpectedRequest,
    FixedStepWallClock,
    ScriptedOutcome,
    ScriptedTransport,
    ScriptExhaustedError,
    ScriptMismatchError,
    ScriptStep,
    SequentialIds,
    SimulatedAdapter,
    SimulatedOutcome,
    SteppingMonotonicClock,
)
from model_benchmarks.storage import TrialStore
from model_benchmarks.trial import (
    BenchmarkIdentity,
    EnvironmentInfo,
    Trial,
    TrialStatus,
    create_trial,
    record_harness_error,
    record_measurements,
    record_no_code,
    record_response,
    start_attempt,
)

AT = datetime(2026, 12, 15, tzinfo=UTC)
TRIAL_ID = "019b22e8-2200-7000-8000-000000000001"
OTHER_TRIAL_ID = "019b22e8-2200-7000-8000-000000000002"


def unavailable_usage() -> TokenUsage:
    token = Measurement.unavailable(Unit.TOKENS, "not available in test")
    return TokenUsage(input=token, output=token, cached=token, reasoning=token)


def unavailable_cost() -> CostRecord:
    usd = Measurement.unavailable(Unit.USD, "not available in test")
    return CostRecord(actual=usd, estimated=usd)


def benchmark(text: str = "Return a short answer.") -> BenchmarkDefinition:
    return BenchmarkDefinition(
        benchmark_id="b1.simulation",
        revision=1,
        category=BenchmarkCategory.B1,
        title="Simulation",
        assignment_text=text,
        requirements=("Return the answer.",),
        acceptance=AcceptanceReference(
            suite_id="suite",
            suite_revision=1,
            scoring_revision=1,
            hidden_assets_sha256="a" * 64,
        ),
    )


def configuration(adapter: str = "simulated") -> ModelConfiguration:
    return ModelConfiguration(
        provider="simulated",
        adapter=adapter,
        requested_model="model-a",
        parameters={},
        runtime_model=ObservedText(
            status=EvidenceStatus.UNAVAILABLE, reason="not observed"
        ),
    )


def request(adapter: str = "simulated") -> ModelRequest:
    return ModelRequest.from_benchmark(benchmark(), configuration(adapter))


def outcome(**overrides: object) -> SimulatedOutcome:
    values: dict[str, Any] = {
        "classification": ResponseClassification.COMPLETED,
        "answer": "ok",
        "answer_complete": True,
        "reasoning_present": False,
        "reasoning_len": None,
        "finish_reason": "stop",
        "native_finish_reason": "stop",
        "tokens": unavailable_usage(),
        "cost": unavailable_cost(),
        "reported_model": "model-a",
        "simulated_elapsed_ns": 5,
        "response_body": b'{"answer":"ok"}',
    }
    values.update(overrides)
    return SimulatedOutcome(**values)


def make_request(body: bytes = b"payload") -> TransportRequest:
    return TransportRequest(
        method="POST",
        host="example.test",
        port=443,
        path="/v1/test",
        headers=(("Content-Type", "application/json"),),
        body=body,
    )


def test_deterministic_clocks_and_ids() -> None:
    monotonic = SteppingMonotonicClock(start_ns=5, step_ns=3)
    assert [monotonic(), monotonic(), monotonic()] == [5, 8, 11]
    with pytest.raises(RecordError):
        SteppingMonotonicClock(step_ns=0)
    with pytest.raises(RecordError):
        SteppingMonotonicClock(start_ns=True)

    wall = FixedStepWallClock(AT, timedelta(milliseconds=1500))
    assert wall() == AT
    assert wall() == AT + timedelta(milliseconds=1500)
    with pytest.raises(RecordError):
        FixedStepWallClock(datetime(2026, 1, 1), timedelta(seconds=1))
    with pytest.raises(RecordError):
        FixedStepWallClock(AT, timedelta(seconds=-1))

    ids = SequentialIds("sim")
    assert ids() == "sim-000001"
    assert ids() == "sim-000002"
    with pytest.raises(RecordError):
        SequentialIds("bad prefix!")


def test_observed_backward_wall_clocks_preserved() -> None:
    walls = iter((AT, AT - timedelta(days=1)))
    transport = ScriptedTransport(
        [
            ScriptStep(
                expect=ExpectedRequest(
                    method="POST", host="example.test", port=443, path="/v1/test"
                ),
                outcome=ScriptedOutcome(status=200, body=b"ok", total_elapsed_ns=7),
            )
        ],
        wall_clock=lambda: next(walls),
    )
    result = transport.send(make_request(), authorization=None)
    assert result.timing.started_at == AT
    assert result.timing.finished_at == AT - timedelta(days=1)
    assert result.timing.elapsed_ns == 7
    walls = iter((AT, AT - timedelta(days=1)))
    adapter = SimulatedAdapter("simulated", [outcome()], wall_clock=lambda: next(walls))
    adapted = adapter.invoke(request())
    loaded = load_exchange(adapted.exchange_record)
    assert loaded.timing.finished_at == adapted.finished_at == AT - timedelta(days=1)
    assert loaded.timing.started_at == AT
    assert loaded.timing.elapsed_ns == 5


def test_scripted_transport_success_and_safe_log() -> None:
    body = b"payload"
    step = ScriptStep(
        expect=ExpectedRequest(
            method="POST",
            host="example.test",
            port=443,
            path="/v1/test",
            body_sha256=sha256_hex(body),
        ),
        outcome=ScriptedOutcome(
            status=200,
            headers=(("Content-Type", "application/json"),),
            body=b"ok",
            body_complete=True,
            total_elapsed_ns=1_234,
        ),
    )
    transport = ScriptedTransport(
        [step],
        monotonic_clock=SteppingMonotonicClock(0, 10),
        wall_clock=FixedStepWallClock(AT, timedelta(seconds=1)),
    )
    result = transport.send(make_request(body), authorization=None)
    assert result.status == 200
    assert result.body == b"ok"
    assert result.timing.source is TimingSource.SIMULATED
    assert result.timing.elapsed_ns == 1_234
    assert result.send_state is RequestSendState.SENT
    assert transport.remaining == 0
    transport.assert_exhausted()
    log = transport.logs[0]
    assert log.header_names == ("Content-Type",)
    assert log.body_sha256 == sha256_hex(body)
    assert log.authorization_present is False
    assert "payload" not in repr(log)


def test_script_order_mismatch_not_consumed_and_exhaustion() -> None:
    steps = [
        ScriptStep(
            expect=ExpectedRequest(
                method="POST", host="example.test", port=443, path="/a"
            ),
            outcome=ScriptedOutcome(status=200, body=b"a"),
        ),
        ScriptStep(
            expect=ExpectedRequest(
                method="POST", host="example.test", port=443, path="/b"
            ),
            outcome=ScriptedOutcome(status=200, body=b"b"),
        ),
    ]
    transport = ScriptedTransport(steps)
    wrong = TransportRequest(
        method="POST", host="example.test", port=443, path="/secret"
    )
    with pytest.raises(ScriptMismatchError) as caught:
        transport.send(wrong, authorization=None)
    assert str(caught.value) == "request path differs"
    assert "/secret" not in str(caught.value)
    assert transport.remaining == 2

    first = transport.send(
        TransportRequest(method="POST", host="example.test", port=443, path="/a"),
        authorization=None,
    )
    assert first.body == b"a"
    assert transport.remaining == 1

    with pytest.raises(ScriptMismatchError):
        transport.send(
            TransportRequest(method="POST", host="example.test", port=443, path="/a"),
            authorization=None,
        )
    assert transport.remaining == 1

    second = transport.send(
        TransportRequest(method="POST", host="example.test", port=443, path="/b"),
        authorization=None,
    )
    assert second.body == b"b"
    transport.assert_exhausted()
    with pytest.raises(ScriptExhaustedError):
        transport.send(
            TransportRequest(method="POST", host="example.test", port=443, path="/b"),
            authorization=None,
        )


@pytest.mark.parametrize("category", list(TransportFailureCategory))
def test_scripted_transport_failure_categories(
    category: TransportFailureCategory,
) -> None:
    not_sent = ScriptedTransport(
        [
            ScriptStep(
                expect=ExpectedRequest(
                    method="POST", host="example.test", port=443, path="/"
                ),
                outcome=ScriptedOutcome(
                    status=None,
                    body=b"",
                    body_complete=False,
                    received_len=0,
                    failure=TransportFailure(
                        category=category,
                        phase=None,
                        charge_status=ChargeStatus.NOT_SENT,
                    ),
                ),
            )
        ]
    )
    request = TransportRequest(method="POST", host="example.test", port=443, path="/")
    result = not_sent.send(request, authorization=None)
    assert result.failure is not None
    assert result.failure.category is category
    assert result.send_state is RequestSendState.NOT_SENT

    unknown = ScriptedTransport(
        [
            ScriptStep(
                expect=ExpectedRequest(
                    method="POST", host="example.test", port=443, path="/"
                ),
                outcome=ScriptedOutcome(
                    status=None,
                    body=b"",
                    body_complete=False,
                    received_len=0,
                    failure=TransportFailure(
                        category=category,
                        phase=None,
                        charge_status=ChargeStatus.UNKNOWN,
                    ),
                ),
            )
        ]
    )
    result_unknown = unknown.send(request, authorization=None)
    assert result_unknown.send_state is RequestSendState.UNCERTAIN


def test_scripted_timeouts_absent_metadata_and_malformed_bytes() -> None:
    for category in (
        TransportFailureCategory.DEADLINE_EXCEEDED,
        TransportFailureCategory.INACTIVITY_TIMEOUT,
    ):
        transport = ScriptedTransport(
            [
                ScriptStep(
                    expect=ExpectedRequest(
                        method="POST", host="example.test", port=443, path="/"
                    ),
                    outcome=ScriptedOutcome(
                        status=None,
                        body_complete=False,
                        received_len=0,
                        failure=TransportFailure(
                            category=category,
                            charge_status=ChargeStatus.UNKNOWN,
                        ),
                        total_elapsed_ns=600_000_000_000,
                    ),
                )
            ]
        )
        result = transport.send(
            TransportRequest(method="POST", host="example.test", port=443, path="/"),
            authorization=None,
        )
        assert result.timing.elapsed_ns == 600_000_000_000
        assert result.timing.source is TimingSource.SIMULATED

    empty = ScriptedTransport(
        [
            ScriptStep(
                expect=ExpectedRequest(
                    method="POST", host="example.test", port=443, path="/"
                ),
                outcome=ScriptedOutcome(status=200, headers=(), body=b"{}"),
            )
        ]
    )
    result = empty.send(
        TransportRequest(method="POST", host="example.test", port=443, path="/"),
        authorization=None,
    )
    assert result.headers == ()

    malformed = ScriptedTransport(
        [
            ScriptStep(
                expect=ExpectedRequest(
                    method="POST", host="example.test", port=443, path="/"
                ),
                outcome=ScriptedOutcome(
                    status=200, body=b"\xff\xfe\x00", body_complete=True
                ),
            )
        ]
    )
    result = malformed.send(
        TransportRequest(method="POST", host="example.test", port=443, path="/"),
        authorization=None,
    )
    assert result.body == b"\xff\xfe\x00"


def test_simulated_adapter_deterministic_and_timing() -> None:
    req = request()
    first = SimulatedAdapter(
        adapter_id="simulated",
        script=[outcome()],
        monotonic_clock=SteppingMonotonicClock(0, 7),
        wall_clock=FixedStepWallClock(AT, timedelta(seconds=1)),
        id_generator=SequentialIds("sim"),
    )
    second = SimulatedAdapter(
        adapter_id="simulated",
        script=[outcome()],
        monotonic_clock=SteppingMonotonicClock(0, 7),
        wall_clock=FixedStepWallClock(AT, timedelta(seconds=1)),
        id_generator=SequentialIds("sim"),
    )
    left = first.invoke(req)
    right = second.invoke(req)
    assert left.exchange_record == right.exchange_record
    assert left.exchange_sha256 == right.exchange_sha256
    assert left.elapsed.status is MeasurementStatus.UNAVAILABLE
    assert left.elapsed.reason == "simulated run; not a live measurement"
    assert left.timing.source is TimingSource.SIMULATED
    loaded = load_exchange(left.exchange_record)
    assert ExchangeFinding.SIMULATED_TIMING in loaded.findings
    assert loaded.normalized is not None
    assert loaded.normalized.answer == "ok"
    assert loaded.normalized.answer_complete is True
    runtime = left.runtime_model()
    assert runtime.status is EvidenceStatus.UNAVAILABLE
    assert runtime.evidence_sha256 is None
    assert runtime.reason is not None
    assert left.exchange_sha256 in runtime.reason
    first.assert_exhausted()

    different_ids = SimulatedAdapter(
        adapter_id="simulated",
        script=[outcome()],
        monotonic_clock=SteppingMonotonicClock(0, 7),
        wall_clock=FixedStepWallClock(AT, timedelta(seconds=1)),
        id_generator=SequentialIds("other"),
    ).invoke(req)
    assert different_ids.exchange_record != left.exchange_record
    assert different_ids.exchange_sha256 != left.exchange_sha256


def test_simulated_adapter_failure_and_exhaustion() -> None:
    failure = AdapterFailure(
        category=FailureCategory.PROVIDER_UNAVAILABLE,
        http_status=503,
        error_type="upstream_unavailable",
        charge_status=ChargeStatus.UNKNOWN,
    )
    adapter = SimulatedAdapter(
        adapter_id="simulated",
        script=[
            SimulatedOutcome(
                classification=None,
                failure=failure,
                tokens=unavailable_usage(),
                cost=unavailable_cost(),
                response_status=503,
            )
        ],
        id_generator=SequentialIds("sim"),
    )
    result = adapter.invoke(request())
    assert result.response is None
    assert result.failure == failure
    loaded = load_exchange(result.exchange_record)
    assert loaded.failure is not None
    assert loaded.failure.category is FailureCategory.PROVIDER_UNAVAILABLE
    assert loaded.response.fidelity is Fidelity.ABSENT
    assert loaded.normalized is None

    with pytest.raises(ScriptExhaustedError):
        adapter.invoke(request())

    wrong = SimulatedAdapter(
        adapter_id="simulated", script=[outcome()], id_generator=SequentialIds("x")
    )
    with pytest.raises(RecordError):
        wrong.invoke(request("other"))
    assert wrong.remaining == 1


def test_simulated_adapter_oversized_answer_becomes_null_with_finding() -> None:
    adapter = SimulatedAdapter(
        adapter_id="simulated",
        script=[
            outcome(
                classification=ResponseClassification.OUTPUT_LIMITED,
                answer="x" * (MAX_ANSWER_BYTES + 1),
                answer_complete=True,
                response_body=b"partial",
            )
        ],
    )
    result = adapter.invoke(request())
    loaded = load_exchange(result.exchange_record)
    assert loaded.normalized is not None
    assert loaded.normalized.answer is None
    assert loaded.normalized.answer_complete is False
    assert ExchangeFinding.ANSWER_TOO_LARGE in loaded.findings
    assert result.response is not None
    assert result.response.answer is None
    assert result.response.answer_complete is False


class _MarkerAuthorization:
    def __init__(self, marker: str) -> None:
        self._marker = marker
        self.calls = 0

    def __repr__(self) -> str:
        return "_MarkerAuthorization(<redacted>)"

    def authorization_header(self) -> tuple[str, bytes]:
        self.calls += 1
        return ("Authorization", self._marker.encode("ascii"))


def _assert_no_marker(value: object, marker: str) -> None:
    assert marker not in repr(value)
    if isinstance(value, bytes):
        assert marker.encode() not in value


def test_authorization_value_never_logged_or_serialized() -> None:
    marker = "sk-" + "A" * 24
    auth = _MarkerAuthorization(marker)
    request_value = make_request(b"payload")
    transport = ScriptedTransport(
        [
            ScriptStep(
                expect=ExpectedRequest(
                    method="POST",
                    host="example.test",
                    port=443,
                    path="/v1/test",
                    body_sha256=request_value.body_sha256,
                ),
                outcome=ScriptedOutcome(status=200, body=b"ok"),
            )
        ]
    )
    result = transport.send(request_value, authorization=auth)
    assert auth.calls == 0
    _assert_no_marker(transport.logs, marker)
    _assert_no_marker(result, marker)
    assert transport.logs[0].authorization_present is True

    timing = result.timing
    record = build_exchange(
        exchange_id="exchange-1",
        adapter="simulated",
        requested_model="model-a",
        requested_provider="simulated",
        configuration_fingerprint="a" * 64,
        prompt_sha256="b" * 64,
        assignment_fingerprint="c" * 64,
        benchmark_fingerprint="d" * 64,
        request_body=request_value.body,
        request_host=request_value.host,
        request_port=request_value.port,
        request_path=request_value.path,
        request_headers=(("Authorization", None),),
        response_status=200,
        response_fidelity=Fidelity.EXACT,
        response_body=b"ok",
        response_received_len=2,
        normalized=None,
        identity=compare_identity("model-a", None),
        usage=unavailable_usage(),
        cost=unavailable_cost(),
        cost_basis=CostBasis.UNAVAILABLE,
        timing=timing,
        failure=AdapterFailure(
            category=FailureCategory.PROVIDER_ERROR,
            charge_status=ChargeStatus.UNKNOWN,
        ),
        findings=(ExchangeFinding.SIMULATED_TIMING,),
    )
    exchange_bytes = dump_exchange(record)
    _assert_no_marker(exchange_bytes, marker)
    assert b'"name":"Authorization","value":null' in exchange_bytes

    mismatch_transport = ScriptedTransport(
        [
            ScriptStep(
                expect=ExpectedRequest(
                    method="POST",
                    host="example.test",
                    port=443,
                    path="/different",
                ),
                outcome=ScriptedOutcome(status=200),
            )
        ]
    )
    with pytest.raises(ScriptMismatchError) as caught:
        mismatch_transport.send(request_value, authorization=auth)
    _assert_no_marker(caught.value, marker)
    _assert_no_marker(caught.value.__cause__, marker)
    _assert_no_marker(caught.value.__context__, marker)


def _create_trial(
    store: TrialStore,
    trial_id: str,
    definition: BenchmarkDefinition,
    config: ModelConfiguration,
) -> Trial:
    trial = create_trial(
        trial_id=trial_id,
        benchmark=BenchmarkIdentity.from_definition(definition),
        model=config,
        environment=EnvironmentInfo(
            harness_version="0.1",
            python_version="3.14.7",
            platform="test",
            tools={},
        ),
        at=AT,
    )
    store.create_trial(trial)
    return trial


def test_m1_success_path_publishes_before_terminal(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    definition = benchmark("integration prompt")
    config = configuration()
    req = ModelRequest.from_benchmark(definition, config)
    trial = _create_trial(store, TRIAL_ID, definition, config)
    prompt_ref = store.put_artifact(
        TRIAL_ID,
        req.prompt_bytes,
        kind=ArtifactKind.PROMPT,
        media_type="text/plain; charset=utf-8",
    )
    adapter = SimulatedAdapter(
        adapter_id="simulated",
        script=[outcome() for _ in range(3)],
        id_generator=SequentialIds("sim"),
    )
    current = trial
    for index in range(3):
        feedback = None
        if index:
            feedback = store.put_artifact(
                TRIAL_ID,
                f"feedback-{index}".encode(),
                kind=ArtifactKind.CORRECTION_FEEDBACK,
                media_type="text/plain",
            )
        current = start_attempt(
            current,
            at=AT,
            prompt=prompt_ref,
            correction_feedback=feedback,
        )
        store.append_snapshot(current)
        result = adapter.invoke(req)
        exchange_ref = store.put_artifact(
            TRIAL_ID,
            result.exchange_record,
            kind=ArtifactKind.RAW_RESPONSE,
            media_type="application/json",
        )
        assert exchange_ref.sha256 == result.exchange_sha256
        current = record_response(current, at=AT, raw_response=exchange_ref)
        store.append_snapshot(current)
        current = record_measurements(
            current,
            tokens=result.tokens,
            cost=result.cost,
            elapsed=result.elapsed,
            runtime_model=result.runtime_model(),
        )
        store.append_snapshot(current)
        current = record_no_code(
            current,
            at=AT,
            reason=Finding(
                code=f"no_code_{index}",
                description="simulated no-code outcome",
            ),
        )
        store.append_snapshot(current)

    assert current.status is TrialStatus.FAILED
    report = store.verify_trial(TRIAL_ID)
    assert report.ok
    assert not [f for f in report.findings if f.code == "unreferenced"]

    with pytest.raises(TransitionError):
        store.put_artifact(
            TRIAL_ID,
            b"new content after terminal",
            kind=ArtifactKind.OTHER,
            media_type="application/octet-stream",
        )
    reused = store.put_artifact(
        TRIAL_ID,
        result.exchange_record,
        kind=ArtifactKind.RAW_RESPONSE,
        media_type="application/json",
    )
    assert reused.sha256 == result.exchange_sha256
    assert store.read_artifact(TRIAL_ID, reused.sha256) == result.exchange_record


def test_m1_failure_path_publishes_before_abort(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    definition = benchmark("failure prompt")
    config = configuration()
    req = ModelRequest.from_benchmark(definition, config)
    trial = _create_trial(store, OTHER_TRIAL_ID, definition, config)
    prompt_ref = store.put_artifact(
        OTHER_TRIAL_ID,
        req.prompt_bytes,
        kind=ArtifactKind.PROMPT,
        media_type="text/plain; charset=utf-8",
    )
    current = start_attempt(trial, at=AT, prompt=prompt_ref)
    store.append_snapshot(current)

    failure = AdapterFailure(
        category=FailureCategory.PROVIDER_UNAVAILABLE,
        http_status=503,
        charge_status=ChargeStatus.UNKNOWN,
    )
    adapter = SimulatedAdapter(
        adapter_id="simulated",
        script=[
            SimulatedOutcome(
                classification=None,
                failure=failure,
                tokens=unavailable_usage(),
                cost=unavailable_cost(),
                response_status=503,
            )
        ],
        id_generator=SequentialIds("failure"),
    )
    result = adapter.invoke(req)
    exchange_ref = store.put_artifact(
        OTHER_TRIAL_ID,
        result.exchange_record,
        kind=ArtifactKind.OTHER,
        media_type="application/json",
    )
    current = record_harness_error(
        current,
        at=AT,
        reason=Finding(
            code="provider_unavailable",
            description="simulated provider failure",
            evidence_sha256=result.exchange_sha256,
        ),
    )
    store.append_snapshot(current)

    assert current.status is TrialStatus.ABORTED
    report = store.verify_trial(OTHER_TRIAL_ID)
    assert report.ok
    assert not [f for f in report.findings if f.code == "unreferenced"]
    stored = store.read_artifact(
        OTHER_TRIAL_ID, exchange_ref.sha256, expected_size=exchange_ref.size_bytes
    )
    assert stored == result.exchange_record
    assert load_exchange(stored) == load_exchange(result.exchange_record)

    with pytest.raises(TransitionError):
        store.put_artifact(
            OTHER_TRIAL_ID,
            b"new content after abort",
            kind=ArtifactKind.OTHER,
            media_type="application/octet-stream",
        )
    assert (
        store.put_artifact(
            OTHER_TRIAL_ID,
            result.exchange_record,
            kind=ArtifactKind.OTHER,
            media_type="application/json",
        ).sha256
        == result.exchange_sha256
    )


def test_scripted_outcome_headers_are_frozen() -> None:
    headers = [("X-Test", "value")]
    outcome_value = ScriptedOutcome(status=200, headers=headers)
    headers.append(("X-Later", "mutation"))
    assert outcome_value.headers == (("X-Test", "value"),)

    response_headers = [("Content-Type", "application/json")]
    simulated = SimulatedOutcome(
        classification=ResponseClassification.COMPLETED,
        response_headers=response_headers,
    )
    response_headers.append(("X-Later", "mutation"))
    assert simulated.response_headers == (("Content-Type", "application/json"),)


@pytest.mark.parametrize(
    "answer",
    ["Bearer tokens are short-lived", "sk-" + "A" * 24],
)
def test_simulated_adapter_allows_credential_like_answer(answer: str) -> None:
    adapter = SimulatedAdapter(
        adapter_id="simulated",
        script=[outcome(answer=answer, answer_complete=True)],
    )
    result = adapter.invoke(request())
    assert result.response is not None
    assert result.response.answer == answer
    loaded = load_exchange(result.exchange_record)
    assert loaded.normalized is not None
    assert loaded.normalized.answer == answer


@pytest.mark.parametrize(
    "marker", ["sk-" + "Z" * 24, "Bearer SYNTHETICMARKER", "a7f10d35_unique_49bc"]
)
def test_script_fixture_representations_are_redacted(marker: str) -> None:
    scripted = ScriptedOutcome(
        status=200, body=marker.encode(), headers=(("X", marker),)
    )
    simulated = outcome(
        answer=marker, response_body=marker.encode(), response_headers=(("X", marker),)
    )
    step = ScriptStep(
        expect=ExpectedRequest(method="POST", host="example.test", port=443, path="/"),
        outcome=scripted,
    )
    for value in (scripted, simulated, step):
        for text in (repr(value), str(value), format(value), f"{value}"):
            assert marker not in text


def test_script_rejects_inconsistent_timing_and_provenance() -> None:
    for phases in (
        ((TransportPhase.DNS, 2),),
        ((TransportPhase.DNS, 1), (TransportPhase.DNS, 1)),
        ((TransportPhase.CONNECT, 1), (TransportPhase.DNS, 1)),
    ):
        with pytest.raises(RecordError):
            ScriptedOutcome(status=200, total_elapsed_ns=1, phase_offsets_ns=phases)
    with pytest.raises(RecordError):
        ScriptedOutcome(status=200, send_state=RequestSendState.UNCERTAIN)
    for explicit_total, expected_elapsed in ((None, 3), (5, 5)):
        script = ScriptedOutcome(
            status=200,
            total_elapsed_ns=explicit_total,
            phase_offsets_ns=(
                (TransportPhase.CONNECT, 1),
                (TransportPhase.BODY_COMPLETE, 3),
            ),
        )
        transport = ScriptedTransport(
            [
                ScriptStep(
                    expect=ExpectedRequest(
                        method="POST", host="example.test", port=443, path="/v1/test"
                    ),
                    outcome=script,
                )
            ],
            monotonic_clock=SteppingMonotonicClock(0, 100),
        )
        assert (
            transport.send(make_request(), authorization=None).timing.elapsed_ns
            == expected_elapsed
        )
