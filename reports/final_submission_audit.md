# Celesto Sandbox Evaluation — Final Hackathon Submission-Readiness Audit

**Audit Date:** 2026-12-15
**Audit Mode:** Strict Zero-Spend Offline Evidence Audit (Zero Further Live Cloud Operations)
**Repository:** `https://github.com/KvPradeepthi/celesto-sandbox-evaluation/` (`main` branch)

---

## 1. Final Readiness Verdict

**Verdict:** **`READY_FOR_PUBLICATION_AFTER_GIT_PUSH`** *(pending user authorization for `git commit` and `git push origin main`; demo video hosted externally on YouTube / Partnr portal)*

Core evidence verified end-to-end:
1. **Live Step-7 Rollback Workflow (`cmp_2579c34ad20d`, `sbx-failstep07ro55033cf2`)** ([`reports/failure_policy.json`](../reports/failure_policy.json), [`reports/failure_trace.jsonl`](../reports/failure_trace.jsonl), [`reports/failure-policy.md`](../reports/failure-policy.md)): `overall_status: "PASSED"`. Executed all 10 POSIX steps in a fresh `scratch` Micro VM on Celesto Cloud: Step 3 verified all 9 POSIX utilities (`sh`, `base64`, `printf`, `mkdir`, `cp`, `grep`, `sha256sum`, `tar`, `df`), Step 7 detected the controlled injected fault, `rollback` restored Step-6 `/workspace/backup/pre_remediation_v1` matching `baseline_checksum` (`fd9329eb4bbce88dc9f5ab9a51f5fffb591ccaf0de7e0ff2317a1c321b7930de`), applied the verified fallback remediation patch (`post_rollback_checksum: a565b7b902d1566daa854f8f3fbded4f81215db2ded10a86683bd4631084d4b6`), and continued cleanly through Steps 8–10 (`final_checksum == post_rollback_checksum`, `verified-artifact.tar.gz` SHA-256 `de28bf68b31035431ff177e5ba6e539da5b3d3129def25faa1680a042f76300f`). Cleanup and absence via `GET /v1/computers` passed (`running_count=0`, `retained_count=0`), with exact `Decimal` provider deduction **`$0.000087500000000000000000000` USD**. Both earlier live attempts (`cmp_44b977d445af` / `sbx-failstep07ro338868` and `cmp_c924a0e55a39` / `sbx-failstep07ro4961d4d7`) are preserved verbatim.
2. **20/20 Live Celesto Cloud Reliability** ([`reports/reliability.json`](../reports/reliability.json), [`reports/postmortem.md`](../reports/postmortem.md)): `100.0%` success across 20 sequential fresh `scratch` Micro VMs (`P50=13.2500s`, `P90=19.8044s`, `P50 boot=5.5776s`, `cleanup_success_rate: 1.0`, deduction `$0.000558333... USD`).
3. **Stage 1 Live Containment & Smoke Test** (`cmp_113b27694c54` in [`reports/containment.json`](../reports/containment.json), `cmp_ec08d76023b7` in [`reports/live_smoke_test.json`](../reports/live_smoke_test.json)).
4. **Docker Compose + PostgreSQL 16 Local Runtime** (`SANDBOX_MODE=mock`) and **Partnr JSON/README schemas** verified cleanly (`5`-way concurrency and Step-7 `resume`/`fresh` policies remain explicitly offline/mock only).

---

## 2. Checksum Consistency Audit (`cmp_2579c34ad20d`)

Inspected [`reports/failure_policy.json`](../reports/failure_policy.json), [`reports/failure_trace.jsonl`](../reports/failure_trace.jsonl), and [`agent/workflow.py`](../agent/workflow.py):

- **`baseline_checksum` (`fd9329eb4bbce88dc9f5ab9a51f5fffb591ccaf0de7e0ff2317a1c321b7930de`)**: Computed in Step 2 (`DEPLOY_CANARY_ARTIFACT`, `failure_trace.jsonl` line 2) after writing the vulnerable seed `/workspace/src/app.py` (`DEBUG = True`, `API_KEY = "insecure_plaintext_key_123"`). Backed up at Step 6 into `/workspace/backup/pre_remediation_v1/`.
- **`restored_backup_checksum` == `baseline_checksum`**: Computed in the Step-7 `rollback` handler (`agent/workflow.py` lines 555–577; `failure_trace.jsonl` line 8) right after `cp -rf /workspace/backup/pre_remediation_v1/. /workspace/src/` (`RESTORE_START`), proving exact byte-for-byte restoration of the Step-6 checkpoint.
- **`post_rollback_checksum` (`a565b7b902d1566daa854f8f3fbded4f81215db2ded10a86683bd4631084d4b6`) intentionally differs**: Within the same chained Step-7 recovery command (`agent/workflow.py` lines 559–579; `failure_trace.jsonl` line 8), immediately after `RESTORE_END`, the agent overwrites `/workspace/src/app.py` via `base64 -d` with `remediated_content` (`DEBUG = False`, `os.getenv("APP_API_KEY", ...)`), then hashes `/workspace/src/app.py` (`POST_ROLLBACK_START`). Thus, `baseline_checksum`/`restored_backup_checksum` represent the unpatched seed file, while `post_rollback_checksum` represents the remediated file.
- **`final_checksum` == `post_rollback_checksum`**: Computed in Step 9 (`GENERATE_AUDIT_REPORT`, `failure_trace.jsonl` line 10) after Step 8 (`VERIFY_INTEGRITY`) passes; Steps 8–10 do not mutate `/workspace/src/app.py`, leaving its SHA-256 unchanged.

