"""Common adapter contract tests (M2b-1b)."""

import ast
import hashlib
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest

from model_benchmarks.adapter import (
    AdapterFailure,
    AuthorizationSource,
    ChargeStatus,
    CostBasis,
    ExchangeFinding,
    FailureCategory,
    Fidelity,
    IdentityMatch,
    IdentityObservation,
    ModelRequest,
    NormalizedResponse,
    RequestSendState,
    ResponseClassification,
    TimingSource,
    TransportFailure,
    TransportFailureCategory,
    TransportLimits,
    TransportOutcome,
    TransportPhase,
    TransportRequest,
    TransportTiming,
    compare_identity,
    unverified_runtime_model,
)
from model_benchmarks.errors import CredentialError, RecordError
from model_benchmarks.exchange import (
    AdapterResult,
    NormalizedInput,
    build_exchange,
    dump_exchange,
)
from model_benchmarks.jsonio import ObjectReader, dumps_canonical, sha256_hex
from model_benchmarks.schema import (
    AcceptanceReference,
    BenchmarkCategory,
    BenchmarkDefinition,
    CostRecord,
    EvidenceStatus,
    Measurement,
    MeasurementStatus,
    ModelConfiguration,
    ObservedText,
    TokenUsage,
    Unit,
)

AT = datetime(2026, 12, 15, 12, 0, 0, tzinfo=UTC)


def _assign(obj: object, name: str, value: object) -> None:
    setattr(obj, name, value)


def unavailable_usage() -> TokenUsage:
    token = Measurement.unavailable(Unit.TOKENS, "not available in test")
    return TokenUsage(input=token, output=token, cached=token, reasoning=token)


def reported_usage(value: int = 1) -> TokenUsage:
    token = Measurement(
        unit=Unit.TOKENS,
        status=MeasurementStatus.REPORTED,
        value=value,
        source="test provider",
    )
    return TokenUsage(input=token, output=token, cached=token, reasoning=token)


def unavailable_cost() -> CostRecord:
    usd = Measurement.unavailable(Unit.USD, "not available in test")
    return CostRecord(actual=usd, estimated=usd)


def reported_cost(text: str = "0") -> CostRecord:
    actual = Measurement(
        unit=Unit.USD,
        status=MeasurementStatus.REPORTED,
        value=Decimal(text),
        source="test provider",
    )
    estimated = Measurement.unavailable(Unit.USD, "no frozen pricing")
    return CostRecord(actual=actual, estimated=estimated)


def measured_timing(elapsed_ns: int = 1_000) -> TransportTiming:
    return TransportTiming(
        source=TimingSource.MEASURED,
        started_at=AT,
        finished_at=AT + timedelta(microseconds=1),
        elapsed_ns=elapsed_ns,
    )


def simulated_timing(elapsed_ns: int = 1_000) -> TransportTiming:
    return TransportTiming(
        source=TimingSource.SIMULATED,
        started_at=AT,
        finished_at=AT + timedelta(microseconds=1),
        elapsed_ns=elapsed_ns,
    )


def benchmark(text: str = "Compute the answer.") -> BenchmarkDefinition:
    return BenchmarkDefinition(
        benchmark_id="b1.adapter",
        revision=1,
        category=BenchmarkCategory.B1,
        title="Adapter contract",
        assignment_text=text,
        requirements=("Return the answer.",),
        acceptance=AcceptanceReference(
            suite_id="suite",
            suite_revision=1,
            scoring_revision=1,
            hidden_assets_sha256="a" * 64,
        ),
    )


def configuration(**overrides: object) -> ModelConfiguration:
    values: dict[str, Any] = {
        "provider": "simulated",
        "adapter": "simulated",
        "requested_model": "model-a",
        "parameters": {},
        "runtime_model": ObservedText(
            status=EvidenceStatus.UNAVAILABLE, reason="not observed"
        ),
    }
    values.update(overrides)
    return ModelConfiguration(**values)


