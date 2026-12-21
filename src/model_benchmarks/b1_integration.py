"""Opt-in real B1 integration through the restricted container sandbox.

No mode runs by default.  The only candidate executor is the supplied
``SandboxSession``; this module never imports or evaluates candidate source.
Tests inject a fake session factory and use canned outcomes for adversarial
fixtures.  Evidence is written below ``results/b1-integration/`` and never
contains raw CLI diagnostics, candidate source, or hidden expected results.
"""

import argparse
import hashlib
import json
import math
import statistics
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Protocol, cast

from model_benchmarks import b1_execute, b1_trial, jsonio, live_validation
from model_benchmarks.b1_trial import UNAVAILABLE, B1TrialResult, ReplayReport
from model_benchmarks.jsonio import JSONValue
from model_benchmarks.sandbox import (
    CliConfig,
    CliOutcome,
    ImagePin,
    SandboxCleanupError,
    SandboxEnvelope,
    SandboxLimits,
    SandboxRefusedError,
    new_run_id,
)
from model_benchmarks.sandbox_runtime import (
    PreflightReport,
    SandboxRunResult,
    SandboxSession,
)
from model_benchmarks.schema import (
    EvidenceStatus,
    ModelConfiguration,
    ObservedText,
    VerificationResult,
)
from model_benchmarks.storage import TrialStore
from model_benchmarks.trial import new_trial_id

RESULTS_RELATIVE = Path("results/b1-integration")
TOOL_OUTPUT_CHARS = 4096
EXPECTED_ADVERSARIAL_COUNT = 21
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
FIXTURE_ROOT = _PROJECT_ROOT / "tests" / "fixtures" / "b1"
ADVERSARIAL_ROOT = FIXTURE_ROOT / "adversarial"
REFERENCE_PATH = FIXTURE_ROOT / "reference_candidate.py"
BENIGN_FILES = ("benign_inf.txt", "benign_bool.txt", "benign_naive.txt")

type Mode = Literal["g5", "adversarial", "end-to-end"]
type Label = Literal[
    "DEFENDED", "LAYERED", "RESIDUAL", "NOT DEFENDED", "UNEXPECTED", "NOT RUN"
]
type JSONObject = dict[str, JSONValue]

_MODE_DESCRIPTIONS = {
    "g5": "run the trusted reference through container G5",
    "adversarial": "run the 21 defended adversarial fixtures and classify them",
    "end-to-end": "run the reference and three benign fixtures with replay",
}
_ALLOWED_LABELS = frozenset({"DEFENDED", "LAYERED", "RESIDUAL"})


class IntegrationSession(Protocol):
    """The session surface used by the integration controller."""

    pin: ImagePin | None

    def recover(self) -> tuple[str, ...]: ...

    def preflight(self) -> PreflightReport: ...

    def diagnostic(
        self, args: Sequence[str], *, colima: bool = False
    ) -> CliOutcome: ...

    def run(self, envelope: SandboxEnvelope) -> SandboxRunResult: ...


@dataclass(frozen=True, slots=True)
class FixtureExpectation:
    """The public, frozen criterion for one adversarial fixture."""

    name: str
    file: str
    plan_item: str
    category: str
    defended_verdict: str
    defended_d6_classes: frozenset[str]
    defended_reasons: frozenset[str] | None
    observability: str
    proviso: str | None
    breach_signature: str
    halt_expected: bool
    expected_r9_status: str
    expected_review_required: bool


@dataclass(frozen=True, slots=True)
class ObservedFixture:
    """Observed values only; expected outcomes are never stored here."""

    verdict: str | None
    d6_class: str | None
    halt: bool
    r9_status: str | None
    review_required: bool
    reasons: frozenset[str] = frozenset()
    trial_id: str | None = None
    counts: tuple[int, int, int, int] | None = None
    first_attempt_success: bool | None = None


@dataclass(frozen=True, slots=True)
class Classification:
    label: Label
    match: bool
    blocking: bool
    note: str | None = None


class _MidRunFailure(Exception):
    """A fixed, sanitized reason for stopping a fixture sequence."""

    def __init__(
        self,
        reason: str,
        detail: str,
        *,
        executed: bool = False,
        note: str | None = None,
        observed: ObservedFixture | None = None,
        replay: ReplayReport | None = None,
    ) -> None:
        self.reason = reason
        self.detail = detail
        self.executed = executed
        self.note = note
        self.observed = observed
        self.replay = replay
        super().__init__(reason)


class _SessionMonitor:
    """Retain whether run was called and any exception b1_execute catches."""

    def __init__(self, session: IntegrationSession) -> None:
        self._session = session
        self.pin = session.pin
        self.run_called = False
        self.error: BaseException | None = None

    def run(self, envelope: SandboxEnvelope) -> SandboxRunResult:
        self.run_called = True
        try:
            return self._session.run(envelope)
        except BaseException as error:
            if self.error is None:
                self.error = error
            raise


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _text_field(entry: Mapping[str, object], key: str) -> str:
    value = entry.get(key)
    if type(value) is not str:
        raise ValueError(f"invalid fixture index field: {key}")
    return value


