"""Request policy derived from docs/providers/openrouter.md v1, not constants."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from importlib.metadata import version
from typing import Any

import pytest

from model_benchmarks.adapter import (
    AuthorizationSource,
    FailureCategory,
    IdentityMatch,
    ModelRequest,
    TransportOutcome,
    TransportRequest,
    compare_identity,
)
from model_benchmarks.errors import HarnessError
from model_benchmarks.exchange import ModelAdapter
from model_benchmarks.jsonio import sha256_hex
from model_benchmarks.openrouter import (
    ConfigurationRejectedError,
    OpenRouterAdapter,
    RequestTooLargeError,
    build_request_headers,
)
from model_benchmarks.schema import EvidenceStatus, ModelConfiguration, ObservedText


class Dependencies:
    """Record every dependency call, even one whose result is not used."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def send(
        self, request: TransportRequest, *, authorization: AuthorizationSource | None
    ) -> TransportOutcome:
        self.calls.append("transport")
        raise AssertionError("transport must not be used")

    def credential(self) -> AuthorizationSource:
        self.calls.append("credential")
        raise AssertionError("credential must not be loaded")

    def authorization_header(self) -> tuple[str, bytes]:
        self.calls.append("authorization")
        raise AssertionError("authorization must not be read")

    def monotonic(self) -> int:
        self.calls.append("monotonic")
        return 0

    def wall(self) -> datetime:
        self.calls.append("wall")
        return datetime(2026, 1, 1, tzinfo=UTC)

    def identifier(self) -> str:
        self.calls.append("id")
        return "exchange-1"


@pytest.fixture
def deps() -> Iterator[Dependencies]:
    dependencies = Dependencies()
    yield dependencies
    # This applies to every rejection, construction, and successful build test.
    assert dependencies.calls == []


def adapter(deps: Dependencies, **kwargs: Any) -> OpenRouterAdapter:
    options: dict[str, Any] = {
        "transport": deps,
        "credential_source": deps.credential,
        "monotonic_clock": deps.monotonic,
        "wall_clock": deps.wall,
        "id_generator": deps.identifier,
        "approved_models": frozenset({"example/model"}),
    }
    options.update(kwargs)
    return OpenRouterAdapter(**options)


def configuration(**parameters: Any) -> ModelConfiguration:
    return ModelConfiguration(
        provider="openrouter",
        adapter="openrouter",
        requested_model="example/model",
        parameters={"output_token_limit": 16, **parameters},
        runtime_model=ObservedText(
            status=EvidenceStatus.UNAVAILABLE, reason="not verified"
        ),
    )


def request(
    config: ModelConfiguration | None = None, prompt: str = "Assignment.\n"
) -> ModelRequest:
    config = configuration() if config is None else config
    return ModelRequest(
        assignment_text=prompt,
        prompt_bytes=prompt.encode(),
        prompt_sha256=sha256_hex(prompt.encode()),
        assignment_fingerprint="a" * 64,
        benchmark_fingerprint="b" * 64,
        configuration=config,
        configuration_fingerprint=config.configuration_fingerprint(),
    )


def reject(
    deps: Dependencies, parameters: dict[str, Any], **attributes: Any
) -> ConfigurationRejectedError:
    # Exercise the guard even for values the neutral schema rejects first (e.g.
    # NaN, empty model). Start with a valid linked request, then deliberately
    # mutate the frozen config. Ordinary caller construction remains stricter.
    invocation = request()
    object.__setattr__(invocation.configuration, "parameters", parameters)
    for key, value in attributes.items():
        object.__setattr__(invocation.configuration, key, value)
    subject = adapter(deps)
    with pytest.raises(ConfigurationRejectedError) as validation:
        subject.validate_configuration(invocation.configuration)
    with pytest.raises(ConfigurationRejectedError) as preparation:
        subject.prepare_request(invocation)
    assert str(validation.value) == str(preparation.value)
    assert preparation.value.category is FailureCategory.CONFIGURATION_REJECTED
    assert preparation.value.message == "OpenRouter configuration rejected"
    assert preparation.value.__cause__ is preparation.value.__context__ is None
    return preparation.value


@pytest.mark.parametrize("limit", [16, 32768])
def test_output_limit_valid(deps: Dependencies, limit: int) -> None:
    prepared = adapter(deps).prepare_request(
        request(configuration(output_token_limit=limit))
    )
    assert json.loads(prepared.transport_request.body)["max_completion_tokens"] == limit


