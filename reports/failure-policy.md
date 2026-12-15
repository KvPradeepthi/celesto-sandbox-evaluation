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

> **Current Evidence Status (Live Step-7 Rollback Verified + Historical Failures Preserved)**:
> - **Verified Live Step-7 Rollback (`cmp_2579c34ad20d`, `sbx-failstep07ro55033cf2`)**: Recorded in `reports/failure_policy.json` and `reports/failure_trace.jsonl` (`overall_status: "PASSED"`). Executed all 10 steps in a fresh `scratch` Micro VM on Celesto Cloud: Steps 1–6 succeeded (`baseline_checksum: fd9329eb4bbce88dc9f5ab9a51f5fffb591ccaf0de7e0ff2317a1c321b7930de`), Step 3 verified all 9 POSIX utilities (`sh`, `base64`, `printf`, `mkdir`, `cp`, `grep`, `sha256sum`, `tar`, `df`), Step 7 injected and detected the controlled fault, `rollback` first restored `/workspace/src/app.py` from the Step-6 vulnerable checkpoint (`restored_backup_checksum == baseline_checksum`) and then applied the verified fallback patch (`post_rollback_checksum: a565b7b902d1566daa854f8f3fbded4f81215db2ded10a86683bd4631084d4b6`, intentionally differing from the vulnerable baseline), and Steps 8–10 verified integrity against that remediated file (`final_checksum == post_rollback_checksum`, `audit-report.json` valid, `verified-artifact.tar.gz` SHA-256 `de28bf68b31035431ff177e5ba6e539da5b3d3129def25faa1680a042f76300f`). Cleanup and absence via `GET /v1/computers` passed (`running_count=0`, `retained_count=0`), with exact `Decimal` provider deduction **`$0.000087500000000000000000000` USD**. Note: client `--max-spend-usd 0.01` is a best-effort stopping threshold rather than a provider cap, and `usage_by_size.checkpointed_seconds` lagged at `147` during post-run polling while `trial_credit_remaining_usd` updated immediately.
> - **Preserved Historical Aborted/Failed Attempts (Verbatim Archives)**:
>   - `cmp_44b977d445af` (`sbx-failstep07ro338868`; `reports/historical_failure_cmp_44b977d445af.json` & `.jsonl`): Failed live at Step 2 (`python3: not found` prior to POSIX refactor); deletion verified (`$0.000045833333333333333333333` USD).
>   - `cmp_c924a0e55a39` (`sbx-failstep07ro4961d4d7`; `reports/historical_failure_cmp_c924a0e55a39.json` & `.jsonl`): Executed live Steps 1–4 + 9-utility probe, then aborted at Step 4 periodic check on strict `retained_count > 0` threshold (subsequently corrected offline to `> 1`); deletion verified (`$0.000033333333333333333333333` USD).
> - **Offline Simulation Only**: `resume` and `fresh` Step-7 policies remain verified via offline simulation (`tests/test_workflow.py`, `tests/test_remediation_regressions.py`).
