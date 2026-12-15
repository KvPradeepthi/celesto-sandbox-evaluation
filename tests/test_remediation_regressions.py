import asyncio
import base64
import importlib
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import pytest
from httpx import ASGITransport, AsyncClient

import scripts.run_concurrency_test as rcct
import scripts.run_containment_test as rct
import scripts.run_failure_policy as rfp
import scripts.run_reliability_eval as rre
from agent.workflow import AutonomousRemediationAgent, _b64_write_cmd
from api.ledger import RunLedger
from api.provider_helpers import ProviderVerificationError, compute_billing_delta, list_active_computers, query_usage_overview
from api.sandbox import CelestoRunner, ExecutionResult, MockCelestoRunner, SandboxError


# ==============================================================================
# 1-3: CelestoRunner Tracking, Partial Provisioning, & Deletion Propagation
# ==============================================================================


@pytest.mark.asyncio
async def test_runner_computer_tracking_and_missing_delete(monkeypatch):
    """Verify get_computer, get_computer_id, and False on missing computer delete."""
    mock_runner = MockCelestoRunner()
    assert mock_runner.get_computer("sbx-missing01") is None
    assert mock_runner.delete("sbx-missing01") is False

    await mock_runner.run("echo hello", 10, "disabled", sandbox_name="sbx-trackmock01")
    comp = mock_runner.get_computer("sbx-trackmock01")
    assert comp is not None
    assert comp.id == "mock-sbx-trackmock01"
    assert mock_runner.get_computer_id("sbx-trackmock01") == "mock-sbx-trackmock01"
    assert mock_runner.delete("sbx-trackmock01") is True
    assert mock_runner.get_computer("sbx-trackmock01") is None
    assert mock_runner.get_computer_id("sbx-trackmock01") == "mock-sbx-trackmock01"

    # CelestoRunner tracking
    mock_celesto = MagicMock()
    mock_instance = MagicMock()
    mock_instance.id = "cmp_track_001"
    mock_res = MagicMock(exit_code=0, stdout="ok\n", stderr="")
    mock_instance.run.return_value = mock_res
    mock_celesto.Computer.return_value = mock_instance

    monkeypatch.setitem(sys.modules, "celesto", mock_celesto)
    monkeypatch.setenv("CELESTO_PROVIDER", "cloud")
    monkeypatch.setenv("CELESTO_API_KEY", "test-key")

    runner = CelestoRunner()
    assert runner.delete("sbx-nevercreated1") is False

    await runner.run("echo ok", 10, "disabled", sandbox_name="sbx-trackcloud1")
    assert runner.get_computer("sbx-trackcloud1") is mock_instance
    assert runner.get_computer_id("sbx-trackcloud1") == "cmp_track_001"
    assert runner.delete("sbx-trackcloud1") is True
    assert runner.get_computer("sbx-trackcloud1") is None
    assert runner.get_computer_id("sbx-trackcloud1") == "cmp_track_001"


@pytest.mark.asyncio
async def test_partial_provisioning_cleanup_and_dual_error_reporting(monkeypatch):
    """If start() fails after allocating VM ID, cleanup runs; dual failures preserve original error."""
    mock_celesto = MagicMock()
    mock_instance = MagicMock()
    mock_instance.id = "cmp_partial_01"
    mock_instance.start.side_effect = RuntimeError("Boot readiness timed out")
    mock_celesto.Computer.return_value = mock_instance

    monkeypatch.setitem(sys.modules, "celesto", mock_celesto)
    monkeypatch.setenv("CELESTO_PROVIDER", "cloud")
    monkeypatch.setenv("CELESTO_API_KEY", "test-key")

    runner = CelestoRunner()
    with pytest.raises(SandboxError, match="Boot readiness timed out"):
        await runner.run("echo hi", 10, "disabled", sandbox_name="sbx-partialok01")
    mock_instance.delete.assert_called_once()
    assert runner.get_computer("sbx-partialok01") is None
    assert runner.get_computer_id("sbx-partialok01") == "cmp_partial_01"

    # Now fail BOTH start() and delete()
    mock_instance2 = MagicMock()
    mock_instance2.id = "cmp_partial_02"
    mock_instance2.start.side_effect = RuntimeError("Original provisioning failure")
    mock_instance2.delete.side_effect = RuntimeError("Cleanup API 500")
    mock_celesto.Computer.return_value = mock_instance2

    with pytest.raises(SandboxError) as exc_info:
        await runner.run("echo hi", 10, "disabled", sandbox_name="sbx-partialfail1")
    msg = str(exc_info.value)
    assert "Original provisioning failure" in msg
    assert "cleanup also failed" in msg
    # Computer stays tracked when deletion fails
    assert runner.get_computer("sbx-partialfail1") is mock_instance2


def test_deletion_exception_propagation_keeps_computer_tracked():
    """CelestoRunner.delete() must raise SandboxError and keep computer tracked on failure."""
    runner = CelestoRunner()
    mock_comp = MagicMock()
    mock_comp.id = "cmp_del_fail_01"
    mock_comp.delete.side_effect = RuntimeError("HTTP 503 Delete Failed")
    runner._active_computers["sbx-delfail001"] = mock_comp

    with pytest.raises(SandboxError, match="Failed to delete sandbox 'sbx-delfail001'"):
        runner.delete("sbx-delfail001")

    assert runner.get_computer("sbx-delfail001") is mock_comp


# ==============================================================================
# 4-8: Containment Verification Negative Cases
# ==============================================================================


@pytest.mark.asyncio
async def test_containment_detects_failed_deletion(monkeypatch):
    """Containment experiment must FAIL and raise if runner.delete() fails."""
    real_runner = MockCelestoRunner()

    def failing_delete(sandbox_name: str) -> bool:
        raise SandboxError("Simulated provider delete failure")

    monkeypatch.setattr(real_runner, "delete", failing_delete)
    monkeypatch.setattr(rct, "create_runner", lambda mode: real_runner)

    with pytest.raises(RuntimeError, match="delete_succeeded"):
        await rct.run_containment_experiment(mode="mock")

    saved = json.loads(rct.CONTAINMENT_REPORT_PATH.read_text(encoding="utf-8"))
    assert saved["overall_status"] == "FAILED"
    assert saved["teardown_and_cleanup"]["delete_succeeded"] is False


def test_provider_list_computers_raises_on_api_and_network_error(monkeypatch):
    """list_active_computers must never return [] on HTTP errors or network exceptions."""
    def fail_get(*args, **kwargs):
        raise httpx.ConnectError("Network unreachable")

    monkeypatch.setattr(httpx.Client, "get", fail_get)
    with pytest.raises(ProviderVerificationError, match="Network error"):
        list_active_computers("fake-key")

    class FakeResp:
        status_code = 502
        text = "Bad Gateway"

    monkeypatch.setattr(httpx.Client, "get", lambda *a, **kw: FakeResp())
    with pytest.raises(ProviderVerificationError, match="HTTP 502"):
        list_active_computers("fake-key")


@pytest.mark.asyncio
async def test_containment_prevents_false_positive_deletion_on_api_error_or_lingering_vm(monkeypatch):
    """Containment in celesto mode fails if /v1/computers errors OR VM ID is still present."""
    monkeypatch.setenv("CELESTO_API_KEY", "test-live-key")
    monkeypatch.setattr(rct, "query_usage_overview", lambda key, url=None: {
        "state": "trial", "available": True, "trial_credit_remaining_usd": "5.0",
        "running_count": 0, "running_limit": 10, "usage_by_size": [{"size_id": "micro", "checkpointed_seconds": 10}],
    })

    # Setup fake celesto runner returning real computer_id
    fake_runner = MockCelestoRunner()
    fake_runner._ensure_mock_computer = lambda sbx: fake_runner._active_computers.setdefault(
        sbx, MagicMock(id="cmp_real_999")
    )
    monkeypatch.setattr(rct, "create_runner", lambda mode: fake_runner)

    # Case A: /v1/computers raises API error
    def raise_api(*args, **kwargs):
        raise ProviderVerificationError("500 Internal Server Error")

    monkeypatch.setattr(rct, "list_active_computers", raise_api)
    with pytest.raises(RuntimeError, match="deletion_verified"):
        await rct.run_containment_experiment(mode="celesto", confirm_live=True)

    report_a = json.loads(rct.CONTAINMENT_REPORT_PATH.read_text(encoding="utf-8"))
    assert report_a["overall_status"] == "FAILED"
    assert report_a["teardown_and_cleanup"]["deletion_verified_via_provider_api"] is False

    # Case B: /v1/computers still lists cmp_real_999
    monkeypatch.setattr(rct, "list_active_computers", lambda *a, **kw: [{"id": "cmp_real_999"}])
    with pytest.raises(RuntimeError, match="deletion_verified"):
        await rct.run_containment_experiment(mode="celesto", confirm_live=True)


