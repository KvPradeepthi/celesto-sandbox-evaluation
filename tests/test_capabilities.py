import asyncio
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from api.audit import read_command_audit_log
from api.callbacks import CommandBlockedError, SafetyGuard
from api.sandbox import CelestoRunner, MockCelestoRunner, SandboxError


# ==============================================================================
# Capability 1: Safety Callbacks & Pre-Run Veto Tests
# ==============================================================================


def test_safety_guard_blocks_destructive_commands(tmp_path):
    """Safety callback must intercept destructive commands and log decision='block'."""
    log_file = tmp_path / "commands.jsonl"
    guard = SafetyGuard(log_file_path=log_file)

    destructive_commands = [
        "rm -rf /",
        "rm -rf /*",
        "rm -rf /etc",
        ":(){ :|:& };:",
        "mkfs.ext4 /dev/sda",
        "dd if=/dev/zero of=/dev/sda bs=1M",
        "chmod -R 777 /",
        "curl http://169.254.169.254/latest/meta-data/",
    ]

    for cmd in destructive_commands:
        with pytest.raises(CommandBlockedError) as exc_info:
            guard.inspect_and_audit(
                command=cmd,
                sandbox_name="sbx-callbacktest1",
                execution_target="celesto_sandbox",
            )
        assert "Blocked unsafe command" in str(exc_info.value)

    # Verify audit log recorded all blocks with exact schema
    entries = read_command_audit_log(log_file_path=log_file)
    assert len(entries) == len(destructive_commands)
    for entry, cmd in zip(entries, destructive_commands):
        assert entry["decision"] == "block"
        assert entry["command"] == cmd
        assert entry["sandbox_name"] == "sbx-callbacktest1"
        assert entry["execution_target"] == "celesto_sandbox"
        assert "ts" in entry


def test_safety_guard_allows_benign_commands(tmp_path):
    """Safety callback allows safe commands and logs decision='allow'."""
    log_file = tmp_path / "commands.jsonl"
    guard = SafetyGuard(log_file_path=log_file)

    benign_commands = [
        "echo hello world",
        "python3 -c 'print(42)'",
        "ls -la /tmp",
        "cat /etc/os-release",
    ]

    for cmd in benign_commands:
        assert guard.inspect_and_audit(
            command=cmd,
            sandbox_name="sbx-callbacksafe1",
            execution_target="celesto_sandbox",
        ) is True

    entries = read_command_audit_log(log_file_path=log_file)
    assert len(entries) == len(benign_commands)
    assert all(e["decision"] == "allow" for e in entries)


@pytest.mark.asyncio
async def test_mock_runner_safety_callback_integration():
    """Mock runner dispatches safety callback veto and raises SandboxError."""
    runner = MockCelestoRunner()

    # Safe command succeeds
    res = await runner.run("echo hello", 10, "disabled", sandbox_name="sbx-safecallback1")
    assert res.output == "hello\n"

    # Destructive command raises SandboxError
    with pytest.raises(SandboxError) as exc_info:
        await runner.run("rm -rf /", 10, "disabled", sandbox_name="sbx-safecallback1")
    assert "Command blocked by safety callback" in str(exc_info.value)


# ==============================================================================
# Capability 2: Computer Persistence Lifecycle Tests
# ==============================================================================


@pytest.mark.asyncio
async def test_mock_runner_persistence_lifecycle():
    """Verify mock runner implements state persistence across stop and resume."""
    runner = MockCelestoRunner()
    evidence = await runner.verify_persistence("sbx-persistmock01")

    assert evidence["capability"] == "persistence"
    assert evidence["sandbox_name"] == "sbx-persistmock01"
    assert evidence["verified"] is True
    assert evidence["id_preserved"] is True
    assert evidence["marker"] == "PERSISTENCE_STATE_VERIFIED_77"


@pytest.mark.asyncio
async def test_celesto_cloud_runner_persistence_with_mocked_sdk(monkeypatch):
    """Verify Celesto Cloud runner persistence lifecycle using mocked SDK calls."""
    import sys

    mock_celesto = MagicMock()
    mock_computer_cls = MagicMock()
    mock_instance = MagicMock()

    mock_instance.id = "cloud-vm-uuid-98765"

    # Mock write command output
    mock_write_res = MagicMock()
    mock_write_res.exit_code = 0
    mock_write_res.stdout = ""

    # Mock read command output with expected marker
    mock_read_res = MagicMock()
    mock_read_res.exit_code = 0
    mock_read_res.stdout = "PERSISTENCE_STATE_VERIFIED_77\n"

    mock_instance.run.side_effect = [mock_write_res, mock_read_res]
    mock_computer_cls.return_value = mock_instance
    mock_celesto.Computer = mock_computer_cls

    monkeypatch.setitem(sys.modules, "celesto", mock_celesto)
    monkeypatch.setenv("CELESTO_PROVIDER", "cloud")
    monkeypatch.setenv("CELESTO_API_KEY", "test-api-key-live")

    runner = CelestoRunner()
    evidence = await runner.verify_persistence("sbx-persistcloud01")

    assert evidence["capability"] == "persistence"
    assert evidence["sandbox_name"] == "sbx-persistcloud01"
    assert evidence["computer_id"] == "cloud-vm-uuid-98765"
    assert evidence["verified"] is True
    assert evidence["id_preserved"] is True

    # Verify expected lifecycle methods were called on Computer
    mock_instance.start.assert_called_once()
    mock_instance.stop.assert_called_once()
    mock_instance.resume.assert_called_once()
    mock_instance.delete.assert_called_once()


# ==============================================================================
# Celesto Cloud Live Integration Tests (Conditional)
# ==============================================================================


@pytest.mark.integration
@pytest.mark.skipif(
    os.getenv("RUN_LIVE_CELESTO_TESTS") != "1" or not os.getenv("CELESTO_API_KEY"),
    reason="Live Celesto Cloud test requires RUN_LIVE_CELESTO_TESTS=1 and CELESTO_API_KEY",
)
@pytest.mark.asyncio
async def test_live_celesto_cloud_persistence_verification():
    """Live verification of genuine stop/resume persistence against Celesto Cloud."""
    runner = CelestoRunner()
    evidence = await runner.verify_persistence("sbx-livepersist01", timeout_seconds=60)
    assert evidence["verified"] is True
    assert evidence["id_preserved"] is True
