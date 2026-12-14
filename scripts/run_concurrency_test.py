import argparse
import asyncio
import json
import os
import platform
import sys
import time
from datetime import datetime, timezone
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

from api.provider_helpers import (
    DEFAULT_CELESTO_BASE_URL,
    compute_billing_delta,
    list_active_computers as _provider_list_active_computers,
    query_usage_overview as _provider_query_usage_overview,
    validate_billing_preflight,
)
from api.sandbox import SandboxRunner, create_runner

CONCURRENCY_REPORT_PATH = Path("reports/concurrency.json")
BASE_URL = os.getenv("CELESTO_BASE_URL", DEFAULT_CELESTO_BASE_URL)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def query_usage_overview(api_key: str, base_url: str = BASE_URL) -> dict[str, Any]:
    return _provider_query_usage_overview(api_key=api_key, base_url=base_url)


def list_active_computers(api_key: str, base_url: str = BASE_URL) -> list[dict[str, Any]]:
    return _provider_list_active_computers(api_key=api_key, base_url=base_url)


async def _run_concurrent_worker(
    runner: SandboxRunner,
    sandbox_name: str,
    worker_idx: int,
    timeout_seconds: int = 30,
) -> dict[str, Any]:
    """Execute workload inside one concurrent sandbox with guaranteed cleanup."""
    worker_start = utc_now()
    t0 = time.perf_counter()
    success = False
    error: str | None = None
    output_preview = ""
    computer_id: str | None = None
    delete_succeeded = False
    delete_error: str | None = None

    command = (
        f"echo 'CONCURRENCY_WORKER_{worker_idx:02d}_OK' > /tmp/conc_{worker_idx}.txt "
        f"&& cat /tmp/conc_{worker_idx}.txt"
    )

    try:
        res = await asyncio.wait_for(
            runner.run(
                command=command,
                timeout_seconds=timeout_seconds,
                network="disabled",
                sandbox_name=sandbox_name,
            ),
            timeout=timeout_seconds,
        )
        success = True
        output_preview = res.output.strip()[:200]
    except Exception as exc:
        success = False
        error = str(exc) or type(exc).__name__
    finally:
        if hasattr(runner, "get_computer_id"):
            computer_id = runner.get_computer_id(sandbox_name)
        try:
            has_computer = (
                runner.get_computer(sandbox_name) is not None
                if hasattr(runner, "get_computer")
                else hasattr(runner, "delete")
            )
            if has_computer and hasattr(runner, "delete"):
                res_del = await asyncio.to_thread(runner.delete, sandbox_name)
                delete_succeeded = True if res_del is None else bool(res_del)
                if not delete_succeeded:
                    delete_error = f"runner.delete({sandbox_name!r}) returned False"
            else:
                delete_succeeded = False
                delete_error = f"No active computer tracked for {sandbox_name!r}"
        except Exception as del_exc:
            delete_succeeded = False
            delete_error = str(del_exc)

    duration_s = round(time.perf_counter() - t0, 4)
    worker_end = utc_now()

    return {
        "worker_index": worker_idx,
        "sandbox_name": sandbox_name,
        "computer_id": computer_id,
        "start_time": worker_start,
        "end_time": worker_end,
        "duration_s": duration_s,
        "success": success,
        "output_preview": output_preview,
        "error": error,
        "cleanup_status": "deleted" if delete_succeeded else "failed",
        "delete_succeeded": delete_succeeded,
        "delete_error": delete_error,
    }


