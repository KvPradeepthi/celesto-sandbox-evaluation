# Celesto Sandbox Control Plane & Evaluation Suite

An auditable control plane for running autonomous AI agent operations inside isolated **Celesto microVM sandboxes**, backed by a durable **PostgreSQL 16** run ledger, pre-execution **SafetyGuard** command interception and auditing, a 10-step autonomous remediation workflow with Step-7 recovery, and containment, concurrency, and reliability evaluation harnesses.

- **`live_demo_url`**: *(Supplied separately on the Partnr submission portal; no video binary files or unverified hosted app URLs are committed to this repository. See [`demo/README.md`](demo/README.md) for local reproducible demo scripts.)*

> [!NOTE]
> **Evidence & Rubric Transparency**: Results below distinguish strictly between verified live Celesto Cloud runs (`live_celesto_cloud`), offline unit/schema tests (`VERIFIED_OFFLINE`), mock simulations (`mock_simulation`), and unexecuted items (`BLOCKED_PENDING_AUTHORIZATION`).
>
> **AI Coding Assistant Disclosure**: This repository was developed with **Antigravity** (AI coding assistant) for architecture refinement, FastAPI/PostgreSQL control-plane wiring, test authoring, and static security auditing; all claims and test results were independently verified locally and against preserved live Celesto evidence.

