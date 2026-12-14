# Problem Statement: Secure AI Agent Command Execution & Auditable Sandboxing

## 1. The Challenge of Unconstrained Agent Execution

Autonomous AI agents generate and execute shell commands to install dependencies, inspect repositories, run tests, and manipulate files. Running untrusted commands directly on host systems exposes critical risks:

1. **Host Compromise & Credential Exposure**: Commands can read `~/.aws`, `~/.ssh`, or host environment variables (`CELESTO_API_KEY`, database passwords).
2. **Destructive Operations**: Accidental or hallucinated destructive commands can corrupt host filesystems or exhaust compute resources.
3. **Container Breakout Risks**: Traditional containers share the host Linux kernel.
4. **Auditability Gaps**: Ephemeral script execution without a durable ledger or command audit trail leaves no verifiable record of what commands were attempted, vetoed, or executed.

---

## 2. Architectural Solution: The Celesto Control Plane

This project implements an auditable **FastAPI Control Plane** (port `8080`) backed by **Celesto microVM sandboxes** and a **PostgreSQL 16 run ledger** (`docker-compose.yml`).

### Key Architectural Pillars

- **Hardware-Isolated MicroVM Execution**: When `SANDBOX_MODE=celesto`, commands run inside Celesto Cloud or KVM microVMs via `CelestoRunner` (`api/sandbox.py`, defaulting to Micro `template_id="scratch"`), isolated from host memory and filesystems.
- **Pre-Execution SafetyGuard & Audit Trail**: `SafetyGuard` (`api/callbacks.py`) inspects every command prior to dispatch, vetoes prohibited commands (`CommandBlockedError`), and logs both `allow` and `block` entries to `logs/commands.jsonl`.
- **PostgreSQL 16 Run Ledger (`api/ledger.py`)**: Persists `run_id`, `sandbox_name`, `problem_id`, `state`, `execution_target`, command outputs, errors, and cleanup metadata using `psycopg` 3 parameterized queries (with isolated SQLite solely for offline tests).
- **Guaranteed Cleanup & Verification**: Ephemeral sandboxes are deleted in `try/finally` blocks inside API workers and evaluation harnesses, with explicit error propagation and independent provider `/v1/computers` verification.
- **Fail-Explicit Recovery & Concurrency Controls**: Asynchronous semaphore throttling (`MAX_CONCURRENT_RUNS`), idempotency keys, startup crash recovery, and Step-7 autonomous agent recovery policies (`rollback`, `resume`, `fresh`).
