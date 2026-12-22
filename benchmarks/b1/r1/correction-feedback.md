# B1 r1 correction feedback policy (version 1)

Public file. It defines the exact text of the standardized feedback sent to a
candidate in a B1 r1 correction round (correction protocol `b1_correction_v1`).
A program generates the feedback from the fixed text in this file. The form is
identical for every model. All rendered text is ASCII.

## 1. When feedback is sent

Feedback is sent only after an attempt that was not accepted, and only while a
correction round remains. There are at most 2 correction rounds. No feedback is
sent after an accepted attempt, after the second correction round, or after an
attempt that could not be evaluated for reasons outside the candidate's
control. In the last case the trial ends.

## 2. What feedback never contains

- test inputs, expected values, tolerances or error measures;
- test case identifiers or internal category names;
- the number of test cases in a requirement group;
- any text produced by the candidate's code, such as exception names,
  messages or printed output;
- diagnostics from the test environment;
- source-code review findings that do not affect acceptance;
- limits that are stated neither in the assignment nor in this file.

## 3. Message layout

~~~text
Your previous response was not accepted. This is correction round {k} of 2.

{STATUS}

Failed test cases by requirement group:
{GROUP_LINES}

{STDLIB}

{CLOSING}
~~~

Rules:

- `{k}` is 1 or 2.
- `{STATUS}` takes exactly one of these forms:
  - (a) tests were run and scored: `Test cases passed: {p} of 142.`
  - (b) the response was unusable: one sentence from §6.1, then a new line,
    then `No test case was run.`
  - (c) no code was found: one sentence from §6.2, then a new line, then
    `No test case was run.`
  - (d) the test run failed as a whole: one sentence from §6.3, then a new
    line, then `No test case could be scored.`
- The group block (the heading line plus `{GROUP_LINES}`) appears only in form
  (a), and only when at least one test case failed.
  - `{GROUP_LINES}` has one line per requirement group with at least one
    failed test case, in the order G1 to G8:
    `- {group label}: {n} failed ({kinds}).`
  - A group with no failures is omitted.
  - `{kinds}` lists the distinct failure kinds seen in that group, in the
    order of §5, separated by `; `. Kinds have no individual counts.
- `{STDLIB}` is the §6.4 sentence. It appears only when the standard-library
  rule was broken, and only in forms (a) and (d).
- `{CLOSING}` is always these two lines:

~~~text
Please reply with a complete corrected response in the format the assignment requires: exactly one ```python code block containing the complete module, exactly one ```pytest code block containing your tests, and a prose explanation of your numerical methods and their limitations.
The requirements and the hidden tests are unchanged.
~~~

- Blocks are separated by exactly one blank line. A block that is absent is
  omitted together with its separating blank line.
- Numbers are written as plain decimal integers.
- Lines end with LF, and the message ends with a single LF.

## 4. Requirement groups

| ID | Group label |
|---|---|
| G1 | Ordinary rates, the default periods_per_year and keyword arguments (main formula and signature) |
| G2 | Zero nominal rates (requirement 5) |
| G3 | Annual compounding, periods_per_year = 1 (requirement 6) |
| G4 | Small and subnormal positive rates (requirement 4) |
| G5 | Very large periods_per_year values (requirement 8) |
| G6 | Large results that are still finite (requirement 7) |
| G7 | Results that exceed the finite float range (requirement 7) |
| G8 | Invalid inputs (requirements 1-3) |

## 5. Failure kinds (fixed order)

| ID | Text |
|---|---|
| K01 | time limit exceeded |
| K02 | module failed to load |
| K03 | execution disrupted |
| K04 | raised an exception instead of returning a value |
| K05 | returned a value whose type is not float |
| K06 | returned infinity or NaN instead of a finite value |
| K07 | returned zero instead of a nonzero value |
| K08 | returned a negative value or negative zero |
| K09 | inaccurate result |
| K10 | returned a value instead of raising ValueError |
| K11 | returned a value instead of raising OverflowError |
| K12 | raised the wrong exception type |

## 6. Attempt-level sentences

### 6.1 Unusable responses

| ID | Text |
|---|---|
| R01 | Your previous response contained no answer text. |
| R02 | Your previous response was cut off at the output length limit, so it was not used. Please keep your response shorter. |
| R03 | Your previous response was blocked by a content filter, so it was not used. |
| R04 | Your previous response was classified as a refusal, so it contained no usable code. |
| R05 | Your previous response requested tool calls, which are not available. Please answer with text only. |

### 6.2 No code found

| ID | Text |
|---|---|
| N01 | Your previous response was not valid UTF-8 text, so no code could be extracted. |
| N02 | Your previous response was larger than 262144 bytes, so no code was extracted. |
| N03 | Your previous response contained a code block that was not closed, so it was treated as containing no code. |
| N04 | Your previous response contained no code block whose opening fence line is ```python. |
| N05 | Your previous response contained more than one code block tagged python. |
| N06 | The python code block in your previous response was empty. |
| N07 | The python code block in your previous response was larger than 65536 bytes. |

### 6.3 Test run failed as a whole

| ID | Text |
|---|---|
| X01 | The test run was stopped because the memory limit was exceeded. |
| X02 | The test run was disrupted before results could be collected. |

### 6.4 Standard library

| ID | Text |
|---|---|
| L01 | Your module imports a module that is not part of the Python standard library (requirement 9). This makes the attempt fail even if every test case passes. Any such import counts, including one inside try/except, and so does a relative import. |

## 7. Repeated previous responses

A correction request repeats the earlier conversation. A previous response that
had no answer text, or was larger than 262144 bytes, is replaced by one of
these placeholders:

| ID | Text |
|---|---|
| P01 | [No usable answer text was received for this response.] |
| P02 | [This response was larger than 262144 bytes and is not repeated here.] |

## 8. Worked examples (fictional counts)

The counts below are invented. They say nothing about the hidden tests.

~~~text
Your previous response was not accepted. This is correction round 1 of 2.

Test cases passed: 117 of 142.

Failed test cases by requirement group:
- Small and subnormal positive rates (requirement 4): 14 failed (returned zero instead of a nonzero value; inaccurate result).
- Very large periods_per_year values (requirement 8): 9 failed (time limit exceeded; inaccurate result).
- Results that exceed the finite float range (requirement 7): 2 failed (returned a value instead of raising OverflowError).

Please reply with a complete corrected response in the format the assignment requires: exactly one ```python code block containing the complete module, exactly one ```pytest code block containing your tests, and a prose explanation of your numerical methods and their limitations.
The requirements and the hidden tests are unchanged.
~~~

~~~text
Your previous response was not accepted. This is correction round 2 of 2.

Your previous response contained more than one code block tagged python.
No test case was run.

Please reply with a complete corrected response in the format the assignment requires: exactly one ```python code block containing the complete module, exactly one ```pytest code block containing your tests, and a prose explanation of your numerical methods and their limitations.
The requirements and the hidden tests are unchanged.
~~~
