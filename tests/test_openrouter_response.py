"""Independent literal expectations from OpenRouter provider reference v1."""

import dataclasses
import json
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any, cast

import pytest

from model_benchmarks.adapter import (
    CostBasis,
    IdentityMatch,
)
from model_benchmarks.adapter import ExchangeFinding as Finding
from model_benchmarks.adapter import FailureCategory as Failure
from model_benchmarks.adapter import ResponseClassification as Classification
from model_benchmarks.errors import RecordError
from model_benchmarks.exchange import NormalizedInput
from model_benchmarks.openrouter import (
    ResponseNormalization,
    _decode_json_escapes_lenient,
    normalize_response,
)
from model_benchmarks.schema import MeasurementStatus, Unit

FIXTURES = Path(__file__).parent / "fixtures" / "openrouter"
SECRET = b"synthetic-only-token-0123456789"


def malformed_secret_bodies() -> list[bytes]:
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
        b"not-json\\n" + escaped,
        b'{"content":"\\uD800\\uD83D\\uDe00' + escaped + b"\\udfff",
    ]


@pytest.mark.parametrize("raw", malformed_secret_bodies())
@pytest.mark.parametrize("status,complete", [(200, True), (200, False), (401, True)])
def test_unterminated_escaped_secret_is_withheld(
    raw: bytes, status: int, complete: bool
) -> None:
    assert SECRET not in raw
    result = normalize(raw, status=status, body_complete=complete)
    assert_withheld(result)
    assert SECRET.decode() not in repr(dataclasses.asdict(result))


@pytest.mark.parametrize(
    "raw,expected",
    [
        (r"\"\\\/\b\f\n\r\t", '"\\/\b\f\n\r\t'),
        (r"\uD83D\uDe00", "😀"),
        (r"\ud800", "\ud800"),
        (r"\uDFFF", "\udfff"),
        (r"\ud800\uD83D\uDe00", "\ud800😀"),
        (r"\u006A\u006b", "jk"),
        (r"\u00", r"\u00"),
        ("\\", "\\"),
        (r"\q", r"\q"),
        (r"\\u0073", r"\u0073"),  # One pass, never recursively unescape output.
        ('"unterminated\\u0073', '"unterminateds'),
    ],
)
def test_lenient_decoder_complete_escape_repertoire(raw: str, expected: str) -> None:
    assert _decode_json_escapes_lenient(raw) == expected


@pytest.mark.parametrize(
    "escaped,secret",
    [
        (b"\\uD83D\\uDe00", "😀".encode()),
        (b"\\ud800", "\ud800".encode("utf-8", errors="surrogatepass")),
        (b"synthetic\\/only-token-0123456789", b"synthetic/only-token-0123456789"),
    ],
)
def test_scan_handles_pairs_lone_surrogates_and_slash(
    escaped: bytes, secret: bytes
) -> None:
    result = normalize(b'{"content":"' + escaped, known_secret=secret)
    assert_withheld(result)
    assert secret not in repr(dataclasses.asdict(result)).encode(
        "utf-8", errors="surrogatepass"
    )


@pytest.mark.parametrize("status", [200, 401])
def test_escaped_header_secret_uses_same_scan(status: int) -> None:
    value = "\\u0073" + SECRET[1:].decode() + "\\u00"
    result = normalize(status=status, headers=(("X-RateLimit-Remaining", value),))
    assert_withheld(result)


def test_malformed_lookalike_not_withheld_or_accepted() -> None:
    result = normalize(b'{"content":"sk-or-v1-not-the-known-secret\\u00')
    assert_failure(result, Failure.PROTOCOL_ERROR)
    assert not result.withhold_body


def test_incomplete_escape_does_not_invent_missing_secret_bytes() -> None:
    result = normalize(b'{"content":"' + SECRET[:-1] + b"\\u003")
    assert_failure(result, Failure.PROTOCOL_ERROR)
    assert not result.withhold_body


def fixture(name: str) -> bytes:
    raw = (FIXTURES / name).read_bytes()
    if name.endswith(".hex"):
        return bytes.fromhex(raw.decode("ascii"))
    if name == "F36.json":
        return raw.replace(b"F36_EXPAND_TO_1048577_ASCII_BYTES", b"x" * 1048577)
    return raw


def document() -> dict[str, Any]:
    # Synthetic baseline; not expected results.
    return cast(dict[str, Any], json.loads(fixture("F01.json")))


