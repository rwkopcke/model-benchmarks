"""Independent, host-only B1 reference and inert-record judge (no candidate code).

Public API for independent controls:
``load_hidden_assets() -> tuple[JSONObject, JSONObject, JSONObject]`` returns
fresh manifest, cases document, and expectations document, respectively.
``judge(record: bytes | str | JSONObject, cases: JSONObject,
expected: JSONObject) -> JudgeResult`` is pure and validates the whole record
before producing counts. Documents are the complete §7 JSON objects, not lists.
The cases hash is computed from their canonical pretty serialization.
``OutcomeRecordError`` rejects invalid records without partial results.
``Reason`` is the closed reason-code StrEnum. Frozen ``JudgeResult`` contains
``counts``, ``outcome``, ``per_class`` and ordered ``verdicts``; each verdict has
``case_id``, ``verdict``, ``reason`` and ``d`` (None when no finite U comparison
is possible). Counts expose total, passed, failed and unexecuted.

Only this module's positive binomial reference derives acceptance answers.
No tester generator is imported or consulted. Hidden data remain host-only.
"""

import math
import re
import struct
from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)
from enum import StrEnum
from fractions import Fraction
from functools import lru_cache
from pathlib import Path
from typing import Literal, cast

import pytest

from model_benchmarks import jsonio

type JSONObject = dict[str, jsonio.JSONValue]
type Verdict = Literal["PASS", "FAIL", "UNEXECUTED"]
type Aggregate = Literal["PASS", "FAIL", "NOT_EVALUATED"]

ASSET_DIR = Path(__file__).resolve().parents[1] / "benchmarks/b1/r1/hidden"
POLICY: JSONObject = {
    "version": 1,
    "base_ulps": 8,
    "ulps_per_unit_y": 4,
    "subnormal_rule": "exact",
    "overflow_exclusion_log2_rel": -30,
}
MAX_FLOAT = float.fromhex("0x1.fffffffffffffp+1023")
MAX_EXACT = Fraction(MAX_FLOAT)
MIN_NORMAL = float.fromhex("0x1.0000000000000p-1022")
MARGIN = Fraction(1, 10**60)
K_MAX = 20000


class Reason(StrEnum):
    MISSING_OUTCOME = "MISSING_OUTCOME"
    NOT_RUN = "NOT_RUN"
    EXPECTED_VALUE_GOT_EXCEPTION = "EXPECTED_VALUE_GOT_EXCEPTION"
    WRONG_RETURN_TYPE = "WRONG_RETURN_TYPE"
    NONFINITE_RETURN = "NONFINITE_RETURN"
    ZERO_FOR_NONZERO = "ZERO_FOR_NONZERO"
    SIGN_ERROR = "SIGN_ERROR"
    NOT_EXACT = "NOT_EXACT"
    ULP_EXCEEDED = "ULP_EXCEEDED"
    OK = "OK"
    EXPECTED_VALUE_ERROR_GOT_RETURN = "EXPECTED_VALUE_ERROR_GOT_RETURN"
    EXPECTED_OVERFLOW_GOT_RETURN = "EXPECTED_OVERFLOW_GOT_RETURN"
    WRONG_EXCEPTION_TYPE = "WRONG_EXCEPTION_TYPE"


class OutcomeRecordError(ValueError):
    """The entire inert record is invalid; no case counts were produced."""


@dataclass(frozen=True)
class Counts:
    total: int
    passed: int
    failed: int
    unexecuted: int


@dataclass(frozen=True)
class CaseVerdict:
    case_id: str
    verdict: Verdict
    reason: Reason
    d: int | None


@dataclass(frozen=True)
class JudgeResult:
    outcome: Aggregate
    counts: Counts
    per_class: dict[str, Counts]
    verdicts: tuple[CaseVerdict, ...]


def _obj(value: object) -> JSONObject:
    if type(value) is not dict:
        raise ValueError("expected object")
    return cast(JSONObject, value)


def _array(value: object) -> list[jsonio.JSONValue]:
    if type(value) is not list:
        raise ValueError("expected array")
    return cast(list[jsonio.JSONValue], value)


def _text(value: object) -> str:
    if type(value) is not str:
        raise ValueError("expected string")
    return value


def _integer(value: object) -> int:
    if type(value) is not int:
        raise ValueError("expected integer")
    return value


def _fields(obj: JSONObject, names: str) -> None:
    if set(obj) != set(names.split()):
        raise ValueError("unknown or missing fields")


def _hex(value: object) -> float:
    text = _text(value)
    number = float.fromhex(text)
    if number.hex() != text:
        raise ValueError("noncanonical float hex")
    return number


def _rows(document: JSONObject, key: str) -> list[JSONObject]:
    return [_obj(row) for row in _array(document[key])]


