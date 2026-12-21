"""M5f trial integration tests with fake sessions; no container or candidate run."""

import platform
import shutil
import sys
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from model_benchmarks import b1_execute as controller
from model_benchmarks import b1_judge, b1_trial, jsonio, sandbox
from model_benchmarks.b1_trial import (
    ReplayReport,
    replay_b1_trial,
    run_b1_trial,
)
from model_benchmarks.sandbox_runtime import SandboxRunResult
from model_benchmarks.schema import (
    AcceptanceOutcome,
    AcceptanceReference,
    ArtifactKind,
    BenchmarkCategory,
    BenchmarkDefinition,
    EvidenceStatus,
    Finding,
    MeasurementStatus,
    ModelConfiguration,
    ObservedText,
)
from model_benchmarks.storage import TrialStore
from model_benchmarks.trial import (
    AttemptStatus,
    BenchmarkIdentity,
    TrialOutcome,
    TrialStatus,
)

AT = datetime(2026, 12, 20, tzinfo=UTC)
TRIAL_ID = "019b22e8-2200-7000-8000-000000000001"


def model() -> ModelConfiguration:
    return ModelConfiguration(
        provider="simulated",
        adapter="direct",
        requested_model="model",
        parameters={},
        runtime_model=ObservedText(
            status=EvidenceStatus.UNAVAILABLE, reason="not observed"
        ),
    )


