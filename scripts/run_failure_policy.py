import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.workflow import AutonomousRemediationAgent
from api.ledger import RunLedger
from api.provider_helpers import (
    DEFAULT_CELESTO_BASE_URL,
    compute_billing_delta,
    query_usage_overview,
    validate_billing_preflight,
    verify_computer_absent,
)
from api.sandbox import create_runner

TRACE_PATH = Path("reports/failure_trace.jsonl")
POLICY_PATH = Path("reports/failure_policy.json")
BASE_URL = os.getenv("CELESTO_BASE_URL", DEFAULT_CELESTO_BASE_URL)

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


async def run_failure_policy_demo(
    policy: str = "rollback",
    mode: str = "mock",
    confirm_live: bool = False,
) -> dict:
    """Run Step-7 failure policy demonstration with strict preflight, cleanup, and verification."""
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

    billing_pre: dict = {}
    if is_celesto:
        billing_pre = query_usage_overview(api_key, BASE_URL)
        validate_billing_preflight(billing_pre, required_slots=1)
        pre_retained = billing_pre.get("retained_count", 0)
        if not isinstance(pre_retained, int) or isinstance(pre_retained, bool) or pre_retained > 0:
            raise RuntimeError(
                f"Cannot launch failure-policy sandbox with retained_count={pre_retained!r}; clean up retained sandboxes first."
            )

    db_url = os.getenv("DATABASE_URL") or os.getenv("DATABASE_PATH", "sqlite:///data/runs.db")
    execution_mode = "live_celesto_cloud" if is_celesto else "mock_simulation"

    print("=" * 60)
    print(f"STEP-7 FAILURE POLICY DEMONSTRATION (Policy: {policy.upper()}, Mode: {mode.upper()})")
    print("=" * 60)

    runner = create_runner(mode)
    ledger = RunLedger(db_url)

    ts_suffix = str(int(time.time()))[-6:]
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
    )

    result: dict | None = None
    workflow_error: str | None = None
    try:
        result = await agent.run()
        print(f"[SUCCESS] Workflow completed successfully with recovery: {result['status']}")
    except Exception as exc:
        workflow_error = str(exc)
        print(f"[!] Workflow failed: {workflow_error}")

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
    billing_evidence: dict | None = None
    billing_error: str | None = None
    if is_celesto:
        try:
            billing_post = query_usage_overview(api_key, BASE_URL)
            billing_evidence = compute_billing_delta(billing_pre, billing_post)
            billing_verified = True
        except Exception as bill_exc:
            billing_verified = False
            billing_error = f"Billing verification failed: {bill_exc}"

    workflow_succeeded = workflow_error is None and result is not None and result.get("status") == "succeeded"
    checks = {
        "workflow_succeeded": workflow_succeeded,
        "all_cleanups_succeeded": all_deletes_succeeded,
        "all_deletions_verified": all_deletion_verified,
        "billing_verified": billing_verified,
    }
    overall_passed = all(checks.values())

    policy_doc = {
        "schema_version": "1.1.0",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "execution_mode": execution_mode,
        "status": "mock_baseline" if not is_celesto else ("passed" if overall_passed else "failed"),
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
        "provisioned_sandboxes": list(dict.fromkeys(agent.provisioned_sandboxes)),
        "computer_ids": computer_ids,
        "cleanup_results": agent.cleanup_results,
        "deletion_verification": deletion_verification,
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
        "resulting_state": "succeeded" if overall_passed else "failed",
        "workflow_error": workflow_error,
        "evidence_references": [
            "reports/failure_trace.jsonl",
            "reports/failure-policy.md",
            "agent/workflow.py",
            "scripts/run_failure_policy.py",
        ],
        "limitations": (
            [
                "Offline mock_simulation execution via MockCelestoRunner; live Celesto Cloud Step-7 workflow recovery requires --mode celesto --confirm-live authorization.",
            ]
            if not is_celesto
            else [
                "Live Step-7 fault was deliberately injected at workflow step 7 to validate provider recovery and cleanup.",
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
    args = parser.parse_args()

    if args.mode == "celesto" and not args.confirm_live:
        print("[SAFETY GATE] Live execution requires --confirm-live.")
        sys.exit(2)

    asyncio.run(
        run_failure_policy_demo(
            policy=args.policy,
            mode=args.mode,
            confirm_live=args.confirm_live,
        )
    )


if __name__ == "__main__":
    main()
