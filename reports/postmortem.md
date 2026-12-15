# Reliability Postmortem & Evaluation Analysis (LIVE CELESTO CLOUD)

**Generated**: 2026-12-15T12:42:00.962356+00:00
**Execution Mode**: `CELESTO`
**Benchmark Workload**: 4-Stage Guest Compute & Integrity Suite across 20 Fresh Sandboxes

> [!IMPORTANT]
> **LIVE CELESTO CLOUD RUN**: These observations were generated via real Celesto Cloud microVM sandboxes communicating over the authenticated cloud API.

## 1. Executive Summary & Core Metrics

| Metric | Measured Value | Unit / Description |
|---|---|---|
| **Total Attempted Runs** | `20` | Total independent fresh sandboxes |
| **Successful Runs** | `20` | Workload completed with verified guest integrity |
| **Failed Runs** | `0` | Non-timeout command or assertion failures |
| **Timeouts** | `0` | Runs exceeding per-step timeout threshold |
| **Success Rate** | `100.0%` | Ratio of successful runs to total runs |
| **Median Wall-Clock Time** | `13.2500` | Seconds per fresh sandbox lifecycle |
| **p90 Wall-Clock Time** | `19.8044` | 90th percentile wall-clock latency (s) |
| **Median Boot-to-Ready Time** | `5.5776` | Seconds from launch to readiness |
| **Total Evaluated Cost** | `$0.000558` | Authoritative provider credit delta (USD) |
| **Reference Estimated Cost** | `$0.002028` | Local client-wall estimate at ~$0.025/hr Micro rate |

## 2. Percentile Calculation Methodology

To ensure mathematical consistency across evaluations, percentiles are computed via the standard nearest-rank method on sorted observation arrays:
- **Median**: For $N = 20$ sorted values $X$, $\text{Median} = \frac{X[9] + X[10]}{2.0}$ (when $N=20$).
- **p90**: Computed as $X[k]$ where $k = \lceil 0.90 \times N \rceil - 1$.

## 3. Failure Analysis & Observed Anomalies

Zero execution failures or timeouts were encountered across all 20 fresh runs.
- All guest microVM workspaces initialized cleanly without kernel panics or filesystem corruption.
- Inter-step communication channels maintained reliable I/O throughput without transient socket disconnections.
- Deterministic state assertions (canary seed write, computation output, verification read) passed with 100% fidelity.

## 4. Cost & Billing Measurement Analysis

Celesto Cloud invoices Micro tier compute (`template_id: scratch`, 1 vCPU, 512 MB RAM, 7 GB disk) on actively checkpointed execution seconds (`UsageBySizeResponse.checkpointed_seconds`) at approximately **$0.025/hour** (`~$0.000006944/second`), verified via live smoke test deduction (`$0.000020833` USD).
- **Authoritative Provider Cost**: `$0.000558` (measured via `trial_credit_remaining_usd` delta from `/v1/billing/usage-overview`: `4.999991666666666666666666667` -> `4.999433333333333333333333333` USD, exact batch deduction `0.000558333333333333333333334` USD).
- **Per-Run Billing Reconciliation Anomaly Observed**: Run 16 (`sbx-rel16338095`) recorded a transient per-run snapshot delta of `-$0.000033` between its pre/post poll due to asynchronous provider balance reconciliation, while sequential post-run balance still decreased monotonically from Run 15 (`4.99954166...`) to Run 16 (`4.99952083...`, net `+$0.000021`), and the batch-level delta remained exact.
- **Local Reference Estimate**: `$0.002028` USD (computed strictly as a separate client wall-clock estimate; client network/boot overhead is excluded from hypervisor billing).
- **Measurement Limitation**: `UsageBySizeResponse.checkpointed_seconds` represents locally checkpointed runtime prior to Autumn invoicing. Missing or failed billing API responses are never silently replaced with `$0.0`.

## 5. System Limitations & Concurrency Constraints

1. **Account Concurrency Limit**: Verified account `running_limit` is `50` concurrent sandboxes via `/v1/billing/usage-overview`. Attempting to exceed `running_limit` triggers quota rejections (`429`).
2. **Sequential Execution Strategy**: Executing 20 fresh sandboxes sequentially guarantees clean per-run timing isolation, 0 retained idle sandboxes, and clean before/after billing attribution.
3. **Cold-Start Virtualization Latency**: Provisioning genuinely fresh microVMs incurs hypervisor setup latency compared to reusing warmed snapshots.

## 6. Proposed Architectural Improvements

1. **Pre-Warmed MicroVM Pool**: Maintain an active pool of standby microVMs within `running_limit` to absorb burst traffic while maintaining isolation.
2. **Snapshot-Based Ephemeral Forking**: Utilize Celesto snapshot restore capabilities to reduce boot-to-ready latency.
3. **Exponential Backoff on Cloud Throttling**: Add jittered retry decorators around the cloud API client to transparently handle transient upstream rate spikes.
