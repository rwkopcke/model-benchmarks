"""Opt-in exact Decimal loading; default JSON and money semantics stay separate."""

import decimal
import hashlib
from collections.abc import Callable
from decimal import Decimal
from typing import assert_type, cast

import pytest

from model_benchmarks import jsonio
from model_benchmarks.errors import MalformedJSONError, RecordError
from model_benchmarks.jsonio import (
    MAX_DECIMAL_TOKEN_CHARS,
    MAX_DEPTH,
    MAX_INT_DIGITS,
    DecimalJSONValue,
    JSONValue,
    dumps_canonical,
    dumps_pretty,
    encode_decimal,
    fingerprint,
    loads_strict,
)
from model_benchmarks.schema import (
    EvidenceStatus,
    ModelConfiguration,
    ObservedText,
    dump_model_configuration,
    load_model_configuration,
)


def _number(token: str) -> Decimal | int:
    obj = loads_strict('{"x":' + token + "}", parse_float_decimal=True)
    assert isinstance(obj, dict)
    value = obj["x"]
    assert type(value) in (Decimal, int)
    return cast(Decimal | int, value)


# A. Default compatibility and overload contracts.
def test_default_and_false_preserve_float_and_int() -> None:
    text = '{"f":0.1,"i":12,"n":-0}'
    default = loads_strict(text)
    explicit = loads_strict(text, parse_float_decimal=False)
    assert isinstance(default, dict)
    assert isinstance(explicit, dict)
    assert default == explicit == {"f": 0.1, "i": 12, "n": 0}
    for result in (default, explicit):
        assert type(result["f"]) is float
        assert type(result["i"]) is int
        assert type(result["n"]) is int


def test_overload_return_types() -> None:
    assert_type(loads_strict("{}"), JSONValue)
    assert_type(loads_strict("{}", parse_float_decimal=False), JSONValue)
    assert_type(loads_strict("{}", parse_float_decimal=True), DecimalJSONValue)

    def dynamic(flag: bool) -> None:
        assert_type(
            loads_strict("{}", parse_float_decimal=flag), JSONValue | DecimalJSONValue
        )

    dynamic(True)
    dynamic(False)


@pytest.mark.parametrize("flag", [False, True])
def test_exponent_overflow_rejected_in_both_modes(flag: bool) -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict('{"x":1e400}', parse_float_decimal=flag)
    with pytest.raises(MalformedJSONError):
        loads_strict('{"x":1e400}')


@pytest.mark.parametrize("flag", [0, 1, None, "true", [], object()])
def test_non_bool_flag_rejected(flag: object) -> None:
    with pytest.raises(MalformedJSONError, match="must be a bool"):
        loads_strict("{}", parse_float_decimal=cast(bool, flag))


# B. Exact numeric representation, including signs and preserved scale.
@pytest.mark.parametrize(
    "token",
    [
        "0.000123456789012345678",
        "1.4e-4",
        "0.1",
        "0.0",
        "-0.0",
        "-0.5",
        "-1.25e-3",
        "1E2",
        "1e+2",
        "1.50",
        "2.000",
        "123456789012345678901234567890.12345678901234567890",
    ],
)
def test_decimal_exact_tokens(token: str) -> None:
    value = _number(token)
    assert type(value) is Decimal
    assert value.as_tuple() == Decimal(token).as_tuple()
    if token == "1.4e-4":
        assert value == Decimal("0.00014")


@pytest.mark.parametrize("token", ["0", "-0", "12", "-123"])
def test_integer_tokens_stay_int(token: str) -> None:
    value = _number(token)
    assert type(value) is int
    assert value == int(token)


def test_nested_decimal_values_and_other_scalars() -> None:
    result = loads_strict(
        '{"outer":[{"x":1.50},[2.000,-0.5,0,true,null,"s"]]}',
        parse_float_decimal=True,
    )
    assert isinstance(result, dict)
    outer = result["outer"]
    assert isinstance(outer, list)
    first, second = outer
    assert isinstance(first, dict)
    assert type(first["x"]) is Decimal
    assert first["x"].as_tuple() == Decimal("1.50").as_tuple()
    assert isinstance(second, list)
    for value, token in zip(second[:2], ("2.000", "-0.5"), strict=True):
        assert type(value) is Decimal
        assert value.as_tuple() == Decimal(token).as_tuple()
    assert type(second[2]) is int
    assert type(second[3]) is bool
    assert second[4:] == [None, "s"]


