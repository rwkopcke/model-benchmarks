"""Host-only B1 reference generator; candidate code is never loaded here.

The later M3d controls can be appended to this module.  The catalogue and
reference algorithms are deliberately independent of candidate implementations.
"""

from __future__ import annotations

import hashlib
import math
import platform
import struct
import sys
from collections import Counter
from dataclasses import dataclass
from datetime import date
from decimal import (
    ROUND_CEILING,
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DivisionByZero,
    InvalidOperation,
    Overflow,
    localcontext,
)
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import pytest
from test_b1_acceptance import (
    JudgeResult,
    OutcomeRecordError,
    Reason,
    judge,
    load_hidden_assets,
)

from model_benchmarks import jsonio

J = jsonio.JSONValue
ROOT = Path(__file__).resolve().parents[1] / "benchmarks" / "b1" / "r1" / "hidden"
MAX_FLOAT = sys.float_info.max
MIN_SUB = float.fromhex("0x0.0000000000001p-1022")
MAX_SUB = float.fromhex("0x0.fffffffffffffp-1022")
MIN_NORMAL = sys.float_info.min
HUGE = 10**400
MARGIN = Fraction(1, 10**60)


@dataclass(frozen=True)
class Case:
    case_id: str
    case_class: str
    call_form: str
    rate: object
    frequency: object


class ExcludedCase(ValueError):
    """The approved policy excludes this otherwise valid input from the suite."""


def _value(value: object) -> dict[str, J]:
    if type(value) is float:
        return {"type": "float", "hex": value.hex()}
    if type(value) is bool:
        return {"type": "bool", "value": value}
    if type(value) is int:
        return {"type": "int", "dec": str(value)}
    if value is None:
        return {"type": "none"}
    if type(value) is str:
        return {"type": "str", "value": value}
    if type(value) is Decimal:
        return {"type": "decimal", "value": str(value)}
    if type(value) is Fraction:
        frac = value
        return {
            "type": "fraction",
            "num": str(frac.numerator),
            "den": str(frac.denominator),
        }
    if type(value) is complex:
        z = value
        return {
            "type": "complex",
            "real_hex": float(z.real).hex(),
            "imag_hex": float(z.imag).hex(),
        }
    raise TypeError("unsupported fixture type")


def _case_json(case: Case) -> dict[str, J]:
    args: list[J] = [_value(case.rate)]
    if case.call_form != "default_n":
        args.append(_value(case.frequency))
    return {
        "case_id": case.case_id,
        "case_class": case.case_class,
        "call_form": case.call_form,
        "args": args,
    }


def catalogue() -> list[Case]:
    """Select fixed coverage cases, without consulting any candidate outputs."""
    groups: dict[str, list[tuple[object, object, str]]] = {}

    def add(group: str, rate: object, n: object, form: str = "positional") -> None:
        groups.setdefault(group, []).append((rate, n, form))

    for rate in (0.001, 0.025, 0.07, 0.27, 0.93):
        for n in (2, 12, 365, 8760):
            add("ORD", rate, n)
    for rate in (0.005, 0.11, 0.8):
        add("DEF", rate, 12, "default_n")
    for rate, n in ((0.03, 4), (0.37, 52)):
        add("KW", rate, n, "keyword")
    for rate, n in ((0.0, 1), (0.0, 12), (0.0, HUGE), (-0.0, 1), (-0.0, 12)):
        add("ZERO", rate, n)
    for rate in (MIN_SUB, MAX_SUB, 1e-20, 0.125, 1.5, 1e150, 1e300, MAX_FLOAT):
        add("ANN", rate, 1)
    for rate, n in (
        (1e-20, 2),
        (1e-20, 12),
        (1e-20, 365),
        (1e-20, HUGE),
        (1e-16, 2),
        (1e-15, 12),
        (1e-14, 365),
        (1e-12, 2),
        (2.0**-54, 12),
        (math.nextafter(2.0**-54, math.inf), 365),
        (2.0**-52, 2),
        (math.nextafter(2.0**-52, math.inf), HUGE),
        (2.0**-51, 2),
    ):
        add("SMALL", rate, n)
    for rate in (1e-9, 1e-7, 1e-5, 1e-3):
        for n in (12, 365, 10**9):
            add("CANC", rate, n)
    for rate, n in (
        (MIN_SUB, 2),
        (MIN_SUB, 12),
        (MIN_SUB, HUGE),
        (MIN_SUB * 12345, 365),
        (MIN_NORMAL / 2, 2),
        (MIN_NORMAL / 2, HUGE),
        (MAX_SUB, 12),
        (MAX_SUB, 365),
        (MAX_SUB, HUGE),
    ):
        add("SUB", rate, n)
    for rate in (MIN_NORMAL, math.nextafter(MIN_NORMAL, math.inf), MIN_NORMAL * 16):
        for n in (12, HUGE):
            add("NB", rate, n)
    for n in (
        2**53,
        2**53 + 1,
        10**16,
        10**20,
        10**100,
        10**308,
        10**309,
        HUGE,
        10**1000,
        10**3999,
        2**1023,
        10**40,
    ):
        add("LARGEN", 0.17, n)
    for rate in (1e-10, 0.035, 0.7, 3.25, 40.5, 300.25, 699.5):
        add("LIMIT", rate, HUGE)
    for rate, n in (
        (1.25, 2),
        (10.5, 12),
        (1e30, 2),
        (1e60, 3),
        (1e150, 2),
        (100.25, HUGE),
        (500.25, HUGE),
        (709.25, HUGE),
    ):
        add("BIG", rate, n)

    # Both sides are safely outside the 2^-30 exclusion band, with substantial
    # room for binary64 input rounding when transforming the desired log result.
    for sign, group in ((-1, "NEAROV"), (1, "OVF")):
        for n in (2, 12, HUGE):
            add(group, _near_overflow_rate(sign, n), n)
    for rate, n in (
        (1e308, 12),
        (MAX_FLOAT, 2),
        (710.0, HUGE),
        (800.0, HUGE),
        (1e300, HUGE),
        (1e200, 2),
    ):
        add("OVF", rate, n)
    for rate, n in (
        (-MIN_SUB, 12),
        (-1e-20, 12),
        (-0.05, 12),
        (-MAX_FLOAT, 12),
        (-math.inf, 12),
        (math.inf, 12),
        (math.nan, 12),
        (-0.5, 1),
        (-0.1, HUGE),
    ):
        add("INVR", rate, n)
    for invalid_rate in ("0.1", None, 0.1 + 0j):
        add("INVT", invalid_rate, 12)
    for invalid_n in (
        0,
        -1,
        -(10**400),
        True,
        False,
        12.0,
        1.5,
        math.inf,
        math.nan,
        "12",
        None,
        Fraction(12),
        Decimal(12),
    ):
        add("INVN", 0.1, invalid_n)
    # The combined-invalid case replaces the first frequency-only case.
    groups["INVN"][0] = (-0.1, 0, "positional")

    result = [
        Case(f"B1R1-{group}-{i:03d}", group, form, rate, n)
        for group, items in groups.items()
        for i, (rate, n, form) in enumerate(items, 1)
    ]
    return sorted(result, key=lambda case: case.case_id)


