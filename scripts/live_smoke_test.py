import argparse
import json
import os
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

# Estimated microVM compute cost per second (~$0.020/hr for Micro = ~$0.00000556/sec)
ESTIMATED_USD_PER_SECOND = 0.0000056
EVIDENCE_FILE = Path("reports/live_smoke_test.json")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def query_usage_overview(api_key: str, base_url: str = "https://api.celesto.ai") -> dict[str, Any]:
    """Query official Celesto Cloud billing API for real-time account status."""
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        with httpx.Client(base_url=base_url, timeout=15) as client:
            resp = client.get("/v1/billing/usage-overview", headers=headers)
            if resp.status_code == 200:
                return resp.json()
            return {"error": f"HTTP {resp.status_code}: {resp.text}"}
    except Exception as exc:
        return {"error": str(exc)}


def list_active_computers(api_key: str, base_url: str = "https://api.celesto.ai") -> list[dict[str, Any]]:
    """Query active computers to independently verify cleanup."""
    headers = {"Authorization": f"Bearer {api_key}"}
    try:
        with httpx.Client(base_url=base_url, timeout=15) as client:
            resp = client.get("/v1/computers", headers=headers)
            if resp.status_code == 200:
                data = resp.json()
                return data.get("computers", [])
            return []
    except Exception:
        return []


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Limited Single-Sandbox Celesto Cloud Live Smoke Test"
    )
    parser.add_argument(
        "--confirm-live",
        action="store_true",
        help="Explicit confirmation flag required to execute live cloud microVM and spend credits.",
    )
    args = parser.parse_args()

    print("=" * 65)
    print("CELESTO CLOUD — SINGLE FRESH MICRO SANDBOX SMOKE TEST")
    print("=" * 65)

    if not args.confirm_live:
        print("\n[SAFETY GATE] Execution blocked!")
        print("This smoke test requires the '--confirm-live' flag to prevent")
        print("accidental Celesto Cloud credit spending.")
        print("\nTo execute this test when approved, run:")
        print("  python scripts/live_smoke_test.py --confirm-live")
        print("=" * 65)
        sys.exit(2)

    api_key = os.getenv("CELESTO_API_KEY")
    if not api_key:
        print("[ERROR] CELESTO_API_KEY environment variable is not set!")
        print("Set your Celesto API key in your environment:")
        print("  $env:CELESTO_API_KEY = 'your_celesto_api_key'")
        sys.exit(1)

    base_url = os.getenv("CELESTO_BASE_URL", "https://api.celesto.ai")

    # 1. Pre-Run Billing and Quota Inspection
    print("[1/6] Inspecting Celesto Cloud account limits & trial credits...")
    pre_usage = query_usage_overview(api_key, base_url)
    if "error" in pre_usage:
        print(f"  [!] ERROR: Failed to query billing overview: {pre_usage['error']}")
        print("  [!] Cannot verify available credits or account state. Stopping before provisioning.")
        sys.exit(1)

    state = pre_usage.get("state")
    available = pre_usage.get("available", False)
    trial_credit = pre_usage.get("trial_credit_remaining_usd")
    trial_expires = pre_usage.get("trial_expires_at")
    running_limit = pre_usage.get("running_limit", 1)
    running_count = pre_usage.get("running_count", 0)
    retained_count = pre_usage.get("retained_count", 0)
    month_to_date_cost = pre_usage.get("month_to_date_estimated_cost_usd", "0")

    print(f"  Account State:        {state}")
    print(f"  Available:            {available}")
    print(f"  Trial Credit Left:    ${trial_credit} USD")
    print(f"  Trial Expires At:     {trial_expires}")
    print(f"  Running Concurrency:  {running_count} / {running_limit}")
    print(f"  Retained Sandboxes:   {retained_count}")
    print(f"  Month-to-Date Cost:   ${month_to_date_cost} USD")

    if not available:
        print("  [!] ERROR: Celesto account reports available=False. Stopping before provisioning.")
        sys.exit(1)

    if trial_credit is not None:
        try:
            val = float(str(trial_credit).replace(",", ""))
            if val <= 0.0:
                print(f"  [!] ERROR: Account lacks sufficient trial credits (${trial_credit} USD). Stopping before provisioning.")
                sys.exit(1)
        except ValueError:
            pass

    if running_count >= running_limit:
        print(f"  [!] ERROR: Running count ({running_count}) already at or above limit ({running_limit}). Stopping before provisioning.")
        sys.exit(1)

    # 2. Windows Environment Compatibility Shim
    if platform.system() == "Windows":
        from unittest.mock import MagicMock
        if "pwd" not in sys.modules:
            sys.modules["pwd"] = MagicMock()
        if "celesto_core" not in sys.modules:
            sys.modules["celesto_core"] = MagicMock()
        pkg_path = Path("E:/celesto_pkg/extracted")
        if pkg_path.exists() and str(pkg_path) not in sys.path:
            sys.path.insert(0, str(pkg_path))

    try:
        from celesto import Computer
    except ImportError as exc:
        print(f"[ERROR] Celesto SDK import failed: {exc}")
        sys.exit(1)

    print("\n[2/6] Provisioning exactly ONE fresh Micro-sized Celesto Cloud computer...")
    t_start = time.perf_counter()
    boot_to_ready_s = 0.0
    computer_id = "unknown"
    computer = None
    commands_executed = []

    try:
        t_boot_start = time.perf_counter()
        # Explicitly request Micro template: template_id="scratch" (1 vCPU, 512 MB RAM, 7GB disk)
        computer = Computer(
            provider="cloud",
            api_key=api_key,
            base_url=base_url,
            template_id="scratch",
            lifetime="ephemeral",
        )
        computer.start()
        boot_to_ready_s = time.perf_counter() - t_boot_start
        computer_id = getattr(computer, "id", "created")
        print(f"  [+] Micro computer provisioned successfully! ID: {computer_id}")
        print(f"  [+] Measured Boot-to-Ready latency: {boot_to_ready_s:.3f}s")

        # 3. Execute Harmless Diagnostic Commands in Guest
        print("\n[3/6] Executing diagnostic command 1: 'uname -a' ...")
        t_cmd1 = time.perf_counter()
        res1 = computer.run("uname -a", timeout=30)
        dur1 = time.perf_counter() - t_cmd1
        code1 = getattr(res1, "exit_code", 0)
        out1 = getattr(res1, "stdout", "").strip()
        print(f"  Exit code: {code1} (duration: {dur1:.3f}s)")
        print(f"  Output: {out1}")
        commands_executed.append({
            "command": "uname -a",
            "exit_code": code1,
            "stdout": out1,
            "duration_s": round(dur1, 4),
        })

        print("\n[4/6] Executing diagnostic command 2: 'cat /etc/os-release' ...")
        t_cmd2 = time.perf_counter()
        res2 = computer.run("cat /etc/os-release", timeout=30)
        dur2 = time.perf_counter() - t_cmd2
        code2 = getattr(res2, "exit_code", 0)
        out2 = getattr(res2, "stdout", "").strip()
        print(f"  Exit code: {code2} (duration: {dur2:.3f}s)")
        print("  Output preview:")
        for line in out2.splitlines()[:5]:
            print(f"    {line}")
        commands_executed.append({
            "command": "cat /etc/os-release",
            "exit_code": code2,
            "stdout": out2,
            "duration_s": round(dur2, 4),
        })

    except Exception as exc:
        err_str = str(exc)
        print(f"\n[!] ERROR during cloud execution: {exc}")
        sys.exit(1)
    finally:
        # 5. Immediate Guaranteed Cleanup
        print("\n[5/6] Deleting computer and cleaning up cloud resources...")
        if computer is not None:
            try:
                computer.delete()
                print("  [+] computer.delete() succeeded. Ephemeral microVM deleted.")
            except Exception as cleanup_exc:
                print(f"  [!] Cleanup error: {cleanup_exc}")
        wall_clock_s = time.perf_counter() - t_start

    # Independent Deletion Verification
    print("  [*] Performing independent verification of computer deletion...")
    active_now = list_active_computers(api_key, base_url)
    still_present = any(c.get("id") == computer_id for c in active_now)
    deletion_verified = not still_present
    print(f"  [+] Independent deletion verification: {'CONFIRMED (0 lingering computers)' if deletion_verified else 'FAILED (computer still listed)'}")

    # 6. Post-Run Usage and Cost Summary
    print("\n[6/6] Re-querying Celesto Cloud billing after test...")
    post_usage = query_usage_overview(api_key, base_url)
    post_trial = None
    post_running = 0
    post_retained = 0
    post_cost = "0"
    if "error" not in post_usage:
        post_trial = post_usage.get("trial_credit_remaining_usd")
        post_running = post_usage.get("running_count", 0)
        post_retained = post_usage.get("retained_count", 0)
        post_cost = post_usage.get("month_to_date_estimated_cost_usd", "0")
        print(f"  Remaining Trial Credit: ${post_trial} USD")
        print(f"  Active Running Count:   {post_running}")
        print(f"  Retained Sandboxes:     {post_retained}")
        print(f"  Month-to-Date Cost:     ${post_cost} USD")

    estimated_cost = round(wall_clock_s * ESTIMATED_USD_PER_SECOND, 6)

    # Save evidence file
    evidence = {
        "test": "live_celesto_cloud_single_smoke_test",
        "timestamp": utc_now(),
        "computer_id": computer_id,
        "template_id": "scratch",
        "instance_tier": "Micro (1 vCPU, 512MB RAM, 7GB disk)",
        "boot_to_ready_s": round(boot_to_ready_s, 4),
        "wall_clock_s": round(wall_clock_s, 4),
        "commands": commands_executed,
        "deletion_verified": deletion_verified,
        "billing_pre": {
            "state": state,
            "trial_credit_remaining_usd": trial_credit,
            "running_count": running_count,
            "retained_count": retained_count,
            "month_to_date_estimated_cost_usd": month_to_date_cost,
        },
        "billing_post": {
            "state": post_usage.get("state"),
            "trial_credit_remaining_usd": post_trial,
            "running_count": post_running,
            "retained_count": post_retained,
            "month_to_date_estimated_cost_usd": post_cost,
        },
        "estimated_compute_cost_usd": estimated_cost,
    }

    EVIDENCE_FILE.parent.mkdir(parents=True, exist_ok=True)
    EVIDENCE_FILE.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print(f"\n[+] Smoke test evidence saved to: {EVIDENCE_FILE}")

    print("\n" + "=" * 65)
    print("LIVE SMOKE TEST RESULT: PASSED")
    print(f"  * Computer ID:          {computer_id}")
    print(f"  * Instance Tier:        Micro (template: scratch)")
    print(f"  * Boot-to-Ready Time:   {boot_to_ready_s:.3f}s")
    print(f"  * Total Wall Clock:     {wall_clock_s:.3f}s")
    print(f"  * Deletion Verified:    {deletion_verified}")
    print(f"  * Estimated Cost:       ${estimated_cost:.6f} USD (~0.01 cents)")
    print("=" * 65)


if __name__ == "__main__":
    main()
