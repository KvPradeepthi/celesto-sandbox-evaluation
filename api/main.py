import asyncio
import logging
import os
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from .ledger import RunLedger
from .models import (
    HealthResponse,
    LegacyRunRequest,
    RunCreateRequest,
    RunResponse,
)
from .sandbox import SandboxError, create_runner

logger = logging.getLogger("celesto")

DATABASE_URL = (
    os.getenv("DATABASE_URL")
    or os.getenv("DATABASE_PATH", "sqlite:///data/runs.db")
)
SANDBOX_MODE = os.getenv("SANDBOX_MODE", "mock")
MAX_CONCURRENT_RUNS = int(os.getenv("MAX_CONCURRENT_RUNS", "4"))

ledger = RunLedger(DATABASE_URL)
runner = create_runner(SANDBOX_MODE)
semaphore = asyncio.Semaphore(MAX_CONCURRENT_RUNS)


@asynccontextmanager
async def lifespan(_: FastAPI):
    # Recover any uncompleted runs from prior crashed instances
    try:
        recovered = ledger.recover_pending_runs()
        if recovered:
            logger.info("Recovered %d pending runs on startup", recovered)
    except Exception as exc:
        logger.warning("Could not run recovery on startup: %s", exc)
    yield


app = FastAPI(
    title="Celesto Sandbox Control Plane",
    description="Partnr-compliant run-ledger API and control plane for Celesto sandboxes",
    version="2.0.0",
    lifespan=lifespan,
)


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    """Map schema validation errors to HTTP 400 as strictly required by Partnr contract."""
    first_error = exc.errors()[0] if exc.errors() else {}
    msg = str(first_error.get("msg", "Validation error"))
    loc = " -> ".join(str(l) for l in first_error.get("loc", []))
    
    # Sanitize errors list to guarantee pure JSON serializability
    sanitized_errors = []
    for err in exc.errors():
        sanitized_errors.append({
            "type": err.get("type"),
            "loc": err.get("loc"),
            "msg": str(err.get("msg")),
        })

    return JSONResponse(
        status_code=status.HTTP_400_BAD_REQUEST,
        content={
            "detail": f"{loc}: {msg}" if loc else msg,
            "errors": sanitized_errors,
        },
    )


def format_response(run: dict) -> RunResponse:
    return RunResponse(
        run_id=run["run_id"],
        sandbox_name=run["sandbox_name"],
        problem_id=run["problem_id"],
        state=run["state"],
        execution_target=run["execution_target"],
        command=run.get("command"),
        output=run.get("output"),
        error=run.get("error"),
        created_at=run["created_at"],
        completed_at=run.get("completed_at"),
        idempotency_key=run.get("idempotency_key"),
    )


# ==========================================
# Health and Readiness Probes
# ==========================================


@app.get("/health", response_model=HealthResponse)
async def health():
    """Liveness probe. Must return exactly {"status": "ok"} when healthy."""
    if not ledger.ready():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ledger unavailable",
        )
    return {"status": "ok"}


@app.get("/ready", response_model=HealthResponse)
async def ready():
    """Readiness probe. Must return exactly {"status": "ok"} when ready."""
    if not ledger.ready():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="ledger not ready",
        )
    return {"status": "ok"}


# ==========================================
# Partnr Official API Contracts (/api/runs)
# ==========================================


@app.get("/api/runs", response_model=list[RunResponse])
async def list_api_runs(
    limit: int = Query(default=50, ge=1, le=100),
    state: str | None = Query(default=None),
) -> list[RunResponse]:
    """Return all ledger runs. A fresh startup includes 'sbx-seeddemo1'."""
    return [format_response(run) for run in ledger.list(limit=limit, state=state)]


