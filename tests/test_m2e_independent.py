"""Independent offline M2e checks; only synthetic credentials and processes."""

import dataclasses
import json
import os
import signal
import subprocess
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

import pytest

from model_benchmarks import live_supervisor, live_validation
from model_benchmarks.adapter import (
    AdapterFailure,
    AuthorizationSource,
    ChargeStatus,
    FailureCategory,
    TransportOutcome,
    TransportRequest,
)
from model_benchmarks.exchange import AdapterResult, dump_exchange, load_exchange
from model_benchmarks.jsonio import dumps_canonical
from model_benchmarks.openrouter import OpenRouterAdapter
from model_benchmarks.schema import Measurement, Unit
from model_benchmarks.simulation import (
    ExpectedRequest,
    ScriptedOutcome,
    ScriptedTransport,
    ScriptStep,
)

TOKEN = b"independent-synthetic-token-123456789"


class Capture(ScriptedTransport):
    def __init__(self, body: bytes, root: Path) -> None:
        super().__init__(
            [
                ScriptStep(
                    expect=ExpectedRequest(
                        method="POST",
                        host="openrouter.ai",
                        port=443,
                        path="/api/v1/chat/completions",
                    ),
                    outcome=ScriptedOutcome(status=200, body=body),
                )
            ]
        )
        self.root = root
        self.captured_body = b""
        self.auth: tuple[str, bytes] | None = None

    def send(
        self, request: TransportRequest, *, authorization: AuthorizationSource | None
    ) -> TransportOutcome:
        assert (self.root / "attempt-1/pre-submission.json").is_file()
        self.captured_body = request.body
        assert authorization is not None
        self.auth = authorization.authorization_header()
        return super().send(request, authorization=authorization)


def invoke(tmp_path: Path, usage: dict[str, Any]) -> tuple[int, Path, Capture]:
    root = tmp_path.resolve() / "evidence"
    token_path = tmp_path / "synthetic-token"
    token_path.write_bytes(TOKEN)
    token_path.chmod(0o600)
    response = {
        "id": "gen-independent",
        "object": "chat.completion",
        "created": 1797460000,
        "model": "mistralai/mistral-small-3.2-24b-instruct",
        "provider": "Parasail",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "OK"},
                "finish_reason": "stop",
            }
        ],
        "usage": usage,
    }
    transport = Capture(json.dumps(response).encode(), root)
    code = live_validation.run(
        execute_live=True,
        attempt=1,
        root=root,
        credential_path=token_path,
        transport=transport,
        environment={},
    )
    return code, root, transport