def _context(precision: int) -> Context:
    ctx = Context(prec=precision, rounding=ROUND_HALF_EVEN, Emin=-999999, Emax=999999)
    for signal in (InvalidOperation, DivisionByZero, Overflow):
        ctx.traps[signal] = True
    return ctx


def _log1p(t: Decimal, precision: int) -> Decimal:
    if t >= Decimal("0.001"):
        return (1 + t).ln()
    total = t
    power = t
    k = 1
    threshold = Decimal(10) ** (-(precision + 5)) * t
    while True:
        k += 1
        power *= t
        term = power / k
        total = total - term if k % 2 == 0 else total + term
        if term < threshold:
            return total


def _expm1(y: Decimal, precision: int) -> Decimal:
    if y >= Decimal("0.001"):
        return y.exp() - 1
    total = y
    term = y
    k = 1
    threshold = Decimal(10) ** (-(precision + 5)) * y
    while True:
        k += 1
        term = term * y / k
        total += term
        if term < threshold:
            return total


def _near_overflow_rate(sign: int, n: int) -> float:
    """Construct reproducible binary64 inputs on either side of the band."""
    with localcontext(_context(80)):
        target = (1 + Decimal(MAX_FLOAT) * (1 + sign * Decimal(2) ** -24)).ln()
        r = target if n == HUGE else Decimal(n) * _expm1(target / n, 80)
        return float(str(r))


@dataclass(frozen=True)
class Evaluation:
    y: Decimal
    low: Decimal
    high: Decimal
    kind: str
    value: Decimal | None


def _evaluate(rate: float, n: int, precision: int) -> Evaluation:
    with localcontext(_context(precision)):
        r = Decimal(rate)
        t = r / Decimal(n)
        y = Decimal(n) * _log1p(t, precision)
        eps = Decimal(10) ** (1 - precision)
        low = y * (1 - 1100 * eps)
        high = y * (1 + 1100 * eps)
        if n == 1:
            return Evaluation(y, low, high, "value", r)
        band = Decimal(2) ** -30
        maximum = Decimal(MAX_FLOAT)
        lower = (1 + maximum * (1 - band)).ln() * (1 - 20 * eps)
        upper = (1 + maximum * (1 + band)).ln() * (1 + 20 * eps)
        if high < lower:
            return Evaluation(y, low, high, "value", _expm1(y, precision))
        if low > upper:
            return Evaluation(y, low, high, "overflow_error", None)
        raise ExcludedCase("input in overflow band or indeterminate")


def _fraction(rate: float, n: int) -> Fraction | None:
    if n > 64:
        return None
    r = Fraction(rate)
    # Conservative upper bound checked before potentially expensive exponentiation.
    if (
        n * (r.numerator.bit_length() + r.denominator.bit_length() + n.bit_length() + 4)
        > 2**20
    ):
        return None
    return (1 + r / n) ** n - 1


def _fraction_40(value: Fraction) -> str:
    """Round a positive rational directly to 40 significant decimal digits."""
    assert value > 0
    e = Decimal(value.numerator).adjusted() - Decimal(value.denominator).adjusted()
    scale = Fraction(10**e) if e >= 0 else Fraction(1, 10**-e)
    if value < scale:
        e -= 1
    shift = 39 - e
    scaled = value * 10**shift if shift >= 0 else value / 10**-shift
    q, rem = divmod(scaled.numerator, scaled.denominator)
    if 2 * rem > scaled.denominator or (2 * rem == scaled.denominator and q % 2):
        q += 1
    if q == 10**40:
        q //= 10
        e += 1
    d = Decimal((0, tuple(int(ch) for ch in str(q)), e - 39))
    return format(d, ".39e")


def _margins(value: Decimal) -> bool:
    """Check relative distance from both binary and decimal rounding boundaries."""
    f = Fraction(value)
    rounded = float(str(value))
    assert math.isfinite(rounded) and rounded > 0
    center = Fraction(rounded)
    before = Fraction(math.nextafter(rounded, -math.inf))
    next_float = math.nextafter(rounded, math.inf)
    after = (
        Fraction(next_float)
        if math.isfinite(next_float)
        else center + (center - before)
    )
    binary_distance = min(abs(f - (before + center) / 2), abs(f - (center + after) / 2))
    e = value.adjusted() - 39
    unit = Fraction(10**e) if e >= 0 else Fraction(1, 10**-e)
    z = f / unit
    floor = z.numerator // z.denominator
    decimal_distance = abs(z - Fraction(2 * floor + 1, 2)) * unit
    return binary_distance > MARGIN * f and decimal_distance > MARGIN * f


def _ceil_y(ev: Evaluation) -> int:
    with localcontext(_context(160)):
        lo = int(ev.low.to_integral_value(rounding=ROUND_CEILING))
        hi = int(ev.high.to_integral_value(rounding=ROUND_CEILING))
        if lo != hi:
            raise ExcludedCase("y interval crosses an integer")
        if ev.high >= 1:
            nearest = ev.y.to_integral_value(rounding=ROUND_HALF_EVEN)
            distance = min(abs(ev.low - nearest), abs(ev.high - nearest))
            if distance <= Decimal("1e-60") * ev.high:
                raise ExcludedCase("y is too close to an integer")
        return hi


