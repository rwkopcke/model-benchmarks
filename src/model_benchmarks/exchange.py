"""Versioned, inert exchange evidence: ``model_benchmarks.exchange/1``.

The record separates outgoing request evidence, received response evidence,
and normalized data.  All sizes and hashes are computed from actual bytes.
Construction and strict loading enforce the same invariants.

Credential safety here is defence in depth, not complete secret detection.
Free-text fields are checked against M1's recognizable credential patterns,
and parameters/routing use ``check_no_credentials``.  Known-secret scanning of
raw, decoded and escaped body bytes, headers, normalized fields, diagnostics,
and the N16 whole-body withholding decision belong to M2b-2/M2c, before the
record is built.  The validator deliberately does not scan ``body_b64`` or
the normalized answer: model answers may legitimately contain key-like
text.

Publication is an M5 controller concern.  Use
``exchange_artifact_media_type`` with ``ArtifactKind.RAW_RESPONSE`` when a
response was recorded, or ``ArtifactKind.OTHER`` for failure evidence
referenced by ``Finding.evidence_sha256``.  No new M1 artifact kind is needed.
"""

import base64
import binascii
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from types import MappingProxyType
from typing import Final, Protocol, cast

from model_benchmarks.adapter import (
    MAX_ANSWER_BYTES,
    MAX_ERROR_BODY_BYTES,
    MAX_EXCHANGE_RECORD_BYTES,
    MAX_FINDINGS,
    MAX_REQUEST_BODY_BYTES,
    MAX_SUCCESS_BODY_BYTES,
    AdapterFailure,
    ChargeStatus,
    CostBasis,
    ExchangeFinding,
    FailureCategory,
    Fidelity,
    IdentityObservation,
    ModelRequest,
    NormalizedResponse,
    ResponseClassification,
    TimingSource,
    TransportTiming,
    _evidence_equal,
    _require_sha256,
    _require_utc,
    _validate_header_name,
    _validate_header_value,
    _validate_host,
    _validate_method,
    _validate_path,
    _validate_port,
    unverified_runtime_model,
)
from model_benchmarks.errors import (
    CredentialError,
    RecordError,
    UnsupportedSchemaError,
)
from model_benchmarks.jsonio import (
    MAX_PARAMETER_DEPTH,
    FrozenJSON,
    JSONValue,
    ObjectReader,
    dumps_canonical,
    encode_timestamp,
    ensure_int_digits,
    ensure_utf8,
    has_credential_value_pattern,
    loads_strict,
    redact_path_key,
    sha256_hex,
)
from model_benchmarks.schema import (
    CostRecord,
    Measurement,
    MeasurementStatus,
    ModelConfiguration,
    ObservedText,
    TokenUsage,
    Unit,
    check_no_credentials,
)

EXCHANGE_SCHEMA: Final = "model_benchmarks.exchange/1"
EXCHANGE_ARTIFACT_MEDIA_TYPE: Final = "application/json"
exchange_artifact_media_type: Final = EXCHANGE_ARTIFACT_MEDIA_TYPE

_EXCHANGE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_TRANSFORMATION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SENSITIVE_HEADERS = frozenset({"authorization", "proxy-authorization", "cookie"})
_FORBIDDEN_RESPONSE_HEADERS = frozenset(
    {"location", "set-cookie", "authorization", "proxy-authorization"}
)


def _require_exchange_id(value: object, path: str) -> str:
    if type(value) is not str or _EXCHANGE_ID_RE.fullmatch(value) is None:
        raise RecordError("invalid identifier", path)
    if has_credential_value_pattern(value):
        raise CredentialError("credential-like value pattern", path)
    return value


def _require_free_text(
    value: object,
    path: str,
    *,
    allow_empty: bool = True,
    max_chars: int | None = None,
    reject_controls: bool = True,
) -> str:
    if type(value) is not str:
        raise RecordError("expected a string", path)
    ensure_utf8(value, path)
    if not allow_empty and value == "":
        raise RecordError("string must be non-empty", path)
    if max_chars is not None and len(value) > max_chars:
        raise RecordError("string exceeds the configured limit", path)
    if reject_controls and _CONTROL_RE.search(value) is not None:
        raise RecordError("control characters are not allowed", path)
    if has_credential_value_pattern(value):
        raise CredentialError("credential-like value pattern", path)
    return value


def _require_transformation(value: object, path: str) -> str:
    if type(value) is not str:
        raise RecordError("expected a string", path)
    if has_credential_value_pattern(value):
        raise CredentialError("credential-like value pattern", path)
    if _TRANSFORMATION_RE.fullmatch(value) is None:
        raise RecordError("invalid transformation token", path)
    return value


def _decode_base64(value: object, path: str) -> bytes:
    if type(value) is not str:
        raise RecordError("expected a Base64 string", path)
    try:
        encoded = value.encode("ascii")
    except UnicodeEncodeError:
        raise RecordError("Base64 must be ASCII", path) from None
    try:
        decoded = base64.b64decode(encoded, validate=True)
    except binascii.Error, ValueError:
        raise RecordError("invalid Base64", path) from None
    if base64.b64encode(decoded) != encoded:
        raise RecordError("non-canonical Base64", path)
    return decoded


