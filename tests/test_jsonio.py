"""Tests for strict JSON loading, canonical serialization, and ObjectReader."""

import hashlib
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from types import MappingProxyType
from typing import cast

import pytest

from model_benchmarks.errors import MalformedJSONError, RecordError
from model_benchmarks.jsonio import (
    MAX_DEPTH,
    MAX_INPUT_BYTES,
    MAX_INT_DIGITS,
    MAX_MONEY_FRACTION_DIGITS,
    MAX_MONEY_INTEGER_DIGITS,
    JSONValue,
    ObjectReader,
    decode_decimal,
    decode_timestamp,
    dumps_canonical,
    dumps_pretty,
    encode_decimal,
    encode_timestamp,
    fingerprint,
    loads_strict,
    sha256_hex,
)
from model_benchmarks.schema import Unit


def _as_json_input(value: object) -> bytes:
    return cast(bytes, value)


def _as_json_value(value: object) -> JSONValue:
    return cast(JSONValue, value)


def _nested_arrays(count: int) -> bytes:
    return b'{"x":' + b"[" * count + b"0" + b"]" * count + b"}"


def test_loads_valid_object_and_nested_values() -> None:
    assert loads_strict(b'{"b":1,"a":[1,"\xc3\xa9",true,null]}') == {
        "b": 1,
        "a": [1, "é", True, None],
    }


def test_loads_rejects_invalid_utf8_bytes() -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict(b'{"x":"\xff"}')


def test_loads_rejects_lone_surrogate_string() -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict('{"x":"\ud800"}')


def test_loads_rejects_leading_bom_bytes_and_text() -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict(b"\xef\xbb\xbf{}")
    with pytest.raises(MalformedJSONError):
        loads_strict("\ufeff{}")


def test_loads_rejects_truncated_json_and_trailing_garbage() -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict(b'{"a":')
    with pytest.raises(MalformedJSONError):
        loads_strict(b"{} trailing")


@pytest.mark.parametrize(
    "value",
    [bytearray(b"{}"), memoryview(b"{}"), None, {"a": 1}, ["a"]],
)
def test_loads_rejects_unsupported_python_input_types(value: object) -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict(_as_json_input(value))


@pytest.mark.parametrize("text", ["[]", '"text"', "1", "true", "null"])
def test_loads_rejects_non_object_top_level(text: str) -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict(text)


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_loads_rejects_non_finite_constants(token: str) -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict('{"x":' + token + "}")


@pytest.mark.parametrize("number", ["1e400", "-1e400"])
def test_loads_rejects_overflowing_float(number: str) -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict('{"x":' + number + "}")


def test_loads_rejects_integer_beyond_default_digit_limit() -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict(b'{"x":' + b"1" * 5000 + b"}")


def test_loads_rejects_integer_beyond_overridden_digit_limit() -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict('{"x":123456}', max_int_digits=5)


def test_loads_wraps_python_integer_digit_limit_error() -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict(b'{"x":' + b"1" * 5000 + b"}", max_int_digits=10000)


def test_loads_rejects_duplicate_key_at_top_level_with_path() -> None:
    with pytest.raises(MalformedJSONError) as caught:
        loads_strict('{"a":1,"a":2}')
    assert caught.value.path == "a"
    assert "duplicate" in str(caught.value)


def test_loads_rejects_duplicate_key_nested_in_array_and_object() -> None:
    with pytest.raises(MalformedJSONError) as caught:
        loads_strict('{"outer":[{"d":1,"d":2}]}')
    assert caught.value.path == "outer[0].d"


def test_loads_depth_boundary() -> None:
    expected: JSONValue = 0
    for _ in range(MAX_DEPTH - 1):
        expected = [expected]
    assert loads_strict(_nested_arrays(MAX_DEPTH - 1)) == {"x": expected}


def test_loads_rejects_depth_beyond_limit() -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict(_nested_arrays(MAX_DEPTH))


def test_loads_rejects_depth_above_small_override() -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict('{"a":[1]}', max_depth=1)
    assert loads_strict('{"a":[1]}', max_depth=2) == {"a": [1]}


def test_loads_enforces_byte_limit_before_decode() -> None:
    with pytest.raises(MalformedJSONError):
        loads_strict(b'{"a":1}', max_bytes=6)


def test_loads_accepts_input_exactly_at_byte_limit() -> None:
    assert loads_strict(b"{}", max_bytes=2) == {}
    text = '{"é":1}'
    encoded = text.encode("utf-8")
    assert loads_strict(text, max_bytes=len(encoded)) == {"é": 1}
    with pytest.raises(MalformedJSONError):
        loads_strict(text, max_bytes=len(encoded) - 1)


def test_canonical_bytes_example_and_key_order_independence() -> None:
    obj: JSONValue = {"b": 1, "a": [1, "é"]}
    assert dumps_canonical(obj) == b'{"a":[1,"\xc3\xa9"],"b":1}'
    assert dumps_canonical({"a": 1, "b": 2}) == dumps_canonical({"b": 2, "a": 1})


