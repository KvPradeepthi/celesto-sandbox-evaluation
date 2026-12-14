# Celesto Sandbox – P0 & P1 Remediation Engineering Audit

**Audit Date:** 2026-12-10  
**Target Repository:** `Celesto Sandboxes` (`main` branch, base commit `fab6d66` + uncommitted remediation changes)  
**Scope:** Offline/Mock P0 & P1 Code Remediation, 5-Sandbox Concurrency Implementation, Regression Suite, and Documentation Alignment

---

## 1. Executive Assessment

**Offline Remediation Verdict:** **PASS (Offline Engineering Verified; Live Cloud & Docker Daemon Verification Pending)**

All P0 and P1 software defects identified in the December 10, 2026 pre-execution audit have been fixed in source code and verified with **54 passing offline unit and regression tests** (0 failures, 4 live integration tests deselected), Python syntax compilation, module import checks, offline demo verification, report JSON schema validation, and command audit log validation across all 2,007 lines.

**Strict Safety Compliance Confirmed:**
- **No live Celesto Cloud computers were launched.**
- **No `--confirm-live` commands were executed.**
- **Zero Celesto Cloud credits were consumed** (existing verified single smoke test evidence in `reports/live_smoke_test.json` remains preserved untouched).

---

## 2. Original P0 & P1 Findings Status