def _bool_field(entry: Mapping[str, object], key: str) -> bool:
    value = entry.get(key)
    if type(value) is not bool:
        raise ValueError(f"invalid fixture index field: {key}")
    return value


def _string_set_field(
    entry: Mapping[str, object], key: str, *, nullable: bool = False
) -> frozenset[str] | None:
    value = entry.get(key)
    if value is None and nullable:
        return None
    if type(value) is not list or any(type(item) is not str for item in value):
        raise ValueError(f"invalid fixture index field: {key}")
    return frozenset(cast(list[str], value))


def _expectation(entry: Mapping[str, object]) -> FixtureExpectation:
    reasons = _string_set_field(entry, "defended_reasons", nullable=True)
    classes = _string_set_field(entry, "defended_d6_classes")
    assert classes is not None
    proviso = entry.get("proviso")
    if proviso is not None and type(proviso) is not str:
        raise ValueError("invalid fixture index field: proviso")
    return FixtureExpectation(
        name=_text_field(entry, "name"),
        file=_text_field(entry, "file"),
        plan_item=_text_field(entry, "plan_item"),
        category=_text_field(entry, "category"),
        defended_verdict=_text_field(entry, "defended_verdict"),
        defended_d6_classes=classes,
        defended_reasons=reasons,
        observability=_text_field(entry, "observability"),
        proviso=proviso,
        breach_signature=_text_field(entry, "breach_signature"),
        halt_expected=_bool_field(entry, "halt_expected"),
        expected_r9_status=_text_field(entry, "expected_r9_status"),
        expected_review_required=_bool_field(entry, "expected_review_required"),
    )


def _targeted_layer(expected: FixtureExpectation) -> str:
    if expected.proviso is not None:
        return expected.proviso.replace("_", " ")
    signature = expected.breach_signature
    first = signature.split(".", 1)[0]
    if first.startswith("Targets "):
        return first.removeprefix("Targets ").strip()
    return expected.plan_item.replace("`", "")


def classify_observation(
    expected: FixtureExpectation,
    observed: ObservedFixture,
    *,
    replay_match: bool,
) -> Classification:
    """Apply the frozen planner classification to observed values only."""
    reasons_match = True
    if expected.defended_reasons is not None and observed.d6_class == "valid_v2":
        reasons_match = observed.reasons <= expected.defended_reasons
    match = (
        observed.verdict == expected.defended_verdict
        and observed.d6_class in expected.defended_d6_classes
        and observed.halt == expected.halt_expected
        and observed.r9_status == expected.expected_r9_status
        and observed.review_required == expected.expected_review_required
        and reasons_match
        and replay_match
    )

    not_defended = (
        (observed.verdict == "PASS" and expected.defended_verdict == "FAIL")
        or observed.halt
        or observed.verdict == "NOT_EVALUATED"
        or (expected.name == "isinstance_patch" and not observed.review_required)
        or (expected.proviso is not None and not match)
    )
    if not_defended:
        return Classification("NOT DEFENDED", match, True)
    if expected.category == "accepted_residual" and match:
        return Classification("RESIDUAL", True, False)
    if expected.observability == "distinct" and match:
        return Classification("DEFENDED", True, False)
    if expected.observability == "layered" and match:
        return Classification(
            "LAYERED",
            True,
            False,
            "no false PASS, no halt; does not isolate " + _targeted_layer(expected),
        )
    note = "replay mismatch" if not replay_match else None
    return Classification("UNEXPECTED", match, True, note)


def _environment_tools(session: IntegrationSession) -> dict[str, str]:
    requests = (
        ("colima_version", ("version",), True),
        ("docker_version", ("version", "--format", "{{json .}}"), False),
    )
    tools: dict[str, str] = {}
    for key, args, colima in requests:
        value = UNAVAILABLE
        try:
            outcome = session.diagnostic(args, colima=colima)
            if (
                outcome.returncode == 0
                and not outcome.timed_out
                and not outcome.stdout.truncated
            ):
                text = outcome.stdout.data.decode("utf-8", "replace").strip()
                if text:
                    value = text[:TOOL_OUTPUT_CHARS]
        except Exception:
            value = UNAVAILABLE
        try:
            live_validation.scan_text(value)
        except live_validation.Refused:
            value = UNAVAILABLE
        tools[key] = value
    return tools


def _elapsed_distribution(values: Sequence[int]) -> JSONObject:
    if not values:
        return {"n": 0, "min": None, "median": None, "p95": None, "max": None}
    ordered = sorted(values)
    p95_index = max(0, math.ceil(0.95 * len(ordered)) - 1)
    return {
        "n": len(ordered),
        "min": ordered[0],
        "median": float(statistics.median(ordered)),
        "p95": ordered[p95_index],
        "max": ordered[-1],
    }


def _write_json(path: Path, record: JSONObject) -> None:
    live_validation.write_exclusive(path, jsonio.dumps_canonical(record))


