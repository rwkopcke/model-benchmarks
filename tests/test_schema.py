"""Tests for foundational record schemas, credentials, and fingerprints."""

from dataclasses import FrozenInstanceError, replace
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest

from model_benchmarks.errors import (
    CredentialError,
    MalformedJSONError,
    RecordError,
    UnsupportedSchemaError,
)
from model_benchmarks.jsonio import (
    MAX_INPUT_BYTES,
    MAX_INT_DIGITS,
    JSONValue,
    ObjectReader,
    dumps_canonical,
    dumps_pretty,
    fingerprint,
)
from model_benchmarks.schema import (
    MAX_PARAMETER_DEPTH,
    AcceptanceOutcome,
    AcceptanceReference,
    ArtifactKind,
    ArtifactRef,
    BenchmarkCategory,
    BenchmarkDefinition,
    CostRecord,
    EvidenceStatus,
    Finding,
    Measurement,
    MeasurementStatus,
    ModelConfiguration,
    ObservedText,
    TokenUsage,
    Unit,
    VerificationResult,
    check_no_credentials,
    dump_benchmark,
    dump_model_configuration,
    load_benchmark,
    load_model_configuration,
)

_HASH_A = "a" * 64
_HASH_B = "b" * 64


def make_acceptance(*, hidden: str = _HASH_A) -> AcceptanceReference:
    return AcceptanceReference(
        suite_id="suite.b1",
        suite_revision=1,
        scoring_revision=1,
        hidden_assets_sha256=hidden,
    )


def make_benchmark(*, hidden: str = _HASH_A) -> BenchmarkDefinition:
    return BenchmarkDefinition(
        benchmark_id="b1.numeric",
        revision=1,
        category=BenchmarkCategory.B1,
        title="Standalone numerical generation",
        assignment_text="Write a function with Decimal arithmetic.",
        requirements=["Use Decimal.", "Raise ValueError for invalid input."],
        acceptance=make_acceptance(hidden=hidden),
    )


def make_runtime_unavailable() -> ObservedText:
    return ObservedText(
        status=EvidenceStatus.UNAVAILABLE,
        reason="provider does not expose runtime identity",
    )


def make_model(*, parameters: dict[str, object] | None = None) -> ModelConfiguration:
    return ModelConfiguration(
        provider="openrouter",
        adapter="openrouter-direct",
        requested_model="amazon/ergo-1.0",
        parameters={
            "reasoning": {"effort": "high"},
            "max_tokens": 1024,
            "top_p": 0.9,
            "flags": [True, None, "text"],
        }
        if parameters is None
        else parameters,
        runtime_model=make_runtime_unavailable(),
    )


def make_artifact(*, kind: ArtifactKind = ArtifactKind.TEST_EVIDENCE) -> ArtifactRef:
    return ArtifactRef(
        sha256=_HASH_A,
        size_bytes=123,
        kind=kind,
        media_type="text/plain",
    )


def make_verification(
    *,
    outcome: AcceptanceOutcome,
    total: int,
    passed: int,
    failed: int,
    unexecuted: int,
    evidence: ArtifactRef | None = None,
    unavailable_reason: str | None = None,
    blocking_defects: tuple[Finding, ...] = (),
    policy_violations: tuple[Finding, ...] = (),
) -> VerificationResult:
    return VerificationResult(
        suite_id="suite.b1",
        suite_revision=1,
        scoring_revision=1,
        total=total,
        passed=passed,
        failed=failed,
        unexecuted=unexecuted,
        outcome=outcome,
        evidence=evidence,
        unavailable_reason=unavailable_reason,
        blocking_defects=blocking_defects,
        policy_violations=policy_violations,
    )


def assert_verification_round_trip(result: VerificationResult) -> None:
    restored = VerificationResult.from_json_obj(ObjectReader(result.to_json_obj()))
    assert restored == result


def test_measurement_rejects_unavailable_with_zero() -> None:
    with pytest.raises(RecordError):
        Measurement(
            unit=Unit.TOKENS,
            status=MeasurementStatus.UNAVAILABLE,
            value=0,
            reason="missing",
        )