@pytest.mark.parametrize("value", [15, 32769, True, False, 16.0, "16", None])
def test_output_limit_invalid(deps: Dependencies, value: Any) -> None:
    reject(deps, {"output_token_limit": value})


def test_output_limit_required(deps: Dependencies) -> None:
    reject(deps, {})


@pytest.mark.parametrize(
    "key,value",
    [
        ("temperature", 0),
        ("temperature", 2),
        ("temperature", 0.25),
        ("top_p", 1),
        ("top_p", 0.000001),
        ("seed", 0),
        ("seed", 2**63 - 1),
    ],
)
def test_sampling_valid(deps: Dependencies, key: str, value: Any) -> None:
    prepared = adapter(deps).prepare_request(request(configuration(**{key: value})))
    assert json.loads(prepared.transport_request.body)[key] == value


@pytest.mark.parametrize(
    "key,value",
    [
        ("temperature", -0.0001),
        ("temperature", 2.0001),
        ("temperature", float("nan")),
        ("temperature", float("inf")),
        ("temperature", float("-inf")),
        ("temperature", True),
        ("temperature", None),
        ("temperature", "1"),
        ("temperature", 10**1000),
        ("top_p", 0),
        ("top_p", -0.0001),
        ("top_p", 1.0001),
        ("top_p", float("nan")),
        ("top_p", float("inf")),
        ("top_p", False),
        ("top_p", None),
        ("seed", 2**63),
        ("seed", -1),
        ("seed", True),
        ("seed", 1.0),
        ("seed", None),
    ],
)
def test_sampling_invalid(deps: Dependencies, key: str, value: Any) -> None:
    reject(deps, {"output_token_limit": 16, key: value})


@pytest.mark.parametrize(
    "reasoning",
    [
        {"max_tokens": 1},
        {"max_tokens": 15},
        *(
            {"effort": effort}
            for effort in ("max", "xhigh", "high", "medium", "low", "minimal", "none")
        ),
        {"effort": "high", "exclude": False},
    ],
)
def test_reasoning_valid(deps: Dependencies, reasoning: dict[str, Any]) -> None:
    prepared = adapter(deps).prepare_request(
        request(configuration(reasoning=reasoning))
    )
    assert json.loads(prepared.transport_request.body)["reasoning"] == {
        **reasoning,
        "exclude": False,
    }


@pytest.mark.parametrize(
    "reasoning",
    [
        {"max_tokens": 16},
        {"max_tokens": 0},
        {"max_tokens": -1},
        {"max_tokens": True},
        {"max_tokens": 1.0},
        {"effort": "HIGH"},
        {"effort": ""},
        {"effort": None},
        {"effort": []},
        {"effort": "high", "max_tokens": 1},
        {},
        {"exclude": False},
        {"exclude": True},
        {"exclude": 0},
        {"exclude": None},
        {"effort": {"unknown": "marker"}},
        None,
        [],
    ],
)
def test_reasoning_invalid(deps: Dependencies, reasoning: Any) -> None:
    reject(deps, {"output_token_limit": 16, "reasoning": reasoning})


# Literal independent transcription of the prohibited-name table and deferred
# sampling rows. Dotted names represent their actual JSON nesting.
@pytest.mark.parametrize(
    "name",
    [
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "deferred_tools",
        "stop_server_tools_when",
        "plugins",
        ":online",
        "models",
        "route",
        "response_format",
        "prediction",
        "logprobs",
        "top_logprobs",
        "logit_bias",
        "modalities",
        "image_config",
        "stream",
        "stream_options",
        "debug",
        "trace",
        "cache_control",
        "prompt_cache_key",
        "prompt_cache_options",
        "session_id",
        "user",
        "metadata",
        "service_tier",
        "provider.sort",
        "max_price",
        "preferred_min_throughput",
        "preferred_max_latency",
        "enforce_distillable_text",
        "options",
        "tee",
        "max_tokens",
        "max_output_tokens",
        "reasoning_effort",
        "include_reasoning",
        "reasoning.enabled",
        "reasoning.mode",
        "reasoning.context",
        "reasoning.summary",
        "usage",
        "usage.include",
        "top_k",
        "min_p",
        "top_a",
        "frequency_penalty",
        "presence_penalty",
        "repetition_penalty",
        "stop",
        "provider.quantizations",
        "prompt",
        "messages",
        "model",
        "max_completion_tokens",
        "X-OpenRouter-Metadata",
        "Authorization",
        "output_token_limit_typo",
    ],
)
def test_prohibited_fields(deps: Dependencies, name: str) -> None:
    parameters: dict[str, Any] = {"output_token_limit": 16}
    parts = name.split(".")
    if len(parts) == 2:
        parameters[parts[0]] = {parts[1]: "INJECTED-MARKER"}
    else:
        parameters[name] = "INJECTED-MARKER"
    error = reject(deps, parameters)
    assert "INJECTED-MARKER" not in str(error)