**Conclusion:** Checksum progression is fully documented, trace-verified, and internally consistent. No unexplained discrepancy exists.

---

## 3. Hackathon Requirements Compliance Matrix

| # | Hackathon Requirement | Status | Supporting File Path(s) | Verification Basis |
|---|---|---|---|---|
| 1 | Docker Compose control plane (defaults `8080:8080` / `5432:5432`, local `.env` `8081` / `5434`) | `VERIFIED` *(Local Runtime)* | `docker-compose.yml`, `Dockerfile`, `api/Dockerfile`, `.env.example` | `docker compose config -q`, `celesto-api` & `celesto-ledger` PostgreSQL 16 verified locally (`SANDBOX_MODE=mock`). |
| 2 | FastAPI service & PostgreSQL 16 run ledger (`sbx-seeddemo1`, state machine, persistence) | `VERIFIED` *(Local Runtime)* | `api/main.py`, `api/ledger.py`, `api/models.py`, `seeds/01_runs.sql` | Verified `/health` (`200`), `/ready` (`200`), `POST /api/runs` (`201`, invalid `400`), `GET /api/runs/{run_id}` (`200`, missing `404`), restart persistence. |
| 3 | Pre-execution SafetyGuard & command audit log (`logs/commands.jsonl`) | `VERIFIED` *(Live + Offline)* | `api/callbacks.py`, `api/audit.py`, `logs/commands.jsonl` | `2,108` valid JSONL entries (`0` schema errors), including Stage 1 live `block`/`allow`, 20 reliability runs, and `cmp_44b977d445af`, `cmp_c924a0e55a39`, and `cmp_2579c34ad20d`. |
| 4 | Celesto sandbox lifecycle (`start` → `run` → `delete` → absence check) | `VERIFIED` *(Live Ephemeral; Persistent Mocked)* | `api/sandbox.py`, `api/provider_helpers.py`, `reports/lifecycle.json` | 25 real Micro cycles (`cmp_ec08d76023b7`, `cmp_113b27694c54`, 20 reliability runs, `cmp_44b977d445af`, `cmp_c924a0e55a39`, `cmp_2579c34ad20d`) verified deletion via `GET /v1/computers`. |
| 5 | Containment experiment & host canary isolation evidence | `VERIFIED_LIVE` | `scripts/run_containment_test.py`, `reports/containment.json`, `reports/containment.md` | `cmp_113b27694c54`: `simulated_destructive_command` vetoed pre-dispatch, guest write succeeded, host canary unchanged, `deletion_verified_via_provider_api: true`, deduction `$0.000008333... USD`, `8/8` checks `PASSED`. |
| 6 | Machine-readable deliverables (`problem.json`, `capabilities.json`, `lifecycle.json`, `tests/test_reports.py`) | `VERIFIED` | `reports/problem.json`, `capabilities.json`, `lifecycle.json`, `tests/test_reports.py` | Valid Partnr & project JSON schemas, timestamps, strict `mock_simulation` vs `live_celesto_cloud` labeling, zero secret exposure. |
| 7 | Ten-step autonomous agent workflow (`agent/workflow.py`) | `VERIFIED_LIVE` | `agent/workflow.py`, `reports/failure_policy.json`, `reports/failure_trace.jsonl` | `cmp_2579c34ad20d` (`sbx-failstep07ro55033cf2`) executed all 10 POSIX steps cleanly inside Celesto `scratch`, verified all 9 POSIX utilities live, and generated valid `audit-report.json` + `verified-artifact.tar.gz`. |
| 8 | Step-7 failure detection & recovery (`rollback`, `resume`, `fresh`) | `VERIFIED_LIVE (rollback) / OFFLINE_ONLY (resume, fresh)` | `scripts/run_failure_policy.py`, `reports/failure_policy.json`, `reports/failure_trace.jsonl`, `reports/historical_failure_cmp_*.json` | Live `cmp_2579c34ad20d` passed Step-7 fault injection + `rollback` + Steps 8–10 (`$0.000087500000000000000000000 USD`, `verified_absent: true`). Preserved `cmp_44b977d445af` & `cmp_c924a0e55a39` archived verbatim. `resume` & `fresh` tested offline. |
| 9 | Five-way concurrent sandbox evaluation (`reports/concurrency.json`) | `MOCK_ONLY` | `scripts/run_concurrency_test.py`, `reports/concurrency.json`, `reports/concurrency.md` | `5/5` `mock_simulation` baseline (`cleanup_success_rate: 1.0`) + worker failure isolation tested offline; live 5-VM run omitted to preserve credits. |
| 10 | Twenty-run fresh reliability evaluation & postmortem | `VERIFIED_LIVE` | `scripts/run_reliability_eval.py`, `reports/reliability.json`, `reports/postmortem.md` | `20/20` sequential fresh Celesto Cloud Micro runs succeeded (`P50=13.2500s`, `P90=19.8044s`, `P50 boot=5.5776s`, `cleanup_success_rate: 1.0`, deduction `$0.000558333... USD`). |
| 11 | Demo video walkthrough | `EXTERNAL_PORTAL` | `demo/README.md`, `demo/demo.ps1`, `demo/run_demo.py` | Genuine demo hosted externally (YouTube) and linked on Partnr submission portal; binary videos excluded from Git. |
| 12 | README headings, architecture, boundaries & reproducibility | `VERIFIED` | `README.md`, `tests/test_reports.py` | Covers setup, architecture, containment boundaries, live & historical failure policies, live vs. mock results, and explicit remaining limits. |

