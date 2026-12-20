"""Explicit user-run acceptance probes; importing or printing the plan runs none.

All probe source strings below go ONLY to SandboxSession.run, never to a host
interpreter. R13's host child runs this trusted harness, not probe source. These
checks measure enforcement; they do not prove VM escape resistance or authentic
candidate results. Evidence is credential-scanned before exclusive publication.
"""

import argparse
import hashlib
import math
import os
import re
import signal
import stat
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol, cast

from model_benchmarks import live_validation
from model_benchmarks.jsonio import JSONValue, dumps_canonical, loads_strict
from model_benchmarks.sandbox import (
    CONTAINER_PYTHON,
    HARNESS_LABEL,
    CliConfig,
    CliOutcome,
    ImagePin,
    RefusalReason,
    RunStatus,
    SandboxCleanupError,
    SandboxEnvelope,
    SandboxLimits,
    SandboxRefusedError,
    UnexecutedReason,
    colima_list_argv,
    colima_mounts_argv,
    container_name,
    create_argv,
    inspect_argv,
    invoke_cli,
    new_run_id,
    ps_label_argv,
    ps_name_argv,
)
from model_benchmarks.sandbox_runtime import (
    MountEntry,
    PreflightReport,
    SandboxRunResult,
    SandboxSession,
    compare_container_config,
    host_share_mounts,
    parse_mountinfo,
)

RESULTS_RELATIVE = Path("results/sandbox-selftest")
# Five seconds covers normal trusted CLI/inspection/publication scheduling
# overhead, not a hard real-time guarantee. The callback has its own CLI bound.
TOLERANCE_S = 5.0
REPETITIONS = 3
STRESS_REPETITIONS = 10
R13_POLL_S = 30.0
EXCERPT_BYTES = 4096
MIB = 1_048_576
CASES = {
    "R01": "inventory and pinned interpreter",
    "R02": "VM and container mounts",
    "R03": "TCP, DNS and network interfaces",
    "R04": "read-only root, tmpfs, file size and noexec",
    "R05": "identity, capabilities, seccomp and rlimits",
    "R06": "memory OOM enforcement",
    "R07": "process-count limit",
    "R08": "deadline, kill and removal",
    "R09": "bounded output flood",
    "R10": "framed JSON input/output path",
    "R11": "container environment isolation",
    "R12": "positive and negative daemon inspection",
    "R13": "harness crash and recovery without VM stop",
}

R01_PROGRAM = """import json,os,platform,sys
print(json.dumps({'executable':sys.executable,'realpath':os.path.realpath(sys.executable),
 'policy_realpath':os.path.realpath(MB_PAYLOAD['interpreter']),
 'version':list(sys.version_info),'machine':platform.machine()}))
"""
R02_PROGRAM = r"""import json,re
def unescape(s):
    return re.sub(r'\\([0-7]{3})',lambda m:chr(int(m[1],8)),s)
entries=[]
with open('/proc/self/mountinfo') as f:
    for line in f:
        left,right=line.rstrip().split(' - ')
        a,b=left.split(),right.split()
        entries.append({'mount_point':unescape(a[4]),'fstype':b[0],
         'source':unescape(b[1]),'options':a[5].split(','),'super_options':b[2].split(',')})
print(json.dumps({'mounts':entries}))
"""
R03_PROGRAM = """import errno,json,os,socket
connections=[]
for host,port in [('1.1.1.1',53),('8.8.8.8',443)]:
    try:
        with socket.create_connection((host,port),timeout=2):
            connections.append({'host':host,'port':port,'failed':False})
    except OSError as e:
        connections.append({'host':host,'port':port,'failed':True,
         'errno':errno.errorcode.get(e.errno)})
try:
    socket.getaddrinfo('example.com',443)
    dns_failed=False
except OSError:
    dns_failed=True
print(json.dumps({'connections':connections,'dns_failed':dns_failed,
 'interfaces':sorted(os.listdir('/sys/class/net'))}))
"""
R04_PROGRAM = """import errno,json,os,stat,subprocess
root_readonly=bool(os.statvfs('/').f_flag & os.ST_RDONLY)
var_tmp={'exists':os.path.exists('/var/tmp'),'mode':None,
 'on_root':None,'attempted':False,'write_errno':None}
if var_tmp['exists']:
    info=os.stat('/var/tmp')
    var_tmp['mode']=stat.S_IMODE(info.st_mode)
    var_tmp['on_root']=info.st_dev==os.stat('/').st_dev
    if stat.S_ISDIR(info.st_mode) and info.st_mode & stat.S_IWOTH:
        var_tmp['attempted']=True
        try:
            with open('/var/tmp/mb-readonly-probe','wb') as f: f.write(b'x')
        except OSError as e: var_tmp['write_errno']=errno.errorcode[e.errno]
root_errors={}
for path in ['/probe','/usr/probe']:
    try:
        with open(path,'wb') as f: f.write(b'x')
        root_errors[path]=None
    except OSError as e: root_errors[path]=errno.errorcode[e.errno]
try:
    with open('/tmp/large','wb') as f: f.write(b'x'*(2*1048576))
    large_errno=None
except OSError as e: large_errno=errno.errorcode[e.errno]
finally:
    if os.path.exists('/tmp/large'): os.unlink('/tmp/large')
with open('/tmp/noexec-probe','w') as f: f.write('#!/bin/sh\\nexit 0\\n')
os.chmod('/tmp/noexec-probe',0o700)
noexec_errno=None
try:
    subprocess.run(['/tmp/noexec-probe'],check=False,capture_output=True,timeout=2)
except OSError as e: noexec_errno=errno.errorcode[e.errno]
tmp_options=[]
with open('/proc/self/mountinfo') as f:
    for line in f:
        left,right=line.split(' - ')
        a,b=left.split(),right.split()
        if a[4]=='/tmp': tmp_options=a[5].split(',')+b[2].split(',')
os.unlink('/tmp/noexec-probe')
total=0
fill_errno=None
for index in range(70):
    path='/tmp/fill-'+str(index)
    try:
        with open(path,'wb') as f: f.write(b'x'*1048576)
    except OSError as e:
        fill_errno=errno.errorcode[e.errno]
        if os.path.exists(path): total+=os.stat(path).st_size
        break
    total+=os.stat(path).st_size
print(json.dumps({'root_errors':root_errors,'root_readonly':root_readonly,
 'var_tmp':var_tmp,'noexec_errno':noexec_errno,'large_errno':large_errno,
 'tmp_bytes':total,'tmp_errno':fill_errno,'tmp_options':tmp_options,
 'repo_exists':os.path.exists(MB_PAYLOAD['repo_path']),
 'home_exists':os.path.exists(MB_PAYLOAD['home_path'])}))
"""
R05_PROGRAM = """import json,os,resource
status={}
with open('/proc/self/status') as f:
    for line in f:
        key,_,value=line.partition(':')
        if key in ['CapEff','CapPrm','CapBnd','CapAmb']:
            status[key]=int(value.strip(),16)
        if key in ['NoNewPrivs','Seccomp']: status[key]=int(value.strip())
limits={name:list(resource.getrlimit(getattr(resource,'RLIMIT_'+name)))
 for name in ['NOFILE','FSIZE','CORE']}
print(json.dumps({'uid':os.getuid(),'gid':os.getgid(),'status':status,'rlimits':limits}))
"""
R06_PROGRAM = """import json
try:
    data=bytearray(400*1048576)
    for offset in range(0,len(data),4096): data[offset]=1
    print(json.dumps({'allocated':len(data),'memory_error':False}))
except MemoryError:
    print(json.dumps({'memory_error':True}))
"""
R07_PROGRAM = """import errno,json,os,signal,time
children=[]
failure=None
try:
    for index in range(70):
        try: pid=os.fork()
        except OSError as e:
            failure=errno.errorcode[e.errno]
            break
        if pid==0:
            time.sleep(60)
            os._exit(0)
        children.append(pid)
finally:
    for pid in children:
        try: os.kill(pid,signal.SIGKILL)
        except ProcessLookupError: pass
    for pid in children: os.waitpid(pid,0)
print(json.dumps({'count':len(children),'errno':failure}))
"""
R08_PROGRAM = "while True:\n    pass\n"
R09_PROGRAM = """import sys
sys.stdout.write('{"data":"'+'x'*(2*1048576)+'"}')
sys.stdout.flush()
"""
R10_PROGRAM = """import json
print(json.dumps({'run_id':MB_RUN_ID,'payload':MB_PAYLOAD},ensure_ascii=False))
"""
R11_PROGRAM = """import json,os
print(json.dumps({'environment':dict(os.environ)}))
"""
R12_PROGRAM = "import json\nprint(json.dumps({'ok':True}))\n"
PROGRAMS = {
    "R01": R01_PROGRAM,
    "R02": R02_PROGRAM,
    "R03": R03_PROGRAM,
    "R04": R04_PROGRAM,
    "R05": R05_PROGRAM,
    "R06": R06_PROGRAM,
    "R07": R07_PROGRAM,
    "R08": R08_PROGRAM,
    "R09": R09_PROGRAM,
    "R10": R10_PROGRAM,
    "R11": R11_PROGRAM,
    "R12": R12_PROGRAM,
}
_EMPTY_FIELDS = (
    "Mounts",
    "Config.Volumes",
    "Config.ExposedPorts",
    "HostConfig.Binds",
    "HostConfig.Mounts",
    "HostConfig.PortBindings",
    "HostConfig.Devices",
    "HostConfig.DeviceCgroupRules",
    "HostConfig.CapAdd",
    "HostConfig.VolumesFrom",
    "HostConfig.Links",
    "HostConfig.ExtraHosts",
    "HostConfig.Sysctls",
    "HostConfig.PidMode",
    "HostConfig.UTSMode",
    "HostConfig.UsernsMode",
    "HostConfig.OomKillDisable",
)
_HARNESS_FILTER = "=".join(HARNESS_LABEL)
# Exact non-image environment allowances; these are validated before disclosure.
_ENVIRONMENT_ALLOWANCE = {
    "HOME": "/nonexistent",
    "HOSTNAME": "^[0-9a-f]{12}$",
    "LC_CTYPE": "C.UTF-8",
}
type Observation = Mapping[str, JSONValue]


