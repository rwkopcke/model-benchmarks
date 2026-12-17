"""Scripted integration; literal expectations from architecture/provider v1.

No socket or credential-file access. Transport descriptors are already-observed
outcomes, not claims to exercise HTTP framing or real network failure behavior.
"""

import dataclasses
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

import model_benchmarks.credentials as credentials
import model_benchmarks.openrouter as module
from model_benchmarks.adapter import (
    AuthorizationSource,
    ChargeStatus,
    ExchangeFinding,
    FailureCategory,
    Fidelity,
    ModelRequest,
    RequestSendState,
    TimingSource,
    TransportFailure,
    TransportFailureCategory,
    TransportOutcome,
    TransportPhase,
    TransportRequest,
    TransportTiming,
)
from model_benchmarks.adapter import ResponseClassification as Classification
from model_benchmarks.credentials import (
    BearerCredential,
    CredentialFormatError,
    CredentialUnavailableError,
)
from model_benchmarks.errors import CredentialError, RecordError
from model_benchmarks.exchange import (
    AdapterResult,
    build_exchange,
    dump_exchange,
    load_exchange,
)
from model_benchmarks.jsonio import sha256_hex
from model_benchmarks.openrouter import (
    ConfigurationRejectedError,
    OpenRouterAdapter,
    RequestTooLargeError,
)
from model_benchmarks.schema import (
    EvidenceStatus,
    MeasurementStatus,
    ModelConfiguration,
    ObservedText,
)
from model_benchmarks.simulation import (
    ExpectedRequest,
    FixedStepWallClock,
    ScriptedOutcome,
    ScriptedTransport,
    ScriptStep,
    SequentialIds,
    SteppingMonotonicClock,
)

FIXTURES = Path(__file__).parent / "fixtures" / "openrouter"
SECRET = b"synthetic-only-token-0123456789"


def unterminated_secret_bodies() -> list[bytes]:
    escaped = "".join(
        f"\\u{byte:04X}" if index % 2 else f"\\u{byte:04x}"
        for index, byte in enumerate(SECRET)
    ).encode()
    return [
        b'{"content":"\\u0073' + SECRET[1:],
        b'{"content":"\\u0073' + SECRET[1:] + b" trailing",
        b'{"content":"' + SECRET[:-1] + b"\\u0039",
        b'{"content":"' + escaped,
        b'{"content":"' + escaped + b"\\u00",
        b'{"content":"' + escaped + b"\\",
        b'{"content":"' + SECRET[:10] + b"\\u006f" + SECRET[11:],
        b'\xff{"content":"\\uD800\\uD83D\\uDe00' + escaped + b"\\udfff",
    ]


@pytest.mark.parametrize("body", unterminated_secret_bodies())
@pytest.mark.parametrize(
    "status,category",
    [
        (200, None),
        (401, None),
        (200, TransportFailureCategory.INCOMPLETE_BODY),
        (200, TransportFailureCategory.RESPONSE_TOO_LARGE),
        (401, TransportFailureCategory.INCOMPLETE_BODY),
    ],
)
def test_unterminated_escaped_secret_end_to_end(
    body: bytes,
    status: int,
    category: TransportFailureCategory | None,
) -> None:
    assert SECRET not in body
    outcome = ScriptedOutcome(
        status=status,
        body=body,
        body_complete=category is None,
        failure=None if category is None else TransportFailure(category=category),
    )
    adapter, transport, _, _ = setup(outcome)
    result = adapter.invoke(request())
    assert result.failure is not None
    assert result.failure.category is FailureCategory.SECRET_EXPOSURE
    record = load_exchange(result.exchange_record)
    assert record.response.fidelity is Fidelity.WITHHELD
    assert record.response.body is None
    assert record.response.headers == ()
    assert record.response.received_len == len(body)
    assert result.response is None
    assert record.identity.reported_model is None
    assert ExchangeFinding.RESPONSE_BODY_WITHHELD in record.findings
    assert len(transport.logs) == 1
    assert_safe(result)
    assert SECRET.decode() not in repr(dataclasses.asdict(result))


def test_unterminated_escaped_slash_secret_end_to_end() -> None:
    secret = b"synthetic/only-token-0123456789"
    body = b'{"content":"synthetic\\/only-token-0123456789\\u00'
    transport = ScriptedTransport(
        [
            ScriptStep(
                expect=ExpectedRequest(
                    method="POST",
                    host="openrouter.ai",
                    port=443,
                    path="/api/v1/chat/completions",
                ),
                outcome=ScriptedOutcome(
                    status=200,
                    body=body,
                    body_complete=False,
                    failure=TransportFailure(
                        category=TransportFailureCategory.INCOMPLETE_BODY
                    ),
                ),
            )
        ]
    )
    adapter, _, _, _ = setup(
        transport=transport, credential_source=BearerCredential.from_token_bytes(secret)
    )
    result = adapter.invoke(request())
    assert result.failure is not None
    assert result.failure.category is FailureCategory.SECRET_EXPOSURE
    record = load_exchange(result.exchange_record)
    assert record.response.fidelity is Fidelity.WITHHELD
    assert record.response.body is None
    assert record.response.received_len == len(body)
    assert secret not in result.exchange_record
    assert secret.decode() not in repr(result)
    assert secret.decode() not in repr(record)
    assert len(transport.logs) == 1
    assert_safe(result)