---

## 4. Evidence Segregation & Known Limitations

- **Verified live on Celesto Cloud (`live_celesto_cloud`):**
  - `reports/live_smoke_test.json` (`cmp_ec08d76023b7`, `$0.000020833... USD`)
  - `reports/containment.json` (`cmp_113b27694c54`, `$0.000008333... USD`)
  - `reports/reliability.json` & `reports/postmortem.md` (`20/20` fresh Micro runs, `$0.000558333... USD`)
  - `reports/failure_policy.json` & `reports/failure_trace.jsonl` (`cmp_2579c34ad20d`, `sbx-failstep07ro55033cf2`, `overall_status: "PASSED"`, all 9 POSIX utilities probed live, `$0.000087500000000000000000000 USD`)
  - Preserved verbatim historical live failure/abort archives: `cmp_44b977d445af` (`sbx-failstep07ro338868`, Step 2 missing `python3`, `$0.000045833333333333333333333 USD`) and `cmp_c924a0e55a39` (`sbx-failstep07ro4961d4d7`, Step 4 aborted on strict `retained_count > 0` check, `$0.000033333333333333333333333 USD`)
  - Live audit records within `logs/commands.jsonl` (`2,108` total entries)
- **Verified offline / local simulation only:**
  - Step-7 `resume` and `fresh` recovery policies (`tests/test_workflow.py`, `tests/test_remediation_regressions.py`)
  - Persistent stop/resume lifecycle (`CelestoRunner.verify_persistence` via mocked SDK)
  - Local Docker Compose + PostgreSQL 16 control-plane verification (`SANDBOX_MODE=mock`)
- **Mock-only (`mock_simulation`):**
  - `reports/concurrency.json` (`5/5` bounded asyncio baseline) and legacy Oct 24 mock archive files (`reports/reliability-results.json`, `reports/reliability-eval.md`).
- **Remaining limitations:**
  1. Step-7 fault in `cmp_2579c34ad20d` was deliberately injected at Step 7 via `--policy rollback`.
  2. `resume` and `fresh` policies, `5`-way concurrency, and persistent VM stop/resume are not tested live on Celesto Cloud.
  3. Client `--max-spend-usd 0.01` is a best-effort stopping threshold, not a provider-enforced spending cap; in `cmp_2579c34ad20d`, `usage_by_size.checkpointed_seconds` lagged at `147` (`delta: 0`) during immediate post-run polling while `trial_credit_remaining_usd` updated immediately (`4.999354166666666666666666667` -> `4.999266666666666666666666667`).
  4. No remote production server deployment URL exists; the FastAPI + PostgreSQL control plane runs locally via Docker Compose and the demo video is hosted externally on YouTube.

---

## 5. Offline Verification Results & Repository Hygiene

- `python -m compileall -q api agent scripts tests demo` → exit `0`
- `python -m pytest -v -m "not integration"` → **`82 passed, 4 deselected`** (4 live integration tests deselected)
- `docker compose config -q` → exit `0`
- `git diff --check` → exit `0`
- `.env` remains ignored via `.gitignore`; `.env.example` contains placeholders only; redacted secret scan confirms zero exposed credentials across tracked/untracked workspace files excluding `.env`.

---

## 6. Pending Authorization

- Commit and push local changes (`git commit` / `git push origin main`) only upon explicit user authorization.