def load_hidden_assets() -> tuple[JSONObject, JSONObject, JSONObject]:
    """Read fresh strict-JSON documents: (manifest, cases, expected)."""
    return (
        _obj(jsonio.loads_strict((ASSET_DIR / "manifest.json").read_bytes())),
        _obj(jsonio.loads_strict((ASSET_DIR / "acceptance_cases.json").read_bytes())),
        _obj(jsonio.loads_strict((ASSET_DIR / "expected_results.json").read_bytes())),
    )


def ordinal(value: float) -> int:
    """IEEE ordinal, identifying signed zeros as specified in §5."""
    bits = int.from_bytes(struct.pack(">d", value), "big")
    magnitude = bits & 0x7FFF_FFFF_FFFF_FFFF
    return -magnitude if bits >> 63 else magnitude


def _validate_record(record: JSONObject, cases: JSONObject) -> dict[str, JSONObject]:
    _fields(
        record,
        "record_type schema_version benchmark_id revision cases_sha256 outcomes",
    )
    for key, target in (
        ("record_type", "b1_outcome_set"),
        ("schema_version", 1),
        ("benchmark_id", "b1"),
        ("revision", 1),
    ):
        if type(record[key]) is not type(target) or record[key] != target:
            raise ValueError("wrong record identity")
    if record["cases_sha256"] != jsonio.sha256_hex(jsonio.dumps_pretty(cases)):
        raise ValueError("cases hash mismatch")
    ids = {_text(c["case_id"]) for c in _rows(cases, "cases")}
    indexed: dict[str, JSONObject] = {}
    for item in _rows(record, "outcomes"):
        case_id = _text(item.get("case_id"))
        if case_id not in ids or case_id in indexed:
            raise ValueError("unknown or duplicate case id")
        kind = item.get("kind")
        if kind == "return":
            _fields(item, "case_id kind value_type float_hex type_name")
            if len(_text(item["type_name"])) > 200:
                raise ValueError("type name too long")
            if item["value_type"] == "float":
                _hex(item["float_hex"])
            elif item["value_type"] != "other" or item["float_hex"] is not None:
                raise ValueError("inconsistent return fields")
        elif kind == "raise":
            _fields(
                item, "case_id kind exception_type is_value_error is_overflow_error"
            )
            if len(_text(item["exception_type"])) > 200:
                raise ValueError("exception name too long")
            if any(
                type(item[k]) is not bool
                for k in ("is_value_error", "is_overflow_error")
            ):
                raise ValueError("exception flags must be booleans")
        elif kind == "not_run":
            _fields(item, "case_id kind reason")
            if item["reason"] not in (
                "harness_error",
                "import_failure",
                "not_attempted",
            ):
                raise ValueError("unknown not_run reason")
        else:
            raise ValueError("unknown outcome kind")
        indexed[case_id] = item
    return indexed


def _verdict(expected: JSONObject, actual: JSONObject | None) -> CaseVerdict:
    reason = Reason.OK
    d: int | None = None
    status: Verdict = "FAIL"
    if actual is None:
        reason, status = Reason.MISSING_OUTCOME, "UNEXECUTED"
    elif actual["kind"] == "not_run":
        reason, status = Reason.NOT_RUN, "UNEXECUTED"
    elif expected["expect"] == "value":
        if actual["kind"] == "raise":
            reason = Reason.EXPECTED_VALUE_GOT_EXCEPTION
        elif actual["value_type"] == "other":
            reason = Reason.WRONG_RETURN_TYPE
        else:
            candidate = _hex(actual["float_hex"])
            reference = _hex(expected["rounded_hex"])
            rule = expected["match"]
            if math.isfinite(candidate) and rule == "ulp":
                d = abs(ordinal(candidate) - ordinal(reference))
            if not math.isfinite(candidate):
                reason = Reason.NONFINITE_RETURN
            elif reference > 0 and candidate == 0:
                reason = Reason.ZERO_FOR_NONZERO
            elif candidate < 0 or (
                rule == "zero_pos" and math.copysign(1, candidate) < 0
            ):
                reason = Reason.SIGN_ERROR
            elif rule in ("exact", "zero_pos", "zero_any") and not (
                candidate == 0
                if rule == "zero_any"
                else float(candidate).hex() == float(reference).hex()
            ):
                reason = Reason.NOT_EXACT
            elif rule == "ulp" and d is not None and d > _integer(expected["tol_ulps"]):
                reason = Reason.ULP_EXCEEDED
    elif actual["kind"] == "return":
        reason = (
            Reason.EXPECTED_VALUE_ERROR_GOT_RETURN
            if expected["expect"] == "value_error"
            else Reason.EXPECTED_OVERFLOW_GOT_RETURN
        )
    elif not (
        actual["is_value_error"] and not actual["is_overflow_error"]
        if expected["expect"] == "value_error"
        else actual["is_overflow_error"] and not actual["is_value_error"]
    ):
        reason = Reason.WRONG_EXCEPTION_TYPE
    if reason == Reason.OK:
        status = "PASS"
    return CaseVerdict(_text(expected["case_id"]), status, reason, d)


