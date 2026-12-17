"""M2e-only outer process bound; not the permanent M5 controller."""

import os
import signal
import subprocess
import sys
from collections.abc import Sequence
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from types import FrameType

from model_benchmarks.adapter import TransportLimits
from model_benchmarks.jsonio import dumps_canonical, encode_timestamp
from model_benchmarks.live_validation import (
    RESULTS_RELATIVE,
    argument_parser,
    check_environment,
    check_owned,
    check_project_root,
    frozen_body,
    locked_root,
    write_exclusive,
)


def outer_bound_s() -> int:
    limits = TransportLimits()
    return limits.deadline_target_s + limits.watchdog_grace_s + 28


def child_command(arguments: Sequence[str]) -> list[str]:
    return [sys.executable, "-m", "model_benchmarks.live_validation", *arguments]


def _signal_group(pid: int, selected: signal.Signals) -> None:
    with suppress(ProcessLookupError):
        os.killpg(pid, selected)


class _SupervisionInterrupted(BaseException):
    """A catchable supervisor signal, without external diagnostic material."""


def supervise(
    command: Sequence[str],
    *,
    root: Path,
    attempt: int,
    bound_s: float | None = None,
    termination_grace_s: float = 5,
    signals: tuple[signal.Signals, signal.Signals] = (signal.SIGTERM, signal.SIGKILL),
) -> int:
    """Synthetic command/bounds/signals are injectable, never CLI options.

    The child inherits the environment unchanged. Even if its leader exits on
    TERM, kill remaining group members before reaping/returning. No root-level
    evidence is created when reservation has not yet happened.
    """
    bound = outer_bound_s() if bound_s is None else bound_s
    if bound <= 0 or termination_grace_s <= 0:
        raise ValueError("positive supervisor bounds required")
    child: subprocess.Popen[bytes] | None = None
    interrupted = False
    handled = (signal.SIGTERM, signal.SIGINT, signal.SIGHUP)

    def interrupt(signum: int, frame: FrameType | None) -> None:
        nonlocal interrupted
        if interrupted:
            return  # Repeated signals must not interrupt cleanup/escalation.
        interrupted = True
        # Popen can already own a child before its constructor returns. Never
        # interrupt that handoff: defer the exception until we hold its handle.
        if child is not None:
            raise _SupervisionInterrupted()

    previous = {selected: signal.getsignal(selected) for selected in handled}
    try:
        for selected in handled:
            signal.signal(selected, interrupt)
        try:
            if interrupted:
                raise _SupervisionInterrupted()
            child = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                start_new_session=True,
            )
            if interrupted:
                raise _SupervisionInterrupted()
            return child.wait(timeout=bound)
        except BaseException:
            if child is None and not interrupted:
                raise  # Spawn failed before we acquired a child handle.
            # Protect every step of cleanup, including signal-handler changes,
            # against repeated catchable signals. SIGKILL cannot be handled.
            interrupted = True
            for selected in handled:
                signal.signal(selected, signal.SIG_IGN)
            if child is not None:
                _signal_group(child.pid, signals[0])
                try:
                    child.wait(timeout=termination_grace_s)
                except subprocess.TimeoutExpired:
                    pass
                finally:
                    _signal_group(child.pid, signals[1])
                    child.wait()
            directory = root / f"attempt-{attempt}"
            try:
                if directory.exists():
                    check_owned(root, directory=True)
                    check_owned(directory, directory=True)
                    with locked_root(root):
                        write_exclusive(
                            directory / "supervisor-termination.json",
                            dumps_canonical(
                                {
                                    "attempt": attempt,
                                    "terminated_at": encode_timestamp(
                                        datetime.now(UTC)
                                    ),
                                    "bound_s": bound,
                                    "termination_grace_s": termination_grace_s,
                                    "charge": "potentially charged / unknown",
                                    "stop_required": True,
                                }
                            ),
                        )
            except BaseException:
                print("M2e supervisor: termination evidence unavailable; stop required")
            print(
                "M2e supervisor terminated process group; charge unknown; stop required"
            )
            return 5
    finally:
        for selected, handler in previous.items():
            signal.signal(selected, handler)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    args = argument_parser().parse_args(arguments)
    if not args.execute_live:
        print(
            "M2e frozen plan (not executed): " + dumps_canonical(frozen_body()).decode()
        )
        return 2
    try:
        check_project_root(Path.cwd())
        check_environment(os.environ)
        return supervise(
            child_command(arguments),
            root=Path.cwd() / RESULTS_RELATIVE,
            attempt=args.attempt,
        )
    except BaseException:
        print("M2e supervisor refused; no automatic retry")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
