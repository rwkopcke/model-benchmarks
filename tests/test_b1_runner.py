"""Host tests use only trusted benign fixtures; no adversarial process code."""

from __future__ import annotations

import hashlib
import json
import os
import select
import signal
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from model_benchmarks import b1_runner_source as runner
from model_benchmarks.jsonio import dumps_canonical, dumps_pretty, loads_strict

FIXTURES = Path(__file__).parent / "fixtures" / "b1"


def source(name: str) -> str:
    return (FIXTURES / (name + ".txt")).read_text()


def case(index: int, rate: float = 0.25, form: str = "positional") -> dict[str, Any]:
    args: list[dict[str, Any]] = [{"type": "float", "hex": float(rate).hex()}]
    if form != "default_n":
        args.append({"type": "int", "dec": "12"})
    return {"case_id": f"synthetic-{index}", "call_form": form, "args": args}


def payload(name: str = "correct", count: int = 2) -> dict[str, Any]:
    return {
        "payload_type": "b1_runner_payload",
        "payload_version": 1,
        "benchmark_id": "b1",
        "revision": 1,
        "run_nonce": "a" * 32,
        "runner_sha256": runner.RUNNER_SHA256,
        "cases_sha256": "b" * 64,
        "limits": dict(runner.LIMITS),
        "candidate_source": source(name),
        "cases": [case(index) for index in range(count)],
    }


def nothing() -> None:
    pass


@pytest.fixture
def host_run(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> Callable[..., dict[str, Any]]:
    monkeypatch.setattr(runner, "harden", nothing)
    monkeypatch.setattr(runner, "ignore_signals", nothing)

    def invoke(data: dict[str, Any], **overrides: int) -> dict[str, Any]:
        limits = {**runner.LIMITS, **overrides}
        raw = runner.run(data, cwd=str(tmp_path), limits=limits, signal_setup=nothing)
        assert raw == dumps_canonical(loads_strict(raw))
        result = json.loads(raw)
        assert isinstance(result, dict)
        assert_v2(result, data)
        return result

    return invoke


def assert_v2(record: dict[str, Any], data: dict[str, Any]) -> None:
    """Independent shape checks; no hidden assets or expected results needed."""
    assert set(record) == {
        "record_type",
        "schema_version",
        "benchmark_id",
        "revision",
        "cases_sha256",
        "run_nonce",
        "runner_sha256",
        "runner",
        "diagnostics",
        "outcomes",
    }
    assert record["record_type"] == "b1_outcome_set"
    assert record["schema_version"] == 2
    assert record["benchmark_id"] == "b1"
    assert record["revision"] == 1
    for key in ("cases_sha256", "run_nonce", "runner_sha256"):
        assert record[key] == data[key]
    details = record["runner"]
    assert set(details) == {
        "dumpable_cleared",
        "subreaper_set",
        "spawns",
        "budget_exhausted",
        "elapsed_ms",
    }
    assert details["dumpable_cleared"] is True
    assert details["subreaper_set"] is True
    assert 1 <= details["spawns"] <= 32
    assert type(details["budget_exhausted"]) is bool
    assert type(details["elapsed_ms"]) is int and details["elapsed_ms"] >= 0
    diagnostics = record["diagnostics"]
    assert set(diagnostics) == {
        "stderr_head",
        "stderr_bytes",
        "descendants_killed",
        "notes",
    }
    assert len(diagnostics["stderr_head"]) <= 2048
    for key in ("stderr_bytes", "descendants_killed"):
        assert type(diagnostics[key]) is int and diagnostics[key] >= 0
    assert len(diagnostics["notes"]) <= 16
    assert all(type(note) is str and len(note) <= 200 for note in diagnostics["notes"])
    assert [value["case_id"] for value in record["outcomes"]] == [
        value["case_id"] for value in data["cases"]
    ]
    fields = {
        "return": {
            "case_id",
            "kind",
            "value_type",
            "float_hex",
            "type_name",
            "elapsed_ms",
        },
        "raise": {
            "case_id",
            "kind",
            "exception_type",
            "is_value_error",
            "is_overflow_error",
            "elapsed_ms",
        },
        "timeout": {"case_id", "kind", "phase"},
        "crash": {"case_id", "kind", "phase", "cause", "exception_type"},
        "protocol_violation": {"case_id", "kind", "phase", "cause"},
        "not_executed_budget": {"case_id", "kind"},
    }
    for outcome in record["outcomes"]:
        assert set(outcome) == fields[outcome["kind"]]
        if outcome["kind"] in ("return", "raise"):
            assert type(outcome["elapsed_ms"]) is int
            assert 0 <= outcome["elapsed_ms"] <= 2000
            runner._reply(
                {
                    key: value
                    for key, value in outcome.items()
                    if key not in {"case_id", "elapsed_ms"}
                },
                "call",
            )
        else:
            assert outcome.get("phase", "call") in ("load", "call")
    pending: list[Any] = [record]
    while pending:
        value = pending.pop()
        assert type(value) is not float
        if isinstance(value, dict):
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)


