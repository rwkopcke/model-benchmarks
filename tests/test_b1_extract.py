"""Tests for host-side B1 extraction; candidate text is never executed."""

from __future__ import annotations

import hashlib
import time
from typing import cast

import pytest

from model_benchmarks import jsonio
from model_benchmarks.b1_extract import (
    EXPLANATION_MIN_CHARS,
    MAX_BLOCK_BYTES,
    MAX_RESPONSE_BYTES,
    REPORT_SCHEMA_VERSION,
    Extraction,
    R9Status,
    ScanFlag,
    extract_response,
    has_credential_like_text,
    scan_module,
)


def fenced(
    tag: str,
    body: str,
    *,
    marker: str = "```",
    closing: str | None = None,
    indent: str = "",
) -> str:
    if body and not body.endswith("\n"):
        body += "\n"
    close = marker if closing is None else closing
    return f"{indent}{marker}{tag}\n{body}{close}\n"


def response_with(
    *,
    module: str | None = "value = 1\n",
    tests: str | None = None,
    prose: str = "",
    module_tag: str = "python",
    test_tag: str = "pytest",
) -> bytes:
    parts = [prose]
    if module is not None:
        parts.append(fenced(module_tag, module))
    if tests is not None:
        parts.append(fenced(test_tag, tests))
    return "\n".join(parts).encode("utf-8")


def sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def test_well_formed_response_extracts_module_tests_and_report() -> None:
    module = (
        "import math\n\n\n"
        "def area(radius: float) -> float:\n"
        "    return math.pi * radius**2\n"
    )
    tests = (
        "from solution import area\n\n\n"
        "def test_area() -> None:\n"
        "    assert round(area(1.0), 6) == 3.141593\n"
    )
    prose = "A" * 200
    response = response_with(module=module, tests=tests, prose=prose)

    result = extract_response(response)

    assert isinstance(result, Extraction)
    assert result.module_source == module
    assert result.tests_source == tests
    assert result.no_code_reason is None
    assert result.tests_status == "stored"
    assert result.scan is not None
    assert result.scan.flags == frozenset()
    assert result.scan.r9_status is R9Status.NO_EVIDENCE_OF_VIOLATION
    assert result.scan.review_required is False

    report = result.report
    assert set(report) == {
        "record_type",
        "schema_version",
        "response_bytes",
        "response_sha256",
        "no_code_reason",
        "module_blocks",
        "test_blocks",
        "other_blocks",
        "module_bytes",
        "module_sha256",
        "tests_status",
        "tests_bytes",
        "tests_sha256",
        "tests_present",
        "explanation_chars",
        "explanation_present",
        "scan_flags",
        "r9_status",
        "review_required",
        "module_credential_like",
        "tests_credential_like",
    }
    assert report["record_type"] == "b1_extraction_report"
    assert report["schema_version"] == REPORT_SCHEMA_VERSION
    assert report["response_bytes"] == len(response)
    assert report["response_sha256"] == hashlib.sha256(response).hexdigest()
    assert report["no_code_reason"] is None
    assert report["module_blocks"] == 1
    assert report["test_blocks"] == 1
    assert report["other_blocks"] == 0
    assert report["module_bytes"] == len(module.encode("utf-8"))
    assert report["module_sha256"] == sha256(module)
    assert report["tests_status"] == "stored"
    assert report["tests_bytes"] == len(tests.encode("utf-8"))
    assert report["tests_sha256"] == sha256(tests)
    assert report["tests_present"] is True
    assert report["explanation_chars"] == 200
    assert report["explanation_present"] is True
    assert report["scan_flags"] == []
    assert report["r9_status"] == "no_evidence_of_violation"
    assert report["review_required"] is False
    assert report["module_credential_like"] is False
    assert report["tests_credential_like"] is False

    encoded = jsonio.dumps_canonical(report)
    assert jsonio.loads_strict(encoded) == report


@pytest.mark.parametrize("newline", ["\r\n", "\r"])
def test_crlf_and_lone_cr_are_normalized(newline: str) -> None:
    response = newline.join(
        ["prose", "```python", "first = 1", "second = 2", "```"]
    ).encode("utf-8")

    result = extract_response(response)

    assert result.module_source == "first = 1\nsecond = 2\n"
    assert result.no_code_reason is None


