"""Deterministic, provider-neutral simulation for adapter callers.

Nothing here reads real time, credentials, or the network.  Identical scripts,
clocks, and id generators produce byte-identical exchange records.  Simulated
timing is always labelled ``TimingSource.SIMULATED`` and is never a live
measurement.
"""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Final

from model_benchmarks.adapter import (
    SIMULATED_ELAPSED_REASON,
    AdapterFailure,
    AuthorizationSource,
    ChargeStatus,
    CostBasis,
    ExchangeFinding,
    Fidelity,
    ModelRequest,
    RequestSendState,
    ResponseClassification,
    TimingSource,
    TransportFailure,
    TransportOutcome,
    TransportPhase,
    TransportRequest,
    TransportTiming,
    _evidence_equal,
    _require_sha256,
    _validate_host,
    _validate_method,
    _validate_path,
    _validate_port,
    _validated_aliases,
    compare_identity,
)
from model_benchmarks.errors import (
    CredentialError,
    HarnessError,
    RecordError,
)
from model_benchmarks.exchange import (
    AdapterResult,
    NormalizedInput,
    build_exchange,
    dump_exchange,
)
from model_benchmarks.jsonio import (
    dumps_canonical,
    has_credential_value_pattern,
)
from model_benchmarks.schema import (
    CostRecord,
    Measurement,
    MeasurementStatus,
    ModelConfiguration,
    TokenUsage,
    Unit,
)

_PREFIX_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,119}$")
_DEFAULT_WALL_START: Final = datetime(2026, 1, 1, tzinfo=UTC)


def _unavailable_usage() -> TokenUsage:
    token = Measurement.unavailable(Unit.TOKENS, "not available in simulation")
    return TokenUsage(input=token, output=token, cached=token, reasoning=token)


def _unavailable_cost() -> CostRecord:
    usd = Measurement.unavailable(Unit.USD, "not available in simulation")
    return CostRecord(actual=usd, estimated=usd)


class ScriptMismatchError(HarnessError):
    """A scripted request did not match the expected request shape."""


class ScriptExhaustedError(HarnessError):
    """A scripted sequence has no remaining step."""


class SteppingMonotonicClock:
    """Callable monotonic clock returning ``start_ns``, then adding ``step_ns``."""

    __slots__ = ("_next", "_step")

    def __init__(self, start_ns: int = 0, step_ns: int = 1_000_000) -> None:
        if type(start_ns) is not int or start_ns < 0:
            raise RecordError("start_ns must be a non-negative integer", "start_ns")
        if type(step_ns) is not int or step_ns <= 0:
            raise RecordError("step_ns must be a positive integer", "step_ns")
        self._next = start_ns
        self._step = step_ns

    def __call__(self) -> int:
        value = self._next
        self._next += self._step
        return value


class FixedStepWallClock:
    """Callable wall clock advancing by a fixed non-negative ``timedelta``."""

    __slots__ = ("_next", "_step")

    def __init__(
        self,
        start: datetime = _DEFAULT_WALL_START,
        step: timedelta = timedelta(seconds=1),
    ) -> None:
        if not isinstance(start, datetime) or start.tzinfo is None:
            raise RecordError("start must be an aware UTC datetime", "start")
        if start.utcoffset() != timedelta(0):
            raise RecordError("start must be an aware UTC datetime", "start")
        if not isinstance(step, timedelta) or step < timedelta(0):
            raise RecordError("step must be a non-negative timedelta", "step")
        self._next = start
        self._step = step

    def __call__(self) -> datetime:
        value = self._next
        self._next = self._next + self._step
        return value


class SequentialIds:
    """Deterministic identifier generator: ``prefix-000001``, ..."""

    __slots__ = ("_counter", "_prefix")

    def __init__(self, prefix: str) -> None:
        if type(prefix) is not str or _PREFIX_RE.fullmatch(prefix) is None:
            raise RecordError("invalid id prefix", "prefix")
        if has_credential_value_pattern(prefix):
            raise CredentialError("credential-like value pattern", "prefix")
        self._prefix = prefix
        self._counter = 1

    def __call__(self) -> str:
        value = f"{self._prefix}-{self._counter:06d}"
        self._counter += 1
        return value


