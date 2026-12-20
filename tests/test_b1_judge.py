"""Tests for the M5 host-side B1 judge and frozen-asset integrity checks.

Hidden documents are read at runtime, as in the M3 acceptance tests.  No
hidden expected value is embedded in this module.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from model_benchmarks import jsonio
from model_benchmarks.b1_judge import (
    ASSET_DIR,
    B1_R1_ASSIGNMENT_SHA256,
    B1_R1_MANIFEST_SHA256,
    JUDGE_VERSION,
    AssetIntegrityError,
    JudgeResult,
    OutcomeRecordError,
    Reason,
    _array,
    _obj,
    _rows,
    judge,
    load_hidden_assets,
    verify_assignment,
    verify_manifest,
)

type JSONObject = dict[str, jsonio.JSONValue]

CASES_RAW = (ASSET_DIR / "acceptance_cases.json").read_bytes()
CASES_SHA256 = jsonio.sha256_hex(CASES_RAW)
RUN_NONCE = "0123456789abcdef0123456789abcdef"
RUNNER_SHA256 = "ab" * 32


def _v2_record(cases: JSONObject, expected: JSONObject) -> JSONObject:
    outcomes: list[jsonio.JSONValue] = []
    for row in _rows(expected, "results"):
        case_id = row["case_id"]
        if row["expect"] == "value":
            outcomes.append(
                {
                    "case_id": case_id,
                    "kind": "return",
                    "value_type": "float",
                    "float_hex": row["rounded_hex"],
                    "type_name": "builtins.float",
                    "elapsed_ms": 1,
                }
            )
        else:
            outcomes.append(
                {
                    "case_id": case_id,
                    "kind": "raise",
                    "exception_type": "builtins.ValueError",
                    "is_value_error": row["expect"] == "value_error",
                    "is_overflow_error": row["expect"] == "overflow_error",
                    "elapsed_ms": 1,
                }
            )
    return {
        "record_type": "b1_outcome_set",
        "schema_version": 2,
        "benchmark_id": "b1",
        "revision": 1,
        "cases_sha256": CASES_SHA256,
        "run_nonce": RUN_NONCE,
        "runner_sha256": RUNNER_SHA256,
        "runner": {
            "dumpable_cleared": True,
            "subreaper_set": True,
            "spawns": 1,
            "budget_exhausted": False,
            "elapsed_ms": 3000,
        },
        "diagnostics": {
            "stderr_head": "",
            "stderr_bytes": 0,
            "descendants_killed": 0,
            "notes": [],
        },
        "outcomes": outcomes,
    }


def _v1_record(cases: JSONObject, expected: JSONObject) -> JSONObject:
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
                    "exception_type": "builtins.ValueError",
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


def _judge_v2(
    record: JSONObject,
    cases: JSONObject,
    expected: JSONObject,
    *,
    nonce: str | None = RUN_NONCE,
    runner_sha256: str | None = RUNNER_SHA256,
    cases_raw: bytes | None = CASES_RAW,
) -> JudgeResult:
    return judge(
        jsonio.dumps_canonical(record),
        cases,
        expected,
        run_nonce=nonce,
        runner_sha256=runner_sha256,
        cases_raw=cases_raw,
    )


def _first_case_id(record: JSONObject) -> str:
    first = _obj(_rows(record, "outcomes")[0])
    case_id = first["case_id"]
    assert type(case_id) is str
    return case_id


def _replace_first(record: JSONObject, outcome: JSONObject) -> None:
    outcomes = _array(record["outcomes"])
    outcome["case_id"] = _first_case_id(record)
    outcomes[0] = outcome


def test_valid_v2_record_passes_all_cases() -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    before = jsonio.dumps_canonical(record)
    result = _judge_v2(record, cases, expected)
    assert result.outcome == "PASS"
    assert result.counts.total == result.counts.passed == 142
    assert result.counts.failed == result.counts.unexecuted == 0
    assert result.schema_version == 2
    assert result.judge_version == JUDGE_VERSION == 2
    assert all(v.reason == Reason.OK for v in result.verdicts)
    assert jsonio.dumps_canonical(record) == before


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        ({"kind": "timeout", "phase": "call"}, Reason.TIMEOUT),
        (
            {
                "kind": "crash",
                "phase": "load",
                "cause": "child_exited",
                "exception_type": None,
            },
            Reason.CRASH,
        ),
        (
            {
                "kind": "protocol_violation",
                "phase": "call",
                "cause": "bad_json",
            },
            Reason.PROTOCOL_VIOLATION,
        ),
        ({"kind": "not_executed_budget"}, Reason.BUDGET_EXHAUSTED),
    ],
)
def test_v2_execution_failure_kinds_fail(outcome: JSONObject, reason: Reason) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    _replace_first(record, outcome)
    result = _judge_v2(record, cases, expected)
    assert result.outcome == "FAIL"
    assert result.counts.failed == 1
    assert result.counts.unexecuted == 0
    assert result.verdicts[0].verdict == "FAIL"
    assert result.verdicts[0].reason == reason


def test_v2_rejects_non_canonical_bytes() -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    canonical = jsonio.dumps_canonical(record)
    variants = (
        canonical + b" ",
        canonical + b"\n",
        jsonio.dumps_pretty(record),
        json.dumps(record, separators=(",", ":")).encode("utf-8"),
    )
    for raw in variants:
        with pytest.raises(OutcomeRecordError):
            judge(
                raw,
                cases,
                expected,
                run_nonce=RUN_NONCE,
                runner_sha256=RUNNER_SHA256,
                cases_raw=CASES_RAW,
            )


def test_v2_rejects_string_and_object_records() -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    canonical = jsonio.dumps_canonical(record)
    for candidate in (canonical.decode("utf-8"), record):
        with pytest.raises(OutcomeRecordError):
            judge(
                candidate,
                cases,
                expected,
                run_nonce=RUN_NONCE,
                runner_sha256=RUNNER_SHA256,
                cases_raw=CASES_RAW,
            )


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("run_nonce", "0" * 32),
        ("runner_sha256", "0" * 64),
        ("cases_sha256", "0" * 64),
    ],
)
def test_v2_rejects_wrong_identity_hashes(field: str, value: str) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    record[field] = value
    with pytest.raises(OutcomeRecordError):
        _judge_v2(record, cases, expected)


def test_v2_binds_raw_cases_to_cases_document() -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    encoded = jsonio.dumps_canonical(record)

    def fresh_cases() -> JSONObject:
        return _obj(jsonio.loads_strict(jsonio.dumps_canonical(cases)))

    removed = fresh_cases()
    _array(removed["cases"]).pop(0)

    reordered = fresh_cases()
    reordered_rows = _array(reordered["cases"])
    reordered_rows[0], reordered_rows[1] = reordered_rows[1], reordered_rows[0]

    metadata = fresh_cases()
    first = _obj(_array(metadata["cases"])[0])
    first["case_class"] = "ORD" if first["case_class"] != "ORD" else "DEF"

    for modified in (removed, reordered, metadata):
        with pytest.raises(OutcomeRecordError):
            judge(
                encoded,
                modified,
                expected,
                run_nonce=RUN_NONCE,
                runner_sha256=RUNNER_SHA256,
                cases_raw=CASES_RAW,
            )


@pytest.mark.parametrize(
    "missing",
    ["nonce", "runner_sha256", "cases_raw"],
)
def test_v2_requires_identity_arguments(missing: str) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    with pytest.raises(OutcomeRecordError):
        judge(
            jsonio.dumps_canonical(record),
            cases,
            expected,
            run_nonce=None if missing == "nonce" else RUN_NONCE,
            runner_sha256=None if missing == "runner_sha256" else RUNNER_SHA256,
            cases_raw=None if missing == "cases_raw" else CASES_RAW,
        )


def test_v2_rejects_duplicate_missing_extra_and_reordered_cases() -> None:
    _, cases, expected = load_hidden_assets()

    duplicate = _v2_record(cases, expected)
    duplicate_outcomes = _array(duplicate["outcomes"])
    duplicate_outcomes[1] = duplicate_outcomes[0]

    missing = _v2_record(cases, expected)
    missing_outcomes = _array(missing["outcomes"])
    missing_outcomes.pop(3)

    extra = _v2_record(cases, expected)
    extra_outcomes = _array(extra["outcomes"])
    extra_outcomes.append(extra_outcomes[0])

    reordered = _v2_record(cases, expected)
    reordered_outcomes = _array(reordered["outcomes"])
    reordered_outcomes[0], reordered_outcomes[1] = (
        reordered_outcomes[1],
        reordered_outcomes[0],
    )

    for record in (duplicate, missing, extra, reordered):
        with pytest.raises(OutcomeRecordError):
            _judge_v2(record, cases, expected)


def test_v2_rejects_not_run() -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    _replace_first(
        record,
        {"case_id": "", "kind": "not_run", "reason": "not_attempted"},
    )
    with pytest.raises(OutcomeRecordError):
        _judge_v2(record, cases, expected)


def test_v2_rejects_json_float_anywhere() -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    diagnostics = _obj(record["diagnostics"])
    diagnostics["stderr_bytes"] = 1.5
    with pytest.raises(OutcomeRecordError):
        _judge_v2(record, cases, expected)


@pytest.mark.parametrize(("length", "valid"), [(2048, True), (2049, False)])
def test_v2_stderr_head_length_bound(length: int, valid: bool) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    diagnostics = _obj(record["diagnostics"])
    diagnostics["stderr_head"] = "x" * length
    if valid:
        assert _judge_v2(record, cases, expected).outcome == "PASS"
    else:
        with pytest.raises(OutcomeRecordError):
            _judge_v2(record, cases, expected)


@pytest.mark.parametrize("field", ["stderr_bytes", "descendants_killed"])
def test_v2_rejects_negative_diagnostic_counts(field: str) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    _obj(record["diagnostics"])[field] = -1
    with pytest.raises(OutcomeRecordError):
        _judge_v2(record, cases, expected)


@pytest.mark.parametrize(("count", "valid"), [(16, True), (17, False)])
def test_v2_diagnostic_note_count_bound(count: int, valid: bool) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    _obj(record["diagnostics"])["notes"] = ["note"] * count
    if valid:
        assert _judge_v2(record, cases, expected).outcome == "PASS"
    else:
        with pytest.raises(OutcomeRecordError):
            _judge_v2(record, cases, expected)


@pytest.mark.parametrize(("length", "valid"), [(200, True), (201, False)])
def test_v2_diagnostic_note_length_bound(length: int, valid: bool) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    _obj(record["diagnostics"])["notes"] = ["x" * length]
    if valid:
        assert _judge_v2(record, cases, expected).outcome == "PASS"
    else:
        with pytest.raises(OutcomeRecordError):
            _judge_v2(record, cases, expected)


def test_v2_rejects_non_string_diagnostic_note() -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    _obj(record["diagnostics"])["notes"] = [1]
    with pytest.raises(OutcomeRecordError):
        _judge_v2(record, cases, expected)


@pytest.mark.parametrize("elapsed", [2001, -1, True])
def test_v2_rejects_bad_outcome_elapsed_ms(elapsed: jsonio.JSONValue) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    first = _obj(_rows(record, "outcomes")[0])
    first["elapsed_ms"] = elapsed
    with pytest.raises(OutcomeRecordError):
        _judge_v2(record, cases, expected)


@pytest.mark.parametrize("elapsed", [-1, True])
def test_v2_rejects_bad_runner_elapsed_ms(elapsed: jsonio.JSONValue) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    runner = _obj(record["runner"])
    runner["elapsed_ms"] = elapsed
    with pytest.raises(OutcomeRecordError):
        _judge_v2(record, cases, expected)


def test_v2_runner_elapsed_ms_may_exceed_one_case_deadline() -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    runner = _obj(record["runner"])
    runner["elapsed_ms"] = 2001
    result = _judge_v2(record, cases, expected)
    assert result.outcome == "PASS"


@pytest.mark.parametrize(
    ("spawns", "valid"),
    [(0, False), (1, True), (32, True), (33, False)],
)
def test_v2_spawn_count_bounds(spawns: int, valid: bool) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    _obj(record["runner"])["spawns"] = spawns
    if valid:
        assert _judge_v2(record, cases, expected).outcome == "PASS"
    else:
        with pytest.raises(OutcomeRecordError):
            _judge_v2(record, cases, expected)


@pytest.mark.parametrize("value", [0, 1, "false", None])
def test_v2_rejects_non_bool_budget_exhausted(
    value: jsonio.JSONValue,
) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    _obj(record["runner"])["budget_exhausted"] = value
    with pytest.raises(OutcomeRecordError):
        _judge_v2(record, cases, expected)


@pytest.mark.parametrize(
    "outcome",
    [
        {"kind": "timeout", "phase": "execute"},
        {
            "kind": "crash",
            "phase": "execute",
            "cause": "child_exited",
            "exception_type": None,
        },
        {
            "kind": "crash",
            "phase": "call",
            "cause": "timeout",
            "exception_type": None,
        },
        {"kind": "protocol_violation", "phase": "execute", "cause": "bad_json"},
        {"kind": "protocol_violation", "phase": "call", "cause": "other"},
    ],
)
def test_v2_rejects_bad_phase_or_cause(outcome: JSONObject) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    _replace_first(record, outcome)
    with pytest.raises(OutcomeRecordError):
        _judge_v2(record, cases, expected)


@pytest.mark.parametrize(("length", "valid"), [(200, True), (201, False)])
def test_v2_crash_exception_type_length_bound(length: int, valid: bool) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    _replace_first(
        record,
        {
            "kind": "crash",
            "phase": "call",
            "cause": "child_exited",
            "exception_type": "x" * length,
        },
    )
    if valid:
        result = _judge_v2(record, cases, expected)
        assert result.verdicts[0].reason == Reason.CRASH
    else:
        with pytest.raises(OutcomeRecordError):
            _judge_v2(record, cases, expected)


@pytest.mark.parametrize(("length", "valid"), [(200, True), (201, False)])
def test_v2_return_type_name_length_bound(length: int, valid: bool) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    returned = next(
        outcome for outcome in _rows(record, "outcomes") if outcome["kind"] == "return"
    )
    returned["type_name"] = "x" * length
    if valid:
        assert _judge_v2(record, cases, expected).outcome == "PASS"
    else:
        with pytest.raises(OutcomeRecordError):
            _judge_v2(record, cases, expected)


def test_v2_rejects_extra_and_missing_fields() -> None:
    _, cases, expected = load_hidden_assets()

    top_extra = _v2_record(cases, expected)
    top_extra["extra"] = 1

    top_missing = _v2_record(cases, expected)
    del top_missing["diagnostics"]

    outcome_extra = _v2_record(cases, expected)
    _obj(_rows(outcome_extra, "outcomes")[0])["extra"] = 1

    outcome_missing = _v2_record(cases, expected)
    del _obj(_rows(outcome_missing, "outcomes")[0])["elapsed_ms"]

    runner_extra = _v2_record(cases, expected)
    _obj(runner_extra["runner"])["extra"] = 1

    runner_missing = _v2_record(cases, expected)
    del _obj(runner_missing["runner"])["spawns"]

    diagnostics_extra = _v2_record(cases, expected)
    _obj(diagnostics_extra["diagnostics"])["extra"] = 1

    diagnostics_missing = _v2_record(cases, expected)
    del _obj(diagnostics_missing["diagnostics"])["notes"]

    for record in (
        top_extra,
        top_missing,
        outcome_extra,
        outcome_missing,
        runner_extra,
        runner_missing,
        diagnostics_extra,
        diagnostics_missing,
    ):
        with pytest.raises(OutcomeRecordError):
            _judge_v2(record, cases, expected)


@pytest.mark.parametrize(
    ("field", "value"),
    [("dumpable_cleared", False), ("subreaper_set", False)],
)
def test_v2_requires_runner_hardening(field: str, value: bool) -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    _obj(record["runner"])[field] = value
    with pytest.raises(OutcomeRecordError):
        _judge_v2(record, cases, expected)


def test_unknown_schema_version_is_rejected() -> None:
    _, cases, expected = load_hidden_assets()
    record = _v2_record(cases, expected)
    record["schema_version"] = 3
    with pytest.raises(OutcomeRecordError):
        _judge_v2(record, cases, expected)


def test_v1_remains_supported_and_rejects_execution_identity() -> None:
    _, cases, expected = load_hidden_assets()
    record = _v1_record(cases, expected)
    result = judge(jsonio.dumps_canonical(record), cases, expected)
    assert result.outcome == "PASS"
    assert result.schema_version == 1
    assert result.judge_version == JUDGE_VERSION == 2
    noncanonical = judge(jsonio.dumps_canonical(record) + b"\n", cases, expected)
    assert noncanonical.outcome == "PASS"
    with pytest.raises(OutcomeRecordError):
        judge(
            jsonio.dumps_canonical(record),
            cases,
            expected,
            run_nonce=RUN_NONCE,
        )
    with pytest.raises(OutcomeRecordError):
        judge(
            jsonio.dumps_canonical(record),
            cases,
            expected,
            runner_sha256=RUNNER_SHA256,
        )


def test_verify_manifest_accepts_real_assets_and_load_uses_it() -> None:
    verify_manifest()
    manifest, cases, expected = load_hidden_assets()
    assert manifest["frozen"] is True
    assert len(_rows(cases, "cases")) == len(_rows(expected, "results")) == 142


def _copy_hidden_assets(directory: Path) -> None:
    directory.mkdir(exist_ok=True)
    for name in (
        "manifest.json",
        "acceptance_cases.json",
        "expected_results.json",
    ):
        shutil.copyfile(ASSET_DIR / name, directory / name)


@pytest.mark.parametrize(
    "name",
    ["manifest.json", "acceptance_cases.json", "expected_results.json"],
)
def test_verify_manifest_rejects_modified_file(tmp_path: Path, name: str) -> None:
    directory = tmp_path / name.removesuffix(".json")
    _copy_hidden_assets(directory)
    target = directory / name
    modified = bytearray(target.read_bytes())
    modified[len(modified) // 2] ^= 1
    target.write_bytes(bytes(modified))
    with pytest.raises(AssetIntegrityError):
        verify_manifest(directory)
    with pytest.raises(AssetIntegrityError):
        load_hidden_assets(directory)


def test_verify_manifest_rejects_unfrozen_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _copy_hidden_assets(tmp_path)
    manifest_path = tmp_path / "manifest.json"
    manifest = _obj(jsonio.loads_strict(manifest_path.read_bytes()))
    manifest["frozen"] = False
    manifest["frozen_date"] = None
    raw = jsonio.dumps_pretty(manifest)
    manifest_path.write_bytes(raw)
    monkeypatch.setattr(
        "model_benchmarks.b1_judge.B1_R1_MANIFEST_SHA256",
        jsonio.sha256_hex(raw),
    )
    with pytest.raises(AssetIntegrityError):
        verify_manifest(tmp_path)


def test_verify_assignment_accepts_real_file_and_rejects_copy(
    tmp_path: Path,
) -> None:
    verify_assignment()
    assignment = ASSET_DIR.parent / "assignment.md"
    modified = tmp_path / "assignment.md"
    raw = bytearray(assignment.read_bytes())
    raw[len(raw) // 2] ^= 1
    modified.write_bytes(bytes(raw))
    with pytest.raises(AssetIntegrityError):
        verify_assignment(modified)


def test_pinned_constants_match_approved_values() -> None:
    assert B1_R1_MANIFEST_SHA256 == (
        "118cb62564ccfdcf3a409a5b51502a162454b37f094dda3f4b93a7c44f86557b"
    )
    assert B1_R1_ASSIGNMENT_SHA256 == (
        "190d73a032ca6b7ac1dde58b8a64b1c979352c81348461a62088e7c9b75a5790"
    )
    assert JUDGE_VERSION == 2