@pytest.mark.parametrize("status", [None, 200, 401])
def test_failed_outcome_escaped_header_secret_before_retention(
    status: int | None,
) -> None:
    outcome = ScriptedOutcome(
        status=status,
        body_complete=False,
        headers=(("X-RateLimit-Remaining", "\\u0073" + SECRET[1:].decode() + "\\"),),
        failure=TransportFailure(category=TransportFailureCategory.INCOMPLETE_BODY),
    )
    adapter, transport, _, _ = setup(outcome)
    result = adapter.invoke(request())
    assert result.failure is not None
    assert result.failure.category is FailureCategory.SECRET_EXPOSURE
    record = load_exchange(result.exchange_record)
    assert record.response.fidelity is Fidelity.WITHHELD
    assert record.response.headers == ()
    assert record.response.received_len == 0
    assert record.response.status == status
    assert len(transport.logs) == 1
    assert_safe(result)


def fixture(name: str) -> bytes:
    raw = (FIXTURES / name).read_bytes()
    if name.endswith(".hex"):
        return bytes.fromhex(raw.decode())
    return raw.replace(b"F36_EXPAND_TO_1048577_ASCII_BYTES", b"x" * 1048577)


def request(
    prompt: str = "Assignment.\n",
    *,
    model: str = "example/model",
    parameters: dict[str, Any] | None = None,
) -> ModelRequest:
    config = ModelConfiguration(
        provider="openrouter",
        adapter="openrouter",
        requested_model=model,
        parameters={"output_token_limit": 300} if parameters is None else parameters,
        runtime_model=ObservedText(
            status=EvidenceStatus.UNAVAILABLE, reason="unverified"
        ),
    )
    return ModelRequest(
        assignment_text=prompt,
        prompt_bytes=prompt.encode(),
        prompt_sha256=sha256_hex(prompt.encode()),
        assignment_fingerprint="a" * 64,
        benchmark_fingerprint="b" * 64,
        configuration=config,
        configuration_fingerprint=config.configuration_fingerprint(),
    )


class CredentialDouble:
    """Structural source with redacted repr, no files and explicit call evidence."""

    def __init__(self, events: list[str], error: Exception | None = None) -> None:
        self.events = events
        self.error = error

    def load(self) -> AuthorizationSource:
        self.events.append("credential")
        if self.error is not None:
            raise self.error
        return self

    def authorization_header(self) -> tuple[str, bytes]:
        self.events.append("authorization")
        return "Authorization", b"Bearer " + SECRET

    def __repr__(self) -> str:
        return "<CredentialDouble redacted>"


class RecordingTransport(ScriptedTransport):
    def __init__(self, events: list[str], *outcomes: ScriptedOutcome) -> None:
        super().__init__(
            [
                ScriptStep(
                    expect=ExpectedRequest(
                        method="POST",
                        host="openrouter.ai",
                        port=443,
                        path="/api/v1/chat/completions",
                    ),
                    outcome=outcome,
                )
                for outcome in outcomes
            ]
        )
        self.events = events

    def send(
        self, request: TransportRequest, *, authorization: AuthorizationSource | None
    ) -> TransportOutcome:
        self.events.append("send")
        assert authorization is not None
        # Snapshot is ephemeral, not the original potentially stateful source.
        assert isinstance(authorization, BearerCredential)
        assert authorization.contains_secret(SECRET)
        return super().send(request, authorization=authorization)


def setup(
    *outcomes: ScriptedOutcome, **kwargs: Any
) -> tuple[OpenRouterAdapter, RecordingTransport, CredentialDouble, list[str]]:
    events: list[str] = []
    transport = RecordingTransport(events, *outcomes)
    credential = CredentialDouble(events)
    options: dict[str, Any] = {
        "transport": transport,
        "credential_source": credential.load,
        "monotonic_clock": SteppingMonotonicClock(),
        "wall_clock": FixedStepWallClock(),
        "id_generator": SequentialIds("openrouter"),
        "approved_models": frozenset({"example/model"}),
    }
    options.update(kwargs)
    return OpenRouterAdapter(**options), transport, credential, events


