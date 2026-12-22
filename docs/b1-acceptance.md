# B1 r1 Independent Numerical Acceptance Suite (M3)

Benchmark `b1`, revision 1, suite `b1-acceptance`, suite_revision 1,
scoring_revision 1, tolerance policy v1. The authoritative frozen state is the
`frozen` field of `benchmarks/b1/r1/hidden/manifest.json`; the development
ledger records the frozen manifest SHA-256.

## 1. Scope, provenance and trust boundary

**Provenance.** The authoritative specification is the user-supplied B1 text
(formerly E6a-CODE-GENERATION). It is reproduced here verbatim:

    def nominal_to_effective_rate(nominal_rate: float, periods_per_year: int = 12) -> float:
    effective_rate = (1 + nominal_rate / periods_per_year) ** periods_per_year - 1
    1. Accept finite, nonnegative nominal rates.
    2. Require periods_per_year to be a positive integer, excluding bool.
    3. Raise ValueError for invalid inputs.
    4. Preserve numerical accuracy for very small positive rates, including 1e-20 and subnormal values.
    5. Return exactly 0.0 for zero nominal rates.
    6. Preserve the original rate for annual compounding.
    7. Raise OverflowError when the mathematical result exceeds the finite float range.
    8. Support arbitrarily large positive integer compounding frequencies, including 10**400.
    9. Candidate implementations must use only the Python standard library.
    10. Candidates must provide pytest tests and explain their numerical methods and limitations.

Notation: r = nominal_rate, n = periods_per_year, f(r, n) = (1 + r/n)^n − 1
evaluated exactly, y = n·log1p(r/n) = ln(1 + f), u = 2^-53,
DBL_MAX = (2 − 2^-52)·2^1023.

**What M3 does.**
- Freezes hidden reference data in the three approved files:
  `benchmarks/b1/r1/hidden/{manifest,acceptance_cases,expected_results}.json`.
- Re-derives every expected value independently in a test (a second derivation).
- Provides a host-side **judge** that compares *inert candidate outcome
  records* (strict JSON data, §6) with the hidden expectations.
- Provides controls showing that the judge accepts correct outcomes and rejects
  defective ones for the asserted reason.

**What M3 does not do.**
- It never executes, imports or evaluates candidate code. Execution is M4/M5.
- It makes no change to `src/` and adds no dependencies. Only stdlib and pytest
  are used, and tests may import `model_benchmarks.jsonio`.
- It does not check requirements 9 and 10 (see §2).
- It does not classify timeouts beyond the record vocabulary in §6.

**Trust boundary (D8).** Hidden assets live under `benchmarks/b1/r1/hidden/`.
Records refer to them only by hash: `AcceptanceReference.hidden_assets_sha256`
is the SHA-256 of the raw bytes of `manifest.json`.
- `expected_results.json` and `manifest.json` never enter candidate prompts or
  containers.
- In M5, only the inputs from `acceptance_cases.json` may enter a container, and
  only after M4 acceptance.
- This document is host-only material. It may contain case-class descriptions
  and example inputs. It contains no hidden per-case expected-result
  strings: no `rounded_hex`, no `reference_decimal` and no per-case tolerance
  values. It must never be supplied to candidates or placed in candidate
  prompts or containers.

**Files.**
- `tests/test_b1_acceptance.py` (coder) contains: asset loading, manifest and
  hash verification, the independent reference, and the judge.
- `tests/test_b1_acceptance_controls.py` (tester) contains: the tester's
  reference generator (as the provenance of the hidden files) and the controls.
- The judge moves to `src/` in M5, with its own design approval.

## 2. Requirement-to-test coverage matrix

Expected kinds: V = float value, VE = ValueError, OE = OverflowError.

Match rules:
- EX: bitwise equal to the reference.
- Z: exactly +0.0.
- Z±: ±0.0.
- U: within T ULP (§5).

Test names prefixed `a:` are in `test_b1_acceptance.py`; `c:` are in
`test_b1_acceptance_controls.py`.

| Requirement | Case classes | Kind | Rule | Tests |
|---|---|---|---|---|
| R1 finite nonneg accepted | ORD, DEF, KW, SMALL, CANC, BIG, ZERO | V | U / Z | a:test_reference_matches_hidden_expected; c:test_good_exact_outcomes_pass |
| R1 non-finite/negative rejected | INVR | VE | exception | a:test_judge_exception_rules; c:test_bad_wrong_exception_types |
| R2 n positive int, not bool | INVN, INVT | VE | exception | c:test_bad_bool_n_accepted, c:test_bad_wrong_exception_types |
| R3 ValueError for invalid | INVR, INVT, INVN | VE | exception (subclass allowed) | c:test_good_value_error_subclass_passes |
| R4 small rates, 1e-20 | SMALL | V | U (reference = r) | a:test_reference_identities; c:test_bad_naive_formula |
| R4 subnormal | SUB | V | EX | c:test_bad_subnormal_off_by_one |
| R5 zero → 0.0 | ZERO | V | Z (+0.0 input), Z± (−0.0 input) | c:test_bad_zero_variants |
| R6 n = 1 identity | ANN | V | EX | c:test_bad_annual_off_by_one |
| R7 overflow | OVF | OE | exception | c:test_bad_inf_instead_of_overflow |
| R7 no spurious overflow | NEAROV, BIG, ANN (DBL_MAX) | V | U / EX | c:test_bad_spurious_overflow |
| R8 huge n incl. 10**400 | LARGEN, LIMIT | V | U / EX | c:test_bad_float_conversion_of_n |
| Arch: Decimal reference | all V/OE | — | — | a:test_reference_matches_hidden_expected |
| Arch: Fraction exact | ORD/SMALL/ANN with n ≤ 64 | — | — | a:test_fraction_exact_cases_agree |
| Arch: underflow (intermediate r/n) | NB, LARGEN, SUB | V | U / EX | c:test_bad_naive_formula |
| Arch: cancellation | SMALL, CANC | V | U | c:test_bad_naive_formula |
| Arch: continuous limit | LIMIT | V | U; reference = fl(expm1 r) | a:test_reference_identities |
| Arch: missing / non-finite / wrong type | any | — | reason codes §6 | c:test_bad_missing_and_not_run, c:test_bad_nonfinite_and_types |
| Arch rule 12 counts | aggregate | — | p+f+u = total | a:test_judge_aggregate_invariant |
| Tolerance policy integrity | all U | — | T formula | a:test_tolerance_values_match_policy |
| T achievable by careful binary64 algorithm (pre-freeze) | all | V/VE/OE | all rules | c:test_good_careful_algorithm_passes (G5) |
| Huge-n overflow/finite decision | LARGEN, BIG, OVF | V/OE | y interval (§4) | a:test_reference_huge_n_overflow_decision |
| Asset integrity | — | — | hashes, canonical | a:test_manifest_schema_and_hashes, a:test_hidden_files_are_canonical_strict_json, a:test_case_catalogue_structure, a:test_expected_results_one_to_one |
| Record validation | — | — | rejection | c:test_bad_malformed_records_rejected |
| R9 stdlib only | — | deferred M5 | — | none in M3 |
| R10 tests and explanation | — | deferred M5 | — | none in M3 |

**R9 (deferred to M5).** M5 should apply two checks:
1. A static import scan of the extracted candidate artifact. Only modules in
   `sys.stdlib_module_names` and the candidate's own module are allowed.
2. Execution in a container that has only the stdlib, so any third-party import
   fails.

M3 contributes only one thing: correct outcome records cannot need third-party
types (the return type must be exactly `float`).

**R10 (deferred to M5).** M5 records whether candidate pytest tests exist and
whether they run in the sandbox. These tests stay separate from the acceptance
tests and are never used for scoring correctness. Whether an explanation is
present is a documented rubric item (M5/M7). M3 provides nothing for R10.

## 3. Case catalogue

**Case IDs.**
- Format: `B1R1-<CLASS>-<NNN>`, where NNN is zero-padded and starts at 001.
- Cases are sorted by case_id.
- IDs are never reused across revisions.

**Call forms.**
- `positional`: `f(r, n)`.
- `keyword`: `f(nominal_rate=r, periods_per_year=n)`.
- `default_n`: `f(r)`.

