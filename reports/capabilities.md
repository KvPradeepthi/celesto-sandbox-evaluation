# Control Plane Capabilities

The Celesto Sandbox Control Plane exposes an auditable REST API on port `8080` backed by PostgreSQL 16 (`api/ledger.py`) and Celesto sandboxes (`api/sandbox.py`).

## 1. API Endpoints

| Method | Path | Status Code | Purpose |
|---|---|---|---|
| `GET` | `/health` | `200` / `503` | Liveness probe returning `{"status": "ok"}` when the PostgreSQL/SQLite ledger is reachable |
| `GET` | `/ready` | `200` / `503` | Readiness probe confirming the control plane and ledger are ready |
| `GET` | `/api/runs` | `200` | List ledger runs (`limit`, `state`); fresh startup includes seed record `run-seeddemo1` (`sbx-seeddemo1`) |
| `POST` | `/api/runs` | `201` / `400` | Submit a sandboxed run (`execution_target == "celesto_sandbox"`, `sandbox_name` matching `^sbx-[a-z0-9]{8,}$`) |
| `GET` | `/api/runs/{run_id}` | `200` / `404` | Retrieve run state, output, error, timestamps, and cleanup metadata |

*(Legacy `/runs` routes remain mounted for backwards compatibility.)*

## 2. Request Validation & Execution Specifications

- **`execution_target`**: Strictly validated to equal `"celesto_sandbox"`. Invalid targets return **HTTP `400 Bad Request`**.
- **`sandbox_name`**: Must match `^sbx-[a-z0-9]{8,}$`.
- **Timeouts**: `timeout_seconds` bounded `1..300` (default from `RUN_TIMEOUT_SECONDS`, `30`s).
- **Network Controls**: Declared per request as `disabled` (default) or `restricted` (requires explicit allowlist).
- **Idempotency**: Optional `idempotency_key` deduplicates repeated submissions cleanly.
- **SafetyGuard & Auditing**: All commands pass through `SafetyGuard.inspect_and_audit()` (`api/callbacks.py`) and are recorded in `logs/commands.jsonl` (`ts`, `sandbox_name`, `command`, `decision`, `execution_target`). Existing audit entries in `logs/commands.jsonl` prior to approved live Stage 1–4 experiments originate from offline `MockCelestoRunner` tests and demos (`live_smoke_test.py` used `Computer.run` directly and is recorded in `reports/live_smoke_test.json`).

## 3. Sandboxing Modes

1. **Mock Mode (`SANDBOX_MODE=mock`, default)**:
   - Uses `MockCelestoRunner` for deterministic, secretless offline testing and CI without cloud charges.
2. **Celesto Cloud Mode (`SANDBOX_MODE=celesto`, `CELESTO_PROVIDER=cloud`)**:
   - Uses `CelestoRunner` with `CELESTO_API_KEY` and `CELESTO_TEMPLATE_ID=scratch` (Micro tier: 1 vCPU, 512 MB RAM, 7 GB disk).
   - Empirically verified on live Celesto Cloud in [`reports/live_smoke_test.json`](live_smoke_test.json) (`cmp_ec08d76023b7`).
3. **Celesto Local MicroVM Mode (`SANDBOX_MODE=celesto`, `CELESTO_BACKEND=firecracker` | `qemu`)**:
   - Available on Linux hosts with `/dev/kvm`; explicitly fails with `SandboxError` on Windows without silent mock fallback.