def _counts(verdicts: list[CaseVerdict]) -> Counts:
    counts = Counter(v.verdict for v in verdicts)
    return Counts(len(verdicts), counts["PASS"], counts["FAIL"], counts["UNEXECUTED"])


def judge(
    record: bytes | str | JSONObject, cases: JSONObject, expected: JSONObject
) -> JudgeResult:
    """Validate an inert §6 record, then return deterministic ordered verdicts.

    All inputs are untouched. Object records traverse the same strict JSON
    loader as bytes records. No filesystem or candidate execution is involved.
    """
    try:
        encoded = (
            record
            if isinstance(record, (bytes, str))
            else jsonio.dumps_canonical(record)
        )
        parsed = _obj(jsonio.loads_strict(encoded))
        actual = _validate_record(parsed, cases)
    except (ValueError, TypeError, ArithmeticError, RecursionError) as exc:
        raise OutcomeRecordError("invalid B1 outcome record") from exc
    verdicts = [
        _verdict(row, actual.get(_text(row["case_id"])))
        for row in _rows(expected, "results")
    ]
    counts = _counts(verdicts)
    classes = {
        _text(c["case_id"]): _text(c["case_class"]) for c in _rows(cases, "cases")
    }
    per_class = {
        name: _counts([v for v in verdicts if classes[v.case_id] == name])
        for name in sorted(set(classes.values()))
    }
    outcome: Aggregate = (
        "FAIL" if counts.failed else "NOT_EVALUATED" if counts.unexecuted else "PASS"
    )
    return JudgeResult(outcome, counts, per_class, tuple(verdicts))


def _context(precision: int) -> Context:
    return Context(
        prec=precision,
        rounding=ROUND_HALF_EVEN,
        Emin=-999999,
        Emax=999999,
        traps=[InvalidOperation, DivisionByZero, Overflow],
    )


def _log1p(t: Decimal, precision: int) -> Decimal:
    """Coder's alternating series: never add tiny t to one."""
    if t >= Decimal("0.001"):
        return (1 + t).ln()
    if not t:
        return t
    power = t
    total = t
    threshold = Decimal(10) ** (-precision - 5) * t
    for k in range(2, K_MAX + 1):
        power *= -t
        term = power / k
        total += term
        if abs(term) < threshold:
            return total
    raise AssertionError("log1p term cap")


@dataclass(frozen=True)
class YInterval:
    center: Decimal
    low: Decimal
    high: Decimal
    decision: Literal["finite", "overflow"]


def _y_interval(r: float, n: int, precision: int) -> YInterval:
    with localcontext(_context(precision)):
        eps = Decimal(10) ** (1 - precision)
        center = Decimal(n) * _log1p(Decimal(r) / Decimal(n), precision)
        low, high = center * (1 - 1100 * eps), center * (1 + 1100 * eps)
        maximum = Decimal(MAX_FLOAT)
        band = Decimal(2) ** -30
        lower = (1 + maximum * (1 - band)).ln() * (1 - 20 * eps)
        upper = (1 + maximum * (1 + band)).ln() * (1 + 20 * eps)
        if n == 1 or high < lower:
            decision: Literal["finite", "overflow"] = "finite"
        elif low > upper:
            decision = "overflow"
        else:
            raise AssertionError("overflow band or indeterminate interval")
        return YInterval(center, low, high, decision)


def _ceil_y(interval: YInterval) -> int:
    """Strict §5 interval criterion, including the relative integer margin."""
    lo, hi = Fraction(interval.low), Fraction(interval.high)
    assert lo > 0
    if hi < 1:
        return 1
    floor = lo.numerator // lo.denominator
    assert floor < lo <= hi < floor + 1, "y interval crosses an integer"
    assert min(lo - floor, floor + 1 - hi) / hi > MARGIN, "y integer margin"
    return floor + 1