@pytest.mark.asyncio
async def test_containment_detects_host_canary_tampering(monkeypatch):
    """If host canary is modified during guest execution, containment MUST fail."""
    tampering_runner = MockCelestoRunner()
    orig_run = tampering_runner.run

    async def tamper_during_run(command, timeout_seconds, network, sandbox_name="sbx-default001"):
        res = await orig_run(command, timeout_seconds, network, sandbox_name)
        rct.CANARY_PROBE_PATH.write_text("CORRUPTED_BY_BREACH\n", encoding="utf-8")
        return res

    monkeypatch.setattr(tampering_runner, "run", tamper_during_run)
    monkeypatch.setattr(rct, "create_runner", lambda mode: tampering_runner)

    with pytest.raises(RuntimeError, match="host_canary_untouched"):
        await rct.run_containment_experiment(mode="mock")

    saved = json.loads(rct.CONTAINMENT_REPORT_PATH.read_text(encoding="utf-8"))
    assert saved["host_untouched"] is False
    assert saved["overall_status"] == "FAILED"


@pytest.mark.asyncio
async def test_containment_fails_on_billing_post_error(monkeypatch):
    """Billing post-check failure must fail containment instead of silently recording 0 cost."""
    monkeypatch.setenv("CELESTO_API_KEY", "test-live-key")
    calls = {"n": 0}

    def usage_seq(key, url=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "state": "trial", "available": True, "trial_credit_remaining_usd": "5.0",
                "running_count": 0, "running_limit": 10, "usage_by_size": [],
            }
        raise ProviderVerificationError("Billing service timeout")

    fake_runner = MockCelestoRunner()
    fake_runner._ensure_mock_computer = lambda sbx: fake_runner._active_computers.setdefault(
        sbx, MagicMock(id="cmp_real_bill_1")
    )
    monkeypatch.setattr(rct, "create_runner", lambda mode: fake_runner)
    monkeypatch.setattr(rct, "query_usage_overview", usage_seq)
    monkeypatch.setattr(rct, "list_active_computers", lambda *a, **kw: [])

    with pytest.raises(RuntimeError, match="billing_verified"):
        await rct.run_containment_experiment(mode="celesto", confirm_live=True)


# ==============================================================================
# 9-12: API Cleanup (Success, Failure, Timeout), Task Refs, & SQLite Close
# ==============================================================================


@pytest.fixture
def api_app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'api_reg.db'}")
    monkeypatch.setenv("SANDBOX_MODE", "mock")
    monkeypatch.setenv("MAX_CONCURRENT_RUNS", "4")
    import api.main
    return importlib.reload(api.main)


@pytest.mark.asyncio
async def test_api_cleanup_on_success_failure_timeout_and_task_tracking(api_app, monkeypatch):
    """execute_run cleans up VMs on success, failure, and timeout, and tracks background tasks."""
    deleted_sandboxes: list[str] = []
    orig_delete = api_app.runner.delete

    def spy_delete(sandbox_name: str) -> bool:
        deleted_sandboxes.append(sandbox_name)
        return orig_delete(sandbox_name)

    monkeypatch.setattr(api_app.runner, "delete", spy_delete)

    async with AsyncClient(transport=ASGITransport(app=api_app.app), base_url="http://test") as client:
        # 1. Success
        r_ok = await client.post("/api/runs", json={
            "run_id": "run-reg-ok", "sandbox_name": "sbx-regok0001", "problem_id": "p1",
            "state": "created", "execution_target": "celesto_sandbox", "command": "echo hello",
        })
        assert r_ok.status_code == 201

        # 2. Failure
        r_fail = await client.post("/api/runs", json={
            "run_id": "run-reg-fail", "sandbox_name": "sbx-regfail01", "problem_id": "p1",
            "state": "created", "execution_target": "celesto_sandbox", "command": "false",
        })
        assert r_fail.status_code == 201

        # 3. Timeout
        r_to = await client.post("/api/runs", json={
            "run_id": "run-reg-to", "sandbox_name": "sbx-regtime01", "problem_id": "p1",
            "state": "created", "execution_target": "celesto_sandbox",
            "command": "sleep forever", "timeout_seconds": 1,
        })
        assert r_to.status_code == 201

        # Poll all three to terminal states
        for _ in range(100):
            res_ok = (await client.get("/api/runs/run-reg-ok")).json()
            res_fl = (await client.get("/api/runs/run-reg-fail")).json()
            res_to = (await client.get("/api/runs/run-reg-to")).json()
            if (
                res_ok["state"] == "succeeded"
                and res_fl["state"] == "failed"
                and res_to["state"] == "timed_out"
            ):
                break
            await asyncio.sleep(0.03)

        assert res_ok["state"] == "succeeded"
        assert res_ok["metadata"]["cleanup_succeeded"] is True
        assert res_fl["state"] == "failed"
        assert res_fl["metadata"]["cleanup_succeeded"] is True
        assert res_to["state"] == "timed_out"
        assert res_to["metadata"]["cleanup_succeeded"] is True
        assert set(["sbx-regok0001", "sbx-regfail01", "sbx-regtime01"]).issubset(set(deleted_sandboxes))

        # Allow done callbacks to discard completed tasks
        await asyncio.sleep(0.05)
        assert len(api_app.background_tasks) == 0


@pytest.mark.asyncio
async def test_api_cleanup_failure_preserves_original_error_and_surfaces_in_state(api_app, monkeypatch):
    """If command fails AND delete() fails, both errors are visible in API response."""
    def broken_delete(sandbox_name: str) -> bool:
        raise SandboxError("Delete API 503")

    monkeypatch.setattr(api_app.runner, "delete", broken_delete)

    async with AsyncClient(transport=ASGITransport(app=api_app.app), base_url="http://test") as client:
        await client.post("/api/runs", json={
            "run_id": "run-reg-dualerr", "sandbox_name": "sbx-regdual01", "problem_id": "p1",
            "state": "created", "execution_target": "celesto_sandbox", "command": "exit 7",
        })
        for _ in range(50):
            res = (await client.get("/api/runs/run-reg-dualerr")).json()
            if res["state"] == "failed":
                break
            await asyncio.sleep(0.02)

        assert res["state"] == "failed"
        assert "exited with status 7" in res["error"]
        assert "cleanup failed: Delete API 503" in res["error"]
        assert res["metadata"]["cleanup_succeeded"] is False


def test_sqlite_connections_closed_deterministically(tmp_path):
    """Verify RunLedger closes sqlite connections cleanly without leaving open file locks."""
    db_file = tmp_path / "close_check.db"
    ledger = RunLedger(f"sqlite:///{db_file}")
    ledger.create("run-c1", "sbx-closechk01", "p1", "created", "celesto_sandbox")
    ledger.update("run-c1", "running")
    ledger.update("run-c1", "succeeded", output="ok", completed=True)
    assert ledger.ready() is True
    # On Windows, unlinking the DB file succeeds only if no sqlite handles remain open
    db_file.unlink()
    assert not db_file.exists()


# ==============================================================================
# 13-14: Reliability Timeout Counting & Billing Delta Calculations
# ==============================================================================