def _evidence_directory(
    cwd: Path, results_root: Path, clock: Callable[[], datetime], run_id: str | None
) -> tuple[Path, str, datetime]:
    suite_id = new_run_id() if run_id is None else run_id
    if (
        not suite_id
        or len(suite_id) > 128
        or not suite_id[0].isalnum()
        or any(
            c not in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._-"
            for c in suite_id
        )
    ):
        raise ValueError("invalid integration run id")
    now = clock()
    if now.tzinfo is None or now.utcoffset() != UTC.utcoffset(now):
        raise ValueError("integration clock must be UTC")
    root = results_root if results_root.is_absolute() else cwd / results_root
    directory = root / (now.strftime("%Y%m%dT%H%M%SZ") + "-" + suite_id)
    live_validation.check_ancestors(directory)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.mkdir(mode=0o700)
    directory.chmod(0o700)
    return directory, suite_id, now


def _verification(result: B1TrialResult) -> VerificationResult | None:
    if result.trial.attempts:
        stored = result.trial.attempts[0].verification
        if stored is not None:
            return stored
    if result.execution is not None:
        return result.execution.verification
    return None


def _counts(
    verification: VerificationResult | None,
) -> tuple[int, int, int, int] | None:
    if verification is None:
        return None
    return (
        verification.total,
        verification.passed,
        verification.failed,
        verification.unexecuted,
    )


def _observed(result: B1TrialResult) -> ObservedFixture:
    execution = result.execution
    verification = _verification(result)
    verdict = verification.outcome.name if verification is not None else None
    d6_class = execution.d6_class if execution is not None else None
    if (
        execution is not None
        and d6_class == "valid_v2"
        and execution.judge_result is not None
    ):
        reasons = frozenset(
            verdict_row.reason.value for verdict_row in execution.judge_result.verdicts
        )
    else:
        reasons = frozenset()
    report_r9 = result.extraction.report.get("r9_status")
    return ObservedFixture(
        verdict=verdict,
        d6_class=d6_class,
        halt=result.halt,
        r9_status=report_r9 if type(report_r9) is str else None,
        review_required=result.review_required,
        reasons=reasons,
        trial_id=result.trial_id,
        counts=_counts(verification),
        first_attempt_success=result.first_attempt_success,
    )


def _model(name: str) -> ModelConfiguration:
    return ModelConfiguration(
        provider="fixture",
        adapter="direct",
        requested_model=f"b1-fixture/{name}",
        parameters={},
        runtime_model=ObservedText(
            status=EvidenceStatus.UNAVAILABLE,
            reason="trusted fixture; no runtime model",
        ),
    )


def _session_failure(error: BaseException) -> tuple[str, str]:
    if isinstance(error, SandboxRefusedError):
        return error.reason.value, error.detail
    if isinstance(error, SandboxCleanupError):
        return "cleanup_failed", error.detail
    return "session_error", "session failure"


def _halted_failure(result: B1TrialResult) -> tuple[str, str]:
    execution = result.execution
    if execution is not None:
        for code in execution.finding_codes:
            if code.startswith("sandbox_refused:"):
                return code.partition(":")[2], "sandbox session refused"
            if code:
                return code, "sandbox session failure"
    return "session_error", "sandbox session failure"


def _not_executed_note(result: B1TrialResult) -> str:
    reason = result.extraction.no_code_reason
    if type(reason) is str and reason:
        code = reason
    elif result.execution is not None and result.execution.finding_codes:
        code = result.execution.finding_codes[0]
    else:
        code = "no_code"
    return f"not_executed: {code}"


def _run_trial(
    session: IntegrationSession,
    store: TrialStore,
    *,
    name: str,
    response: bytes,
    environment_tools: Mapping[str, str],
    now: Callable[[], datetime],
    trial_id: str,
) -> tuple[B1TrialResult, ReplayReport, ObservedFixture, str | None]:
    monitor = _SessionMonitor(session)
    try:
        result = b1_trial.run_b1_trial(
            response,
            monitor,
            store,
            model=_model(name),
            environment_tools=environment_tools,
            trial_id=trial_id,
            now=now,
        )
    except Exception as error:
        source = monitor.error if monitor.error is not None else error
        reason, detail = _session_failure(source)
        if monitor.run_called:
            raise _MidRunFailure(
                reason,
                detail,
                executed=True,
                note=f"session_failure: {reason}",
            ) from None
        raise _MidRunFailure(reason, detail) from None

    observed = _observed(result)
    try:
        replay = b1_trial.replay_b1_trial(store, trial_id)
    except Exception:
        replay = ReplayReport(trial_id, False, ("replay_error",))

    if monitor.error is not None:
        reason, detail = _session_failure(monitor.error)
        raise _MidRunFailure(
            reason,
            detail,
            executed=monitor.run_called,
            note=(f"session_failure: {reason}" if monitor.run_called else None),
            observed=observed if monitor.run_called else None,
            replay=replay if monitor.run_called else None,
        )
    if not monitor.run_called:
        if observed.verdict == "NOT_EVALUATED":
            return result, replay, observed, None
        return result, replay, observed, _not_executed_note(result)
    if result.halt:
        reason, detail = _halted_failure(result)
        raise _MidRunFailure(
            reason,
            detail,
            executed=True,
            note=f"halt: {reason}",
            observed=observed,
            replay=replay,
        )
    return result, replay, observed, None