@dataclass(frozen=True, slots=True, kw_only=True)
class ExpectedRequest:
    """Expected safe request shape for one scripted transport step."""

    method: str
    host: str
    port: int
    path: str
    body_sha256: str | None = None

    def __post_init__(self) -> None:
        _validate_method(self.method, "method")
        _validate_host(self.host, "host")
        _validate_port(self.port, "port")
        _validate_path(self.path, "path")
        if self.body_sha256 is not None:
            _require_sha256(self.body_sha256, "body_sha256")

    def mismatch(self, request: TransportRequest) -> str | None:
        """Return a value-free description of the first differing field."""
        if request.method != self.method:
            return "request method differs"
        if request.host != self.host:
            return "request host differs"
        if request.port != self.port:
            return "request port differs"
        if request.path != self.path:
            return "request path differs"
        if self.body_sha256 is not None and request.body_sha256 != self.body_sha256:
            return "request body digest differs"
        return None


def _freeze_header_pairs(value: object, path: str) -> tuple[tuple[str, str], ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise RecordError("expected an array of header pairs", path)
    result: list[tuple[str, str]] = []
    for index, item in enumerate(value):
        if (
            isinstance(item, (str, bytes))
            or not isinstance(item, Sequence)
            or len(item) != 2
        ):
            raise RecordError(
                "expected a [name, value] header pair", f"{path}[{index}]"
            )
        result.append((item[0], item[1]))
    return tuple(result)


@dataclass(frozen=True, slots=True, kw_only=True)
class ScriptedOutcome:
    """Raw bytes and scripted transport conditions for one send."""

    status: int | None = None
    headers: Sequence[tuple[str, str]] = field(default=(), repr=False)
    body: bytes = field(default=b"", repr=False)
    body_complete: bool = True
    received_len: int | None = None
    failure: TransportFailure | None = None
    phase_offsets_ns: Sequence[tuple[TransportPhase, int]] = ()
    total_elapsed_ns: int | None = None
    send_state: RequestSendState | None = None

    def __eq__(self, other: object) -> bool:
        return _evidence_equal(self, other)

    def __post_init__(self) -> None:
        if self.status is not None and (
            type(self.status) is not int or not 100 <= self.status <= 599
        ):
            raise RecordError("status must be in 100..599 or null", "status")
        if type(self.body) is not bytes:
            raise RecordError("body must be exact bytes", "body")
        object.__setattr__(
            self, "headers", _freeze_header_pairs(self.headers, "headers")
        )
        if type(self.body_complete) is not bool:
            raise RecordError("body_complete must be a bool", "body_complete")
        if self.received_len is not None and (
            type(self.received_len) is not int or self.received_len < len(self.body)
        ):
            raise RecordError(
                "received_len must be an integer >= len(body)", "received_len"
            )
        if self.failure is not None and not isinstance(self.failure, TransportFailure):
            raise RecordError("expected a TransportFailure or null", "failure")
        if isinstance(self.phase_offsets_ns, (str, bytes)) or not isinstance(
            self.phase_offsets_ns, Sequence
        ):
            raise RecordError("expected an array of phase pairs", "phase_offsets_ns")
        phases: list[tuple[TransportPhase, int]] = []
        for index, item in enumerate(self.phase_offsets_ns):
            if (
                isinstance(item, (str, bytes))
                or not isinstance(item, Sequence)
                or len(item) != 2
            ):
                raise RecordError(
                    "expected a [phase, offset_ns] pair",
                    f"phase_offsets_ns[{index}]",
                )
            phase, offset = item
            if not isinstance(phase, TransportPhase):
                raise RecordError(
                    "expected a TransportPhase", f"phase_offsets_ns[{index}]"
                )
            if type(offset) is not int or offset < 0:
                raise RecordError(
                    "offset_ns must be a non-negative integer",
                    f"phase_offsets_ns[{index}]",
                )
            phases.append((phase, offset))
        object.__setattr__(self, "phase_offsets_ns", tuple(phases))
        if self.total_elapsed_ns is not None and (
            type(self.total_elapsed_ns) is not int or self.total_elapsed_ns < 0
        ):
            raise RecordError(
                "total_elapsed_ns must be a non-negative integer or null",
                "total_elapsed_ns",
            )
        elapsed = self.total_elapsed_ns
        if elapsed is None:
            elapsed = max((offset for _, offset in phases), default=0)
        timing = TransportTiming(
            source=TimingSource.SIMULATED,
            started_at=_DEFAULT_WALL_START,
            finished_at=_DEFAULT_WALL_START,
            elapsed_ns=elapsed,
            phases=phases,
        )
        if self.send_state is None:
            if self.status is not None or self.failure is None:
                state = RequestSendState.SENT
            elif self.failure.charge_status is ChargeStatus.NOT_SENT:
                state = RequestSendState.NOT_SENT
            else:
                state = RequestSendState.UNCERTAIN
            object.__setattr__(self, "send_state", state)
        validated_state = self.send_state
        if validated_state is None:
            raise RecordError("script send state missing", "send_state")
        TransportOutcome(
            status=self.status,
            headers=self.headers,
            body=self.body,
            body_complete=self.body_complete,
            received_len=len(self.body)
            if self.received_len is None
            else self.received_len,
            failure=self.failure,
            timing=timing,
            send_state=validated_state,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class ScriptStep:
    """One expected request and its scripted raw outcome."""

    expect: ExpectedRequest
    outcome: ScriptedOutcome

    def __post_init__(self) -> None:
        if not isinstance(self.expect, ExpectedRequest):
            raise RecordError("expected an ExpectedRequest", "expect")
        if not isinstance(self.outcome, ScriptedOutcome):
            raise RecordError("expected a ScriptedOutcome", "outcome")


@dataclass(frozen=True, slots=True, kw_only=True)
class TransportRequestLog:
    """Safe request log entry; never contains header values or credentials."""

    method: str
    host: str
    port: int
    path: str
    header_names: tuple[str, ...]
    body_sha256: str
    authorization_present: bool


class ScriptedTransport:
    """A deterministic ``ModelTransport`` returning scripted raw bytes.

    A mismatch raises ``ScriptMismatchError`` without consuming the step.
    Exhaustion raises ``ScriptExhaustedError``.  Neither path substitutes a
    success.  Authorization presence is recorded without reading its value.
    """

    def __init__(
        self,
        steps: Sequence[ScriptStep],
        *,
        monotonic_clock: Callable[[], int] | None = None,
        wall_clock: Callable[[], datetime] | None = None,
    ) -> None:
        if isinstance(steps, (str, bytes)) or not isinstance(steps, Sequence):
            raise RecordError("steps must be a sequence", "steps")
        copied: list[ScriptStep] = []
        for index, step in enumerate(steps):
            if not isinstance(step, ScriptStep):
                raise RecordError("expected a ScriptStep", f"steps[{index}]")
            copied.append(step)
        self._steps = tuple(copied)
        self._index = 0
        self._monotonic = monotonic_clock or SteppingMonotonicClock()
        self._wall = wall_clock or FixedStepWallClock()
        self._logs: list[TransportRequestLog] = []

    @property
    def remaining(self) -> int:
        return len(self._steps) - self._index

    @property
    def logs(self) -> tuple[TransportRequestLog, ...]:
        return tuple(self._logs)

    @property
    def request_log(self) -> tuple[TransportRequestLog, ...]:
        return self.logs

    def assert_exhausted(self) -> None:
        if self.remaining:
            raise AssertionError(f"{self.remaining} scripted step(s) remain")

    def send(
        self,
        request: TransportRequest,
        *,
        authorization: AuthorizationSource | None,
    ) -> TransportOutcome:
        if not isinstance(request, TransportRequest):
            raise RecordError("expected a TransportRequest", "request")
        self._logs.append(
            TransportRequestLog(
                method=request.method,
                host=request.host,
                port=request.port,
                path=request.path,
                header_names=tuple(name for name, _value in request.headers),
                body_sha256=request.body_sha256,
                authorization_present=authorization is not None,
            )
        )
        if self._index >= len(self._steps):
            raise ScriptExhaustedError("scripted transport is exhausted")
        step = self._steps[self._index]
        mismatch = step.expect.mismatch(request)
        if mismatch is not None:
            raise ScriptMismatchError(mismatch)
        self._index += 1

        outcome = step.outcome
        mono_start = self._monotonic()
        started_at = self._wall()
        mono_end = self._monotonic()
        finished_at = self._wall()
        if finished_at < started_at:
            raise RecordError("wall clock moved backwards", "wall_clock")
        if outcome.total_elapsed_ns is not None:
            elapsed_ns = outcome.total_elapsed_ns
        elif outcome.phase_offsets_ns:
            elapsed_ns = max(offset for _phase, offset in outcome.phase_offsets_ns)
        else:
            elapsed_ns = max(0, mono_end - mono_start)
        timing = TransportTiming(
            source=TimingSource.SIMULATED,
            started_at=started_at,
            finished_at=finished_at,
            elapsed_ns=elapsed_ns,
            phases=outcome.phase_offsets_ns,
        )
        if outcome.send_state is None:
            raise RecordError("script send state missing", "send_state")
        return TransportOutcome(
            status=outcome.status,
            headers=outcome.headers,
            body=outcome.body,
            body_complete=outcome.body_complete,
            received_len=len(outcome.body)
            if outcome.received_len is None
            else outcome.received_len,
            failure=outcome.failure,
            timing=timing,
            send_state=outcome.send_state,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class SimulatedOutcome:
    """One scripted adapter result, either normalized or a failure."""

    classification: ResponseClassification | None = None
    answer: str | None = field(default=None, repr=False)
    answer_complete: bool = False
    reasoning_present: bool = False
    reasoning_len: int | None = None
    finish_reason: str | None = None
    native_finish_reason: str | None = None
    failure: AdapterFailure | None = None
    tokens: TokenUsage = field(default_factory=_unavailable_usage)
    cost: CostRecord = field(default_factory=_unavailable_cost)
    cost_basis: CostBasis | None = None
    reported_model: str | None = None
    reported_provider: str | None = None
    generation_id: str | None = None
    simulated_elapsed_ns: int | None = None
    response_body: bytes | None = field(default=None, repr=False)
    response_status: int | None = None
    response_headers: Sequence[tuple[str, str]] = field(default=(), repr=False)

    def __eq__(self, other: object) -> bool:
        return _evidence_equal(self, other)

    def __post_init__(self) -> None:
        if self.classification is not None and not isinstance(
            self.classification, ResponseClassification
        ):
            raise RecordError(
                "expected a ResponseClassification or null", "classification"
            )
        if self.failure is not None and not isinstance(self.failure, AdapterFailure):
            raise RecordError("expected an AdapterFailure or null", "failure")
        if (self.classification is None) == (self.failure is None):
            raise RecordError(
                "exactly one of classification/failure must be set",
                "classification",
            )
        if type(self.answer_complete) is not bool:
            raise RecordError("answer_complete must be a bool", "answer_complete")
        if type(self.reasoning_present) is not bool:
            raise RecordError("reasoning_present must be a bool", "reasoning_present")
        if self.reasoning_len is not None and (
            type(self.reasoning_len) is not int or self.reasoning_len < 0
        ):
            raise RecordError(
                "reasoning_len must be a non-negative integer or null",
                "reasoning_len",
            )
        if not isinstance(self.tokens, TokenUsage):
            raise RecordError("expected TokenUsage", "tokens")
        if not isinstance(self.cost, CostRecord):
            raise RecordError("expected a CostRecord", "cost")
        if self.cost_basis is not None and not isinstance(self.cost_basis, CostBasis):
            raise RecordError("expected a CostBasis or null", "cost_basis")
        if self.simulated_elapsed_ns is not None and (
            type(self.simulated_elapsed_ns) is not int or self.simulated_elapsed_ns < 0
        ):
            raise RecordError(
                "simulated_elapsed_ns must be a non-negative integer or null",
                "simulated_elapsed_ns",
            )
        if self.response_body is not None and type(self.response_body) is not bytes:
            raise RecordError(
                "response_body must be exact bytes or null", "response_body"
            )
        object.__setattr__(
            self,
            "response_headers",
            _freeze_header_pairs(self.response_headers, "response_headers"),
        )
        if self.response_status is not None and (
            type(self.response_status) is not int
            or not 100 <= self.response_status <= 599
        ):
            raise RecordError(
                "response_status must be in 100..599 or null", "response_status"
            )


class SimulatedAdapter:
    """Deterministic ``ModelAdapter`` driven by scripted outcomes."""

    def __init__(
        self,
        adapter_id: str,
        script: Sequence[SimulatedOutcome],
        monotonic_clock: Callable[[], int] | None = None,
        wall_clock: Callable[[], datetime] | None = None,
        id_generator: Callable[[], str] | None = None,
        aliases: Mapping[str, frozenset[str]] | None = None,
    ) -> None:
        if (
            type(adapter_id) is not str
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", adapter_id) is None
        ):
            raise RecordError("invalid adapter_id", "adapter_id")
        if isinstance(script, (str, bytes)) or not isinstance(script, Sequence):
            raise RecordError("script must be a sequence", "script")
        copied: list[SimulatedOutcome] = []
        for index, outcome in enumerate(script):
            if not isinstance(outcome, SimulatedOutcome):
                raise RecordError("expected a SimulatedOutcome", f"script[{index}]")
            copied.append(outcome)
        self._adapter_id = adapter_id
        self._script = tuple(copied)
        self._index = 0
        self._monotonic = monotonic_clock or SteppingMonotonicClock()
        self._wall = wall_clock or FixedStepWallClock()
        self._ids = id_generator or SequentialIds(adapter_id)
        self._aliases = (
            _validated_aliases({}) if aliases is None else _validated_aliases(aliases)
        )

    @property
    def adapter_id(self) -> str:
        return self._adapter_id

    @property
    def remaining(self) -> int:
        return len(self._script) - self._index

    def assert_exhausted(self) -> None:
        if self.remaining:
            raise AssertionError(f"{self.remaining} scripted outcome(s) remain")

    def validate_configuration(self, configuration: ModelConfiguration) -> None:
        if not isinstance(configuration, ModelConfiguration):
            raise RecordError("expected a ModelConfiguration", "configuration")
        if configuration.adapter != self._adapter_id:
            raise RecordError(
                "configuration adapter does not match adapter_id",
                "configuration.adapter",
            )

    def invoke(self, request: ModelRequest) -> AdapterResult:
        if not isinstance(request, ModelRequest):
            raise RecordError("expected a ModelRequest", "request")
        self.validate_configuration(request.configuration)
        if self._index >= len(self._script):
            raise ScriptExhaustedError("simulated adapter script is exhausted")
        outcome = self._script[self._index]
        self._index += 1

        mono_start = self._monotonic()
        started_at = self._wall()
        mono_end = self._monotonic()
        finished_at = self._wall()
        if finished_at < started_at:
            raise RecordError("wall clock moved backwards", "wall_clock")
        elapsed_ns = (
            max(0, mono_end - mono_start)
            if outcome.simulated_elapsed_ns is None
            else outcome.simulated_elapsed_ns
        )
        timing = TransportTiming(
            source=TimingSource.SIMULATED,
            started_at=started_at,
            finished_at=finished_at,
            elapsed_ns=elapsed_ns,
        )

        body = dumps_canonical(
            {
                "kind": "simulated_request",
                "model": request.configuration.requested_model,
                "prompt": request.assignment_text,
                "prompt_sha256": request.prompt_sha256,
            }
        )
        if outcome.response_body is None:
            fidelity = Fidelity.ABSENT
            response_body = None
            received_len = 0
            response_status = outcome.response_status
        else:
            fidelity = Fidelity.EXACT
            response_body = outcome.response_body
            received_len = len(outcome.response_body)
            response_status = (
                200 if outcome.response_status is None else outcome.response_status
            )

        identity = compare_identity(
            request.configuration.requested_model,
            outcome.reported_model,
            aliases=self._aliases,
            reported_provider=outcome.reported_provider,
            generation_id=outcome.generation_id,
        )
        findings: tuple[ExchangeFinding, ...] = (ExchangeFinding.SIMULATED_TIMING,)
        if outcome.classification is None:
            normalized_input: NormalizedInput | None = None
        else:
            answer_complete = (
                outcome.answer_complete
                and outcome.answer is not None
                and fidelity is Fidelity.EXACT
            )
            normalized_input = NormalizedInput(
                classification=outcome.classification,
                answer=outcome.answer,
                answer_complete=answer_complete,
                reasoning_present=outcome.reasoning_present,
                reasoning_len=outcome.reasoning_len,
                finish_reason=outcome.finish_reason,
                native_finish_reason=outcome.native_finish_reason,
            )
        cost_basis = outcome.cost_basis
        if cost_basis is None:
            cost_basis = (
                CostBasis.PROVIDER_REPORTED
                if outcome.cost.actual.status is MeasurementStatus.REPORTED
                else CostBasis.UNAVAILABLE
            )
        output_limit = request.configuration.parameters.get("output_token_limit")
        record = build_exchange(
            exchange_id=self._ids(),
            adapter=self._adapter_id,
            requested_model=request.configuration.requested_model,
            requested_provider=request.configuration.provider,
            configuration_fingerprint=request.configuration_fingerprint,
            prompt_sha256=request.prompt_sha256,
            assignment_fingerprint=request.assignment_fingerprint,
            benchmark_fingerprint=request.benchmark_fingerprint,
            output_token_limit=output_limit if type(output_limit) is int else None,
            parameters=request.configuration.parameters,
            routing=None,
            request_body=body,
            request_host="simulated.invalid",
            request_port=443,
            request_path="/simulated",
            request_headers=(("Content-Type", "application/json"),),
            response_status=response_status,
            response_headers=outcome.response_headers,
            response_fidelity=fidelity,
            response_body=response_body,
            response_received_len=received_len,
            normalized=normalized_input,
            identity=identity,
            usage=outcome.tokens,
            cost=outcome.cost,
            cost_basis=cost_basis,
            timing=timing,
            failure=outcome.failure,
            findings=findings,
        )
        exchange_record = dump_exchange(record)
        return AdapterResult.from_exchange(
            exchange_record,
            elapsed=Measurement.unavailable(Unit.NANOSECONDS, SIMULATED_ELAPSED_REASON),
        )
