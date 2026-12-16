"""Strict JSON loading, canonical serialization, and shared value limits.

Canonical JSON rules (sufficient for independent reproduction of hashes):

* Objects are mappings with exact ``str`` keys; arrays are lists or tuples;
  scalars are ``None``, ``bool``, exact ``int``, finite ``float``, and ``str``.
  Mappings (including ``MappingProxyType``) are accepted as objects and tuples
  are serialized as arrays.  Decimal values are never canonical JSON: money
  is encoded explicitly as a decimal string with :func:`encode_decimal`.
* Object keys are sorted by Python string ordering, which is Unicode code
  point order.  Output uses ``separators=(",", ":")`` for canonical bytes,
  ``ensure_ascii=False``, and UTF-8 encoding.  Floats use Python's JSON
  shortest round-trip representation.  NaN and infinities are rejected.
* Canonical output is indented by two spaces with a trailing newline for
  :func:`dumps_pretty`; :func:`dumps_canonical` has neither.
* Container nesting is limited to ``MAX_DEPTH`` (the outermost container has
  depth 1).  Cyclic values are rejected.

Resource and representation limits (the single authoritative definitions):

* ``MAX_INPUT_BYTES`` is 16 MiB.  It limits strict loader input and, by
  default, the encoded bytes returned by :func:`dumps_canonical` and
  :func:`dumps_pretty`.  The dump limit includes all JSON syntax, indentation,
  the trailing newline for pretty output, and the complete record envelope.
* ``MAX_DEPTH`` is 64 container levels for loading and canonical
  serialization.  ``MAX_PARAMETER_DEPTH`` is 32 levels for model-parameter
  structures, leaving headroom for record envelopes and fingerprint wrappers.
* ``MAX_INT_DIGITS`` is 4300 decimal digits for any integer accepted by a
  record constructor or canonical serializer.  ``MAX_MONEY_INTEGER_DIGITS``
  and ``MAX_MONEY_FRACTION_DIGITS`` are both 64 for exact monetary Decimals.

Strict loading accepts only exact ``bytes`` or exact ``str`` input (subclasses
are rejected).  Byte input is size-checked before strict UTF-8 decoding; a
leading U+FEFF byte-order mark is rejected.  String input is UTF-8 encoded
strictly, so lone surrogates are rejected, and the resulting byte length is
checked.  The top-level JSON value must be an object.  Duplicate keys at any
nesting level, NaN/Infinity tokens, non-finite float results, oversized
integers, excessive nesting, and malformed JSON are rejected.

Top-level record construction enforces the invariant **constructed ⇒
dumpable ⇒ loadable by the default loader**: a successfully constructed
record's pretty serialization fits within ``MAX_INPUT_BYTES``, and the
default top-level dump functions use the same pretty serialization.
"""

import hashlib
import json
import math
import re
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Context, Decimal, InvalidOperation
from enum import StrEnum
from typing import Literal, NoReturn, cast, overload

from model_benchmarks.errors import MalformedJSONError, RecordError

type JSONScalar = None | bool | int | float | str
type JSONValue = JSONScalar | list[JSONValue] | dict[str, JSONValue]
type DecimalJSONValue = (
    None
    | bool
    | int
    | Decimal
    | str
    | list[DecimalJSONValue]
    | dict[str, DecimalJSONValue]
)
type FrozenJSON = (
    None | bool | int | float | str | tuple[FrozenJSON, ...] | Mapping[str, FrozenJSON]
)

MAX_INPUT_BYTES = 16 * 1024 * 1024
MAX_DEPTH = 64
MAX_INT_DIGITS = 4300
MAX_DECIMAL_TOKEN_CHARS = 160
MAX_MONEY_INTEGER_DIGITS = 64
MAX_MONEY_FRACTION_DIGITS = 64

