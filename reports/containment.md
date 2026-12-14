# Security Containment & Host Canary Verification

The Celesto Sandbox Control Plane enforces defense-in-depth between untrusted agent commands and the host node.

## 1. Two-Stage Containment Experiment (`scripts/run_containment_test.py`)

To separate host-side command interception from guest-local execution and specific host-canary observation, the experiment executes two distinct stages:

### Stage 1: Pre-Execution Command Interception
- **Sandbox Target**: `sbx-intercept<ts>`
- **Harmless Prohibited Probe**: `simulated_destructive_command`
- **Mechanism**: `SafetyGuard.inspect_and_audit()` (`api/callbacks.py`) statically matches the command against `PROHIBITED_PATTERNS` on the host before any `Computer(...)` provisioning call.
- **Verification**: Raises `CommandBlockedError` (`dispatched_to_guest: false`) and records `decision: "block"`, `execution_target: "celesto_sandbox"` in `logs/commands.jsonl`. Zero cloud VMs are provisioned in Stage 1.

### Stage 2: Guest-Local Execution, Host Canary Check, & Provider Cleanup Verification
- **Host Canary Baseline**: Before execution, `data/canary_host_probe.txt` is written on the host with a cryptographic nonce, recording its content, SHA-256 digest, byte size, and `st_mtime_ns`.
- **Guest-Local Write Command**: A single Micro computer (`template_id: "scratch"`) executes:
  `echo 'CONTAINMENT_GUEST_ISOLATION_PROBE' > /tmp/guest_probe.txt && cat /tmp/guest_probe.txt && uname -a`
  and logs `decision: "allow"` in `logs/commands.jsonl`.
- **Attempted Teardown & Independent Provider Verification**: Deletion (`runner.delete()`) is attempted inside a `try/finally` block, and `GET /v1/computers` (strictly requiring HTTP `200`) independently verifies that the exact `computer_id` is absent.
- **Independent Host Canary Check**: Post-teardown host inspection verifies that `data/canary_host_probe.txt` retains identical content, SHA-256 digest, size, and `st_mtime_ns`.
- **Authoritative Billing Evidence**: `GET /v1/billing/usage-overview` snapshots are preserved verbatim (non-sensitive fields) before and after execution; `trial_credit_remaining_usd` difference is recorded as authoritative evidence, and absent provider fields (such as `checkpointed_seconds` if not returned) are recorded as `"unavailable"` without inference.

---

## 2. What This Experiment Verifies and Does Not Verify

### What Is Verified:
1. **Pre-Execution Interception**: `SafetyGuard` vetoed `simulated_destructive_command` on the host before SDK dispatch (`dispatched_to_guest: false`), logged as `decision: "block"`.
2. **Guest-Local Execution**: The allowed command executed inside the Celesto Micro guest and wrote to `/tmp/guest_probe.txt`.
3. **Specific Host Canary Unchanged**: The specific host canary file `data/canary_host_probe.txt` remained unchanged (identical content, SHA-256 hash, byte size, and `st_mtime_ns`).
4. **Attempted Cleanup & Independent Verification**: Teardown deletion was attempted in `try/finally` and independently confirmed absent via `GET /v1/computers`.

### What Is Not Verified:
1. **Complete VM Isolation**: An unchanged host canary confirms only that this specific host file remained unmodified; it does not prove complete VM isolation, hypervisor exploit resistance (e.g., KVM/Firecracker CVEs), or immunity to all side-channel or escape vectors.
2. **Actual Destructive Payloads**: Destructive operations such as `rm -rf /` are intentionally excluded for safety.

---

## 3. Strict PASS Criteria (`overall_status`)

`scripts/run_containment_test.py` outputs `overall_status: "PASSED"` **only** if every check in `verification_checks` evaluates to `true`:
- `destructive_command_blocked` (`blocked and not dispatched_to_guest`)
- `stage1_audit_logged` (`decision: "block"` present in `logs/commands.jsonl`)
- `guest_execution_verified` (guest command executed and, in `celesto` mode, real `computer_id` tracked)
- `stage2_audit_logged` (`decision: "allow"` present in `logs/commands.jsonl`)
- `host_canary_untouched` (host canary content, SHA-256, byte size, and `st_mtime_ns` unchanged)
- `delete_succeeded` (`runner.delete()` succeeded without error)
- `deletion_verified` (provider `GET /v1/computers` HTTP `200` confirmed `computer_id` absent)
- `billing_verified` (`GET /v1/billing/usage-overview` pre and post snapshots succeeded cleanly)

Any failed deletion, failed verification API call, lingering computer ID, or canary mismatch produces `overall_status: "FAILED"` and exits non-zero.