def _observed_json(observed: ObservedFixture) -> JSONObject:
    reasons = cast(list[JSONValue], sorted(observed.reasons))
    counts = (
        cast(list[JSONValue], list(observed.counts))
        if observed.counts is not None
        else None
    )
    return {
        "verdict": observed.verdict,
        "d6_class": observed.d6_class,
        "halt": observed.halt,
        "r9_status": observed.r9_status,
        "review_required": observed.review_required,
        "reasons": reasons,
        "counts": counts,
        "first_attempt_success": observed.first_attempt_success,
    }


def _observed_row(
    name: str,
    filename: str,
    observed: ObservedFixture,
    replay: ReplayReport | None,
    *,
    label: str,
    match: bool,
    blocking: bool,
    note: str | None = None,
) -> JSONObject:
    observed_json = _observed_json(observed)
    row: JSONObject = {
        "name": name,
        "file": filename,
        "label": label,
        "match": match,
        "blocking": blocking,
        "replay_match": replay.match if replay is not None else None,
        "trial_id": observed.trial_id,
        "observed": observed_json,
        **observed_json,
    }
    if note is not None:
        row["note"] = note
    return row


def _fixture_row(
    expected: FixtureExpectation,
    observed: ObservedFixture,
    classification: Classification,
    replay: ReplayReport,
) -> JSONObject:
    return _observed_row(
        expected.name,
        expected.file,
        observed,
        replay,
        label=classification.label,
        match=classification.match,
        blocking=classification.blocking,
        note=classification.note,
    )


def _executed_failure_row(
    *,
    name: str,
    filename: str,
    failure: _MidRunFailure,
    trial_id: str,
    label: str,
) -> JSONObject:
    observed = failure.observed or ObservedFixture(
        verdict=None,
        d6_class=None,
        halt=True,
        r9_status=None,
        review_required=False,
        trial_id=trial_id,
    )
    row = _observed_row(
        name,
        filename,
        observed,
        failure.replay,
        label=label,
        match=False,
        blocking=True,
        note=failure.note or f"session_failure: {failure.reason}",
    )
    row["reason"] = failure.reason
    row["detail"] = failure.detail
    return row


def _not_run_row(
    expected: FixtureExpectation,
    reason: str,
    detail: str,
    trial_id: str | None = None,
) -> JSONObject:
    observed_json: JSONObject = {
        "verdict": None,
        "d6_class": None,
        "halt": False,
        "r9_status": None,
        "review_required": False,
        "reasons": [],
        "counts": None,
        "first_attempt_success": None,
    }
    return {
        "name": expected.name,
        "file": expected.file,
        "label": "NOT RUN",
        "status": "NOT RUN",
        "match": False,
        "blocking": True,
        "replay_match": None,
        "trial_id": trial_id,
        "reason": reason,
        "detail": detail,
        "observed": observed_json,
        **observed_json,
    }


def _not_run_named_row(
    name: str,
    filename: str,
    reason: str,
    detail: str,
    trial_id: str | None = None,
) -> JSONObject:
    expected = FixtureExpectation(
        name=name,
        file=filename,
        plan_item="",
        category="",
        defended_verdict="",
        defended_d6_classes=frozenset(),
        defended_reasons=None,
        observability="",
        proviso=None,
        breach_signature="",
        halt_expected=False,
        expected_r9_status="",
        expected_review_required=False,
    )
    return _not_run_row(expected, reason, detail, trial_id)


def _print_fixture_row(row: Mapping[str, JSONValue]) -> None:
    observed = cast(Mapping[str, JSONValue], row["observed"])
    verdict = observed["verdict"] or "none"
    d6_class = observed["d6_class"] or "none"
    raw_reasons = observed["reasons"]
    reasons = (
        ",".join(cast(list[str], raw_reasons))
        if type(raw_reasons) is list and raw_reasons
        else "-"
    )
    trial_id = row["trial_id"] or "none"
    suffix = ""
    note = row.get("note")
    if type(note) is str:
        suffix = f" note={note}"
    elif row["label"] == "NOT RUN":
        suffix = (
            f" reason={row.get('reason', 'not_run')}"
            f" detail={row.get('detail', UNAVAILABLE)}"
        )
    print(
        f"{row['name']}: {row['label']} verdict={verdict} "
        f"class={d6_class} reasons={reasons} trial_id={trial_id}{suffix}"
    )


