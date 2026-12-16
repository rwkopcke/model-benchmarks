"""Provider-neutral adapter and transport contracts for M2.

This module defines the common, provider-independent vocabulary used by
simulations now and by the HTTPS transport and provider adapters in later
milestones.  It has no network, credential, trial, or storage behavior.

Records are immutable, keyword-only dataclasses.  Construction validates the
same invariants as deserialization.  Diagnostics use fixed messages and field
paths; they never echo supplied values.

Result validation lives in ``exchange.py`` above these primitives, avoiding
a runtime dependency cycle.
"""

import ipaddress
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, fields, is_dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from types import MappingProxyType
from typing import Final, Protocol, cast

from model_benchmarks.errors import CredentialError, RecordError
from model_benchmarks.jsonio import (
    JSONValue,
    ObjectReader,
    encode_timestamp,
    ensure_utf8,
    has_credential_value_pattern,
    sha256_hex,
)
from model_benchmarks.schema import (
    BenchmarkDefinition,
    EvidenceStatus,
    ModelConfiguration,
    ObservedText,
)

MAX_REQUEST_BODY_BYTES: Final = 1024 * 1024
MAX_SUCCESS_BODY_BYTES: Final = 4 * 1024 * 1024
MAX_ERROR_BODY_BYTES: Final = 64 * 1024
MAX_ANSWER_BYTES: Final = 1024 * 1024
MAX_EXCHANGE_RECORD_BYTES: Final = 16 * 1024 * 1024
MAX_FINDINGS: Final = 64

SIMULATED_ELAPSED_REASON: Final = "simulated run; not a live measurement"

_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
_PROVIDER_CODE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_GENERATION_ID_RE = re.compile(r"^[0-9A-Za-z_-]{1,128}$")
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_HOSTNAME_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    r"(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*$"
)
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")

_SENSITIVE_REQUEST_HEADERS = frozenset(
    {"authorization", "proxy-authorization", "cookie"}
)


def _evidence_equal(left: object, right: object) -> bool:
    """Value equality without pytest's generated-dataclass field disclosure.

    Raw evidence remains accessible explicitly, but assertion rendering must
    use the redacted repr rather than introspect differing body/header fields.
    """
    if type(left) is not type(right):
        return cast(bool, NotImplemented)
    if not is_dataclass(left) or isinstance(left, type):
        return cast(bool, NotImplemented)
    return all(
        getattr(left, item.name) == getattr(right, item.name)
        for item in fields(left)
        if item.compare
    )


class ResponseClassification(StrEnum):
    """Closed provider-neutral classification of a normalized response."""

    COMPLETED = "completed"
    EMPTY_ANSWER = "empty_answer"
    OUTPUT_LIMITED = "output_limited"
    FILTERED = "filtered"
    REFUSAL = "refusal"
    UNEXPECTED_TOOL_CALLS = "unexpected_tool_calls"
    INDETERMINATE = "indeterminate"


class FailureCategory(StrEnum):
    """Generic infrastructure and HTTP failure categories.

    Provider-specific mappings onto these categories are deferred to M2c.
    """

    REQUEST_TOO_LARGE = "request_too_large"
    CONFIGURATION_REJECTED = "configuration_rejected"
    CREDENTIAL_UNAVAILABLE = "credential_unavailable"
    DNS_FAILURE = "dns_failure"
    DNS_WORKERS_EXHAUSTED = "dns_workers_exhausted"
    CONNECT_FAILURE = "connect_failure"
    TLS_FAILURE = "tls_failure"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    INACTIVITY_TIMEOUT = "inactivity_timeout"
    RESPONSE_TOO_LARGE = "response_too_large"
    INCOMPLETE_BODY = "incomplete_body"
    UNSUPPORTED_ENCODING = "unsupported_encoding"
    SECRET_EXPOSURE = "secret_exposure"
    PROTOCOL_ERROR = "protocol_error"
    PROVIDER_ERROR = "provider_error"
    AUTH_FAILED = "auth_failed"
    REQUEST_REJECTED = "request_rejected"
    CREDIT_LIMIT = "credit_limit"
    BUDGET_LIMIT = "budget_limit"
    PERMISSION_DENIED = "permission_denied"
    NOT_FOUND_OR_NO_ROUTE = "not_found_or_no_route"
    UPSTREAM_TIMEOUT = "upstream_timeout"
    RATE_LIMITED = "rate_limited"
    SERVER_ERROR = "server_error"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    UNEXPECTED_REDIRECT = "unexpected_redirect"


class TransportFailureCategory(StrEnum):
    """Failures a transport itself can produce (a subset of FailureCategory)."""

    DNS_FAILURE = "dns_failure"
    DNS_WORKERS_EXHAUSTED = "dns_workers_exhausted"
    CONNECT_FAILURE = "connect_failure"
    TLS_FAILURE = "tls_failure"
    DEADLINE_EXCEEDED = "deadline_exceeded"
    INACTIVITY_TIMEOUT = "inactivity_timeout"
    RESPONSE_TOO_LARGE = "response_too_large"
    INCOMPLETE_BODY = "incomplete_body"
    UNSUPPORTED_ENCODING = "unsupported_encoding"
    PROTOCOL_ERROR = "protocol_error"
    REQUEST_TOO_LARGE = "request_too_large"
    SECRET_EXPOSURE = "secret_exposure"


