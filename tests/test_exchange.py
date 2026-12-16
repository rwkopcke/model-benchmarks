"""Exchange record construction, strict loading, and size-limit tests."""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any, cast

import pytest

from model_benchmarks.adapter import (
    MAX_ANSWER_BYTES,
    MAX_ERROR_BODY_BYTES,
    MAX_EXCHANGE_RECORD_BYTES,
    MAX_FINDINGS,
    MAX_REQUEST_BODY_BYTES,
    MAX_SUCCESS_BODY_BYTES,
    AdapterFailure,
    ChargeStatus,
    CostBasis,
    ExchangeFinding,
    FailureCategory,
    Fidelity,
    IdentityMatch,
    NormalizedResponse,
    ResponseClassification,
    TimingSource,
    TransportTiming,
    compare_identity,
)
from model_benchmarks.errors import (
    CredentialError,
    RecordError,
    UnsupportedSchemaError,
)
from model_benchmarks.exchange import (
    EXCHANGE_SCHEMA,
    AdapterResult,
    AnswerFields,
    CostEvidence,
    ExchangeRecord,
    ExchangeRequest,
    ExchangeRequested,
    ExchangeResponse,
    NormalizedBlock,
    NormalizedInput,
    RequestHeader,
    ResponseHeader,
    _validate_findings,
    answer_fields,
    build_exchange,
    dump_exchange,
    exchange_artifact_media_type,
    load_exchange,
)
from model_benchmarks.jsonio import dumps_canonical, sha256_hex
from model_benchmarks.schema import (
    CostRecord,
    Measurement,
    MeasurementStatus,
    TokenUsage,
    Unit,
)

AT = datetime(2026, 12, 15, tzinfo=UTC)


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


def timing(
    source: TimingSource = TimingSource.MEASURED, elapsed_ns: int = 1_000
) -> TransportTiming:
    return TransportTiming(
        source=source,
        started_at=AT,
        finished_at=AT + timedelta(microseconds=1),
        elapsed_ns=elapsed_ns,
    )


def default_kwargs(**overrides: object) -> dict[str, Any]:
    values: dict[str, Any] = {
        "exchange_id": "exchange-1",
        "adapter": "adapter-1",
        "requested_model": "model-a",
        "requested_provider": "provider-a",
        "configuration_fingerprint": "a" * 64,
        "prompt_sha256": "b" * 64,
        "assignment_fingerprint": "c" * 64,
        "benchmark_fingerprint": "d" * 64,
        "output_token_limit": 100,
        "parameters": {"temperature": 0},
        "routing": None,
        "request_body": b'{"prompt":"hello"}',
        "request_method": "POST",
        "request_host": "example.test",
        "request_port": 443,
        "request_path": "/v1/test",
        "request_headers": (("Content-Type", "application/json"),),
        "response_status": 200,
        "response_headers": (("Content-Type", "application/json"),),
        "response_fidelity": Fidelity.EXACT,
        "response_body": b"{}",
        "response_received_len": None,
        "response_transformation": None,
        "normalized": NormalizedInput(
            classification=ResponseClassification.COMPLETED,
            answer="ok",
            answer_complete=True,
            finish_reason="stop",
            native_finish_reason="stop",
        ),
        "identity": compare_identity("model-a", "model-a"),
        "usage": reported_usage(),
        "cost": reported_cost(),
        "cost_basis": CostBasis.PROVIDER_REPORTED,
        "timing": timing(),
        "failure": None,
        "findings": (),
    }
    values.update(overrides)
    return values


def make_record(**overrides: object) -> ExchangeRecord:
    return build_exchange(**default_kwargs(**overrides))


def canonical_obj(record: ExchangeRecord) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(dump_exchange(record)))


def encode_obj(obj: object) -> bytes:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def mutate(record: ExchangeRecord, change: object) -> bytes:
    obj = canonical_obj(record)
    assert callable(change)
    change(obj)
    return encode_obj(obj)


def test_canonical_serialization_and_strict_loading() -> None:
    record = make_record()
    data = dump_exchange(record)
    assert data.startswith(b'{"adapter":"adapter-1","cost":')
    assert b'"basis":"provider_reported"' in data
    assert b'"exchange_id":"exchange-1"' in data
    assert b'"schema":"model_benchmarks.exchange/1"' in data
    assert data.endswith(b"}")
    assert b"\n" not in data
    assert load_exchange(data) == record
    assert dump_exchange(load_exchange(data)) == data
    assert exchange_artifact_media_type == "application/json"
    assert EXCHANGE_SCHEMA == "model_benchmarks.exchange/1"