@pytest.mark.parametrize(
    "parameters",
    [
        {"INJECTED-MARKER": 1},
        {"provider": {"INJECTED-MARKER": 1}},
        {"reasoning": {"INJECTED-MARKER": 1}},
        {"provider": {"order": [{"INJECTED-MARKER": 1}]}},
        {"provider": {"data_collection": {"INJECTED-MARKER": 1}}},
        {"provider": []},
        {"provider": None},
        {"provider": {"require_parameters": {"INJECTED-MARKER": True}}},
    ],
)
def test_unknown_or_nested_wrong_type(
    deps: Dependencies, parameters: dict[str, Any]
) -> None:
    error = reject(deps, {"output_token_limit": 16, **parameters})
    assert "INJECTED-MARKER" not in str(error)


@pytest.mark.parametrize(
    "model",
    [
        "openrouter/auto",
        "openrouter/auto-code",
        "openrouter/free",
        "openrouter/pareto-code",
        "openrouter/fusion",
        "nvidia/switchyard",
        "typesafe/jev-router",
        *(
            f"example/model:{variant}"
            for variant in (
                "free",
                "batch",
                "thinking",
                "extended",
                "nitro",
                "floor",
                "exacto",
                "online",
            )
        ),
        "Example/model",
        "example/Model",
        "",
        "model",
        "/model",
        "example/",
        "example/a/b",
        "~example/model",
        "example/model~alias",
        "example/model:other",
        "example/model\n",
        "example/mödel",
        "example/has space",
        "example/.model",
        "example/-model",
        "example/_model",
        "example/other",
        "INJECTED-MARKER",
        "sk-" + "a" * 24 + "/model",
        "example/" + "a" * 249,
    ],
)
def test_model_guard(deps: Dependencies, model: str) -> None:
    error = reject(deps, {"output_token_limit": 16}, requested_model=model)
    assert "INJECTED-MARKER" not in str(error)


@pytest.mark.parametrize("model", ["a/b", "0/1", "example.co-1_/model.v2_-"])
def test_model_grammar_valid(deps: Dependencies, model: str) -> None:
    config = configuration()
    object.__setattr__(config, "requested_model", model)
    adapter(deps, approved_models=frozenset({model})).prepare_request(request(config))


@pytest.mark.parametrize(
    "approved",
    [
        frozenset(),
        {"example/model"},
        ["example/model"],
        None,
        frozenset({1}),
        frozenset({"openrouter/auto"}),
        frozenset({"example/model:free"}),
        frozenset({"Example/model"}),
        frozenset({"sk-" + "a" * 24 + "/model"}),
    ],
)
def test_allowlist_constructor_rejections(deps: Dependencies, approved: Any) -> None:
    with pytest.raises(ConfigurationRejectedError):
        adapter(deps, approved_models=approved)


@pytest.mark.parametrize(
    "attribute,value",
    [
        ("provider", "INJECTED-MARKER"),
        ("adapter", "INJECTED-MARKER"),
    ],
)
def test_configuration_identity(deps: Dependencies, attribute: str, value: str) -> None:
    error = reject(deps, {"output_token_limit": 16}, **{attribute: value})
    assert "INJECTED-MARKER" not in str(error)


@pytest.mark.parametrize("key", ["only", "ignore", "order"])
@pytest.mark.parametrize(
    "items",
    [
        [],
        [f"p{i}" for i in range(17)],
        ["provider", "provider"],
        ["Upper"],
        ["with.dot"],
        ["with_underscore"],
        ["a/b/c/d/e"],
        ["a//b"],
        ["/a"],
        ["a/"],
        [""],
        ["space slug"],
        ["provider\n"],
        [1],
        "provider",
        None,
        ["sk-" + "a" * 24],
    ],
)
def test_provider_slug_lists_invalid(deps: Dependencies, key: str, items: Any) -> None:
    reject(deps, {"output_token_limit": 16, "provider": {key: items}})