def test_wire_and_containment(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, root, transport = invoke(
        tmp_path,
        {
            "prompt_tokens": 20,
            "completion_tokens": 1,
            "total_tokens": 21,
            "cost": 0.001,
        },
    )
    assert code == 0
    assert len(transport.logs) == 1
    assert transport.captured_body == dumps_canonical(
        {
            "model": "mistralai/mistral-small-3.2-24b-instruct",
            "messages": [{"role": "user", "content": "Reply with exactly: OK"}],
            "max_completion_tokens": 16,
            "temperature": 0,
            "stream": False,
            "provider": {
                "only": ["parasail/bf16"],
                "allow_fallbacks": False,
                "require_parameters": True,
                "data_collection": "deny",
                "zdr": True,
            },
        }
    )
    assert transport.auth == ("Authorization", b"Bearer " + TOKEN)
    exchange = (root / "attempt-1/exchange.json").read_bytes()
    assert dump_exchange(load_exchange(exchange)) == exchange
    assert all(TOKEN not in p.read_bytes() for p in root.rglob("*") if p.is_file())
    captured = capsys.readouterr()
    assert TOKEN.decode() not in captured.out + captured.err


@pytest.mark.parametrize(
    "extra",
    [
        {"total_tokens": -1},
        {"total_tokens": "21"},
        {"total_tokens": True},
        {"total_tokens": 22},
        {"prompt_tokens": True},
        {"completion_tokens": False},
        {"prompt_tokens_details": {"cached_tokens": 21}},
        {"prompt_tokens_details": {"cached_tokens": True}},
        {"completion_tokens_details": {"reasoning_tokens": 2}},
        {"completion_tokens_details": {"reasoning_tokens": False}},
    ],
)
def test_supplied_invalid_token_accounting_stops(
    tmp_path: Path, extra: dict[str, Any]
) -> None:
    usage: dict[str, Any] = {
        "prompt_tokens": 20,
        "completion_tokens": 1,
        "total_tokens": 21,
        "cost": 0.001,
        "is_byok": False,
    }
    usage.update(extra)
    code, root, _ = invoke(tmp_path, usage)
    outcome = json.loads((root / "attempt-1/outcome.json").read_bytes())
    assert code == 4
    assert outcome["success"] is False
    assert outcome["stop_required"] is True


@pytest.mark.parametrize("target", ["pre-submission.json", "outcome.json"])
def test_tampered_budget_evidence_refuses_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    code, root, _ = invoke(
        tmp_path,
        {
            "prompt_tokens": 20,
            "completion_tokens": 1,
            "total_tokens": 21,
            "cost": 0.001,
            "is_byok": False,
        },
    )
    assert code == 0
    source = load_exchange((root / "attempt-1/exchange.json").read_bytes())
    transient = dataclasses.replace(
        source,
        normalized=None,
        failure=AdapterFailure(
            category=FailureCategory.RATE_LIMITED, charge_status=ChargeStatus.REPORTED
        ),
    )
    result = AdapterResult.from_exchange(
        dump_exchange(transient),
        elapsed=Measurement.unavailable(Unit.NANOSECONDS, "synthetic test"),
    )
    monkeypatch.setattr(OpenRouterAdapter, "invoke", lambda self, request: result)
    root2 = tmp_path.resolve() / "second-evidence"
    credential = tmp_path / "synthetic-token"
    transport = Capture(b"{}", root2)
    settings: dict[str, Any] = {
        "execute_live": True,
        "root": root2,
        "credential_path": credential,
        "transport": transport,
        "environment": {},
    }
    assert live_validation.run(attempt=1, **settings) == 3
    outcome_path = root2 / "attempt-1" / target
    outcome = json.loads(outcome_path.read_bytes())
    budget = "budget_before" if target == "pre-submission.json" else "budget_after"
    outcome[budget]["accounted_usd"] = "0.0007"
    outcome_path.write_bytes(dumps_canonical(outcome))
    assessment = tmp_path / "assessment.txt"
    assessment.write_text("Approved recoverable retry.")
    assert live_validation.run(attempt=2, assessment_file=assessment, **settings) == 2


@pytest.mark.parametrize("selected", [signal.SIGTERM, signal.SIGINT, signal.SIGHUP])
def test_sigterm_to_supervisor_does_not_orphan_child(
    tmp_path: Path, selected: signal.Signals
) -> None:
    pidfile = tmp_path / "child-pid"
    termfile = tmp_path / "term-seen"
    root = tmp_path / "evidence"
    with live_validation.locked_root(root):
        (root / "attempt-1").mkdir(mode=0o700)
        live_validation.write_exclusive(root / "attempt-1/pre-submission.json", b"{}")
    child_code = (
        "import os,pathlib,signal,time; "
        f"signal.signal(signal.SIGTERM,lambda *args: pathlib.Path({str(termfile)!r})."
        "write_text('seen')); "
        f"pathlib.Path({str(pidfile)!r}).write_text(str(os.getpid())); "
        "time.sleep(60)"
    )
    supervisor_code = (
        "import sys; from pathlib import Path; "
        "from model_benchmarks.live_supervisor import supervise; "
        f"sys.exit(supervise([sys.executable, '-c', {child_code!r}], "
        f"root=Path({str(root)!r}), attempt=1, bound_s=30, termination_grace_s=0.7))"
    )
    outer = subprocess.Popen([sys.executable, "-c", supervisor_code])
    child_pid: int | None = None
    try:
        deadline = time.monotonic() + 5
        while not pidfile.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        child_pid = int(pidfile.read_text())
        outer.send_signal(selected)
        deadline = time.monotonic() + 3
        while not termfile.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert termfile.exists()
        for repeated in (signal.SIGINT, signal.SIGHUP, signal.SIGTERM):
            outer.send_signal(repeated)
        assert outer.wait(timeout=3) == 5
        time.sleep(0.1)
        with pytest.raises(ProcessLookupError):
            os.kill(child_pid, 0)
        marker = json.loads(
            (root / "attempt-1/supervisor-termination.json").read_bytes()
        )
        assert marker["stop_required"] is True
        assert marker["charge"] == "potentially charged / unknown"
    finally:
        if outer.poll() is None:
            outer.kill()
            outer.wait()
        if child_pid is not None:
            with suppress(ProcessLookupError):
                os.killpg(child_pid, signal.SIGKILL)


def test_bound() -> None:
    assert live_supervisor.outer_bound_s() == 630
