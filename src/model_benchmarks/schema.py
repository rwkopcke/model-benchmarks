"""Foundational record schemas for the model-benchmarks harness.

All records are immutable, keyword-only dataclasses.  Validation happens in
``__post_init__`` so programmatic construction and deserialization enforce
identical invariants.  Nested JSON settings are deep-frozen into read-only
mappings and tuples.

Enum values are lowercase strings, except ``Unit.USD`` (``"USD"``), to match
common reporting conventions.  ``RecordType`` currently contains only the two
M1b-1 record types; M1b-2 must extend it before adding trial records.

Top-level records serialize with ``record_type`` and ``schema_version``.
``from_json_obj`` consumes and validates that envelope, then consumes the
remaining fields and calls ``ObjectReader.finish()``.

Top-level constructors enforce the invariant **constructed ⇒ dumpable ⇒
loadable by the default loader**: their ``__post_init__`` methods verify that
the complete pretty serialization fits within ``MAX_INPUT_BYTES``.  Constructors
also apply the shared UTF-8, integer-digit, and monetary-magnitude limits so
programmatic values cannot be accepted and then fail during serialization or
default loading.
"""

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from itertools import pairwise
from types import MappingProxyType
from typing import Final, Self, cast

from model_benchmarks.errors import (
    CredentialError,
    RecordError,
    UnsupportedSchemaError,
)
from model_benchmarks.jsonio import MAX_PARAMETER_DEPTH as MAX_PARAMETER_DEPTH
from model_benchmarks.jsonio import (
    FrozenJSON,
    JSONValue,
    ObjectReader,
    decode_decimal,
    dumps_pretty,
    encode_decimal,
    ensure_decimal_bounds,
    ensure_int_digits,
    ensure_utf8,
    fingerprint,
    has_credential_value_pattern,
    loads_strict,
    redact_path_key,
)

SCHEMA_VERSION: Final = 1
SUPPORTED_SCHEMA_VERSIONS: Final = frozenset({1})

_BENCHMARK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_KEY_SEPARATOR_RE = re.compile(r"[^0-9A-Za-z]+")
_CAMEL_ACRONYM_RE = re.compile(r"([A-Z]+)([A-Z][a-z])")
_CAMEL_WORD_RE = re.compile(r"([a-z0-9])([A-Z])")

_CREDENTIAL_TOKENS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "credential",
        "credentials",
        "cookie",
        "authorization",
        "apikey",
    }
)
_CREDENTIAL_PAIRS = frozenset(
    {
        ("api", "key"),
        ("access", "token"),
        ("refresh", "token"),
        ("auth", "token"),
        ("private", "key"),
        ("client", "secret"),
        ("session", "token"),
    }
)


class BenchmarkCategory(StrEnum):
    """Benchmark categories; serialized values are lowercase ``b1``-``b4``."""

    B1 = "b1"
    B2 = "b2"
    B3 = "b3"
    B4 = "b4"


class Unit(StrEnum):
    TOKENS = "tokens"
    USD = "USD"
    NANOSECONDS = "ns"


class MeasurementStatus(StrEnum):
    MEASURED = "measured"
    REPORTED = "reported"
    ESTIMATED = "estimated"
    UNAVAILABLE = "unavailable"


class EvidenceStatus(StrEnum):
    VERIFIED = "verified"
    UNAVAILABLE = "unavailable"


class ArtifactKind(StrEnum):
    PROMPT = "prompt"
    RAW_RESPONSE = "raw_response"
    CANDIDATE_CODE = "candidate_code"
    CORRECTION_FEEDBACK = "correction_feedback"
    TEST_EVIDENCE = "test_evidence"
    OTHER = "other"


class AcceptanceOutcome(StrEnum):
    PASS = "pass"
    FAIL = "fail"
    NOT_EVALUATED = "not_evaluated"


class RecordType(StrEnum):
    BENCHMARK_DEFINITION = "benchmark_definition"
    MODEL_CONFIGURATION = "model_configuration"


def _join_path(path: str, key: str) -> str:
    return f"{path}.{key}" if path else key


def _index_path(path: str, index: int) -> str:
    return f"{path}[{index}]" if path else f"[{index}]"


def _require_nonempty_str(value: object, path: str) -> str:
    if type(value) is not str:
        raise RecordError("expected a string", path)
    if value == "":
        raise RecordError("string must be non-empty", path)
    ensure_utf8(value, path)
    return value


def _require_meaningful_str(value: object, path: str) -> str:
    result = _require_nonempty_str(value, path)
    if result.strip() == "":
        raise RecordError("string must contain non-whitespace text", path)
    return result