def completed(name: str = "F01.json", **kwargs: Any) -> ScriptedOutcome:
    options: dict[str, Any] = {"status": 200, "body": fixture(name)}
    options.update(kwargs)
    return ScriptedOutcome(**options)


def assert_safe(result: AdapterResult) -> None:
    assert SECRET not in result.exchange_record
    assert SECRET.decode() not in repr(result)
    record = load_exchange(result.exchange_record)
    assert dump_exchange(record) == result.exchange_record
    assert SECRET.decode() not in repr(record)
    # Inspect decoded Base64 bodies too, not just serialized record bytes.
    assert SECRET not in record.request.body
    assert record.response.body is None or SECRET not in record.response.body
    assert all(h.name.lower() != "authorization" for h in record.request.headers)
    assert len(result.exchange_record) <= 16777216
    assert result.runtime_model().status is EvidenceStatus.UNAVAILABLE
    assert result.exchange_sha256 in (result.runtime_model().reason or "")


def test_order_success_identity_accounting_and_runtime() -> None:
    adapter, transport, _, events = setup(completed())
    result = adapter.invoke(request())
    assert events == ["credential", "authorization", "send"]
    assert len(transport.logs) == 1
    assert transport.remaining == 0
    assert result.response is not None
    assert result.response.classification is Classification.COMPLETED
    assert result.response.answer == "answer"
    assert result.tokens.input.value == 10
    assert result.tokens.output.value == 4
    assert result.cost.actual.value == Decimal("0.125")
    assert result.identity.reported_model == "example/model"
    assert result.identity.reported_provider == "Example Provider"
    assert result.elapsed.status is MeasurementStatus.UNAVAILABLE
    assert result.timing.source is TimingSource.SIMULATED
    assert (
        ExchangeFinding.SIMULATED_TIMING
        in load_exchange(result.exchange_record).findings
    )
    assert_safe(result)


@pytest.mark.parametrize(
    "name,classification",
    [
        *((f"F{i:02}.json", Classification.COMPLETED) for i in range(1, 8)),
        ("F08.json", Classification.EMPTY_ANSWER),
        ("F09.json", Classification.OUTPUT_LIMITED),
        ("F10.json", Classification.OUTPUT_LIMITED),
        ("F11.json", Classification.FILTERED),
        ("F12.json", Classification.REFUSAL),
        ("F14.json", Classification.UNEXPECTED_TOOL_CALLS),
        ("F22.json", Classification.INDETERMINATE),
        *((f"F{i}.json", Classification.COMPLETED) for i in (25, 26, 27, 36)),
    ],
)
def test_response_fixtures_end_to_end(
    name: str, classification: Classification
) -> None:
    adapter, transport, _, _ = setup(completed(name))
    result = adapter.invoke(request())
    assert result.response is not None
    assert result.response.classification is classification
    if name == "F36.json":
        assert result.response.answer is None
        assert not result.response.answer_complete
        assert (
            ExchangeFinding.ANSWER_TOO_LARGE
            in load_exchange(result.exchange_record).findings
        )
    assert len(transport.logs) == 1
    assert_safe(result)


@pytest.mark.parametrize(
    "name,status,category",
    [
        ("F15.json", 401, FailureCategory.AUTH_FAILED),
        ("F16-credit.json", 402, FailureCategory.CREDIT_LIMIT),
        ("F16-in-flight.json", 402, FailureCategory.CREDIT_LIMIT),
        ("F17.json", 403, FailureCategory.BUDGET_LIMIT),
        ("F18.json", 429, FailureCategory.RATE_LIMITED),
        *(
            ("F19.json", status, FailureCategory.PROVIDER_UNAVAILABLE)
            for status in (502, 503, 529)
        ),
        ("F20.json", 200, FailureCategory.PROVIDER_ERROR),
        ("F21.json", 200, FailureCategory.PROVIDER_ERROR),
        *(
            (name, 200, FailureCategory.PROTOCOL_ERROR)
            for name in (
                "F23-malformed.raw",
                "F23-nan.raw",
                "F23-duplicate.raw",
                "F23-invalid-utf8.hex",
                "F24-empty.json",
                "F24-two.json",
                "F24-type.json",
            )
        ),
    ],
)
def test_failure_response_fixtures(
    name: str, status: int, category: FailureCategory
) -> None:
    adapter, transport, _, _ = setup(completed(name, status=status))
    result = adapter.invoke(request())
    assert result.failure is not None
    assert result.failure.category is category
    assert result.failure.http_status == status
    assert result.failure.charge_status is ChargeStatus.UNKNOWN
    assert len(transport.logs) == 1
    assert_safe(result)


