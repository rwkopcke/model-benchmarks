"""Trusted, network-free Docker/Colima double for controller/lifecycle tests.

Command prefix: absolute Python, this script, state directory, tool name.
Scenario objects configure ``start``. Container state is an object mapping
container names to objects; ``kill`` sets the selected object's ``killed`` flag.
Each invocation appends exactly one JSON line, with one O_APPEND write.
``stdout_pattern`` / ``stderr_pattern`` objects optionally give string ``prefix``
and ``suffix`` fields around the repeated x bytes, within the requested total size.
"""

import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import BinaryIO, cast

_FIXTURES = Path(__file__).parent
_DELETE = "__DELETE__"


def patched(value: dict[str, object], changes: dict[str, object]) -> dict[str, object]:
    """Scenario dotted-path patches; the exact string __DELETE__ deletes a key."""
    for path, replacement in changes.items():
        parts = path.split(".")
        current = value
        for part in parts[:-1]:
            nested = object_field(current, part)
            current[part] = nested
            current = nested
        if replacement == _DELETE:
            current.pop(parts[-1], None)
        else:
            current[parts[-1]] = replacement
    return value


def containers(state: Path, scenario: dict[str, object]) -> dict[str, object]:
    path = state / "containers.json"
    if path.exists():
        return read_object(path)
    result: dict[str, object] = {}
    leftovers = scenario.get("leftover", [])
    if not isinstance(leftovers, list):
        raise ValueError("fake CLI leftovers must be a list")
    for identifier in leftovers:
        if not isinstance(identifier, str):
            raise ValueError("fake CLI container ID must be a string")
        result[identifier] = {
            "id": identifier,
            "labels": {"mb.harness": "model-benchmarks"},
            "started": False,
            "killed": False,
        }
    write_object(path, result)
    return result


def emit(value: object) -> int:
    sys.stdout.write(json.dumps(value))
    return 0


def container_status(container: dict[str, object], scenario: dict[str, object]) -> str:
    if flag(container, "killed"):
        return "exited"
    if not flag(container, "started"):
        return "created"
    start = object_field(scenario, "start")
    default = (
        "running"
        if flag(start, "detach_early")
        or flag(scenario, "detach_early")
        or flag(start, "hang")
        else "exited"
    )
    status = scenario.get("post_inspect_status", default)
    if not isinstance(status, str):
        raise ValueError("fake CLI status must be a string")
    return status


