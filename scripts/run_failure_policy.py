import argparse
import asyncio
import json
import math
import os
import shutil
import sys
import time
import uuid
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.workflow import AutonomousRemediationAgent
from api.ledger import RunLedger
from api.provider_helpers import (
    DEFAULT_CELESTO_BASE_URL,
    ProviderVerificationError,
    compute_billing_delta,
    list_active_computers,
    parse_credit_decimal,
    query_usage_overview,
    validate_billing_preflight,
    verify_computer_absent,
)
from api.sandbox import create_runner

TRACE_PATH = Path("reports/failure_trace.jsonl")
POLICY_PATH = Path("reports/failure_policy.json")
HISTORICAL_FAILURE_ARCHIVE_PATH = Path("reports/historical_failure_cmp_44b977d445af.json")
HISTORICAL_TRACE_ARCHIVE_PATH = Path("reports/historical_failure_cmp_44b977d445af.jsonl")
BASE_URL = os.getenv("CELESTO_BASE_URL", DEFAULT_CELESTO_BASE_URL)
CLIENT_THRESHOLD_LIMITATION = (
    "Client-side --max-spend-usd and periodic /v1/billing/usage-overview checks are a "
    "best-effort stopping threshold ONLY and NOT a provider-enforced spending cap. "
    "Celesto Cloud may lag metric aggregation slightly or continue accruing charges if "
    "sandbox deletion fails on the provider side."
)


class BudgetThresholdExceededError(RuntimeError):
    """Raised when observed cumulative credit deduction reaches the configured client threshold."""

POLICY_RATIONALES = {
    "rollback": (
        "Rollback was selected because in a multi-step code remediation pipeline, modifying "
        "guest files in-place risks leaving the workspace in a corrupted, half-applied state "
        "if a patch fails mid-flight. Reverting to the verified Step-6 backup provides guaranteed "
        "idempotency without the higher latency and USD cost of provisioning an entirely fresh "
        "microVM from scratch, while ensuring that subsequent verification steps test a clean, "
        "deterministic baseline."
    ),
    "resume": (
        "Resume was selected because transient failures (such as temporary file lock contention, "
        "ephemeral I/O delays, or brief subprocess timeouts) do not inherently corrupt the guest "
        "disk. In-place retry avoids the time and computational overhead of resetting the entire "
        "workspace, minimizing recovery latency while preserving previously validated build artifacts."
    ),
    "fresh": (
        "Fresh sandbox provisioning was selected as the most aggressive recovery policy because "
        "certain critical patch failures can cause deep OS-level contamination, unrecoverable library "
        "mismatches, or residual background process leaks. Deleting the failed microVM and spawning "
        "a genuinely new Celesto microVM eliminates any risk of state carry-over."
    ),
}


def archive_existing_live_evidence_if_needed(
    policy_path: Path = POLICY_PATH,
    trace_path: Path = TRACE_PATH,
) -> None:
    """Preserve any existing live_celesto_cloud failure record before writing a new run."""
    if not policy_path.exists():
        return
    try:
        existing = json.loads(policy_path.read_text(encoding="utf-8"))
    except Exception:
        return
    if existing.get("execution_mode") != "live_celesto_cloud":
        return

    comp_ids = [
        cid
        for cid in (existing.get("computer_ids") or {}).values()
        if isinstance(cid, str) and cid and cid != "mock"
    ]
    if not comp_ids:
        return

    cid_tag = comp_ids[0]
    archive_policy = policy_path.parent / f"historical_failure_{cid_tag}.json"
    archive_trace = policy_path.parent / f"historical_failure_{cid_tag}.jsonl"
    if not archive_policy.exists():
        shutil.copy2(policy_path, archive_policy)
    if trace_path.exists() and not archive_trace.exists():
        shutil.copy2(trace_path, archive_trace)


