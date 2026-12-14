import asyncio
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from agent.workflow import AutonomousRemediationAgent, WorkflowExecutionError
from api.audit import read_command_audit_log
from api.ledger import RunLedger
from api.sandbox import CelestoRunner, MockCelestoRunner, SandboxError


@pytest.fixture
def test_ledger(tmp_path):
    return RunLedger(f"sqlite:///{tmp_path / 'workflow_test.db'}")


# ==============================================================================
# Autonomous 10-Step Workflow Unit Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_workflow_successful_10_steps(test_ledger, tmp_path):
    """Verify autonomous workflow executes all 10 steps successfully to completion."""
    trace_file = tmp_path / "test_trace_success.jsonl"
    runner = MockCelestoRunner()
    sandbox_name = "sbx-wfsuccess01"
    run_id = "run-wf-success01"

    test_ledger.create(
        run_id=run_id,
        sandbox_name=sandbox_name,
        problem_id="prob-sec-01",
        state="created",
        execution_target="celesto_sandbox",
    )

    agent = AutonomousRemediationAgent(
        runner=runner,
        ledger=test_ledger,
        sandbox_name=sandbox_name,
        run_id=run_id,
        recovery_policy="rollback",
        trace_file_path=trace_file,
    )

    result = await agent.run()

    assert result["status"] == "succeeded"
    assert result["steps_completed"] == 10
    assert result["run_id"] == run_id
    assert result["sandbox_name"] == sandbox_name

    # Verify ledger state
    run_record = test_ledger.get(run_id)
    assert run_record["state"] == "succeeded"
    assert "Workflow completed successfully" in run_record["output"]
    assert run_record["completed_at"] is not None

    # Verify 10 trace entries
    assert len(agent.trace_entries) == 10
    assert all(entry["status"] == "succeeded" for entry in agent.trace_entries)


@pytest.mark.asyncio
async def test_step7_failure_with_rollback_recovery(test_ledger, tmp_path):
    """Step 7 failure triggers rollback recovery policy and completes remaining steps."""
    trace_file = tmp_path / "test_trace_rollback.jsonl"
    runner = MockCelestoRunner()
    sandbox_name = "sbx-wfrollback01"
    run_id = "run-wf-rollback01"

    test_ledger.create(
        run_id=run_id,
        sandbox_name=sandbox_name,
        problem_id="prob-sec-01",
        state="created",
        execution_target="celesto_sandbox",
    )

    agent = AutonomousRemediationAgent(
        runner=runner,
        ledger=test_ledger,
        sandbox_name=sandbox_name,
        run_id=run_id,
        recovery_policy="rollback",
        inject_failure_step=7,
        trace_file_path=trace_file,
    )

    result = await agent.run()

    assert result["status"] == "succeeded"
    assert test_ledger.get(run_id)["state"] == "succeeded"

    # Verify policy_applied event in trace
    policy_events = [e for e in agent.trace_entries if e.get("event") == "policy_applied"]
    assert len(policy_events) == 1
    assert policy_events[0]["policy"] == "rollback"
    assert policy_events[0]["step"] == 7
    assert policy_events[0]["recovery_succeeded"] is True

    # Verify step 7 failed in trace
    step7_entry = next(e for e in agent.trace_entries if e.get("step") == 7 and e.get("status") == "failed")
    assert "Injected deliberate fault" in step7_entry["error"]


@pytest.mark.asyncio
async def test_step7_failure_with_resume_recovery(test_ledger, tmp_path):
    """Step 7 failure triggers resume recovery policy."""
    trace_file = tmp_path / "test_trace_resume.jsonl"
    runner = MockCelestoRunner()
    sandbox_name = "sbx-wfresume001"
    run_id = "run-wf-resume001"

    test_ledger.create(
        run_id=run_id,
        sandbox_name=sandbox_name,
        problem_id="prob-sec-01",
        state="created",
        execution_target="celesto_sandbox",
    )

    agent = AutonomousRemediationAgent(
        runner=runner,
        ledger=test_ledger,
        sandbox_name=sandbox_name,
        run_id=run_id,
        recovery_policy="resume",
        inject_failure_step=7,
        trace_file_path=trace_file,
    )

    result = await agent.run()
    assert result["status"] == "succeeded"

    policy_events = [e for e in agent.trace_entries if e.get("event") == "policy_applied"]
    assert len(policy_events) == 1
    assert policy_events[0]["policy"] == "resume"