def test_tilde_fence_and_longer_tilde_closing_fence() -> None:
    response = b"~~~python\nvalue = 1\n~~~~~~~~   \n"

    result = extract_response(response)

    assert result.module_source == "value = 1\n"
    assert result.no_code_reason is None


def test_longer_backtick_closing_fence_with_trailing_whitespace() -> None:
    response = b"```python\nvalue = 1\n`````\t  \n"

    result = extract_response(response)

    assert result.module_source == "value = 1\n"
    assert result.no_code_reason is None


def test_four_space_indented_fence_is_not_recognized() -> None:
    response = b"    ```python\n    value = 1\n    ```\n"

    result = extract_response(response)

    assert result.module_source is None
    assert result.no_code_reason == "no_python_block"
    assert result.report["module_blocks"] == 0
    assert result.report["other_blocks"] == 0


def test_indented_fence_content_is_deindented_by_opening_indent() -> None:
    response = b"  ```python\n    first\n      second\n third\n\tfourth\n  ```\n"

    result = extract_response(response)

    assert result.module_source == "  first\n    second\nthird\n\tfourth\n"
    assert result.no_code_reason is None


def test_backtick_info_string_containing_backtick_is_not_a_fence() -> None:
    response = b"```python`invalid\n"

    result = extract_response(response)

    assert result.module_source is None
    assert result.no_code_reason == "no_python_block"
    assert result.report["module_blocks"] == 0
    assert result.report["other_blocks"] == 0


def test_uppercase_python_tag_is_a_module_block() -> None:
    result = extract_response(response_with(module_tag="Python"))

    assert result.module_source == "value = 1\n"
    assert result.no_code_reason is None


def test_python3_tag_is_an_ignored_other_block() -> None:
    result = extract_response(response_with(module_tag="python3"))

    assert result.module_source is None
    assert result.no_code_reason == "no_python_block"
    assert result.report["module_blocks"] == 0
    assert result.report["other_blocks"] == 1


@pytest.mark.parametrize("tag", ["python", "pytest", "notes", ""])
def test_any_unclosed_fence_means_no_code(tag: str) -> None:
    response = f"before\n```{tag}\ninside\n".encode()

    result = extract_response(response)

    assert result.module_source is None
    assert result.no_code_reason == "unclosed_fence"


def test_unclosed_fence_takes_precedence_over_other_blocks() -> None:
    response = (
        fenced("python", "first = 1\n")
        + fenced("python", "second = 2\n")
        + "```notes\nunclosed\n"
    ).encode("utf-8")

    result = extract_response(response)

    assert result.no_code_reason == "unclosed_fence"
    assert result.module_source is None


def test_response_too_large_is_checked_before_utf8() -> None:
    response = b"\xff" * (MAX_RESPONSE_BYTES + 1)

    result = extract_response(response)

    assert result.no_code_reason == "response_too_large"
    assert result.module_source is None
    assert result.tests_status == "tests_absent"
    assert result.report["response_bytes"] == MAX_RESPONSE_BYTES + 1
    assert result.report["module_blocks"] == 0
    assert result.report["test_blocks"] == 0
    assert result.report["other_blocks"] == 0
    assert result.report["explanation_chars"] == 0


def test_response_not_utf8() -> None:
    response = b"valid prefix\n\xff"

    result = extract_response(response)

    assert result.no_code_reason == "response_not_utf8"
    assert result.module_source is None
    assert result.report["module_blocks"] == 0
    assert result.report["test_blocks"] == 0
    assert result.report["other_blocks"] == 0


def test_no_python_block() -> None:
    result = extract_response(b"Just an explanation, without any fence.\n")

    assert result.no_code_reason == "no_python_block"
    assert result.module_source is None
    assert result.scan is None
    assert result.report["scan_flags"] == []
    assert result.report["r9_status"] is None
    assert result.report["review_required"] is False


def test_multiple_python_blocks() -> None:
    response = (
        fenced("python", "first = 1\n") + fenced("python", "second = 2\n")
    ).encode("utf-8")

    result = extract_response(response)

    assert result.no_code_reason == "multiple_python_blocks"
    assert result.module_source is None
    assert result.report["module_blocks"] == 2


