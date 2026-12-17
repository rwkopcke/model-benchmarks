"""Explicit, single-invocation M2e operation; never imported by the normal CLI.

Auxiliary records are operational evidence, not a benchmark record contract.
Only ``main`` selects production paths/transport. Tests inject synthetic paths
and a simulated transport into ``run``. See docs/live-validation-m2e.md.
"""

import argparse
import fcntl
import os
import re
import stat
import time
import tomllib
import uuid
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager, suppress
from datetime import UTC, datetime
from decimal import Decimal, localcontext
from pathlib import Path
from typing import TYPE_CHECKING, cast

from model_benchmarks.adapter import (
    ChargeStatus,
    ExchangeFinding,
    FailureCategory,
    Fidelity,
    IdentityMatch,
    ModelRequest,
    ModelTransport,
    ResponseClassification,
    compare_identity,
)
from model_benchmarks.credentials import BearerCredential, load_bearer_credential
from model_benchmarks.exchange import ExchangeRecord, dump_exchange, load_exchange
from model_benchmarks.jsonio import (
    JSONValue,
    decode_decimal,
    dumps_canonical,
    encode_timestamp,
    has_credential_value_pattern,
    loads_strict,
    sha256_hex,
)
from model_benchmarks.schema import (
    EvidenceStatus,
    MeasurementStatus,
    ModelConfiguration,
    ObservedText,
)

if TYPE_CHECKING:
    from model_benchmarks.openrouter import OpenRouterAdapter

MODEL = "mistralai/mistral-small-3.2-24b-instruct"
MODEL_ALIAS = "mistralai/mistral-small-3.2-24b-instruct-2506"
PROVIDER = "Parasail"
PROMPT = "Reply with exactly: OK"
APPROVED_MODELS = frozenset({MODEL})
ALIASES = {MODEL: frozenset({MODEL_ALIAS})}
TOTAL_BUDGET = Decimal("0.10")
ATTEMPT_CEILING = Decimal("0.01")
RESULTS_RELATIVE = Path("results/live-validation/m2e")
OWNER: dict[str, JSONValue] = {"owner": "model-benchmarks M2e live validation"}
TRANSIENT = frozenset(
    {
        FailureCategory.RATE_LIMITED,
        FailureCategory.PROVIDER_UNAVAILABLE,
        FailureCategory.SERVER_ERROR,
        FailureCategory.UPSTREAM_TIMEOUT,
    }
)
CRITERIA = (
    "http_success",
    "verified_https",
    "complete_response",
    "completed",
    "answer_exactly_ok",
    "reported_model",
    "reported_provider",
    "generation_id_when_supplied",
    "input_tokens_reported",
    "output_tokens_reported",
    "token_accounting_valid",
    "output_within_limit",
    "reported_cost",
    "not_byok",
    "exchange_round_trip",
    "no_secret_exposure",
    "no_ca_override",
    "credential_pattern_scan",
    "frozen_request",
    "safe_publication",
)


class Refused(Exception):
    """Fixed diagnostics only; underlying exception text is never published."""