def test_403_refusal_and_frozen_alias() -> None:
    adapter, _, _, _ = setup(completed("F13.json", status=403))
    result = adapter.invoke(request())
    assert result.response is not None
    assert result.response.classification is Classification.REFUSAL
    assert_safe(result)
    adapter, _, _, _ = setup(
        completed("F07.json"),
        aliases={"example/model": frozenset({"example/model-v1"})},
    )
    result = adapter.invoke(request())
    assert result.identity.match.value == "recognized_alias"
    assert_safe(result)


def descriptor(data: dict[str, Any]) -> ScriptedOutcome:
    failure = None
    if "failure" in data:
        failure = TransportFailure(
            category=TransportFailureCategory(data["failure"]),
            phase=None if "phase" not in data else TransportPhase(data["phase"]),
            charge_status=ChargeStatus(data["charge_status"]),
        )
    return ScriptedOutcome(
        status=data.get("status"),
        headers=data.get("headers", ()),
        body=data.get("body", "").encode(),
        body_complete=data.get("body_complete", False),
        received_len=data.get("received_len", 0),
        failure=failure,
        send_state=RequestSendState(data["send_state"]),
    )


@pytest.mark.parametrize(
    "name,category,received",
    [
        ("F28-content-length.json", FailureCategory.RESPONSE_TOO_LARGE, 0),
        ("F28-chunk.json", FailureCategory.RESPONSE_TOO_LARGE, 4194305),
        ("F29.json", FailureCategory.INCOMPLETE_BODY, 11),
        ("F30.json", FailureCategory.UNSUPPORTED_ENCODING, 0),
    ],
)
def test_f28_f30_transport_failures(
    name: str, category: FailureCategory, received: int
) -> None:
    data = json.loads(fixture(name))
    adapter, transport, _, _ = setup(descriptor(data))
    result = adapter.invoke(request())
    assert result.failure is not None
    assert result.failure.category is category
    assert result.failure.charge_status is ChargeStatus.UNKNOWN
    record = load_exchange(result.exchange_record)
    assert record.response.fidelity is Fidelity.TRUNCATED
    assert record.response.received_len == received
    assert record.response.body == data["body"].encode()
    assert ExchangeFinding.RESPONSE_BODY_TRUNCATED in record.findings
    assert result.response is None
    assert len(transport.logs) == 1
    assert_safe(result)


@pytest.mark.parametrize("status", [301, 307])
def test_f31_redirect_never_followed(status: int) -> None:
    data = json.loads(fixture("F31.json"))
    data["status"] = status
    adapter, transport, _, _ = setup(descriptor(data))
    result = adapter.invoke(request())
    assert result.failure is not None
    assert result.failure.category is FailureCategory.UNEXPECTED_REDIRECT
    assert len(transport.logs) == 1
    assert load_exchange(result.exchange_record).response.headers == ()
    assert b"unapproved.invalid" not in result.exchange_record
    assert_safe(result)


@pytest.mark.parametrize(
    "index,category,charge",
    [
        (0, FailureCategory.DNS_FAILURE, ChargeStatus.NOT_SENT),
        (1, FailureCategory.CONNECT_FAILURE, ChargeStatus.NOT_SENT),
        (2, FailureCategory.TLS_FAILURE, ChargeStatus.NOT_SENT),
        (3, FailureCategory.INACTIVITY_TIMEOUT, ChargeStatus.UNKNOWN),
        (4, FailureCategory.INACTIVITY_TIMEOUT, ChargeStatus.UNKNOWN),
        (5, FailureCategory.DEADLINE_EXCEEDED, ChargeStatus.UNKNOWN),
    ],
)
def test_f32_stalls_and_charge(
    index: int, category: FailureCategory, charge: ChargeStatus
) -> None:
    data = json.loads(fixture("F32.json"))[index]
    adapter, transport, _, _ = setup(descriptor(data))
    result = adapter.invoke(request())
    assert result.failure is not None
    assert result.failure.category is category
    assert result.failure.charge_status is charge
    record = load_exchange(result.exchange_record)
    assert record.response.status is None
    assert record.response.received_len == 0
    assert record.response.fidelity is Fidelity.ABSENT
    assert len(transport.logs) == 1
    assert_safe(result)


@pytest.mark.parametrize("category", list(TransportFailureCategory))
@pytest.mark.parametrize(
    "state,charge",
    [
        (RequestSendState.NOT_SENT, ChargeStatus.NOT_SENT),
        (RequestSendState.UNCERTAIN, ChargeStatus.UNKNOWN),
        (RequestSendState.SENT, ChargeStatus.UNKNOWN),
    ],
)
def test_every_transport_category_and_all_send_states(
    category: TransportFailureCategory, state: RequestSendState, charge: ChargeStatus
) -> None:
    outcome = ScriptedOutcome(
        body_complete=False,
        send_state=state,
        failure=TransportFailure(category=category, charge_status=charge),
    )
    adapter, transport, _, _ = setup(outcome)
    result = adapter.invoke(request())
    assert result.failure is not None
    assert result.failure.category.value == category.value
    assert result.failure.charge_status is charge
    assert result.failure.charge_status is not ChargeStatus.REPORTED
    record = load_exchange(result.exchange_record)
    assert record.response.status is None
    assert record.response.received_len == 0
    assert record.response.fidelity is (
        Fidelity.WITHHELD
        if category is TransportFailureCategory.SECRET_EXPOSURE
        else Fidelity.ABSENT
    )
    assert len(transport.logs) == 1
    assert_safe(result)