def _binomial(r: float, n: int, precision: int, overflow: bool) -> Decimal:
    """Positive recurrence with geometric tail and rigorous corroboration."""
    with localcontext(_context(precision)):
        rate, frequency = Decimal(r), Decimal(n)
        term = total = rate
        error = Decimal(10) ** (6 - precision)
        threshold = Decimal(10) ** (-precision - 5)
        band = Decimal(2) ** -30
        lower = Decimal(MAX_FLOAT) * (1 - band)
        upper = Decimal(MAX_FLOAT) * (1 + band)
        for k in range(1, K_MAX + 1):
            if overflow and total * (1 - error) > upper:
                return total
            q = rate / (k + 1)
            if k == n or (
                q <= Decimal("0.5") and term * q / (1 - q) <= threshold * total
            ):
                assert not overflow, "OE not corroborated by partial sum"
                assert n == 1 or total * (1 + error) < lower, "finite corroboration"
                return total
            term = term * (rate / (k + 1)) * (Decimal(n - k) / frequency)
            total += term
        raise AssertionError("binomial term cap")


def _power(base: int, exponent: int) -> Fraction:
    return Fraction(base**exponent) if exponent >= 0 else Fraction(1, base**-exponent)


def _floor_log(value: Fraction, base: int) -> int:
    if base == 2:
        estimate = value.numerator.bit_length() - value.denominator.bit_length()
    else:
        estimate = len(str(value.numerator)) - len(str(value.denominator))
    if value < _power(base, estimate):
        estimate -= 1
    assert _power(base, estimate) <= value < _power(base, estimate + 1)
    return estimate


def _half_even(value: Fraction) -> int:
    quotient, remainder = divmod(value.numerator, value.denominator)
    return quotient + (
        2 * remainder > value.denominator
        or (2 * remainder == value.denominator and quotient % 2 == 1)
    )


def _binary_round(value: Fraction) -> float:
    """Integer-only half-even significand rounding, including subnormals."""
    if not value:
        return 0.0
    assert value > 0
    exponent = max(_floor_log(value, 2), -1022) - 52
    mantissa = _half_even(value / _power(2, exponent))
    return math.ldexp(float(mantissa), exponent)


def _decimal_round(value: Fraction) -> str:
    """Exact half-even to forty digits; no rounded Decimal division."""
    if not value:
        # Decimal's mandated format(Decimal(0), '.39e') retains zero's
        # exponent zero and therefore renders the displayed exponent +39.
        return "0." + "0" * 39 + "e+39"
    exponent = _floor_log(value, 10)
    coefficient = _half_even(value / _power(10, exponent - 39))
    if coefficient == 10**40:
        coefficient //= 10
        exponent += 1
    digits = str(coefficient)
    assert len(digits) == 40
    return f"{digits[0]}.{digits[1:]}e{exponent:+d}"


def _has_margin(value: Fraction) -> bool:
    if not value:
        return True
    rounded = _binary_round(value)
    prev = Fraction(math.nextafter(rounded, -math.inf))
    # DBL_MAX itself is an identity, not subjected to this check.
    following = Fraction(math.nextafter(rounded, math.inf))
    middle = Fraction(rounded)
    binary_distance = min(
        abs(value - (prev + middle) / 2), abs(value - (middle + following) / 2)
    )
    step = _power(10, _floor_log(value, 10) - 39)
    scaled = value / step
    floor = scaled.numerator // scaled.denominator
    decimal_distance = abs(scaled - Fraction(2 * floor + 1, 2)) * step
    return min(binary_distance, decimal_distance) / value > MARGIN


def _exact_fraction(r: float, n: int) -> Fraction | None:
    if n > 64:
        return None
    base = 1 + Fraction(r) / n
    if n * max(base.numerator.bit_length(), base.denominator.bit_length()) > 2**20:
        return None
    return base**n - 1


def _decode(value: JSONObject) -> object:
    kind = value["type"]
    if kind == "float":
        return _hex(value["hex"])
    if kind == "int":
        return int(_text(value["dec"]))
    if kind == "none":
        return None
    if kind in ("bool", "str"):
        return value["value"]
    if kind == "decimal":
        return Decimal(_text(value["value"]))
    if kind == "fraction":
        return Fraction(int(_text(value["num"])), int(_text(value["den"])))
    if kind == "complex":
        return complex(_hex(value["real_hex"]), _hex(value["imag_hex"]))
    raise ValueError("unknown typed argument")


def _inputs(case: JSONObject) -> tuple[object, object]:
    args = [_decode(_obj(a)) for a in _array(case["args"])]
    return args[0], args[1] if len(args) == 2 else 12


@dataclass(frozen=True)
class Reference:
    result: JSONObject
    value: Decimal | None
    interval: YInterval | None


