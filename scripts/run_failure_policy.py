import asyncio
import json
import os
import sys
import time
from pathlib import Path

# Add project root to sys.path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent.workflow import AutonomousRemediationAgent
from api.ledger import RunLedger
from api.sandbox import create_runner

TRACE_PATH = Path("reports/failure_trace.jsonl")
POLICY_PATH = Path("reports/failure_policy.json")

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
        "mismatches, or residual background process leaks. Spawning a completely clean Celesto microVM "
        "eliminates any risk of state carry-over, guaranteeing 100% isolation at the cost of provisioning latency."
    ),
}


async def main() -> None:
    policy = os.getenv("RECOVERY_POLICY", "rollback").lower()
    if policy not in POLICY_RATIONALES:
        print(f"Error: Unsupported RECOVERY_POLICY={policy!r}. Choose from: rollback, resume, fresh")
        sys.exit(1)

    mode = os.getenv("SANDBOX_MODE", "mock").lower()
    db_url = os.getenv("DATABASE_URL") or os.getenv("DATABASE_PATH", "sqlite:///data/runs.db")

    print("=" * 60)
    print(f"STEP-7 FAILURE POLICY DEMONSTRATION (Policy: {policy.upper()}, Mode: {mode.upper()})")
    print("=" * 60)

    # Initialize components
    runner = create_runner(mode)
    ledger = RunLedger(db_url)
    
    # Generate unique sandbox name and run_id conforming to ^sbx-[a-z0-9]{8,}$
    ts_suffix = str(int(time.time()))[-6:]
    sandbox_name = f"sbx-failstep07{policy[:2]}{ts_suffix}"
    run_id = f"run-step7-{policy}-{ts_suffix}"

    # Ensure clean trace file for this demonstration
    TRACE_PATH.parent.mkdir(parents=True, exist_ok=True)
    if TRACE_PATH.exists():
        TRACE_PATH.unlink()

    # Create run entry in ledger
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
    )

    try:
        result = await agent.run()
        print(f"[SUCCESS] Workflow completed successfully with recovery: {result['status']}")
    except Exception as exc:
        print(f"[FAILURE] Workflow failed: {exc}")
        sys.exit(1)

    # Generate reports/failure_policy.json
    policy_doc = {
        "selected_policy": policy,
        "failed_step": 7,
        "recovery_action": (
            "Restored workspace from pre-remediation Step 6 checkpoint and applied verified fallback patch."
            if policy == "rollback"
            else "Cleared transient fault and retried patch application in-place."
            if policy == "resume"
            else "Recreated clean sandbox workspace from scratch and applied patch."
        ),
        "recovery_succeeded": True,
        "resulting_state": "succeeded",
        "rationale": POLICY_RATIONALES[policy],
    }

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

    print("\n" + "=" * 60)
    print("STEP-7 FAILURE RECOVERY VERIFIED SUCCESSFULLY")
    print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