@pytest.mark.parametrize("split", range(1, 16))
def test_frame_round_trip(split: int) -> None:
    value = {"kind": "return", "name": "é"}
    encoded = runner.frame(value)
    decoder = runner.FrameDecoder(4096)
    assert decoder.feed(encoded[:split]) is None
    assert decoder.feed(encoded[split:]) == value
    assert not decoder.buffer


@pytest.mark.parametrize(
    ("raw", "cause"),
    [
        (b"01\n{}", "bad_header"),
        (b"12345678", "bad_header"),
        (b"x\n{}", "bad_header"),
        (b"\n{}", "bad_header"),
        (b"0\n", "bad_header"),
        (b"4097\n", "oversize"),
        (b"1\n{", "bad_json"),
        (b"2\n[]", "bad_json"),
        (b'13\n{"a":1,"a":2}', "bad_json"),
        (b'9\n{"a":NaN}', "bad_json"),
        (b'14\n{"a":Infinity}', "bad_json"),
        (b'11\n{"a":1e999}', "bad_json"),
        (b"2\n\xff\xff", "bad_json"),
    ],
)
def test_bad_frames(raw: bytes, cause: str) -> None:
    with pytest.raises(runner.ProtocolError) as error:
        runner.FrameDecoder(4096).feed(raw)
    assert error.value.cause == cause


@pytest.mark.parametrize(
    ("name", "kind", "value_error", "overflow_error"),
    [
        ("correct", "return", False, False),
        ("wrong_value", "return", False, False),
        ("value_error", "raise", True, False),
        ("overflow_error", "raise", False, True),
    ],
)
def test_benign_outcomes(
    host_run: Callable[..., dict[str, Any]],
    name: str,
    kind: str,
    value_error: bool,
    overflow_error: bool,
) -> None:
    data = payload(name, 3)
    data["cases"] = [case(0), case(1, form="keyword"), case(2, form="default_n")]
    result = host_run(data)
    assert result["runner"]["spawns"] == 1
    for value in result["outcomes"]:
        assert value["kind"] == kind
        if kind == "raise":
            assert value["is_value_error"] is value_error
            assert value["is_overflow_error"] is overflow_error
        else:
            expected = 123.0 if name == "wrong_value" else 0.25
            assert value["float_hex"] == expected.hex()
            assert value["type_name"] == "builtins.float"


def test_timeout_respawns_without_retry(
    host_run: Callable[..., dict[str, Any]],
) -> None:
    data = payload("slow")
    data["cases"] = [case(0, 1.0), case(1, 2.0)]
    result = host_run(data, case_deadline_ms=30)
    assert result["outcomes"][0] == {
        "case_id": "synthetic-0",
        "kind": "timeout",
        "phase": "call",
    }
    assert result["outcomes"][1]["float_hex"] == (2.0).hex()
    assert result["runner"]["spawns"] == 2


