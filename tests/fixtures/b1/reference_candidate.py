"""Trusted G5 reference: Algorithm A from docs/b1-acceptance.md §5(c), §11.8."""

import math
from fractions import Fraction


def nominal_to_effective_rate(nominal_rate: float, periods_per_year: int = 12) -> float:
    if (
        type(nominal_rate) is not float
        or not math.isfinite(nominal_rate)
        or nominal_rate < 0
    ):
        raise ValueError
    if type(periods_per_year) is not int or periods_per_year < 1:
        raise ValueError
    if nominal_rate == 0:
        return 0.0
    if periods_per_year == 1 or nominal_rate <= 2.0**-54:
        return nominal_rate
    t = float(Fraction(nominal_rate) / periods_per_year)
    if t <= 2.0**-27:
        y = nominal_rate * (1 - t / 2)
    elif periods_per_year <= 2**53:
        y = float(periods_per_year) * math.log1p(t)
    else:
        raise OverflowError
    return math.expm1(y)