@pytest.mark.parametrize(
    "name,status,headers",
    [
        ("F33.json", 200, ()),
        ("F34.json", 200, ()),
        ("F35-error.json", 401, ()),
        ("F35-header.json", 429, (("X-RateLimit-Remaining", SECRET.decode()),)),
    ],
)
def test_f33_f35_normalizer_withholding(
    name: str, status: int, headers: tuple[tuple[str, str], ...]
) -> None:
    outcome = completed(name, status=status, headers=headers)
    adapter, transport, _, _ = setup(outcome)
    result = adapter.invoke(request())
    assert result.failure is not None
    assert result.failure.category is FailureCategory.SECRET_EXPOSURE
    record = load_exchange(result.exchange_record)
    assert record.response.fidelity is Fidelity.WITHHELD
    assert record.response.body is None
    assert record.response.headers == ()
    assert record.response.received_len == len(fixture(name))
    assert ExchangeFinding.RESPONSE_BODY_WITHHELD in record.findings
    assert result.response is None
    assert len(transport.logs) == 1
    assert_safe(result)


def test_transport_secret_with_observed_length_and_partial_escaped_secret() -> None:
    for outcome in (
        ScriptedOutcome(
            status=200,
            body_complete=False,
            received_len=93,
            failure=TransportFailure(category=TransportFailureCategory.SECRET_EXPOSURE),
        ),
        ScriptedOutcome(
            status=200,
            body=fixture("F34.json"),
            body_complete=False,
            failure=TransportFailure(category=TransportFailureCategory.INCOMPLETE_BODY),
        ),
        ScriptedOutcome(
            status=200,
            body=b'{"x":"\\u0073ynthetic-only-token-0123456789",BROKEN}',
            body_complete=False,
            failure=TransportFailure(category=TransportFailureCategory.INCOMPLETE_BODY),
        ),
    ):
        adapter, transport, _, _ = setup(outcome)
        result = adapter.invoke(request())
        assert result.failure is not None
        assert result.failure.category is FailureCategory.SECRET_EXPOSURE
        record = load_exchange(result.exchange_record)
        assert record.response.received_len == (
            outcome.received_len or len(outcome.body)
        )
        assert record.response.body is None
        assert record.response.fidelity is Fidelity.WITHHELD
        assert len(transport.logs) == 1
        assert_safe(result)


@pytest.mark.parametrize(
    "error_type", [CredentialUnavailableError, CredentialFormatError]
)
def test_credential_failures_are_safe_not_sent(error_type: type[Exception]) -> None:
    adapter, transport, credential, events = setup()
    credential.error = error_type(SECRET.decode())
    result = adapter.invoke(request())
    assert result.failure is not None
    assert result.failure.category is FailureCategory.CREDENTIAL_UNAVAILABLE
    assert result.failure.charge_status is ChargeStatus.NOT_SENT
    assert events == ["credential"]
    assert len(transport.logs) == 0
    record = load_exchange(result.exchange_record)
    assert record.response.fidelity is Fidelity.ABSENT
    assert record.response.status is None
    assert result.elapsed.status is MeasurementStatus.MEASURED
    assert_safe(result)


@pytest.mark.parametrize(
    "name,header",
    [
        ("X-Invalid", b"Bearer " + SECRET),
        ("Authorization", b"Bearer short"),
        ("Authorization", b"bad header"),
    ],
)
def test_malformed_authorization_is_unavailable(name: str, header: bytes) -> None:
    class BadCredential:
        def authorization_header(self) -> tuple[str, bytes]:
            return name, header

    adapter, transport, _, _ = setup(credential_source=BadCredential())
    result = adapter.invoke(request())
    assert result.failure is not None
    assert result.failure.category is FailureCategory.CREDENTIAL_UNAVAILABLE
    assert transport.logs == ()
    assert_safe(result)