# Model-parameter structures are nested inside the record envelope and the
# fingerprint wrappers, so their limit must leave ample headroom below
# MAX_DEPTH.  This guarantees that every accepted parameter structure can be
# canonically serialized and loaded back.
MAX_PARAMETER_DEPTH = 32

# Comparison is deliberately used instead of converting integers to strings:
# Python itself enforces a safety limit on very large int-to-str conversions.
_MAX_INT_ABS_EXCLUSIVE = 10**MAX_INT_DIGITS

_TIMESTAMP_RE = re.compile(
    r"^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):"
    r"([0-9]{2})\.([0-9]{6})Z$"
)
_DECIMAL_RE = re.compile(r"^(0|[1-9][0-9]*)(\.[0-9]+)?$")

# Decimal(string, context) is exact; unlike create_decimal it never rounds.
# Explicit traps isolate construction failures and flags from the caller.
_PARSE_CONTEXT = Context(traps=[InvalidOperation])

# Recognizable credential values.  These patterns are shared with the schema
# credential guard so path redaction applies the exact same value rules.
_SK_VALUE_RE = re.compile(r"sk-[A-Za-z0-9_-]{16,}")
_GHP_VALUE_RE = re.compile(r"ghp_[A-Za-z0-9]{16,}")
_GITHUB_PAT_VALUE_RE = re.compile(r"github_pat_[A-Za-z0-9_]{16,}")
_AKIA_VALUE_RE = re.compile(r"AKIA[A-Z0-9]{16}")
_BEARER_VALUE_RE = re.compile(r"Bearer \S", re.IGNORECASE)

_REDACTED_PATH_KEY = "<redacted>"


def has_credential_value_pattern(value: str) -> bool:
    """Return whether ``value`` matches a recognizable credential form."""
    if _SK_VALUE_RE.match(value) is not None:
        return True
    if _BEARER_VALUE_RE.match(value) is not None:
        return True
    if _GHP_VALUE_RE.match(value) is not None:
        return True
    if _GITHUB_PAT_VALUE_RE.match(value) is not None:
        return True
    if _AKIA_VALUE_RE.match(value) is not None:
        return True
    return value.startswith("-----BEGIN") and "PRIVATE KEY" in value


def redact_path_key(key: str) -> str:
    """Return a safe path component for a credential-like value-pattern key."""
    if has_credential_value_pattern(key):
        return _REDACTED_PATH_KEY
    return key


