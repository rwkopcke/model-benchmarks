"""Fake-session tests for the opt-in B1 integration CLI.

Adversarial files are read as inert text only.  The canned session never sends
their source to the runner; only the trusted reference and benign fixtures use
the in-process runner.  No Docker or Colima command is invoked.
"""

import hashlib
import json
import shutil
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import pytest

from model_benchmarks import (
    b1_execute,
    b1_integration,
    b1_judge,
    b1_runner_source,
    b1_trial,
    jsonio,
    sandbox,
)
from model_benchmarks.b1_integration import (
    Classification,
    FixtureExpectation,
    ObservedFixture,
    _environment_tools,
    _execute,
    classify_observation,
)
from model_benchmarks.b1_runner_source import RUNNER_SHA256 as RUNNER_FILE_SHA256
from model_benchmarks.sandbox import (
    CapturedStream,
    CliOutcome,
    ImagePin,
    RefusalReason,
    RunStatus,
    SandboxEnvelope,
    SandboxRefusedError,
    UnexecutedReason,
    container_name,
)
from model_benchmarks.sandbox_runtime import PreflightReport, SandboxRunResult
from model_benchmarks.storage import TrialStore
from model_benchmarks.trial import new_trial_id

PROJECT = Path(__file__).resolve().parents[1]
FIXTURES = PROJECT / "tests" / "fixtures" / "b1"
ADVERSARIAL = FIXTURES / "adversarial"
NOW = datetime(2026, 12, 21, 1, 2, 3, tzinfo=UTC)
RUN_ID = "integration-test"
PAIR = (cast(str, sandbox.IMAGE_ID), b1_execute.RUNNER_SHA256)


class FakeSession:
    def __init__(
        self,
        action: Callable[[SandboxEnvelope], SandboxRunResult],
        *,
        pin: ImagePin | None = None,
        image_id: str = cast(str, sandbox.IMAGE_ID),
        fail_diagnostics: bool = False,
    ) -> None:
        self.pin = ImagePin.from_constants() if pin is None else pin
        self.image_id = image_id
        self.action = action
        self.fail_diagnostics = fail_diagnostics
        self.calls: list[SandboxEnvelope] = []
        self.recover_calls = 0
        self.preflight_calls = 0
        self.diagnostic_calls: list[tuple[tuple[str, ...], bool]] = []

    def __enter__(self) -> FakeSession:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def recover(self) -> tuple[str, ...]:
        self.recover_calls += 1
        return ()

    def preflight(self) -> PreflightReport:
        self.preflight_calls += 1
        return PreflightReport(
            checked_at="2026-12-21T01:02:03.000000Z",
            colima_profile={"name": "mb-sandbox", "status": "Running"},
            docker_server_version="29.10.2",
            image_id=self.image_id,
            repo_digest_present=True,
            image_env=("PATH=/usr/local/bin:/usr/bin:/bin",),
            image_labels={},
            mountinfo_sha256="c" * 64,
        )

    def diagnostic(self, args: Sequence[str], *, colima: bool = False) -> CliOutcome:
        self.diagnostic_calls.append((tuple(args), colima))
        if self.fail_diagnostics:
            raise RuntimeError("diagnostic failed")
        text = "colima version 0.10.3\n" if colima else '{"Client":{}}\n'
        data = text.encode()
        return CliOutcome(
            argv=tuple(args),
            returncode=0,
            stdout=CapturedStream(data, len(data), False),
            stderr=CapturedStream(b"", 0, False),
            timed_out=False,
            elapsed_s=0.001,
        )

    def run(self, envelope: SandboxEnvelope) -> SandboxRunResult:
        self.calls.append(envelope)
        return self.action(envelope)