async def run_failure_policy_demo(
    policy: str = "rollback",
    mode: str = "mock",
    confirm_live: bool = False,
    max_spend_usd: float = 0.01,
    workflow_timeout_s: float = 240.0,
    command_timeout_s: int = 30,
    billing_check_steps: tuple[int, ...] = (4, 7, 10),
    enforce_single_sandbox: bool | None = None,
) -> dict[str, Any]:
    """Run Step-7 failure policy demonstration with strict preflight, spend safeguards, cleanup, and verification."""
    if policy not in POLICY_RATIONALES:
        raise ValueError(f"Unsupported RECOVERY_POLICY={policy!r}. Choose from: rollback, resume, fresh")

    is_celesto = mode.lower() == "celesto"
    api_key = os.getenv("CELESTO_API_KEY", "")
    if is_celesto and not confirm_live:
        raise RuntimeError(
            "Live Celesto Cloud execution requires explicit confirmation flag (--confirm-live)."
        )
    if is_celesto and not api_key:
        raise RuntimeError("CELESTO_API_KEY environment variable is required for live Celesto execution.")

    if isinstance(workflow_timeout_s, bool) or not isinstance(workflow_timeout_s, (int, float)) or not math.isfinite(workflow_timeout_s) or workflow_timeout_s <= 0:
        raise ValueError(f"workflow_timeout_s must be finite and > 0, got {workflow_timeout_s!r}")
    if isinstance(command_timeout_s, bool) or not isinstance(command_timeout_s, int) or command_timeout_s <= 0:
        raise ValueError(f"command_timeout_s must be an integer > 0, got {command_timeout_s!r}")

    max_spend_dec = parse_credit_decimal(max_spend_usd, field_name="max_spend_usd")
    if max_spend_dec <= Decimal("0"):
        raise ProviderVerificationError(f"max_spend_usd must be strictly positive, got {max_spend_usd!r}.")

    single_sandbox_required = (
        policy in {"rollback", "resume"} if enforce_single_sandbox is None else bool(enforce_single_sandbox)
    )

    billing_pre: dict[str, Any] = {}
    pre_credit: Decimal | None = None
    if is_celesto:
        billing_pre = query_usage_overview(api_key, BASE_URL)
        pre_credit = validate_billing_preflight(billing_pre, required_slots=1)
        pre_running = billing_pre.get("running_count", 0)
        pre_retained = billing_pre.get("retained_count", 0)
        if not isinstance(pre_running, int) or isinstance(pre_running, bool) or pre_running > 0:
            raise ProviderVerificationError(
                f"Refusing live run: running_count={pre_running!r} > 0 before launch."
            )
        if not isinstance(pre_retained, int) or isinstance(pre_retained, bool) or pre_retained > 0:
            raise ProviderVerificationError(
                f"Refusing live run: retained_count={pre_retained!r} > 0 before launch."
            )
        active_computers = list_active_computers(api_key, BASE_URL)
        if active_computers:
            raise ProviderVerificationError(
                f"Refusing live run: provider reports {len(active_computers)} existing active computer(s)."
            )

    db_url = os.getenv("DATABASE_URL") or os.getenv("DATABASE_PATH", "sqlite:///data/runs.db")
    execution_mode = "live_celesto_cloud" if is_celesto else "mock_simulation"

    print("=" * 60)
    print(f"STEP-7 FAILURE POLICY DEMONSTRATION (Policy: {policy.upper()}, Mode: {mode.upper()})")
    if is_celesto:
        print(f"[SAFEGUARD] max_spend_usd=${max_spend_dec} | workflow_timeout={workflow_timeout_s}s | cmd_timeout={command_timeout_s}s")
        print(f"[LIMITATION] {CLIENT_THRESHOLD_LIMITATION}")
    print("=" * 60)

    archive_existing_live_evidence_if_needed(POLICY_PATH, TRACE_PATH)

    runner = create_runner(mode)
    ledger = RunLedger(db_url)

    ts_suffix = f"{str(int(time.time()))[-4:]}{uuid.uuid4().hex[:4]}"
    sandbox_name = f"sbx-failstep07{policy[:2]}{ts_suffix}"
    run_id = f"run-step7-{policy}-{ts_suffix}"

    TRACE_PATH.parent.mkdir(parents=True, exist_ok=True)
    if TRACE_PATH.exists():
        TRACE_PATH.unlink()

    ledger.create(
        run_id=run_id,
        sandbox_name=sandbox_name,
        problem_id="problem-sec-audit01",
        state="created",
        execution_target="celesto_sandbox",
    )

    periodic_checks: list[dict[str, Any]] = []
    budget_threshold_exceeded = False

    async def periodic_budget_hook(step_num: int, step_name: str) -> None:
        nonlocal budget_threshold_exceeded
        if not is_celesto or step_num not in billing_check_steps:
            return
        assert pre_credit is not None
        snapshot = query_usage_overview(api_key, BASE_URL)
        step_credit = parse_credit_decimal(
            snapshot.get("trial_credit_remaining_usd"),
            field_name="trial_credit_remaining_usd",
        )
        delta_dec = pre_credit - step_credit
        retained_now = snapshot.get("retained_count", 0)
        check_rec = {
            "step": step_num,
            "step_name": step_name,
            "ts": datetime.now(timezone.utc).isoformat(),
            "credit_remaining_usd": str(step_credit),
            "cumulative_deduction_exact_usd": str(delta_dec),
            "retained_count": retained_now,
        }
        periodic_checks.append(check_rec)
        if not isinstance(retained_now, int) or isinstance(retained_now, bool) or retained_now > 1:
            raise ProviderVerificationError(
                f"Unexpected retained_count={retained_now!r} (> 1 active VM) observed at Step {step_num}."
            )
        if delta_dec >= max_spend_dec:
            budget_threshold_exceeded = True
            raise BudgetThresholdExceededError(
                f"Client spend threshold ${max_spend_dec} USD reached at Step {step_num} "
                f"(deduction={delta_dec} USD)."
            )

    agent = AutonomousRemediationAgent(
        runner=runner,
        ledger=ledger,
        sandbox_name=sandbox_name,
        run_id=run_id,
        recovery_policy=policy,
        inject_failure_step=7,
        trace_file_path=TRACE_PATH,
        cleanup_on_exit=True,
        execution_mode=execution_mode,
        command_timeout_seconds=command_timeout_s,
        step_budget_hook=periodic_budget_hook if is_celesto else None,
    )

    result: dict[str, Any] | None = None
    workflow_error: str | None = None
    workflow_timed_out = False
    try:
        result = await asyncio.wait_for(agent.run(), timeout=workflow_timeout_s)
        print(f"[SUCCESS] Workflow completed successfully with recovery: {result['status']}")
    except asyncio.TimeoutError:
        workflow_timed_out = True
        workflow_error = f"Workflow exceeded overall timeout ({workflow_timeout_s}s)"
        print(f"[!] Workflow timed out: {workflow_error}")
    except BaseException as exc:
        if isinstance(exc, KeyboardInterrupt):
            raise
        workflow_error = str(exc) or type(exc).__name__
        print(f"[!] Workflow failed: {workflow_error}")

    # Defensive cleanup verification in case workflow timed out before agent finally settled
    extra_cleanup_errors = agent._cleanup_all_sandboxes()
    if extra_cleanup_errors and workflow_error:
        workflow_error = f"{workflow_error}; {'; '.join(extra_cleanup_errors)}"
    elif extra_cleanup_errors:
        workflow_error = "; ".join(extra_cleanup_errors)

    computer_ids: dict[str, str | None] = {}
    for sbx in dict.fromkeys(agent.provisioned_sandboxes):
        computer_ids[sbx] = (
            runner.get_computer_id(sbx) if hasattr(runner, "get_computer_id") else None
        )

    deletion_verification: dict[str, dict] = {}
    all_deletes_succeeded = bool(agent.provisioned_sandboxes) and all(
        agent.cleanup_results.get(sbx, {}).get("deleted", False)
        for sbx in dict.fromkeys(agent.provisioned_sandboxes)
    )

    if is_celesto:
        for sbx, comp_id in computer_ids.items():
            if not comp_id or comp_id == "mock":
                deletion_verification[sbx] = {
                    "computer_id": comp_id,
                    "verified_absent": False,
                    "error": f"Missing or invalid provider computer_id={comp_id!r}",
                }
            else:
                verified, err = verify_computer_absent(api_key, comp_id, BASE_URL)
                deletion_verification[sbx] = {
                    "computer_id": comp_id,
                    "verified_absent": verified,
                    "error": err,
                }
        all_deletion_verified = bool(deletion_verification) and all(
            v["verified_absent"] for v in deletion_verification.values()
        )
    else:
        for sbx, comp_id in computer_ids.items():
            still_tracked = hasattr(runner, "get_computer") and runner.get_computer(sbx) is not None
            cleaned = bool(agent.cleanup_results.get(sbx, {}).get("deleted", False))
            verified = cleaned and not still_tracked
            deletion_verification[sbx] = {
                "computer_id": comp_id,
                "verified_absent": verified,
                "error": None if verified else (agent.cleanup_results.get(sbx, {}).get("error") or "handle still tracked"),
            }
        all_deletion_verified = bool(deletion_verification) and all(
            v["verified_absent"] for v in deletion_verification.values()
        )

    billing_verified = not is_celesto
    billing_evidence: dict[str, Any] | None = None
    billing_error: str | None = None
    within_budget_threshold = True
    if is_celesto:
        try:
            billing_post = query_usage_overview(api_key, BASE_URL)
            billing_evidence = compute_billing_delta(billing_pre, billing_post)
            billing_verified = True
            total_ded_dec = Decimal(billing_evidence["provider_reported_deduction_exact_usd"])
            if total_ded_dec >= max_spend_dec:
                budget_threshold_exceeded = True
                within_budget_threshold = False
        except Exception as bill_exc:
            billing_verified = False
            within_budget_threshold = False
            billing_error = f"Billing verification failed: {bill_exc}"

    unique_sandboxes = list(dict.fromkeys(agent.provisioned_sandboxes))
    expected_max_sandboxes = 1 if single_sandbox_required else 2
    single_sandbox_enforced = 1 <= len(unique_sandboxes) <= expected_max_sandboxes

    workflow_succeeded = (
        not workflow_timed_out
        and workflow_error is None
        and result is not None
        and result.get("status") == "succeeded"
    )
    checks = {
        "workflow_succeeded": workflow_succeeded,
        "single_sandbox_enforced": single_sandbox_enforced,
        "all_cleanups_succeeded": all_deletes_succeeded,
        "all_deletions_verified": all_deletion_verified,
        "billing_verified": billing_verified,
        "within_budget_threshold": within_budget_threshold,
    }
    overall_passed = all(checks.values())

    continued_steps = (
        workflow_succeeded
        and any(s.get("step") == 8 and s.get("status") == "succeeded" for s in agent.step_statuses)
        and any(s.get("step") == 9 and s.get("status") == "succeeded" for s in agent.step_statuses)
        and any(s.get("step") == 10 and s.get("status") == "succeeded" for s in agent.step_statuses)
    )

    policy_doc: dict[str, Any] = {
        "schema_version": "1.2.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "execution_mode": execution_mode,
        "status": "mock_baseline" if not is_celesto else ("passed" if overall_passed else ("timed_out" if workflow_timed_out else "failed")),
        "disclaimer": (
            "LIVE EXECUTION: Generated via genuine Celesto Cloud Micro computer(s)."
            if is_celesto
            else "MOCK SIMULATION: Generated via MockCelestoRunner for offline Step-7 recovery validation. Does not represent live Celesto Cloud execution."
        ),
        "policy": policy,
        "selected_policy": policy,
        "total_steps": 10,
        "failed_step": 7,
        "trace_path": "reports/failure_trace.jsonl",
        "provisioned_sandboxes": unique_sandboxes,
        "computer_ids": computer_ids,
        "cleanup_results": agent.cleanup_results,
        "deletion_verification": deletion_verification,
        "step_statuses": agent.step_statuses,
        "utility_checks": agent.utility_checks,
        "injected_step7_failure": {
            "fault_injected_at_step": 7,
            "detected": agent.step7_fault_detected,
        },
        "checksums": {
            "baseline_checksum": agent.baseline_checksum,
            "restored_backup_checksum": agent.restored_backup_checksum,
            "post_rollback_checksum": agent.post_rollback_checksum,
            "final_checksum": agent.final_checksum,
            "rollback_restored_verified": agent.rollback_restored_verified,
        },
        "workflow_continuation": {
            "continued_through_steps_8_to_10": continued_steps,
            "audit_report_verified": agent.audit_report_verified,
            "release_archive_verified": agent.release_archive_verified,
            "release_archive_sha256": agent.release_archive_sha256,
        },
        "spend_control": {
            "max_spend_usd": str(max_spend_dec),
            "workflow_timeout_seconds": workflow_timeout_s,
            "command_timeout_seconds": command_timeout_s,
            "periodic_checks": periodic_checks,
            "budget_threshold_exceeded": budget_threshold_exceeded,
            "within_budget_threshold": within_budget_threshold,
            "client_threshold_limitation": CLIENT_THRESHOLD_LIMITATION,
        },
        "prior_historical_failure": {
            "computer_id": "cmp_44b977d445af",
            "sandbox_name": "sbx-failstep07ro338868",
            "status": "FAILED",
            "failed_at_step": 2,
            "reason": "python3: not found in scratch image prior to POSIX refactor",
            "archive_report_path": str(HISTORICAL_FAILURE_ARCHIVE_PATH).replace("\\", "/"),
            "archive_trace_path": str(HISTORICAL_TRACE_ARCHIVE_PATH).replace("\\", "/"),
        },
        "verification_checks": checks,
        "overall_status": "PASSED" if overall_passed else "FAILED",
        "recovery_action": (
            "Restored workspace from pre-remediation Step 6 checkpoint and applied verified fallback patch."
            if policy == "rollback"
            else "Cleared transient fault and retried patch application in-place."
            if policy == "resume"
            else "Deleted failed sandbox, provisioned genuinely new sandbox, and applied patch."
        ),
        "recovery_succeeded": workflow_succeeded,
        "resulting_state": "succeeded" if overall_passed else ("timed_out" if workflow_timed_out else "failed"),
        "workflow_error": workflow_error,
        "evidence_references": [
            "reports/failure_trace.jsonl",
            "reports/failure-policy.md",
            str(HISTORICAL_FAILURE_ARCHIVE_PATH).replace("\\", "/"),
            str(HISTORICAL_TRACE_ARCHIVE_PATH).replace("\\", "/"),
            "agent/workflow.py",
            "scripts/run_failure_policy.py",
        ],
        "limitations": (
            [
                "Offline mock_simulation execution via MockCelestoRunner; live Celesto Cloud Step-7 workflow recovery requires --mode celesto --confirm-live authorization.",
                CLIENT_THRESHOLD_LIMITATION,
            ]
            if not is_celesto
            else [
                "Live Step-7 fault was deliberately injected at workflow step 7 to validate provider recovery and cleanup.",
                CLIENT_THRESHOLD_LIMITATION,
            ]
        ),
        "rationale": POLICY_RATIONALES[policy],
    }
    if is_celesto:
        policy_doc["billing_evidence"] = billing_evidence or {"error": billing_error}

    POLICY_PATH.parent.mkdir(parents=True, exist_ok=True)
    POLICY_PATH.write_text(json.dumps(policy_doc, indent=2) + "\n", encoding="utf-8")
    print(f"[GENERATED] {POLICY_PATH}")
    print(f"[GENERATED] {TRACE_PATH} ({len(agent.trace_entries)} entries)")

    print("\nFailure Trace Summary:")
    for entry in agent.trace_entries:
        if "event" in entry:
            print(f"  * [POLICY EVENT] Policy={entry['policy']} | ResultingState={entry['resulting_state']}")
        else:
            print(f"  * Step {entry['step']:2d}: {entry['name']:25s} | Status={entry['status']}")

    if not overall_passed:
        failed_checks = [k for k, v in checks.items() if not v]
        detail_parts = [f"failed checks: {failed_checks}"]
        if workflow_error:
            detail_parts.append(f"workflow_error={workflow_error}")
        if billing_error:
            detail_parts.append(f"billing_error={billing_error}")
        raise RuntimeError("Failure policy execution failed: " + "; ".join(detail_parts))

    print("\n" + "=" * 60)
    print("STEP-7 FAILURE RECOVERY VERIFIED SUCCESSFULLY")
    print("=" * 60)
    return policy_doc