def lifecycle(
    state: Path, tool: str, argv: list[str], scenario: dict[str, object]
) -> int | None:
    """Handle metadata/lifecycle commands; None delegates to the start simulator."""
    if tool == "colima":
        if argv == ["version"]:
            sys.stdout.write("colima test-only-1")
            return 0
        if argv[:1] == ["list"]:
            if flag(scenario, "colima_list_fails"):
                return 1
            if "colima_text" in scenario:
                sys.stdout.write(str(scenario["colima_text"]))
                return 0
            profile = read_object_line(_FIXTURES / "colima_list.jsonl")
            return emit(patched(profile, object_field(scenario, "colima_patch")))
        if argv[:1] == ["ssh"]:
            if flag(scenario, "ssh_fails"):
                return 1
            fixture = scenario.get("mountinfo", "mountinfo_clean.txt")
            if (
                not isinstance(fixture, str)
                or Path(fixture).name != fixture
                and fixture
            ):
                raise ValueError("fake mount fixture must be a single-level file")
            if fixture:
                sys.stdout.write((_FIXTURES / fixture).read_text())
            return 0
        if argv[:1] == ["stop"]:
            return 1 if flag(scenario, "stop_fails") else 0
        return 0
    if argv[:1] == ["version"]:
        return emit(
            {
                "Client": {"Version": "test-only-1", "Os": "darwin", "Arch": "arm64"},
                "Server": {"Version": "test-only-1", "Os": "linux", "Arch": "arm64"},
            }
        )
    if argv[:1] == ["info"]:
        if flag(scenario, "info_fails"):
            return 1
        if "info_text" in scenario:
            sys.stdout.write(str(scenario["info_text"]))
            return 0
        return emit(
            patched(
                read_object(_FIXTURES / "docker_info.json"),
                object_field(scenario, "info_patch"),
            )
        )
    if argv[:2] == ["image", "inspect"]:
        if flag(scenario, "image_missing"):
            return 1
        if "image_text" in scenario:
            sys.stdout.write(str(scenario["image_text"]))
            return 0
        image = read_object(_FIXTURES / "image_inspect.json")
        image["Id"] = argv[-1]
        return emit([patched(image, object_field(scenario, "image_patch"))])
    if not argv or argv[0] not in {"ps", "create", "inspect", "rm", "start"}:
        return None
    current = containers(state, scenario)
    path = state / "containers.json"
    if argv[0] == "ps":
        if flag(scenario, "ps_fails"):
            return 1
        visible = {
            name: raw
            for name, raw in current.items()
            if isinstance(raw, dict)
            and ("-a" in argv or container_status(raw, scenario) == "running")
        }
        selected_filter = argv[argv.index("--filter") + 1]
        if selected_filter.startswith("name="):
            if flag(scenario, "ps_name_fails"):
                return 1
            ids = [
                str(raw.get("id", ""))
                for name, raw in visible.items()
                if isinstance(raw, dict)
                and re.fullmatch(selected_filter.removeprefix("name="), name)
            ]
            sys.stdout.write("\n".join(ids))
            return 0
        key, value = selected_filter.removeprefix("label=").split("=", 1)
        ids = [
            str(item.get("id", ""))
            for raw in visible.values()
            if isinstance(raw, dict)
            and (item := cast(dict[str, object], raw))
            and object_field(item, "labels").get(key) == value
        ]
        sys.stdout.write("\n".join(ids))
        return 0
    name = argv[-1]
    if argv[0] == "create":
        name = argv[argv.index("--name") + 1]
        labels: dict[str, object] = {}
        for index, argument in enumerate(argv):
            if argument == "--label":
                key, value = argv[index + 1].split("=", 1)
                labels[key] = value
        run_id = str(labels["mb.run"])
        identifier = hashlib.sha256(run_id.encode()).hexdigest()
        current[name] = {
            "id": identifier,
            "run_id": run_id,
            "image_id": argv[-6],
            "readonly": "--read-only" in argv,
            "cmd": argv[-5:],
            "labels": {} if flag(scenario, "create_without_labels") else labels,
            "started": False,
            "killed": False,
            "exit_code": 0,
        }
        write_object(path, current)
        if flag(scenario, "create_fails"):
            return 1  # Partial create, to exercise failure cleanup.
        sys.stdout.write(identifier)
        return 0
    if argv[0] == "rm":
        if flag(scenario, "rm_fails"):
            return 1
        for selected in argv[2:]:
            for key, raw in list(current.items()):
                if (
                    key == selected
                    or isinstance(raw, dict)
                    and raw.get("id") == selected
                ):
                    del current[key]
        write_object(path, current)
        return 0
    if name not in current:
        return 1
    container = object_field(current, name)
    if argv[0] == "start":
        container["started"] = True
        current[name] = container
        write_object(path, current)
        return None
    if flag(container, "started") and flag(scenario, "post_inspect_fails"):
        return 1
    if "inspect_text" in scenario:
        sys.stdout.write(str(scenario["inspect_text"]))
        return 0
    inspected = read_object(_FIXTURES / "inspect_container.json")
    inspected["Id"], inspected["Name"], inspected["Image"] = (
        container["id"],
        "/" + name,
        container["image_id"],
    )
    config = object_field(inspected, "Config")
    object_field(inspected, "HostConfig")["ReadonlyRootfs"] = container.get(
        "readonly", True
    )
    config["Cmd"] = container["cmd"]
    config["Labels"] = {"test.image": "fixture", **object_field(container, "labels")}
    state_obj = object_field(inspected, "State")
    if flag(container, "started"):
        start = object_field(scenario, "start")
        oom = flag(start, "oom") or flag(scenario, "oom")
        state_obj["Status"] = container_status(container, scenario)
        state_obj["OOMKilled"] = oom
        state_obj["ExitCode"] = (
            137 if oom or flag(container, "killed") else integer(start, "exit_code")
        )
    return emit([patched(inspected, object_field(scenario, "inspect_patch"))])


def read_object_line(path: Path) -> dict[str, object]:
    value: object = json.loads(path.read_text().splitlines()[0])
    if not isinstance(value, dict):
        raise ValueError("fake CLI profile must be an object")
    return cast(dict[str, object], value)


def read_object(path: Path) -> dict[str, object]:
    if not path.exists():
        return {}
    value: object = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError("fake CLI state must be an object")
    return cast(dict[str, object], value)


