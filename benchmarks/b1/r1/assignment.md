# B1 assignment: nominal to effective interest rate

Write a Python module that defines this function:

    def nominal_to_effective_rate(nominal_rate: float, periods_per_year: int = 12) -> float:

The function returns the effective annual rate of a nominal annual rate that is
compounded `periods_per_year` times per year:

    effective_rate = (1 + nominal_rate / periods_per_year) ** periods_per_year - 1

The formula defines the exact mathematical value that the function must compute
in floating point. It is not a prescribed implementation.

## Requirements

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

## Clarifications

- Every invalid input must raise ValueError (or a subclass of ValueError),
  including arguments of the wrong type. Do not raise TypeError.
- periods_per_year is valid only if it is an int (not a bool) and is at least
  1. A value of any other type is invalid, even if it represents a whole number.
- A negative zero rate (-0.0) is a zero nominal rate, not a negative rate.
- The function returns a Python float (type exactly float) whenever it does
  not raise.

## Execution environment

- Python 3.14 with the standard library only. No third-party packages are
  installed.
- Your module is loaded as a module named `solution`, and the function is
  called directly with positional or keyword arguments. Each call runs in a
  restricted process without network or file access.
- Loading the module, and each individual call, must complete within 2
  seconds. Memory is limited to 256 MiB.
- Anything the module prints is ignored.
- A hidden, independent test suite determines correctness. Your own tests are
  recorded but do not determine correctness.

## Response format

Your response must contain:

1. Exactly one fenced code block whose opening fence line is ```python
   containing the complete module. It must define nominal_to_effective_rate
   at module level.
2. Exactly one fenced code block whose opening fence line is ```pytest
   containing your pytest tests. Tests import the function with
   `from solution import nominal_to_effective_rate`.
3. A prose explanation, outside the code blocks, of your numerical methods
   and their limitations.

Do not include any other code block tagged python or pytest. Close each code
block with a line containing only ``` and never put a line that begins with
``` inside your code. If the response contains no python block, more than one
python block, or an unclosed code block, it is treated as containing no code.
