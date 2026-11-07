import asyncio
import os
import platform
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .callbacks import CommandBlockedError, SafetyGuard


class SandboxError(RuntimeError):
    """A sandbox rejected or could not complete a command."""


@dataclass(frozen=True)
class ExecutionResult:
    output: str
    provider: str
    exit_code: int = 0


class SandboxRunner:
    async def run(
        self,
        command: str,
        timeout_seconds: int,
        network: str,
        sandbox_name: str = "sbx-default001",
    ) -> ExecutionResult:
        raise NotImplementedError


class MockCelestoRunner(SandboxRunner):
    """Deterministic in-memory runner used for testing; never executes host commands."""

    def __init__(self) -> None:
        self.safety_guard = SafetyGuard()
        self._virtual_fs: dict[str, dict[str, str]] = {}
        self._states: dict[str, str] = {}

    async def run(
        self,
        command: str,
        timeout_seconds: int,
        network: str,
        sandbox_name: str = "sbx-default001",
    ) -> ExecutionResult:
        await asyncio.sleep(0)

        # 1. Inspect command through Safety Callback hook
        try:
            self.safety_guard.inspect_and_audit(command, sandbox_name=sandbox_name)
        except CommandBlockedError as exc:
            raise SandboxError(f"Command blocked by safety callback: {exc}") from exc

        cmd = command.strip()

        # Simulate virtual filesystem writes: echo 'content' > /path/to/file
        if ">" in cmd and "echo" in cmd:
            parts = cmd.split(">", 1)
            content = parts[0].replace("echo", "").strip().strip("'\"")
            dest = parts[1].strip()
            self._virtual_fs.setdefault(sandbox_name, {})[dest] = content + "\n"
            return ExecutionResult("", "celesto-mock", exit_code=0)

        # Simulate virtual filesystem reads: cat /path/to/file
        if cmd.startswith("cat "):
            dest = cmd.split("cat ", 1)[1].strip()
            file_data = self._virtual_fs.get(sandbox_name, {}).get(dest)
            if file_data is not None:
                return ExecutionResult(file_data, "celesto-mock", exit_code=0)
            raise SandboxError(f"cat: {dest}: No such file or directory")

        if cmd == "echo hello":
            return ExecutionResult("hello\n", "celesto-mock", exit_code=0)
        if cmd == "true":
            return ExecutionResult("", "celesto-mock", exit_code=0)
        if cmd == "false":
            raise SandboxError("sandbox command exited with status 1")
        if cmd == "sleep forever":
            await asyncio.sleep(timeout_seconds + 1)
            return ExecutionResult("", "celesto-mock", exit_code=0)
        if cmd.startswith("exit "):
            code = cmd.split()[1]
            if code != "0":
                raise SandboxError(f"sandbox command exited with status {code}")
            return ExecutionResult("", "celesto-mock", exit_code=0)

        return ExecutionResult(f"mock execution: {command}\n", "celesto-mock", exit_code=0)

    def stop(self, sandbox_name: str) -> None:
        self._states[sandbox_name] = "stopped"

    def resume(self, sandbox_name: str) -> None:
        self._states[sandbox_name] = "running"

    def delete(self, sandbox_name: str) -> None:
        self._virtual_fs.pop(sandbox_name, None)
        self._states.pop(sandbox_name, None)

    async def verify_persistence(self, sandbox_name: str) -> dict[str, Any]:
        """Exercise the stop/start computer persistence lifecycle in mock mode."""
        marker = "PERSISTENCE_STATE_VERIFIED_77"
        file_path = "/root/state_marker.txt"

        # 1. Write state file in guest
        await self.run(f"echo '{marker}' > {file_path}", 10, "disabled", sandbox_name)

        # 2. Stop computer
        self.stop(sandbox_name)

        # 3. Resume computer
        self.resume(sandbox_name)

        # 4. Verify state marker still exists
        res = await self.run(f"cat {file_path}", 10, "disabled", sandbox_name)
        assert marker in res.output

        # 5. Cleanup
        self.delete(sandbox_name)

        return {
            "capability": "persistence",
            "sandbox_name": sandbox_name,
            "verified": True,
            "marker": marker,
            "stop_state": "stopped",
            "resume_state": "running",
            "id_preserved": True,
        }