| ID | Finding | Status | Summary of Resolution & Evidence |
|---|---|---|---|
| **P0.1** | `CelestoRunner` computer tracking & partial provisioning leaks | **FIXED AND TESTED** | Added `get_computer()`, `get_computer_id()`, and `get_last_boot_to_ready_s()` to `CelestoRunner`, `MockCelestoRunner`, and `SandboxRunner`. Registered `_active_computers[sandbox_name]` *before* `computer.start()`, cleaning up partial provisions while preserving the original startup error and reporting cleanup errors separately (`api/sandbox.py`). Verified by `test_runner_computer_tracking_and_missing_delete` and `test_partial_provisioning_cleanup_and_dual_error_reporting`. |
| **P0.2** | `delete()` silently swallowed exceptions | **FIXED AND TESTED** | `CelestoRunner.delete()` and `MockCelestoRunner.delete()` now return explicit booleans (`True` on deletion, `False` when no computer is tracked) and raise `SandboxError` on provider deletion failure without removing the tracked handle (`api/sandbox.py`). `verify_persistence()` also specifies `template_id="scratch"` and propagates cleanup failures without masking execution errors. Verified by `test_deletion_exception_propagation_keeps_computer_tracked`. |
| **P0.3** | Containment verification false-positives & ignored billing/API failures | **FIXED AND TESTED** | Rewrote `scripts/run_containment_test.py` and added `api/provider_helpers.py`. Uses `get_computer_id()`, requires HTTP 200 on `/v1/computers` (`list_active_computers` raises `ProviderVerificationError` on non-200 or network errors), tracks `delete_succeeded` separately from `deletion_verified`, validates `billing_post`, and requires all 8 checks to pass (`overall_status: "PASSED"`). Verified by 5 negative/positive regression tests. |
| **P0.4** | VM leaks in `api/main.py` `execute_run()` | **FIXED AND TESTED** | Added `try/finally` sandbox teardown inside `execute_run()` using `asyncio.shield(asyncio.to_thread(runner.delete, sandbox_name))`. Preserves original execution error when cleanup also fails, surfaces cleanup errors in `error`, `metadata`, and logs, and marks `state = "failed"` if cleanup fails on an otherwise succeeded run. Verified by `test_api_cleanup_on_success_failure_timeout_and_task_tracking` and `test_api_cleanup_failure_preserves_original_error_and_surfaces_in_state`. |
| **P1.1** | Orphaned `asyncio.create_task` references in `api/main.py` | **FIXED AND TESTED** | Added strong-reference tracking set `background_tasks` via `_schedule_background_run()` with `add_done_callback(background_tasks.discard)` and clean cancellation in `lifespan` shutdown (`api/main.py`). Verified in `test_api_cleanup_on_success_failure_timeout_and_task_tracking`. |
| **P1.2** | Unclosed SQLite connection contexts & eager Postgres init | **FIXED AND TESTED** | Added `_sqlite_session()` context manager in `api/ledger.py` guaranteeing `commit`/`rollback` and `conn.close()`. Added `eager_init` option + `ensure_initialized()` for PostgreSQL import safety in `api/main.py`. Verified by `test_sqlite_connections_closed_deterministically` (confirms Windows file unlink succeeds immediately after DB operations). |
| **P1.3** | Dockerfiles & `.env.example` gaps | **PARTIALLY FIXED** (`Dockerfile` / `.env.example` **FIXED AND TESTED**; live `docker build` **IMPLEMENTED BUT NOT VERIFIED**) | Added `COPY agent ./agent`, writable `/app/logs` & `/app/reports`, and aligned `api/Dockerfile` on port `8080`. Added `CELESTO_BASE_URL` and `CELESTO_TEMPLATE_ID=scratch` to `.env.example` and wired `RUN_TIMEOUT_SECONDS` in `api/models.py`. `docker compose config -q` passed (`exit 0`), and `test_dockerfiles_include_agent_and_port_8080` passed, **but** live `docker build` / `docker compose up` could not run because the host's Docker Desktop WSL2 backend failed to start (`wsl.exe --terminate docker-desktop: exit status 0xc000026b`). |
| **P1.4** | Reliability eval hardcoded `timeout_count = 0`, wrong pricing, missing deletion/billing API checks | **FIXED AND TESTED** | Updated `scripts/run_reliability_eval.py`: counts real timeouts (`timed_out` flag), enforces `--confirm-live` gate alongside `ALLOW_PAID_RUNS=1`, captures before/after billing deltas via `api/provider_helpers.py`, uses `$0.025/hr` only for separate reference estimates, verifies deletion via `/v1/computers`, and removes inaccurate `running_limit=1..2` claims. Verified by `test_reliability_counts_timeouts_and_computes_billing_delta` & `test_reliability_handles_failed_and_timed_out_runs`. *(Live 20-run execution not run.)* |
| **P1.5** | Step-7 workflow shell-quoting vulnerability, `fresh` sandbox reuse, & missing cleanup | **FIXED AND TESTED** | Added `_b64_write_cmd()` base64 guest file writer in `agent/workflow.py` (eliminating quote/metacharacter injection in Step 2, 4, 7, 8, 9), updated `fresh` policy to delete the old sandbox and provision a genuinely new `sbx-*` sandbox, added `_cleanup_all_sandboxes()` in `finally`, and added `--confirm-live` gate + cleanup to `scripts/run_failure_policy.py`. Verified by `test_fresh_recovery_provisions_distinct_sandbox_and_cleans_both` and `test_safe_b64_json_report_writing_handles_quotes_and_metacharacters`. |
| **P1.6 / Phase 3** | Five-sandbox concurrency implementation & `reports/concurrency.json` | **FIXED AND TESTED** | Created `scripts/run_concurrency_test.py` supporting 5 concurrent sandboxes, `--confirm-live` gate, pre-flight `running_limit` check, per-sandbox `try/finally` cleanup, independent `/v1/computers` deletion verification, and `reports/concurrency.json` generation (`mock_simulation` baseline validated; live 5-VM run not executed). |
| **Phase 4** | Test isolation from repo evidence & live credentials | **FIXED AND TESTED** | Added `tests/conftest.py` stripping `CELESTO_API_KEY` for non-integration tests and redirecting audit logs/reports/canary paths to `tmp_path`. Updated all 4 `@pytest.mark.integration` tests to require `RUN_LIVE_CELESTO_TESTS=1`. Added 16 new regression test functions in `tests/test_remediation_regressions.py`. |
| **Phase 6** | Stale Oct 24 documentation & broken demo/seed scripts | **FIXED AND TESTED** | Updated `README.md`, `demo/README.md`, `demo/run_demo.py`, `demo/demo.ps1`, `scripts/load_seeds.py`, `scripts/run_evaluation.py`, and `reports/{problem,capabilities,lifecycle,failure-policy,concurrency}.md` to align with PostgreSQL 16, `/api/runs`, port `8080`, `execution_target`, and cleanup verification. Verified `demo/run_demo.py` standalone mode end-to-end (`exit 0`). |