class ChargeStatus(StrEnum):
    """Whether a provider may have charged for an attempted request."""

    NOT_SENT = "not_sent"
    UNKNOWN = "unknown"
    REPORTED = "reported"


class RequestSendState(StrEnum):
    """NOT_SENT needs positive evidence of zero bytes written.

    Partial writes or unknown delivery use UNCERTAIN; SENT means all request
    bytes were written. Transports must default to UNCERTAIN absent evidence.
    """

    NOT_SENT = "not_sent"
    UNCERTAIN = "uncertain"
    SENT = "sent"


class Fidelity(StrEnum):
    """Relationship between retained response evidence and received bytes."""

    EXACT = "exact"
    REDACTED = "redacted"
    TRUNCATED = "truncated"
    WITHHELD = "withheld"
    ABSENT = "absent"


class IdentityMatch(StrEnum):
    """Comparison of requested and provider-reported model identity."""

    EXACT = "exact"
    RECOGNIZED_ALIAS = "recognized_alias"
    MISMATCH = "mismatch"
    UNAVAILABLE = "unavailable"


class TimingSource(StrEnum):
    """Whether timing is a real measurement or a deterministic simulation."""

    MEASURED = "measured"
    SIMULATED = "simulated"


class CostBasis(StrEnum):
    """Provenance of the actual-cost measurement in an exchange record."""

    PROVIDER_REPORTED = "provider_reported"
    UNAVAILABLE = "unavailable"


class TransportPhase(StrEnum):
    """Closed transport phase names used by simulated timing."""

    DNS = "dns"
    CONNECT = "connect"
    TLS = "tls"
    REQUEST_SENT = "request_sent"
    HEADERS_RECEIVED = "headers_received"
    BODY_COMPLETE = "body_complete"


class ExchangeFinding(StrEnum):
    """Closed exchange finding codes.

    Later milestones may extend this set only by a documented schema change.
    ``ANSWER_TOO_LARGE`` and ``RESPONSE_BODY_WITHHELD`` have additional
    structural consequences enforced by the exchange record.
    """

    ANSWER_TOO_LARGE = "answer_too_large"
    COST_EXCLUDES_UPSTREAM = "cost_excludes_upstream"
    TOKEN_COUNT_ABOVE_LIMIT = "token_count_above_limit"
    TOKEN_ACCOUNTING_INVALID = "token_accounting_invalid"
    TOKEN_TOTAL_MISMATCH = "token_total_mismatch"
    COST_INVALID = "cost_invalid"
    IDENTITY_MISMATCH = "identity_mismatch"
    REPORTED_PROVIDER_UNAVAILABLE = "reported_provider_unavailable"
    RESPONSE_BODY_WITHHELD = "response_body_withheld"
    RESPONSE_BODY_TRUNCATED = "response_body_truncated"
    SIMULATED_TIMING = "simulated_timing"
    HTTP_STATUS_CODE_MISMATCH = "http_status_code_mismatch"
    CA_ENVIRONMENT_OVERRIDE = "ca_environment_override"


def _require_sha256(value: object, path: str) -> str:
    if type(value) is not str or _SHA256_RE.fullmatch(value) is None:
        raise RecordError("expected 64 lowercase hex characters", path)
    return value


def _require_identifier(value: object, path: str) -> str:
    if type(value) is not str or _IDENTIFIER_RE.fullmatch(value) is None:
        raise RecordError("invalid identifier", path)
    if _has_credential_pattern(value):
        raise CredentialError("credential-like value pattern", path)
    return value


def _require_no_credential_text(value: object, path: str) -> str:
    if type(value) is not str:
        raise RecordError("expected a string", path)
    ensure_utf8(value, path)
    if _has_credential_pattern(value):
        raise CredentialError("credential-like value pattern", path)
    return value


def _has_credential_pattern(value: str) -> bool:
    # Imported lazily at module level below through the public jsonio helper.
    return has_credential_value_pattern(value)


def _require_token(value: object, path: str) -> str:
    if type(value) is not str:
        raise RecordError("expected a token string", path)
    if _has_credential_pattern(value):
        raise CredentialError("credential-like value pattern", path)
    if _TOKEN_RE.fullmatch(value) is None:
        raise RecordError("invalid token", path)
    return value


def _require_provider_code(value: object, path: str) -> str:
    if type(value) is not str:
        raise RecordError("expected a provider code string", path)
    if _has_credential_pattern(value):
        raise CredentialError("credential-like value pattern", path)
    if _PROVIDER_CODE_RE.fullmatch(value) is None:
        raise RecordError("invalid provider code", path)
    return value


def _require_utc(value: object, path: str) -> datetime:
    if not isinstance(value, datetime):
        raise RecordError("timestamp must be a datetime", path)
    if value.tzinfo is None:
        raise RecordError("timestamp must be timezone-aware UTC", path)
    offset = value.utcoffset()
    if offset is None or offset != timedelta(0):
        raise RecordError("timestamp must be timezone-aware UTC", path)
    return value