def _exception(case_id: str, kind: str) -> dict[str, J]:
    return {
        "case_id": case_id,
        "expect": kind,
        "match": None,
        "rounded_hex": None,
        "reference_decimal": None,
        "y_ceil": None,
        "tol_ulps": None,
        "derivation": "invalid" if kind == "value_error" else "overflow",
    }


def expectation(case: Case) -> dict[str, J]:
    if (
        type(case.rate) is not float
        or not math.isfinite(case.rate)
        or case.rate < 0
        or type(case.frequency) is not int
        or case.frequency < 1
    ):
        return _exception(case.case_id, "value_error")
    r, n = case.rate, case.frequency
    if r == 0:
        return {
            "case_id": case.case_id,
            "expect": "value",
            "match": "zero_any" if math.copysign(1.0, r) < 0 else "zero_pos",
            "rounded_hex": (0.0).hex(),
            "reference_decimal": format(Decimal(0), ".39e"),
            "y_ceil": None,
            "tol_ulps": None,
            "derivation": "identity",
        }
    a, b = _evaluate(r, n, 80), _evaluate(r, n, 160)
    assert a.kind == b.kind
    if a.kind == "overflow_error":
        return _exception(case.case_id, "overflow_error")
    assert a.value is not None and b.value is not None
    yceil = _ceil_y(b)
    assert _ceil_y(a) == yceil
    exact = _fraction(r, n)
    margin = _margins(b.value)
    if exact is not None:
        # Even at an exact rounding boundary, both approximations must obey E_P.
        for approx, p in ((a.value, 80), (b.value, 160)):
            if abs(Fraction(approx) - exact) > exact * Fraction(1, 10 ** (p - 7)):
                raise AssertionError(f"reference error bound failed: {case.case_id}")
    if not margin:
        if exact is None:
            raise ExcludedCase("rounding boundary requires exact Fraction")
        rounded, dec40, derivation = float(exact), _fraction_40(exact), "fraction"
    else:
        rounded = float(str(b.value))
        dec40 = format(b.value, ".39e")
        if float(str(a.value)) != rounded or format(a.value, ".39e") != dec40:
            raise AssertionError(f"precision roundings disagree: {case.case_id}")
        if exact is not None and (
            float(exact) != rounded or _fraction_40(exact) != dec40
        ):
            raise AssertionError(f"Fraction roundings disagree: {case.case_id}")
        derivation = "identity" if n == 1 else "decimal"
    match = "exact" if n == 1 or rounded < MIN_NORMAL else "ulp"
    return {
        "case_id": case.case_id,
        "expect": "value",
        "match": match,
        "rounded_hex": rounded.hex(),
        "reference_decimal": dec40,
        "y_ceil": yceil,
        "tol_ulps": 8 + 4 * yceil if match == "ulp" else None,
        "derivation": derivation,
    }


def select_cases(
    proposed: list[Case],
) -> tuple[list[Case], list[dict[str, J]], list[tuple[str, str]]]:
    cases: list[Case] = []
    results: list[dict[str, J]] = []
    excluded: list[tuple[str, str]] = []
    for case in proposed:
        try:
            result = expectation(case)
        except ExcludedCase as exc:
            excluded.append((case.case_id, str(exc)))
        else:
            cases.append(case)
            results.append(result)
    return cases, results, excluded


def generate(
    *, frozen: bool = True, frozen_date: str | None = "2026-12-17"
) -> dict[str, bytes]:
    if frozen:
        if (
            frozen_date is None
            or date.fromisoformat(frozen_date).isoformat() != frozen_date
        ):
            raise ValueError("a frozen manifest requires an ISO date")
    elif frozen_date is not None:
        raise ValueError("an unfrozen manifest must not have a freeze date")
    cases, results, _excluded = select_cases(catalogue())
    case_obj: dict[str, J] = {
        "record_type": "b1_acceptance_cases",
        "schema_version": 1,
        "benchmark_id": "b1",
        "revision": 1,
        "cases": [_case_json(case) for case in cases],
    }
    results_obj: dict[str, J] = {
        "record_type": "b1_expected_results",
        "schema_version": 1,
        "benchmark_id": "b1",
        "revision": 1,
        "results": [result for result in results],
    }
    files = {
        "acceptance_cases.json": jsonio.dumps_pretty(case_obj),
        "expected_results.json": jsonio.dumps_pretty(results_obj),
    }
    policy: dict[str, J] = {
        "version": 1,
        "base_ulps": 8,
        "ulps_per_unit_y": 4,
        "subnormal_rule": "exact",
        "overflow_exclusion_log2_rel": -30,
    }
    manifest: dict[str, J] = {
        "record_type": "b1_hidden_manifest",
        "schema_version": 1,
        "benchmark_id": "b1",
        "revision": 1,
        "suite_id": "b1-acceptance",
        "suite_revision": 1,
        "scoring_revision": 1,
        "case_count": len(cases),
        "files": [
            {
                "name": name,
                "sha256": hashlib.sha256(data).hexdigest(),
                "bytes": len(data),
            }
            for name, data in sorted(files.items())
        ],
        "reference": {
            "decimal_precision": 80,
            "verification_precision": 160,
            "stored_significant_digits": 40,
            "fraction_max_n": 64,
        },
        "tolerance_policy": policy,
        "tolerance_policy_sha256": jsonio.fingerprint(policy),
        "frozen": frozen,
        "frozen_date": frozen_date,
    }
    files["manifest.json"] = jsonio.dumps_pretty(manifest)
    return files


def write_assets() -> None:
    """Explicitly publish trusted generated bytes to the authorized directory."""
    files = generate()
    ROOT.mkdir(parents=True, exist_ok=True)
    for name, data in files.items():
        (ROOT / name).write_bytes(data)