@pytest.mark.parametrize("days", [-1, 1])
def test_t4_exchange_preserves_wall_observations(days: int) -> None:
    observed = replace(timing(), finished_at=AT + timedelta(days=days))
    record = make_record(timing=observed)
    loaded = load_exchange(dump_exchange(record))
    assert loaded.timing == observed
    assert loaded.timing.elapsed_ns == 1000
    result = AdapterResult.from_exchange(
        dump_exchange(record),
        elapsed=Measurement(
            unit=Unit.NANOSECONDS,
            status=MeasurementStatus.MEASURED,
            value=1000,
            source="monotonic",
        ),
    )
    assert result.started_at == AT
    assert result.finished_at == AT + timedelta(days=days)


def test_noncanonical_encoding_rejected() -> None:
    data = dump_exchange(make_record())
    with pytest.raises(RecordError):
        load_exchange(b" \n" + data)
    with pytest.raises(RecordError):
        load_exchange(data + b"\n")
    obj = json.loads(data)
    reversed_obj = {key: obj[key] for key in reversed(list(obj))}
    reordered = encode_obj(reversed_obj)
    assert reordered != data
    with pytest.raises(RecordError):
        load_exchange(reordered)


def test_unknown_missing_and_unsupported_schema_fields() -> None:
    record = make_record()
    with pytest.raises(RecordError):
        load_exchange(mutate(record, lambda obj: obj.update(extra=1)))
    with pytest.raises(RecordError):
        load_exchange(
            mutate(
                record,
                lambda obj: obj["request"].update(extra=1),
            )
        )
    with pytest.raises(RecordError):
        load_exchange(mutate(record, lambda obj: obj["request"].pop("body_b64")))
    with pytest.raises(UnsupportedSchemaError):
        load_exchange(mutate(record, lambda obj: obj.update(schema="exchange/2")))
    with pytest.raises(UnsupportedSchemaError):
        load_exchange(mutate(record, lambda obj: obj.pop("schema")))
    with pytest.raises(UnsupportedSchemaError):
        load_exchange(mutate(record, lambda obj: obj.update(schema=7)))


@pytest.mark.parametrize(
    "bad",
    ["!!!!", "YQ", "YQ==\n", "YQ= =", "YR==", "Y Q =="],
)
def test_malformed_base64_rejected(bad: str) -> None:
    record = make_record()
    data = mutate(record, lambda obj: obj["request"].update(body_b64=bad))
    with pytest.raises(RecordError):
        load_exchange(data)


def test_all_fidelity_states_valid() -> None:
    exact = make_record(
        response_fidelity=Fidelity.EXACT,
        response_body=b"abc",
        response_received_len=3,
        normalized=NormalizedInput(
            classification=ResponseClassification.COMPLETED,
            answer="abc",
            answer_complete=True,
        ),
    )
    assert exact.response.retained_len == 3
    assert exact.response.retained_sha256 == sha256_hex(b"abc")

    truncated = make_record(
        response_fidelity=Fidelity.TRUNCATED,
        response_body=b"abc",
        response_received_len=10,
        normalized=NormalizedInput(
            classification=ResponseClassification.OUTPUT_LIMITED,
            answer="abc",
            answer_complete=False,
        ),
        findings=(ExchangeFinding.RESPONSE_BODY_TRUNCATED,),
    )
    assert truncated.response.retained_len == 3
    assert truncated.response.received_len == 10

    redacted = make_record(
        response_fidelity=Fidelity.REDACTED,
        response_body=b"abc",
        response_received_len=3,
        response_transformation="secret-scan",
        normalized=NormalizedInput(
            classification=ResponseClassification.COMPLETED,
            answer="abc",
            answer_complete=False,
        ),
    )
    assert redacted.response.retained_sha256 == sha256_hex(b"abc")

    withheld = make_record(
        response_fidelity=Fidelity.WITHHELD,
        response_body=None,
        response_received_len=10,
        normalized=None,
        failure=AdapterFailure(category=FailureCategory.SECRET_EXPOSURE),
        findings=(ExchangeFinding.RESPONSE_BODY_WITHHELD,),
    )
    assert withheld.response.body is None
    assert withheld.response.retained_len == 0

    absent = make_record(
        response_status=None,
        response_fidelity=Fidelity.ABSENT,
        response_body=None,
        response_received_len=0,
        normalized=NormalizedInput(
            classification=ResponseClassification.EMPTY_ANSWER,
            answer=None,
            answer_complete=False,
        ),
    )
    assert absent.response.body is None
    assert absent.response.received_len == 0


