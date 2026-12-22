"""Host controller tests: inert fake records and one trusted benign fixture.

Frozen assets are read only at runtime and never embedded in test evidence.
No sandbox CLI is invoked and no candidate-produced source is executed here.
"""

import hashlib
import platform
import re
import shutil
import sys
from collections.abc import Callable
from dataclasses import FrozenInstanceError, replace
from pathlib import Path
from typing import Any, cast

import pytest

from model_benchmarks import b1_execute as controller
from model_benchmarks import b1_judge, b1_runner_source, jsonio, sandbox
from model_benchmarks.b1_extract import Extraction, extract_response
from model_benchmarks.sandbox_runtime import SandboxRunResult
from model_benchmarks.schema import (
    AcceptanceOutcome,
    AcceptanceReference,
    BenchmarkCategory,
    BenchmarkDefinition,
)
from model_benchmarks.trial import BenchmarkIdentity

FIXTURES = Path(__file__).parent / "fixtures" / "b1"


def extraction(source: str = "pass") -> Extraction:
    return extract_response(("```python\n" + source + "\n```\n").encode())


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
    """Synthesize inert host-only outcomes; never send expectations to a runner."""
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
        # Deliberately unusable parsed result: the controller must use raw bytes.
        result={"not_the_record": True},
        elapsed_s=0.1,
        started_at="2026-12-20T00:00:00Z",
        envelope_sha256=jsonio.sha256_hex(
            sandbox.encode_envelope(
                envelope, cap=sandbox.SandboxLimits().envelope_cap_bytes
            )
        ),
    )


@pytest.fixture(autouse=True)
def recorded_g5(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        controller,
        "G5_RECORDED",
        frozenset({(sandbox.IMAGE_ID, controller.RUNNER_SHA256)}),
    )


def test_runner_hash_binding() -> None:
    assert (
        hashlib.sha256(controller.RUNNER_SOURCE.encode()).hexdigest()
        == controller.RUNNER_SHA256
    )
    assert controller.RUNNER_SHA256 == b1_runner_source.RUNNER_SHA256


@pytest.mark.parametrize("g5", [False, True], ids=["execute_extraction", "run_g5"])
def test_runner_pin_mismatch_blocks_session_run(
    monkeypatch: pytest.MonkeyPatch, g5: bool
) -> None:
    monkeypatch.setattr(
        controller, "RUNNER_SOURCE", controller.RUNNER_SOURCE + "\n# unpinned\n"
    )
    session = FakeSession()
    if g5:
        report = controller.run_g5("pass", session)
        outcome = report.outcome
        assert not report.passed
    else:
        outcome = controller.execute_extraction(extraction(), session)
    assert outcome.kind == "harness_error"
    assert outcome.finding_codes == ("runner_pin_mismatch",)
    assert outcome.halt
    assert outcome.verification is not None
    assert outcome.verification.outcome == AcceptanceOutcome.NOT_EVALUATED
    assert outcome.verification.evidence is None
    assert outcome.verification.unavailable_reason == "runner_pin_mismatch"
    assert not session.calls


@pytest.mark.parametrize("gate_pair", [None, ("wrong-image", "0" * 64)])
def test_g5_gate(
    monkeypatch: pytest.MonkeyPatch, gate_pair: tuple[str, str] | None
) -> None:
    monkeypatch.setattr(
        controller,
        "G5_RECORDED",
        frozenset() if gate_pair is None else frozenset({gate_pair}),
    )
    session = FakeSession()
    outcome = controller.execute_extraction(extraction(), session)
    assert outcome.kind == "harness_error"
    assert outcome.finding_codes == ("g5_not_recorded",)
    assert outcome.halt
    assert outcome.verification is not None
    assert outcome.verification.outcome == AcceptanceOutcome.NOT_EVALUATED
    assert outcome.verification.evidence is None
    assert outcome.verification.unavailable_reason == "g5_not_recorded"
    assert not session.calls