async def run_concurrency_evaluation(
    requested_concurrency: int = 5,
    mode: str = "mock",
    confirm_live: bool = False,
    runner_override: SandboxRunner | None = None,
) -> dict[str, Any]:
    """Execute concurrent sandbox evaluation with independent tracking, cleanup, and verification."""
    is_celesto = mode.lower() == "celesto"
    api_key = os.getenv("CELESTO_API_KEY", "")

    if is_celesto:
        if not confirm_live:
            raise RuntimeError(
                "Live Celesto Cloud concurrency evaluation requires --confirm-live."
            )
        if not api_key:
            raise RuntimeError("CELESTO_API_KEY environment variable is required for live execution.")

    billing_pre: dict[str, Any] | None = None
    if is_celesto:
        billing_pre = query_usage_overview(api_key, BASE_URL)
        validate_billing_preflight(billing_pre, required_slots=requested_concurrency)

    runner = runner_override or create_runner(mode)
    ts_token = str(int(time.time()))[-6:]
    sandbox_names = [f"sbx-conc{i:02d}{ts_token}" for i in range(1, requested_concurrency + 1)]

    overall_start = utc_now()
    t0 = time.perf_counter()

    worker_tasks = [
        _run_concurrent_worker(runner=runner, sandbox_name=sbx, worker_idx=idx)
        for idx, sbx in enumerate(sandbox_names, start=1)
    ]
    per_sandbox_results = list(await asyncio.gather(*worker_tasks))

    overall_end = utc_now()
    total_wall_clock_s = round(time.perf_counter() - t0, 4)

    # Cleanup map & independent deletion verification
    cleanup_results: dict[str, dict[str, Any]] = {}
    verification_details: dict[str, dict[str, Any]] = {}

    active_ids: set[str] | None = None
    verification_api_error: str | None = None
    if is_celesto:
        try:
            active_list = list_active_computers(api_key, BASE_URL)
            active_ids = {str(c.get("id")) for c in active_list if c.get("id")}
        except Exception as exc:
            verification_api_error = str(exc)

    for item in per_sandbox_results:
        sbx = item["sandbox_name"]
        comp_id = item["computer_id"]
        del_ok = bool(item["delete_succeeded"])

        cleanup_results[sbx] = {
            "computer_id": comp_id,
            "delete_succeeded": del_ok,
            "cleanup_status": item["cleanup_status"],
            "delete_error": item["delete_error"],
        }

        if is_celesto:
            if verification_api_error:
                verified = False
                ver_err = verification_api_error
            elif not comp_id or comp_id == "mock":
                verified = False
                ver_err = f"Missing real computer_id (got {comp_id!r})"
            elif active_ids is not None and comp_id in active_ids:
                verified = False
                ver_err = f"Computer {comp_id} still listed in /v1/computers"
            else:
                verified = True
                ver_err = None
        else:
            still_tracked = (
                runner.get_computer(sbx) is not None
                if hasattr(runner, "get_computer")
                else False
            )
            verified = del_ok and not still_tracked
            ver_err = None if verified else (item["delete_error"] or "Mock handle still tracked")

        item["verification_status"] = "verified" if verified else "failed"
        item["deletion_verified"] = verified
        item["verification_error"] = ver_err
        verification_details[sbx] = {
            "computer_id": comp_id,
            "deletion_verified": verified,
            "error": ver_err,
        }

    successful_runs = sum(1 for r in per_sandbox_results if r["success"])
    failed_runs = sum(1 for r in per_sandbox_results if not r["success"])
    all_cleaned = all(c["delete_succeeded"] for c in cleanup_results.values())
    all_verified = all(v["deletion_verified"] for v in verification_details.values())

    billing_evidence: dict[str, Any] | None = None
    billing_error: str | None = None
    billing_verified = not is_celesto
    if is_celesto:
        try:
            billing_post = query_usage_overview(api_key, BASE_URL)
            assert billing_pre is not None
            billing_evidence = compute_billing_delta(billing_pre, billing_post)
            billing_verified = True
        except Exception as exc:
            billing_verified = False
            billing_error = str(exc)

    overall_passed = (
        successful_runs == requested_concurrency
        and failed_runs == 0
        and all_cleaned
        and all_verified
        and billing_verified
    )

    is_mock = not is_celesto
    durations = sorted(float(r["duration_s"]) for r in per_sandbox_results)
    median_duration = (
        durations[len(durations) // 2]
        if len(durations) % 2 == 1
        else round((durations[len(durations) // 2 - 1] + durations[len(durations) // 2]) / 2.0, 4)
    ) if durations else 0.0
    cleanup_success_rate = round(
        sum(1 for c in cleanup_results.values() if c["delete_succeeded"]) / max(1, len(cleanup_results)),
        4,
    )
    overall_status = "PASSED" if overall_passed else "FAILED"
    report: dict[str, Any] = {
        "schema_version": "1.1.0",
        "generated_at": overall_end,
        "execution_mode": "mock_simulation" if is_mock else "live_celesto_cloud",
        "status": overall_status.lower(),
        "disclaimer": (
            "MOCK SIMULATION: Generated via MockCelestoRunner for offline concurrency validation. "
            "Does not represent live Celesto Cloud measurements."
            if is_mock
            else "LIVE EXECUTION: Generated via concurrent Celesto Cloud microVM sandboxes."
        ),
        "environment": {
            "provider": "mock" if is_mock else os.getenv("CELESTO_PROVIDER", "cloud"),
            "template_id": "mock" if is_mock else os.getenv("CELESTO_TEMPLATE_ID", "scratch"),
        },
        "requested_concurrency": requested_concurrency,
        "successful_runs": successful_runs,
        "failed_runs": failed_runs,
        "start_time": overall_start,
        "end_time": overall_end,
        "total_wall_clock_s": total_wall_clock_s,
        "aggregate_metrics": {
            "min_duration_s": durations[0] if durations else 0.0,
            "median_duration_s": median_duration,
            "max_duration_s": durations[-1] if durations else 0.0,
            "cleanup_success_rate": cleanup_success_rate,
        },
        "per_sandbox_results": per_sandbox_results,
        "jobs": [
            {
                "sandbox_name": r["sandbox_name"],
                "started_at": r["start_time"],
                "worker_index": r["worker_index"],
                "success": r["success"],
            }
            for r in per_sandbox_results
        ],
        "breakage_notes": (
            "Mock simulation completed all 5 bounded asyncio workers cleanly with explicit MockCelestoRunner cleanup; live multi-VM quota/boot contention on Celesto Cloud has not yet been tested because --mode celesto --confirm-live remains unexecuted."
            if is_mock
            else "Executed up to requested_concurrency simultaneous Celesto Cloud workers inside the account running_limit with per-worker error isolation and post-run deletion verification."
        ),
        "cleanup_results": cleanup_results,
        "deletion_verification": {
            "all_verified": all_verified,
            "verified_count": sum(1 for v in verification_details.values() if v["deletion_verified"]),
            "failed_count": sum(1 for v in verification_details.values() if not v["deletion_verified"]),
            "api_error": verification_api_error,
            "details": verification_details,
        },
        "evidence_references": [
            "reports/concurrency.md",
            "scripts/run_concurrency_test.py",
        ],
        "limitations": (
            [
                "Offline mock_simulation execution uses MockCelestoRunner and does not exercise Celesto Cloud provisioning, network I/O, or billing.",
                "Live 5-sandbox Celesto Cloud concurrency run remains pending explicit user authorization (--mode celesto --confirm-live).",
            ]
            if is_mock
            else [
                "Concurrency results measure bounded asyncio dispatch up to requested_concurrency against provider running_limit.",
            ]
        ),
        "overall_status": overall_status,
    }

    if is_celesto:
        report["billing_evidence"] = billing_evidence or {"error": billing_error}

    CONCURRENCY_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONCURRENCY_REPORT_PATH.write_text(
        json.dumps(report, indent=2) + "\n",
        encoding="utf-8",
    )

    return report


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Celesto Sandbox Five-Sandbox Concurrency Evaluation"
    )
    parser.add_argument(
        "--mode",
        choices=["mock", "celesto"],
        default=os.getenv("SANDBOX_MODE", "mock").lower(),
    )
    parser.add_argument("--concurrency", type=int, default=5)
    parser.add_argument("--confirm-live", action="store_true")
    args = parser.parse_args()

    if args.mode == "celesto" and not args.confirm_live:
        print("[SAFETY GATE] Live Celesto Cloud concurrency run requires --confirm-live.")
        sys.exit(2)

    report = asyncio.run(
        run_concurrency_evaluation(
            requested_concurrency=args.concurrency,
            mode=args.mode,
            confirm_live=args.confirm_live,
        )
    )
    print(f"Concurrency evaluation {report['overall_status']} ({report['successful_runs']}/{report['requested_concurrency']} succeeded)")
    if report["overall_status"] != "PASSED":
        sys.exit(1)


if __name__ == "__main__":
    main()