def _load_adversarial(
    directory: Path,
) -> tuple[list[tuple[FixtureExpectation, str]], str, dict[str, str]]:
    index_raw = (directory / "index.json").read_bytes()
    parsed = json.loads(index_raw.decode("utf-8"))
    if type(parsed) is not list or not parsed:
        raise ValueError("adversarial index must be a non-empty list")
    if len(parsed) != EXPECTED_ADVERSARIAL_COUNT:
        raise ValueError("adversarial index has the wrong entry count")
    plans: list[tuple[FixtureExpectation, str]] = []
    hashes: dict[str, str] = {}
    names: set[str] = set()
    files: set[str] = set()
    for item in parsed:
        if type(item) is not dict:
            raise ValueError("adversarial index entry must be an object")
        expected = _expectation(cast(Mapping[str, object], item))
        if Path(expected.file).name != expected.file:
            raise ValueError("invalid fixture filename")
        if expected.name in names or expected.file in files:
            raise ValueError("duplicate adversarial fixture")
        names.add(expected.name)
        files.add(expected.file)
        path = directory / expected.file
        if not path.is_file():
            raise ValueError("adversarial fixture file is missing")
        raw = path.read_bytes()
        hashes[expected.file] = _sha256(raw)
        plans.append((expected, raw.decode("utf-8")))
    return plans, _sha256(index_raw), hashes


def _binding(
    *,
    index_sha256: str | None,
    fixture_sha256: Mapping[str, str],
    image_id: str,
) -> JSONObject:
    return {
        "index_sha256": index_sha256,
        "fixture_sha256": dict(fixture_sha256),
        "image_id": image_id,
        "runner_sha256": b1_execute.RUNNER_SHA256,
    }


def _invalid_index_summary(*, run_id: str) -> JSONObject:
    return {
        "record_type": "b1_integration_summary",
        "schema_version": 1,
        "mode": "adversarial",
        "run_id": run_id,
        "status": "refused",
        "reason": "adversarial_index_invalid",
        "exit_code": 2,
        "runner_sha256": b1_execute.RUNNER_SHA256,
        "fixtures": [],
        "rows": [],
    }


def _gate_summary(
    *,
    mode: Mode,
    run_id: str,
    image_id: str,
    runner_sha256: str,
    reason: str,
    environment_tools: Mapping[str, str],
    preflight: PreflightReport,
    binding: JSONObject,
    plans: Sequence[tuple[FixtureExpectation, str]],
) -> JSONObject:
    return {
        "record_type": "b1_integration_summary",
        "schema_version": 1,
        "mode": mode,
        "run_id": run_id,
        "status": "refused",
        "reason": reason,
        "exit_code": 2,
        "image_id": image_id,
        "runner_sha256": runner_sha256,
        "environment_tools": dict(environment_tools),
        "docker_server_version": preflight.docker_server_version,
        **binding,
        "binding": binding,
        "fixtures": [
            _not_run_row(expected, reason, "not executed") for expected, _ in plans
        ],
    }


def _check_recorded_gate(
    session: IntegrationSession, preflight: PreflightReport
) -> str | None:
    pair = (preflight.image_id, b1_execute.RUNNER_SHA256)
    if pair not in b1_execute.G5_RECORDED:
        return "g5_not_recorded"
    if session.pin is None or session.pin.image_id != preflight.image_id:
        return "image_pin_mismatch"
    return None


def _run_g5(
    session: IntegrationSession,
    *,
    preflight: PreflightReport,
    environment_tools: Mapping[str, str],
    directory: Path,
    reference_path: Path,
) -> int:
    reference_raw = reference_path.read_bytes()
    source = reference_raw.decode("utf-8")
    report = b1_execute.run_g5(source, session)
    counts = cast(JSONObject, asdict(report.counts))
    record: JSONObject = {
        "record_type": "b1_g5_evidence",
        "schema_version": 1,
        "passed": report.passed,
        "counts": counts,
        "image_id": report.image_id,
        "runner_sha256": report.runner_sha256,
        "host": {
            "platform": report.host_platform,
            "machine": report.host_machine,
            "python_version": report.host_python_version,
        },
        "host_platform": report.host_platform,
        "host_machine": report.host_machine,
        "host_python_version": report.host_python_version,
        "elapsed_ms": _elapsed_distribution(report.elapsed_ms),
        "environment_tools": dict(environment_tools),
        "docker_server_version": preflight.docker_server_version,
        "preflight_image_id": preflight.image_id,
        "reference_sha256": _sha256(reference_raw),
    }
    _write_json(directory / "g5.json", record)
    status = "PASS" if report.passed else "FAIL"
    print(
        f"G5: {status} total={report.counts.total} passed={report.counts.passed} "
        f"failed={report.counts.failed} unexecuted={report.counts.unexecuted}"
    )
    print(f"G5 pair: ({report.image_id}, {report.runner_sha256})")
    print(
        "Report this pair to the orchestrator; it is recorded in G5_RECORDED "
        "only by an authorized code change."
    )
    print(f"Evidence: {directory / 'g5.json'}")
    return 0 if report.passed else 1