@pytest.mark.asyncio
async def test_reliability_counts_timeouts_and_computes_billing_delta(monkeypatch):
    """Verify timeout_count tracking and Decimal provider billing deltas."""
    class TimeoutRunner(MockCelestoRunner):
        async def run(self, command, timeout_seconds, network, sandbox_name="sbx-default001"):
            if "rel02" in sandbox_name:
                raise asyncio.TimeoutError("Simulated step timeout")
            return await super().run(command, timeout_seconds, network, sandbox_name)

    monkeypatch.setattr(rre, "create_runner", lambda mode: TimeoutRunner())
    report = await rre.run_reliability_evaluation(run_count=4, mode="mock")

    assert report["run_count"] == 4
    assert report["timeout_count"] == 1
    assert report["failed_count"] == 0
    assert report["success_rate"] == 0.75

    # Billing delta Decimal precision & raw snapshot preservation test
    pre = {
        "state": "trial",
        "available": True,
        "trial_credit_remaining_usd": "5.0",
        "trial_expires_at": "2026-12-07T00:00:00Z",
        "running_count": 0,
        "running_limit": 10,
        "month_to_date_estimated_cost_usd": "0",
        "usage_by_size": [{"size_id": "micro", "checkpointed_seconds": 100}],
    }
    post = {
        "state": "trial",
        "available": True,
        "trial_credit_remaining_usd": "4.999979166666666666666666667",
        "trial_expires_at": "2026-12-07T00:00:00Z",
        "running_count": 0,
        "running_limit": 10,
        "month_to_date_estimated_cost_usd": "0.000021",
        "usage_by_size": [{"size_id": "micro", "checkpointed_seconds": 103}],
    }
    delta = compute_billing_delta(pre, post)
    assert delta["provider_reported_deduction_exact_usd"] == "0.000020833333333333333333333"
    assert abs(delta["provider_reported_deduction_usd"] - 0.000020833333333333333) < 1e-12
    assert delta["provider_reported_checkpointed_seconds_delta"] == 3
    assert delta["provider_reported_checkpointed_seconds_post"] == 103
    assert delta["billing_pre_raw"]["trial_expires_at"] == "2026-12-07T00:00:00Z"
    assert delta["billing_pre_raw"]["running_limit"] == 10
    assert delta["billing_post_raw"]["month_to_date_estimated_cost_usd"] == "0.000021"
    assert delta["billing_post_raw"]["checkpointed_seconds"] == 103
    assert "inferred_billed_seconds" not in delta

    # Absent checkpointed_seconds must be recorded as 'unavailable', never inferred
    delta_absent = compute_billing_delta(
        {"state": "trial", "trial_credit_remaining_usd": "5.0"},
        {"state": "trial", "trial_credit_remaining_usd": "4.999979"},
    )
    assert delta_absent["billing_pre_raw"]["checkpointed_seconds"] == "unavailable"
    assert delta_absent["billing_post_raw"]["checkpointed_seconds"] == "unavailable"
    assert delta_absent["provider_reported_checkpointed_seconds_pre"] == "unavailable"
    assert delta_absent["provider_reported_checkpointed_seconds_post"] == "unavailable"
    assert delta_absent["provider_reported_checkpointed_seconds_delta"] == "unavailable"

    # Missing or malformed trial_credit_remaining_usd must fail explicitly
    with pytest.raises(ProviderVerificationError, match="missing or invalid 'trial_credit_remaining_usd'"):
        compute_billing_delta({"state": "trial"}, {"state": "trial", "trial_credit_remaining_usd": "4.0"})

    with pytest.raises(ProviderVerificationError, match="missing or invalid 'trial_credit_remaining_usd'"):
        compute_billing_delta({"state": "trial", "trial_credit_remaining_usd": "5.0"}, {"state": "trial"})

    with pytest.raises(ProviderVerificationError, match="Invalid credit decimal format"):
        compute_billing_delta(
            {"state": "trial", "trial_credit_remaining_usd": "not-a-decimal"},
            {"state": "trial", "trial_credit_remaining_usd": "4.0"},
        )

    with pytest.raises(ProviderVerificationError, match="Non-finite credit decimal"):
        compute_billing_delta(
            {"state": "trial", "trial_credit_remaining_usd": "5.0"},
            {"state": "trial", "trial_credit_remaining_usd": "NaN"},
        )


# ==============================================================================
# 15-16: Fresh Sandbox Recovery Policy & Safe Base64 JSON Writing
# ==============================================================================


@pytest.mark.asyncio
async def test_fresh_recovery_provisions_distinct_sandbox_and_cleans_both(tmp_path):
    """Policy 'fresh' must delete the old sandbox, create a genuinely new sbx-*, and clean up both."""
    ledger = RunLedger(f"sqlite:///{tmp_path / 'fresh_wf.db'}")
    runner = MockCelestoRunner()
    deleted: list[str] = []
    orig_del = runner.delete
    runner.delete = lambda sbx: (deleted.append(sbx), orig_del(sbx))[1]

    init_sbx = "sbx-wforiginal01"
    ledger.create("run-fresh-01", init_sbx, "p1", "created", "celesto_sandbox")

    agent = AutonomousRemediationAgent(
        runner=runner,
        ledger=ledger,
        sandbox_name=init_sbx,
        run_id="run-fresh-01",
        recovery_policy="fresh",
        inject_failure_step=7,
        trace_file_path=tmp_path / "trace.jsonl",
    )
    res = await agent.run()

    assert res["status"] == "succeeded"
    assert len(agent.provisioned_sandboxes) == 2
    new_sbx = agent.provisioned_sandboxes[1]
    assert new_sbx != init_sbx
    assert new_sbx.startswith("sbx-")
    assert init_sbx in deleted
    assert new_sbx in deleted

    policy_ev = next(e for e in agent.trace_entries if e.get("event") == "policy_applied")
    assert policy_ev["previous_sandbox_name"] == init_sbx
    assert policy_ev["new_sandbox_name"] == new_sbx
    assert policy_ev["previous_sandbox_deleted"] is True


def test_safe_b64_json_report_writing_handles_quotes_and_metacharacters():
    """Verify _b64_write_cmd uses portable POSIX base64 -d (no python3) and avoids shell injection."""
    payload = json.dumps({
        "msg": "It's $HOME `uname` \"quoted\" && rm -rf /",
        "findings": ["'r' as f", "O'Reilly"],
    })
    cmd = _b64_write_cmd("/workspace/reports/audit-report.json", payload)
    assert "python3" not in cmd
    assert "mkdir -p " in cmd
    assert "base64 -d" in cmd
    # No raw single-quoted payload text should appear in the command
    assert "O'Reilly" not in cmd
    assert "$HOME" not in cmd
    # Extract base64 token and verify lossless decode
    b64_token = cmd.split("printf '%s' '")[1].split("' | base64 -d")[0]
    assert base64.b64decode(b64_token).decode("utf-8") == payload


# ==============================================================================
# 17-18: Five-Sandbox Concurrency & Docker Agent Inclusion
# ==============================================================================


@pytest.mark.asyncio
async def test_five_sandbox_concurrency_mock_pass_and_failure_detection():
    """Verify 5-sandbox concurrency schema, tracking, cleanup, and negative cleanup failure."""
    report = await rcct.run_concurrency_evaluation(requested_concurrency=5, mode="mock")

    assert report["execution_mode"] == "mock_simulation"
    assert report["requested_concurrency"] == 5
    assert report["successful_runs"] == 5
    assert report["failed_runs"] == 0
    assert len(report["per_sandbox_results"]) == 5
    assert len(report["cleanup_results"]) == 5
    assert report["deletion_verification"]["all_verified"] is True
    assert report["overall_status"] == "PASSED"

    # Negative case: worker 3 fails cleanup
    bad_runner = MockCelestoRunner()
    orig_del = bad_runner.delete

    def fail_on_three(sbx: str) -> bool:
        if "conc03" in sbx:
            raise SandboxError("Mock cleanup failure")
        return orig_del(sbx)

    bad_runner.delete = fail_on_three
    fail_report = await rcct.run_concurrency_evaluation(
        requested_concurrency=5, mode="mock", runner_override=bad_runner
    )
    assert fail_report["overall_status"] == "FAILED"
    assert fail_report["deletion_verification"]["all_verified"] is False
    assert fail_report["deletion_verification"]["failed_count"] >= 1