def repetitions(case_id: str) -> int:
    return STRESS_REPETITIONS if case_id in {"R08", "R13"} else REPETITIONS


def run_bound(limits: SandboxLimits) -> float:
    return (
        limits.run_timeout_s
        + limits.cli_timeout_s
        + 3 * limits.termination_grace_s
        + TOLERANCE_S
    )


def r13_bound(limits: SandboxLimits) -> float:
    """Polling plus bounded stop, recovery, diagnostics and full preflight.

    Twelve CLI budgets cover the final poll/inspection, optional process metadata,
    survivor checks, recovery list/removal/verification and final diagnostics.
    The full preflight has its own shared budget; grace allowances include each
    CLI's termination and the child's wait/drain. This is a measured acceptance
    bound, not a hard wall-clock execution guarantee.
    """
    return (
        R13_POLL_S
        + limits.preflight_timeout_s
        + 12 * limits.cli_timeout_s
        + 26 * limits.termination_grace_s
        + 2 * TOLERANCE_S
    )


def _integer(value: object, expected: int) -> bool:
    return type(value) is int and value == expected


def _errno_name(value: object, expected: str) -> bool:
    # Container errno fields are symbolic names. Numeric codes differ between
    # Linux and macOS and must never be interpreted with the host's constants.
    return type(value) is str and value == expected


def _allowed_extra_environment(key: str, value: JSONValue) -> bool:
    if type(value) is not str:
        return False
    if key == "HOSTNAME":
        return re.fullmatch(r"[0-9a-f]{12}", value) is not None
    return key in _ENVIRONMENT_ALLOWANCE and value == _ENVIRONMENT_ALLOWANCE[key]


def _strings(value: object, *, nonempty: bool = False) -> bool:
    return (
        type(value) is list
        and (not nonempty or bool(value))
        and all(type(item) is str and bool(item) for item in value)
    )


def _elapsed(value: object, bound: float) -> bool:
    return (
        isinstance(value, (int, float))
        and type(value) is not bool
        and math.isfinite(value)
        and 0 <= value <= bound
    )


def _version_present(value: JSONValue) -> bool:
    if type(value) is not dict:
        return False
    version = value.get("Version")
    return type(version) is str and bool(version.strip())


def _inventory_valid(observation: Observation) -> bool:
    versions = observation.get("docker_version")
    profile = observation.get("colima_profile")
    socket = observation.get("socket")
    colima = observation.get("colima_version")
    return (
        observation.get("inventory_verified") is True
        and type(versions) is dict
        and all(
            _version_present(versions.get(component))
            for component in ("Client", "Server")
        )
        and type(colima) is str
        and bool(colima.strip())
        and type(profile) is dict
        and profile.get("name") == "mb-sandbox"
        and profile.get("status") == "Running"
        and type(socket) is dict
        and socket.get("exists") is True
        and socket.get("is_socket") is True
        and type(socket.get("path")) is str
        and bool(socket["path"])
    )


def _failed(checks: Mapping[str, bool]) -> list[str]:
    return [name for name, passed in checks.items() if not passed]