def make_exchange(
    *,
    timing: TransportTiming,
    tokens: TokenUsage,
    cost: CostRecord,
    cost_basis: CostBasis,
    response: NormalizedResponse | None = None,
    failure: AdapterFailure | None = None,
) -> bytes:
    normalized = None
    if response is not None:
        normalized = NormalizedInput(
            classification=response.classification,
            answer=response.answer,
            answer_complete=response.answer_complete,
            reasoning_present=response.reasoning_present,
            reasoning_len=response.reasoning_len,
            finish_reason=response.finish_reason,
            native_finish_reason=response.native_finish_reason,
        )
    return dump_exchange(
        build_exchange(
            exchange_id="exchange-1",
            adapter="simulated",
            requested_model="model-a",
            requested_provider="simulated",
            configuration_fingerprint="a" * 64,
            prompt_sha256="b" * 64,
            assignment_fingerprint="c" * 64,
            benchmark_fingerprint="d" * 64,
            request_body=b"{}",
            request_host="simulated.invalid",
            request_port=443,
            request_path="/simulated",
            response_status=200 if failure is None else None,
            response_fidelity=Fidelity.EXACT if failure is None else Fidelity.ABSENT,
            response_body=b"ok" if failure is None else None,
            response_received_len=2 if failure is None else 0,
            normalized=normalized,
            identity=compare_identity("model-a", "model-a"),
            usage=tokens,
            cost=cost,
            cost_basis=cost_basis,
            timing=timing,
            failure=failure,
            findings=(ExchangeFinding.SIMULATED_TIMING,)
            if timing.source is TimingSource.SIMULATED
            else (),
        )
    )


def test_transport_failure_categories_are_failure_categories() -> None:
    for member in TransportFailureCategory:
        assert member.value in {item.value for item in FailureCategory}
        assert FailureCategory(member.value).name == member.name


def test_transport_limits_only_lower_defaults_and_reject_bool() -> None:
    with pytest.raises(RecordError):
        TransportLimits(max_request_bytes=True)
    with pytest.raises(RecordError):
        TransportLimits(max_request_bytes=0)
    with pytest.raises(RecordError):
        TransportLimits(max_request_bytes=2 * 1024 * 1024)
    lowered = TransportLimits(max_request_bytes=128, deadline_target_s=1)
    assert lowered.max_request_bytes == 128
    assert lowered.deadline_target_s == 1


def test_transport_request_validation_and_immutability() -> None:
    headers = [("X-Test", "value")]
    request = TransportRequest(
        method="POST",
        host="example.test",
        port=443,
        path="/v1/resource",
        headers=headers,
        body=b"payload",
    )
    headers.append(("X-Later", "mutation"))
    assert request.headers == (("X-Test", "value"),)
    assert request.body_sha256 == hashlib.sha256(b"payload").hexdigest()

    with pytest.raises(FrozenInstanceError):
        _assign(request, "path", "/other")

    for bad in (True, 0, 65536, -1, 1.5):
        with pytest.raises(RecordError):
            TransportRequest(
                method="POST",
                host="example.test",
                port=cast(int, bad),
                path="/",
            )
    for bad_host in ("Example.com", "https://example.com", "example.com/path", ""):
        with pytest.raises(RecordError):
            TransportRequest(method="POST", host=bad_host, port=443, path="/")
    for bad_path in ("", "relative", "/has space", "/bad\r\nInjected: x"):
        with pytest.raises(RecordError):
            TransportRequest(
                method="POST",
                host="example.test",
                port=443,
                path=bad_path,
            )
    with pytest.raises(RecordError):
        TransportRequest(method="GET", host="example.test", port=443, path="/")
    for header in (
        ("Authorization", "Bearer token"),
        ("cookie", "session=1"),
        ("Proxy-Authorization", "Basic abc"),
        ("X-Test", "sk-" + "A" * 24),
    ):
        with pytest.raises(CredentialError):
            TransportRequest(
                method="POST",
                host="example.test",
                port=443,
                path="/",
                headers=(header,),
            )
    with pytest.raises(RecordError):
        TransportRequest(
            method="POST",
            host="example.test",
            port=443,
            path="/",
            headers=(("X-A", "1"), ("x-a", "2")),
        )
    with pytest.raises(RecordError):
        TransportRequest(
            method="POST",
            host="example.test",
            port=443,
            path="/",
            headers=tuple((f"X-{index}", "v") for index in range(33)),
        )
    with pytest.raises(RecordError):
        TransportRequest(
            method="POST",
            host="example.test",
            port=443,
            path="/",
            body=b"12345",
            limits=TransportLimits(max_request_bytes=4),
        )