def test_measurement_rejects_unavailable_without_reason() -> None:
    with pytest.raises(RecordError):
        Measurement(
            unit=Unit.TOKENS,
            status=MeasurementStatus.UNAVAILABLE,
            value=None,
        )


def test_measurement_accepts_reported_zero() -> None:
    measurement = Measurement(
        unit=Unit.TOKENS,
        status=MeasurementStatus.REPORTED,
        value=0,
        source="provider usage",
    )
    assert measurement.value == 0
    assert measurement.to_json_obj()["value"] == 0


@pytest.mark.parametrize("value", [1.5, True, "1"])
def test_measurement_rejects_non_integer_token_values(value: object) -> None:
    with pytest.raises(RecordError):
        Measurement(
            unit=Unit.TOKENS,
            status=MeasurementStatus.MEASURED,
            value=cast(int, value),
            source="counter",
        )


def test_measurement_rejects_usd_float_and_negative_decimal() -> None:
    with pytest.raises(RecordError):
        Measurement(
            unit=Unit.USD,
            status=MeasurementStatus.REPORTED,
            value=cast(Decimal, 1.25),
            source="invoice",
        )
    with pytest.raises(RecordError):
        Measurement(
            unit=Unit.USD,
            status=MeasurementStatus.REPORTED,
            value=Decimal("-0.01"),
            source="invoice",
        )
    with pytest.raises(RecordError):
        Measurement(
            unit=Unit.USD,
            status=MeasurementStatus.REPORTED,
            value=Decimal("-0"),
            source="invoice",
        )


def test_measurement_usd_round_trip_is_exact() -> None:
    measurement = Measurement(
        unit=Unit.USD,
        status=MeasurementStatus.REPORTED,
        value=Decimal("0.00000015"),
        source="invoice",
    )
    assert measurement.to_json_obj()["value"] == "0.00000015"
    restored = Measurement.from_json_obj(ObjectReader(measurement.to_json_obj()))
    assert restored == measurement
    assert restored.value == Decimal("0.00000015")


def test_usd_decimal_representation_is_preserved_despite_equality() -> None:
    first = Measurement(
        unit=Unit.USD,
        status=MeasurementStatus.REPORTED,
        value=Decimal("1.5"),
        source="invoice",
    )
    second = Measurement(
        unit=Unit.USD,
        status=MeasurementStatus.REPORTED,
        value=Decimal("1.50"),
        source="invoice",
    )
    assert first == second
    first_obj = first.to_json_obj()
    second_obj = second.to_json_obj()
    assert first_obj["value"] == "1.5"
    assert second_obj["value"] == "1.50"
    assert first_obj != second_obj
    assert fingerprint(first_obj) != fingerprint(second_obj)

    restored_first = Measurement.from_json_obj(ObjectReader(first_obj))
    restored_second = Measurement.from_json_obj(ObjectReader(second_obj))
    assert restored_first.to_json_obj()["value"] == "1.5"
    assert restored_second.to_json_obj()["value"] == "1.50"
    assert restored_first.value == Decimal("1.5")
    assert restored_second.value == Decimal("1.50")


def test_measurement_unavailable_factory() -> None:
    measurement = Measurement.unavailable(Unit.NANOSECONDS, "not collected")
    assert measurement.status is MeasurementStatus.UNAVAILABLE
    assert measurement.value is None
    assert measurement.reason == "not collected"


def test_token_usage_requires_token_units() -> None:
    good = Measurement(
        unit=Unit.TOKENS,
        status=MeasurementStatus.REPORTED,
        value=1,
        source="provider",
    )
    bad = Measurement(
        unit=Unit.USD,
        status=MeasurementStatus.REPORTED,
        value=Decimal("1"),
        source="provider",
    )
    with pytest.raises(RecordError):
        TokenUsage(
            input=bad,
            output=good,
            cached=good,
            reasoning=good,
        )


def _estimated(value: str = "1.25") -> Measurement:
    return Measurement(
        unit=Unit.USD,
        status=MeasurementStatus.ESTIMATED,
        value=Decimal(value),
        source="price table",
    )


def _reported(value: str = "1.25") -> Measurement:
    return Measurement(
        unit=Unit.USD,
        status=MeasurementStatus.REPORTED,
        value=Decimal(value),
        source="invoice",
    )


