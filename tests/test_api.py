import asyncio
import os
import re
from unittest.mock import MagicMock, patch

import pytest
from httpx import ASGITransport, AsyncClient

from api.ledger import RunLedger


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'runs.db'}")
    monkeypatch.setenv("SANDBOX_MODE", "mock")
    monkeypatch.setenv("MAX_CONCURRENT_RUNS", "4")
    import importlib
    import api.main

    return importlib.reload(api.main).app


# ==============================================================================
# Partnr Contract Tests: /health and /api/runs
# ==============================================================================


@pytest.mark.asyncio
async def test_health_endpoint_exact_response(app):
    """GET /health must return HTTP 200 with exactly {"status":"ok"}."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/health")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}

        ready_resp = await client.get("/ready")
        assert ready_resp.status_code == 200
        assert ready_resp.json() == {"status": "ok"}


@pytest.mark.asyncio
async def test_health_503_when_ledger_unavailable(app, monkeypatch):
    """GET /health must return HTTP 503 when the database ledger is not ready."""
    import api.main

    monkeypatch.setattr(api.main.ledger, "ready", lambda: False)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/health")
        assert resp.status_code == 503
        assert resp.json()["detail"] == "ledger unavailable"


@pytest.mark.asyncio
async def test_api_runs_seed_present_on_fresh_startup(app):
    """GET /api/runs must return HTTP 200 and include seed record sbx-seeddemo1."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/runs")
        assert resp.status_code == 200
        runs = resp.json()
        assert isinstance(runs, list)
        assert len(runs) >= 1

        seed = next((r for r in runs if r["sandbox_name"] == "sbx-seeddemo1"), None)
        assert seed is not None, "sbx-seeddemo1 must be present in fresh runs ledger"
        assert seed["run_id"] == "run-seeddemo1"
        assert seed["execution_target"] == "celesto_sandbox"
        assert seed["state"] == "succeeded"