def main() -> None:
    parser = argparse.ArgumentParser(description="Step-7 Failure Recovery Policy Runner")
    parser.add_argument(
        "--policy",
        choices=["rollback", "resume", "fresh"],
        default=os.getenv("RECOVERY_POLICY", "rollback").lower(),
    )
    parser.add_argument(
        "--mode",
        choices=["mock", "celesto"],
        default=os.getenv("SANDBOX_MODE", "mock").lower(),
    )
    parser.add_argument("--confirm-live", action="store_true")
    parser.add_argument(
        "--max-spend-usd",
        type=float,
        default=0.01,
        help="Client-side stopping threshold in USD (NOT a provider-enforced cap; default: 0.01).",
    )
    parser.add_argument(
        "--workflow-timeout-s",
        type=float,
        default=240.0,
        help="Overall workflow timeout in seconds (default: 240).",
    )
    parser.add_argument(
        "--command-timeout-s",
        type=int,
        default=30,
        help="Per-command guest timeout in seconds (default: 30).",
    )
    args = parser.parse_args()

    if args.mode == "celesto" and not args.confirm_live:
        print("[SAFETY GATE] Live execution requires --confirm-live.")
        sys.exit(2)

    asyncio.run(
        run_failure_policy_demo(
            policy=args.policy,
            mode=args.mode,
            confirm_live=args.confirm_live,
            max_spend_usd=args.max_spend_usd,
            workflow_timeout_s=args.workflow_timeout_s,
            command_timeout_s=args.command_timeout_s,
        )
    )


if __name__ == "__main__":
    main()