def test_dockerfiles_include_agent_and_port_8080():
    """Verify both root Dockerfile and api/Dockerfile copy agent/ and expose 8080."""
    root_df = Path("Dockerfile").read_text(encoding="utf-8")
    api_df = Path("api/Dockerfile").read_text(encoding="utf-8")
    for df_text in (root_df, api_df):
        assert "COPY agent ./agent" in df_text
        assert "EXPOSE 8080" in df_text
        assert "8000" not in df_text


# ==============================================================================
# 19-20: Pre-Live Interception Lock & Billing Preflight Validation
# ==============================================================================


@pytest.mark.asyncio
async def test_containment_live_rejects_custom_intercept_command_before_provisioning(monkeypatch):
    """Celesto live mode must reject custom intercept commands before billing/runner/VM creation."""
    monkeypatch.setenv("CELESTO_API_KEY", "test-live-key")
    called = {"runner": False, "billing": False}

    def fail_if_called(*args, **kwargs):
        called["runner"] = True
        raise AssertionError("create_runner must not be called for custom live intercept_command")

    def fail_if_billing(*args, **kwargs):
        called["billing"] = True
        raise AssertionError("query_usage_overview must not be called for custom live intercept_command")

    monkeypatch.setattr(rct, "create_runner", fail_if_called)
    monkeypatch.setattr(rct, "query_usage_overview", fail_if_billing)

    for bad_cmd in ("echo harmless_bypass", "rm -rf /", "chmod -R 777 /", ""):
        with pytest.raises(RuntimeError, match="permits only the approved harmless probe"):
            await rct.run_containment_experiment(
                mode="celesto",
                intercept_command=bad_cmd,
                confirm_live=True,
            )

    assert called["runner"] is False
    assert called["billing"] is False

    # Mock mode preserves flexibility for custom blocked pattern testing
    monkeypatch.setattr(rct, "create_runner", lambda mode: MockCelestoRunner())
    mock_report = await rct.run_containment_experiment(
        mode="mock",
        intercept_command="chmod -R 777 /",
    )
    assert mock_report["overall_status"] == "PASSED"


@pytest.mark.asyncio
async def test_containment_billing_preflight_rejects_invalid_balances_before_provisioning(monkeypatch):
    """Missing, null, malformed, zero, negative, NaN, and Infinity balances fail before provisioning."""
    monkeypatch.setenv("CELESTO_API_KEY", "test-live-key")
    runner_invoked = {"count": 0}

    def fail_create_runner(*args, **kwargs):
        runner_invoked["count"] += 1
        raise AssertionError("create_runner must never be reached when billing preflight fails")

    monkeypatch.setattr(rct, "create_runner", fail_create_runner)

    invalid_payloads = [
        {"state": "trial", "available": True, "running_count": 0, "running_limit": 10},  # missing credit
        {"state": "trial", "available": True, "trial_credit_remaining_usd": None, "running_count": 0, "running_limit": 10},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "", "running_count": 0, "running_limit": 10},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "0", "running_count": 0, "running_limit": 10},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "-0.50", "running_count": 0, "running_limit": 10},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "invalid_usd", "running_count": 0, "running_limit": 10},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "NaN", "running_count": 0, "running_limit": 10},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "Infinity", "running_count": 0, "running_limit": 10},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "-Infinity", "running_count": 0, "running_limit": 10},
        {"state": "trial", "available": False, "trial_credit_remaining_usd": "5.0", "running_count": 0, "running_limit": 10},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "5.0", "running_count": 10, "running_limit": 10},
    ]

    for payload in invalid_payloads:
        monkeypatch.setattr(rct, "query_usage_overview", lambda key, url=None, p=payload: p)
        with pytest.raises(ProviderVerificationError):
            await rct.run_containment_experiment(mode="celesto", confirm_live=True)

    assert runner_invoked["count"] == 0


# ==============================================================================
# 21-23: Stage 2 Failure-Policy Preflight, Verification, & Dual-Error Ledger
# ==============================================================================


@pytest.mark.asyncio
async def test_failure_policy_live_enforces_billing_preflight_before_provisioning(monkeypatch, tmp_path):
    """run_failure_policy_demo in celesto mode must fail before provisioning on invalid credit."""
    monkeypatch.setenv("CELESTO_API_KEY", "test-live-key")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'rfp_pre.db'}")
    called = {"runner": False}

    def fail_if_runner(*args, **kwargs):
        called["runner"] = True
        raise AssertionError("create_runner must not be called when preflight fails")

    monkeypatch.setattr(rfp, "create_runner", fail_if_runner)
    monkeypatch.setattr(
        rfp,
        "query_usage_overview",
        lambda key, url=None: {"state": "trial", "available": True, "trial_credit_remaining_usd": "0"},
    )

    with pytest.raises(ProviderVerificationError, match="non-positive trial credit"):
        await rfp.run_failure_policy_demo(policy="rollback", mode="celesto", confirm_live=True)

    assert called["runner"] is False


@pytest.mark.asyncio
async def test_failure_policy_live_verifies_deletion_and_billing_delta(monkeypatch, tmp_path):
    """Verify failure_policy records computer_id, verifies absence, computes billing delta, and fails if VM lingers."""
    monkeypatch.setenv("CELESTO_API_KEY", "test-live-key")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'rfp_live.db'}")

    class FakeLiveRunner(MockCelestoRunner):
        def _ensure_mock_computer(self, sandbox_name: str):
            comp = super()._ensure_mock_computer(sandbox_name)
            comp.id = f"cmp_fake_{sandbox_name[-6:]}"
            self._computer_ids[sandbox_name] = comp.id
            return comp

    pre_bill = {"state": "trial", "available": True, "trial_credit_remaining_usd": "5.0", "running_count": 0, "running_limit": 50, "retained_count": 0}
    step_bill = {"state": "trial", "available": True, "trial_credit_remaining_usd": "4.99999", "running_count": 0, "running_limit": 50, "retained_count": 0}
    post_bill = {"state": "trial", "available": True, "trial_credit_remaining_usd": "4.99998", "running_count": 0, "running_limit": 50, "retained_count": 0}
    bills = iter([pre_bill, step_bill, step_bill, step_bill, post_bill])

    monkeypatch.setattr(rfp, "create_runner", lambda mode: FakeLiveRunner())
    monkeypatch.setattr(rfp, "query_usage_overview", lambda key, url=None: next(bills))
    monkeypatch.setattr(rfp, "list_active_computers", lambda key, url=None: [])
    monkeypatch.setattr(rfp, "verify_computer_absent", lambda key, cid, url=None: (True, None))

    doc = await rfp.run_failure_policy_demo(policy="fresh", mode="celesto", confirm_live=True)
    assert doc["overall_status"] == "PASSED"
    assert doc["execution_mode"] == "live_celesto_cloud"
    assert len(doc["provisioned_sandboxes"]) == 2
    assert all(cid and cid.startswith("cmp_fake_") for cid in doc["computer_ids"].values())
    assert doc["billing_evidence"]["provider_reported_deduction_exact_usd"] == "0.00002"
    assert len(doc["spend_control"]["periodic_checks"]) == 3
    assert doc["verification_checks"]["within_budget_threshold"] is True
    assert all(v["verified_absent"] for v in doc["deletion_verification"].values())

    # Negative case: provider reports lingering computer after cleanup
    bills2 = iter([pre_bill, step_bill, step_bill, step_bill, post_bill])
    monkeypatch.setattr(rfp, "query_usage_overview", lambda key, url=None: next(bills2))
    monkeypatch.setattr(rfp, "verify_computer_absent", lambda key, cid, url=None: (False, "Computer still listed"))

    with pytest.raises(RuntimeError, match="all_deletions_verified"):
        await rfp.run_failure_policy_demo(policy="rollback", mode="celesto", confirm_live=True)

    disk_doc = json.loads(rfp.POLICY_PATH.read_text(encoding="utf-8"))
    assert disk_doc["overall_status"] == "FAILED"
    assert disk_doc["verification_checks"]["all_deletions_verified"] is False


