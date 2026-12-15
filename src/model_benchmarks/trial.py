"""Immutable trial snapshots and append-only logical histories (schema version 1).

Storage contract: ``validate_successor`` raises ``TransitionError`` unless the
previous trial is open, sequence advances by exactly one, and trial_id,
run_group_id, benchmark, full model (including its envelope), environment and
created_at have byte-identical canonical JSON. Attempts may neither disappear
nor reorder: their count stays equal or increases by one. All but the previous
last attempt are byte-identical. A terminal attempt is immutable forever; only
the non-terminal last attempt may be extended. Appending requires that previous
last attempt be FAILED and unchanged (or that there were no attempts). An
extension preserves events as a byte-identical prefix, and every non-null field
is set-once, byte-identical forever; null fields alone may become set.
Constructors enforce the complete transition table and closure invariants.
Terminal trials have no successors. Sequence-only no-op snapshots are rejected;
idempotent writes of the SAME sequence are a separate storage responsibility.
Canonical bytes, never dataclass equality, preserve Decimal representations.
``validate_history`` additionally requires an empty, open sequence-0 creation.

Run groups use the shared identifier grammar (not necessarily UUIDs). All enum
values are lowercase. The model is embedded with its full schema envelope and
is immutable; attempt.runtime_model is the per-attempt observation. Tools are
copied into a read-only string mapping and serialize in sorted order. Optional
fields always serialize, using explicit null for not-yet-recorded information.
Measurements are set-once: terminal attempts require explicit records, possibly
UNAVAILABLE with reasons, never fabricated zeroes. Terminal transition helpers
fill only absent measurements with UNAVAILABLE ("not recorded by caller");
existing measurements are preserved. Future controllers must measure elapsed
nanoseconds with ``time.monotonic_ns``, not wall clocks. UTC event timestamps
need not be monotonic: tuple position and snapshot sequence define order.

Closing and finishing an attempt happen atomically; dangling terminal attempts
are rejected. Orchestrator clarification: ABORTED also permits a last FAILED
attempt with allowance remaining, without modifying that attempt, and always
requires a trial-level abort_reason. Such an abort is INCOMPLETE_EVALUATION;
zero-attempt aborts are ABORTED_BEFORE_ATTEMPT. Eventual success is unknown for
open/aborted trials; first-attempt success is known as soon as attempt 0 PASSED
or FAILED, even while a correction is pending or after an abort.

These records enforce structural integrity, not proof of execution. No storage,
controller, candidate execution, or implicit recovery occurs here.

Partial/interrupted response bytes before RESPONSE_RECORDED are stored as an
artifact referenced by failure.evidence_sha256 on INCOMPLETE/HARNESS_ERROR,
never as raw_response. Finishing/recovery preserves existing evidence fields.
"""

import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from itertools import pairwise
from types import MappingProxyType
from typing import Final, Protocol, Self, cast

from model_benchmarks.errors import CorrectionLimitError, RecordError, TransitionError
from model_benchmarks.jsonio import (
    JSONValue,
    ObjectReader,
    decode_timestamp,
    dumps_canonical,
    dumps_pretty,
    encode_timestamp,
    fingerprint,
    loads_strict,
)
from model_benchmarks.schema import (
    _BENCHMARK_ID_RE,
    SCHEMA_VERSION,
    AcceptanceOutcome,
    AcceptanceReference,
    ArtifactKind,
    ArtifactRef,
    BenchmarkDefinition,
    CostRecord,
    EvidenceStatus,
    Finding,
    Measurement,
    ModelConfiguration,
    ObservedText,
    RecordType,
    TokenUsage,
    Unit,
    VerificationResult,
    _consume_envelope,
    _require_identifier,
    _require_int,
    _require_nonempty_str,
    _require_sha256,
    check_no_credentials,
)

MAX_CORRECTIONS: Final = 2


class AttemptStatus(StrEnum):
    CREATED = "created"
    AWAITING_RESPONSE = "awaiting_response"
    RESPONSE_RECORDED = "response_recorded"
    AWAITING_VERIFICATION = "awaiting_verification"
    PASSED = "passed"
    FAILED = "failed"
    HARNESS_ERROR = "harness_error"
    INCOMPLETE = "incomplete"