The hidden files hold the exact inputs. Cases are chosen for coverage, never on
the basis of candidate behaviour. Target total: 120–200 cases.

| Class | Count | Content and rationale |
|---|---|---|
| ORD | 15–25 | Ordinary rates in (0, 1] (for example typical money-market to 100% rates) × n ∈ {2, 4, 12, 52, 360, 365, 8760}. Includes rates that are not exactly representable in decimal. Base correctness. |
| DEF | 3 | `default_n` calls; the expected value equals the n = 12 reference. |
| KW | 2 | `keyword` calls; checks the specified parameter names. |
| ZERO | 5 | r = +0.0 with n ∈ {1, 12, 10**400-class}; r = −0.0 with n ∈ {1, 12} (Z±, see §10). |
| ANN | 8 | n = 1 across magnitudes: min subnormal, other subnormal, 1e-20-class, ordinary, > 1, ~1e300, DBL_MAX. Exact identity. Finite at DBL_MAX: must not overflow. |
| SMALL | 10–14 | 1e-20-class, 1e-16…1e-12, the 2^-54 boundary, and the transition just above 2^-52 where the reference first differs from r. n ∈ {2, 12, 365, huge}. |
| CANC | 10–14 | r ∈ [1e-9, 1e-3] with n from 12 to 10**9 or more. A naive formula loses about log10(n/r) digits here. |
| SUB | 8–10 | Subnormal r: minimum, middle, maximum × n ∈ {2, 12, 365, 10**400-class}. Exact (§5). |
| NB | 4–6 | Smallest normal rates (r ∈ [2^-1022, 2^-1018]) with n = 12 (r/n becomes subnormal) and huge n (r/n underflows to 0). |
| LARGEN | 12–16 | Ordinary r with n ∈ {2^53, 2^53+1, 10^16, 10^20, 10^100, 10^308, > DBL_MAX (for example 10^309), 10**400-class, 10^1000, a ~4000-digit n}. n must have ≤ 4000 decimal digits (CPython int/str limit is 4300). |
| LIMIT | 6–8 | n ≥ 10**400-class with r from 1e-10 to ~700. The reference equals the correctly rounded expm1(r) (§4 identity). |
| BIG | 8–10 | Large finite results: r from 1 to ~1e150 with small n, and r up to ~709 with huge n. Includes y up to about 709 and a 709-class rate with a 10**400-class n (must be finite). |
| NEAROV | 3–4 | Finite results at relative distance between 2^-30 and 2^-20 *below* DBL_MAX (n ∈ {2, 12, huge}). |
| OVF | 8–10 | Clear overflow, for example r ~1e308 with n = 12, r = DBL_MAX with n = 2, a 710-class rate with a 10**400-class n, r ≥ 800 with huge n, r ~1e300 with huge n. Also near overflow at relative distance between 2^-30 and 2^-20 *above* DBL_MAX. |
| INVR | 8–10 | Negative rates (−min subnormal, −1e-20-class, −0.05-class, −DBL_MAX), −inf, +inf, nan. n = 12 plus one case each with n = 1 and huge n. |
| INVT | 2–3 | Non-numeric rate: str, None, complex. |
| INVN | 10–13 | n = 0, n = −1, a huge negative n, True, False, 12.0, 1.5, inf, nan, "12", None, Fraction(12), Decimal("12"). One combined case with a negative rate and n = 0. |

**Excluded from r1 (indeterminate, see §10).** These are not scored:
- int, bool, Decimal or Fraction *rates*;
- int-subclass n;
- results inside the overflow exclusion band (§5);
- inputs whose reference lies too close to a binary64 rounding midpoint or a
  40-digit boundary for a robust decision (§4).

## 4. Expected-value derivation

**Inputs.** Each rate is the exact binary64 value, converted with
`Decimal(float)` or `Fraction(float)`. These conversions are exact. n is an
exact int.

**Common Decimal setting.** Each working precision P ∈ {80, 160} has its own
context: ROUND_HALF_EVEN, Emin = −999999, Emax = 999999, with traps for
InvalidOperation, DivisionByZero and Overflow.

Let ε_P = 10^(1−P). This bounds the relative error of one correctly rounded
Decimal operation. The decimal module documents `+ − × ÷`, `ln` and `exp` as
correctly rounded. Both `Decimal(r)` and `Decimal(n)` are exact. Error bounds
below are first-order; the constants are rounded up to absorb O(ε_P²) terms.

**Cancellation-safe log1p (required of both parties; written separately).**
`1 + t` is never formed when t < 10^-3.
- t < 10^-3: use the alternating series Σ(−1)^{k+1} t^k/k. Stop at the first
  term below 10^-(P+5)·t. The terms decrease, so the truncation error is at most
  that term. N ≤ ⌈P/3⌉ + 2 terms with at most 3 roundings each give a relative
  error ≤ 4(N+1)·ε_P ≤ 300·ε_P.
- t ≥ 10^-3: use `(1 + t).ln()`. Rounding 1 + t perturbs L by at most ε_P
  absolutely. Because L ≥ ln 1.001 > 9.99·10^-4, this is at most 1001·ε_P
  relative. Adding `ln`'s own rounding gives ≤ 1002·ε_P.

**Tester derivation (the hidden-file generator, in the controls file).**
1. t = Decimal(r)/Decimal(n), with one rounding.
2. L = log1p(t), using the safe form above.
3. y = n·L, with one rounding. The relative error of y is ρ_y ≤ 1004·ε_P.
4. Decide finite or overflow from the y interval (below and §5). exp is never
   evaluated for overflow cases.
5. f = expm1(y):
   - y < 10^-3: use the series Σ y^k/k!, stopping below 10^-(P+5)·y. The error
     is ≤ 1.001·ρ_y + 300·ε_P.
   - otherwise: use `y.exp() − 1`. The error is
     ≤ (e^y/f)·ε_P + (y·e^y/f)·ρ_y + ε_P ≤ 1001·ε_P + (1+y)·1004·ε_P + ε_P.
     For y ≤ 710 this is ≤ 7.2·10^5·ε_P, using e^y/f ≤ 1001 for y ≥ 10^-3 and
     y·e^y/f ≤ 1 + y.

Conservative bound for finite cases: E_P := 10^6·ε_P = 10^(7−P). So
E_80 = 10^-73 and E_160 = 10^-153.

Independence from n: Decimal is floating-point. t is about 10^-4330 at worst,
which is far inside Emin. So 10**400 and subnormal r need no extra digits.

**Coder derivation (in `test_b1_acceptance.py`).** This uses a positive
binomial series and is independent of `exp` and `ln`.
- Recurrence: a_1 = r and a_{k+1} = a_k·(r/(k+1))·((n − k)/n). f = Σ a_k. Each
  step has at most 3 roundings. Every term is positive.
- Termination (i): stop exactly at k = n. The next factor (n − n)/n is 0, so the
  finite binomial sum is complete and there is no tail.
- Termination (ii): once q_k = r/(k+1) ≤ 1/2, every later ratio
  a_{j+1}/a_j ≤ q_k. Stop when a_k·q_k/(1 − q_k) ≤ 10^-(P+5)·S.
- Hard cap: K_max = 20000 terms. Reaching it is a test error.
- Term count for finite cases. If n ≤ 20000, rule (i) ends the sum. Otherwise
  finiteness gives y ≤ 709.8, so r = n·expm1(y/n) ≤ y·e^(y/n) < 736. From
  k ≥ 1472, q_k ≤ 1/2, and each later term at least halves, so at most
  ⌈log2 10^(P+5)⌉ + 2 ≤ 552 more terms are needed (P = 160). Hence
  K ≤ 2030 < K_max.
- Accumulated rounding. The computed term is ã_k = a_k(1 + θ_k), with
  |θ_k| ≤ 3.03·k·ε_P. Positive summation adds at most 1.01·K·ε_P. The relative
  error of S is therefore ≤ 4.1·K_max·ε_P + 10^-(P+5) < 10^(6−P) ≤ E_P.
