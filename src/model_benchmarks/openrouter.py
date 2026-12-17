"""OpenRouter invocation with pure request preparation and normalization.

The injected dependencies are stored, never consulted during preparation.
Only an explicit frozen model allowlist authorizes requested model identities.
"""

import math
import re
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from email.utils import parsedate_to_datetime
from importlib.metadata import version
from typing import Final, cast

from model_benchmarks.adapter import (
    MAX_ERROR_BODY_BYTES,
    MAX_REQUEST_BODY_BYTES,
    MAX_SUCCESS_BODY_BYTES,
    SIMULATED_ELAPSED_REASON,
    AdapterFailure,
    AuthorizationSource,
    ChargeStatus,
    CostBasis,
    ExchangeFinding,
    FailureCategory,
    Fidelity,
    IdentityMatch,
    IdentityObservation,
    ModelRequest,
    ModelTransport,
    TimingSource,
    TransportFailureCategory,
    TransportOutcome,
    TransportRequest,
    TransportTiming,
    _validated_aliases,
    compare_identity,
)
from model_benchmarks.adapter import ResponseClassification as Classification
from model_benchmarks.credentials import (
    BearerCredential,
    CredentialFormatError,
)
from model_benchmarks.errors import CredentialError, RecordError
from model_benchmarks.exchange import (
    AdapterResult,
    ExchangeRequest,
    ExchangeRequested,
    NormalizedBlock,
    RequestHeader,
    ResponseHeader,
    answer_fields,
    build_exchange,
    dump_exchange,
)
from model_benchmarks.jsonio import (
    JSONValue,
    dumps_canonical,
    ensure_utf8,
    has_credential_value_pattern,
    loads_strict,
)
from model_benchmarks.schema import (
    CostRecord,
    EvidenceStatus,
    Measurement,
    MeasurementStatus,
    ModelConfiguration,
    TokenUsage,
    Unit,
)

# Resolve installed package metadata once, not during pure validation/building.
_USER_AGENT: Final = f"model-benchmarks/{version('model-benchmarks')}"
_MODEL = re.compile(r"[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*")
_SLUG = re.compile(r"[a-z0-9-]+(/[a-z0-9-]+){0,3}")
_ROUTERS: Final = frozenset(
    {
        "openrouter/auto",
        "openrouter/auto-code",
        "openrouter/free",
        "openrouter/pareto-code",
        "openrouter/fusion",
        "nvidia/switchyard",
        "typesafe/jev-router",
    }
)
_EFFORTS: Final = frozenset(
    {"max", "xhigh", "high", "medium", "low", "minimal", "none"}
)
_PARAMETERS: Final = frozenset(
    {"output_token_limit", "temperature", "top_p", "seed", "reasoning", "provider"}
)
_PROVIDER: Final = frozenset(
    {
        "require_parameters",
        "data_collection",
        "zdr",
        "only",
        "ignore",
        "order",
        "allow_fallbacks",
    }
)


class ConfigurationRejectedError(RecordError):
    """A local configuration failure, with no credential or transport use."""

    category = FailureCategory.CONFIGURATION_REJECTED

    def __init__(self, path: str) -> None:
        super().__init__("OpenRouter configuration rejected", path)


class RequestTooLargeError(RecordError):
    """The actual canonical UTF-8 request exceeds A5's byte ceiling."""

    category = FailureCategory.REQUEST_TOO_LARGE

    def __init__(self) -> None:
        super().__init__("OpenRouter request exceeds 1 MiB", "request.body")


def _reject(path: str) -> None:
    raise ConfigurationRejectedError(path)