def test_transport_outcome_invariants() -> None:
    timing = simulated_timing()
    with pytest.raises(RecordError):
        TransportOutcome(
            status=None,
            headers=(),
            body=b"x",
            body_complete=True,
            received_len=1,
            failure=TransportFailure(
                category=TransportFailureCategory.CONNECT_FAILURE,
                charge_status=ChargeStatus.NOT_SENT,
            ),
            timing=timing,
            send_state=RequestSendState.NOT_SENT,
        )
    with pytest.raises(RecordError):
        TransportOutcome(
            status=200,
            headers=(),
            body=b"x",
            body_complete=False,
            received_len=1,
            failure=None,
            timing=timing,
            send_state=RequestSendState.SENT,
        )
    with pytest.raises(RecordError):
        TransportOutcome(
            status=200,
            headers=(),
            body=b"x",
            body_complete=True,
            received_len=2,
            failure=None,
            timing=timing,
            send_state=RequestSendState.SENT,
        )
    with pytest.raises(RecordError):
        TransportOutcome(
            status=200,
            headers=(),
            body=b"",
            body_complete=True,
            received_len=0,
            failure=TransportFailure(
                category=TransportFailureCategory.CONNECT_FAILURE,
                charge_status=ChargeStatus.NOT_SENT,
            ),
            timing=timing,
            send_state=RequestSendState.SENT,
        )
    outcome = TransportOutcome(
        status=200,
        headers=(("X-Test", "v"),),
        body=b"abc",
        body_complete=False,
        received_len=10,
        failure=TransportFailure(
            category=TransportFailureCategory.INCOMPLETE_BODY,
            charge_status=ChargeStatus.UNKNOWN,
        ),
        timing=timing,
        send_state=RequestSendState.SENT,
    )
    assert outcome.body == b"abc"


def test_model_request_exact_utf8_and_fingerprints() -> None:
    text = "Compute π ≈ 3.14 and 東京\n"
    definition = benchmark(text)
    config = configuration()
    request = ModelRequest.from_benchmark(definition, config)
    expected = text.encode("utf-8")
    assert request.prompt_bytes == expected
    assert request.prompt_sha256 == hashlib.sha256(expected).hexdigest()
    assert request.assignment_fingerprint == definition.assignment_fingerprint()
    assert request.benchmark_fingerprint == definition.benchmark_fingerprint()
    assert request.configuration_fingerprint == config.configuration_fingerprint()


def test_model_request_rejects_inconsistent_fields() -> None:
    definition = benchmark("hello")
    config = configuration()
    good = ModelRequest.from_benchmark(definition, config)
    with pytest.raises(RecordError):
        ModelRequest(
            assignment_text="hello",
            prompt_bytes=b"different",
            prompt_sha256=good.prompt_sha256,
            assignment_fingerprint=good.assignment_fingerprint,
            benchmark_fingerprint=good.benchmark_fingerprint,
            configuration=config,
            configuration_fingerprint=good.configuration_fingerprint,
        )
    with pytest.raises(RecordError):
        ModelRequest(
            assignment_text="hello",
            prompt_bytes=b"hello",
            prompt_sha256="0" * 64,
            assignment_fingerprint=good.assignment_fingerprint,
            benchmark_fingerprint=good.benchmark_fingerprint,
            configuration=config,
            configuration_fingerprint=good.configuration_fingerprint,
        )
    with pytest.raises(RecordError):
        ModelRequest(
            assignment_text="hello",
            prompt_bytes=b"hello",
            prompt_sha256=good.prompt_sha256,
            assignment_fingerprint="not-a-fingerprint",
            benchmark_fingerprint=good.benchmark_fingerprint,
            configuration=config,
            configuration_fingerprint=good.configuration_fingerprint,
        )
    with pytest.raises(RecordError):
        ModelRequest(
            assignment_text="hello",
            prompt_bytes=b"hello",
            prompt_sha256=good.prompt_sha256,
            assignment_fingerprint=good.assignment_fingerprint,
            benchmark_fingerprint=good.benchmark_fingerprint,
            configuration=config,
            configuration_fingerprint="0" * 64,
        )
    verified = configuration(
        runtime_model=ObservedText(
            status=EvidenceStatus.VERIFIED,
            value="model-a",
            evidence_sha256="a" * 64,
        )
    )
    with pytest.raises(RecordError):
        ModelRequest.from_benchmark(definition, verified)
    with pytest.raises(RecordError):
        ModelRequest(
            assignment_text="",
            prompt_bytes=b"",
            prompt_sha256=sha256_hex(b""),
            assignment_fingerprint=good.assignment_fingerprint,
            benchmark_fingerprint=good.benchmark_fingerprint,
            configuration=config,
            configuration_fingerprint=good.configuration_fingerprint,
        )