@pytest.mark.parametrize("key", ["only", "ignore", "order"])
@pytest.mark.parametrize(
    "items", [["provider"], ["a/b/c/d"], [f"p-{i}" for i in range(16)]]
)
def test_provider_slug_lists_valid(
    deps: Dependencies, key: str, items: list[str]
) -> None:
    result = adapter(deps).prepare_request(
        request(configuration(provider={key: items}))
    )
    assert json.loads(result.transport_request.body)["provider"][key] == items


def test_provider_overlap(deps: Dependencies) -> None:
    reject(
        deps, {"output_token_limit": 16, "provider": {"only": ["a"], "ignore": ["a"]}}
    )


@pytest.mark.parametrize(
    "provider",
    [
        {"require_parameters": False},
        {"require_parameters": 1},
        {"require_parameters": None},
        {"data_collection": "ALLOW"},
        {"data_collection": None},
        {"data_collection": True},
        {"zdr": 1},
        {"zdr": "false"},
        {"zdr": None},
        {"allow_fallbacks": 0},
        {"allow_fallbacks": "true"},
        {"allow_fallbacks": None},
    ],
)
def test_privacy_invalid(deps: Dependencies, provider: dict[str, Any]) -> None:
    reject(deps, {"output_token_limit": 16, "provider": provider})


@pytest.mark.parametrize(
    "provider",
    [
        {"require_parameters": True},
        {"data_collection": "deny"},
        {"data_collection": "allow"},
        {"zdr": False},
        {"zdr": True},
        {"allow_fallbacks": False},
        {"allow_fallbacks": True},
    ],
)
def test_privacy_explicit(deps: Dependencies, provider: dict[str, Any]) -> None:
    result = adapter(deps).prepare_request(request(configuration(provider=provider)))
    wire = json.loads(result.transport_request.body)["provider"]
    assert wire == {
        "require_parameters": True,
        "data_collection": "deny",
        "zdr": True,
        "allow_fallbacks": True,
        **provider,
    }


def test_minimal_golden(deps: Dependencies) -> None:
    invocation = request(prompt="Assignment.\n")
    result = adapter(deps).prepare_request(invocation)
    assert result.transport_request.body == (
        b'{"max_completion_tokens":16,"messages":[{"content":"Assignment.\\n","role":"user"}],'
        b'"model":"example/model","provider":{"allow_fallbacks":true,"data_collection":"deny",'
        b'"require_parameters":true,"zdr":true},"stream":false}'
    )
    assert result.request.body == result.transport_request.body
    assert result.requested.model == "example/model"
    assert result.requested.output_token_limit == 16
    assert result.requested.parameters == {"output_token_limit": 16}
    assert result.requested.routing == {
        "allow_fallbacks": True,
        "data_collection": "deny",
        "require_parameters": True,
        "zdr": True,
    }
    assert result.requested.prompt_sha256 == invocation.prompt_sha256
    assert (
        result.requested.configuration_fingerprint
        == invocation.configuration_fingerprint
    )
    assert result.requested.assignment_fingerprint == invocation.assignment_fingerprint
    assert result.requested.benchmark_fingerprint == invocation.benchmark_fingerprint


def test_maximal_golden(deps: Dependencies) -> None:
    config = configuration(
        output_token_limit=32768,
        temperature=2,
        top_p=1,
        seed=2**63 - 1,
        reasoning={"max_tokens": 32767, "exclude": False},
        provider={
            "require_parameters": True,
            "data_collection": "allow",
            "zdr": False,
            "only": ["a/b"],
            "ignore": ["c"],
            "order": ["a/b", "c"],
            "allow_fallbacks": False,
        },
    )
    result = adapter(deps).prepare_request(request(config, prompt='é "\\\n'))
    assert (
        result.transport_request.body
        == (
            '{"max_completion_tokens":32768,"messages":[{"content":"é \\"\\\\\\n",'
            '"role":"user"}],'
            '"model":"example/model","provider":{"allow_fallbacks":false,"data_collection":"allow",'
            '"ignore":["c"],"only":["a/b"],"order":["a/b","c"],"require_parameters":true,"zdr":false},'
            '"reasoning":{"exclude":false,"max_tokens":32767},"seed":9223372036854775807,"stream":false,'
            '"temperature":2,"top_p":1}'
        ).encode()
    )
    assert result.requested.parameters == config.parameters