def test_recreated_credential_exception_class_is_still_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Existing test_credentials reloads that module to check inert imports.
    # Previously imported methods resolve NEW exception globals; catching stale
    # leaf-class identities would miss a malformed short token.
    class ReloadedFormatError(CredentialError):
        pass

    monkeypatch.setattr(credentials, "CredentialFormatError", ReloadedFormatError)

    class BadCredential:
        def authorization_header(self) -> tuple[str, bytes]:
            return "Authorization", b"Bearer short"

    adapter, transport, _, _ = setup(credential_source=BadCredential())
    result = adapter.invoke(request())
    assert result.failure is not None
    assert result.failure.category is FailureCategory.CREDENTIAL_UNAVAILABLE
    assert result.failure.charge_status is ChargeStatus.NOT_SENT
    assert not transport.logs
    assert_safe(result)


def test_source_object_and_stateful_source_snapshot() -> None:
    adapter, transport, credential, events = setup(completed())
    adapter._credential_source = credential
    result = adapter.invoke(request())
    assert events == ["authorization", "send"]
    assert len(transport.logs) == 1
    assert_safe(result)


@pytest.mark.parametrize(
    "error_type", [CredentialUnavailableError, CredentialFormatError]
)
def test_credential_accessor_failure_not_sent(error_type: type[Exception]) -> None:
    class FailedAccessor:
        def authorization_header(self) -> tuple[str, bytes]:
            raise error_type(SECRET.decode())

    adapter, transport, _, _ = setup(credential_source=FailedAccessor())
    result = adapter.invoke(request())
    assert result.failure is not None
    assert result.failure.category is FailureCategory.CREDENTIAL_UNAVAILABLE
    assert result.failure.charge_status is ChargeStatus.NOT_SENT
    assert not transport.logs
    assert_safe(result)


def test_injected_dependency_order(monkeypatch: pytest.MonkeyPatch) -> None:
    adapter, _, _, events = setup(completed())
    monotonic = SteppingMonotonicClock()
    wall = FixedStepWallClock()

    def mono() -> int:
        events.append("monotonic")
        return monotonic()

    def utc() -> datetime:
        events.append("wall")
        return wall()

    def identifier() -> str:
        events.append("id")
        return "ordered-1"

    original = module.normalize_response

    def normalize(**kwargs: Any) -> Any:
        events.append("normalize")
        return original(**kwargs)

    monkeypatch.setattr(module, "normalize_response", normalize)
    adapter._monotonic, adapter._wall, adapter._ids = mono, utc, identifier
    result = adapter.invoke(request())
    assert events == [
        "monotonic",
        "wall",
        "credential",
        "authorization",
        "monotonic",
        "send",
        "monotonic",
        "wall",
        "normalize",
        "id",
    ]
    assert_safe(result)


def assert_exception_safe(error: BaseException) -> None:
    for value in (str(error), repr(error), repr(error.args)):
        assert SECRET.decode() not in value
    assert error.__cause__ is None
    assert error.__context__ is None