def _object(value: object, allowed: frozenset[str], path: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ConfigurationRejectedError(path)
    # Do not build a path from any caller-controlled unknown key.
    if any(type(key) is not str or key not in allowed for key in value):
        raise ConfigurationRejectedError(f"{path}.<unknown>")
    return value


def _model_id(value: object, path: str) -> str:
    if (
        type(value) is not str
        or len(value) > 256  # ExchangeRequested's evidence bound.
        or _MODEL.fullmatch(value) is None
        or value in _ROUTERS
        or has_credential_value_pattern(value)
    ):
        raise ConfigurationRejectedError(path)
    return value


def _integer(value: object, minimum: int, maximum: int, path: str) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ConfigurationRejectedError(path)
    return value


def _number(value: object, *, positive: bool, maximum: int, path: str) -> None:
    # Check the small range before isfinite: enormous ints must not overflow
    # float conversion. Bool is not a sampling number in this contract.
    if type(value) not in (int, float):
        _reject(path)
    numeric = cast(int | float, value)
    if not (0 < numeric <= maximum if positive else 0 <= numeric <= maximum):
        _reject(path)
    if not math.isfinite(numeric):
        _reject(path)


def _provider(value: object) -> dict[str, JSONValue]:
    path = "configuration.parameters.provider"
    provider = _object(value, _PROVIDER, path)
    if provider.get("require_parameters", True) is not True:
        _reject(f"{path}.require_parameters")
    collection = provider.get("data_collection", "deny")
    if type(collection) is not str or collection not in ("allow", "deny"):
        _reject(f"{path}.data_collection")
    result: dict[str, JSONValue] = {
        "require_parameters": True,
        "data_collection": cast(str, collection),
    }
    for key, default in (("zdr", True), ("allow_fallbacks", True)):
        setting = provider.get(key, default)
        if type(setting) is not bool:
            _reject(f"{path}.{key}")
        result[key] = cast(bool, setting)
    for key in ("only", "ignore", "order"):
        if key not in provider:
            continue
        items = provider[key]
        # ModelConfiguration deep-freezes JSON lists into tuples.
        if (
            type(items) not in (list, tuple)
            or not 1 <= len(cast(tuple[object, ...], items)) <= 16
        ):
            _reject(f"{path}.{key}")
        checked: list[JSONValue] = []
        for item in cast(tuple[object, ...], items):
            if (
                type(item) is not str
                or _SLUG.fullmatch(item) is None
                or has_credential_value_pattern(item)
                or item in checked
            ):
                _reject(f"{path}.{key}")
            checked.append(cast(str, item))
        result[key] = checked
    if set(cast(list[str], result.get("only", []))) & set(
        cast(list[str], result.get("ignore", []))
    ):
        _reject(path)
    return result


def _settings(
    configuration: ModelConfiguration,
) -> tuple[int, dict[str, JSONValue], dict[str, JSONValue]]:
    if not isinstance(configuration, ModelConfiguration):
        _reject("configuration")
    if configuration.provider != "openrouter":
        _reject("configuration.provider")
    if configuration.adapter != "openrouter":
        _reject("configuration.adapter")
    if configuration.runtime_model.status is not EvidenceStatus.UNAVAILABLE:
        _reject("configuration.runtime_model.status")
    path = "configuration.parameters"
    parameters = _object(configuration.parameters, _PARAMETERS, path)
    limit = _integer(
        parameters.get("output_token_limit"), 16, 32768, f"{path}.output_token_limit"
    )
    optional: dict[str, JSONValue] = {}
    for key, positive, maximum in (("temperature", False, 2), ("top_p", True, 1)):
        if key in parameters:
            _number(
                parameters[key],
                positive=positive,
                maximum=maximum,
                path=f"{path}.{key}",
            )
            optional[key] = cast(int | float, parameters[key])
    if "seed" in parameters:
        optional["seed"] = _integer(parameters["seed"], 0, 2**63 - 1, f"{path}.seed")
    if "reasoning" in parameters:
        reasoning_path = f"{path}.reasoning"
        reasoning = _object(
            parameters["reasoning"],
            frozenset({"effort", "max_tokens", "exclude"}),
            reasoning_path,
        )
        if ("effort" in reasoning) == ("max_tokens" in reasoning):
            _reject(reasoning_path)
        if reasoning.get("exclude", False) is not False:
            _reject(f"{reasoning_path}.exclude")
        selected: dict[str, JSONValue] = {"exclude": False}
        if "effort" in reasoning:
            effort = reasoning["effort"]
            if type(effort) is not str or effort not in _EFFORTS:
                _reject(f"{reasoning_path}.effort")
            selected["effort"] = cast(str, effort)
        if "max_tokens" in reasoning:
            selected["max_tokens"] = _integer(
                reasoning["max_tokens"], 1, limit - 1, f"{reasoning_path}.max_tokens"
            )
        optional["reasoning"] = selected
    return limit, optional, _provider(parameters.get("provider", {}))


def build_request_headers() -> tuple[tuple[str, str], ...]:
    """Credential-free headers; transport generates Host and Content-Length.

    RestrictedHTTPSTransport validates matching supplied fields and emits each
    field once. It never forwards an attribution or Authorization field here.
    """
    return (
        ("Content-Type", "application/json"),
        ("Accept", "application/json"),
        ("Accept-Encoding", "identity"),
        ("Connection", "close"),
        ("User-Agent", _USER_AGENT),
        ("X-OpenRouter-Metadata", "enabled"),
    )


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class PreparedRequest:
    """Pure request-side hand-off for M2c-3; no authorization material.

    ``requested.parameters`` preserves the frozen caller settings, while routing
    records the explicit effective provider defaults. ``request`` includes the
    two framing headers generated by the transport, not Authorization.
    """

    transport_request: TransportRequest = field(repr=False)
    requested: ExchangeRequested = field(repr=False)
    request: ExchangeRequest = field(repr=False)


class OpenRouterAdapter:
    """One explicit request, ephemeral authorization, and safe exchange evidence."""

    adapter_id = "openrouter"

    def __init__(
        self,
        *,
        transport: ModelTransport,
        credential_source: Callable[[], AuthorizationSource] | AuthorizationSource,
        monotonic_clock: Callable[[], int],
        wall_clock: Callable[[], datetime],
        id_generator: Callable[[], str],
        approved_models: frozenset[str],
        aliases: Mapping[str, frozenset[str]] | None = None,
    ) -> None:
        if type(approved_models) is not frozenset or not approved_models:
            _reject("approved_models")
        for model in approved_models:
            _model_id(model, "approved_models")
        # Reuse the common credential-pattern/control defence; alias targets
        # are reported identities, not authorization to request those models.
        self._aliases = _validated_aliases({} if aliases is None else aliases)
        for key, values in self._aliases.items():
            if key not in approved_models or len(key) > 256:
                _reject("aliases")
            for value in values:
                ensure_utf8(value, "aliases")
                if len(value) > 256:
                    _reject("aliases")
        self._approved_models = approved_models
        self._transport = transport
        self._credential_source = credential_source
        self._monotonic = monotonic_clock
        self._wall = wall_clock
        self._ids = id_generator

    @property
    def approved_models(self) -> frozenset[str]:
        return self._approved_models

    @property
    def aliases(self) -> Mapping[str, frozenset[str]]:
        return self._aliases

    def validate_configuration(self, configuration: ModelConfiguration) -> None:
        _settings(configuration)
        model = _model_id(
            configuration.requested_model, "configuration.requested_model"
        )
        if model not in self._approved_models:
            _reject("configuration.requested_model")

    def prepare_request(self, request: ModelRequest) -> PreparedRequest:
        """Validate configuration → model guard → body/size, without I/O."""
        if not isinstance(request, ModelRequest):
            _reject("request")
        configuration = request.configuration
        self.validate_configuration(configuration)
        limit, optional, routing = _settings(configuration)
        body_obj: dict[str, JSONValue] = {
            "model": configuration.requested_model,
            "messages": [{"role": "user", "content": request.assignment_text}],
            "max_completion_tokens": limit,
            "stream": False,
            "provider": routing,
            **optional,
        }
        # The prompt alone cannot fit, even before JSON escaping/envelope.
        if len(request.prompt_bytes) > MAX_REQUEST_BODY_BYTES:
            raise RequestTooLargeError()
        # ModelConfiguration already caps its entire serialization at 16 MiB;
        # the capped prompt adds at most 6 MiB with JSON escaping. Allow this
        # temporary serialization so A5, not the generic JSON cap, categorizes it.
        body = dumps_canonical(body_obj, max_bytes=32 * MAX_REQUEST_BODY_BYTES)
        if len(body) > MAX_REQUEST_BODY_BYTES:
            raise RequestTooLargeError()
        transport_request = TransportRequest(
            method="POST",
            host="openrouter.ai",
            port=443,
            path="/api/v1/chat/completions",
            headers=build_request_headers(),
            body=body,
        )
        return PreparedRequest(
            transport_request=transport_request,
            requested=ExchangeRequested(
                model=configuration.requested_model,
                provider=configuration.provider,
                configuration_fingerprint=request.configuration_fingerprint,
                prompt_sha256=request.prompt_sha256,
                assignment_fingerprint=request.assignment_fingerprint,
                benchmark_fingerprint=request.benchmark_fingerprint,
                output_token_limit=limit,
                parameters=configuration.parameters,
                routing=routing,
            ),
            request=ExchangeRequest(
                method=transport_request.method,
                host=transport_request.host,
                port=transport_request.port,
                path=transport_request.path,
                headers=tuple(
                    RequestHeader(name=name, value=value)
                    for name, value in (
                        ("Host", "openrouter.ai"),
                        *transport_request.headers,
                        ("Content-Length", str(len(body))),
                    )
                ),
                body=body,
            ),
        )

    def invoke(self, request: ModelRequest) -> AdapterResult:
        """Raise fixed local/programming errors; return observed failure evidence.

        Re-raise outside handlers, clearing even an ambient caller's exception
        context. Never let injected dependencies attach secret diagnostics.
        """
        error: BaseException
        try:
            return self._invoke(request)
        except ConfigurationRejectedError:
            error = ConfigurationRejectedError("request")
        except RequestTooLargeError:
            error = RequestTooLargeError()
        except KeyboardInterrupt:
            error = KeyboardInterrupt("OpenRouter invocation interrupted")
        except SystemExit:
            error = SystemExit("OpenRouter invocation terminated")
        except GeneratorExit:
            error = GeneratorExit("OpenRouter invocation closed")
        except BaseException:
            error = RecordError("OpenRouter invocation failed", "invoke")
        try:
            raise error from None
        finally:
            error.__context__ = None

    def _invoke(self, request: ModelRequest) -> AdapterResult:
        prepared = self.prepare_request(request)
        mono_start = self._monotonic()
        started_at = self._wall()
        authorization = None
        secret = b""
        # Snapshot validated token bytes once: transport and normalizer must
        # see the same credential even if a structural source is stateful.
        try:
            source = self._credential_source
            # The source is a trusted injected structural dependency. Keep its
            # callable-result narrowing explicit for both independent checkers.
            credential: object = source() if callable(source) else source
            name, header = cast(AuthorizationSource, credential).authorization_header()
            if (
                type(name) is not str
                or name.lower() != "authorization"
                or type(header) is not bytes
                or not header.startswith(b"Bearer ")
            ):
                raise CredentialFormatError("invalid authorization", "credential")
            authorization = BearerCredential.from_token_bytes(header[7:])
            secret = header[7:]
        except CredentialError:
            # Catch the stable family, not leaf identities that can be replaced
            # by a reloaded credential implementation. Never copy diagnostics.
            pass
        outcome = None
        transport_offset = 0
        if authorization is not None:
            # Include decoded prompt/configuration: JSON escaping can hide the
            # key in raw outgoing bytes. No unsafe request is sent or returned.
            if _secret_in(
                [
                    prepared.request.body,
                    prepared.request.to_json_obj(),
                    prepared.requested.to_json_obj(),
                    request.assignment_text,
                    loads_strict(prepared.request.body),
                ],
                secret,
            ):
                raise ConfigurationRejectedError("request")
            transport_offset = max(0, self._monotonic() - mono_start)
            outcome = self._transport.send(
                prepared.transport_request, authorization=authorization
            )
        mono_end = self._monotonic()
        finished_at = self._wall()
        source_kind = (
            TimingSource.MEASURED if outcome is None else outcome.timing.source
        )
        elapsed_ns = max(0, mono_end - mono_start)
        phases = () if outcome is None else outcome.timing.phases
        if outcome is not None and source_kind is TimingSource.SIMULATED:
            elapsed_ns = outcome.timing.elapsed_ns
        else:
            phases = tuple(
                (phase, offset + transport_offset) for phase, offset in phases
            )
        timing = TransportTiming(
            source=source_kind,
            started_at=started_at,
            finished_at=finished_at,
            elapsed_ns=elapsed_ns,
            phases=phases,
        )
        limit = prepared.requested.output_token_limit
        assert limit is not None
        evidence = _invocation_evidence(
            outcome,
            requested_model=prepared.requested.model,
            limit=limit,
            secret=secret,
            aliases=self._aliases,
        )
        findings = set(evidence.findings)
        if source_kind is TimingSource.SIMULATED:
            findings.add(ExchangeFinding.SIMULATED_TIMING)
        if outcome is not None:
            findings.update(outcome.findings)
        body: bytes | None = None
        fidelity = Fidelity.ABSENT
        if evidence.withhold_body:
            fidelity = Fidelity.WITHHELD
        elif outcome is not None and outcome.status is not None:
            body = outcome.body
            fidelity = Fidelity.EXACT if outcome.body_complete else Fidelity.TRUNCATED
            if fidelity is Fidelity.TRUNCATED:
                findings.add(ExchangeFinding.RESPONSE_BODY_TRUNCATED)
        record = build_exchange(
            exchange_id=self._ids(),
            adapter=self.adapter_id,
            requested_model=prepared.requested.model,
            requested_provider=prepared.requested.provider,
            configuration_fingerprint=request.configuration_fingerprint,
            prompt_sha256=request.prompt_sha256,
            assignment_fingerprint=request.assignment_fingerprint,
            benchmark_fingerprint=request.benchmark_fingerprint,
            output_token_limit=limit,
            parameters=prepared.requested.parameters,
            routing=prepared.requested.routing,
            request_body=prepared.request.body,
            request_host=prepared.request.host,
            request_port=prepared.request.port,
            request_path=prepared.request.path,
            request_method=prepared.request.method,
            request_headers=tuple((h.name, h.value) for h in prepared.request.headers),
            response_status=None if outcome is None else outcome.status,
            response_headers=tuple((h.name, h.value) for h in evidence.headers),
            response_fidelity=fidelity,
            response_body=body,
            response_received_len=0 if outcome is None else outcome.received_len,
            normalized=evidence.normalized,
            identity=evidence.identity,
            usage=evidence.tokens,
            cost=evidence.cost,
            cost_basis=evidence.cost_basis,
            timing=timing,
            failure=evidence.failure,
            findings=tuple(sorted(findings, key=lambda item: item.value)),
        )
        encoded = dump_exchange(record)
        # Also scan decoded fields: Base64 body evidence and JSON escapes must
        # not defeat the final publication barrier. Fail closed without bytes.
        if secret and (
            _secret_in(encoded, secret) or _secret_in(record.to_json_obj(), secret)
        ):
            raise RecordError("unsafe exchange evidence", "exchange")
        elapsed = (
            Measurement.unavailable(Unit.NANOSECONDS, SIMULATED_ELAPSED_REASON)
            if source_kind is TimingSource.SIMULATED
            else Measurement(
                unit=Unit.NANOSECONDS,
                status=MeasurementStatus.MEASURED,
                value=elapsed_ns,
                source="injected monotonic clock",
            )
        )
        return AdapterResult.from_exchange(encoded, elapsed=elapsed)


# Response helpers consume untrusted provider data, never provider diagnostics.
_RESPONSE_HEADERS: Final = frozenset(
    {
        "content-type",
        "content-length",
        "content-encoding",
        "transfer-encoding",
        "date",
        "retry-after",
        "x-ratelimit-limit",
        "x-ratelimit-remaining",
        "x-ratelimit-reset",
    }
)
_JSON_ESCAPE = re.compile(
    r"\\u([dD][89aAbB][0-9a-fA-F]{2})\\u([dD][c-fC-F][0-9a-fA-F]{2})"
    r'|\\u([0-9a-fA-F]{4})|\\(["\\/bfnrt])'
)
_SIMPLE_ESCAPES: Final = {
    '"': '"',
    "\\": "\\",
    "/": "/",
    "b": "\b",
    "f": "\f",
    "n": "\n",
    "r": "\r",
    "t": "\t",
}
_ERROR_TYPES: Final = frozenset({"refusal", "content_policy_violation"})
# This is the only budget-source enum actually named in the frozen reference.
_BUDGET_SOURCES: Final = frozenset({"openrouter_in_flight_budget"})


@dataclass(frozen=True, slots=True, kw_only=True, repr=False)
class ResponseNormalization:
    """Safe M2c-3 hand-off, not an exchange and never a copy of raw JSON.

    Exactly one of normalized/failure is produced by normalize_response.
    If withhold_body is true, discard *all* original body/header evidence.
    Header dates are retained verbatim; no clock-dependent conversion occurs.
    """

    normalized: NormalizedBlock | None
    failure: AdapterFailure | None
    identity: IdentityObservation
    tokens: TokenUsage
    cost: CostRecord
    cost_basis: CostBasis
    findings: tuple[ExchangeFinding, ...]
    headers: tuple[ResponseHeader, ...]
    withhold_body: bool = False

    @property
    def reasoning_only(self) -> bool:
        """Derived N10 flag; existing exchange fields retain all its inputs."""
        return (
            self.normalized is not None
            and self.normalized.classification is Classification.OUTPUT_LIMITED
            and self.normalized.answer is not None
            and not self.normalized.answer.strip()
            and self.tokens.reasoning.value is not None
            and self.tokens.reasoning.value > 0
        )


def _mapping(value: object) -> Mapping[str, object]:
    return cast(Mapping[str, object], value) if type(value) is dict else {}


def _secret_in(value: object, secret: bytes) -> bool:
    """Scan decoded values/keys and extracted evidence, without retaining secret."""
    if isinstance(value, str):
        return secret in value.encode("utf-8", errors="surrogatepass")
    if isinstance(value, bytes):
        return secret in value
    if isinstance(value, Mapping):
        return any(
            _secret_in(key, secret) or _secret_in(item, secret)
            for key, item in value.items()
        )
    if isinstance(value, (list, tuple)):
        return any(_secret_in(item, secret) for item in value)
    return False


def _decode_json_escapes_lenient(text: str) -> str:
    """Scan-only, single-pass decoding, independent of JSON string boundaries.

    Valid escapes decode even in unterminated strings or malformed documents.
    Unknown/incomplete escapes remain unchanged. Pair surrogates before lone
    code units; _secret_in uses surrogatepass for the latter. Never parse values
    or make invalid JSON acceptable, and never recursively unescape output.
    """

    def decoded(match: re.Match[str]) -> str:
        high, low, code, simple = match.groups()
        if high is not None:
            return chr(
                0x10000 + ((int(high, 16) - 0xD800) << 10) + int(low, 16) - 0xDC00
            )
        if code is not None:
            return chr(int(code, 16))
        return _SIMPLE_ESCAPES[simple]

    return _JSON_ESCAPE.sub(decoded, text)


def _escaped_secret_in_invalid_json(body: bytes, secret: bytes) -> bool:
    """Contain escaped secrets across the whole body, even with no closing quote."""
    return _secret_in(
        _decode_json_escapes_lenient(body.decode("utf-8", errors="replace")), secret
    )


def _response_exposes_secret(
    body: bytes,
    headers: Sequence[tuple[str, str]],
    secret: bytes,
) -> bool:
    """Common retention barrier for every response path, including failures.

    Header escape decoding is conservative scan-only containment, not HTTP
    interpretation. Even unretained headers participate before filtering.
    """
    return (
        _secret_in(body, secret)
        or _secret_in(headers, secret)
        or _escaped_secret_in_invalid_json(body, secret)
        or any(
            _secret_in(_decode_json_escapes_lenient(text), secret)
            for pair in headers
            for text in pair
        )
    )


def _count(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 10**9 else None


def _token_usage(
    data: Mapping[str, object], limit: int, findings: set[ExchangeFinding]
) -> TokenUsage:
    usage = _mapping(data.get("usage"))
    counts = {
        "input": _count(usage.get("prompt_tokens")),
        "output": _count(usage.get("completion_tokens")),
        "cached": _count(
            _mapping(usage.get("prompt_tokens_details")).get("cached_tokens")
        ),
        "reasoning": _count(
            _mapping(usage.get("completion_tokens_details")).get("reasoning_tokens")
        ),
    }
    for subset, parent in (("cached", "input"), ("reasoning", "output")):
        child, total = counts[subset], counts[parent]
        if child is not None and (total is None or child > total):
            counts[subset] = None
    total = _count(usage.get("total_tokens"))
    if total is None or any(value is None for value in counts.values()):
        findings.add(ExchangeFinding.TOKEN_ACCOUNTING_INVALID)
    if (
        total is not None
        and counts["input"] is not None
        and counts["output"] is not None
        and total != counts["input"] + counts["output"]
    ):
        findings.add(ExchangeFinding.TOKEN_TOTAL_MISMATCH)
    if counts["output"] is not None and counts["output"] > limit:
        findings.add(ExchangeFinding.TOKEN_COUNT_ABOVE_LIMIT)

    def measurement(name: str) -> Measurement:
        value = counts[name]
        return (
            Measurement.unavailable(Unit.TOKENS, "optional token count unavailable")
            if value is None
            else Measurement(
                unit=Unit.TOKENS,
                status=MeasurementStatus.REPORTED,
                value=value,
                source="OpenRouter usage",
            )
        )

    return TokenUsage(
        input=measurement("input"),
        output=measurement("output"),
        cached=measurement("cached"),
        reasoning=measurement("reasoning"),
    )


def _cost(
    data: Mapping[str, object], findings: set[ExchangeFinding]
) -> tuple[CostRecord, CostBasis]:
    usage = _mapping(data.get("usage"))
    actual = Measurement.unavailable(Unit.USD, "reported cost unavailable")
    basis = CostBasis.UNAVAILABLE
    if usage.get("is_byok") is True:
        findings.add(ExchangeFinding.COST_EXCLUDES_UPSTREAM)
    elif "is_byok" in usage and type(usage["is_byok"]) is not bool:
        findings.add(ExchangeFinding.COST_INVALID)
    else:
        value = usage.get("cost")
        if type(value) is int:
            value = Decimal(value)
        if isinstance(value, Decimal) and value.is_finite() and value >= 0:
            # Decimal('-0') is mathematically nonnegative; the M1 money record
            # forbids signed values, so remove only a zero's sign, not precision.
            value = value.copy_abs() if value.is_zero() else value
            with suppress(RecordError):
                actual = Measurement(
                    unit=Unit.USD,
                    status=MeasurementStatus.REPORTED,
                    value=value,
                    source="OpenRouter usage.cost (USD unverified)",
                )
                basis = CostBasis.PROVIDER_REPORTED
        if basis is CostBasis.UNAVAILABLE:
            findings.add(ExchangeFinding.COST_INVALID)
    return CostRecord(
        actual=actual,
        estimated=Measurement.unavailable(Unit.USD, "no frozen pricing reference"),
    ), basis


def _identity(
    data: Mapping[str, object],
    requested: str,
    aliases: Mapping[str, frozenset[str]],
    findings: set[ExchangeFinding],
) -> IdentityObservation:
    reported: str | None = None
    provider: str | None = None
    generation: str | None = None
    candidate = data.get("model")
    if type(candidate) is str:
        with suppress(RecordError):
            reported = compare_identity(
                requested, candidate, aliases=aliases
            ).reported_model
    candidate = data.get("provider")
    if type(candidate) is str:
        with suppress(RecordError):
            provider = compare_identity(
                requested, None, reported_provider=candidate
            ).reported_provider
    candidate = data.get("id")
    if type(candidate) is str:
        with suppress(RecordError):
            generation = compare_identity(
                requested, None, generation_id=candidate
            ).generation_id
    result = compare_identity(
        requested,
        reported,
        aliases=aliases,
        reported_provider=provider,
        generation_id=generation,
    )
    if provider is None:
        findings.add(ExchangeFinding.REPORTED_PROVIDER_UNAVAILABLE)
    if result.match is IdentityMatch.MISMATCH:
        findings.add(ExchangeFinding.IDENTITY_MISMATCH)
    return result


def _retained_headers(headers: Sequence[tuple[str, str]]) -> tuple[ResponseHeader, ...]:
    retained: list[ResponseHeader] = []
    for name, value in headers:
        if name.lower() not in _RESPONSE_HEADERS:
            continue
        if name.lower() == "retry-after":
            if re.fullmatch(r"[0-9]{1,5}", value) is not None:
                if int(value) > 86400:
                    continue
            else:
                valid_date = False
                with suppress(ValueError, TypeError, OverflowError):
                    valid_date = parsedate_to_datetime(value).utcoffset() is not None
                if not valid_date:
                    continue
        with suppress(RecordError):
            header = ResponseHeader(name=name, value=value)
            if len(retained) < 32:
                retained.append(header)
    return tuple(retained)


def _retry_seconds(headers: tuple[ResponseHeader, ...]) -> int | None:
    values = [
        header.value for header in headers if header.name.lower() == "retry-after"
    ]
    # Ambiguous duplicate fields do not become a numeric retry recommendation.
    if len(values) == 1 and re.fullmatch(r"[0-9]{1,5}", values[0]):
        return int(values[0])
    return None


def _error_details(
    data: Mapping[str, object], status: int, findings: set[ExchangeFinding]
) -> tuple[str | None, str | None, str | None]:
    error = _mapping(data.get("error"))
    metadata = _mapping(error.get("metadata"))
    error_type = metadata.get("error_type")
    error_type = (
        error_type if type(error_type) is str and error_type in _ERROR_TYPES else None
    )
    source = metadata.get("limit_source")
    # Retain safe structured sources but classify budget only for named enums.
    safe_source: str | None = None
    if type(source) is str:
        with suppress(RecordError):
            safe_source = AdapterFailure(
                category=FailureCategory.PROVIDER_ERROR, limit_source=source
            ).limit_source
    code = error.get("code")
    safe_code: str | None = None
    if type(code) is int:
        if code != status:
            findings.add(ExchangeFinding.HTTP_STATUS_CODE_MISMATCH)
        safe_code = str(code)
    elif type(code) is str:
        if not (
            len(code) <= 64
            and code.isascii()
            and code.isdigit()
            and int(code) == status
        ):
            findings.add(ExchangeFinding.HTTP_STATUS_CODE_MISMATCH)
        safe_code = code
    if safe_code is not None:
        candidate = safe_code
        safe_code = None
        with suppress(RecordError):
            safe_code = AdapterFailure(
                category=FailureCategory.PROVIDER_ERROR, provider_code=candidate
            ).provider_code
    return error_type, safe_source, safe_code


def _finish_token(value: object) -> str | None:
    if type(value) is str:
        with suppress(RecordError):
            return NormalizedBlock(
                classification=Classification.INDETERMINATE, finish_reason=value
            ).finish_reason
    return None


def _content(value: object) -> str | None:
    if value is None:
        return ""
    if type(value) is str:
        return value
    if type(value) is list:
        parts: list[str] = []
        for part in value:
            item = _mapping(part)
            if item.get("type") != "text" or type(item.get("text")) is not str:
                return None  # Never silently discard non-text candidate material.
            parts.append(cast(str, item["text"]))
        return "".join(parts)
    return None


def _reasoning(message: Mapping[str, object]) -> tuple[bool, int | None]:
    reasoning = message.get("reasoning")
    details = message.get("reasoning_details")
    present = reasoning is not None or details is not None
    if type(reasoning) is str:
        return present, len(reasoning.encode("utf-8"))
    if type(details) is list:
        # Count text only, without a second full reasoning copy or JSON dump.
        lengths = [
            len(cast(str, item["text"]).encode("utf-8"))
            for raw in details
            if (item := _mapping(raw)).get("type") == "reasoning.text"
            and type(item.get("text")) is str
        ]
        return present, sum(lengths) if lengths else None
    return present, None


def _classify_200(
    data: Mapping[str, object], valid_model: bool
) -> tuple[
    Classification | None, FailureCategory | None, Mapping[str, object], str | None
]:
    # The order here is the provider reference's explicit first-match order.
    if "error" in data:
        return None, FailureCategory.PROVIDER_ERROR, {}, None
    choices = data.get("choices")
    if type(choices) is not list or len(choices) != 1 or type(choices[0]) is not dict:
        return None, FailureCategory.PROTOCOL_ERROR, {}, None
    choice = _mapping(choices[0])
    if choice.get("finish_reason") == "error" or "error" in choice:
        return None, FailureCategory.PROVIDER_ERROR, {}, None
    message = _mapping(choice.get("message"))
    content = _content(message.get("content"))
    if (
        data.get("object") != "chat.completion"
        or type(data.get("created")) is not int
        or not valid_model
        or type(choice.get("index")) is not int
        or choice["index"] != 0
        or message.get("role") != "assistant"
        or "content" not in message
        or content is None
        or (
            message.get("tool_calls") is not None
            and type(message["tool_calls"]) is not list
        )
        or (message.get("refusal") is not None and type(message["refusal"]) is not str)
        or (
            choice.get("finish_reason") is not None
            and type(choice["finish_reason"]) is not str
        )
    ):
        return None, FailureCategory.PROTOCOL_ERROR, {}, None
    finish = choice.get("finish_reason")
    if message.get("tool_calls") or finish == "tool_calls":
        classification = Classification.UNEXPECTED_TOOL_CALLS
    elif message.get("refusal"):
        classification = Classification.REFUSAL
    elif finish == "content_filter":
        classification = Classification.FILTERED
    elif finish == "length":
        classification = Classification.OUTPUT_LIMITED
    elif not content.strip():
        classification = Classification.EMPTY_ANSWER
    elif finish == "stop":
        classification = Classification.COMPLETED
    else:
        classification = Classification.INDETERMINATE
    return classification, None, message, content


def _http_category(
    status: int, error_type: str | None, source: str | None
) -> tuple[Classification | None, FailureCategory | None, bool]:
    if status == 403:
        if source in _BUDGET_SOURCES:
            return None, FailureCategory.BUDGET_LIMIT, True
        if error_type == "refusal":
            return Classification.REFUSAL, None, False
        if error_type == "content_policy_violation":
            return Classification.FILTERED, None, False
        return None, FailureCategory.PERMISSION_DENIED, True
    if status == 402:
        return (
            None,
            FailureCategory.CREDIT_LIMIT,
            source != "openrouter_in_flight_budget",
        )
    categories = {
        400: FailureCategory.REQUEST_REJECTED,
        413: FailureCategory.REQUEST_REJECTED,
        422: FailureCategory.REQUEST_REJECTED,
        401: FailureCategory.AUTH_FAILED,
        404: FailureCategory.NOT_FOUND_OR_NO_ROUTE,
        408: FailureCategory.UPSTREAM_TIMEOUT,
        524: FailureCategory.UPSTREAM_TIMEOUT,
        429: FailureCategory.RATE_LIMITED,
        500: FailureCategory.SERVER_ERROR,
        502: FailureCategory.PROVIDER_UNAVAILABLE,
        503: FailureCategory.PROVIDER_UNAVAILABLE,
        529: FailureCategory.PROVIDER_UNAVAILABLE,
    }
    category = categories.get(
        status,
        FailureCategory.SERVER_ERROR
        if status >= 500
        else FailureCategory.PROTOCOL_ERROR,
    )
    if 300 <= status <= 399:
        category = FailureCategory.UNEXPECTED_REDIRECT
    return None, category, status == 401


def _withheld(
    status: int, identity: IdentityObservation, limit: int
) -> ResponseNormalization:
    return ResponseNormalization(
        normalized=None,
        failure=AdapterFailure(
            category=FailureCategory.SECRET_EXPOSURE,
            http_status=status,
            halt_advised=True,
        ),
        identity=identity,
        tokens=_token_usage({}, limit, set()),
        cost=_cost({}, set())[0],
        cost_basis=CostBasis.UNAVAILABLE,
        findings=(ExchangeFinding.RESPONSE_BODY_WITHHELD,),
        headers=(),
        withhold_body=True,
    )


def _invocation_evidence(
    outcome: TransportOutcome | None,
    *,
    requested_model: str,
    limit: int,
    secret: bytes,
    aliases: Mapping[str, frozenset[str]],
) -> ResponseNormalization:
    """Map transport evidence without inventing delivery/charge observations."""
    if outcome is not None and outcome.failure is None:
        assert outcome.status is not None
        return normalize_response(
            status=outcome.status,
            headers=outcome.headers,
            body=outcome.body,
            body_complete=outcome.body_complete,
            requested_model=requested_model,
            output_token_limit=limit,
            known_secret=secret,
            aliases=aliases,
        )
    category = FailureCategory.CREDENTIAL_UNAVAILABLE
    status = None
    charge = ChargeStatus.NOT_SENT
    headers: tuple[ResponseHeader, ...] = ()
    withheld = False
    if outcome is not None:
        assert outcome.failure is not None
        category = FailureCategory(outcome.failure.category.value)
        status = outcome.status
        charge = outcome.failure.charge_status
        withheld = outcome.failure.category is TransportFailureCategory.SECRET_EXPOSURE
        # Failed/partial responses still require decoded containment, even if
        # transport already caught raw secrets. Never normalize partial answers.
        parsed: object = None
        with suppress(RecordError):
            parsed = loads_strict(outcome.body, parse_float_decimal=True)
        withheld = withheld or _response_exposes_secret(
            outcome.body, outcome.headers, secret
        )
        withheld = withheld or _secret_in(parsed, secret)
        if withheld:
            category = FailureCategory.SECRET_EXPOSURE
        else:
            headers = _retained_headers(outcome.headers)
    return ResponseNormalization(
        normalized=None,
        failure=AdapterFailure(
            category=category,
            http_status=status,
            charge_status=charge,
            retry_after_s=_retry_seconds(headers),
            halt_advised=category
            in (
                FailureCategory.CREDENTIAL_UNAVAILABLE,
                FailureCategory.SECRET_EXPOSURE,
            ),
        ),
        identity=compare_identity(requested_model, None, aliases=aliases),
        tokens=_token_usage({}, limit, set()),
        cost=_cost({}, set())[0],
        cost_basis=CostBasis.UNAVAILABLE,
        findings=(ExchangeFinding.RESPONSE_BODY_WITHHELD,) if withheld else (),
        headers=headers,
        withhold_body=withheld,
    )


def normalize_response(
    *,
    status: int,
    headers: Sequence[tuple[str, str]],
    body: bytes,
    body_complete: bool,
    requested_model: str,
    output_token_limit: int,
    known_secret: bytes,
    aliases: Mapping[str, frozenset[str]] | None = None,
) -> ResponseNormalization:
    """Normalize provider evidence without I/O, clocks, or credential access.

    Inputs are trusted transport-shaped scalars plus untrusted body/header text.
    M2c-3 handles transport failures first (including SECRET_EXPOSURE), retaining
    actual received lengths/fidelity; this function never invents those lengths.
    """
    if type(known_secret) is not bytes or not known_secret:
        raise RecordError("expected nonempty known-secret bytes", "known_secret")
    if type(status) is not int or not 100 <= status <= 599:
        raise RecordError("expected HTTP status in 100..599", "status")
    if type(body) is not bytes or type(body_complete) is not bool:
        raise RecordError("invalid response body contract", "body")
    # Outgoing containment is M2c-3's responsibility. Refuse unsafe trusted
    # identity instead of fabricating a replacement requested model.
    if _secret_in(requested_model, known_secret):
        raise RecordError("unsafe requested identity", "requested_model")
    alias_map = {} if aliases is None else aliases
    empty_identity = compare_identity(requested_model, None, aliases=alias_map)
    exposed = _response_exposes_secret(body, headers, known_secret)
    parsed: object = None
    if not exposed:
        with suppress(RecordError):
            parsed = loads_strict(
                body,
                parse_float_decimal=True,
                max_bytes=MAX_SUCCESS_BODY_BYTES
                if status == 200
                else MAX_ERROR_BODY_BYTES,
            )
        exposed = _secret_in(parsed, known_secret)

    findings: set[ExchangeFinding] = set()
    data = _mapping(parsed) if not exposed else {}
    tokens = _token_usage(data, output_token_limit, findings)
    cost, basis = _cost(data, findings)
    if exposed:
        return _withheld(status, empty_identity, output_token_limit)
    retained = _retained_headers(headers)
    identity = _identity(data, requested_model, alias_map, findings)
    error_type, source, code = _error_details(data, status, findings)
    message: Mapping[str, object] = {}
    content: str | None = None
    halt = False
    classification: Classification | None
    category: FailureCategory | None
    if not body_complete:
        classification, category = None, FailureCategory.INCOMPLETE_BODY
    elif status == 200:
        if parsed is None:
            classification, category = None, FailureCategory.PROTOCOL_ERROR
        else:
            classification, category, message, content = _classify_200(
                data, identity.reported_model is not None
            )
    else:
        classification, category, halt = _http_category(status, error_type, source)
    if _secret_in(content, known_secret):
        return _withheld(status, empty_identity, output_token_limit)
    normalized = None
    failure = None
    if category is not None:
        failure = AdapterFailure(
            category=category,
            http_status=status,
            error_type=error_type,
            limit_source=source,
            provider_code=code,
            retry_after_s=_retry_seconds(retained),
            halt_advised=halt,
        )
    else:
        assert classification is not None
        copy = answer_fields(content)
        if copy.too_large:
            findings.add(ExchangeFinding.ANSWER_TOO_LARGE)
        present, length = _reasoning(message)
        choices = data.get("choices")
        choice = (
            _mapping(choices[0]) if type(choices) is list and len(choices) == 1 else {}
        )
        normalized = NormalizedBlock(
            classification=classification,
            answer=copy.answer,
            answer_complete=copy.answer_complete,
            reasoning_present=present,
            reasoning_len=length,
            finish_reason=_finish_token(choice.get("finish_reason")),
            native_finish_reason=_finish_token(choice.get("native_finish_reason")),
        )
    result = ResponseNormalization(
        normalized=normalized,
        failure=failure,
        identity=identity,
        tokens=tokens,
        cost=cost,
        cost_basis=basis,
        findings=tuple(sorted(findings, key=lambda item: item.value)),
        headers=retained,
    )
    # Joining text parts can create a secret absent from individual values.
    # Scan every extracted field, not just raw/decoded input.
    extracted = [
        identity.to_json_obj(),
        tokens.to_json_obj(),
        cost.to_json_obj(),
        None if normalized is None else normalized.to_json_obj(),
        None if failure is None else failure.to_json_obj(),
        [header.to_json_obj() for header in retained],
    ]
    if _secret_in(extracted, known_secret):
        return _withheld(status, empty_identity, output_token_limit)
    return result