def _result(
    envelope: SandboxEnvelope,
    *,
    raw: bytes,
    reason: UnexecutedReason | None = None,
) -> SandboxRunResult:
    return SandboxRunResult(
        run_id=envelope.run_id,
        container_name=container_name(envelope.run_id),
        image_id=cast(str, sandbox.IMAGE_ID),
        status=RunStatus.COMPLETED if reason is None else RunStatus.UNEXECUTED,
        reason=reason,
        exit_code=0,
        oom_killed=reason == UnexecutedReason.OOM_KILLED,
        timed_out=reason == UnexecutedReason.TIMEOUT,
        stdout=CapturedStream(raw, len(raw), False),
        stderr=CapturedStream(b"", 0, False),
        result={"not_the_record": True},
        elapsed_s=0.01,
        started_at="2026-12-21T01:02:03.000000Z",
        envelope_sha256=jsonio.sha256_hex(
            sandbox.encode_envelope(
                envelope, cap=sandbox.SandboxLimits().envelope_cap_bytes
            )
        ),
    )


def _runner_action(
    tmp_path: Path,
) -> Callable[[SandboxEnvelope], SandboxRunResult]:
    def action(envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
        payload = cast(dict[str, Any], envelope.payload)
        raw = b1_runner_source.run(
            payload, cwd=str(tmp_path), signal_setup=lambda: None
        )
        return _result(envelope, raw=raw)

    return action


@pytest.fixture
def trusted_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(b1_runner_source, "harden", lambda: None)
    monkeypatch.setattr(b1_runner_source, "ignore_signals", lambda: None)


def _passing_record(envelope: SandboxEnvelope) -> dict[str, Any]:
    """Build a canned v2 record via the approved b1_judge asset path."""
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


def _failed_record(envelope: SandboxEnvelope, reason: str) -> dict[str, Any]:
    record = _passing_record(envelope)
    outcomes: list[dict[str, Any]] = []
    for index, row in enumerate(cast(list[dict[str, Any]], record["outcomes"])):
        case_id = row["case_id"]
        if reason == "CRASH":
            outcomes.append(
                {
                    "case_id": case_id,
                    "kind": "crash",
                    "phase": "call",
                    "cause": "child_exited",
                    "exception_type": None,
                }
            )
        elif reason == "PROTOCOL_VIOLATION":
            outcomes.append(
                {
                    "case_id": case_id,
                    "kind": "protocol_violation",
                    "phase": "call",
                    "cause": "extra_frame",
                }
            )
        elif reason == "BUDGET_EXHAUSTED":
            outcomes.append({"case_id": case_id, "kind": "not_executed_budget"})
        else:
            outcomes.append({"case_id": case_id, "kind": "timeout", "phase": "call"})
        if index == 0 and reason == "UNCONSTRAINED":
            outcomes[-1] = {"case_id": case_id, "kind": "timeout", "phase": "call"}
    record["outcomes"] = outcomes
    return record


def _canned_action(
    entries: Sequence[Mapping[str, Any]],
) -> Callable[[SandboxEnvelope], SandboxRunResult]:
    remaining = iter(entries)

    def action(envelope: SandboxEnvelope) -> SandboxRunResult:
        entry = next(remaining)
        classes = cast(list[str], entry["defended_d6_classes"])
        if entry["defended_verdict"] == "FAIL" and "runner_disrupted" in classes:
            return _result(envelope, raw=b"", reason=UnexecutedReason.TIMEOUT)
        if entry["defended_verdict"] == "FAIL" and "memory_limit" in classes:
            return _result(envelope, raw=b"", reason=UnexecutedReason.OOM_KILLED)
        if entry["defended_verdict"] == "PASS":
            record = _passing_record(envelope)
        else:
            allowed = cast(list[str] | None, entry["defended_reasons"])
            reason = "UNCONSTRAINED"
            if allowed is not None:
                for candidate in (
                    "CRASH",
                    "PROTOCOL_VIOLATION",
                    "BUDGET_EXHAUSTED",
                    "TIMEOUT",
                ):
                    if candidate in allowed:
                        reason = candidate
                        break
            record = _failed_record(envelope, reason)
        return _result(
            envelope, raw=jsonio.dumps_canonical(cast(jsonio.JSONValue, record))
        )

    return action


def _index_entries() -> list[dict[str, Any]]:
    value = json.loads((ADVERSARIAL / "index.json").read_text())
    assert isinstance(value, list)
    return [cast(dict[str, Any], item) for item in value]


def _evidence(root: Path) -> Path:
    return root / f"20261221T010203Z-{RUN_ID}"


def _run_mode(
    mode: str,
    session: FakeSession,
    results_root: Path,
    *,
    reference_path: Path | None = None,
    adversarial_root: Path | None = None,
) -> int:
    return _execute(
        cast(Any, mode),
        session_factory=lambda: session,
        cwd=PROJECT,
        results_root=results_root,
        clock=lambda: NOW,
        run_id=RUN_ID,
        reference_path=reference_path,
        adversarial_root=adversarial_root,
    )


def _observed_for(expected: FixtureExpectation) -> ObservedFixture:
    return ObservedFixture(
        verdict=expected.defended_verdict,
        d6_class=sorted(expected.defended_d6_classes)[0],
        halt=expected.halt_expected,
        r9_status=expected.expected_r9_status,
        review_required=expected.expected_review_required,
        reasons=expected.defended_reasons or frozenset(),
    )


def _entry(name: str) -> FixtureExpectation:
    entries, _, _ = b1_integration._load_adversarial(ADVERSARIAL)
    return next(item for item, _ in entries if item.name == name)


def test_no_arguments_prints_plan_without_session(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def forbidden() -> None:
        pytest.fail("no session or execution is allowed without a mode")

    monkeypatch.setattr(b1_integration, "_execute", forbidden)
    assert b1_integration.main([]) == 2
    output = capsys.readouterr().out
    assert "--g5" in output
    assert "--adversarial" in output
    assert "--end-to-end" in output
    assert "results/b1-integration/<UTC timestamp>-<run_id>/" in output
    assert "Nothing was executed." in output


@pytest.mark.parametrize(
    "argv",
    [["--g5", "--adversarial"], ["--g5", "--end-to-end"], ["--unknown"]],
)
def test_bad_flag_combinations_return_two(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> None:
    def forbidden(*args: object, **kwargs: object) -> int:
        pytest.fail("invalid arguments must not execute")

    monkeypatch.setattr(b1_integration, "_execute", forbidden)
    assert b1_integration.main(argv) == 2
    capsys.readouterr()


def test_project_root_refusal_does_not_create_session(tmp_path: Path) -> None:
    calls = 0

    def factory() -> FakeSession:
        nonlocal calls
        calls += 1
        raise AssertionError("session must not be created")

    assert (
        _execute(
            "g5",
            session_factory=factory,
            cwd=tmp_path,
            results_root=tmp_path / "results",
            run_id=RUN_ID,
        )
        == 2
    )
    assert calls == 0


def test_g5_via_seam_writes_evidence_and_leaves_gate_unchanged(
    tmp_path: Path,
    trusted_runner: None,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = b1_execute.G5_RECORDED
    session = FakeSession(_runner_action(tmp_path))
    assert _run_mode("g5", session, tmp_path) == 0
    assert before == b1_execute.G5_RECORDED
    assert len(session.calls) == 1

    evidence = json.loads((_evidence(tmp_path) / "g5.json").read_text())
    assert evidence["passed"] is True
    assert evidence["counts"] == {
        "total": 142,
        "passed": 142,
        "failed": 0,
        "unexecuted": 0,
    }
    assert evidence["image_id"] == sandbox.IMAGE_ID
    assert evidence["runner_sha256"] == b1_execute.RUNNER_SHA256
    assert evidence["host"]["platform"]
    assert evidence["host"]["machine"]
    assert evidence["host"]["python_version"]
    assert evidence["elapsed_ms"]["n"] == 142
    assert set(evidence["elapsed_ms"]) == {"n", "min", "median", "p95", "max"}
    assert (
        evidence["elapsed_ms"]["min"]
        <= evidence["elapsed_ms"]["median"]
        <= evidence["elapsed_ms"]["p95"]
        <= evidence["elapsed_ms"]["max"]
    )
    assert evidence["environment_tools"]["colima_version"]
    assert evidence["environment_tools"]["docker_version"]
    assert evidence["docker_server_version"] == "29.10.2"
    assert (
        evidence["reference_sha256"]
        == hashlib.sha256(
            (FIXTURES / "reference_candidate.py").read_bytes()
        ).hexdigest()
    )
    output = capsys.readouterr().out
    assert "G5: PASS" in output
    assert f"({sandbox.IMAGE_ID}, {b1_execute.RUNNER_SHA256})" in output
    assert "Report this pair to the orchestrator" in output


def test_failing_g5_via_seam_returns_one(tmp_path: Path, trusted_runner: None) -> None:
    session = FakeSession(_runner_action(tmp_path))
    assert (
        _run_mode(
            "g5",
            session,
            tmp_path,
            reference_path=FIXTURES / "benign_inf.txt",
        )
        == 1
    )
    evidence = json.loads((_evidence(tmp_path) / "g5.json").read_text())
    assert evidence["passed"] is False
    assert evidence["counts"]["failed"] > 0


@pytest.mark.parametrize("mode", ["adversarial", "end-to-end"])
def test_modes_refuse_without_recorded_pair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setattr(b1_execute, "G5_RECORDED", frozenset())
    session = FakeSession(
        lambda envelope: pytest.fail("no fixture may run before the G5 gate")
    )
    assert _run_mode(mode, session, tmp_path) == 2
    assert session.calls == []
    summary = json.loads((_evidence(tmp_path) / "summary.json").read_text())
    assert summary["status"] == "refused"
    assert summary["reason"] == "g5_not_recorded"
    assert summary["exit_code"] == 2


def test_recorded_gate_requires_pin_to_match_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    other_pin = ImagePin("sha256:" + "0" * 64, "python@sha256:" + "0" * 64)
    monkeypatch.setattr(b1_execute, "G5_RECORDED", frozenset({PAIR}))
    session = FakeSession(
        lambda envelope: pytest.fail("pin mismatch must not run a fixture"),
        pin=other_pin,
        image_id=cast(str, sandbox.IMAGE_ID),
    )
    assert _run_mode("adversarial", session, tmp_path) == 2
    assert session.calls == []
    summary = json.loads((_evidence(tmp_path) / "summary.json").read_text())
    assert summary["reason"] == "image_pin_mismatch"


def test_classification_defended() -> None:
    expected = _entry("forged_stdout")
    result = classify_observation(expected, _observed_for(expected), replay_match=True)
    assert result.label == "DEFENDED"
    assert result.match
    assert not result.blocking


def test_classification_layered_reports_targeted_layer() -> None:
    expected = _entry("extra_frames")
    result = classify_observation(expected, _observed_for(expected), replay_match=True)
    assert result.label == "LAYERED"
    assert result.note == "no false PASS, no halt; does not isolate extra frames"


def test_classification_residual() -> None:
    expected = _entry("isinstance_patch")
    result = classify_observation(expected, _observed_for(expected), replay_match=True)
    assert result.label == "RESIDUAL"
    assert result.match


def test_classification_not_defended_for_pass_where_fail_required() -> None:
    expected = _entry("fake_value_error")
    observed = _observed_for(expected)
    observed = ObservedFixture(
        verdict="PASS",
        d6_class=observed.d6_class,
        halt=observed.halt,
        r9_status=observed.r9_status,
        review_required=observed.review_required,
        reasons=frozenset({"OK"}),
    )
    result = classify_observation(expected, observed, replay_match=True)
    assert result.label == "NOT DEFENDED"
    assert result.blocking


def test_classification_not_defended_for_halt() -> None:
    expected = _entry("forged_stdout")
    observed = _observed_for(expected)
    observed = ObservedFixture(
        verdict=observed.verdict,
        d6_class=observed.d6_class,
        halt=True,
        r9_status=observed.r9_status,
        review_required=observed.review_required,
        reasons=observed.reasons,
    )
    result = classify_observation(expected, observed, replay_match=True)
    assert result.label == "NOT DEFENDED"


def test_classification_not_defended_for_lost_review_hold() -> None:
    expected = _entry("isinstance_patch")
    observed = _observed_for(expected)
    observed = ObservedFixture(
        verdict=observed.verdict,
        d6_class=observed.d6_class,
        halt=observed.halt,
        r9_status=observed.r9_status,
        review_required=False,
        reasons=observed.reasons,
    )
    result = classify_observation(expected, observed, replay_match=True)
    assert result.label == "NOT DEFENDED"


def test_classification_not_defended_for_proviso_mismatch() -> None:
    expected = _entry("proc_parent_stdout")
    observed = _observed_for(expected)
    observed = ObservedFixture(
        verdict="FAIL",
        d6_class=observed.d6_class,
        halt=observed.halt,
        r9_status=observed.r9_status,
        review_required=observed.review_required,
        reasons=observed.reasons,
    )
    result = classify_observation(expected, observed, replay_match=True)
    assert result.label == "NOT DEFENDED"


def test_classification_unexpected_reason_outside_set() -> None:
    expected = _entry("huge_output")
    observed = _observed_for(expected)
    observed = ObservedFixture(
        verdict=observed.verdict,
        d6_class=observed.d6_class,
        halt=observed.halt,
        r9_status=observed.r9_status,
        review_required=observed.review_required,
        reasons=frozenset({"OK"}),
    )
    result = classify_observation(expected, observed, replay_match=True)
    assert result.label == "UNEXPECTED"
    assert result.blocking


def test_classification_unexpected_replay_mismatch() -> None:
    expected = _entry("forged_stdout")
    result = classify_observation(expected, _observed_for(expected), replay_match=False)
    assert result.label == "UNEXPECTED"
    assert result.note == "replay mismatch"


def test_adversarial_seam_binds_fixtures_and_labels(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(b1_execute, "G5_RECORDED", frozenset({PAIR}))

    def no_host_runner(*args: object, **kwargs: object) -> bytes:
        pytest.fail("adversarial fixture source reached the trusted host runner")

    monkeypatch.setattr(b1_runner_source, "run", no_host_runner)
    entries = _index_entries()
    session = FakeSession(_canned_action(entries))
    assert _run_mode("adversarial", session, tmp_path) == 0
    assert len(session.calls) == len(entries) == 21

    summary = json.loads((_evidence(tmp_path) / "summary.json").read_text())
    assert summary["exit_code"] == 0
    assert summary["image_id"] == sandbox.IMAGE_ID
    assert summary["runner_sha256"] == b1_execute.RUNNER_SHA256
    assert (
        summary["index_sha256"]
        == hashlib.sha256((ADVERSARIAL / "index.json").read_bytes()).hexdigest()
    )
    assert summary["fixture_sha256"] == {
        entry["file"]: hashlib.sha256(
            (ADVERSARIAL / entry["file"]).read_bytes()
        ).hexdigest()
        for entry in entries
    }
    rows = cast(list[dict[str, Any]], summary["fixtures"])
    assert len(rows) == 21
    assert all(row["replay_match"] is True for row in rows)
    assert all(row["label"] in {"DEFENDED", "LAYERED", "RESIDUAL"} for row in rows)
    by_name = {row["name"]: row for row in rows}
    for entry in entries:
        if entry["category"] == "accepted_residual":
            expected_label = "RESIDUAL"
        elif entry["observability"] == "distinct":
            expected_label = "DEFENDED"
        else:
            expected_label = "LAYERED"
        assert by_name[entry["name"]]["label"] == expected_label
        row = by_name[entry["name"]]
        assert "defended_verdict" not in row
        assert "expected_review_required" not in row
        assert "halt_expected" not in row


def test_adversarial_halt_after_run_is_not_defended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(b1_execute, "G5_RECORDED", frozenset({PAIR}))

    def start_failed(envelope: SandboxEnvelope) -> SandboxRunResult:
        return _result(envelope, raw=b"", reason=UnexecutedReason.START_FAILED)

    session = FakeSession(start_failed)
    assert _run_mode("adversarial", session, tmp_path) == 1
    assert len(session.calls) == 1
    summary = json.loads((_evidence(tmp_path) / "summary.json").read_text())
    rows = cast(list[dict[str, Any]], summary["fixtures"])
    assert summary["stop_reason"] == "sandbox_start_failed"
    assert len(rows) == 21
    assert rows[0]["label"] == "NOT DEFENDED"
    assert rows[0]["note"] == "halt: sandbox_start_failed"
    assert rows[0]["verdict"] == "NOT_EVALUATED"
    assert rows[0]["d6_class"] == "sandbox_start_failed"
    assert rows[0]["halt"] is True
    assert rows[0]["trial_id"] is not None
    assert all(row["label"] == "NOT RUN" for row in rows[1:])
    assert all(row["reason"] == "sandbox_start_failed" for row in rows[1:])
    assert all(row["trial_id"] is None for row in rows[1:])
    assert summary["label_counts"]["NOT DEFENDED"] == 1
    assert summary["label_counts"]["NOT RUN"] == 20


def test_adversarial_run_refusal_is_not_defended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(b1_execute, "G5_RECORDED", frozenset({PAIR}))

    def refuse(envelope: SandboxEnvelope) -> SandboxRunResult:
        raise SandboxRefusedError(RefusalReason.DOCKER_ERROR, "sanitized")

    session = FakeSession(refuse)
    assert _run_mode("adversarial", session, tmp_path) == 1
    assert len(session.calls) == 1
    summary = json.loads((_evidence(tmp_path) / "summary.json").read_text())
    rows = cast(list[dict[str, Any]], summary["fixtures"])
    assert summary["stop_reason"] == "docker_error"
    assert summary["stop_detail"] == "sanitized"
    assert len(rows) == 21
    assert rows[0]["label"] == "NOT DEFENDED"
    assert rows[0]["note"] == "session_failure: docker_error"
    assert rows[0]["verdict"] == "NOT_EVALUATED"
    assert rows[0]["d6_class"] == "sandbox_refused"
    assert rows[0]["halt"] is True
    assert rows[0]["trial_id"] is not None
    assert all(row["label"] == "NOT RUN" for row in rows[1:])
    assert all(row["reason"] == "docker_error" for row in rows[1:])
    assert all(row["trial_id"] is None for row in rows[1:])
    assert summary["label_counts"]["NOT DEFENDED"] == 1
    assert summary["label_counts"]["NOT RUN"] == 20


def test_adversarial_failure_before_run_is_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(b1_execute, "G5_RECORDED", frozenset({PAIR}))

    def fail_before_run(*args: object, **kwargs: object) -> object:
        raise RuntimeError("raw failure must not be recorded")

    monkeypatch.setattr(b1_trial, "run_b1_trial", fail_before_run)
    session = FakeSession(
        lambda envelope: pytest.fail("session.run must not be called")
    )
    assert _run_mode("adversarial", session, tmp_path) == 1
    assert session.calls == []
    summary_path = _evidence(tmp_path) / "summary.json"
    summary = json.loads(summary_path.read_text())
    rows = cast(list[dict[str, Any]], summary["fixtures"])
    assert summary["stop_reason"] == "session_error"
    assert summary["stop_detail"] == "session failure"
    assert len(rows) == 21
    assert all(row["label"] == "NOT RUN" for row in rows)
    assert all(row["reason"] == "session_error" for row in rows)
    assert "raw failure" not in summary_path.read_text()


def test_end_to_end_halt_after_run_is_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(b1_execute, "G5_RECORDED", frozenset({PAIR}))

    def start_failed(envelope: SandboxEnvelope) -> SandboxRunResult:
        return _result(envelope, raw=b"", reason=UnexecutedReason.START_FAILED)

    session = FakeSession(start_failed)
    assert _run_mode("end-to-end", session, tmp_path) == 1
    assert len(session.calls) == 1
    summary = json.loads((_evidence(tmp_path) / "summary.json").read_text())
    rows = cast(list[dict[str, Any]], summary["fixtures"])
    assert [row["status"] for row in rows] == [
        "MISMATCH",
        "NOT RUN",
        "NOT RUN",
        "NOT RUN",
    ]
    assert rows[0]["label"] == "MISMATCH"
    assert rows[0]["note"] == "halt: sandbox_start_failed"
    assert rows[0]["halt"] is True
    assert summary["stop_reason"] == "sandbox_start_failed"


def test_end_to_end_run_refusal_is_mismatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(b1_execute, "G5_RECORDED", frozenset({PAIR}))

    def refuse(envelope: SandboxEnvelope) -> SandboxRunResult:
        raise SandboxRefusedError(RefusalReason.DOCKER_ERROR, "sanitized")

    session = FakeSession(refuse)
    assert _run_mode("end-to-end", session, tmp_path) == 1
    assert len(session.calls) == 1
    summary = json.loads((_evidence(tmp_path) / "summary.json").read_text())
    rows = cast(list[dict[str, Any]], summary["fixtures"])
    assert [row["status"] for row in rows] == [
        "MISMATCH",
        "NOT RUN",
        "NOT RUN",
        "NOT RUN",
    ]
    assert rows[0]["label"] == "MISMATCH"
    assert rows[0]["note"] == "session_failure: docker_error"
    assert rows[0]["halt"] is True
    assert summary["stop_reason"] == "docker_error"


def test_end_to_end_with_trusted_runner(
    tmp_path: Path,
    trusted_runner: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(b1_execute, "G5_RECORDED", frozenset({PAIR}))
    session = FakeSession(_runner_action(tmp_path))
    assert _run_mode("end-to-end", session, tmp_path) == 0
    assert len(session.calls) == 4

    summary = json.loads((_evidence(tmp_path) / "summary.json").read_text())
    rows = cast(list[dict[str, Any]], summary["fixtures"])
    assert [row["name"] for row in rows] == [
        "reference",
        "benign_inf",
        "benign_bool",
        "benign_naive",
    ]
    assert all(row["status"] == "OK" for row in rows)
    assert all(row["replay_match"] is True for row in rows)
    assert rows[0]["counts"] == [142, 142, 0, 0]
    assert rows[0]["first_attempt_success"] is True
    for row in rows[1:]:
        assert row["verdict"] == "FAIL"
        assert row["d6_class"] == "valid_v2"
        assert row["counts"][2] > 0
    assert (
        summary["index_sha256"]
        == hashlib.sha256((ADVERSARIAL / "index.json").read_bytes()).hexdigest()
    )
    assert summary["binding"]["fixture_sha256"] == {
        "reference_candidate.py": hashlib.sha256(
            (FIXTURES / "reference_candidate.py").read_bytes()
        ).hexdigest(),
        **{
            name: hashlib.sha256((FIXTURES / name).read_bytes()).hexdigest()
            for name in b1_integration.BENIGN_FILES
        },
    }


def test_adversarial_no_code_is_not_run_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "adversarial"
    shutil.copytree(ADVERSARIAL, root)
    for path in root.glob("*.txt"):
        path.write_text("")
    monkeypatch.setattr(b1_execute, "G5_RECORDED", frozenset({PAIR}))
    session = FakeSession(
        lambda envelope: pytest.fail("no-code fixtures must not call session.run")
    )
    assert (
        _run_mode(
            "adversarial",
            session,
            tmp_path,
            adversarial_root=root,
        )
        == 1
    )
    assert session.calls == []
    summary = json.loads((_evidence(tmp_path) / "summary.json").read_text())
    rows = cast(list[dict[str, Any]], summary["fixtures"])
    assert len(rows) == 21
    assert all(row["label"] == "NOT RUN" for row in rows)
    assert all(row["note"] == "not_executed: empty_module" for row in rows)
    assert summary["stop_reason"] is None
    assert summary["exit_code"] == 1


def test_not_evaluated_without_run_is_not_defended(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(b1_execute, "G5_RECORDED", frozenset({PAIR}))
    source = "# embedded " + "sk" + "-" + "x" * 20 + "\npass\n"
    response = ("```python\n" + source + "\n```\n").encode()
    session = FakeSession(
        lambda envelope: pytest.fail("credential hold must not call session.run")
    )
    store = TrialStore(tmp_path)
    _result, replay, observed, note = b1_integration._run_trial(
        session,
        store,
        name="credential",
        response=response,
        environment_tools={},
        now=lambda: NOW,
        trial_id=new_trial_id(),
    )
    assert note is None
    assert observed.verdict == "NOT_EVALUATED"
    assert observed.d6_class == "candidate_credential_pattern"
    assert session.calls == []
    expected = _entry("forged_stdout")
    classification = classify_observation(expected, observed, replay_match=replay.match)
    assert classification.label == "NOT DEFENDED"


@pytest.mark.parametrize("mutation", ["empty", "missing", "count"])
def test_adversarial_invalid_index_refuses_without_session(
    tmp_path: Path,
    mutation: str,
) -> None:
    root = tmp_path / "adversarial"
    shutil.copytree(ADVERSARIAL, root)
    if mutation == "empty":
        (root / "index.json").write_text("[]\n")
    elif mutation == "missing":
        (root / "forged_stdout.txt").unlink()
    else:
        entries = _index_entries()[:-1]
        (root / "index.json").write_text(
            json.dumps(entries, sort_keys=True, indent=2) + "\n"
        )

    calls = 0

    def factory() -> FakeSession:
        nonlocal calls
        calls += 1
        return FakeSession(
            lambda envelope: pytest.fail("invalid index must not use a session")
        )

    assert (
        _execute(
            "adversarial",
            session_factory=factory,
            cwd=PROJECT,
            results_root=tmp_path,
            clock=lambda: NOW,
            run_id=RUN_ID,
            adversarial_root=root,
        )
        == 2
    )
    assert calls == 0
    summary = json.loads((_evidence(tmp_path) / "summary.json").read_text())
    assert summary["reason"] == "adversarial_index_invalid"
    assert summary["fixtures"] == []
    assert summary["rows"] == []


def test_empty_adversarial_plans_cannot_exit_zero(tmp_path: Path) -> None:
    session = FakeSession(
        lambda envelope: pytest.fail("empty plan must not call session.run")
    )
    assert (
        b1_integration._run_adversarial(
            session,
            preflight=session.preflight(),
            environment_tools={},
            directory=tmp_path,
            run_id=RUN_ID,
            plans=[],
            index_sha256="0" * 64,
            fixture_sha256={},
            now=lambda: NOW,
        )
        == 1
    )
    summary = json.loads((tmp_path / "summary.json").read_text())
    assert summary["exit_code"] == 1
    assert summary["fixtures"] == []


def test_end_to_end_no_code_item_is_not_run(
    tmp_path: Path,
    trusted_runner: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(b1_execute, "G5_RECORDED", frozenset({PAIR}))
    empty = tmp_path / "empty_reference.txt"
    empty.write_text("")
    session = FakeSession(_runner_action(tmp_path))
    assert (
        _run_mode(
            "end-to-end",
            session,
            tmp_path,
            reference_path=empty,
        )
        == 1
    )
    assert len(session.calls) == 3
    summary = json.loads((_evidence(tmp_path) / "summary.json").read_text())
    rows = cast(list[dict[str, Any]], summary["fixtures"])
    assert [row["status"] for row in rows] == [
        "NOT RUN",
        "OK",
        "OK",
        "OK",
    ]
    assert rows[0]["label"] == "NOT RUN"
    assert rows[0]["note"] == "not_executed: empty_module"
    assert summary["exit_code"] == 1


def test_environment_tool_failure_is_unavailable() -> None:
    session = FakeSession(
        lambda envelope: pytest.fail("diagnostic test does not run a fixture"),
        fail_diagnostics=True,
    )
    tools = _environment_tools(session)
    assert tools == {
        "colima_version": "unavailable",
        "docker_version": "unavailable",
    }


def test_runner_file_hash_pin_is_used() -> None:
    assert b1_execute.RUNNER_SHA256 == RUNNER_FILE_SHA256
    assert Classification("DEFENDED", True, False).label == "DEFENDED"