- y criterion. The coder writes its own safe log1p (above). Then
  ỹ = n·log1p(t), and y ∈ [y_lo, y_hi] = [ỹ(1 − 1100·ε_P), ỹ(1 + 1100·ε_P)].
  Compute Y_lo = ln(1 + DBL_MAX·(1 − 2^-30)) and
  Y_hi = ln(1 + DBL_MAX·(1 + 2^-30)) at P, each within 10·ε_P (relative), and
  form outward bounds Y_lo_lower = Y_lo·(1 − 20·ε_P) and
  Y_hi_upper = Y_hi·(1 + 20·ε_P). The gap Y_hi − Y_lo ≈ 1.9·10^-9 dwarfs
  these errors.
  - Finite: y_hi < Y_lo_lower.
  - Overflow: y_lo > Y_hi_upper.
  - Anything else is a band or numerically indeterminate case. The generator
    must not emit such cases, and the coder test fails on one.
- Overflow corroboration. A rounded partial sum is never a bound by itself. Use
  the rigorous lower bound S_k·(1 − 10^(6−P)), which is valid for every
  k ≤ K_max by the accumulated-rounding bound.
  - Every OE case must reach a lower bound > DBL_MAX·(1 + 2^-30) within K_max
    terms. Summation stops as soon as it does.
  - Every V case with n > 1 must end with
    S·(1 + 10^(6−P)) < DBL_MAX·(1 − 2^-30). For n = 1 the exact identity
    applies (including r = DBL_MAX) and no band corroboration is performed.
- In-test regressions (fixed literals, not hidden data). With a 10**400-class
  n, the helper must give:
  - r = 709.0: finite, with the y interval containing about 709;
  - r = 710.0: overflow;
  - r = 1e-300: log1p(t) > 0 and y ≈ r. This guards against forming 1 + t.

**Exact Fraction derivation (both parties).** For n ≤ 64, also compute
F = (1 + Fraction(r)/n)^n − 1 exactly, provided the bit size is ≤ 2^20 bits.
F is authoritative. Whenever the margin check below passes, the Decimal
result must round to the same binary64 value and 40-digit string as F. When
the margin fails and F is available, F alone determines both stored
roundings; Decimal approximations must still meet their numerical error
bounds but need not round identically at an exact or near boundary. Example:
n = 2 with r = 2^-51 gives an exact half-ULP tie, which F resolves. Rounding F
to 40 digits uses exact half-even integer arithmetic.

**Rounding to binary64.** Round half-even with unbounded precision, including
gradual underflow to subnormals. Overflow is handled by §5.
- Tester: `float(str(D))`. CPython's dtoa conversion is correctly rounded.
- Coder: exact integer rounding. Convert D or F to a Fraction, find the exponent
  e = max(floor(log2 x), −1022), compute the mantissa = x / 2^(e−52), and round
  half-even to an integer.

**Robustness and agreement check (both parties).** Each party computes its
reference at P = 80 and at P = 160 independently, in separate contexts and
without reusing intermediate values.
- Margin. Let D be the P = 160 value. Its relative distance to the nearest
  binary64 rounding midpoint (including the subnormal grid) must exceed
  M = 10^-60. So must its relative distance to the nearest 40-significant-digit
  rounding boundary (half a unit in the 40th digit).
- Why this guarantees agreement. E_160 ≤ 10^-153 and E_80 ≤ 10^-73 are both far
  below M. So the exact f, the P = 80 value and the P = 160 value all lie on the
  same side of every such boundary. The two precisions must therefore agree on
  both `rounded_hex` and the 40-digit string, and they are compared on both. A
  disagreement indicates a defect, not a rounding accident.
- If the margin fails: use the Fraction result (n ≤ 64), or exclude the input.
  Exclusion is a generator action; the coder test fails on such a case.
- Overflow cases: the y intervals at both precisions must lie outside the band
  on the same side.

**Stored precision and agreement.**
- `reference_decimal`: the reference rounded half-even to 40 significant
  digits, rendered as `format(d, ".39e")`.
- `rounded_hex`: `float.hex` of the correctly rounded binary64 value.
- The coder's derivation must reproduce both strings *exactly*, as must `expect`
  and `tol_ulps`. Any disagreement is a blocking defect to investigate. It is
  never resolved by editing one side to match the other.

**Identity cross-checks** (in `a:test_reference_identities`, applied to the
references):
1. n = 1 ⇒ reference == r (because (1 + r) − 1 = r exactly).
2. r = +0 ⇒ +0.0.
3. 0 < r ≤ 2^-54 ⇒ reference == r for every n. Proof: f ≥ r, and
   (f − r)/r ≤ (e^r − 1 − r)/r < 0.51·r ≤ 2^-55·1.02. This is below half an ULP
   in relative terms, and half an ULP is more than 2^-54 relative. Hence SUB and
   1e-20-class references equal r. Also f ≥ r, so a subnormal reference implies
   a subnormal r.
4. Monotonicity: for fixed r > 0, the reference is non-decreasing in n and
   ≤ fl(expm1(r)).
5. Limit: 0 < e^r − 1 − f ≤ e^r·r²/(2n). Derivation:
   y ≥ r − r²/(2n) and 1 − e^-x ≤ x. So for n ≥ 10^400 with r ≤ 710 the
   reference equals the correctly rounded expm1(r), provided the midpoint
   margin M holds. The cross-check computes expm1(r) separately at P = 80
   using a cancellation-safe expm1 (the series Σ r^k/k! for r < 10^-3, never
   `exp(r) − 1` there), applies the P = 80 error bound and the margin M, and
   is applied to LIMIT cases; for r < 10^-3 it must not use fixed-precision
   `exp(r) − 1`, which returns zero for tiny r.
6. Small r: f = r + r²(n−1)/(2n) + r³(n−1)(n−2)/(6n²) + O(r⁴). For CANC/SMALL
   cases with r ≤ 1e-6, check the three-term value against the reference to
   relative error ≤ r³.

## 5. Tolerance policy v1

**Metric.**
- ord(x) = the signed integer of the IEEE bit pattern, with negatives mapped to
  −(bits & 0x7FFF_FFFF_FFFF_FFFF), so ±0 → 0.
- d(c, R) = |ord(c) − ord(R)|: the number of binary64 steps between the
  candidate value c and the correctly rounded reference R.
- No absolute tolerance is used anywhere.

**Match rules.**

| Rule | Applies to | Pass condition |
|---|---|---|
| Z | r = +0.0 | c is the float +0.0, bitwise |
| Z± | r = −0.0 | c is a float equal to 0.0, either sign |
| EX | ANN (n = 1); any case whose R is subnormal (SUB, ANN subnormal) | c is bitwise equal to R |
| U | every other value case | c is finite, c > 0, and d(c, R) ≤ T |

**ULP tolerance.** T = 8 + 4·⌈y⌉, where y = ln(1 + f).
- T = 12 for y ∈ (0, 1]. This covers ordinary, small, subnormal-adjacent and
  most huge-n cases.
- T reaches 2848 at y ≈ 709.8, the top of the finite range.
- y is transcendental for r > 0, so ⌈y⌉ is never ambiguous. Both parties
  determine ⌈y⌉ rigorously from the y interval [y_lo, y_hi] (§4): for y < 1
  it suffices that y_hi < 1 (y > 0 holds because r > 0); for y ≥ 1 the
  relative distance from y to the nearest integer must exceed 10^-60, which
  places the whole interval strictly between consecutive integers. A case
  failing this test is excluded by the generator, and the coder test fails on
  one.

**Justification of T.**

(a) **Frozen conformance bound.** T is part of policy v1. It is fixed before any
candidate evaluation and is never derived from candidate performance.

(b) **Achievable within R9.** Stdlib Decimal or Fraction methods (§4) produce
the correctly rounded value (d = 0) for every case. T never demands more than
the standard library permits.

(c) **Conditional analysis of a careful binary64 algorithm A.**

*Assumption L.* On the target platform, CPython's `math.log1p` and `math.expm1`
return results within 1 ULP of the exact value for the arguments used. This is
an assumption. This plan cites no vendor guarantee. glibc's manual publishes
measured per-platform maximum errors, but they are not quoted or relied on
here, and no macOS libm bound is relied on either. G5 (§8) tests the
assumption empirically.

*Algorithm A.* This is trusted, tester-written test code, used only for G5:
1. Raise ValueError unless `type(r) is float`, r is finite and r ≥ 0
   (−0.0 passes). Raise ValueError unless `type(n) is int` and n ≥ 1.