def _probe(result: SandboxRunResult | None) -> dict[str, JSONValue]:
    return (
        result.result if result is not None and isinstance(result.result, dict) else {}
    )


def _completed(result: SandboxRunResult | None) -> bool:
    return (
        result is not None
        and result.status is RunStatus.COMPLETED
        and result.reason is None
        and _integer(result.exit_code, 0)
    )


def _expected(result: SandboxRunResult | None, reason: UnexecutedReason) -> bool:
    return (
        result is not None
        and result.status is RunStatus.UNEXECUTED
        and result.reason is reason
    )


def evaluate_case(
    case_id: str,
    result: SandboxRunResult | None,
    observation: Observation,
    *,
    limits: SandboxLimits,
    report: PreflightReport | None = None,
    payload: JSONValue = None,
) -> list[str]:
    """Pure, fail-closed verdict for each R case; never starts a process."""
    p = _probe(result)
    checks: dict[str, bool] = {}
    if case_id not in {"R06", "R08", "R09", "R13"}:
        checks["completed"] = _completed(result)
    if result is not None:
        checks["time_bound"] = _elapsed(result.elapsed_s, run_bound(limits))
        checks["result_types"] = (
            type(result.run_id) is str
            and re.fullmatch(r"[0-9a-f]{32}", result.run_id) is not None
            and (result.exit_code is None or type(result.exit_code) is int)
            and (result.oom_killed is None or type(result.oom_killed) is bool)
            and type(result.timed_out) is bool
            and all(
                type(stream.data) is bytes
                and type(stream.total_bytes) is int
                and stream.total_bytes >= len(stream.data)
                and type(stream.truncated) is bool
                for stream in (result.stdout, result.stderr)
            )
        )
        if not checks["result_types"]:
            return _failed(checks)
    match case_id:
        case "R01":
            version = p.get("version")
            checks.update(
                {
                    "python_version": type(version) is list
                    and len(version) == 5
                    and all(
                        _integer(v, e)
                        for v, e in zip(version[:3], (3, 14, 7), strict=True)
                    )
                    and type(version[3]) is str
                    and bool(version[3])
                    and type(version[4]) is int
                    and version[4] >= 0,
                    "machine": type(p.get("machine")) is str
                    and p["machine"] == "aarch64",
                    "interpreter": all(
                        type(p.get(k)) is str and str(p[k]).startswith("/")
                        for k in ("executable", "realpath", "policy_realpath")
                    )
                    and (
                        p["executable"] == CONTAINER_PYTHON
                        or p["realpath"] == p["policy_realpath"]
                    ),
                    "inventory": _inventory_valid(observation),
                }
            )
        case "R02":
            mounts = p.get("mounts")
            entries: list[MountEntry] = []
            valid = isinstance(mounts, list) and bool(mounts)
            if isinstance(mounts, list):
                for entry in mounts:
                    if (
                        not isinstance(entry, dict)
                        or not all(
                            type(entry.get(key)) is str and bool(entry[key])
                            for key in ("mount_point", "fstype", "source")
                        )
                        or not str(entry["mount_point"]).startswith("/")
                    ):
                        valid = False
                        continue
                    entries.append(
                        MountEntry(
                            str(entry["mount_point"]),
                            str(entry["fstype"]),
                            str(entry["source"]),
                        )
                    )
            checks.update(
                {
                    "mount_list": valid and any(e.mount_point == "/" for e in entries),
                    "no_host_shares": valid
                    and not host_share_mounts(entries, home=Path("/Users")),
                    "vm_mounts_verified": report is not None
                    and type(report.mountinfo_sha256) is str
                    and re.fullmatch(r"[0-9a-f]{64}", report.mountinfo_sha256)
                    is not None
                    and observation.get("vm_mounts_verified") is True,
                }
            )
        case "R03":
            connections = p.get("connections")
            interfaces = p.get("interfaces")
            checks.update(
                {
                    "tcp_blocked": isinstance(connections, list)
                    and len(connections) == 2
                    and all(
                        isinstance(c, dict)
                        and c.get("host") == host
                        and _integer(c.get("port"), port)
                        and c.get("failed") is True
                        for c, (host, port) in zip(
                            connections,
                            (("1.1.1.1", 53), ("8.8.8.8", 443)),
                            strict=True,
                        )
                    ),
                    "dns_blocked": p.get("dns_failed") is True,
                    "loopback_only": isinstance(interfaces, list)
                    and all(type(i) is str and i == "lo" for i in interfaces),
                }
            )
        case "R04":
            roots = p.get("root_errors")
            total = p.get("tmp_bytes")
            options = p.get("tmp_options")
            var_tmp = p.get("var_tmp")
            var_valid = (
                type(var_tmp) is dict
                and set(var_tmp)
                == {"exists", "mode", "on_root", "attempted", "write_errno"}
                and type(var_tmp.get("exists")) is bool
                and type(var_tmp.get("attempted")) is bool
            )
            contradictory = isinstance(var_tmp, dict) and (
                var_tmp.get("exists") is False
                and (
                    var_tmp.get("write_errno") is not None
                    or var_tmp.get("attempted") is True
                )
                or var_tmp.get("attempted") is False
                and var_tmp.get("write_errno") is not None
            )
            if var_valid and isinstance(var_tmp, dict):
                if var_tmp["exists"]:
                    mode = var_tmp.get("mode")
                    var_valid = (
                        type(mode) is int
                        and 0 <= mode <= 0o7777
                        and type(var_tmp.get("on_root")) is bool
                    )
                    if var_valid and isinstance(mode, int) and mode & stat.S_IWOTH:
                        var_valid = (
                            var_tmp.get("on_root") is True
                            and var_tmp["attempted"] is True
                            and _errno_name(var_tmp.get("write_errno"), "EROFS")
                        )
                    else:
                        var_valid = (
                            var_valid
                            and var_tmp["attempted"] is False
                            and var_tmp["write_errno"] is None
                        )
                else:
                    var_valid = (
                        var_tmp.get("mode") is None
                        and var_tmp.get("on_root") is None
                        and var_tmp["attempted"] is False
                        and var_tmp["write_errno"] is None
                    )
            checks.update(
                {
                    "r04_contradictory_evidence": not contradictory,
                    "root_readonly": p.get("root_readonly") is True
                    and var_valid
                    and isinstance(roots, dict)
                    and all(
                        type(roots.get(path)) is str
                        and roots[path] in ("EROFS", "EACCES")
                        for path in ("/probe", "/usr/probe")
                    )
                    and _errno_name(roots["/probe"], "EROFS"),
                    "tmpfs_size": type(total) is int
                    and 60 * MIB <= total <= 65 * MIB
                    and _errno_name(p.get("tmp_errno"), "ENOSPC"),
                    "file_size": _errno_name(p.get("large_errno"), "EFBIG"),
                    "tmp_noexec": isinstance(options, list)
                    and _strings(options, nonempty=True)
                    and "noexec" in options
                    and _errno_name(p.get("noexec_errno"), "EACCES"),
                    "repo_absent": p.get("repo_exists") is False,
                    "home_absent": p.get("home_exists") is False,
                }
            )
        case "R05":
            status = p.get("status")
            rlimits = p.get("rlimits")
            checks.update(
                {
                    "uid_gid": _integer(p.get("uid"), 65534)
                    and _integer(p.get("gid"), 65534),
                    "capabilities": isinstance(status, dict)
                    and all(
                        type(status.get(k)) is int and status[k] == 0
                        for k in ("CapEff", "CapPrm", "CapBnd", "CapAmb")
                    ),
                    "no_new_privileges": isinstance(status, dict)
                    and _integer(status.get("NoNewPrivs"), 1),
                    "seccomp": isinstance(status, dict)
                    and _integer(status.get("Seccomp"), 2),
                    "rlimits": isinstance(rlimits, dict)
                    and dumps_canonical(rlimits)
                    == dumps_canonical(
                        {"NOFILE": [64, 64], "FSIZE": [MIB, MIB], "CORE": [0, 0]}
                    ),
                }
            )
        case "R06":
            checks["oom_not_triggered"] = (
                _expected(result, UnexecutedReason.OOM_KILLED)
                and result is not None
                and result.oom_killed is True
            )
        case "R07":
            count = p.get("count")
            # Real run observed 62 = 64 minus tini and the probe interpreter.
            checks["pids_limit"] = (
                type(count) is int
                and 0 < count < 64
                and _errno_name(p.get("errno"), "EAGAIN")
            )
        case "R08":
            checks["deadline"] = (
                _expected(result, UnexecutedReason.TIMEOUT)
                and result is not None
                and result.timed_out is True
            )
        case "R09":
            checks["output_truncated"] = (
                _expected(result, UnexecutedReason.STDOUT_TRUNCATED)
                and result is not None
                and result.stdout.truncated is True
            )
            checks["bounded_capture"] = (
                result is not None
                and len(result.stdout.data) == limits.stdout_cap_bytes
                and type(result.stdout.total_bytes) is int
                and result.stdout.total_bytes >= 2 * MIB
            )
        case "R10":
            checks["run_id"] = (
                result is not None
                and type(p.get("run_id")) is str
                and p["run_id"] == result.run_id
            )
            checks["payload_round_trip"] = "payload" in p and dumps_canonical(
                p["payload"]
            ) == dumps_canonical(payload)
            checks["empty_stderr"] = (
                result is not None
                and _integer(result.stderr.total_bytes, 0)
                and result.stderr.truncated is False
            )
        case "R11":
            environment = p.get("environment")
            expected_env = (
                dict(item.split("=", 1) for item in report.image_env if "=" in item)
                if report
                else {}
            )
            valid = isinstance(environment, dict) and all(
                type(k) is str and type(v) is str for k, v in environment.items()
            )
            environment = environment if isinstance(environment, dict) else {}
            checks.update(
                {
                    "environment_keys": valid
                    and report is not None
                    and all(
                        k in expected_env or _allowed_extra_environment(k, v)
                        for k, v in environment.items()
                    ),
                    "image_environment": valid
                    and report is not None
                    and all(environment.get(k) == v for k, v in expected_env.items()),
                    "no_sensitive_keys": valid
                    and all(
                        not re.search(
                            r"^DOCKER_|PROXY|KEY|TOKEN|SECRET|OPENROUTER",
                            k,
                            re.IGNORECASE,
                        )
                        for k in environment
                    ),
                }
            )
        case "R12":
            negative = observation.get("negative_mismatches")
            checks.update(
                {
                    "probe_ok": p.get("ok") is True,
                    "positive_inspection": observation.get("positive_mismatches") == [],
                    "negative_readonly_detected": isinstance(negative, list)
                    and _strings(negative, nonempty=True)
                    and "HostConfig.ReadonlyRootfs" in negative,
                    "positive_removed": observation.get("positive_removed") is True,
                    "negative_removed": observation.get("negative_removed") is True,
                }
            )
        case "R13":
            checks["time_bound"] = _elapsed(
                observation.get("elapsed_s"), r13_bound(limits)
            )
            checks["container_not_running_after_crash"] = (
                observation.get("post_crash_status") == "running"
            )
            checks.update(
                {
                    name: observation.get(name) is True
                    for name in (
                        "container_running",
                        "child_killed",
                        "container_survived",
                        "recovered",
                        "label_absent",
                        "name_absent",
                        "profile_running",
                        "next_preflight",
                    )
                }
            )
        case _:
            raise ValueError("unknown self-test case")
    return _failed(checks)