---

## 3. Files Created and Modified

- **New Files:**
  - `api/provider_helpers.py` — Shared strict Celesto billing & `/v1/computers` verification helpers (`query_usage_overview`, `list_active_computers`, `verify_computer_absent`, `compute_billing_delta`).
  - `scripts/run_concurrency_test.py` — 5-sandbox concurrent evaluation harness with `--confirm-live` safety gate.
  - `reports/concurrency.json` — Offline mock baseline generated from `python scripts/run_concurrency_test.py --mode mock` (`execution_mode: "mock_simulation"`).
  - `tests/conftest.py` — Automatic credential stripping & `tmp_path` isolation for all offline tests.
  - `tests/test_remediation_regressions.py` — 16 targeted offline regression tests covering P0/P1 & concurrency requirements.
  - `reports/remediation_audit.md` — This engineering remediation audit report.
- **Modified Source & Config Files:**
  - `api/sandbox.py`, `api/callbacks.py`, `api/ledger.py`, `api/models.py`, `api/main.py`
  - `agent/workflow.py`
  - `scripts/run_containment_test.py`, `scripts/run_reliability_eval.py`, `scripts/run_failure_policy.py`, `scripts/load_seeds.py`, `scripts/run_evaluation.py`
  - `demo/run_demo.py`, `demo/demo.ps1`, `demo/README.md`
  - `Dockerfile`, `api/Dockerfile`, `.env.example`, `README.md`
  - `reports/problem.md`, `reports/capabilities.md`, `reports/lifecycle.md`, `reports/failure-policy.md`, `reports/concurrency.md`, `reports/containment.md`
  - `tests/test_api.py`, `tests/test_capabilities.py`, `tests/test_evaluations.py`, `tests/test_workflow.py`

---

## 4. Verification & Test Execution Results

| Check | Command | Outcome | Notes |
|---|---|---|---|
| **Syntax Compilation** | `python -m compileall -q api agent scripts tests demo` | **PASSED** (`exit 0`) | Zero syntax errors across all packages |
| **Module Imports** | `python -c "import api.main, ..."` | **PASSED** (`IMPORTS_OK`) | Clean import without DB or cloud creds |
| **Offline Unit & Regression Suite** | `python -m pytest -v -m "not integration"` | **54 passed, 4 deselected** (`11.95s`) | 100% isolated in `tmp_path`; repo evidence untouched |
| **Standalone API Demo** | `python demo/run_demo.py --url http://127.0.0.1:19999` | **PASSED** (`exit 0`) | Verified `/health`, `/ready`, `/api/runs` 201/400, idempotency, fail-explicit `exit 42`, cleanup metadata |
| **5-Sandbox Concurrency (Mock)** | `python scripts/run_concurrency_test.py --mode mock` | **PASSED** (`5/5 succeeded`) | Output saved to `reports/concurrency.json` (`mock_simulation`) |
| **Audit Log & Report Schemas** | Python schema validator | **PASSED** | `logs/commands.jsonl` valid (`2,007` entries); all `reports/*.json` schemas valid |
| **Docker Compose Config** | `docker compose config -q` | **PASSED** (`exit 0`) | Compose YAML & service dependencies valid |
| **Docker Image Build** | `docker build -t celesto-api-verify .` | **NOT VERIFIED (`exit 1`)** | Local Docker Desktop WSL2 engine failed to start (`wsl.exe ... 0xc000026b`) |

