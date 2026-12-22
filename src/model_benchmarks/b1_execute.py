"""B1 host controller: inert payload construction, D6 classification and judgment.

Candidate text is data here. Only the supplied sandbox session may execute it.
This module neither persists artifacts nor closes trials.
"""

import hashlib
import platform
import secrets
import statistics
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from time import monotonic
from typing import Literal, Protocol, cast

from model_benchmarks import b1_judge, jsonio, sandbox
from model_benchmarks.b1_extract import (
    Extraction,
    R9Status,
    extract_response,
    has_credential_like_text,
)
from model_benchmarks.b1_runner_source import LIMITS
from model_benchmarks.b1_runner_source import RUNNER_SOURCE as RUNNER_SOURCE
from model_benchmarks.sandbox_runtime import SandboxRunResult
from model_benchmarks.schema import (
    AcceptanceOutcome,
    ArtifactKind,
    ArtifactRef,
    Finding,
    VerificationResult,
)

# Entries may be added only after a user-run container G5 passes, with the
# image/runner pair and evidence recorded in the development ledger.
# G5 PASS 2026-12-21, run 20261221T234427Z-c15c00e79ce748e38ef26cadce0c09e9.
G5_RECORDED: frozenset[tuple[str, str]] = frozenset(
    {
        (
            "sha256:51dafde81dbdb6ebde285137a295cf18a47ca95234fe388a343719cb97305b3d",
            "8554f486c761050a58bebee0b33b1b194577c212a3219a144efa830d666be74f",
        )
    }
)
# Frozen M5c runner pin. Updating the runner requires changing this pin and
# recording a new user-run container G5, not merely recomputing a runtime hash.
RUNNER_SHA256 = "8554f486c761050a58bebee0b33b1b194577c212a3219a144efa830d666be74f"
SUITE_ID = "b1-acceptance"
SUITE_REVISION = 1
SCORING_REVISION = 1
TOTAL = 142
type JSONObject = dict[str, jsonio.JSONValue]
type OutcomeKind = Literal["executed", "no_code", "not_evaluated", "harness_error"]


class Session(Protocol):
    pin: sandbox.ImagePin | None

    def run(self, envelope: sandbox.SandboxEnvelope) -> SandboxRunResult: ...


@dataclass(frozen=True)
class B1ExecutionOutcome:
    kind: OutcomeKind
    d6_class: str
    finding_codes: tuple[str, ...]
    halt: bool
    review_required: bool
    verification: VerificationResult | None
    judge_result: b1_judge.JudgeResult | None
    run_id: str | None
    run_nonce: str | None
    envelope_sha256: str | None
    raw_stdout: bytes | None
    elapsed_s: float
    b1_judge_report: JSONObject
    no_code_reason: str | None = None
    image_id: str | None = None


@dataclass(frozen=True)
class G5Report:
    image_id: str | None
    runner_sha256: str
    outcome: B1ExecutionOutcome
    passed: bool
    counts: b1_judge.Counts
    elapsed_ms: tuple[int, ...]
    elapsed_ms_min: int | None
    elapsed_ms_median: float | None
    elapsed_ms_max: int | None
    host_platform: str
    host_machine: str
    host_python_version: str


def _assert_no_forbidden_keys(value: jsonio.JSONValue) -> None:
    if isinstance(value, dict):
        assert not {key.casefold() for key in value} & sandbox.FORBIDDEN_PAYLOAD_KEYS
        for child in value.values():
            _assert_no_forbidden_keys(child)
    elif isinstance(value, list):
        for child in value:
            _assert_no_forbidden_keys(child)


