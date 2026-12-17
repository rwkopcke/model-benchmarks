"""Offline M2e verification: synthetic credentials, scripted transport only."""

import dataclasses
import importlib.util
import json
import os
import stat
from collections.abc import Callable
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any, cast

import pytest

from model_benchmarks import live_supervisor as supervisor
from model_benchmarks import live_validation as live
from model_benchmarks.adapter import (
    AdapterFailure,
    AuthorizationSource,
    ChargeStatus,
    ExchangeFinding,
    FailureCategory,
    Fidelity,
    TransportOutcome,
    TransportRequest,
)
from model_benchmarks.credentials import BearerCredential
from model_benchmarks.exchange import (
    AdapterResult,
    ExchangeRecord,
    dump_exchange,
    load_exchange,
)
from model_benchmarks.jsonio import dumps_canonical, loads_strict, sha256_hex
from model_benchmarks.openrouter import (
    ConfigurationRejectedError,
    OpenRouterAdapter,
    RequestTooLargeError,
)
from model_benchmarks.schema import Measurement, Unit
from model_benchmarks.simulation import (
    ExpectedRequest,
    ScriptedOutcome,
    ScriptedTransport,
    ScriptStep,
)

SECRET = b"synthetic-m2e-only-token-0123456789"


def body(**changes: Any) -> bytes:
    obj: dict[str, Any] = {
        "id": "gen-synthetic",
        "object": "chat.completion",
        "created": 1797460000,
        "model": live.MODEL,
        "provider": live.PROVIDER,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "OK"},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": 20,
            "completion_tokens": 1,
            "total_tokens": 21,
            "cost": 0.0000021,
            "is_byok": False,
        },
    }
    obj.update(changes)
    return json.dumps(obj).encode()


class Transport(ScriptedTransport):
    def __init__(
        self, raw: bytes, before_send: Callable[[], None] = lambda: None
    ) -> None:
        super().__init__(
            [
                ScriptStep(
                    expect=ExpectedRequest(
                        method="POST",
                        host="openrouter.ai",
                        port=443,
                        path="/api/v1/chat/completions",
                    ),
                    outcome=ScriptedOutcome(status=200, body=raw),
                )
            ]
        )
        self.before_send = before_send

    def send(
        self, request: TransportRequest, *, authorization: AuthorizationSource | None
    ) -> TransportOutcome:
        self.before_send()
        return super().send(request, authorization=authorization)


@pytest.fixture
def paths(tmp_path: Path) -> tuple[Path, Path]:
    base = tmp_path.resolve()
    credential = base / "synthetic-credential"
    credential.write_bytes(SECRET)
    credential.chmod(0o600)
    return base / "evidence", credential


def invoke(
    paths: tuple[Path, Path], *, raw: bytes | None = None, **options: Any
) -> int:
    root, credential = paths
    settings: dict[str, Any] = {
        "execute_live": True,
        "attempt": 1,
        "root": root,
        "credential_path": credential,
        "transport": Transport(body() if raw is None else raw),
        "environment": {},
    }
    settings.update(options)
    return live.run(**settings)


def read(path: Path) -> dict[str, Any]:
    return cast(dict[str, Any], loads_strict(path.read_bytes()))


@pytest.fixture
def record() -> ExchangeRecord:
    adapter = live.make_adapter(
        Transport(body()), BearerCredential.from_token_bytes(SECRET)
    )
    return load_exchange(adapter.invoke(live.frozen_request()).exchange_record)


def failure_record(
    record: ExchangeRecord,
    category: FailureCategory,
    charge: ChargeStatus = ChargeStatus.REPORTED,
) -> ExchangeRecord:
    changes: dict[str, Any] = {
        "normalized": None,
        "failure": AdapterFailure(category=category, charge_status=charge),
    }
    if category is FailureCategory.SECRET_EXPOSURE:
        changes["response"] = dataclasses.replace(
            record.response,
            body=None,
            fidelity=Fidelity.WITHHELD,
            transformation=None,
            retained_len=None,
            retained_sha256=None,
        )
        changes["findings"] = (*record.findings, ExchangeFinding.RESPONSE_BODY_WITHHELD)
    return dataclasses.replace(record, **changes)


