"""Independent synthetic checks derived from the approved M2 provider contract."""

import hashlib
import json
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

from model_benchmarks.adapter import (
    AuthorizationSource,
    ChargeStatus,
    ExchangeFinding,
    FailureCategory,
    Fidelity,
    IdentityMatch,
    ModelRequest,
    RequestSendState,
    TimingSource,
    TransportFailure,
    TransportFailureCategory,
    TransportOutcome,
    TransportRequest,
)
from model_benchmarks.exchange import dump_exchange, load_exchange
from model_benchmarks.openrouter import (
    OpenRouterAdapter,
    build_request_headers,
    normalize_response,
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

MODEL = "example/model"
SECRET = b"sk-or-v1-0123456789abcdefABCDEF0123456789"


class SyntheticCredential:
    def authorization_header(self) -> tuple[str, bytes]:
        return "Authorization", b"Bearer " + SECRET


class InvalidCredential:
    def authorization_header(self) -> tuple[str, bytes]:
        return "Authorization", b"Bearer invalid"


class SlashCredential:
    def authorization_header(self) -> tuple[str, bytes]:
        return "Authorization", b"Bearer synthetic/token-with-slash-1234567890"


def configuration(
    parameters: dict[str, object], model: str = MODEL
) -> ModelConfiguration:
    return ModelConfiguration(
        provider="openrouter",
        adapter="openrouter",
        requested_model=model,
        parameters=parameters,
        runtime_model=ObservedText(
            status=EvidenceStatus.UNAVAILABLE, reason="not verified"
        ),
    )


def request(
    parameters: dict[str, object] | None = None, prompt: str = "Solve it."
) -> ModelRequest:
    config = configuration(
        parameters if parameters is not None else {"output_token_limit": 32}
    )
    raw = prompt.encode()
    return ModelRequest(
        assignment_text=prompt,
        prompt_bytes=raw,
        prompt_sha256=hashlib.sha256(raw).hexdigest(),
        assignment_fingerprint="a" * 64,
        benchmark_fingerprint="b" * 64,
        configuration=config,
        configuration_fingerprint=config.configuration_fingerprint(),
    )


def script(outcome: ScriptedOutcome) -> ScriptedTransport:
    return ScriptedTransport(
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
        ]
    )


def adapter(
    transport: ScriptedTransport,
    credential: Any = None,
    aliases: dict[str, frozenset[str]] | None = None,
) -> OpenRouterAdapter:
    return OpenRouterAdapter(
        transport=transport,
        credential_source=credential or SyntheticCredential(),
        monotonic_clock=SteppingMonotonicClock(),
        wall_clock=FixedStepWallClock(),
        id_generator=SequentialIds("independent"),
        approved_models=frozenset({MODEL}),
        aliases=aliases,
    )


def payload(
    content: object = "answer", finish: object = "stop", **extra: object
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "id": "gen_123",
        "object": "chat.completion",
        "created": 123,
        "model": MODEL,
        "provider": "Example Provider",
        "choices": [
            {
                "index": 0,
                "finish_reason": finish,
                "message": {"role": "assistant", "content": content},
            }
        ],
    }
    result.update(extra)
    return result


def raw(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=True, separators=(",", ":")).encode()


def norm(
    body: bytes,
    status: int = 200,
    headers: tuple[tuple[str, str], ...] = (),
    complete: bool = True,
    aliases: dict[str, frozenset[str]] | None = None,
) -> Any:
    return normalize_response(
        status=status,
        headers=headers,
        body=body,
        body_complete=complete,
        requested_model=MODEL,
        output_token_limit=32,
        known_secret=SECRET,
        aliases=aliases,
    )


def classify(value: Any) -> str:
    if value.failure is not None:
        return str(value.failure.category)
    assert value.normalized is not None
    return str(value.normalized.classification)


