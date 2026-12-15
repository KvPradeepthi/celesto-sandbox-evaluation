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

Every step, fault, and recovery event is recorded in `reports/failure_trace.jsonl`, with policy summary metadata in `reports/failure_policy.json`. Every provisioned sandbox is cleaned up in `AutonomousRemediationAgent.run()`'s `finally` block.

> **Current Evidence Status (Live Attempt Failed at Step 2 + Offline POSIX Fix)**: `reports/failure_policy.json` (`execution_mode: "live_celesto_cloud"`, `cmp_44b977d445af`, `sbx-failstep07ro338868`) and `reports/failure_trace.jsonl` preserve the real Dec 15 live run in which Step 1 (`mkdir -p`) succeeded inside `scratch` and Step 2 failed with `exit status 127: /bin/sh: 1: python3: not found`, followed by verified VM deletion (`verified_absent: true`, `$0.000045833... USD` deduction). `agent/workflow.py` was subsequently refactored offline to remove all guest `python3` dependencies using POSIX `/bin/sh` (`mkdir -p`, `printf '%s' ... | base64 -d`, `grep`, `cp -rf`, `sha256sum`, `tar`) and verified via `PosixScratchSimulatorRunner` in `tests/test_remediation_regressions.py` (`78` passing offline tests). The corrected POSIX workflow has **not** yet been re-executed in a live Celesto sandbox to preserve remaining trial credits, so live Step-7 recovery completion is not claimed.