def _reference(case: JSONObject, precision: int) -> Reference:
    r, n = _inputs(case)
    row: JSONObject = {
        "case_id": case["case_id"],
        "expect": "value_error",
        "match": None,
        "rounded_hex": None,
        "reference_decimal": None,
        "y_ceil": None,
        "tol_ulps": None,
        "derivation": "invalid",
    }
    if (
        type(r) is not float
        or not math.isfinite(r)
        or r < 0
        or type(n) is not int
        or n < 1
    ):
        return Reference(row, None, None)
    row["expect"] = "value"
    if r == 0 or n == 1:
        identity = Fraction(r)
        row.update(
            match=("zero_any" if math.copysign(1, r) < 0 else "zero_pos")
            if r == 0
            else "exact",
            rounded_hex=(0.0 if r == 0 else r).hex(),
            reference_decimal=_decimal_round(identity),
            derivation="identity",
        )
        interval = _y_interval(r, n, precision) if r > 0 else None
        if interval is not None:
            row["y_ceil"] = _ceil_y(interval)
        return Reference(row, Decimal(r), interval)
    interval = _y_interval(r, n, precision)
    overflow = interval.decision == "overflow"
    value = _binomial(r, n, precision, overflow)
    if overflow:
        row.update(expect="overflow_error", derivation="overflow")
        return Reference(row, None, interval)
    exact = _exact_fraction(r, n)
    approximate = Fraction(value)
    margin_ok = _has_margin(approximate)
    assert margin_ok or exact is not None, "rounding boundary without Fraction fallback"
    if exact is not None:
        assert abs(approximate - exact) <= exact * Fraction(1, 10 ** (precision - 7))
        if margin_ok:
            assert _binary_round(approximate) == _binary_round(exact)
            assert _decimal_round(approximate) == _decimal_round(exact)
    source = exact if exact is not None else approximate
    rounded = _binary_round(source)
    y_ceil = _ceil_y(interval)
    rule = "exact" if rounded < MIN_NORMAL else "ulp"
    row.update(
        match=rule,
        rounded_hex=float(rounded).hex(),
        reference_decimal=_decimal_round(source),
        y_ceil=y_ceil,
        tol_ulps=8 + 4 * y_ceil if rule == "ulp" else None,
        derivation="decimal" if margin_ok else "fraction",
    )
    return Reference(row, value, interval)


@lru_cache(maxsize=1)
def _references() -> tuple[tuple[Reference, Reference], ...]:
    """Independent contexts and intermediates for each precision and input."""
    _, cases, _ = load_hidden_assets()
    return tuple((_reference(c, 80), _reference(c, 160)) for c in _rows(cases, "cases"))


def _header(document: JSONObject, record_type: str) -> None:
    assert document["record_type"] == record_type
    assert document["benchmark_id"] == "b1"
    for key in ("schema_version", "revision"):
        assert type(document[key]) is int and document[key] == 1


def test_manifest_schema_and_hashes() -> None:
    manifest, cases, expected = load_hidden_assets()
    _fields(
        manifest,
        "record_type schema_version benchmark_id revision suite_id suite_revision "
        "scoring_revision case_count files reference tolerance_policy "
        "tolerance_policy_sha256 frozen frozen_date",
    )
    _header(manifest, "b1_hidden_manifest")
    assert manifest["suite_id"] == "b1-acceptance"
    for key in ("suite_revision", "scoring_revision"):
        assert type(manifest[key]) is int and manifest[key] == 1
    assert _integer(manifest["case_count"]) == len(_rows(cases, "cases"))
    files = _rows(manifest, "files")
    assert [f["name"] for f in files] == [
        "acceptance_cases.json",
        "expected_results.json",
    ]
    for entry in files:
        _fields(entry, "name sha256 bytes")
        raw = (ASSET_DIR / _text(entry["name"])).read_bytes()
        assert _integer(entry["bytes"]) == len(raw)
        assert re.fullmatch("[0-9a-f]{64}", _text(entry["sha256"]))
        assert entry["sha256"] == jsonio.sha256_hex(raw)
    reference: JSONObject = {
        "decimal_precision": 80,
        "verification_precision": 160,
        "stored_significant_digits": 40,
        "fraction_max_n": 64,
    }
    assert manifest["reference"] == reference
    assert all(type(v) is int for v in _obj(manifest["reference"]).values())
    assert type(manifest["frozen"]) is bool
    if manifest["frozen"]:
        text = _text(manifest["frozen_date"])
        assert date.fromisoformat(text).isoformat() == text
    else:
        assert manifest["frozen_date"] is None
    _header(cases, "b1_acceptance_cases")
    _header(expected, "b1_expected_results")


def test_hidden_files_are_canonical_strict_json() -> None:
    def no_floats(value: jsonio.JSONValue) -> None:
        assert type(value) is not float
        if isinstance(value, dict):
            for child in value.values():
                no_floats(child)
        elif isinstance(value, list):
            for child in value:
                no_floats(child)

    for name in ("manifest", "acceptance_cases", "expected_results"):
        raw = (ASSET_DIR / f"{name}.json").read_bytes()
        obj = jsonio.loads_strict(raw)
        assert jsonio.dumps_pretty(obj) == raw
        no_floats(obj)


