import json
import logging
import os
import re
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("celesto.ledger")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def serialize_timestamp(val: Any) -> str | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val.isoformat()
    return str(val)


class RunLedger:
    """Run ledger adapter supporting PostgreSQL (production) and SQLite (lightweight testing).

    PostgreSQL is the primary production ledger, using psycopg 3 and parameterized queries.
    SQLite is only used when DATABASE_URL explicitly specifies SQLite or a local file path.
    """

    def __init__(self, db_url_or_path: str | None = None, eager_init: bool = True) -> None:
        raw_url = (
            db_url_or_path
            or os.getenv("DATABASE_URL")
            or os.getenv("DATABASE_PATH", "sqlite:///data/runs.db")
        )
        self.raw_url = raw_url
        self._initialized = False

        if raw_url.startswith("postgresql://") or raw_url.startswith("postgres://"):
            self.backend = "postgres"
            self.db_url = raw_url
            try:
                import psycopg
                from psycopg.rows import dict_row

                self._psycopg = psycopg
                self._dict_row = dict_row
            except ImportError as exc:
                raise RuntimeError(
                    "psycopg is required for PostgreSQL ledger backend. Run `pip install 'psycopg[binary]'`"
                ) from exc
            if eager_init:
                self._init_postgres()
        else:
            self.backend = "sqlite"
            clean_path = raw_url.removeprefix("sqlite:///")
            clean_path = clean_path.removeprefix("sqlite://")
            self.path = clean_path
            if eager_init:
                self._init_sqlite()

    def ensure_initialized(self) -> None:
        """Initialize schema and seed row lazily if deferred at import time."""
        if self._initialized:
            return
        if self.backend == "postgres":
            self._init_postgres()
        else:
            self._init_sqlite()

    def _sanitized_url(self) -> str:
        if self.backend == "postgres":
            return re.sub(r"://([^:]+):([^@]+)@", r"://\1:****@", self.db_url)
        return self.path

    # ==========================================
    # PostgreSQL Backend Implementation
    # ==========================================

    def _connect_postgres(self):
        return self._psycopg.connect(self.db_url, row_factory=self._dict_row)

    def _init_postgres(self) -> None:
        """Initialize PostgreSQL schema and insert baseline seed record."""
        try:
            with self._connect_postgres() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS runs (
                            run_id VARCHAR(128) PRIMARY KEY,
                            sandbox_name VARCHAR(128) NOT NULL,
                            problem_id VARCHAR(128) NOT NULL,
                            state VARCHAR(32) NOT NULL,
                            execution_target VARCHAR(64) NOT NULL,
                            command TEXT,
                            output TEXT,
                            error TEXT,
                            metadata JSONB DEFAULT '{}'::jsonb,
                            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                            completed_at TIMESTAMPTZ,
                            idempotency_key VARCHAR(128) UNIQUE
                        );
                        CREATE INDEX IF NOT EXISTS idx_runs_sandbox_name ON runs(sandbox_name);
                        CREATE INDEX IF NOT EXISTS idx_runs_state ON runs(state);
                        CREATE INDEX IF NOT EXISTS idx_runs_created_at ON runs(created_at DESC);
                        CREATE INDEX IF NOT EXISTS idx_runs_idempotency ON runs(idempotency_key);
                        """
                    )
                    cur.execute(
                        """
                        INSERT INTO runs (
                            run_id, sandbox_name, problem_id, state, execution_target,
                            command, output, created_at, completed_at
                        ) VALUES (
                            'run-seeddemo1', 'sbx-seeddemo1', 'seed-problem-001', 'succeeded',
                            'celesto_sandbox', 'echo "Celesto seed demo ready"',
                            'Celesto seed demo ready\n', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                        )
                        ON CONFLICT (run_id) DO NOTHING;
                        """
                    )
                conn.commit()
            self._initialized = True
            logger.info("Connected to PostgreSQL ledger at %s", self._sanitized_url())
        except Exception as exc:
            raise RuntimeError(
                f"Failed to connect to PostgreSQL ledger at {self._sanitized_url()}: {exc}"
            ) from exc

    # ==========================================
    # SQLite Backend Implementation (Testing)
    # ==========================================

    def _connect_sqlite(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    @contextmanager
    def _sqlite_session(self) -> Iterator[sqlite3.Connection]:
        """Manage a SQLite connection lifecycle, guaranteeing commit/rollback and deterministic close."""
        conn = self._connect_sqlite()
        try:
            yield conn
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_sqlite(self) -> None:
        """Initialize SQLite schema and insert baseline seed record."""
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._sqlite_session() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS runs (
                    run_id TEXT PRIMARY KEY,
                    sandbox_name TEXT NOT NULL,
                    problem_id TEXT NOT NULL,
                    state TEXT NOT NULL,
                    execution_target TEXT NOT NULL,
                    command TEXT,
                    output TEXT,
                    error TEXT,
                    metadata TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    completed_at TEXT,
                    idempotency_key TEXT UNIQUE
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_sandbox_name ON runs(sandbox_name)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_state ON runs(state)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_created_at ON runs(created_at DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_runs_idempotency ON runs(idempotency_key)")

            now = utc_now()
            conn.execute(
                """
                INSERT INTO runs (
                    run_id, sandbox_name, problem_id, state, execution_target,
                    command, output, created_at, completed_at
                ) VALUES (
                    'run-seeddemo1', 'sbx-seeddemo1', 'seed-problem-001', 'succeeded',
                    'celesto_sandbox', 'echo "Celesto seed demo ready"',
                    'Celesto seed demo ready\n', ?, ?
                )
                ON CONFLICT(run_id) DO NOTHING;
                """,
                (now, now),
            )
        self._initialized = True

    # ==========================================
    # Public Ledger Interface
    # ==========================================

    def ready(self) -> bool:
        """Liveness / readiness check for database connectivity."""
        if self.backend == "postgres":
            try:
                if not self._initialized:
                    self._init_postgres()
                with self._connect_postgres() as conn:
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1")
                        return True
            except Exception:
                return False
        else:
            try:
                if not self._initialized:
                    self._init_sqlite()
                with self._sqlite_session() as conn:
                    conn.execute("SELECT 1").fetchone()
                return True
            except sqlite3.Error:
                return False

    def create(
        self,
        run_id: str,
        sandbox_name: str,
        problem_id: str,
        state: str = "created",
        execution_target: str = "celesto_sandbox",
        command: str | None = None,
        metadata: dict[str, Any] | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Create a new run entry in the ledger."""
        self.ensure_initialized()
        created_at = utc_now()
        meta = metadata or {}

        if self.backend == "postgres":
            with self._connect_postgres() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO runs(
                            run_id, sandbox_name, problem_id, state, execution_target,
                            command, metadata, created_at, idempotency_key
                        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                        """,
                        (
                            run_id,
                            sandbox_name,
                            problem_id,
                            state,
                            execution_target,
                            command,
                            json.dumps(meta),
                            created_at,
                            idempotency_key,
                        ),
                    )
                conn.commit()
        else:
            with self._sqlite_session() as conn:
                conn.execute(
                    """
                    INSERT INTO runs(
                        run_id, sandbox_name, problem_id, state, execution_target,
                        command, metadata, created_at, idempotency_key
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        sandbox_name,
                        problem_id,
                        state,
                        execution_target,
                        command,
                        json.dumps(meta),
                        created_at,
                        idempotency_key,
                    ),
                )

        return self.get(run_id)

    def get(self, run_id: str) -> dict[str, Any]:
        """Retrieve a run record by run_id."""
        self.ensure_initialized()
        if self.backend == "postgres":
            with self._connect_postgres() as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT * FROM runs WHERE run_id = %s", (run_id,))
                    row = cur.fetchone()
        else:
            with self._sqlite_session() as conn:
                row = conn.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()

        if row is None:
            raise KeyError(run_id)

        return self._format_row(row)

    def get_by_idempotency_key(self, idempotency_key: str) -> dict[str, Any] | None:
        """Lookup an existing run by idempotency key."""
        if not idempotency_key:
            return None
        self.ensure_initialized()

        if self.backend == "postgres":
            with self._connect_postgres() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT * FROM runs WHERE idempotency_key = %s ORDER BY created_at DESC LIMIT 1",
                        (idempotency_key,),
                    )
                    row = cur.fetchone()
        else:
            with self._sqlite_session() as conn:
                row = conn.execute(
                    "SELECT * FROM runs WHERE idempotency_key = ? ORDER BY created_at DESC LIMIT 1",
                    (idempotency_key,),
                ).fetchone()

        if row is None:
            return None
        return self._format_row(row)

    def update(
        self,
        run_id: str,
        state: str,
        *,
        output: str | None = None,
        error: str | None = None,
        completed: bool = False,
        metadata_updates: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Update run state with lifecycle transition guard."""
        self.ensure_initialized()
        current = self.get(run_id)
        current_state = current["state"]

        allowed_transitions = {
            "created": {"ready", "running", "failed", "deleted"},
            "ready": {"running", "failed", "deleted"},
            "running": {"succeeded", "failed", "timed_out", "deleted"},
            "succeeded": {"deleted"},
            "failed": {"deleted"},
            "timed_out": {"deleted"},
            "deleted": set(),
        }

        if state != current_state and state not in allowed_transitions.get(current_state, set()):
            raise ValueError(
                f"invalid lifecycle transition: {current_state} -> {state}"
            )

        completed_at = utc_now() if completed else None
        merged_meta = {**(current.get("metadata") or {}), **(metadata_updates or {})}
        meta_json = json.dumps(merged_meta)

        if self.backend == "postgres":
            with self._connect_postgres() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE runs
                        SET state = %s, output = %s, error = %s, metadata = %s,
                            completed_at = COALESCE(%s, completed_at)
                        WHERE run_id = %s
                        """,
                        (state, output, error, meta_json, completed_at, run_id),
                    )
                conn.commit()
        else:
            with self._sqlite_session() as conn:
                conn.execute(
                    """
                    UPDATE runs
                    SET state = ?, output = ?, error = ?, metadata = ?,
                        completed_at = COALESCE(?, completed_at)
                    WHERE run_id = ?
                    """,
                    (state, output, error, meta_json, completed_at, run_id),
                )

        return self.get(run_id)

    def list(self, limit: int = 50, state: str | None = None) -> list[dict[str, Any]]:
        """List runs newest first with optional state filtering."""
        self.ensure_initialized()
        if self.backend == "postgres":
            with self._connect_postgres() as conn:
                with conn.cursor() as cur:
                    if state:
                        cur.execute(
                            "SELECT * FROM runs WHERE state = %s ORDER BY created_at DESC LIMIT %s",
                            (state, limit),
                        )
                    else:
                        cur.execute(
                            "SELECT * FROM runs ORDER BY created_at DESC LIMIT %s",
                            (limit,),
                        )
                    rows = cur.fetchall()
        else:
            with self._sqlite_session() as conn:
                if state:
                    rows = conn.execute(
                        "SELECT * FROM runs WHERE state = ? ORDER BY created_at DESC LIMIT ?",
                        (state, limit),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?",
                        (limit,),
                    ).fetchall()

        return [self._format_row(row) for row in rows]

    def recover_pending_runs(self) -> int:
        """Mark uncompleted runs from prior crashed server instances as failed."""
        self.ensure_initialized()
        now = utc_now()
        err_msg = "server process restarted before execution completed"

        if self.backend == "postgres":
            with self._connect_postgres() as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE runs
                        SET state = 'failed',
                            error = %s,
                            completed_at = %s
                        WHERE state IN ('created', 'ready', 'running')
                        """,
                        (err_msg, now),
                    )
                    count = cur.rowcount
                conn.commit()
                return count
        else:
            with self._sqlite_session() as conn:
                cursor = conn.execute(
                    """
                    UPDATE runs
                    SET state = 'failed',
                        error = ?,
                        completed_at = ?
                    WHERE state IN ('created', 'ready', 'running')
                    """,
                    (err_msg, now),
                )
                return cursor.rowcount

    def _format_row(self, row: Any) -> dict[str, Any]:
        data = dict(row)
        meta = data.get("metadata")
        if isinstance(meta, str):
            try:
                data["metadata"] = json.loads(meta)
            except Exception:
                data["metadata"] = {}
        elif meta is None:
            data["metadata"] = {}

        data["created_at"] = serialize_timestamp(data.get("created_at"))
        data["completed_at"] = serialize_timestamp(data.get("completed_at"))
        return data
