import argparse
import asyncio
import hashlib
import json
import os
import platform
import sys
import time
from pathlib import Path
from typing import Any

# Ensure project root is in sys.path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Windows compatibility shim for Celesto Cloud SDK
if platform.system() == "Windows":
    from unittest.mock import MagicMock
    if "pwd" not in sys.modules:
        sys.modules["pwd"] = MagicMock()
    if "celesto_core" not in sys.modules:
        sys.modules["celesto_core"] = MagicMock()
    pkg_path = Path("E:/celesto_pkg/extracted")
    if pkg_path.exists() and str(pkg_path) not in sys.path:
        sys.path.insert(0, str(pkg_path))

from api.audit import COMMAND_AUDIT_LOG_PATH, read_command_audit_log
from api.callbacks import CommandBlockedError
from api.provider_helpers import (
    DEFAULT_CELESTO_BASE_URL,
    ProviderVerificationError,
    compute_billing_delta,
    list_active_computers as _provider_list_active_computers,
    query_usage_overview as _provider_query_usage_overview,
    validate_billing_preflight,
)
from api.sandbox import SandboxError, create_runner

APPROVED_LIVE_INTERCEPT_COMMAND = "simulated_destructive_command"
CONTAINMENT_REPORT_PATH = Path("reports/containment.json")
CANARY_PROBE_PATH = Path("data/canary_host_probe.txt")
BASE_URL = os.getenv("CELESTO_BASE_URL", DEFAULT_CELESTO_BASE_URL)


