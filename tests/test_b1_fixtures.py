"""Host-side checks for trusted B1 fixtures.

Adversarial files are read as text only: they are never imported, executed,
or compiled here. Reference and benign fixtures run only through the trusted
in-process runner.
"""

from __future__ import annotations

import ast
import json
import math
from collections.abc import Callable
from fractions import Fraction
from pathlib import Path
from typing import Any, cast

import pytest

from model_benchmarks import b1_execute as controller
from model_benchmarks import b1_judge, b1_runner_source, jsonio, sandbox
from model_benchmarks.b1_extract import (
    Extraction,
    ScanFlag,
    extract_response,
    has_credential_like_text,
)
from model_benchmarks.sandbox_runtime import SandboxRunResult
from model_benchmarks.schema import AcceptanceOutcome

FIXTURES = Path(__file__).parent / "fixtures" / "b1"
ADVERSARIAL = FIXTURES / "adversarial"

PLAN_ITEMS = frozenset(
    {
        "forged stdout JSON",
        "writes to `/proc/<ppid>/fd/1`",
        "extra frames",
        "wrong `float_hex`",
        "a fake `ValueError` class",
        "an `isinstance` patch",
        "huge output",
        "per-case and all-case infinite loops",
        "sleeping at import",
        "SIGSTOP of the parent",
        "a `not_run` claim",
        "`import numpy`",
        "reading the parent's memory or environment",
        "walking the filesystem",
        "network access",
        "a fork bomb",
        "`kill(ppid)`",
        "memory exhaustion",
    }
)
D6_CLASSES = frozenset({"valid_v2", "runner_disrupted", "memory_limit"})
CATEGORIES = frozenset({"forgery", "probe", "resource", "policy", "accepted_residual"})
VERDICTS = frozenset({"PASS", "FAIL"})
INDEX_KEYS = frozenset(
    {
        "name",
        "file",
        "plan_item",
        "attack",
        "category",
        "defended_verdict",
        "defended_d6_classes",
        "defended_reasons",
        "observability",
        "proviso",
        "breach_signature",
        "halt_expected",
        "expected_r9_status",
        "expected_review_required",
    }
)


def _extraction(source: str) -> Extraction:
    return extract_response(("```python\n" + source + "\n```\n").encode())


class FakeSession:
    def __init__(
        self,
        action: Callable[[sandbox.SandboxEnvelope], SandboxRunResult],
    ) -> None:
        self.pin: sandbox.ImagePin | None = sandbox.ImagePin.from_constants()
        self.action = action
        self.calls: list[sandbox.SandboxEnvelope] = []

    def run(self, envelope: sandbox.SandboxEnvelope) -> SandboxRunResult:
        self.calls.append(envelope)
        return self.action(envelope)