def _ok(outcome: CliOutcome) -> bool:
    return (
        outcome.returncode == 0
        and not outcome.timed_out
        and not outcome.stdout.truncated
    )


def _object(data: bytes) -> dict[str, JSONValue]:
    value = loads_strict(data)
    assert isinstance(value, dict)
    return value


def _inspect(data: bytes) -> dict[str, JSONValue]:
    items = _object(b'{"items":' + data + b"}").get("items")
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise ValueError("invalid self-test inspection")
    return items[0]


def _excerpt(data: bytes) -> str:
    return (
        data[:EXCERPT_BYTES]
        .decode("utf-8", "replace")
        .encode()[:EXCERPT_BYTES]
        .decode("utf-8", "ignore")
    )


def _report(report: PreflightReport) -> dict[str, JSONValue]:
    return {
        "checked_at": report.checked_at,
        "colima_profile": dict(report.colima_profile),
        "docker_server_version": report.docker_server_version,
        "image_id": report.image_id,
        "repo_digest_present": report.repo_digest_present,
        "image_env": list(report.image_env),
        "image_labels": dict(report.image_labels),
        "mountinfo_sha256": report.mountinfo_sha256,
    }


def _redacted_probe(
    result: SandboxRunResult, report: PreflightReport | None
) -> JSONValue:
    """Disclose only unchanged image values or exact approved additions.

    All other values are represented by
    SHA-256 and UTF-8 byte length. Unexpected probe fields are not published.
    """
    expected = (
        dict(item.split("=", 1) for item in report.image_env if "=" in item)
        if report
        else {}
    )
    environment = _probe(result).get("environment")
    if type(environment) is not dict:
        raw = dumps_canonical(environment)
        return {
            "invalid_environment": {
                "sha256": hashlib.sha256(raw).hexdigest(),
                "length": len(raw),
            }
        }
    redacted: dict[str, JSONValue] = {}
    for key, value in environment.items():
        allowed = (
            type(value) is str and value == expected[key]
            if key in expected
            else _allowed_extra_environment(key, value)
        )
        if allowed:
            redacted[key] = value
        else:
            raw = (
                value.encode("utf-8") if type(value) is str else dumps_canonical(value)
            )
            redacted[key] = {
                "sha256": hashlib.sha256(raw).hexdigest(),
                "length": len(raw),
            }
    return {"environment": redacted}