def _unavailable_usd(reason: str = "not available") -> Measurement:
    return Measurement.unavailable(Unit.USD, reason)


def test_cost_rejects_estimated_in_actual_slot() -> None:
    with pytest.raises(RecordError):
        CostRecord(
            actual=_estimated(),
            estimated=_unavailable_usd(),
            pricing_reference=None,
        )


def test_cost_rejects_reported_in_estimated_slot() -> None:
    with pytest.raises(RecordError):
        CostRecord(
            actual=_reported(),
            estimated=_reported(),
            pricing_reference="price table v1",
        )


def test_cost_requires_pricing_reference_for_estimate() -> None:
    with pytest.raises(RecordError):
        CostRecord(
            actual=_reported(),
            estimated=_estimated(),
            pricing_reference=None,
        )


def test_cost_rejects_pricing_reference_for_unavailable_estimate() -> None:
    with pytest.raises(RecordError):
        CostRecord(
            actual=_reported(),
            estimated=_unavailable_usd(),
            pricing_reference="price table v1",
        )


def test_cost_round_trip() -> None:
    cost = CostRecord(
        actual=_reported("0.00000015"),
        estimated=_estimated("0.50"),
        pricing_reference="price table v1",
    )
    restored = CostRecord.from_json_obj(ObjectReader(cost.to_json_obj()))
    assert restored == cost


def test_acceptance_hash_requires_lowercase_hex() -> None:
    with pytest.raises(RecordError):
        AcceptanceReference(
            suite_id="suite.b1",
            suite_revision=1,
            scoring_revision=1,
            hidden_assets_sha256="A" * 64,
        )


def test_observed_text_requires_evidence_for_verified() -> None:
    with pytest.raises(RecordError):
        ObservedText(status=EvidenceStatus.VERIFIED, value="model-x")


@pytest.mark.parametrize("evidence", ["A" * 64, "a" * 63, "g" * 64])
def test_observed_text_rejects_invalid_evidence_hex(evidence: str) -> None:
    with pytest.raises(RecordError):
        ObservedText(
            status=EvidenceStatus.VERIFIED,
            value="model-x",
            evidence_sha256=evidence,
        )


def test_observed_text_unavailable_rejects_value() -> None:
    with pytest.raises(RecordError):
        ObservedText(
            status=EvidenceStatus.UNAVAILABLE,
            value="model-x",
            reason="not exposed",
        )


def test_observed_text_verified_round_trip() -> None:
    observed = ObservedText(
        status=EvidenceStatus.VERIFIED,
        value="runtime-model",
        evidence_sha256=_HASH_A,
    )
    assert ObservedText.from_json_obj(ObjectReader(observed.to_json_obj())) == observed


def test_verification_rejects_bad_sums() -> None:
    with pytest.raises(RecordError):
        VerificationResult(
            suite_id="suite.b1",
            suite_revision=1,
            scoring_revision=1,
            total=3,
            passed=2,
            failed=0,
            unexecuted=0,
            outcome=AcceptanceOutcome.NOT_EVALUATED,
            unavailable_reason="incomplete",
        )


def test_verification_rejects_pass_with_unexecuted() -> None:
    with pytest.raises(RecordError):
        VerificationResult(
            suite_id="suite.b1",
            suite_revision=1,
            scoring_revision=1,
            total=3,
            passed=2,
            failed=0,
            unexecuted=1,
            outcome=AcceptanceOutcome.PASS,
            evidence=make_artifact(),
        )


def test_verification_rejects_pass_with_blocking_defect() -> None:
    with pytest.raises(RecordError):
        VerificationResult(
            suite_id="suite.b1",
            suite_revision=1,
            scoring_revision=1,
            total=3,
            passed=3,
            failed=0,
            unexecuted=0,
            outcome=AcceptanceOutcome.PASS,
            evidence=make_artifact(),
            blocking_defects=(Finding(code="F001", description="Blocking defect"),),
        )