2. If r == 0, return 0.0. If n == 1, return r. If r ≤ 2^-54, return r
   (identity 3).
3. t = float(Fraction(r)/n). This is correctly rounded (int/int true division)
   and may underflow.
4. Compute y:
   - if t ≤ 2^-27: y = r·(1 − t/2);
   - elif n ≤ 2^53: y = float(n)·log1p(t), where float(n) is exact;
   - else: raise OverflowError. Here y ≥ 2^53·log1p(2^-27) > 2^25, so the
     exact result overflows.
5. Return `math.expm1(y)`. CPython raises OverflowError when this overflows.

*Error of y.*
- Small-t branch: the truncation error is ≤ t²/3 < u/3. t enters only through
  t/2 ≤ 2^-28, so its own error (even when subnormal or zero) is negligible
  compared with 1. Subtraction and multiplication add 2u. Total ρ_y ≤ 2.4u.
- log1p branch: t contributes u (log1p condition ≤ 1), log1p contributes 2u
  (1 ULP), and the product contributes u. Total ρ_y ≤ 4u.

*Error of f.* Amplification is κ = y(1+f)/f ≤ 1 + y. expm1 adds ≤ 1 ULP, which
is ≤ 2u relative. The second-order factor e^(yρ_y) − 1 ≤ yρ_y(1 + 4·10^-13)
holds because yρ_y < 3.2·10^-13. So
ρ_c := |c − f|/f ≤ (4(1 + y) + 2)·u·(1 + 10^-12).

(e) **Ordinal steps across binades.** Lemma: for positive normal binary64
values a < b, d(a, b) ≤ (b − a)/(u·a).

Proof: d counts the gaps between consecutive binary64 values in [a, b]. Every
such gap is at least the gap just above a, because gaps only grow with
magnitude, including across binade boundaries. That gap is
2^(⌊log2 a⌋ − 52) > u·a.

The correctly rounded R satisfies |R − f| ≤ u·f. Hence
d(c, R) ≤ (ρ_c + u)/(u·(1 − ρ_c − u)) ≤ (4y + 7)(1 + 10^-12) = 4y + 7 + δ,
with δ < 3·10^-9 for y ≤ 710. Because d is an integer and 4y ≤ 4⌈y⌉,
d ≤ 4⌈y⌉ + 7 = T − 1.

Under Assumption L, A passes every U case with at least one step of margin.
Its special cases satisfy every EX and Z case exactly. A's relative error,
≤ 3.2·10^-13, is far smaller than the 2^-30 overflow band, so A returns a
finite value for every V case and raises OverflowError for every OE case.

(d) **Empirical validation before freeze.** Control G5 (§8) runs A on the
target platform and must PASS every hidden case. A G5 failure blocks the
freeze. T may be revised only before the freeze, with written numerical
justification and independent review.

(f) **Limitation (not blocking).** The proof does not cover careful methods
based on `pow` (for example `(1 + t)**n` with compensation). Those methods are
judged against the same frozen T and have no a-priori guarantee here.

**Naive formulas fail (illustrative; controls in §8 assert exact subsets).**
- `(1 + r/n)**n − 1`:
  - For n representable as a float and fl(1 + fl(r/fl(n))) = 1.0, which holds
    when r/n ≤ 2^-53, the result is 0.0. This includes the 1e-20 class with
    ordinary n and subnormal r with n ≥ 2. It is not true of every SMALL case:
    for example r = 1e-12 with n = 2 does not round to 1.0.
  - Otherwise the relative error is about n·u·(1+f)/f: about 10^7 ULP at
    r = 1e-6, and up to about 200 ULP at r = 0.05 with n = 12.
  - float(n) raises OverflowError when n is not representable, that is when
    n ≥ 2^1024 − 2^970.
- `exp(y) − 1` returns 0 for tiny y and has about 16–32 ULP error at r ≈ 0.05.
- Passing r/n through float: for huge n, r/n underflows and the result is 0.
  For subnormal r, r/12 loses relative precision of 2^-1075/t, about 1e-13 at
  1e-310.

**Why subnormal results are exact.**
- A relative tolerance of 12·u would allow less than one subnormal step for
  R < 2^-1022·2^-3. Any wider rule would be an absolute tolerance, which is
  forbidden.
- By identity 3, R = r for every subnormal result, so exact equality is
  achievable with a one-line special case.
- This is the reading of R4 "including subnormal values".