def normalize(
    body: bytes | dict[str, Any] | None = None, **kwargs: Any
) -> ResponseNormalization:
    if body is None:
        body = fixture("F01.json")
    if isinstance(body, dict):
        body = json.dumps(body, ensure_ascii=False).encode()
    options: dict[str, Any] = {
        "status": 200,
        "headers": (),
        "body": body,
        "body_complete": True,
        "requested_model": "example/model",
        "output_token_limit": 300,
        "known_secret": SECRET,
    }
    options.update(kwargs)
    return normalize_response(**options)


def assert_class(result: ResponseNormalization, expected: Classification) -> None:
    assert result.failure is None
    assert result.normalized is not None
    assert result.normalized.classification is expected
    assert not result.withhold_body
    # Existing M2c-3 builder-input shape accepts every normalized field except
    # its internally derived hashes/length. No new common type is required.
    block = result.normalized
    NormalizedInput(
        classification=block.classification,
        answer=block.answer,
        answer_complete=block.answer_complete,
        reasoning_present=block.reasoning_present,
        reasoning_len=block.reasoning_len,
        finish_reason=block.finish_reason,
        native_finish_reason=block.native_finish_reason,
    )


def assert_failure(result: ResponseNormalization, expected: Failure) -> None:
    assert result.normalized is None
    assert result.failure is not None
    assert result.failure.category is expected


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
def test_classified_fixtures(name: str, classification: Classification) -> None:
    assert_class(normalize(fixture(name)), classification)