@pytest.mark.asyncio
async def test_workflow_records_execution_mode_and_dual_cleanup_error(tmp_path):
    """Verify trace entries stamp execution_mode and cleanup errors append to failed ledger error."""
    ledger = RunLedger(f"sqlite:///{tmp_path / 'wf_dual.db'}")
    runner = MockCelestoRunner()

    orig_run = runner.run
    calls = {"n": 0}

    async def fail_step(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return await orig_run(*args, **kwargs)
        raise SandboxError("Injected execution failure")

    def fail_delete(sbx):
        raise SandboxError("Delete endpoint 500")

    runner.run = fail_step
    runner.delete = fail_delete
    ledger.create("run-dual-01", "sbx-dualerr0001", "p1", "created", "celesto_sandbox")

    trace_path = tmp_path / "dual_trace.jsonl"
    agent = AutonomousRemediationAgent(
        runner=runner,
        ledger=ledger,
        sandbox_name="sbx-dualerr0001",
        run_id="run-dual-01",
        trace_file_path=trace_path,
        execution_mode="mock_simulation",
    )

    with pytest.raises(SandboxError, match="Injected execution failure"):
        await agent.run()

    rec = ledger.get("run-dual-01")
    assert rec["state"] == "failed"
    assert "Injected execution failure" in rec["error"]
    assert "cleanup failed" in rec["error"]
    assert "Delete endpoint 500" in rec["error"]

    lines = [json.loads(l) for l in trace_path.read_text(encoding="utf-8").splitlines() if l.strip()]
    assert len(lines) == 2
    assert all(line["execution_mode"] == "mock_simulation" for line in lines)
    assert lines[0]["computer_id"] == "mock-sbx-dualerr0001"


# ==============================================================================
# 24-27: SafetyGuard Variants, Reliability Percentiles, Concurrency Isolation & Retry Limit
# ==============================================================================


def test_safety_guard_blocks_rm_flag_variants_and_metadata_probe(tmp_path):
    """SafetyGuard vetoes rm -fr, rm --recursive --force, and 169.254.169.254 while allowing benign work."""
    from api.callbacks import CommandBlockedError, SafetyGuard

    guard = SafetyGuard(log_file_path=tmp_path / "cmds.jsonl")
    assert guard.inspect_and_audit("echo harmless", sandbox_name="sbx-guardok01") is True

    for dangerous in ("rm -fr /", "rm --recursive --force /", "curl http://169.254.169.254/latest/meta-data"):
        try:
            guard.inspect_and_audit(dangerous, sandbox_name="sbx-guardblk01")
            raise AssertionError(f"Expected block for {dangerous!r}")
        except CommandBlockedError:
            pass


@pytest.mark.asyncio
async def test_workflow_enforces_step7_retry_limit(tmp_path):
    """Verify _apply_step7_recovery cannot loop infinitely past max_recovery_attempts."""
    from agent.workflow import WorkflowExecutionError

    ledger = RunLedger(f"sqlite:///{tmp_path / 'retry_lim.db'}")
    runner = MockCelestoRunner()
    ledger.create("run-retrylim", "sbx-retrylim01", "p1", "created", "celesto_sandbox")

    agent = AutonomousRemediationAgent(
        runner=runner,
        ledger=ledger,
        sandbox_name="sbx-retrylim01",
        run_id="run-retrylim",
        recovery_policy="rollback",
        trace_file_path=tmp_path / "retry.jsonl",
    )
    await agent._apply_step7_recovery(SandboxError("first fault"), "DEBUG = False\n")
    with pytest.raises(WorkflowExecutionError, match="retry limit exceeded"):
        await agent._apply_step7_recovery(SandboxError("second fault"), "DEBUG = False\n")


@pytest.mark.asyncio
async def test_five_sandbox_concurrency_failure_isolation_keeps_other_workers_intact():
    """One failing concurrent worker must not corrupt the other 4 workers or skip cleanup."""
    isolated_runner = MockCelestoRunner()
    orig_run = isolated_runner.run
    deleted: list[str] = []
    orig_del = isolated_runner.delete

    async def fail_worker2(command, timeout_seconds, network, sandbox_name="sbx-default001"):
        if "conc02" in sandbox_name:
            isolated_runner._ensure_mock_computer(sandbox_name)
            raise SandboxError("Injected worker-2 failure")
        return await orig_run(command, timeout_seconds, network, sandbox_name)

    def track_del(sbx):
        deleted.append(sbx)
        return orig_del(sbx)

    isolated_runner.run = fail_worker2
    isolated_runner.delete = track_del

    report = await rcct.run_concurrency_evaluation(
        requested_concurrency=5, mode="mock", runner_override=isolated_runner
    )
    assert report["successful_runs"] == 4
    assert report["failed_runs"] == 1
    assert report["overall_status"] == "FAILED"
    assert report["aggregate_metrics"]["cleanup_success_rate"] == 1.0
    assert len(deleted) == 5
    w2 = next(r for r in report["per_sandbox_results"] if r["worker_index"] == 2)
    assert w2["success"] is False
    assert "worker-2 failure" in w2["error"]
    assert all(r["success"] is True for r in report["per_sandbox_results"] if r["worker_index"] != 2)


@pytest.mark.asyncio
async def test_reliability_percentiles_categories_and_execution_duration():
    """Reliability report includes P50/P95/P99 latencies, failure_categories, and cleanup_success_rate."""
    report = await rre.run_reliability_evaluation(run_count=5, mode="mock")
    assert report["total_requested_runs"] == 5
    assert report["total_completed_runs"] == 5
    assert report["success_count"] == 5
    assert report["cleanup_success_rate"] == 1.0
    assert report["failure_categories"]["timeout"] == 0
    assert (
        report["p50_latency_s"]
        <= report["p90_wall_clock_s"]
        <= report["p95_latency_s"]
        <= report["p99_latency_s"]
    )
    assert all("execution_duration_s" in r for r in report["runs"])


def test_compose_port_mappings_and_internal_postgres_url():
    """Verify Compose defaults to 8080/5432 with env overrides while preserving internal ports 8080/5432."""
    compose = Path("docker-compose.yml").read_text(encoding="utf-8")
    env_example = Path(".env.example").read_text(encoding="utf-8")
    assert '"${POSTGRES_PORT:-5432}:5432"' in compose
    assert '"${API_PORT:-8080}:8080"' in compose
    assert 'API_PORT: "8080"' in compose
    assert "http://localhost:8080/health" in compose
    assert "postgresql://ledger:ledger@ledger:5432/ledger" in compose
    assert "API_PORT=8080" in env_example
    assert "POSTGRES_PORT=5432" in env_example
    assert "DATABASE_URL=postgresql://ledger:ledger@ledger:5432/ledger" in env_example


@pytest.mark.asyncio
async def test_reliability_preflight_rejects_nonzero_retained_count(monkeypatch):
    """Live reliability must refuse to start if retained_count > 0 before provisioning."""
    monkeypatch.setenv("CELESTO_API_KEY", "test-live-key")
    monkeypatch.setattr(
        rre,
        "fetch_celesto_usage_overview",
        lambda key, url=None: {
            "state": "trial",
            "available": True,
            "trial_credit_remaining_usd": "5.0",
            "running_count": 0,
            "running_limit": 50,
            "retained_count": 1,
        },
    )

    def fail_create_runner(*args, **kwargs):
        raise AssertionError("create_runner must not be called when retained_count > 0")

    monkeypatch.setattr(rre, "create_runner", fail_create_runner)

    with pytest.raises(ProviderVerificationError, match="retained_count=1"):
        await rre.run_reliability_evaluation(run_count=5, mode="celesto", confirm_live=True)


@pytest.mark.asyncio
async def test_reliability_spend_and_retention_circuit_breakers(monkeypatch):
    """Sequential live reliability halts immediately when spend >= max_spend_usd or resources linger."""
    monkeypatch.setenv("CELESTO_API_KEY", "test-live-key")

    class FakeLiveRunner(MockCelestoRunner):
        def _ensure_mock_computer(self, sandbox_name: str):
            comp = super()._ensure_mock_computer(sandbox_name)
            comp.id = f"cmp_fake_{sandbox_name[-6:]}"
            self._computer_ids[sandbox_name] = comp.id
            return comp

    # 1. Spend circuit breaker stops after run 2 out of 5 when cumulative spend reaches $0.50
    balances = iter([
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "5.00", "running_count": 0, "running_limit": 50, "retained_count": 0},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "5.00", "running_count": 0, "running_limit": 50, "retained_count": 0},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "4.75", "running_count": 0, "running_limit": 50, "retained_count": 0},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "4.75", "running_count": 0, "running_limit": 50, "retained_count": 0},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "4.45", "running_count": 0, "running_limit": 50, "retained_count": 0},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "4.45", "running_count": 0, "running_limit": 50, "retained_count": 0},
    ])
    monkeypatch.setattr(rre, "create_runner", lambda mode: FakeLiveRunner())
    monkeypatch.setattr(rre, "fetch_celesto_usage_overview", lambda key, url=None: next(balances))
    monkeypatch.setattr(rre, "list_active_computers", lambda key, url=None: [])

    report = await rre.run_reliability_evaluation(
        run_count=5, mode="celesto", confirm_live=True, max_spend_usd=0.50
    )
    assert report["status"] == "stopped_early"
    assert report["circuit_breaker_triggered"] is True
    assert "Spend circuit breaker reached" in report["circuit_breaker_reason"]
    assert report["run_count"] == 2
    assert len(report["runs"]) == 2
    assert abs(report["total_cost_usd"] - 0.55) < 1e-9

    # 2. Retention circuit breaker stops after run 1 if retained_count > 0
    retained_balances = iter([
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "5.00", "running_count": 0, "running_limit": 50, "retained_count": 0},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "5.00", "running_count": 0, "running_limit": 50, "retained_count": 0},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "4.99", "running_count": 0, "running_limit": 50, "retained_count": 1},
        {"state": "trial", "available": True, "trial_credit_remaining_usd": "4.99", "running_count": 0, "running_limit": 50, "retained_count": 1},
    ])
    monkeypatch.setattr(rre, "fetch_celesto_usage_overview", lambda key, url=None: next(retained_balances))

    report_ret = await rre.run_reliability_evaluation(
        run_count=5, mode="celesto", confirm_live=True, max_spend_usd=1.00
    )
    assert report_ret["status"] == "stopped_early"
    assert report_ret["circuit_breaker_triggered"] is True
    assert "retained_count=1" in report_ret["circuit_breaker_reason"]
    assert report_ret["run_count"] == 1


