"""Pure OpenRouter request preparation; invocation is deferred to M2c-3.

The injected dependencies are stored, never consulted during preparation.
Only an explicit frozen model allowlist authorizes requested model identities.
"""

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from importlib.metadata import version
from typing import Final, cast

from model_benchmarks.adapter import (
    MAX_REQUEST_BODY_BYTES,
    AuthorizationSource,
    FailureCategory,
    ModelRequest,
    ModelTransport,
    TransportRequest,
    _validated_aliases,
)
from model_benchmarks.errors import RecordError
from model_benchmarks.exchange import (
    AdapterResult,
    ExchangeRequest,
    ExchangeRequested,
    RequestHeader,
)
from model_benchmarks.jsonio import (
    JSONValue,
    dumps_canonical,
    ensure_utf8,
    has_credential_value_pattern,
)
from model_benchmarks.schema import EvidenceStatus, ModelConfiguration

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
    """Request-side ModelAdapter skeleton. No invocation I/O is implemented."""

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
        raise NotImplementedError("OpenRouter invocation is deferred to M2c-3")