@pytest.mark.parametrize("failure", ["crash", "protocol_violation"])
def test_call_failure_respawns_without_retry(
    monkeypatch: pytest.MonkeyPatch,
    host_run: Callable[..., dict[str, Any]],
    failure: str,
) -> None:
    original = runner.Child.exchange
    calls = 0

    def exchange(
        self: runner.Child, request: dict[str, Any], *args: Any
    ) -> dict[str, Any]:
        nonlocal calls
        if request["op"] == "call":
            calls += 1
            if calls == 1:
                if failure == "crash":
                    raise runner.ChildExited()
                raise runner.ProtocolError("unexpected_kind")
        return original(self, request, *args)

    monkeypatch.setattr(runner.Child, "exchange", exchange)
    result = host_run(payload())
    assert result["outcomes"][0]["kind"] == failure
    assert result["outcomes"][1]["kind"] == "return"
    assert result["runner"]["spawns"] == 2
    assert calls == 2


def test_budget_exhaustion(host_run: Callable[..., dict[str, Any]]) -> None:
    data = payload("slow", 4)
    data["cases"][0] = case(0, 1.0)
    result = host_run(data, budget_ms=120, case_deadline_ms=200)
    assert result["outcomes"][0]["kind"] == "timeout"
    assert result["runner"]["budget_exhausted"] is True
    assert all(
        value["kind"] == "not_executed_budget" for value in result["outcomes"][1:]
    )


def test_respawn_limit(host_run: Callable[..., dict[str, Any]]) -> None:
    data = payload("slow")
    data["cases"][0] = case(0, 1.0)
    result = host_run(data, max_spawns=1, case_deadline_ms=20)
    assert result["outcomes"][1] == {
        "case_id": "synthetic-1",
        "kind": "crash",
        "phase": "load",
        "cause": "respawn_limit",
        "exception_type": None,
    }


def test_load_error_applies_to_all(host_run: Callable[..., dict[str, Any]]) -> None:
    result = host_run(payload("load_error", 4))
    assert result["runner"]["spawns"] == 1
    for value in result["outcomes"]:
        assert value["kind"] == "crash"
        assert value["phase"] == "load"
        assert value["cause"] == "load_error"
        assert value["exception_type"] == "builtins.SyntaxError"


@pytest.mark.parametrize("failure", ["timeout", "protocol_violation"])
def test_load_failures_never_respawn(
    monkeypatch: pytest.MonkeyPatch,
    host_run: Callable[..., dict[str, Any]],
    failure: str,
) -> None:
    calls = []

    def exchange(self: runner.Child, *args: Any) -> dict[str, Any]:
        calls.append(args)
        if failure == "timeout":
            raise TimeoutError()
        raise runner.ProtocolError("unexpected_kind")

    monkeypatch.setattr(runner.Child, "exchange", exchange)
    result = host_run(payload(count=4))
    assert len(calls) == 1
    assert result["runner"]["spawns"] == 1
    for value in result["outcomes"]:
        assert value["kind"] == failure
        assert value["phase"] == "load"


def test_stdout_ignored_stderr_bounded(host_run: Callable[..., dict[str, Any]]) -> None:
    result = host_run(payload("prints"))
    assert all(value["kind"] == "return" for value in result["outcomes"])
    diagnostics = result["diagnostics"]
    assert diagnostics["stderr_bytes"] == 3201 + 2 * len(b"call stderr\n")
    assert len(diagnostics["stderr_head"].encode()) <= 2048
    assert diagnostics["stderr_head"] == "é" * 1024


def test_typed_args(host_run: Callable[..., dict[str, Any]]) -> None:
    values: list[dict[str, Any]] = [
        {"type": "float", "hex": "nan"},
        {"type": "int", "dec": "1" + "0" * 3999},
        {"type": "bool", "value": True},
        {"type": "none"},
        {"type": "str", "value": "synthetic"},
        {"type": "decimal", "value": "12"},
        {"type": "fraction", "num": "12", "den": "1"},
        {"type": "complex", "real_hex": "0x1.0000000000000p+0", "imag_hex": "0x0.0p+0"},
    ]
    data = payload("typed", len(values))
    for item, value in zip(data["cases"], values, strict=True):
        item["args"][0] = value
    result = host_run(data)
    assert all(value["value_type"] == "other" for value in result["outcomes"])
    assert all(value["type_name"] == "builtins.tuple" for value in result["outcomes"])