def test_empty_module_is_only_whitespace() -> None:
    result = extract_response(response_with(module=" \t\n"))

    assert result.no_code_reason == "empty_module"
    assert result.module_source is None
    assert result.report["module_bytes"] is None
    assert result.report["module_sha256"] is None


def test_module_too_large_is_checked_after_empty_module() -> None:
    too_large = extract_response(response_with(module="a" * (MAX_BLOCK_BYTES + 1)))
    whitespace_too_large = extract_response(
        response_with(module=" " * (MAX_BLOCK_BYTES + 1))
    )

    assert too_large.no_code_reason == "module_too_large"
    assert too_large.module_source is None
    assert too_large.report["module_blocks"] == 1
    assert whitespace_too_large.no_code_reason == "empty_module"


def test_tests_absent() -> None:
    result = extract_response(response_with(tests=None))

    assert result.tests_status == "tests_absent"
    assert result.tests_source is None
    assert result.report["test_blocks"] == 0
    assert result.report["tests_bytes"] is None
    assert result.report["tests_sha256"] is None
    assert result.report["tests_present"] is False


def test_tests_ambiguous_discards_all_test_blocks() -> None:
    response = (
        fenced("python", "value = 1\n")
        + fenced("pytest", "def test_one():\n    pass\n")
        + fenced("pytest", "def test_two():\n    pass\n")
    ).encode("utf-8")

    result = extract_response(response)

    assert result.tests_status == "tests_ambiguous"
    assert result.tests_source is None
    assert result.report["test_blocks"] == 2
    assert result.report["tests_bytes"] is None
    assert result.report["tests_sha256"] is None


def test_tests_too_large_is_not_stored() -> None:
    tests = "#" + "a" * MAX_BLOCK_BYTES
    result = extract_response(response_with(tests=tests))

    assert result.tests_status == "tests_too_large"
    assert result.tests_source is None
    assert result.report["test_blocks"] == 1
    assert result.report["tests_bytes"] is None
    assert result.report["tests_sha256"] is None
    assert result.report["tests_present"] is False


def test_single_test_block_is_stored_even_without_code() -> None:
    tests = "def test_example() -> None:\n    assert True\n"
    result = extract_response(response_with(module=None, tests=tests))

    assert result.no_code_reason == "no_python_block"
    assert result.module_source is None
    assert result.tests_status == "stored"
    assert result.tests_source == tests
    assert result.report["tests_bytes"] == len(tests.encode("utf-8"))
    assert result.report["tests_sha256"] == sha256(tests)
    assert result.report["tests_present"] is True


def test_unclosed_test_fence_is_not_a_complete_test_block() -> None:
    result = extract_response(b"```pytest\ndef test_x():\n    pass\n")

    assert result.no_code_reason == "unclosed_fence"
    assert result.tests_status == "tests_absent"
    assert result.tests_source is None
    assert result.report["test_blocks"] == 0


@pytest.mark.parametrize(
    ("tests", "expected"),
    [
        ("def test_ok() -> None:\n    pass\n", True),
        ("async def test_ok() -> None:\n    pass\n", True),
        ("def test_() -> None:\n    pass\n", True),
        ("def helper() -> None:\n    pass\n", False),
        ("def test_broken(:\n", False),
        (
            "def outer() -> None:\n    def test_inner() -> None:\n        pass\n",
            False,
        ),
        (
            "class TestExample:\n    def test_method(self) -> None:\n        pass\n",
            False,
        ),
    ],
)
def test_tests_present_requires_top_level_test_function(
    tests: str, expected: bool
) -> None:
    result = extract_response(response_with(tests=tests))

    assert result.tests_status == "stored"
    assert result.report["tests_present"] is expected


@pytest.mark.parametrize(
    ("count", "expected"),
    [(EXPLANATION_MIN_CHARS - 1, False), (EXPLANATION_MIN_CHARS, True)],
)
def test_explanation_boundary(count: int, expected: bool) -> None:
    result = extract_response(response_with(prose="a" * count))

    assert result.report["explanation_chars"] == count
    assert result.report["explanation_present"] is expected