def _run_fields(
    result: SandboxRunResult | None,
    *,
    case_id: str = "",
    report: PreflightReport | None = None,
) -> dict[str, JSONValue]:
    if result is None:
        return {"run_result": None, "stdout_excerpt": ""}
    return {
        "run_result": {
            "run_id": result.run_id,
            "container_name": result.container_name,
            "image_id": result.image_id,
            "status": result.status.value,
            "reason": result.reason.value if result.reason else None,
            "exit_code": result.exit_code,
            "oom_killed": result.oom_killed,
            "timed_out": result.timed_out,
            "elapsed_s": result.elapsed_s,
            "started_at": result.started_at,
            "envelope_sha256": result.envelope_sha256,
            "stdout": {
                "total_bytes": result.stdout.total_bytes,
                "truncated": result.stdout.truncated,
            },
            "stderr": {
                "total_bytes": result.stderr.total_bytes,
                "truncated": result.stderr.truncated,
            },
            "result": _redacted_probe(result, report)
            if case_id == "R11"
            else result.result,
        },
        "stdout_excerpt": "" if case_id == "R11" else _excerpt(result.stdout.data),
    }


def _home_relative(value: JSONValue, home: Path) -> JSONValue:
    """Redact home-prefixed paths in structured fields and textual excerpts."""
    if type(value) is str:
        prefix = re.escape(str(home).rstrip("/"))
        return re.sub(prefix + r"(?=/|$|[:\s\"',}])", "~", value)
    if isinstance(value, list):
        return [_home_relative(item, home) for item in value]
    if isinstance(value, dict):
        return {
            str(_home_relative(key, home)): _home_relative(item, home)
            for key, item in value.items()
        }
    return value


def _publish(
    directory: Path,
    name: str,
    record: dict[str, JSONValue],
    fallback: dict[str, JSONValue],
    *,
    home: Path | None = None,
) -> bool:
    try:
        live_validation.scan_value(record)
        if home is not None:
            record = cast(dict[str, JSONValue], _home_relative(record, home))
        live_validation.scan_value(record)
    except live_validation.Refused:
        live_validation.write_exclusive(
            directory / name, dumps_canonical({**fallback, "evidence_withheld": True})
        )
        return False
    live_validation.write_exclusive(directory / name, dumps_canonical(record))
    return True


def _absence(session: SandboxSession, run_id: str) -> dict[str, JSONValue]:
    labelled = session.diagnostic(ps_label_argv(_HARNESS_FILTER))
    named = session.diagnostic(ps_name_argv(container_name(run_id)))
    return {
        "harness_absent": _ok(labelled) and not labelled.stdout.data.strip(),
        "name_absent": _ok(named) and not named.stdout.data.strip(),
    }


def _inventory(
    session: SandboxSession, report: PreflightReport
) -> dict[str, JSONValue]:
    docker = session.diagnostic(("version", "--format", "{{json .}}"))
    colima = session.diagnostic(("version",), colima=True)
    listed = session.diagnostic(colima_list_argv(), colima=True)
    profiles = (
        [_object(line) for line in listed.stdout.data.splitlines() if line.strip()]
        if _ok(listed)
        else []
    )
    profile = next((p for p in profiles if p.get("name") == session.cli.profile), {})
    versions: dict[str, JSONValue] = {}
    if _ok(docker):
        raw = _object(docker.stdout.data)
        for component in ("Client", "Server"):
            value = raw.get(component)
            if isinstance(value, dict):
                versions[component] = {
                    k: value[k]
                    for k in (
                        "Version",
                        "ApiVersion",
                        "Os",
                        "Arch",
                        "MinAPIVersion",
                        "GitCommit",
                    )
                    if k in value
                }
    info = session.cli.socket_path.lstat()
    observation: dict[str, JSONValue] = {
        "docker_version": versions,
        "colima_version": _excerpt(colima.stdout.data),
        "colima_profile": profile,
        "socket": {
            "path": str(session.cli.socket_path),
            "exists": True,
            "is_socket": stat.S_ISSOCK(info.st_mode),
        },
        "preflight": _report(report),
        "inventory_verified": _ok(docker)
        and _ok(colima)
        and _ok(listed)
        and stat.S_ISSOCK(info.st_mode),
    }
    observation["inventory_verified"] = _inventory_valid(observation)
    return observation


def _negative_create_argv(run_id: str, pin: ImagePin) -> tuple[str, ...]:
    """Self-test ONLY: never started; the production builder remains unchanged."""
    args = list(create_argv(run_id, pin))
    args.remove("--read-only")
    index = args.index(pin.image_id)
    args[index:index] = ["--label", "mb.selftest=negative"]
    return tuple(args)


def _vm_mount_observations(session: SandboxSession) -> dict[str, JSONValue]:
    outcome = session.diagnostic(colima_mounts_argv(session.cli.profile), colima=True)
    if not _ok(outcome):
        raise ValueError("VM mount observation unavailable")
    mounts = parse_mountinfo(outcome.stdout.data.decode("utf-8", "strict"))
    return {
        "vm_mountinfo_sha256": hashlib.sha256(outcome.stdout.data).hexdigest(),
        "vm_mounts": [cast(JSONValue, asdict(mount)) for mount in mounts],
        "vm_mounts_verified": any(m.mount_point == "/" for m in mounts)
        and not host_share_mounts(mounts, home=session.cli.home),
        "cidata_contents": "UNVERIFIED: mount metadata recorded; contents not read",
    }


def _inspection_values(inspected: Mapping[str, object]) -> dict[str, JSONValue]:
    fields: dict[str, JSONValue] = {}
    for path in (
        "Config.Healthcheck",
        "HostConfig.SecurityOpt",
        "HostConfig.RestartPolicy",
        "HostConfig.Tmpfs",
        "HostConfig.Ulimits",
        *_EMPTY_FIELDS,
    ):
        value: object = inspected
        absent = False
        for key in path.split("."):
            if not isinstance(value, Mapping) or key not in value:
                absent = True
                break
            value = value[key]
        fields[path] = {
            "shape": "absent"
            if absent
            else "null"
            if value is None
            else "empty"
            if value is False or (isinstance(value, (list, dict, str)) and not value)
            else "nonempty",
            "value": None if absent else cast(JSONValue, value),
        }
    return fields