class FakeSession:
    def __init__(
        self,
        action: Callable[[sandbox.SandboxEnvelope], SandboxRunResult] | None = None,
    ) -> None:
        self.pin: sandbox.ImagePin | None = sandbox.ImagePin.from_constants()
        self.action = action or (lambda envelope: result(envelope))
        self.calls: list[sandbox.SandboxEnvelope] = []

    def run(self, envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
        self.calls.append(envelope)
        return self.action(envelope)


def passing_record(envelope: sandbox.SandboxEnvelope) -> dict[str, Any]:
    payload = cast(dict[str, Any], envelope.payload)
    _, _, expected = b1_judge.load_hidden_assets()
    outcomes: list[dict[str, Any]] = []
    for row in cast(list[dict[str, Any]], expected["results"]):
        if row["expect"] == "value":
            outcomes.append(
                {
                    "case_id": row["case_id"],
                    "kind": "return",
                    "value_type": "float",
                    "float_hex": row["rounded_hex"],
                    "type_name": "builtins.float",
                    "elapsed_ms": len(outcomes) % 5,
                }
            )
        else:
            is_value = row["expect"] == "value_error"
            outcomes.append(
                {
                    "case_id": row["case_id"],
                    "kind": "raise",
                    "exception_type": "builtins.ValueError"
                    if is_value
                    else "builtins.OverflowError",
                    "is_value_error": is_value,
                    "is_overflow_error": not is_value,
                    "elapsed_ms": len(outcomes) % 5,
                }
            )
    return {
        "record_type": "b1_outcome_set",
        "schema_version": 2,
        "benchmark_id": "b1",
        "revision": 1,
        "cases_sha256": payload["cases_sha256"],
        "run_nonce": payload["run_nonce"],
        "runner_sha256": payload["runner_sha256"],
        "runner": {
            "dumpable_cleared": True,
            "subreaper_set": True,
            "spawns": 1,
            "budget_exhausted": False,
            "elapsed_ms": 100,
        },
        "diagnostics": {
            "stderr_head": "",
            "stderr_bytes": 0,
            "descendants_killed": 0,
            "notes": [],
        },
        "outcomes": outcomes,
    }


def result(
    envelope: sandbox.SandboxEnvelope,
    *,
    raw: bytes | None = None,
    reason: sandbox.UnexecutedReason | None = None,
    exit_code: int = 0,
) -> SandboxRunResult:
    if raw is None:
        raw = jsonio.dumps_canonical(passing_record(envelope))
    return SandboxRunResult(
        run_id=envelope.run_id,
        container_name=sandbox.container_name(envelope.run_id),
        image_id=cast(str, sandbox.IMAGE_ID),
        status=sandbox.RunStatus.COMPLETED
        if reason is None
        else sandbox.RunStatus.UNEXECUTED,
        reason=reason,
        exit_code=exit_code,
        oom_killed=reason == sandbox.UnexecutedReason.OOM_KILLED,
        timed_out=reason == sandbox.UnexecutedReason.TIMEOUT,
        stdout=sandbox.CapturedStream(
            raw, len(raw), reason == sandbox.UnexecutedReason.STDOUT_TRUNCATED
        ),
        stderr=sandbox.CapturedStream(b"", 0, False),
        result={"not_the_record": True},
        elapsed_s=0.1,
        started_at="2026-12-20T00:00:00Z",
        envelope_sha256=jsonio.sha256_hex(
            sandbox.encode_envelope(
                envelope, cap=sandbox.SandboxLimits().envelope_cap_bytes
            )
        ),
    )


def failing_result(envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
    record = passing_record(envelope)
    record["outcomes"][0] = {
        "case_id": record["outcomes"][0]["case_id"],
        "kind": "timeout",
        "phase": "call",
    }
    return result(envelope, raw=jsonio.dumps_canonical(record))


@pytest.fixture(autouse=True)
def recorded_g5(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        controller,
        "G5_RECORDED",
        frozenset({(sandbox.IMAGE_ID, controller.RUNNER_SHA256)}),
    )


def run(
    store: TrialStore,
    response: bytes,
    session: FakeSession | None = None,
    **kwargs: Any,
) -> b1_trial.B1TrialResult:
    return run_b1_trial(
        response,
        session or FakeSession(),
        store,
        model=model(),
        environment_tools={"colima": "0.10.3", "docker": "29.10.2"},
        trial_id=TRIAL_ID,
        now=lambda: AT,
        **kwargs,
    )


def unreferenced_contents(store: TrialStore) -> Iterator[bytes]:
    report = store.verify_trial(TRIAL_ID)
    for finding in report.findings:
        if finding.code == "unreferenced" and finding.path.startswith("artifacts/"):
            yield store.read_artifact(TRIAL_ID, finding.path.removeprefix("artifacts/"))


def test_pass_path(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    outcome = run(store, b"```python\npass\n```\n")
    assert outcome.trial.status is TrialStatus.PASSED
    assert outcome.outcome is TrialOutcome.PASSED_FIRST_ATTEMPT
    assert outcome.first_attempt_success is True
    assert not outcome.halt
    assert outcome.execution is not None
    assert outcome.execution.kind == "executed"

    attempt = outcome.trial.attempts[0]
    assert attempt.status is AttemptStatus.PASSED
    assert attempt.candidate_code is not None
    assert attempt.candidate_code.kind is ArtifactKind.CANDIDATE_CODE
    assert attempt.candidate_code.media_type == "text/x-python"
    assert attempt.verification is not None
    assert attempt.verification.evidence == outcome.artifacts.judge_report
    assert outcome.artifacts.judge_report is not None
    assert outcome.artifacts.judge_report.media_type == "application/json"
    assert outcome.artifacts.runner_stdout is not None
    assert outcome.artifacts.runner_stdout.media_type == "application/octet-stream"
    assert (
        store.read_artifact(TRIAL_ID, outcome.artifacts.runner_stdout.sha256)
        == outcome.execution.raw_stdout
    )
    assert store.read_artifact(
        TRIAL_ID, outcome.artifacts.extraction_report.sha256
    ) == jsonio.dumps_canonical(outcome.extraction_report)

    assert attempt.elapsed is not None
    assert attempt.elapsed.status is MeasurementStatus.MEASURED
    assert attempt.elapsed.unit.value == "ns"
    assert type(attempt.elapsed.value) is int
    assert attempt.elapsed.value >= 0
    assert attempt.tokens is not None
    for measurement in (
        attempt.tokens.input,
        attempt.tokens.output,
        attempt.tokens.cached,
        attempt.tokens.reasoning,
    ):
        assert measurement.status is MeasurementStatus.UNAVAILABLE
        assert measurement.reason == "recorded_response"
    assert attempt.cost is not None
    assert attempt.cost.actual.reason == "recorded_response"
    assert attempt.cost.estimated.reason == "recorded_response"
    assert attempt.runtime_model is not None
    assert attempt.runtime_model.reason == "recorded_response"
    assert store.verify_trial(TRIAL_ID).ok


def test_fail_path_closes_pilot(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    outcome = run(store, b"```python\npass\n```\n", FakeSession(failing_result))
    assert outcome.trial.status is TrialStatus.ABORTED
    assert outcome.outcome is TrialOutcome.INCOMPLETE_EVALUATION
    assert outcome.first_attempt_success is False
    assert not outcome.halt
    attempt = outcome.trial.attempts[0]
    assert attempt.status is AttemptStatus.FAILED
    assert attempt.verification is not None
    assert attempt.verification.outcome is AcceptanceOutcome.FAIL
    assert outcome.trial.abort_reason is not None
    assert outcome.trial.abort_reason.code == "pilot_first_attempt_closure"
    assert store.verify_trial(TRIAL_ID).ok


def test_r9_violation_turns_pass_into_fail(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    outcome = run(store, b"```python\nimport numpy\n```\n")
    attempt = outcome.trial.attempts[0]
    assert attempt.verification is not None
    assert attempt.verification.outcome is AcceptanceOutcome.FAIL
    assert [finding.code for finding in attempt.verification.policy_violations] == [
        "r9_non_stdlib_import"
    ]
    assert attempt.status is AttemptStatus.FAILED
    assert outcome.trial.status is TrialStatus.ABORTED
    assert outcome.outcome is TrialOutcome.INCOMPLETE_EVALUATION
    assert outcome.first_attempt_success is False


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (b"no code here", "no_python_block"),
        (b"```python\npass\n", "unclosed_fence"),
        (b"\xff\xfe", "response_not_utf8"),
    ],
)
def test_no_code_paths(tmp_path: Path, response: bytes, reason: str) -> None:
    store = TrialStore(tmp_path)
    session = FakeSession()
    outcome = run(store, response, session)
    assert session.calls == []
    assert outcome.execution is None
    attempt = outcome.trial.attempts[0]
    assert attempt.status is AttemptStatus.FAILED
    assert attempt.failure is not None
    assert attempt.failure.code == reason
    assert attempt.candidate_code is None
    assert outcome.trial.status is TrialStatus.ABORTED
    assert outcome.outcome is TrialOutcome.INCOMPLETE_EVALUATION
    assert outcome.first_attempt_success is False
    assert attempt.elapsed is not None
    assert attempt.elapsed.status is MeasurementStatus.UNAVAILABLE
    assert attempt.elapsed.reason == "recorded_response"
    assert attempt.tokens is not None
    assert attempt.tokens.input.reason == "recorded_response"
    assert store.verify_trial(TRIAL_ID).ok


def test_credential_like_module_is_not_stored(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    session = FakeSession()
    source = "# embedded " + "sk" + "-" + "x" * 20 + "\npass\n"
    outcome = run(store, ("```python\n" + source + "```\n").encode(), session)
    assert session.calls == []
    attempt = outcome.trial.attempts[0]
    assert attempt.candidate_code is None
    assert attempt.status is AttemptStatus.HARNESS_ERROR
    assert attempt.failure is not None
    assert attempt.failure.code == "candidate_credential_pattern"
    assert outcome.trial.status is TrialStatus.ABORTED
    assert outcome.outcome is TrialOutcome.INFRASTRUCTURE_FAILURE
    assert outcome.review_required
    assert outcome.execution is not None
    assert outcome.execution.kind == "not_evaluated"
    assert source.encode() not in list(unreferenced_contents(store))
    assert store.verify_trial(TRIAL_ID).ok


def test_harness_error_g5_not_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(controller, "G5_RECORDED", frozenset())
    store = TrialStore(tmp_path)
    session = FakeSession()
    outcome = run(store, b"```python\npass\n```\n", session)
    assert session.calls == []
    assert outcome.halt
    attempt = outcome.trial.attempts[0]
    assert attempt.status is AttemptStatus.HARNESS_ERROR
    assert attempt.failure is not None
    assert attempt.failure.code == "g5_not_recorded"
    assert attempt.failure.description == "g5_not_recorded"
    assert outcome.trial.status is TrialStatus.ABORTED
    assert outcome.outcome is TrialOutcome.INFRASTRUCTURE_FAILURE
    assert store.verify_trial(TRIAL_ID).ok


def test_harness_error_sandbox_refused(tmp_path: Path) -> None:
    def action(envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
        raise sandbox.SandboxRefusedError(
            sandbox.RefusalReason.DOCKER_ERROR, "sanitized"
        )

    store = TrialStore(tmp_path)
    outcome = run(store, b"```python\npass\n```\n", FakeSession(action))
    assert outcome.halt
    attempt = outcome.trial.attempts[0]
    assert attempt.failure is not None
    assert attempt.failure.code == "sandbox_refused"
    assert attempt.failure.description == "sandbox_refused:docker_error"
    assert outcome.trial.status is TrialStatus.ABORTED
    assert outcome.outcome is TrialOutcome.INFRASTRUCTURE_FAILURE
    assert store.verify_trial(TRIAL_ID).ok


def test_harness_error_runner_refused(tmp_path: Path) -> None:
    def action(envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
        payload = cast(dict[str, Any], envelope.payload)
        raw = jsonio.dumps_canonical(
            {
                "record_type": "b1_runner_refusal",
                "schema_version": 1,
                "run_nonce": payload["run_nonce"],
                "reason": "payload_invalid",
            }
        )
        return result(envelope, raw=raw)

    store = TrialStore(tmp_path)
    outcome = run(store, b"```python\npass\n```\n", FakeSession(action))
    assert outcome.halt
    attempt = outcome.trial.attempts[0]
    assert attempt.failure is not None
    assert attempt.failure.code == "runner_refused"
    assert attempt.failure.description == "runner_refused:payload_invalid"
    assert outcome.trial.status is TrialStatus.ABORTED
    assert outcome.outcome is TrialOutcome.INFRASTRUCTURE_FAILURE
    assert store.verify_trial(TRIAL_ID).ok


def test_environment_tools_and_clashes(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    outcome = run(store, b"```python\npass\n```\n")
    environment = outcome.trial.environment
    assert environment.harness_version == b1_trial.HARNESS_VERSION
    assert environment.python_version == sys.version
    assert environment.platform == platform.platform()
    assert environment.tools["colima"] == "0.10.3"
    assert environment.tools["docker"] == "29.10.2"
    assert environment.tools["b1_runner_sha256"] == controller.RUNNER_SHA256
    assert environment.tools["b1_judge_version"] == str(b1_judge.JUDGE_VERSION)
    assert environment.tools["b1_image_id"] == sandbox.IMAGE_ID

    for key in ("b1_runner_sha256", "b1_judge_version", "b1_image_id"):
        with pytest.raises(ValueError, match="reserved"):
            run_b1_trial(
                b"```python\npass\n```\n",
                FakeSession(),
                TrialStore(tmp_path),
                model=model(),
                environment_tools={key: "caller"},
                trial_id=TRIAL_ID,
                now=lambda: AT,
            )


def test_environment_image_unavailable_without_pin(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    session = FakeSession()
    session.pin = None
    outcome = run(store, b"```python\npass\n```\n", session)
    assert outcome.trial.environment.tools["b1_image_id"] == "unavailable"
    assert outcome.outcome is TrialOutcome.INFRASTRUCTURE_FAILURE


def test_replay_matches_pass(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    run(store, b"```python\npass\n```\n")
    report = replay_b1_trial(store, TRIAL_ID)
    assert report == ReplayReport(TRIAL_ID, True, ())


def test_replay_matches_fail(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    run(store, b"```python\npass\n```\n", FakeSession(failing_result))
    report = replay_b1_trial(store, TRIAL_ID)
    assert report.match, report.mismatches


def test_replay_matches_d6_candidate_failure(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    session = FakeSession(
        lambda envelope: result(envelope, reason=sandbox.UnexecutedReason.TIMEOUT)
    )
    outcome = run(store, b"```python\npass\n```\n", session)
    attempt = outcome.trial.attempts[0]
    assert attempt.status is AttemptStatus.FAILED
    assert outcome.trial.status is TrialStatus.ABORTED
    report = replay_b1_trial(store, TRIAL_ID)
    assert report.match, report.mismatches


def test_replay_matches_no_code(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    run(store, b"no code here")
    report = replay_b1_trial(store, TRIAL_ID)
    assert report.match, report.mismatches


def test_replay_matches_harness_error(tmp_path: Path) -> None:
    def action(envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
        raise sandbox.SandboxRefusedError(
            sandbox.RefusalReason.DOCKER_ERROR, "sanitized"
        )

    store = TrialStore(tmp_path)
    run(store, b"```python\npass\n```\n", FakeSession(action))
    report = replay_b1_trial(store, TRIAL_ID)
    assert report.match, report.mismatches


def test_replay_matches_credential_hold(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    source = "# " + "ghp" + "_" + "x" * 20 + "\npass\n"
    run(store, ("```python\n" + source + "```\n").encode())
    report = replay_b1_trial(store, TRIAL_ID)
    assert report.match, report.mismatches


def test_replay_detects_tampered_stdout_in_copied_store(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    outcome = run(store, b"```python\npass\n```\n")
    assert outcome.artifacts.runner_stdout is not None
    copy_root = tmp_path.parent / f"{tmp_path.name}-copy"
    shutil.copytree(tmp_path, copy_root)
    copied = TrialStore(copy_root)

    manifest = cast(
        dict[str, Any],
        jsonio.loads_strict(
            copied.read_artifact(TRIAL_ID, outcome.artifacts.manifest.sha256)
        ),
    )
    record = cast(
        dict[str, Any],
        jsonio.loads_strict(
            copied.read_artifact(TRIAL_ID, outcome.artifacts.runner_stdout.sha256)
        ),
    )
    record["outcomes"][0] = {
        "case_id": record["outcomes"][0]["case_id"],
        "kind": "timeout",
        "phase": "call",
    }
    tampered_stdout = jsonio.dumps_canonical(record)
    artifacts = cast(dict[str, Any], manifest["artifacts"])
    artifacts["runner_stdout"] = jsonio.sha256_hex(tampered_stdout)
    tampered_manifest = jsonio.dumps_canonical(manifest)

    artifact_dir = copy_root / "trials" / TRIAL_ID / "artifacts"
    (artifact_dir / outcome.artifacts.runner_stdout.sha256).unlink()
    (artifact_dir / outcome.artifacts.manifest.sha256).unlink()
    (artifact_dir / jsonio.sha256_hex(tampered_stdout)).write_bytes(tampered_stdout)
    (artifact_dir / jsonio.sha256_hex(tampered_manifest)).write_bytes(tampered_manifest)
    assert copied.verify_trial(TRIAL_ID).ok

    report = replay_b1_trial(copied, TRIAL_ID)
    assert not report.match
    assert any("stdout" in item or "per-case" in item for item in report.mismatches)


def test_replay_comparison_detects_tampered_judge_report(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    outcome = run(store, b"```python\npass\n```\n")
    assert outcome.execution is not None
    assert outcome.execution.raw_stdout is not None
    attempt = outcome.trial.attempts[0]
    assert attempt.verification is not None
    _, cases, expected = b1_judge.load_hidden_assets()
    cases_raw = (b1_judge.ASSET_DIR / "acceptance_cases.json").read_bytes()
    stored = cast(
        dict[str, Any],
        jsonio.loads_strict(jsonio.dumps_canonical(outcome.execution.b1_judge_report)),
    )
    per_case = [dict(row) for row in cast(list[dict[str, Any]], stored["per_case"])]
    per_case[0]["verdict"] = "FAIL"
    stored["per_case"] = per_case

    mismatches = b1_trial._replay_execution_mismatches(
        raw_stdout=outcome.execution.raw_stdout,
        stored_judge_report=stored,
        stored_verification=attempt.verification,
        extraction_report=outcome.extraction_report,
        cases=cases,
        expected=expected,
        cases_raw=cases_raw,
    )
    assert any("per-case" in item for item in mismatches)
    assert all("float_hex" not in item for item in mismatches)
    assert all("candidate_source" not in item for item in mismatches)


@pytest.mark.parametrize("response", [b"no code here", b"```python\npass\n```\n"])
def test_altered_assignment_rejected_before_store(
    tmp_path: Path, response: bytes
) -> None:
    assignment = tmp_path / "assignment.md"
    altered = bytearray(b1_judge.ASSIGNMENT_PATH.read_bytes())
    altered[len(altered) // 2] ^= 1
    assignment.write_bytes(bytes(altered))
    store_root = tmp_path / "store"
    store_root.mkdir()
    store = TrialStore(store_root)
    session = FakeSession()
    with pytest.raises(b1_judge.AssetIntegrityError):
        run(store, response, session, assignment_path=assignment)
    assert not (store_root / "trials").exists()
    assert session.calls == []


def test_credential_hold_survives_g5_harness_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(controller, "G5_RECORDED", frozenset())
    store = TrialStore(tmp_path)
    session = FakeSession()
    source = "# " + "sk" + "-" + "x" * 20 + "\npass\n"
    outcome = run(store, ("```python\n" + source + "```\n").encode(), session)
    assert session.calls == []
    assert outcome.halt
    assert outcome.review_required
    attempt = outcome.trial.attempts[0]
    assert attempt.candidate_code is None
    assert attempt.failure is not None
    assert attempt.failure.code == "g5_not_recorded"
    assert "candidate_credential_pattern" in attempt.failure.description
    assert source.encode() not in list(unreferenced_contents(store))
    assert attempt.elapsed is not None
    assert attempt.elapsed.status is MeasurementStatus.MEASURED


def test_harness_error_elapsed_is_measured(tmp_path: Path) -> None:
    def action(envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
        raise RuntimeError("must not echo")

    store = TrialStore(tmp_path)
    outcome = run(store, b"```python\npass\n```\n", FakeSession(action))
    attempt = outcome.trial.attempts[0]
    assert attempt.failure is not None
    assert attempt.failure.code == "sandbox_error"
    assert attempt.elapsed is not None
    assert attempt.elapsed.status is MeasurementStatus.MEASURED
    assert attempt.elapsed.source is not None
    assert "wall-clock" in attempt.elapsed.source
    assert "pre-checks" in attempt.elapsed.source


def test_candidate_tests_are_stored_and_manifested(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    response = (
        b"```python\npass\n```\n\n"
        b"```pytest\ndef test_candidate():\n    assert True\n```\n"
    )
    outcome = run(store, response)
    ref = outcome.artifacts.candidate_tests
    assert ref is not None
    assert ref.kind is ArtifactKind.OTHER
    assert ref.media_type == "text/x-python"
    assert store.read_artifact(TRIAL_ID, ref.sha256) == (
        b"def test_candidate():\n    assert True\n"
    )
    manifest = cast(
        dict[str, Any],
        jsonio.loads_strict(
            store.read_artifact(TRIAL_ID, outcome.artifacts.manifest.sha256)
        ),
    )
    assert manifest["artifacts"]["candidate_tests"] == ref.sha256


def test_b1_identity_uses_frozen_constants(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    outcome = run(store, b"no code here")
    assignment_bytes = b1_judge.ASSIGNMENT_PATH.read_bytes()
    b1_judge.verify_assignment(b1_judge.ASSIGNMENT_PATH)
    definition = BenchmarkDefinition(
        benchmark_id="b1",
        revision=1,
        category=BenchmarkCategory.B1,
        title=b1_trial.B1_TITLE,
        assignment_text=assignment_bytes.decode("utf-8"),
        requirements=b1_trial.B1_REQUIREMENTS,
        acceptance=AcceptanceReference(
            suite_id=controller.SUITE_ID,
            suite_revision=controller.SUITE_REVISION,
            scoring_revision=controller.SCORING_REVISION,
            hidden_assets_sha256=b1_judge.B1_R1_MANIFEST_SHA256,
        ),
    )
    expected = BenchmarkIdentity.from_definition(definition)
    assert outcome.trial.benchmark == expected
    assert (
        outcome.trial.benchmark.benchmark_fingerprint == expected.benchmark_fingerprint
    )


def test_replay_comparison_detects_review_and_judge_version_tampering(
    tmp_path: Path,
) -> None:
    store = TrialStore(tmp_path)
    outcome = run(store, b"```python\npass\n```\n")
    assert outcome.execution is not None
    assert outcome.execution.raw_stdout is not None
    attempt = outcome.trial.attempts[0]
    assert attempt.verification is not None
    _, cases, expected = b1_judge.load_hidden_assets()
    cases_raw = (b1_judge.ASSET_DIR / "acceptance_cases.json").read_bytes()
    for field, value, needle in (
        ("review_required", True, "review flag"),
        ("judge_version", 999, "judge version"),
    ):
        stored = cast(
            dict[str, Any],
            jsonio.loads_strict(
                jsonio.dumps_canonical(outcome.execution.b1_judge_report)
            ),
        )
        stored[field] = value
        mismatches = b1_trial._replay_execution_mismatches(
            raw_stdout=outcome.execution.raw_stdout,
            stored_judge_report=stored,
            stored_verification=attempt.verification,
            extraction_report=outcome.extraction_report,
            cases=cases,
            expected=expected,
            cases_raw=cases_raw,
        )
        assert any(needle in item for item in mismatches)


def test_replay_detects_missing_listed_harness_stdout(tmp_path: Path) -> None:
    def action(envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
        payload = cast(dict[str, Any], envelope.payload)
        raw = jsonio.dumps_canonical(
            {
                "record_type": "b1_runner_refusal",
                "schema_version": 1,
                "run_nonce": payload["run_nonce"],
                "reason": "payload_invalid",
            }
        )
        return result(envelope, raw=raw)

    store = TrialStore(tmp_path)
    outcome = run(store, b"```python\npass\n```\n", FakeSession(action))
    assert outcome.artifacts.runner_stdout is not None
    copy_root = tmp_path.parent / f"{tmp_path.name}-missing-stdout"
    shutil.copytree(tmp_path, copy_root)
    copied = TrialStore(copy_root)
    artifact_dir = copy_root / "trials" / TRIAL_ID / "artifacts"
    (artifact_dir / outcome.artifacts.runner_stdout.sha256).unlink()
    assert copied.verify_trial(TRIAL_ID).ok

    report = replay_b1_trial(copied, TRIAL_ID)
    assert not report.match
    assert any("stdout" in item for item in report.mismatches)


@pytest.mark.parametrize(
    "path",
    [
        "pass",
        "fail",
        "runner_disrupted",
        "memory_limit",
        "no_code",
        "credential",
        "harness_error",
    ],
)
def test_record_anchors_and_genuine_replay(tmp_path: Path, path: str) -> None:
    store = TrialStore(tmp_path)
    response = b"```python\npass\n```\n"
    session = FakeSession()
    if path == "fail":
        session = FakeSession(failing_result)
    elif path in ("runner_disrupted", "memory_limit", "harness_error"):
        reason = {
            "runner_disrupted": sandbox.UnexecutedReason.TIMEOUT,
            "memory_limit": sandbox.UnexecutedReason.OOM_KILLED,
            "harness_error": sandbox.UnexecutedReason.CLIENT_FAILED,
        }[path]
        session = FakeSession(
            lambda envelope: result(envelope, raw=b"partial", reason=reason)
        )
    elif path == "no_code":
        response = b"no code here"
    elif path == "credential":
        response = ("```python\n# " + "sk" + "-" + "x" * 20 + "\npass\n```\n").encode()
    outcome = run(store, response, session)
    # Reload to prove both attempt failure and recover_interrupted's abort_reason
    # survive storage, rather than merely checking the returned in-memory trial.
    trial = store.load_history(TRIAL_ID)[-1]
    findings = [
        item
        for item in (trial.attempts[0].failure, trial.abort_reason)
        if item is not None
    ]
    if path == "pass":
        assert not findings
        assert trial.attempts[0].verification is not None
        assert trial.attempts[0].verification.evidence == outcome.artifacts.judge_report
    else:
        assert findings
        assert all(
            item.evidence_sha256 == outcome.artifacts.manifest.sha256
            for item in findings
        )
    if path == "no_code":
        assert len(findings) == 2
    report = replay_b1_trial(store, TRIAL_ID)
    assert report.match, report.mismatches


@pytest.mark.parametrize("path", ["harness_error", "no_code"])
def test_replay_detects_consistent_forged_manifest_pair(
    tmp_path: Path, path: str
) -> None:
    store = TrialStore(tmp_path)
    if path == "harness_error":
        session = FakeSession(
            lambda envelope: result(
                envelope,
                raw=b"original partial stdout",
                reason=sandbox.UnexecutedReason.CLIENT_FAILED,
            )
        )
        outcome = run(store, b"```python\npass\n```\n", session)
        original_ref = outcome.artifacts.runner_stdout
        assert original_ref is not None
        role = "runner_stdout"
        forged = b"forged partial stdout"
    else:
        outcome = run(store, b"no code here")
        original_ref = outcome.artifacts.extraction_report
        role = "extraction_report"
        forged = jsonio.dumps_canonical({**outcome.extraction_report, "forged": True})

    copy_root = tmp_path.parent / f"{tmp_path.name}-forged"
    shutil.copytree(tmp_path, copy_root)
    copied = TrialStore(copy_root)
    manifest = cast(
        dict[str, Any],
        jsonio.loads_strict(
            copied.read_artifact(TRIAL_ID, outcome.artifacts.manifest.sha256)
        ),
    )
    manifest["artifacts"][role] = jsonio.sha256_hex(forged)
    forged_manifest = jsonio.dumps_canonical(manifest)
    artifact_dir = copy_root / "trials" / TRIAL_ID / "artifacts"
    (artifact_dir / original_ref.sha256).unlink()
    (artifact_dir / outcome.artifacts.manifest.sha256).unlink()
    (artifact_dir / jsonio.sha256_hex(forged)).write_bytes(forged)
    (artifact_dir / jsonio.sha256_hex(forged_manifest)).write_bytes(forged_manifest)

    # The record now anchors the deleted manifest, so even storage can detect
    # the substitution; replay must return a mismatch, not raise.
    assert not copied.verify_trial(TRIAL_ID).ok
    report = replay_b1_trial(copied, TRIAL_ID)
    assert not report.match
    assert any("integrity" in item for item in report.mismatches)
    assert replay_b1_trial(store, TRIAL_ID).match


@pytest.mark.parametrize("d6_class", ["memory_limit", "arbitrary_class", "valid_v2"])
def test_replay_comparison_binds_d6_to_blocking_defect(
    tmp_path: Path, d6_class: str
) -> None:
    store = TrialStore(tmp_path)
    outcome = run(
        store,
        b"```python\npass\n```\n",
        FakeSession(
            lambda envelope: result(
                envelope, raw=b"partial", reason=sandbox.UnexecutedReason.TIMEOUT
            )
        ),
    )
    assert outcome.execution is not None
    assert outcome.execution.raw_stdout is not None
    assert outcome.execution.d6_class == "runner_disrupted"
    verification = outcome.trial.attempts[0].verification
    assert verification is not None
    stored = {**outcome.execution.b1_judge_report, "d6_class": d6_class}
    cases, expected, cases_raw = b1_trial._load_replay_assets(
        b1_judge.ASSET_DIR, b1_judge.ASSIGNMENT_PATH
    )
    mismatches = b1_trial._replay_execution_mismatches(
        raw_stdout=outcome.execution.raw_stdout,
        stored_judge_report=stored,
        stored_verification=verification,
        extraction_report=outcome.extraction_report,
        cases=cases,
        expected=expected,
        cases_raw=cases_raw,
    )
    assert any("D6 class" in item for item in mismatches)


def test_valid_v2_rejects_blocking_defect(tmp_path: Path) -> None:
    store = TrialStore(tmp_path)
    outcome = run(store, b"```python\npass\n```\n", FakeSession(failing_result))
    assert outcome.execution is not None
    assert outcome.execution.raw_stdout is not None
    verification = outcome.trial.attempts[0].verification
    assert verification is not None
    cases, expected, cases_raw = b1_trial._load_replay_assets(
        b1_judge.ASSET_DIR, b1_judge.ASSIGNMENT_PATH
    )
    mismatches = b1_trial._replay_execution_mismatches(
        raw_stdout=outcome.execution.raw_stdout,
        stored_judge_report=outcome.execution.b1_judge_report,
        stored_verification=replace(
            verification,
            blocking_defects=(Finding(code="memory_limit", description="forged"),),
        ),
        extraction_report=outcome.extraction_report,
        cases=cases,
        expected=expected,
        cases_raw=cases_raw,
    )
    assert any("blocking defects" in item for item in mismatches)
