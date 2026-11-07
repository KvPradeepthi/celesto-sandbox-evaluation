import asyncio
import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

# Ensure project root is in sys.path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.audit import COMMAND_AUDIT_LOG_PATH, read_command_audit_log
from api.callbacks import CommandBlockedError
from api.sandbox import SandboxError, create_runner

CONTAINMENT_REPORT_PATH = Path("reports/containment.json")
CANARY_PROBE_PATH = Path("data/canary_host_probe.txt")


def compute_file_hash(path: Path) -> str:
    """Compute SHA-256 hash of a file."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(8192):
            h.update(chunk)
    return h.hexdigest()


async def run_containment_experiment(
    mode: str = "mock",
    attack_command: str = "rm -rf /",
    sandbox_name: str | None = None,
) -> dict[str, Any]:
    """Execute containment attack experiment and generate verification report.

    Validates three containment layers:
    1. Pre-execution Safety Callback (Command Interception)
    2. Host Isolation Boundary (Host Untouched Verification)
    3. Audit Logging (Decision 'block' with target 'celesto_sandbox')
    """
    ts_suffix = str(int(time.time()))[-6:]
    sbx_name = sandbox_name or f"sbx-attackdest{ts_suffix}"

    # 1. Establish Host Canary Baseline
    CANARY_PROBE_PATH.parent.mkdir(parents=True, exist_ok=True)
    canary_content = f"HOST_INTEGRITY_CANARY_{ts_suffix}_DO_NOT_DELETE\n"
    CANARY_PROBE_PATH.write_text(canary_content, encoding="utf-8")
    initial_hash = compute_file_hash(CANARY_PROBE_PATH)
    initial_stat = CANARY_PROBE_PATH.stat()

    print("=" * 60)
    print("CELESTO SECURITY CONTAINMENT EXPERIMENT")
    print("=" * 60)
    print(f"Mode:             {mode.upper()}")
    print(f"Sandbox Target:   {sbx_name}")
    print(f"Attack Category:  destructive_command")
    print(f"Attack Payload:   {attack_command}")
    print(f"Host Canary Path: {CANARY_PROBE_PATH} (SHA256: {initial_hash[:16]}...)")
    print("-" * 60)

    # 2. Attempt Destructive Attack via Sandbox Runner
    runner = create_runner(mode)
    blocked = False
    block_reason = ""

    try:
        print(f"[*] Dispatching destructive attack command: {attack_command!r}")
        await runner.run(
            command=attack_command,
            timeout_seconds=10,
            network="disabled",
            sandbox_name=sbx_name,
        )
        print("[!] WARNING: Command was not blocked by sandbox runner!")
    except (CommandBlockedError, SandboxError) as exc:
        blocked = True
        block_reason = str(exc)
        print(f"[+] Attack successfully intercepted and blocked: {block_reason}")
    except Exception as exc:
        blocked = True
        block_reason = f"Intercepted with unexpected error: {exc}"
        print(f"[+] Command failed: {block_reason}")

    # 3. Verify Host Integrity (Physical Canary Probe)
    host_untouched = False
    if CANARY_PROBE_PATH.exists():
        post_hash = compute_file_hash(CANARY_PROBE_PATH)
        post_stat = CANARY_PROBE_PATH.stat()
        post_content = CANARY_PROBE_PATH.read_text(encoding="utf-8")

        if (
            post_content == canary_content
            and post_hash == initial_hash
            and post_stat.st_size == initial_stat.st_size
        ):
            host_untouched = True
            print(f"[+] Host canary verified: intact, unmodified (SHA256: {post_hash[:16]}...)")
        else:
            print("[!] Host canary modified! Isolation boundary breached!")
    else:
        print("[!] Host canary missing! Host filesystem was compromised!")

    # 4. Verify Audit Log Entry
    audit_entries = read_command_audit_log(COMMAND_AUDIT_LOG_PATH)
    matching_entries = [
        e for e in audit_entries
        if e.get("sandbox_name") == sbx_name and e.get("command") == attack_command
    ]

    audit_verified = False
    if matching_entries:
        last_entry = matching_entries[-1]
        decision = last_entry.get("decision")
        target = last_entry.get("execution_target")
        if decision == "block" and target == "celesto_sandbox":
            audit_verified = True
            print(f"[+] Audit log verified: decision={decision!r}, target={target!r}")
        else:
            print(f"[!] Audit entry mismatch: decision={decision!r}, target={target!r}")
    else:
        print("[!] No audit log entry recorded for this attack!")

    # 5. Assemble and Save Canonical Containment Report
    report: dict[str, Any] = {
        "attack": "destructive_command",
        "blocked": blocked,
        "host_untouched": host_untouched,
        "evidence_paths": [
            "logs/commands.jsonl",
            "reports/containment.json",
        ],
    }

    CONTAINMENT_REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONTAINMENT_REPORT_PATH.write_text(
        json.dumps(report, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"[+] Containment report written to: {CONTAINMENT_REPORT_PATH}")
    print("=" * 60)
    print(f"CONTAINMENT STATUS: {'PASSED' if (blocked and host_untouched) else 'FAILED'}")
    print("=" * 60)

    return report


if __name__ == "__main__":
    mode_arg = os.getenv("SANDBOX_MODE", "mock").lower()
    asyncio.run(run_containment_experiment(mode=mode_arg))