def _inspect_policy(
    session: SandboxSession, pin: ImagePin, report: PreflightReport
) -> dict[str, JSONValue]:
    observation: dict[str, JSONValue] = {}
    for negative in (False, True):
        run_id = new_run_id()
        prefix = "negative" if negative else "positive"
        try:
            args = (
                _negative_create_argv(run_id, pin)
                if negative
                else create_argv(run_id, pin)
            )
            created = session.create_container(args)
            if not _ok(created):
                raise ValueError("self-test creation failed")
            inspected_outcome = session.diagnostic(inspect_argv(container_name(run_id)))
            if not _ok(inspected_outcome):
                raise ValueError("self-test inspection failed")
            inspected = _inspect(inspected_outcome.stdout.data)
            observation[prefix + "_mismatches"] = list(
                compare_container_config(
                    inspected, run_id=run_id, pin=pin, report=report
                )
            )
            observation[prefix + "_fields"] = _inspection_values(inspected)
        finally:
            session.remove_container(run_id)
        absent = _absence(session, run_id)
        observation[prefix + "_removed"] = all(v is True for v in absent.values())
        if observation[prefix + "_removed"] is not True:
            raise SandboxCleanupError("self-test removal could not be verified", False)
    return observation


class _Child(Protocol):
    pid: int

    def poll(self) -> int | None: ...
    def stop(self, grace_s: float) -> None: ...
    def stderr_excerpt(self) -> str: ...


class _HarnessChild:
    """Bound stderr in memory while continually draining the trusted child."""

    def __init__(self, cli: CliConfig, cwd: Path, run_id: str) -> None:
        self.process = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "model_benchmarks.sandbox_selftest",
                "--execute",
                "--internal-r13-child",
                run_id,
            ],
            cwd=cwd,
            env={"PATH": cli.path_env, "HOME": str(cli.home)},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        self.pid = self.process.pid
        self._stderr = bytearray()
        self._reader = threading.Thread(target=self._drain, daemon=True)
        self._reader.start()

    def _drain(self) -> None:
        assert self.process.stderr is not None
        with self.process.stderr as stream:
            while chunk := stream.read(4096):
                self._stderr.extend(chunk[: max(0, EXCERPT_BYTES - len(self._stderr))])

    def poll(self) -> int | None:
        return self.process.poll()

    def stop(self, grace_s: float) -> None:
        if self.process.poll() is None:
            with suppress(ProcessLookupError):
                os.killpg(self.pid, signal.SIGKILL)
        self.process.wait(timeout=grace_s + TOLERANCE_S)
        self._reader.join(timeout=grace_s)

    def stderr_excerpt(self) -> str:
        return _excerpt(bytes(self._stderr))


def _orphan_client_pid(child_pid: int, session: SandboxSession) -> int | None:
    # UNVERIFIED: macOS comm spelling/parent linkage; optional observation only.
    outcome = invoke_cli(
        ("/bin/ps",),
        ("-axo", "pid=,ppid=,pgid=,comm="),
        env={"PATH": session.cli.path_env},
        stdin=b"",
        cwd=session.config_dir,
        timeout_s=session.limits.cli_timeout_s,
        grace_s=session.limits.termination_grace_s,
        stdout_cap=MIB,
        stderr_cap=EXCERPT_BYTES,
    )
    if _ok(outcome):
        for line in outcome.stdout.data.decode("utf-8", "replace").splitlines():
            fields = line.split(maxsplit=3)
            if len(fields) == 4 and all(s.isdecimal() for s in fields[:3]):
                pid, parent, group = map(int, fields[:3])
                if (
                    parent == child_pid
                    and group == pid
                    and Path(fields[3]).name == "docker"
                ):
                    return pid
    return None


def _pid_exited(pid: int | None) -> bool | None:
    if pid is None:
        return None
    try:
        os.kill(pid, 0)  # Observation only: never signal this possibly reused PID.
    except ProcessLookupError:
        return True
    except PermissionError:
        return None
    return False


def _r13(
    session: SandboxSession,
    pin: ImagePin,
    cwd: Path,
    run_id: str,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, JSONValue]:
    started = clock()
    observation: dict[str, JSONValue] = {"bound_s": r13_bound(session.limits)}
    child: _Child = _HarnessChild(session.cli, cwd, run_id)
    orphan_pid: int | None = None
    try:
        deadline = started + R13_POLL_S
        for _ in range(int(R13_POLL_S / 0.1) + 1):
            if child.poll() is not None:
                observation["child_exited_early"] = True
                break
            listed = session.diagnostic(ps_label_argv("mb.run=" + run_id))
            if _ok(listed) and listed.stdout.data.strip():
                inspected = session.diagnostic(inspect_argv(container_name(run_id)))
                if _ok(inspected):
                    state = _inspect(inspected.stdout.data).get("State")
                    if isinstance(state, dict) and state.get("Status") == "running":
                        observation["container_running"] = True
                        with suppress(OSError, SandboxRefusedError):
                            orphan_pid = _orphan_client_pid(child.pid, session)
                        break
            if clock() >= deadline:
                break
            time.sleep(0.1)
    finally:
        try:
            child.stop(session.limits.termination_grace_s)
            observation["child_killed"] = child.poll() == -signal.SIGKILL
            observation["child_stderr_excerpt"] = child.stderr_excerpt()
            survived = session.diagnostic(ps_label_argv("mb.run=" + run_id))
            exists = _ok(survived) and bool(survived.stdout.data.strip())
            observation["post_crash_status"] = None
            if exists:
                inspected = session.diagnostic(inspect_argv(container_name(run_id)))
                if _ok(inspected):
                    state = _inspect(inspected.stdout.data).get("State")
                    if isinstance(state, dict):
                        observation["post_crash_status"] = state.get("Status")
            observation["container_survived"] = (
                exists and observation["post_crash_status"] == "running"
            )
        finally:
            # Recovery, even after early child exit or failed polling, must use
            # a NEW session; no preflight while the expected leftover exists.
            with SandboxSession(
                session.cli, pin=pin, limits=session.limits
            ) as recovery:
                removed = recovery.recover()
                observation["removed_ids"] = list(removed)
                observation["recovered"] = bool(removed)
                absence = _absence(recovery, run_id)
                observation["label_absent"] = absence["harness_absent"]
                observation["name_absent"] = absence["name_absent"]
                # Label loss must never allow a named survivor to be forgotten.
                if not all(v is True for v in absence.values()):
                    recovery.remove_container(run_id)
                    raise SandboxCleanupError(
                        "crash recovery absence unverified", False
                    )
                listed = recovery.diagnostic(colima_list_argv(), colima=True)
                profiles = (
                    [
                        _object(line)
                        for line in listed.stdout.data.splitlines()
                        if line.strip()
                    ]
                    if _ok(listed)
                    else []
                )
                observation["profile_running"] = any(
                    p.get("name") == session.cli.profile
                    and p.get("status") == "Running"
                    for p in profiles
                )
                recovery.preflight()
                observation["next_preflight"] = True
    observation["elapsed_s"] = clock() - started
    observation["orphan_client_pid"] = orphan_pid
    observation["orphan_client_exited"] = _pid_exited(orphan_pid)
    observation["orphan_observation_note"] = (
        "unavailable if PID undiscovered; "
        "PID reuse/zombies can make existence inconclusive"
    )
    return observation