def test_invalid_fidelity_cases() -> None:
    with pytest.raises(RecordError):
        make_record(response_fidelity=Fidelity.EXACT, response_body=None)
    with pytest.raises(RecordError):
        make_record(
            response_fidelity=Fidelity.EXACT,
            response_body=b"abc",
            response_received_len=4,
        )
    with pytest.raises(RecordError):
        make_record(
            response_fidelity=Fidelity.TRUNCATED,
            response_body=None,
            response_received_len=3,
        )
    with pytest.raises(RecordError):
        make_record(
            response_fidelity=Fidelity.REDACTED,
            response_body=b"abc",
            response_transformation=None,
        )
    with pytest.raises(RecordError):
        make_record(
            response_fidelity=Fidelity.WITHHELD,
            response_body=b"abc",
            response_received_len=3,
            normalized=None,
            failure=AdapterFailure(category=FailureCategory.SECRET_EXPOSURE),
            findings=(ExchangeFinding.RESPONSE_BODY_WITHHELD,),
        )
    with pytest.raises(RecordError):
        make_record(
            response_fidelity=Fidelity.ABSENT,
            response_body=b"abc",
            response_received_len=3,
        )
    with pytest.raises(RecordError):
        make_record(
            response_fidelity=Fidelity.WITHHELD,
            response_body=None,
            response_received_len=3,
            normalized=None,
            failure=AdapterFailure(category=FailureCategory.SECRET_EXPOSURE),
            findings=(),
        )


def test_invalid_loaded_hashes_and_lengths() -> None:
    record = make_record(response_body=b"abc", response_received_len=3)
    with pytest.raises(RecordError):
        load_exchange(
            mutate(
                record,
                lambda obj: obj["response"].update(retained_sha256="0" * 64),
            )
        )
    with pytest.raises(RecordError):
        load_exchange(
            mutate(
                record,
                lambda obj: obj["response"].update(retained_len=2),
            )
        )
    with pytest.raises(RecordError):
        load_exchange(
            mutate(
                record,
                lambda obj: obj["response"].update(received_len=2),
            )
        )
    with pytest.raises(RecordError):
        load_exchange(
            mutate(
                record,
                lambda obj: obj["request"].update(body_len=999),
            )
        )
    with pytest.raises(RecordError):
        load_exchange(
            mutate(
                record,
                lambda obj: obj["request"].update(body_sha256="0" * 64),
            )
        )


def test_answer_completeness_and_hash_rules() -> None:
    with pytest.raises(RecordError):
        make_record(
            response_fidelity=Fidelity.TRUNCATED,
            response_body=b"abc",
            response_received_len=5,
            normalized=NormalizedInput(
                classification=ResponseClassification.OUTPUT_LIMITED,
                answer="abc",
                answer_complete=True,
            ),
        )
    with pytest.raises(RecordError):
        make_record(
            response_fidelity=Fidelity.REDACTED,
            response_body=b"abc",
            response_transformation="secret-scan",
            normalized=NormalizedInput(
                classification=ResponseClassification.COMPLETED,
                answer="abc",
                answer_complete=True,
            ),
        )
    with pytest.raises(RecordError):
        NormalizedBlock(
            classification=ResponseClassification.COMPLETED,
            answer=None,
            answer_complete=True,
        )
    with pytest.raises(RecordError):
        make_record(
            normalized=NormalizedBlock(
                classification=ResponseClassification.COMPLETED,
                answer="abc",
                answer_sha256="0" * 64,
                answer_len=3,
                answer_complete=True,
            )
        )
    with pytest.raises(RecordError):
        make_record(
            normalized=NormalizedBlock(
                classification=ResponseClassification.COMPLETED,
                answer="abc",
                answer_sha256=sha256_hex(b"abc"),
                answer_len=4,
                answer_complete=True,
            )
        )
    record = make_record()
    with pytest.raises(RecordError):
        load_exchange(
            mutate(
                record,
                lambda obj: obj["normalized"].update(answer_sha256="0" * 64),
            )
        )
    with pytest.raises(RecordError):
        load_exchange(
            mutate(
                record,
                lambda obj: obj["normalized"].update(answer_len=99),
            )
        )


def test_withheld_requires_null_normalized_answer_fields() -> None:
    with pytest.raises(RecordError):
        make_record(
            response_fidelity=Fidelity.WITHHELD,
            response_body=None,
            response_received_len=5,
            normalized=NormalizedInput(
                classification=ResponseClassification.COMPLETED,
                answer="secret",
                answer_complete=False,
            ),
            failure=AdapterFailure(category=FailureCategory.SECRET_EXPOSURE),
            findings=(ExchangeFinding.RESPONSE_BODY_WITHHELD,),
        )
    with pytest.raises(RecordError):
        make_record(
            response_fidelity=Fidelity.WITHHELD,
            response_body=None,
            response_received_len=5,
            normalized=NormalizedBlock(
                classification=ResponseClassification.COMPLETED,
                answer=None,
                answer_sha256=None,
                answer_len=None,
                answer_complete=False,
                reasoning_present=True,
                reasoning_len=10,
            ),
            failure=AdapterFailure(category=FailureCategory.SECRET_EXPOSURE),
            findings=(ExchangeFinding.RESPONSE_BODY_WITHHELD,),
        )


