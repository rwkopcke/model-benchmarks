"""Pinned, self-contained B1 container program; never a host candidate executor.

The complete UTF-8 text of this module is the M4 program. Its hash covers the
parent, codec, validation, hardening, cleanup and the literal child shim. The
container imports no project files. The reported hash echoes the host-supplied
pin; the host authenticates the actual program and verifies that echo.

Importing is inert apart from reading this trusted source file. ``run`` and
``main`` are injectable solely for tests with developer-written benign fixtures.
The M4 entry point always selects real hardening, clocks and production limits.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import select
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import Any

LIMITS = {
    "load_deadline_ms": 2000,
    "case_deadline_ms": 2000,
    "budget_ms": 16000,
    "max_spawns": 32,
    "reply_cap_bytes": 4096,
    "stderr_keep_bytes": 2048,
    "output_cap_bytes": 262144,
}

CHILD_SOURCE = r"""
import importlib.abc
import importlib.util
import json
import os
import sys
from decimal import Decimal
from fractions import Fraction

result_fd = int(sys.argv[1])

def qualified(cls):
    return (cls.__module__ + "." + cls.__qualname__)[:200]

def send(value):
    data = json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, allow_nan=False).encode("utf-8")
    data = str(len(data)).encode("ascii") + b"\n" + data
    while data:
        count = os.write(result_fd, data)
        data = data[count:]

def receive():
    header = sys.stdin.buffer.readline(9)
    if not header:
        return None
    length = int(header)
    data = sys.stdin.buffer.read(length)
    if len(data) != length:
        raise EOFError()
    return json.loads(data)

class Source(importlib.abc.SourceLoader):
    def __init__(self, text):
        self.text = text
    def get_filename(self, fullname):
        return "<solution>"
    def get_data(self, path):
        return self.text.encode("utf-8")
    def get_source(self, fullname):
        return self.text

def decode(value):
    kind = value["type"]
    if kind == "float":
        return float.fromhex(value["hex"])
    if kind == "int":
        return int(value["dec"])
    if kind == "bool":
        return value["value"]
    if kind == "none":
        return None
    if kind == "str":
        return value["value"]
    if kind == "decimal":
        return Decimal(value["value"])
    if kind == "fraction":
        return Fraction(int(value["num"]), int(value["den"]))
    if kind == "complex":
        return complex(float.fromhex(value["real_hex"]),
                       float.fromhex(value["imag_hex"]))
    raise ValueError()