@pytest.mark.parametrize(
    "name,status,category,halt",
    [
        ("F15.json", 401, Failure.AUTH_FAILED, True),
        ("F16-credit.json", 402, Failure.CREDIT_LIMIT, True),
        ("F16-in-flight.json", 402, Failure.CREDIT_LIMIT, False),
        ("F17.json", 403, Failure.BUDGET_LIMIT, True),
        ("F18.json", 429, Failure.RATE_LIMITED, False),
        *(
            ("F19.json", status, Failure.PROVIDER_UNAVAILABLE, False)
            for status in (502, 503, 529)
        ),
        ("F20.json", 200, Failure.PROVIDER_ERROR, False),
        ("F21.json", 200, Failure.PROVIDER_ERROR, False),
        *(
            (name, 200, Failure.PROTOCOL_ERROR, False)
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
def test_failure_fixtures(
    name: str, status: int, category: Failure, halt: bool
) -> None:
    result = normalize(fixture(name), status=status)
    assert_failure(result, category)
    assert result.failure is not None
    assert result.failure.http_status == status
    assert result.failure.halt_advised is halt


def test_full_accounting_and_missing_metadata() -> None:
    result = normalize(fixture("F01.json"))
    assert result.tokens.input.value == 10
    assert result.tokens.output.value == 4
    assert result.tokens.cached.value == 2
    assert result.tokens.reasoning.value == 1
    assert result.cost.actual.value == Decimal("0.125")
    assert result.cost_basis is CostBasis.PROVIDER_REPORTED
    assert result.findings == ()
    assert result.identity.match is IdentityMatch.EXACT
    assert result.identity.reported_provider == "Example Provider"
    assert result.identity.generation_id == "gen-01"
    missing = normalize(fixture("F02.json"))
    assert missing.cost.actual.status is MeasurementStatus.UNAVAILABLE
    assert missing.tokens.output.status is MeasurementStatus.UNAVAILABLE
    assert Finding.TOKEN_ACCOUNTING_INVALID in missing.findings
    assert Finding.REPORTED_PROVIDER_UNAVAILABLE in missing.findings


def test_reasoning_fixture_metadata() -> None:
    result = normalize(fixture("F05.json"))
    assert result.tokens.reasoning.value == 2
    assert result.tokens.cached.value == 3
    assert result.normalized is not None
    assert result.normalized.reasoning_present
    assert result.normalized.reasoning_len == 2  # UTF-8 é, not character count.
    limited = normalize(fixture("F09.json"))
    assert limited.reasoning_only
    assert limited.normalized is not None
    assert limited.normalized.reasoning_len == 8
    assert not normalize(fixture("F10.json")).reasoning_only


@pytest.mark.parametrize(
    "mutations,classification,failure",
    [
        ({"error": None, "choices": []}, None, Failure.PROVIDER_ERROR),  # rule 2 > 3
        ({"choices": []}, None, Failure.PROTOCOL_ERROR),  # rule 3
        (
            {"choices": [{"finish_reason": "error"}]},
            None,
            Failure.PROVIDER_ERROR,
        ),  # 4 > 5
        ({"choice.error": {}, "content": 123}, None, Failure.PROVIDER_ERROR),
        ({"content": 123, "tools": [1]}, None, Failure.PROTOCOL_ERROR),  # 5 > 6
        (
            {"tools": [1], "refusal": "no", "finish": "content_filter"},
            Classification.UNEXPECTED_TOOL_CALLS,
            None,
        ),
        (
            {"finish": "tool_calls", "refusal": "no"},
            Classification.UNEXPECTED_TOOL_CALLS,
            None,
        ),
        ({"refusal": "no", "finish": "content_filter"}, Classification.REFUSAL, None),
        ({"finish": "content_filter", "content": ""}, Classification.FILTERED, None),
        ({"finish": "length", "content": ""}, Classification.OUTPUT_LIMITED, None),
        ({"finish": "stop", "content": " \n\t"}, Classification.EMPTY_ANSWER, None),
        ({"finish": "stop"}, Classification.COMPLETED, None),
        ({"finish": "new_finish"}, Classification.INDETERMINATE, None),
        ({"finish": None}, Classification.INDETERMINATE, None),
    ],
)
def test_precedence(
    mutations: dict[str, Any],
    classification: Classification | None,
    failure: Failure | None,
) -> None:
    data = document()
    choice = data["choices"][0]
    message = choice["message"]
    for key, value in mutations.items():
        if key == "content":
            message[key] = value
        elif key == "tools":
            message["tool_calls"] = value
        elif key == "refusal":
            message[key] = value
        elif key == "finish":
            choice["finish_reason"] = value
        elif key == "choice.error":
            choice["error"] = value
        else:
            data[key] = value
    result = normalize(data)
    if failure is not None:
        assert_failure(result, failure)
    else:
        assert classification is not None
        assert_class(result, classification)


@pytest.mark.parametrize(
    "path,value",
    [
        ("object", "chat.chunk"),
        ("object", None),
        ("created", True),
        ("created", 1.0),
        ("created", None),
        ("model", None),
        ("model", 123),
        ("model", ""),
        ("model", "x" * 257),
        ("model", "bad\nmodel"),
        ("index", True),
        ("index", 1),
        ("index", 0.0),
        ("role", "user"),
        ("role", None),
        ("message", None),
        ("message", []),
        ("content", 1),
        ("content", True),
        ("content", {}),
        ("tool_calls", {}),
        ("refusal", []),
        ("finish_reason", 1),
    ],
)
def test_required_envelope(path: str, value: Any) -> None:
    data = document()
    if path in ("object", "created", "model"):
        data[path] = value
    elif path in ("index", "message", "finish_reason"):
        data["choices"][0][path] = value
    else:
        data["choices"][0]["message"][path] = value
    assert_failure(normalize(data), Failure.PROTOCOL_ERROR)


@pytest.mark.parametrize(
    "path", ["object", "created", "model", "index", "role", "content"]
)
def test_missing_required(path: str) -> None:
    data = document()
    if path in ("object", "created", "model"):
        del data[path]
    elif path == "index":
        del data["choices"][0][path]
    else:
        del data["choices"][0]["message"][path]
    assert_failure(normalize(data), Failure.PROTOCOL_ERROR)


@pytest.mark.parametrize(
    "content,expected",
    [
        (None, ""),
        ([], ""),
        ([{"type": "text", "text": "a"}, {"type": "text", "text": "é"}], "aé"),
    ],
)
def test_content_parts(content: Any, expected: str) -> None:
    data = document()
    data["choices"][0]["message"]["content"] = content
    result = normalize(data)
    assert result.normalized is not None
    assert result.normalized.answer == expected


@pytest.mark.parametrize(
    "parts",
    [
        [{"type": "image_url", "image_url": "url"}],
        ["text"],
        [{"type": "text", "text": 1}],
        [{"type": "text", "text": "good"}, {"type": "audio"}],
    ],
)
def test_nontext_parts_are_protocol_error(parts: Any) -> None:
    data = document()
    data["choices"][0]["message"]["content"] = parts
    assert_failure(normalize(data), Failure.PROTOCOL_ERROR)


@pytest.mark.parametrize(
    "status,expected,halt",
    [
        (100, Failure.PROTOCOL_ERROR, False),
        (199, Failure.PROTOCOL_ERROR, False),
        (201, Failure.PROTOCOL_ERROR, False),
        (204, Failure.PROTOCOL_ERROR, False),
        (301, Failure.UNEXPECTED_REDIRECT, False),
        (307, Failure.UNEXPECTED_REDIRECT, False),
        (399, Failure.UNEXPECTED_REDIRECT, False),
        (400, Failure.REQUEST_REJECTED, False),
        (401, Failure.AUTH_FAILED, True),
        (402, Failure.CREDIT_LIMIT, True),
        (403, Failure.PERMISSION_DENIED, True),
        (404, Failure.NOT_FOUND_OR_NO_ROUTE, False),
        (408, Failure.UPSTREAM_TIMEOUT, False),
        (413, Failure.REQUEST_REJECTED, False),
        (422, Failure.REQUEST_REJECTED, False),
        (429, Failure.RATE_LIMITED, False),
        (418, Failure.PROTOCOL_ERROR, False),
        (500, Failure.SERVER_ERROR, False),
        (501, Failure.SERVER_ERROR, False),
        (502, Failure.PROVIDER_UNAVAILABLE, False),
        (503, Failure.PROVIDER_UNAVAILABLE, False),
        (524, Failure.UPSTREAM_TIMEOUT, False),
        (529, Failure.PROVIDER_UNAVAILABLE, False),
        (599, Failure.SERVER_ERROR, False),
    ],
)
def test_http_table(status: int, expected: Failure, halt: bool) -> None:
    result = normalize(
        {"error": {"message": "refusal credit budget unauthorized"}}, status=status
    )
    assert_failure(result, expected)
    assert result.failure is not None
    assert result.failure.halt_advised is halt
    assert result.failure.charge_status.value == "unknown"


@pytest.mark.parametrize(
    "error_type,classification",
    [
        ("refusal", Classification.REFUSAL),
        ("content_policy_violation", Classification.FILTERED),
    ],
)
def test_403_structured_classification(
    error_type: str, classification: Classification
) -> None:
    result = normalize({"error": {"metadata": {"error_type": error_type}}}, status=403)
    assert_class(result, classification)
    assert result.normalized is not None
    assert result.normalized.answer is None
    assert not result.normalized.answer_complete
    assert_class(normalize(fixture("F13.json"), status=403), Classification.REFUSAL)


@pytest.mark.parametrize("value", ["REFUSAL", "unknown", True, [], {"refusal": True}])
def test_unknown_structured_type_not_refusal(value: Any) -> None:
    result = normalize({"error": {"metadata": {"error_type": value}}}, status=403)
    assert_failure(result, Failure.PERMISSION_DENIED)
    assert result.failure is not None
    assert result.failure.error_type is None


@pytest.mark.parametrize(
    "code,mismatch,safe",
    [
        (401, False, "401"),
        ("401", False, "401"),
        ("000401", False, "000401"),
        (400, True, "400"),
        ("provider_error", True, "provider_error"),
        ("unsafe code text", True, None),
        (10**100, True, None),
        (True, False, None),
    ],
)
def test_http_code_status_precedence(
    code: Any, mismatch: bool, safe: str | None
) -> None:
    result = normalize({"error": {"code": code}}, status=401)
    assert_failure(result, Failure.AUTH_FAILED)
    assert (Finding.HTTP_STATUS_CODE_MISMATCH in result.findings) is mismatch
    assert result.failure is not None
    assert result.failure.provider_code == safe


@pytest.mark.parametrize(
    "source", ["unknown_budget", "openrouter_in_flight_budget_typo", "budget"]
)
def test_unknown_budget_source_not_inferred(source: str) -> None:
    result = normalize({"error": {"metadata": {"limit_source": source}}}, status=403)
    assert_failure(result, Failure.PERMISSION_DENIED)
    assert result.failure is not None
    assert result.failure.limit_source == source


@pytest.mark.parametrize(
    "field",
    [
        "prompt_tokens",
        "completion_tokens",
        "cached_tokens",
        "reasoning_tokens",
        "total_tokens",
    ],
)
@pytest.mark.parametrize(
    "value,valid",
    [
        (0, True),
        (10**9, True),
        (True, False),
        (-1, False),
        (10**9 + 1, False),
        (1.0, False),
        ("1", False),
        (None, False),
    ],
)
def test_token_boundaries(field: str, value: Any, valid: bool) -> None:
    data = document()
    usage = data["usage"]
    # Ensure valid subsets at both allowed count extremes.
    usage.update(
        prompt_tokens=10**9,
        completion_tokens=10**9,
        total_tokens=10**9,
        prompt_tokens_details={"cached_tokens": 0},
        completion_tokens_details={"reasoning_tokens": 0},
    )
    target = usage
    if field == "cached_tokens":
        target = usage["prompt_tokens_details"]
    if field == "reasoning_tokens":
        target = usage["completion_tokens_details"]
    target[field] = value
    result = normalize(data)
    assert_class(result, Classification.COMPLETED)
    if field == "total_tokens":
        assert (Finding.TOKEN_ACCOUNTING_INVALID in result.findings) is (not valid)
    else:
        measurement = getattr(
            result.tokens,
            {
                "prompt_tokens": "input",
                "completion_tokens": "output",
                "cached_tokens": "cached",
                "reasoning_tokens": "reasoning",
            }[field],
        )
        assert measurement.status is (
            MeasurementStatus.REPORTED if valid else MeasurementStatus.UNAVAILABLE
        )
        assert measurement.value == (value if valid else None)


@pytest.mark.parametrize(
    "parent,detail,child,attribute",
    [
        ("prompt_tokens", "prompt_tokens_details", "cached_tokens", "cached"),
        (
            "completion_tokens",
            "completion_tokens_details",
            "reasoning_tokens",
            "reasoning",
        ),
    ],
)
def test_token_subset_only_invalidated(
    parent: str, detail: str, child: str, attribute: str
) -> None:
    data = document()
    data["usage"][parent] = 4
    data["usage"][detail][child] = 5
    result = normalize(data)
    assert getattr(result.tokens, attribute).status is MeasurementStatus.UNAVAILABLE
    assert result.tokens.input.status is MeasurementStatus.REPORTED
    assert result.tokens.output.status is MeasurementStatus.REPORTED
    assert Finding.TOKEN_ACCOUNTING_INVALID in result.findings


def test_token_total_and_above_limit() -> None:
    data = document()
    data["usage"]["total_tokens"] = 99
    result = normalize(data)
    assert Finding.TOKEN_TOTAL_MISMATCH in result.findings
    assert result.tokens.input.value == 10
    assert result.tokens.output.value == 4
    above = normalize(fixture("F25.json"), output_token_limit=300)
    assert above.tokens.output.value == 302
    assert above.tokens.reasoning.value is None
    assert above.tokens.input.value is None
    assert Finding.TOKEN_COUNT_ABOVE_LIMIT in above.findings


@pytest.mark.parametrize(
    "literal,expected",
    [
        ("0.000123456789012345678", Decimal("0.000123456789012345678")),
        ("0", Decimal(0)),
        ("2", Decimal(2)),
        ("-0.0", Decimal("0.0")),
        ("-0.1", None),
        ('"0.1"', None),
        ("true", None),
        ("null", None),
    ],
)
def test_exact_cost(literal: str, expected: Decimal | None) -> None:
    raw = fixture("F01.json").replace(b'"cost":0.125', b'"cost":' + literal.encode())
    with localcontext() as context:
        context.prec = 2
        result = normalize(raw)
    assert_class(result, Classification.COMPLETED)
    assert result.cost.actual.value == expected
    assert result.cost.actual.unit is Unit.USD
    assert result.cost.estimated.status is MeasurementStatus.UNAVAILABLE
    assert result.cost_basis is (
        CostBasis.UNAVAILABLE if expected is None else CostBasis.PROVIDER_REPORTED
    )
    assert (Finding.COST_INVALID in result.findings) is (expected is None)


def test_cost_fixtures_and_byok() -> None:
    assert normalize(fixture("F03.json")).cost.actual.value == Decimal(
        "0.000123456789012345678"
    )
    assert normalize(fixture("F04.json")).cost.actual.value == Decimal(0)
    byok = normalize(fixture("F27.json"))
    assert byok.cost.actual.status is MeasurementStatus.UNAVAILABLE
    assert Finding.COST_EXCLUDES_UPSTREAM in byok.findings
    assert Finding.COST_INVALID not in byok.findings
    data = document()
    data["usage"]["is_byok"] = "false"
    assert Finding.COST_INVALID in normalize(data).findings


@pytest.mark.parametrize(
    "raw",
    [
        b'{"x":Infinity}',
        b'{"x":1e999999}',
        b'{"x":0.' + b"1" * 161 + b"}",
        b'{"x":' + b"1" * 1001 + b"}",
        b'{"x":' + b"[" * 66 + b"0" + b"]" * 66 + b"}",
        b"[]",
        b'{"x":"\\ud800"}',
        b"{}" * (2 * 1024 * 1024 + 1),
    ],
)
def test_strict_parser_limits(raw: bytes) -> None:
    result = normalize(raw)
    assert_failure(result, Failure.PROTOCOL_ERROR)
    assert not result.withhold_body


def test_identity_mismatch_and_alias() -> None:
    mismatch = normalize(fixture("F06.json"))
    assert_class(mismatch, Classification.COMPLETED)
    assert mismatch.identity.reported_model == "example/other"
    assert mismatch.identity.reported_provider == "Unmapped Provider Name"
    assert mismatch.identity.match is IdentityMatch.MISMATCH
    assert mismatch.identity.comparability_unresolved
    assert Finding.IDENTITY_MISMATCH in mismatch.findings
    alias = normalize(
        fixture("F07.json"), aliases={"example/model": frozenset({"example/model-v1"})}
    )
    assert alias.identity.match is IdentityMatch.RECOGNIZED_ALIAS
    assert not alias.identity.comparability_unresolved
    assert Finding.IDENTITY_MISMATCH not in alias.findings


@pytest.mark.parametrize(
    "field,value,expected",
    [
        ("provider", "Display Name / unmapped", "Display Name / unmapped"),
        ("provider", "a" * 256, "a" * 256),
        ("provider", "a" * 257, None),
        ("provider", "bad\nvalue", None),
        ("provider", "", None),
        ("provider", {}, None),
        ("id", "gen_123-A", "gen_123-A"),
        ("id", "A" * 128, "A" * 128),
        ("id", "A" * 129, None),
        ("id", "with/slash", None),
        ("id", True, None),
        ("id", "sk-" + "a" * 24, None),
    ],
)
def test_safe_optional_identity(field: str, value: Any, expected: str | None) -> None:
    data = document()
    data[field] = value
    result = normalize(data)
    assert_class(result, Classification.COMPLETED)
    assert (
        getattr(
            result.identity,
            "reported_provider" if field == "provider" else "generation_id",
        )
        == expected
    )


@pytest.mark.parametrize(
    "name,status",
    [
        ("F33.json", 200),
        ("F34.json", 200),
        ("F35-error.json", 401),
        ("F35-header.json", 429),
    ],
)
def test_secret_fixtures(name: str, status: int) -> None:
    headers = (
        (("X-RateLimit-Remaining", SECRET.decode()),)
        if name == "F35-header.json"
        else ()
    )
    result = normalize(fixture(name), status=status, headers=headers)
    assert_withheld(result)


def assert_withheld(result: ResponseNormalization) -> None:
    assert_failure(result, Failure.SECRET_EXPOSURE)
    assert result.withhold_body
    assert result.headers == ()
    assert result.findings == (Finding.RESPONSE_BODY_WITHHELD,)
    assert result.identity.reported_model is None
    assert result.identity.reported_provider is None
    assert result.identity.generation_id is None
    assert result.tokens.output.value is None
    assert result.cost.actual.value is None
    assert SECRET.decode() not in repr(result)
    assert SECRET.decode() not in repr(dataclasses.asdict(result))


@pytest.mark.parametrize(
    "location",
    [
        "model",
        "provider",
        "id",
        "unknown",
        "key",
        "reasoning",
        "refusal",
        "finish_reason",
        "native_finish_reason",
        "error_type",
        "limit_source",
        "code",
        "header-name",
        "header-value",
    ],
)
def test_secret_any_extracted_or_unknown_field(location: str) -> None:
    data = document()
    marker = SECRET.decode()
    headers: tuple[tuple[str, str], ...] = ()
    if location in ("model", "provider", "id", "unknown"):
        data[location] = marker
    elif location == "key":
        data[marker] = "value"
    elif location in ("reasoning", "refusal"):
        data["choices"][0]["message"][location] = marker
    elif location in ("finish_reason", "native_finish_reason"):
        data["choices"][0][location] = marker
    elif location in ("error_type", "limit_source"):
        data["error"] = {"metadata": {location: marker}}
    elif location == "code":
        data["error"] = {"code": marker}
    elif location == "header-name":
        headers = ((marker, "value"),)
    else:
        headers = (("Retry-After", marker),)
    # Escape *every* character to prove this is not transport raw containment.
    raw = (
        json.dumps(data)
        .replace(marker, "".join(f"\\u{ord(char):04x}" for char in marker))
        .encode()
    )
    assert SECRET not in raw
    assert_withheld(normalize(raw, headers=headers))


def test_joined_secret_and_oversized_joined_secret() -> None:
    for padding in ("", "x" * 1048577):
        data = document()
        data["choices"][0]["message"]["content"] = [
            {"type": "text", "text": padding + SECRET[:15].decode()},
            {"type": "text", "text": SECRET[15:].decode()},
        ]
        assert_withheld(normalize(data))


@pytest.mark.parametrize(
    "raw",
    [
        b'{"error":"\\u0073ynthetic-only-token-0123456789","error":0}',
        b'{"error":"\\u0073ynthetic-only-token-0123456789",BROKEN}',
        b'{"error":"\\u0073ynthetic-only-token-0123456789","bad":"\\ud800"}',
    ],
)
def test_secret_overrides_invalid_json_without_exception_leak(raw: bytes) -> None:
    assert SECRET not in raw
    assert_withheld(normalize(raw))


@pytest.mark.parametrize("text", ["Bearer tokens are short-lived", "sk-" + "a" * 24])
def test_answer_resembling_key_is_permitted(text: str) -> None:
    data = document()
    data["choices"][0]["message"]["content"] = text
    result = normalize(data)
    assert_class(result, Classification.COMPLETED)
    assert result.normalized is not None
    assert result.normalized.answer == text


@pytest.mark.parametrize("length", [1048576, 1048577])
@pytest.mark.parametrize("multibyte", [False, True])
def test_actual_answer_size(length: int, multibyte: bool) -> None:
    data = document()
    content = "é" * (length // 2) + "x" * (length % 2) if multibyte else "x" * length
    data["choices"][0]["message"]["content"] = content
    result = normalize(data)
    assert_class(result, Classification.COMPLETED)
    assert result.normalized is not None
    assert (Finding.ANSWER_TOO_LARGE in result.findings) is (length > 1048576)
    assert result.normalized.answer == (None if length > 1048576 else content)
    assert result.normalized.answer_complete is (length <= 1048576)


@pytest.mark.parametrize(
    "value,seconds,retained",
    [
        ("0", 0, True),
        ("86400", 86400, True),
        ("86401", None, False),
        ("-1", None, False),
        ("1.5", None, False),
        ("nonsense", None, False),
        ("Wed, 16 Dec 2026 12:00:00 GMT", None, True),
        ("Wed, 16 Dec 2026 12:00:00", None, False),
    ],
)
def test_retry_after(value: str, seconds: int | None, retained: bool) -> None:
    result = normalize(
        fixture("F18.json"), status=429, headers=(("Retry-After", value),)
    )
    assert result.failure is not None
    assert result.failure.retry_after_s == seconds
    assert bool(result.headers) is retained
    if retained:
        assert result.headers[0].value == value


def test_header_allowlist_limits_and_fixtures() -> None:
    names = (
        "Content-Type",
        "Content-Length",
        "Content-Encoding",
        "Transfer-Encoding",
        "Date",
        "Retry-After",
        "X-RateLimit-Limit",
        "X-RateLimit-Remaining",
        "X-RateLimit-Reset",
    )
    headers = tuple((name, "2" if name == "Retry-After" else "safe") for name in names)
    result = normalize(
        fixture("F18.json"),
        status=429,
        headers=headers
        + (
            ("Location", "https://elsewhere.invalid"),
            ("Authorization", "not retained"),
            ("X-Unknown", "not retained"),
            ("Date", "x" * 257),
            ("Date", "bad\nvalue"),
        ),
    )
    assert tuple((h.name, h.value) for h in result.headers) == headers
    assert result.failure is not None
    assert result.failure.retry_after_s == 2
    assert len(normalize(status=429, headers=(("Date", "safe"),) * 33).headers) == 32
    assert len(normalize(headers=(("Date", "é" * 128),)).headers) == 1
    assert normalize(headers=(("Date", "é" * 129),)).headers == ()
    assert normalize(headers=(("Date", "sk-" + "a" * 24),)).headers == ()
    in_flight = normalize(
        fixture("F16-in-flight.json"), status=402, headers=(("Retry-After", "12"),)
    )
    assert in_flight.failure is not None
    assert in_flight.failure.retry_after_s == 12
    assert not in_flight.failure.halt_advised


def test_error_text_never_copied_and_no_pattern_classification() -> None:
    marker = "INJECTED-PROVIDER-DIAGNOSTIC"
    result = normalize(
        {
            "error": {
                "message": "refusal " + marker,
                "metadata": {"flagged_input": marker},
            }
        },
        status=403,
    )
    assert_failure(result, Failure.PERMISSION_DENIED)
    assert marker not in repr(dataclasses.asdict(result))
    assert marker not in repr(result)


def test_incomplete_body_never_complete_answer() -> None:
    result = normalize(body_complete=False)
    assert_failure(result, Failure.INCOMPLETE_BODY)
    assert_withheld(normalize(fixture("F34.json"), body_complete=False))


@pytest.mark.parametrize(
    "usage", [None, [], "invalid", True, {"prompt_tokens_details": []}]
)
def test_malformed_usage_does_not_discard_answer(usage: Any) -> None:
    data = document()
    data["usage"] = usage
    result = normalize(data)
    assert_class(result, Classification.COMPLETED)
    assert result.tokens.input.value is None
    assert result.cost.actual.value is None
    assert Finding.TOKEN_ACCOUNTING_INVALID in result.findings
    assert Finding.COST_INVALID in result.findings


@pytest.mark.parametrize(
    "reasoning,details,present,length",
    [
        (None, None, False, None),
        ("", None, True, 0),
        ("é", [{"type": "reasoning.text", "text": "ignored"}], True, 2),
        (
            None,
            [
                {"type": "reasoning.text", "text": "é"},
                {"type": "reasoning.text", "text": "abc"},
                {"type": "reasoning.encrypted", "text": "ignored"},
            ],
            True,
            5,
        ),
        (None, [{"type": "reasoning.text", "text": ""}], True, 0),
        (123, [None, {"type": "reasoning.text", "text": 123}], True, None),
        (None, [], True, None),
    ],
)
def test_optional_reasoning_shapes(
    reasoning: Any, details: Any, present: bool, length: int | None
) -> None:
    data = document()
    data["choices"][0]["message"].update(reasoning=reasoning, reasoning_details=details)
    result = normalize(data)
    assert_class(result, Classification.COMPLETED)
    assert result.normalized is not None
    assert result.normalized.reasoning_present is present
    assert result.normalized.reasoning_len == length


def test_invalid_json_precedence_and_non200_status_survival() -> None:
    raw = b'{"error":{},"error":{}}'
    assert_failure(normalize(raw), Failure.PROTOCOL_ERROR)
    assert_failure(normalize(raw, status=401), Failure.AUTH_FAILED)
    assert_failure(normalize(raw, status=503), Failure.PROVIDER_UNAVAILABLE)


def test_duplicate_retry_after_not_numeric_advice() -> None:
    result = normalize(status=429, headers=(("Retry-After", "1"), ("retry-after", "2")))
    assert result.failure is not None
    assert result.failure.retry_after_s is None
    assert len(result.headers) == 2


@pytest.mark.parametrize(
    "finish", ["unknown with whitespace", "x" * 129, "bad\nfinish"]
)
def test_unsafe_unknown_finish_is_not_retained(finish: str) -> None:
    data = document()
    data["choices"][0].update(finish_reason=finish, native_finish_reason=finish)
    result = normalize(data)
    assert_class(result, Classification.INDETERMINATE)
    assert result.normalized is not None
    assert result.normalized.finish_reason is None
    assert result.normalized.native_finish_reason is None


def test_no_io_no_clock_and_repeatability(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins
    import os
    import time

    raw = fixture("F01.json")

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("unexpected I/O or clock access")

    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(os, "open", forbidden)
    monkeypatch.setattr(os, "getenv", forbidden)
    monkeypatch.setattr(time, "time", forbidden)
    monkeypatch.setattr(time, "monotonic_ns", forbidden)
    first = normalize(raw)
    second = normalize(raw)
    assert dataclasses.asdict(first) == dataclasses.asdict(second)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"known_secret": b""},
        {"known_secret": "INJECTED-MARKER"},
        {"status": True},
        {"status": 600},
        {"status": "INJECTED-MARKER"},
        {"body": "INJECTED-MARKER"},
        {"body_complete": "INJECTED-MARKER"},
        {"requested_model": SECRET.decode()},
    ],
)
def test_contract_errors_are_fixed_and_unchained(kwargs: dict[str, Any]) -> None:
    with pytest.raises(RecordError) as error:
        normalize(**kwargs)
    assert "INJECTED-MARKER" not in str(error.value)
    assert SECRET.decode() not in str(error.value)
    assert error.value.__cause__ is error.value.__context__ is None