def test_verification_rejects_counts_without_evidence() -> None:
    with pytest.raises(RecordError):
        VerificationResult(
            suite_id="suite.b1",
            suite_revision=1,
            scoring_revision=1,
            total=1,
            passed=1,
            failed=0,
            unexecuted=0,
            outcome=AcceptanceOutcome.FAIL,
            evidence=None,
            unavailable_reason="evidence missing",
        )


def test_verification_accepts_valid_pass_fail_and_not_evaluated() -> None:
    passed = VerificationResult(
        suite_id="suite.b1",
        suite_revision=1,
        scoring_revision=1,
        total=3,
        passed=3,
        failed=0,
        unexecuted=0,
        outcome=AcceptanceOutcome.PASS,
        evidence=make_artifact(),
    )
    assert (
        VerificationResult.from_json_obj(ObjectReader(passed.to_json_obj())) == passed
    )

    failed = VerificationResult(
        suite_id="suite.b1",
        suite_revision=1,
        scoring_revision=1,
        total=3,
        passed=2,
        failed=1,
        unexecuted=0,
        outcome=AcceptanceOutcome.FAIL,
        evidence=make_artifact(),
        blocking_defects=(Finding(code="F001", description="One failure"),),
    )
    assert (
        VerificationResult.from_json_obj(ObjectReader(failed.to_json_obj())) == failed
    )

    not_evaluated = VerificationResult(
        suite_id="suite.b1",
        suite_revision=1,
        scoring_revision=1,
        total=2,
        passed=0,
        failed=0,
        unexecuted=2,
        outcome=AcceptanceOutcome.NOT_EVALUATED,
        unavailable_reason="verification not run",
    )
    assert (
        VerificationResult.from_json_obj(ObjectReader(not_evaluated.to_json_obj()))
        == not_evaluated
    )


@pytest.mark.parametrize(
    "key",
    [
        "api_key",
        "apiKey",
        "Authorization",
        "X-Api-Key",
        "client_secret",
        "password",
        "access_token",
        "token",
        "private_key",
        "bearer",
        "bearer_token",
        "BearerToken",
        "prefix_bearer_suffix",
    ],
)
def test_credential_keys_are_rejected(key: str) -> None:
    with pytest.raises(CredentialError) as caught:
        make_model(parameters={key: "harmless"})
    assert "credential-like key name" in str(caught.value)
    assert "harmless" not in str(caught.value)


def test_credential_keys_are_rejected_at_depth_and_in_lists() -> None:
    with pytest.raises(CredentialError):
        make_model(parameters={"level1": {"apiKey": "x"}})
    with pytest.raises(CredentialError):
        make_model(parameters={"a": {"b": {"client_secret": "x"}}})
    with pytest.raises(CredentialError):
        make_model(parameters={"items": ["safe", {"Authorization": "x"}]})


@pytest.mark.parametrize(
    "secret",
    [
        "sk-or-v1-" + "0" * 32,
        "Bearer abc.def",
        "-----BEGIN PRIVATE KEY-----",
    ],
)
def test_credential_values_are_rejected_without_echo(secret: str) -> None:
    with pytest.raises(CredentialError) as caught:
        make_model(parameters={"note": secret})
    message = str(caught.value)
    assert "credential-like value pattern" in message
    assert secret not in message


@pytest.mark.parametrize(
    "key",
    [
        "author",
        "authors",
        "max_tokens",
        "max_completion_tokens",
        "token_limit",
        "top_p",
        "temperature",
        "reasoning",
        "effort",
    ],
)
def test_credential_guard_allows_benign_keys(key: str) -> None:
    make_model(parameters={key: "high"})


def test_credential_guard_allows_nested_reasoning_and_short_sk_prefix() -> None:
    make_model(parameters={"reasoning": {"effort": "high"}})
    check_no_credentials(
        {"nested": {"token_limit": "sk-learn"}, "items": ["sk-learn"]},
        "parameters",
    )


def test_parameters_are_deeply_immutable() -> None:
    config = make_model(parameters={"nested": {"items": [1, {"x": "y"}]}})
    with pytest.raises(TypeError):
        cast(dict[str, object], config.parameters)["new"] = 1

    nested = cast(dict[str, object], config.parameters["nested"])
    with pytest.raises(TypeError):
        nested["x"] = 1

    items = cast(list[object], nested["items"])
    assert isinstance(items, tuple)
    with pytest.raises(AttributeError):
        items.append(2)

    with pytest.raises(FrozenInstanceError):
        config.__setattr__("provider", "other")