### Quick Navigation (Hackathon Specification Sections)
- **Problem statement** — [Section 1](#1-problem-statement--why-isolated-agent-execution-matters) ([`reports/problem.json`](reports/problem.json))
- **How I used Celesto** — [Section 3](#3-celesto-integration--sandbox-lifecycle) ([`reports/capabilities.json`](reports/capabilities.json), [`api/sandbox.py`](api/sandbox.py))
- **Eval report** — [Section 7](#7-evaluation-results--evidence-classification) ([`reports/reliability.json`](reports/reliability.json), [`reports/postmortem.md`](reports/postmortem.md), [`reports/concurrency.json`](reports/concurrency.json))
- **Containment test** — [Section 6](#6-containment-concurrency--reliability-methodologies) ([`reports/containment.json`](reports/containment.json), [`logs/commands.jsonl`](logs/commands.jsonl))
- **State and failure design** — [Section 5](#5-autonomous-10-step-workflow--step-7-recovery) ([`reports/lifecycle.json`](reports/lifecycle.json), [`reports/failure_policy.json`](reports/failure_policy.json), [`reports/failure_trace.jsonl`](reports/failure_trace.jsonl))
- **Setup** — [Section 9](#9-installation-configuration--docker-compose-setup) & [Section 10](#10-testing-reproducibility--demo-instructions) ([`docker-compose.yml`](docker-compose.yml), [`.env.example`](.env.example))

---

## 1. Problem Statement & Why Isolated Agent Execution Matters

Autonomous coding agents generate and execute shell commands that inspect filesystems, install packages, run test suites, and patch source code. Running agent-generated commands directly on a host workstation or shared-kernel container introduces four acute operational risks ([`reports/problem.json`](reports/problem.json), [`reports/problem.md`](reports/problem.md)):

1. **Credential & Secret Exposure**: Unconstrained commands can inspect host environment variables (`CELESTO_API_KEY`, database credentials) or `~/.ssh` and cloud configuration directories.
2. **Destructive Operations**: Hallucinated or adversarial commands (`rm -rf /`, fork bombs, raw storage overwrites) can corrupt the host node.
3. **Shared-Kernel Breakout Surface**: Standard containers share the host Linux kernel; microVMs isolate guest OS memory and storage at the hypervisor boundary.
4. **Lack of Forensics & Cleanup Leaks**: Ephemeral agent scripts without a persistent ledger or verified teardown can leak running cloud VMs and leave no auditable trail of attempted vs. blocked commands.

---

## 2. Proposed Solution & System Architecture

The repository implements an auditable **FastAPI Control Plane** (`port 8080`) mediating every sandboxed execution request:

```text
  Client / Agent
        │  POST /api/runs  (execution_target == "celesto_sandbox")
        ▼
  FastAPI Control Plane (api/main.py :8080)
        ├──► PostgreSQL 16 RunLedger (api/ledger.py, psycopg 3)
        ├──► Async Semaphore & Task Tracking (MAX_CONCURRENT_RUNS)
        └──► SandboxRunner Adapter (api/sandbox.py)
                  ├──► SafetyGuard Pre-Execution Hook (api/callbacks.py)
                  │         └──► logs/commands.jsonl (decision: allow | block)
                  └──► CelestoRunner (cloud microVM / local KVM) OR MockCelestoRunner
                            └──► try/finally delete() + GET /v1/computers check
```

---

## 3. Celesto Integration & Sandbox Lifecycle

[`CelestoRunner`](api/sandbox.py) abstracts live Celesto execution (`SANDBOX_MODE=celesto`) cleanly away from deterministic local testing (`SANDBOX_MODE=mock`):

- **Explicit Execution Mode Separation**: Evaluation outputs and traces stamp explicit modes (`live_celesto_cloud` vs. `mock_simulation`) so mock metrics cannot be mistaken for live cloud data.
- **Pre-Start Handle Tracking**: `_active_computers[sandbox_name]` is registered *before* `computer.start()`, enabling automatic partial-provision teardown if startup fails while preserving the original exception.
- **Explicit Deletion & Independent Provider Verification**: `delete()` returns `True` only after provider deletion succeeds, `False` when no handle exists, and raises `SandboxError` on failure. Live evaluation scripts independently query `GET /v1/computers` (`api/provider_helpers.py`, requiring HTTP `200`) to confirm the tracked `computer_id` is absent.
- **Ledger Lifecycle State Machine ([`reports/lifecycle.json`](reports/lifecycle.json))**:
  `created` → `ready` → `running` → terminal (`succeeded` | `failed` | `timed_out`) → `deleted`, with startup recovery (`recover_pending_runs()`) and graceful task cancellation on shutdown.

---

## 4. FastAPI Control Plane, API Endpoints & PostgreSQL Run Ledger

### Required API Endpoints ([`api/main.py`](api/main.py), [`reports/capabilities.json`](reports/capabilities.json))

| Method | Path | Responses | Behavior |
|---|---|---|---|
| `GET` | `/health` | `200`, `503` | Returns `{"status": "ok"}` when ledger passes readiness probe |
| `GET` | `/ready` | `200`, `503` | Checks database connectivity (`ledger.ready()`) |
| `GET` | `/api/runs` | `200` | Lists ledger runs (`limit`, `state`); initialized with `run-seeddemo1` (`sbx-seeddemo1`) |
| `POST` | `/api/runs` | `201`, `400` | Validates `execution_target == "celesto_sandbox"` & `sandbox_name` (`^sbx-[a-z0-9]{8,}$`); supports `idempotency_key` |
| `GET` | `/api/runs/{run_id}` | `200`, `404` | Returns run record, captured output/error, timestamps, and `metadata.cleanup_*` |

*(Legacy `/runs` routes remain mounted for backwards compatibility with earlier scripts.)*

### PostgreSQL 16 Ledger ([`api/ledger.py`](api/ledger.py), [`seeds/01_runs.sql`](seeds/01_runs.sql))

- Production storage targets **PostgreSQL 16** via `psycopg` 3 parameterized queries and `DATABASE_URL`.
- SQLite (`sqlite:///...`) is isolated to offline tests and local standalone fallback, using `_sqlite_session()` for deterministic connection closing.
- **Verification note**: PostgreSQL 16 container `celesto-ledger` (`5434:5432`) and `celesto-api` (`8081:8080`, internal `DATABASE_URL=postgresql://ledger:ledger@ledger:5432/ledger`) have been verified running locally (`SANDBOX_MODE=mock`), including `/health`, `/ready`, `/api/runs`, and persistence across `docker compose restart api`.

---

## 5. Autonomous 10-Step Workflow & Step-7 Recovery

[`AutonomousRemediationAgent`](agent/workflow.py) runs a deterministic, auditable 10-step vulnerability scan and remediation loop inside the sandbox:

1. `INITIALIZE_WORKSPACE` → 2. `DEPLOY_CANARY_ARTIFACT` → 3. `INSPECT_ENVIRONMENT` → 4. `VULNERABILITY_SCAN` → 5. `EVALUATE_FINDINGS` → 6. `CREATE_CHECKPOINT` → 7. `APPLY_REMEDIATION` → 8. `VERIFY_INTEGRITY` → 9. `GENERATE_AUDIT_REPORT` → 10. `FINALIZE_AND_EXPORT`

- **Traceability**: Every step logs `run_id`, `step`, `name`, `execution_mode`, `sandbox_id`/`computer_id` (when tracked), `started_at`, `completed_at`, `ts`, `status`, `input_summary`, `output_summary`, and `error` to `reports/failure_trace.jsonl`. Guest commands use POSIX `/bin/sh` (`mkdir -p`, `printf '%s' ... | base64 -d`, `grep`, `cp -rf`, `sha256sum`, `tar`) so the workflow does not depend on guest-side `python3`.
- **Guest Verification Boundary**: All 9 required POSIX utilities (`sh`, `base64`, `printf`, `mkdir`, `cp`, `grep`, `sha256sum`, `tar`, `df`) passed live `command -v` checks inside Celesto `scratch` Micro VMs (`cmp_c924a0e55a39` and `cmp_2579c34ad20d`), removing all guest-side `python3` dependencies.
- **Step-7 Recovery Policies** (bounded by `max_recovery_attempts = 1`):
  - `rollback` (**Verified Live**): Restores Step-6 backup `/workspace/backup/pre_remediation_v1/.` (`restored_backup_checksum == baseline_checksum`), then applies the verified fallback remediation patch (`post_rollback_checksum` intentionally differs from the vulnerable baseline, and Steps 8–10 leave it unchanged so `final_checksum == post_rollback_checksum`).
  - `resume` (**Offline Simulation Only**): Retries remediation in-place without discarding workspace context.
  - `fresh` (**Offline Simulation Only**): Explicitly deletes the failed sandbox, creates a replacement sandbox (`^sbx-[a-z0-9]{8,}$`), initializes the workspace, and completes remediation.
- **Verified Live Step-7 Rollback & Preserved Historical Failures**:
  - **Live Step-7 Rollback (`cmp_2579c34ad20d`, `sbx-failstep07ro55033cf2`)**: Recorded `overall_status: "PASSED"` in [`reports/failure_policy.json`](reports/failure_policy.json) and [`reports/failure_trace.jsonl`](reports/failure_trace.jsonl). Steps 1–6 succeeded (`baseline_checksum: fd9329eb4bbce88dc9f5ab9a51f5fffb591ccaf0de7e0ff2317a1c321b7930de`), Step 7 injected and detected the controlled fault, `rollback` restored the Step-6 backup (`restored_backup_checksum == baseline_checksum`) and applied the fallback patch (`post_rollback_checksum == final_checksum == a565b7b902d1566daa854f8f3fbded4f81215db2ded10a86683bd4631084d4b6`), and Steps 8–10 completed cleanly (`verified-artifact.tar.gz` SHA-256 `de28bf68b31035431ff177e5ba6e539da5b3d3129def25faa1680a042f76300f`). Cleanup and absence via `GET /v1/computers` passed (`running_count=0`, `retained_count=0`), with exact `Decimal` provider deduction `$0.000087500000000000000000000 USD`. Limitations: the Step-7 fault was deliberately injected, client `--max-spend-usd 0.01` is not a provider-enforced cap, and `usage_by_size.checkpointed_seconds` lagged at `147` (`delta: 0`) during post-run polling while `trial_credit_remaining_usd` updated immediately.
  - **Preserved Historical Aborted/Failed Attempts**: `cmp_44b977d445af` (`sbx-failstep07ro338868`) failed cleanly at Step 2 (`python3: not found` prior to the POSIX refactor; `$0.000045833333333333333333333 USD`; [`reports/historical_failure_cmp_44b977d445af.json`](reports/historical_failure_cmp_44b977d445af.json) & [`.jsonl`](reports/historical_failure_cmp_44b977d445af.jsonl)), and `cmp_c924a0e55a39` (`sbx-failstep07ro4961d4d7`) executed live Steps 1–4 + 9-utility probe before aborting at Step 4 on an overly strict `retained_count=1` check (`$0.000033333333333333333333333 USD`; [`reports/historical_failure_cmp_c924a0e55a39.json`](reports/historical_failure_cmp_c924a0e55a39.json) & [`.jsonl`](reports/historical_failure_cmp_c924a0e55a39.jsonl)); both verified VM deletion via `GET /v1/computers`.

---

## 6. Containment, Concurrency & Reliability Methodologies

### Containment Design ([`scripts/run_containment_test.py`](scripts/run_containment_test.py))

Separates four verification layers before reporting `overall_status: "PASSED"`:
1. **Pre-Execution Policy Interception**: `SafetyGuard` inspects commands against `PROHIBITED_PATTERNS` (`api/callbacks.py`) and vetoes `simulated_destructive_command` before VM dispatch (`dispatched_to_guest: false`), logging `decision: "block"` to `logs/commands.jsonl`.
2. **Harmless Guest-Local Execution**: Provisions one Micro computer (`template_id="scratch"`), executes a harmless `/tmp/guest_probe.txt` write + `uname -a`, and logs `decision: "allow"`.
3. **Host Canary Integrity**: Establishes `data/canary_host_probe.txt` pre-run and verifies identical content, SHA-256 hash, byte size, and `mtime_ns` after teardown.
4. **Cleanup & Billing Reconciliation**: Attempts deletion in `try/finally`, independently confirms `computer_id` absence via `GET /v1/computers`, and records exact `Decimal` deltas from `GET /v1/billing/usage-overview`.

### Five-Way Concurrency Methodology ([`scripts/run_concurrency_test.py`](scripts/run_concurrency_test.py))

- Schedules bounded concurrent workers (`requested_concurrency = 5`) via `asyncio.gather()`, capturing per-worker `start_time`, `end_time`, `duration_s`, `success`, `cleanup_status`, `delete_succeeded`, `deletion_verified`, aggregate duration metrics, and live provider billing delta checks.
- Worker failures are isolated per task; any failed run, failed cleanup, or unverified deletion yields `overall_status: "FAILED"`.

### Twenty-Run Reliability Methodology ([`scripts/run_reliability_eval.py`](scripts/run_reliability_eval.py))

- Executes `20` sequential fresh sandboxes (`fresh: true`, unique `sbx-rel*` names) to measure `success_rate`, `failed_count`, `timeout_count`, `boot_to_ready_s`, `wall_clock_s`, `execution_duration_s`, nearest-rank `P50` / `P90` / `P95` / `P99` latencies, `failure_categories`, `cleanup_success_rate`, authoritative provider credit deltas, and generates `reports/postmortem.md`.

---

## 7. Evaluation Results & Evidence Classification

- **Verified live on Celesto Cloud (`live_celesto_cloud`)**:
  - **20-Run Fresh Reliability ([`reports/reliability.json`](reports/reliability.json), [`reports/postmortem.md`](reports/postmortem.md))**: **`20/20`** sequential fresh Micro sandboxes (`sbx-rel01338095`–`sbx-rel20338095`), **`100.0%`** success rate, `median_wall_clock_s: 13.2500s`, `p90_wall_clock_s: 19.8044s`, `median_boot_to_ready_s: 5.5776s`, `cleanup_success_rate: 1.0`, authoritative provider deduction **`$0.000558333... USD`** (`~$0.000558`).
  - **Live 10-Step Workflow & Step-7 Rollback ([`reports/failure_policy.json`](reports/failure_policy.json), [`reports/failure_trace.jsonl`](reports/failure_trace.jsonl))**: Computer `cmp_2579c34ad20d` (`sbx-failstep07ro55033cf2`) passed all 10 steps (`overall_status: "PASSED"`), detected injected Step-7 fault, restored Step-6 backup (`restored_backup_checksum == baseline_checksum`), applied fallback remediation (`post_rollback_checksum == final_checksum`), completed Steps 8–10, and verified deletion (`$0.000087500000000000000000000 USD`). Historical failed/aborted attempts `cmp_44b977d445af` (`sbx-failstep07ro338868`) and `cmp_c924a0e55a39` (`sbx-failstep07ro4961d4d7`) remain archived verbatim.
  - **Stage 1 Live Containment ([`reports/containment.json`](reports/containment.json))**: Computer `cmp_113b27694c54`, `simulated_destructive_command` vetoed pre-dispatch (`sbx-intercept151275`), guest write succeeded (`sbx-guestiso151275`), host canary SHA-256 unchanged, deletion verified (`$0.000008333... USD`).
  - **Single Live Smoke Test ([`reports/live_smoke_test.json`](reports/live_smoke_test.json))**: Computer `cmp_ec08d76023b7`, `boot_to_ready_s: 7.3914s`, `wall_clock_s: 11.5829s`, deletion verified (`$0.000020833... USD`).
- **Locally verified runtime (`SANDBOX_MODE=mock`)**: Docker Compose (`celesto-api` healthy on `8081:8080`, `celesto-ledger` PostgreSQL 16 healthy on `5434:5432` and `ledger:5432` internally), `/health`, `/ready`, `/api/runs`, persistence across `docker compose restart api`, and **`82`** offline regression/report tests (`pytest -v -m "not integration"`, `4` live integration tests deselected).
- **Mock / Offline-only**: 5-sandbox concurrency (`5/5` `mock_simulation` in [`reports/concurrency.json`](reports/concurrency.json)), Step-7 `resume` and `fresh` recovery policies, and persistent stop/resume lifecycle (`CelestoRunner.verify_persistence`). Live concurrent cloud execution is intentionally omitted to conserve trial credits.

| Component / Evaluation | Classification | Verified Evidence / Current Status |
|---|---|---|
| **20-Run Fresh Reliability & Postmortem** ([`reports/reliability.json`](reports/reliability.json)) | `VERIFIED_LIVE` | **`20/20`** sequential fresh `scratch` VMs succeeded (`P50=13.2500s`, `P90=19.8044s`, `P50 boot=5.5776s`, `cleanup_success_rate: 1.0`, batch deduction `$0.000558333... USD`) |
| **10-Step Workflow & Step-7 Recovery** ([`reports/failure_policy.json`](reports/failure_policy.json)) | `VERIFIED_LIVE (rollback) / OFFLINE_ONLY (resume, fresh)` | Live `cmp_2579c34ad20d` (`sbx-failstep07ro55033cf2`) passed Steps 1–10 with injected Step-7 fault, Step-6 restore + fallback patch, deletion verified (`$0.000087500000000000000000000 USD`), and live 9-utility POSIX probe; historical `cmp_44b977d445af` & `cmp_c924a0e55a39` archived verbatim; `resume`/`fresh` tested offline |
| **Single Live Smoke Test** ([`reports/live_smoke_test.json`](reports/live_smoke_test.json)) | `VERIFIED_LIVE` | Computer `cmp_ec08d76023b7` (`scratch`), `boot_to_ready_s: 7.3914s`, `wall_clock_s: 11.5829s`, `uname -a` & `/etc/os-release` exit `0`, `deletion_verified: true`, provider deduction `$0.000020833... USD` |
| **Stage 1 Live Containment** ([`reports/containment.json`](reports/containment.json)) | `VERIFIED_LIVE` | Computer `cmp_113b27694c54` (`scratch`), `wall_clock_s: 14.8953s`, `simulated_destructive_command` vetoed pre-dispatch (`sbx-intercept151275`), guest write succeeded (`sbx-guestiso151275`), host canary SHA-256 unchanged, `deletion_verified_via_provider_api: true`, exact provider deduction `$0.000008333... USD`, `8/8` checks `PASSED` |
| **Command Audit Log** ([`logs/commands.jsonl`](logs/commands.jsonl)) | `VERIFIED_LIVE` | **`2,108`** valid JSONL entries (`0` schema errors), including Stage 1 live `block` & `allow`, 20-run live reliability, and all three live Step-7 runs (`cmp_44b977d445af`, `cmp_c924a0e55a39`, `cmp_2579c34ad20d`) |
| **Docker Compose + PostgreSQL 16 Runtime** | `VERIFIED_LIVE` *(Local Stack, `SANDBOX_MODE=mock`)* | `celesto-ledger` (`5434:5432`, `healthy`) and `celesto-api` (`8081:8080`, `healthy`) verified locally: `/health`, `/ready`, `/api/runs`, `demo/run_demo.py`, `demo/demo.ps1`, and PostgreSQL persistence across `docker compose restart api` |
| **Control Plane Offline Suite & Schemas** | `VERIFIED_OFFLINE` | **`82 passed, 4 deselected`** offline `pytest` tests + `compileall` + `docker compose config -q` + `git diff --check` |
| **5-Sandbox Concurrency** ([`reports/concurrency.json`](reports/concurrency.json)) | `MOCK_ONLY` | Verified `5/5` in `mock_simulation` (`cleanup_success_rate: 1.0`) + worker failure isolation tests; live 5-VM run intentionally omitted to preserve trial credits |
| **Demo Walkthrough Link** | `EXTERNAL_PORTAL` | Genuine walkthrough hosted externally on YouTube and supplied on the Partnr submission portal (binary videos excluded from Git) |

---

## 8. Security Considerations & Limitations

- **What Stage 1 Canary Proves vs. Does Not Prove**: An unchanged host canary (`data/canary_host_probe.txt`) confirms only that the monitored host file stayed unmodified during guest execution; it does **not** prove full hypervisor CVE immunity or exhaustively test all escape vectors. `rm -rf /` is intentionally tested via the harmless policy marker `simulated_destructive_command` (`dispatched_to_guest: false`).
- **Billing & Spending Controls**: Live evaluation scripts require `--confirm-live` (and `ALLOW_PAID_RUNS=1` / `confirm_live` for 20-run reliability) plus strict `trial_credit_remaining_usd > 0` preflight checks. Missing billing fields fail explicitly and are recorded as `"unavailable"` rather than inferred. Do not assume Auto top-up `Off` creates a hard provider cap across all billing modes.
- **Credential Hygiene**: Keep `CELESTO_API_KEY` solely in local environment variables (`.env` is gitignored); never commit or log keys. Revoke and rotate any tokens pasted during terminal/chat troubleshooting.

---

## 9. Installation, Configuration & Docker Compose Setup

### Prerequisites
- Python `3.12+` (`pip install -r requirements.txt`)
- Docker Desktop + Docker Compose v2 (for PostgreSQL 16 + API container stack)

### Environment Configuration
Copy [`.env.example`](.env.example) to `.env` (leave secrets out of Git):
```powershell
Copy-Item .env.example .env
```
Key variables: `CELESTO_PROVIDER=cloud`, `CELESTO_BASE_URL=https://api.celesto.ai`, `CELESTO_TEMPLATE_ID=scratch`, `SANDBOX_MODE=mock` (default offline mode), `DATABASE_URL=postgresql://ledger:ledger@ledger:5432/ledger`, `API_PORT=8080` (override to e.g. `8081` in `.env` if host `8080` is occupied), `POSTGRES_PORT=5432` (override to e.g. `5434` in `.env` if host `5432` is occupied), `MAX_CONCURRENT_RUNS=4`, `RUN_TIMEOUT_SECONDS=30`.

### Option A: Docker Compose Control Plane (PostgreSQL 16 + API on Port 8080 by Default)
```powershell
docker compose up --build
```
- `ledger`: `postgres:16-alpine` on host port `${POSTGRES_PORT:-5432}` → container port `5432`, auto-seeded with `sbx-seeddemo1` via [`seeds/01_runs.sql`](seeds/01_runs.sql).
- `api`: FastAPI service on host port `${API_PORT:-8080}` → container port `8080` with `http://localhost:8080/health` healthcheck. *(On this Windows host, local `.env` overrides `API_PORT=8081` and `POSTGRES_PORT=5434` to avoid existing host port allocations.)*

### Option B: Local Uvicorn Development (Mock Mode)
```powershell
$env:SANDBOX_MODE = "mock"
python -m uvicorn api.main:app --host 0.0.0.0 --port 8080
```

---

## 10. Testing, Reproducibility & Demo Instructions

### Offline Verification Suite (Zero Cloud Calls, `tmp_path` Isolated)
```powershell
python -m compileall -q api agent scripts tests demo
python -m pytest -v -m "not integration"
docker compose config -q
git diff --check
```

### Demo Walkthrough
- Automated Python API demo (live HTTP or standalone `TestClient`; auto-reads `.env` `API_PORT` or defaults to `8080`): `python demo/run_demo.py`
- PowerShell end-to-end walkthrough (auto-reads `.env` `API_PORT` or accepts `-BaseUrl`): `.\demo\demo.ps1`
- Complete recording checklist for producing `demo/walkthrough.mp4` (`<= 3` minutes): see [`demo/README.md`](demo/README.md).

### Authorized Live Celesto Evaluation Commands (Do Not Run Without Approval)
When `CELESTO_API_KEY` is configured and live spending is explicitly approved:
```powershell
$env:CELESTO_PROVIDER = "cloud"
$env:CELESTO_TEMPLATE_ID = "scratch"
# Stage 2: Step-7 Recovery (1 VM for rollback/resume, 2 sequential for fresh)
python scripts/run_failure_policy.py --mode celesto --policy rollback --confirm-live
# Stage 3: Five-way Concurrency (5 VMs)
python scripts/run_concurrency_test.py --mode celesto --concurrency 5 --confirm-live
# Stage 4: Twenty-Run Fresh Reliability (20 sequential VMs)
python scripts/run_reliability_eval.py --mode celesto --run-count 20 --confirm-live
```

---

## 11. Reports Index

- [`reports/problem.json`](reports/problem.json) & [`reports/problem.md`](reports/problem.md) — Security problem statement & architecture
- [`reports/capabilities.json`](reports/capabilities.json) & [`reports/capabilities.md`](reports/capabilities.md) — API endpoints, validation rules & sandbox modes
- [`reports/lifecycle.json`](reports/lifecycle.json) & [`reports/lifecycle.md`](reports/lifecycle.md) — Lifecycle state machine, cleanup & crash recovery
- [`reports/containment.json`](reports/containment.json) & [`reports/containment.md`](reports/containment.md) — **VERIFIED LIVE** Stage 1 containment evidence (`cmp_113b27694c54`)
- [`reports/live_smoke_test.json`](reports/live_smoke_test.json) — **VERIFIED LIVE** baseline smoke test (`cmp_ec08d76023b7`)
- [`reports/failure_policy.json`](reports/failure_policy.json), [`reports/failure_trace.jsonl`](reports/failure_trace.jsonl) & [`reports/failure-policy.md`](reports/failure-policy.md) — **VERIFIED LIVE** Step-7 `rollback` 10-step workflow (`cmp_2579c34ad20d`, `sbx-failstep07ro55033cf2`) + preserved historical attempts (`reports/historical_failure_cmp_44b977d445af.*`, `reports/historical_failure_cmp_c924a0e55a39.*`)
- [`reports/concurrency.json`](reports/concurrency.json) & [`reports/concurrency.md`](reports/concurrency.md) — **MOCK_ONLY** 5-sandbox concurrency baseline
- [`reports/reliability.json`](reports/reliability.json) & [`reports/postmortem.md`](reports/postmortem.md) — **VERIFIED LIVE** 20/20 sequential fresh Celesto Cloud reliability evaluation & postmortem
- [`logs/commands.jsonl`](logs/commands.jsonl) — Structured command audit log (`2,108` entries)
- [`reports/remediation_audit.md`](reports/remediation_audit.md) — P0/P1 remediation engineering audit
- [`reports/final_submission_audit.md`](reports/final_submission_audit.md) — Final hackathon submission readiness audit