def test_canonical_accepts_tuple_and_mapping_proxy() -> None:
    tuple_value = cast(JSONValue, {"x": (1, 2)})
    mapping_value = cast(JSONValue, MappingProxyType({"a": 1}))
    assert dumps_canonical(tuple_value) == b'{"x":[1,2]}'
    assert dumps_canonical(mapping_value) == b'{"a":1}'


@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        float("-inf"),
        Decimal("1.0"),
        {1, 2},
        b"bytes",
        {1: "non-string key"},
        {"x": object()},
    ],
)
def test_canonical_rejects_non_json_values(value: object) -> None:
    with pytest.raises(RecordError):
        dumps_canonical(_as_json_value(value))


def test_canonical_rejects_int_subclass() -> None:
    class CustomInt(int):
        pass

    with pytest.raises(RecordError):
        dumps_canonical(_as_json_value(CustomInt(1)))


def test_pretty_output_is_indented_sorted_and_newline_terminated() -> None:
    assert dumps_pretty({"b": 1, "a": 2}) == b'{\n  "a": 2,\n  "b": 1\n}\n'


def test_sha256_and_fingerprint() -> None:
    assert sha256_hex(b"abc") == hashlib.sha256(b"abc").hexdigest()
    assert sha256_hex(b"abc") == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )
    obj: JSONValue = {"b": [1, 2], "a": "x"}
    assert fingerprint(obj) == sha256_hex(dumps_canonical(obj))
    assert fingerprint({"a": 1, "b": 2}) == fingerprint({"b": 2, "a": 1})


def test_sha256_rejects_non_bytes() -> None:
    with pytest.raises(TypeError):
        sha256_hex(_as_json_input(bytearray(b"abc")))


def test_timestamp_encode_requires_utc() -> None:
    moment = datetime(2026, 1, 2, 3, 4, 5, 6789, tzinfo=UTC)
    assert encode_timestamp(moment) == "2026-01-02T03:04:05.006789Z"
    with pytest.raises(RecordError):
        encode_timestamp(datetime(2026, 1, 2, 3, 4, 5))
    plus_one = timezone(timedelta(hours=1))
    with pytest.raises(RecordError):
        encode_timestamp(datetime(2026, 1, 2, 3, 4, 5, tzinfo=plus_one))
    assert (
        encode_timestamp(
            datetime(2026, 1, 2, 3, 4, 5, 6789, tzinfo=timezone(timedelta(0)))
        )
        == "2026-01-02T03:04:05.006789Z"
    )


@pytest.mark.parametrize("value", ["x", date(2026, 1, 2), None])
def test_timestamp_encode_rejects_non_datetime(value: object) -> None:
    with pytest.raises(RecordError):
        encode_timestamp(cast(datetime, value))


def test_timestamp_round_trip_is_exact_to_microsecond() -> None:
    moment = datetime(2026, 12, 31, 23, 59, 59, 999999, tzinfo=UTC)
    encoded = encode_timestamp(moment)
    assert decode_timestamp(encoded, "timestamp") == moment


@pytest.mark.parametrize(
    "text",
    [
        "2026-01-02T03:04:05Z",
        "2026-01-02T03:04:05.006789+00:00",
        "2026-01-02 03:04:05.006789Z",
        "2026-13-02T03:04:05.006789Z",
        "not-a-timestamp",
    ],
)
def test_timestamp_decode_rejects_malformed_strings(text: str) -> None:
    with pytest.raises(RecordError) as caught:
        decode_timestamp(text, "recorded_at")
    assert caught.value.path == "recorded_at"


def test_decimal_exact_round_trip_and_formatting() -> None:
    assert encode_decimal(Decimal("0.00000015")) == "0.00000015"
    assert encode_decimal(Decimal("1.50")) == "1.50"
    assert encode_decimal(Decimal("1E+3")) == "1000"
    for text in ("0", "1", "1.50", "0.00000015", "1000"):
        assert encode_decimal(decode_decimal(text, "amount")) == text


@pytest.mark.parametrize(
    "text",
    ["1e-7", "-1", "NaN", "Infinity", "0.1.2", "", " 1", "+1", "01", "1."],
)
def test_decimal_decode_rejects_invalid_strings(text: str) -> None:
    with pytest.raises(RecordError):
        decode_decimal(text, "amount")


@pytest.mark.parametrize(
    "value",
    [Decimal("-1"), Decimal("NaN"), Decimal("Infinity"), Decimal("-0")],
)
def test_decimal_encode_rejects_invalid_values(value: Decimal) -> None:
    with pytest.raises(RecordError):
        encode_decimal(value, "amount")


def test_object_reader_unknown_and_missing_fields_include_paths() -> None:
    reader = ObjectReader({"a": 1, "extra": 2}, "root")
    assert reader.req_int("a") == 1
    with pytest.raises(RecordError) as caught:
        reader.finish()
    assert caught.value.path == "root.extra"
    assert "unknown field" in str(caught.value)

    with pytest.raises(RecordError) as missing:
        ObjectReader({}, "root").req_str("name")
    assert missing.value.path == "root.name"
    assert "missing required field" in str(missing.value)