def test_failure_exclusivity_and_secret_exposure() -> None:
    with pytest.raises(RecordError):
        make_record(failure=AdapterFailure(category=FailureCategory.PROVIDER_ERROR))
    with pytest.raises(RecordError):
        make_record(
            normalized=None,
            failure=None,
        )
    with pytest.raises(RecordError):
        make_record(
            response_fidelity=Fidelity.EXACT,
            response_body=b"secret",
            normalized=None,
            failure=AdapterFailure(category=FailureCategory.SECRET_EXPOSURE),
            findings=(ExchangeFinding.RESPONSE_BODY_WITHHELD,),
        )


def test_answer_fields_and_oversized_answer() -> None:
    fields = answer_fields("hello")
    assert fields == AnswerFields(
        answer="hello",
        answer_sha256=sha256_hex(b"hello"),
        answer_len=5,
        answer_complete=True,
        too_large=False,
    )
    oversized = answer_fields("x" * (MAX_ANSWER_BYTES + 1))
    assert oversized.answer is None
    assert oversized.answer_sha256 is None
    assert oversized.answer_len is None
    assert oversized.answer_complete is False
    assert oversized.too_large is True

    record = make_record(
        normalized=NormalizedInput(
            classification=ResponseClassification.OUTPUT_LIMITED,
            answer="x" * (MAX_ANSWER_BYTES + 1),
            answer_complete=True,
        )
    )
    assert record.normalized is not None
    assert record.normalized.answer is None
    assert record.normalized.answer_complete is False
    assert ExchangeFinding.ANSWER_TOO_LARGE in record.findings
    with pytest.raises(RecordError):
        make_record(
            normalized=NormalizedInput(
                classification=ResponseClassification.COMPLETED,
                answer="ok",
                answer_complete=True,
            ),
            findings=(ExchangeFinding.ANSWER_TOO_LARGE,),
        )


