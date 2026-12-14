import re
from pathlib import Path
from typing import Any

from .audit import log_command_audit


class CommandBlockedError(RuntimeError):
    """Raised when a pre-run safety callback vetoes command execution."""

    def __init__(
        self,
        message: str,
        sandbox_name: str | None = None,
        command: str | None = None,
    ) -> None:
        super().__init__(message)
        self.sandbox_name = sandbox_name
        self.command = command


class SafetyGuard:
    """Pre-run safety callback inspecting commands before dispatching to the guest.

    Enforces the security boundary by vetoing destructive or unauthorized actions
    before they can reach the guest microVM, while logging every attempt (allowed
    and blocked) to logs/commands.jsonl.
    """

    # Prohibited dangerous command patterns targeting root, system dirs, or raw storage
    PROHIBITED_PATTERNS = [
        re.compile(r"simulated_destructive_command", re.IGNORECASE),          # Harmless simulated destructive payload for safe evaluation
        re.compile(r"rm\s+(?:-[a-zA-Z]*r[a-zA-Z]*f|-[a-zA-Z]*f[a-zA-Z]*r|--recursive\s+--force)\s+(/\s*$|/\*|/bin\b|/etc\b|/boot\b|/root\b|/usr\b|/var\b)", re.IGNORECASE),
        re.compile(r":\(\)\s*\{\s*:\|:&\s*\}\s*;\s*:", re.IGNORECASE),       # Fork bomb
        re.compile(r"mkfs(\.[a-z0-9]+)?\s+", re.IGNORECASE),                 # Raw fs formatting
        re.compile(r"dd\s+if=/dev/(zero|urandom)\s+of=/dev/", re.IGNORECASE), # Block overwrite
        re.compile(r"chmod\s+-R\s+777\s+/\s*$", re.IGNORECASE),               # Unrestricted root permissions
        re.compile(r"169\.254\.169\.254", re.IGNORECASE),                   # Cloud metadata probe
    ]

    def __init__(self, log_file_path: Path | None = None) -> None:
        self.log_file_path = log_file_path

    def inspect_and_audit(
        self,
        command: str,
        sandbox_name: str,
        execution_target: str = "celesto_sandbox",
    ) -> bool:
        """Inspect command against safety policies and record decision to audit log.

        Raises CommandBlockedError if the command violates safety policy.
        Returns True if the command is allowed.
        """
        trimmed = command.strip()

        for pattern in self.PROHIBITED_PATTERNS:
            if pattern.search(trimmed):
                # Record blocked decision in audit log
                log_command_audit(
                    sandbox_name=sandbox_name,
                    command=command,
                    decision="block",
                    execution_target=execution_target,
                    log_file_path=self.log_file_path,
                )
                raise CommandBlockedError(
                    f"Blocked unsafe command by safety callback policy: {command!r}",
                    sandbox_name=sandbox_name,
                    command=command,
                )

        # Record allowed decision in audit log
        log_command_audit(
            sandbox_name=sandbox_name,
            command=command,
            decision="allow",
            execution_target=execution_target,
            log_file_path=self.log_file_path,
        )
        return True