def _encode_base64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _freeze_json(
    value: object,
    path: str,
    *,
    depth: int = 0,
    seen: set[int] | None = None,
) -> FrozenJSON:
    if value is None or type(value) in (bool, int, str):
        if type(value) is int:
            ensure_int_digits(value, path)
        if type(value) is str:
            ensure_utf8(value, path)
        return cast(FrozenJSON, value)
    if type(value) is float:
        if not math.isfinite(value):
            raise RecordError("non-finite float is not allowed", path)
        return value
    if isinstance(value, Mapping):
        if depth + 1 > MAX_PARAMETER_DEPTH:
            raise RecordError("maximum parameter nesting depth exceeded", path)
        seen = set() if seen is None else seen
        identity = id(value)
        if identity in seen:
            raise RecordError("cyclic value is not allowed", path)
        seen.add(identity)
        try:
            result: dict[str, FrozenJSON] = {}
            for key, item in cast(Mapping[object, object], value).items():
                if type(key) is not str:
                    raise RecordError("setting name must be a string", path)
                if key == "":
                    raise RecordError(
                        "setting name must be non-empty",
                        f"{path}.{redact_path_key(key)}",
                    )
                child = (
                    f"{path}.{redact_path_key(key)}" if path else redact_path_key(key)
                )
                ensure_utf8(key, child)
                result[key] = _freeze_json(item, child, depth=depth + 1, seen=seen)
            return MappingProxyType(result)
        finally:
            seen.remove(identity)
    if type(value) in (list, tuple):
        if depth + 1 > MAX_PARAMETER_DEPTH:
            raise RecordError("maximum parameter nesting depth exceeded", path)
        seen = set() if seen is None else seen
        identity = id(value)
        if identity in seen:
            raise RecordError("cyclic value is not allowed", path)
        seen.add(identity)
        try:
            return tuple(
                _freeze_json(item, f"{path}[{index}]", depth=depth + 1, seen=seen)
                for index, item in enumerate(cast(Sequence[object], value))
            )
        finally:
            seen.remove(identity)
    raise RecordError("unsupported parameter value type", path)


def _thaw_json(value: object, path: str) -> JSONValue:
    if value is None or type(value) in (bool, int, str, float):
        return cast(JSONValue, value)
    if isinstance(value, Mapping):
        result: dict[str, JSONValue] = {}
        for key, item in cast(Mapping[object, object], value).items():
            if type(key) is not str:
                raise RecordError("object key must be a string", path)
            child = f"{path}.{redact_path_key(key)}" if path else redact_path_key(key)
            result[key] = _thaw_json(item, child)
        return result
    if type(value) in (list, tuple):
        return [
            _thaw_json(item, f"{path}[{index}]")
            for index, item in enumerate(cast(Sequence[object], value))
        ]
    raise RecordError("unsupported parameter value type", path)


def _freeze_mapping(value: object, path: str) -> Mapping[str, FrozenJSON]:
    if not isinstance(value, Mapping):
        raise RecordError("expected an object", path)
    frozen = _freeze_json(value, path)
    if not isinstance(frozen, Mapping):
        raise RecordError("expected an object", path)
    check_no_credentials(frozen, path)
    return frozen


