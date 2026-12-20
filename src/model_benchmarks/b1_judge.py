"""Host-side B1 outcome-set validation and judgment (M3 judge, M5 v2).

The judge is a pure, deterministic function of inert JSON records and the
frozen hidden documents.  It never executes candidate code and never reads
the filesystem during judgment.  ``load_hidden_assets`` and the integrity
helpers are the only filesystem entry points.

Outcome-set v1 keeps the M3 behaviour, including its canonical-pretty cases
hash.  Outcome-set v2 follows docs/b1-acceptance.md §11.2-§11.3: canonical
bytes, run nonce, runner hash, raw-cases hash and execution-failure kinds.
For v2 the caller supplies the raw bytes of ``acceptance_cases.json`` as
``cases_raw``; the judge requires them and hashes exactly those bytes.  This
keeps the judge independent of the filesystem and makes the hash input
explicit.
"""

import math
import re
import struct
from collections import Counter
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Literal, cast

from model_benchmarks import jsonio

type JSONObject = dict[str, jsonio.JSONValue]
type Verdict = Literal["PASS", "FAIL", "UNEXECUTED"]
type Aggregate = Literal["PASS", "FAIL", "NOT_EVALUATED"]

JUDGE_VERSION = 2
B1_R1_MANIFEST_SHA256 = (
    "118cb62564ccfdcf3a409a5b51502a162454b37f094dda3f4b93a7c44f86557b"
)
B1_R1_ASSIGNMENT_SHA256 = (
    "190d73a032ca6b7ac1dde58b8a64b1c979352c81348461a62088e7c9b75a5790"
)

_REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
ASSET_DIR = _REPOSITORY_ROOT / "benchmarks" / "b1" / "r1" / "hidden"
ASSIGNMENT_PATH = _REPOSITORY_ROOT / "benchmarks" / "b1" / "r1" / "assignment.md"

_HEX32 = re.compile(r"[0-9a-f]{32}")
_HEX64 = re.compile(r"[0-9a-f]{64}")


class Reason(StrEnum):
    MISSING_OUTCOME = "MISSING_OUTCOME"
    NOT_RUN = "NOT_RUN"
    TIMEOUT = "TIMEOUT"
    CRASH = "CRASH"
    PROTOCOL_VIOLATION = "PROTOCOL_VIOLATION"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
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


class AssetIntegrityError(ValueError):
    """A frozen asset is missing, modified or internally inconsistent."""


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
    schema_version: int
    judge_version: int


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


def _elapsed_ms(value: object) -> int:
    elapsed = _integer(value)
    if not 0 <= elapsed <= 2000:
        raise ValueError("elapsed_ms out of range")
    return elapsed


def _reject_json_floats(value: object) -> None:
    if type(value) is float:
        raise ValueError("JSON floats are forbidden")
    if isinstance(value, dict):
        for child in value.values():
            _reject_json_floats(child)
    elif isinstance(value, list):
        for child in value:
            _reject_json_floats(child)


def verify_manifest(asset_dir: str | Path = ASSET_DIR) -> None:
    """Verify the frozen manifest pin and both hidden-file entries (§11.4)."""
    root = Path(asset_dir)
    try:
        raw = (root / "manifest.json").read_bytes()
    except OSError as exc:
        raise AssetIntegrityError("cannot read hidden manifest") from exc
    if jsonio.sha256_hex(raw) != B1_R1_MANIFEST_SHA256:
        raise AssetIntegrityError("hidden manifest hash mismatch")
    try:
        manifest = _obj(jsonio.loads_strict(raw))
        if manifest.get("frozen") is not True:
            raise AssetIntegrityError("hidden manifest is not frozen")
        for entry in _rows(manifest, "files"):
            _fields(entry, "name sha256 bytes")
            name = _text(entry["name"])
            contents = (root / name).read_bytes()
            if _integer(entry["bytes"]) != len(contents):
                raise AssetIntegrityError("hidden file size mismatch")
            if _text(entry["sha256"]) != jsonio.sha256_hex(contents):
                raise AssetIntegrityError("hidden file hash mismatch")
    except AssetIntegrityError:
        raise
    except (
        ValueError,
        TypeError,
        ArithmeticError,
        KeyError,
        OSError,
        RecursionError,
    ) as exc:
        raise AssetIntegrityError("invalid hidden manifest") from exc


def load_hidden_assets(
    asset_dir: str | Path = ASSET_DIR,
) -> tuple[JSONObject, JSONObject, JSONObject]:
    """Verify integrity, then read fresh strict-JSON hidden documents."""
    root = Path(asset_dir)
    verify_manifest(root)
    return (
        _obj(jsonio.loads_strict((root / "manifest.json").read_bytes())),
        _obj(jsonio.loads_strict((root / "acceptance_cases.json").read_bytes())),
        _obj(jsonio.loads_strict((root / "expected_results.json").read_bytes())),
    )


