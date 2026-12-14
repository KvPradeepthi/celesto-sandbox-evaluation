# Execution Lifecycle, Cleanup Verification & Crash Recovery

The control plane and sandbox adapters enforce a strict state machine in `api/ledger.py` and `api/sandbox.py`.

```
       [Client POST /api/runs]
                 │
    Validation Failed? ──► [HTTP 400 Bad Request]
                 │ Valid
                 ▼
      [created] / [ready] ◄── Persisted to PostgreSQL 16
                 │
        Semaphore Acquired
                 │
                 ▼
             [running]
                 │
      ┌──────────┼──────────┐
      ▼          ▼          ▼
 [succeeded]  [failed]  [timed_out]
      │          │          │
      └──────────┴──────────┘
                 │  (try/finally runner.delete + optional transition)
                 ▼
             [deleted]
```

## 1. Allowed Lifecycle Transitions (`api/ledger.py`)

- `created` → `ready` | `running` | `failed` | `deleted`
- `ready` → `running` | `failed` | `deleted`
- `running` → `succeeded` | `failed` | `timed_out` | `deleted`
- `succeeded` / `failed` / `timed_out` → `deleted`
- `deleted` → *(terminal)*

## 2. Sandbox Cleanup & Provider Verification

- **`CelestoRunner` Handle Tracking (`api/sandbox.py`)**:
  - Registers `self._active_computers[sandbox_name]` *before* calling `computer.start()`.
  - If `start()` fails mid-provisioning, attempts cleanup immediately while preserving the original startup error (and reporting cleanup errors separately if deletion also fails).
  - `delete()` explicitly returns `True` only after provider deletion completes without raising, returns `False` if no handle was tracked, and raises `SandboxError` on provider deletion failure without silently removing the tracked handle.
- **API Worker Teardown (`api/main.py`)**:
  - `execute_run()` invokes `runner.delete(sandbox_name)` inside a `try/finally` block on success, failure, timeout, and task cancellation, recording `cleanup_attempted`, `cleanup_succeeded`, and `cleanup_error` in `metadata` (and surfacing cleanup errors in `error` and logs).
- **Independent Verification (`api/provider_helpers.py`)**:
  - Live evaluation scripts verify deletion via `GET /v1/computers` (requiring HTTP `200`; API or network errors are treated as verification failures, never as empty-list passes).
  - Single-sandbox live ephemeral lifecycle (`start` → `exec` → `delete` → verified absent) is recorded in [`reports/live_smoke_test.json`](live_smoke_test.json).
  - Persistent stop/resume lifecycle (`CelestoRunner.verify_persistence`) is implemented and tested with mocked SDK; live execution has not yet been run.

## 3. Crash Recovery & Task Shutdown

- **Startup Recovery**: `ledger.recover_pending_runs()` marks interrupted `created`, `ready`, or `running` rows as `failed` (`"server process restarted before execution completed"`).
- **Background Tasks**: `api/main.py` maintains strong references in `background_tasks` and cancels/awaits pending tasks during `lifespan` shutdown.