def test_exact_size_boundaries() -> None:
    request = ExchangeRequest(
        method="POST",
        host="example.test",
        port=443,
        path="/",
        headers=(),
        body=b"r" * MAX_REQUEST_BODY_BYTES,
    )
    assert request.body_len == MAX_REQUEST_BODY_BYTES
    with pytest.raises(RecordError):
        ExchangeRequest(
            method="POST",
            host="example.test",
            port=443,
            path="/",
            headers=(),
            body=b"r" * (MAX_REQUEST_BODY_BYTES + 1),
        )

    success = ExchangeResponse(
        status=200,
        headers=(),
        fidelity=Fidelity.EXACT,
        body=b"s" * MAX_SUCCESS_BODY_BYTES,
        received_len=MAX_SUCCESS_BODY_BYTES,
    )
    assert success.retained_len == MAX_SUCCESS_BODY_BYTES
    with pytest.raises(RecordError):
        ExchangeResponse(
            status=200,
            headers=(),
            fidelity=Fidelity.EXACT,
            body=b"s" * (MAX_SUCCESS_BODY_BYTES + 1),
            received_len=MAX_SUCCESS_BODY_BYTES + 1,
        )

    error = ExchangeResponse(
        status=500,
        headers=(),
        fidelity=Fidelity.EXACT,
        body=b"e" * MAX_ERROR_BODY_BYTES,
        received_len=MAX_ERROR_BODY_BYTES,
    )
    assert error.retained_len == MAX_ERROR_BODY_BYTES
    with pytest.raises(RecordError):
        ExchangeResponse(
            status=500,
            headers=(),
            fidelity=Fidelity.EXACT,
            body=b"e" * (MAX_ERROR_BODY_BYTES + 1),
            received_len=MAX_ERROR_BODY_BYTES + 1,
        )

    answer = "é" * (MAX_ANSWER_BYTES // 2)
    assert len(answer.encode("utf-8")) == MAX_ANSWER_BYTES
    block = NormalizedBlock(
        classification=ResponseClassification.COMPLETED,
        answer=answer,
        answer_complete=True,
    )
    assert block.answer_len == MAX_ANSWER_BYTES
    with pytest.raises(RecordError):
        NormalizedBlock(
            classification=ResponseClassification.COMPLETED,
            answer=answer + "a",
            answer_complete=True,
        )

    emoji = "😀" * (MAX_ANSWER_BYTES // 4)
    assert len(emoji.encode("utf-8")) == MAX_ANSWER_BYTES
    assert answer_fields(emoji).answer == emoji
    assert answer_fields(emoji + "😀").too_large is True


def test_findings_limit_boundaries() -> None:
    members = tuple(ExchangeFinding)
    assert len(members) == 13
    assert _validate_findings(members, limit=MAX_FINDINGS) == members

    # 65 distinct codes are currently unrepresentable: the closed vocabulary
    # has fewer than 64 members.  Exercise the cap with a lowered test limit
    # rather than padding the enum.
    assert len(members) < MAX_FINDINGS
    lowered = members[:3]
    assert _validate_findings(lowered, limit=3) == lowered
    with pytest.raises(RecordError):
        _validate_findings(members[:4], limit=3)
    with pytest.raises(RecordError):
        _validate_findings(members, limit=len(members) - 1)
    with pytest.raises(RecordError):
        make_record(findings=(ExchangeFinding.COST_INVALID,) * 2)


def test_loaded_findings_duplicate_and_unknown_rejected() -> None:
    record = make_record(findings=(ExchangeFinding.COST_INVALID,))
    with pytest.raises(RecordError):
        load_exchange(
            mutate(
                record,
                lambda obj: obj.update(findings=["cost_invalid", "cost_invalid"]),
            )
        )
    with pytest.raises(RecordError):
        load_exchange(
            mutate(
                record,
                lambda obj: obj.update(findings=["not-a-finding"]),
            )
        )


def test_maximal_serialized_record_and_lowered_limit() -> None:
    # All 13 vocabulary members are representable together only in a record
    # whose structural findings permit it: ANSWER_TOO_LARGE requires a null
    # answer and RESPONSE_BODY_WITHHELD requires a withheld body.
    record = make_record(
        request_body=b"r" * MAX_REQUEST_BODY_BYTES,
        response_fidelity=Fidelity.WITHHELD,
        response_body=None,
        response_received_len=MAX_SUCCESS_BODY_BYTES,
        normalized=None,
        failure=AdapterFailure(category=FailureCategory.SECRET_EXPOSURE),
        findings=tuple(ExchangeFinding),
    )
    data = dump_exchange(record)
    assert len(data) <= MAX_EXCHANGE_RECORD_BYTES
    assert len(data) > 1_300_000
    assert load_exchange(data) == record
    print(f"all-findings exchange record size: {len(data)} bytes")

    with pytest.raises(RecordError):
        make_record(max_record_bytes=2048)
    with pytest.raises(RecordError):
        make_record(max_record_bytes=MAX_EXCHANGE_RECORD_BYTES + 1)


def test_maximal_payload_serialized_size() -> None:
    # Keep the full A5 payload check with every finding that is compatible
    # with a retained exact response and a retained complete answer.
    findings = tuple(
        finding
        for finding in ExchangeFinding
        if finding
        not in {
            ExchangeFinding.ANSWER_TOO_LARGE,
            ExchangeFinding.RESPONSE_BODY_WITHHELD,
        }
    )
    request_body = b"r" * MAX_REQUEST_BODY_BYTES
    response_body = b"s" * MAX_SUCCESS_BODY_BYTES
    answer = "\x01" * MAX_ANSWER_BYTES
    record = make_record(
        request_body=request_body,
        response_body=response_body,
        response_received_len=len(response_body),
        normalized=NormalizedInput(
            classification=ResponseClassification.COMPLETED,
            answer=answer,
            answer_complete=True,
        ),
        findings=findings,
    )
    data = dump_exchange(record)
    assert len(data) <= MAX_EXCHANGE_RECORD_BYTES
    assert len(data) > 13_000_000
    assert load_exchange(data) == record
    print(f"maximal payload exchange record size: {len(data)} bytes")


def test_exchange_size_constants() -> None:
    assert MAX_REQUEST_BODY_BYTES == 1024 * 1024
    assert MAX_SUCCESS_BODY_BYTES == 4 * 1024 * 1024
    assert MAX_ERROR_BODY_BYTES == 64 * 1024
    assert MAX_ANSWER_BYTES == 1024 * 1024
    assert MAX_EXCHANGE_RECORD_BYTES == 16 * 1024 * 1024
    assert MAX_FINDINGS == 64


def test_missing_measurements_and_exact_decimal_serialization() -> None:
    record = make_record(
        usage=unavailable_usage(),
        cost=unavailable_cost(),
        cost_basis=CostBasis.UNAVAILABLE,
    )
    data = dump_exchange(record)
    assert b'"status":"unavailable"' in data
    assert b'"value":null' in data

    zero = make_record(cost=reported_cost("0"), cost_basis=CostBasis.PROVIDER_REPORTED)
    zero_bytes = dump_exchange(zero)
    assert b'"value":"0"' in zero_bytes

    exact = make_record(
        cost=reported_cost("0.000123456789012345678"),
        cost_basis=CostBasis.PROVIDER_REPORTED,
    )
    exact_bytes = dump_exchange(exact)
    assert b'"value":"0.000123456789012345678"' in exact_bytes
    assert b"0.000123456789012345678" in exact_bytes
    assert b'"value":0.000123456789012345678' not in exact_bytes
    assert load_exchange(exact_bytes) == exact

    with pytest.raises(RecordError):
        CostEvidence(record=reported_cost(), basis=CostBasis.UNAVAILABLE)
    with pytest.raises(RecordError):
        CostEvidence(record=unavailable_cost(), basis=CostBasis.PROVIDER_REPORTED)
    estimated = CostRecord(
        actual=reported_cost().actual,
        estimated=Measurement(
            unit=Unit.USD,
            status=MeasurementStatus.ESTIMATED,
            value=Decimal("1"),
            source="frozen price",
        ),
        pricing_reference="price-1",
    )
    with pytest.raises(RecordError):
        CostEvidence(record=estimated, basis=CostBasis.PROVIDER_REPORTED)


def test_timing_and_simulated_finding_required() -> None:
    with pytest.raises(RecordError):
        make_record(
            timing=timing(TimingSource.SIMULATED),
            findings=(),
        )
    record = make_record(
        timing=timing(TimingSource.SIMULATED),
        findings=(ExchangeFinding.SIMULATED_TIMING,),
    )
    assert record.timing.source is TimingSource.SIMULATED
    # T4 supersedes the former rejection: preserve actual UTC observations.
    backwards = make_record(
        timing=TransportTiming(
            source=TimingSource.MEASURED,
            started_at=AT,
            finished_at=AT - timedelta(seconds=1),
            elapsed_ns=0,
        )
    )
    assert backwards.timing.finished_at == AT - timedelta(seconds=1)
    assert backwards.timing.elapsed_ns == 0


def test_request_and_response_headers_validated() -> None:
    with pytest.raises(CredentialError):
        RequestHeader(name="Authorization", value="Bearer abc")
    with pytest.raises(RecordError):
        RequestHeader(name="X-Test", value=None)
    with pytest.raises(CredentialError):
        ResponseHeader(name="Location", value="/redirect")
    with pytest.raises(CredentialError):
        ResponseHeader(name="Set-Cookie", value="a=b")
    with pytest.raises(RecordError):
        ResponseHeader(name="X-Test", value="x" * 257)
    with pytest.raises(CredentialError):
        ResponseHeader(name="X-Test", value="ghp_" + "a" * 20)

    record = make_record(
        request_headers=(("Authorization", None),),
        response_headers=(),
    )
    assert b'"name":"Authorization","value":null' in dump_exchange(record)


def test_parameters_and_routing_frozen_and_checked() -> None:
    params: dict[str, object] = {"nested": {"values": [1, 2]}}
    routing: dict[str, object] = {"only": ["provider-a"]}
    requested = ExchangeRequested(
        model="model-a",
        provider="provider-a",
        configuration_fingerprint="a" * 64,
        prompt_sha256="b" * 64,
        assignment_fingerprint="c" * 64,
        benchmark_fingerprint="d" * 64,
        parameters=params,
        routing=routing,
    )
    params["nested"] = {"values": [9]}
    routing["only"] = ["other"]
    assert requested.to_json_obj()["parameters"] == {"nested": {"values": [1, 2]}}
    assert requested.to_json_obj()["routing"] == {"only": ["provider-a"]}

    with pytest.raises(CredentialError):
        ExchangeRequested(
            model="model-a",
            provider="provider-a",
            configuration_fingerprint="a" * 64,
            prompt_sha256="b" * 64,
            assignment_fingerprint="c" * 64,
            benchmark_fingerprint="d" * 64,
            parameters={"api_key": "x"},
        )
    with pytest.raises(CredentialError):
        ExchangeRequested(
            model="model-a",
            provider="provider-a",
            configuration_fingerprint="a" * 64,
            prompt_sha256="b" * 64,
            assignment_fingerprint="c" * 64,
            benchmark_fingerprint="d" * 64,
            routing={"token": "x"},
        )


def test_exchange_finding_enum_is_closed_and_documented() -> None:
    assert {member.name for member in ExchangeFinding} == {
        "ANSWER_TOO_LARGE",
        "COST_EXCLUDES_UPSTREAM",
        "TOKEN_COUNT_ABOVE_LIMIT",
        "TOKEN_ACCOUNTING_INVALID",
        "TOKEN_TOTAL_MISMATCH",
        "COST_INVALID",
        "IDENTITY_MISMATCH",
        "REPORTED_PROVIDER_UNAVAILABLE",
        "RESPONSE_BODY_WITHHELD",
        "RESPONSE_BODY_TRUNCATED",
        "SIMULATED_TIMING",
        "HTTP_STATUS_CODE_MISMATCH",
        "CA_ENVIRONMENT_OVERRIDE",
    }
    assert len(set(ExchangeFinding)) == len(tuple(ExchangeFinding))
    with pytest.raises(ValueError):
        ExchangeFinding("not-a-finding")


def test_identity_match_values_and_exchange_roundtrip() -> None:
    assert IdentityMatch.EXACT.value == "exact"
    assert IdentityMatch.RECOGNIZED_ALIAS.value == "recognized_alias"
    assert IdentityMatch.MISMATCH.value == "mismatch"
    assert IdentityMatch.UNAVAILABLE.value == "unavailable"
    record = make_record(
        identity=compare_identity(
            "model-a",
            "model-b",
            reported_provider="provider-a",
            generation_id="gen_123-ABC",
        ),
        findings=(ExchangeFinding.IDENTITY_MISMATCH,),
    )
    loaded = load_exchange(dump_exchange(record))
    assert loaded.identity.match is IdentityMatch.MISMATCH
    assert loaded.identity.comparability_unresolved is True
    assert loaded.identity.generation_id == "gen_123-ABC"


def test_normalized_response_record_never_holds_reasoning_text() -> None:
    response = NormalizedResponse(
        classification=ResponseClassification.COMPLETED,
        answer="ok",
        answer_complete=True,
        reasoning_present=True,
        reasoning_len=42,
        finish_reason="stop",
        native_finish_reason="stop",
    )
    assert not hasattr(response, "reasoning")
    with pytest.raises(RecordError):
        NormalizedResponse(
            classification=ResponseClassification.COMPLETED,
            answer=None,
            answer_complete=False,
            reasoning_present=False,
            reasoning_len=-1,
            finish_reason=None,
            native_finish_reason=None,
        )
    with pytest.raises(RecordError):
        NormalizedResponse(
            classification=ResponseClassification.COMPLETED,
            answer="ok",
            answer_complete=True,
            reasoning_present=False,
            reasoning_len=None,
            finish_reason="bad reason",
            native_finish_reason=None,
        )


def test_charge_status_values() -> None:
    assert ChargeStatus.NOT_SENT.value == "not_sent"
    assert ChargeStatus.UNKNOWN.value == "unknown"
    assert ChargeStatus.REPORTED.value == "reported"


MARKERS = (
    "sk-" + "A" * 24,
    "Bearer abc",
    "ghp_" + "a" * 20,
    "AKIA" + "A" * 16,
)


def assert_exception_chain_safe(exc: BaseException, marker: str) -> None:
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        assert marker not in str(current)
        assert marker not in repr(current)
        for arg in current.args:
            assert marker not in repr(arg)
        if current.__cause__ is not None:
            stack.append(current.__cause__)
        if current.__context__ is not None:
            stack.append(current.__context__)


@pytest.mark.parametrize("marker", MARKERS)
def test_credential_markers_rejected_without_leaking(marker: str) -> None:
    checks = (
        lambda: make_record(response_headers=(("X-Test", marker),)),
        lambda: make_record(request_headers=(("X-Test", marker),)),
        lambda: compare_identity("model-a", marker),
        lambda: compare_identity("model-a", "model-a", reported_provider=marker),
        lambda: AdapterFailure(
            category=FailureCategory.PROVIDER_ERROR, error_type=marker
        ),
        lambda: AdapterFailure(
            category=FailureCategory.PROVIDER_ERROR, limit_source=marker
        ),
        lambda: AdapterFailure(
            category=FailureCategory.PROVIDER_ERROR, provider_code=marker
        ),
        lambda: make_record(parameters={"nested": marker}),
        lambda: make_record(routing={"nested": marker}),
        lambda: make_record(response_transformation=marker),
        lambda: RequestHeader(name="Authorization", value=marker),
    )
    for check in checks:
        with pytest.raises(CredentialError) as caught:
            check()
        assert_exception_chain_safe(caught.value, marker)


@pytest.mark.parametrize(
    "marker",
    ["sk-" + "A" * 24, "ghp_" + "a" * 20, "AKIA" + "A" * 16],
)
def test_credential_marker_in_exchange_id_rejected(marker: str) -> None:
    with pytest.raises(CredentialError) as caught:
        make_record(exchange_id=marker)
    assert_exception_chain_safe(caught.value, marker)


def test_loading_rejects_null_required_hashes_and_lengths() -> None:
    record = make_record(response_body=b"abc", response_received_len=3)
    with pytest.raises(RecordError):
        load_exchange(
            mutate(
                record,
                lambda obj: obj["response"].update(retained_sha256=None),
            )
        )
    with pytest.raises(RecordError):
        load_exchange(
            mutate(
                record,
                lambda obj: obj["response"].update(retained_len=None),
            )
        )
    with pytest.raises(RecordError):
        load_exchange(
            mutate(
                record,
                lambda obj: obj["normalized"].update(answer_sha256=None),
            )
        )
    with pytest.raises(RecordError):
        load_exchange(
            mutate(
                record,
                lambda obj: obj["normalized"].update(answer_len=None),
            )
        )


@pytest.mark.parametrize(
    "answer",
    ["Bearer tokens are short-lived", "sk-" + "A" * 24],
)
def test_credential_like_answer_is_model_content(answer: str) -> None:
    response = NormalizedResponse(
        classification=ResponseClassification.COMPLETED,
        answer=answer,
        answer_complete=True,
        reasoning_present=False,
        reasoning_len=None,
        finish_reason="stop",
        native_finish_reason="stop",
    )
    assert response.answer == answer
    block = NormalizedBlock(
        classification=ResponseClassification.COMPLETED,
        answer=answer,
        answer_complete=True,
    )
    assert block.answer == answer

    record = make_record(
        normalized=NormalizedInput(
            classification=ResponseClassification.COMPLETED,
            answer=answer,
            answer_complete=True,
        )
    )
    data = dump_exchange(record)
    loaded = load_exchange(data)
    assert loaded.normalized is not None
    assert loaded.normalized.answer == answer


def test_requested_identity_mismatch_constructor_and_loader() -> None:
    record = make_record()
    with pytest.raises(RecordError):
        replace(record, identity=compare_identity("other", "other"))
    obj = record.to_json_obj()
    identity = obj["identity"]
    assert isinstance(identity, dict)
    identity["requested_model"] = "other"
    identity["reported_model"] = "other"
    with pytest.raises(RecordError):
        load_exchange(dumps_canonical(obj))


@pytest.mark.parametrize("received", [False, True])
def test_not_sent_exchange_cannot_have_response(received: bool) -> None:
    record = make_record(
        normalized=None, failure=AdapterFailure(category=FailureCategory.PROVIDER_ERROR)
    )
    failure = AdapterFailure(
        category=FailureCategory.CONNECT_FAILURE, charge_status=ChargeStatus.NOT_SENT
    )
    if received:
        response = replace(record.response, status=None)
    else:
        response = replace(
            record.response,
            body=b"",
            received_len=0,
            retained_len=None,
            retained_sha256=None,
        )
    with pytest.raises(RecordError):
        replace(record, response=response, failure=failure)
    obj = record.to_json_obj()
    obj["response"] = response.to_json_obj()
    obj["failure"] = failure.to_json_obj()
    with pytest.raises(RecordError):
        load_exchange(dumps_canonical(obj))


def test_whole_exchange_repr_does_not_dump_content() -> None:
    marker = "sk-" + "Z" * 24
    record = make_record(
        request_body=marker.encode(),
        response_body=marker.encode(),
        normalized=NormalizedInput(
            classification=ResponseClassification.COMPLETED, answer=marker
        ),
    )
    for value in (record, record.request, record.response, record.normalized):
        for text in (repr(value), str(value), format(value), f"{value}"):
            assert marker not in text
            assert len(text) < 6000


def test_withheld_adapter_result_has_no_response_or_answer() -> None:
    record = make_record(
        response_fidelity=Fidelity.WITHHELD,
        response_body=None,
        response_received_len=27,
        normalized=None,
        failure=AdapterFailure(category=FailureCategory.SECRET_EXPOSURE),
        findings=(ExchangeFinding.RESPONSE_BODY_WITHHELD,),
    )
    result = AdapterResult.from_exchange(
        dump_exchange(record),
        elapsed=Measurement(
            unit=Unit.NANOSECONDS,
            status=MeasurementStatus.MEASURED,
            value=1000,
            source="monotonic",
        ),
    )
    assert result.response is None
    assert result.failure is not None
    assert result.failure.category is FailureCategory.SECRET_EXPOSURE
    with pytest.raises(RecordError):
        replace(
            result,
            response=NormalizedResponse(
                classification=ResponseClassification.COMPLETED,
                answer="wrong",
                answer_complete=True,
                reasoning_present=False,
                reasoning_len=None,
                finish_reason=None,
                native_finish_reason=None,
            ),
            failure=None,
        )


@pytest.mark.parametrize(
    "phases",
    [
        [{"phase": "dns", "offset_ns": 1001}],
        [{"phase": "connect", "offset_ns": 1}, {"phase": "dns", "offset_ns": 2}],
        [{"phase": "dns", "offset_ns": 1}, {"phase": "dns", "offset_ns": 1}],
    ],
)
def test_exchange_loader_rejects_impossible_phases(phases: Any) -> None:
    obj = canonical_obj(make_record())
    obj["timing"]["phases"] = phases
    with pytest.raises(RecordError):
        load_exchange(dumps_canonical(obj))