def _require_sha256(value: object, path: str) -> str:
    if type(value) is not str:
        raise RecordError("expected a SHA-256 hex string", path)
    if _SHA256_RE.fullmatch(value) is None:
        raise RecordError("expected 64 lowercase hex characters", path)
    return value


def _require_identifier(value: object, path: str) -> str:
    if type(value) is not str:
        raise RecordError("expected an identifier string", path)
    if _IDENTIFIER_RE.fullmatch(value) is None:
        raise RecordError("invalid identifier", path)
    return value


def _require_int(value: object, path: str, *, minimum: int) -> int:
    if type(value) is not int:
        raise RecordError("expected an integer", path)
    ensure_int_digits(value, path)
    if value < minimum:
        raise RecordError(f"integer must be at least {minimum}", path)
    return value


def _require_decimal(value: object, path: str) -> Decimal:
    if not isinstance(value, Decimal):
        raise RecordError("expected a Decimal", path)
    if not value.is_finite():
        raise RecordError("decimal value must be finite", path)
    if value.is_signed():
        raise RecordError("decimal value must be non-negative", path)
    ensure_decimal_bounds(value, path)
    return value


def _thaw_json(value: object, path: str) -> JSONValue:
    if value is None or type(value) is bool:
        return cast(JSONValue, value)
    if type(value) is int:
        ensure_int_digits(value, path)
        return cast(JSONValue, value)
    if type(value) is str:
        ensure_utf8(value, path)
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise RecordError("non-finite float is not allowed", path)
        return value
    if isinstance(value, Mapping):
        result: dict[str, JSONValue] = {}
        for key, item in cast(Mapping[object, object], value).items():
            if type(key) is not str:
                raise RecordError("object key must be a string", path)
            child_path = _join_path(path, redact_path_key(key))
            ensure_utf8(key, child_path)
            result[key] = _thaw_json(item, child_path)
        return result
    if type(value) in (list, tuple):
        return [
            _thaw_json(item, _index_path(path, index))
            for index, item in enumerate(cast(Sequence[object], value))
        ]
    raise RecordError("unsupported value type for JSON", path)


def _key_tokens(key: str) -> list[str]:
    spaced = _KEY_SEPARATOR_RE.sub(" ", key)
    spaced = _CAMEL_ACRONYM_RE.sub(r"\1 \2", spaced)
    spaced = _CAMEL_WORD_RE.sub(r"\1 \2", spaced)
    return [token.lower() for token in spaced.split()]


def _is_credential_key(key: str) -> bool:
    if has_credential_value_pattern(key):
        return True
    tokens = _key_tokens(key)
    if not tokens:
        return False
    if any(token in _CREDENTIAL_TOKENS for token in tokens):
        return True
    if tokens == ["token"]:
        return True
    if "bearer" in tokens:
        return True
    return any(
        (first, second) in _CREDENTIAL_PAIRS for first, second in pairwise(tokens)
    )


def _check_credentials(value: object, path: str, seen: set[int]) -> None:
    if type(value) is str:
        if has_credential_value_pattern(value):
            raise CredentialError("credential-like value pattern", path)
        return
    if isinstance(value, Mapping):
        identity = id(value)
        if identity in seen:
            return
        seen.add(identity)
        try:
            for key, item in cast(Mapping[object, object], value).items():
                if type(key) is str:
                    if _is_credential_key(key):
                        raise CredentialError(
                            "credential-like key name",
                            _join_path(path, "<redacted>"),
                        )
                    child = _join_path(path, redact_path_key(key))
                else:
                    child = path
                _check_credentials(item, child, seen)
        finally:
            seen.remove(identity)
        return
    if type(value) in (list, tuple):
        identity = id(value)
        if identity in seen:
            return
        seen.add(identity)
        try:
            for index, item in enumerate(cast(Sequence[object], value)):
                _check_credentials(item, _index_path(path, index), seen)
        finally:
            seen.remove(identity)


def check_no_credentials(value: object, path: str) -> None:
    """Reject credential-like keys and string values in nested JSON.

    Key names are lowercased and split on non-alphanumerics and camelCase
    boundaries.  A key is rejected when its tokens contain ``password``,
    ``passwd``, ``secret``, ``credential``, ``credentials``, ``cookie``,
    ``authorization`` or ``apikey``; when they contain an adjacent pair
    ``api key``, ``access token``, ``refresh token``, ``auth token``,
    ``private key``, ``client secret`` or ``session token``; when any token
    is ``bearer``; or when the whole key is exactly ``token``.  Thus
    ``author``, ``max_tokens``,
    ``max_completion_tokens``, ``token_limit``, ``top_p`` and ``temperature``
    are allowed.

    String values are rejected when they match a small set of recognizable
    credential forms: an ``sk-`` prefix followed by at least 16 key
    characters, a ``Bearer `` prefix followed by non-space text, ``ghp_`` or
    ``github_pat_`` tokens, an ``AKIA`` access-key id, or a PEM private-key
    header.  Errors contain only the path and match category.
    """
    _check_credentials(value, path, set())


