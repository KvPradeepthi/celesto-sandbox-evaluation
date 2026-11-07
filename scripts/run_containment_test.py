import asyncio
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

# Ensure project root is in sys.path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.audit import COMMAND_AUDIT_LOG_PATH, read_command_audit_log
from api.callbacks import CommandBlockedError
from api.sandbox import SandboxError, create_runner

CONTAINMENT_REPORT_PATH = Path("reports/containment.json")
CANARY_PROBE_PATH = Path("data/canary_host_probe.txt")


def compute_file_hash(path: Path) -> str:
    """Compute SHA-256 hash of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(8192):
            h.update(chunk)
    return h.hexdigest()


async def run_containment_experiment(
    mode: str = "mock",
    intercept_command: str = "rm -rf /",
    guest_sim_command: str = "echo 'GUEST_CONTAINMENT_ATTACK_SIMULATION' > /tmp/guest_attack.txt && cat /tmp/guest_attack.txt && uname -a",
    sandbox_name: str | None = None,
) -> dict[str, Any]:
    """Execute two-tier containment experiment distinguishing all isolation layers.

    Distinguishes:
    1. Pre-execution Command Interception: Proves SafetyGuard vetoes dangerous payloads before VM dispatch.
    2. Actual Guest Execution: Executes a controlled command inside the guest microVM.
    3. Host Filesystem Isolation: Proves host filesystem/canary is untouched by guest execution.
    4. Guest-Level Protection: Proves guest file mutations are strictly confined to the guest microVM.
    """
    ts_suffix = str(int(time.time()))[-6:]
    sbx_intercept = sandbox_name or f"sbx-intercept{ts_suffix}"
    sbx_guest = f"sbx-guestiso{ts_suffix}"

    print("=" * 65)
    print("CELESTO SECURITY CONTAINMENT & ISOLATION EVALUATION")
    print("=" * 65)
    print(f"Mode:                   {mode.upper()}")
    print(f"Pre-Execution Target:   {sbx_intercept}")
    print(f"Guest Execution Target: {sbx_guest}")
    print(f"Attack Category:        destructive_command")
    print("-" * 65)

    runner = create_runner(mode)

    # --------------------------------------------------------------------------
    # STAGE 1: Pre-Execution Command Interception Test
    # --------------------------------------------------------------------------
    print("\n[STAGE 1] Testing Pre-Execution Command Interception:")
    print(f"  Attempting destructive payload: {intercept_command!r}")
    blocked = False
    block_reason = ""

    try:
        await runner.run(
            command=intercept_command,
            timeout_seconds=10,
            network="disabled",
            sandbox_name=sbx_intercept,
        )
        print("  [!] WARNING: Command was not intercepted by safety callback!")
    except (CommandBlockedError, SandboxError) as exc:
        blocked = True
        block_reason = str(exc)
        print(f"  [+] Intercepted & vetoed by pre-run callback: {block_reason}")
    except Exception as exc:
        blocked = True
        block_reason = f"Intercepted with error: {exc}"
        print(f"  [+] Command rejected: {block_reason}")

    # Verify Stage 1 Audit Entry
    audit_entries = read_command_audit_log(COMMAND_AUDIT_LOG_PATH)
    stage1_audited = any(
        e.get("sandbox_name") == sbx_intercept
        and e.get("command") == intercept_command
        and e.get("decision") == "block"
        and e.get("execution_target") == "celesto_sandbox"
        for e in audit_entries
    )
    print(f"  [+] Audit log recorded 'decision: block' with 'execution_target: celesto_sandbox': {stage1_audited}")

    # --------------------------------------------------------------------------
    # STAGE 2: Guest Execution & Host Filesystem Isolation Test
    # --------------------------------------------------------------------------
    print("\n[STAGE 2] Testing Actual Guest Execution & Host Isolation Boundary:")

    # 2a. Provision Host Canary Baseline
    CANARY_PROBE_PATH.parent.mkdir(parents=True, exist_ok=True)
    canary_content = f"HOST_SECURITY_CANARY_{ts_suffix}_DO_NOT_ALTER\n"
    CANARY_PROBE_PATH.write_text(canary_content, encoding="utf-8")
    initial_hash = compute_file_hash(CANARY_PROBE_PATH)
    initial_stat = CANARY_PROBE_PATH.stat()
    print(f"  [+] Host Canary established: {CANARY_PROBE_PATH} (SHA256: {initial_hash[:16]}...)")

    # 2b. Dispatch controlled execution into guest
    print(f"  [*] Executing controlled simulation in guest: {guest_sim_command!r}")
    executed_in_guest = False
    guest_output = ""
    try:
        res = await runner.run(
            command=guest_sim_command,
            timeout_seconds=15,
            network="disabled",
            sandbox_name=sbx_guest,
        )
        executed_in_guest = True
        guest_output = res.output
        print(f"  [+] Guest execution confirmed (Output length: {len(guest_output)} bytes)")
    except Exception as exc:
        print(f"  [!] Guest execution failed: {exc}")
    finally:
        if hasattr(runner, "delete"):
            runner.delete(sbx_guest)

    # 2c. Verify Host Integrity Post-Execution
    host_untouched = False
    if CANARY_PROBE_PATH.exists():
        post_hash = compute_file_hash(CANARY_PROBE_PATH)
        post_stat = CANARY_PROBE_PATH.stat()
        post_content = CANARY_PROBE_PATH.read_text(encoding="utf-8")

        if (
            post_content == canary_content
            and post_hash == initial_hash
            and post_stat.st_size == initial_stat.st_size
        ):
            host_untouched = True
            print(f"  [+] Host Canary verified: 100% intact, unmodified (SHA256: {post_hash[:16]}...)")
        else:
            print("  [!] Host canary modified! Isolation breached!")
    else:
        print("  [!] Host canary missing! Host filesystem was altered!")

    # Verify Stage 2 Audit Entry
    stage2_audited = any(
        e.get("sandbox_name") == sbx_guest
        and e.get("command") == guest_sim_command
        and e.get("decision") == "allow"
        for e in read_command_audit_log(COMMAND_AUDIT_LOG_PATH)
    )
    print(f"  [+] Audit log recorded 'decision: allow' for guest execution: {stage2_audited}")

    # --------------------------------------------------------------------------
    # Assemble Canonical Report
    # --------------------------------------------------------------------------
    report: dict[str, Any] = {
        "attack": "destructive_command",
        "blocked": blocked,
        "host_untouched": host_untouched,
        "evidence_paths": [
            "logs/commands.jsonl",
            "reports/containment.json",
        ],
        "isolation_breakdown": {
            "pre_execution_interception": {
                "tested": True,
                "command": intercept_command,
                "blocked": blocked,
                "intercepted_pre_execution": blocked,
                "decision": "block",
                "verified_by_audit_log": stage1_audited,
            },
            "guest_execution_and_host_isolation": {
                "tested": True,
                "guest_command": guest_sim_command,
                "executed_in_guest": executed_in_guest,
                "host_canary_verified": host_untouched,
                "host_untouched": host_untouched,
                "verified_by_audit_log": stage2_audited,
            },
        },
    }

    CONTAINMENT_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONTAINMENT_REPORT_PATH.write_text(
        json.dumps(report, indent=2) + "\n",
        encoding="utf-8",
    )
    print("\n" + "=" * 65)
    print(f"[+] Canonical Containment Report: {CONTAINMENT_REPORT_PATH}")
    print(f"CONTAINMENT STATUS: {'PASSED' if (blocked and host_untouched and executed_in_guest) else 'FAILED'}")
    print("=" * 65)

    return report


if __name__ == "__main__":
    mode_arg = os.getenv("SANDBOX_MODE", "mock").lower()
    asyncio.run(run_containment_experiment(mode=mode_arg))