TERMINAL_ATTEMPT_STATUSES: Final = frozenset(
    {
        AttemptStatus.PASSED,
        AttemptStatus.FAILED,
        AttemptStatus.HARNESS_ERROR,
        AttemptStatus.INCOMPLETE,
    }
)
ATTEMPT_TRANSITIONS: Final[Mapping[AttemptStatus, frozenset[AttemptStatus]]] = (
    MappingProxyType(
        {
            AttemptStatus.CREATED: frozenset(
                {
                    AttemptStatus.AWAITING_RESPONSE,
                    AttemptStatus.HARNESS_ERROR,
                    AttemptStatus.INCOMPLETE,
                }
            ),
            AttemptStatus.AWAITING_RESPONSE: frozenset(
                {
                    AttemptStatus.RESPONSE_RECORDED,
                    AttemptStatus.HARNESS_ERROR,
                    AttemptStatus.INCOMPLETE,
                }
            ),
            AttemptStatus.RESPONSE_RECORDED: frozenset(
                {
                    AttemptStatus.AWAITING_VERIFICATION,
                    AttemptStatus.FAILED,
                    AttemptStatus.HARNESS_ERROR,
                    AttemptStatus.INCOMPLETE,
                }
            ),
            AttemptStatus.AWAITING_VERIFICATION: frozenset(
                {
                    AttemptStatus.PASSED,
                    AttemptStatus.FAILED,
                    AttemptStatus.HARNESS_ERROR,
                    AttemptStatus.INCOMPLETE,
                }
            ),
            AttemptStatus.PASSED: frozenset(),
            AttemptStatus.FAILED: frozenset(),
            AttemptStatus.HARNESS_ERROR: frozenset(),
            AttemptStatus.INCOMPLETE: frozenset(),
        }
    )
)


def validate_attempt_transition(
    previous: AttemptStatus, successor: AttemptStatus
) -> None:
    """Validate one logical edge, including refusal of all terminal exits."""
    if (
        not isinstance(previous, AttemptStatus)
        or not isinstance(successor, AttemptStatus)
        or successor not in ATTEMPT_TRANSITIONS[previous]
    ):
        raise TransitionError("attempt status transition is not allowed")


class TrialStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    PASSED = "passed"
    FAILED = "failed"
    ABORTED = "aborted"


class TrialOutcome(StrEnum):
    PASSED_FIRST_ATTEMPT = "passed_first_attempt"
    PASSED_AFTER_CORRECTION = "passed_after_correction"
    FAILED_AFTER_CORRECTIONS = "failed_after_corrections"
    INCOMPLETE_EVALUATION = "incomplete_evaluation"
    INFRASTRUCTURE_FAILURE = "infrastructure_failure"
    ABORTED_BEFORE_ATTEMPT = "aborted_before_attempt"
    IN_PROGRESS = "in_progress"


class _JSONRecord(Protocol):
    def to_json_obj(self) -> dict[str, JSONValue]: ...


def _optional_obj(record: _JSONRecord | None) -> JSONValue:
    return None if record is None else record.to_json_obj()


def _read_optional[T](
    reader: ObjectReader, key: str, decode: Callable[[ObjectReader], T]
) -> T | None:
    obj = reader.opt_obj(key)
    return None if obj is None else decode(obj)


def _freeze_records[T](value: Sequence[T], kind: type[T], path: str) -> tuple[T, ...]:
    if type(value) not in (tuple, list):
        raise RecordError("expected an array", path)
    for index, item in enumerate(value):
        if not isinstance(item, kind):
            raise RecordError(f"expected a {kind.__name__}", f"{path}[{index}]")
    return tuple(value)


def new_trial_id() -> str:
    """Generate a canonical RFC 4122 variant version-7 UUID."""
    return str(uuid.uuid7())


def _validate_trial_id(value: str) -> None:
    _require_nonempty_str(value, "trial_id")
    try:
        parsed = uuid.UUID(value)
    except ValueError as exc:
        raise RecordError("expected a canonical UUIDv7", "trial_id") from exc
    if parsed.version != 7 or parsed.variant != uuid.RFC_4122 or str(parsed) != value:
        raise RecordError("expected a canonical UUIDv7", "trial_id")


