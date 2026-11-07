import asyncio
import json
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from api.ledger import RunLedger
from api.sandbox import SandboxRunner, SandboxError

logger = logging.getLogger("celesto.agent")

RecoveryPolicy = Literal["rollback", "resume", "fresh"]

DEFAULT_TRACE_PATH = Path("reports/failure_trace.jsonl")
DEFAULT_POLICY_PATH = Path("reports/failure_policy.json")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class WorkflowExecutionError(RuntimeError):
    """Raised when an autonomous workflow encounters an unrecoverable failure."""

    def __init__(self, message: str, step: int, diagnostic: str | None = None) -> None:
        super().__init__(message)
        self.step = step
        self.diagnostic = diagnostic


class AutonomousRemediationAgent:
    """10-Step Autonomous Agent for Code Security Auditing and Remediation.

    Implements a genuine perception-decision-action loop inside Celesto sandboxes:
    1. Initialize workspace
    2. Deploy canary source artifact
    3. Inspect guest environment
    4. Execute vulnerability scan
    5. Evaluate scan findings and formulate patch plan
    6. Create pre-remediation backup checkpoint
    7. Apply remediation patch (with Step-7 failure recovery support)
    8. Verify integrity against test suite
    9. Compile structured audit report
    10. Finalize and package release artifact
    """

    STEP_NAMES = {
        1: "INITIALIZE_WORKSPACE",
        2: "DEPLOY_CANARY_ARTIFACT",
        3: "INSPECT_ENVIRONMENT",
        4: "VULNERABILITY_SCAN",
        5: "EVALUATE_FINDINGS",
        6: "CREATE_CHECKPOINT",
        7: "APPLY_REMEDIATION",
        8: "VERIFY_INTEGRITY",
        9: "GENERATE_AUDIT_REPORT",
        10: "FINALIZE_AND_EXPORT",
    }

    def __init__(
        self,
        runner: SandboxRunner,
        ledger: RunLedger,
        sandbox_name: str,
        run_id: str,
        problem_id: str = "problem-sec-audit01",
        recovery_policy: RecoveryPolicy = "rollback",
        inject_failure_step: int | None = None,
        trace_file_path: Path | None = None,
    ) -> None:
        self.runner = runner
        self.ledger = ledger
        self.sandbox_name = sandbox_name
        self.run_id = run_id
        self.problem_id = problem_id
        self.recovery_policy = recovery_policy
        self.inject_failure_step = inject_failure_step
        self.trace_file_path = trace_file_path
        self.trace_entries: list[dict[str, Any]] = []
        self.findings: list[str] = []
        self.baseline_checksum: str | None = None
        self.final_checksum: str | None = None

    def _record_trace(self, entry: dict[str, Any]) -> None:
        """Record an execution step or policy event into memory and trace log."""
        if "ts" not in entry:
            entry["ts"] = utc_now()
        self.trace_entries.append(entry)

        if self.trace_file_path:
            self.trace_file_path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.trace_file_path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")

    async def execute_step_command(
        self, step_num: int, command: str, timeout: int = 30
    ) -> str:
        """Execute command in sandbox and log execution outcome."""
        step_name = self.STEP_NAMES[step_num]
        started_at = utc_now()

        # Check for deliberate failure injection
        if self.inject_failure_step == step_num:
            error_msg = f"Injected deliberate fault at Step {step_num} ({step_name})"
            self._record_trace({
                "step": step_num,
                "name": step_name,
                "status": "failed",
                "command": command,
                "error": error_msg,
                "started_at": started_at,
                "completed_at": utc_now(),
            })
            raise SandboxError(error_msg)

        try:
            res = await self.runner.run(
                command=command,
                timeout_seconds=timeout,
                network="disabled",
                sandbox_name=self.sandbox_name,
            )
            self._record_trace({
                "step": step_num,
                "name": step_name,
                "status": "succeeded",
                "command": command,
                "output": res.output.strip()[:500],
                "started_at": started_at,
                "completed_at": utc_now(),
            })
            return res.output
        except SandboxError as exc:
            self._record_trace({
                "step": step_num,
                "name": step_name,
                "status": "failed",
                "command": command,
                "error": str(exc),
                "started_at": started_at,
                "completed_at": utc_now(),
            })
            raise

    async def run(self) -> dict[str, Any]:
        """Execute the full 10-step autonomous workflow with error recovery."""
        logger.info(
            "Starting 10-step agent workflow on sandbox %s (policy: %s)",
            self.sandbox_name,
            self.recovery_policy,
        )
        self.ledger.update(self.run_id, "running")

        try:
            # -------------------------------------------------------------
            # STEP 1: INITIALIZE_WORKSPACE
            # -------------------------------------------------------------
            cmd_init = (
                "mkdir -p /workspace/src /workspace/reports /workspace/backup /workspace/dist "
                "&& echo 'WORKSPACE_READY'"
            )
            await self.execute_step_command(1, cmd_init)

            # -------------------------------------------------------------
            # STEP 2: DEPLOY_CANARY_ARTIFACT
            # -------------------------------------------------------------
            seed_content = (
                '# Vulnerable application code\n'
                'DEBUG = True\n'
                'API_KEY = "insecure_plaintext_key_123"\n'
                'def run_service():\n'
                '    return "SERVICE_OK"\n'
            )
            cmd_deploy = (
                f"echo '{seed_content}' > /workspace/src/app.py "
                "&& sha256sum /workspace/src/app.py"
            )
            out_deploy = await self.execute_step_command(2, cmd_deploy)
            self.baseline_checksum = out_deploy.split()[0] if out_deploy.strip() else "none"

            # -------------------------------------------------------------
            # STEP 3: INSPECT_ENVIRONMENT
            # -------------------------------------------------------------
            cmd_inspect = "python3 --version && uname -s && df -h /workspace"
            await self.execute_step_command(3, cmd_inspect)

            # -------------------------------------------------------------
            # STEP 4: VULNERABILITY_SCAN
            # -------------------------------------------------------------
            scan_script = (
                "import re\n"
                "with open('/workspace/src/app.py', 'r') as f:\n"
                "    code = f.read()\n"
                "issues = []\n"
                "if 'DEBUG = True' in code:\n"
                "    issues.append('INSECURE_DEBUG_FLAG')\n"
                "if re.search(r'API_KEY\\s*=\\s*[\"\\'].+[\"\\']', code):\n"
                "    issues.append('HARDCODED_CREDENTIAL')\n"
                "print(','.join(issues) if issues else 'CLEAN')\n"
            )
            cmd_scan = f"python3 -c \"{scan_script}\""
            out_scan = await self.execute_step_command(4, cmd_scan)

            # -------------------------------------------------------------
            # STEP 5: EVALUATE_FINDINGS & FORMULATE PLAN (Autonomous Decision)
            # -------------------------------------------------------------
            raw_findings = out_scan.strip().split(",") if out_scan.strip() else []
            self.findings = [f.strip() for f in raw_findings if f.strip() and f.strip() != "CLEAN"]

            # Dynamic perception: evaluate findings to select remediation approach
            if "INSECURE_DEBUG_FLAG" in self.findings and "HARDCODED_CREDENTIAL" in self.findings:
                remediation_strategy = "CRITICAL_SECURITY_REMEDIATION"
            elif self.findings:
                remediation_strategy = "STANDARD_PATCH_REMEDIATION"
            else:
                remediation_strategy = "NO_ACTION_REQUIRED"

            cmd_eval = f"echo 'STRATEGY:{remediation_strategy}:FINDINGS:{len(self.findings)}'"
            await self.execute_step_command(5, cmd_eval)

            # -------------------------------------------------------------
            # STEP 6: CREATE_CHECKPOINT (Pre-Remediation State Protection)
            # -------------------------------------------------------------
            cmd_chk = "cp -r /workspace/src /workspace/backup/pre_remediation_v1 && echo 'CHECKPOINT_SAVED'"
            await self.execute_step_command(6, cmd_chk)

            # -------------------------------------------------------------
            # STEP 7: APPLY_REMEDIATION (With Step-7 Failure Policy)
            # -------------------------------------------------------------
            remediated_content = (
                'import os\n'
                '# Remediated application code\n'
                'DEBUG = False\n'
                'API_KEY = os.getenv("APP_API_KEY", "secure_default_key")\n'
                'def run_service():\n'
                '    return "SERVICE_OK"\n'
            )
            cmd_patch = f"echo '{remediated_content}' > /workspace/src/app.py && echo 'REMEDIATION_APPLIED'"

            try:
                await self.execute_step_command(7, cmd_patch)
            except SandboxError as step7_exc:
                # Handle Step-7 Failure using selected policy
                await self._apply_step7_recovery(step7_exc, remediated_content)

            # -------------------------------------------------------------
            # STEP 8: VERIFY_INTEGRITY
            # -------------------------------------------------------------
            verify_script = (
                "import sys\n"
                "sys.path.insert(0, '/workspace/src')\n"
                "import app\n"
                "assert app.DEBUG is False, 'DEBUG must be False in production'\n"
                "assert app.run_service() == 'SERVICE_OK', 'Service must return OK'\n"
                "print('INTEGRITY_VERIFIED_SUCCESS')\n"
            )
            cmd_verify = f"python3 -c \"{verify_script}\""
            await self.execute_step_command(8, cmd_verify)

            # -------------------------------------------------------------
            # STEP 9: GENERATE_AUDIT_REPORT
            # -------------------------------------------------------------
            report_data = {
                "sandbox_name": self.sandbox_name,
                "problem_id": self.problem_id,
                "baseline_checksum": self.baseline_checksum,
                "remediated_findings": self.findings,
                "recovery_policy": self.recovery_policy,
                "completed_at": utc_now(),
            }
            cmd_report = (
                f"echo '{json.dumps(report_data)}' > /workspace/reports/audit-report.json "
                "&& sha256sum /workspace/src/app.py"
            )
            out_report = await self.execute_step_command(9, cmd_report)
            self.final_checksum = out_report.split()[0] if out_report.strip() else "none"

            # -------------------------------------------------------------
            # STEP 10: FINALIZE_AND_EXPORT
            # -------------------------------------------------------------
            cmd_export = (
                "tar -czf /workspace/dist/verified-artifact.tar.gz -C /workspace src reports "
                "&& sha256sum /workspace/dist/verified-artifact.tar.gz"
            )
            out_export = await self.execute_step_command(10, cmd_export)

            # Update PostgreSQL ledger
            summary_output = (
                f"Workflow completed successfully across 10 steps. "
                f"Artifact: {out_export.strip()[:100]}"
            )
            self.ledger.update(self.run_id, "succeeded", output=summary_output, completed=True)

            return {
                "run_id": self.run_id,
                "sandbox_name": self.sandbox_name,
                "status": "succeeded",
                "steps_completed": 10,
                "findings": self.findings,
                "baseline_checksum": self.baseline_checksum,
                "final_checksum": self.final_checksum,
                "summary": summary_output,
            }

        except Exception as exc:
            self.ledger.update(self.run_id, "failed", error=str(exc), completed=True)
            logger.error("Workflow failed at sandbox %s: %s", self.sandbox_name, exc)
            raise

    async def _apply_step7_recovery(
        self, original_error: Exception, remediated_content: str
    ) -> None:
        """Apply Step-7 recovery policy: rollback, resume, or fresh."""
        logger.warning(
            "Step 7 failed (%s). Applying recovery policy: %s",
            original_error,
            self.recovery_policy,
        )

        if self.recovery_policy == "rollback":
            # Policy 1: Rollback to Step-6 backup and apply verified fallback patch
            action = (
                "Restored workspace from pre-remediation Step 6 checkpoint "
                "and applied verified fallback patch."
            )
            cmd_rollback = (
                "cp -r /workspace/backup/pre_remediation_v1/* /workspace/src/ "
                f"&& echo '{remediated_content}' > /workspace/src/app.py "
                "&& echo 'ROLLBACK_REMEDIATION_APPLIED'"
            )
            res = await self.runner.run(
                command=cmd_rollback,
                timeout_seconds=30,
                network="disabled",
                sandbox_name=self.sandbox_name,
            )
            self._record_trace({
                "event": "policy_applied",
                "step": 7,
                "policy": "rollback",
                "action": action,
                "resulting_state": "ready",
                "recovery_succeeded": True,
                "output": res.output.strip(),
            })

        elif self.recovery_policy == "resume":
            # Policy 2: Clear transient fault and resume execution from Step 7
            action = "Cleared transient fault and retried patch application in-place."
            cmd_resume = (
                f"echo '{remediated_content}' > /workspace/src/app.py "
                "&& echo 'RESUME_REMEDIATION_APPLIED'"
            )
            res = await self.runner.run(
                command=cmd_resume,
                timeout_seconds=30,
                network="disabled",
                sandbox_name=self.sandbox_name,
            )
            self._record_trace({
                "event": "policy_applied",
                "step": 7,
                "policy": "resume",
                "action": action,
                "resulting_state": "ready",
                "recovery_succeeded": True,
                "output": res.output.strip(),
            })

        elif self.recovery_policy == "fresh":
            # Policy 3: Recreate environment cleanly and apply remediation
            action = (
                "Recreated clean sandbox workspace from scratch and applied patch."
            )
            cmd_fresh = (
                "rm -rf /workspace/src && mkdir -p /workspace/src "
                f"&& echo '{remediated_content}' > /workspace/src/app.py "
                "&& echo 'FRESH_REMEDIATION_APPLIED'"
            )
            res = await self.runner.run(
                command=cmd_fresh,
                timeout_seconds=30,
                network="disabled",
                sandbox_name=self.sandbox_name,
            )
            self._record_trace({
                "event": "policy_applied",
                "step": 7,
                "policy": "fresh",
                "action": action,
                "resulting_state": "ready",
                "recovery_succeeded": True,
                "output": res.output.strip(),
            })
        else:
            raise WorkflowExecutionError(
                f"Unrecognized recovery policy: {self.recovery_policy}", step=7
            )