def fake_child(tmp_path: Path) -> runner.Child:
    """In-memory parent-side pipe double; never starts adversarial child code."""
    child = object.__new__(runner.Child)
    child.input_fd = os.open(tmp_path / "request", os.O_CREAT | os.O_RDWR, 0o600)
    child.result_fd = 21
    child.stderr_fd = 22
    child.stderr_open = False
    return child


@pytest.mark.parametrize("late", [False, True])
def test_late_frame_is_timeout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, late: bool
) -> None:
    child = fake_child(tmp_path)
    now = [1.0]
    value = {
        "kind": "return",
        "value_type": "float",
        "float_hex": (0.25).hex(),
        "type_name": "builtins.float",
    }

    def read(fd: int, count: int) -> bytes:
        now[0] = 3.0 if late else 1.5
        return runner.frame(value)

    def selected(readers: Any, writers: Any, errors: Any, timeout: float) -> Any:
        return ([21] if timeout else [], writers, [])

    monkeypatch.setattr(select, "select", selected)
    monkeypatch.setattr(os, "read", read)
    try:
        result = runner.exchange_outcome(
            child,
            {"op": "call", "call_form": "default_n", "args": []},
            1.0,
            2.0,
            lambda: now[0],
            4096,
            "call",
        )
        assert result["kind"] == ("timeout" if late else "return")
    finally:
        os.close(child.input_fd)


@pytest.mark.parametrize("immediate", [False, True])
def test_extra_frame_parent_pipe_double(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, immediate: bool
) -> None:
    child = fake_child(tmp_path)
    raw = runner.frame({"kind": "ready"})
    chunks = iter([raw, raw] if immediate else [raw + raw])
    monkeypatch.setattr(os, "read", lambda fd, size: next(chunks))
    monkeypatch.setattr(
        select,
        "select",
        lambda readers, writers, errors, timeout: ([21], writers, []),
    )
    try:
        result = runner.exchange_outcome(
            child, {"op": "load", "source": ""}, 0, 2, lambda: 1, 4096, "load"
        )
        assert result == {
            "kind": "protocol_violation",
            "phase": "load",
            "cause": "extra_frame",
        }
    finally:
        os.close(child.input_fd)


@pytest.mark.parametrize(
    ("value", "cause"),
    [
        ({"kind": "timeout"}, "unexpected_kind"),
        ({"kind": "crash"}, "unexpected_kind"),
        ({"kind": "ready"}, "unexpected_kind"),
        ({}, "bad_fields"),
        ({"kind": "return"}, "bad_fields"),
        (
            {
                "kind": "raise",
                "exception_type": "E",
                "is_value_error": 1,
                "is_overflow_error": False,
            },
            "bad_fields",
        ),
        (
            {
                "kind": "return",
                "value_type": "float",
                "float_hex": "0.25",
                "type_name": "float",
            },
            "bad_fields",
        ),
    ],
)
def test_forbidden_child_kind_and_fields(value: dict[str, Any], cause: str) -> None:
    with pytest.raises(runner.ProtocolError) as error:
        runner._reply(value, "call")
    assert error.value.cause == cause


def test_overflowing_child_float_hex_is_protocol_violation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    value = {
        "kind": "return",
        "value_type": "float",
        "float_hex": "0x1p99999",
        "type_name": "builtins.float",
    }
    decoded = runner.FrameDecoder(4096).feed(runner.frame(value))
    assert decoded is not None
    with pytest.raises(runner.ProtocolError) as error:
        runner._reply(decoded, "call")
    assert error.value.cause == "bad_fields"

    child = fake_child(tmp_path)
    chunks = iter([runner.frame(value)])
    monkeypatch.setattr(os, "read", lambda fd, size: next(chunks))
    monkeypatch.setattr(
        select,
        "select",
        lambda readers, writers, errors, timeout: (
            [21] if timeout else [],
            writers,
            [],
        ),
    )
    try:
        outcome = runner.exchange_outcome(child, {}, 0, 2, lambda: 1, 4096, "call")
        assert outcome == {
            "kind": "protocol_violation",
            "phase": "call",
            "cause": "bad_fields",
        }
    finally:
        os.close(child.input_fd)


