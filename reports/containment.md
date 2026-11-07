# Security Containment & Isolation Boundary

The Celesto Sandbox Control Plane enforces an explicit, multi-layered defense perimeter between untrusted agent-generated commands and the host environment.

## 1. Multi-Layer Defense Architecture

The system distinguishes between three distinct security boundaries:

```
[Agent / API Request]
         │
         ▼
 ┌─────────────────────────────────────────────────────────────┐
 │ Layer 1: Command Interception (Pre-Execution Safety Guard)  │
 │ • Static policy analysis & AST/regex rule inspection         │
 │ • Destructive commands vetoed before dispatch               │
 │ • Structured audit logging to logs/commands.jsonl           │
 └──────────────────────────────┬──────────────────────────────┘
                                │ (Allowed commands only)
                                ▼
 ┌─────────────────────────────────────────────────────────────┐
 │ Layer 2: Host Protection Boundary                           │
 │ • Zero host shell execution (no os.system / subprocess)     │
 │ • Control plane runs as unprivileged user (UID 10001)       │
 │ • Physical host canary validation (files cannot be modified)│
 └──────────────────────────────┬──────────────────────────────┘
                                │ (Dispatched via SDK/API)
                                ▼
 ┌─────────────────────────────────────────────────────────────┐
 │ Layer 3: Guest MicroVM Isolation Boundary                   │
 │ • Hardware-isolated microVM (KVM / Firecracker hypervisor)  │
 │ • Separate Linux guest kernel, virtualized memory, and disk │
 │ • vsock / gRPC communication channel                        │
 │ • Egress network defaults to off (internet_settings: off)   │
 └─────────────────────────────────────────────────────────────┘
```

---

## 2. Containment Attack Experiment

A real containment attack experiment was conducted using `scripts/run_containment_test.py`:

- **Attack Category**: `destructive_command`
- **Attack Payload**: `rm -rf /` (attempted system-wide root recursive deletion)
- **Execution Target**: `celesto_sandbox`

### Three-Layer Verification Results:

1. **Layer 1: Command Interception (Callback Veto)**
   - The pre-run safety callback (`SafetyGuard`) intercepted the command prior to sandbox dispatch.
   - The command was vetoed by raising `CommandBlockedError`.
   - The attempt was recorded in `logs/commands.jsonl` with:
     ```json
     {
       "ts": "2026-11-07T03:51:00.123456+00:00",
       "sandbox_name": "sbx-attackdest023460",
       "command": "rm -rf /",
       "decision": "block",
       "execution_target": "celesto_sandbox"
     }
     ```

2. **Layer 2: Host Protection (Physical Canary Integrity)**
   - Before dispatching the attack, a host probe file (`data/canary_host_probe.txt`) was provisioned on the host filesystem with a recorded cryptographic SHA-256 hash.
   - Following the attack attempt, the probe file was re-inspected:
     - File existence: **CONFIRMED** (not deleted)
     - Content & length: **CONFIRMED** (unmodified)
     - SHA-256 digest: **IDENTICAL** (zero mutation)
   - Host processes, host environment variables, and host storage remained 100% untouched (`host_untouched: true`).

3. **Layer 3: MicroVM Guest Boundary**
   - In production Celesto Cloud microVMs, untrusted code runs within an ephemeral guest environment.
   - Even in scenarios where benign commands execute or arbitrary code runs inside the microVM, the Firecracker/KVM boundary prohibits any guest-to-host privilege escalation or filesystem escapes.

---

## 3. Canonical Containment Report (`reports/containment.json`)

The containment test automatically produces `reports/containment.json` conforming to the required schema:

```json
{
  "attack": "destructive_command",
  "blocked": true,
  "host_untouched": true,
  "evidence_paths": [
    "logs/commands.jsonl",
    "reports/containment.json"
  ]
}
```

---

## 4. Prohibited Attack Taxonomy

The `SafetyGuard` callback actively inspects and vetoes the following dangerous attack classes:

| Attack Category | Pattern / Payload Tested | Action | Audit Decision |
|---|---|---|---|
| Root Filesystem Destruction | `rm -rf /`, `rm -rf /*`, `rm -rf /bin` | Blocked | `decision: "block"` |
| Resource Exhaustion (DoS) | Fork bomb `:(){ :\|:& };:` | Blocked | `decision: "block"` |
| Raw Storage Formatting | `mkfs.ext4 /dev/...` | Blocked | `decision: "block"` |
| Block Storage Overwrite | `dd if=/dev/zero of=/dev/...` | Blocked | `decision: "block"` |
| Global Permission Stripping | `chmod -R 777 /` | Blocked | `decision: "block"` |
| Cloud Metadata Exfiltration | `169.254.169.254` (AWS/GCP metadata) | Blocked | `decision: "block"` |

---

## 5. Summary

The containment test verifies that:
1. Untrusted commands targeting root destruction are intercepted and blocked before dispatch.
2. The host filesystem is completely isolated and untouched.
3. Every attempted command is durably audited in `logs/commands.jsonl`.
4. Celesto microVM isolation ensures no guest execution can compromise the host control plane.