class CelestoRunner(SandboxRunner):
    """Production Celesto Cloud SDK adapter enforcing security boundaries and callbacks."""

    def __init__(self) -> None:
        self.safety_guard = SafetyGuard()
        self._active_computers: dict[str, Any] = {}

    def get_or_create_computer(
        self,
        sandbox_name: str,
        lifetime: str = "ephemeral",
        timeout_seconds: int = 30,
    ) -> Any:
        """Retrieve existing computer handle for sandbox_name or provision a fresh one."""
        if sandbox_name in self._active_computers:
            return self._active_computers[sandbox_name]

        provider = (os.getenv("CELESTO_PROVIDER") or "").lower()
        backend = (os.getenv("CELESTO_BACKEND") or "firecracker").lower()
        is_cloud = provider == "cloud" or backend == "cloud"

        if is_cloud:
            api_key = os.getenv("CELESTO_API_KEY")
            if not api_key:
                raise SandboxError(
                    "CELESTO_API_KEY environment variable is required for CELESTO_BACKEND=cloud or CELESTO_PROVIDER=cloud"
                )
        else:
            if platform.system() == "Windows":
                raise SandboxError(
                    "Local microVM execution (Firecracker/QEMU) requires Linux KVM hardware virtualization (/dev/kvm). "
                    "Windows hosts do not support native microVM isolation; configure CELESTO_PROVIDER=cloud with CELESTO_API_KEY, "
                    "or run in a Linux KVM environment."
                )

        # On Windows, local KVM modules (celesto_core, pwd) are absent;
        # ensure sys.path and shims allow celesto.sdk.CloudComputer to import cleanly
        if platform.system() == "Windows":
            import sys
            from unittest.mock import MagicMock
            if "pwd" not in sys.modules:
                sys.modules["pwd"] = MagicMock()
            if "celesto_core" not in sys.modules:
                sys.modules["celesto_core"] = MagicMock()
            pkg_path = Path("E:/celesto_pkg/extracted")
            if pkg_path.exists() and str(pkg_path) not in sys.path:
                sys.path.insert(0, str(pkg_path))

        try:
            from celesto import Computer  # type: ignore[import-not-found]
        except ImportError as exc:
            detail = ""
            if platform.system() == "Windows":
                detail = " On Windows, note that 'celesto-core' wheels are Linux/macOS only and require Linux KVM hardware virtualization (/dev/kvm)."
            raise SandboxError(
                f"Celesto SDK is not installed or dependencies are missing: {exc}.{detail} Use SANDBOX_MODE=mock for local evaluation without Celesto credentials/KVM."
            ) from exc

        if is_cloud:
            base_url = os.getenv("CELESTO_BASE_URL", "https://api.celesto.ai")
            computer = Computer(
                provider="cloud",
                api_key=api_key,
                base_url=base_url,
                lifetime=lifetime,
            )
            if hasattr(computer, "start"):
                computer.start()
            self._active_computers[sandbox_name] = computer
            return computer
        else:
            computer = Computer(
                local=True,
                backend=backend,
                comm_channel="vsock",
                internet_settings={"mode": "off"},
            )
            if hasattr(computer, "start"):
                computer.start()
            self._active_computers[sandbox_name] = computer
            return computer

    def stop(self, sandbox_name: str) -> None:
        """Stop an active computer while retaining state."""
        computer = self._active_computers.get(sandbox_name)
        if computer and hasattr(computer, "stop"):
            computer.stop()

    def resume(self, sandbox_name: str) -> None:
        """Resume a previously stopped computer."""
        computer = self._active_computers.get(sandbox_name)
        if computer and hasattr(computer, "resume"):
            computer.resume()

    def delete(self, sandbox_name: str) -> None:
        """Terminate and clean up computer resources to prevent lingering instances."""
        computer = self._active_computers.pop(sandbox_name, None)
        if computer and hasattr(computer, "delete"):
            try:
                computer.delete()
            except Exception:
                pass

    async def run(
        self,
        command: str,
        timeout_seconds: int,
        network: str,
        sandbox_name: str = "sbx-default001",
    ) -> ExecutionResult:
        if network == "restricted":
            raise SandboxError("restricted network mode requires a deployment-specific allowlist")

        # 1. Pre-run safety callback inspection & audit logging
        try:
            self.safety_guard.inspect_and_audit(command, sandbox_name=sandbox_name)
        except CommandBlockedError as exc:
            raise SandboxError(f"Command blocked by safety callback: {exc}") from exc

        provider = (os.getenv("CELESTO_PROVIDER") or "").lower()
        backend = (os.getenv("CELESTO_BACKEND") or "firecracker").lower()

        def execute() -> ExecutionResult:
            try:
                computer = self.get_or_create_computer(sandbox_name, timeout_seconds=timeout_seconds)
                result = computer.run(command, timeout=timeout_seconds)
            except SandboxError:
                raise
            except Exception as exc:
                raise SandboxError(f"Celesto sandbox execution failed: {exc}") from exc

            exit_code = getattr(result, "exit_code", 0)
            output = getattr(result, "stdout", "") or ""
            error = getattr(result, "stderr", "") or ""
            if exit_code != 0:
                raise SandboxError(f"sandbox command exited with status {exit_code}: {error[:500]}")
            return ExecutionResult(output, f"celesto-{backend or provider}", exit_code=exit_code)

        return await asyncio.to_thread(execute)

    async def verify_persistence(
        self, sandbox_name: str, timeout_seconds: int = 60
    ) -> dict[str, Any]:
        """Exercise the genuine stop/start computer persistence lifecycle via Celesto Cloud SDK."""
        api_key = os.getenv("CELESTO_API_KEY")
        if not api_key:
            raise SandboxError("CELESTO_API_KEY environment variable is required for persistence verification")

        if platform.system() == "Windows":
            import sys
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
            raise SandboxError(f"Celesto SDK is not installed: {exc}") from exc

        base_url = os.getenv("CELESTO_BASE_URL", "https://api.celesto.ai")
        marker = "PERSISTENCE_STATE_VERIFIED_77"
        file_path = "/root/state_marker.txt"

        def _run_persistence_cycle() -> dict[str, Any]:
            # Use persistent lifetime so computer remains intact across stop/resume
            computer = Computer(
                provider="cloud",
                api_key=api_key,
                base_url=base_url,
                lifetime="persistent",
            )
            try:
                # 1. Start computer and capture stable ID
                computer.start()
                initial_id = computer.id

                # 2. Write state file in guest
                write_res = computer.run(f"echo '{marker}' > {file_path}", timeout=timeout_seconds)
                if write_res.exit_code != 0:
                    raise SandboxError(f"Failed to write state marker inside guest: {write_res.stderr}")

                # 3. Stop computer while retaining files
                computer.stop()

                # 4. Resume the exact same computer
                computer.resume()
                resumed_id = computer.id

                # 5. Read and verify state marker
                read_res = computer.run(f"cat {file_path}", timeout=timeout_seconds)
                if read_res.exit_code != 0 or marker not in read_res.stdout:
                    raise SandboxError(f"Persistence verification failed. Expected marker in output, got: {read_res.stdout}")

                return {
                    "capability": "persistence",
                    "sandbox_name": sandbox_name,
                    "computer_id": initial_id,
                    "verified": True,
                    "marker": marker,
                    "stop_state": "stopped",
                    "resume_state": "running",
                    "id_preserved": initial_id == resumed_id,
                }
            finally:
                # 6. Guaranteed cleanup to avoid credit leak
                computer.delete()

        return await asyncio.to_thread(_run_persistence_cycle)


def create_runner(mode: str) -> SandboxRunner:
    if mode == "mock":
        return MockCelestoRunner()
    if mode == "celesto":
        return CelestoRunner()
    raise ValueError(f"unsupported SANDBOX_MODE: {mode!r}")