def _assets(
    asset_dir: str | Path, assignment_path: str | Path
) -> tuple[JSONObject, JSONObject, bytes]:
    try:
        b1_judge.verify_assignment(assignment_path)
        b1_judge.verify_manifest(asset_dir)
        root = Path(asset_dir)
        manifest_raw = (root / "manifest.json").read_bytes()
        if jsonio.sha256_hex(manifest_raw) != b1_judge.B1_R1_MANIFEST_SHA256:
            raise b1_judge.AssetIntegrityError("hidden manifest changed during loading")
        manifest = cast(JSONObject, jsonio.loads_strict(manifest_raw))
        entries = {
            cast(str, entry["name"]): entry
            for entry in cast(list[JSONObject], manifest["files"])
        }
        _, cases, expected = b1_judge.load_hidden_assets(asset_dir)
        documents = {}
        for name, document in (
            ("acceptance_cases.json", cases),
            ("expected_results.json", expected),
        ):
            # Hash and size these exact bytes, not a subsequent filesystem read;
            # canonical comparison binds both loaded documents to those bytes.
            raw = (root / name).read_bytes()
            entry = entries[name]
            if len(raw) != entry["bytes"] or jsonio.sha256_hex(raw) != entry["sha256"]:
                raise b1_judge.AssetIntegrityError("hidden document integrity mismatch")
            if jsonio.dumps_canonical(
                jsonio.loads_strict(raw)
            ) != jsonio.dumps_canonical(document):
                raise b1_judge.AssetIntegrityError(
                    "hidden document changed during loading"
                )
            documents[name] = raw
        return cases, expected, documents["acceptance_cases.json"]
    except OSError, ValueError, RecursionError:
        raise b1_judge.AssetIntegrityError(
            "cannot load verified hidden assets"
        ) from None


def _matching_refusal(raw: bytes, nonce: str) -> str | None:
    try:
        record = jsonio.loads_strict(raw)
        if (
            isinstance(record, dict)
            and jsonio.dumps_canonical(record) == raw
            and set(record) == {"record_type", "schema_version", "run_nonce", "reason"}
            and record["record_type"] == "b1_runner_refusal"
            and type(record["schema_version"]) is int
            and record["schema_version"] == 1
            and record["run_nonce"] == nonce
            and record["reason"] in ("payload_invalid", "hardening_failed")
        ):
            return str(record["reason"])
    except ValueError, RecursionError:
        pass
    return None


def execute_extraction(
    extraction: Extraction,
    session: Session,
    *,
    asset_dir: str | Path = b1_judge.ASSET_DIR,
    assignment_path: str | Path = b1_judge.ASSIGNMENT_PATH,
) -> B1ExecutionOutcome:
    """Execute one first attempt; infrastructure failures halt, never rerun."""
    return _execute(extraction, session, asset_dir, assignment_path, g5=False)