def test_request_golden_and_headers() -> None:
    params: dict[str, object] = {
        "output_token_limit": 32,
        "temperature": 0.5,
        "top_p": 1,
        "seed": 42,
        "reasoning": {"effort": "high"},
        "provider": {"only": ["sample-provider"], "allow_fallbacks": False},
    }
    prepared = adapter(script(ScriptedOutcome(status=200, body=b"{}"))).prepare_request(
        request(params, "Write λ.")
    )
    assert prepared.request.body == (
        b'{"max_completion_tokens":32,"messages":[{"content":"Write '
        b'\xce\xbb.","role":"user"}],"model":"example/model","provider":'
        b'{"allow_fallbacks":false,"data_collection":"deny","only":["sample-provider"],'
        b'"require_parameters":true,"zdr":true},"reasoning":{"effort":"high",'
        b'"exclude":false},"seed":42,"stream":false,"temperature":0.5,"top_p":1}'
    )
    headers = dict(build_request_headers())
    assert set(headers) == {
        "Content-Type",
        "Accept",
        "Accept-Encoding",
        "Connection",
        "User-Agent",
        "X-OpenRouter-Metadata",
    }
    assert headers["X-OpenRouter-Metadata"] == "enabled"
    assert all(h.name.lower() != "authorization" for h in prepared.request.headers)
    assert dict((h.name, h.value) for h in prepared.request.headers)[
        "Content-Length"
    ] == str(len(prepared.request.body))


@pytest.mark.parametrize(
    "key",
    [
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "deferred_tools",
        "stop_server_tools_when",
        "plugins",
        "models",
        "route",
        "response_format",
        "prediction",
        "logprobs",
        "top_logprobs",
        "logit_bias",
        "modalities",
        "image_config",
        "stream",
        "stream_options",
        "debug",
        "trace",
        "cache_control",
        "prompt_cache_key",
        "prompt_cache_options",
        "session_id",
        "user",
        "metadata",
        "service_tier",
        "options",
        "tee",
        "max_tokens",
        "max_output_tokens",
        "reasoning_effort",
        "include_reasoning",
        "usage",
        "top_k",
        "min_p",
        "top_a",
        "frequency_penalty",
        "presence_penalty",
        "repetition_penalty",
        "stop",
    ],
)
def test_prohibited_top_level(key: str) -> None:
    params: dict[str, object] = {"output_token_limit": 32, key: None}
    transport = script(ScriptedOutcome(status=200, body=b"{}"))
    called: list[bool] = []

    def source() -> SyntheticCredential:
        called.append(True)
        return SyntheticCredential()

    with pytest.raises(ValueError):
        adapter(transport, source).invoke(request(params))
    assert not called and not transport.logs