def test_tester_reference_regression() -> None:
    # Freeze changes these two metadata fields only; all generated content and
    # hashes are still independently reconstructed from the fixed catalogue.
    manifest = jsonio.loads_strict((ROOT / "manifest.json").read_bytes())
    assert isinstance(manifest, dict)
    frozen = manifest["frozen"]
    frozen_date = manifest["frozen_date"]
    assert type(frozen) is bool
    assert frozen_date is None or type(frozen_date) is str
    for name, data in generate(frozen=frozen, frozen_date=frozen_date).items():
        actual = (ROOT / name).read_bytes()
        if actual != data:
            raise AssertionError(f"regenerated bytes differ: {name}")
        if jsonio.dumps_pretty(jsonio.loads_strict(actual)) != actual:
            raise AssertionError(f"noncanonical bytes: {name}")


def test_generated_schemas_and_alignment() -> None:
    assets = generate()
    cases_obj = jsonio.loads_strict(assets["acceptance_cases.json"])
    results_obj = jsonio.loads_strict(assets["expected_results.json"])
    manifest = jsonio.loads_strict(assets["manifest.json"])
    assert isinstance(cases_obj, dict)
    assert isinstance(results_obj, dict)
    assert isinstance(manifest, dict)
    assert set(cases_obj) == {
        "record_type",
        "schema_version",
        "benchmark_id",
        "revision",
        "cases",
    }
    assert set(results_obj) == {
        "record_type",
        "schema_version",
        "benchmark_id",
        "revision",
        "results",
    }
    assert set(manifest) == {
        "record_type",
        "schema_version",
        "benchmark_id",
        "revision",
        "suite_id",
        "suite_revision",
        "scoring_revision",
        "case_count",
        "files",
        "reference",
        "tolerance_policy",
        "tolerance_policy_sha256",
        "frozen",
        "frozen_date",
    }
    cases = cast(list[dict[str, J]], cases_obj["cases"])
    results = cast(list[dict[str, J]], results_obj["results"])
    assert [case["case_id"] for case in cases] == [
        result["case_id"] for result in results
    ]
    assert len(cases) == manifest["case_count"]
    assert manifest["frozen"] is True and manifest["frozen_date"] == "2026-12-17"
    assert manifest["tolerance_policy_sha256"] == jsonio.fingerprint(
        cast(dict[str, J], manifest["tolerance_policy"])
    )
    for entry in cast(list[dict[str, J]], manifest["files"]):
        data = assets[cast(str, entry["name"])]
        assert entry["bytes"] == len(data)
        assert entry["sha256"] == hashlib.sha256(data).hexdigest()

    def no_floats(value: J) -> bool:
        if type(value) is float:
            return False
        if isinstance(value, list):
            return all(no_floats(v) for v in value)
        if isinstance(value, dict):
            return all(no_floats(v) for v in value.values())
        return True

    assert all(no_floats(obj) for obj in (cases_obj, results_obj, manifest))
    for case, result in zip(cases, results, strict=True):
        assert set(case) == {"case_id", "case_class", "call_form", "args"}
        assert set(result) == {
            "case_id",
            "expect",
            "match",
            "rounded_hex",
            "reference_decimal",
            "y_ceil",
            "tol_ulps",
            "derivation",
        }
        if result["expect"] != "value":
            assert all(
                result[key] is None
                for key in (
                    "match",
                    "rounded_hex",
                    "reference_decimal",
                    "y_ceil",
                    "tol_ulps",
                )
            )
        assert (result["tol_ulps"] is not None) == (result["match"] == "ulp")


def test_reference_boundary_and_huge_frequency_regressions() -> None:
    tie = Case("tie", "SMALL", "positional", 2.0**-51, 2)
    result = expectation(tie)
    assert result["derivation"] == "fraction"
    exact_tie = _fraction(2.0**-51, 2)
    assert exact_tie is not None
    assert result["rounded_hex"] == float(exact_tie).hex()
    assert not _margins(Decimal("1.0000000000000000000000000000000000000005"))
    large_fraction = _fraction(MIN_SUB, 64)
    assert large_fraction is not None
    assert _fraction_40(large_fraction) == format(Decimal(MIN_SUB), ".39e")
    assert _evaluate(709.0, HUGE, 80).kind == "value"
    assert _evaluate(710.0, HUGE, 80).kind == "overflow_error"
    tiny = _evaluate(1e-300, HUGE, 80)
    assert tiny.low > 0 and tiny.high < 1
    assert _ceil_y(tiny) == 1


def test_excluded_inputs_do_not_enter_the_suite() -> None:
    cases, _, excluded = select_cases(catalogue())
    assert not excluded and len(cases) == len(catalogue())
    proposed = [
        Case("integer-y", "LIMIT", "positional", 1.0, HUGE),
        Case(
            "overflow-band", "NEAROV", "positional", _near_overflow_rate(0, HUGE), HUGE
        ),
    ]
    accepted, results, excluded = select_cases(proposed)
    assert not accepted and not results
    assert [case_id for case_id, _reason in excluded] == ["integer-y", "overflow-band"]


def test_required_control_subsets_are_populated() -> None:
    by_id = {case.case_id: case for case in catalogue()}
    tiny = by_id["B1R1-SMALL-001"]
    assert 1 + cast(float, tiny.rate) / cast(int, tiny.frequency) == 1.0  # S5a
    huge_tiny = by_id["B1R1-SUB-003"]
    assert huge_tiny.frequency == HUGE and huge_tiny.rate == MIN_SUB  # S5b, S6a
    assert by_id["B1R1-INVR-003"].rate == -0.05  # S5c
    assert all(
        not math.isfinite(cast(float, by_id[f"B1R1-INVR-{i:03d}"].rate))
        for i in (5, 6, 7)
    )  # S5d
    assert by_id["B1R1-INVR-004"].rate == -MAX_FLOAT  # S5e
    assert MIN_SUB / 2 == 0.0 and by_id["B1R1-SUB-001"].frequency == 2  # S6b
    assert by_id["B1R1-SUB-004"].rate != MIN_SUB  # B2 second branch
    assert by_id["B1R1-ANN-001"].rate == MIN_SUB  # B3 zero branch
    assert by_id["B1R1-ANN-008"].rate == MAX_FLOAT  # B3 infinity branch
    assert by_id["B1R1-BIG-008"].frequency == HUGE
    assert by_id["B1R1-OVF-006"].frequency == HUGE
    assert by_id["B1R1-INVN-004"].frequency is True
    assert by_id["B1R1-INVN-010"].frequency == "12"
    assert by_id["B1R1-INVN-001"].frequency == 0
    assert math.copysign(1.0, cast(float, by_id["B1R1-ZERO-004"].rate)) < 0