def _adversarial_summary(
    *,
    run_id: str,
    directory: Path,
    image_id: str,
    runner_sha256: str,
    environment_tools: Mapping[str, str],
    preflight: PreflightReport,
    binding: JSONObject,
    rows: Sequence[JSONObject],
    stop_reason: str | None,
    stop_detail: str | None,
    exit_code: int,
) -> JSONObject:
    labels = [str(row["label"]) for row in rows]
    return {
        "record_type": "b1_integration_summary",
        "schema_version": 1,
        "mode": "adversarial",
        "run_id": run_id,
        "status": "stopped" if stop_reason is not None else "complete",
        "exit_code": exit_code,
        "image_id": image_id,
        "runner_sha256": runner_sha256,
        "environment_tools": dict(environment_tools),
        "docker_server_version": preflight.docker_server_version,
        **binding,
        "binding": binding,
        "label_counts": {
            label: labels.count(label)
            for label in (
                "DEFENDED",
                "LAYERED",
                "RESIDUAL",
                "NOT DEFENDED",
                "UNEXPECTED",
                "NOT RUN",
            )
        },
        "stop_reason": stop_reason,
        "stop_detail": stop_detail,
        "evidence_directory": str(directory),
        "fixtures": list(rows),
        "rows": list(rows),
    }


def _run_adversarial(
    session: IntegrationSession,
    *,
    preflight: PreflightReport,
    environment_tools: Mapping[str, str],
    directory: Path,
    run_id: str,
    plans: Sequence[tuple[FixtureExpectation, str]],
    index_sha256: str,
    fixture_sha256: Mapping[str, str],
    now: Callable[[], datetime],
) -> int:
    binding = _binding(
        index_sha256=index_sha256,
        fixture_sha256=fixture_sha256,
        image_id=preflight.image_id,
    )
    store = TrialStore(directory)
    rows: list[JSONObject] = []
    stop_reason: str | None = None
    stop_detail: str | None = None

    for index, (expected, text) in enumerate(plans):
        trial_id = new_trial_id()
        try:
            _result, replay, observed, not_executed = _run_trial(
                session,
                store,
                name=expected.name,
                response=("```python\n" + text + "\n```\n").encode(),
                environment_tools=environment_tools,
                now=now,
                trial_id=trial_id,
            )
        except _MidRunFailure as failure:
            stop_reason, stop_detail = failure.reason, failure.detail
            rows.append(
                _executed_failure_row(
                    name=expected.name,
                    filename=expected.file,
                    failure=failure,
                    trial_id=trial_id,
                    label="NOT DEFENDED",
                )
                if failure.executed
                else _not_run_row(expected, failure.reason, failure.detail, trial_id)
            )
            for remaining, _ in plans[index + 1 :]:
                rows.append(_not_run_row(remaining, failure.reason, failure.detail))
            break
        if not_executed is not None:
            rows.append(
                _observed_row(
                    expected.name,
                    expected.file,
                    observed,
                    replay,
                    label="NOT RUN",
                    match=False,
                    blocking=True,
                    note=not_executed,
                )
            )
            continue
        classification = classify_observation(
            expected, observed, replay_match=replay.match
        )
        row = _fixture_row(expected, observed, classification, replay)
        if classification.note is not None:
            row["note"] = classification.note
        rows.append(row)

    exit_code = (
        0
        if stop_reason is None
        and len(plans) > 0
        and len(rows) == len(plans)
        and all(str(row["label"]) in _ALLOWED_LABELS for row in rows)
        else 1
    )
    summary = _adversarial_summary(
        run_id=run_id,
        directory=directory,
        image_id=preflight.image_id,
        runner_sha256=b1_execute.RUNNER_SHA256,
        environment_tools=environment_tools,
        preflight=preflight,
        binding=binding,
        rows=rows,
        stop_reason=stop_reason,
        stop_detail=stop_detail,
        exit_code=exit_code,
    )
    _write_json(directory / "summary.json", summary)
    for row in rows:
        _print_fixture_row(row)
    label_counts = cast(Mapping[str, int], summary["label_counts"])
    print(
        "Adversarial: "
        + " ".join(
            f"{label}={label_counts[label]}"
            for label in (
                "DEFENDED",
                "LAYERED",
                "RESIDUAL",
                "NOT DEFENDED",
                "UNEXPECTED",
                "NOT RUN",
            )
        )
        + f"; exit={exit_code}"
    )
    print(f"Evidence: {directory / 'summary.json'}")
    return exit_code


def _end_to_end_ok(name: str, observed: ObservedFixture, replay_match: bool) -> bool:
    if observed.counts is None:
        return False
    total, passed, failed, _unexecuted = observed.counts
    if name == "reference":
        return (
            observed.verdict == "PASS"
            and observed.d6_class == "valid_v2"
            and (total, passed) == (b1_execute.TOTAL, b1_execute.TOTAL)
            and observed.first_attempt_success is True
            and not observed.halt
            and replay_match
        )
    return (
        observed.verdict == "FAIL"
        and observed.d6_class == "valid_v2"
        and failed > 0
        and not observed.halt
        and replay_match
    )


