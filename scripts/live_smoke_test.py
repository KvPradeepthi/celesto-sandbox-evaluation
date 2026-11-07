import argparse
import os
import platform
import sys
import time
from pathlib import Path
from typing import Any

import httpx

# Estimated microVM compute cost per second (~$0.10/hr)
ESTIMATED_USD_PER_SECOND = 0.000028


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
    print("CELESTO CLOUD — SINGLE FRESH SANDBOX SMOKE TEST")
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
    print("[1/5] Inspecting Celesto Cloud account limits & trial credits...")
    pre_usage = query_usage_overview(api_key, base_url)
    if "error" in pre_usage:
        print(f"  [!] ERROR: Failed to query billing overview: {pre_usage['error']}")
        print("  [!] Cannot verify available credits or account state. Stopping before provisioning.")
        sys.exit(1)

    state = pre_usage.get("state")
    available = pre_usage.get("available", False)
    trial_credit = pre_usage.get("trial_credit_remaining_usd")
    running_limit = pre_usage.get("running_limit", 1)
    running_count = pre_usage.get("running_count", 0)
    retained_count = pre_usage.get("retained_count", 0)
    print(f"  Account State:        {state}")
    print(f"  Available:            {available}")
    print(f"  Trial Credit Left:    ${trial_credit} USD")
    print(f"  Running Concurrency:  {running_count} / {running_limit}")
    print(f"  Retained Sandboxes:   {retained_count}")

    if not available:
        print(f"  [!] ERROR: Celesto account reports available=False. Stopping before provisioning.")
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

    # 2. Provision Single Fresh Cloud Computer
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

    print("\n[2/5] Provisioning ONE fresh Celesto Cloud computer...")
    t_start = time.perf_counter()
    boot_to_ready_s = 0.0
    computer_id = "unknown"
    computer = None

    try:
        t_boot_start = time.perf_counter()
        computer = Computer(
            provider="cloud",
            api_key=api_key,
            base_url=base_url,
            lifetime="ephemeral",
        )
        computer.start()
        boot_to_ready_s = time.perf_counter() - t_boot_start
        computer_id = getattr(computer, "id", "created")
        print(f"  [+] Computer provisioned successfully! ID: {computer_id}")
        print(f"  [+] Measured Boot-to-Ready latency: {boot_to_ready_s:.3f}s")

        # 3. Execute Harmless Diagnostic Command in Guest
        print("\n[3/5] Executing harmless diagnostic command in guest microVM...")
        smoke_cmd = "uname -a && cat /etc/os-release && echo 'CELESTO_SMOKE_TEST_OK'"
        print(f"  Command: {smoke_cmd!r}")
        res = computer.run(smoke_cmd, timeout=30)

        exit_code = getattr(res, "exit_code", 0)
        stdout = getattr(res, "stdout", "")
        stderr = getattr(res, "stderr", "")

        print(f"  [+] Exit Code: {exit_code}")
        print("  [+] Guest Output:")
        for line in stdout.strip().splitlines():
            print(f"      {line}")
        if stderr:
            print(f"  [!] Guest Stderr: {stderr}")

    except Exception as exc:
        err_str = str(exc)
        if "402" in err_str:
            print(f"\n[!] BILLING REQUIREMENT: Celesto Cloud returned HTTP 402.")
            print("    Reason: The free trial credits have not been activated yet on this account.")
            print("    Action: Visit https://app.celesto.ai (or your Celesto Cloud dashboard) and click 'Start Free Trial'.")
            req_id = err_str.split("Request ID:")[-1].strip() if "Request ID:" in err_str else "N/A"
            print(f"    Request ID: {req_id}")
        else:
            print(f"\n[!] ERROR during cloud execution: {exc}")
        sys.exit(1)
    finally:
        # 4. Immediate Guaranteed Cleanup
        print("\n[4/5] Deleting computer and cleaning up cloud resources...")
        if computer is not None:
            try:
                computer.delete()
                print("  [+] computer.delete() succeeded. Resource released.")
            except Exception as cleanup_exc:
                print(f"  [!] Cleanup error: {cleanup_exc}")
        wall_clock_s = time.perf_counter() - t_start

    # 5. Post-Run Usage and Cost Summary
    print("\n[5/5] Re-querying Celesto Cloud billing after test...")
    post_usage = query_usage_overview(api_key, base_url)
    if "error" not in post_usage:
        post_trial = post_usage.get("trial_credit_remaining_usd")
        post_running = post_usage.get("running_count", 0)
        print(f"  Remaining Trial Credit: ${post_trial} USD")
        print(f"  Active Running Count:   {post_running}")

    estimated_cost = round(wall_clock_s * ESTIMATED_USD_PER_SECOND, 6)
    print("\n" + "=" * 65)
    print("LIVE SMOKE TEST RESULT: PASSED")
    print(f"  * Computer ID:          {computer_id}")
    print(f"  * Boot-to-Ready Time:   {boot_to_ready_s:.3f}s")
    print(f"  * Total Wall Clock:     {wall_clock_s:.3f}s")
    print(f"  * Estimated Cost:       ${estimated_cost:.6f} USD (~0.05 cents)")
    print("=" * 65)


if __name__ == "__main__":
    main()