def test_caller_mutation_does_not_change_record_or_fingerprint() -> None:
    nested_list = [1, 2]
    nested_dict: dict[str, object] = {"list": nested_list}
    parameters: dict[str, object] = {"nested": nested_dict}
    config = make_model(parameters=parameters)
    before = config.record_fingerprint()

    nested_list.append(3)
    nested_dict["added"] = True

    assert config.parameters["nested"] == {"list": (1, 2)}
    assert config.record_fingerprint() == before


def _nested_parameters(depth: int) -> dict[str, object]:
    value: object = "x"
    for _ in range(depth):
        value = {"k": value}
    return cast(dict[str, object], value)


def test_frozen_parameters_can_be_refrozen_and_replaced() -> None:
    config = make_model(
        parameters={"reasoning": {"effort": "high"}, "stop": ["a", "b"]}
    )
    replaced = replace(config, provider="other")
    assert replaced.parameters == config.parameters

    rebuilt = ModelConfiguration(
        provider=config.provider,
        adapter=config.adapter,
        requested_model=config.requested_model,
        parameters=config.parameters,
        runtime_model=config.runtime_model,
    )
    assert rebuilt == config
    assert rebuilt.configuration_fingerprint() == config.configuration_fingerprint()


def test_tuple_parameters_are_accepted_and_serialized_as_arrays() -> None:
    config = make_model(parameters={"stop": ("a", "b")})
    assert config.parameters["stop"] == ("a", "b")
    assert config.to_json_obj()["parameters"] == {"stop": ["a", "b"]}


def test_parameter_depth_boundary_round_trips() -> None:
    config = make_model(parameters=_nested_parameters(MAX_PARAMETER_DEPTH))
    restored = load_model_configuration(dump_model_configuration(config))
    assert restored == config
    assert restored.configuration_fingerprint() == config.configuration_fingerprint()


def test_parameter_depth_beyond_limit_is_rejected() -> None:
    with pytest.raises(RecordError):
        make_model(parameters=_nested_parameters(MAX_PARAMETER_DEPTH + 1))


def test_requirements_accept_list_and_store_tuple() -> None:
    benchmark = make_benchmark()
    assert isinstance(benchmark.requirements, tuple)
    assert benchmark.requirements == (
        "Use Decimal.",
        "Raise ValueError for invalid input.",
    )


def test_benchmark_round_trip_and_fingerprints() -> None:
    benchmark = make_benchmark()
    restored = load_benchmark(dump_benchmark(benchmark))
    assert restored == benchmark
    assert restored.record_fingerprint() == benchmark.record_fingerprint()
    assert restored.benchmark_fingerprint() == benchmark.benchmark_fingerprint()
    assert restored.assignment_fingerprint() == benchmark.assignment_fingerprint()


def test_model_configuration_round_trip_with_nested_settings() -> None:
    config = make_model()
    restored = load_model_configuration(dump_model_configuration(config))
    assert restored == config
    assert restored.record_fingerprint() == config.record_fingerprint()
    assert restored.configuration_fingerprint() == config.configuration_fingerprint()
    assert restored.parameters["flags"] == (True, None, "text")
    assert restored.parameters["top_p"] == 0.9


def test_fingerprints_are_deterministic_and_acceptance_sensitive() -> None:
    first = make_benchmark(hidden=_HASH_A)
    second = make_benchmark(hidden=_HASH_B)
    assert first.assignment_fingerprint() == first.assignment_fingerprint()
    assert first.record_fingerprint() == first.record_fingerprint()
    assert first.assignment_fingerprint() == second.assignment_fingerprint()
    assert first.benchmark_fingerprint() != second.benchmark_fingerprint()
    assert first.record_fingerprint() != second.record_fingerprint()
    assert first.record_fingerprint() != first.benchmark_fingerprint()
    assert first.assignment_fingerprint() != first.benchmark_fingerprint()