def frozen_body() -> dict[str, JSONValue]:
    return {
        "model": MODEL,
        "messages": [{"role": "user", "content": PROMPT}],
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


def frozen_request() -> ModelRequest:
    body = frozen_body()
    configuration = ModelConfiguration(
        provider="openrouter",
        adapter="openrouter",
        requested_model=MODEL,
        parameters={
            "output_token_limit": 16,
            "temperature": 0,
            "provider": body["provider"],
        },
        runtime_model=ObservedText(
            status=EvidenceStatus.UNAVAILABLE, reason="not independently verified"
        ),
    )
    # Domain-separated operational linkage; this is not a B1 assignment/trial.
    return ModelRequest(
        assignment_text=PROMPT,
        prompt_bytes=PROMPT.encode(),
        prompt_sha256=sha256_hex(PROMPT.encode()),
        assignment_fingerprint=sha256_hex(b"M2e assignment\0" + PROMPT.encode()),
        benchmark_fingerprint=sha256_hex(b"MB-M2E-001 operational validation"),
        configuration=configuration,
        configuration_fingerprint=configuration.configuration_fingerprint(),
    )


def config_fingerprint() -> str:
    return sha256_hex(
        dumps_canonical(
            {"body": frozen_body(), "alias": MODEL_ALIAS, "provider": PROVIDER}
        )
    )


def check_environment(environment: Mapping[str, str]) -> None:
    forbidden = {
        "ssl_cert_file",
        "ssl_cert_dir",
        "sslkeylogfile",
        "https_proxy",
        "http_proxy",
        "all_proxy",
    }
    if any(key.lower() in forbidden for key in environment):
        raise Refused("environment override refused")


def check_project_root(cwd: Path) -> None:
    with (cwd / "pyproject.toml").open("rb") as stream:
        project = tomllib.load(stream)
    if project.get("project", {}).get("name") != "model-benchmarks":
        raise Refused("project root required")


def scan_text(text: str, credential: BearerCredential | None = None) -> None:
    # The shared matcher is prefix-based. Search candidate starts so embedded
    # patterns (including multiline private-key text) receive the same policy.
    if credential is not None and credential.contains_secret(text):
        raise Refused("unsafe evidence withheld")
    for match in re.finditer(
        r"sk-|ghp_|github_pat_|AKIA|Bearer |-----BEGIN", text, re.IGNORECASE
    ):
        if has_credential_value_pattern(text[match.start() :]):
            raise Refused("unsafe evidence withheld")


def scan_value(value: object, credential: BearerCredential | None = None) -> None:
    if isinstance(value, str):
        scan_text(value, credential)
    elif isinstance(value, Mapping):
        for key, item in value.items():
            scan_value(key, credential)
            scan_value(item, credential)
    elif isinstance(value, (list, tuple)):
        for item in value:
            scan_value(item, credential)


def sync_directory(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_exclusive(
    path: Path, data: bytes, credential: BearerCredential | None = None
) -> None:
    """Scan canonical JSON before opening; publish once, fsync file and parent."""
    scan_text(data.decode("utf-8"), credential)
    scan_value(loads_strict(data), credential)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    sync_directory(path.parent)


def check_owned(path: Path, *, directory: bool) -> None:
    info = path.lstat()
    expected = stat.S_ISDIR if directory else stat.S_ISREG
    if (
        not expected(info.st_mode)
        or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != (0o700 if directory else 0o600)
        or (not directory and info.st_nlink != 1)
    ):
        raise Refused("unsafe evidence ownership or permissions")


def check_ancestors(path: Path) -> None:
    if not path.is_absolute() or ".." in path.parts:
        raise Refused("absolute evidence path required")
    for parent in reversed(path.parents):
        if parent.is_symlink():
            raise Refused("symbolic link in evidence path")


def initialize_root(root: Path) -> None:
    check_ancestors(root)
    # Ancestors are trusted local project directories; never repair an existing
    # root or adopt an unmarked directory. A bootstrap crash therefore stops.
    root.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        os.mkdir(root, 0o700)
    except FileExistsError:
        check_owned(root, directory=True)
    else:
        write_exclusive(root / "owner.json", dumps_canonical(OWNER))
        sync_directory(root.parent)
    check_owned(root / "owner.json", directory=False)
    if (root / "owner.json").read_bytes() != dumps_canonical(OWNER):
        raise Refused("evidence owner marker invalid")


@contextmanager
def locked_root(root: Path) -> Generator[None]:
    initialize_root(root)
    lock = root / "lock"
    try:
        fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        sync_directory(root)
    except FileExistsError:
        check_owned(lock, directory=False)
        fd = os.open(lock, os.O_RDWR | os.O_NOFOLLOW)
    try:
        check_owned(lock, directory=False)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def read_operational(path: Path) -> dict[str, JSONValue]:
    check_owned(path, directory=False)
    data = path.read_bytes()
    obj = loads_strict(data)
    if dumps_canonical(obj) != data:
        raise Refused("noncanonical operational evidence")
    scan_value(obj)
    return cast(dict[str, JSONValue], obj)


def budget_state(spent: Decimal) -> dict[str, JSONValue]:
    with localcontext() as context:
        context.prec = 200  # Three bounded 64-integer/64-fraction digit costs.
        return {
            "authorized_usd": str(TOTAL_BUDGET),
            "accounted_usd": format(spent, "f"),
            "remaining_usd": format(TOTAL_BUDGET - spent, "f"),
            "per_attempt_ceiling_usd": str(ATTEMPT_CEILING),
        }


def check_state(root: Path, attempt: int) -> Decimal:
    names = {entry.name for entry in root.iterdir()}
    allowed = {"owner.json", "lock", "attempt-1", "attempt-2", "attempt-3"}
    if names - allowed:
        raise Refused("unrecognized evidence entry")
    attempts = sorted(name for name in names if name.startswith("attempt-"))
    for name in names:
        check_owned(root / name, directory=name.startswith("attempt-"))
    if len(attempts) >= 3 or attempt != len(attempts) + 1:
        raise Refused("attempt allowance or sequence refused")
    if attempts != [f"attempt-{n}" for n in range(1, len(attempts) + 1)]:
        raise Refused("attempt sequence invalid")
    spent = Decimal(0)
    for name in attempts:
        directory = root / name
        for entry in directory.iterdir():
            if entry.name not in {
                "pre-submission.json",
                "outcome.json",
                "exchange.json",
                "supervisor-termination.json",
                "publication-failure.json",
            }:
                raise Refused("unrecognized attempt entry")
            check_owned(entry, directory=False)
        if any(
            (directory / name).exists()
            for name in ("supervisor-termination.json", "publication-failure.json")
        ):
            raise Refused("termination or publication failure requires stop")
        pre = read_operational(directory / "pre-submission.json")
        if pre.get("frozen_config_sha256") != config_fingerprint():
            raise Refused("frozen configuration changed")
        outcome = read_operational(directory / "outcome.json")
        if (
            outcome.get("success") is not False
            or outcome.get("stop_required") is not False
        ):
            raise Refused("prior outcome requires stop")
        # Recoverable outcomes must have complete, strictly validated evidence.
        record = load_exchange((directory / "exchange.json").read_bytes())
        recovered = assess_exchange(record)
        charge = decode_decimal(cast(str, recovered["accounted_charge_usd"]), "charge")
        before = budget_state(spent)
        with localcontext() as context:
            context.prec = 200
            spent += charge
        recovered["budget_before"] = before
        recovered["budget_after"] = budget_state(spent)
        if (
            recovered["stop_required"] is not False
            or dumps_canonical(pre.get("budget_before")) != dumps_canonical(before)
            or dumps_canonical(outcome) != dumps_canonical(recovered)
        ):
            raise Refused("prior outcome or budget chain verification failed")
    with localcontext() as context:
        context.prec = 200
        if TOTAL_BUDGET - spent < ATTEMPT_CEILING:
            raise Refused("remaining conservative budget insufficient")
    return spent


def read_assessment(path: Path | None, attempt: int) -> dict[str, JSONValue] | None:
    if path is None:
        if attempt > 1:
            raise Refused("orchestrator assessment required")
        return None
    # Bounded read also prevents oversized files changing between stat/read.
    if path.is_symlink() or not path.is_file():
        raise Refused("assessment must be a regular text file")
    with path.open("rb") as stream:
        data = stream.read(8193)
    if len(data) > 8192:
        raise Refused("assessment exceeds 8 KiB")
    text = data.decode("utf-8")
    if not text.strip():
        raise Refused("assessment is empty")
    scan_text(text)
    return {"text": text, "sha256": sha256_hex(data)}


def verify_exchange(
    record: ExchangeRecord, credential: BearerCredential | None = None
) -> bytes:
    data = dump_exchange(record)
    if dump_exchange(load_exchange(data)) != data:
        raise Refused("exchange verification failed")
    request = frozen_request()
    if (
        record.request.body != dumps_canonical(frozen_body())
        or record.requested.configuration_fingerprint
        != request.configuration_fingerprint
        or record.requested.model != MODEL
        or record.requested.prompt_sha256 != request.prompt_sha256
        or record.requested.output_token_limit != 16
        or record.request.host != "openrouter.ai"
        or record.request.port != 443
        or record.request.path != "/api/v1/chat/completions"
    ):
        raise Refused("exchange request deviates from frozen configuration")
    scan_value(record.to_json_obj(), credential)
    if record.response.body is not None:
        text = record.response.body.decode("utf-8", errors="replace")
        scan_text(text, credential)
        if text.lstrip().startswith("{"):
            scan_value(loads_strict(text, parse_float_decimal=True), credential)
    return data


def valid_token_accounting(record: ExchangeRecord, usage: object) -> bool:
    """Validate supplied raw counts before normalization can discard them.

    Approved Correction-1 exception: TOKEN_ACCOUNTING_INVALID also denotes
    missing optional counts in the accepted adapter. Permit that finding only
    when all supplied counts are valid and at least one optional count is absent.
    Every other token finding is blocking, including for transient failures.
    """
    if not isinstance(usage, dict):
        return False
    parents: dict[str, int] = {}
    for wire_name, measurement in (
        ("prompt_tokens", record.usage.input),
        ("completion_tokens", record.usage.output),
    ):
        raw = usage.get(wire_name)
        if (
            measurement.status is not MeasurementStatus.REPORTED
            or type(measurement.value) is not int
            or measurement.value < 0
            or type(raw) is not int
            or raw != measurement.value
        ):
            return False
        parents[wire_name] = raw
    missing_optional = "total_tokens" not in usage
    if not missing_optional:
        total = usage["total_tokens"]
        if type(total) is not int or total != sum(parents.values()):
            return False
    for details_name, count_name, parent_name in (
        ("prompt_tokens_details", "cached_tokens", "prompt_tokens"),
        ("completion_tokens_details", "reasoning_tokens", "completion_tokens"),
    ):
        if details_name not in usage:
            missing_optional = True
            continue
        details = usage[details_name]
        if not isinstance(details, dict):
            return False
        if count_name not in details:
            missing_optional = True
            continue
        value = details[count_name]
        if type(value) is not int or not 0 <= value <= parents[parent_name]:
            return False
    for finding in record.findings:
        if finding.name.startswith("TOKEN_") and not (
            finding is ExchangeFinding.TOKEN_ACCOUNTING_INVALID and missing_optional
        ):
            return False
    return True


def assess_exchange(
    record: ExchangeRecord, credential: BearerCredential | None = None
) -> dict[str, JSONValue]:
    """Fail closed: only the four named transients can permit reassessment."""
    data = verify_exchange(record, credential)
    reported: dict[str, object] = {}
    if record.response.body is not None:
        # verify_exchange has already validated/scanned object-shaped JSON.
        text = record.response.body.decode("utf-8", errors="replace")
        if text.lstrip().startswith("{"):
            reported = cast(
                dict[str, object], loads_strict(text, parse_float_decimal=True)
            )
    generation_supplied = reported.get("id") is not None
    raw_usage = reported.get("usage")
    accounting_valid = valid_token_accounting(record, raw_usage)
    is_byok = raw_usage.get("is_byok") if isinstance(raw_usage, dict) else None
    identity = compare_identity(
        MODEL,
        record.identity.reported_model,
        aliases=ALIASES,
        reported_provider=record.identity.reported_provider,
        generation_id=record.identity.generation_id,
    )
    normalized = record.normalized
    actual = record.cost.record.actual
    byok = ExchangeFinding.COST_EXCLUDES_UPSTREAM in record.findings
    reported_cost: str | None = None
    if (
        actual.status is MeasurementStatus.REPORTED
        and isinstance(actual.value, Decimal)
        and not byok
        and ExchangeFinding.COST_INVALID not in record.findings
    ):
        cost_valid = True
        charge = actual.value
        reported_cost = format(actual.value, "f")
    else:
        cost_valid = False
        charge = ATTEMPT_CEILING
    failure = record.failure
    charge_status = (
        failure.charge_status
        if failure is not None
        else ChargeStatus.REPORTED
        if cost_valid
        else ChargeStatus.UNKNOWN
    )

    def status(value: bool | None) -> str:
        return "unavailable" if value is None else "pass" if value else "fail"

    def tokens(which: str) -> bool:
        measurement = getattr(record.usage, which)
        return (
            measurement.status is MeasurementStatus.REPORTED
            and type(measurement.value) is int
        )

    criteria: dict[str, JSONValue] = {
        # Production RestrictedHTTPSTransport only returns HTTP evidence after
        # verified TLS. Scripted tests simulate this boundary, not live TLS.
        "verified_https": status(None if record.response.status is None else True),
        "http_success": status(
            None
            if record.response.status is None
            else 200 <= record.response.status < 300
        ),
        "complete_response": status(
            record.response.fidelity is Fidelity.EXACT
            and normalized is not None
            and normalized.answer_complete
            and failure is None
        ),
        "completed": status(
            None
            if normalized is None
            else normalized.classification is ResponseClassification.COMPLETED
        ),
        "answer_exactly_ok": status(
            None
            if normalized is None or normalized.answer is None
            else normalized.answer == "OK"
        ),
        "reported_model": status(
            None
            if identity.match is IdentityMatch.UNAVAILABLE
            else identity.match in (IdentityMatch.EXACT, IdentityMatch.RECOGNIZED_ALIAS)
        ),
        "reported_provider": status(
            None
            if identity.reported_provider is None
            else identity.reported_provider == PROVIDER
        ),
        "generation_id_when_supplied": status(
            identity.generation_id is not None if generation_supplied else None
        ),
        "input_tokens_reported": status(True if tokens("input") else None),
        "output_tokens_reported": status(True if tokens("output") else None),
        "token_accounting_valid": status(accounting_valid),
        "output_within_limit": status(
            cast(int, record.usage.output.value) <= 16 if tokens("output") else None
        ),
        "reported_cost": status(True if cost_valid else None),
        "not_byok": status(not byok),
        "exchange_round_trip": status(
            dump_exchange(load_exchange(dump_exchange(record))) == dump_exchange(record)
        ),
        "no_secret_exposure": status(
            failure is None or failure.category is not FailureCategory.SECRET_EXPOSURE
        ),
        "no_ca_override": status(
            ExchangeFinding.CA_ENVIRONMENT_OVERRIDE not in record.findings
        ),
        "credential_pattern_scan": "pass",
        "frozen_request": "pass",
        # This is provisional until exclusive fsync publication + strict read
        # back succeed in run(); failed publication replaces the whole outcome.
        "safe_publication": "pass",
    }
    # The generation id is required only when supplied; absence is explicitly
    # unavailable, not fabricated and not a failure of this conditional item.
    success = all(
        value == "pass"
        for key, value in criteria.items()
        if key != "generation_id_when_supplied" or generation_supplied
    )
    recoverable = (
        failure is not None
        and failure.category in TRANSIENT
        and charge_status is not ChargeStatus.UNKNOWN
        and not failure.halt_advised
        and cost_valid
        and accounting_valid
        and criteria["no_secret_exposure"] == "pass"
        and criteria["no_ca_override"] == "pass"
        and identity.match is not IdentityMatch.MISMATCH
        and identity.reported_provider in (None, PROVIDER)
    )
    return {
        "success": success,
        "stop_required": success or not recoverable,
        "failure_category": None if failure is None else failure.category.value,
        "charge_status": charge_status.value,
        "accounted_charge_usd": format(charge, "f"),
        "accounting_basis": "reported" if cost_valid else "conservative_ceiling",
        "criteria": criteria,
        "generation_id_supplied": generation_supplied,
        "identity": identity.to_json_obj(),
        "usage": record.usage.to_json_obj(),
        "reported_cost_usd": reported_cost,
        "is_byok": True if byok else is_byok if type(is_byok) is bool else None,
        "exchange_sha256": sha256_hex(data),
    }


def make_adapter(
    transport: ModelTransport, credential: BearerCredential
) -> OpenRouterAdapter:
    # The accepted adapter resolves installed package metadata on import;
    # defer even that unrelated filesystem access until explicit preparation.
    from model_benchmarks.openrouter import OpenRouterAdapter

    return OpenRouterAdapter(
        transport=transport,
        credential_source=credential,
        monotonic_clock=time.monotonic_ns,
        wall_clock=lambda: datetime.now(UTC),
        id_generator=lambda: "m2e-" + uuid.uuid4().hex,
        approved_models=APPROVED_MODELS,
        aliases=ALIASES,
    )


@contextmanager
def publication_guard(directory: Path) -> Generator[None]:
    """Fail closed if outcome bytes exist but fsync/publication did not finish.

    A best-effort exclusive stop marker is created while the run lock is held.
    Its mere presence blocks restart, even if storage also fails to fsync it.
    No software can guarantee evidence durability after storage itself fails;
    an exit-4 publication failure always requires operator intervention.
    """
    try:
        yield
    except BaseException:
        with suppress(BaseException):
            write_exclusive(
                directory / "publication-failure.json",
                dumps_canonical(
                    {
                        "stop_required": True,
                        "charge": "potentially charged / unknown",
                    }
                ),
            )
        raise


def run(
    *,
    execute_live: bool,
    attempt: int,
    root: Path,
    credential_path: Path,
    transport: ModelTransport,
    assessment_file: Path | None = None,
    environment: Mapping[str, str] | None = None,
) -> int:
    """Injection seam; no retry, exactly one invoke after durable reservation."""
    if not execute_live:
        print(
            "M2e frozen plan (not executed): " + dumps_canonical(frozen_body()).decode()
        )
        return 2
    from model_benchmarks.openrouter import (
        ConfigurationRejectedError,
        RequestTooLargeError,
    )

    consumed = False
    directory = root / f"attempt-{attempt}"
    try:
        check_environment(os.environ if environment is None else environment)
        request = frozen_request()
        # Preparation does not consult the credential source or transport.
        placeholder = BearerCredential.from_token_bytes(
            b"unused-preparation-only-token"
        )
        adapter = make_adapter(transport, placeholder)
        prepared = adapter.prepare_request(request)
        if prepared.transport_request.body != dumps_canonical(frozen_body()):
            raise Refused("frozen request self-check failed")
        with locked_root(root):
            spent = check_state(root, attempt)
            assessment = read_assessment(assessment_file, attempt)
            credential = load_bearer_credential(credential_path)
            scan_value(assessment, credential)
            os.mkdir(directory, 0o700)
            consumed = True
            sync_directory(root)
            write_exclusive(
                directory / "pre-submission.json",
                dumps_canonical(
                    {
                        "attempt": attempt,
                        "started_at": encode_timestamp(datetime.now(UTC)),
                        "frozen_config_sha256": config_fingerprint(),
                        "budget_before": budget_state(spent),
                        "assessment": assessment,
                    }
                ),
                credential,
            )
            adapter = make_adapter(transport, credential)
            outcome: dict[str, JSONValue]
            try:
                result = adapter.invoke(request)
                record = load_exchange(result.exchange_record)
                data = dump_exchange(record)
                if data != result.exchange_record:
                    raise Refused("exchange verification failed")
                outcome = assess_exchange(record, credential)
                write_exclusive(directory / "exchange.json", data, credential)
                if (
                    dump_exchange(
                        load_exchange((directory / "exchange.json").read_bytes())
                    )
                    != data
                ):
                    raise Refused("published exchange verification failed")
            except BaseException as error:
                # These two accepted adapter errors positively establish that
                # preparation failed before transport.send (openrouter._invoke).
                not_sent = isinstance(
                    error, (ConfigurationRejectedError, RequestTooLargeError)
                )
                outcome = {
                    "success": False,
                    "stop_required": True,
                    "charge_status": ChargeStatus.NOT_SENT.value
                    if not_sent
                    else ChargeStatus.UNKNOWN.value,
                    "accounted_charge_usd": str(ATTEMPT_CEILING),
                    "accounting_basis": "conservative_ceiling",
                    "failure_category": "local_or_verification_failure",
                    "criteria": {
                        **{key: "unavailable" for key in CRITERIA},
                        "verification": "fail",
                        "safe_publication": "fail",
                    },
                }
            with localcontext() as context:
                context.prec = 200
                after = spent + decode_decimal(
                    cast(str, outcome["accounted_charge_usd"]), "charge"
                )
            outcome["budget_before"] = budget_state(spent)
            outcome["budget_after"] = budget_state(after)
            with publication_guard(directory):
                write_exclusive(
                    directory / "outcome.json", dumps_canonical(outcome), credential
                )
                code = 0 if outcome["success"] else 4 if outcome["stop_required"] else 3
                print(
                    f"M2e attempt {attempt}: "
                    + (
                        "success; stop"
                        if code == 0
                        else "unsuccessful; stop"
                        if code == 4
                        else "unsuccessful; assessment required"
                    )
                )
            return code
    except BaseException:
        # Never emit paths, response text, exception values or chained causes.
        print(
            "M2e stopped: evidence incomplete; charge unknown"
            if consumed
            else "M2e refused before attempt consumption"
        )
        return 4 if consumed else 2


def argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Explicit frozen M2e validation")
    parser.add_argument("--execute-live", action="store_true")
    parser.add_argument("--attempt", type=int, required=True)
    parser.add_argument("--assessment-file", type=Path)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = argument_parser().parse_args(argv)
    if not args.execute_live:
        print(
            "M2e frozen plan (not executed): " + dumps_canonical(frozen_body()).decode()
        )
        return 2
    try:
        check_project_root(Path.cwd())
        check_environment(os.environ)
        # Deliberately deferred: no credential-path expansion or production
        # transport construction during import or plan-only operation.
        from model_benchmarks.transport import RestrictedHTTPSTransport

        return run(
            execute_live=True,
            attempt=args.attempt,
            root=Path.cwd() / RESULTS_RELATIVE,
            credential_path=Path("~/.secrets/openrouter-m2e").expanduser().absolute(),
            transport=RestrictedHTTPSTransport(),
            assessment_file=args.assessment_file,
        )
    except BaseException:
        print("M2e refused before attempt consumption")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