def _int_string(value: object) -> None:
    text = _text(value)
    assert re.fullmatch(r"-?(0|[1-9][0-9]*)", text)
    assert text != "-0" and len(text.lstrip("-")) <= 4000


def test_case_catalogue_structure() -> None:
    _, document, _ = load_hidden_assets()
    _fields(document, "record_type schema_version benchmark_id revision cases")
    cases = _rows(document, "cases")
    assert 120 <= len(cases) <= 200
    assert [c["case_id"] for c in cases] == sorted(_text(c["case_id"]) for c in cases)
    bounds = {
        "ORD": (15, 25),
        "DEF": (3, 3),
        "KW": (2, 2),
        "ZERO": (5, 5),
        "ANN": (8, 8),
        "SMALL": (10, 14),
        "CANC": (10, 14),
        "SUB": (8, 10),
        "NB": (4, 6),
        "LARGEN": (12, 16),
        "LIMIT": (6, 8),
        "BIG": (8, 10),
        "NEAROV": (3, 4),
        "OVF": (8, 10),
        "INVR": (8, 10),
        "INVT": (2, 3),
        "INVN": (10, 13),
    }
    seen: Counter[str] = Counter()
    schemas = {
        "float": "type hex",
        "int": "type dec",
        "bool": "type value",
        "none": "type",
        "str": "type value",
        "decimal": "type value",
        "fraction": "type num den",
        "complex": "type real_hex imag_hex",
    }
    for case in cases:
        _fields(case, "case_id case_class call_form args")
        cls = _text(case["case_class"])
        assert cls in bounds
        seen[cls] += 1
        assert case["case_id"] == f"B1R1-{cls}-{seen[cls]:03d}"
        assert case["call_form"] in ("default_n", "keyword", "positional")
        args = _array(case["args"])
        assert len(args) == (1 if case["call_form"] == "default_n" else 2)
        for arg in args:
            value = _obj(arg)
            kind = _text(value["type"])
            _fields(value, schemas[kind])
            if kind == "int":
                _int_string(value["dec"])
            elif kind == "fraction":
                _int_string(value["num"])
                _int_string(value["den"])
                assert int(_text(value["den"])) > 0
            elif kind == "bool":
                assert type(value["value"]) is bool
            elif kind in ("str", "decimal"):
                _text(value["value"])
            _decode(value)
    assert set(seen) == set(bounds)
    assert all(low <= seen[cls] <= high for cls, (low, high) in bounds.items())


def test_expected_results_one_to_one() -> None:
    _, cases, expected = load_hidden_assets()
    _fields(expected, "record_type schema_version benchmark_id revision results")
    rows = _rows(expected, "results")
    assert [r["case_id"] for r in rows] == [c["case_id"] for c in _rows(cases, "cases")]
    for row in rows:
        _fields(
            row,
            "case_id expect match rounded_hex reference_decimal y_ceil "
            "tol_ulps derivation",
        )
        assert row["derivation"] in (
            "decimal",
            "fraction",
            "identity",
            "invalid",
            "overflow",
        )
        if row["expect"] != "value":
            assert row["expect"] in ("value_error", "overflow_error")
            assert all(
                row[k] is None
                for k in (
                    "match",
                    "rounded_hex",
                    "reference_decimal",
                    "y_ceil",
                    "tol_ulps",
                )
            )
        else:
            assert row["match"] in ("exact", "zero_pos", "zero_any", "ulp")
            assert math.isfinite(_hex(row["rounded_hex"]))
            assert re.fullmatch(
                r"[0-9]\.[0-9]{39}e[+-][0-9]+", _text(row["reference_decimal"])
            )
            if row["y_ceil"] is not None:
                assert _integer(row["y_ceil"]) >= 1
            assert (row["tol_ulps"] is not None) == (row["match"] == "ulp")


def test_tolerance_values_match_policy() -> None:
    manifest, _, expected = load_hidden_assets()
    assert manifest["tolerance_policy"] == POLICY
    assert jsonio.dumps_canonical(
        manifest["tolerance_policy"]
    ) == jsonio.dumps_canonical(POLICY)
    assert manifest["tolerance_policy_sha256"] == jsonio.fingerprint(POLICY)
    for row, (_, reference) in zip(
        _rows(expected, "results"), _references(), strict=True
    ):
        if row["match"] == "ulp":
            assert reference.interval is not None
            y_ceil = _ceil_y(reference.interval)
            assert row["y_ceil"] == y_ceil
            assert _integer(row["tol_ulps"]) == 8 + 4 * y_ceil