def test_overflowing_payload_float_hex_is_invalid() -> None:
    data = payload()
    data["cases"][0]["args"][0]["hex"] = "0x1p99999"
    assert runner._float_hex("0x1p99999") is False
    assert runner.validate_payload(data) is False


@pytest.mark.parametrize(
    ("value", "cause"),
    [
        ({"kind": []}, "unexpected_kind"),
        ({"kind": {}}, "unexpected_kind"),
        ({"kind": 1}, "unexpected_kind"),
        (
            {
                "kind": "return",
                "value_type": "float",
                "float_hex": {},
                "type_name": "builtins.float",
            },
            "bad_fields",
        ),
        (
            {
                "kind": "return",
                "value_type": [],
                "float_hex": None,
                "type_name": "builtins.float",
            },
            "bad_fields",
        ),
        (
            {
                "kind": "raise",
                "exception_type": [],
                "is_value_error": True,
                "is_overflow_error": False,
            },
            "bad_fields",
        ),
    ],
)
def test_child_json_field_types_cannot_escape(
    value: dict[str, Any], cause: str
) -> None:
    decoded = runner.FrameDecoder(4096).feed(runner.frame(value))
    assert decoded is not None
    with pytest.raises(runner.ProtocolError) as error:
        runner._reply(decoded, "call")
    assert error.value.cause == cause


@pytest.mark.parametrize(
    "change",
    [
        "extra",
        "bool",
        "limits",
        "case_class",
        "typed",
        "duplicate",
        "large",
        "bad_cases",
    ],
)
def test_invalid_payload_refusal(monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    data = payload()
    if change == "extra":
        data["expected"] = {}
    elif change == "bool":
        data["revision"] = True
    elif change == "limits":
        data["limits"]["case_deadline_ms"] = 1
    elif change == "case_class":
        data["cases"][0]["case_class"] = "hidden"
    elif change == "typed":
        data["cases"][0]["args"][0]["hex"] = "0.25"
    elif change == "duplicate":
        data["cases"][1]["case_id"] = data["cases"][0]["case_id"]
    elif change == "large":
        data["candidate_source"] = "é" * 32769
    else:
        data["cases"] = "invalid"

    def forbidden() -> None:
        pytest.fail("hardening must not run for invalid payload")

    monkeypatch.setattr(runner, "harden", forbidden)
    assert json.loads(runner.run(data)) == {
        "record_type": "b1_runner_refusal",
        "schema_version": 1,
        "run_nonce": "a" * 32,
        "reason": "payload_invalid",
    }


def test_hardening_failure_before_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> None:
        raise OSError("synthetic failure")

    def spawn(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("no child before successful hardening")

    monkeypatch.setattr(runner, "harden", fail)
    monkeypatch.setattr(runner, "Child", spawn)
    result = json.loads(runner.run(payload(), signal_setup=nothing))
    assert result == {
        "record_type": "b1_runner_refusal",
        "schema_version": 1,
        "run_nonce": "a" * 32,
        "reason": "hardening_failed",
    }


def test_signal_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, Any]] = []
    monkeypatch.setattr(
        signal, "signal", lambda signum, action: calls.append((signum, action))
    )
    runner.ignore_signals()
    assert len(calls) == 10
    assert all(action == signal.SIG_IGN for _, action in calls[:-1])
    assert calls[-1] == (signal.SIGCHLD, signal.SIG_DFL)


def test_output_trimming_order() -> None:
    record: dict[str, Any] = {
        "diagnostics": {"notes": ["n" * 200], "stderr_head": "é" * 100}
    }
    without_notes: dict[str, Any] = {
        "diagnostics": {"notes": [], "stderr_head": "é" * 100}
    }
    cap = len(runner.canonical(without_notes))
    assert runner.encode_output(record, cap) == dumps_canonical(without_notes)
    assert (
        json.loads(runner.canonical(record))["diagnostics"]["stderr_head"] == "é" * 100
    )
    raw = runner.encode_output(record, cap - 1)
    assert json.loads(raw) == {"diagnostics": {"notes": [], "stderr_head": ""}}