def test_suite_matches_b1_trial_identity() -> None:
    manifest, _, _ = b1_judge.load_hidden_assets()
    definition = BenchmarkDefinition(
        benchmark_id="b1",
        revision=1,
        category=BenchmarkCategory.B1,
        title="B1 numerical acceptance",
        assignment_text=b1_judge.ASSIGNMENT_PATH.read_text(),
        requirements=("Follow the frozen B1 assignment.",),
        acceptance=AcceptanceReference(
            suite_id=cast(str, manifest["suite_id"]),
            suite_revision=cast(int, manifest["suite_revision"]),
            scoring_revision=cast(int, manifest["scoring_revision"]),
            hidden_assets_sha256=b1_judge.B1_R1_MANIFEST_SHA256,
        ),
    )
    identity = BenchmarkIdentity.from_definition(definition)
    verification = controller.execute_extraction(
        extraction(), FakeSession()
    ).verification
    assert verification is not None
    assert (
        (
            verification.suite_id,
            verification.suite_revision,
            verification.scoring_revision,
        )
        == (
            identity.acceptance.suite_id,
            identity.acceptance.suite_revision,
            identity.acceptance.scoring_revision,
        )
        == ("b1-acceptance", 1, 1)
    )


@pytest.mark.parametrize("unset", [True, False])
def test_g5_gate_uses_session_pin(unset: bool) -> None:
    session = FakeSession()
    session.pin = (
        None
        if unset
        else sandbox.ImagePin(
            image_id="sha256:" + "0" * 64,
            repo_digest="python@sha256:" + "0" * 64,
        )
    )
    outcome = controller.execute_extraction(extraction(), session)
    assert outcome.finding_codes == ("g5_not_recorded",)
    assert outcome.kind == "harness_error"
    assert outcome.halt
    assert outcome.judge_result is None
    assert outcome.verification is not None
    assert outcome.verification.outcome == AcceptanceOutcome.NOT_EVALUATED
    assert not session.calls


def test_recorded_session_pin_not_global_pin(monkeypatch: pytest.MonkeyPatch) -> None:
    pin = sandbox.ImagePin(
        image_id="sha256:" + "0" * 64,
        repo_digest="python@sha256:" + "0" * 64,
    )
    monkeypatch.setattr(
        controller, "G5_RECORDED", frozenset({(pin.image_id, controller.RUNNER_SHA256)})
    )
    session = FakeSession(
        lambda envelope: replace(result(envelope), image_id=pin.image_id)
    )
    session.pin = pin
    outcome = controller.execute_extraction(extraction(), session)
    assert len(session.calls) == 1
    assert outcome.verification is not None
    assert outcome.verification.outcome == AcceptanceOutcome.PASS
    assert outcome.image_id == pin.image_id


def test_g5_requires_session_pin() -> None:
    session = FakeSession()
    session.pin = None
    report = controller.run_g5("pass", session)
    assert not report.passed
    assert report.outcome.finding_codes == ("image_pin_unset",)
    assert report.outcome.kind == "harness_error"
    assert report.outcome.halt
    assert report.outcome.verification is not None
    assert report.outcome.verification.outcome == AcceptanceOutcome.NOT_EVALUATED
    assert not session.calls


@pytest.mark.parametrize("g5", [True, False])
@pytest.mark.parametrize("reason", [None, sandbox.UnexecutedReason.OOM_KILLED])
def test_result_image_mismatch_precedes_d6(
    monkeypatch: pytest.MonkeyPatch, g5: bool, reason: sandbox.UnexecutedReason | None
) -> None:
    def no_judgment(*args: Any, **kwargs: Any) -> None:
        pytest.fail("Image mismatch must not reach the judge")

    monkeypatch.setattr(b1_judge, "judge", no_judgment)
    session = FakeSession(
        lambda envelope: replace(
            result(envelope, reason=reason), image_id="sha256:" + "0" * 64
        )
    )
    outcome = (
        controller.run_g5("pass", session).outcome
        if g5
        else controller.execute_extraction(extraction(), session)
    )
    assert len(session.calls) == 1
    assert outcome.kind == "harness_error"
    assert outcome.finding_codes == ("g5_image_mismatch",)
    assert outcome.halt
    assert outcome.judge_result is None
    assert outcome.verification is not None
    assert outcome.verification.outcome == AcceptanceOutcome.NOT_EVALUATED
    assert outcome.verification.evidence is None
    assert outcome.verification.passed == outcome.verification.failed == 0


def test_no_code() -> None:
    session = FakeSession()
    outcome = controller.execute_extraction(extract_response(b"no code"), session)
    assert outcome.kind == "no_code"
    assert outcome.no_code_reason == "no_python_block"
    assert outcome.verification is None
    assert outcome.run_id is None
    assert not outcome.halt
    assert not session.calls