@pytest.mark.parametrize("value", [True, 1.0, "1"])
def test_object_reader_rejects_bool_and_float_as_int(value: JSONValue) -> None:
    with pytest.raises(RecordError) as caught:
        ObjectReader({"n": value}, "root").req_int("n")
    assert caught.value.path == "root.n"


def test_object_reader_rejects_wrong_enum_and_lists_allowed_values() -> None:
    with pytest.raises(RecordError) as caught:
        ObjectReader({"unit": "dollars"}, "root").req_enum("unit", Unit)
    assert caught.value.path == "root.unit"
    message = str(caught.value)
    assert "tokens" in message
    assert "USD" in message


def test_object_reader_optional_policy() -> None:
    assert ObjectReader({"maybe": None}, "root").opt_str("maybe") is None
    with pytest.raises(RecordError):
        ObjectReader({}, "root").opt_str("maybe")


def test_object_reader_reads_decimals_and_timestamps() -> None:
    moment = datetime(2026, 1, 2, 3, 4, 5, 6, tzinfo=UTC)
    reader = ObjectReader(
        {"amount": "0.00000015", "at": "2026-01-02T03:04:05.000006Z"}, "root"
    )
    assert reader.req_decimal("amount") == Decimal("0.00000015")
    assert reader.req_timestamp("at") == moment
    reader.finish()


def test_integer_digit_boundary_serialization_and_loading() -> None:
    accepted = 10 ** (MAX_INT_DIGITS - 1)
    encoded = dumps_canonical({"n": accepted})
    assert loads_strict(encoded) == {"n": accepted}

    with pytest.raises(RecordError):
        dumps_canonical({"n": 10**MAX_INT_DIGITS})


def test_dumps_enforce_exact_encoded_byte_boundaries() -> None:
    value: JSONValue = {"é": "é"}
    canonical = '{"é":"é"}'.encode()
    pretty = '{\n  "é": "é"\n}\n'.encode()

    assert dumps_canonical(value) == canonical
    assert dumps_canonical(value, max_bytes=len(canonical)) == canonical
    with pytest.raises(RecordError):
        dumps_canonical(value, max_bytes=len(canonical) - 1)

    assert dumps_pretty(value) == pretty
    assert dumps_pretty(value, max_bytes=len(pretty)) == pretty
    with pytest.raises(RecordError):
        dumps_pretty(value, max_bytes=len(pretty) - 1)

    assert canonical == b'{"\xc3\xa9":"\xc3\xa9"}'
    assert len(canonical) == len('{"é":"é"}') + 2  # Two é characters.


def test_dumps_default_limit_includes_complete_pretty_output() -> None:
    value: JSONValue = {"text": "a" * MAX_INPUT_BYTES}
    with pytest.raises(RecordError):
        dumps_pretty(value)


@pytest.mark.parametrize(
    "text",
    ["1e1000000000", "1e-1000000000", "0E+100", "0E-100"],
)
def test_decimal_rejects_unbounded_exponents_before_formatting(text: str) -> None:
    with pytest.raises(RecordError):
        encode_decimal(Decimal(text), "amount")


def test_decimal_integer_digit_boundaries() -> None:
    accepted = "9" * MAX_MONEY_INTEGER_DIGITS
    assert encode_decimal(Decimal(accepted)) == accepted
    assert decode_decimal(accepted, "amount") == Decimal(accepted)

    with pytest.raises(RecordError):
        encode_decimal(Decimal("9" * (MAX_MONEY_INTEGER_DIGITS + 1)))
    with pytest.raises(RecordError):
        decode_decimal("9" * (MAX_MONEY_INTEGER_DIGITS + 1), "amount")


def test_decimal_fractional_digit_boundaries() -> None:
    accepted = "0." + "0" * (MAX_MONEY_FRACTION_DIGITS - 1) + "1"
    assert encode_decimal(Decimal(accepted)) == accepted
    assert decode_decimal(accepted, "amount") == Decimal(accepted)

    rejected = "0." + "0" * MAX_MONEY_FRACTION_DIGITS + "1"
    with pytest.raises(RecordError):
        encode_decimal(Decimal(rejected))
    with pytest.raises(RecordError):
        decode_decimal(rejected, "amount")


def test_decimal_exponent_magnitude_boundaries() -> None:
    accepted = "1" + "0" * (MAX_MONEY_INTEGER_DIGITS - 1)
    assert encode_decimal(Decimal("1E+63")) == accepted
    with pytest.raises(RecordError):
        encode_decimal(Decimal("1E+64"))


def test_duplicate_credential_value_pattern_key_is_redacted() -> None:
    secret = "sk-or-v1-" + "0" * 32
    text = '{"outer":{"' + secret + '":1,"' + secret + '":2}}'
    with pytest.raises(MalformedJSONError) as caught:
        loads_strict(text)
    assert caught.value.path == "outer.<redacted>"
    assert secret not in str(caught.value)
    assert secret not in caught.value.path