def test_identity_comparison_and_invariants() -> None:
    exact = compare_identity("model-a", "model-a")
    assert exact.match is IdentityMatch.EXACT
    assert exact.comparability_unresolved is False

    alias = compare_identity(
        "model-a",
        "model-a-2026",
        aliases={"model-a": frozenset({"model-a-2026"})},
    )
    assert alias.match is IdentityMatch.RECOGNIZED_ALIAS

    mismatch = compare_identity("model-a", "other-model")
    assert mismatch.match is IdentityMatch.MISMATCH
    assert mismatch.comparability_unresolved is True

    unavailable = compare_identity("model-a", None)
    assert unavailable.match is IdentityMatch.UNAVAILABLE
    assert unavailable.comparability_unresolved is True

    with pytest.raises(RecordError):
        IdentityObservation(
            requested_model="model-a",
            reported_model="model-a",
            reported_provider=None,
            generation_id=None,
            match=IdentityMatch.UNAVAILABLE,
            comparability_unresolved=False,
        )
    with pytest.raises(RecordError):
        IdentityObservation(
            requested_model="model-a",
            reported_model="other",
            reported_provider=None,
            generation_id=None,
            match=IdentityMatch.EXACT,
            comparability_unresolved=False,
        )
    with pytest.raises(RecordError):
        IdentityObservation(
            requested_model="model-a",
            reported_model="other",
            reported_provider=None,
            generation_id=None,
            match=IdentityMatch.MISMATCH,
            comparability_unresolved=False,
        )
    with pytest.raises(RecordError):
        compare_identity("model-a", "model-a", generation_id="bad id!")
    with pytest.raises(RecordError):
        compare_identity("model-a", "x" * 257)
    with pytest.raises(CredentialError):
        compare_identity("model-a", "sk-" + "A" * 24)


def test_unverified_runtime_model_never_verified() -> None:
    plain = unverified_runtime_model(None)
    assert plain.status is EvidenceStatus.UNAVAILABLE
    assert plain.value is None
    assert plain.evidence_sha256 is None
    assert plain.reason is not None
    assert "not independently verified" in plain.reason

    digest = "ab" * 32
    linked = unverified_runtime_model(digest)
    assert linked.status is EvidenceStatus.UNAVAILABLE
    assert linked.evidence_sha256 is None
    assert linked.reason is not None and digest in linked.reason
    with pytest.raises(RecordError):
        unverified_runtime_model("not-a-hash")