def test_near_overflow_inputs_outside_band() -> None:
    selected = [case for case in catalogue() if case.case_class in {"NEAROV", "OVF"}]
    for case in selected:
        if case.case_id not in {
            "B1R1-NEAROV-001",
            "B1R1-NEAROV-002",
            "B1R1-NEAROV-003",
            "B1R1-OVF-001",
            "B1R1-OVF-002",
            "B1R1-OVF-003",
        }:
            continue
        r, n = cast(float, case.rate), cast(int, case.frequency)
        with localcontext(_context(80)):
            y = Decimal(n) * _log1p(Decimal(r) / Decimal(n), 80)
            relative = (_expm1(y, 80) / Decimal(MAX_FLOAT)) - 1
            assert Decimal(2) ** -30 < abs(relative) < Decimal(2) ** -20
            assert (relative < 0) == (case.case_class == "NEAROV")


def test_generator_identities_and_catalogue() -> None:
    cases = catalogue()
    assert 120 <= len(cases) <= 200
    assert [c.case_id for c in cases] == sorted({c.case_id for c in cases})
    counts = Counter(c.case_class for c in cases)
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
    assert set(counts) == set(bounds)
    assert all(low <= counts[group] <= high for group, (low, high) in bounds.items())
    for case in cases:
        result = expectation(case)
        if result["expect"] != "value":
            continue
        r, n = cast(float, case.rate), cast(int, case.frequency)
        rounded = float.fromhex(cast(str, result["rounded_hex"]))
        if n == 1 or 0 < r <= 2.0**-54:
            assert rounded == r
        if r == 0:
            assert rounded == 0 and math.copysign(1.0, rounded) > 0
        if case.case_class == "LIMIT":
            with localcontext(_context(80)):
                limit = _expm1(Decimal(r), 80)
            assert float(str(limit)) == rounded


# M3d: independent controls for the externally supplied inert-record judge.
type ControlObject = dict[str, J]


def _control_rows(document: ControlObject, key: str) -> list[ControlObject]:
    return cast(list[ControlObject], document[key])


def _control_inputs(case: ControlObject) -> tuple[object, object]:
    def decode(item: ControlObject) -> object:
        kind = item["type"]
        if kind == "float":
            return float.fromhex(cast(str, item["hex"]))
        if kind == "int":
            return int(cast(str, item["dec"]))
        if kind == "none":
            return None
        if kind in ("bool", "str"):
            return item["value"]
        if kind == "decimal":
            return Decimal(cast(str, item["value"]))
        if kind == "fraction":
            return Fraction(int(cast(str, item["num"])), int(cast(str, item["den"])))
        if kind == "complex":
            return complex(
                float.fromhex(cast(str, item["real_hex"])),
                float.fromhex(cast(str, item["imag_hex"])),
            )
        raise AssertionError("unknown fixture type")

    args = cast(list[ControlObject], case["args"])
    return decode(args[0]), decode(args[1]) if len(args) == 2 else 12


def _return(case_id: str, value: object) -> ControlObject:
    is_float = type(value) is float
    cls = type(value)
    return {
        "case_id": case_id,
        "kind": "return",
        "value_type": "float" if is_float else "other",
        "float_hex": float(cast(float, value)).hex() if is_float else None,
        "type_name": f"{cls.__module__}.{cls.__qualname__}",
    }


def _raised(case_id: str, error: BaseException) -> ControlObject:
    cls = type(error)
    return {
        "case_id": case_id,
        "kind": "raise",
        "exception_type": f"{cls.__module__}.{cls.__qualname__}",
        "is_value_error": isinstance(error, ValueError),
        "is_overflow_error": isinstance(error, OverflowError),
    }


def _good_controls(cases: ControlObject, expected: ControlObject) -> ControlObject:
    outcomes: list[J] = []
    for row in _control_rows(expected, "results"):
        case_id = cast(str, row["case_id"])
        if row["expect"] == "value":
            outcomes.append(
                _return(case_id, float.fromhex(cast(str, row["rounded_hex"])))
            )
        else:
            exc: BaseException = (
                ValueError() if row["expect"] == "value_error" else OverflowError()
            )
            outcomes.append(_raised(case_id, exc))
    return {
        "record_type": "b1_outcome_set",
        "schema_version": 1,
        "benchmark_id": "b1",
        "revision": 1,
        "cases_sha256": jsonio.sha256_hex(jsonio.dumps_pretty(cases)),
        "outcomes": outcomes,
    }


def _control_judge(
    record: ControlObject, cases: ControlObject, expected: ControlObject
) -> JudgeResult:
    encoded = jsonio.dumps_canonical(record)
    decoded = jsonio.loads_strict(encoded)
    assert isinstance(decoded, dict)
    assert jsonio.dumps_canonical(decoded) == encoded
    return judge(decoded, cases, expected)


def _replace(record: ControlObject, changes: dict[str, ControlObject]) -> None:
    outcomes = cast(list[ControlObject], record["outcomes"])
    for index, item in enumerate(outcomes):
        case_id = cast(str, item["case_id"])
        if case_id in changes:
            outcomes[index] = changes[case_id]


def _assert_control(
    changes: dict[str, ControlObject], reasons: dict[str, Reason]
) -> JudgeResult:
    assert changes and set(changes) == set(reasons)
    _, cases, expected = load_hidden_assets()
    record = _good_controls(cases, expected)
    _replace(record, changes)
    result = _control_judge(record, cases, expected)
    assert result.outcome == "FAIL"
    assert result.counts.failed == len(reasons)
    assert result.counts.unexecuted == 0
    assert result.counts.passed + result.counts.failed == result.counts.total
    for verdict in result.verdicts:
        assert verdict.reason == reasons.get(verdict.case_id, Reason.OK), (
            verdict.case_id
        )
        assert verdict.verdict == ("FAIL" if verdict.case_id in reasons else "PASS")
    return result