@pytest.mark.parametrize(
    "section,key",
    [
        ("provider", k)
        for k in [
            "quantizations",
            "sort",
            "max_price",
            "preferred_min_throughput",
            "preferred_max_latency",
            "enforce_distillable_text",
        ]
    ]
    + [("reasoning", k) for k in ["enabled", "mode", "context", "summary"]],
)
def test_prohibited_nested(section: str, key: str) -> None:
    params: dict[str, object] = {"output_token_limit": 32, section: {key: True}}
    with pytest.raises(ValueError):
        adapter(script(ScriptedOutcome(status=200, body=b"{}"))).prepare_request(
            request(params)
        )


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"output_token_limit": True},
        {"output_token_limit": 15},
        {"output_token_limit": 32769},
        {"output_token_limit": 32, "reasoning": {"effort": "high", "max_tokens": 1}},
        {"output_token_limit": 32, "reasoning": {"max_tokens": 0}},
        {"output_token_limit": 32, "reasoning": {"max_tokens": 32}},
        {"output_token_limit": 32, "reasoning": {"effort": "invalid"}},
        {"output_token_limit": 32, "reasoning": {"effort": "none", "exclude": True}},
        {"output_token_limit": 32, "provider": {"require_parameters": False}},
        {"output_token_limit": 32, "provider": {"data_collection": "maybe"}},
        {"output_token_limit": 32, "provider": {"only": ["a"], "ignore": ["a"]}},
        {"output_token_limit": 32, "provider": {"only": ["a", "a"]}},
        {"output_token_limit": 32, "top_p": 0},
        {"output_token_limit": 32, "temperature": 2.1},
        {"output_token_limit": 32, "seed": True},
    ],
)
def test_invalid_settings(params: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        adapter(script(ScriptedOutcome(status=200, body=b"{}"))).prepare_request(
            request(params)
        )


@pytest.mark.parametrize("limit", [16, 32768])
def test_limit_boundaries(limit: int) -> None:
    prepared = adapter(script(ScriptedOutcome(status=200, body=b"{}"))).prepare_request(
        request({"output_token_limit": limit})
    )
    assert json.loads(prepared.request.body)["max_completion_tokens"] == limit


@pytest.mark.parametrize(
    "model",
    [
        "openrouter/auto",
        "openrouter/auto-code",
        "openrouter/free",
        "openrouter/pareto-code",
        "openrouter/fusion",
        "nvidia/switchyard",
        "typesafe/jev-router",
        "example/model:free",
        "example/model~alias",
        "Example/model",
    ],
)
def test_model_guard(model: str) -> None:
    with pytest.raises(ValueError):
        OpenRouterAdapter(
            transport=script(ScriptedOutcome(status=200, body=b"{}")),
            credential_source=SyntheticCredential(),
            monotonic_clock=SteppingMonotonicClock(),
            wall_clock=FixedStepWallClock(),
            id_generator=SequentialIds("x"),
            approved_models=frozenset({model}),
        )


def test_request_size_boundary() -> None:
    instance = adapter(script(ScriptedOutcome(status=200, body=b"{}")))
    base = len(instance.prepare_request(request(prompt="x")).request.body) - 1
    assert (
        len(
            instance.prepare_request(
                request(prompt="x" * (1048576 - base))
            ).request.body
        )
        == 1048576
    )
    with pytest.raises(ValueError):
        instance.prepare_request(request(prompt="x" * (1048577 - base)))


@pytest.mark.parametrize(
    "body,expected",
    [
        (b'{"error":1,"error":2}', "protocol_error"),
        (raw({"error": {}, "choices": []}), "provider_error"),
        (raw({"choices": []}), "protocol_error"),
        (
            raw({"choices": [{"finish_reason": "error", "message": 3}]}),
            "provider_error",
        ),
        (raw(payload(content=123, finish="tool_calls")), "protocol_error"),
        (raw(payload(finish="tool_calls")), "unexpected_tool_calls"),
        (raw(payload(finish="content_filter")), "filtered"),
        (raw(payload(finish="length")), "output_limited"),
        (raw(payload(content="  ", finish="stop")), "empty_answer"),
        (raw(payload()), "completed"),
        (raw(payload(finish="other")), "indeterminate"),
    ],
)
def test_precedence_basics(body: bytes, expected: str) -> None:
    assert classify(norm(body)) == expected


def test_tool_refusal_filter_precedence() -> None:
    value = payload(finish="content_filter")
    value["choices"][0]["message"].update({"tool_calls": [{}], "refusal": "no"})
    assert classify(norm(raw(value))) == "unexpected_tool_calls"
    value["choices"][0]["message"]["tool_calls"] = []
    assert classify(norm(raw(value))) == "refusal"


@pytest.mark.parametrize(
    "status,expected",
    [
        (100, "protocol_error"),
        (301, "unexpected_redirect"),
        (400, "request_rejected"),
        (401, "auth_failed"),
        (402, "credit_limit"),
        (403, "permission_denied"),
        (404, "not_found_or_no_route"),
        (408, "upstream_timeout"),
        (413, "request_rejected"),
        (422, "request_rejected"),
        (429, "rate_limited"),
        (500, "server_error"),
        (502, "provider_unavailable"),
        (503, "provider_unavailable"),
        (524, "upstream_timeout"),
        (529, "provider_unavailable"),
    ],
)
def test_http_table(status: int, expected: str) -> None:
    assert (
        classify(
            norm(
                raw({"error": {"message": "refusal content_policy_violation"}}), status
            )
        )
        == expected
    )


@pytest.mark.parametrize(
    "metadata,expected",
    [
        ({"error_type": "refusal"}, "refusal"),
        ({"error_type": "content_policy_violation"}, "filtered"),
        (
            {"limit_source": "openrouter_in_flight_budget", "error_type": "refusal"},
            "budget_limit",
        ),
    ],
)
def test_403_structured(metadata: dict[str, str], expected: str) -> None:
    assert classify(norm(raw({"error": {"metadata": metadata}}), 403)) == expected


@pytest.mark.parametrize(
    "text,expected",
    [
        ("0.1234567890123456789012345", Decimal("0.1234567890123456789012345")),
        ("0", Decimal(0)),
        ("2", Decimal(2)),
        ("-1", None),
        ('"0.5"', None),
    ],
)
def test_cost_exact(text: str, expected: Decimal | None) -> None:
    body = raw(payload()).replace(
        b'"choices":', ('"usage":{"cost":' + text + '},"choices":').encode()
    )
    result = norm(body)
    assert result.cost.actual.value == expected
    assert result.cost.actual.status == (
        MeasurementStatus.REPORTED
        if expected is not None
        else MeasurementStatus.UNAVAILABLE
    )
    assert result.cost.estimated.status is MeasurementStatus.UNAVAILABLE


def test_byok_and_token_subsets() -> None:
    usage = {
        "cost": 2,
        "is_byok": True,
        "prompt_tokens": 10,
        "completion_tokens": 33,
        "total_tokens": 44,
        "prompt_tokens_details": {"cached_tokens": 11},
        "completion_tokens_details": {"reasoning_tokens": 5},
    }
    result = norm(raw(payload(usage=usage)))
    assert result.cost.actual.value is None
    assert ExchangeFinding.COST_EXCLUDES_UPSTREAM in result.findings
    assert result.tokens.input.value == 10 and result.tokens.output.value == 33
    assert result.tokens.cached.value is None and result.tokens.reasoning.value == 5
    assert {
        ExchangeFinding.TOKEN_COUNT_ABOVE_LIMIT,
        ExchangeFinding.TOKEN_TOTAL_MISMATCH,
    } <= set(result.findings)


def test_oversized_numeric_token() -> None:
    body = raw(payload()).replace(
        b'"choices":', b'"usage":{"cost":0.' + b"1" * 160 + b'},"choices":'
    )
    assert classify(norm(body)) == "protocol_error"


@pytest.mark.parametrize(
    "model,aliases,match",
    [
        (MODEL, {}, IdentityMatch.EXACT),
        (
            "other/alias",
            {MODEL: frozenset({"other/alias"})},
            IdentityMatch.RECOGNIZED_ALIAS,
        ),
        ("other/model", {}, IdentityMatch.MISMATCH),
        (None, {}, IdentityMatch.UNAVAILABLE),
    ],
)
def test_identity(
    model: str | None, aliases: dict[str, frozenset[str]], match: IdentityMatch
) -> None:
    result = norm(raw(payload(model=model, id="invalid id!")), aliases=aliases)
    assert result.identity.match is match and result.identity.reported_model == model
    assert result.identity.generation_id is None
    if match is IdentityMatch.MISMATCH:
        assert classify(result) == "completed"


def secret_cases() -> list[tuple[bytes, int, tuple[tuple[str, str], ...]]]:
    secret = SECRET.decode()
    escaped = "\\u0073" + secret[1:]
    parts = [
        {"type": "text", "text": secret[:15]},
        {"type": "text", "text": secret[15:]},
    ]
    return [
        (raw(payload(**{secret: "value"})), 200, ()),
        (raw(payload(content=parts)), 200, ()),
        (raw(payload(content="marker")).replace(b"marker", escaped.encode()), 200, ()),
        (raw({"error": {"message": secret}}), 400, ()),
        (raw(payload()), 200, (("Date", secret),)),
        (raw(payload()), 200, (("X-Unretained", secret),)),
        (
            raw(payload()).replace(
                b'"content":"answer"',
                raw({"content": "answer", "reasoning": secret})[1:-1],
            ),
            200,
            (),
        ),
        (raw(payload(model=secret)), 200, ()),
        (raw(payload(provider=secret)), 200, ()),
        (raw(payload(id=secret)), 200, ()),
        (
            raw(payload(content="marker")).replace(
                b"marker", ("\\ud83d\\ude00" + escaped + "\\ud83d\\ude00").encode()
            ),
            200,
            (),
        ),
    ]


@pytest.mark.parametrize("body,status,headers", secret_cases())
def test_secret_withholding(
    body: bytes, status: int, headers: tuple[tuple[str, str], ...]
) -> None:
    transport = script(ScriptedOutcome(status=status, headers=headers, body=body))
    result = adapter(transport).invoke(request())
    record = load_exchange(result.exchange_record)
    assert (
        result.failure is not None
        and result.failure.category is FailureCategory.SECRET_EXPOSURE
    )
    assert result.response is None and record.response.fidelity is Fidelity.WITHHELD
    assert SECRET not in result.exchange_record and SECRET.decode() not in repr(result)
    assert SECRET.decode() not in repr(record)
    assert len(transport.logs) == 1


def test_outgoing_secret_refused() -> None:
    transport = script(ScriptedOutcome(status=200, body=b"{}"))
    with pytest.raises(ValueError) as caught:
        adapter(transport).invoke(request(prompt=SECRET.decode()))
    assert not transport.logs
    for item in (caught.value, caught.value.__cause__, caught.value.__context__):
        assert SECRET.decode() not in str(item)


def test_lookalike_answer_allowed() -> None:
    result = norm(raw(payload(content="sk-or-v1-not-the-known-secret")))
    assert classify(result) == "completed"
    assert not result.withhold_body


@pytest.mark.parametrize(
    "body",
    [
        b'{"content":"\\u0073' + SECRET[1:],
        b'{"content":"\\u0073' + SECRET[1:] + b" trailing",
    ],
)
def test_truncated_escaped_secret_withheld(body: bytes) -> None:
    transport = script(
        ScriptedOutcome(
            status=200,
            body=body,
            body_complete=False,
            failure=TransportFailure(category=TransportFailureCategory.INCOMPLETE_BODY),
        )
    )
    result = adapter(transport).invoke(request())
    record = load_exchange(result.exchange_record)
    assert (
        result.failure is not None
        and result.failure.category is FailureCategory.SECRET_EXPOSURE
    )
    assert record.response.fidelity is Fidelity.WITHHELD


@pytest.mark.parametrize("category", list(TransportFailureCategory))
@pytest.mark.parametrize("state", list(RequestSendState))
def test_transport_failure_and_charge(
    category: TransportFailureCategory, state: RequestSendState
) -> None:
    charge = (
        ChargeStatus.NOT_SENT
        if state is RequestSendState.NOT_SENT
        else ChargeStatus.UNKNOWN
    )
    outcome = ScriptedOutcome(
        body_complete=False,
        failure=TransportFailure(category=category, charge_status=charge),
        send_state=state,
    )
    transport = script(outcome)
    result = adapter(transport).invoke(request())
    assert (
        result.failure is not None and result.failure.category.value == category.value
    )
    assert result.failure.charge_status is charge
    assert len(transport.logs) == 1


def test_credential_failure_and_redirect() -> None:
    transport = script(ScriptedOutcome(status=200, body=b"{}"))
    result = adapter(transport, InvalidCredential()).invoke(request())
    assert (
        result.failure is not None
        and result.failure.category is FailureCategory.CREDENTIAL_UNAVAILABLE
    )
    assert not transport.logs
    transport = script(
        ScriptedOutcome(
            status=302, headers=(("Location", "https://example.invalid/"),), body=b"{}"
        )
    )
    result = adapter(transport).invoke(request())
    assert (
        result.failure is not None
        and result.failure.category is FailureCategory.UNEXPECTED_REDIRECT
    )
    assert (
        not load_exchange(result.exchange_record).response.headers
        and len(transport.logs) == 1
    )


@pytest.mark.parametrize(
    "answer", ["a" * 1048576, "a" * 1048577, "é" * 524288, "é" * 524288 + "x"]
)
def test_answer_size(answer: str) -> None:
    result = norm(raw(payload(content=answer)))
    assert result.normalized is not None
    if len(answer.encode()) <= 1048576:
        assert result.normalized.answer == answer
    else:
        assert (
            result.normalized.answer is None
            and ExchangeFinding.ANSWER_TOO_LARGE in result.findings
        )


def test_deterministic_roundtrip() -> None:
    outcome = ScriptedOutcome(status=200, body=raw(payload()))
    first = adapter(script(outcome)).invoke(request())
    second = adapter(script(outcome)).invoke(request())
    assert first.exchange_record == second.exchange_record
    assert dump_exchange(load_exchange(first.exchange_record)) == first.exchange_record
    assert first.timing.source is TimingSource.SIMULATED
    assert first.elapsed.status is MeasurementStatus.UNAVAILABLE


@pytest.mark.parametrize("invalid", [True, -1, 1000000001, "1", None])
def test_invalid_token_does_not_discard_answer(invalid: object) -> None:
    result = norm(raw(payload(usage={"completion_tokens": invalid})))
    assert classify(result) == "completed"
    assert result.tokens.output.value is None
    assert ExchangeFinding.TOKEN_ACCOUNTING_INVALID in result.findings


def test_zero_tokens_and_reasoning_only() -> None:
    usage = {
        "prompt_tokens": 0,
        "completion_tokens": 3,
        "total_tokens": 3,
        "prompt_tokens_details": {"cached_tokens": 0},
        "completion_tokens_details": {"reasoning_tokens": 3},
    }
    result = norm(raw(payload(content="", finish="length", usage=usage)))
    assert result.reasoning_only
    assert result.tokens.input.value == 0 and result.tokens.cached.value == 0
    assert result.tokens.output.value == 3 and result.tokens.reasoning.value == 3


def test_slash_escaped_known_secret() -> None:
    secret = b"synthetic/token-with-slash-1234567890"
    body = raw(payload(content="marker")).replace(
        b"marker", secret.replace(b"/", b"\\/")
    )
    result = adapter(
        script(ScriptedOutcome(status=200, body=body)), SlashCredential()
    ).invoke(request())
    assert (
        result.failure is not None
        and result.failure.category is FailureCategory.SECRET_EXPOSURE
    )
    assert load_exchange(result.exchange_record).response.fidelity is Fidelity.WITHHELD
    assert secret not in result.exchange_record and secret.decode() not in repr(result)


def test_truncated_and_ca_finding() -> None:
    class CAObservedTransport(ScriptedTransport):
        def send(
            self,
            request: TransportRequest,
            *,
            authorization: AuthorizationSource | None,
        ) -> TransportOutcome:
            return replace(
                super().send(request, authorization=authorization),
                findings=(ExchangeFinding.CA_ENVIRONMENT_OVERRIDE,),
            )

    step = ScriptStep(
        expect=ExpectedRequest(
            method="POST",
            host="openrouter.ai",
            port=443,
            path="/api/v1/chat/completions",
        ),
        outcome=ScriptedOutcome(
            status=200,
            body=b'{"partial":',
            body_complete=False,
            failure=TransportFailure(category=TransportFailureCategory.INCOMPLETE_BODY),
        ),
    )
    transport = CAObservedTransport([step])
    result = adapter(transport).invoke(request())
    record = load_exchange(result.exchange_record)
    assert record.response.fidelity is Fidelity.TRUNCATED
    assert ExchangeFinding.CA_ENVIRONMENT_OVERRIDE in record.findings


def test_large_record_actual_size() -> None:
    answer = "\x01" * 500000
    initial = raw(payload(content=answer, padding=""))
    body = raw(payload(content=answer, padding="p" * (4194304 - len(initial))))
    assert len(body) == 4194304
    instance = adapter(script(ScriptedOutcome(status=200, body=body)))
    base = len(instance.prepare_request(request(prompt="x")).request.body) - 1
    result = instance.invoke(request(prompt="x" * (1048576 - base)))
    assert 9000000 < len(result.exchange_record) <= 16777216
    assert result.response is not None and result.response.answer == answer
    assert (
        dump_exchange(load_exchange(result.exchange_record)) == result.exchange_record
    )


@pytest.mark.parametrize("complete", [True, False])
def test_literal_backslash_u_is_not_a_decoded_secret(complete: bool) -> None:
    # JSON's two backslashes encode one literal backslash, not a Unicode escape.
    literal = "\\u0073" + SECRET.decode()[1:]
    body = raw(payload(content=literal))
    if complete:
        result = adapter(script(ScriptedOutcome(status=200, body=body))).invoke(
            request()
        )
        assert result.response is not None and result.response.answer == literal
        assert load_exchange(result.exchange_record).response.fidelity is Fidelity.EXACT
    else:
        truncated = body[: body.index(b"\\\\u0073") + len(literal) + 1]
        result = adapter(
            script(
                ScriptedOutcome(
                    status=200,
                    body=truncated,
                    body_complete=False,
                    failure=TransportFailure(
                        category=TransportFailureCategory.INCOMPLETE_BODY
                    ),
                )
            )
        ).invoke(request())
        assert result.failure is not None
        assert result.failure.category is FailureCategory.INCOMPLETE_BODY
        assert (
            load_exchange(result.exchange_record).response.fidelity
            is Fidelity.TRUNCATED
        )


@pytest.mark.parametrize(
    "ending,exposed", [(b"\\u003", False), (b"\\u0039", True), (b"\\u0039\\u00", True)]
)
def test_truncated_escape_at_secret_boundary(ending: bytes, exposed: bool) -> None:
    assert SECRET.endswith(b"9")
    body = b'{"content":"\\u0073' + SECRET[1:-1] + ending
    result = adapter(
        script(
            ScriptedOutcome(
                status=200,
                body=body,
                body_complete=False,
                failure=TransportFailure(
                    category=TransportFailureCategory.INCOMPLETE_BODY
                ),
            )
        )
    ).invoke(request())
    record = load_exchange(result.exchange_record)
    assert result.failure is not None
    assert result.failure.category is (
        FailureCategory.SECRET_EXPOSURE if exposed else FailureCategory.INCOMPLETE_BODY
    )
    assert record.response.fidelity is (
        Fidelity.WITHHELD if exposed else Fidelity.TRUNCATED
    )
    assert result.response is None
    assert SECRET not in result.exchange_record and SECRET.decode() not in repr(result)


@pytest.mark.parametrize("header", ["Date", "X-Unretained"])
@pytest.mark.parametrize("failed", [False, True])
def test_escaped_header_secret_withheld(header: str, failed: bool) -> None:
    escaped = "".join(f"\\u{byte:04X}" for byte in SECRET)
    failure = (
        TransportFailure(category=TransportFailureCategory.INCOMPLETE_BODY)
        if failed
        else None
    )
    result = adapter(
        script(
            ScriptedOutcome(
                status=200,
                headers=((header, escaped),),
                body=b"{}",
                body_complete=not failed,
                failure=failure,
            )
        )
    ).invoke(request())
    assert (
        result.failure is not None
        and result.failure.category is FailureCategory.SECRET_EXPOSURE
    )
    record = load_exchange(result.exchange_record)
    assert record.response.fidelity is Fidelity.WITHHELD and not record.response.headers
    assert SECRET not in result.exchange_record and SECRET.decode() not in repr(result)


def test_escape_dense_4mib_success() -> None:
    # Byte count, not runtime, is asserted; a separate timing probe is reported.
    initial = raw(payload(padding=""))
    space = 4194304 - len(initial)
    body = raw(payload(padding=""))
    body = body.replace(
        b'"padding":""',
        b'"padding":"' + b"\\u0061" * (space // 6) + b"a" * (space % 6) + b'"',
    )
    assert len(body) == 4194304
    result = adapter(script(ScriptedOutcome(status=200, body=body))).invoke(request())
    assert result.response is not None and result.response.answer == "answer"
    assert load_exchange(result.exchange_record).response.fidelity is Fidelity.EXACT


@pytest.mark.parametrize(
    "content",
    [
        "sk-or-v1-0123456789abcdefABCDEF0123456780",
        "\\u0073k-or-false-key",
        "Bearer unrelated-token-1234567890",
    ],
)
def test_key_lookalikes_survive_scanning(content: str) -> None:
    result = adapter(
        script(ScriptedOutcome(status=200, body=raw(payload(content=content))))
    ).invoke(request())
    assert result.response is not None and result.response.answer == content
    assert load_exchange(result.exchange_record).response.fidelity is Fidelity.EXACT