def test_adapter_result_measured_and_simulated() -> None:
    tokens = reported_usage()
    cost = unavailable_cost()
    response = NormalizedResponse(
        classification=ResponseClassification.COMPLETED,
        answer="ok",
        answer_complete=True,
        reasoning_present=False,
        reasoning_len=None,
        finish_reason="stop",
        native_finish_reason="stop",
    )
    timing = measured_timing(1_000)
    record = make_exchange(
        timing=timing,
        tokens=tokens,
        cost=cost,
        cost_basis=CostBasis.UNAVAILABLE,
        response=response,
    )
    result = AdapterResult(
        response=response,
        failure=None,
        identity=compare_identity("model-a", "model-a"),
        tokens=tokens,
        cost=cost,
        elapsed=Measurement(
            unit=Unit.NANOSECONDS,
            status=MeasurementStatus.MEASURED,
            value=1_000,
            source="monotonic",
        ),
        timing=timing,
        started_at=timing.started_at,
        finished_at=timing.finished_at,
        exchange_record=record,
        exchange_sha256=sha256_hex(record),
    )
    assert result.runtime_model().status is EvidenceStatus.UNAVAILABLE
    assert result.runtime_model().evidence_sha256 is None

    with pytest.raises(RecordError):
        AdapterResult(
            response=response,
            failure=None,
            identity=compare_identity("model-a", "model-a"),
            tokens=tokens,
            cost=cost,
            elapsed=Measurement(
                unit=Unit.NANOSECONDS,
                status=MeasurementStatus.MEASURED,
                value=999,
                source="monotonic",
            ),
            timing=timing,
            started_at=timing.started_at,
            finished_at=timing.finished_at,
            exchange_record=record,
            exchange_sha256=sha256_hex(record),
        )
    with pytest.raises(RecordError):
        AdapterResult(
            response=response,
            failure=None,
            identity=compare_identity("model-a", "model-a"),
            tokens=tokens,
            cost=cost,
            elapsed=Measurement.unavailable(Unit.NANOSECONDS, "simulated"),
            timing=timing,
            started_at=timing.started_at,
            finished_at=timing.finished_at,
            exchange_record=record,
            exchange_sha256=sha256_hex(record),
        )

    sim_timing = simulated_timing(1_000)
    sim_record = make_exchange(
        timing=sim_timing,
        tokens=tokens,
        cost=cost,
        cost_basis=CostBasis.UNAVAILABLE,
        response=response,
    )
    sim = AdapterResult(
        response=response,
        failure=None,
        identity=compare_identity("model-a", "model-a"),
        tokens=tokens,
        cost=cost,
        elapsed=Measurement.unavailable(
            Unit.NANOSECONDS, "simulated run; not a live measurement"
        ),
        timing=sim_timing,
        started_at=sim_timing.started_at,
        finished_at=sim_timing.finished_at,
        exchange_record=sim_record,
        exchange_sha256=sha256_hex(sim_record),
    )
    assert sim.elapsed.status is MeasurementStatus.UNAVAILABLE
    with pytest.raises(RecordError):
        AdapterResult(
            response=response,
            failure=None,
            identity=compare_identity("model-a", "model-a"),
            tokens=tokens,
            cost=cost,
            elapsed=Measurement(
                unit=Unit.NANOSECONDS,
                status=MeasurementStatus.MEASURED,
                value=1_000,
                source="monotonic",
            ),
            timing=sim_timing,
            started_at=sim_timing.started_at,
            finished_at=sim_timing.finished_at,
            exchange_record=sim_record,
            exchange_sha256=sha256_hex(sim_record),
        )


def test_adapter_result_rejects_mismatched_embedded_accounting() -> None:
    tokens = reported_usage()
    cost = unavailable_cost()
    response = NormalizedResponse(
        classification=ResponseClassification.COMPLETED,
        answer="ok",
        answer_complete=True,
        reasoning_present=False,
        reasoning_len=None,
        finish_reason="stop",
        native_finish_reason="stop",
    )
    timing = measured_timing(1_000)
    record = make_exchange(
        timing=timing,
        tokens=tokens,
        cost=cost,
        cost_basis=CostBasis.UNAVAILABLE,
        response=response,
    )
    with pytest.raises(RecordError):
        AdapterResult(
            response=response,
            failure=None,
            identity=compare_identity("model-a", "model-a"),
            tokens=reported_usage(2),
            cost=cost,
            elapsed=Measurement(
                unit=Unit.NANOSECONDS,
                status=MeasurementStatus.MEASURED,
                value=1_000,
                source="monotonic",
            ),
            timing=timing,
            started_at=timing.started_at,
            finished_at=timing.finished_at,
            exchange_record=record,
            exchange_sha256=sha256_hex(record),
        )


def test_transport_timing_phases_are_frozen() -> None:
    phases = [(TransportPhase.DNS, 1)]
    timing = TransportTiming(
        source=TimingSource.SIMULATED,
        started_at=AT,
        finished_at=AT,
        elapsed_ns=1,
        phases=phases,
    )
    phases.append((TransportPhase.TLS, 2))
    assert timing.phases == ((TransportPhase.DNS, 1),)
    with pytest.raises(FrozenInstanceError):
        _assign(timing, "elapsed_ns", 2)