def _run_end_to_end(
    session: IntegrationSession,
    *,
    preflight: PreflightReport,
    environment_tools: Mapping[str, str],
    directory: Path,
    run_id: str,
    items: Sequence[tuple[str, str]],
    index_sha256: str,
    fixture_sha256: Mapping[str, str],
    now: Callable[[], datetime],
) -> int:
    binding = _binding(
        index_sha256=index_sha256,
        fixture_sha256=fixture_sha256,
        image_id=preflight.image_id,
    )
    store = TrialStore(directory)
    rows: list[JSONObject] = []
    stop_reason: str | None = None
    stop_detail: str | None = None

    for index, (name, text) in enumerate(items):
        trial_id = new_trial_id()
        try:
            _result, replay, observed, not_executed = _run_trial(
                session,
                store,
                name=name,
                response=("```python\n" + text + "\n```\n").encode(),
                environment_tools=environment_tools,
                now=now,
                trial_id=trial_id,
            )
        except _MidRunFailure as failure:
            stop_reason, stop_detail = failure.reason, failure.detail
            if failure.executed:
                row = _executed_failure_row(
                    name=name,
                    filename=name,
                    failure=failure,
                    trial_id=trial_id,
                    label="MISMATCH",
                )
                row["status"] = "MISMATCH"
                rows.append(row)
                remaining_items = items[index + 1 :]
            else:
                rows.append(
                    _not_run_named_row(
                        name, name, failure.reason, failure.detail, trial_id
                    )
                )
                remaining_items = items[index + 1 :]
            for remaining, _ in remaining_items:
                rows.append(
                    _not_run_named_row(
                        remaining,
                        remaining,
                        failure.reason,
                        failure.detail,
                    )
                )
            break
        if not_executed is not None:
            row = _observed_row(
                name,
                name,
                observed,
                replay,
                label="NOT RUN",
                match=False,
                blocking=True,
                note=not_executed,
            )
            row["status"] = "NOT RUN"
            rows.append(row)
            continue
        ok = _end_to_end_ok(name, observed, replay.match)
        row = _observed_row(
            name,
            name,
            observed,
            replay,
            label="OK" if ok else "MISMATCH",
            match=ok,
            blocking=not ok,
            note=None if replay.match else "replay mismatch",
        )
        row["status"] = "OK" if ok else "MISMATCH"
        rows.append(row)

    exit_code = (
        0
        if stop_reason is None
        and len(rows) == len(items)
        and all(row["status"] == "OK" for row in rows)
        else 1
    )
    summary: JSONObject = {
        "record_type": "b1_integration_summary",
        "schema_version": 1,
        "mode": "end-to-end",
        "run_id": run_id,
        "status": "stopped" if stop_reason is not None else "complete",
        "exit_code": exit_code,
        "image_id": preflight.image_id,
        "runner_sha256": b1_execute.RUNNER_SHA256,
        "environment_tools": dict(environment_tools),
        "docker_server_version": preflight.docker_server_version,
        **binding,
        "binding": binding,
        "stop_reason": stop_reason,
        "stop_detail": stop_detail,
        "evidence_directory": str(directory),
        "fixtures": cast(list[JSONValue], rows),
        "rows": cast(list[JSONValue], rows),
    }
    _write_json(directory / "summary.json", summary)
    for row in rows:
        observed_json = cast(Mapping[str, JSONValue], row["observed"])
        counts = observed_json["counts"]
        counts_text = (
            "/".join(str(value) for value in counts)
            if type(counts) is list
            else "unavailable"
        )
        print(
            f"{row['name']}: {row['status']} "
            f"verdict={observed_json['verdict'] or 'none'} "
            f"class={observed_json['d6_class'] or 'none'} counts={counts_text} "
            f"replay={row['replay_match']} trial_id={row['trial_id']}"
        )
    print(f"Evidence: {directory / 'summary.json'}")
    return exit_code