def verify_assignment(path: str | Path = ASSIGNMENT_PATH) -> None:
    """Verify the raw public-assignment bytes against the r1 pin (§11.9)."""
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise AssetIntegrityError("cannot read public assignment") from exc
    if jsonio.sha256_hex(raw) != B1_R1_ASSIGNMENT_SHA256:
        raise AssetIntegrityError("public assignment hash mismatch")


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


def _validate_v2_outcome(item: JSONObject) -> None:
    kind = item.get("kind")
    if kind == "return":
        _fields(item, "case_id kind value_type float_hex type_name elapsed_ms")
        _elapsed_ms(item["elapsed_ms"])
        if len(_text(item["type_name"])) > 200:
            raise ValueError("type name too long")
        if item["value_type"] == "float":
            _hex(item["float_hex"])
        elif item["value_type"] != "other" or item["float_hex"] is not None:
            raise ValueError("inconsistent return fields")
    elif kind == "raise":
        _fields(
            item,
            "case_id kind exception_type is_value_error is_overflow_error elapsed_ms",
        )
        _elapsed_ms(item["elapsed_ms"])
        if len(_text(item["exception_type"])) > 200:
            raise ValueError("exception name too long")
        if any(
            type(item[k]) is not bool for k in ("is_value_error", "is_overflow_error")
        ):
            raise ValueError("exception flags must be booleans")
    elif kind == "timeout":
        _fields(item, "case_id kind phase")
        if _text(item["phase"]) not in ("load", "call"):
            raise ValueError("unknown timeout phase")
    elif kind == "crash":
        _fields(item, "case_id kind phase cause exception_type")
        if _text(item["phase"]) not in ("load", "call"):
            raise ValueError("unknown crash phase")
        if _text(item["cause"]) not in (
            "load_error",
            "child_exited",
            "respawn_limit",
        ):
            raise ValueError("unknown crash cause")
        if (
            item["exception_type"] is not None
            and len(_text(item["exception_type"])) > 200
        ):
            raise ValueError("exception name too long")
    elif kind == "protocol_violation":
        _fields(item, "case_id kind phase cause")
        if _text(item["phase"]) not in ("load", "call"):
            raise ValueError("unknown protocol-violation phase")
        if _text(item["cause"]) not in (
            "bad_header",
            "oversize",
            "bad_json",
            "bad_fields",
            "unexpected_kind",
            "extra_frame",
        ):
            raise ValueError("unknown protocol-violation cause")
    elif kind == "not_executed_budget":
        _fields(item, "case_id kind")
    else:
        raise ValueError("unknown outcome kind")


def _validate_record_v2(
    record: JSONObject,
    cases: JSONObject,
    *,
    run_nonce: str | None,
    runner_sha256: str | None,
    cases_raw: bytes | None,
) -> dict[str, JSONObject]:
    _fields(
        record,
        "record_type schema_version benchmark_id revision cases_sha256 "
        "run_nonce runner_sha256 runner diagnostics outcomes",
    )
    for key, target in (
        ("record_type", "b1_outcome_set"),
        ("schema_version", 2),
        ("benchmark_id", "b1"),
        ("revision", 1),
    ):
        if type(record[key]) is not type(target) or record[key] != target:
            raise ValueError("wrong record identity")
    if type(run_nonce) is not str or _HEX32.fullmatch(run_nonce) is None:
        raise ValueError("invalid run nonce argument")
    if type(runner_sha256) is not str or _HEX64.fullmatch(runner_sha256) is None:
        raise ValueError("invalid runner hash argument")
    if record["run_nonce"] != run_nonce:
        raise ValueError("run nonce mismatch")
    if record["runner_sha256"] != runner_sha256:
        raise ValueError("runner hash mismatch")
    if type(cases_raw) is not bytes:
        raise ValueError("v2 judging requires raw acceptance-cases bytes")
    if record["cases_sha256"] != jsonio.sha256_hex(cases_raw):
        raise ValueError("cases hash mismatch")
    if _obj(jsonio.loads_strict(cases_raw)) != cases:
        raise ValueError("cases document mismatch")
    _reject_json_floats(record)

    runner = _obj(record["runner"])
    _fields(runner, "dumpable_cleared subreaper_set spawns budget_exhausted elapsed_ms")
    if runner["dumpable_cleared"] is not True:
        raise ValueError("runner is dumpable")
    if runner["subreaper_set"] is not True:
        raise ValueError("runner is not a subreaper")
    spawns = _integer(runner["spawns"])
    if not 1 <= spawns <= 32:
        raise ValueError("spawn count out of range")
    if type(runner["budget_exhausted"]) is not bool:
        raise ValueError("budget_exhausted must be boolean")
    if _integer(runner["elapsed_ms"]) < 0:
        raise ValueError("negative runner elapsed_ms")

    diagnostics = _obj(record["diagnostics"])
    _fields(diagnostics, "stderr_head stderr_bytes descendants_killed notes")
    if len(_text(diagnostics["stderr_head"])) > 2048:
        raise ValueError("stderr head too long")
    if _integer(diagnostics["stderr_bytes"]) < 0:
        raise ValueError("negative stderr byte count")
    if _integer(diagnostics["descendants_killed"]) < 0:
        raise ValueError("negative killed-descendant count")
    notes = _array(diagnostics["notes"])
    if len(notes) > 16:
        raise ValueError("too many diagnostic notes")
    for note in notes:
        if len(_text(note)) > 200:
            raise ValueError("diagnostic note too long")

    case_ids = [_text(case["case_id"]) for case in _rows(cases, "cases")]
    outcomes = _rows(record, "outcomes")
    if len(outcomes) != len(case_ids):
        raise ValueError("outcome count mismatch")
    indexed: dict[str, JSONObject] = {}
    for expected_id, item in zip(case_ids, outcomes, strict=True):
        if _text(item.get("case_id")) != expected_id:
            raise ValueError("case order, membership or uniqueness mismatch")
        _validate_v2_outcome(item)
        indexed[expected_id] = item
    return indexed