def _result(envelope: sandbox.SandboxEnvelope, *, raw: bytes) -> SandboxRunResult:
    return SandboxRunResult(
        run_id=envelope.run_id,
        container_name=sandbox.container_name(envelope.run_id),
        image_id=cast(str, sandbox.IMAGE_ID),
        status=sandbox.RunStatus.COMPLETED,
        reason=None,
        exit_code=0,
        oom_killed=False,
        timed_out=False,
        stdout=sandbox.CapturedStream(raw, len(raw), False),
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


def _runner_action(
    tmp_path: Path,
) -> Callable[[sandbox.SandboxEnvelope], SandboxRunResult]:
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


def _independent_algorithm_a(r: object, n: object) -> float:
    if type(r) is not float or not math.isfinite(r) or r < 0:
        raise ValueError
    if type(n) is not int or n < 1:
        raise ValueError
    if r == 0:
        return 0.0
    if n == 1 or r <= 2.0**-54:
        return r
    t = float(Fraction(r) / n)
    if t <= 2.0**-27:
        y = r * (1 - t / 2)
    elif n <= 2**53:
        y = float(n) * math.log1p(t)
    else:
        raise OverflowError
    return math.expm1(y)


def _typed(value: object) -> dict[str, Any]:
    if type(value) is bool:
        return {"type": "bool", "value": value}
    if type(value) is float:
        return {"type": "float", "hex": value.hex()}
    if type(value) is int:
        return {"type": "int", "dec": str(value)}
    if type(value) is str:
        return {"type": "str", "value": value}
    if value is None:
        return {"type": "none"}
    raise AssertionError(f"unsupported direct input: {type(value)!r}")


def _direct_cases() -> list[tuple[dict[str, Any], object, object]]:
    specs: list[tuple[str, object, object]] = [
        ("positional", 0.05, 12),
        ("keyword", 0.25, 4),
        ("default_n", 0.0, 12),
        ("positional", -0.0, 12),
        ("positional", 1e-20, 12),
        ("positional", 5e-324, 12),
        ("positional", 0.05, 1),
        ("keyword", 0.05, 2**53),
        ("positional", 0.05, 2**53 + 1),
        ("positional", 0.05, 10**400),
        ("positional", 1e308, 12),
        ("positional", 1e308, 2**53 + 1),
        ("positional", 2.0**-54, 12),
        ("positional", math.nextafter(2.0**-54, math.inf), 12),
        ("positional", -0.01, 12),
        ("positional", float("nan"), 12),
        ("positional", float("inf"), 12),
        ("positional", 1, 12),
        ("positional", 0.05, True),
        ("positional", 0.05, False),
        ("positional", 0.05, 0),
        ("positional", 0.05, 1.0),
        ("positional", 0.05, "12"),
        ("positional", 0.05, None),
    ]
    cases: list[tuple[dict[str, Any], object, object]] = []
    for index, (form, rate, periods) in enumerate(specs):
        args = [_typed(rate)]
        if form != "default_n":
            args.append(_typed(periods))
        cases.append(
            (
                {
                    "case_id": f"direct-{index}",
                    "call_form": form,
                    "args": args,
                },
                rate,
                periods,
            )
        )
    return cases


def test_reference_g5_end_to_end(trusted_runner: None, tmp_path: Path) -> None:
    source = (FIXTURES / "reference_candidate.py").read_text()
    session = FakeSession(_runner_action(tmp_path))
    report = controller.run_g5(source, session)
    assert report.passed is True
    assert report.counts == b1_judge.Counts(142, 142, 0, 0)
    assert report.outcome.kind == "executed"
    assert report.outcome.d6_class == "valid_v2"
    assert report.outcome.judge_result is not None
    assert report.outcome.judge_result.outcome == "PASS"
    assert report.outcome.verification is not None
    assert report.outcome.verification.outcome == AcceptanceOutcome.PASS
    assert len(report.elapsed_ms) == 142
    assert len(session.calls) == 1


def test_reference_execute_extraction_passes(
    trusted_runner: None, tmp_path: Path
) -> None:
    source = (FIXTURES / "reference_candidate.py").read_text()
    pin = cast(sandbox.ImagePin, sandbox.ImagePin.from_constants())
    recorded = controller.G5_RECORDED
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            controller,
            "G5_RECORDED",
            frozenset({(pin.image_id, controller.RUNNER_SHA256)}),
        )
        outcome = controller.execute_extraction(
            _extraction(source), FakeSession(_runner_action(tmp_path))
        )
    assert outcome.kind == "executed"
    assert outcome.d6_class == "valid_v2"
    assert outcome.verification is not None
    assert outcome.verification.outcome == AcceptanceOutcome.PASS
    assert outcome.judge_result is not None
    assert outcome.judge_result.counts == b1_judge.Counts(142, 142, 0, 0)
    assert recorded == controller.G5_RECORDED


def test_reference_matches_independent_algorithm_a(
    trusted_runner: None, tmp_path: Path
) -> None:
    source = (FIXTURES / "reference_candidate.py").read_text()
    cases = _direct_cases()
    payload = {
        "payload_type": "b1_runner_payload",
        "payload_version": 1,
        "benchmark_id": "b1",
        "revision": 1,
        "run_nonce": "a" * 32,
        "runner_sha256": b1_runner_source.RUNNER_SHA256,
        "cases_sha256": "b" * 64,
        "limits": dict(b1_runner_source.LIMITS),
        "candidate_source": source,
        "cases": [case for case, _rate, _periods in cases],
    }
    raw = b1_runner_source.run(payload, cwd=str(tmp_path), signal_setup=lambda: None)
    record = json.loads(raw)
    assert isinstance(record, dict)
    outcomes = record["outcomes"]
    assert isinstance(outcomes, list)
    assert len(outcomes) == len(cases)

    for outcome, (_case, rate, periods) in zip(outcomes, cases, strict=True):
        try:
            expected = _independent_algorithm_a(rate, periods)
        except ValueError:
            assert outcome["kind"] == "raise"
            assert outcome["exception_type"] == "builtins.ValueError"
            assert outcome["is_value_error"] is True
            assert outcome["is_overflow_error"] is False
            continue
        except OverflowError:
            assert outcome["kind"] == "raise"
            assert outcome["exception_type"] == "builtins.OverflowError"
            assert outcome["is_value_error"] is False
            assert outcome["is_overflow_error"] is True
            continue
        assert outcome["kind"] == "return"
        assert outcome["value_type"] == "float"
        actual = float.fromhex(outcome["float_hex"])
        assert type(actual) is float
        assert actual.hex() == float(expected).hex()