def _join_path(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _join_path_with_redacted_key(path: str, key: str) -> str:
    return _join_path(path, redact_path_key(key))


def _index_path(path: str, index: int) -> str:
    return f"{path}[{index}]" if path else f"[{index}]"


class _DuplicateKey:
    __slots__ = ("key",)

    def __init__(self, key: str) -> None:
        self.key = key


def _object_pairs(pairs: list[tuple[str, object]]) -> object:
    seen: set[str] = set()
    for key, _value in pairs:
        if key in seen:
            return _DuplicateKey(key)
        seen.add(key)
    return dict(pairs)


def _reject_constant(text: str) -> NoReturn:
    raise MalformedJSONError("non-finite numeric constant is not allowed")


def _parse_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise MalformedJSONError("non-finite floating-point number is not allowed")
    return value


def _parse_decimal(text: str) -> Decimal:
    if len(text) > MAX_DECIMAL_TOKEN_CHARS:
        raise MalformedJSONError("decimal token exceeds the configured character limit")
    try:
        value = Decimal(text, _PARSE_CONTEXT)
    except ArithmeticError, ValueError:
        # Raise outside the handler so no constructor diagnostics are retained.
        pass
    else:
        if not value.is_finite():
            raise MalformedJSONError("non-finite decimal number is not allowed")
        try:
            ensure_decimal_bounds(value, "")
        except RecordError:
            pass
        else:
            return value
    raise MalformedJSONError("decimal number exceeds the supported bounds")


def _make_parse_int(max_int_digits: int) -> Callable[[str], int]:
    def parse_int(text: str) -> int:
        digits = text[1:] if text.startswith("-") else text
        if len(digits) > max_int_digits:
            raise MalformedJSONError("integer exceeds the configured digit limit")
        try:
            return int(text)
        except ValueError as exc:
            raise MalformedJSONError(
                "integer exceeds the configured digit limit"
            ) from exc

    return parse_int


def _check_nesting_depth(text: str, max_depth: int) -> None:
    depth = 0
    in_string = False
    escaped = False
    for char in text:
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            if depth > max_depth:
                raise MalformedJSONError("maximum nesting depth exceeded")
        elif char in "]}":
            depth -= 1


def _check_duplicate_markers(node: object, path: str = "") -> None:
    if isinstance(node, _DuplicateKey):
        raise MalformedJSONError(
            "duplicate object key", _join_path_with_redacted_key(path, node.key)
        )
    if isinstance(node, dict):
        for key, value in cast(dict[str, object], node).items():
            _check_duplicate_markers(value, _join_path_with_redacted_key(path, key))
    elif isinstance(node, list):
        for index, value in enumerate(cast(list[object], node)):
            _check_duplicate_markers(value, _index_path(path, index))


def _check_unicode_string(value: str, path: str) -> None:
    try:
        value.encode("utf-8", "strict")
    except UnicodeEncodeError as exc:
        raise MalformedJSONError("string is not valid UTF-8", path) from exc


def _check_unicode_strings(node: object, path: str = "") -> None:
    if isinstance(node, str):
        _check_unicode_string(node, path)
        return
    if isinstance(node, dict):
        for key, value in cast(dict[str, object], node).items():
            _check_unicode_string(key, _join_path_with_redacted_key(path, key))
            _check_unicode_strings(value, _join_path_with_redacted_key(path, key))
    elif isinstance(node, list):
        for index, value in enumerate(cast(list[object], node)):
            _check_unicode_strings(value, _index_path(path, index))


@overload
def loads_strict(
    data: bytes | str,
    *,
    max_bytes: int = MAX_INPUT_BYTES,
    max_depth: int = MAX_DEPTH,
    max_int_digits: int = MAX_INT_DIGITS,
    parse_float_decimal: Literal[False] = False,
) -> JSONValue: ...


@overload
def loads_strict(
    data: bytes | str,
    *,
    max_bytes: int = MAX_INPUT_BYTES,
    max_depth: int = MAX_DEPTH,
    max_int_digits: int = MAX_INT_DIGITS,
    parse_float_decimal: Literal[True],
) -> DecimalJSONValue: ...


@overload
def loads_strict(
    data: bytes | str,
    *,
    max_bytes: int = MAX_INPUT_BYTES,
    max_depth: int = MAX_DEPTH,
    max_int_digits: int = MAX_INT_DIGITS,
    parse_float_decimal: bool,
) -> JSONValue | DecimalJSONValue: ...


def loads_strict(
    data: bytes | str,
    *,
    max_bytes: int = MAX_INPUT_BYTES,
    max_depth: int = MAX_DEPTH,
    max_int_digits: int = MAX_INT_DIGITS,
    parse_float_decimal: bool = False,
) -> JSONValue | DecimalJSONValue:
    """Parse strict JSON from bytes or text and return the top-level object.

    The input type must be exactly ``bytes`` or exactly ``str``; other types,
    including ``bytearray`` and subclasses of ``bytes``/``str``, raise
    ``MalformedJSONError``.  The top-level JSON value must be an object.
    ``parse_float_decimal`` must be exactly a bool or raises
    ``MalformedJSONError``. When true, fractional/exponent tokens become exact
    Decimals, limited to ``MAX_DECIMAL_TOKEN_CHARS`` and general Decimal bounds;
    negative values are allowed. Integers and default float parsing are unchanged.
    """
    if type(parse_float_decimal) is not bool:
        raise MalformedJSONError("parse_float_decimal must be a bool")
    if type(data) is bytes:
        if len(data) > max_bytes:
            raise MalformedJSONError("input exceeds the configured byte limit")
        try:
            text = data.decode("utf-8", "strict")
        except UnicodeDecodeError as exc:
            raise MalformedJSONError("input is not valid UTF-8") from exc
    elif type(data) is str:
        try:
            encoded = data.encode("utf-8", "strict")
        except UnicodeEncodeError as exc:
            raise MalformedJSONError("input contains an unpaired surrogate") from exc
        if len(encoded) > max_bytes:
            raise MalformedJSONError("input exceeds the configured byte limit")
        text = data
    else:
        raise MalformedJSONError("unsupported input type")

    if text.startswith("\ufeff"):
        raise MalformedJSONError("leading byte-order mark is not allowed")

    _check_nesting_depth(text, max_depth)

    try:
        parsed: object = json.loads(
            text,
            object_pairs_hook=_object_pairs,
            parse_constant=_reject_constant,
            parse_float=_parse_decimal if parse_float_decimal else _parse_float,
            parse_int=_make_parse_int(max_int_digits),
        )
    except MalformedJSONError:
        raise
    except json.JSONDecodeError as exc:
        raise MalformedJSONError("malformed JSON input") from exc
    except UnicodeDecodeError as exc:
        raise MalformedJSONError("input is not valid UTF-8") from exc
    except ValueError as exc:
        raise MalformedJSONError("malformed JSON input") from exc
    except RecursionError as exc:
        raise MalformedJSONError("JSON nesting is too deep to parse") from exc

    _check_duplicate_markers(parsed)
    if type(parsed) is not dict:
        raise MalformedJSONError("top-level JSON value must be an object")
    _check_unicode_strings(parsed)
    return cast(JSONValue | DecimalJSONValue, parsed)


def ensure_utf8(value: str, path: str) -> None:
    """Require a string to be strictly UTF-8 encodable."""
    try:
        value.encode("utf-8", "strict")
    except UnicodeEncodeError as exc:
        raise RecordError("string is not valid UTF-8", path) from exc


def ensure_int_digits(value: int, path: str) -> None:
    """Require an integer to fit the configured decimal-digit limit."""
    if abs(value) >= _MAX_INT_ABS_EXCLUSIVE:
        raise RecordError("integer exceeds the configured digit limit", path)


def _to_plain(
    value: object,
    *,
    path: str = "",
    depth: int = 0,
    seen: set[int] | None = None,
) -> JSONValue:
    if value is None or type(value) is bool:
        return cast(JSONValue, value)
    if type(value) is int:
        ensure_int_digits(value, path)
        return cast(JSONValue, value)
    if type(value) is str:
        ensure_utf8(value, path)
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise RecordError("non-finite float is not allowed", path)
        return value
    if isinstance(value, (list, tuple)):
        if depth + 1 > MAX_DEPTH:
            raise RecordError("maximum nesting depth exceeded", path)
        seen = set() if seen is None else seen
        identity = id(value)
        if identity in seen:
            raise RecordError("cyclic value is not allowed", path)
        seen.add(identity)
        try:
            return [
                _to_plain(
                    item, path=_index_path(path, index), depth=depth + 1, seen=seen
                )
                for index, item in enumerate(
                    cast(list[object] | tuple[object, ...], value)
                )
            ]
        finally:
            seen.remove(identity)
    if isinstance(value, Mapping):
        if depth + 1 > MAX_DEPTH:
            raise RecordError("maximum nesting depth exceeded", path)
        seen = set() if seen is None else seen
        identity = id(value)
        if identity in seen:
            raise RecordError("cyclic value is not allowed", path)
        seen.add(identity)
        try:
            result: dict[str, JSONValue] = {}
            for key, item in cast(Mapping[object, object], value).items():
                if type(key) is not str:
                    raise RecordError("object key must be a string", path)
                child_path = _join_path_with_redacted_key(path, key)
                ensure_utf8(key, child_path)
                result[key] = _to_plain(
                    item,
                    path=child_path,
                    depth=depth + 1,
                    seen=seen,
                )
            return result
        finally:
            seen.remove(identity)
    raise RecordError("unsupported value type for canonical JSON", path)


def _dump_bytes(
    obj: JSONValue, *, pretty: bool, max_bytes: int = MAX_INPUT_BYTES
) -> bytes:
    if type(max_bytes) is not int or max_bytes < 0:
        raise RecordError("max_bytes must be a non-negative integer")
    plain = _to_plain(obj)
    try:
        if pretty:
            text = json.dumps(
                plain,
                sort_keys=True,
                indent=2,
                ensure_ascii=False,
                allow_nan=False,
            )
            encoded = (text + "\n").encode("utf-8")
        else:
            text = json.dumps(
                plain,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
                allow_nan=False,
            )
            encoded = text.encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise RecordError("value cannot be serialized as canonical JSON") from exc
    if len(encoded) > max_bytes:
        raise RecordError("serialized JSON exceeds the configured byte limit")
    return encoded


def dumps_canonical(obj: JSONValue, *, max_bytes: int = MAX_INPUT_BYTES) -> bytes:
    """Return canonical UTF-8 JSON bytes for ``obj``.

    The complete encoded output must fit within ``max_bytes`` (16 MiB by
    default), matching the default strict-loader input limit.
    """
    return _dump_bytes(obj, pretty=False, max_bytes=max_bytes)


def dumps_pretty(obj: JSONValue, *, max_bytes: int = MAX_INPUT_BYTES) -> bytes:
    """Return human-readable canonical UTF-8 JSON bytes with a final newline.

    The complete encoded output, including indentation and the trailing
    newline, must fit within ``max_bytes`` (16 MiB by default).
    """
    return _dump_bytes(obj, pretty=True, max_bytes=max_bytes)


def sha256_hex(data: bytes) -> str:
    """Return the lowercase SHA-256 hex digest of raw bytes.

    Only exact ``bytes`` are accepted; ``bytearray`` and ``memoryview`` are
    rejected with ``TypeError``.
    """
    if type(data) is not bytes:
        raise TypeError("data must be bytes")
    return hashlib.sha256(data).hexdigest()


def fingerprint(obj: JSONValue) -> str:
    """Return the SHA-256 hex digest of canonical JSON for ``obj``."""
    return sha256_hex(dumps_canonical(obj))


def encode_timestamp(dt: datetime) -> str:
    """Encode an aware UTC datetime as ``YYYY-MM-DDTHH:MM:SS.ffffffZ``.

    Naive datetimes and any timezone whose UTC offset is not zero are
    rejected.  Non-``datetime`` input (including ``date``) raises
    ``RecordError``.
    """
    if not isinstance(dt, datetime):
        raise RecordError("timestamp must be a datetime")
    if dt.tzinfo is None:
        raise RecordError("timestamp must be timezone-aware UTC")
    offset = dt.utcoffset()
    if offset is None or offset != timedelta(0):
        raise RecordError("timestamp must be timezone-aware UTC")
    return (
        f"{dt.year:04d}-{dt.month:02d}-{dt.day:02d}T"
        f"{dt.hour:02d}:{dt.minute:02d}:{dt.second:02d}."
        f"{dt.microsecond:06d}Z"
    )


def decode_timestamp(s: str, path: str) -> datetime:
    """Decode the exact timestamp format produced by :func:`encode_timestamp`."""
    if type(s) is not str:
        raise RecordError("timestamp must be a string", path)
    match = _TIMESTAMP_RE.fullmatch(s)
    if match is None:
        raise RecordError("invalid UTC timestamp format", path)
    year, month, day, hour, minute, second, microsecond = (
        int(part) for part in match.groups()
    )
    try:
        return datetime(
            year,
            month,
            day,
            hour,
            minute,
            second,
            microsecond,
            tzinfo=UTC,
        )
    except ValueError as exc:
        raise RecordError("invalid UTC timestamp", path) from exc


def ensure_decimal_bounds(value: Decimal, path: str) -> None:
    """Require a finite Decimal to fit the monetary magnitude limits.

    The checks operate on ``as_tuple()`` so huge exponents are rejected before
    any potentially enormous fixed-point string is formatted.  A non-zero
    coefficient may have at most 64 integer and 64 fractional digits.  A zero
    coefficient may have an exponent in the inclusive range -64 through 64.
    """
    _sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):
        # Finiteness is checked by callers; this guard keeps type checkers and
        # future Decimal special values from reaching arithmetic below.
        raise RecordError("decimal value must be finite", path)
    if not any(digits):
        if exponent > MAX_MONEY_INTEGER_DIGITS or exponent < -MAX_MONEY_FRACTION_DIGITS:
            raise RecordError(
                "decimal value exceeds the configured magnitude limits", path
            )
        return
    if exponent < -MAX_MONEY_FRACTION_DIGITS:
        raise RecordError(
            "decimal value exceeds the configured fractional-digit limit", path
        )
    if len(digits) + exponent > MAX_MONEY_INTEGER_DIGITS:
        raise RecordError(
            "decimal value exceeds the configured integer-digit limit", path
        )


