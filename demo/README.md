# Celesto Sandbox Control Plane — Demo & Walkthrough Recording Guide

Required deliverable path: **`demo/walkthrough.mp4`** (`<= 3` minutes).

**Current status**: Reproducible demo scripts (`demo/demo.ps1`, `demo/run_demo.py`) are ready below; no video binary files are committed to this repository (legacy October 24 synthetic playback files were removed).

---

## 1. Runnable Local Demo Scripts (Strictly `SANDBOX_MODE=mock`, Zero Cloud Spend)

Verify the running stack (`celesto-api` on `http://localhost:8081`, `celesto-ledger` PostgreSQL 16 on `5434:5432`) with either script:

### Option A: PowerShell 10-Step Walkthrough (`demo/demo.ps1`)
```powershell
.\demo\demo.ps1 -BaseUrl http://localhost:8081 -SkipWorkflow
# Remove -SkipWorkflow when recording live mock workflow & recovery trace generation:
.\demo\demo.ps1 -BaseUrl http://localhost:8081
```
`demo/demo.ps1` pins `$env:SANDBOX_MODE = "mock"`, `$env:CELESTO_PROVIDER = "mock"`, and `$env:ALLOW_PAID_RUNS = "0"` so Celesto Cloud cannot be invoked accidentally.

### Option B: Standalone Python API Demo (`demo/run_demo.py`)
Targets `http://localhost:8081` when running (or falls back to isolated SQLite `TestClient`):
```powershell
python demo/run_demo.py --url http://localhost:8081
```

### Legacy Recording Helper Note
- `scripts/record_demo_video.py` is retained only as an unexecuted helper from the older October 24 prototype; the legacy `demo_recording.mp4` and `demo_recording.html` outputs were removed from `demo/` so the repository contains source code, configs, reports, and runnable demo scripts only.

---

## 2. Genuine Walkthrough Recording Procedure (`demo/walkthrough.mp4`, <= 3 Minutes)

Automated CLI capture tools (`ffmpeg`, `obs64`) are not installed on this workstation. Record the actual desktop and live terminal session manually using **Windows Snipping Tool (Video mode)** (`Win + Shift + S` → Video) or **Xbox Game Bar** (`Win + Alt + R`).

Pre-check: confirm both Compose containers are running (`docker compose ps -a` shows `celesto-api` `healthy` on `0.0.0.0:8081->8080/tcp` and `celesto-ledger` `healthy` on `0.0.0.0:5434->5432/tcp`).

| Timestamp | Segment | Exact Commands & On-Screen Actions |
|---|---|---|
| **0:00–0:20** | Project Introduction & Architecture | Show repository root and `README.md` architecture diagram: FastAPI control plane (`8081:8080`) + PostgreSQL 16 ledger (`ledger:5432` internal / `5434` host) + SafetyGuard + `CelestoRunner` / `MockCelestoRunner`. |
| **0:20–0:50** | Docker Compose Services & Health Checks | Run `docker compose ps -a`, `docker compose exec -T ledger pg_isready -U ledger -d ledger`, `Invoke-RestMethod http://localhost:8081/health`, and `Invoke-RestMethod http://localhost:8081/ready` showing HTTP `200 {"status":"ok"}`. |
| **0:50–1:25** | Create & Retrieve an Agent Run | Run `python demo/run_demo.py --url http://localhost:8081` (or `POST /api/runs`), showing HTTP `201 Created`, invalid `execution_target` → `400`, missing ID → `404`, idempotency, `exit 42` fail-explicit handling, and `GET /api/runs/{run_id}`. |
| **1:25–1:55** | PostgreSQL Persistence & Run History | Run `docker compose restart api`, wait for healthy status, query `Invoke-RestMethod http://localhost:8081/api/runs`, and run `docker compose exec -T ledger psql -U ledger -d ledger -c "SELECT run_id, sandbox_name, state FROM runs ORDER BY created_at;"` proving durability across API restarts. |
| **1:55–2:25** | Failure Handling & Containment Evidence | Run `python scripts/run_failure_policy.py --mode mock --policy rollback` (`MOCK_SIMULATION`), tail `logs/commands.jsonl` (`sbx-intercept151275` `block` + `sbx-guestiso151275` `allow`), and show preserved historical live Stage 1 evidence in `reports/containment.json` (`cmp_113b27694c54`, `8/8` checks `PASSED`, canary SHA-256 unchanged, `$0.00000833... USD`). |
| **2:25–2:50** | Evaluation Reports & Limitations | Show `reports/problem.json`, `capabilities.json`, `lifecycle.json`, `concurrency.json` (`mock_simulation`), `reliability.json` (`mock_simulation`), and `reports/postmortem.md`; state explicitly which runs are **Locally verified**, **Historical live evidence**, **Mock-only**, and **Outstanding**. |

Stop recording (`<= 3:00`), save as **`demo/walkthrough.mp4`**, verify audio/video playback, host the file, and update `live_demo_url` in `README.md`.

---

## 3. Pre-Capture & Submission Checklist

- [ ] `docker compose ps` shows `celesto-api` healthy (`0.0.0.0:8081->8080/tcp`) and `celesto-ledger` healthy (`0.0.0.0:5434->5432/tcp`)
- [ ] `$env:SANDBOX_MODE = "mock"` confirmed so no Celesto Cloud credits are consumed during the API demo
- [ ] Terminal window font size legible (`14–16pt`), no secrets or API keys visible in environment output
- [ ] All 6 timestamped segments (`0:00–2:50`, under `3:00` total) recorded cleanly from real terminal/Docker/psql output
- [ ] Both `demo/run_demo.py` and `docker compose restart api` + `psql` durability checks shown cleanly
- [ ] Historical `reports/containment.json` (`cmp_113b27694c54`) & `reports/live_smoke_test.json` (`cmp_ec08d76023b7`) clearly distinguished from mock simulations
- [ ] Saved genuinely to `demo/walkthrough.mp4`, verified video playback start-to-end (`<= 180` seconds), hosted publicly, and `live_demo_url` updated in `README.md`