def test_configuration_fingerprint_excludes_runtime_identity() -> None:
    unavailable = make_model()
    verified = ModelConfiguration(
        provider="openrouter",
        adapter="openrouter-direct",
        requested_model="amazon/ergo-1.0",
        parameters={
            "reasoning": {"effort": "high"},
            "max_tokens": 1024,
            "top_p": 0.9,
            "flags": [True, None, "text"],
        },
        runtime_model=ObservedText(
            status=EvidenceStatus.VERIFIED,
            value="runtime-model",
            evidence_sha256=_HASH_A,
        ),
    )
    assert (
        unavailable.configuration_fingerprint() == verified.configuration_fingerprint()
    )
    assert unavailable.record_fingerprint() != verified.record_fingerprint()


def test_record_fingerprint_changes_with_envelope_fields() -> None:
    benchmark = make_benchmark()
    original = benchmark.to_json_obj()
    original_fingerprint = fingerprint(original)

    changed_version = dict(original)
    changed_version["schema_version"] = 2
    assert fingerprint(changed_version) != original_fingerprint

    changed_type = dict(original)
    changed_type["record_type"] = "model_configuration"
    assert fingerprint(changed_type) != original_fingerprint


def test_load_rejects_unsupported_schema_versions() -> None:
    base = make_benchmark().to_json_obj()
    for version in (2, "1", True):
        obj = dict(base)
        obj["schema_version"] = version
        with pytest.raises(UnsupportedSchemaError):
            load_benchmark(dumps_canonical(obj))


def test_load_rejects_unknown_and_mismatched_record_type() -> None:
    base = make_benchmark().to_json_obj()
    for record_type in ("trial", "model_configuration"):
        obj = dict(base)
        obj["record_type"] = record_type
        with pytest.raises(UnsupportedSchemaError):
            load_benchmark(dumps_canonical(obj))

    with pytest.raises(UnsupportedSchemaError):
        load_model_configuration(dump_benchmark(make_benchmark()))


def test_load_rejects_unknown_top_level_and_nested_fields() -> None:
    base = make_benchmark().to_json_obj()
    with_extra = dict(base)
    with_extra["extra"] = 1
    with pytest.raises(RecordError) as caught:
        load_benchmark(dumps_canonical(with_extra))
    assert caught.value.path == "extra"

    with_nested_extra = make_benchmark().to_json_obj()
    acceptance = cast(dict[str, JSONValue], with_nested_extra["acceptance"])
    acceptance["extra"] = 1
    with pytest.raises(RecordError) as nested:
        load_benchmark(dumps_canonical(with_nested_extra))
    assert nested.value.path == "acceptance.extra"


def test_load_rejects_missing_required_fields() -> None:
    missing_title = make_benchmark().to_json_obj()
    del missing_title["title"]
    with pytest.raises(RecordError) as caught:
        load_benchmark(dumps_canonical(missing_title))
    assert caught.value.path == "title"

    missing_nested = make_benchmark().to_json_obj()
    acceptance = cast(dict[str, JSONValue], missing_nested["acceptance"])
    del acceptance["suite_id"]
    with pytest.raises(RecordError) as nested:
        load_benchmark(dumps_canonical(missing_nested))
    assert nested.value.path == "acceptance.suite_id"


def test_load_rejects_malformed_and_non_object_json() -> None:
    with pytest.raises(MalformedJSONError):
        load_benchmark(b'{"broken":')
    with pytest.raises(MalformedJSONError):
        load_benchmark(b"[]")