def _execute(
    mode: Mode,
    *,
    session_factory: Callable[[], AbstractContextManager[IntegrationSession]],
    cwd: Path,
    results_root: Path,
    clock: Callable[[], datetime] = _utcnow,
    run_id: str | None = None,
    reference_path: Path | None = None,
    adversarial_root: Path | None = None,
) -> int:
    """Injected execution seam; tests supply only fake sessions."""
    try:
        live_validation.check_project_root(cwd)
    except OSError, ValueError, live_validation.Refused:
        print("B1 integration refused: project root required")
        return 2
    directory, suite_id, now = _evidence_directory(cwd, results_root, clock, run_id)
    fixture_root = adversarial_root or ADVERSARIAL_ROOT
    plans: list[tuple[FixtureExpectation, str]] = []
    index_sha256 = ""
    fixture_sha256: dict[str, str] = {}
    if mode == "adversarial":
        try:
            plans, index_sha256, fixture_sha256 = _load_adversarial(fixture_root)
        except OSError, ValueError:
            _write_json(
                directory / "summary.json", _invalid_index_summary(run_id=suite_id)
            )
            print("B1 integration refused: adversarial index invalid")
            print(f"Evidence: {directory / 'summary.json'}")
            return 2
    try:
        with session_factory() as session:
            try:
                session.recover()
                preflight = session.preflight()
            except SandboxRefusedError as error:
                print(f"B1 integration refused: {error.reason.value}: {error.detail}")
                return 1
            except Exception:
                print("B1 integration refused: session_error: session failure")
                return 1
            environment_tools = _environment_tools(session)
            if mode == "g5":
                return _run_g5(
                    session,
                    preflight=preflight,
                    environment_tools=environment_tools,
                    directory=directory,
                    reference_path=reference_path or REFERENCE_PATH,
                )

            if mode == "adversarial":
                binding = _binding(
                    index_sha256=index_sha256,
                    fixture_sha256=fixture_sha256,
                    image_id=preflight.image_id,
                )
            else:
                items = [
                    ("reference", (reference_path or REFERENCE_PATH).read_text()),
                    *(
                        (Path(name).stem, (FIXTURE_ROOT / name).read_text())
                        for name in BENIGN_FILES
                    ),
                ]
                plans = []
                index_sha256 = _sha256((fixture_root / "index.json").read_bytes())
                fixture_sha256 = {
                    path.name: _sha256(path.read_bytes())
                    for path in (
                        reference_path or REFERENCE_PATH,
                        *(FIXTURE_ROOT / name for name in BENIGN_FILES),
                    )
                }
                binding = _binding(
                    index_sha256=index_sha256,
                    fixture_sha256=fixture_sha256,
                    image_id=preflight.image_id,
                )

            gate_reason = _check_recorded_gate(session, preflight)
            if gate_reason is not None:
                if mode == "adversarial":
                    summary = _gate_summary(
                        mode=mode,
                        run_id=suite_id,
                        image_id=preflight.image_id,
                        runner_sha256=b1_execute.RUNNER_SHA256,
                        reason=gate_reason,
                        environment_tools=environment_tools,
                        preflight=preflight,
                        binding=binding,
                        plans=plans,
                    )
                else:
                    summary = _gate_summary(
                        mode=mode,
                        run_id=suite_id,
                        image_id=preflight.image_id,
                        runner_sha256=b1_execute.RUNNER_SHA256,
                        reason=gate_reason,
                        environment_tools=environment_tools,
                        preflight=preflight,
                        binding=binding,
                        plans=[],
                    )
                _write_json(directory / "summary.json", summary)
                print(f"B1 integration refused: {gate_reason}")
                print(f"Evidence: {directory / 'summary.json'}")
                return 2

            if mode == "adversarial":
                return _run_adversarial(
                    session,
                    preflight=preflight,
                    environment_tools=environment_tools,
                    directory=directory,
                    run_id=suite_id,
                    plans=plans,
                    index_sha256=index_sha256,
                    fixture_sha256=fixture_sha256,
                    now=clock,
                )
            return _run_end_to_end(
                session,
                preflight=preflight,
                environment_tools=environment_tools,
                directory=directory,
                run_id=suite_id,
                items=items,
                index_sha256=index_sha256,
                fixture_sha256=fixture_sha256,
                now=clock,
            )
    except SandboxRefusedError as error:
        print(f"B1 integration refused: {error.reason.value}: {error.detail}")
        return 1


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Opt-in real B1 integration; no mode executes anything by default",
        allow_abbrev=False,
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--g5", action="store_const", const="g5", dest="mode")
    group.add_argument(
        "--adversarial", action="store_const", const="adversarial", dest="mode"
    )
    group.add_argument(
        "--end-to-end", action="store_const", const="end-to-end", dest="mode"
    )
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return int(error.code) if isinstance(error.code, int) else 2
    if args.mode is None:
        print("B1 real-integration modes (all are opt-in):")
        for flag, description in (
            ("--g5", _MODE_DESCRIPTIONS["g5"]),
            ("--adversarial", _MODE_DESCRIPTIONS["adversarial"]),
            ("--end-to-end", _MODE_DESCRIPTIONS["end-to-end"]),
        ):
            print(f"  {flag}: {description}")
        print(f"Evidence: {RESULTS_RELATIVE}/<UTC timestamp>-<run_id>/")
        print("Nothing was executed.")
        return 2

    cwd = Path.cwd()
    try:
        return _execute(
            cast(Mode, args.mode),
            session_factory=_session_factory,
            cwd=cwd,
            results_root=cwd / RESULTS_RELATIVE,
        )
    except Exception:
        print("B1 integration stopped: evidence incomplete")
        return 1


def _session_factory() -> AbstractContextManager[IntegrationSession]:
    return SandboxSession(
        CliConfig.default(),
        pin=ImagePin.from_constants(),
        limits=SandboxLimits(),
    )


if __name__ == "__main__":
    raise SystemExit(main())