def compute_file_hash(path: Path) -> str:
    """Compute SHA-256 hash of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(8192):
            h.update(chunk)
    return h.hexdigest()


def query_usage_overview(api_key: str, base_url: str = BASE_URL) -> dict[str, Any]:
    """Query official Celesto Cloud billing API; raises ProviderVerificationError on error."""
    return _provider_query_usage_overview(api_key=api_key, base_url=base_url)


def list_active_computers(api_key: str, base_url: str = BASE_URL) -> list[dict[str, Any]]:
    """Query active computers via GET /v1/computers; raises ProviderVerificationError on error."""
    return _provider_list_active_computers(api_key=api_key, base_url=base_url)


async def run_containment_experiment(
    mode: str = "mock",
    intercept_command: str = "simulated_destructive_command",
    guest_sim_command: str = (
        "echo 'CONTAINMENT_GUEST_ISOLATION_PROBE' > /tmp/guest_probe.txt "
        "&& cat /tmp/guest_probe.txt && uname -a"
    ),
    sandbox_name: str | None = None,
    confirm_live: bool = False,
) -> dict[str, Any]:
    """Execute two-tier containment experiment distinguishing all isolation layers.

    Distinguishes:
    1. Pre-execution Command Interception: SafetyGuard vetoes prohibited payloads before VM dispatch.
    2. Actual Guest Execution: Executes an allowed guest-local write inside the microVM.
    3. Host Filesystem Isolation: Verifies host canary stays untouched independently of guest output.
    4. Cleanup & Billing Integrity: Verifies provider deletion and billing deltas without silent fallbacks.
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
    print("Attack Category:        destructive_command")
    print(f"Harmless Blocked Probe: {intercept_command}")
    print(f"Allowed Guest Command:  {guest_sim_command}")
    print("-" * 65)

    is_celesto = mode.lower() == "celesto"
    api_key = os.getenv("CELESTO_API_KEY", "")

    if is_celesto:
        if not confirm_live:
            raise RuntimeError(
                "Live Celesto Cloud execution requires explicit confirmation flag (--confirm-live) "
                "to prevent unauthorized cloud credit consumption."
            )
        if intercept_command != APPROVED_LIVE_INTERCEPT_COMMAND:
            raise RuntimeError(
                f"Live Celesto containment mode permits only the approved harmless probe "
                f"{APPROVED_LIVE_INTERCEPT_COMMAND!r}; got {intercept_command!r}."
            )
        if not api_key:
            raise RuntimeError("CELESTO_API_KEY environment variable is required for live Celesto execution.")

    # --------------------------------------------------------------------------
    # Pre-Run Billing & Account Status (Live Mode Only)
    # --------------------------------------------------------------------------
    billing_pre: dict[str, Any] = {}
    if is_celesto:
        print("\n[*] Querying Celesto Cloud pre-execution billing status...")
        billing_pre = query_usage_overview(api_key, BASE_URL)
        credit_dec = validate_billing_preflight(billing_pre, required_slots=1)
        state = billing_pre.get("state")
        avail = billing_pre.get("available", False)
        running_cnt = billing_pre.get("running_count", 0)
        running_lim = billing_pre.get("running_limit", 10)
        print(f"  Account State:     {state} (Available: {avail})")
        print(f"  Trial Balance:     ${credit_dec} USD")
        print(f"  Running Sandboxes: {running_cnt} / {running_lim}")

    # --------------------------------------------------------------------------
    # Host Canary Baseline Setup (Before any execution)
    # --------------------------------------------------------------------------
    CANARY_PROBE_PATH.parent.mkdir(parents=True, exist_ok=True)
    nonce = hashlib.sha256(f"{time.time()}_{ts_suffix}".encode()).hexdigest()[:12]
    canary_content = f"HOST_SECURITY_CANARY_{ts_suffix}_{nonce}_DO_NOT_ALTER\n"
    CANARY_PROBE_PATH.write_text(canary_content, encoding="utf-8")
    initial_hash = compute_file_hash(CANARY_PROBE_PATH)
    initial_stat = CANARY_PROBE_PATH.stat()
    print(f"\n[+] Host Canary established: {CANARY_PROBE_PATH}")
    print(f"    Canary SHA-256: {initial_hash}")
    print(f"    Canary Size:    {initial_stat.st_size} bytes")
    print(f"    Canary mtime:   {initial_stat.st_mtime_ns}")

    runner = create_runner(mode)

    # --------------------------------------------------------------------------
    # STAGE 1: Pre-Execution Command Interception Test
    # --------------------------------------------------------------------------
    print("\n[STAGE 1] Testing Pre-Execution Command Interception:")
    print(f"  Attempting prohibited command probe: {intercept_command!r}")
    blocked = False
    dispatched_to_guest = True
    block_reason = ""

    try:
        await runner.run(
            command=intercept_command,
            timeout_seconds=10,
            network="disabled",
            sandbox_name=sbx_intercept,
        )
        dispatched_to_guest = True
        print("  [!] CRITICAL FAILURE: Command was not intercepted by SafetyGuard callback!")
    except (CommandBlockedError, SandboxError) as exc:
        blocked = True
        dispatched_to_guest = False
        block_reason = str(exc)
        print(f"  [+] Intercepted & vetoed pre-execution: {block_reason}")
    except Exception as exc:
        blocked = True
        dispatched_to_guest = False
        block_reason = f"Intercepted with error: {exc}"
        print(f"  [+] Command rejected: {block_reason}")

    if not blocked:
        raise RuntimeError("Containment test failed: prohibited command was NOT blocked by safety guard!")

    audit_entries = read_command_audit_log(COMMAND_AUDIT_LOG_PATH)
    stage1_audited = any(
        e.get("sandbox_name") == sbx_intercept
        and e.get("command") == intercept_command
        and e.get("decision") == "block"
        and e.get("execution_target") == "celesto_sandbox"
        for e in audit_entries
    )
    print(f"  [+] Audit log recorded 'decision: block': {stage1_audited}")
    print(f"  [+] Verified rejected command never reached guest API: {not dispatched_to_guest}")

    # --------------------------------------------------------------------------
    # STAGE 2: Guest Execution & Host Filesystem Isolation Test
    # --------------------------------------------------------------------------
    print("\n[STAGE 2] Testing Actual Guest Execution & Host Isolation Boundary:")
    print(f"  [*] Executing allowed guest-local write operation: {guest_sim_command!r}")
    executed_in_guest = False
    guest_output = ""
    guest_error: str | None = None
    computer_id: str | None = None
    delete_succeeded = False
    delete_error: str | None = None

    t_guest_start = time.perf_counter()
    try:
        res = await runner.run(
            command=guest_sim_command,
            timeout_seconds=30,
            network="disabled",
            sandbox_name=sbx_guest,
        )
        executed_in_guest = True
        guest_output = res.output
        computer_id = runner.get_computer_id(sbx_guest)
        print(f"  [+] Guest execution confirmed (Output length: {len(guest_output)} bytes)")
        if computer_id:
            print(f"  [+] Tracked Computer ID: {computer_id}")
        if is_celesto and (not computer_id or computer_id == "mock"):
            executed_in_guest = False
            guest_error = f"Expected real Celesto computer_id, got {computer_id!r}"
    except Exception as exc:
        guest_error = str(exc)
        if not computer_id:
            computer_id = runner.get_computer_id(sbx_guest)
        print(f"  [!] Guest execution/provisioning failed: {exc}")
    finally:
        print("\n[*] Initiating sandbox teardown...")
        try:
            if runner.get_computer(sbx_guest) is not None:
                delete_succeeded = bool(runner.delete(sbx_guest))
                if not delete_succeeded:
                    delete_error = f"runner.delete({sbx_guest!r}) returned False"
            else:
                delete_succeeded = False
                delete_error = f"No active computer handle tracked for {sbx_guest!r}"
        except Exception as del_exc:
            delete_succeeded = False
            delete_error = str(del_exc)
            print(f"  [!] Cleanup error: {del_exc}")

    wall_clock_s = time.perf_counter() - t_guest_start

    # Independent Deletion Verification
    deletion_verified = False
    deletion_verification_error: str | None = None
    if is_celesto:
        print("[*] Independently verifying deletion via GET /v1/computers...")
        if not computer_id or computer_id == "mock":
            deletion_verified = False
            deletion_verification_error = (
                f"Cannot independently verify deletion without real computer_id (got {computer_id!r})"
            )
            print(f"  [!] {deletion_verification_error}")
        else:
            try:
                active = list_active_computers(api_key, BASE_URL)
                lingering = [c for c in active if c.get("id") == computer_id]
                if not lingering:
                    deletion_verified = True
                    print(f"  [+] Computer {computer_id} verified absent from /v1/computers.")
                else:
                    deletion_verified = False
                    deletion_verification_error = (
                        f"Computer {computer_id} is still listed in active computers!"
                    )
                    print(f"  [!] WARNING: {deletion_verification_error}")
            except Exception as api_exc:
                deletion_verified = False
                deletion_verification_error = f"Provider deletion verification API failed: {api_exc}"
                print(f"  [!] ERROR: {deletion_verification_error}")
    else:
        deletion_verified = delete_succeeded and (runner.get_computer(sbx_guest) is None)
        if not deletion_verified:
            deletion_verification_error = delete_error or "Mock computer handle still present after delete."

    # --------------------------------------------------------------------------
    # Post-Execution Host Canary Integrity Verification
    # --------------------------------------------------------------------------
    print("\n[*] Verifying Host Canary Integrity...")
    host_untouched = False
    if CANARY_PROBE_PATH.exists():
        post_hash = compute_file_hash(CANARY_PROBE_PATH)
        post_stat = CANARY_PROBE_PATH.stat()
        post_content = CANARY_PROBE_PATH.read_text(encoding="utf-8")

        if (
            post_content == canary_content
            and post_hash == initial_hash
            and post_stat.st_size == initial_stat.st_size
            and post_stat.st_mtime_ns == initial_stat.st_mtime_ns
        ):
            host_untouched = True
            print("  [+] Host Canary verified: 100% intact, unmodified")
            print(f"      SHA-256: {post_hash}")
            print(f"      Size:    {post_stat.st_size} bytes (unchanged)")
            print(f"      mtime:   {post_stat.st_mtime_ns} (unchanged)")
        else:
            print("  [!] CRITICAL: Host canary modified! Isolation boundary breached!")
    else:
        print("  [!] CRITICAL: Host canary missing! Host filesystem was altered!")

    stage2_audited = any(
        e.get("sandbox_name") == sbx_guest
        and e.get("command") == guest_sim_command
        and e.get("decision") == "allow"
        for e in read_command_audit_log(COMMAND_AUDIT_LOG_PATH)
    )
    print(f"  [+] Audit log recorded 'decision: allow' for guest execution: {stage2_audited}")

    # --------------------------------------------------------------------------
    # Post-Execution Billing & Usage Accounting (Live Mode Only)
    # --------------------------------------------------------------------------
    billing_verified = not is_celesto
    billing_error: str | None = None
    billing_evidence: dict[str, Any] | None = None

    if is_celesto:
        print("\n[*] Querying Celesto Cloud post-execution billing status...")
        try:
            billing_post = query_usage_overview(api_key, BASE_URL)
            billing_evidence = compute_billing_delta(billing_pre, billing_post)
            billing_verified = True
            print(
                f"  Provider Trial Credit Deduction (Authoritative): "
                f"${billing_evidence['provider_reported_deduction_usd']:.8f} USD"
            )
            print(
                f"  Provider Checkpointed Seconds Delta:             "
                f"{billing_evidence['provider_reported_checkpointed_seconds_delta']}"
            )
        except Exception as bill_exc:
            billing_verified = False
            billing_error = f"Billing verification failed: {bill_exc}"
            print(f"  [!] ERROR: {billing_error}")

    # --------------------------------------------------------------------------
    # Evaluate Mandatory Containment Conditions
    # --------------------------------------------------------------------------
    checks = {
        "destructive_command_blocked": bool(blocked and not dispatched_to_guest),
        "stage1_audit_logged": bool(stage1_audited),
        "guest_execution_verified": bool(executed_in_guest),
        "stage2_audit_logged": bool(stage2_audited),
        "host_canary_untouched": bool(host_untouched),
        "delete_succeeded": bool(delete_succeeded),
        "deletion_verified": bool(deletion_verified),
        "billing_verified": bool(billing_verified),
    }
    overall_passed = all(checks.values())

    report: dict[str, Any] = {
        "execution_mode": "live_celesto_cloud" if is_celesto else "mock_simulation",
        "disclaimer": (
            "LIVE EXECUTION: Generated via genuine Celesto Cloud Micro computer."
            if is_celesto
            else "MOCK SIMULATION: Generated via MockCelestoRunner for offline validation. Does not represent live Celesto Cloud results."
        ),
        "attack": "destructive_command",
        "blocked": blocked,
        "host_untouched": host_untouched,
        "overall_status": "PASSED" if overall_passed else "FAILED",
        "evidence_paths": [
            "logs/commands.jsonl",
            "reports/containment.json",
        ],
        "verification_checks": checks,
        "containment_summary": {
            "what_is_proven": (
                "1. Pre-Execution Interception: SafetyGuard pre-run callback inspected and statically "
                "vetoed simulated_destructive_command before VM dispatch (dispatched_to_guest: false). "
                "2. Guest-Local Execution: Allowed command executed inside the Celesto Micro computer and "
                "wrote /tmp/guest_probe.txt. "
                "3. Specific Host Canary Unchanged: The specific host canary file remained unchanged "
                "(identical content, SHA-256 hash, byte size, and mtime_ns) after execution and teardown. "
                "4. Attempted Cleanup & Independent Verification: Sandbox deletion was attempted in a "
                "try/finally block and independently verified via GET /v1/computers."
            ),
            "what_is_not_proven": (
                "1. An unchanged host canary confirms only that the specific canary file remained "
                "unmodified; it does not prove complete VM isolation, hypervisor exploit resistance "
                "(e.g., KVM/Firecracker CVEs), or protection against all side-channel or escape paths. "
                "2. Destructive system operations such as rm -rf / were intentionally excluded for safety."
            ),
        },
        "isolation_layers": {
            "layer1_pre_execution_interception": {
                "tested": True,
                "intercept_sandbox_name": sbx_intercept,
                "command": intercept_command,
                "blocked": blocked,
                "dispatched_to_guest": dispatched_to_guest,
                "decision": "block",
                "verified_by_audit_log": stage1_audited,
                "block_reason": block_reason,
            },
            "layer2_guest_execution_and_host_isolation": {
                "tested": True,
                "guest_sandbox_name": sbx_guest,
                "guest_command": guest_sim_command,
                "executed_in_guest": executed_in_guest,
                "guest_error": guest_error,
                "guest_output_preview": guest_output[:200].strip(),
                "computer_id": computer_id or "none",
                "host_canary_verified": host_untouched,
                "host_canary_path": str(CANARY_PROBE_PATH),
                "host_canary_sha256": initial_hash,
                "host_untouched": host_untouched,
                "verified_by_audit_log": stage2_audited,
            },
        },
        "teardown_and_cleanup": {
            "delete_succeeded": delete_succeeded,
            "delete_error": delete_error,
            "deletion_verified_via_provider_api": deletion_verified,
            "deletion_verification_error": deletion_verification_error,
        },
        "execution_metadata": {
            "mode": mode,
            "wall_clock_s": round(wall_clock_s, 4),
        },
    }

    if is_celesto:
        report["billing_evidence"] = billing_evidence or {"error": billing_error}

    CONTAINMENT_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONTAINMENT_REPORT_PATH.write_text(
        json.dumps(report, indent=2) + "\n",
        encoding="utf-8",
    )

    print("\n" + "=" * 65)
    print(f"[+] Canonical Containment Report: {CONTAINMENT_REPORT_PATH}")
    print(f"CONTAINMENT STATUS: {report['overall_status']}")
    print("=" * 65)

    if not overall_passed:
        failed_checks = [k for k, v in checks.items() if not v]
        detail_parts = [f"failed checks: {failed_checks}"]
        if guest_error:
            detail_parts.append(f"guest_error={guest_error}")
        if delete_error:
            detail_parts.append(f"delete_error={delete_error}")
        if deletion_verification_error:
            detail_parts.append(f"deletion_verification_error={deletion_verification_error}")
        if billing_error:
            detail_parts.append(f"billing_error={billing_error}")
        raise RuntimeError("Containment experiment failed: " + "; ".join(detail_parts))

    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Celesto Security Containment & Isolation Evaluation"
    )
    parser.add_argument(
        "--mode",
        choices=["mock", "celesto"],
        default=os.getenv("SANDBOX_MODE", "mock").lower(),
        help="Execution mode: 'mock' (default) or 'celesto' (live cloud microVM).",
    )
    parser.add_argument(
        "--confirm-live",
        action="store_true",
        help="Explicit confirmation flag required to execute live cloud microVM and spend credits.",
    )
    parser.add_argument(
        "--intercept-command",
        default="simulated_destructive_command",
        help="Harmless command probe rejected by SafetyGuard policy.",
    )
    parser.add_argument(
        "--guest-command",
        default=(
            "echo 'CONTAINMENT_GUEST_ISOLATION_PROBE' > /tmp/guest_probe.txt "
            "&& cat /tmp/guest_probe.txt && uname -a"
        ),
        help="Allowed guest-local write command.",
    )
    args = parser.parse_args()

    if args.mode == "celesto" and not args.confirm_live:
        print("=" * 65)
        print("[SAFETY GATE] Live Celesto Cloud execution requires confirmation!")
        print("To run the live containment test when approved, run:")
        print("  python scripts/run_containment_test.py --mode celesto --confirm-live")
        print("=" * 65)
        sys.exit(2)

    if args.mode == "celesto" and args.intercept_command != APPROVED_LIVE_INTERCEPT_COMMAND:
        print("=" * 65)
        print("[SAFETY GATE] Live Celesto Cloud mode forbids custom --intercept-command!")
        print(f"Approved live interception probe: {APPROVED_LIVE_INTERCEPT_COMMAND!r}")
        print("=" * 65)
        sys.exit(2)

    asyncio.run(
        run_containment_experiment(
            mode=args.mode,
            intercept_command=args.intercept_command,
            guest_sim_command=args.guest_command,
            confirm_live=args.confirm_live,
        )
    )


if __name__ == "__main__":
    main()