@pytest.mark.parametrize("extra", [0, 1])
@pytest.mark.parametrize("unit", ["x", "é", "\x00"])
def test_actual_size_boundary(deps: Dependencies, extra: int, unit: str) -> None:
    # Independently transcribed minimal envelope has 230 bytes with empty
    # content. Compute that length from a literal, not implementation output.
    empty = (
        b'{"max_completion_tokens":16,"messages":[{"content":"","role":"user"}],'
        b'"model":"example/model","provider":{"allow_fallbacks":true,"data_collection":"deny",'
        b'"require_parameters":true,"zdr":true},"stream":false}'
    )
    unit_bytes = len(json.dumps(unit, ensure_ascii=False)[1:-1].encode())
    count, remainder = divmod(1024 * 1024 + extra - len(empty), unit_bytes)
    prompt = unit * count + "x" * remainder
    subject = adapter(deps)
    if extra:
        with pytest.raises(RequestTooLargeError) as error:
            subject.prepare_request(request(prompt=prompt))
        assert error.value.category is FailureCategory.REQUEST_TOO_LARGE
        assert error.value.__cause__ is error.value.__context__ is None
    else:
        prepared = subject.prepare_request(request(prompt=prompt))
        assert len(prepared.transport_request.body) == 1024 * 1024


def test_oversized_prompt_and_settings(deps: Dependencies) -> None:
    with pytest.raises(RequestTooLargeError):
        adapter(deps).prepare_request(request(prompt="x" * (1024 * 1024 + 1)))
    with pytest.raises(RequestTooLargeError):
        adapter(deps).prepare_request(
            request(configuration(provider={"only": ["a" * (1024 * 1024)]}))
        )


def test_exact_headers(deps: Dependencies) -> None:
    expected = (
        ("Content-Type", "application/json"),
        ("Accept", "application/json"),
        ("Accept-Encoding", "identity"),
        ("Connection", "close"),
        ("User-Agent", f"model-benchmarks/{version('model-benchmarks')}"),
        ("X-OpenRouter-Metadata", "enabled"),
    )
    assert build_request_headers() == expected
    result = adapter(deps).prepare_request(request())
    assert result.transport_request.headers == expected
    evidence = tuple((header.name, header.value) for header in result.request.headers)
    assert evidence == (
        ("Host", "openrouter.ai"),
        *expected,
        ("Content-Length", str(len(result.request.body))),
    )
    assert len({name.lower() for name, _ in evidence}) == len(evidence)
    for forbidden in (
        "authorization",
        "http-referer",
        "x-openrouter-title",
        "x-openrouter-categories",
    ):
        assert forbidden not in {name.lower() for name, _ in evidence}
    assert (
        result.transport_request.method,
        result.transport_request.host,
        result.transport_request.port,
        result.transport_request.path,
    ) == ("POST", "openrouter.ai", 443, "/api/v1/chat/completions")


def test_transport_header_compatibility(deps: Dependencies) -> None:
    # Pure structural seam: no transport construction, send, DNS or sockets.
    from model_benchmarks.transport import RestrictedHTTPSTransport

    result = adapter(deps).prepare_request(request())
    wire_headers = RestrictedHTTPSTransport._validate(result.transport_request)
    retained = {item.name.lower(): item.value for item in result.request.headers}
    assert dict(wire_headers) == retained
    assert len({name for name, _ in wire_headers}) == len(wire_headers)


@pytest.mark.parametrize(
    "field",
    [
        "max_price",
        "preferred_min_throughput",
        "preferred_max_latency",
        "enforce_distillable_text",
        "options",
        "tee",
    ],
)
def test_prohibited_provider_extras(deps: Dependencies, field: str) -> None:
    reject(deps, {"output_token_limit": 16, "provider": {field: "INJECTED-MARKER"}})


@pytest.mark.parametrize(
    "model",
    [
        "openrouter/auto",
        "openrouter/auto-code",
        "openrouter/free",
        "openrouter/pareto-code",
        "openrouter/fusion",
        "nvidia/switchyard",
        "typesafe/jev-router",
        *(
            f"example/model:{variant}"
            for variant in (
                "free",
                "batch",
                "thinking",
                "extended",
                "nitro",
                "floor",
                "exacto",
                "online",
            )
        ),
    ],
)
def test_allowlist_cannot_authorize_routers_or_variants(
    deps: Dependencies, model: str
) -> None:
    with pytest.raises(ConfigurationRejectedError):
        adapter(deps, approved_models=frozenset({model}))