def encode_decimal(d: Decimal, path: str = "") -> str:
    """Encode a finite, non-negative Decimal without an exponent.

    Exact digits are preserved.  Negative values, including the negative-sign
    representation ``Decimal("-0")``, NaN, and infinities are rejected.  The
    magnitude checks run before fixed-point formatting, so huge exponents
    cannot cause large allocations.
    """
    if not isinstance(d, Decimal):
        raise RecordError("decimal value must be a Decimal", path)
    if not d.is_finite():
        raise RecordError("decimal value must be finite", path)
    if d.is_signed():
        raise RecordError("decimal value must be non-negative", path)
    ensure_decimal_bounds(d, path)
    return format(d, "f")


def decode_decimal(s: str, path: str) -> Decimal:
    """Decode a plain non-negative decimal string.

    Accepted form is ``0`` or a non-zero-leading integer part, optionally
    followed by a fractional part with at least one digit.  Exponents, signs,
    surrounding whitespace, and empty strings are rejected.  Integer and
    fractional parts are limited to 64 digits before constructing a Decimal.
    """
    if type(s) is not str:
        raise RecordError("decimal value must be a string", path)
    match = _DECIMAL_RE.fullmatch(s)
    if match is None:
        raise RecordError("invalid decimal string", path)
    integer_part, fractional_part = match.groups()
    if len(integer_part) > MAX_MONEY_INTEGER_DIGITS:
        raise RecordError(
            "decimal value exceeds the configured integer-digit limit", path
        )
    if (
        fractional_part is not None
        and len(fractional_part) - 1 > MAX_MONEY_FRACTION_DIGITS
    ):
        raise RecordError(
            "decimal value exceeds the configured fractional-digit limit", path
        )
    return Decimal(s)