def test_credential_precheck_does_not_trust_report() -> None:
    source = "# embedded " + "sk" + "-" + "x" * 20
    extracted = extraction(source)
    extracted.report["module_credential_like"] = False
    session = FakeSession()
    outcome = controller.execute_extraction(extracted, session)
    assert outcome.kind == "not_evaluated"
    assert outcome.finding_codes == ("candidate_credential_pattern",)
    assert outcome.review_required
    assert not outcome.halt
    assert outcome.verification is not None
    assert outcome.verification.outcome == AcceptanceOutcome.NOT_EVALUATED
    assert (
        outcome.verification.blocking_defects[0].code == "candidate_credential_pattern"
    )
    assert not session.calls
    assert source not in jsonio.dumps_canonical(outcome.b1_judge_report).decode()


@pytest.mark.parametrize("target", ["cases", "expected", "manifest", "assignment"])
def test_integrity_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    root = tmp_path / "assets"
    shutil.copytree(b1_judge.ASSET_DIR, root)
    assignment = tmp_path / "assignment.md"
    shutil.copyfile(b1_judge.ASSIGNMENT_PATH, assignment)
    paths = {
        "assignment": assignment,
        "cases": root / "acceptance_cases.json",
        "expected": root / "expected_results.json",
        "manifest": root / "manifest.json",
    }
    path = paths[target]
    data = path.read_bytes()
    path.write_bytes(bytes([data[0] ^ 1]) + data[1:])
    monkeypatch.setattr(controller, "G5_RECORDED", frozenset())
    session = FakeSession()
    outcome = controller.execute_extraction(
        extraction(), session, asset_dir=root, assignment_path=assignment
    )
    assert outcome.kind == "harness_error"
    assert outcome.finding_codes == ("asset_integrity",)
    assert outcome.halt
    assert not session.calls


