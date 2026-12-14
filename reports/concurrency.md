# Concurrency Control & Five-Sandbox Evaluation

## 1. Control Plane Concurrency Architecture

- **Async Semaphore (`api/main.py`)**: `asyncio.Semaphore(MAX_CONCURRENT_RUNS)` (default `4`) bounds concurrent active sandbox executions within the API service.
- **PostgreSQL 16 Production Ledger (`api/ledger.py`)**: Production concurrency uses PostgreSQL 16 (`psycopg` 3) with indexed queries (`run_id`, `sandbox_name`, `state`, `idempotency_key`), avoiding SQLite write-lock contention. Offline tests use SQLite WAL mode with deterministic connection closing (`_sqlite_session`).
- **Background Task Retention**: Spawned worker tasks are held in `background_tasks: set[asyncio.Task]` with `add_done_callback(background_tasks.discard)` and cancelled cleanly on shutdown.

---

## 2. Five-Sandbox Concurrent Execution Harness (`scripts/run_concurrency_test.py`)

`scripts/run_concurrency_test.py` executes **5 concurrent sandboxes** (`sbx-conc01...` through `sbx-conc05...`) using `create_runner(mode)` and writes `reports/concurrency.json` containing:

- `execution_mode` (`"mock_simulation"` or `"live_celesto_cloud"`)
- `requested_concurrency` (`5`)
- `successful_runs` / `failed_runs`
- `start_time` / `end_time` / `total_wall_clock_s`
- `per_sandbox_results` (per-sandbox `computer_id`, `start_time`, `end_time`, `duration_s`, `success`, `cleanup_status`, `delete_succeeded`, `deletion_verified`, `error`)
- `cleanup_results`
- `deletion_verification` (`all_verified`, `verified_count`, `failed_count`, `details`)
- `overall_status` (`"PASSED"` only when all 5 succeed, all 5 clean up cleanly, all 5 are verified absent, and live billing verification succeeds)

### Live Concurrency Feasibility & Status
- Account `running_limit` verified via `GET /v1/billing/usage-overview` is **`10`** concurrent sandboxes, which accommodates 5 concurrent Micro sandboxes (`running_count + 5 <= 10`).
- **Current Evidence Status**: Validated offline in `mock` mode (`--mode mock`) and unit regression tests. Live 5-sandbox Celesto Cloud execution (`--mode celesto --confirm-live`) has **not** yet been executed and awaits user approval.