def _verdict(expected: JSONObject, actual: JSONObject | None) -> CaseVerdict:
    reason = Reason.OK
    d: int | None = None
    status: Verdict = "FAIL"
    if actual is None:
        reason, status = Reason.MISSING_OUTCOME, "UNEXECUTED"
    elif actual["kind"] == "not_run":
        reason, status = Reason.NOT_RUN, "UNEXECUTED"
    elif actual["kind"] == "timeout":
        reason = Reason.TIMEOUT
    elif actual["kind"] == "crash":
        reason = Reason.CRASH
    elif actual["kind"] == "protocol_violation":
        reason = Reason.PROTOCOL_VIOLATION
    elif actual["kind"] == "not_executed_budget":
        reason = Reason.BUDGET_EXHAUSTED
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


def _judge_result(
    verdicts: list[CaseVerdict], cases: JSONObject, schema_version: int
) -> JudgeResult:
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
    return JudgeResult(
        outcome,
        counts,
        per_class,
        tuple(verdicts),
        schema_version,
        JUDGE_VERSION,
    )


def judge(
    record: bytes | str | JSONObject,
    cases: JSONObject,
    expected: JSONObject,
    *,
    run_nonce: str | None = None,
    runner_sha256: str | None = None,
    cases_raw: bytes | None = None,
) -> JudgeResult:
    """Validate an inert outcome record and return deterministic verdicts.

    v1 accepts an object, string, or strict-JSON bytes, canonical or not, and
    hashes ``jsonio.dumps_pretty(cases)``.  v2 accepts only canonical bytes,
    requires ``run_nonce``, ``runner_sha256`` and ``cases_raw``, and validates
    every §11.2 field.  All inputs are left untouched.  Any validation failure
    raises :class:`OutcomeRecordError` without partial counts.
    """
    try:
        encoded = (
            record
            if isinstance(record, (bytes, str))
            else jsonio.dumps_canonical(record)
        )
        parsed = _obj(jsonio.loads_strict(encoded))
        version = parsed.get("schema_version")
        if type(version) is not int:
            raise ValueError("unknown schema version")
        if version == 1:
            if run_nonce is not None or runner_sha256 is not None:
                raise ValueError("v1 records take no execution identity")
            actual = _validate_record(parsed, cases)
        elif version == 2:
            if type(record) is not bytes:
                raise ValueError("v2 records must be bytes")
            if jsonio.dumps_canonical(parsed) != record:
                raise ValueError("v2 record is not canonical JSON")
            actual = _validate_record_v2(
                parsed,
                cases,
                run_nonce=run_nonce,
                runner_sha256=runner_sha256,
                cases_raw=cases_raw,
            )
        else:
            raise ValueError("unsupported schema version")
    except (ValueError, TypeError, ArithmeticError, RecursionError) as exc:
        raise OutcomeRecordError("invalid B1 outcome record") from exc
    verdicts = [
        _verdict(row, actual.get(_text(row["case_id"])))
        for row in _rows(expected, "results")
    ]
    return _judge_result(verdicts, cases, version)