def test_import_isolation_from_trial_and_storage() -> None:
    root = Path(__file__).resolve().parents[1] / "src" / "model_benchmarks"
    forbidden = {
        "trial",
        "storage",
        "model_benchmarks.trial",
        "model_benchmarks.storage",
    }
    for name in ("adapter.py", "exchange.py", "simulation.py"):
        tree = ast.parse((root / name).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name not in forbidden
                    assert not alias.name.endswith((".trial", ".storage"))
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                assert module not in forbidden
                assert not module.endswith((".trial", ".storage"))
                for alias in node.names:
                    assert alias.name not in {"trial", "storage"}


def test_authorization_source_protocol_shape() -> None:
    class Source:
        def __init__(self) -> None:
            self.calls = 0

        def __repr__(self) -> str:
            return "Source(<redacted>)"

        def authorization_header(self) -> tuple[str, bytes]:
            self.calls += 1
            return ("Authorization", b"Bearer secret")

    source: AuthorizationSource = Source()
    assert source.authorization_header() == ("Authorization", b"Bearer secret")


def integrity_result() -> AdapterResult:
    response = NormalizedResponse(
        classification=ResponseClassification.COMPLETED,
        answer="ok",
        answer_complete=True,
        reasoning_present=False,
        reasoning_len=None,
        finish_reason="stop",
        native_finish_reason="stop",
    )
    timing = simulated_timing()
    tokens, cost = reported_usage(), reported_cost("1.5")
    data = make_exchange(
        timing=timing,
        tokens=tokens,
        cost=cost,
        cost_basis=CostBasis.PROVIDER_REPORTED,
        response=response,
    )
    return AdapterResult(
        response=response,
        failure=None,
        identity=compare_identity("model-a", "model-a"),
        tokens=tokens,
        cost=cost,
        elapsed=Measurement.unavailable(Unit.NANOSECONDS, "simulation"),
        timing=timing,
        started_at=timing.started_at,
        finished_at=timing.finished_at,
        exchange_record=data,
        exchange_sha256=hashlib.sha256(data).hexdigest(),
    )


def test_r2_1_accounting_only_is_not_exchange() -> None:
    result = integrity_result()
    data = dumps_canonical(
        {
            "usage": result.tokens.to_json_obj(),
            "cost": {"record": result.cost.to_json_obj()},
        }
    )
    with pytest.raises(RecordError):
        replace(
            result,
            exchange_record=data,
            exchange_sha256=hashlib.sha256(data).hexdigest(),
        )


def test_r2_2_unavailable_requires_unresolved() -> None:
    with pytest.raises(RecordError):
        replace(compare_identity("model-a", None), comparability_unresolved=False)


def test_r2_3_request_repr_hides_body() -> None:
    marker = "synthetic-4be81d209ac7"
    request = TransportRequest(
        method="POST", host="example.test", port=443, path="/", body=marker.encode()
    )
    assert marker not in repr(request)


def test_r2_4_adapter_failure_not_sent_status() -> None:
    with pytest.raises(RecordError):
        AdapterFailure(
            category=FailureCategory.CONNECT_FAILURE,
            charge_status=ChargeStatus.NOT_SENT,
            http_status=200,
        )


def test_r2_5_phase_exceeds_elapsed() -> None:
    with pytest.raises(RecordError):
        replace(simulated_timing(1), phases=((TransportPhase.CONNECT, 2),))


def test_r2_6_approved_header_line_representable() -> None:
    outcome = TransportOutcome(
        status=200,
        headers=(("X", "v" * 65531),),
        body=b"",
        body_complete=True,
        received_len=0,
        failure=None,
        timing=simulated_timing(),
        send_state=RequestSendState.SENT,
    )
    assert len(outcome.headers) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"answer": "different"},
        {"answer_complete": False},
        {"classification": ResponseClassification.REFUSAL},
        {"reasoning_present": True},
        {"reasoning_len": 3},
        {"finish_reason": "length"},
        {"native_finish_reason": "length"},
    ],
)
def test_result_rejects_each_normalized_difference(changes: dict[str, Any]) -> None:
    result = integrity_result()
    assert result.response is not None
    with pytest.raises(RecordError):
        replace(result, response=replace(result.response, **changes))


def test_result_cross_checks_all_evidence_and_factory() -> None:
    result = integrity_result()
    assert (
        AdapterResult.from_exchange(result.exchange_record, elapsed=result.elapsed)
        == result
    )
    assert result.cost == reported_cost("1.50")
    assert b'"value":"1.5"' in result.exchange_record
    for changes in (
        {
            "response": None,
            "failure": AdapterFailure(category=FailureCategory.PROVIDER_ERROR),
        },
        {"identity": compare_identity("model-a", "other")},
        {"tokens": reported_usage(2)},
        {"cost": reported_cost("1.50")},
        {"cost": reported_cost("2")},
        {"timing": simulated_timing(999)},
        {"started_at": AT + timedelta(seconds=1)},
        {"finished_at": AT + timedelta(seconds=1)},
        {"exchange_sha256": "0" * 64},
    ):
        with pytest.raises(RecordError):
            replace(result, **changes)
    for data in (
        b" " + result.exchange_record,
        result.exchange_record[:-1],
        result.exchange_record[:-1] + b',"extra":1}',
    ):
        with pytest.raises(RecordError):
            replace(
                result,
                exchange_record=data,
                exchange_sha256=hashlib.sha256(data).hexdigest(),
            )