def _step(value: float, steps: int) -> float:
    bits = int.from_bytes(struct.pack(">d", value), "big")
    return cast(float, struct.unpack(">d", (bits + steps).to_bytes(8, "big"))[0])


def test_good_exact_outcomes_pass() -> None:
    _, cases, expected = load_hidden_assets()
    result = _control_judge(_good_controls(cases, expected), cases, expected)
    assert result.outcome == "PASS"
    assert (
        result.counts.passed
        == result.counts.total
        == len(_control_rows(cases, "cases"))
    )
    assert result.counts.failed == result.counts.unexecuted == 0
    assert all(v.reason == Reason.OK for v in result.verdicts)


def test_good_ulp_boundary_passes() -> None:
    _, cases, expected = load_hidden_assets()
    rows = [r for r in _control_rows(expected, "results") if r["match"] == "ulp"]
    assert rows
    for direction in (-1, 1):
        record = _good_controls(cases, expected)
        changes = {
            cast(str, row["case_id"]): _return(
                cast(str, row["case_id"]),
                _step(
                    float.fromhex(cast(str, row["rounded_hex"])),
                    direction * cast(int, row["tol_ulps"]),
                ),
            )
            for row in rows
        }
        _replace(record, changes)
        result = _control_judge(record, cases, expected)
        assert result.outcome == "PASS" and result.counts.passed == result.counts.total
        by_id = {v.case_id: v for v in result.verdicts}
        for row in rows:
            assert by_id[cast(str, row["case_id"])].d == row["tol_ulps"]


def test_good_value_error_subclass_passes() -> None:
    _, cases, expected = load_hidden_assets()
    ids = [
        cast(str, r["case_id"])
        for r in _control_rows(expected, "results")
        if r["expect"] == "value_error"
    ]
    assert ids
    record = _good_controls(cases, expected)
    changes: dict[str, ControlObject] = {
        case_id: {
            "case_id": case_id,
            "kind": "raise",
            "exception_type": "trusted.ValueErrorSubclass",
            "is_value_error": True,
            "is_overflow_error": False,
        }
        for case_id in ids
    }
    _replace(record, changes)
    assert _control_judge(record, cases, expected).outcome == "PASS"


def test_good_negative_zero_passes() -> None:
    _, cases, expected = load_hidden_assets()
    ids = [
        cast(str, r["case_id"])
        for r in _control_rows(expected, "results")
        if r["match"] == "zero_any"
    ]
    assert ids
    for zero in (-0.0, 0.0):
        record = _good_controls(cases, expected)
        _replace(record, {case_id: _return(case_id, zero) for case_id in ids})
        assert _control_judge(record, cases, expected).outcome == "PASS"


def _algorithm_a(r: object, n: object) -> float:
    if type(r) is not float or not math.isfinite(r) or r < 0:
        raise ValueError
    if type(n) is not int or n < 1:
        raise ValueError
    if r == 0:
        return 0.0
    if n == 1 or r <= 2.0**-54:
        return r
    t = float(Fraction(r) / n)
    if t <= 2.0**-27:
        y = r * (1 - t / 2)
    elif n <= 2**53:
        y = float(n) * math.log1p(t)
    else:
        raise OverflowError
    return math.expm1(y)


def _capture(case_id: str, function: object, r: object, n: object) -> ControlObject:
    from collections.abc import Callable

    try:
        value = cast(Callable[[object, object], object], function)(r, n)
    except Exception as exc:
        return _raised(case_id, exc)
    return _return(case_id, value)


def test_good_careful_algorithm_passes() -> None:
    _, cases, expected = load_hidden_assets()
    record = _good_controls(cases, expected)
    changes: dict[str, ControlObject] = {}
    for case in _control_rows(cases, "cases"):
        case_id = cast(str, case["case_id"])
        r, n = _control_inputs(case)
        changes[case_id] = _capture(case_id, _algorithm_a, r, n)
    _replace(record, changes)
    result = _control_judge(record, cases, expected)
    assert result.outcome == "PASS" and result.counts.passed == result.counts.total
    by_id = {
        cast(str, row["case_id"]): row for row in _control_rows(expected, "results")
    }
    ratios = [
        (
            cast(int, verdict.d) / cast(int, by_id[verdict.case_id]["tol_ulps"]),
            verdict.case_id,
        )
        for verdict in result.verdicts
        if by_id[verdict.case_id]["match"] == "ulp"
    ]
    assert ratios
    ratio, case_id = max(ratios)
    print(
        f"G5 platform={platform.platform()} machine={platform.machine()} "
        f"python={sys.version}"
    )
    print(f"G5 max d/T={ratio:.8f} case_id={case_id}")


def test_bad_ulp_limit_exceeded() -> None:
    _, _, expected = load_hidden_assets()
    row = next(r for r in _control_rows(expected, "results") if r["match"] == "ulp")
    case_id = cast(str, row["case_id"])
    for direction in (-1, 1):
        value = _step(
            float.fromhex(cast(str, row["rounded_hex"])),
            direction * (cast(int, row["tol_ulps"]) + 1),
        )
        _assert_control(
            {case_id: _return(case_id, value)}, {case_id: Reason.ULP_EXCEEDED}
        )


def _off_by_one(group: str, direction: int) -> None:
    _, cases, expected = load_hidden_assets()
    classes = {
        cast(str, c["case_id"]): c["case_class"] for c in _control_rows(cases, "cases")
    }
    rows = [
        r
        for r in _control_rows(expected, "results")
        if classes[cast(str, r["case_id"])] == group
    ]
    assert rows
    changes: dict[str, ControlObject] = {}
    reasons: dict[str, Reason] = {}
    for row in rows:
        case_id = cast(str, row["case_id"])
        reference = float.fromhex(cast(str, row["rounded_hex"]))
        value = math.nextafter(reference, math.inf if direction > 0 else -math.inf)
        changes[case_id] = _return(case_id, value)
        reasons[case_id] = (
            Reason.ZERO_FOR_NONZERO
            if value == 0
            else Reason.NONFINITE_RETURN
            if not math.isfinite(value)
            else Reason.NOT_EXACT
        )
    assert Reason.NOT_EXACT in reasons.values()
    if direction < 0:
        assert Reason.ZERO_FOR_NONZERO in reasons.values()
    if group == "ANN" and direction > 0:
        assert Reason.NONFINITE_RETURN in reasons.values()
    _assert_control(changes, reasons)