@pytest.mark.asyncio
async def test_post_api_runs_valid_creates_201(app):
    """POST /api/runs returns HTTP 201 for a valid Partnr run creation payload."""
    payload = {
        "run_id": "run-test-valid001",
        "sandbox_name": "sbx-testsandbox123",
        "problem_id": "problem-audit-001",
        "state": "created",
        "execution_target": "celesto_sandbox",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/runs", json=payload)
        assert resp.status_code == 201
        data = resp.json()
        assert data["run_id"] == "run-test-valid001"
        assert data["sandbox_name"] == "sbx-testsandbox123"
        assert data["problem_id"] == "problem-audit-001"
        assert data["state"] == "created"
        assert data["execution_target"] == "celesto_sandbox"
        assert data["created_at"] is not None

        # Verify retrieval via GET /api/runs/{run_id}
        get_resp = await client.get("/api/runs/run-test-valid001")
        assert get_resp.status_code == 200
        assert get_resp.json()["run_id"] == "run-test-valid001"


@pytest.mark.asyncio
async def test_post_api_runs_invalid_execution_target_returns_400(app):
    """Execution target other than 'celesto_sandbox' must return HTTP 400."""
    payload = {
        "run_id": "run-invalid-target",
        "sandbox_name": "sbx-validname123",
        "problem_id": "problem-001",
        "state": "created",
        "execution_target": "docker_host",  # Invalid!
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/runs", json=payload)
        assert resp.status_code == 400
        assert "execution_target" in str(resp.json())


@pytest.mark.asyncio
async def test_post_api_runs_invalid_sandbox_name_returns_400(app):
    """Sandbox name not matching ^sbx-[a-z0-9]{8,}$ must return HTTP 400."""
    invalid_names = [
        "sbx-short",           # Less than 8 chars after prefix
        "invalid-prefix123",   # Does not start with sbx-
        "sbx-UPPERCASE123",    # Contains uppercase characters
        "sbx-with_underscore1",# Contains underscore
        "",                    # Empty
    ]
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        for bad_name in invalid_names:
            payload = {
                "run_id": f"run-bad-{bad_name[:6]}",
                "sandbox_name": bad_name,
                "problem_id": "problem-001",
                "state": "created",
                "execution_target": "celesto_sandbox",
            }
            resp = await client.post("/api/runs", json=payload)
            assert resp.status_code == 400, f"Expected 400 for sandbox_name='{bad_name}', got {resp.status_code}"


@pytest.mark.asyncio
async def test_post_api_runs_invalid_state_returns_400(app):
    """Invalid lifecycle state must return HTTP 400."""
    payload = {
        "run_id": "run-bad-state",
        "sandbox_name": "sbx-validname123",
        "problem_id": "problem-001",
        "state": "unrecognized_state",  # Invalid!
        "execution_target": "celesto_sandbox",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.post("/api/runs", json=payload)
        assert resp.status_code == 400
        assert "state" in str(resp.json())


@pytest.mark.asyncio
async def test_post_api_runs_idempotency_key(app):
    """Repeated submissions with the same idempotency key return the existing record."""
    payload = {
        "run_id": "run-idem-001",
        "sandbox_name": "sbx-idemtest123",
        "problem_id": "problem-001",
        "state": "created",
        "execution_target": "celesto_sandbox",
        "idempotency_key": "unique-idem-token-42",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        resp1 = await client.post("/api/runs", json=payload)
        assert resp1.status_code == 201

        resp2 = await client.post("/api/runs", json=payload)
        assert resp2.status_code in (200, 201)
        assert resp2.json()["run_id"] == "run-idem-001"


# ==============================================================================
# PostgreSQL Ledger Adapter & Driver Tests
# ==============================================================================


def test_postgres_ledger_adapter_uses_psycopg(monkeypatch):
    """Verify RunLedger initializes with PostgreSQL backend and psycopg driver."""
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_conn.__enter__.return_value = mock_conn
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

    mock_psycopg = MagicMock()
    mock_psycopg.connect.return_value = mock_conn

    monkeypatch.setattr("api.ledger.psycopg", mock_psycopg, raising=False)

    with patch("psycopg.connect", return_value=mock_conn):
        ledger = RunLedger("postgresql://ledger:ledger@localhost:5432/ledger")
        assert ledger.backend == "postgres"
        assert ledger.ready() is True

        # Test parameterized create
        ledger.create(
            run_id="run-pg-001",
            sandbox_name="sbx-pgsandbox123",
            problem_id="prob-1",
            state="created",
            execution_target="celesto_sandbox",
        )
        # Verify parameterized query was executed with %s
        executed_sqls = [call[0][0] for call in mock_cursor.execute.call_args_list]
        assert any("INSERT INTO runs" in sql and "%s" in sql for sql in executed_sqls)


def test_postgres_connection_failure_raises_explicit_error():
    """Verify PostgreSQL connection failure does NOT silently fall back to SQLite."""
    with patch("psycopg.connect", side_effect=Exception("Connection refused")):
        with pytest.raises(RuntimeError) as exc_info:
            RunLedger("postgresql://nonexistent:nonexistent@localhost:5432/nonexistent")
        assert "Failed to connect to PostgreSQL ledger" in str(exc_info.value)


# ==============================================================================
# Lifecycle Invariants & Crash Recovery Tests
# ==============================================================================


def test_ledger_lifecycle_transition_guard(tmp_path):
    """Verify invalid lifecycle transitions are rejected by RunLedger."""
    ledger = RunLedger(f"sqlite:///{tmp_path / 'guard_test.db'}")
    run = ledger.create(
        run_id="run-guard-1",
        sandbox_name="sbx-guardtest123",
        problem_id="prob-guard",
        state="created",
        execution_target="celesto_sandbox",
    )
    assert run["state"] == "created"

    # Valid: created -> ready
    ledger.update("run-guard-1", "ready")
    # Valid: ready -> running
    ledger.update("run-guard-1", "running")
    # Valid: running -> succeeded
    ledger.update("run-guard-1", "succeeded", output="done", completed=True)

    # Invalid: succeeded -> running (terminal state cannot be mutated back)
    with pytest.raises(ValueError, match="invalid lifecycle transition"):
        ledger.update("run-guard-1", "running")


def test_ledger_crash_recovery(tmp_path):
    """Verify crash recovery marks all uncompleted runs as failed on process restart."""
    ledger = RunLedger(f"sqlite:///{tmp_path / 'recovery_test.db'}")
    ledger.create(
        run_id="run-orphan-1",
        sandbox_name="sbx-orphan01123",
        problem_id="prob-recovery",
        state="created",
        execution_target="celesto_sandbox",
    )
    ledger.create(
        run_id="run-orphan-2",
        sandbox_name="sbx-orphan02123",
        problem_id="prob-recovery",
        state="running",
        execution_target="celesto_sandbox",
    )

    # Recover runs
    recovered = ledger.recover_pending_runs()
    assert recovered == 2

    orphan1 = ledger.get("run-orphan-1")
    orphan2 = ledger.get("run-orphan-2")
    assert orphan1["state"] == "failed"
    assert "process restarted" in orphan1["error"]
    assert orphan2["state"] == "failed"
    assert "process restarted" in orphan2["error"]


# ==============================================================================
# Asynchronous Execution Lifecycle Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_command_execution_lifecycle_end_to_end(app):
    """Submitting a run with command transitions state through to succeeded."""
    payload = {
        "run_id": "run-cmd-lifecycle",
        "sandbox_name": "sbx-cmdlifecycle1",
        "problem_id": "problem-echo",
        "state": "created",
        "execution_target": "celesto_sandbox",
        "command": "echo hello",
    }
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/api/runs", json=payload)
        assert created.status_code == 201

        result = None
        for _ in range(30):
            res = await client.get("/api/runs/run-cmd-lifecycle")
            assert res.status_code == 200
            result = res.json()
            if result["state"] == "succeeded":
                break
            await asyncio.sleep(0.01)

        assert result is not None
        assert result["state"] == "succeeded"
        assert result["output"] == "hello\n"
        assert result["completed_at"] is not None


# ==============================================================================
# Celesto Runner Adapter & Platform Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_celesto_mode_fails_explicitly_without_silent_mock_fallback(tmp_path, monkeypatch):
    """Verify SANDBOX_MODE=celesto never silently falls back to mock execution."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'celesto_fail_test.db'}")
    monkeypatch.setenv("SANDBOX_MODE", "celesto")
    monkeypatch.setenv("MAX_CONCURRENT_RUNS", "2")
    monkeypatch.delenv("CELESTO_API_KEY", raising=False)
    import importlib
    import api.main

    celesto_app = importlib.reload(api.main).app

    payload = {
        "run_id": "run-celesto-fail",
        "sandbox_name": "sbx-celestofail1",
        "problem_id": "problem-fail",
        "state": "created",
        "execution_target": "celesto_sandbox",
        "command": "echo test_real",
    }
    async with AsyncClient(transport=ASGITransport(app=celesto_app), base_url="http://test") as client:
        created = await client.post("/api/runs", json=payload)
        assert created.status_code == 201

        result = None
        for _ in range(30):
            res = await client.get("/api/runs/run-celesto-fail")
            result = res.json()
            if result["state"] in ("succeeded", "failed"):
                break
            await asyncio.sleep(0.01)

        assert result is not None
        assert result["state"] == "failed"
        assert result["output"] is None
        assert any(
            hint in result["error"].lower()
            for hint in ("celesto", "sandbox_mode=mock", "kvm", "api_key", "installed")
        )


@pytest.mark.asyncio
async def test_celesto_runner_cloud_missing_api_key(monkeypatch):
    """Verify CelestoRunner with backend=cloud fails immediately if CELESTO_API_KEY is unset."""
    import sys
    from api.sandbox import CelestoRunner, SandboxError

    mock_celesto = MagicMock()
    monkeypatch.setitem(sys.modules, "celesto", mock_celesto)
    monkeypatch.setenv("CELESTO_BACKEND", "cloud")
    monkeypatch.delenv("CELESTO_API_KEY", raising=False)

    runner = CelestoRunner()
    with pytest.raises(SandboxError) as exc_info:
        await runner.run("echo test", 10, "disabled")
    assert "CELESTO_API_KEY environment variable is required" in str(exc_info.value)


@pytest.mark.asyncio
async def test_celesto_runner_windows_local_microvm_rejected(monkeypatch):
    """Verify local microVM (Firecracker/QEMU) is rejected on Windows hosts due to missing /dev/kvm."""
    import platform
    import sys
    from api.sandbox import CelestoRunner, SandboxError

    mock_celesto = MagicMock()
    monkeypatch.setitem(sys.modules, "celesto", mock_celesto)
    monkeypatch.setenv("CELESTO_BACKEND", "firecracker")
    monkeypatch.setattr(platform, "system", lambda: "Windows")

    runner = CelestoRunner()
    with pytest.raises(SandboxError) as exc_info:
        await runner.run("echo test", 10, "disabled")
    assert "Linux KVM hardware virtualization" in str(exc_info.value)


@pytest.mark.asyncio
async def test_celesto_runner_with_mocked_sdk_cloud_success(monkeypatch):
    """Verify CelestoRunner parses successful SDK execution results correctly."""
    import sys
    from api.sandbox import CelestoRunner

    mock_celesto = MagicMock()
    mock_computer_cls = MagicMock()
    mock_instance = MagicMock()

    mock_cmd_result = MagicMock()
    mock_cmd_result.exit_code = 0
    mock_cmd_result.stdout = "cloud_command_output\n"
    mock_cmd_result.stderr = ""

    mock_instance.__enter__.return_value = mock_instance
    mock_instance.__exit__.return_value = None
    mock_instance.run.return_value = mock_cmd_result
    mock_computer_cls.return_value = mock_instance
    mock_celesto.Computer = mock_computer_cls

    monkeypatch.setitem(sys.modules, "celesto", mock_celesto)
    monkeypatch.setenv("CELESTO_BACKEND", "cloud")
    monkeypatch.setenv("CELESTO_API_KEY", "test-api-key")

    runner = CelestoRunner()
    result = await runner.run("echo test", 15, "disabled")
    assert result.output == "cloud_command_output\n"
    assert result.provider == "celesto-cloud"
    mock_instance.run.assert_called_once_with("echo test", timeout=15)


@pytest.mark.asyncio
async def test_celesto_runner_with_mocked_sdk_nonzero_exit(monkeypatch):
    """Verify CelestoRunner maps nonzero exit codes to SandboxError."""
    import sys
    from api.sandbox import CelestoRunner, SandboxError

    mock_celesto = MagicMock()
    mock_computer_cls = MagicMock()
    mock_instance = MagicMock()

    mock_cmd_result = MagicMock()
    mock_cmd_result.exit_code = 2
    mock_cmd_result.stdout = ""
    mock_cmd_result.stderr = "misuse of shell builtins"

    mock_instance.__enter__.return_value = mock_instance
    mock_instance.__exit__.return_value = None
    mock_instance.run.return_value = mock_cmd_result
    mock_computer_cls.return_value = mock_instance
    mock_celesto.Computer = mock_computer_cls

    monkeypatch.setitem(sys.modules, "celesto", mock_celesto)
    monkeypatch.setenv("CELESTO_BACKEND", "cloud")
    monkeypatch.setenv("CELESTO_API_KEY", "test-api-key")

    runner = CelestoRunner()
    with pytest.raises(SandboxError) as exc_info:
        await runner.run("exit 2", 10, "disabled")
    assert "sandbox command exited with status 2" in str(exc_info.value)
    assert "misuse of shell builtins" in str(exc_info.value)


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("RUN_LIVE_CELESTO_TESTS") != "1" or not os.getenv("CELESTO_API_KEY"),
    reason="Live Celesto Cloud test requires RUN_LIVE_CELESTO_TESTS=1 and CELESTO_API_KEY",
)
@pytest.mark.asyncio
async def test_live_celesto_cloud_smoke_execution(tmp_path, monkeypatch):
    """Live smoke test executing inside a real Celesto Cloud sandbox."""
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'live_runs.db'}")
    monkeypatch.setenv("SANDBOX_MODE", "celesto")
    monkeypatch.setenv("CELESTO_BACKEND", "cloud")
    monkeypatch.setenv("MAX_CONCURRENT_RUNS", "2")
    import importlib
    import api.main

    live_app = importlib.reload(api.main).app

    payload = {
        "run_id": "run-live-smoke",
        "sandbox_name": "sbx-livesmoke01",
        "problem_id": "prob-live",
        "state": "created",
        "execution_target": "celesto_sandbox",
        "command": "python3 -c \"print('CELESTO_REAL_EXECUTION_OK')\"",
    }
    async with AsyncClient(transport=ASGITransport(app=live_app), base_url="http://test") as client:
        created = await client.post("/api/runs", json=payload)
        assert created.status_code == 201

        result = None
        for _ in range(60):
            res = await client.get("/api/runs/run-live-smoke")
            result = res.json()
            if result["state"] in ("succeeded", "failed"):
                break
            await asyncio.sleep(1)

        assert result is not None
        assert result["state"] == "succeeded"
        assert "CELESTO_REAL_EXECUTION_OK" in (result["output"] or "")