# C. Resource limits precede construction; magnitude checks precede formatting.
def test_decimal_token_character_boundary() -> None:
    accepted = "1e+" + "0" * 156 + "1"
    assert len(accepted) == MAX_DECIMAL_TOKEN_CHARS == 160
    value = _number(accepted)
    assert type(value) is Decimal
    assert value.as_tuple() == Decimal("1e1").as_tuple()
    with pytest.raises(MalformedJSONError):
        _number("1e+" + "0" * 157 + "1")


def test_decimal_mantissa_token_boundary() -> None:
    mantissa = "9" * 64 + "." + "9" * 64
    accepted = mantissa + "e+" + "0" * 29
    assert len(accepted) == 160
    value = _number(accepted)
    assert type(value) is Decimal
    assert value.as_tuple() == Decimal(mantissa).as_tuple()
    with pytest.raises(MalformedJSONError):
        _number(accepted + "0")


def test_decimal_token_limit_before_constructor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def forbidden(*args: object) -> Decimal:
        pytest.fail("oversized token reached Decimal construction")

    monkeypatch.setattr(jsonio, "Decimal", forbidden)
    for token in ("1e+" + "0" * 157 + "1", "0." + "0" * 159):
        assert len(token) == 161
        with pytest.raises(MalformedJSONError, match="character limit"):
            _number(token)


@pytest.mark.parametrize("token", ["1e63", "1e-64", "0e64", "0e-64"])
def test_decimal_bounds_accepted(token: str) -> None:
    value = _number(token)
    assert type(value) is Decimal
    assert value.as_tuple() == Decimal(token).as_tuple()


@pytest.mark.parametrize(
    "token",
    [
        "1e64",
        "1e-65",
        "0e65",
        "0e-65",
        "1e999999999999999999",
        "1e-999999999999999999",
        "1e" + "9" * 150,
        "1e-" + "9" * 150,
    ],
)
def test_decimal_bounds_rejected_as_malformed(token: str) -> None:
    assert len(token) <= MAX_DECIMAL_TOKEN_CHARS
    with pytest.raises(MalformedJSONError) as caught:
        _number(token)
    assert type(caught.value) is MalformedJSONError


def test_huge_exponents_never_formatted(monkeypatch: pytest.MonkeyPatch) -> None:
    class NoFormatDecimal(Decimal):
        def __format__(
            self, spec: str, context: decimal.Context | None = None, /
        ) -> str:
            pytest.fail("parser attempted Decimal formatting")

    monkeypatch.setattr(jsonio, "Decimal", NoFormatDecimal)
    for token in ("1e999999999999999999", "1e-999999999999999999"):
        with pytest.raises(MalformedJSONError):
            loads_strict('{"x":' + token + "}", parse_float_decimal=True)


def test_decimal_mode_integer_digit_boundaries() -> None:
    value = _number("1" * MAX_INT_DIGITS)
    assert type(value) is int
    assert value == (10**MAX_INT_DIGITS - 1) // 9
    with pytest.raises(MalformedJSONError):
        _number("1" * (MAX_INT_DIGITS + 1))
    result = loads_strict('{"x":123}', max_int_digits=3, parse_float_decimal=True)
    assert isinstance(result, dict)
    assert type(result["x"]) is int
    assert result["x"] == 123
    with pytest.raises(MalformedJSONError):
        loads_strict('{"x":1234}', max_int_digits=3, parse_float_decimal=True)


# D. Strict parsing and credential-safe diagnostics are still mandatory.
@pytest.mark.parametrize(
    "text",
    [
        '{"x":0.1,"x":0.2}',
        '{"outer":[{"x":0.1,"x":0.2}]}',
        b'{"x":"\xff"}',
        '{"x":"\ud800"}',
        '{"x":"\\ud800"}',
        '{"x":NaN}',
        '{"x":Infinity}',
        '{"x":-Infinity}',
        "\ufeff{}",
        b"\xef\xbb\xbf{}",
        "[]",
        "0.1",
        "null",
    ],
)
def test_decimal_mode_strict_rejections(text: str | bytes) -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict(text, parse_float_decimal=True)


@pytest.mark.parametrize("token", ["01.5", "1.", ".5", "1e", "+1.0", "--1"])
def test_decimal_mode_malformed_numbers(token: str) -> None:
    with pytest.raises(MalformedJSONError):
        _number(token)


@pytest.mark.parametrize("depth", [2, MAX_DEPTH])
def test_decimal_mode_depth_boundary(depth: int) -> None:
    text = '{"x":' + "[" * (depth - 1) + "0.1" + "]" * (depth - 1) + "}"
    loads_strict(text, max_depth=depth, parse_float_decimal=True)
    with pytest.raises(MalformedJSONError):
        loads_strict(text, max_depth=depth - 1, parse_float_decimal=True)