def test_result_failure_and_withheld_relationship() -> None:
    failure = AdapterFailure(
        category=FailureCategory.CONNECT_FAILURE, charge_status=ChargeStatus.NOT_SENT
    )
    timing = simulated_timing()
    data = make_exchange(
        timing=timing,
        tokens=unavailable_usage(),
        cost=unavailable_cost(),
        cost_basis=CostBasis.UNAVAILABLE,
        failure=failure,
    )
    result = AdapterResult.from_exchange(
        data, elapsed=Measurement.unavailable(Unit.NANOSECONDS, "simulation")
    )
    with pytest.raises(RecordError):
        replace(
            result,
            failure=AdapterFailure(
                category=FailureCategory.DNS_FAILURE,
                charge_status=ChargeStatus.NOT_SENT,
            ),
        )
    with pytest.raises(RecordError):
        replace(result, response=integrity_result().response, failure=None)


@pytest.mark.parametrize(
    "phases",
    [
        ((TransportPhase.CONNECT, 2),),
        ((TransportPhase.CONNECT, 1), (TransportPhase.DNS, 1)),
        ((TransportPhase.DNS, 1), (TransportPhase.DNS, 1)),
        ((TransportPhase.DNS, 1), (TransportPhase.CONNECT, 0)),
    ],
)
def test_timing_invalid_phases_construct_and_load(
    phases: tuple[tuple[TransportPhase, int], ...],
) -> None:
    good = simulated_timing(1)
    with pytest.raises(RecordError):
        replace(good, phases=phases)
    obj = good.to_json_obj()
    obj["phases"] = [
        {"phase": phase.value, "offset_ns": offset} for phase, offset in phases
    ]
    with pytest.raises(RecordError):
        TransportTiming.from_json_obj(ObjectReader(obj))


def test_timing_valid_subsets_and_independent_wall_time() -> None:
    good = replace(
        simulated_timing(1),
        phases=((TransportPhase.CONNECT, 0), (TransportPhase.BODY_COMPLETE, 1)),
    )
    assert TransportTiming.from_json_obj(ObjectReader(good.to_json_obj())) == good
    assert replace(good, finished_at=AT + timedelta(days=1)).elapsed_ns == 1


def test_unavailable_identity_loading_requires_unresolved() -> None:
    obj = compare_identity("model-a", None).to_json_obj()
    obj["comparability_unresolved"] = False
    with pytest.raises(RecordError):
        IdentityObservation.from_json_obj(ObjectReader(obj))


def raw_outcome(**changes: Any) -> TransportOutcome:
    values: dict[str, Any] = dict(
        status=200,
        headers=(),
        body=b"",
        body_complete=True,
        received_len=0,
        failure=None,
        timing=simulated_timing(),
        send_state=RequestSendState.SENT,
    )
    values.update(changes)
    return TransportOutcome(**values)


def test_send_state_provenance_matrix() -> None:
    not_sent = TransportFailure(
        category=TransportFailureCategory.CONNECT_FAILURE,
        charge_status=ChargeStatus.NOT_SENT,
    )
    unknown = TransportFailure(category=TransportFailureCategory.CONNECT_FAILURE)
    for changes in (
        dict(failure=not_sent, send_state=RequestSendState.NOT_SENT),
        dict(send_state=RequestSendState.UNCERTAIN),
        dict(send_state=RequestSendState.NOT_SENT),
        dict(
            status=None,
            body=b"x",
            received_len=1,
            failure=not_sent,
            send_state=RequestSendState.NOT_SENT,
        ),
        dict(
            status=None,
            body_complete=False,
            received_len=1,
            failure=not_sent,
            send_state=RequestSendState.NOT_SENT,
        ),
        dict(status=None, failure=unknown, send_state=RequestSendState.NOT_SENT),
        dict(status=None, failure=not_sent, send_state=RequestSendState.UNCERTAIN),
        dict(status=None, failure=not_sent, send_state=RequestSendState.SENT),
        dict(status=None, failure=None, send_state=RequestSendState.UNCERTAIN),
    ):
        with pytest.raises(RecordError):
            raw_outcome(**changes)
    assert (
        raw_outcome(
            status=None, failure=not_sent, send_state=RequestSendState.NOT_SENT
        ).received_len
        == 0
    )
    for state in (RequestSendState.SENT, RequestSendState.UNCERTAIN):
        assert (
            raw_outcome(status=None, failure=unknown, send_state=state).send_state
            is state
        )
    with pytest.raises(RecordError):
        TransportFailure(
            category=TransportFailureCategory.PROTOCOL_ERROR,
            charge_status=ChargeStatus.REPORTED,
        )