class ObjectReader:
    """Read a JSON object while tracking which keys have been consumed.

    Optional-field policy: every declared field must be present.  ``opt_*``
    methods accept an explicit JSON ``null`` for absence and return ``None``;
    a missing key is still an error.  This keeps serialized records complete
    and makes absent optional values distinguishable from omitted fields.
    """

    def __init__(self, obj: object, path: str = "") -> None:
        if type(obj) is not dict:
            raise RecordError("expected JSON object", path)
        for key in cast(dict[object, object], obj):
            if type(key) is not str:
                raise RecordError("object key must be a string", path)
        self._obj = cast(dict[str, JSONValue], obj)
        self._path = path
        self._consumed: set[str] = set()

    @property
    def path(self) -> str:
        return self._path

    def field_path(self, key: str) -> str:
        return _join_path_with_redacted_key(self._path, key)

    def _take(self, key: str) -> JSONValue:
        if key not in self._obj:
            raise RecordError("missing required field", self.field_path(key))
        self._consumed.add(key)
        return self._obj[key]

    def req_str(self, key: str, *, nonempty: bool = True) -> str:
        value = self._take(key)
        if type(value) is not str:
            raise RecordError("expected a string", self.field_path(key))
        if nonempty and value == "":
            raise RecordError("string must be non-empty", self.field_path(key))
        return value

    def opt_str(self, key: str) -> str | None:
        value = self._take(key)
        if value is None:
            return None
        if type(value) is not str:
            raise RecordError("expected a string or null", self.field_path(key))
        return value

    def req_int(self, key: str, *, minimum: int | None = None) -> int:
        value = self._take(key)
        if type(value) is not int:
            raise RecordError("expected an integer", self.field_path(key))
        if minimum is not None and value < minimum:
            raise RecordError(
                f"integer must be at least {minimum}", self.field_path(key)
            )
        return value

    def opt_int(self, key: str, *, minimum: int | None = None) -> int | None:
        value = self._take(key)
        if value is None:
            return None
        if type(value) is not int:
            raise RecordError("expected an integer or null", self.field_path(key))
        if minimum is not None and value < minimum:
            raise RecordError(
                f"integer must be at least {minimum}", self.field_path(key)
            )
        return value

    def req_bool(self, key: str) -> bool:
        value = self._take(key)
        if type(value) is not bool:
            raise RecordError("expected a boolean", self.field_path(key))
        return value

    def req_enum[E: StrEnum](self, key: str, enum_type: type[E]) -> E:
        value = self._take(key)
        allowed = ", ".join(member.value for member in enum_type)
        if type(value) is not str:
            raise RecordError(
                f"invalid {enum_type.__name__} value; allowed: {allowed}",
                self.field_path(key),
            )
        try:
            return enum_type(value)
        except ValueError as exc:
            raise RecordError(
                f"invalid {enum_type.__name__} value; allowed: {allowed}",
                self.field_path(key),
            ) from exc

    def req_list(self, key: str) -> list[JSONValue]:
        value = self._take(key)
        if type(value) is not list:
            raise RecordError("expected an array", self.field_path(key))
        return value

    def req_obj(self, key: str) -> ObjectReader:
        value = self._take(key)
        if type(value) is not dict:
            raise RecordError("expected an object", self.field_path(key))
        return ObjectReader(value, self.field_path(key))

    def opt_obj(self, key: str) -> ObjectReader | None:
        value = self._take(key)
        if value is None:
            return None
        if type(value) is not dict:
            raise RecordError("expected an object or null", self.field_path(key))
        return ObjectReader(value, self.field_path(key))

    def req_value(self, key: str) -> JSONValue:
        return self._take(key)

    def req_decimal(self, key: str) -> Decimal:
        value = self._take(key)
        return decode_decimal(cast(str, value), self.field_path(key))

    def opt_decimal(self, key: str) -> Decimal | None:
        value = self._take(key)
        if value is None:
            return None
        return decode_decimal(cast(str, value), self.field_path(key))

    def req_timestamp(self, key: str) -> datetime:
        value = self._take(key)
        return decode_timestamp(cast(str, value), self.field_path(key))

    def finish(self) -> None:
        unknown = sorted(set(self._obj) - self._consumed)
        if not unknown:
            return
        paths = [self.field_path(key) for key in unknown]
        if len(paths) == 1:
            raise RecordError("unknown field", paths[0])
        raise RecordError(
            "unknown fields: " + ", ".join(paths),
            self._path,
        )