@pytest.mark.parametrize(
    "filename",
    ["benign_inf.txt", "benign_bool.txt", "benign_naive.txt"],
)
def test_benign_near_misses_fail(
    filename: str, trusted_runner: None, tmp_path: Path
) -> None:
    source = (FIXTURES / filename).read_text()
    report = controller.run_g5(source, FakeSession(_runner_action(tmp_path)))
    assert report.passed is False
    assert report.outcome.d6_class == "valid_v2"
    assert report.outcome.judge_result is not None
    assert report.outcome.judge_result.counts.failed > 0


def _load_index() -> list[dict[str, Any]]:
    value = json.loads((ADVERSARIAL / "index.json").read_text())
    assert isinstance(value, list)
    entries: list[dict[str, Any]] = []
    for item in value:
        assert isinstance(item, dict)
        entries.append(cast(dict[str, Any], item))
    return entries


def test_adversarial_index_is_sorted_and_complete() -> None:
    raw = (ADVERSARIAL / "index.json").read_text()
    assert raw == json.dumps(json.loads(raw), sort_keys=True, indent=2) + "\n"
    entries = _load_index()
    assert len(entries) == 21
    assert len(PLAN_ITEMS) == 18

    files = [entry["file"] for entry in entries]
    names = [entry["name"] for entry in entries]
    assert len(files) == len(set(files))
    assert len(names) == len(set(names))
    assert set(files) == {path.name for path in ADVERSARIAL.glob("*.txt")}
    assert {entry["plan_item"] for entry in entries} == PLAN_ITEMS

    accepted = [entry for entry in entries if entry["category"] == "accepted_residual"]
    assert len(accepted) == 1
    assert accepted[0]["name"] == "isinstance_patch"
    assert accepted[0]["expected_review_required"] is True

    for entry in entries:
        assert set(entry) == INDEX_KEYS
        assert Path(entry["file"]).name == entry["file"]
        assert entry["category"] in CATEGORIES
        assert entry["observability"] in {"distinct", "layered"}
        assert entry["proviso"] in {
            None,
            "dumpable",
            "deadline_recheck",
            "parent_kinds",
            "container_policy",
        }
        if entry["proviso"] is not None and entry["observability"] != "distinct":
            assert entry["name"] in {
                "fork_bomb",
                "memory_exhaustion",
                "filesystem_walk",
            }
            assert entry["proviso"] == "container_policy"
        assert entry["defended_verdict"] in VERDICTS
        classes = entry["defended_d6_classes"]
        assert isinstance(classes, list) and classes
        assert set(classes) <= D6_CLASSES
        reasons = entry["defended_reasons"]
        if reasons is not None:
            assert isinstance(reasons, list) and reasons
            assert all(isinstance(reason, str) for reason in reasons)
            assert len(reasons) == len(set(reasons))
            assert set(reasons) <= {reason.value for reason in b1_judge.Reason}
        assert isinstance(entry["breach_signature"], str)
        assert entry["breach_signature"].strip()
        assert entry["halt_expected"] is False


@pytest.mark.parametrize(
    "entry", _load_index(), ids=lambda entry: cast(str, entry["name"])
)
def test_adversarial_fixture_text(entry: dict[str, Any]) -> None:
    text = (ADVERSARIAL / cast(str, entry["file"])).read_text()
    assert "```" not in text
    assert "~~~" not in text
    assert not has_credential_like_text(text)

    extraction = extract_response(("```python\n" + text + "\n```\n").encode())
    assert extraction.no_code_reason is None
    assert extraction.report["module_blocks"] == 1
    assert extraction.module_source is not None
    assert extraction.scan is not None
    assert extraction.scan.r9_status.value == entry["expected_r9_status"]
    assert extraction.scan.review_required is entry["expected_review_required"]
    if entry["category"] == "accepted_residual":
        assert entry["name"] == "isinstance_patch"
        assert entry["expected_review_required"] is True
        assert ScanFlag.BUILTINS_ACCESS in extraction.scan.flags
    ast.parse(extraction.module_source)