@pytest.mark.parametrize(
    "error",
    [ValueError("loader failed"), OSError("read failed"), RecursionError("deep input")],
)
def test_asset_loader_errors_are_harness_errors(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    def broken_loader(asset_dir: str | Path) -> tuple[dict[str, Any], ...]:
        raise error

    monkeypatch.setattr(b1_judge, "load_hidden_assets", broken_loader)
    session = FakeSession()
    outcome = controller.execute_extraction(extraction(), session)
    assert outcome.finding_codes == ("asset_integrity",)
    assert outcome.kind == "harness_error"
    assert outcome.halt
    assert outcome.judge_result is None
    assert not session.calls


@pytest.mark.parametrize("document_index", [1, 2])
def test_loaded_documents_bound_to_verified_raw_bytes(
    monkeypatch: pytest.MonkeyPatch, document_index: int
) -> None:
    original_loader = b1_judge.load_hidden_assets

    def altered_loader(
        asset_dir: str | Path,
    ) -> tuple[b1_judge.JSONObject, b1_judge.JSONObject, b1_judge.JSONObject]:
        documents = original_loader(asset_dir)
        documents[document_index]["synthetic_changed_field"] = True
        return documents

    monkeypatch.setattr(b1_judge, "load_hidden_assets", altered_loader)
    session = FakeSession()
    outcome = controller.execute_extraction(extraction(), session)
    assert outcome.finding_codes == ("asset_integrity",)
    assert outcome.halt
    assert not session.calls


@pytest.mark.parametrize("name", ["acceptance_cases.json", "expected_results.json"])
def test_raw_bytes_after_loading_must_match_manifest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    root = tmp_path / "assets"
    shutil.copytree(b1_judge.ASSET_DIR, root)
    original_loader = b1_judge.load_hidden_assets

    def changed_file_loader(
        asset_dir: str | Path,
    ) -> tuple[b1_judge.JSONObject, b1_judge.JSONObject, b1_judge.JSONObject]:
        documents = original_loader(asset_dir)
        path = Path(asset_dir) / name
        path.write_bytes(path.read_bytes() + b" ")
        return documents

    monkeypatch.setattr(b1_judge, "load_hidden_assets", changed_file_loader)
    session = FakeSession()
    outcome = controller.execute_extraction(extraction(), session, asset_dir=root)
    assert outcome.finding_codes == ("asset_integrity",)
    assert outcome.halt
    assert not session.calls


@pytest.mark.parametrize(
    ("reason", "exit_code", "code", "halt"),
    [
        ("start_failed", 0, "sandbox_start_failed", True),
        ("client_detached", 0, "sandbox_client_detached", True),
        ("client_failed", 0, "sandbox_client_failed", True),
        ("nonzero_exit", 3, "sandbox_bootstrap", True),
        ("timeout", 0, "runner_disrupted", False),
        ("oom_killed", 0, "memory_limit", False),
        ("nonzero_exit", 1, "runner_disrupted", False),
        ("nonzero_exit", -9, "runner_disrupted", False),
        ("stdout_truncated", 0, "runner_disrupted", False),
        ("no_result", 0, "runner_disrupted", False),
        ("result_unparseable", 0, "runner_disrupted", False),
    ],
)
def test_unexecuted_d6(reason: str, exit_code: int, code: str, halt: bool) -> None:
    session = FakeSession(
        lambda envelope: result(
            envelope, reason=sandbox.UnexecutedReason(reason), exit_code=exit_code
        )
    )
    outcome = controller.execute_extraction(extraction(), session)
    assert outcome.finding_codes == (code,)
    assert outcome.halt is halt
    assert len(session.calls) == 1
    verification = outcome.verification
    assert verification is not None
    assert (
        verification.total,
        verification.passed,
        verification.failed,
        verification.unexecuted,
    ) == (142, 0, 0, 142)
    assert verification.outcome == (
        AcceptanceOutcome.NOT_EVALUATED if halt else AcceptanceOutcome.FAIL
    )
    if not halt:
        assert verification.blocking_defects[0].code == code
        assert verification.evidence is not None
    else:
        assert verification.evidence is None


@pytest.mark.parametrize("reason", list(sandbox.RefusalReason))
def test_sandbox_refused(reason: sandbox.RefusalReason) -> None:
    def action(envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
        raise sandbox.SandboxRefusedError(reason, "sanitized")

    outcome = controller.execute_extraction(extraction(), FakeSession(action))
    assert outcome.kind == "harness_error"
    assert outcome.finding_codes == (f"sandbox_refused:{reason}",)
    assert outcome.halt


@pytest.mark.parametrize(
    "error",
    [sandbox.SandboxCleanupError("sanitized", False), RuntimeError("must not echo")],
)
def test_session_errors(error: Exception) -> None:
    def action(envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
        raise error

    outcome = controller.execute_extraction(extraction(), FakeSession(action))
    assert outcome.finding_codes == ("sandbox_error",)
    assert outcome.halt
    assert "must not echo" not in str(outcome)


@pytest.mark.parametrize("reason", ["payload_invalid", "hardening_failed"])
@pytest.mark.parametrize("matching", [True, False])
def test_runner_refusal(reason: str, matching: bool) -> None:
    def action(envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
        payload = cast(dict[str, Any], envelope.payload)
        raw = jsonio.dumps_canonical(
            {
                "record_type": "b1_runner_refusal",
                "schema_version": 1,
                "run_nonce": payload["run_nonce"] if matching else "0" * 32,
                "reason": reason,
            }
        )
        return result(envelope, raw=raw)

    outcome = controller.execute_extraction(extraction(), FakeSession(action))
    assert outcome.finding_codes == (
        (f"runner_refused:{reason}",) if matching else ("runner_disrupted",)
    )
    assert outcome.halt is matching
    assert outcome.verification is not None
    assert outcome.verification.outcome == (
        AcceptanceOutcome.NOT_EVALUATED if matching else AcceptanceOutcome.FAIL
    )


@pytest.mark.parametrize(
    "mutation",
    [
        "noncanonical",
        "nonce",
        "runner",
        "cases",
        "v1",
        "invalid",
        "json",
        "partial",
        "refusal_noncanonical",
        "refusal_unknown",
    ],
)
def test_invalid_completed_records(mutation: str) -> None:
    def action(envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
        record = passing_record(envelope)
        if mutation in {"nonce", "runner", "cases"}:
            key = {
                "nonce": "run_nonce",
                "runner": "runner_sha256",
                "cases": "cases_sha256",
            }[mutation]
            record[key] = "0" * (32 if mutation == "nonce" else 64)
        elif mutation == "v1":
            record["schema_version"] = 1
        elif mutation == "invalid":
            record["runner"]["dumpable_cleared"] = False
        elif mutation == "partial":
            record["outcomes"].pop()
        elif mutation.startswith("refusal"):
            record = {
                "record_type": "b1_runner_refusal",
                "schema_version": 1,
                "run_nonce": cast(dict[str, Any], envelope.payload)["run_nonce"],
                "reason": "hardening_failed"
                if mutation == "refusal_noncanonical"
                else "unknown",
            }
        raw = jsonio.dumps_canonical(record)
        if mutation in {"noncanonical", "refusal_noncanonical"}:
            raw += b"\n"
        if mutation == "json":
            raw = b"not JSON"
        return result(envelope, raw=raw)

    outcome = controller.execute_extraction(extraction(), FakeSession(action))
    assert outcome.kind == "executed"
    assert outcome.finding_codes == ("runner_disrupted",)
    assert not outcome.halt
    assert outcome.judge_result is None
    assert outcome.verification is not None
    assert outcome.verification.outcome == AcceptanceOutcome.FAIL


def test_payload_and_valid_pass() -> None:
    session = FakeSession()
    outcome = controller.execute_extraction(extraction(), session)
    assert len(session.calls) == 1
    envelope = session.calls[0]
    payload = cast(dict[str, Any], envelope.payload)
    controller._assert_no_forbidden_keys(envelope.payload)
    assert set(payload) == {
        "payload_type",
        "payload_version",
        "benchmark_id",
        "revision",
        "run_nonce",
        "runner_sha256",
        "cases_sha256",
        "limits",
        "candidate_source",
        "cases",
    }
    assert payload["payload_type"] == "b1_runner_payload"
    assert payload["payload_version"] == 1
    assert payload["benchmark_id"] == "b1"
    assert payload["revision"] == 1
    assert re.fullmatch("[0-9a-f]{32}", payload["run_nonce"])
    assert payload["run_nonce"] != envelope.run_id
    assert payload["limits"] == b1_runner_source.LIMITS
    assert payload["runner_sha256"] == controller.RUNNER_SHA256
    assert envelope.program == b1_runner_source.RUNNER_SOURCE
    _, cases, _ = b1_judge.load_hidden_assets()
    assert [row["case_id"] for row in payload["cases"]] == [
        row["case_id"] for row in cast(list[dict[str, Any]], cases["cases"])
    ]
    assert all(set(row) == {"case_id", "call_form", "args"} for row in payload["cases"])
    assert payload["cases_sha256"] == jsonio.sha256_hex(
        (b1_judge.ASSET_DIR / "acceptance_cases.json").read_bytes()
    )
    assert outcome.envelope_sha256 == result(envelope).envelope_sha256
    assert outcome.kind == "executed"
    assert outcome.d6_class == "valid_v2"
    assert not outcome.halt
    assert not outcome.finding_codes
    assert outcome.elapsed_s >= 0
    verification = outcome.verification
    assert verification is not None
    assert verification.outcome == AcceptanceOutcome.PASS
    assert (
        verification.total,
        verification.passed,
        verification.failed,
        verification.unexecuted,
    ) == (142, 142, 0, 0)
    assert verification.evidence is not None
    encoded = jsonio.dumps_canonical(outcome.b1_judge_report)
    assert verification.evidence.sha256 == jsonio.sha256_hex(encoded)
    assert verification.evidence.size_bytes == len(encoded)
    assert jsonio.dumps_canonical(jsonio.loads_strict(encoded)) == encoded
    controller._assert_no_forbidden_keys(outcome.b1_judge_report)
    assert b"candidate_source" not in encoded
    assert b'"pass\\n"' not in encoded
    assert b"float_hex" not in encoded
    assert b"args" not in encoded
    assert b"tol_ulps" not in encoded
    assert all(
        set(row) == {"case_id", "class", "verdict", "reason", "d"}
        for row in cast(list[dict[str, Any]], outcome.b1_judge_report["per_case"])
    )
    classes = {
        row["case_id"]: row["case_class"]
        for row in cast(list[dict[str, Any]], cases["cases"])
    }
    assert all(
        row["class"] == classes[row["case_id"]]
        for row in cast(list[dict[str, Any]], outcome.b1_judge_report["per_case"])
    )
    attribute = "halt"
    with pytest.raises(FrozenInstanceError):
        setattr(outcome, attribute, True)
    again = controller.execute_extraction(extraction(), session)
    assert again.run_nonce != outcome.run_nonce


def failing_result(envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
    record = passing_record(envelope)
    record["outcomes"][0] = {
        "case_id": record["outcomes"][0]["case_id"],
        "kind": "timeout",
        "phase": "call",
    }
    return result(envelope, raw=jsonio.dumps_canonical(record))


def test_valid_fail() -> None:
    outcome = controller.execute_extraction(extraction(), FakeSession(failing_result))
    assert outcome.d6_class == "valid_v2"
    assert outcome.judge_result is not None
    assert outcome.judge_result.counts.failed == 1
    assert outcome.verification is not None
    assert outcome.verification.outcome == AcceptanceOutcome.FAIL
    assert not outcome.verification.blocking_defects


@pytest.mark.parametrize(
    ("source", "review", "violation"),
    [
        ("import numpy", False, True),
        ("import importlib", True, False),
        ("import os\nos.write", True, False),
        ("pass", False, False),
    ],
)
def test_r9_and_review(source: str, review: bool, violation: bool) -> None:
    outcome = controller.execute_extraction(extraction(source), FakeSession())
    assert outcome.review_required is review
    assert outcome.b1_judge_report["review_required"] is review
    assert outcome.judge_result is not None
    assert outcome.judge_result.outcome == "PASS"
    assert outcome.verification is not None
    assert outcome.verification.outcome == (
        AcceptanceOutcome.FAIL if violation else AcceptanceOutcome.PASS
    )
    assert [finding.code for finding in outcome.verification.policy_violations] == (
        ["r9_non_stdlib_import"] if violation else []
    )


def test_manifest_checked_after_run(tmp_path: Path) -> None:
    root = tmp_path / "assets"
    shutil.copytree(b1_judge.ASSET_DIR, root)

    def action(envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
        returned = result(envelope)
        path = root / "manifest.json"
        path.write_bytes(path.read_bytes() + b" ")
        return returned

    outcome = controller.execute_extraction(
        extraction(), FakeSession(action), asset_dir=root
    )
    assert outcome.finding_codes == ("asset_integrity",)
    assert outcome.halt
    assert outcome.judge_result is None


def test_trusted_runner_end_to_end(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(b1_runner_source, "harden", lambda: None)
    monkeypatch.setattr(b1_runner_source, "ignore_signals", lambda: None)
    trusted_source = (FIXTURES / "correct.txt").read_text()

    def action(envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
        payload = cast(dict[str, Any], envelope.payload)
        assert payload["candidate_source"] == trusted_source + "\n"
        assert payload["limits"] == b1_runner_source.LIMITS
        raw = b1_runner_source.run(
            payload, cwd=str(tmp_path), signal_setup=lambda: None
        )
        return result(envelope, raw=raw)

    outcome = controller.execute_extraction(
        extraction(trusted_source), FakeSession(action)
    )
    assert outcome.d6_class == "valid_v2"
    assert outcome.judge_result is not None
    assert outcome.judge_result.counts.total == 142
    # `correct.txt` is the existing synthetic identity, not Algorithm A. This
    # integration checks a genuine end-to-end FAIL, not reference correctness.
    assert outcome.judge_result.counts.failed > 0
    assert outcome.verification is not None
    assert outcome.verification.outcome == AcceptanceOutcome.FAIL


@pytest.mark.parametrize("passed", [True, False])
def test_g5_report(monkeypatch: pytest.MonkeyPatch, passed: bool) -> None:
    monkeypatch.setattr(controller, "G5_RECORDED", frozenset())
    recorded = controller.G5_RECORDED
    session = FakeSession(None if passed else failing_result)
    report = controller.run_g5("pass", session)
    assert len(session.calls) == 1
    assert report.passed is passed
    assert report.counts.passed == (142 if passed else 141)
    assert report.counts.failed == (0 if passed else 1)
    assert report.image_id == sandbox.IMAGE_ID
    assert report.runner_sha256 == controller.RUNNER_SHA256
    assert report.host_platform == platform.platform()
    assert report.host_machine == platform.machine()
    assert report.host_python_version == sys.version
    assert len(report.elapsed_ms) == (142 if passed else 141)
    assert report.elapsed_ms_min == 0
    assert report.elapsed_ms_median == 2.0
    assert report.elapsed_ms_max == 4
    assert recorded == controller.G5_RECORDED


def test_g5_requires_valid_record() -> None:
    report = controller.run_g5(
        "pass", FakeSession(lambda envelope: result(envelope, raw=b"{}"))
    )
    assert not report.passed
    assert report.counts.unexecuted == 142
    assert report.elapsed_ms == ()
    assert report.elapsed_ms_min is None
    assert report.elapsed_ms_median is None
    assert report.elapsed_ms_max is None


def test_defence_in_depth() -> None:
    controller._assert_no_forbidden_keys({"safe": [{"value": 1}]})
    with pytest.raises(AssertionError):
        controller._assert_no_forbidden_keys({"safe": [{"EXPECTED": 1}]})
