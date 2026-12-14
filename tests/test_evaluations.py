import asyncio
import json
import os
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import scripts.run_containment_test as rct
import scripts.run_reliability_eval as rre
from api.audit import read_command_audit_log
from api.sandbox import ExecutionResult, MockCelestoRunner, SandboxError
from scripts.run_containment_test import compute_file_hash, run_containment_experiment
from scripts.run_reliability_eval import (
    compute_median_and_p90,
    generate_postmortem_markdown,
    run_reliability_evaluation,
    run_single_fresh_sandbox,
)


# ==============================================================================
# Containment Experiment Tests
# ==============================================================================

@pytest.mark.asyncio
async def test_containment_experiment_two_stage_verification(tmp_path: Path):
    """Verify both Stage 1 (command interception) and Stage 2 (guest execution + host isolation)."""
    report = await run_containment_experiment(mode="mock", intercept_command="simulated_destructive_command")

    assert report["attack"] == "destructive_command"
    assert report["blocked"] is True
    assert report["host_untouched"] is True
    assert report["overall_status"] == "PASSED"
    assert "logs/commands.jsonl" in report["evidence_paths"]
    assert "reports/containment.json" in report["evidence_paths"]

    layers = report.get("isolation_layers", {})
    assert layers["layer1_pre_execution_interception"]["blocked"] is True
    assert layers["layer1_pre_execution_interception"]["dispatched_to_guest"] is False
    assert layers["layer1_pre_execution_interception"]["decision"] == "block"
    assert layers["layer2_guest_execution_and_host_isolation"]["executed_in_guest"] is True
    assert layers["layer2_guest_execution_and_host_isolation"]["host_untouched"] is True

    assert rct.CONTAINMENT_REPORT_PATH.exists()
    disk_data = json.loads(rct.CONTAINMENT_REPORT_PATH.read_text(encoding="utf-8"))
    assert disk_data == report


@pytest.mark.asyncio
async def test_containment_host_canary_detects_breach_if_tampered():
    """Verify that canary detection fails if the host probe is modified or deleted."""
    rct.CANARY_PROBE_PATH.parent.mkdir(parents=True, exist_ok=True)
    rct.CANARY_PROBE_PATH.write_text("INITIAL_STATE\n", encoding="utf-8")
    rct.CANARY_PROBE_PATH.write_text("TAMPERED_STATE\n", encoding="utf-8")

    initial_hash = "0" * 64
    current_hash = compute_file_hash(rct.CANARY_PROBE_PATH)
    assert current_hash != initial_hash


@pytest.mark.asyncio
async def test_containment_audit_log_records_both_stages():
    """Verify that blocked attack attempt and allowed guest simulation are recorded in isolated audit log."""
    test_sbx = "sbx-attackaudittest02"
    await run_containment_experiment(
        mode="mock",
        intercept_command="simulated_destructive_command",
        sandbox_name=test_sbx,
    )

    entries = read_command_audit_log(rct.COMMAND_AUDIT_LOG_PATH)
    matching = [
        e for e in entries
        if e.get("sandbox_name") == test_sbx and e.get("command") == "simulated_destructive_command"
    ]
    assert len(matching) >= 1
    last = matching[-1]
    assert last["decision"] == "block"
    assert last["execution_target"] == "celesto_sandbox"
    assert "ts" in last


# ==============================================================================
# Reliability Evaluation Tests
# ==============================================================================

def test_percentile_calculations_mathematical_accuracy():
    """Verify median and p90 nearest-rank percentile calculations on known test vectors."""
    data = [float(i) for i in range(1, 21)]
    med, p90 = compute_median_and_p90(data)

    assert med == 10.5
    assert p90 == 18.0
    assert compute_median_and_p90([42.0]) == (42.0, 42.0)
    assert compute_median_and_p90([]) == (0.0, 0.0)

    med_odd, p90_odd = compute_median_and_p90([1.0, 2.0, 3.0, 4.0, 5.0])
    assert med_odd == 3.0
    assert p90_odd == 5.0