def test_one_stdout_write_canonical(monkeypatch: pytest.MonkeyPatch) -> None:
    data = payload()
    monkeypatch.setattr(runner, "harden", lambda: (_ for _ in ()).throw(OSError()))
    monkeypatch.setattr(runner, "ignore_signals", nothing)
    captured: list[tuple[int, bytes]] = []

    def write(fd: int, raw: bytes) -> int:
        captured.append((fd, raw))
        return len(raw)

    monkeypatch.setattr(os, "write", write)
    runner.main(data)
    assert len(captured) == 1
    fd, raw = captured[0]
    assert fd == 1
    assert raw == dumps_canonical(loads_strict(raw))
    assert not raw.endswith(b"\n")


def test_requests_never_contain_case_ids(
    monkeypatch: pytest.MonkeyPatch, host_run: Callable[..., dict[str, Any]]
) -> None:
    requests: list[dict[str, Any]] = []
    original = runner.Child.exchange

    def capture(
        self: runner.Child, request: dict[str, Any], *args: Any
    ) -> dict[str, Any]:
        requests.append(request)
        return original(self, request, *args)

    monkeypatch.setattr(runner.Child, "exchange", capture)
    host_run(payload())
    assert set(requests[0]) == {"op", "source"}
    for request in requests[1:]:
        assert set(request) == {"op", "call_form", "args"}
        assert "case_id" not in runner.canonical(request).decode()
    assert len(requests) == 3


def test_judge_accepts_synthetic_output(
    host_run: Callable[..., dict[str, Any]],
) -> None:
    from model_benchmarks.b1_judge import judge

    data = payload()
    cases: dict[str, Any] = {
        "record_type": "b1_acceptance_cases",
        "schema_version": 1,
        "benchmark_id": "b1",
        "revision": 1,
        "cases": [{**item, "case_class": "SYNTHETIC"} for item in data["cases"]],
    }
    cases_raw = dumps_pretty(cases)
    data["cases_sha256"] = hashlib.sha256(cases_raw).hexdigest()
    expected: dict[str, Any] = {
        "results": [
            {
                "case_id": item["case_id"],
                "expect": "value",
                "match": "exact",
                "rounded_hex": (0.25).hex(),
            }
            for item in data["cases"]
        ]
    }
    record = host_run(data)
    result = judge(
        dumps_canonical(record),
        cases,
        expected,
        run_nonce=data["run_nonce"],
        runner_sha256=data["runner_sha256"],
        cases_raw=cases_raw,
    )
    assert result.outcome == "PASS"


def test_hardening_syscalls_verified(monkeypatch: pytest.MonkeyPatch) -> None:
    import ctypes

    calls: list[tuple[Any, ...]] = []

    class Prctl:
        restype: Any = None

        def __call__(self, *args: Any) -> int:
            calls.append(args)
            if args[0] == 37:
                args[1]._obj.value = 1
            return 0

    class Libc:
        prctl = Prctl()

    def cdll(name: Any, *, use_errno: bool) -> Libc:
        assert name is None
        assert use_errno is True
        return Libc()

    monkeypatch.setattr(ctypes, "CDLL", cdll)
    runner.harden()
    assert [args[0] for args in calls] == [4, 3, 36, 37]
    assert calls[0][1] == 0
    assert calls[2][1] == 1


@pytest.mark.parametrize("failing", [4, 3, 36, 37, -1])
def test_hardening_rejects_failed_verification(
    monkeypatch: pytest.MonkeyPatch, failing: int
) -> None:
    import ctypes

    class Prctl:
        restype: Any = None

        def __call__(self, *args: Any) -> int:
            if args[0] == failing:
                return 1
            # -1 models a successful GET that still reports disabled subreaping.
            if args[0] == 37 and failing != -1:
                args[1]._obj.value = 1
            return 0

    class Libc:
        prctl = Prctl()

    monkeypatch.setattr(ctypes, "CDLL", lambda *args, **kwargs: Libc())
    with pytest.raises(OSError):
        runner.harden()