def test_model_guard_precedes_oversize(deps: Dependencies) -> None:
    invocation = request(prompt="x" * (1024 * 1024 + 1))
    object.__setattr__(
        invocation.configuration, "requested_model", "example/unapproved"
    )
    with pytest.raises(ConfigurationRejectedError) as error:
        adapter(deps).prepare_request(invocation)
    assert error.value.path == "configuration.requested_model"


def test_no_io_during_building(
    deps: Dependencies, monkeypatch: pytest.MonkeyPatch
) -> None:
    import builtins
    import importlib.metadata
    import os

    subject = adapter(deps)
    invocation = request()

    def forbidden(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("I/O or environment discovery during pure preparation")

    monkeypatch.setattr(builtins, "open", forbidden)
    monkeypatch.setattr(os, "open", forbidden)
    monkeypatch.setattr(os, "getenv", forbidden)
    monkeypatch.setattr(importlib.metadata, "version", forbidden)
    subject.validate_configuration(invocation.configuration)
    subject.prepare_request(invocation)
    build_request_headers()


def test_alias_freezing_and_not_request_authorization(deps: Dependencies) -> None:
    aliases = {"example/model": frozenset({"example/model-v1"})}
    subject = adapter(deps, aliases=aliases)
    aliases.clear()
    assert subject.aliases == {"example/model": frozenset({"example/model-v1"})}
    # Recognition is deliberately left to M2c-2, using this existing primitive.
    assert (
        compare_identity(
            "example/model", "example/model-v1", aliases=subject.aliases
        ).match
        is IdentityMatch.RECOGNIZED_ALIAS
    )
    config = configuration()
    object.__setattr__(config, "requested_model", "example/model-v1")
    with pytest.raises(ConfigurationRejectedError):
        subject.prepare_request(request(config))
    assert adapter(deps).aliases == {}
    assert subject.approved_models == frozenset({"example/model"})
    with pytest.raises(TypeError):
        immutable: Any = subject.aliases
        immutable["example/model"] = frozenset()


@pytest.mark.parametrize(
    "aliases",
    [
        [],
        {"example/model": {"example/alias"}},
        {"": frozenset({"example/alias"})},
        {"other/model": frozenset({"example/alias"})},
        {"example/model": frozenset({"INJECTED\nMARKER"})},
        {"example/model": frozenset({"sk-" + "a" * 24})},
        {"example/model": frozenset({"a" * 257})},
        {"example/model": frozenset({"\ud800"})},
    ],
)
def test_alias_rejection(deps: Dependencies, aliases: Any) -> None:
    with pytest.raises(HarnessError) as error:
        adapter(deps, aliases=aliases)
    assert "INJECTED" not in str(error.value)
    assert "sk-" not in str(error.value)


def test_validation_order(deps: Dependencies) -> None:
    error = reject(deps, {"output_token_limit": 15}, requested_model="INJECTED-MARKER")
    assert error.path == "configuration.parameters.output_token_limit"
    error = reject(deps, {"output_token_limit": 16}, requested_model="INJECTED-MARKER")
    assert error.path == "configuration.requested_model"


def test_source_object_and_unimplemented_invoke(deps: Dependencies) -> None:
    subject = adapter(deps, credential_source=deps)
    protocol: ModelAdapter = subject
    protocol.validate_configuration(configuration())
    subject.prepare_request(request())
    with pytest.raises(
        NotImplementedError, match="^OpenRouter invocation is deferred to M2c-3$"
    ):
        protocol.invoke(request())


def test_defensive_wrong_types(deps: Dependencies) -> None:
    subject = adapter(deps)
    invalid: Any = None
    with pytest.raises(ConfigurationRejectedError):
        subject.validate_configuration(invalid)
    with pytest.raises(ConfigurationRejectedError):
        subject.prepare_request(invalid)


def test_repeatable_and_safe_repr(deps: Dependencies) -> None:
    subject = adapter(deps)
    first = subject.prepare_request(request(prompt="INJECTED-MARKER"))
    second = subject.prepare_request(request(prompt="INJECTED-MARKER"))
    assert first.transport_request == second.transport_request
    assert first.requested == second.requested
    assert first.request == second.request
    assert "INJECTED-MARKER" not in repr(first)