def write_object(path: Path, value: dict[str, object]) -> None:
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value))
    os.replace(temporary, path)


def object_field(value: dict[str, object], key: str) -> dict[str, object]:
    field = value.get(key, {})
    if not isinstance(field, dict):
        raise ValueError("fake CLI field must be an object")
    return cast(dict[str, object], field)


def flag(value: dict[str, object], key: str, default: bool = False) -> bool:
    field = value.get(key, default)
    if type(field) is not bool:
        raise ValueError("fake CLI field must be boolean")
    return field


def integer(value: dict[str, object], key: str, default: int = 0) -> int:
    field = value.get(key, default)
    if type(field) is not int:
        raise ValueError("fake CLI field must be an integer")
    return field


def repeat(
    pipe: BinaryIO, count: int, pattern: dict[str, object] | None = None
) -> None:
    pattern = {} if pattern is None else pattern
    prefix = pattern.get("prefix", "")
    suffix = pattern.get("suffix", "")
    if not isinstance(prefix, str) or not isinstance(suffix, str):
        raise ValueError("fake CLI output pattern must contain strings")
    first, last = prefix.encode(), suffix.encode()
    count -= len(first) + len(last)
    if count < 0:
        raise ValueError("fake CLI output pattern exceeds requested size")
    pipe.write(first)
    while count > 0:
        chunk = b"x" * min(count, 65536)
        pipe.write(chunk)
        count -= len(chunk)
    pipe.write(last)
    pipe.flush()


def log_call(state: Path, tool: str, argv: list[str], stdin: bytes) -> None:
    record = {
        "tool": tool,
        "argv": argv,
        "env": dict(os.environ),
        "stdin_len": len(stdin),
        "stdin_sha256": hashlib.sha256(stdin).hexdigest(),
        "pid": os.getpid(),
        "pgid": os.getpgrp(),
    }
    line = (json.dumps(record) + "\n").encode()
    fd = os.open(state / "log.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        if os.write(fd, line) != len(line):
            raise OSError("incomplete fake CLI log write")
    finally:
        os.close(fd)


def main() -> int:
    state = Path(sys.argv[1])
    tool = sys.argv[2]
    argv = sys.argv[3:]
    scenario = read_object(state / "scenario.json")
    start = object_field(scenario, "start")
    is_start = bool(argv) and argv[0] == "start"
    if is_start and flag(start, "ignore_kill"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    stdin = (
        sys.stdin.buffer.read()
        if not is_start or flag(start, "read_stdin", True)
        else b""
    )
    log_call(state, tool, argv, stdin)
    # Existing controller tests start without a create. Keep that standalone
    # behaviour; lifecycle tests create tracked containers before starting them.
    if not is_start or (state / "containers.json").exists():
        handled = lifecycle(state, tool, argv, scenario)
        if handled is not None:
            return handled
    if argv and argv[0] == "kill":
        path = state / "containers.json"
        containers = read_object(path)
        name = argv[-1]
        container = object_field(containers, name)
        container["killed"] = True
        containers[name] = container
        write_object(path, containers)
        return 0
    if not is_start:
        return 0
    if flag(start, "spawn_grandchild"):
        grandchild = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"]
        )
        (state / "grandchild.pid").write_text(str(grandchild.pid))
    if "stdout_repeat_bytes" in start:
        repeat(
            sys.stdout.buffer,
            integer(start, "stdout_repeat_bytes"),
            object_field(start, "stdout_pattern"),
        )
    else:
        text = start.get(
            "stdout_text",
            json.dumps({"ok": True, "stdin_sha256": hashlib.sha256(stdin).hexdigest()}),
        )
        if not isinstance(text, str):
            raise ValueError("fake CLI stdout_text must be a string")
        sys.stdout.buffer.write(text.encode())
        sys.stdout.buffer.flush()
    repeat(
        sys.stderr.buffer,
        integer(start, "stderr_repeat_bytes"),
        object_field(start, "stderr_pattern"),
    )
    if flag(start, "hang"):
        while True:
            if not flag(start, "ignore_kill"):
                containers = read_object(state / "containers.json")
                if flag(object_field(containers, argv[-1]), "killed"):
                    return 137
            time.sleep(0.02)
    return (
        137
        if flag(start, "oom") or flag(scenario, "oom")
        else integer(start, "exit_code")
    )


if __name__ == "__main__":
    raise SystemExit(main())