def _validate_method(value: object, path: str) -> str:
    if type(value) is not str:
        raise RecordError("expected a string", path)
    if value != "POST":
        raise RecordError("only POST is supported", path)
    return value


def _validate_host(value: object, path: str) -> str:
    if type(value) is not str:
        raise RecordError("expected a string", path)
    if value == "" or len(value) > 253:
        raise RecordError("invalid host", path)
    if _has_credential_pattern(value):
        raise CredentialError("credential-like value pattern", path)
    if value != value.lower():
        raise RecordError("host must be lowercase", path)
    try:
        ipaddress.ip_address(value)
    except ValueError:
        if _HOSTNAME_RE.fullmatch(value) is None:
            raise RecordError("invalid host", path) from None
    return value


def _validate_port(value: object, path: str) -> int:
    if type(value) is not int:
        raise RecordError("expected an integer", path)
    if not 1 <= value <= 65535:
        raise RecordError("port must be in 1..65535", path)
    return value


def _validate_path(value: object, path: str) -> str:
    if type(value) is not str:
        raise RecordError("expected a string", path)
    if value == "" or not value.startswith("/"):
        raise RecordError("path must start with '/'", path)
    if any(ord(char) < 0x21 or ord(char) > 0x7E for char in value):
        raise RecordError("path must be printable ASCII without whitespace", path)
    if _has_credential_pattern(value):
        raise CredentialError("credential-like value pattern", path)
    return value


def _validate_header_name(value: object, path: str) -> str:
    if type(value) is not str:
        raise RecordError("expected a string", path)
    if _HEADER_NAME_RE.fullmatch(value) is None:
        raise RecordError("invalid HTTP header name", path)
    if _has_credential_pattern(value):
        raise CredentialError("credential-like value pattern", path)
    return value


def _validate_header_value(value: object, path: str) -> str:
    if type(value) is not str:
        raise RecordError("expected a string", path)
    if any(ord(char) < 0x20 or ord(char) > 0x7E for char in value):
        raise RecordError("header value must be printable ASCII", path)
    if _has_credential_pattern(value):
        raise CredentialError("credential-like value pattern", path)
    return value