@pytest.mark.parametrize("which", ["prompt", "model", "provider-slug", "header"])
def test_outgoing_secret_refused_before_send(
    which: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    invocation = request(
        prompt="Prompt: " + SECRET.decode() if which == "prompt" else "Assignment"
    )
    marker = SECRET.decode()
    options: dict[str, Any] = {}
    if which == "model":
        invocation = request(model="example/" + marker)
        options["approved_models"] = frozenset({"example/" + marker})
    if which == "provider-slug":
        invocation = request(
            parameters={"output_token_limit": 16, "provider": {"only": [marker]}}
        )
    if which == "header":
        monkeypatch.setattr(
            module, "build_request_headers", lambda: (("X-Test", marker),)
        )
    adapter, transport, _, events = setup(**options)
    with pytest.raises(ConfigurationRejectedError) as error:
        adapter.invoke(invocation)
    assert_exception_safe(error.value)
    assert events == ["credential", "authorization"]
    assert len(transport.logs) == 0


def test_outgoing_secret_refusal_has_no_ambient_context() -> None:
    adapter, transport, _, events = setup()
    try:
        raise ValueError(SECRET.decode())
    except ValueError:
        with pytest.raises(ConfigurationRejectedError) as error:
            adapter.invoke(request(prompt=SECRET.decode()))
    assert_exception_safe(error.value)
    assert events == ["credential", "authorization"]
    assert not transport.logs


@pytest.mark.parametrize("index", [0, 1, 2])
def test_f38_rejects_before_all_dependencies(index: int) -> None:
    data = json.loads(fixture("F38.json"))[index]
    invocation = request(
        model=data.get("model", "example/model"), parameters=data.get("parameters")
    )

    def forbidden() -> Any:
        raise AssertionError("dependency must not be consulted")

    adapter, transport, _, events = setup(
        monotonic_clock=forbidden,
        wall_clock=forbidden,
        id_generator=forbidden,
        credential_source=forbidden,
    )
    with pytest.raises(ConfigurationRejectedError) as error:
        adapter.invoke(invocation)
    assert_exception_safe(error.value)
    assert error.value.category is FailureCategory.CONFIGURATION_REJECTED
    assert events == []
    assert not transport.logs


def test_request_oversize_before_dependencies() -> None:
    def forbidden() -> Any:
        raise AssertionError("dependency must not be consulted")

    adapter, transport, _, _ = setup(
        monotonic_clock=forbidden, credential_source=forbidden
    )
    with pytest.raises(RequestTooLargeError) as error:
        adapter.invoke(request(prompt="x" * 1048577))
    assert_exception_safe(error.value)
    assert error.value.category is FailureCategory.REQUEST_TOO_LARGE
    assert not transport.logs


@pytest.mark.parametrize(
    "location",
    [
        "credential",
        "authorization",
        "send",
        "monotonic",
        "wall",
        "id",
        "normalize",
        "build",
        "dump",
    ],
)
def test_injected_exception_never_leaks_or_retries(
    location: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def leaking(*args: Any, **kwargs: Any) -> Any:
        try:
            raise ValueError(SECRET.decode())
        except ValueError as cause:
            raise RuntimeError(SECRET.decode()) from cause

    adapter, transport, credential, _ = setup(completed())
    if location == "credential":
        adapter._credential_source = leaking
    elif location == "authorization":
        monkeypatch.setattr(credential, "authorization_header", leaking)
    elif location == "send":
        monkeypatch.setattr(transport, "send", leaking)
    elif location in ("monotonic", "wall", "id"):
        setattr(
            adapter,
            {"monotonic": "_monotonic", "wall": "_wall", "id": "_ids"}[location],
            leaking,
        )
    else:
        monkeypatch.setattr(
            module,
            {
                "normalize": "normalize_response",
                "build": "build_exchange",
                "dump": "dump_exchange",
            }[location],
            leaking,
        )
    with pytest.raises(RecordError) as error:
        adapter.invoke(request())
    assert_exception_safe(error.value)
    assert len(transport.logs) <= 1


def test_ambient_exception_context_removed() -> None:
    adapter, _, _, _ = setup()
    try:
        raise ValueError(SECRET.decode())
    except ValueError:
        with pytest.raises(RecordError) as error:
            adapter.invoke(request(parameters={"output_token_limit": 15}))
    assert_exception_safe(error.value)


@pytest.mark.parametrize("kind", [KeyboardInterrupt, SystemExit, GeneratorExit])
def test_cancellation_retains_kind_without_secret_context(
    kind: type[BaseException],
) -> None:
    def cancel() -> Any:
        raise kind(SECRET.decode())

    adapter, transport, _, _ = setup(credential_source=cancel)
    with pytest.raises(kind) as error:
        adapter.invoke(request())
    assert_exception_safe(error.value)
    assert not transport.logs


def test_ca_observation_on_transport_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    outcome = ScriptedOutcome(
        body_complete=False,
        send_state=RequestSendState.NOT_SENT,
        failure=TransportFailure(
            category=TransportFailureCategory.TLS_FAILURE,
            charge_status=ChargeStatus.NOT_SENT,
        ),
    )
    adapter, transport, _, _ = setup(outcome)
    original = transport.send

    def ca(
        request: TransportRequest, *, authorization: AuthorizationSource | None
    ) -> TransportOutcome:
        return dataclasses.replace(
            original(request, authorization=authorization),
            findings=(ExchangeFinding.CA_ENVIRONMENT_OVERRIDE,),
        )

    monkeypatch.setattr(transport, "send", ca)
    result = adapter.invoke(request())
    assert (
        ExchangeFinding.CA_ENVIRONMENT_OVERRIDE
        in load_exchange(result.exchange_record).findings
    )
    assert result.failure is not None
    assert result.failure.charge_status is ChargeStatus.NOT_SENT
    assert_safe(result)


def test_final_serialized_scan_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    original = dump_exchange

    def unsafe(record: Any) -> bytes:
        return original(record) + SECRET

    monkeypatch.setattr(module, "dump_exchange", unsafe)
    adapter, transport, _, _ = setup(completed())
    with pytest.raises(RecordError) as error:
        adapter.invoke(request())
    assert_exception_safe(error.value)
    assert len(transport.logs) == 1


def test_final_record_metadata_scan_fails_closed() -> None:
    adapter, transport, _, _ = setup(completed(), id_generator=lambda: SECRET.decode())
    with pytest.raises(RecordError) as error:
        adapter.invoke(request())
    assert_exception_safe(error.value)
    assert len(transport.logs) == 1


def test_determinism_with_injected_clocks_and_ids() -> None:
    outputs = []
    for _ in range(2):
        adapter, transport, _, _ = setup(completed(total_elapsed_ns=12345))
        result = adapter.invoke(request())
        assert result.timing.elapsed_ns == 12345
        assert len(transport.logs) == 1
        assert_safe(result)
        outputs.append(result.exchange_record)
    assert outputs[0] == outputs[1]


def test_measured_timing_ca_observation_and_backward_wall(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    adapter, transport, _, _ = setup(completed())
    original = transport.send

    def measured(
        request: TransportRequest, *, authorization: AuthorizationSource | None
    ) -> TransportOutcome:
        outcome = original(request, authorization=authorization)
        return dataclasses.replace(
            outcome,
            findings=(ExchangeFinding.CA_ENVIRONMENT_OVERRIDE,),
            timing=TransportTiming(
                source=TimingSource.MEASURED,
                started_at=datetime(2026, 1, 1, tzinfo=UTC),
                finished_at=datetime(2026, 1, 1, tzinfo=UTC),
                elapsed_ns=100,
                phases=((TransportPhase.DNS, 10), (TransportPhase.BODY_COMPLETE, 100)),
            ),
        )

    monkeypatch.setattr(transport, "send", measured)
    wall = iter([datetime(2026, 1, 2, tzinfo=UTC), datetime(2026, 1, 1, tzinfo=UTC)])
    adapter._wall = lambda: next(wall)
    result = adapter.invoke(request())
    assert result.elapsed.status is MeasurementStatus.MEASURED
    assert result.elapsed.value == 2000000
    assert result.finished_at < result.started_at
    assert result.timing.phases == (
        (TransportPhase.DNS, 1000010),
        (TransportPhase.BODY_COMPLETE, 1000100),
    )
    record = load_exchange(result.exchange_record)
    assert ExchangeFinding.CA_ENVIRONMENT_OVERRIDE in record.findings
    assert ExchangeFinding.SIMULATED_TIMING not in record.findings
    assert_safe(result)


def maximal_request_and_response(routing_heavy: bool) -> tuple[ModelRequest, bytes]:
    sizes = json.loads(fixture("F37.json"))
    adapter, _, _, _ = setup()
    if routing_heavy:
        parameters = {"output_token_limit": 300, "provider": {"only": ["a"]}}
        base_size = len(
            adapter.prepare_request(
                request(prompt="x", parameters=parameters)
            ).request.body
        )
        parameters["provider"] = {
            "only": ["a" * (sizes["request_bytes"] - base_size + 1)]
        }
        invocation = request(prompt="x", parameters=parameters)
    else:
        empty_size = len(adapter.prepare_request(request(prompt="x")).request.body) - 1
        invocation = request(prompt="x" * (sizes["request_bytes"] - empty_size))

    # Maximize escaped answer bytes while keeping the whole response <=4 MiB:
    # C0 characters need six JSON bytes, ordinary bytes need one. The answer
    # uses the full 1 MiB UTF-8 allowance, and all remaining body bytes are padding.
    def body(content: str, padding: str = "") -> bytes:
        return json.dumps(
            {
                "object": "chat.completion",
                "created": 1,
                "model": "example/model",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content},
                    }
                ],
                "padding": padding,
            },
            separators=(",", ":"),
        ).encode()

    overhead = len(body(""))
    escaped = (sizes["response_bytes"] - overhead - sizes["answer_utf8_bytes"]) // 5
    answer = "\x01" * escaped + "x" * (sizes["answer_utf8_bytes"] - escaped)
    raw = body(answer)
    raw = body(answer, "p" * (sizes["response_bytes"] - len(raw)))
    return invocation, raw