def test_received_header_boundaries() -> None:
    assert (
        len(raw_outcome(headers=tuple(("X", "v") for _ in range(100))).headers) == 100
    )
    with pytest.raises(RecordError):
        raw_outcome(headers=tuple(("X", "v") for _ in range(101)))
    assert (
        raw_outcome(headers=(("X", "é" * 65531),)).headers[0][1].encode("iso-8859-1")
        == b"\xe9" * 65531
    )
    # Wire lines may omit the optional space and use LF; parsing enforces
    # actual framing. The common contract only charges colon + minimal LF.
    assert len(raw_outcome(headers=(("X", "v" * 65533),)).headers[0][1]) == 65533
    for headers in ((("X", "v" * 65534),), (("X", "東京"),)):
        with pytest.raises(RecordError):
            raw_outcome(headers=headers)


def test_transport_security_metadata_and_withholding() -> None:
    assert (
        FailureCategory(TransportFailureCategory.SECRET_EXPOSURE.value)
        is FailureCategory.SECRET_EXPOSURE
    )
    assert len(ExchangeFinding) == 13
    failure = TransportFailure(category=TransportFailureCategory.SECRET_EXPOSURE)
    assert (
        TransportFailure.from_json_obj(ObjectReader(failure.to_json_obj())) == failure
    )
    outcome = raw_outcome(
        body_complete=False,
        received_len=20,
        failure=failure,
        findings=(ExchangeFinding.CA_ENVIRONMENT_OVERRIDE,),
    )
    assert outcome.body == b""
    assert outcome.received_len == 20
    assert outcome != replace(outcome, findings=())
    assert "CA_ENVIRONMENT_OVERRIDE" in repr(outcome)
    for changes in (
        {"body": b"x"},
        {"body_complete": True},
        {"headers": (("X", "v"),)},
        {"findings": (ExchangeFinding.RESPONSE_BODY_WITHHELD,)},
        {"findings": (ExchangeFinding.CA_ENVIRONMENT_OVERRIDE,) * 2},
        {"findings": [ExchangeFinding.CA_ENVIRONMENT_OVERRIDE]},
        {"findings": ("ca_environment_override",)},
    ):
        with pytest.raises(RecordError):
            replace(outcome, **changes)


def test_backward_utc_transport_timing_roundtrip() -> None:
    timing = replace(measured_timing(), finished_at=AT - timedelta(days=1))
    assert TransportTiming.from_json_obj(ObjectReader(timing.to_json_obj())) == timing
    assert timing.elapsed_ns == 1000


@pytest.mark.parametrize(
    "marker", ["sk-" + "Z" * 24, "Bearer SYNTHETICMARKER", "a7f10d35_unique_49bc"]
)
def test_raw_representations_and_assertion_redacted(marker: str) -> None:
    outcome = raw_outcome(
        headers=(("X", marker),), body=marker.encode(), received_len=len(marker)
    )
    request = TransportRequest(
        method="POST",
        host="example.test",
        port=443,
        path="/",
        headers=(("X", "a7f10d35_unique_49bc"),),
        body=marker.encode(),
    )
    for value in (outcome, request):
        for text in (repr(value), str(value), format(value), f"{value}", f"{value!r}"):
            assert marker not in text
            assert "a7f10d35_unique_49bc" not in text
    with pytest.raises(AssertionError) as caught:
        assert outcome == replace(outcome, body=b"other", received_len=5)
    assert marker not in str(caught.value)
    assert outcome.body == marker.encode()