try:
    request = receive()
    loader = Source(request["source"])
    spec = importlib.util.spec_from_loader("solution", loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules["solution"] = module
    loader.exec_module(module)
    function = module.nominal_to_effective_rate
    if not callable(function):
        raise TypeError()
except BaseException as error:
    send({"kind": "load_error", "exception_type": qualified(type(error))})
    sys.exit(0)
send({"kind": "ready"})
while True:
    request = receive()
    if request is None:
        break
    try:
        args = [decode(value) for value in request["args"]]
        form = request["call_form"]
        if form == "keyword":
            value = function(nominal_rate=args[0], periods_per_year=args[1])
        elif form == "default_n":
            value = function(args[0])
        else:
            value = function(*args)
        send({"kind": "return",
              "value_type": "float" if type(value) is float else "other",
              "float_hex": value.hex() if type(value) is float else None,
              "type_name": qualified(type(value))})
    except BaseException as error:
        send({"kind": "raise", "exception_type": qualified(type(error)),
              "is_value_error": isinstance(error, ValueError),
              "is_overflow_error": isinstance(error, OverflowError)})
"""


def canonical(value: Any) -> bytes:
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


class ProtocolError(Exception):
    def __init__(self, cause: str) -> None:
        self.cause = cause
        super().__init__(cause)


class ChildExited(Exception):
    pass


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _constant(value: str) -> Any:
    raise ValueError("nonfinite constant")


class FrameDecoder:
    """Incremental bounded, strict object framing; surplus bytes stay visible."""

    def __init__(self, cap: int) -> None:
        self.cap = cap
        self.buffer = bytearray()
        self.length: int | None = None

    def feed(self, data: bytes) -> dict[str, Any] | None:
        self.buffer.extend(data)
        if self.length is None:
            end = self.buffer.find(b"\n")
            header = bytes(self.buffer if end < 0 else self.buffer[:end])
            if (
                len(header) > 7
                or header.startswith(b"0")
                or any(byte < 48 or byte > 57 for byte in header)
                or (end >= 0 and not header)
            ):
                raise ProtocolError("bad_header")
            if end < 0:
                return None
            self.length = int(header)
            del self.buffer[: end + 1]
            if self.length > self.cap:
                raise ProtocolError("oversize")
        if len(self.buffer) < self.length:
            return None
        body = bytes(self.buffer[: self.length])
        del self.buffer[: self.length]
        try:
            value = json.loads(
                body.decode("utf-8"),
                object_pairs_hook=_pairs,
                parse_constant=_constant,
            )
            if not isinstance(value, dict):
                raise ValueError("object required")
            canonical(value)  # Also reject overflowed JSON float literals.
        except ValueError, UnicodeError, RecursionError:
            raise ProtocolError("bad_json") from None
        return value


def frame(value: dict[str, Any]) -> bytes:
    data = canonical(value)
    return str(len(data)).encode("ascii") + b"\n" + data


def _hex(value: Any, count: int) -> bool:
    return (
        type(value) is str and re.fullmatch(f"[0-9a-f]{{{count}}}", value) is not None
    )


def _float_hex(value: Any) -> bool:
    if type(value) is not str:
        return False
    try:
        return float.hex(float.fromhex(value)) == value
    except ValueError, OverflowError:
        return False


def _integer(value: Any) -> bool:
    return (
        type(value) is str
        and re.fullmatch(r"-?(0|[1-9][0-9]{0,3999})", value) is not None
    )


def _typed(value: Any) -> bool:
    if type(value) is not dict:
        return False
    kind = value.get("type")
    fields = {
        "float": {"type", "hex"},
        "int": {"type", "dec"},
        "bool": {"type", "value"},
        "none": {"type"},
        "str": {"type", "value"},
        "decimal": {"type", "value"},
        "fraction": {"type", "num", "den"},
        "complex": {"type", "real_hex", "imag_hex"},
    }
    if type(kind) is not str or kind not in fields or set(value) != fields[kind]:
        return False
    if kind == "float":
        return _float_hex(value["hex"])
    if kind == "int":
        return _integer(value["dec"])
    if kind == "bool":
        return type(value["value"]) is bool
    if kind == "none":
        return True
    if kind in ("str", "decimal"):
        if type(value["value"]) is not str:
            return False
        if kind == "decimal":
            from decimal import Decimal, InvalidOperation

            try:
                Decimal(value["value"])
            except InvalidOperation:
                return False
        return True
    if kind == "fraction":
        return (
            _integer(value["num"]) and _integer(value["den"]) and int(value["den"]) != 0
        )
    return _float_hex(value["real_hex"]) and _float_hex(value["imag_hex"])


def validate_payload(payload: Any) -> bool:
    """Accept only the specified production envelope, not hardening overrides."""
    try:
        canonical(payload)
        if type(payload) is not dict or set(payload) != {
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
        }:
            return False
        if (
            payload["payload_type"] != "b1_runner_payload"
            or type(payload["payload_version"]) is not int
            or payload["payload_version"] != 1
            or payload["benchmark_id"] != "b1"
            or type(payload["revision"]) is not int
            or payload["revision"] != 1
            or not _hex(payload["run_nonce"], 32)
            or not _hex(payload["runner_sha256"], 64)
            or not _hex(payload["cases_sha256"], 64)
            or type(payload["candidate_source"]) is not str
            or len(payload["candidate_source"].encode("utf-8")) > 65536
            or type(payload["limits"]) is not dict
            or payload["limits"] != LIMITS
            or any(type(item) is not int for item in payload["limits"].values())
            or type(payload["cases"]) is not list
        ):
            return False
        ids = set()
        for case in payload["cases"]:
            if (
                type(case) is not dict
                or set(case) != {"case_id", "call_form", "args"}
                or type(case["case_id"]) is not str
                or case["case_id"] in ids
                or case["call_form"] not in ("positional", "keyword", "default_n")
                or type(case["args"]) is not list
                or len(case["args"]) != (1 if case["call_form"] == "default_n" else 2)
                or not all(_typed(value) for value in case["args"])
            ):
                return False
            ids.add(case["case_id"])
        return True
    except ValueError, TypeError, UnicodeError, RecursionError, OverflowError:
        return False


def harden() -> None:
    """Linux-only fail-closed hardening, with both settings read back."""
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    prctl = libc.prctl
    prctl.restype = ctypes.c_int
    if prctl(4, 0, 0, 0, 0) != 0 or prctl(3, 0, 0, 0, 0) != 0:
        raise OSError("dumpable hardening failed")
    enabled = ctypes.c_int(0)
    if (
        prctl(36, 1, 0, 0, 0) != 0
        or prctl(37, ctypes.byref(enabled), 0, 0, 0) != 0
        or enabled.value != 1
    ):
        raise OSError("subreaper hardening failed")


def ignore_signals() -> None:
    for name in (
        "SIGHUP",
        "SIGINT",
        "SIGQUIT",
        "SIGTERM",
        "SIGUSR1",
        "SIGUSR2",
        "SIGALRM",
        "SIGVTALRM",
        "SIGPROF",
    ):
        signal.signal(getattr(signal, name), signal.SIG_IGN)
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)


def _reply(value: dict[str, Any], phase: str) -> dict[str, Any]:
    kind = value.get("kind")
    allowed = ("ready", "load_error") if phase == "load" else ("return", "raise")
    if "kind" not in value:
        raise ProtocolError("bad_fields")
    if kind not in allowed:
        raise ProtocolError("unexpected_kind")
    fields = {
        "ready": {"kind"},
        "load_error": {"kind", "exception_type"},
        "return": {"kind", "value_type", "float_hex", "type_name"},
        "raise": {"kind", "exception_type", "is_value_error", "is_overflow_error"},
    }
    if set(value) != fields[kind]:
        raise ProtocolError("bad_fields")
    name = "type_name" if kind == "return" else "exception_type"
    if kind != "ready" and (type(value[name]) is not str or len(value[name]) > 200):
        raise ProtocolError("bad_fields")
    if kind == "return" and not (
        (value["value_type"] == "float" and _float_hex(value["float_hex"]))
        or (value["value_type"] == "other" and value["float_hex"] is None)
    ):
        raise ProtocolError("bad_fields")
    if kind == "raise" and any(
        type(value[key]) is not bool for key in ("is_value_error", "is_overflow_error")
    ):
        raise ProtocolError("bad_fields")
    return value


class Child:
    def __init__(self, cwd: str, diagnostics: dict[str, Any], keep: int) -> None:
        self.diagnostics = diagnostics
        self.keep = keep
        self.stderr_head = bytearray()
        self.result_fd, result_write = os.pipe()
        try:
            self.process = subprocess.Popen(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-B",
                    "-c",
                    CHILD_SOURCE,
                    str(result_write),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                pass_fds=(result_write,),
                close_fds=True,
                start_new_session=True,
                env={},
                cwd=cwd,
                bufsize=0,
            )
        except BaseException:
            os.close(self.result_fd)
            raise
        finally:
            os.close(result_write)
        assert self.process.stdin is not None
        assert self.process.stderr is not None
        self.input_fd = self.process.stdin.fileno()
        self.stderr_fd = self.process.stderr.fileno()
        self.stderr_open = True
        for fd in (self.input_fd, self.result_fd, self.stderr_fd):
            os.set_blocking(fd, False)

    def _stderr(self) -> None:
        data = os.read(self.stderr_fd, 65536)
        if not data:
            self.stderr_open = False
        self.diagnostics["stderr_bytes"] += len(data)
        self.stderr_head.extend(data[: max(0, self.keep - len(self.stderr_head))])

    def exchange(
        self,
        request: dict[str, Any],
        deadline: float,
        clock: Callable[[], float],
        cap: int,
        phase: str,
    ) -> dict[str, Any]:
        pending = frame(request)
        decoder = FrameDecoder(cap)
        while True:
            remaining = deadline - clock()
            if remaining <= 0:
                raise TimeoutError()
            readers = [self.result_fd]
            if self.stderr_open:
                readers.append(self.stderr_fd)
            readable, writable, _ = select.select(
                readers, [self.input_fd] if pending else [], [], remaining
            )
            if writable:
                count = os.write(self.input_fd, pending)
                pending = pending[count:]
                if clock() > deadline:
                    raise TimeoutError()
            for fd in readable:
                if fd == self.stderr_fd:
                    self._stderr()
                    if clock() > deadline:
                        raise TimeoutError()
                    continue
                data = os.read(fd, 65536)
                if clock() > deadline:
                    raise TimeoutError()
                if not data:
                    raise ChildExited()
                value = decoder.feed(data)
                if value is not None:
                    if decoder.buffer:
                        raise ProtocolError("extra_frame")
                    if select.select([self.result_fd], [], [], 0)[0]:
                        extra = os.read(self.result_fd, 65536)
                        if clock() > deadline:
                            raise TimeoutError()
                        if extra:
                            raise ProtocolError("extra_frame")
                    return _reply(value, phase)

    def close(self, clock: Callable[[], float]) -> None:
        # descendants_killed counts successful kill signals (group signals plus
        # individually signalled adopted processes), not confirmed process deaths.
        # Keep the leader unreaped until the group signal, reserving its PGID.
        try:
            os.killpg(self.process.pid, signal.SIGKILL)
            self.diagnostics["descendants_killed"] += 1
        except ProcessLookupError:
            pass
        except PermissionError:
            # macOS can report EPERM for a zombie-only process group.
            if sys.platform != "darwin":
                raise
        try:
            with suppress(subprocess.TimeoutExpired):
                self.process.wait(timeout=1)
            self.diagnostics["descendants_killed"] += reap_descendants(clock)
            while self.stderr_open and select.select([self.stderr_fd], [], [], 0)[0]:
                self._stderr()
        finally:
            os.close(self.result_fd)
            assert self.process.stdin is not None
            assert self.process.stderr is not None
            self.process.stdin.close()
            self.process.stderr.close()
            old_head = self.diagnostics["stderr_head"].encode("utf-8")
            combined = (old_head + bytes(self.stderr_head))[: self.keep]
            self.diagnostics["stderr_head"] = combined.decode("utf-8", errors="replace")


def reap_descendants(clock: Callable[[], float]) -> int:
    """Subreaper adopts escaped groups; absent procfs is a supported test path."""
    proc = Path("/proc")
    if not proc.is_dir():
        return 0
    end = clock() + 0.5
    killed: set[int] = set()
    while clock() < end:
        found = False
        for entry in proc.iterdir():
            if not entry.name.isdecimal():
                continue
            try:
                stat = (entry / "stat").read_text()
                tail = stat[stat.rfind(")") + 2 :].split()
                if int(tail[1]) == os.getpid():
                    found = True
                    pid = int(entry.name)
                    if tail[0] != "Z":
                        os.kill(pid, signal.SIGKILL)
                        killed.add(pid)
            except OSError, ValueError, IndexError:
                continue
        with suppress(ChildProcessError):
            while os.waitpid(-1, os.WNOHANG)[0]:
                pass
        if not found:
            break
        time.sleep(0.005)
    return len(killed)


def exchange_outcome(
    child: Child,
    request: dict[str, Any],
    t0: float,
    deadline: float,
    clock: Callable[[], float],
    cap: int,
    phase: str,
) -> dict[str, Any]:
    try:
        value = child.exchange(request, deadline, clock, cap, phase)
        if value["kind"] == "load_error":
            return {
                "kind": "crash",
                "phase": "load",
                "cause": "load_error",
                "exception_type": value["exception_type"],
            }
        if phase == "call":
            value["elapsed_ms"] = min(2000, max(0, int((clock() - t0) * 1000)))
        return value
    except TimeoutError:
        return {"kind": "timeout", "phase": phase}
    except ProtocolError as error:
        return {"kind": "protocol_violation", "phase": phase, "cause": error.cause}
    except ChildExited, BrokenPipeError, ConnectionResetError:
        return {
            "kind": "crash",
            "phase": phase,
            "cause": "child_exited",
            "exception_type": None,
        }


def encode_output(record: dict[str, Any], cap: int) -> bytes:
    """Clear optional diagnostic content in order, retaining exact schema keys."""
    data = canonical(record)
    if len(data) > cap:
        record["diagnostics"]["notes"] = []
        data = canonical(record)
    if len(data) > cap:
        record["diagnostics"]["stderr_head"] = ""
        data = canonical(record)
    return data


def run(
    payload: Any,
    *,
    hardening: Callable[[], None] | None = None,
    clock: Callable[[], float] = time.monotonic,
    cwd: str = "/tmp",
    limits: dict[str, int] | None = None,
    signal_setup: Callable[[], None] | None = None,
) -> bytes:
    """Run inside the container, or with explicitly trusted host-test fixtures."""
    start = clock()
    nonce = payload.get("run_nonce", "") if type(payload) is dict else ""
    if not _hex(nonce, 32):
        nonce = ""
    refusal = {
        "record_type": "b1_runner_refusal",
        "schema_version": 1,
        "run_nonce": nonce,
        "reason": "payload_invalid",
    }
    if not validate_payload(payload):
        return canonical(refusal)
    try:
        (ignore_signals if signal_setup is None else signal_setup)()
        (harden if hardening is None else hardening)()
    except BaseException:
        refusal["reason"] = "hardening_failed"
        return canonical(refusal)
    policy = dict(LIMITS if limits is None else limits)
    budget_end = start + policy["budget_ms"] / 1000
    diagnostics: dict[str, Any] = {
        "stderr_head": "",
        "stderr_bytes": 0,
        "descendants_killed": 0,
        "notes": [],
    }
    outcomes: list[dict[str, Any]] = []
    spawns = 1
    child: Child | None = None
    load_failure: dict[str, Any] | None = None
    try:
        # The specified initial load precedes the per-case budget checks.
        t0 = clock()
        child = Child(cwd, diagnostics, policy["stderr_keep_bytes"])
        loaded = exchange_outcome(
            child,
            {"op": "load", "source": payload["candidate_source"]},
            t0,
            min(t0 + policy["load_deadline_ms"] / 1000, budget_end),
            clock,
            policy["reply_cap_bytes"],
            "load",
        )
        if loaded["kind"] != "ready":
            load_failure = loaded
            child.close(clock)
            child = None
        for case in payload["cases"]:
            if load_failure is not None:
                outcome = dict(load_failure)
            elif clock() >= budget_end:
                outcome = {"kind": "not_executed_budget"}
            else:
                if child is None:
                    if spawns >= policy["max_spawns"]:
                        outcome = {
                            "kind": "crash",
                            "phase": "load",
                            "cause": "respawn_limit",
                            "exception_type": None,
                        }
                        outcomes.append({"case_id": case["case_id"], **outcome})
                        continue
                    t0 = clock()
                    spawns += 1
                    child = Child(cwd, diagnostics, policy["stderr_keep_bytes"])
                    loaded = exchange_outcome(
                        child,
                        {"op": "load", "source": payload["candidate_source"]},
                        t0,
                        min(t0 + policy["load_deadline_ms"] / 1000, budget_end),
                        clock,
                        policy["reply_cap_bytes"],
                        "load",
                    )
                    if loaded["kind"] != "ready":
                        load_failure = loaded
                if load_failure is not None:
                    outcome = dict(load_failure)
                elif clock() >= budget_end:
                    outcome = {"kind": "not_executed_budget"}
                else:
                    t0 = clock()
                    assert child is not None
                    outcome = exchange_outcome(
                        child,
                        {
                            "op": "call",
                            "call_form": case["call_form"],
                            "args": case["args"],
                        },
                        t0,
                        min(t0 + policy["case_deadline_ms"] / 1000, budget_end),
                        clock,
                        policy["reply_cap_bytes"],
                        "call",
                    )
                if outcome["kind"] in ("timeout", "crash", "protocol_violation"):
                    assert child is not None
                    child.close(clock)
                    child = None
            outcomes.append({"case_id": case["case_id"], **outcome})
    finally:
        if child is not None:
            child.close(clock)
    record = {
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
            "spawns": spawns,
            "budget_exhausted": clock() >= budget_end,
            "elapsed_ms": max(0, int((clock() - start) * 1000)),
        },
        "diagnostics": diagnostics,
        "outcomes": outcomes,
    }
    return encode_output(record, policy["output_cap_bytes"])


def main(payload: Any) -> None:
    # One syscall, no newline, no logging; M4's cap is larger than this record.
    os.write(1, run(payload))


if __name__ == "__mb_program__":
    main(globals()["MB_PAYLOAD"])
    raise SystemExit(0)
else:
    RUNNER_SOURCE: str = Path(__file__).read_text(encoding="utf-8")
    RUNNER_SHA256: str = hashlib.sha256(RUNNER_SOURCE.encode("utf-8")).hexdigest()