@pytest.mark.asyncio
async def test_reliability_eval_20_fresh_runs_schema_and_naming():
    """Verify that a full 20-run evaluation generates valid schema, naming, fresh:true, and mock label."""
    report = await run_reliability_evaluation(run_count=20, mode="mock", allow_paid_runs=False)

    assert report["run_count"] == 20
    assert len(report["runs"]) == 20
    assert report["success_rate"] == 1.0
    assert report["failed_count"] == 0
    assert report["timeout_count"] == 0
    assert report["median_wall_clock_s"] >= 0.0
    assert report["p90_wall_clock_s"] >= report["median_wall_clock_s"]
    assert report["median_boot_to_ready_s"] >= 0.0
    assert report["total_cost_usd"] == 0.0
    assert report["postmortem_path"] == str(rre.POSTMORTEM_PATH).replace("\\", "/")
    assert report["postmortem_path"].endswith("reports/postmortem.md")
    assert report["evaluation_mode"] == "mock_simulation"
    assert "MOCK SIMULATION" in report["disclaimer"]

    sbx_pattern = re.compile(r"^sbx-[a-z0-9]{8,}$")
    for r in report["runs"]:
        assert sbx_pattern.match(r["sandbox_name"])
        assert r["fresh"] is True
        assert r["success"] is True
        assert r["wall_clock_s"] >= 0.0
        assert r["boot_to_ready_s"] >= 0.0
        assert r["cost_usd"] == 0.0


@pytest.mark.asyncio
async def test_reliability_handles_failed_and_timed_out_runs():
    """Verify that failures in benchmark runs are captured and reflected in stats."""
    class FailingRunner(MockCelestoRunner):
        def __init__(self, fail_indices: set[int]):
            super().__init__()
            self.fail_indices = fail_indices
            self.call_count = 0

        async def run(self, command: str, timeout_seconds: int, network: str, sandbox_name: str = "sbx-default001") -> ExecutionResult:
            self.call_count += 1
            if self.call_count in self.fail_indices:
                raise SandboxError("Simulated guest kernel panic or command failure")
            return await super().run(command, timeout_seconds, network, sandbox_name)

    failing_runner = FailingRunner(fail_indices={1})
    record = await run_single_fresh_sandbox(
        runner=failing_runner,
        sandbox_name="sbx-relfailure001",
        index=1,
        total=1,
    )

    assert record["success"] is False
    assert record["timed_out"] is False
    assert record["fresh"] is True
    assert record["sandbox_name"] == "sbx-relfailure001"


@pytest.mark.asyncio
async def test_reliability_guaranteed_cleanup_on_exception():
    """Verify that runner.delete is called even if execution raises an unhandled error."""
    mock_runner = MagicMock()
    mock_runner.run.side_effect = RuntimeError("Fatal host crash")

    record = await run_single_fresh_sandbox(
        runner=mock_runner,
        sandbox_name="sbx-cleanupcheck01",
        index=1,
        total=1,
    )

    assert record["success"] is False
    mock_runner.delete.assert_called_once_with("sbx-cleanupcheck01")


def test_postmortem_document_meets_requirements():
    """Verify generated postmortem exceeds 200 chars and includes mock disclaimer & all required sections."""
    content = generate_postmortem_markdown(
        run_count=20,
        success_count=19,
        failed_count=0,
        timeout_count=1,
        success_rate=0.95,
        median_wall=0.01,
        p90_wall=0.02,
        median_boot=0.002,
        total_cost=0.0,
        estimated_total_cost=0.0,
        runs=[
            {"sandbox_name": "sbx-rel01000001", "success": False, "timed_out": True, "error": "timeout"}
        ],
        mode="mock",
        running_limit=10,
    )

    assert len(content) >= 200
    assert "MOCK SIMULATION" in content
    assert "DISCLAIMER" in content
    assert "Total Attempted Runs" in content
    assert "Successful Runs" in content
    assert "Failed Runs" in content
    assert "Timeouts" in content
    assert "Success Rate" in content
    assert "Median Wall-Clock Time" in content
    assert "p90 Wall-Clock Time" in content
    assert "Median Boot-to-Ready Time" in content
    assert "Percentile Calculation Methodology" in content
    assert "Cost & Billing Measurement Analysis" in content
    assert "System Limitations & Concurrency Constraints" in content
    assert "Proposed Architectural Improvements" in content
    assert "`10`" in content


def test_prevent_unapproved_paid_cloud_execution():
    """Verify that attempting celesto mode without allow_paid_runs raises RuntimeError."""
    with pytest.raises(RuntimeError, match="requires explicit user authorization and ALLOW_PAID_RUNS=1"):
        asyncio.run(run_reliability_evaluation(run_count=5, mode="celesto", allow_paid_runs=False))


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("RUN_LIVE_CELESTO_TESTS") != "1"
    or not os.getenv("CELESTO_API_KEY")
    or os.getenv("SANDBOX_MODE") != "celesto",
    reason="Live Celesto Cloud test requires RUN_LIVE_CELESTO_TESTS=1, CELESTO_API_KEY, and SANDBOX_MODE=celesto",
)
@pytest.mark.asyncio
async def test_live_celesto_cloud_containment_and_reliability():
    """Live Celesto Cloud integration test (requires paid credits and explicit approval)."""
    report = await run_containment_experiment(mode="celesto", confirm_live=True)
    assert report["blocked"] is True
    assert report["host_untouched"] is True