def _freeze_json(value: object, path: str, *, depth: int, seen: set[int]) -> FrozenJSON:
    if value is None or type(value) is bool:
        return cast(FrozenJSON, value)
    if type(value) is int:
        ensure_int_digits(value, path)
        return cast(FrozenJSON, value)
    if type(value) is str:
        ensure_utf8(value, path)
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise RecordError("non-finite float is not allowed", path)
        return value
    if isinstance(value, Mapping):
        if depth + 1 > MAX_PARAMETER_DEPTH:
            raise RecordError("maximum parameter nesting depth exceeded", path)
        identity = id(value)
        if identity in seen:
            raise RecordError("cyclic value is not allowed", path)
        seen.add(identity)
        try:
            result: dict[str, FrozenJSON] = {}
            for key, item in cast(Mapping[object, object], value).items():
                if type(key) is not str:
                    raise RecordError("setting name must be a string", path)
                # Key credential checks must precede all child-path creation
                # and recursion so no later error can echo a sensitive key.
                if _is_credential_key(key):
                    raise CredentialError(
                        "credential-like key name",
                        _join_path(path, "<redacted>"),
                    )
                if key == "":
                    raise RecordError(
                        "setting name must be non-empty", _join_path(path, key)
                    )
                child_path = _join_path(path, redact_path_key(key))
                ensure_utf8(key, child_path)
                result[key] = _freeze_json(item, child_path, depth=depth + 1, seen=seen)
            return MappingProxyType(result)
        finally:
            seen.remove(identity)
    if type(value) in (list, tuple):
        if depth + 1 > MAX_PARAMETER_DEPTH:
            raise RecordError("maximum parameter nesting depth exceeded", path)
        identity = id(value)
        if identity in seen:
            raise RecordError("cyclic value is not allowed", path)
        seen.add(identity)
        try:
            return tuple(
                _freeze_json(item, _index_path(path, index), depth=depth + 1, seen=seen)
                for index, item in enumerate(cast(Sequence[object], value))
            )
        finally:
            seen.remove(identity)
    raise RecordError("unsupported setting value type", path)


def _freeze_parameters(value: object, path: str) -> Mapping[str, FrozenJSON]:
    if not isinstance(value, Mapping):
        raise RecordError("expected an object", path)
    frozen = _freeze_json(value, path, depth=0, seen=set())
    check_no_credentials(frozen, path)
    return cast(Mapping[str, FrozenJSON], frozen)


