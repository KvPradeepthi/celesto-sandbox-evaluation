# Failure Policy & Step-7 Workflow Recovery

The control plane and autonomous agent adhere to a strict, fail-explicit policy: errors are never silently masked as successes, and failed deletions or billing checks fail explicitly.

## 1. Control Plane Failure Mapping

- **Schema Validation Failures** (`execution_target != "celesto_sandbox"`, invalid `sandbox_name`, invalid `state`) → **HTTP `400 Bad Request`** (`api/main.py`).
- **Pre-Execution Safety Veto** (`SafetyGuard`) → Raises `CommandBlockedError` mapped to `SandboxError`, logged to `logs/commands.jsonl` with `decision: "block"`, run transitions to `failed`.
- **Non-Zero Exit Code / Missing SDK / Missing `CELESTO_API_KEY`** → Terminal `failed` with captured stderr/diagnostic (never silently falls back to `mock`).
- **Command Timeout** → Terminal `timed_out` with `error="execution exceeded timeout policy"`.
- **Cleanup Failure in `execute_run()`** → Preserves original error if any, appends `cleanup failed: ...`, marks `failed` if execution had succeeded, logs error, and records `metadata.cleanup_succeeded = false`.

---

## 2. Autonomous 10-Step Agent & Step-7 Recovery Policies (`agent/workflow.py`)

`AutonomousRemediationAgent` runs a 10-step security remediation workflow inside Celesto sandboxes and supports three explicit recovery policies when Step 7 (`APPLY_REMEDIATION`) fails:

1. **`rollback`**: Restores `/workspace/src` from the Step-6 checkpoint (`/workspace/backup/pre_remediation_v1`) and applies the verified patch via shell-safe base64 encoding.
2. **`resume`**: Retries remediation in-place after transient fault clearance.
3. **`fresh`**: Deletes the failed sandbox (`runner.delete(old_sandbox)`), provisions a genuinely new sandbox (`new_sandbox` matching `^sbx-[a-z0-9]{8,}$`), initializes a clean workspace, and applies the patch.

Every step, Step-7 fault, and applied recovery policy is recorded in `reports/failure_trace.jsonl`, with policy summary metadata in `reports/failure_policy.json`. Every provisioned sandbox is cleaned up in `AutonomousRemediationAgent.run()`'s `finally` block.

> **Current Evidence Status (Mock Only)**: `reports/failure_policy.json` (`execution_mode: "mock_simulation"`) and `reports/failure_trace.jsonl` currently reflect a historical Phase D offline `mock` run (`MockCelestoRunner`), **not** live Celesto Cloud execution. Because `reports/failure_trace.jsonl` is an append-only event stream retained untouched as historical evidence, steps 5 and 9 in that older trace reflect the pre-hardening `FINDINGS:4` mock parser output before the Step-9 base64 encoding fix in `agent/workflow.py`. Live Celesto Cloud workflow execution requires explicit `--confirm-live` authorization.