def use_record(monkeypatch: pytest.MonkeyPatch, record: ExchangeRecord) -> None:
    result = AdapterResult.from_exchange(
        dump_exchange(record),
        elapsed=Measurement.unavailable(
            Unit.NANOSECONDS, "simulated run; not a live measurement"
        ),
    )
    monkeypatch.setattr(OpenRouterAdapter, "invoke", lambda self, request: result)


def assessment(
    root: Path, text: str = "Orchestrator: recoverable transient; routing unchanged."
) -> Path:
    path = root.parent / "assessment.txt"
    path.write_text(text, encoding="utf-8")
    return path


def test_frozen_body_exact() -> None:
    adapter = live.make_adapter(
        Transport(body()), BearerCredential.from_token_bytes(SECRET)
    )
    prepared = adapter.prepare_request(live.frozen_request())
    assert loads_strict(prepared.transport_request.body) == {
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
    assert adapter.approved_models == frozenset({live.MODEL})
    assert adapter.aliases == {live.MODEL: frozenset({live.MODEL_ALIAS})}


def test_preparation_drift_refused_before_credential(
    paths: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    original = OpenRouterAdapter.prepare_request

    def changed(self: OpenRouterAdapter, request: Any) -> Any:
        prepared = original(self, request)
        return dataclasses.replace(
            prepared,
            transport_request=dataclasses.replace(
                prepared.transport_request, body=b"{}"
            ),
        )

    monkeypatch.setattr(OpenRouterAdapter, "prepare_request", changed)
    monkeypatch.setattr(
        live, "load_bearer_credential", lambda _: pytest.fail("credential accessed")
    )
    assert invoke(paths) == 2
    assert not paths[0].exists()


def test_plan_only(
    paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        live, "load_bearer_credential", lambda _: pytest.fail("credential accessed")
    )
    assert invoke(paths, execute_live=False) == 2
    assert live.main(["--attempt", "1"]) == 2
    assert supervisor.main(["--attempt", "1"]) == 2
    assert not paths[0].exists()
    assert "not executed" in capsys.readouterr().out


@pytest.mark.parametrize(
    "key",
    [
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "SSLKEYLOGFILE",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "ALL_PROXY",
        "https_proxy",
        "Http_Proxy",
        "all_proxy",
    ],
)
@pytest.mark.parametrize("value", ["", "synthetic-override"])
def test_environment_refused(
    paths: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, key: str, value: str
) -> None:
    monkeypatch.setattr(
        live, "load_bearer_credential", lambda _: pytest.fail("credential accessed")
    )
    assert invoke(paths, environment={key: value}) == 2
    assert not paths[0].exists()


@pytest.mark.parametrize("number", [-1, 0, 2, 3, 4])
def test_attempt_mismatch(paths: tuple[Path, Path], number: int) -> None:
    assert invoke(paths, attempt=number) == 2
    assert not list(paths[0].glob("attempt-*"))


def test_durable_record_before_send_and_permissions(paths: tuple[Path, Path]) -> None:
    root = paths[0]

    def before() -> None:
        pre = read(root / "attempt-1/pre-submission.json")
        assert pre["attempt"] == 1
        assert pre["frozen_config_sha256"] == live.config_fingerprint()
        assert pre["budget_before"]["remaining_usd"] == "0.10"
        # Exclusive run lock remains held when send is called.
        with pytest.raises(BlockingIOError), live.locked_root(root):
            pytest.fail("lock was not held")

    transport = Transport(body(), before)
    assert invoke(paths, transport=transport) == 0
    assert len(transport.logs) == 1
    directory = root / "attempt-1"
    for path in [root, directory, *root.iterdir(), *directory.iterdir()]:
        assert stat.S_IMODE(path.stat().st_mode) == (0o700 if path.is_dir() else 0o600)
    exchange = (directory / "exchange.json").read_bytes()
    assert dump_exchange(load_exchange(exchange)) == exchange
    outcome = read(directory / "outcome.json")
    assert outcome["success"] is True
    assert outcome["stop_required"] is True
    assert outcome["reported_cost_usd"] == "0.0000021"
    assert outcome["budget_after"]["remaining_usd"] == "0.0999979"
    assert all(value == "pass" for value in outcome["criteria"].values())
    assert set(outcome["criteria"]) == set(live.CRITERIA)
    assert outcome["is_byok"] is False


@pytest.mark.parametrize("partial", ["empty", "pre-only"])
def test_crash_restart_refused(paths: tuple[Path, Path], partial: str) -> None:
    root = paths[0]
    with live.locked_root(root):
        (root / "attempt-1").mkdir(mode=0o700)
        if partial == "pre-only":
            live.write_exclusive(
                root / "attempt-1/pre-submission.json",
                dumps_canonical({"frozen_config_sha256": live.config_fingerprint()}),
            )
    assert invoke(paths, attempt=2, assessment_file=assessment(root)) == 2
    assert not (root / "attempt-2").exists()


def test_three_attempts_present_refused(paths: tuple[Path, Path]) -> None:
    root = paths[0]
    with live.locked_root(root):
        for n in range(1, 4):
            (root / f"attempt-{n}").mkdir(mode=0o700)
    assert invoke(paths, attempt=4, assessment_file=assessment(root)) == 2


def test_success_stops_later_attempt(paths: tuple[Path, Path]) -> None:
    assert invoke(paths) == 0
    assert invoke(paths, attempt=2, assessment_file=assessment(paths[0])) == 2
    assert not (paths[0] / "attempt-2").exists()


def test_assessment_required_and_recorded(
    paths: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, record: ExchangeRecord
) -> None:
    use_record(monkeypatch, failure_record(record, FailureCategory.RATE_LIMITED))
    assert invoke(paths) == 3
    assert invoke(paths, attempt=2) == 2
    path = assessment(paths[0])
    assert invoke(paths, attempt=2, assessment_file=path) == 3
    pre = read(paths[0] / "attempt-2/pre-submission.json")
    assert pre["assessment"] == {
        "text": path.read_text(),
        "sha256": sha256_hex(path.read_bytes()),
    }
    assert pre["budget_before"]["accounted_usd"] == "0.0000021"
    assert invoke(paths, attempt=3, assessment_file=path) == 3
    assert invoke(paths, attempt=4, assessment_file=path) == 2


@pytest.mark.parametrize(
    "text",
    [
        "",
        "x" * 8193,
        "review: sk-abcdefghijklmnopqrstuv",
        "prefix Bearer synthetic-value",
        "embeddedghp_abcdefghijklmnopqrstuv",
    ],
)
def test_bad_assessment_consumes_no_attempt(
    paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    record: ExchangeRecord,
    text: str,
) -> None:
    use_record(monkeypatch, failure_record(record, FailureCategory.RATE_LIMITED))
    assert invoke(paths) == 3
    assert invoke(paths, attempt=2, assessment_file=assessment(paths[0], text)) == 2
    assert not (paths[0] / "attempt-2").exists()


@pytest.mark.parametrize("raw", [b"\xff", b"x" * 8193])
def test_non_utf8_or_large_assessment(paths: tuple[Path, Path], raw: bytes) -> None:
    path = assessment(paths[0])
    path.write_bytes(raw)
    with pytest.raises((UnicodeError, live.Refused)):
        live.read_assessment(path, 2)


@pytest.mark.parametrize("category", list(FailureCategory))
def test_stop_mapping_all_categories(
    record: ExchangeRecord, category: FailureCategory
) -> None:
    outcome = live.assess_exchange(failure_record(record, category))
    assert outcome["success"] is False
    assert outcome["stop_required"] is (category not in live.TRANSIENT)


@pytest.mark.parametrize("category", list(live.TRANSIENT))
def test_unknown_charge_always_stops(
    record: ExchangeRecord, category: FailureCategory
) -> None:
    outcome = live.assess_exchange(
        failure_record(record, category, ChargeStatus.UNKNOWN)
    )
    assert outcome["stop_required"] is True


@pytest.mark.parametrize(
    "field,value",
    [
        ("model", "other/model"),
        ("provider", "Other"),
        ("provider", "parasail"),
        ("model", None),
        ("provider", None),
    ],
)
def test_identity_refuses_success(
    paths: tuple[Path, Path], field: str, value: str | None
) -> None:
    assert invoke(paths, raw=body(**{field: value})) == 4
    assert read(paths[0] / "attempt-1/outcome.json")["success"] is False


def test_declared_alias_success(paths: tuple[Path, Path]) -> None:
    assert invoke(paths, raw=body(model=live.MODEL_ALIAS)) == 0


@pytest.mark.parametrize("answer", [" OK", "OK\n", "ok", "OK.", "", "not OK"])
def test_answer_not_trimmed(paths: tuple[Path, Path], answer: str) -> None:
    raw = body(
        choices=[
            {
                "message": {"role": "assistant", "content": answer},
                "index": 0,
                "finish_reason": "stop",
            }
        ]
    )
    assert invoke(paths, raw=raw) == 4
    record = load_exchange((paths[0] / "attempt-1/exchange.json").read_bytes())
    assert record.normalized is not None
    assert record.normalized.answer == answer


@pytest.mark.parametrize(
    "usage",
    [
        {"prompt_tokens": 20, "completion_tokens": 17, "cost": 0.001},
        {"prompt_tokens": 20, "cost": 0.001},
        {"completion_tokens": 1, "cost": 0.001},
        {"prompt_tokens": 20, "completion_tokens": True, "cost": 0.001},
        {
            "prompt_tokens": 20,
            "completion_tokens": 1,
            "total_tokens": 999,
            "cost": 0.001,
        },
    ],
)
def test_token_accounting(paths: tuple[Path, Path], usage: dict[str, Any]) -> None:
    assert invoke(paths, raw=body(usage=usage)) == 4
    assert read(paths[0] / "attempt-1/outcome.json")["success"] is False


@pytest.mark.parametrize(
    "extra",
    [
        {"total_tokens": -1},
        {"total_tokens": "21"},
        {"total_tokens": True},
        {"total_tokens": 21.0},
        {"total_tokens": None},
        {"prompt_tokens_details": {"cached_tokens": 21}},
        {"prompt_tokens_details": {"cached_tokens": -1}},
        {"prompt_tokens_details": {"cached_tokens": True}},
        {"prompt_tokens_details": {"cached_tokens": "0"}},
        {"prompt_tokens_details": {"cached_tokens": None}},
        {"completion_tokens_details": {"reasoning_tokens": 2}},
        {"completion_tokens_details": {"reasoning_tokens": -1}},
        {"completion_tokens_details": {"reasoning_tokens": True}},
        {"completion_tokens_details": {"reasoning_tokens": 0.0}},
        {"prompt_tokens_details": "invalid"},
    ],
)
def test_supplied_counts_block_success_and_transient_recovery(
    paths: tuple[Path, Path], extra: dict[str, Any]
) -> None:
    usage: dict[str, Any] = {
        "prompt_tokens": 20,
        "completion_tokens": 1,
        "total_tokens": 21,
        "prompt_tokens_details": {"cached_tokens": 0},
        "completion_tokens_details": {"reasoning_tokens": 0},
        "cost": 0.001,
    }
    usage.update(extra)
    assert invoke(paths, raw=body(usage=usage)) == 4
    outcome = read(paths[0] / "attempt-1/outcome.json")
    assert outcome["criteria"]["token_accounting_valid"] == "fail"
    assert outcome["success"] is False
    assert outcome["stop_required"] is True
    observed = load_exchange((paths[0] / "attempt-1/exchange.json").read_bytes())
    transient = live.assess_exchange(
        failure_record(observed, FailureCategory.RATE_LIMITED)
    )
    assert transient["stop_required"] is True


@pytest.mark.parametrize(
    "finding",
    [finding for finding in ExchangeFinding if finding.name.startswith("TOKEN_")],
)
def test_every_token_finding_blocks_when_no_counts_missing(
    finding: ExchangeFinding,
) -> None:
    usage = {
        "prompt_tokens": 20,
        "completion_tokens": 1,
        "total_tokens": 21,
        "prompt_tokens_details": {"cached_tokens": 0},
        "completion_tokens_details": {"reasoning_tokens": 0},
        "cost": 0.001,
    }
    adapter = live.make_adapter(
        Transport(body(usage=usage)), BearerCredential.from_token_bytes(SECRET)
    )
    record = load_exchange(adapter.invoke(live.frozen_request()).exchange_record)
    assert live.assess_exchange(record)["success"] is True
    record = dataclasses.replace(record, findings=(*record.findings, finding))
    assert live.assess_exchange(record)["success"] is False
    assert (
        live.assess_exchange(failure_record(record, FailureCategory.RATE_LIMITED))[
            "stop_required"
        ]
        is True
    )


@pytest.mark.parametrize(
    "missing", ["total_tokens", "prompt_tokens_details", "completion_tokens_details"]
)
def test_approved_missing_optional_count_exception(
    paths: tuple[Path, Path], missing: str
) -> None:
    usage: dict[str, Any] = {
        "prompt_tokens": 20,
        "completion_tokens": 1,
        "total_tokens": 21,
        "prompt_tokens_details": {"cached_tokens": 0},
        "completion_tokens_details": {"reasoning_tokens": 0},
        "cost": 0.001,
    }
    del usage[missing]
    assert invoke(paths, raw=body(usage=usage)) == 0


@pytest.mark.parametrize("cost", [None, "invalid", -1, True])
def test_invalid_cost_ceiling_and_stop(paths: tuple[Path, Path], cost: Any) -> None:
    raw = body(usage={"prompt_tokens": 20, "completion_tokens": 1, "cost": cost})
    assert invoke(paths, raw=raw) == 4
    outcome = read(paths[0] / "attempt-1/outcome.json")
    assert outcome["accounted_charge_usd"] == "0.01"
    assert outcome["budget_after"]["remaining_usd"] == "0.09"
    assert outcome["reported_cost_usd"] is None


def test_byok_cost_unavailable(paths: tuple[Path, Path]) -> None:
    assert (
        invoke(
            paths,
            raw=body(
                usage={
                    "prompt_tokens": 20,
                    "completion_tokens": 1,
                    "cost": 0.0000021,
                    "is_byok": True,
                }
            ),
        )
        == 4
    )
    outcome = read(paths[0] / "attempt-1/outcome.json")
    assert outcome["is_byok"] is True
    assert outcome["accounted_charge_usd"] == "0.01"
    assert outcome["success"] is False


@pytest.mark.parametrize(
    "cost,expected",
    [
        ("0", 3),
        ("0.09", 3),
        ("0.0900000000000000000000000000000000000000000000000000000000000001", 2),
        ("0.1", 2),
        ("1", 2),
    ],
)
def test_reported_cost_budget_boundary(
    paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    record: ExchangeRecord,
    cost: str,
    expected: int,
) -> None:
    transient = failure_record(record, FailureCategory.RATE_LIMITED)
    actual = dataclasses.replace(record.cost.record.actual, value=Decimal(cost))
    transient = dataclasses.replace(
        transient,
        cost=dataclasses.replace(
            record.cost, record=dataclasses.replace(record.cost.record, actual=actual)
        ),
    )
    use_record(monkeypatch, transient)
    assert invoke(paths) == 3
    outcome = read(paths[0] / "attempt-1/outcome.json")
    assert outcome["accounted_charge_usd"] == cost
    assert invoke(paths, attempt=2, assessment_file=assessment(paths[0])) == expected


def test_budget_math_independent_of_decimal_context() -> None:
    with localcontext() as context:
        context.prec = 2
        assert (
            live.budget_state(Decimal("0.00000000000000000000000000000000001"))[
                "remaining_usd"
            ]
            == "0.09999999999999999999999999999999999"
        )


def test_ca_override_stops(record: ExchangeRecord) -> None:
    record = dataclasses.replace(
        record, findings=(*record.findings, ExchangeFinding.CA_ENVIRONMENT_OVERRIDE)
    )
    result = live.assess_exchange(record)
    assert result["success"] is False
    assert result["stop_required"] is True


@pytest.mark.parametrize(
    "answer",
    [SECRET.decode(), "sk-abcdefghijklmnopqrstuv", "prefix ghp_abcdefghijklmnopqrstuv"],
)
def test_credential_containment(
    paths: tuple[Path, Path], capsys: pytest.CaptureFixture[str], answer: str
) -> None:
    raw = body(
        choices=[
            {
                "message": {"role": "assistant", "content": answer},
                "index": 0,
                "finish_reason": "stop",
            }
        ]
    )
    assert invoke(paths, raw=raw) == 4
    for path in paths[0].rglob("*"):
        if path.is_file():
            assert SECRET not in path.read_bytes()
            assert answer.encode() not in path.read_bytes()
    captured = capsys.readouterr()
    assert answer not in captured.out + captured.err
    assert SECRET.decode() not in captured.out + captured.err


def test_known_secret_in_assessment_before_reservation(
    paths: tuple[Path, Path],
) -> None:
    assert (
        invoke(
            paths, assessment_file=assessment(paths[0], "Review: " + SECRET.decode())
        )
        == 2
    )
    assert not (paths[0] / "attempt-1").exists()


@pytest.mark.parametrize(
    "kind", ["unknown", "symlink", "root_mode", "file_mode", "hardlink", "unmarked"]
)
def test_exclusive_ownership(paths: tuple[Path, Path], kind: str) -> None:
    root = paths[0]
    if kind == "unmarked":
        root.mkdir(mode=0o700)
    else:
        with live.locked_root(root):
            pass
        if kind == "unknown":
            (root / "unknown").write_text("x")
        elif kind == "symlink":
            (root / "attempt-1").symlink_to(root.parent, target_is_directory=True)
        elif kind == "root_mode":
            root.chmod(0o755)
        elif kind == "file_mode":
            (root / "lock").chmod(0o644)
        elif kind == "hardlink":
            os.link(root / "lock", root.parent / "extra-link")
    assert invoke(paths) == 2


def test_evidence_symlink_ancestor(paths: tuple[Path, Path]) -> None:
    root, credential = paths
    link = root.parent / "linked-parent"
    link.symlink_to(root.parent, target_is_directory=True)
    assert invoke((link / "evidence", credential)) == 2


@pytest.mark.parametrize("failure", ["missing", "unsafe_mode", "invalid"])
def test_credential_failure_no_attempt(paths: tuple[Path, Path], failure: str) -> None:
    root, credential = paths
    if failure == "missing":
        credential = credential.parent / "missing-synthetic"
    elif failure == "unsafe_mode":
        credential.chmod(0o644)
    else:
        credential.write_bytes(b"invalid")
    assert invoke((root, credential)) == 2
    assert not list(root.glob("attempt-*"))


def test_no_overwrite(paths: tuple[Path, Path]) -> None:
    assert invoke(paths) == 0
    path = paths[0] / "attempt-1/exchange.json"
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        live.write_exclusive(path, b"{}")
    assert path.read_bytes() == before
    assert invoke(paths) == 2
    assert path.read_bytes() == before


def test_outcome_collision_never_overwritten(paths: tuple[Path, Path]) -> None:
    path = paths[0] / "attempt-1/outcome.json"
    transport = Transport(body(), lambda: live.write_exclusive(path, b"{}"))
    assert invoke(paths, transport=transport) == 4
    assert path.read_bytes() == b"{}"


@pytest.mark.parametrize(
    "error,charge",
    [
        (ConfigurationRejectedError("request"), "not_sent"),
        (RequestTooLargeError(), "not_sent"),
        (RuntimeError(SECRET.decode()), "unknown"),
        (KeyboardInterrupt(), "unknown"),
    ],
)
def test_invoke_exception_sanitized(
    paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: BaseException,
    charge: str,
) -> None:
    def fail(self: Any, request: Any) -> Any:
        raise error

    monkeypatch.setattr(OpenRouterAdapter, "invoke", fail)
    assert invoke(paths) == 4
    outcome = read(paths[0] / "attempt-1/outcome.json")
    assert outcome["charge_status"] == charge
    assert outcome["stop_required"] is True
    assert SECRET.decode() not in capsys.readouterr().out
    assert SECRET not in (paths[0] / "attempt-1/outcome.json").read_bytes()


def test_missing_generation_explicit_unavailable(paths: tuple[Path, Path]) -> None:
    assert invoke(paths, raw=body(id=None)) == 0
    outcome = read(paths[0] / "attempt-1/outcome.json")
    assert outcome["generation_id_supplied"] is False
    assert outcome["criteria"]["generation_id_when_supplied"] == "unavailable"


@pytest.mark.parametrize("identifier", ["", "invalid identifier", 42])
def test_invalid_supplied_generation_is_not_success(
    paths: tuple[Path, Path], identifier: object
) -> None:
    assert invoke(paths, raw=body(id=identifier)) == 4
    outcome = read(paths[0] / "attempt-1/outcome.json")
    assert outcome["generation_id_supplied"] is True
    assert outcome["criteria"]["generation_id_when_supplied"] == "fail"


def test_fsync_failure_prevents_send(
    paths: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    root = paths[0]
    with live.locked_root(root):
        pass
    transport = Transport(body())
    original = os.fsync

    def fail_on_reservation(fd: int) -> None:
        if (root / "attempt-1/pre-submission.json").exists():
            raise OSError("synthetic fsync failure")
        original(fd)

    monkeypatch.setattr(os, "fsync", fail_on_reservation)
    assert invoke(paths, transport=transport) == 4
    assert len(transport.logs) == 0
    assert (root / "attempt-1").exists()
    assert not (root / "attempt-1/outcome.json").exists()


def test_frozen_evidence_request_drift_stops(
    paths: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, record: ExchangeRecord
) -> None:
    changed = dataclasses.replace(
        record.request, body=b"{}", body_sha256=None, body_len=None
    )
    altered = dataclasses.replace(record, request=changed)
    use_record(monkeypatch, altered)
    assert invoke(paths) == 4
    outcome = read(paths[0] / "attempt-1/outcome.json")
    assert outcome["charge_status"] == "unknown"
    assert outcome["criteria"]["safe_publication"] == "fail"
    assert set(live.CRITERIA) <= set(outcome["criteria"])


def test_prior_outcome_corruption_refused(
    paths: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, record: ExchangeRecord
) -> None:
    use_record(monkeypatch, failure_record(record, FailureCategory.RATE_LIMITED))
    assert invoke(paths) == 3
    path = paths[0] / "attempt-1/outcome.json"
    outcome = read(path)
    outcome["accounted_charge_usd"] = "0"
    # Deliberate local corruption fixture, not runner publication behavior.
    path.write_bytes(dumps_canonical(outcome))
    assert invoke(paths, attempt=2, assessment_file=assessment(paths[0])) == 2


@pytest.mark.parametrize("prior_attempt", [1, 2])
@pytest.mark.parametrize(
    "filename,block",
    [
        ("pre-submission.json", "budget_before"),
        ("outcome.json", "budget_before"),
        ("outcome.json", "budget_after"),
    ],
)
@pytest.mark.parametrize(
    "field",
    ["accounted_usd", "remaining_usd", "authorized_usd", "per_attempt_ceiling_usd"],
)
def test_full_budget_chain_tampering_refuses_before_credential(
    paths: tuple[Path, Path],
    monkeypatch: pytest.MonkeyPatch,
    record: ExchangeRecord,
    prior_attempt: int,
    filename: str,
    block: str,
    field: str,
) -> None:
    use_record(monkeypatch, failure_record(record, FailureCategory.RATE_LIMITED))
    assert invoke(paths) == 3
    review = assessment(paths[0])
    assert invoke(paths, attempt=2, assessment_file=review) == 3
    path = paths[0] / f"attempt-{prior_attempt}" / filename
    obj = read(path)
    obj[block][field] = (
        "0.000"  # Numerically equal zero still isn't canonical evidence.
    )
    path.write_bytes(dumps_canonical(obj))
    monkeypatch.setattr(
        live, "load_bearer_credential", lambda _: pytest.fail("credential accessed")
    )
    assert invoke(paths, attempt=3, assessment_file=review) == 2
    assert not (paths[0] / "attempt-3").exists()


def test_outcome_fsync_failure_leaves_stop_marker(
    paths: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, record: ExchangeRecord
) -> None:
    use_record(monkeypatch, failure_record(record, FailureCategory.RATE_LIMITED))
    root = paths[0]
    original = os.fsync

    def fail_at_outcome(fd: int) -> None:
        if (root / "attempt-1/outcome.json").exists():
            raise OSError("synthetic outcome fsync failure")
        original(fd)

    monkeypatch.setattr(os, "fsync", fail_at_outcome)
    assert invoke(paths) == 4
    # Complete recoverable JSON bytes alone must not authorize a restart after
    # publication failure. Marker presence is sufficient even if its fsync fails.
    assert read(root / "attempt-1/outcome.json")["stop_required"] is False
    assert (root / "attempt-1/publication-failure.json").exists()
    assert invoke(paths, attempt=2, assessment_file=assessment(root)) == 2


def test_root_check(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname="other"\n')
    with pytest.raises(live.Refused):
        live.check_project_root(tmp_path)
    (tmp_path / "pyproject.toml").write_text('[project]\nname="model-benchmarks"\n')
    live.check_project_root(tmp_path)


def test_imports_do_not_perform_io(monkeypatch: pytest.MonkeyPatch) -> None:
    def prohibited(*args: object, **kwargs: object) -> Any:
        pytest.fail("I/O during module import")

    # Dependencies are already imported; check the two new module bodies, not
    # importlib's unavoidable source-file read or accepted dependency metadata.
    sources: list[tuple[str, str]] = []
    for module in (live, supervisor):
        filename = module.__file__
        assert filename is not None
        sources.append((module.__name__, Path(filename).read_text()))
    with monkeypatch.context() as patch:
        patch.setattr("builtins.open", prohibited)
        patch.setattr(os, "open", prohibited)
        patch.setattr(Path, "open", prohibited)
        patch.setattr("subprocess.Popen", prohibited)
        for name, source in sources:
            spec = importlib.util.spec_from_loader(name + "_import_test", loader=None)
            assert spec is not None
            namespace = importlib.util.module_from_spec(spec).__dict__
            exec(compile(source, "<module-import-test>", "exec"), namespace)