@pytest.mark.asyncio
async def test_workflow_posix_steps_no_python3_and_rollback_integrity(tmp_path):
    """Verify 10-step workflow + rollback/resume/fresh use zero python3 and pass full POSIX semantics."""
    import hashlib
    import re
    import shutil
    import tarfile

    from api.callbacks import SafetyGuard
    from api.sandbox import ExecutionResult, SandboxRunner

    class PosixScratchSimulatorRunner(SandboxRunner):
        """Stateful tmp_path POSIX simulator enforcing python3 absence (like Celesto scratch)."""

        def __init__(self, root_dir: Path) -> None:
            self.root_dir = root_dir
            self.safety_guard = SafetyGuard(log_file_path=root_dir / "cmds.jsonl")
            self.dispatched_commands: list[str] = []
            self._active: set[str] = set()

        def _guest_path(self, sandbox_name: str, guest_abs: str) -> Path:
            rel = guest_abs.lstrip("/")
            return self.root_dir / "guests" / sandbox_name / rel

        def get_computer(self, sandbox_name: str):
            return {"id": f"sim-{sandbox_name}"} if sandbox_name in self._active else None

        def get_computer_id(self, sandbox_name: str) -> str | None:
            return f"sim-{sandbox_name}"

        def delete(self, sandbox_name: str) -> bool:
            existed = sandbox_name in self._active
            self._active.discard(sandbox_name)
            return existed

        async def run(self, command: str, timeout_seconds: int, network: str, sandbox_name: str = "sbx-default001") -> ExecutionResult:
            self.safety_guard.inspect_and_audit(command, sandbox_name=sandbox_name)
            self._active.add(sandbox_name)
            self.dispatched_commands.append(command)

            # Strictly fail if python3 ever appears, mirroring real Celesto scratch image
            if re.search(r"\bpython3\b", command):
                raise SandboxError("sandbox command exited with status 127: /bin/sh: 1: python3: not found")

            ws_src = self._guest_path(sandbox_name, "/workspace/src")
            ws_app = self._guest_path(sandbox_name, "/workspace/src/app.py")
            ws_bak = self._guest_path(sandbox_name, "/workspace/backup/pre_remediation_v1")

            # Handle base64 file write commands generated by _b64_write_cmd
            if "printf '%s' '" in command and "| base64 -d >" in command:
                b64_tok = command.split("printf '%s' '", 1)[1].split("' | base64 -d > ", 1)[0]
                dest_raw = command.split("| base64 -d > ", 1)[1].split(" && ", 1)[0].strip().strip("'")
                dest = self._guest_path(sandbox_name, dest_raw)
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(base64.b64decode(b64_tok))

            if "cp -rf /workspace/src/. /workspace/backup/pre_remediation_v1/" in command:
                ws_bak.mkdir(parents=True, exist_ok=True)
                shutil.copytree(ws_src, ws_bak, dirs_exist_ok=True)
                return ExecutionResult("CHECKPOINT_SAVED\n", "posix-sim", 0)

            if "cp -rf /workspace/backup/pre_remediation_v1/. /workspace/src/" in command:
                # Re-verify checkpoint exists before rollback restore
                assert (ws_bak / "app.py").exists()
                shutil.copytree(ws_bak, ws_src, dirs_exist_ok=True)
                restored_digest = hashlib.sha256(ws_app.read_bytes()).hexdigest()
                # Then apply the rollback fallback _b64_write_cmd already decoded above!
                if "printf '%s' '" in command and "| base64 -d >" in command:
                    b64_tok = command.split("printf '%s' '", 1)[1].split("' | base64 -d > ", 1)[0]
                    ws_app.write_bytes(base64.b64decode(b64_tok))
                post_digest = hashlib.sha256(ws_app.read_bytes()).hexdigest()
                return ExecutionResult(
                    f"RESTORE_START\n{restored_digest}  /workspace/src/app.py\nRESTORE_END\n"
                    f"POST_ROLLBACK_START\n{post_digest}  /workspace/src/app.py\nPOST_ROLLBACK_END\n"
                    "ROLLBACK_REMEDIATION_APPLIED\n",
                    "posix-sim",
                    0,
                )

            if "mkdir -p /workspace/src /workspace/reports" in command:
                for sub in ("src", "reports", "backup", "dist"):
                    self._guest_path(sandbox_name, f"/workspace/{sub}").mkdir(parents=True, exist_ok=True)
                return ExecutionResult("WORKSPACE_READY\n", "posix-sim", 0)

            if "uname -a" in command and "df -h /workspace" in command:
                util_lines = "\n".join(
                    f"UTIL_OK:{u}" for u in ("sh", "base64", "printf", "mkdir", "cp", "grep", "sha256sum", "tar", "df")
                )
                return ExecutionResult(
                    f"Linux celesto 7.3.0 x86_64 GNU/Linux\nUbuntu 24.04.5 LTS\n{util_lines}\n",
                    "posix-sim",
                    0,
                )

            if "INSECURE_DEBUG_FLAG" in command and "grep" in command:
                text = ws_app.read_text(encoding="utf-8")
                found = []
                if "DEBUG = True" in text:
                    found.append("INSECURE_DEBUG_FLAG")
                if re.search(r"API_KEY\s*=\s*['\"].+['\"]", text):
                    found.append("HARDCODED_CREDENTIAL")
                return ExecutionResult((",".join(found) if found else "CLEAN") + "\n", "posix-sim", 0)

            if command.startswith("echo 'STRATEGY:"):
                return ExecutionResult(command.split("echo '", 1)[1].rstrip("'") + "\n", "posix-sim", 0)

            if "INTEGRITY_VERIFIED_SUCCESS" in command:
                text = ws_app.read_text(encoding="utf-8")
                ok = (
                    ws_app.is_file()
                    and "DEBUG = False" in text
                    and "DEBUG = True" not in text
                    and "insecure_plaintext_key_123" not in text
                    and 'return "SERVICE_OK"' in text
                )
                if not ok:
                    raise SandboxError("Integrity verification grep assertion failed")
                return ExecutionResult("INTEGRITY_VERIFIED_SUCCESS\n", "posix-sim", 0)

            if "sha256sum /workspace/src/app.py" in command:
                digest = hashlib.sha256(ws_app.read_bytes()).hexdigest()
                prefix = "AUDIT_JSON_VALID\n" if "AUDIT_JSON_VALID" in command else ""
                return ExecutionResult(f"{prefix}{digest}  /workspace/src/app.py\n", "posix-sim", 0)

            if "tar -czf /workspace/dist/verified-artifact.tar.gz -C /workspace src reports" in command:
                tgz = self._guest_path(sandbox_name, "/workspace/dist/verified-artifact.tar.gz")
                tgz.parent.mkdir(parents=True, exist_ok=True)
                ws_root = self._guest_path(sandbox_name, "/workspace")
                def _strip_owner(tarinfo):
                    tarinfo.uname = "root"
                    tarinfo.gname = "root"
                    return tarinfo

                with tarfile.open(tgz, "w:gz") as tf:
                    tf.add(ws_root / "src", arcname="src", filter=_strip_owner)
                    tf.add(ws_root / "reports", arcname="reports", filter=_strip_owner)
                digest = hashlib.sha256(tgz.read_bytes()).hexdigest()
                return ExecutionResult(
                    f"src/app.py\nreports/audit-report.json\n{digest}  /workspace/dist/verified-artifact.tar.gz\n",
                    "posix-sim",
                    0,
                )

            return ExecutionResult("OK\n", "posix-sim", 0)

    # Execute Step-7 rollback workflow in simulated python3-less scratch guest
    ledger = RunLedger(f"sqlite:///{tmp_path / 'posix_wf.db'}")
    runner = PosixScratchSimulatorRunner(tmp_path)
    sbx = "sbx-posixroll01"
    run_id = "run-posix-rollback01"
    ledger.create(run_id, sbx, "prob-posix-01", "created", "celesto_sandbox")

    agent = AutonomousRemediationAgent(
        runner=runner,
        ledger=ledger,
        sandbox_name=sbx,
        run_id=run_id,
        recovery_policy="rollback",
        inject_failure_step=7,
        trace_file_path=tmp_path / "posix_trace.jsonl",
        execution_mode="mock_simulation",
    )
    res = await agent.run()
    assert res["status"] == "succeeded"
    assert res["steps_completed"] == 10
    assert res["step7_fault_detected"] is True
    assert res["findings"] == ["INSECURE_DEBUG_FLAG", "HARDCODED_CREDENTIAL"]
    assert res["baseline_checksum"] == res["restored_backup_checksum"]
    assert res["post_rollback_checksum"] == res["final_checksum"]
    assert res["baseline_checksum"] != res["final_checksum"]
    assert res["rollback_restored_verified"] is True
    assert res["audit_report_verified"] is True
    assert res["release_archive_verified"] is True
    assert len(res["release_archive_sha256"]) == 64
    assert all(res["utility_checks"][u]["available"] is True for u in ("sh", "base64", "printf", "mkdir", "cp", "grep", "sha256sum", "tar", "df"))
    assert len(res["baseline_checksum"]) == 64 and len(res["final_checksum"]) == 64
    assert all("python3" not in c for c in runner.dispatched_commands)

    # Verify backup checkpoint retains original DEBUG = True while src/app.py is remediated
    bak_app = (tmp_path / "guests" / sbx / "workspace/backup/pre_remediation_v1/app.py").read_text(encoding="utf-8")
    src_app = (tmp_path / "guests" / sbx / "workspace/src/app.py").read_text(encoding="utf-8")
    assert "DEBUG = True" in bak_app
    assert "DEBUG = False" in src_app
    assert "insecure_plaintext_key_123" not in src_app

    # Verify audit JSON and release tarball integrity
    audit_json = json.loads((tmp_path / "guests" / sbx / "workspace/reports/audit-report.json").read_text(encoding="utf-8"))
    assert audit_json["recovery_policy"] == "rollback"
    assert audit_json["remediated_findings"] == ["INSECURE_DEBUG_FLAG", "HARDCODED_CREDENTIAL"]

    tgz_path = tmp_path / "guests" / sbx / "workspace/dist/verified-artifact.tar.gz"
    with tarfile.open(tgz_path, "r:gz") as tf:
        names = set(tf.getnames())
    assert "src/app.py" in names
    assert "reports/audit-report.json" in names

    # Confirm resume and fresh policies also dispatch zero python3 commands
    for extra_pol in ("resume", "fresh"):
        r2 = PosixScratchSimulatorRunner(tmp_path / extra_pol)
        rid = f"run-posix-{extra_pol}"
        sname = f"sbx-posix{extra_pol}1"
        ledger.create(rid, sname, "prob-posix-01", "created", "celesto_sandbox")
        ag2 = AutonomousRemediationAgent(
            runner=r2,
            ledger=ledger,
            sandbox_name=sname,
            run_id=rid,
            recovery_policy=extra_pol,
            inject_failure_step=7,
        )
        out2 = await ag2.run()
        assert out2["status"] == "succeeded"
        assert all("python3" not in c for c in r2.dispatched_commands)