def test_source_has_no_dynamic_execution_primitives() -> None:
    source_root = Path(__file__).resolve().parents[1] / "src" / "model_benchmarks"
    for path in sorted(source_root.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for forbidden in ("pickle", "eval(", "exec(", "marshal"):
            # Narrow exemption (user-approved M5d): the tamper scan names
            # these modules as data; it never imports or calls them.
            if path.name == "b1_extract.py" and forbidden in ("pickle", "marshal"):
                continue
            assert forbidden not in text, f"{path}: {forbidden}"


@pytest.mark.parametrize("field", ["title", "assignment_text"])
def test_benchmark_text_fields_reject_lone_surrogates(field: str) -> None:
    with pytest.raises(RecordError):
        if field == "title":
            replace(make_benchmark(), title="bad\ud800text")
        else:
            replace(make_benchmark(), assignment_text="bad\ud800text")


def test_requirements_reject_lone_surrogate() -> None:
    with pytest.raises(RecordError):
        replace(make_benchmark(), requirements=["valid", "bad\ud800text"])


@pytest.mark.parametrize(
    "parameters",
    [
        {"\ud800": "value"},
        {"key": "\ud800"},
        {"outer": {"inner": ["valid", "\ud800"]}},
    ],
)
def test_parameters_reject_lone_surrogates_at_any_depth(
    parameters: dict[str, object],
) -> None:
    with pytest.raises(RecordError):
        make_model(parameters=parameters)


def test_parameter_integer_digit_boundary_round_trip() -> None:
    accepted = 10 ** (MAX_INT_DIGITS - 1)
    config = make_model(parameters={"n": accepted})
    restored = load_model_configuration(dump_model_configuration(config))
    assert restored.parameters["n"] == accepted

    with pytest.raises(RecordError):
        make_model(parameters={"n": 10**MAX_INT_DIGITS})


@pytest.mark.parametrize(
    "value",
    [Decimal("1e1000000000"), Decimal("1e-1000000000")],
)
def test_measurement_rejects_unbounded_decimal_exponents(value: Decimal) -> None:
    with pytest.raises(RecordError):
        Measurement(
            unit=Unit.USD,
            status=MeasurementStatus.REPORTED,
            value=value,
            source="invoice",
        )


def test_measurement_reason_rejects_whitespace_only() -> None:
    with pytest.raises(RecordError):
        Measurement(
            unit=Unit.TOKENS,
            status=MeasurementStatus.UNAVAILABLE,
            reason=" \t\n",
        )


def test_observed_text_reason_rejects_whitespace_only() -> None:
    with pytest.raises(RecordError):
        ObservedText(status=EvidenceStatus.UNAVAILABLE, reason=" \t\n")


def test_finding_description_rejects_whitespace_only() -> None:
    with pytest.raises(RecordError):
        Finding(code="F001", description=" \t\n")


def test_verification_unavailable_reason_rejects_whitespace_only() -> None:
    with pytest.raises(RecordError):
        make_verification(
            outcome=AcceptanceOutcome.NOT_EVALUATED,
            total=0,
            passed=0,
            failed=0,
            unexecuted=0,
            unavailable_reason=" \t\n",
        )


def test_verification_evidence_must_be_test_evidence() -> None:
    with pytest.raises(RecordError) as caught:
        make_verification(
            outcome=AcceptanceOutcome.PASS,
            total=1,
            passed=1,
            failed=0,
            unexecuted=0,
            evidence=make_artifact(kind=ArtifactKind.OTHER),
        )
    assert caught.value.path == "evidence.kind"


def test_verification_fail_requires_failure_basis() -> None:
    with pytest.raises(RecordError):
        make_verification(
            outcome=AcceptanceOutcome.FAIL,
            total=1,
            passed=1,
            failed=0,
            unexecuted=0,
            evidence=make_artifact(),
        )
    with pytest.raises(RecordError):
        make_verification(
            outcome=AcceptanceOutcome.FAIL,
            total=0,
            passed=0,
            failed=0,
            unexecuted=0,
            unavailable_reason="evidence unavailable",
        )


def test_verification_fail_with_failed_count_round_trips() -> None:
    failed = make_verification(
        outcome=AcceptanceOutcome.FAIL,
        total=3,
        passed=2,
        failed=1,
        unexecuted=0,
        evidence=make_artifact(),
    )
    assert_verification_round_trip(failed)


def test_verification_fail_without_evidence_uses_findings() -> None:
    violation = Finding(
        code="P001",
        description="Policy violation documented without retained test evidence.",
    )
    failed = make_verification(
        outcome=AcceptanceOutcome.FAIL,
        total=0,
        passed=0,
        failed=0,
        unexecuted=0,
        unavailable_reason="test evidence unavailable",
        policy_violations=(violation,),
    )
    assert_verification_round_trip(failed)


def test_verification_not_evaluated_with_partial_evidence_round_trips() -> None:
    partial = make_verification(
        outcome=AcceptanceOutcome.NOT_EVALUATED,
        total=3,
        passed=2,
        failed=0,
        unexecuted=1,
        evidence=make_artifact(),
    )
    assert_verification_round_trip(partial)

    empty = make_verification(
        outcome=AcceptanceOutcome.NOT_EVALUATED,
        total=0,
        passed=0,
        failed=0,
        unexecuted=0,
        evidence=make_artifact(),
    )
    assert_verification_round_trip(empty)


def test_verification_not_evaluated_rejects_fully_executed_evidence() -> None:
    with pytest.raises(RecordError):
        make_verification(
            outcome=AcceptanceOutcome.NOT_EVALUATED,
            total=3,
            passed=3,
            failed=0,
            unexecuted=0,
            evidence=make_artifact(),
        )


def test_verification_not_evaluated_without_evidence_round_trips() -> None:
    not_evaluated = make_verification(
        outcome=AcceptanceOutcome.NOT_EVALUATED,
        total=2,
        passed=0,
        failed=0,
        unexecuted=2,
        unavailable_reason="verification not run",
    )
    assert_verification_round_trip(not_evaluated)


def test_parameter_credential_key_name_is_redacted() -> None:
    with pytest.raises(CredentialError) as caught:
        make_model(parameters={"api_key": "harmless"})
    assert caught.value.path == "parameters.<redacted>"
    assert "api_key" not in str(caught.value)
    assert "api_key" not in caught.value.path


def test_parameter_credential_value_pattern_key_is_redacted() -> None:
    secret = "sk-or-v1-" + "0" * 32
    with pytest.raises(CredentialError) as caught:
        make_model(parameters={"outer": {secret: {"value": 1}}})
    assert caught.value.path == "parameters.outer.<redacted>"
    assert secret not in str(caught.value)
    assert secret not in caught.value.path

    with pytest.raises(CredentialError) as direct:
        check_no_credentials({secret: "harmless"}, "parameters")
    assert secret not in str(direct.value)
    assert secret not in direct.value.path


@pytest.mark.parametrize("key", ["api_key", "sk-or-v1-" + "0" * 32])
def test_credential_key_is_checked_before_nested_errors(key: str) -> None:
    with pytest.raises(CredentialError) as caught:
        make_model(parameters={key: {"nested": float("nan")}})
    assert caught.value.path == "parameters.<redacted>"
    assert key not in str(caught.value)
    assert key not in caught.value.path


def test_unknown_field_with_credential_value_pattern_key_is_redacted() -> None:
    secret = "sk-or-v1-" + "0" * 32
    obj = make_model().to_json_obj()
    obj[secret] = "harmless"
    with pytest.raises(RecordError) as caught:
        load_model_configuration(dumps_canonical(obj))
    assert caught.value.path == "<redacted>"
    assert secret not in str(caught.value)
    assert secret not in caught.value.path


def test_benchmark_construction_enforces_pretty_size_limit() -> None:
    base = make_benchmark()
    overhead = len(dumps_pretty(base.to_json_obj())) - len(
        base.assignment_text.encode("utf-8")
    )
    target = MAX_INPUT_BYTES - overhead

    under = replace(make_benchmark(), assignment_text="a" * (target - 1))
    data = dump_benchmark(under)
    assert len(data) == MAX_INPUT_BYTES - 1
    assert load_benchmark(data) == under

    with pytest.raises(RecordError):
        replace(make_benchmark(), assignment_text="a" * (target + 1))


def test_model_configuration_construction_enforces_pretty_size_limit() -> None:
    base = make_model(parameters={"payload": "a"})
    overhead = len(dumps_pretty(base.to_json_obj())) - 1
    target = MAX_INPUT_BYTES - overhead

    at_limit = make_model(parameters={"payload": "a" * target})
    data = dump_model_configuration(at_limit)
    assert len(data) == MAX_INPUT_BYTES
    assert load_model_configuration(data) == at_limit

    with pytest.raises(RecordError):
        make_model(parameters={"payload": "a" * (target + 1)})