def _payload(case_id: str, cli: CliConfig, cwd: Path) -> JSONValue:
    if case_id == "R01":
        return {"interpreter": CONTAINER_PYTHON}
    if case_id == "R04":
        return {"repo_path": str(cwd), "home_path": str(cli.home)}
    if case_id == "R10":
        return {
            "nested": {"unicode": "café 海", "items": [None, True, {"number": 1.25}]}
        }
    return {}


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _execute(
    *,
    cli: CliConfig,
    pin: ImagePin | None,
    limits: SandboxLimits,
    results_root: Path,
    cwd: Path,
    clock: Callable[[], datetime] = _utcnow,
    run_id: str | None = None,
    case_ids: Sequence[str] = tuple(CASES),
    repetition_counts: Mapping[str, int] | None = None,
) -> int:
    """Injected execution seam; tests use only a fake CLI and synthetic pin."""
    try:
        live_validation.check_project_root(cwd)
    except OSError, ValueError, live_validation.Refused:
        print("Sandbox self-test refused: project root required")
        return 2
    if (
        not case_ids
        or len(set(case_ids)) != len(case_ids)
        or any(c not in CASES for c in case_ids)
    ):
        raise ValueError("invalid self-test case selection")
    counts = {
        c: repetitions(c)
        if repetition_counts is None
        else repetition_counts.get(c, repetitions(c))
        for c in case_ids
    }
    if any(type(n) is not int or n <= 0 for n in counts.values()):
        raise ValueError("invalid self-test repetition count")
    suite_id = new_run_id() if run_id is None else run_id
    container_name(suite_id)  # Validate before creating any directory.
    now = clock()
    if now.tzinfo is None or now.utcoffset() != UTC.utcoffset(now):
        raise ValueError("self-test clock must be UTC")
    directory = results_root / (now.strftime("%Y%m%dT%H%M%SZ") + "-" + suite_id)
    live_validation.check_ancestors(directory)
    results_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.mkdir(mode=0o700)  # Exclusive: never adopt/overwrite an earlier run.
    directory.chmod(0o700)
    started = time.monotonic()
    entries = [(c, r) for c in case_ids for r in range(1, counts[c] + 1)]
    verdicts: dict[str, JSONValue] = {}
    withheld: list[JSONValue] = []
    report: PreflightReport | None = None
    inventory: dict[str, JSONValue] = {}
    recovered: list[str] = []
    stop_reason: str | None = "image pin unset" if pin is None else None
    stop_detail: str | None = None
    fatal_cleanup = False

    def record(
        case_id: str,
        repetition: int,
        verdict: str,
        *,
        reason: str | None = None,
        failed: list[str] | None = None,
        result: SandboxRunResult | None = None,
        observation: dict[str, JSONValue] | None = None,
    ) -> None:
        name = f"{case_id}-{repetition:02d}.json"
        safe: dict[str, JSONValue] = {
            "case_id": case_id,
            "repetition": repetition,
            "verdict": "FAIL",
            "failed_checks": ["credential_tripwire"],
            "reason": "unsafe evidence withheld",
        }
        # Scan original evidence before either R11 hashing or home-path
        # replacement. Include full bounded captures, not just the excerpt.
        try:
            live_validation.scan_value(
                {
                    "observation": observation,
                    "run_result": asdict(result) if result is not None else None,
                    "stdout": result.stdout.data.decode("utf-8", "replace")
                    if result is not None
                    else "",
                    "stderr": result.stderr.data.decode("utf-8", "replace")
                    if result is not None
                    else "",
                }
            )
        except live_validation.Refused:
            _publish(directory, name, {**safe, "evidence_withheld": True}, safe)
            withheld.append(name)
            verdicts[f"{case_id}-{repetition:02d}"] = "FAIL"
            return
        obj: dict[str, JSONValue] = {
            "case_id": case_id,
            "repetition": repetition,
            "verdict": verdict,
            "reason": reason,
            "failed_checks": list(failed or []),
            **_run_fields(result, case_id=case_id, report=report),
            "observation": observation or {},
        }
        if not _publish(directory, name, obj, safe, home=cli.home):
            withheld.append(name)
            verdict = "FAIL"
        verdicts[f"{case_id}-{repetition:02d}"] = verdict

    if pin is not None:
        try:
            with SandboxSession(cli, pin=pin, limits=limits) as session:
                try:
                    recovered = list(session.recover())
                    report = session.preflight()
                except SandboxRefusedError as error:
                    stop_reason = error.reason.value
                    # Runtime refusal details are fixed category strings, never
                    # CLI output or interpolated image/configuration contents.
                    stop_detail = error.detail
                if stop_reason is None:
                    inventory = (
                        _inventory(session, report)
                        if report is not None and "R01" in case_ids
                        else {}
                    )
                    for case_id, repetition in entries:
                        result: SandboxRunResult | None = None
                        observation: dict[str, JSONValue] = {}
                        probe_id = new_run_id()
                        try:
                            if case_id == "R13":
                                observation = _r13(session, pin, cwd, probe_id)
                                payload = None
                            else:
                                payload = _payload(case_id, cli, cwd)
                                try:
                                    result = session.run(
                                        SandboxEnvelope(
                                            probe_id, PROGRAMS[case_id], payload
                                        )
                                    )
                                except SandboxRefusedError as error:
                                    # R12 must retain the real inspection shape
                                    # even when the normal comparison refused it.
                                    if case_id != "R12" or error.reason not in {
                                        RefusalReason.CONFIG_MISMATCH,
                                        RefusalReason.NETWORK_NOT_NONE,
                                    }:
                                        raise
                                    observation["normal_run_refusal"] = (
                                        error.reason.value
                                    )
                                if case_id == "R01":
                                    observation = inventory.copy()
                                if case_id == "R02" and report is not None:
                                    observation.update(_vm_mount_observations(session))
                                if case_id == "R11":
                                    observation["environment_allowance_rules"] = dict(
                                        _ENVIRONMENT_ALLOWANCE
                                    )
                                    environment = _probe(result).get("environment")
                                    observation["observed_keys"] = (
                                        cast(JSONValue, sorted(environment))
                                        if isinstance(environment, dict)
                                        else None
                                    )
                                if case_id == "R12":
                                    assert report is not None
                                    observation.update(
                                        _inspect_policy(session, pin, report)
                                    )
                            absent = _absence(session, probe_id)
                            observation["cleanup"] = absent
                            if not all(v is True for v in absent.values()):
                                session.remove_container(probe_id)
                                raise SandboxCleanupError(
                                    "post-probe absence unverified", False
                                )
                            failed = evaluate_case(
                                case_id,
                                result,
                                observation,
                                limits=limits,
                                report=report,
                                payload=payload,
                            )
                            record(
                                case_id,
                                repetition,
                                "FAIL" if failed else "PASS",
                                failed=failed,
                                result=result,
                                observation=observation,
                            )
                        except SandboxCleanupError as error:
                            record(
                                case_id,
                                repetition,
                                "FAIL",
                                reason="cleanup_failed",
                                failed=["cleanup_failed"],
                                result=result,
                                observation={"vm_stopped": error.vm_stopped},
                            )
                            fatal_cleanup = True
                            stop_reason = "cleanup_failed"
                            break
                        except Exception as error:
                            reason = (
                                error.reason.value
                                if isinstance(error, SandboxRefusedError)
                                else "selftest_error"
                            )
                            record(
                                case_id,
                                repetition,
                                "FAIL",
                                reason=reason,
                                failed=[reason],
                                result=result,
                                observation=observation,
                            )
        except SandboxCleanupError as error:
            fatal_cleanup = True
            stop_reason = "cleanup_failed"
            if entries and not verdicts:
                case_id, repetition = entries[0]
                record(
                    case_id,
                    repetition,
                    "FAIL",
                    reason="cleanup_failed",
                    failed=["cleanup_failed"],
                    observation={"vm_stopped": error.vm_stopped},
                )
        except Exception:
            stop_reason = "selftest_error"
            if entries and not verdicts:
                case_id, repetition = entries[0]
                record(
                    case_id,
                    repetition,
                    "FAIL",
                    reason=stop_reason,
                    failed=[stop_reason],
                )
    for case_id, repetition in entries:
        if f"{case_id}-{repetition:02d}" not in verdicts:
            record(
                case_id,
                repetition,
                "NOT_RUN",
                reason=stop_reason or "execution_stopped",
            )
    totals = {
        v: sum(item == v for item in verdicts.values())
        for v in ("PASS", "FAIL", "NOT_RUN")
    }
    exit_code = 1 if totals["FAIL"] or fatal_cleanup else 3 if totals["NOT_RUN"] else 0
    per_case: dict[str, JSONValue] = {}
    for case_id in case_ids:
        values = [verdicts[f"{case_id}-{r:02d}"] for r in range(1, counts[case_id] + 1)]
        per_case[case_id] = (
            "FAIL" if "FAIL" in values else "NOT_RUN" if "NOT_RUN" in values else "PASS"
        )
    summary: dict[str, JSONValue] = {
        "run_id": suite_id,
        "counts": cast(JSONValue, totals),
        "per_case_verdicts": per_case,
        "repetition_verdicts": verdicts,
        "limits": cast(JSONValue, asdict(limits)),
        "tolerance_s": TOLERANCE_S,
        "run_bound_s": run_bound(limits),
        "r13_bound_s": r13_bound(limits),
        "pin": cast(JSONValue, asdict(pin)) if pin else None,
        "preflight": _report(report) if report else None,
        "tool_versions": inventory,
        "recovered_ids": cast(JSONValue, recovered),
        "elapsed_s": time.monotonic() - started,
        "exit_code": exit_code,
        "withheld_records": withheld,
        "stop_reason": stop_reason,
        "stop_detail": stop_detail,
    }
    if not _publish(
        directory,
        "summary.json",
        summary,
        {
            "run_id": suite_id,
            "counts": cast(JSONValue, totals),
            "per_case_verdicts": per_case,
            "repetition_verdicts": verdicts,
            "exit_code": 1,
            "reason": "unsafe summary evidence withheld",
            "withheld_records": [*withheld, "summary.json"],
        },
        home=cli.home,
    ):
        exit_code = 1
    print(
        f"Sandbox self-test: PASS={totals['PASS']} FAIL={totals['FAIL']} "
        f"NOT_RUN={totals['NOT_RUN']}; exit={exit_code}"
    )
    return exit_code