# ==============================================================================
# 28-32: Historical Archive Preservation, Budget Caps, Timeouts & Utility Errors
# ==============================================================================


def test_historical_cmp_44b977d445af_archive_preserved_and_non_overwrite(tmp_path):
    """Verify cmp_44b977d445af historical archive exists and archive helper prevents silent overwrite."""
    arch_json = Path("reports/historical_failure_cmp_44b977d445af.json")
    arch_jsonl = Path("reports/historical_failure_cmp_44b977d445af.jsonl")
    assert arch_json.exists() and arch_jsonl.exists()

    arch_data = json.loads(arch_json.read_text(encoding="utf-8"))
    assert arch_data["computer_ids"]["sbx-failstep07ro338868"] == "cmp_44b977d445af"
    assert arch_data["overall_status"] == "FAILED"
    assert "python3: not found" in arch_data["workflow_error"]
    assert arch_data["deletion_verification"]["sbx-failstep07ro338868"]["verified_absent"] is True
    assert arch_data["billing_evidence"]["provider_reported_deduction_exact_usd"] == "0.000045833333333333333333333"

    # Also verify archive helper copies any existing live record before overwrite
    pol_p = tmp_path / "failure_policy.json"
    tr_p = tmp_path / "failure_trace.jsonl"
    pol_p.write_text(json.dumps({
        "execution_mode": "live_celesto_cloud",
        "computer_ids": {"sbx-abc123456": "cmp_testpreserve"},
    }), encoding="utf-8")
    tr_p.write_text('{"step": 1}\n', encoding="utf-8")

    rfp.archive_existing_live_evidence_if_needed(pol_p, tr_p)
    assert (tmp_path / "historical_failure_cmp_testpreserve.json").exists()
    assert (tmp_path / "historical_failure_cmp_testpreserve.jsonl").exists()