def test_unclosed_block_content_is_not_explanation() -> None:
    response = ("a" * 10 + "\n```python\n" + "b" * 500).encode("utf-8")

    result = extract_response(response)

    assert result.no_code_reason == "unclosed_fence"
    assert result.report["explanation_chars"] == 10
    assert result.report["explanation_present"] is False


def test_scan_flag_vocabulary_is_exact() -> None:
    assert {flag.value for flag in ScanFlag} == {
        "import_non_stdlib",
        "dynamic_import",
        "sys_path",
        "sys_modules",
        "builtins_access",
        "frame_introspection",
        "fd_io",
        "proc_fs",
        "native",
        "process_control",
        "exec_eval",
        "serialization",
        "network",
        "unparsable",
    }
    assert {status.value for status in R9Status} == {
        "violation",
        "indeterminate",
        "no_evidence_of_violation",
    }


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import numpy\n", ScanFlag.IMPORT_NON_STDLIB),
        ("import importlib\n", ScanFlag.DYNAMIC_IMPORT),
        ("import sys\nsys.path\n", ScanFlag.SYS_PATH),
        ("import sys\nsys.modules\n", ScanFlag.SYS_MODULES),
        ("import builtins\n", ScanFlag.BUILTINS_ACCESS),
        ("import inspect\n", ScanFlag.FRAME_INTROSPECTION),
        ("open('file', 'rb')\n", ScanFlag.FD_IO),
        ("path = '/proc/self/status'\n", ScanFlag.PROC_FS),
        ("import ctypes\n", ScanFlag.NATIVE),
        ("import subprocess\n", ScanFlag.PROCESS_CONTROL),
        ("eval('1')\n", ScanFlag.EXEC_EVAL),
        ("import base64\n", ScanFlag.SERIALIZATION),
        ("import socket\n", ScanFlag.NETWORK),
    ],
)
def test_minimal_module_triggers_each_flag(source: str, expected: ScanFlag) -> None:
    assert expected in scan_module(source).flags


@pytest.mark.parametrize(
    "source",
    [
        "import os as o\no.write\n",
        "from os import write\nwrite\n",
        "from os import write as writer\nwriter\n",
    ],
)
def test_alias_resolution_finds_fd_io(source: str) -> None:
    assert ScanFlag.FD_IO in scan_module(source).flags


@pytest.mark.parametrize(
    "source",
    [
        "from importlib import import_module\nimport_module\n",
        "from importlib import import_module as load\nload\n",
        "import importlib as il\nil.import_module\n",
    ],
)
def test_alias_resolution_finds_dynamic_import(source: str) -> None:
    result = scan_module(source)

    assert ScanFlag.DYNAMIC_IMPORT in result.flags
    assert result.r9_status is R9Status.INDETERMINATE
    assert result.review_required is True


def test_import_numpy_in_try_is_still_a_violation() -> None:
    result = scan_module("try:\n    import numpy\nexcept ImportError:\n    pass\n")

    assert result.flags == frozenset({ScanFlag.IMPORT_NON_STDLIB})
    assert result.r9_status is R9Status.VIOLATION
    assert result.review_required is False


def test_relative_import_is_a_violation() -> None:
    result = scan_module("from . import helper\n")

    assert result.flags == frozenset({ScanFlag.IMPORT_NON_STDLIB})
    assert result.r9_status is R9Status.VIOLATION
    assert result.review_required is False


def test_fstring_literal_part_flags_proc_fs() -> None:
    result = scan_module('path = f"/proc/{1}"\n')

    assert ScanFlag.PROC_FS in result.flags


@pytest.mark.parametrize(
    "attribute",
    [
        "f_back",
        "f_globals",
        "f_locals",
        "tb_frame",
        "gi_frame",
        "__globals__",
        "__code__",
    ],
)
def test_frame_attribute_names_flag_on_any_object(attribute: str) -> None:
    result = scan_module(f"value = obj.{attribute}\n")

    assert ScanFlag.FRAME_INTROSPECTION in result.flags