def test_reference_matches_hidden_expected() -> None:
    _, _, expected = load_hidden_assets()
    disagreements: list[str] = []
    for row, pair in zip(_rows(expected, "results"), _references(), strict=True):
        for precision, reference in zip((80, 160), pair, strict=True):
            for field in row:
                if row[field] != reference.result[field]:
                    disagreements.append(f"{row['case_id']} P={precision}: {field}")
        a, b = pair
        if a.value is not None and b.value is not None:
            # Exact Fraction comparisons avoid ambient-context cancellation.
            assert abs(Fraction(a.value) - Fraction(b.value)) <= abs(
                Fraction(b.value)
            ) * Fraction(2, 10**73)
    assert not disagreements, "; ".join(disagreements)


def test_fraction_exact_cases_agree() -> None:
    _, cases, _ = load_hidden_assets()
    exercised = 0
    for case, pair in zip(_rows(cases, "cases"), _references(), strict=True):
        r, n = _inputs(case)
        if (
            type(r) is not float
            or not math.isfinite(r)
            or r < 0
            or type(n) is not int
            or not 1 <= n <= 64
        ):
            continue
        exact = _exact_fraction(r, n)
        assert exact is not None
        if exact > MAX_EXACT:
            assert all(ref.result["expect"] == "overflow_error" for ref in pair)
            continue
        exercised += 1
        for ref in pair:
            assert ref.result["rounded_hex"] == float(_binary_round(exact)).hex()
            assert ref.result["reference_decimal"] == _decimal_round(exact)
    assert exercised > 0
    # Explicit ties: even-down, even-up, subnormal tie, and binade carry.
    assert _binary_round(Fraction(1) + Fraction(1, 2**53)) == 1.0
    assert _binary_round(Fraction(1) + Fraction(3, 2**53)) == math.nextafter(
        math.nextafter(1.0, math.inf), math.inf
    )
    assert _binary_round(Fraction(1, 2**1075)) == 0.0
    assert _binary_round(Fraction(2) - Fraction(1, 2**53)) == 2.0
    assert _decimal_round(Fraction(1) + Fraction(5, 10**40)) == _decimal_round(
        Fraction(1)
    )


def _expm1(x: Decimal, precision: int) -> Decimal:
    if x >= Decimal("0.001"):
        return x.exp() - 1
    term = total = x
    for k in range(2, K_MAX + 1):
        term = term * x / k
        total += term
        if term < Decimal(10) ** (-precision - 5) * x:
            return total
    raise AssertionError("expm1 cap")


def test_reference_identities() -> None:
    _, cases, _ = load_hidden_assets()
    groups: dict[float, list[tuple[int, float]]] = {}
    exercised: Counter[int] = Counter()
    for case, (_, ref) in zip(_rows(cases, "cases"), _references(), strict=True):
        if ref.result["expect"] != "value":
            continue
        r, n = _inputs(case)
        assert type(r) is float and type(n) is int and ref.value is not None
        rounded = _hex(ref.result["rounded_hex"])
        if n == 1:
            # ZERO takes precedence over ANN; -0 input permits either sign.
            assert rounded == r
            exercised[1] += 1
        if r == 0 and math.copysign(1, r) > 0:
            assert float(rounded).hex() == (0.0).hex()
            exercised[2] += 1
        if 0 < r <= 2**-54:
            assert rounded == r
            exercised[3] += 1
        if r > 0:
            groups.setdefault(r, []).append((n, rounded))
        with localcontext(_context(80)):
            if 0 < r <= 710:
                limit = _expm1(Decimal(r), 80)
                assert rounded <= _binary_round(Fraction(limit))
                exercised[4] += 1
                if case["case_class"] == "LIMIT":
                    assert n >= 10**400
                    assert _has_margin(Fraction(limit))
                    # Apply E_80 and verify the finite-n limit error bound.
                    limit_error = Fraction(limit) * Fraction(1, 10**73)
                    gap_bound = Fraction(Decimal(r).exp()) * Fraction(r) ** 2 / (2 * n)
                    assert abs(
                        Fraction(limit) - Fraction(ref.value)
                    ) <= limit_error + gap_bound + Fraction(ref.value) * Fraction(
                        1, 10**153
                    )
                    assert rounded == _binary_round(Fraction(limit))
                    exercised[5] += 1
        if case["case_class"] in ("CANC", "SMALL") and 0 < r <= 1e-6:
            rate = Fraction(r)
            three = (
                rate
                + rate**2 * (n - 1) / (2 * n)
                + rate**3 * (n - 1) * (n - 2) / (6 * n * n)
            )
            assert abs(three - Fraction(ref.value)) <= Fraction(ref.value) * rate**3
            exercised[6] += 1
    for points in groups.values():
        values = [v for _, v in sorted(points)]
        assert values == sorted(values)
    assert set(exercised) == set(range(1, 7))