@pytest.mark.asyncio
async def test_step7_failure_with_fresh_recovery(test_ledger, tmp_path):
    """Step 7 failure triggers fresh sandbox recovery policy."""
    trace_file = tmp_path / "test_trace_fresh.jsonl"
    runner = MockCelestoRunner()
    sandbox_name = "sbx-wffresh0001"
    run_id = "run-wf-fresh0001"

    test_ledger.create(
        run_id=run_id,
        sandbox_name=sandbox_name,
        problem_id="prob-sec-01",
        state="created",
        execution_target="celesto_sandbox",
    )

    agent = AutonomousRemediationAgent(
        runner=runner,
        ledger=test_ledger,
        sandbox_name=sandbox_name,
        run_id=run_id,
        recovery_policy="fresh",
        inject_failure_step=7,
        trace_file_path=trace_file,
    )

    result = await agent.run()
    assert result["status"] == "succeeded"

    policy_events = [e for e in agent.trace_entries if e.get("event") == "policy_applied"]
    assert len(policy_events) == 1
    assert policy_events[0]["policy"] == "fresh"


@pytest.mark.asyncio
async def test_failed_recovery_handling(test_ledger, tmp_path):
    """When recovery itself fails or is invalid, the workflow transitions to terminal failed."""
    trace_file = tmp_path / "test_trace_fail.jsonl"
    runner = MockCelestoRunner()
    sandbox_name = "sbx-wffailrec01"
    run_id = "run-wf-failrec01"

    test_ledger.create(
        run_id=run_id,
        sandbox_name=sandbox_name,
        problem_id="prob-sec-01",
        state="created",
        execution_target="celesto_sandbox",
    )

    agent = AutonomousRemediationAgent(
        runner=runner,
        ledger=test_ledger,
        sandbox_name=sandbox_name,
        run_id=run_id,
        recovery_policy="invalid_policy",  # Will raise WorkflowExecutionError in recovery
        inject_failure_step=7,
        trace_file_path=trace_file,
    )

    with pytest.raises(WorkflowExecutionError) as exc_info:
        await agent.run()
    assert exc_info.value.step == 7

    # Verify ledger updated to terminal failed
    run_record = test_ledger.get(run_id)
    assert run_record["state"] == "failed"
    assert "Unrecognized recovery policy" in run_record["error"]


@pytest.mark.asyncio
async def test_audit_log_captures_all_workflow_commands(test_ledger, tmp_path):
    """All workflow commands executed by the agent are recorded in logs/commands.jsonl."""
    log_file = tmp_path / "commands.jsonl"
    runner = MockCelestoRunner()
    runner.safety_guard.log_file_path = log_file

    sandbox_name = "sbx-wfaudit0001"
    run_id = "run-wf-audit0001"

    test_ledger.create(
        run_id=run_id,
        sandbox_name=sandbox_name,
        problem_id="prob-sec-01",
        state="created",
        execution_target="celesto_sandbox",
    )

    agent = AutonomousRemediationAgent(
        runner=runner,
        ledger=test_ledger,
        sandbox_name=sandbox_name,
        run_id=run_id,
        recovery_policy="rollback",
    )

    await agent.run()

    entries = read_command_audit_log(log_file_path=log_file)
    assert len(entries) >= 10
    assert all(e["sandbox_name"] == sandbox_name for e in entries)
    assert all(e["execution_target"] == "celesto_sandbox" for e in entries)
    assert all(e["decision"] in ("allow", "block") for e in entries)


# ==============================================================================
# Live Celesto Cloud Workflow Integration Test (Conditional)
# ==============================================================================


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("RUN_LIVE_CELESTO_TESTS") != "1" or not os.getenv("CELESTO_API_KEY"),
    reason="Live Celesto Cloud test requires RUN_LIVE_CELESTO_TESTS=1 and CELESTO_API_KEY",
)
@pytest.mark.asyncio
async def test_live_celesto_cloud_10_step_workflow(test_ledger):
    """Live execution of 10-step autonomous agent workflow inside Celesto Cloud microVM."""
    runner = CelestoRunner()
    sandbox_name = "sbx-livewf00001"
    run_id = "run-live-wf-001"

    test_ledger.create(
        run_id=run_id,
        sandbox_name=sandbox_name,
        problem_id="prob-live-audit",
        state="created",
        execution_target="celesto_sandbox",
    )

    agent = AutonomousRemediationAgent(
        runner=runner,
        ledger=test_ledger,
        sandbox_name=sandbox_name,
        run_id=run_id,
        recovery_policy="rollback",
    )

    result = await agent.run()
    assert result["status"] == "succeeded"
    assert result["steps_completed"] == 10