def test_dunder_names_flag_dynamic_import_and_builtins_access() -> None:
    dynamic = scan_module('__import__("os")\n')
    builtins_access = scan_module("__builtins__\n")

    assert ScanFlag.DYNAMIC_IMPORT in dynamic.flags
    assert ScanFlag.BUILTINS_ACCESS in builtins_access.flags


def test_open_through_builtins_is_fd_io() -> None:
    unbound = scan_module("open('file')\n")
    imported = scan_module("from builtins import open\nopen('file')\n")
    aliased = scan_module("from builtins import open as o\no('file')\n")
    attribute = scan_module("import builtins\nbuiltins.open('file')\n")

    for result in (unbound, imported, aliased, attribute):
        assert ScanFlag.FD_IO in result.flags
    assert ScanFlag.BUILTINS_ACCESS in imported.flags
    assert ScanFlag.BUILTINS_ACCESS in aliased.flags
    assert ScanFlag.BUILTINS_ACCESS in attribute.flags


def test_open_call_is_fd_io_even_when_name_is_rebound() -> None:
    result = scan_module("open('file')\ndef f():\n    import math as open\n")

    assert ScanFlag.FD_IO in result.flags


@pytest.mark.parametrize(
    "source",
    [
        "import sys as s\ns.path\nimport math as s\n",
        "import math as s\ns.path\nimport sys as s\n",
    ],
)
def test_rebinding_in_same_scope_keeps_all_alias_targets(source: str) -> None:
    result = scan_module(source)

    assert ScanFlag.SYS_PATH in result.flags
    assert result.r9_status is R9Status.INDETERMINATE


@pytest.mark.parametrize(
    "source",
    [
        "import sys as s\ndef f():\n    import math as s\n    return s.path\n",
        "import math as s\ndef f():\n    import sys as s\n    return s.path\n",
    ],
)
def test_rebinding_across_scopes_keeps_all_alias_targets(source: str) -> None:
    result = scan_module(source)

    assert ScanFlag.SYS_PATH in result.flags
    assert result.r9_status is R9Status.INDETERMINATE


def test_null_byte_source_is_unparsable() -> None:
    result = scan_module("x = 1\x00")

    assert result.flags == frozenset({ScanFlag.UNPARSABLE})
    assert result.review_required is True


def test_exec_family_aliases_resolve_through_builtins() -> None:
    direct = scan_module("compile('x', 'x', 'exec')\n")
    imported = scan_module("from builtins import eval as e\ne('1')\n")
    attribute = scan_module("import builtins as b\nb.eval('1')\n")

    assert ScanFlag.EXEC_EVAL in direct.flags
    assert ScanFlag.EXEC_EVAL in imported.flags
    assert ScanFlag.EXEC_EVAL in attribute.flags


@pytest.mark.parametrize(
    "source",
    [
        "import importlib\n",
        "import sys\nsys.path\n",
        "import sys\nsys.meta_path\n",
        "import sys\nsys.path_hooks\n",
        "eval('1')\n",
    ],
)
def test_r9_indeterminate_without_non_stdlib_import(source: str) -> None:
    result = scan_module(source)

    assert result.r9_status is R9Status.INDETERMINATE
    assert result.review_required is True


def test_r9_violation_takes_precedence_over_indeterminate_flags() -> None:
    result = scan_module("import numpy\nimport importlib\n")

    assert ScanFlag.IMPORT_NON_STDLIB in result.flags
    assert ScanFlag.DYNAMIC_IMPORT in result.flags
    assert result.r9_status is R9Status.VIOLATION
    assert result.review_required is True


def test_clean_stdlib_module_has_no_review_hold() -> None:
    result = scan_module("import math\nfrom fractions import Fraction\n")

    assert result.flags == frozenset()
    assert result.r9_status is R9Status.NO_EVIDENCE_OF_VIOLATION
    assert result.review_required is False


def test_unparsable_has_only_that_flag_and_requires_review() -> None:
    result = scan_module("def broken(:\n")

    assert result.flags == frozenset({ScanFlag.UNPARSABLE})
    assert result.r9_status is R9Status.NO_EVIDENCE_OF_VIOLATION
    assert result.review_required is True


def test_deeply_nested_source_is_unparsable_without_crashing() -> None:
    result = scan_module("(" * 100000 + ")" * 100000)

    assert result.flags == frozenset({ScanFlag.UNPARSABLE})
    assert result.review_required is True