def _execute(
    extraction: Extraction,
    session: Session,
    asset_dir: str | Path,
    assignment_path: str | Path,
    *,
    g5: bool,
) -> B1ExecutionOutcome:
    started = monotonic()
    review = extraction.scan.review_required if extraction.scan is not None else False
    run_id: str | None = None
    nonce: str | None = None
    digest: str | None = None
    raw: bytes | None = None
    image_id: str | None = None
    case_classes: dict[str, jsonio.JSONValue] = {}

    def finish(
        kind: OutcomeKind,
        d6: str,
        *,
        code: str | None = None,
        halt: bool = False,
        failure: bool = False,
        judged: b1_judge.JudgeResult | None = None,
    ) -> B1ExecutionOutcome:
        codes: tuple[str, ...] = () if code is None else (code,)
        violations: tuple[Finding, ...] = ()
        if (
            kind == "executed"
            and extraction.scan is not None
            and extraction.scan.r9_status == R9Status.VIOLATION
        ):
            codes += ("r9_non_stdlib_import",)
            violations = (
                Finding(
                    code="r9_non_stdlib_import",
                    description="Static scan found a non-standard-library import.",
                ),
            )
        counts = judged.counts if judged else b1_judge.Counts(TOTAL, 0, 0, TOTAL)
        report: JSONObject = {
            "record_type": "b1_judge_report",
            "schema_version": 1,
            "run_id": run_id,
            "envelope_sha256": digest,
            "runner_sha256": RUNNER_SHA256,
            "d6_class": d6,
            "outcome_set_sha256": jsonio.sha256_hex(raw) if raw is not None else None,
            "per_case": [
                {
                    "case_id": v.case_id,
                    "class": case_classes[v.case_id],
                    "verdict": v.verdict,
                    "reason": v.reason.value,
                    "d": v.d,
                }
                for v in judged.verdicts
            ]
            if judged
            else [],
            "counts": cast(JSONObject, asdict(counts)),
            "judge_version": b1_judge.JUDGE_VERSION,
            "outcome_set_version": judged.schema_version if judged else None,
            "manifest_sha256": b1_judge.B1_R1_MANIFEST_SHA256,
            "review_required": review,
        }
        verification = None
        if kind != "no_code":
            evidence = None
            if kind == "executed":
                report_bytes = jsonio.dumps_canonical(report)
                evidence = ArtifactRef(
                    sha256=jsonio.sha256_hex(report_bytes),
                    size_bytes=len(report_bytes),
                    kind=ArtifactKind.TEST_EVIDENCE,
                    media_type="application/json",
                )
            outcome = AcceptanceOutcome.NOT_EVALUATED
            if kind == "executed":
                outcome = (
                    AcceptanceOutcome.FAIL
                    if failure or violations or (judged and judged.outcome == "FAIL")
                    else AcceptanceOutcome.PASS
                )
            # Colon-bearing D6 infrastructure codes are preserved verbatim in
            # finding_codes/unavailable_reason, not illegal Finding identifiers.
            defects = (
                (Finding(code=code, description="No valid per-case runner results."),)
                if failure and code is not None
                else ()
            )
            if code == "candidate_credential_pattern":
                defects = (
                    Finding(
                        code=code, description="Candidate requires credential review."
                    ),
                )
            verification = VerificationResult(
                suite_id=SUITE_ID,
                suite_revision=SUITE_REVISION,
                scoring_revision=SCORING_REVISION,
                total=counts.total,
                passed=counts.passed,
                failed=counts.failed,
                unexecuted=counts.unexecuted,
                outcome=outcome,
                evidence=evidence,
                unavailable_reason=code if evidence is None else None,
                blocking_defects=defects,
                policy_violations=violations,
            )
        return B1ExecutionOutcome(
            kind=kind,
            d6_class=d6,
            finding_codes=codes,
            halt=halt,
            review_required=review,
            verification=verification,
            judge_result=judged,
            run_id=run_id,
            run_nonce=nonce,
            envelope_sha256=digest,
            raw_stdout=raw,
            elapsed_s=monotonic() - started,
            b1_judge_report=report,
            no_code_reason=extraction.no_code_reason if kind == "no_code" else None,
            image_id=image_id,
        )

    try:
        cases, expected, cases_raw = _assets(asset_dir, assignment_path)
    except b1_judge.AssetIntegrityError:
        return finish(
            "harness_error", "asset_integrity", code="asset_integrity", halt=True
        )
    rows = cast(list[JSONObject], cases["cases"])
    case_classes = {cast(str, row["case_id"]): row["case_class"] for row in rows}
    pin = session.pin
    if g5 and pin is None:
        return finish(
            "harness_error", "image_pin_unset", code="image_pin_unset", halt=True
        )
    if not g5 and (pin is None or (pin.image_id, RUNNER_SHA256) not in G5_RECORDED):
        return finish(
            "harness_error", "g5_not_recorded", code="g5_not_recorded", halt=True
        )
    assert pin is not None
    if extraction.module_source is None:
        return finish("no_code", "no_code", code=extraction.no_code_reason)
    if has_credential_like_text(extraction.module_source):
        review = True
        return finish(
            "not_evaluated",
            "candidate_credential_pattern",
            code="candidate_credential_pattern",
        )
    nonce = secrets.token_hex(16)
    payload: JSONObject = {
        "payload_type": "b1_runner_payload",
        "payload_version": 1,
        "benchmark_id": "b1",
        "revision": 1,
        "run_nonce": nonce,
        "runner_sha256": RUNNER_SHA256,
        "cases_sha256": jsonio.sha256_hex(cases_raw),
        "limits": dict(LIMITS),
        "candidate_source": extraction.module_source,
        "cases": [
            {key: row[key] for key in ("case_id", "call_form", "args")} for row in rows
        ],
    }
    _assert_no_forbidden_keys(payload)
    run_id = sandbox.new_run_id()
    envelope = sandbox.SandboxEnvelope(run_id, RUNNER_SOURCE, payload)
    try:
        framed = sandbox.encode_envelope(
            envelope, cap=sandbox.SandboxLimits().envelope_cap_bytes
        )
        digest = jsonio.sha256_hex(framed)
        if hashlib.sha256(envelope.program.encode()).hexdigest() != RUNNER_SHA256:
            return finish(
                "harness_error",
                "runner_pin_mismatch",
                code="runner_pin_mismatch",
                halt=True,
            )
        result = session.run(envelope)
    except sandbox.SandboxRefusedError as exc:
        return finish(
            "harness_error",
            "sandbox_refused",
            code=f"sandbox_refused:{exc.reason}",
            halt=True,
        )
    except Exception:
        return finish("harness_error", "sandbox_error", code="sandbox_error", halt=True)
    raw = result.stdout.data
    image_id = result.image_id
    if image_id != pin.image_id:
        return finish(
            "harness_error", "g5_image_mismatch", code="g5_image_mismatch", halt=True
        )
    if result.status == sandbox.RunStatus.UNEXECUTED:
        reason = result.reason
        if reason in (
            sandbox.UnexecutedReason.START_FAILED,
            sandbox.UnexecutedReason.CLIENT_DETACHED,
            sandbox.UnexecutedReason.CLIENT_FAILED,
        ):
            code = f"sandbox_{reason}"
            return finish("harness_error", code, code=code, halt=True)
        if reason == sandbox.UnexecutedReason.NONZERO_EXIT and result.exit_code == 3:
            return finish(
                "harness_error",
                "sandbox_bootstrap",
                code="sandbox_bootstrap",
                halt=True,
            )
        code = (
            "memory_limit"
            if reason == sandbox.UnexecutedReason.OOM_KILLED
            else "runner_disrupted"
        )
        return finish("executed", code, code=code, failure=True)
    refusal = _matching_refusal(raw, nonce)
    if refusal is not None:
        return finish(
            "harness_error",
            "runner_refused",
            code=f"runner_refused:{refusal}",
            halt=True,
        )
    try:
        # Reverify immediately before every judging call, including after a
        # sandbox session that may have taken seconds to complete.
        b1_judge.verify_manifest(asset_dir)
        record = jsonio.loads_strict(raw)
        if not isinstance(record, dict) or record.get("schema_version") != 2:
            raise b1_judge.OutcomeRecordError("v2 required")
        judged = b1_judge.judge(
            raw,
            cases,
            expected,
            run_nonce=nonce,
            runner_sha256=RUNNER_SHA256,
            cases_raw=cases_raw,
        )
    except b1_judge.AssetIntegrityError:
        return finish(
            "harness_error", "asset_integrity", code="asset_integrity", halt=True
        )
    except ValueError, RecursionError:
        return finish(
            "executed", "runner_disrupted", code="runner_disrupted", failure=True
        )
    return finish("executed", "valid_v2", judged=judged)