@dataclass(frozen=True, slots=True, kw_only=True)
class BenchmarkIdentity:
    benchmark_id: str
    revision: int
    benchmark_fingerprint: str
    acceptance: AcceptanceReference

    def __post_init__(self) -> None:
        if (
            type(self.benchmark_id) is not str
            or _BENCHMARK_ID_RE.fullmatch(self.benchmark_id) is None
        ):
            raise RecordError("invalid benchmark_id", "benchmark_id")
        _require_int(self.revision, "revision", minimum=1)
        _require_sha256(self.benchmark_fingerprint, "benchmark_fingerprint")
        if not isinstance(self.acceptance, AcceptanceReference):
            raise RecordError("expected an AcceptanceReference", "acceptance")

    @classmethod
    def from_definition(cls, definition: BenchmarkDefinition) -> Self:
        return cls(
            benchmark_id=definition.benchmark_id,
            revision=definition.revision,
            benchmark_fingerprint=definition.benchmark_fingerprint(),
            acceptance=definition.acceptance,
        )

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "benchmark_id": self.benchmark_id,
            "revision": self.revision,
            "benchmark_fingerprint": self.benchmark_fingerprint,
            "acceptance": self.acceptance.to_json_obj(),
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        result = cls(
            benchmark_id=reader.req_str("benchmark_id"),
            revision=reader.req_int("revision", minimum=1),
            benchmark_fingerprint=reader.req_str("benchmark_fingerprint"),
            acceptance=AcceptanceReference.from_json_obj(reader.req_obj("acceptance")),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class EnvironmentInfo:
    harness_version: str
    python_version: str
    platform: str
    tools: Mapping[str, str]

    def __post_init__(self) -> None:
        for name, value in (
            ("harness_version", self.harness_version),
            ("python_version", self.python_version),
            ("platform", self.platform),
        ):
            _require_nonempty_str(value, name)
        if not isinstance(self.tools, Mapping):
            raise RecordError("expected an object", "tools")
        check_no_credentials(self.tools, "tools")
        copied: dict[str, str] = {}
        for key, value in self.tools.items():
            _require_nonempty_str(key, "tools")
            copied[key] = _require_nonempty_str(value, "tools")
        object.__setattr__(self, "tools", MappingProxyType(copied))

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "harness_version": self.harness_version,
            "python_version": self.python_version,
            "platform": self.platform,
            "tools": {key: self.tools[key] for key in sorted(self.tools)},
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        tools = reader.req_value("tools")
        if type(tools) is not dict:
            raise RecordError("expected an object", reader.field_path("tools"))
        result = cls(
            harness_version=reader.req_str("harness_version"),
            python_version=reader.req_str("python_version"),
            platform=reader.req_str("platform"),
            tools=cast(dict[str, str], tools),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class StatusEvent:
    status: AttemptStatus
    at: datetime

    def __post_init__(self) -> None:
        if not isinstance(self.status, AttemptStatus):
            raise RecordError("expected an AttemptStatus", "status")
        encode_timestamp(self.at)

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {"status": self.status.value, "at": encode_timestamp(self.at)}

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        result = cls(
            status=reader.req_enum("status", AttemptStatus),
            at=reader.req_timestamp("at"),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class Attempt:
    index: int
    status_history: tuple[StatusEvent, ...]
    prompt: ArtifactRef | None = None
    raw_response: ArtifactRef | None = None
    candidate_code: ArtifactRef | None = None
    correction_feedback: ArtifactRef | None = None
    verification: VerificationResult | None = None
    runtime_model: ObservedText | None = None
    tokens: TokenUsage | None = None
    cost: CostRecord | None = None
    elapsed: Measurement | None = None
    failure: Finding | None = None

    def __post_init__(self) -> None:
        _require_int(self.index, "index", minimum=0)
        if self.index > MAX_CORRECTIONS:
            raise RecordError("attempt index exceeds correction allowance", "index")
        history = _freeze_records(self.status_history, StatusEvent, "status_history")
        object.__setattr__(self, "status_history", history)
        if not history or history[0].status is not AttemptStatus.CREATED:
            raise TransitionError("attempt history must start with CREATED")
        for previous, successor in pairwise(history):
            validate_attempt_transition(previous.status, successor.status)
        for name, ref, kind in (
            ("prompt", self.prompt, ArtifactKind.PROMPT),
            ("raw_response", self.raw_response, ArtifactKind.RAW_RESPONSE),
            ("candidate_code", self.candidate_code, ArtifactKind.CANDIDATE_CODE),
            (
                "correction_feedback",
                self.correction_feedback,
                ArtifactKind.CORRECTION_FEEDBACK,
            ),
        ):
            if ref is not None and (
                not isinstance(ref, ArtifactRef) or ref.kind is not kind
            ):
                raise RecordError("incorrect artifact type or kind", name)
        for name, value, record_class in (
            ("verification", self.verification, VerificationResult),
            ("runtime_model", self.runtime_model, ObservedText),
            ("tokens", self.tokens, TokenUsage),
            ("cost", self.cost, CostRecord),
            ("elapsed", self.elapsed, Measurement),
            ("failure", self.failure, Finding),
        ):
            if value is not None and not isinstance(value, record_class):
                raise RecordError(f"expected a {record_class.__name__}", name)
        if self.elapsed is not None and self.elapsed.unit is not Unit.NANOSECONDS:
            raise RecordError("elapsed requires nanoseconds", "elapsed.unit")
        if (self.index == 0) != (self.correction_feedback is None):
            raise RecordError(
                "feedback required exactly for corrections", "correction_feedback"
            )
        reached = {event.status for event in history}
        for stage, field, stage_ref in (
            (AttemptStatus.AWAITING_RESPONSE, "prompt", self.prompt),
            (AttemptStatus.RESPONSE_RECORDED, "raw_response", self.raw_response),
            (
                AttemptStatus.AWAITING_VERIFICATION,
                "candidate_code",
                self.candidate_code,
            ),
        ):
            if stage in reached and stage_ref is None:
                raise RecordError("required after stage was reached", field)
            if field != "prompt" and stage_ref is not None and stage not in reached:
                raise RecordError("artifact precedes its required stage", field)
        verified = AttemptStatus.AWAITING_VERIFICATION in reached
        if self.verification is not None:
            if not verified:
                raise RecordError(
                    "verification requires AWAITING_VERIFICATION", "verification"
                )
            allowed_statuses = {
                AcceptanceOutcome.PASS: {AttemptStatus.PASSED},
                AcceptanceOutcome.FAIL: {AttemptStatus.FAILED},
                AcceptanceOutcome.NOT_EVALUATED: {
                    AttemptStatus.INCOMPLETE,
                    AttemptStatus.HARNESS_ERROR,
                },
            }
            if self.status not in allowed_statuses[self.verification.outcome]:
                raise RecordError(
                    "verification outcome does not match status", "verification.outcome"
                )
        if (
            self.status is AttemptStatus.PASSED
            or (self.status is AttemptStatus.FAILED and verified)
        ) and self.verification is None:
            raise RecordError("completed verification required", "verification")
        if self.status is AttemptStatus.FAILED and not verified:
            if self.candidate_code is not None:
                raise RecordError(
                    "no-code failure must not contain code", "candidate_code"
                )
            if self.failure is None:
                raise RecordError("no-code failure requires a reason", "failure")
        if (
            self.status in {AttemptStatus.HARNESS_ERROR, AttemptStatus.INCOMPLETE}
            and self.failure is None
        ):
            raise RecordError("interruption requires a reason", "failure")
        if self.status in TERMINAL_ATTEMPT_STATUSES:
            for name, value in (
                ("tokens", self.tokens),
                ("cost", self.cost),
                ("elapsed", self.elapsed),
                ("runtime_model", self.runtime_model),
            ):
                if value is None:
                    raise RecordError(
                        "terminal attempt requires explicit measurement", name
                    )

    @property
    def status(self) -> AttemptStatus:
        return self.status_history[-1].status

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "index": self.index,
            "status_history": [event.to_json_obj() for event in self.status_history],
            "prompt": _optional_obj(self.prompt),
            "raw_response": _optional_obj(self.raw_response),
            "candidate_code": _optional_obj(self.candidate_code),
            "correction_feedback": _optional_obj(self.correction_feedback),
            "verification": _optional_obj(self.verification),
            "runtime_model": _optional_obj(self.runtime_model),
            "tokens": _optional_obj(self.tokens),
            "cost": _optional_obj(self.cost),
            "elapsed": _optional_obj(self.elapsed),
            "failure": _optional_obj(self.failure),
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        history = reader.req_list("status_history")
        result = cls(
            index=reader.req_int("index", minimum=0),
            status_history=tuple(
                StatusEvent.from_json_obj(
                    ObjectReader(
                        item, f"{reader.field_path('status_history')}[{index}]"
                    )
                )
                for index, item in enumerate(history)
            ),
            prompt=_read_optional(reader, "prompt", ArtifactRef.from_json_obj),
            raw_response=_read_optional(
                reader, "raw_response", ArtifactRef.from_json_obj
            ),
            candidate_code=_read_optional(
                reader, "candidate_code", ArtifactRef.from_json_obj
            ),
            correction_feedback=_read_optional(
                reader, "correction_feedback", ArtifactRef.from_json_obj
            ),
            verification=_read_optional(
                reader, "verification", VerificationResult.from_json_obj
            ),
            runtime_model=_read_optional(
                reader, "runtime_model", ObservedText.from_json_obj
            ),
            tokens=_read_optional(reader, "tokens", TokenUsage.from_json_obj),
            cost=_read_optional(reader, "cost", CostRecord.from_json_obj),
            elapsed=_read_optional(reader, "elapsed", Measurement.from_json_obj),
            failure=_read_optional(reader, "failure", Finding.from_json_obj),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class Trial:
    trial_id: str
    run_group_id: str | None
    sequence: int
    benchmark: BenchmarkIdentity
    model: ModelConfiguration
    environment: EnvironmentInfo
    created_at: datetime
    status: TrialStatus
    closed_at: datetime | None
    attempts: tuple[Attempt, ...]
    abort_reason: Finding | None = None

    def __post_init__(self) -> None:
        _validate_trial_id(self.trial_id)
        if self.run_group_id is not None:
            _require_identifier(self.run_group_id, "run_group_id")
        _require_int(self.sequence, "sequence", minimum=0)
        for name, value, kind in (
            ("benchmark", self.benchmark, BenchmarkIdentity),
            ("model", self.model, ModelConfiguration),
            ("environment", self.environment, EnvironmentInfo),
            ("status", self.status, TrialStatus),
        ):
            if not isinstance(value, kind):
                raise RecordError(f"expected a {kind.__name__}", name)
        encode_timestamp(self.created_at)
        if self.closed_at is not None:
            encode_timestamp(self.closed_at)
        if self.abort_reason is not None and not isinstance(self.abort_reason, Finding):
            raise RecordError("expected a Finding", "abort_reason")
        if (self.status is TrialStatus.ABORTED) != (self.abort_reason is not None):
            raise RecordError("abort reason required iff ABORTED", "abort_reason")
        attempts = _freeze_records(self.attempts, Attempt, "attempts")
        object.__setattr__(self, "attempts", attempts)
        if len(attempts) > MAX_CORRECTIONS + 1:
            raise RecordError("too many attempts", "attempts")
        for index, attempt in enumerate(attempts):
            if attempt.index != index:
                raise RecordError(
                    "attempt indexes must be contiguous from zero", "attempts"
                )
            if index < len(attempts) - 1 and attempt.status is not AttemptStatus.FAILED:
                raise RecordError(
                    "only FAILED attempts may precede corrections", "attempts"
                )
            if attempt.verification is not None:
                for field in ("suite_id", "suite_revision", "scoring_revision"):
                    if getattr(attempt.verification, field) != getattr(
                        self.benchmark.acceptance, field
                    ):
                        raise RecordError(
                            "verification suite does not match benchmark",
                            f"attempts[{index}].verification.{field}",
                        )
        last = attempts[-1].status if attempts else None
        if (self.status is TrialStatus.PASSED) != (last is AttemptStatus.PASSED):
            raise RecordError("PASSED iff last attempt PASSED", "status")
        exhausted = (
            len(attempts) == MAX_CORRECTIONS + 1 and last is AttemptStatus.FAILED
        )
        if self.status is TrialStatus.FAILED and not exhausted:
            raise RecordError("FAILED requires exhausted corrections", "status")
        if self.status is TrialStatus.ABORTED and not (
            last is None
            or last in {AttemptStatus.HARNESS_ERROR, AttemptStatus.INCOMPLETE}
            or (last is AttemptStatus.FAILED and not exhausted)
        ):
            raise RecordError(
                "ABORTED requires interruption or unused allowance", "status"
            )
        if self.status is TrialStatus.IN_PROGRESS:
            if self.closed_at is not None:
                raise RecordError("open trial must not have closed_at", "closed_at")
            if (
                last
                in {
                    AttemptStatus.PASSED,
                    AttemptStatus.HARNESS_ERROR,
                    AttemptStatus.INCOMPLETE,
                }
                or exhausted
            ):
                raise RecordError(
                    "terminal attempt must close trial atomically", "status"
                )
        elif self.closed_at is None:
            raise RecordError("terminal trial requires closed_at", "closed_at")
        dumps_pretty(self.to_json_obj())

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "record_type": RecordType.TRIAL.value,
            "schema_version": SCHEMA_VERSION,
            "trial_id": self.trial_id,
            "run_group_id": self.run_group_id,
            "sequence": self.sequence,
            "benchmark": self.benchmark.to_json_obj(),
            "model": self.model.to_json_obj(),
            "environment": self.environment.to_json_obj(),
            "created_at": encode_timestamp(self.created_at),
            "status": self.status.value,
            "closed_at": None
            if self.closed_at is None
            else encode_timestamp(self.closed_at),
            "attempts": [attempt.to_json_obj() for attempt in self.attempts],
            "abort_reason": _optional_obj(self.abort_reason),
        }

    def record_fingerprint(self) -> str:
        return fingerprint(self.to_json_obj())

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        _consume_envelope(reader, RecordType.TRIAL)
        closed = reader.opt_str("closed_at")
        attempts = reader.req_list("attempts")
        result = cls(
            trial_id=reader.req_str("trial_id"),
            run_group_id=reader.opt_str("run_group_id"),
            sequence=reader.req_int("sequence", minimum=0),
            benchmark=BenchmarkIdentity.from_json_obj(reader.req_obj("benchmark")),
            model=ModelConfiguration.from_json_obj(reader.req_obj("model")),
            environment=EnvironmentInfo.from_json_obj(reader.req_obj("environment")),
            created_at=reader.req_timestamp("created_at"),
            status=reader.req_enum("status", TrialStatus),
            closed_at=None
            if closed is None
            else decode_timestamp(closed, reader.field_path("closed_at")),
            attempts=tuple(
                Attempt.from_json_obj(
                    ObjectReader(item, f"{reader.field_path('attempts')}[{index}]")
                )
                for index, item in enumerate(attempts)
            ),
            abort_reason=_read_optional(reader, "abort_reason", Finding.from_json_obj),
        )
        reader.finish()
        return result


def dump_trial(trial: Trial) -> bytes:
    return dumps_pretty(trial.to_json_obj())


def load_trial(data: bytes | str) -> Trial:
    return Trial.from_json_obj(ObjectReader(loads_strict(data)))


def derive_outcome(trial: Trial) -> TrialOutcome:
    if trial.status is TrialStatus.IN_PROGRESS:
        return TrialOutcome.IN_PROGRESS
    if trial.status is TrialStatus.PASSED:
        return (
            TrialOutcome.PASSED_FIRST_ATTEMPT
            if len(trial.attempts) == 1
            else TrialOutcome.PASSED_AFTER_CORRECTION
        )
    if trial.status is TrialStatus.FAILED:
        return TrialOutcome.FAILED_AFTER_CORRECTIONS
    if not trial.attempts:
        return TrialOutcome.ABORTED_BEFORE_ATTEMPT
    if trial.attempts[-1].status is AttemptStatus.HARNESS_ERROR:
        return TrialOutcome.INFRASTRUCTURE_FAILURE
    return TrialOutcome.INCOMPLETE_EVALUATION


def first_attempt_success(trial: Trial) -> bool | None:
    """Known once attempt 0 passes/fails; interruptions/absence remain unknown."""
    if trial.attempts:
        if trial.attempts[0].status is AttemptStatus.PASSED:
            return True
        if trial.attempts[0].status is AttemptStatus.FAILED:
            return False
    return None


def eventual_success(trial: Trial) -> bool | None:
    """Only a definitive PASSED/FAILED trial determines eventual success."""
    if trial.status is TrialStatus.PASSED:
        return True
    if trial.status is TrialStatus.FAILED:
        return False
    return None


def corrections_used(trial: Trial) -> int:
    """Count correction attempts started in this trial, including interruptions.

    Attempts ending in HARNESS_ERROR or INCOMPLETE count here. Per D5, an
    infrastructure failure aborts this trial; its rerun is a new trial with a
    fresh allowance. Infrastructure failures never reduce the rerun's allowance.
    """
    return max(0, len(trial.attempts) - 1)


def _same(left: JSONValue, right: JSONValue) -> bool:
    return dumps_canonical(left) == dumps_canonical(right)


def validate_successor(previous: Trial, successor: Trial) -> None:
    """Apply the append-only storage contract documented at module level."""
    if previous.status is not TrialStatus.IN_PROGRESS:
        raise TransitionError("terminal trials have no successors")
    if successor.sequence != previous.sequence + 1:
        raise TransitionError("snapshot sequence must increase by one")
    old, new = previous.to_json_obj(), successor.to_json_obj()
    for field in (
        "trial_id",
        "run_group_id",
        "benchmark",
        "model",
        "environment",
        "created_at",
    ):
        if not _same(old[field], new[field]):
            raise TransitionError(f"immutable trial field changed: {field}")
    count = len(previous.attempts)
    if len(successor.attempts) not in (count, count + 1):
        raise TransitionError("attempt count must stay equal or increase by one")
    appended = len(successor.attempts) > count
    if appended and count and previous.attempts[-1].status is not AttemptStatus.FAILED:
        raise TransitionError("only FAILED attempts may be followed by corrections")
    for index, attempt in enumerate(previous.attempts):
        before = attempt.to_json_obj()
        after = successor.attempts[index].to_json_obj()
        if index < count - 1 or appended or attempt.status in TERMINAL_ATTEMPT_STATUSES:
            if not _same(before, after):
                raise TransitionError("historical attempt changed")
            continue
        old_events = attempt.status_history
        new_events = successor.attempts[index].status_history
        if len(new_events) < len(old_events) or any(
            not _same(event.to_json_obj(), new_events[i].to_json_obj())
            for i, event in enumerate(old_events)
        ):
            raise TransitionError("status history is not an append-only extension")
        for field, value in before.items():
            if (
                field != "status_history"
                and value is not None
                and not _same(value, after[field])
            ):
                raise TransitionError(f"set-once attempt field changed: {field}")
    old.pop("sequence")
    new.pop("sequence")
    if _same(old, new):
        raise TransitionError("sequence-only no-op snapshot")


def validate_history(snapshots: Sequence[Trial]) -> None:
    """Validate a nonempty, complete history starting at a creation snapshot."""
    if not snapshots:
        raise TransitionError("history must contain a creation snapshot")
    first = snapshots[0]
    if (
        first.sequence != 0
        or first.status is not TrialStatus.IN_PROGRESS
        or first.attempts
    ):
        raise TransitionError("history must start with empty open sequence zero")
    for previous, successor in pairwise(snapshots):
        validate_successor(previous, successor)


def create_trial(
    *,
    benchmark: BenchmarkIdentity,
    model: ModelConfiguration,
    environment: EnvironmentInfo,
    at: datetime,
    trial_id: str,
    run_group_id: str | None = None,
) -> Trial:
    """Create sequence zero; caller provides UUID and UTC timestamp explicitly."""
    return Trial(
        trial_id=trial_id,
        run_group_id=run_group_id,
        sequence=0,
        benchmark=benchmark,
        model=model,
        environment=environment,
        created_at=at,
        status=TrialStatus.IN_PROGRESS,
        closed_at=None,
        attempts=(),
    )


def _open(trial: Trial) -> None:
    if trial.status is not TrialStatus.IN_PROGRESS:
        raise TransitionError("trial is terminal")


def _active(trial: Trial, expected: AttemptStatus | None = None) -> Attempt:
    _open(trial)
    if not trial.attempts or trial.attempts[-1].status in TERMINAL_ATTEMPT_STATUSES:
        raise TransitionError("trial has no active attempt")
    attempt = trial.attempts[-1]
    if expected is not None and attempt.status is not expected:
        raise TransitionError("operation is not valid in current attempt status")
    return attempt


def _checked(previous: Trial, successor: Trial) -> Trial:
    validate_successor(previous, successor)
    return successor


def start_attempt(
    trial: Trial,
    *,
    at: datetime,
    prompt: ArtifactRef,
    correction_feedback: ArtifactRef | None = None,
) -> Trial:
    if len(trial.attempts) >= MAX_CORRECTIONS + 1:
        raise CorrectionLimitError("correction allowance exhausted")
    _open(trial)
    if trial.attempts and trial.attempts[-1].status is not AttemptStatus.FAILED:
        raise TransitionError("previous attempt must be FAILED")
    if bool(trial.attempts) != (correction_feedback is not None):
        raise TransitionError(
            "corrections require feedback; initial attempts forbid it"
        )
    attempt = Attempt(
        index=len(trial.attempts),
        prompt=prompt,
        correction_feedback=correction_feedback,
        status_history=(
            StatusEvent(status=AttemptStatus.CREATED, at=at),
            StatusEvent(status=AttemptStatus.AWAITING_RESPONSE, at=at),
        ),
    )
    return _checked(
        trial,
        replace(
            trial, sequence=trial.sequence + 1, attempts=(*trial.attempts, attempt)
        ),
    )


def _publish_attempt(
    trial: Trial, attempt: Attempt, *, at: datetime | None = None
) -> Trial:
    status = TrialStatus.IN_PROGRESS
    abort_reason = None
    if attempt.status is AttemptStatus.PASSED:
        status = TrialStatus.PASSED
    elif attempt.status is AttemptStatus.FAILED and attempt.index == MAX_CORRECTIONS:
        status = TrialStatus.FAILED
    elif attempt.status in {AttemptStatus.HARNESS_ERROR, AttemptStatus.INCOMPLETE}:
        status, abort_reason = TrialStatus.ABORTED, attempt.failure
    return _checked(
        trial,
        replace(
            trial,
            sequence=trial.sequence + 1,
            attempts=(*trial.attempts[:-1], attempt),
            status=status,
            closed_at=at if status is not TrialStatus.IN_PROGRESS else None,
            abort_reason=abort_reason,
        ),
    )


def _events(
    attempt: Attempt, status: AttemptStatus, at: datetime
) -> tuple[StatusEvent, ...]:
    validate_attempt_transition(attempt.status, status)
    return (*attempt.status_history, StatusEvent(status=status, at=at))


def record_response(trial: Trial, *, at: datetime, raw_response: ArtifactRef) -> Trial:
    attempt = _active(trial, AttemptStatus.AWAITING_RESPONSE)
    return _publish_attempt(
        trial,
        replace(
            attempt,
            raw_response=raw_response,
            status_history=_events(attempt, AttemptStatus.RESPONSE_RECORDED, at),
        ),
    )


def record_candidate(
    trial: Trial, *, at: datetime, candidate_code: ArtifactRef
) -> Trial:
    attempt = _active(trial, AttemptStatus.RESPONSE_RECORDED)
    return _publish_attempt(
        trial,
        replace(
            attempt,
            candidate_code=candidate_code,
            status_history=_events(attempt, AttemptStatus.AWAITING_VERIFICATION, at),
        ),
    )


def record_measurements(
    trial: Trial,
    *,
    tokens: TokenUsage | None = None,
    cost: CostRecord | None = None,
    elapsed: Measurement | None = None,
    runtime_model: ObservedText | None = None,
) -> Trial:
    """Set any still-null measurement fields; existing values cannot be revised."""
    attempt = _active(trial)
    updated = replace(
        attempt,
        tokens=attempt.tokens if tokens is None else tokens,
        cost=attempt.cost if cost is None else cost,
        elapsed=attempt.elapsed if elapsed is None else elapsed,
        runtime_model=attempt.runtime_model if runtime_model is None else runtime_model,
    )
    return _publish_attempt(trial, updated)


def _finish(
    attempt: Attempt,
    *,
    status: AttemptStatus,
    at: datetime,
    failure: Finding | None = None,
    verification: VerificationResult | None = None,
) -> Attempt:
    reason = "not recorded by caller"
    token = Measurement.unavailable(Unit.TOKENS, reason)
    usd = Measurement.unavailable(Unit.USD, reason)
    return replace(
        attempt,
        status_history=_events(attempt, status, at),
        failure=attempt.failure if failure is None else failure,
        verification=attempt.verification if verification is None else verification,
        tokens=attempt.tokens
        or TokenUsage(input=token, output=token, cached=token, reasoning=token),
        cost=attempt.cost or CostRecord(actual=usd, estimated=usd),
        elapsed=attempt.elapsed or Measurement.unavailable(Unit.NANOSECONDS, reason),
        runtime_model=attempt.runtime_model
        or ObservedText(status=EvidenceStatus.UNAVAILABLE, reason=reason),
    )


def record_verification(
    trial: Trial, *, at: datetime, verification: VerificationResult
) -> Trial:
    attempt = _active(trial, AttemptStatus.AWAITING_VERIFICATION)
    status = {
        AcceptanceOutcome.PASS: AttemptStatus.PASSED,
        AcceptanceOutcome.FAIL: AttemptStatus.FAILED,
        AcceptanceOutcome.NOT_EVALUATED: AttemptStatus.INCOMPLETE,
    }[verification.outcome]
    failure = None
    if status is AttemptStatus.INCOMPLETE:
        failure = Finding(
            code="verification_incomplete",
            description=(
                verification.unavailable_reason or "acceptance determination incomplete"
            ),
        )
    return _publish_attempt(
        trial,
        _finish(
            attempt, status=status, at=at, verification=verification, failure=failure
        ),
        at=at,
    )


def record_no_code(trial: Trial, *, at: datetime, reason: Finding) -> Trial:
    attempt = _active(trial, AttemptStatus.RESPONSE_RECORDED)
    return _publish_attempt(
        trial,
        _finish(attempt, status=AttemptStatus.FAILED, at=at, failure=reason),
        at=at,
    )


def record_harness_error(trial: Trial, *, at: datetime, reason: Finding) -> Trial:
    attempt = _active(trial)
    return _publish_attempt(
        trial,
        _finish(attempt, status=AttemptStatus.HARNESS_ERROR, at=at, failure=reason),
        at=at,
    )


def recover_interrupted(trial: Trial, *, at: datetime, reason: Finding) -> Trial:
    """Explicitly abort without rewriting completed FAILED attempts."""
    _open(trial)
    if not trial.attempts or trial.attempts[-1].status is AttemptStatus.FAILED:
        return _checked(
            trial,
            replace(
                trial,
                sequence=trial.sequence + 1,
                status=TrialStatus.ABORTED,
                closed_at=at,
                abort_reason=reason,
            ),
        )
    return _publish_attempt(
        trial,
        _finish(_active(trial), status=AttemptStatus.INCOMPLETE, at=at, failure=reason),
        at=at,
    )