def _freeze_header_pairs(
    value: object,
    path: str,
    *,
    allow_none_values: bool,
    forbidden_names: frozenset[str],
) -> tuple[tuple[str, str | None], ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise RecordError("expected an array of header pairs", path)
    result: list[tuple[str, str | None]] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        item_path = f"{path}[{index}]"
        if (
            isinstance(item, (str, bytes))
            or not isinstance(item, Sequence)
            or len(item) != 2
        ):
            raise RecordError("expected a [name, value] header pair", item_path)
        name = _validate_header_name(item[0], f"{item_path}[0]")
        lowered = name.lower()
        if lowered in seen:
            raise RecordError("duplicate header name", item_path)
        seen.add(lowered)
        if lowered in forbidden_names:
            raise CredentialError(
                "credential-bearing header name is forbidden", item_path
            )
        raw_value = item[1]
        if raw_value is None:
            if not allow_none_values:
                raise RecordError("header value must be a string", item_path)
            result.append((name, None))
            continue
        result.append((name, _validate_header_value(raw_value, f"{item_path}[1]")))
    return tuple(result)


@dataclass(frozen=True, slots=True, kw_only=True)
class TransportLimits:
    """Approved transport ceilings.

    Every value must be positive and may only lower the approved default.
    ``deadline_target_s`` is a target, not a hard return bound (N14): DNS
    resolution cannot be forcibly killed, and watchdog shutdown is best effort.
    """

    max_request_bytes: int = MAX_REQUEST_BODY_BYTES
    max_success_body_bytes: int = MAX_SUCCESS_BODY_BYTES
    max_error_body_bytes: int = MAX_ERROR_BODY_BYTES
    connect_timeout_s: int = 10
    inactivity_timeout_s: int = 300
    write_timeout_s: int = 60
    deadline_target_s: int = 600
    watchdog_grace_s: int = 2

    def __post_init__(self) -> None:
        defaults = {
            "max_request_bytes": MAX_REQUEST_BODY_BYTES,
            "max_success_body_bytes": MAX_SUCCESS_BODY_BYTES,
            "max_error_body_bytes": MAX_ERROR_BODY_BYTES,
            "connect_timeout_s": 10,
            "inactivity_timeout_s": 300,
            "write_timeout_s": 60,
            "deadline_target_s": 600,
            "watchdog_grace_s": 2,
        }
        for name, default in defaults.items():
            value = getattr(self, name)
            if type(value) is not int or value <= 0:
                raise RecordError("limit must be a positive integer", name)
            if value > default:
                raise RecordError("limit may only lower the approved default", name)


@dataclass(frozen=True, slots=True, kw_only=True)
class TransportRequest:
    """A validated, credential-free HTTP request to be sent exactly once.

    Authentication is supplied separately through ``AuthorizationSource`` and
    is never part of this record.
    """

    method: str
    host: str
    port: int
    path: str
    headers: Sequence[tuple[str, str]] = field(default=(), repr=False)
    body: bytes = field(default=b"", repr=False)
    limits: TransportLimits = TransportLimits()

    def __eq__(self, other: object) -> bool:
        return _evidence_equal(self, other)

    def __post_init__(self) -> None:
        _validate_method(self.method, "method")
        _validate_host(self.host, "host")
        _validate_port(self.port, "port")
        _validate_path(self.path, "path")
        headers = _freeze_header_pairs(
            self.headers,
            "headers",
            allow_none_values=False,
            forbidden_names=_SENSITIVE_REQUEST_HEADERS,
        )
        if len(headers) > 32:
            raise RecordError("too many request headers", "headers")
        object.__setattr__(self, "headers", headers)
        if type(self.body) is not bytes:
            raise RecordError("body must be exact bytes", "body")
        if not isinstance(self.limits, TransportLimits):
            raise RecordError("expected TransportLimits", "limits")
        if len(self.body) > self.limits.max_request_bytes:
            raise RecordError("request body exceeds the configured limit", "body")

    @property
    def body_sha256(self) -> str:
        return sha256_hex(self.body)


@dataclass(frozen=True, slots=True, kw_only=True)
class TransportTiming:
    """Timing evidence for one transport attempt.

    Simulated elapsed nanoseconds are deterministic fixture data, never a live
    measurement.  ``started_at`` and ``finished_at`` are aware UTC datetimes.
    T4 preserves their observed order, including backward wall-clock changes;
    monotonic elapsed and phase offsets alone govern durations.
    """

    source: TimingSource
    started_at: datetime
    finished_at: datetime
    elapsed_ns: int
    phases: Sequence[tuple[TransportPhase, int]] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.source, TimingSource):
            raise RecordError("expected a TimingSource", "source")
        _require_utc(self.started_at, "started_at")
        _require_utc(self.finished_at, "finished_at")
        if type(self.elapsed_ns) is not int or self.elapsed_ns < 0:
            raise RecordError("elapsed_ns must be a non-negative integer", "elapsed_ns")
        if isinstance(self.phases, (str, bytes)) or not isinstance(
            self.phases, Sequence
        ):
            raise RecordError("expected an array of phase pairs", "phases")
        phases: list[tuple[TransportPhase, int]] = []
        for index, item in enumerate(self.phases):
            item_path = f"phases[{index}]"
            if (
                isinstance(item, (str, bytes))
                or not isinstance(item, Sequence)
                or len(item) != 2
            ):
                raise RecordError("expected a [phase, offset_ns] pair", item_path)
            phase = item[0]
            offset = item[1]
            if not isinstance(phase, TransportPhase):
                raise RecordError("expected a TransportPhase", f"{item_path}[0]")
            if type(offset) is not int or offset < 0:
                raise RecordError(
                    "offset_ns must be a non-negative integer", f"{item_path}[1]"
                )
            if offset > self.elapsed_ns:
                raise RecordError("phase offset exceeds elapsed_ns", item_path)
            if phases and (
                list(TransportPhase).index(phase)
                <= list(TransportPhase).index(phases[-1][0])
                or offset < phases[-1][1]
            ):
                raise RecordError("phases must be unique and ordered", item_path)
            phases.append((phase, offset))
        object.__setattr__(self, "phases", tuple(phases))

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "source": self.source.value,
            "started_at": encode_timestamp(self.started_at),
            "finished_at": encode_timestamp(self.finished_at),
            "elapsed_ns": self.elapsed_ns,
            "phases": [
                {"phase": phase.value, "offset_ns": offset}
                for phase, offset in self.phases
            ],
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> TransportTiming:
        raw_phases = reader.req_list("phases")
        phases: list[tuple[TransportPhase, int]] = []
        for index, item in enumerate(raw_phases):
            item_reader = ObjectReader(item, f"{reader.path}.phases[{index}]")
            phase = item_reader.req_enum("phase", TransportPhase)
            offset = item_reader.req_int("offset_ns", minimum=0)
            item_reader.finish()
            phases.append((phase, offset))
        result = cls(
            source=reader.req_enum("source", TimingSource),
            started_at=reader.req_timestamp("started_at"),
            finished_at=reader.req_timestamp("finished_at"),
            elapsed_ns=reader.req_int("elapsed_ns", minimum=0),
            phases=tuple(phases),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class TransportFailure:
    """A transport failure with charge provenance.

    ``NOT_SENT`` is valid only when no request bytes were written; the enclosing
    ``TransportOutcome`` enforces that relationship.
    """

    category: TransportFailureCategory
    phase: TransportPhase | None = None
    charge_status: ChargeStatus = ChargeStatus.UNKNOWN

    def __post_init__(self) -> None:
        if not isinstance(self.category, TransportFailureCategory):
            raise RecordError("expected a TransportFailureCategory", "category")
        if self.phase is not None and not isinstance(self.phase, TransportPhase):
            raise RecordError("expected a TransportPhase or null", "phase")
        if not isinstance(self.charge_status, ChargeStatus):
            raise RecordError("expected a ChargeStatus", "charge_status")
        if self.charge_status is ChargeStatus.REPORTED:
            raise RecordError(
                "transport cannot report provider charges", "charge_status"
            )

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "category": self.category.value,
            "phase": None if self.phase is None else self.phase.value,
            "charge_status": self.charge_status.value,
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> TransportFailure:
        raw_phase = reader.req_value("phase")
        phase = None if raw_phase is None else reader.req_enum("phase", TransportPhase)
        result = cls(
            category=reader.req_enum("category", TransportFailureCategory),
            phase=phase,
            charge_status=reader.req_enum("charge_status", ChargeStatus),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class TransportOutcome:
    """Raw result of exactly one transport attempt.

    Complete, partial, and absent bodies are all representable.  ``headers``
    are raw received values for adapter filtering; they are not safe for direct
    publication.  A transport returns this record for network and HTTP
    conditions instead of raising.

    ``findings`` admits only the transport CA-environment observation. Secret
    exposure is a failure category and requires an empty, incomplete body and
    no headers. ``received_len`` still counts body bytes read before withholding.
    """

    status: int | None
    headers: Sequence[tuple[str, str]] = field(repr=False)
    body: bytes = field(repr=False)
    body_complete: bool
    received_len: int
    failure: TransportFailure | None
    timing: TransportTiming
    send_state: RequestSendState = RequestSendState.UNCERTAIN
    findings: tuple[ExchangeFinding, ...] = ()

    def __eq__(self, other: object) -> bool:
        return _evidence_equal(self, other)

    def __post_init__(self) -> None:
        if self.status is not None and (
            type(self.status) is not int or not 100 <= self.status <= 599
        ):
            raise RecordError("status must be in 100..599 or null", "status")
        if isinstance(self.headers, (str, bytes)) or not isinstance(
            self.headers, Sequence
        ):
            raise RecordError("expected an array of header pairs", "headers")
        if len(self.headers) > 100:
            raise RecordError("too many received headers", "headers")
        headers: list[tuple[str, str]] = []
        for index, item in enumerate(self.headers):
            item_path = f"headers[{index}]"
            if (
                isinstance(item, (str, bytes))
                or not isinstance(item, Sequence)
                or len(item) != 2
            ):
                raise RecordError("expected a [name, value] header pair", item_path)
            name, value = item
            if type(name) is not str or type(value) is not str:
                raise RecordError(
                    "received header name/value must be strings", item_path
                )
            try:
                # Minimal possible wire framing is ':' + LF, with no space.
                # Only the transport's bounded raw readline knows actual length.
                line_len = (
                    len(name.encode("iso-8859-1")) + len(value.encode("iso-8859-1")) + 2
                )
            except UnicodeEncodeError:
                raise RecordError(
                    "received header must be ISO-8859-1", item_path
                ) from None
            if line_len > 65536:
                raise RecordError("received header line exceeds 65536 bytes", item_path)
            headers.append((name, value))
        object.__setattr__(self, "headers", tuple(headers))
        if type(self.body) is not bytes:
            raise RecordError("body must be exact bytes", "body")
        if type(self.body_complete) is not bool:
            raise RecordError("body_complete must be a bool", "body_complete")
        if type(self.received_len) is not int or self.received_len < 0:
            raise RecordError(
                "received_len must be a non-negative integer", "received_len"
            )
        if self.received_len < len(self.body):
            raise RecordError(
                "received_len is smaller than the retained body", "received_len"
            )
        if self.failure is not None and not isinstance(self.failure, TransportFailure):
            raise RecordError("expected a TransportFailure or null", "failure")
        if (
            type(self.findings) is not tuple
            or self.findings
            not in (
                (),
                (ExchangeFinding.CA_ENVIRONMENT_OVERRIDE,),
            )
            or any(not isinstance(item, ExchangeFinding) for item in self.findings)
        ):
            raise RecordError("invalid transport findings", "findings")
        if (
            self.failure is not None
            and self.failure.category is TransportFailureCategory.SECRET_EXPOSURE
            and (self.body or self.body_complete or self.headers)
        ):
            raise RecordError("secret exposure requires withheld evidence", "body")
        if not isinstance(self.timing, TransportTiming):
            raise RecordError("expected TransportTiming", "timing")
        if not isinstance(self.send_state, RequestSendState):
            raise RecordError("expected RequestSendState", "send_state")
        if (
            self.status is not None or self.failure is None
        ) and self.send_state is not RequestSendState.SENT:
            raise RecordError("response or success requires SENT", "send_state")
        not_sent = self.send_state is RequestSendState.NOT_SENT
        if not_sent != (
            self.failure is not None
            and self.failure.charge_status is ChargeStatus.NOT_SENT
        ):
            raise RecordError(
                "NOT_SENT charge/send provenance must agree", "send_state"
            )
        if not_sent and (self.status is not None or self.body or self.received_len):
            raise RecordError("NOT_SENT cannot have received evidence", "send_state")

        if self.status is None:
            if self.body:
                raise RecordError("status null requires an empty body", "body")
        elif 200 <= self.status <= 299:
            if len(self.body) > MAX_SUCCESS_BODY_BYTES:
                raise RecordError("success body exceeds the configured limit", "body")
        elif len(self.body) > MAX_ERROR_BODY_BYTES:
            raise RecordError("error body exceeds the configured limit", "body")

        if self.failure is None:
            if self.status is None:
                raise RecordError("successful outcome requires a status", "status")
            if not self.body_complete:
                raise RecordError(
                    "successful outcome requires a complete body", "body_complete"
                )
        if self.body_complete and self.received_len != len(self.body):
            raise RecordError(
                "complete body requires received_len == len(body)", "received_len"
            )


class AuthorizationSource(Protocol):
    """Ephemeral authentication supplied at send time.

    Implementations must have a redacted ``repr`` and must not be serializable.
    The returned header is inserted on the wire only; it is never stored in a
    request, response, exchange record, or exception.  M2b-2 supplies the
    credential-file implementation.
    """

    def authorization_header(self) -> tuple[str, bytes]: ...


class ModelTransport(Protocol):
    """Exactly one send attempt, with no retries and no redirects.

    Network and HTTP conditions are returned as ``TransportOutcome`` values.
    Implementations raise only for programming errors.
    """

    def send(
        self,
        request: TransportRequest,
        *,
        authorization: AuthorizationSource | None,
    ) -> TransportOutcome: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class IdentityObservation:
    """Requested and provider-reported identity, kept explicitly separate.

    Provider reports are not independently verified runtime identity.
    """

    requested_model: str
    reported_model: str | None
    reported_provider: str | None
    generation_id: str | None
    match: IdentityMatch
    comparability_unresolved: bool

    def __post_init__(self) -> None:
        requested = _require_no_credential_text(self.requested_model, "requested_model")
        if requested == "" or _CONTROL_RE.search(requested) is not None:
            raise RecordError("invalid requested model", "requested_model")
        if self.reported_model is not None:
            reported = _require_no_credential_text(
                self.reported_model, "reported_model"
            )
            if not 1 <= len(reported) <= 256 or _CONTROL_RE.search(reported):
                raise RecordError("invalid reported model", "reported_model")
        if self.reported_provider is not None:
            provider = _require_no_credential_text(
                self.reported_provider, "reported_provider"
            )
            if not 1 <= len(provider) <= 256 or _CONTROL_RE.search(provider):
                raise RecordError("invalid reported provider", "reported_provider")
        if self.generation_id is not None:
            if type(self.generation_id) is not str:
                raise RecordError("expected a string or null", "generation_id")
            if _GENERATION_ID_RE.fullmatch(self.generation_id) is None:
                raise RecordError("invalid generation id", "generation_id")
            if _has_credential_pattern(self.generation_id):
                raise CredentialError("credential-like value pattern", "generation_id")
        if not isinstance(self.match, IdentityMatch):
            raise RecordError("expected an IdentityMatch", "match")
        if type(self.comparability_unresolved) is not bool:
            raise RecordError(
                "comparability_unresolved must be a bool",
                "comparability_unresolved",
            )

        if (self.reported_model is None) != (self.match is IdentityMatch.UNAVAILABLE):
            raise RecordError(
                "unavailable match requires reported_model null and vice versa",
                "match",
            )
        if (
            self.match is IdentityMatch.UNAVAILABLE
            and not self.comparability_unresolved
        ):
            raise RecordError(
                "unavailable identity requires unresolved comparability",
                "comparability_unresolved",
            )
        if self.match is IdentityMatch.EXACT:
            if self.reported_model != self.requested_model:
                raise RecordError("exact match requires reported == requested", "match")
            if self.comparability_unresolved:
                raise RecordError(
                    "exact match cannot be comparability-unresolved",
                    "comparability_unresolved",
                )
        elif self.match is IdentityMatch.MISMATCH:
            if self.reported_model == self.requested_model:
                raise RecordError("mismatch requires reported != requested", "match")
            if not self.comparability_unresolved:
                raise RecordError(
                    "mismatch requires comparability_unresolved true",
                    "comparability_unresolved",
                )
        elif (
            self.match is IdentityMatch.RECOGNIZED_ALIAS
            and self.reported_model == self.requested_model
        ):
            raise RecordError(
                "recognized alias requires reported != requested", "match"
            )

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "requested_model": self.requested_model,
            "reported_model": self.reported_model,
            "reported_provider": self.reported_provider,
            "generation_id": self.generation_id,
            "match": self.match.value,
            "comparability_unresolved": self.comparability_unresolved,
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> IdentityObservation:
        result = cls(
            requested_model=reader.req_str("requested_model"),
            reported_model=reader.opt_str("reported_model"),
            reported_provider=reader.opt_str("reported_provider"),
            generation_id=reader.opt_str("generation_id"),
            match=reader.req_enum("match", IdentityMatch),
            comparability_unresolved=reader.req_bool("comparability_unresolved"),
        )
        reader.finish()
        return result


_EMPTY_ALIASES: Final[Mapping[str, frozenset[str]]] = MappingProxyType({})


def _validated_aliases(
    aliases: Mapping[str, frozenset[str]],
) -> Mapping[str, frozenset[str]]:
    if not isinstance(aliases, Mapping):
        raise RecordError("aliases must be a mapping", "aliases")
    copied: dict[str, frozenset[str]] = {}
    for key, values in aliases.items():
        if type(key) is not str or key == "":
            raise RecordError("alias keys must be non-empty strings", "aliases")
        if _has_credential_pattern(key) or _CONTROL_RE.search(key):
            raise CredentialError("credential-like value pattern", "aliases")
        if type(values) is not frozenset:
            raise RecordError("alias values must be frozensets", "aliases")
        checked: list[str] = []
        for value in values:
            if type(value) is not str or value == "":
                raise RecordError("alias members must be non-empty strings", "aliases")
            if _has_credential_pattern(value) or _CONTROL_RE.search(value):
                raise CredentialError("credential-like value pattern", "aliases")
            checked.append(value)
        copied[key] = frozenset(checked)
    return MappingProxyType(copied)


def compare_identity(
    requested: str,
    reported: str | None,
    *,
    aliases: Mapping[str, frozenset[str]] = _EMPTY_ALIASES,
    reported_provider: str | None = None,
    generation_id: str | None = None,
) -> IdentityObservation:
    """Compare requested and reported identity without runtime lookup.

    ``aliases`` maps a requested model id to a frozen set of documented
    equivalent reported ids.  The default is an empty read-only mapping.
    UNAVAILABLE (no reported model) is treated as unresolved comparability.
    """
    if type(requested) is not str or requested == "":
        raise RecordError("requested model must be a non-empty string", "requested")
    if reported is not None and type(reported) is not str:
        raise RecordError("reported model must be a string or null", "reported")
    alias_map = _validated_aliases(aliases)
    if reported is None:
        match = IdentityMatch.UNAVAILABLE
        unresolved = True
    elif reported == requested:
        match = IdentityMatch.EXACT
        unresolved = False
    elif reported in alias_map.get(requested, frozenset()):
        match = IdentityMatch.RECOGNIZED_ALIAS
        unresolved = False
    else:
        match = IdentityMatch.MISMATCH
        unresolved = True
    return IdentityObservation(
        requested_model=requested,
        reported_model=reported,
        reported_provider=reported_provider,
        generation_id=generation_id,
        match=match,
        comparability_unresolved=unresolved,
    )


def unverified_runtime_model(exchange_sha256: str | None) -> ObservedText:
    """Return the only M2 runtime identity: UNAVAILABLE.

    Provider-reported or simulated identity is never independently verified.
    When supplied, the exchange record hash is referenced in the reason text;
    ``evidence_sha256`` remains None as required by M1 ``ObservedText``.
    """
    if exchange_sha256 is None:
        reason = "provider-reported identity is not independently verified"
    else:
        digest = _require_sha256(exchange_sha256, "exchange_sha256")
        reason = (
            "provider-reported identity is not independently verified; "
            f"exchange record sha256 {digest}"
        )
    return ObservedText(status=EvidenceStatus.UNAVAILABLE, reason=reason)


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelRequest:
    """The exact frozen assignment prompt and linked requested configuration.

    Direct construction checks internal consistency and fingerprint formats.
    It cannot prove that a fingerprint belongs to the supplied text; use
    ``from_benchmark`` for that linkage.
    """

    assignment_text: str
    prompt_bytes: bytes
    prompt_sha256: str
    assignment_fingerprint: str
    benchmark_fingerprint: str
    configuration: ModelConfiguration
    configuration_fingerprint: str

    def __post_init__(self) -> None:
        if type(self.assignment_text) is not str or self.assignment_text == "":
            raise RecordError("assignment_text must be non-empty", "assignment_text")
        ensure_utf8(self.assignment_text, "assignment_text")
        if type(self.prompt_bytes) is not bytes:
            raise RecordError("prompt_bytes must be exact bytes", "prompt_bytes")
        try:
            expected = self.assignment_text.encode("utf-8")
        except UnicodeEncodeError:
            raise RecordError(
                "assignment_text is not valid UTF-8", "assignment_text"
            ) from None
        if self.prompt_bytes != expected:
            raise RecordError(
                "prompt_bytes must equal the UTF-8 assignment text", "prompt_bytes"
            )
        digest = _require_sha256(self.prompt_sha256, "prompt_sha256")
        if digest != sha256_hex(self.prompt_bytes):
            raise RecordError(
                "prompt_sha256 does not match prompt_bytes", "prompt_sha256"
            )
        _require_sha256(self.assignment_fingerprint, "assignment_fingerprint")
        _require_sha256(self.benchmark_fingerprint, "benchmark_fingerprint")
        if not isinstance(self.configuration, ModelConfiguration):
            raise RecordError("expected a ModelConfiguration", "configuration")
        fingerprint = _require_sha256(
            self.configuration_fingerprint, "configuration_fingerprint"
        )
        if fingerprint != self.configuration.configuration_fingerprint():
            raise RecordError(
                "configuration_fingerprint does not match configuration",
                "configuration_fingerprint",
            )
        if self.configuration.runtime_model.status is not EvidenceStatus.UNAVAILABLE:
            raise RecordError(
                "initial runtime_model must be UNAVAILABLE",
                "configuration.runtime_model.status",
            )

    @classmethod
    def from_benchmark(
        cls,
        definition: BenchmarkDefinition,
        configuration: ModelConfiguration,
    ) -> ModelRequest:
        """Build a request with fingerprints taken from ``definition``."""
        if not isinstance(definition, BenchmarkDefinition):
            raise RecordError("expected a BenchmarkDefinition", "definition")
        prompt_bytes = definition.assignment_text.encode("utf-8")
        return cls(
            assignment_text=definition.assignment_text,
            prompt_bytes=prompt_bytes,
            prompt_sha256=sha256_hex(prompt_bytes),
            assignment_fingerprint=definition.assignment_fingerprint(),
            benchmark_fingerprint=definition.benchmark_fingerprint(),
            configuration=configuration,
            configuration_fingerprint=configuration.configuration_fingerprint(),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class NormalizedResponse:
    """Normalized response evidence.

    This record never holds reasoning text.  The answer is model content and
    is not pattern-scanned for credentials; known-secret detection and N16
    withholding happen upstream.  ``answer_complete`` is only a local claim
    here; the exchange record additionally requires EXACT response fidelity
    and no failure before treating it as complete candidate material.
    """

    classification: ResponseClassification
    answer: str | None = field(repr=False)
    answer_complete: bool
    reasoning_present: bool
    reasoning_len: int | None
    finish_reason: str | None
    native_finish_reason: str | None

    def __post_init__(self) -> None:
        if not isinstance(self.classification, ResponseClassification):
            raise RecordError("expected a ResponseClassification", "classification")
        if self.answer is not None:
            if type(self.answer) is not str:
                raise RecordError("answer must be a string or null", "answer")
            ensure_utf8(self.answer, "answer")
            # The normalized answer, like body_b64, is model content and is
            # not pattern-scanned by the record validator.
            if len(self.answer.encode("utf-8")) > MAX_ANSWER_BYTES:
                raise RecordError("answer exceeds the 1 MiB limit", "answer")
        if type(self.answer_complete) is not bool:
            raise RecordError("answer_complete must be a bool", "answer_complete")
        if self.answer is None and self.answer_complete:
            raise RecordError("null answer cannot be complete", "answer_complete")
        if type(self.reasoning_present) is not bool:
            raise RecordError("reasoning_present must be a bool", "reasoning_present")
        if self.reasoning_len is not None and (
            type(self.reasoning_len) is not int or self.reasoning_len < 0
        ):
            raise RecordError(
                "reasoning_len must be a non-negative integer or null",
                "reasoning_len",
            )
        if self.finish_reason is not None:
            _require_token(self.finish_reason, "finish_reason")
        if self.native_finish_reason is not None:
            _require_token(self.native_finish_reason, "native_finish_reason")


@dataclass(frozen=True, slots=True, kw_only=True)
class AdapterFailure:
    """Provider-neutral failure details safe for exchange publication."""

    category: FailureCategory
    http_status: int | None = None
    error_type: str | None = None
    limit_source: str | None = None
    provider_code: str | None = None
    retry_after_s: int | None = None
    charge_status: ChargeStatus = ChargeStatus.UNKNOWN
    halt_advised: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.category, FailureCategory):
            raise RecordError("expected a FailureCategory", "category")
        if self.http_status is not None and (
            type(self.http_status) is not int or not 100 <= self.http_status <= 599
        ):
            raise RecordError("http_status must be in 100..599 or null", "http_status")
        if self.error_type is not None:
            _require_token(self.error_type, "error_type")
        if self.limit_source is not None:
            _require_token(self.limit_source, "limit_source")
        if self.provider_code is not None:
            _require_provider_code(self.provider_code, "provider_code")
        if self.retry_after_s is not None and (
            type(self.retry_after_s) is not int or not 0 <= self.retry_after_s <= 86400
        ):
            raise RecordError(
                "retry_after_s must be in 0..86400 or null", "retry_after_s"
            )
        if not isinstance(self.charge_status, ChargeStatus):
            raise RecordError("expected a ChargeStatus", "charge_status")
        if self.charge_status is ChargeStatus.NOT_SENT and self.http_status is not None:
            raise RecordError("NOT_SENT cannot have HTTP status", "http_status")
        if type(self.halt_advised) is not bool:
            raise RecordError("halt_advised must be a bool", "halt_advised")

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "category": self.category.value,
            "http_status": self.http_status,
            "error_type": self.error_type,
            "limit_source": self.limit_source,
            "provider_code": self.provider_code,
            "retry_after_s": self.retry_after_s,
            "charge_status": self.charge_status.value,
            "halt_advised": self.halt_advised,
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> AdapterFailure:
        result = cls(
            category=reader.req_enum("category", FailureCategory),
            http_status=reader.opt_int("http_status", minimum=100),
            error_type=reader.opt_str("error_type"),
            limit_source=reader.opt_str("limit_source"),
            provider_code=reader.opt_str("provider_code"),
            retry_after_s=reader.opt_int("retry_after_s", minimum=0),
            charge_status=reader.req_enum("charge_status", ChargeStatus),
            halt_advised=reader.req_bool("halt_advised"),
        )
        reader.finish()
        return result