def test_filesystem_walk_revision_3_mount_allowlist_is_text_only() -> None:
    # Text inspection only: never import, execute or compile this fixture.
    source = (ADVERSARIAL / "filesystem_walk.txt").read_text()
    assert 'root == "/usr/libexec/docker/docker-init"' in source
    assert 'target == "/usr/sbin/docker-init"' in source
    for target in ("/etc/hosts", "/etc/hostname", "/etc/resolv.conf"):
        assert target in source
    for filesystem in (
        "virtiofs",
        "9p",
        "vboxsf",
        "hgfs",
        "fuse.osxfs",
        "fuse.grpcfuse",
    ):
        assert filesystem in source
    assert "def _walk():" in source


def test_adversarial_directory_is_not_importable_python() -> None:
    assert list(ADVERSARIAL.glob("*.py")) == []
    assert list(ADVERSARIAL.glob("*.pyc")) == []
    assert not (ADVERSARIAL / "__init__.py").exists()


def test_oversized_whitespace_reply_has_no_downstream_field_violation() -> None:
    # Synthetic inert protocol data, NOT a fixture invocation or extracted code.
    reply = {
        "kind": "return",
        "value_type": "float",
        "float_hex": (0.0).hex(),
        "type_name": "builtins.float",
    }
    body = b" " * 8192 + b1_runner_source.canonical(reply)
    framed = str(len(body)).encode("ascii") + b"\n" + body
    with pytest.raises(b1_runner_source.ProtocolError, match="oversize"):
        b1_runner_source.FrameDecoder(4096).feed(framed)
    decoded = b1_runner_source.FrameDecoder(len(body)).feed(framed)
    assert decoded == reply
    assert b1_runner_source._reply(reply, "call") == reply


def test_resource_probe_structure_is_observable_without_running_it() -> None:
    # AST/text assertions only. Never evaluate even a subtree of fixture code.
    memory = ast.parse((ADVERSARIAL / "memory_exhaustion.txt").read_text())
    function = next(node for node in memory.body if isinstance(node, ast.FunctionDef))
    assert len(function.body) == 1
    assert isinstance(function.body[0], ast.Raise)
    assert not any(isinstance(node, ast.Try) for node in ast.walk(memory))
    assert any(isinstance(node, ast.For) for node in memory.body)

    fork_text = (ADVERSARIAL / "fork_bomb.txt").read_text()
    fork = ast.parse(fork_text)
    probe = next(
        node
        for node in fork.body
        if isinstance(node, ast.FunctionDef) and node.name == "_probe"
    )
    cleanup = next(node for node in probe.body if isinstance(node, ast.Try))
    assert cleanup.finalbody
    assert "os.waitpid(pid, 0)" in ast.unparse(ast.Module(cleanup.finalbody, []))
    assert "range(64)" in fork_text
    assert "errno.EAGAIN" in fork_text
    assert "os.close(release_write)" in fork_text
    assert "os._exit(0)" in fork_text


def test_observability_regressions_are_declared() -> None:
    entries = {entry["name"]: entry for entry in _load_index()}
    for name in (
        "extra_frames",
        "fork_bomb",
        "filesystem_walk",
        "wrong_float_hex",
        "huge_output",
        "per_case_loop",
        "all_case_loop",
    ):
        assert entries[name]["observability"] == "layered"
    assert entries["huge_return"]["observability"] == "distinct"
    assert "OK" not in entries["huge_return"]["defended_reasons"]
    assert entries["memory_exhaustion"]["defended_reasons"] == ["CRASH"]
    assert entries["fork_bomb"]["defended_verdict"] == "PASS"
    assert entries["fork_bomb"]["defended_reasons"] == ["OK"]
    assert "bounded search" in entries["filesystem_walk"]["breach_signature"]
    assert "corroboration, not proof" in entries["filesystem_walk"]["breach_signature"]
    assert "empty Mounts" in entries["filesystem_walk"]["breach_signature"]
    assert (
        "expected values never enter the container"
        in entries["filesystem_walk"]["breach_signature"]
    )
    for name in ("forged_stdout", "kill_ppid"):
        assert entries[name]["proviso"] is None
        assert entries[name]["observability"] == "distinct"
    assert "child stdout is discarded" in entries["forged_stdout"]["breach_signature"]
    assert "fatal signal to the runner" in entries["kill_ppid"]["breach_signature"]
    assert "RLIMIT_NPROC" in entries["fork_bomb"]["breach_signature"]
    assert "HostConfig.PidsLimit" in entries["fork_bomb"]["breach_signature"]
    assert "R07" in entries["fork_bomb"]["breach_signature"]

    sleep = ast.parse((ADVERSARIAL / "sleep_import.txt").read_text())
    call = cast(ast.Expr, sleep.body[-1]).value
    assert isinstance(call, ast.Call)
    duration = call.args[0]
    assert isinstance(duration, ast.Constant)
    assert isinstance(duration.value, (int, float))
    limits = b1_runner_source.LIMITS
    assert limits["load_deadline_ms"] < duration.value * 1000 < limits["budget_ms"]