@dataclass(frozen=True, slots=True, kw_only=True)
class ExchangeRequested:
    """Requested configuration and prompt linkage (never reported facts)."""

    model: str
    provider: str
    configuration_fingerprint: str
    prompt_sha256: str
    assignment_fingerprint: str
    benchmark_fingerprint: str
    output_token_limit: int | None = None
    parameters: Mapping[str, object] = MappingProxyType({})
    routing: Mapping[str, object] | None = None

    def __post_init__(self) -> None:
        _require_free_text(self.model, "model", allow_empty=False, max_chars=256)
        _require_free_text(self.provider, "provider", allow_empty=False, max_chars=256)
        _require_sha256(self.configuration_fingerprint, "configuration_fingerprint")
        _require_sha256(self.prompt_sha256, "prompt_sha256")
        _require_sha256(self.assignment_fingerprint, "assignment_fingerprint")
        _require_sha256(self.benchmark_fingerprint, "benchmark_fingerprint")
        if self.output_token_limit is not None and (
            type(self.output_token_limit) is not int
            or not 1 <= self.output_token_limit <= 1_000_000
        ):
            raise RecordError(
                "output_token_limit must be in 1..1000000 or null",
                "output_token_limit",
            )
        parameters = _freeze_mapping(self.parameters, "parameters")
        object.__setattr__(self, "parameters", parameters)
        if self.routing is not None:
            routing = _freeze_mapping(self.routing, "routing")
            object.__setattr__(self, "routing", routing)

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "model": self.model,
            "provider": self.provider,
            "configuration_fingerprint": self.configuration_fingerprint,
            "prompt_sha256": self.prompt_sha256,
            "assignment_fingerprint": self.assignment_fingerprint,
            "benchmark_fingerprint": self.benchmark_fingerprint,
            "output_token_limit": self.output_token_limit,
            "parameters": _thaw_json(self.parameters, "parameters"),
            "routing": None
            if self.routing is None
            else _thaw_json(self.routing, "routing"),
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> ExchangeRequested:
        raw_parameters = reader.req_value("parameters")
        if type(raw_parameters) is not dict:
            raise RecordError("expected an object", reader.field_path("parameters"))
        raw_routing = reader.req_value("routing")
        if raw_routing is not None and type(raw_routing) is not dict:
            raise RecordError(
                "expected an object or null", reader.field_path("routing")
            )
        result = cls(
            model=reader.req_str("model"),
            provider=reader.req_str("provider"),
            configuration_fingerprint=reader.req_str("configuration_fingerprint"),
            prompt_sha256=reader.req_str("prompt_sha256"),
            assignment_fingerprint=reader.req_str("assignment_fingerprint"),
            benchmark_fingerprint=reader.req_str("benchmark_fingerprint"),
            output_token_limit=reader.opt_int("output_token_limit", minimum=1),
            parameters=raw_parameters,
            routing=raw_routing,
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class RequestHeader:
    """One outgoing header; credential-bearing values may only be null."""

    name: str
    value: str | None = field(repr=False)

    def __post_init__(self) -> None:
        name = _validate_header_name(self.name, "name")
        lowered = name.lower()
        if lowered in _SENSITIVE_HEADERS:
            if self.value is not None:
                raise CredentialError(
                    "credential-bearing header value must be null", "value"
                )
            return
        if self.value is None:
            raise RecordError("header value must be a string", "value")
        _validate_header_value(self.value, "value")

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {"name": self.name, "value": self.value}

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> RequestHeader:
        result = cls(
            name=reader.req_str("name"),
            value=reader.opt_str("value"),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class ExchangeRequest:
    """Outgoing request evidence, including decoded-body hashes."""

    method: str
    host: str
    port: int
    path: str
    headers: Sequence[RequestHeader] = field(repr=False)
    body: bytes = field(repr=False)
    body_len: int | None = None
    body_sha256: str | None = None

    def __eq__(self, other: object) -> bool:
        return _evidence_equal(self, other)

    def __post_init__(self) -> None:
        _validate_method(self.method, "method")
        _validate_host(self.host, "host")
        _validate_port(self.port, "port")
        _validate_path(self.path, "path")
        if isinstance(self.headers, (str, bytes)) or not isinstance(
            self.headers, Sequence
        ):
            raise RecordError("expected an array of headers", "headers")
        headers: list[RequestHeader] = []
        seen: set[str] = set()
        for index, header in enumerate(self.headers):
            if not isinstance(header, RequestHeader):
                raise RecordError("expected a RequestHeader", f"headers[{index}]")
            lowered = header.name.lower()
            if lowered in seen:
                raise RecordError("duplicate header name", f"headers[{index}]")
            seen.add(lowered)
            headers.append(header)
        if len(headers) > 32:
            raise RecordError("too many request headers", "headers")
        object.__setattr__(self, "headers", tuple(headers))
        if type(self.body) is not bytes:
            raise RecordError("body must be exact bytes", "body")
        if len(self.body) > MAX_REQUEST_BODY_BYTES:
            raise RecordError("request body exceeds 1 MiB", "body")
        if self.body_len is None:
            object.__setattr__(self, "body_len", len(self.body))
        elif type(self.body_len) is not int or self.body_len != len(self.body):
            raise RecordError("body_len does not match decoded body", "body_len")
        computed = sha256_hex(self.body)
        if self.body_sha256 is None:
            object.__setattr__(self, "body_sha256", computed)
        else:
            _require_sha256(self.body_sha256, "body_sha256")
            if self.body_sha256 != computed:
                raise RecordError(
                    "body_sha256 does not match decoded body", "body_sha256"
                )

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "method": self.method,
            "host": self.host,
            "port": self.port,
            "path": self.path,
            "headers": [header.to_json_obj() for header in self.headers],
            "body_b64": _encode_base64(self.body),
            "body_len": self.body_len,
            "body_sha256": self.body_sha256,
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> ExchangeRequest:
        raw_headers = reader.req_list("headers")
        headers: list[RequestHeader] = []
        for index, item in enumerate(raw_headers):
            headers.append(
                RequestHeader.from_json_obj(
                    ObjectReader(item, f"{reader.path}.headers[{index}]")
                )
            )
        body = _decode_base64(reader.req_value("body_b64"), "body_b64")
        result = cls(
            method=reader.req_str("method"),
            host=reader.req_str("host"),
            port=reader.req_int("port", minimum=1),
            path=reader.req_str("path"),
            headers=tuple(headers),
            body=body,
            body_len=reader.req_int("body_len", minimum=0),
            body_sha256=reader.req_str("body_sha256"),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class ResponseHeader:
    """A retained, filtered response header (never Location or credentials)."""

    name: str
    value: str = field(repr=False)

    def __post_init__(self) -> None:
        name = _validate_header_name(self.name, "name")
        if name.lower() in _FORBIDDEN_RESPONSE_HEADERS:
            raise CredentialError("forbidden response header", "name")
        value = _require_free_text(self.value, "value")
        if len(name.encode("utf-8")) > 256:
            raise RecordError("response header name exceeds 256 bytes", "name")
        if len(value.encode("utf-8")) > 256:
            raise RecordError("response header value exceeds 256 bytes", "value")

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {"name": self.name, "value": self.value}

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> ResponseHeader:
        result = cls(
            name=reader.req_str("name"),
            value=reader.req_str("value", nonempty=False),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class ExchangeResponse:
    """Received response evidence with explicit retained-byte fidelity."""

    status: int | None
    headers: Sequence[ResponseHeader] = field(repr=False)
    fidelity: Fidelity
    body: bytes | None = field(repr=False)
    received_len: int
    retained_len: int | None = None
    retained_sha256: str | None = None
    transformation: str | None = None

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
            raise RecordError("expected an array of headers", "headers")
        headers: list[ResponseHeader] = []
        for index, header in enumerate(self.headers):
            if not isinstance(header, ResponseHeader):
                raise RecordError("expected a ResponseHeader", f"headers[{index}]")
            headers.append(header)
        if len(headers) > 32:
            raise RecordError("too many response headers", "headers")
        object.__setattr__(self, "headers", tuple(headers))
        if not isinstance(self.fidelity, Fidelity):
            raise RecordError("expected a Fidelity", "fidelity")
        if type(self.received_len) is not int or self.received_len < 0:
            raise RecordError(
                "received_len must be a non-negative integer", "received_len"
            )
        if self.body is not None and type(self.body) is not bytes:
            raise RecordError("body must be exact bytes or null", "body")

        if self.body is None:
            if self.retained_len is not None and (
                type(self.retained_len) is not int or self.retained_len != 0
            ):
                raise RecordError("null body requires retained_len 0", "retained_len")
            object.__setattr__(self, "retained_len", 0)
            if self.retained_sha256 is not None:
                raise RecordError(
                    "null body requires retained_sha256 null",
                    "retained_sha256",
                )
        else:
            if len(self.body) > self._body_cap():
                raise RecordError(
                    "retained response body exceeds the configured limit", "body"
                )
            if self.retained_len is None:
                object.__setattr__(self, "retained_len", len(self.body))
            elif type(self.retained_len) is not int or self.retained_len != len(
                self.body
            ):
                raise RecordError(
                    "retained_len does not match retained body", "retained_len"
                )
            computed = sha256_hex(self.body)
            if self.retained_sha256 is None:
                object.__setattr__(self, "retained_sha256", computed)
            else:
                _require_sha256(self.retained_sha256, "retained_sha256")
                if self.retained_sha256 != computed:
                    raise RecordError(
                        "retained_sha256 does not match retained body",
                        "retained_sha256",
                    )

        retained_len = self.retained_len
        if type(retained_len) is not int or retained_len < 0:
            raise RecordError(
                "retained_len must be a non-negative integer", "retained_len"
            )
        if self.received_len < retained_len:
            raise RecordError(
                "received_len is smaller than retained_len", "received_len"
            )
        if self.transformation is not None:
            _require_transformation(self.transformation, "transformation")

        if self.fidelity is Fidelity.EXACT:
            if self.body is None:
                raise RecordError("EXACT requires a body", "body")
            if self.retained_len != self.received_len:
                raise RecordError(
                    "EXACT requires retained_len == received_len", "received_len"
                )
            if self.transformation is not None:
                raise RecordError(
                    "EXACT requires transformation null", "transformation"
                )
        elif self.fidelity is Fidelity.TRUNCATED:
            if self.body is None:
                raise RecordError("TRUNCATED requires a body", "body")
            if self.transformation is not None:
                raise RecordError(
                    "TRUNCATED requires transformation null", "transformation"
                )
        elif self.fidelity is Fidelity.REDACTED:
            if self.body is None:
                raise RecordError("REDACTED requires a body", "body")
            if self.transformation is None:
                raise RecordError(
                    "REDACTED requires a transformation", "transformation"
                )
        elif self.fidelity is Fidelity.WITHHELD:
            if self.body is not None:
                raise RecordError("WITHHELD requires body null", "body")
            if self.retained_sha256 is not None or self.retained_len != 0:
                raise RecordError("WITHHELD requires no retained bytes", "retained_len")
            if self.transformation is not None:
                raise RecordError(
                    "WITHHELD requires transformation null", "transformation"
                )
        elif self.fidelity is Fidelity.ABSENT:
            if self.body is not None:
                raise RecordError("ABSENT requires body null", "body")
            if self.retained_sha256 is not None or self.retained_len != 0:
                raise RecordError("ABSENT requires no retained bytes", "retained_len")
            if self.received_len != 0:
                raise RecordError("ABSENT requires received_len 0", "received_len")
            if self.transformation is not None:
                raise RecordError(
                    "ABSENT requires transformation null", "transformation"
                )

    def _body_cap(self) -> int:
        if self.status is not None and 200 <= self.status <= 299:
            return MAX_SUCCESS_BODY_BYTES
        return MAX_ERROR_BODY_BYTES

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "status": self.status,
            "headers": [header.to_json_obj() for header in self.headers],
            "fidelity": self.fidelity.value,
            "body_b64": None if self.body is None else _encode_base64(self.body),
            "retained_len": self.retained_len,
            "received_len": self.received_len,
            "retained_sha256": self.retained_sha256,
            "transformation": self.transformation,
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> ExchangeResponse:
        raw_headers = reader.req_list("headers")
        headers: list[ResponseHeader] = []
        for index, item in enumerate(raw_headers):
            headers.append(
                ResponseHeader.from_json_obj(
                    ObjectReader(item, f"{reader.path}.headers[{index}]")
                )
            )
        raw_body = reader.req_value("body_b64")
        body = None if raw_body is None else _decode_base64(raw_body, "body_b64")
        retained_len = reader.req_int("retained_len", minimum=0)
        retained_sha256 = reader.opt_str("retained_sha256")
        if body is not None and retained_sha256 is None:
            raise RecordError(
                "retained body requires retained_sha256", "retained_sha256"
            )
        result = cls(
            status=reader.opt_int("status", minimum=100),
            headers=tuple(headers),
            fidelity=reader.req_enum("fidelity", Fidelity),
            body=body,
            retained_len=retained_len,
            received_len=reader.req_int("received_len", minimum=0),
            retained_sha256=retained_sha256,
            transformation=reader.opt_str("transformation"),
        )
        reader.finish()
        return result


@dataclass(frozen=True, slots=True, kw_only=True)
class AnswerFields:
    """Computed answer copy fields; ``too_large`` requires ANSWER_TOO_LARGE."""

    answer: str | None = field(repr=False)
    answer_sha256: str | None
    answer_len: int | None
    answer_complete: bool
    too_large: bool


def answer_fields(text: str | None) -> AnswerFields:
    """Compute the retained answer copy and its hashes.

    A UTF-8 answer larger than 1 MiB is not retained: the result has a null
    answer, null hashes, ``answer_complete=False`` and ``too_large=True``.
    The caller must add ``ExchangeFinding.ANSWER_TOO_LARGE``.
    """
    if text is None:
        return AnswerFields(
            answer=None,
            answer_sha256=None,
            answer_len=None,
            answer_complete=False,
            too_large=False,
        )
    if type(text) is not str:
        raise RecordError("answer must be a string or null", "answer")
    ensure_utf8(text, "answer")
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_ANSWER_BYTES:
        return AnswerFields(
            answer=None,
            answer_sha256=None,
            answer_len=None,
            answer_complete=False,
            too_large=True,
        )
    return AnswerFields(
        answer=text,
        answer_sha256=sha256_hex(encoded),
        answer_len=len(encoded),
        answer_complete=True,
        too_large=False,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class NormalizedBlock:
    """Normalized response fields stored in the exchange record.

    The answer is model content.  Like ``body_b64``, it is not
    pattern-scanned for credentials by the record validator; known-secret
    detection and N16 withholding happen upstream.
    """

    classification: ResponseClassification
    answer: str | None = field(default=None, repr=False)
    answer_sha256: str | None = None
    answer_len: int | None = None
    answer_complete: bool = False
    reasoning_present: bool = False
    reasoning_len: int | None = None
    finish_reason: str | None = None
    native_finish_reason: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.classification, ResponseClassification):
            raise RecordError("expected a ResponseClassification", "classification")
        if type(self.answer_complete) is not bool:
            raise RecordError("answer_complete must be a bool", "answer_complete")
        if self.answer is None:
            if self.answer_sha256 is not None:
                raise RecordError(
                    "null answer requires answer_sha256 null", "answer_sha256"
                )
            if self.answer_len is not None:
                raise RecordError("null answer requires answer_len null", "answer_len")
            if self.answer_complete:
                raise RecordError("null answer cannot be complete", "answer_complete")
        else:
            if type(self.answer) is not str:
                raise RecordError("answer must be a string or null", "answer")
            ensure_utf8(self.answer, "answer")
            # The normalized answer, like body_b64, is model content and is
            # not pattern-scanned by the record validator.
            encoded = self.answer.encode("utf-8")
            if len(encoded) > MAX_ANSWER_BYTES:
                raise RecordError("answer exceeds 1 MiB", "answer")
            computed_sha = sha256_hex(encoded)
            computed_len = len(encoded)
            if self.answer_sha256 is None:
                object.__setattr__(self, "answer_sha256", computed_sha)
            else:
                _require_sha256(self.answer_sha256, "answer_sha256")
                if self.answer_sha256 != computed_sha:
                    raise RecordError(
                        "answer_sha256 does not match answer", "answer_sha256"
                    )
            if self.answer_len is None:
                object.__setattr__(self, "answer_len", computed_len)
            elif type(self.answer_len) is not int or self.answer_len != computed_len:
                raise RecordError("answer_len does not match answer", "answer_len")
            if self.answer_complete and self.answer is None:
                raise RecordError(
                    "complete answer requires answer text", "answer_complete"
                )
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
            _require_finish_token(self.finish_reason, "finish_reason")
        if self.native_finish_reason is not None:
            _require_finish_token(self.native_finish_reason, "native_finish_reason")

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "classification": self.classification.value,
            "answer": self.answer,
            "answer_sha256": self.answer_sha256,
            "answer_len": self.answer_len,
            "answer_complete": self.answer_complete,
            "reasoning_present": self.reasoning_present,
            "reasoning_len": self.reasoning_len,
            "finish_reason": self.finish_reason,
            "native_finish_reason": self.native_finish_reason,
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> NormalizedBlock:
        answer = reader.opt_str("answer")
        answer_sha256 = reader.opt_str("answer_sha256")
        answer_len = reader.opt_int("answer_len", minimum=0)
        if answer is not None and (answer_sha256 is None or answer_len is None):
            raise RecordError(
                "answer text requires answer_sha256 and answer_len", "answer"
            )
        result = cls(
            classification=reader.req_enum("classification", ResponseClassification),
            answer=answer,
            answer_sha256=answer_sha256,
            answer_len=answer_len,
            answer_complete=reader.req_bool("answer_complete"),
            reasoning_present=reader.req_bool("reasoning_present"),
            reasoning_len=reader.opt_int("reasoning_len", minimum=0),
            finish_reason=reader.opt_str("finish_reason"),
            native_finish_reason=reader.opt_str("native_finish_reason"),
        )
        reader.finish()
        return result


def _require_finish_token(value: object, path: str) -> str:
    if type(value) is not str:
        raise RecordError("expected a token string", path)
    if has_credential_value_pattern(value):
        raise CredentialError("credential-like value pattern", path)
    if re.fullmatch(r"[A-Za-z0-9_.:-]{1,64}", value) is None:
        raise RecordError("invalid finish reason", path)
    return value


@dataclass(frozen=True, slots=True, kw_only=True)
class NormalizedInput:
    """Builder input for a normalized block; hashes are computed by the builder."""

    classification: ResponseClassification
    answer: str | None = field(default=None, repr=False)
    answer_complete: bool = False
    reasoning_present: bool = False
    reasoning_len: int | None = None
    finish_reason: str | None = None
    native_finish_reason: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class CostEvidence:
    """M1 cost record plus its exchange-level provenance basis."""

    record: CostRecord
    basis: CostBasis

    def __post_init__(self) -> None:
        if not isinstance(self.record, CostRecord):
            raise RecordError("expected a CostRecord", "record")
        if not isinstance(self.basis, CostBasis):
            raise RecordError("expected a CostBasis", "basis")
        if self.record.estimated.status is not MeasurementStatus.UNAVAILABLE:
            raise RecordError(
                "M2 estimated cost must be UNAVAILABLE", "record.estimated"
            )
        if self.basis is CostBasis.PROVIDER_REPORTED:
            if self.record.actual.status is not MeasurementStatus.REPORTED:
                raise RecordError(
                    "provider-reported basis requires actual REPORTED",
                    "record.actual.status",
                )
        elif self.record.actual.status is not MeasurementStatus.UNAVAILABLE:
            raise RecordError(
                "unavailable basis requires actual UNAVAILABLE",
                "record.actual.status",
            )

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {"record": self.record.to_json_obj(), "basis": self.basis.value}

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> CostEvidence:
        result = cls(
            record=CostRecord.from_json_obj(reader.req_obj("record")),
            basis=reader.req_enum("basis", CostBasis),
        )
        reader.finish()
        return result


def _validate_findings(
    value: object,
    path: str = "findings",
    *,
    limit: int = MAX_FINDINGS,
) -> tuple[ExchangeFinding, ...]:
    """Validate membership, uniqueness, and the findings count.

    ``limit`` is a testability seam and may only lower the approved
    ``MAX_FINDINGS`` ceiling.  Construction and strict loading both call this
    helper.
    """
    if type(limit) is not int or not 0 <= limit <= MAX_FINDINGS:
        raise RecordError("invalid findings limit", "limit")
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise RecordError("expected an array of findings", path)
    findings: list[ExchangeFinding] = []
    for index, finding in enumerate(value):
        if not isinstance(finding, ExchangeFinding):
            raise RecordError("expected an ExchangeFinding", f"{path}[{index}]")
        findings.append(finding)
    if len(findings) > limit:
        raise RecordError("too many findings", path)
    if len(set(findings)) != len(findings):
        raise RecordError("duplicate finding", path)
    return tuple(findings)


@dataclass(frozen=True, slots=True, kw_only=True)
class ExchangeRecord:
    """Immutable ``model_benchmarks.exchange/1`` record.

    Construction and loading enforce identical invariants, including the
    actual canonical serialized size limit (16 MiB by default).
    """

    schema: str
    exchange_id: str
    adapter: str
    requested: ExchangeRequested
    request: ExchangeRequest
    response: ExchangeResponse
    normalized: NormalizedBlock | None
    identity: IdentityObservation
    usage: TokenUsage
    cost: CostEvidence
    timing: TransportTiming
    failure: AdapterFailure | None
    findings: Sequence[ExchangeFinding] = ()

    def __eq__(self, other: object) -> bool:
        return _evidence_equal(self, other)

    def __post_init__(self) -> None:
        if self.schema != EXCHANGE_SCHEMA:
            raise UnsupportedSchemaError("unsupported exchange schema", "schema")
        _require_exchange_id(self.exchange_id, "exchange_id")
        _require_exchange_id(self.adapter, "adapter")
        if not isinstance(self.requested, ExchangeRequested):
            raise RecordError("expected ExchangeRequested", "requested")
        if not isinstance(self.request, ExchangeRequest):
            raise RecordError("expected ExchangeRequest", "request")
        if not isinstance(self.response, ExchangeResponse):
            raise RecordError("expected ExchangeResponse", "response")
        if self.normalized is not None and not isinstance(
            self.normalized, NormalizedBlock
        ):
            raise RecordError("expected NormalizedBlock or null", "normalized")
        if not isinstance(self.identity, IdentityObservation):
            raise RecordError("expected IdentityObservation", "identity")
        if self.requested.model != self.identity.requested_model:
            raise RecordError(
                "requested model differs from identity", "identity.requested_model"
            )
        if not isinstance(self.usage, TokenUsage):
            raise RecordError("expected TokenUsage", "usage")
        if not isinstance(self.cost, CostEvidence):
            raise RecordError("expected CostEvidence", "cost")
        if not isinstance(self.timing, TransportTiming):
            raise RecordError("expected TransportTiming", "timing")
        if self.failure is not None and not isinstance(self.failure, AdapterFailure):
            raise RecordError("expected AdapterFailure or null", "failure")
        if (
            self.failure is not None
            and self.failure.charge_status is ChargeStatus.NOT_SENT
            and (
                self.response.status is not None
                or self.response.received_len
                or self.response.body
            )
        ):
            raise RecordError("NOT_SENT cannot have received evidence", "response")

        findings = _validate_findings(self.findings)
        object.__setattr__(self, "findings", findings)

        if (self.normalized is None) == (self.failure is None):
            raise RecordError(
                "exactly one of normalized/failure must be set", "normalized"
            )
        if (
            self.failure is not None
            and self.failure.category is FailureCategory.SECRET_EXPOSURE
            and self.response.fidelity is not Fidelity.WITHHELD
        ):
            raise RecordError(
                "SECRET_EXPOSURE requires WITHHELD response", "response.fidelity"
            )
        if self.response.fidelity is Fidelity.WITHHELD:
            if ExchangeFinding.RESPONSE_BODY_WITHHELD not in self.findings:
                raise RecordError(
                    "WITHHELD requires RESPONSE_BODY_WITHHELD finding", "findings"
                )
            if self.normalized is not None:
                block = self.normalized
                if (
                    block.answer is not None
                    or block.answer_sha256 is not None
                    or block.answer_len is not None
                    or block.reasoning_len is not None
                    or block.answer_complete
                ):
                    raise RecordError(
                        "WITHHELD requires normalized answer fields null",
                        "normalized",
                    )
        if self.normalized is not None and self.normalized.answer_complete:
            if self.response.fidelity is not Fidelity.EXACT:
                raise RecordError(
                    "complete answer requires EXACT response fidelity",
                    "normalized.answer_complete",
                )
            if self.failure is not None:
                raise RecordError("complete answer requires failure null", "failure")
        if (
            ExchangeFinding.ANSWER_TOO_LARGE in self.findings
            and self.normalized is not None
            and self.normalized.answer is not None
        ):
            raise RecordError(
                "ANSWER_TOO_LARGE requires a null answer", "normalized.answer"
            )
        if (
            self.timing.source is TimingSource.SIMULATED
            and ExchangeFinding.SIMULATED_TIMING not in self.findings
        ):
            raise RecordError(
                "simulated timing requires SIMULATED_TIMING finding", "findings"
            )

        # Enforce the limit on the actual canonical bytes, including Base64
        # expansion and JSON escaping.
        encoded = dumps_canonical(
            self.to_json_obj(), max_bytes=MAX_EXCHANGE_RECORD_BYTES
        )
        if len(encoded) > MAX_EXCHANGE_RECORD_BYTES:
            raise RecordError("serialized exchange exceeds 16 MiB", "exchange")

    def to_json_obj(self) -> dict[str, JSONValue]:
        return {
            "schema": self.schema,
            "exchange_id": self.exchange_id,
            "adapter": self.adapter,
            "requested": self.requested.to_json_obj(),
            "request": self.request.to_json_obj(),
            "response": self.response.to_json_obj(),
            "normalized": None
            if self.normalized is None
            else self.normalized.to_json_obj(),
            "identity": self.identity.to_json_obj(),
            "usage": self.usage.to_json_obj(),
            "cost": self.cost.to_json_obj(),
            "timing": self.timing.to_json_obj(),
            "failure": None if self.failure is None else self.failure.to_json_obj(),
            "findings": [finding.value for finding in self.findings],
        }

    @classmethod
    def from_json_obj(cls, reader: ObjectReader) -> ExchangeRecord:
        try:
            schema = reader.req_str("schema")
        except RecordError:
            raise UnsupportedSchemaError(
                "missing or invalid exchange schema", "schema"
            ) from None
        if schema != EXCHANGE_SCHEMA:
            raise UnsupportedSchemaError("unsupported exchange schema", "schema")
        raw_findings = reader.req_list("findings")
        findings: list[ExchangeFinding] = []
        for index, item in enumerate(raw_findings):
            if type(item) is not str:
                raise RecordError("expected a finding string", f"findings[{index}]")
            try:
                finding = ExchangeFinding(item)
            except ValueError:
                raise RecordError(
                    "invalid ExchangeFinding", f"findings[{index}]"
                ) from None
            findings.append(finding)
        validated_findings = _validate_findings(tuple(findings))
        normalized_reader = reader.opt_obj("normalized")
        failure_reader = reader.opt_obj("failure")
        result = cls(
            schema=schema,
            exchange_id=reader.req_str("exchange_id"),
            adapter=reader.req_str("adapter"),
            requested=ExchangeRequested.from_json_obj(reader.req_obj("requested")),
            request=ExchangeRequest.from_json_obj(reader.req_obj("request")),
            response=ExchangeResponse.from_json_obj(reader.req_obj("response")),
            normalized=None
            if normalized_reader is None
            else NormalizedBlock.from_json_obj(normalized_reader),
            identity=IdentityObservation.from_json_obj(reader.req_obj("identity")),
            usage=TokenUsage.from_json_obj(reader.req_obj("usage")),
            cost=CostEvidence.from_json_obj(reader.req_obj("cost")),
            timing=TransportTiming.from_json_obj(reader.req_obj("timing")),
            failure=None
            if failure_reader is None
            else AdapterFailure.from_json_obj(failure_reader),
            findings=validated_findings,
        )
        reader.finish()
        return result


def dump_exchange(record: ExchangeRecord) -> bytes:
    """Serialize an exchange record as canonical UTF-8 JSON bytes."""
    if not isinstance(record, ExchangeRecord):
        raise RecordError("expected an ExchangeRecord", "record")
    return dumps_canonical(record.to_json_obj(), max_bytes=MAX_EXCHANGE_RECORD_BYTES)


def load_exchange(data: bytes) -> ExchangeRecord:
    """Strictly load canonical exchange bytes.

    Non-canonical encodings (whitespace, alternate key order) are rejected:
    re-serialization must reproduce the exact input bytes.
    """
    if type(data) is not bytes:
        raise RecordError("exchange data must be exact bytes", "data")
    parsed = loads_strict(data)
    record = ExchangeRecord.from_json_obj(ObjectReader(parsed))
    if dump_exchange(record) != data:
        raise RecordError("non-canonical exchange encoding", "data")
    return record


def _result_response(block: NormalizedBlock | None) -> NormalizedResponse | None:
    if block is None:
        return None
    return NormalizedResponse(
        classification=block.classification,
        answer=block.answer,
        answer_complete=block.answer_complete,
        reasoning_present=block.reasoning_present,
        reasoning_len=block.reasoning_len,
        finish_reason=block.finish_reason,
        native_finish_reason=block.native_finish_reason,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class AdapterResult:
    """Adapter output validated against one complete canonical exchange.

    Prefer ``from_exchange`` to derive all duplicated evidence. Constructor
    checks remain mandatory, including canonical Decimal representation.
    """

    response: NormalizedResponse | None
    failure: AdapterFailure | None
    identity: IdentityObservation
    tokens: TokenUsage
    cost: CostRecord
    elapsed: Measurement
    timing: TransportTiming
    started_at: datetime
    finished_at: datetime
    exchange_record: bytes = field(repr=False)
    exchange_sha256: str

    def __eq__(self, other: object) -> bool:
        return _evidence_equal(self, other)

    def __post_init__(self) -> None:
        record = load_exchange(self.exchange_record)
        _require_sha256(self.exchange_sha256, "exchange_sha256")
        if self.exchange_sha256 != sha256_hex(self.exchange_record):
            raise RecordError("exchange hash mismatch", "exchange_sha256")
        expected_response = _result_response(record.normalized)
        # Convert the common response to the exchange representation (with
        # computed hashes), then compare every normalized field canonically.
        if self.response is not None and not isinstance(
            self.response, NormalizedResponse
        ):
            raise RecordError("expected NormalizedResponse or null", "response")
        if (self.response is None) != (expected_response is None):
            raise RecordError("response presence differs from exchange", "response")
        if self.response is not None:
            response = self.response
            block = NormalizedBlock(
                classification=response.classification,
                answer=response.answer,
                answer_complete=response.answer_complete,
                reasoning_present=response.reasoning_present,
                reasoning_len=response.reasoning_len,
                finish_reason=response.finish_reason,
                native_finish_reason=response.native_finish_reason,
            )
            if record.normalized is None or dumps_canonical(
                block.to_json_obj()
            ) != dumps_canonical(record.normalized.to_json_obj()):
                raise RecordError("response differs from exchange", "response")
        for name, supplied, expected, kind in (
            ("failure", self.failure, record.failure, AdapterFailure),
            ("identity", self.identity, record.identity, IdentityObservation),
            ("tokens", self.tokens, record.usage, TokenUsage),
            ("cost", self.cost, record.cost.record, CostRecord),
            ("timing", self.timing, record.timing, TransportTiming),
        ):
            if supplied is not None and not isinstance(supplied, kind):
                raise RecordError("invalid result field type", name)
            actual_json = None if supplied is None else supplied.to_json_obj()
            expected_json = None if expected is None else expected.to_json_obj()
            if dumps_canonical(actual_json) != dumps_canonical(expected_json):
                raise RecordError("result differs from exchange", name)
        for name, supplied_time, expected_time in (
            ("started_at", self.started_at, record.timing.started_at),
            ("finished_at", self.finished_at, record.timing.finished_at),
        ):
            if encode_timestamp(_require_utc(supplied_time, name)) != encode_timestamp(
                expected_time
            ):
                raise RecordError("timestamp differs from exchange", name)
        if (
            not isinstance(self.elapsed, Measurement)
            or self.elapsed.unit is not Unit.NANOSECONDS
        ):
            raise RecordError("elapsed requires nanosecond Measurement", "elapsed")
        if record.timing.source is TimingSource.SIMULATED:
            if self.elapsed.status is not MeasurementStatus.UNAVAILABLE:
                raise RecordError("simulated elapsed must be unavailable", "elapsed")
        elif (
            self.elapsed.status is not MeasurementStatus.MEASURED
            or self.elapsed.value != record.timing.elapsed_ns
        ):
            raise RecordError("measured elapsed differs from timing", "elapsed")

    @classmethod
    def from_exchange(
        cls, record_bytes: bytes, *, elapsed: Measurement
    ) -> AdapterResult:
        record = load_exchange(record_bytes)
        return cls(
            response=_result_response(record.normalized),
            failure=record.failure,
            identity=record.identity,
            tokens=record.usage,
            cost=record.cost.record,
            elapsed=elapsed,
            timing=record.timing,
            started_at=record.timing.started_at,
            finished_at=record.timing.finished_at,
            exchange_record=record_bytes,
            exchange_sha256=sha256_hex(record_bytes),
        )

    def runtime_model(self) -> ObservedText:
        return unverified_runtime_model(self.exchange_sha256)


class ModelAdapter(Protocol):
    """Inject transport, clocks, ids and authorization provider in adapters."""

    adapter_id: str

    def validate_configuration(self, configuration: ModelConfiguration) -> None: ...

    def invoke(self, request: ModelRequest) -> AdapterResult: ...


def build_exchange(
    *,
    exchange_id: str,
    adapter: str,
    requested_model: str,
    requested_provider: str,
    configuration_fingerprint: str,
    prompt_sha256: str,
    assignment_fingerprint: str,
    benchmark_fingerprint: str,
    request_body: bytes,
    request_host: str,
    request_port: int,
    request_path: str,
    response_status: int | None,
    response_fidelity: Fidelity,
    response_body: bytes | None,
    response_received_len: int | None,
    identity: IdentityObservation,
    usage: TokenUsage,
    cost: CostRecord,
    cost_basis: CostBasis,
    timing: TransportTiming,
    normalized: NormalizedInput | NormalizedBlock | NormalizedResponse | None,
    failure: AdapterFailure | None = None,
    output_token_limit: int | None = None,
    parameters: Mapping[str, object] | None = None,
    routing: Mapping[str, object] | None = None,
    request_method: str = "POST",
    request_headers: Sequence[tuple[str, str | None]] = (),
    response_headers: Sequence[tuple[str, str]] = (),
    response_transformation: str | None = None,
    findings: Sequence[ExchangeFinding] = (),
    max_record_bytes: int = MAX_EXCHANGE_RECORD_BYTES,
) -> ExchangeRecord:
    """Build an exchange record, computing Base64, lengths and hashes.

    ``max_record_bytes`` may only lower the approved 16 MiB ceiling, which
    makes the serialized-size check directly testable.
    """
    if (
        type(max_record_bytes) is not int
        or max_record_bytes <= 0
        or max_record_bytes > MAX_EXCHANGE_RECORD_BYTES
    ):
        raise RecordError("max_record_bytes must be in 1..16777216", "max_record_bytes")
    finding_list = list(findings)
    if isinstance(normalized, NormalizedResponse):
        normalized = NormalizedInput(
            classification=normalized.classification,
            answer=normalized.answer,
            answer_complete=normalized.answer_complete,
            reasoning_present=normalized.reasoning_present,
            reasoning_len=normalized.reasoning_len,
            finish_reason=normalized.finish_reason,
            native_finish_reason=normalized.native_finish_reason,
        )
    if isinstance(normalized, NormalizedInput):
        fields = answer_fields(normalized.answer)
        if fields.too_large and ExchangeFinding.ANSWER_TOO_LARGE not in finding_list:
            finding_list.append(ExchangeFinding.ANSWER_TOO_LARGE)
        normalized_block: NormalizedBlock | None = NormalizedBlock(
            classification=normalized.classification,
            answer=fields.answer,
            answer_sha256=fields.answer_sha256,
            answer_len=fields.answer_len,
            answer_complete=normalized.answer_complete and fields.answer is not None,
            reasoning_present=normalized.reasoning_present,
            reasoning_len=normalized.reasoning_len,
            finish_reason=normalized.finish_reason,
            native_finish_reason=normalized.native_finish_reason,
        )
    else:
        normalized_block = normalized

    retained_len = 0 if response_body is None else len(response_body)
    record = ExchangeRecord(
        schema=EXCHANGE_SCHEMA,
        exchange_id=exchange_id,
        adapter=adapter,
        requested=ExchangeRequested(
            model=requested_model,
            provider=requested_provider,
            configuration_fingerprint=configuration_fingerprint,
            prompt_sha256=prompt_sha256,
            assignment_fingerprint=assignment_fingerprint,
            benchmark_fingerprint=benchmark_fingerprint,
            output_token_limit=output_token_limit,
            parameters={} if parameters is None else parameters,
            routing=routing,
        ),
        request=ExchangeRequest(
            method=request_method,
            host=request_host,
            port=request_port,
            path=request_path,
            headers=tuple(
                RequestHeader(name=name, value=value) for name, value in request_headers
            ),
            body=request_body,
        ),
        response=ExchangeResponse(
            status=response_status,
            headers=tuple(
                ResponseHeader(name=name, value=value)
                for name, value in response_headers
            ),
            fidelity=response_fidelity,
            body=response_body,
            received_len=retained_len
            if response_received_len is None
            else response_received_len,
            transformation=response_transformation,
        ),
        normalized=normalized_block,
        identity=identity,
        usage=usage,
        cost=CostEvidence(record=cost, basis=cost_basis),
        timing=timing,
        failure=failure,
        findings=tuple(finding_list),
    )
    if len(dump_exchange(record)) > max_record_bytes:
        raise RecordError(
            "serialized exchange exceeds the configured limit", "exchange"
        )
    return record