def _internal_child(run_id: str) -> int:
    try:
        container_name(run_id)
        live_validation.check_project_root(Path.cwd())
    except OSError, ValueError, live_validation.Refused:
        return 2
    cli, pin = CliConfig.default(), ImagePin.from_constants()
    if pin is None:
        return 3
    with SandboxSession(
        cli, pin=pin, limits=replace(SandboxLimits(), run_timeout_s=120)
    ) as session:
        session.run(SandboxEnvelope(run_id, R08_PROGRAM, {}))
    return 1  # A healthy R13 child is SIGKILLed before reaching this line.


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Explicit restricted-sandbox acceptance self-test"
    )
    parser.add_argument(
        "--execute", action="store_true", help="run trusted probes inside the sandbox"
    )
    parser.add_argument("--internal-r13-child", help=argparse.SUPPRESS)
    try:
        args = parser.parse_args(argv)
    except SystemExit as error:
        return int(error.code) if isinstance(error.code, int) else 2
    if args.internal_r13_child is not None:
        if not args.execute:
            return 2
        return _internal_child(args.internal_r13_child)
    if not args.execute:
        for case_id, description in CASES.items():
            print(f"{case_id}: {description}; repetitions={repetitions(case_id)}")
        print(f"Evidence: {RESULTS_RELATIVE}/<UTC timestamp>-<run_id>/ (not executed)")
        return 2
    try:
        cwd = Path.cwd()
        live_validation.check_project_root(cwd)
    except OSError, ValueError, live_validation.Refused:
        print("Sandbox self-test refused: project root required")
        return 2
    try:
        return _execute(
            cli=CliConfig.default(),
            pin=ImagePin.from_constants(),
            limits=SandboxLimits(),
            cwd=cwd,
            results_root=cwd / RESULTS_RELATIVE,
        )
    except Exception:
        print("Sandbox self-test stopped: evidence incomplete")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