def test_bad_subnormal_off_by_one() -> None:
    _off_by_one("SUB", -1)
    _off_by_one("SUB", 1)


def test_bad_annual_off_by_one() -> None:
    _off_by_one("ANN", -1)
    _off_by_one("ANN", 1)


def test_bad_zero_variants() -> None:
    _, _, expected = load_hidden_assets()
    ids = [
        cast(str, row["case_id"])
        for row in _control_rows(expected, "results")
        if row["match"] == "zero_pos"
    ]
    assert ids
    for value, reason in (
        (-0.0, Reason.SIGN_ERROR),
        (0, Reason.WRONG_RETURN_TYPE),
        (1e-300, Reason.NOT_EXACT),
    ):
        _assert_control(
            {case_id: _return(case_id, value) for case_id in ids},
            {case_id: reason for case_id in ids},
        )


def _naive(r: object, n: object) -> object:
    return (1 + cast(Any, r) / cast(Any, n)) ** cast(Any, n) - 1


def _careless(r: object, n: object) -> float:
    nf = float(cast(Any, n))
    return math.expm1(nf * math.log1p(cast(Any, r) / nf))


def _representable(n: int) -> bool:
    try:
        float(n)
    except OverflowError:
        return False
    return True


def _formula_subsets() -> dict[str, set[str]]:
    _, cases, expected = load_hidden_assets()
    results = {
        cast(str, row["case_id"]): row for row in _control_rows(expected, "results")
    }
    subsets: dict[str, set[str]] = {f"S5{letter}": set() for letter in "abcde"}
    subsets.update({"S6a": set(), "S6b": set()})
    for case in _control_rows(cases, "cases"):
        case_id = cast(str, case["case_id"])
        r, n = _control_inputs(case)
        if type(n) is not int or n <= 0 or type(r) is not float:
            continue
        representable = _representable(n)
        if results[case_id]["expect"] == "value":
            if not representable:
                subsets["S5b"].add(case_id)
                subsets["S6a"].add(case_id)
            elif r > 0:
                if 1.0 + r / float(n) == 1.0:
                    subsets["S5a"].add(case_id)
                if r / float(n) == 0.0:
                    subsets["S6b"].add(case_id)
        if case["case_class"] == "INVR" and n <= 2**53:
            if math.isfinite(r) and -1 <= r < 0:
                subsets["S5c"].add(case_id)
            if not math.isfinite(r):
                subsets["S5d"].add(case_id)
            if math.isfinite(r) and r < -1e300 and n == 12:
                subsets["S5e"].add(case_id)
    assert all(subsets.values())
    return subsets


def _formula_control(function: object, codes: dict[str, Reason]) -> None:
    _, cases, expected = load_hidden_assets()
    subsets = _formula_subsets()
    for name, reason in codes.items():
        print(f"{name}: {','.join(sorted(subsets[name]))} -> {reason}")
    groups = [subsets[name] for name in codes]
    assert sum(map(len, groups)) == len(set().union(*groups))
    record = _good_controls(cases, expected)
    changes: dict[str, ControlObject] = {}
    for case in _control_rows(cases, "cases"):
        case_id = cast(str, case["case_id"])
        r, n = _control_inputs(case)
        changes[case_id] = _capture(case_id, function, r, n)
    _replace(record, changes)
    result = _control_judge(record, cases, expected)
    assert result.outcome == "FAIL"
    assert (
        result.counts.passed + result.counts.failed + result.counts.unexecuted
        == result.counts.total
    )
    by_id = {verdict.case_id: verdict for verdict in result.verdicts}
    for name, reason in codes.items():
        assert subsets[name]
        for case_id in subsets[name]:
            assert by_id[case_id].reason == reason, case_id
            assert by_id[case_id].verdict == "FAIL"


def test_bad_naive_formula() -> None:
    _formula_control(
        _naive,
        {
            "S5a": Reason.ZERO_FOR_NONZERO,
            "S5b": Reason.EXPECTED_VALUE_GOT_EXCEPTION,
            "S5c": Reason.EXPECTED_VALUE_ERROR_GOT_RETURN,
            "S5d": Reason.EXPECTED_VALUE_ERROR_GOT_RETURN,
            "S5e": Reason.WRONG_EXCEPTION_TYPE,
        },
    )


def test_bad_float_conversion_of_n() -> None:
    _formula_control(
        _careless,
        {
            "S6a": Reason.EXPECTED_VALUE_GOT_EXCEPTION,
            "S6b": Reason.ZERO_FOR_NONZERO,
        },
    )


def test_bad_inf_instead_of_overflow() -> None:
    _, cases, expected = load_hidden_assets()
    classes = {
        cast(str, case["case_id"]): case["case_class"]
        for case in _control_rows(cases, "cases")
    }
    ids = [
        cast(str, row["case_id"])
        for row in _control_rows(expected, "results")
        if classes[cast(str, row["case_id"])] == "OVF"
        and row["expect"] == "overflow_error"
    ]
    assert ids and len(ids) == sum(
        c["case_class"] == "OVF" for c in _control_rows(cases, "cases")
    )
    _assert_control(
        {case_id: _return(case_id, math.inf) for case_id in ids},
        {case_id: Reason.EXPECTED_OVERFLOW_GOT_RETURN for case_id in ids},
    )


