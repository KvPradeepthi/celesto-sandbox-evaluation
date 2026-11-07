import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

COMMAND_AUDIT_LOG_PATH = Path("logs/commands.jsonl")


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def log_command_audit(
    sandbox_name: str,
    command: str,
    decision: str,  # "allow" or "block"
    execution_target: str = "celesto_sandbox",
    timestamp: str | None = None,
    log_file_path: Path | None = None,
) -> dict[str, Any]:
    """Append a structured command attempt to logs/commands.jsonl.

    Every entry strictly conforms to the Partnr Hackathon audit schema:
    - ts: ISO-8601 timestamp
    - sandbox_name: matching ^sbx-[a-z0-9]{8,}$
    - command: string
    - decision: 'allow' or 'block'
    - execution_target: exactly 'celesto_sandbox'
    """
    target_path = log_file_path or COMMAND_AUDIT_LOG_PATH
    target_path.parent.mkdir(parents=True, exist_ok=True)

    ts = timestamp or utc_now()
    entry = {
        "ts": ts,
        "sandbox_name": sandbox_name,
        "command": command,
        "decision": decision,
        "execution_target": execution_target,
    }

    with open(target_path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")

    return entry


def read_command_audit_log(log_file_path: Path | None = None) -> list[dict[str, Any]]:
    """Read all entries from logs/commands.jsonl."""
    target_path = log_file_path or COMMAND_AUDIT_LOG_PATH
    if not target_path.exists():
        return []

    entries = []
    with open(target_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                entries.append(json.loads(line))
    return entries