def run_g5(
    reference_source: str,
    session: Session,
    *,
    asset_dir: str | Path = b1_judge.ASSET_DIR,
    assignment_path: str | Path = b1_judge.ASSIGNMENT_PATH,
) -> G5Report:
    """Run the trusted reference, bypassing only the recorded-G5 prerequisite.

    This reports evidence; it never authorizes a pair or updates G5_RECORDED.
    Platform fields describe the host, not the container.
    """
    extraction = extract_response(
        ("```python\n" + reference_source + "\n```\n").encode()
    )
    outcome = _execute(extraction, session, asset_dir, assignment_path, g5=True)
    judged = outcome.judge_result
    counts = judged.counts if judged else b1_judge.Counts(TOTAL, 0, 0, TOTAL)
    elapsed: list[int] = []
    if judged is not None and outcome.raw_stdout is not None:
        record = cast(JSONObject, jsonio.loads_strict(outcome.raw_stdout))
        for row in cast(list[JSONObject], record["outcomes"]):
            if "elapsed_ms" in row:
                elapsed.append(cast(int, row["elapsed_ms"]))
    passed = (
        judged is not None
        and judged.schema_version == 2
        and counts == b1_judge.Counts(TOTAL, TOTAL, 0, 0)
        and outcome.verification is not None
        and outcome.verification.outcome == AcceptanceOutcome.PASS
    )
    return G5Report(
        image_id=outcome.image_id,
        runner_sha256=RUNNER_SHA256,
        outcome=outcome,
        passed=passed,
        counts=counts,
        elapsed_ms=tuple(elapsed),
        elapsed_ms_min=min(elapsed) if elapsed else None,
        elapsed_ms_median=float(statistics.median(elapsed)) if elapsed else None,
        elapsed_ms_max=max(elapsed) if elapsed else None,
        host_platform=platform.platform(),
        host_machine=platform.machine(),
        host_python_version=sys.version,
    )