---

## 5. Remaining Unresolved Issues & Post-Audit Updates

> **Update (2026-12-13)**: Stage 1 live Celesto Cloud containment passed (`reports/containment.json`, `cmp_113b27694c54`, `8/8` checks `PASSED`, exact provider deduction `$0.000008333... USD`), missing report files (`reports/problem.json`, `reports/capabilities.json`, `reports/lifecycle.json`) and `tests/test_reports.py` were created, Stage 2 `scripts/run_failure_policy.py` was hardened offline with billing preflight & deletion verification, and `reports/final_submission_audit.md` contains the current submission compliance matrix.

1. **Docker Desktop Daemon Startup on Host (`IMPLEMENTED_NOT_EXECUTED`)**:
   - Docker Desktop failed to start its WSL2 distribution on this host (`wsl.exe --terminate docker-desktop: exit status 0xc000026b`). Consequently, `docker build` and `docker compose up --build` (live PostgreSQL 16 + API container healthchecks) have not been executed locally and should be verified after restarting WSL2/Docker Desktop.
2. **Remaining Live Celesto Cloud Stages Pending Authorization**:
   - `reports/reliability.json`, `reports/postmortem.md`, `reports/concurrency.json`, `reports/failure_policy.json`, and `reports/failure_trace.jsonl` remain explicit mock-mode baseline records (`mock_simulation`). Only `reports/live_smoke_test.json` (`cmp_ec08d76023b7`) and `reports/containment.json` (`cmp_113b27694c54`) contain live cloud execution evidence.
3. **Genuine Demo Video & `live_demo_url`**:
   - Legacy `demo/demo_recording.mp4` and `demo/demo_recording.html` are Oct 24 synthetic mock recordings; `demo/walkthrough.mp4` and `live_demo_url` remain `PENDING_GENUINE_RECORDING_AND_HOSTING` until a real screen/terminal recording of live `/api/runs` + PostgreSQL + Celesto evidence is recorded and hosted.

---

## 6. Security Implications

- Pre-execution `SafetyGuard` veto + `logs/commands.jsonl` auditing ensures disallowed commands are rejected prior to SDK dispatch (`dispatched_to_guest: false`).
- `CelestoRunner` no longer masks provisioning or deletion exceptions, closing the silent-VM-leak and false-positive cleanup gaps that could cause runaway cloud billing or mask stuck instances.
- Step-9 guest JSON report writing uses base64 encoding rather than single-quoted shell interpolation, eliminating guest shell injection on arbitrary error/finding strings.
- All offline test fixtures strip `CELESTO_API_KEY` and redirect artifacts to `tmp_path`, preventing accidental credential usage or overwriting of live evidence.

---

## 7. Confirmation & Live Authorization Status

- **Live Celesto Cloud Computers Launched During Remediation:** `0`
- **Celesto Cloud Credits Consumed During Remediation:** `$0.000000 USD` (Balance preserved at `~$4.999979 USD`)
- **Authorization Status for Future Live Testing:** **READY FOR STAGE-BY-STAGE LIVE AUTHORIZATION** (after optional Docker Desktop restart for container check).

Recommended sequential live execution commands once explicitly approved by the user:
1. Stage 1 (Containment — 1 Micro VM): `python scripts/run_containment_test.py --mode celesto --confirm-live`
2. Stage 2 (Agent Workflow + Step-7 Recovery — 1–2 Micro VMs): `python scripts/run_failure_policy.py --mode celesto --policy rollback --confirm-live`
3. Stage 3 (5-Sandbox Concurrency — 5 Micro VMs): `python scripts/run_concurrency_test.py --mode celesto --concurrency 5 --confirm-live`
4. Stage 4 (20-Run Fresh Reliability — 20 sequential Micro VMs): `python scripts/run_reliability_eval.py --mode celesto --run-count 20 --confirm-live`