@pytest.mark.parametrize("as_bytes", [False, True])
def test_decimal_mode_utf8_byte_boundary(as_bytes: bool) -> None:
    text = '{"é":0.1}'
    data = text.encode() if as_bytes else text
    size = len(text.encode())
    result = loads_strict(data, max_bytes=size, parse_float_decimal=True)
    assert isinstance(result, dict)
    assert type(result["é"]) is Decimal
    with pytest.raises(MalformedJSONError):
        loads_strict(data, max_bytes=size - 1, parse_float_decimal=True)


@pytest.mark.parametrize("numeric", [False, True])
def test_decimal_mode_safe_exception_chains(numeric: bool) -> None:
    secret = "1e" + "9" * 150 if numeric else "sk-" + "x" * 20
    text = (
        '{"x":' + secret + "}"
        if numeric
        else '{"' + secret + '":0.1,"' + secret + '":0.2}'
    )
    with pytest.raises(MalformedJSONError) as caught:
        loads_strict(text, parse_float_decimal=True)
    pending: list[BaseException] = [caught.value]
    visited: set[int] = set()
    while pending:
        error = pending.pop()
        if id(error) in visited:
            continue
        visited.add(id(error))
        assert secret not in str(error)
        assert secret not in repr(error)
        for chained in (error.__cause__, error.__context__):
            if chained is not None:
                pending.append(chained)


# E. No dependence on or mutation of the caller's Decimal context.
@pytest.mark.parametrize("rounding", [decimal.ROUND_FLOOR, decimal.ROUND_CEILING])
@pytest.mark.parametrize("invalid_trapped", [False, True])
def test_caller_context_independent_and_unchanged(
    rounding: str, invalid_trapped: bool
) -> None:
    with decimal.localcontext() as context:
        context.prec = 1
        context.rounding = rounding
        context.traps[decimal.InvalidOperation] = invalid_trapped
        context.traps[decimal.Inexact] = True
        context.traps[decimal.Rounded] = True
        context.clear_flags()
        before = context.copy()
        value = _number("123456789.01234567890")
        assert type(value) is Decimal
        assert value.as_tuple() == Decimal("123456789.01234567890").as_tuple()
        assert context.prec == before.prec
        assert context.rounding == before.rounding
        assert context.traps == before.traps
        assert context.flags == before.flags
        for token in ("1e" + "9" * 150, "1e-65"):
            with pytest.raises(MalformedJSONError):
                _number(token)
            assert context.flags == before.flags
        assert context.prec == before.prec
        assert context.rounding == before.rounding
        assert context.traps == before.traps
        assert context.flags == before.flags
        assert not any(context.flags.values())


# F. General Decimal loading does not expand canonical or money interfaces.
@pytest.mark.parametrize("serializer", [dumps_canonical, dumps_pretty, fingerprint])
def test_serializers_still_reject_decimal(
    serializer: Callable[[JSONValue], bytes | str],
) -> None:
    value = loads_strict('{"x":1.50}', parse_float_decimal=True)
    with pytest.raises(RecordError):
        serializer(cast(JSONValue, value))


def test_default_canonical_bytes_and_fingerprint_unchanged() -> None:
    value = loads_strict('{"z":2,"a":0.1}')
    expected = b'{"a":0.1,"z":2}'
    assert dumps_canonical(value) == expected
    assert fingerprint(value) == hashlib.sha256(expected).hexdigest()


def test_model_configuration_round_trip_unchanged() -> None:
    config = ModelConfiguration(
        provider="openrouter",
        adapter="openrouter-direct",
        requested_model="amazon/ergo-1.0",
        parameters={"top_p": 0.9, "limit": 12},
        runtime_model=ObservedText(status=EvidenceStatus.UNAVAILABLE, reason="unknown"),
    )
    original = dump_model_configuration(config)
    restored = load_model_configuration(original)
    assert dump_model_configuration(restored) == original
    assert restored.record_fingerprint() == config.record_fingerprint()
    assert restored.configuration_fingerprint() == config.configuration_fingerprint()
    assert dumps_canonical(loads_strict(original)) == dumps_canonical(
        config.to_json_obj()
    )


def test_money_semantics_remain_explicit() -> None:
    positive = _number("1.50")
    negative = _number("-1.50")
    assert type(positive) is Decimal
    assert type(negative) is Decimal
    assert encode_decimal(positive) == "1.50"
    with pytest.raises(RecordError):
        encode_decimal(negative)
