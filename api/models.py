import os
import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

RunState = Literal[
    "created",
    "ready",
    "running",
    "succeeded",
    "failed",
    "timed_out",
    "deleted",
]


def _default_timeout_seconds() -> int:
    try:
        val = int(os.getenv("RUN_TIMEOUT_SECONDS", "30"))
        return min(max(val, 1), 300)
    except ValueError:
        return 30


class HealthResponse(BaseModel):
    """Health check response conforming strictly to {"status":"ok"} contract."""

    status: Literal["ok"] = "ok"


class RunCreateRequest(BaseModel):
    """Run creation request conforming to Partnr /api/runs contract."""

    run_id: str = Field(min_length=1, max_length=128)
    sandbox_name: str = Field(min_length=12, max_length=128)
    problem_id: str = Field(min_length=1, max_length=128)
    state: Literal["created", "ready", "running", "succeeded", "failed", "deleted"] = "created"
    execution_target: str = Field(default="celesto_sandbox")

    # Optional execution parameters
    command: str | None = Field(default=None, max_length=4000)
    timeout_seconds: int = Field(default_factory=_default_timeout_seconds, ge=1, le=300)
    network: Literal["disabled", "restricted"] = "disabled"
    idempotency_key: str | None = Field(default=None, max_length=128)
    metadata: dict[str, Any] | None = None

    @field_validator("sandbox_name")
    @classmethod
    def validate_sandbox_name(cls, value: str) -> str:
        if not re.match(r"^sbx-[a-z0-9]{8,}$", value):
            raise ValueError(
                "sandbox_name must start with 'sbx-' followed by at least 8 lowercase alphanumeric characters (^sbx-[a-z0-9]{8,}$)"
            )
        return value

    @field_validator("execution_target")
    @classmethod
    def validate_execution_target(cls, value: str) -> str:
        if value != "celesto_sandbox":
            raise ValueError("execution_target must be exactly 'celesto_sandbox'")
        return value


class RunResponse(BaseModel):
    """Run ledger record response conforming to Partnr contract."""

    run_id: str
    sandbox_name: str
    problem_id: str
    state: str
    execution_target: str
    command: str | None = None
    output: str | None = None
    error: str | None = None
    metadata: dict[str, Any] | None = None
    created_at: str | datetime
    completed_at: str | datetime | None = None
    idempotency_key: str | None = None


# Legacy request model for backwards compatibility with existing benchmark scripts
class LegacyRunRequest(BaseModel):
    command: str = Field(min_length=1, max_length=4000)
    timeout_seconds: int = Field(default=30, ge=1, le=300)
    network: Literal["disabled", "restricted"] = "disabled"
    idempotency_key: str | None = Field(default=None, max_length=128)

    @field_validator("command")
    @classmethod
    def validate_command_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("command cannot be empty or whitespace only")
        return value