@pytest.mark.parametrize("routing_heavy", [False, True])
def test_f37_maximal_actual_a5_payload(routing_heavy: bool) -> None:
    invocation, raw = maximal_request_and_response(routing_heavy)
    assert len(raw) == 4194304
    adapter, transport, _, _ = setup(ScriptedOutcome(status=200, body=raw))
    assert len(adapter.prepare_request(invocation).request.body) == 1048576
    result = adapter.invoke(invocation)
    assert result.response is not None
    assert result.response.classification is Classification.COMPLETED
    assert result.response.answer is not None
    assert len(result.response.answer.encode()) == 1048576
    assert result.response.answer_complete
    # The independently bounded request+response+escaped-answer budget is
    # actually serialized, not estimated or tested with a lowered answer cap.
    assert 11000000 < len(result.exchange_record) <= 16777216
    if routing_heavy:
        assert len(result.exchange_record) > 13000000
    assert len(transport.logs) == 1
    assert_safe(result)


def test_existing_record_limit_enforced_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = build_exchange

    def smaller(**kwargs: Any) -> Any:
        return original(**kwargs, max_record_bytes=100)

    monkeypatch.setattr(module, "build_exchange", smaller)
    adapter, transport, _, _ = setup(completed())
    with pytest.raises(RecordError) as error:
        adapter.invoke(request())
    assert_exception_safe(error.value)
    assert len(transport.logs) == 1