@app.post(
    "/api/runs",
    response_model=RunResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_api_run(request: RunCreateRequest) -> RunResponse:
    """Submit a new sandboxed run record.

    Validates execution_target == 'celesto_sandbox' and sandbox_name regex.
    Returns HTTP 201 Created on success; HTTP 400 on validation failure.
    """
    # Check idempotency if key provided
    if request.idempotency_key:
        existing = ledger.get_by_idempotency_key(request.idempotency_key)
        if existing:
            return format_response(existing)

    # Check if run_id already exists (idempotent submission)
    try:
        existing_run = ledger.get(request.run_id)
        return format_response(existing_run)
    except KeyError:
        pass

    metadata = {
        **(request.metadata or {}),
        "network": request.network,
        "timeout_seconds": request.timeout_seconds,
    }

    run = ledger.create(
        run_id=request.run_id,
        sandbox_name=request.sandbox_name,
        problem_id=request.problem_id,
        state=request.state,
        execution_target=request.execution_target,
        command=request.command,
        metadata=metadata,
        idempotency_key=request.idempotency_key,
    )

    # If a command is attached and state is created/ready, launch asynchronous execution
    if request.command and request.state in ("created", "ready"):
        asyncio.create_task(
            execute_run(
                run_id=request.run_id,
                command=request.command,
                timeout_seconds=request.timeout_seconds,
                network=request.network,
            )
        )

    return format_response(run)


@app.get("/api/runs/{run_id}", response_model=RunResponse)
async def get_api_run(run_id: str) -> RunResponse:
    """Retrieve detailed run metadata and status."""
    try:
        return format_response(ledger.get(run_id))
    except KeyError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="run not found"
        ) from exc


# ==========================================
# Legacy Aliases (/runs) for Backwards Compatibility
# ==========================================


@app.get("/runs", response_model=list[RunResponse])
async def list_legacy_runs(
    limit: int = Query(default=50, ge=1, le=100),
    status: str | None = Query(default=None),
) -> list[RunResponse]:
    return [format_response(run) for run in ledger.list(limit=limit, state=status)]


@app.post(
    "/runs",
    response_model=RunResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def create_legacy_run(request: LegacyRunRequest) -> RunResponse:
    """Backwards-compatible endpoint for existing test harness and benchmarks."""
    if request.idempotency_key:
        existing = ledger.get_by_idempotency_key(request.idempotency_key)
        if existing:
            return format_response(existing)

    run_id = str(uuid.uuid4())
    sandbox_name = f"sbx-{uuid.uuid4().hex[:12]}"
    problem_id = "default-task"

    metadata = {
        "network": request.network,
        "timeout_seconds": request.timeout_seconds,
    }

    run = ledger.create(
        run_id=run_id,
        sandbox_name=sandbox_name,
        problem_id=problem_id,
        state="created",
        execution_target="celesto_sandbox",
        command=request.command,
        metadata=metadata,
        idempotency_key=request.idempotency_key,
    )

    asyncio.create_task(
        execute_run(
            run_id=run_id,
            command=request.command,
            timeout_seconds=request.timeout_seconds,
            network=request.network,
        )
    )
    return format_response(run)


@app.get("/runs/{run_id}", response_model=RunResponse)
async def get_legacy_run(run_id: str) -> RunResponse:
    return await get_api_run(run_id)


# ==========================================
# Background Execution Worker
# ==========================================


async def execute_run(
    run_id: str, command: str, timeout_seconds: int, network: str
) -> None:
    async with semaphore:
        try:
            ledger.update(run_id, "running")
        except Exception:
            return

        try:
            result = await asyncio.wait_for(
                runner.run(command, timeout_seconds, network),
                timeout=timeout_seconds,
            )
        except asyncio.TimeoutError:
            ledger.update(
                run_id,
                "timed_out",
                error="execution exceeded timeout policy",
                completed=True,
            )
        except SandboxError as exc:
            ledger.update(run_id, "failed", error=str(exc), completed=True)
        except asyncio.CancelledError:
            ledger.update(run_id, "failed", error="execution cancelled", completed=True)
            raise
        except Exception as exc:
            ledger.update(
                run_id,
                "failed",
                error=f"unexpected sandbox failure: {exc}",
                completed=True,
            )
        else:
            ledger.update(run_id, "succeeded", output=result.output, completed=True)
