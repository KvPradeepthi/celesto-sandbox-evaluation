import asyncio
import os
import platform
from dataclasses import dataclass


class SandboxError(RuntimeError):
    """A sandbox rejected or could not complete a command."""


@dataclass(frozen=True)
class ExecutionResult:
    output: str
    provider: str


class SandboxRunner:
    async def run(self, command: str, timeout_seconds: int, network: str) -> ExecutionResult:
        raise NotImplementedError


class MockCelestoRunner(SandboxRunner):
    """Deterministic runner used for local evaluation; it never executes host commands."""

    async def run(self, command: str, timeout_seconds: int, network: str) -> ExecutionResult:
        await asyncio.sleep(0)
        cmd = command.strip()
        if cmd == "echo hello":
            return ExecutionResult("hello\n", "celesto-mock")
        if cmd == "true":
            return ExecutionResult("", "celesto-mock")
        if cmd == "false":
            raise SandboxError("sandbox command exited with status 1")
        if cmd == "sleep forever":
            await asyncio.sleep(timeout_seconds + 1)
            return ExecutionResult("", "celesto-mock")
        if cmd.startswith("exit "):
            code = cmd.split()[1]
            if code != "0":
                raise SandboxError(f"sandbox command exited with status {code}")
            return ExecutionResult("", "celesto-mock")
        return ExecutionResult(f"mock execution: {command}\n", "celesto-mock")


class CelestoRunner(SandboxRunner):
    """Adapter boundary for the verified Celesto Python SDK."""

    async def run(self, command: str, timeout_seconds: int, network: str) -> ExecutionResult:
        if network == "restricted":
            raise SandboxError("restricted network mode requires a deployment-specific allowlist")

        provider = (os.getenv("CELESTO_PROVIDER") or "").lower()
        backend = (os.getenv("CELESTO_BACKEND") or "firecracker").lower()

        try:
            from celesto import Computer  # type: ignore[import-not-found]
        except ImportError as exc:
            detail = ""
            if platform.system() == "Windows":
                detail = " On Windows, note that 'celesto-core' wheels are Linux/macOS only and require Linux KVM hardware virtualization (/dev/kvm)."
            raise SandboxError(
                f"Celesto SDK is not installed or dependencies are missing: {exc}.{detail} Use SANDBOX_MODE=mock for local evaluation without Celesto credentials/KVM."
            ) from exc

        def execute() -> ExecutionResult:
            try:
                # Cloud execution branch (cross-platform, requires CELESTO_API_KEY)
                if provider == "cloud" or backend == "cloud":
                    api_key = os.getenv("CELESTO_API_KEY")
                    if not api_key:
                        raise SandboxError(
                            "CELESTO_API_KEY environment variable is required for CELESTO_BACKEND=cloud or CELESTO_PROVIDER=cloud"
                        )
                    base_url = os.getenv("CELESTO_BASE_URL", "https://api.celesto.ai")
                    with Computer(provider="cloud", api_key=api_key, base_url=base_url) as computer:
                        result = computer.run(command, timeout=timeout_seconds)
                else:
                    # Local microVM execution branch (requires Linux KVM)
                    if platform.system() == "Windows":
                        raise SandboxError(
                            "Local microVM execution (Firecracker/QEMU) requires Linux KVM hardware virtualization (/dev/kvm). "
                            "Windows hosts do not support native microVM isolation; configure CELESTO_PROVIDER=cloud with CELESTO_API_KEY, "
                            "or run in a Linux KVM environment."
                        )
                    with Computer(
                        local=True,
                        backend=backend,
                        comm_channel="vsock",
                        internet_settings={"mode": "off"},
                    ) as computer:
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
            return ExecutionResult(output, f"celesto-{backend}")

        return await asyncio.to_thread(execute)


def create_runner(mode: str) -> SandboxRunner:
    if mode == "mock":
        return MockCelestoRunner()
    if mode == "celesto":
        return CelestoRunner()
    raise ValueError(f"unsupported SANDBOX_MODE: {mode!r}")