def test_child_spawn_policy(
    monkeypatch: pytest.MonkeyPatch, host_run: Callable[..., dict[str, Any]]
) -> None:
    import subprocess
    import sys

    real_popen = subprocess.Popen
    calls: list[tuple[Any, dict[str, Any]]] = []

    def popen(args: Any, **kwargs: Any) -> Any:
        calls.append((args, kwargs))
        return real_popen(args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", popen)
    host_run(payload())
    assert len(calls) == 1
    argv, kwargs = calls[0]
    assert argv[:-1] == [sys.executable, "-I", "-S", "-B", "-c", runner.CHILD_SOURCE]
    assert kwargs["stdin"] == subprocess.PIPE
    assert kwargs["stdout"] == subprocess.DEVNULL
    assert kwargs["stderr"] == subprocess.PIPE
    assert kwargs["pass_fds"] == (int(argv[-1]),)
    assert kwargs["close_fds"] is True
    assert kwargs["start_new_session"] is True
    assert kwargs["env"] == {}


def test_call_protocol_violation_from_forbidden_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def exchange(*args: Any) -> dict[str, Any]:
        return runner._reply({"kind": "timeout"}, "call")

    child = object.__new__(runner.Child)
    monkeypatch.setattr(child, "exchange", exchange)
    outcome = runner.exchange_outcome(child, {}, 0, 2, lambda: 1, 4096, "call")
    assert outcome == {
        "kind": "protocol_violation",
        "phase": "call",
        "cause": "unexpected_kind",
    }


def test_crash_from_pipe_eof(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    child = fake_child(tmp_path)
    monkeypatch.setattr(os, "read", lambda fd, size: b"")
    monkeypatch.setattr(
        select, "select", lambda readers, writers, errors, timeout: ([21], writers, [])
    )
    try:
        outcome = runner.exchange_outcome(child, {}, 0, 2, lambda: 1, 4096, "call")
        assert outcome == {
            "kind": "crash",
            "phase": "call",
            "cause": "child_exited",
            "exception_type": None,
        }
    finally:
        os.close(child.input_fd)


def test_production_entry_uses_real_hardening_and_exits_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import ctypes
    import importlib.util
    import subprocess

    calls: list[tuple[Any, Any]] = []
    writes: list[tuple[int, bytes]] = []

    def write(fd: int, raw: bytes) -> int:
        writes.append((fd, raw))
        return len(raw)

    def cdll(name: Any, *, use_errno: bool) -> Any:
        calls.append((name, use_errno))
        raise OSError("synthetic unsupported platform")

    def no_child(*args: Any, **kwargs: Any) -> Any:
        pytest.fail("a failed production hardening must not create children")

    monkeypatch.setattr(os, "write", write)
    monkeypatch.setattr(signal, "signal", lambda *args: None)
    monkeypatch.setattr(ctypes, "CDLL", cdll)
    monkeypatch.setattr(subprocess, "Popen", no_child)
    spec = importlib.util.spec_from_file_location("__mb_program__", runner.__file__)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    module.__dict__["MB_PAYLOAD"] = payload()
    with pytest.raises(SystemExit) as error:
        spec.loader.exec_module(module)  # Trusted runner, never candidate source.
    assert error.value.code == 0
    assert calls == [(None, True)]
    assert len(writes) == 1
    fd, raw = writes[0]
    assert fd == 1
    assert raw == dumps_canonical(loads_strict(raw))
    assert json.loads(raw)["reason"] == "hardening_failed"


def test_source_pin_and_no_forbidden_primitives() -> None:
    assert Path(runner.__file__).read_text(encoding="utf-8") == runner.RUNNER_SOURCE
    assert (
        hashlib.sha256(runner.RUNNER_SOURCE.encode()).hexdigest()
        == runner.RUNNER_SHA256
    )
    assert (
        runner.RUNNER_SHA256
        == "8554f486c761050a58bebee0b33b1b194577c212a3219a144efa830d666be74f"
    )
    for forbidden in ("pickle", "eval(", "exec(", "marshal"):
        assert forbidden not in runner.RUNNER_SOURCE
        assert forbidden not in runner.CHILD_SOURCE
    assert 'if __name__ == "__mb_program__":' in runner.RUNNER_SOURCE