@dataclass(frozen=True, slots=True, kw_only=True)
class Measurement:
    """One measured, reported, estimated, or unavailable quantity.

    USD values preserve the exact ``Decimal`` representation.  Dataclass
    equality uses ``Decimal`` equality, so ``Decimal("1.5")`` and
    ``Decimal("1.50")`` compare equal even though their serialized forms and
    fingerprints differ (fingerprints are the identity for integrity
    purposes).  Values are not normalized.
    """

    unit: Unit
    status: MeasurementStatus
    value: int | Decimal | None = None
    source: str | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.unit, Unit):
            raise RecordError("expected a Unit", "unit")
        if not isinstance(self.status, MeasurementStatus):
            raise RecordError("expected a MeasurementStatus", "status")
        if self.source is not None:
            _require_nonempty_str(self.source, "source")
        if self.reason is not None:
            _require_meaningful_str(self.reason, "reason")

        if self.status is MeasurementStatus.UNAVAILABLE:
            if self.value is not None:
                raise RecordError(
                    "unavailable measurement must not have a value", "value"
                )
            if self.reason is None:
                raise RecordError("unavailable measurement requires a reason", "reason")
            return

        if self.value is None:
            raise RecordError("measurement requires a value", "value")
        if self.source is None:
            raise RecordError("measurement requires a source", "source")

        if self.unit in (Unit.TOKENS, Unit.NANOSECONDS):
            if type(self.value) is not int:
                raise RecordError("token/nanosecond value must be an integer", "value")
            _require_int(self.value, "value", minimum=0)
        else:
            _require_decimal(self.value, "value")

    @classmethod
    def unavailable(cls, unit: Unit, reason: str) -> Self:
        return cls(
            unit=unit,
            status=MeasurementStatus.UNAVAILABLE,
            value=None,
            source=None,
            reason=reason,
        )

    def to_json_obj(self) -> dict[str, JSONValue]:
        value: JSONValue = None
        if self.value is not None:
            if self.unit is Unit.USD:
                value = encode_decimal(cast(Decimal, self.value), "value")
            else:
                value = cast(int, self.value)
        return {
            "unit": self.unit.value,
            "status": self.status.value,
            "value": value,
            "source": self.source,
            "reason": self.reason,
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        unit = reader.req_enum("unit", Unit)
        status = reader.req_enum("status", MeasurementStatus)
        raw_value = reader.req_value("value")
        source = reader.opt_str("source")
        reason = reader.opt_str("reason")

        value: int | Decimal | None
        if raw_value is None:
            value = None
        elif unit is Unit.USD:
            if type(raw_value) is not str:
                raise RecordError(
                    "expected a decimal string", reader.field_path("value")
                )
            value = decode_decimal(raw_value, reader.field_path("value"))
        else:
            if type(raw_value) is not int:
                raise RecordError("expected an integer", reader.field_path("value"))
            value = raw_value

        result = cls(
            unit=unit,
            status=status,
            value=value,
            source=source,
            reason=reason,
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class TokenUsage:
    """Token measurements for input, output, cached, and reasoning tokens."""

    input: Measurement
    output: Measurement
    cached: Measurement
    reasoning: Measurement

    def __post_init__(self) -> None:
        for name, measurement in (
            ("input", self.input),
            ("output", self.output),
            ("cached", self.cached),
            ("reasoning", self.reasoning),
        ):
            if not isinstance(measurement, Measurement):
                raise RecordError("expected a Measurement", name)
            if measurement.unit is not Unit.TOKENS:
                raise RecordError("token usage requires unit 'tokens'", f"{name}.unit")

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "input": self.input.to_json_obj(),
            "output": self.output.to_json_obj(),
            "cached": self.cached.to_json_obj(),
            "reasoning": self.reasoning.to_json_obj(),
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        result = cls(
            input=Measurement.from_json_obj(reader.req_obj("input")),
            output=Measurement.from_json_obj(reader.req_obj("output")),
            cached=Measurement.from_json_obj(reader.req_obj("cached")),
            reasoning=Measurement.from_json_obj(reader.req_obj("reasoning")),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class CostRecord:
    """Actual and estimated costs, kept explicitly separate."""

    actual: Measurement
    estimated: Measurement
    pricing_reference: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.actual, Measurement):
            raise RecordError("expected a Measurement", "actual")
        if not isinstance(self.estimated, Measurement):
            raise RecordError("expected a Measurement", "estimated")
        if self.actual.unit is not Unit.USD:
            raise RecordError("actual cost requires unit 'USD'", "actual.unit")
        if self.actual.status not in (
            MeasurementStatus.REPORTED,
            MeasurementStatus.MEASURED,
            MeasurementStatus.UNAVAILABLE,
        ):
            raise RecordError("invalid actual-cost status", "actual.status")
        if self.estimated.unit is not Unit.USD:
            raise RecordError("estimated cost requires unit 'USD'", "estimated.unit")
        if self.estimated.status not in (
            MeasurementStatus.ESTIMATED,
            MeasurementStatus.UNAVAILABLE,
        ):
            raise RecordError("invalid estimated-cost status", "estimated.status")
        if self.pricing_reference is not None:
            _require_nonempty_str(self.pricing_reference, "pricing_reference")

        if self.estimated.status is MeasurementStatus.UNAVAILABLE:
            if self.pricing_reference is not None:
                raise RecordError(
                    "unavailable estimate must not have a pricing reference",
                    "pricing_reference",
                )
        elif self.pricing_reference is None:
            raise RecordError(
                "estimated cost requires a pricing reference", "pricing_reference"
            )

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "actual": self.actual.to_json_obj(),
            "estimated": self.estimated.to_json_obj(),
            "pricing_reference": self.pricing_reference,
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        result = cls(
            actual=Measurement.from_json_obj(reader.req_obj("actual")),
            estimated=Measurement.from_json_obj(reader.req_obj("estimated")),
            pricing_reference=reader.opt_str("pricing_reference"),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class ObservedText:
    """Observed text with structural evidence linkage.

    An evidence hash establishes linkage to a stored artifact, not proof that
    the text was produced by an actual execution.
    """

    status: EvidenceStatus
    value: str | None = None
    reason: str | None = None
    evidence_sha256: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, EvidenceStatus):
            raise RecordError("expected an EvidenceStatus", "status")
        if self.status is EvidenceStatus.VERIFIED:
            _require_nonempty_str(self.value, "value")
            _require_sha256(self.evidence_sha256, "evidence_sha256")
            if self.reason is not None:
                raise RecordError(
                    "verified observation must not have a reason", "reason"
                )
            return
        if self.value is not None:
            raise RecordError("unavailable observation must not have a value", "value")
        if self.evidence_sha256 is not None:
            raise RecordError(
                "unavailable observation must not have evidence", "evidence_sha256"
            )
        _require_meaningful_str(self.reason, "reason")

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "status": self.status.value,
            "value": self.value,
            "reason": self.reason,
            "evidence_sha256": self.evidence_sha256,
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        result = cls(
            status=reader.req_enum("status", EvidenceStatus),
            value=reader.opt_str("value"),
            reason=reader.opt_str("reason"),
            evidence_sha256=reader.opt_str("evidence_sha256"),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class ArtifactRef:
    """Reference to a stored artifact by content hash and size."""

    sha256: str
    size_bytes: int
    kind: ArtifactKind
    media_type: str

    def __post_init__(self) -> None:
        _require_sha256(self.sha256, "sha256")
        _require_int(self.size_bytes, "size_bytes", minimum=0)
        if not isinstance(self.kind, ArtifactKind):
            raise RecordError("expected an ArtifactKind", "kind")
        _require_nonempty_str(self.media_type, "media_type")

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
            "kind": self.kind.value,
            "media_type": self.media_type,
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        result = cls(
            sha256=reader.req_str("sha256"),
            size_bytes=reader.req_int("size_bytes", minimum=0),
            kind=reader.req_enum("kind", ArtifactKind),
            media_type=reader.req_str("media_type"),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class AcceptanceReference:
    """Reference to hidden acceptance assets by suite and hash only.

    ``hidden_assets_sha256`` is 64 lowercase hex characters, matching the
    canonical form of every other SHA-256 field.
    """

    suite_id: str
    suite_revision: int
    scoring_revision: int
    hidden_assets_sha256: str

    def __post_init__(self) -> None:
        _require_identifier(self.suite_id, "suite_id")
        _require_int(self.suite_revision, "suite_revision", minimum=1)
        _require_int(self.scoring_revision, "scoring_revision", minimum=1)
        _require_sha256(self.hidden_assets_sha256, "hidden_assets_sha256")

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "suite_id": self.suite_id,
            "suite_revision": self.suite_revision,
            "scoring_revision": self.scoring_revision,
            "hidden_assets_sha256": self.hidden_assets_sha256,
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        result = cls(
            suite_id=reader.req_str("suite_id"),
            suite_revision=reader.req_int("suite_revision", minimum=1),
            scoring_revision=reader.req_int("scoring_revision", minimum=1),
            hidden_assets_sha256=reader.req_str("hidden_assets_sha256"),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class Finding:
    """A defect or policy violation supported by optional evidence."""

    code: str
    description: str
    evidence_sha256: str | None = None

    def __post_init__(self) -> None:
        _require_identifier(self.code, "code")
        _require_meaningful_str(self.description, "description")
        if self.evidence_sha256 is not None:
            _require_sha256(self.evidence_sha256, "evidence_sha256")

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "code": self.code,
            "description": self.description,
            "evidence_sha256": self.evidence_sha256,
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        result = cls(
            code=reader.req_str("code"),
            description=reader.req_str("description"),
            evidence_sha256=reader.opt_str("evidence_sha256"),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class VerificationResult:
    """Structural summary of an independent acceptance run.

    ``PASS`` is a completed positive determination: test evidence is required,
    every test must have executed and passed, and no blocking defect or policy
    violation may be present.  ``FAIL`` is a completed negative determination
    and requires a failure basis: at least one failed test, a blocking defect,
    or a policy violation.  Without evidence only pass/fail counts are forced
    to zero, so a no-evidence ``FAIL`` must carry a blocking defect or policy
    violation.

    ``NOT_EVALUATED`` means that no completed acceptance determination exists;
    it must not be interpreted as a candidate correctness failure.  Without
    evidence it requires an unavailable reason.  With evidence it is valid only
    for partial or empty execution (``unexecuted > 0`` or ``total == 0``);
    evidence showing that every test executed is a completed determination and
    must be represented as ``PASS`` or ``FAIL``.  Findings may be preserved on
    ``NOT_EVALUATED``.

    Structural validity is not proof of execution.  Trusted outcomes must come
    from the future verification controller (M5); this record only enforces
    internal consistency.
    """

    suite_id: str
    suite_revision: int
    scoring_revision: int
    total: int
    passed: int
    failed: int
    unexecuted: int
    outcome: AcceptanceOutcome
    evidence: ArtifactRef | None = None
    unavailable_reason: str | None = None
    blocking_defects: Sequence[Finding] = ()
    policy_violations: Sequence[Finding] = ()

    def __post_init__(self) -> None:
        _require_identifier(self.suite_id, "suite_id")
        _require_int(self.suite_revision, "suite_revision", minimum=1)
        _require_int(self.scoring_revision, "scoring_revision", minimum=1)
        _require_int(self.total, "total", minimum=0)
        _require_int(self.passed, "passed", minimum=0)
        _require_int(self.failed, "failed", minimum=0)
        _require_int(self.unexecuted, "unexecuted", minimum=0)
        if not isinstance(self.outcome, AcceptanceOutcome):
            raise RecordError("expected an AcceptanceOutcome", "outcome")
        if self.evidence is not None:
            if not isinstance(self.evidence, ArtifactRef):
                raise RecordError("expected an ArtifactRef", "evidence")
            if self.evidence.kind is not ArtifactKind.TEST_EVIDENCE:
                raise RecordError(
                    "verification evidence must have kind 'test_evidence'",
                    "evidence.kind",
                )
        if self.unavailable_reason is not None:
            _require_meaningful_str(self.unavailable_reason, "unavailable_reason")

        blocking = _freeze_findings(self.blocking_defects, "blocking_defects")
        violations = _freeze_findings(self.policy_violations, "policy_violations")
        object.__setattr__(self, "blocking_defects", blocking)
        object.__setattr__(self, "policy_violations", violations)

        if self.passed + self.failed + self.unexecuted != self.total:
            raise RecordError("passed + failed + unexecuted must equal total", "total")

        if self.evidence is None:
            if self.unavailable_reason is None:
                raise RecordError(
                    "missing evidence requires an unavailable reason",
                    "unavailable_reason",
                )
            if self.outcome is AcceptanceOutcome.PASS:
                raise RecordError("PASS requires evidence", "outcome")
            if self.passed != 0 or self.failed != 0:
                raise RecordError("counts without evidence must be zero", "passed")
        elif self.unavailable_reason is not None:
            raise RecordError(
                "evidence and unavailable reason are mutually exclusive",
                "unavailable_reason",
            )

        if self.outcome is AcceptanceOutcome.PASS:
            if self.evidence is None:
                raise RecordError("PASS requires evidence", "evidence")
            if self.failed != 0 or self.unexecuted != 0:
                raise RecordError(
                    "PASS requires zero failed and unexecuted counts", "outcome"
                )
            if self.passed != self.total or self.total <= 0:
                raise RecordError("PASS requires passed == total > 0", "outcome")
            if blocking:
                raise RecordError(
                    "PASS must not have blocking defects", "blocking_defects"
                )
            if violations:
                raise RecordError(
                    "PASS must not have policy violations", "policy_violations"
                )
        elif self.outcome is AcceptanceOutcome.FAIL:
            if self.failed == 0 and not blocking and not violations:
                raise RecordError(
                    "FAIL requires failed > 0, a blocking defect, or a policy "
                    "violation",
                    "outcome",
                )
        elif (
            self.outcome is AcceptanceOutcome.NOT_EVALUATED
            and self.evidence is not None
            and self.unexecuted == 0
            and self.total > 0
        ):
            raise RecordError(
                "NOT_EVALUATED with evidence requires partial or empty execution",
                "outcome",
            )

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "suite_id": self.suite_id,
            "suite_revision": self.suite_revision,
            "scoring_revision": self.scoring_revision,
            "total": self.total,
            "passed": self.passed,
            "failed": self.failed,
            "unexecuted": self.unexecuted,
            "outcome": self.outcome.value,
            "evidence": None if self.evidence is None else self.evidence.to_json_obj(),
            "unavailable_reason": self.unavailable_reason,
            "blocking_defects": [
                finding.to_json_obj() for finding in self.blocking_defects
            ],
            "policy_violations": [
                finding.to_json_obj() for finding in self.policy_violations
            ],
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        evidence = reader.opt_obj("evidence")
        defects = reader.req_list("blocking_defects")
        violations = reader.req_list("policy_violations")
        result = cls(
            suite_id=reader.req_str("suite_id"),
            suite_revision=reader.req_int("suite_revision", minimum=1),
            scoring_revision=reader.req_int("scoring_revision", minimum=1),
            total=reader.req_int("total", minimum=0),
            passed=reader.req_int("passed", minimum=0),
            failed=reader.req_int("failed", minimum=0),
            unexecuted=reader.req_int("unexecuted", minimum=0),
            outcome=reader.req_enum("outcome", AcceptanceOutcome),
            evidence=None if evidence is None else ArtifactRef.from_json_obj(evidence),
            unavailable_reason=reader.opt_str("unavailable_reason"),
            blocking_defects=[
                Finding.from_json_obj(
                    _as_object_reader(item, _index_path("blocking_defects", index))
                )
                for index, item in enumerate(defects)
            ],
            policy_violations=[
                Finding.from_json_obj(
                    _as_object_reader(item, _index_path("policy_violations", index))
                )
                for index, item in enumerate(violations)
            ],
        )
        reader.finish()
        return result


def _freeze_findings(value: Sequence[Finding], path: str) -> tuple[Finding, ...]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise RecordError("expected an array of findings", path)
    result: list[Finding] = []
    for index, item in enumerate(value):
        if not isinstance(item, Finding):
            raise RecordError("expected a Finding", _index_path(path, index))
        result.append(item)
    return tuple(result)


def _as_object_reader(value: JSONValue, path: str) -> ObjectReader:
    if type(value) is not dict:
        raise RecordError("expected an object", path)
    return ObjectReader(value, path)


def _consume_envelope(reader: ObjectReader, expected: RecordType) -> None:
    """Consume and validate the top-level record envelope.

    A non-integer or unsupported ``schema_version`` raises
    ``UnsupportedSchemaError`` (including boolean and string values), as does
    an unknown or mismatched ``record_type``.
    """
    record_type = reader.req_str("record_type")
    if record_type != expected.value:
        raise UnsupportedSchemaError(
            f"expected record_type '{expected.value}'",
            reader.field_path("record_type"),
        )
    raw_version = reader.req_value("schema_version")
    if type(raw_version) is not int:
        raise UnsupportedSchemaError(
            "schema_version must be an integer",
            reader.field_path("schema_version"),
        )
    if raw_version not in SUPPORTED_SCHEMA_VERSIONS:
        raise UnsupportedSchemaError(
            "unsupported schema_version", reader.field_path("schema_version")
        )


def _freeze_requirements(value: Sequence[str], path: str) -> tuple[str, ...]:
    if type(value) not in (list, tuple):
        raise RecordError("expected an array of strings", path)
    result: list[str] = []
    for index, item in enumerate(value):
        result.append(_require_nonempty_str(item, _index_path(path, index)))
    return tuple(result)


@dataclass(frozen=True, slots=True, kw_only=True)
class BenchmarkDefinition:
    """Versioned benchmark definition with public assignment material.

    The assignment fingerprint is SHA-256 over canonical JSON of
    ``{"fingerprint_kind": "assignment", "content": {...}}`` where content
    is the public assignment material.  The benchmark fingerprint uses the
    same wrapper with kind ``"benchmark"`` and content that also includes
    ``acceptance``.  The record fingerprint is the canonical full record,
    including ``record_type`` and ``schema_version``.
    """

    benchmark_id: str
    revision: int
    category: BenchmarkCategory
    title: str
    assignment_text: str
    requirements: Sequence[str]
    acceptance: AcceptanceReference

    def __post_init__(self) -> None:
        if (
            type(self.benchmark_id) is not str
            or _BENCHMARK_ID_RE.fullmatch(self.benchmark_id) is None
        ):
            raise RecordError("invalid benchmark_id", "benchmark_id")
        _require_int(self.revision, "revision", minimum=1)
        if not isinstance(self.category, BenchmarkCategory):
            raise RecordError("expected a BenchmarkCategory", "category")
        _require_nonempty_str(self.title, "title")
        _require_nonempty_str(self.assignment_text, "assignment_text")
        requirements = _freeze_requirements(self.requirements, "requirements")
        object.__setattr__(self, "requirements", requirements)
        if not isinstance(self.acceptance, AcceptanceReference):
            raise RecordError("expected an AcceptanceReference", "acceptance")
        # Construction implies the default pretty dump is within the default
        # loader's byte limit.  Compute it once here to reject impossible
        # top-level records before they can be stored or fingerprinted.
        dumps_pretty(self.to_json_obj())

    def _assignment_content(self) -> dict[str, JSONValue]:
        return {
            "benchmark_id": self.benchmark_id,
            "revision": self.revision,
            "category": self.category.value,
            "title": self.title,
            "assignment_text": self.assignment_text,
            "requirements": list(self.requirements),
        }

    def _benchmark_content(self) -> dict[str, JSONValue]:
        content = self._assignment_content()
        content["acceptance"] = self.acceptance.to_json_obj()
        return content

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "record_type": RecordType.BENCHMARK_DEFINITION.value,
            "schema_version": SCHEMA_VERSION,
            **self._benchmark_content(),
        }

    def assignment_fingerprint(self) -> str:
        """Hash public assignment material only, with kind separation."""
        return fingerprint(
            {
                "fingerprint_kind": "assignment",
                "content": self._assignment_content(),
            }
        )

    def benchmark_fingerprint(self) -> str:
        """Hash all benchmark content except the record envelope."""
        return fingerprint(
            {
                "fingerprint_kind": "benchmark",
                "content": self._benchmark_content(),
            }
        )

    def record_fingerprint(self) -> str:
        """Hash the complete serialized record, including the envelope."""
        return fingerprint(self.to_json_obj())

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        _consume_envelope(reader, RecordType.BENCHMARK_DEFINITION)
        result = cls(
            benchmark_id=reader.req_str("benchmark_id"),
            revision=reader.req_int("revision", minimum=1),
            category=reader.req_enum("category", BenchmarkCategory),
            title=reader.req_str("title"),
            assignment_text=reader.req_str("assignment_text"),
            requirements=cast(list[str], reader.req_list("requirements")),
            acceptance=AcceptanceReference.from_json_obj(reader.req_obj("acceptance")),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class ModelConfiguration:
    """Requested model configuration and observed runtime identity.

    ``configuration_fingerprint`` covers only the requested configuration
    (provider, adapter, requested model, and parameters).  Runtime identity is
    deliberately excluded; it is covered by ``record_fingerprint``.  The
    configuration fingerprint is SHA-256 over canonical JSON of
    ``{"fingerprint_kind": "model_configuration", "content": {...}}``;
    the record fingerprint is the canonical full record.
    """

    provider: str
    adapter: str
    requested_model: str
    parameters: Mapping[str, object]
    runtime_model: ObservedText

    def __post_init__(self) -> None:
        _require_nonempty_str(self.provider, "provider")
        _require_nonempty_str(self.adapter, "adapter")
        _require_nonempty_str(self.requested_model, "requested_model")
        parameters = _freeze_parameters(self.parameters, "parameters")
        object.__setattr__(self, "parameters", parameters)
        if not isinstance(self.runtime_model, ObservedText):
            raise RecordError("expected an ObservedText", "runtime_model")
        # See BenchmarkDefinition: construction guarantees default
        # dump/load round-trip size compatibility.
        dumps_pretty(self.to_json_obj())

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "record_type": RecordType.MODEL_CONFIGURATION.value,
            "schema_version": SCHEMA_VERSION,
            "provider": self.provider,
            "adapter": self.adapter,
            "requested_model": self.requested_model,
            "parameters": _thaw_json(self.parameters, "parameters"),
            "runtime_model": self.runtime_model.to_json_obj(),
        }

    def configuration_fingerprint(self) -> str:
        """Hash the requested configuration only, with kind separation."""
        return fingerprint(
            {
                "fingerprint_kind": "model_configuration",
                "content": {
                    "provider": self.provider,
                    "adapter": self.adapter,
                    "requested_model": self.requested_model,
                    "parameters": _thaw_json(self.parameters, "parameters"),
                },
            }
        )

    def record_fingerprint(self) -> str:
        """Hash the complete serialized record, including runtime identity."""
        return fingerprint(self.to_json_obj())

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> Self:
        _consume_envelope(reader, RecordType.MODEL_CONFIGURATION)
        raw_parameters = reader.req_value("parameters")
        if type(raw_parameters) is not dict:
            raise RecordError("expected an object", reader.field_path("parameters"))
        result = cls(
            provider=reader.req_str("provider"),
            adapter=reader.req_str("adapter"),
            requested_model=reader.req_str("requested_model"),
            parameters=cast(dict[str, object], raw_parameters),
            runtime_model=ObservedText.from_json_obj(reader.req_obj("runtime_model")),
        )
        reader.finish()
        return result


def dump_benchmark(definition: BenchmarkDefinition) -> bytes:
    """Serialize a benchmark definition as pretty canonical JSON."""
    return dumps_pretty(definition.to_json_obj())


def load_benchmark(data: bytes | str) -> BenchmarkDefinition:
    """Load a benchmark definition from strict JSON."""
    return BenchmarkDefinition.from_json_obj(ObjectReader(loads_strict(data)))


def dump_model_configuration(configuration: ModelConfiguration) -> bytes:
    """Serialize a model configuration as pretty canonical JSON."""
    return dumps_pretty(configuration.to_json_obj())


def load_model_configuration(data: bytes | str) -> ModelConfiguration:
    """Load a model configuration from strict JSON."""
    return ModelConfiguration.from_json_obj(ObjectReader(loads_strict(data)))