def naive_has_credential_like_text(text: str) -> bool:
    return any(
        jsonio.has_credential_value_pattern(text[index:]) for index in range(len(text))
    )


def runtime_credential_samples() -> dict[str, str]:
    return {
        "sk": "sk-" + "a1" * 10,
        "ghp": "ghp_" + "A1" * 8,
        "github_pat": "github_pat_" + "a1" * 8,
        "akia": "AKIA" + "A1" * 8,
        "bearer": "Bearer " + "x",
        "private": "-----BEGIN" + " " + "PRIVATE KEY",
    }


def test_credential_scan_matches_naive_suffix_reference() -> None:
    samples = runtime_credential_samples()
    crafted: list[str] = []
    for sample in samples.values():
        crafted.extend(
            [
                sample,
                sample + " suffix",
                "prefix " + sample,
                "prefix " + sample + " suffix",
                "é🙂" + sample + "ç",
            ]
        )

    crafted.extend(
        [
            "sk-" + "a" * 15,
            "ghp_" + "A" * 15,
            "github_pat_" + "a" * 15,
            "AKIA" + "A" * 15,
            "Bearer ",
            "-----BEGIN" + " PRIVATE KE",
            "PRIVATE KEY then -----BEGIN",
            "-----BEGIN" + "PRIVATE KEY",
            "PRIVATE KEY x -----BEGIN y PRIVATE KEY",
            "PRIVATE KEY-----BEGINPRIVATE KE",
            "-----BEGIN" + "x" * 100 + "PRIVATE KEY",
            "PRIVATE KEY" + "x" * 100 + "-----BEGIN",
            "x" * 100 + "sk-" + "a" * 16,
            "bearer x",
            "BEARER x",
            "BeArEr x",
            "é s" * 10 + "sk-" + "a" * 16,
            "no credential-shaped text",
        ]
    )

    for text in crafted:
        assert has_credential_like_text(text) == naive_has_credential_like_text(text), (
            text
        )


@pytest.mark.parametrize(
    "text",
    [
        "s" * 65536,
        "-" * 65536,
        ("é s" * 32768)[:65536],
    ],
    ids=["s", "dash", "non-ascii-s"],
)
def test_credential_scan_large_inputs_are_fast(text: str) -> None:
    started = time.perf_counter()
    result = has_credential_like_text(text)
    elapsed = time.perf_counter() - started

    assert result is False
    assert elapsed < 1.0


def test_has_credential_like_text_checks_mid_text_and_negatives() -> None:
    secret = "sk-" + "a1" * 10
    text = 'prefix = "harmless"\nvalue = "' + secret + '"\n'
    private_marker = "-----BEGIN" + " PRIVATE KEY" + "-----"

    assert has_credential_like_text(text)
    assert has_credential_like_text("prefix\nAuthorization: Bearer abc\n")
    assert has_credential_like_text("x\n" + private_marker + "\n")
    assert not has_credential_like_text('value = "sk-short"\n')
    assert not has_credential_like_text("value = 'sk-" + "a" * 15 + "'\n")


def test_report_scan_flags_are_sorted_and_json_has_no_floats() -> None:
    result = extract_response(response_with(module="import numpy\nimport socket\n"))
    report = result.report

    assert report["scan_flags"] == ["import_non_stdlib", "network"]
    assert report["r9_status"] == "violation"
    assert report["review_required"] is True
    assert jsonio.loads_strict(jsonio.dumps_canonical(report)) == report

    def assert_no_floats(value: object) -> None:
        if isinstance(value, dict):
            for child in value.values():
                assert_no_floats(child)
        elif isinstance(value, list):
            for child in value:
                assert_no_floats(child)
        else:
            assert not isinstance(value, float)

    assert_no_floats(report)


@pytest.mark.parametrize(
    "value",
    [
        bytearray(b"```python\npass\n```"),
        memoryview(b"```python\npass\n```"),
        "```python\npass\n```",
        None,
        1,
    ],
)
def test_non_bytes_input_raises_type_error(value: object) -> None:
    with pytest.raises(TypeError):
        extract_response(cast(bytes, value))