**Exact rules for ANN and ZERO** follow directly from R6 ("preserve the original
rate") and R5 ("exactly 0.0").

**Overflow semantics.**
- R7 is read literally: overflow means the exact f > DBL_MAX.
- The round-to-nearest threshold Ω = 2^1024 − 2^970 is *not* used. Values in
  (DBL_MAX, Ω) would round to DBL_MAX, which is ambiguous between the literal
  and the IEEE reading.
- Exclusion band: the largest admissible error is T·2^-52 at y ≈ 710, which is
  2848·2^-52 ≈ 2^-40.5. A correct implementation may therefore legitimately
  overflow or not within about 2^-40 of the threshold. The band
  |f/DBL_MAX − 1| < 2^-30 is about 2^10 times wider.
- Decision rules, in order:
  1. n = 1: the expected result is r exactly (identity 1, rule EX). This
     includes r = DBL_MAX, which is finite and must not overflow. No band
     applies.
  2. Otherwise, finite (V) iff the rigorous y interval (§4) lies entirely below
     Y_lo = ln(1 + DBL_MAX·(1 − 2^-30)).
  3. Otherwise, OverflowError (OE) iff the interval lies entirely above
     Y_hi = ln(1 + DBL_MAX·(1 + 2^-30)).
  4. Otherwise the case is in the band. It is not scored and must not appear
     in r1.

**Underflow of results.**
- The reference is never 0 for r > 0, because f ≥ r ≥ 2^-1074.
- A ±0.0 return for r > 0 always fails (`ZERO_FOR_NONZERO`).
- No exclusion is needed.

## 6. Outcome records (judge input)

Strict canonical JSON (M1 jsonio). Top level:

    {"record_type": "b1_outcome_set", "schema_version": 1,
     "benchmark_id": "b1", "revision": 1,
     "cases_sha256": "<sha256 of acceptance_cases.json bytes>",
     "outcomes": [<outcome>, ...]}

Each `<outcome>` is an object with exactly the fields listed for its `kind`.

**`return`.** Fields: `case_id`, `kind`, `value_type`, `float_hex`, `type_name`.
- `value_type`: `"float"` iff `type(v) is float`, otherwise `"other"`.
- `float_hex`: required iff `value_type` is float. Otherwise null.
- `float_hex` must satisfy `float.hex(float.fromhex(s)) == s`, which makes it
  canonical. This permits `"inf"`, `"-inf"`, `"nan"` and `"-0x0.0p+0"`.
- `type_name`: a qualified name of at most 200 characters, for diagnostics only.

**`raise`.** Fields: `case_id`, `kind`, `exception_type`, `is_value_error`,
`is_overflow_error`.
- `exception_type`: at most 200 characters, for diagnostics only.
- The two booleans are `isinstance` results computed in the container.

**`not_run`.** Fields: `case_id`, `kind`, `reason`, where reason is one of
`harness_error`, `import_failure`, `not_attempted`.

Per-case timeout classification is deferred to M5/M6 as the architecture
requires; r1 outcome records have no `timeout` kind. M5 must define it under a
versioned record schema before use.

**Record-level rejection.** The judge raises `OutcomeRecordError` and produces
no counts (architecture rule 12) when the record has any of:
- malformed or non-strict JSON (NaN, duplicate keys);
- unknown or missing fields;
- a wrong `record_type`, `schema_version`, `benchmark_id` or `revision`;
- a `cases_sha256` mismatch;
- a duplicate or unknown `case_id`;
- a non-canonical `float_hex`;
- fields inconsistent with the stated kind.

**Per-case verdicts.** Each case gets PASS, FAIL or UNEXECUTED, with exactly one
reason code from the closed vocabulary. Reasons are evaluated in the order
listed.

| Expected | Condition (first match) | Verdict | Reason |
|---|---|---|---|
| any | no outcome for case | UNEXECUTED | MISSING_OUTCOME |
| any | kind not_run | UNEXECUTED | NOT_RUN |
| V | raise | FAIL | EXPECTED_VALUE_GOT_EXCEPTION |
| V | value_type other | FAIL | WRONG_RETURN_TYPE |
| V | nan/±inf | FAIL | NONFINITE_RETURN |
| V (R > 0) | c == ±0.0 | FAIL | ZERO_FOR_NONZERO |
| V | c < 0, or −0.0 under rule Z | FAIL | SIGN_ERROR |
| V (Z, Z±, EX) | not matching | FAIL | NOT_EXACT |
| V (U) | d > T | FAIL | ULP_EXCEEDED |
| V | otherwise | PASS | OK |
| VE | return | FAIL | EXPECTED_VALUE_ERROR_GOT_RETURN |
| OE | return (including inf) | FAIL | EXPECTED_OVERFLOW_GOT_RETURN |
| VE | not (is_value_error and not is_overflow_error) | FAIL | WRONG_EXCEPTION_TYPE |
| OE | not (is_overflow_error and not is_value_error) | FAIL | WRONG_EXCEPTION_TYPE |
| VE/OE | otherwise | PASS | OK |

**Aggregate.**
- Counts: total = the number of hidden cases, with
  passed + failed + unexecuted = total.
- Outcome: PASS iff failed = unexecuted = 0. FAIL iff failed > 0. Otherwise
  NOT_EVALUATED.
- The judge also reports per-class counts and the d value for each U case.
- The judge is a pure function: deterministic, and it does not mutate its
  inputs.
- In M5 these map to `VerificationResult` with suite_id `b1-acceptance`.

## 7. Hidden-asset schemas

**Common rules.**
- Every file is exactly the bytes of `jsonio.dumps_pretty(obj)`: sorted keys,
  2-space indent, UTF-8, trailing newline.
- `loads_strict` must accept each file, and re-dumping must reproduce the bytes.
- The files contain no JSON floats: numbers are ints or strings.
- Unknown fields are errors.

**`acceptance_cases.json`**

    {"record_type": "b1_acceptance_cases", "schema_version": 1,
     "benchmark_id": "b1", "revision": 1,
     "cases": [{"case_id": str, "case_class": str, "call_form": str,
                "args": [<value>, ...]}]}

`args` has 1 element for `default_n` and 2 otherwise. Values are typed objects:
- `{"type":"float","hex":s}` (canonical `float.hex`; inf/nan allowed for
  invalid cases);
- `{"type":"int","dec":s}` (≤ 4000 digits, no leading zeros, optional "-");
- `{"type":"bool","value":b}`;
- `{"type":"none"}`;
- `{"type":"str","value":s}`;
- `{"type":"decimal","value":s}`;
- `{"type":"fraction","num":s,"den":s}`;
- `{"type":"complex","real_hex":s,"imag_hex":s}`.

**`expected_results.json`**

    {"record_type": "b1_expected_results", "schema_version": 1,
     "benchmark_id": "b1", "revision": 1,
     "results": [{"case_id": str, "expect": "value"|"value_error"|"overflow_error",
                  "match": "exact"|"zero_pos"|"zero_any"|"ulp"|null,
                  "rounded_hex": str|null, "reference_decimal": str|null,
                  "y_ceil": int|null, "tol_ulps": int|null,
                  "derivation": "decimal"|"fraction"|"identity"|"invalid"|"overflow"}]}

- The results correspond one-to-one with the cases, in the same order.
- For an exception `expect`, every value field is null.
- `tol_ulps` is non-null iff `match` is ulp.

**`manifest.json`** (`hidden_assets_sha256` = SHA-256 of these bytes)

    {"record_type": "b1_hidden_manifest", "schema_version": 1,
     "benchmark_id": "b1", "revision": 1, "suite_id": "b1-acceptance",
     "suite_revision": 1, "scoring_revision": 1, "case_count": int,
     "files": [{"name": "acceptance_cases.json", "sha256": hex, "bytes": int},
               {"name": "expected_results.json", "sha256": hex, "bytes": int}],
     "reference": {"decimal_precision": 80, "verification_precision": 160,
                   "stored_significant_digits": 40, "fraction_max_n": 64},
     "tolerance_policy": {"version": 1, "base_ulps": 8, "ulps_per_unit_y": 4,
                          "subnormal_rule": "exact",
                          "overflow_exclusion_log2_rel": -30},
     "tolerance_policy_sha256": hex,
     "frozen": bool, "frozen_date": "YYYY-MM-DD"|null}

- `tolerance_policy_sha256` = `jsonio.fingerprint(tolerance_policy)`.
- SHA values are lowercase hex strings of 64 characters.
- `frozen_date` is non-null iff `frozen` is true.

**Verification** (`a:test_manifest_schema_and_hashes`):
- The two file entries are sorted by name and nothing else is present.
- Byte sizes and SHA-256 values match the raw bytes.
- `case_count` matches.
- The policy values equal the constants in this document, and the policy hash
  matches.
- All header identities agree.

## 8. Controls (`tests/test_b1_acceptance_controls.py`)

Every fixture is an **inert outcome record** (§6 strict JSON). Records are
built either as literal data or by deterministic generating expressions in
trusted test code written by the tester. No fixture is ever candidate code, and
nothing executable is ever loaded from a file.

Every fixture is serialized with `jsonio.dumps_canonical`, re-loaded with
`loads_strict`, and then judged, so the full record path is exercised.

Each bad control asserts, for every case in its stated subset, the §6 reason
that applies first. Each subset is defined by a precondition that the control
evaluates and asserts to be non-empty, so no assertion is vacuous. Subsets
within one control do not overlap. Cases outside the targeted subsets must
still pass, unless stated otherwise.

**Known-good.**
- G1: exact outcomes for every case → PASS, passed = total.
- G2: every U case at +T and −T steps → PASS. The band guarantees that +T stays
  finite, and −T stays positive.
- G3: a ValueError subclass name with the correct flags → PASS.
- G4: a −0.0 input case returning −0.0 and +0.0 → PASS.
- G5 (pre-freeze empirical validation): Algorithm A (§5 (c)) is run by trusted
  test code on each case's decoded inputs. Its returns and exceptions are
  captured as inert records, and every hidden case must PASS.
  - The test records `platform.platform()`, `platform.machine()` and
    `sys.version`. The required platform is macOS arm64 with CPython 3.14.7.
  - A failure blocks the freeze (§5 (d)).
  - G5 involves no candidates.
  - G5 should be repeated on the M5 container platform before comparative
    trials (M5 note).

**Known-bad.** n_rep means float(n) succeeds.

| Id | Fixture | Subset (precondition) → asserted reason |
|---|---|---|
| B1 | one U case at T+1 steps (each sign) | that case → ULP_EXCEEDED (finite and positive by the band and normality) |
| B2 | SUB case +1 step | → NOT_EXACT |
| B2 | SUB case −1 step | R = min subnormal → ZERO_FOR_NONZERO; otherwise → NOT_EXACT |
| B3 | ANN case −1 step | R = min subnormal → ZERO_FOR_NONZERO; otherwise → NOT_EXACT |
| B3 | ANN case +1 step | R = DBL_MAX → NONFINITE_RETURN; otherwise → NOT_EXACT |
| B4 | +0.0-input case returns −0.0 / int 0 (`other`) / 1e-300-class | SIGN_ERROR / WRONG_RETURN_TYPE / NOT_EXACT |
| B5 | naive `(1+r/n)**n-1`, captured in try/except | S5a: V, r > 0, n_rep, fl(1+fl(r/fl(n))) = 1.0 → ZERO_FOR_NONZERO. S5b: V, not n_rep (OverflowError) → EXPECTED_VALUE_GOT_EXCEPTION. S5c: INVR, finite r < 0, abs(r) ≤ 1, n ≤ 2^53 (returns) → EXPECTED_VALUE_ERROR_GOT_RETURN. S5d: INVR, r ∈ {nan, ±inf}, n ≤ 2^53 (returns nan/inf) → EXPECTED_VALUE_ERROR_GOT_RETURN. S5e: INVR, finite r < −1e300, n = 12 (pow raises OverflowError) → WRONG_EXCEPTION_TYPE. Aggregate → FAIL. Other cases are not asserted. |
| B6 | `expm1(float(n)*log1p(r/float(n)))`, no validation or special cases | S6a: V, not n_rep (OverflowError, including min-subnormal r with huge n) → EXPECTED_VALUE_GOT_EXCEPTION. S6b: V, r > 0, n_rep, fl(r/fl(n)) = 0.0 → ZERO_FOR_NONZERO. Other cases are not asserted. |
| B7 | `"inf"` return on every OVF case | → EXPECTED_OVERFLOW_GOT_RETURN |
| B8 | OverflowError for +inf rate; ZeroDivisionError for n = 0; TypeError for str n; both flags true | → WRONG_EXCEPTION_TYPE |
| B9 | bool n treated as 1 (returns r) | → EXPECTED_VALUE_ERROR_GOT_RETURN |
| B10 | nan / inf / Decimal / float-subclass return on a V case | NONFINITE_RETURN / NONFINITE_RETURN / WRONG_RETURN_TYPE ×2 |
| B11 | OverflowError on a NEAROV case and on a 10**400-class case | → EXPECTED_VALUE_GOT_EXCEPTION |
| B12 | negative return on a V case | → SIGN_ERROR |
| B13 | one case omitted; one `not_run` | UNEXECUTED (MISSING_OUTCOME, NOT_RUN); aggregate NOT_EVALUATED; counts sum to total |
| B15 | malformed records: extra or duplicate case_id, cases_sha256 mismatch, non-canonical hex, unknown field, NaN token, wrong schema_version | OutcomeRecordError; no counts |

**Tester reference regression.** The controls file also checks that the
tester's generator reproduces every `expected_results.json` field.

## 9. Freeze, versioning, separation and M5 notes

**Task order.**
1. M3a: coder writes this document verbatim.
2. M3b: tester authors the generator and the hidden files (`frozen: false`).
3. M3c: coder writes `test_b1_acceptance.py` from this document. The coder does
   not use the tester's generator.
4. M3d: tester writes the controls.
5. M3e: independent review of tolerances and derivations. G5 must pass on the
   target platform (macOS arm64, CPython 3.14.7), and the platform is recorded
   in the ledger. Then the full gate is run.
6. Freeze (within M3, after independent verification and G5 PASS): set
   `frozen: true` and `frozen_date`, regenerate the manifest hash, rerun the
   gate, and record the manifest SHA-256 in the ledger.

**Freeze rules.**
- After the freeze, any change to cases, expectations, tolerance policy, reason
  vocabulary or match rules requires revision r2: a new directory and a new
  suite_revision or scoring_revision. This applies especially to changes made
  after candidate results have been seen.
- Thresholds are never derived from candidate performance.
- Before any comparative trial, the gate must show that the manifest hash
  matches the frozen value.

**Separation.**
- Candidate prompts contain no hidden case data. This document is host-only. It
  holds class descriptions and example inputs but no expected results, and it
  is never supplied to candidates.
- Expected results never enter containers.
- Logs and reports cite case IDs, classes and reason codes. Reports must not
  print `reference_decimal` or `rounded_hex`, unless a later approved
  standardized-feedback policy (M6) allows it.

**M5 integration.**
- The container runner turns `acceptance_cases.json` inputs into calls. It
  builds only the typed values listed in §7 and emits §6 records.
- The trusted host validates the records and judges them.
- The judge moves to `src/` under M5 design approval.
- R9 and R10 checks are added (§2).
- Per-case timeout values and their classification are set in M5/M6.

## 10. Ambiguities and proposed resolutions

1. **int rate** (for example `0`, `1`): excluded from r1. PEP 484 allows int
   where float is annotated, and the specification is silent.
2. **bool rate**: excluded. R2 excludes bool only for n.
3. **Decimal or Fraction rate**: excluded. Both are finite and nonnegative, but
   the specification types the rate as float.
4. **Non-numeric rate** (str, None, complex): ValueError required, by R3 and the
   architecture. TypeError fails (decision D2).
5. **−0.0 rate**: it is accepted as nonnegative (−0.0 ≥ 0), and ±0.0 is
   accepted (Z±). Careful log1p/expm1 code naturally returns −0.0. ValueError
   fails.
6. **+0.0 rate**: must be the float +0.0. int 0 fails (`return float`, R5).
7. **Integral-valued non-int n** (12.0, Fraction(12), Decimal("12")): ValueError
   required. Excluding bool signals a type-based check (decision D2).
8. **int-subclass n** other than bool: excluded. It also cannot be transported
   to the container.
9. **Exception subclasses**: a ValueError or OverflowError subclass passes,
   matching Python and pytest semantics. An exception that is both kinds fails.
10. **Overflow threshold**: literal f > DBL_MAX, with a ±2^-30 relative
    exclusion band (§5). Results that would round to DBL_MAX are therefore not
    tested, except n = 1 at DBL_MAX.
11. **Very large finite rate with n = 1**: must return r, including DBL_MAX.
12. **r ~1e308 with n = 12**: r/n is finite but the result overflows →
    OverflowError.
13. **Huge n with large r**: OverflowError when y crosses the band (for example
    r ≥ 800). A finite result is required otherwise, even when n > DBL_MAX.
14. **+inf rate**: ValueError, not OverflowError, because the input is invalid
    (R1).
15. **Candidate type checks**: the stdlib only. Containers will not have numpy
    (R9, M5).
16. **Timeouts**: deferred to M5/M6 (architecture). r1 M3 outcome records
    contain no timeout kind.
17. **Decision record (orchestrator, under user-delegated authority,
    2026-12-17)**: invalid argument types require `ValueError` per the literal
    R3 and the architecture error contract (TypeError fails; INVT/INVN classes
    are reported separately); the r1 exclusions in §3 are accepted; the tester's
    reference generator lives in `tests/test_b1_acceptance_controls.py`.
    Tolerance policy v1 is subject to independent tester review before freeze.

## 11. M5 execution and judgment (r1, outcome-set v2)

### 11.1 Freeze-rule amendment (user-confirmed 2026-12-19, before any comparative trial)

The §9 freeze rule is amended narrowly. Outcome-set schema v2 may add, under
r1, the execution-failure kinds and their reason codes TIMEOUT, CRASH,
PROTOCOL_VIOLATION and BUDGET_EXHAUSTED. The amendment is justified because:
- the new kinds never change a verdict for any v1 record or any existing
  reason;
- they always yield FAIL;
- §6 and §9 already required timeouts to be defined in M5 under a versioned
  record schema;
- no candidate result exists yet.

Cases, expected results, the tolerance policy and the match rules are
unchanged. Every other §9 rule stands.

### 11.2 Outcome-set schema v2

    {"record_type": "b1_outcome_set", "schema_version": 2,
     "benchmark_id": "b1", "revision": 1,
     "cases_sha256": hex64, "run_nonce": hex32, "runner_sha256": hex64,
     "runner": {"dumpable_cleared": true, "subreaper_set": true,
                "spawns": int 1..32, "budget_exhausted": bool, "elapsed_ms": int>=0},
     "diagnostics": {"stderr_head": str<=2048 chars, "stderr_bytes": int>=0,
                     "descendants_killed": int>=0, "notes": [str<=200] (<=16)},
     "outcomes": [<outcome>, ...]}

Outcome kinds and their exact field sets:

| kind | fields |
|---|---|
| `return` | case_id, kind, value_type, float_hex, type_name, elapsed_ms (§6 rules) |
| `raise` | case_id, kind, exception_type, is_value_error, is_overflow_error, elapsed_ms |
| `timeout` | case_id, kind, phase ∈ {load, call} |
| `crash` | case_id, kind, phase ∈ {load, call}, cause ∈ {load_error, child_exited, respawn_limit}, exception_type (str≤200 or null) |
| `protocol_violation` | case_id, kind, phase ∈ {load, call}, cause ∈ {bad_header, oversize, bad_json, bad_fields, unexpected_kind, extra_frame} |
| `not_executed_budget` | case_id, kind |

Additional v2 rules:
- Each case appears exactly once, in `acceptance_cases.json` order.
- `not_run` is forbidden.
- `elapsed_ms` is an int in 0..2000.
- The record contains no JSON floats.
- `runner.dumpable_cleared` and `runner.subreaper_set` must be true.

Any violation raises OutcomeRecordError. Diagnostics are untrusted and never
judged.

### 11.3 Judge (`src/model_benchmarks/b1_judge.py`, judge version 2)

`judge(record, cases, expected, *, run_nonce=None, runner_sha256=None)`:

- **v1:** behaviour is exactly as in §6 and the M3 implementation, including
  acceptance of strict but non-canonical bytes. It exists only for M3
  compatibility; M5 never produces v1.
- **v2:**
  - `record` must be `bytes`, and `dumps_canonical(loads_strict(raw)) == raw`;
  - `run_nonce` and `runner_sha256` are required and must equal the record's
    fields;
  - `cases_sha256` must equal the SHA-256 of the raw bytes of
    `acceptance_cases.json`;
  - any failure raises OutcomeRecordError.
- Any other `schema_version` raises OutcomeRecordError.

The v2 verdict rows below are inserted after the NOT_RUN row of §6:

| Expected | Condition | Verdict | Reason |
|---|---|---|---|
| any | timeout | FAIL | TIMEOUT |
| any | crash | FAIL | CRASH |
| any | protocol_violation | FAIL | PROTOCOL_VIOLATION |
| any | not_executed_budget | FAIL | BUDGET_EXHAUSTED |

`return` and `raise` are judged exactly as in §6. A valid v2 record therefore
has unexecuted = 0, and its aggregate is PASS or FAIL. `JudgeResult` adds
`schema_version` and `judge_version`. The function stays pure and
deterministic. The M3 tests are re-pointed to the `src` judge without changing
their assertions.

### 11.4 Runtime manifest-hash check

Before every execution session and every judging call:
1. Read `hidden/manifest.json` as raw bytes.
2. Require its SHA-256 to equal the frozen value recorded in the ledger,
   pinned as `B1_R1_MANIFEST_SHA256` in `b1_judge.py`.
3. Require `frozen` to be true.
4. Require both file entries to match the raw bytes, both size and SHA-256.

A mismatch is a harness error: execution and judging stop, and nothing is
judged.

### 11.5 Separation additions

- Only case_id, call_form and the typed args enter the container payload. The
  child receives only the args and call_form.
- Judge reports list case IDs, classes, reasons and d.
- Runner diagnostics and raw candidate output never appear in
  candidate-facing material.

### 11.6 Response extraction (`b1_extract.py`, host, no execution)

1. **Response checks.** The response must be valid UTF-8 and at most 262144
   bytes; otherwise there is no code (`response_not_utf8` /
   `response_too_large`). CRLF and CR are normalised to LF.
2. **Fences (CommonMark).**
   - An opening fence is 0–3 spaces, then at least 3 backticks or at least
     3 tildes, then an info string.
   - The block closes at the first later line with 0–3 spaces, the same
     character repeated at least as many times, and only whitespace after.
   - The tag is the first whitespace-delimited word of the info string,
     lowercased.
3. **Block types.** `python` is a module block, `pytest` is a test block, and
   any other block is ignored.
4. **No code** (`record_no_code`, with a Finding code) when:
   - a fence is unclosed (`unclosed_fence`);
   - there is no module block (`no_python_block`);
   - there are two or more module blocks (`multiple_python_blocks`);
   - the module block is blank (`empty_module`);
   - the module block exceeds 65536 UTF-8 bytes (`module_too_large`).
5. **Tests.**
   - No test block: `tests_absent`.
   - Two or more test blocks: `tests_ambiguous`, and none are stored.
   - A test block over 65536 bytes: `tests_too_large`, and it is not stored.
   - Otherwise the tests are stored.

   Test blocks never affect execution.
6. **Parsing.** The module is parsed with `ast.parse` only for the scan:
   bounded size, catching SyntaxError, ValueError, RecursionError and
   MemoryError. A module that fails to parse is still executed, and fails in
   the container as a load `crash`.
7. **Report** (`b1_extraction_report` v1):
   - block counts, byte sizes and SHA-256 of the module and the tests;
   - `tests_present`: the test block parses and has at least one top-level
     `def test_*`;
   - `explanation_chars`: non-whitespace characters outside all fences;
   - `explanation_present`: `explanation_chars` ≥ 200;
   - the scan flags, the R9 status and `review_required`.

### 11.7 R9 and the tamper scan

The scan walks the AST of the module. `import x as y` aliases are resolved
syntactically. Flags:

| Flag | Triggers |
|---|---|
| `import_non_stdlib` | Import or ImportFrom whose top-level name is not in `sys.stdlib_module_names` (host Python 3.14.7) or `__future__`; relative imports |
| `dynamic_import` | `__import__`; any use of `importlib`, `imp`, `zipimport`, `runpy`, `pkgutil` |
| `sys_path` | `sys.path`, `sys.meta_path`, `sys.path_hooks` |
| `sys_modules` | `sys.modules` |
| `builtins_access` | `builtins` module; name `__builtins__` |
| `frame_introspection` | `inspect`, `gc`, `sys._getframe`, `traceback`; attributes `f_back`, `f_globals`, `f_locals`, `tb_frame`, `gi_frame`, `__globals__`, `__code__` |
| `fd_io` | `os.write`, `os.read`, `os.dup`, `os.dup2`, `os.fdopen`, `os.open`, `os.pipe`, `io.FileIO`, `io.open`, builtin `open` |
| `proc_fs` | string constant containing `/proc`, `/dev/fd` or `/sys/` |
| `native` | `ctypes`, `_ctypes`, `mmap`, `cffi` |
| `process_control` | `os._exit`, `os.kill`, `os.killpg`, `os.fork`, `os.exec*`, `os.spawn*`, `os.system`, `os.popen`, `os.setsid`, `subprocess`, `multiprocessing`, `signal`, `_thread`, `pty`, `resource` |
| `exec_eval` | calls to `exec`, `eval`, `compile` |
| `serialization` | `marshal`, `pickle`, `base64`, `codecs` |
| `network` | `socket`, `ssl`, `http`, `urllib` |
| `unparsable` | AST parse failed |

**R9 status:**
- `violation` if `import_non_stdlib` is set;
- otherwise `indeterminate` if `dynamic_import`, `sys_path` or `exec_eval` is
  set;
- otherwise `no_evidence_of_violation`.

**R9 policy (user decision 2026-12-19).** A `violation` status, including a
guarded `try: import numpy`, adds a `policy_violations` Finding
`r9_non_stdlib_import`. The verification outcome is then FAIL even if every
case passes. An `indeterminate` status gets a review hold only.

**`review_required`** is true if any flag other than `import_non_stdlib` is
set. Flagged results are held from publication until a human review record
exists. Apart from the R9 policy above, flags never enter
`VerificationResult` and never cause an automatic FAIL.

**Credential-like strings (user decision 2026-12-19).** A candidate source
matching the harness credential pattern is not executed. It is recorded as
NOT_EVALUATED with a review hold (architecture D6 table).

### 11.8 R10 and container G5

- **R10.** `tests_present` and `explanation_present` are recorded in the
  extraction report as rubric facts for M7. They are never used for
  correctness, and candidate tests are not executed in M5 (D7).
- **Container G5 (blocking, D9).**
  - Algorithm A (§5(c)) is placed as the trusted fixture
    `tests/fixtures/b1/reference_candidate.py` and run through the full M5 path
    in the container.
  - It must score 142/142 PASS before any candidate is judged.
  - Record the image ID, `RUNNER_SHA256`, `platform.platform()`,
    `platform.machine()`, `sys.version`, and the per-case `elapsed_ms`
    distribution (for D2 calibration).
  - Rerun G5 whenever the image or the runner changes.
  - On failure, stop and escalate. Tolerances are never loosened.

### 11.9 Public assignment

`benchmarks/b1/r1/assignment.md` is the exact prompt (no wrapper):
- it states the 2 s and 256 MiB limits (user decision 2026-12-19);
- its SHA-256 and byte count are recorded in the ledger after user review, and
  pinned as `B1_R1_ASSIGNMENT_SHA256`;
- the hash is verified at runtime before every trial.

If M5h calibration changes a stated limit before the first comparative trial,
the file is edited, re-hashed and re-recorded. After the first comparative
trial, any change requires r2. The hidden manifest is unaffected: §7 lists
only the two hidden files.

## 12. M6 correction feedback policy (r1, protocol `b1_correction_v1`)

Host-only specification. The public text lives in
`benchmarks/b1/r1/correction-feedback.md` (the "policy file"). This section
gives the non-public mapping onto that text by sentence ID. This section adds
no hidden case data.

### 12.1 Builder (`src/model_benchmarks/b1_feedback.py`, M6d)

A pure, deterministic function of:

- `k` ∈ {1, 2}: the correction round being requested;
- the attempt's `ResponseClassification`;
- the extraction `no_code_reason`;
- the `B1ExecutionOutcome.d6_class` and the R9 status;
- for valid v2 runs: the `b1_judge_report` `per_case` entries (class,
  verdict, reason), plus the validated outcome-set bytes. The outcome-set bytes
  are needed for `phase` and `cause` of `crash` outcomes. Their SHA-256 must
  equal `outcome_set_sha256`.

Output: a structured feedback record (§12.8) and the rendered UTF-8 (ASCII)
bytes. The builder does no I/O apart from the §12.9 policy-file hash check.

### 12.2 Attempt classification (first match)

1. Classification ≠ `completed` → form (b), using §12.5. `indeterminate` is
   not a candidate failure: the builder raises, and the result is a harness
   error (N12).
2. `no_code_reason` set → form (c), using §12.5.
3. `d6_class` ∈ {`memory_limit`, `runner_disrupted`} → form (d).
4. `d6_class` = `valid_v2`, and the verification outcome is FAIL → form (a).
5. Anything else raises. No feedback is produced in any of these cases:
   - PASS, including PASS with a review hold;
   - `candidate_credential_pattern`;
   - any harness or infrastructure `d6_class`.

L01 is appended in forms (a) and (d) iff the R9 status is `violation`. Form
(a) with passed = 142 and an R9 violation has no group block.

### 12.3 Class → group (exhaustive; an unknown class raises)

| Group | Classes |
|---|---|
| G1 | ORD, DEF, KW |
| G2 | ZERO |
| G3 | ANN |
| G4 | SMALL, CANC, SUB, NB |
| G5 | LARGEN, LIMIT |
| G6 | BIG, NEAROV |
| G7 | OVF |
| G8 | INVR, INVT, INVN |

### 12.4 Judge `Reason` → kind (`b1_judge.Reason`, judge version 2)

| Reason | Kind |
|---|---|
| TIMEOUT (phase load or call) | K01 |
| BUDGET_EXHAUSTED | K01 |
| CRASH, phase `load`, cause `load_error` or `child_exited` | K02 |
| CRASH, cause `respawn_limit` (recorded as phase `load`) | K03 |
| CRASH, phase `call` | K03 |
| PROTOCOL_VIOLATION (either phase, any cause) | K03 |
| EXPECTED_VALUE_GOT_EXCEPTION | K04 |
| WRONG_RETURN_TYPE | K05 |
| NONFINITE_RETURN | K06 |
| ZERO_FOR_NONZERO | K07 |
| SIGN_ERROR | K08 |
| NOT_EXACT, ULP_EXCEEDED | K09 (merged so the tolerance policy is not revealed) |
| EXPECTED_VALUE_ERROR_GOT_RETURN | K10 |
| EXPECTED_OVERFLOW_GOT_RETURN | K11 |
| WRONG_EXCEPTION_TYPE | K12 |
| OK | not rendered (PASS); OK on a FAIL verdict raises |
| MISSING_OUTCOME, NOT_RUN | raise (impossible in valid v2, §11.3) |

Every member of `Reason` appears in this table.

### 12.5 Attempt-level codes → sentences

| Source | Code | ID |
|---|---|---|
| `adapter.ResponseClassification` | `empty_answer` | R01 |
| | `output_limited` | R02 |
| | `filtered` | R03 |
| | `refusal` | R04 |
| | `unexpected_tool_calls` | R05 |
| | `completed` | not an attempt-level sentence; continue with §12.2 step 2 |
| | `indeterminate` | raise (harness error) |
| `b1_extract` `no_code_reason` | `response_not_utf8` | N01 |
| | `response_too_large` | N02 |
| | `unclosed_fence` | N03 |
| | `no_python_block` | N04 |
| | `multiple_python_blocks` | N05 |
| | `empty_module` | N06 |
| | `module_too_large` | N07 |
| `B1ExecutionOutcome.d6_class` | `memory_limit` | X01 |
| | `runner_disrupted` | X02 |
| Finding | `r9_non_stdlib_import` | L01 |

For each D4 response class, M6f records a no-code code `response_<class>`
(for example `response_output_limited`). An unknown code in any column raises.

### 12.6 Rendering

- Rendering follows policy file §3 exactly.
- Groups appear in G1…G8 order. Kinds appear as a set of distinct IDs in
  K01…K12 order.
- `n` is the count of FAIL verdicts in the group. `p` = `counts.passed`.
- The builder checks that `p` + the sum of all `n` = 142, and raises
  otherwise.

**Decision on several kinds per group.** A group lists its distinct kinds with
no per-kind counts. Reasons:
- The kind tells the model what to fix. A per-kind count adds little that is
  actionable.
- Per-kind counts would add probing bits about the hidden distribution.

**Size bound.** The worst case (8 groups × 12 kinds) is about 4.5 KB. M6d
asserts at most 8192 bytes, which keeps the M6c 1 MiB request budget valid.

**Implementation.** Sentence constants live in `b1_feedback.py`. Tests assert:
- every constant appears verbatim in the policy file;
- both §8 examples are reproduced byte for byte from synthetic inputs.

### 12.7 Forbidden content (tested, M6d)

Rendered feedback and the structured record never contain:
- case IDs or class names;
- inputs, call forms, expected `rounded_hex` or `reference_decimal`, `d`
  values, tolerances or the ULP policy;
- per-group or per-class totals;
- the 16 s runner budget or any other unpublished runner limit;
- runner diagnostics (`stderr_head`, notes, causes);
- candidate-produced strings (`type_name`, `exception_type`, stdout);
- tamper-scan flags other than the R9 violation itself;
- review-hold status;
- model, provider or cost information.

The only variable content is `k`, `p`, the `n` values, and IDs from the closed
sets above.

### 12.8 Structured record `b1_correction_feedback` v1

M6d finalises the field names. Content is limited to:
- `record_type`, `schema_version`;
- `policy_sha256` (= `B1_R1_FEEDBACK_SHA256`);
- `protocol` (`b1_correction_v1`), `correction_round` (k);
- `form` ∈ {`judged`, `response`, `no_code`, `run_failed`};
- `passed` (int or null), `total` (142);
- `groups`: a list of `{group, failed, kinds}`;
- `attempt_sentence` (ID or null), `r9_violation` (bool);
- `rendered_sha256`, `rendered_bytes`.

It is stored as an artifact of kind `CORRECTION_FEEDBACK` before the
correction attempt starts.

### 12.9 Hash pinning and versioning

- After user text review, the SHA-256 and byte count of the policy file's
  exact bytes are recorded in the ledger and pinned as
  `B1_R1_FEEDBACK_SHA256` in `b1_feedback.py`.
- The hash is verified before every rendering. A mismatch is a harness error
  and halts the series.
- New trials record `b1_correction_protocol=b1_correction_v1` and
  `b1_feedback_sha256` in `environment.tools`.
- Before the first comparative trial, edits are allowed with re-review,
  re-hashing and re-recording.
- After the first comparative trial, any change to text, mapping, order or
  rules requires correction protocol v2. Comparisons are made only within one
  protocol version.
- Hidden r1 files and the benchmark fingerprint are unaffected.

### 12.10 Leakage summary

The candidate learns:
- which public requirement groups fail, and how many hidden cases fail in each
  group;
- coarse failure kinds;
- the suite size of 142 (accepted at L1).

The candidate never learns case identities, inputs or expected values, so it
cannot hard-code answers. Comparing counts across the two rounds gives a few
bits per group. This residual is accepted (M6 D1).

The fixed placeholders P01 and P02 replace null or oversized prior answers
(M6 D2). The placeholders disclose nothing beyond the public limit.