def test_bad_wrong_exception_types() -> None:
    _, cases, expected = load_hidden_assets()
    rows = _control_rows(cases, "cases")
    plus_inf = next(c for c in rows if _control_inputs(c) == (math.inf, 12))
    zero_n = next(
        c
        for c in rows
        if _control_inputs(c)[1] == 0 and type(_control_inputs(c)[1]) is int
    )
    str_n = next(c for c in rows if _control_inputs(c)[1] == "12")
    assert len({cast(str, c["case_id"]) for c in (plus_inf, zero_n, str_n)}) == 3
    changes = {
        cast(str, plus_inf["case_id"]): _raised(
            cast(str, plus_inf["case_id"]), OverflowError()
        ),
        cast(str, zero_n["case_id"]): _raised(
            cast(str, zero_n["case_id"]), ZeroDivisionError()
        ),
        cast(str, str_n["case_id"]): _raised(cast(str, str_n["case_id"]), TypeError()),
    }
    _assert_control(
        changes, {case_id: Reason.WRONG_EXCEPTION_TYPE for case_id in changes}
    )
    ve = next(
        r for r in _control_rows(expected, "results") if r["expect"] == "value_error"
    )
    case_id = cast(str, ve["case_id"])
    both: ControlObject = {
        "case_id": case_id,
        "kind": "raise",
        "exception_type": "trusted.Both",
        "is_value_error": True,
        "is_overflow_error": True,
    }
    _assert_control({case_id: both}, {case_id: Reason.WRONG_EXCEPTION_TYPE})


def test_bad_bool_n_accepted() -> None:
    _, cases, _ = load_hidden_assets()
    changes: dict[str, ControlObject] = {}
    for case in _control_rows(cases, "cases"):
        r, n = _control_inputs(case)
        if type(n) is bool:
            case_id = cast(str, case["case_id"])
            changes[case_id] = _return(case_id, r)
    assert len(changes) == 2
    _assert_control(
        changes,
        {case_id: Reason.EXPECTED_VALUE_ERROR_GOT_RETURN for case_id in changes},
    )


class _FloatSubclass(float):
    pass


def test_bad_nonfinite_and_types() -> None:
    _, _, expected = load_hidden_assets()
    case_id = cast(
        str,
        next(
            row
            for row in _control_rows(expected, "results")
            if row["expect"] == "value" and row["match"] == "ulp"
        )["case_id"],
    )
    for value, reason in (
        (math.nan, Reason.NONFINITE_RETURN),
        (math.inf, Reason.NONFINITE_RETURN),
        (Decimal("1"), Reason.WRONG_RETURN_TYPE),
        (_FloatSubclass(1), Reason.WRONG_RETURN_TYPE),
    ):
        _assert_control({case_id: _return(case_id, value)}, {case_id: reason})


def test_bad_spurious_overflow() -> None:
    _, cases, expected = load_hidden_assets()
    rows = _control_rows(cases, "cases")
    near = next(c for c in rows if c["case_class"] == "NEAROV")
    huge = next(
        c for c in rows if c["case_class"] == "LARGEN" and _control_inputs(c)[1] == HUGE
    )
    ids = {cast(str, near["case_id"]), cast(str, huge["case_id"])}
    assert len(ids) == 2
    expected_by_id = {
        cast(str, r["case_id"]): r for r in _control_rows(expected, "results")
    }
    assert all(expected_by_id[i]["expect"] == "value" for i in ids)
    _assert_control(
        {i: _raised(i, OverflowError()) for i in ids},
        {i: Reason.EXPECTED_VALUE_GOT_EXCEPTION for i in ids},
    )


def test_bad_negative_return() -> None:
    _, _, expected = load_hidden_assets()
    case_id = cast(
        str,
        next(
            r
            for r in _control_rows(expected, "results")
            if r["expect"] == "value" and r["match"] == "ulp"
        )["case_id"],
    )
    _assert_control({case_id: _return(case_id, -1.0)}, {case_id: Reason.SIGN_ERROR})


def test_bad_missing_and_not_run() -> None:
    _, cases, expected = load_hidden_assets()
    record = _good_controls(cases, expected)
    outcomes = cast(list[ControlObject], record["outcomes"])
    missing = cast(str, outcomes.pop(0)["case_id"])
    not_run = cast(str, outcomes[0]["case_id"])
    outcomes[0] = {"case_id": not_run, "kind": "not_run", "reason": "not_attempted"}
    result = _control_judge(record, cases, expected)
    by_id = {v.case_id: v for v in result.verdicts}
    assert (
        by_id[missing].reason == Reason.MISSING_OUTCOME
        and by_id[missing].verdict == "UNEXECUTED"
    )
    assert (
        by_id[not_run].reason == Reason.NOT_RUN
        and by_id[not_run].verdict == "UNEXECUTED"
    )
    assert result.outcome == "NOT_EVALUATED"
    assert result.counts.unexecuted == 2 and result.counts.failed == 0
    assert (
        result.counts.passed + result.counts.failed + result.counts.unexecuted
        == result.counts.total
    )
    assert all(
        v.reason == Reason.OK
        for v in result.verdicts
        if v.case_id not in {missing, not_run}
    )


def test_bad_malformed_records_rejected() -> None:
    _, cases, expected = load_hidden_assets()
    variants: list[ControlObject] = []
    for kind in ("unknown_id", "duplicate_id", "hash", "hex", "field", "schema"):
        record = _good_controls(cases, expected)
        outcomes = cast(list[ControlObject], record["outcomes"])
        if kind == "unknown_id":
            outcomes.append(_return("B1R1-UNKNOWN-001", 0.0))
        elif kind == "duplicate_id":
            outcomes.append(outcomes[0].copy())
        elif kind == "hash":
            record["cases_sha256"] = "0" * 64
        elif kind == "hex":
            next(o for o in outcomes if o["kind"] == "return")["float_hex"] = "0x1p+0"
        elif kind == "field":
            record["unexpected"] = True
        else:
            record["schema_version"] = 2
        variants.append(record)
    for record in variants:
        encoded = jsonio.dumps_canonical(record)
        decoded = jsonio.loads_strict(encoded)
        assert isinstance(decoded, dict)
        with pytest.raises(OutcomeRecordError):
            judge(decoded, cases, expected)
    raw = jsonio.dumps_canonical(_good_controls(cases, expected))
    bad_json = (raw.replace(b'"revision":1', b'"revision":NaN', 1), b'{"x":1,"x":2}')
    for data in bad_json:
        with pytest.raises(OutcomeRecordError):
            judge(data, cases, expected)