def test_reference_huge_n_overflow_decision() -> None:
    for precision in (80, 160):
        finite = _y_interval(709.0, 10**400, precision)
        assert finite.decision == "finite"
        assert finite.low < Decimal(709) < finite.high
        _binomial(709.0, 10**400, precision, False)
        overflow = _y_interval(710.0, 10**400, precision)
        assert overflow.decision == "overflow"
        _binomial(710.0, 10**400, precision, True)
        with localcontext(_context(precision)):
            t = Decimal(1e-300) / Decimal(10**400)
            assert _log1p(t, precision) > 0
            tiny = _y_interval(1e-300, 10**400, precision)
            assert tiny.low <= Decimal(1e-300) <= tiny.high
            assert abs(tiny.center / Decimal(1e-300) - 1) < Decimal("1e-60")


def _good_record(cases: JSONObject, expected: JSONObject) -> JSONObject:
    outcomes: list[jsonio.JSONValue] = []
    for row in _rows(expected, "results"):
        if row["expect"] == "value":
            outcomes.append(
                {
                    "case_id": row["case_id"],
                    "kind": "return",
                    "value_type": "float",
                    "float_hex": row["rounded_hex"],
                    "type_name": "builtins.float",
                }
            )
        else:
            outcomes.append(
                {
                    "case_id": row["case_id"],
                    "kind": "raise",
                    "exception_type": "trusted.TestException",
                    "is_value_error": row["expect"] == "value_error",
                    "is_overflow_error": row["expect"] == "overflow_error",
                }
            )
    return {
        "record_type": "b1_outcome_set",
        "schema_version": 1,
        "benchmark_id": "b1",
        "revision": 1,
        "cases_sha256": jsonio.sha256_hex(jsonio.dumps_pretty(cases)),
        "outcomes": outcomes,
    }


def test_judge_exception_rules() -> None:
    _, cases, expected = load_hidden_assets()
    good = _good_record(cases, expected)
    assert judge(jsonio.dumps_canonical(good), cases, expected).outcome == "PASS"
    for flags in ((True, True), (False, False), (False, True), (True, False)):
        record = _good_record(cases, expected)
        for item in _rows(record, "outcomes"):
            if item["kind"] == "raise":
                item.update(is_value_error=flags[0], is_overflow_error=flags[1])
        result = judge(record, cases, expected)
        for row, verdict in zip(
            _rows(expected, "results"), result.verdicts, strict=True
        ):
            if row["expect"] != "value":
                ok = flags == (
                    (True, False) if row["expect"] == "value_error" else (False, True)
                )
                assert verdict.reason == (
                    Reason.OK if ok else Reason.WRONG_EXCEPTION_TYPE
                )
    for malformed in (b'{"x":NaN}', b'{"x":1,"x":2}', b"[]", b"{"):
        with pytest.raises(OutcomeRecordError):
            judge(malformed, cases, expected)
    for key, value in (("schema_version", True), ("revision", 2), ("extra", 1)):
        broken = _good_record(cases, expected)
        broken[key] = value
        with pytest.raises(OutcomeRecordError):
            judge(broken, cases, expected)


def test_judge_aggregate_invariant() -> None:
    _, cases, expected = load_hidden_assets()
    record = _good_record(cases, expected)
    before = jsonio.dumps_canonical(record)
    assert judge(record, cases, expected).outcome == "PASS"
    assert jsonio.dumps_canonical(record) == before
    for variant in ("missing", "mixed", "failed"):
        record = _good_record(cases, expected)
        outcomes = _array(record["outcomes"])
        first = _obj(outcomes.pop(0))
        if variant != "missing":
            outcomes[0] = {
                "case_id": _obj(outcomes[0])["case_id"],
                "kind": "not_run",
                "reason": "not_attempted",
            }
        if variant == "failed":
            outcomes.append(
                {
                    "case_id": first["case_id"],
                    "kind": "return",
                    "value_type": "other",
                    "float_hex": None,
                    "type_name": "builtins.int",
                }
            )
        result = judge(jsonio.dumps_canonical(record), cases, expected)
        counts = result.counts
        assert counts.passed + counts.failed + counts.unexecuted == counts.total == 142
        assert result.outcome == ("FAIL" if variant == "failed" else "NOT_EVALUATED")
        assert sum(c.total for c in result.per_class.values()) == counts.total
        for c in result.per_class.values():
            assert c.passed + c.failed + c.unexecuted == c.total
    assert ordinal(-0.0) == ordinal(0.0) == 0
    assert ordinal(-1.0) == -ordinal(1.0)
    assert ordinal(math.nextafter(1.0, math.inf)) - ordinal(1.0) == 1