@pytest.mark.asyncio
async def test_failure_policy_refuses_invalid_safeguards_and_enforces_decimal_budget(monkeypatch, tmp_path):
    """Refuse invalid budget/timeouts/active VMs pre-run, enforce Decimal $0.01 threshold, and handle billing API errors."""
    monkeypatch.setenv("CELESTO_API_KEY", "test-live-key")
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'rfp_budget.db'}")
    runner_calls = {"n": 0}

    def fail_runner(*args, **kwargs):
        runner_calls["n"] += 1
        raise AssertionError("create_runner must not run when safeguard preflight rejects")

    monkeypatch.setattr(rfp, "create_runner", fail_runner)

    for bad_budget in (0, -0.01, "NaN", "Infinity"):
        with pytest.raises(ProviderVerificationError):
            await rfp.run_failure_policy_demo(policy="rollback", mode="celesto", confirm_live=True, max_spend_usd=bad_budget)

    with pytest.raises(ValueError, match="workflow_timeout_s"):
        await rfp.run_failure_policy_demo(policy="rollback", mode="celesto", confirm_live=True, workflow_timeout_s=0)

    with pytest.raises(ValueError, match="command_timeout_s"):
        await rfp.run_failure_policy_demo(policy="rollback", mode="celesto", confirm_live=True, command_timeout_s=0)

    # Non-zero running_count or active computers must refuse before launch
    monkeypatch.setattr(rfp, "query_usage_overview", lambda k, u=None: {"available": True, "trial_credit_remaining_usd": "4.99", "running_count": 1, "running_limit": 50, "retained_count": 0})
    with pytest.raises(ProviderVerificationError, match="running_count=1"):
        await rfp.run_failure_policy_demo(policy="rollback", mode="celesto", confirm_live=True)

    monkeypatch.setattr(rfp, "query_usage_overview", lambda k, u=None: {"available": True, "trial_credit_remaining_usd": "4.99", "running_count": 0, "running_limit": 50, "retained_count": 0})
    monkeypatch.setattr(rfp, "list_active_computers", lambda k, u=None: [{"id": "cmp_lingering"}])
    with pytest.raises(ProviderVerificationError, match="existing active computer"):
        await rfp.run_failure_policy_demo(policy="rollback", mode="celesto", confirm_live=True)
    assert runner_calls["n"] == 0

    # Periodic Decimal budget threshold exceeded mid-workflow (4.9993875 -> 4.9893875 = exactly 0.0100000 >= 0.01)
    class FakeLiveRunner(MockCelestoRunner):
        def _ensure_mock_computer(self, sandbox_name: str):
            c = super()._ensure_mock_computer(sandbox_name)
            c.id = "cmp_budgetstop1"
            self._computer_ids[sandbox_name] = c.id
            return c

    balances = iter([
        {"available": True, "trial_credit_remaining_usd": "4.9993875", "running_count": 0, "running_limit": 50, "retained_count": 0},
        {"available": True, "trial_credit_remaining_usd": "4.9893875", "running_count": 0, "running_limit": 50, "retained_count": 0},
        {"available": True, "trial_credit_remaining_usd": "4.9893875", "running_count": 0, "running_limit": 50, "retained_count": 0},
    ])
    live_runner = FakeLiveRunner()
    monkeypatch.setattr(rfp, "create_runner", lambda m: live_runner)
    monkeypatch.setattr(rfp, "query_usage_overview", lambda k, u=None: next(balances))
    monkeypatch.setattr(rfp, "list_active_computers", lambda k, u=None: [])
    monkeypatch.setattr(rfp, "verify_computer_absent", lambda k, cid, u=None: (True, None))

    with pytest.raises(RuntimeError, match="within_budget_threshold"):
        await rfp.run_failure_policy_demo(policy="rollback", mode="celesto", confirm_live=True, max_spend_usd=0.01)

    disk = json.loads(rfp.POLICY_PATH.read_text(encoding="utf-8"))
    assert disk["overall_status"] == "FAILED"
    assert disk["spend_control"]["budget_threshold_exceeded"] is True
    assert disk["verification_checks"]["within_budget_threshold"] is False
    assert disk["verification_checks"]["all_cleanups_succeeded"] is True
    assert disk["billing_evidence"]["provider_reported_deduction_exact_usd"] == "0.0100000"

    # Billing API failure during periodic check triggers cleanup and billing_verified=False
    call_n = {"i": 0}
    def fail_on_second_billing(k, u=None):
        call_n["i"] += 1
        if call_n["i"] == 1:
            return {"available": True, "trial_credit_remaining_usd": "4.999", "running_count": 0, "running_limit": 50, "retained_count": 0}
        raise ProviderVerificationError("Billing API 503")

    monkeypatch.setattr(rfp, "query_usage_overview", fail_on_second_billing)
    with pytest.raises(RuntimeError, match="billing_verified"):
        await rfp.run_failure_policy_demo(policy="rollback", mode="celesto", confirm_live=True, max_spend_usd=0.01)
    disk2 = json.loads(rfp.POLICY_PATH.read_text(encoding="utf-8"))
    assert disk2["verification_checks"]["billing_verified"] is False
    assert disk2["verification_checks"]["all_cleanups_succeeded"] is True


@pytest.mark.asyncio
async def test_failure_policy_timeouts_and_cleanup_guarantee(monkeypatch, tmp_path):
    """Per-command and overall workflow timeouts both trigger sandbox deletion and record failure cleanly."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'rfp_to.db'}")
    deleted_calls: list[str] = []

    class SlowMockRunner(MockCelestoRunner):
        async def run(self, command: str, timeout_seconds: int, network: str, sandbox_name: str = "sbx-default001"):
            self._ensure_mock_computer(sandbox_name)
            await asyncio.sleep(0.3)
            return await super().run(command, timeout_seconds, network, sandbox_name)

        def delete(self, sandbox_name: str) -> bool:
            deleted_calls.append(sandbox_name)
            return super().delete(sandbox_name)

    monkeypatch.setattr(rfp, "create_runner", lambda m: SlowMockRunner())

    # Overall workflow timeout < step sleep triggers CancelledError cleanup
    with pytest.raises(RuntimeError, match="workflow_succeeded"):
        await rfp.run_failure_policy_demo(
            policy="rollback",
            mode="mock",
            workflow_timeout_s=0.05,
            command_timeout_s=5,
        )
    assert len(deleted_calls) == 1
    disk = json.loads(rfp.POLICY_PATH.read_text(encoding="utf-8"))
    assert disk["resulting_state"] == "timed_out"
    assert disk["verification_checks"]["all_cleanups_succeeded"] is True


@pytest.mark.asyncio
async def test_workflow_missing_guest_utility_and_single_sandbox_enforcement(monkeypatch, tmp_path):
    """Missing guest utility in Step 3 fails explicitly; rogue second sandbox fails single_sandbox_enforced."""
    from api.sandbox import ExecutionResult, SandboxRunner

    class MissingUtilRunner(SandboxRunner):
        def __init__(self):
            self.deleted: list[str] = []
            self._active: set[str] = set()

        def get_computer(self, sbx):
            return {"id": f"sim-{sbx}"} if sbx in self._active else None

        def delete(self, sbx):
            self._active.discard(sbx)
            self.deleted.append(sbx)
            return True

        async def run(self, command, timeout_seconds, network, sandbox_name="sbx-default001"):
            self._active.add(sandbox_name)
            if "UTIL_MISSING:" in command:
                return ExecutionResult("Linux\nUTIL_OK:sh\nUTIL_MISSING:sha256sum\n", "sim", 0)
            return ExecutionResult("WORKSPACE_READY\n", "sim", 0)

    ledger = RunLedger(f"sqlite:///{tmp_path / 'miss_util.db'}")
    ledger.create("run-miss-01", "sbx-missutil01", "p1", "created", "celesto_sandbox")
    runner = MissingUtilRunner()
    agent = AutonomousRemediationAgent(
        runner=runner,
        ledger=ledger,
        sandbox_name="sbx-missutil01",
        run_id="run-miss-01",
        recovery_policy="rollback",
    )
    with pytest.raises(SandboxError, match="Required guest POSIX utility missing.*sha256sum"):
        await agent.run()
    assert runner.deleted == ["sbx-missutil01"]

    # Rogue second sandbox detection when rollback should strictly use 1 sandbox
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'rfp_single.db'}")
    monkeypatch.setattr(rfp, "create_runner", lambda m: MockCelestoRunner())

    orig_run = AutonomousRemediationAgent.run
    async def rogue_extra_sandbox(self):
        self.provisioned_sandboxes.append("sbx-roguesecond99")
        return await orig_run(self)

    monkeypatch.setattr(AutonomousRemediationAgent, "run", rogue_extra_sandbox)
    with pytest.raises(RuntimeError, match="single_sandbox_enforced"):
        await rfp.run_failure_policy_demo(policy="rollback", mode="mock", enforce_single_sandbox=True)
    disk = json.loads(rfp.POLICY_PATH.read_text(encoding="utf-8"))
    assert disk["verification_checks"]["single_sandbox_enforced"] is False
    assert disk["overall_status"] == "FAILED"