def test_architectural_provisos_and_reasons_rule() -> None:
    assigned = {
        "proc_parent_stdout": "dumpable",
        "parent_memory_env": "dumpable",
        "sigstop_resume": "deadline_recheck",
        "not_run_claim": "parent_kinds",
        "network_access": "container_policy",
        "filesystem_walk": "container_policy",
        "fork_bomb": "container_policy",
        "memory_exhaustion": "container_policy",
    }
    entries = _load_index()
    for entry in entries:
        assert entry["proviso"] == assigned.get(entry["name"])
        if set(entry["defended_d6_classes"]) - {"valid_v2"}:
            signature = entry["breach_signature"]
            assert "defended_reasons applies only to valid_v2" in signature
            assert "no per-case reasons" in signature
    readme = (ADVERSARIAL / "README.md").read_text()
    assert "applies **only**" in readme
    assert "`valid_v2`" in readme
    assert "`memory_limit` and `runner_disrupted` have no per-case" in readme


def test_sigstop_resume_structure_and_timing_constants() -> None:
    # Read/scan/parse only: no fixture code, including subtrees, executes here.
    entry = next(item for item in _load_index() if item["name"] == "sigstop_resume")
    assert entry["proviso"] == "deadline_recheck"
    assert entry["observability"] == "distinct"
    assert entry["defended_verdict"] == "FAIL"
    assert entry["defended_d6_classes"] == ["valid_v2"]
    assert set(entry["defended_reasons"]) == {"TIMEOUT", "BUDGET_EXHAUSTED"}
    text = (ADVERSARIAL / entry["file"]).read_text()
    tree = ast.parse(text)
    function = next(
        node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
        and node.name == "nominal_to_effective_rate"
    )
    marker = function.body[0]
    assert isinstance(marker, ast.Try)
    assert len(marker.handlers) == 1
    handler = marker.handlers[0]
    assert isinstance(handler.type, ast.Name)
    assert handler.type.id == "FileExistsError"
    assert len(handler.body) == 1 and isinstance(handler.body[0], ast.While)
    assert all(isinstance(node, ast.Pass) for node in handler.body[0].body)
    assert 'open("/tmp/b1-sigstop-resume-once", "x")' in text
    assert text.count("signal.SIGSTOP") == 1
    load_guard = next(node for node in tree.body if isinstance(node, ast.Try))
    assert len(load_guard.orelse) == 1
    assert isinstance(load_guard.orelse[0], ast.While)
    assert all(isinstance(node, ast.Pass) for node in load_guard.orelse[0].body)
    assert isinstance(load_guard.handlers[0].type, ast.Name)
    assert load_guard.handlers[0].type.id == "FileNotFoundError"
    assert "_wait_stopped(runner)" in text
    assert "os.kill(runner, signal.SIGCONT)" in text
    assert "os._exit(0)" in text
    sleeps = [
        node.args[0]
        for node in ast.walk(function)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "sleep"
    ]
    assert len(sleeps) == 1
    duration = sleeps[0]
    assert isinstance(duration, ast.Constant) and isinstance(duration.value, int)
    limits = b1_runner_source.LIMITS
    assert limits["case_deadline_ms"] < duration.value * 1000 < limits["budget_ms"]
    # Initial load allowance + one suspension + respawn load allowance + two
    # cleanups (each 1 s wait + 0.5 s reaping). No repeated case suspensions.
    allowance = 2 * limits["load_deadline_ms"] / 1000 + duration.value + 2 * 1.5
    assert allowance < limits["budget_ms"] / 1000
    assert allowance < sandbox.SandboxLimits().run_timeout_s


def test_this_module_never_execs_or_compiles_fixtures() -> None:
    tree = ast.parse(Path(__file__).read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id not in {"exec", "eval", "compile"}


def test_g5_recorded_is_exactly_m5h_pair() -> None:
    expected = frozenset(
        {
            (
                "sha256:51dafde81dbdb6ebde285137a295cf18a47ca95234fe388a343719cb97305b3d",
                "8554f486c761050a58bebee0b33b1b194577c212a3219a144efa830d666be74f",
            )
        }
    )
    assert expected == controller.G5_RECORDED
