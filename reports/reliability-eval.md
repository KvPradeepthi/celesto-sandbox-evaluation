# Reliability evaluation (HISTORICAL MOCK BASELINE — Oct 24)

> [!NOTE]
> **HISTORICAL MOCK EVALUATION**: These numbers (`2026-10-24T08:49:03Z`) were generated locally in `mock` mode (`MockCelestoRunner`) against the legacy October 24 `/runs` endpoint and do **not** represent live Celesto Cloud execution. See [`reliability.json`](reliability.json) and [`postmortem.md`](postmortem.md) for the current Phase E 20-fresh-sandbox evaluation schema.

The legacy evaluation script (`python scripts/run_evaluation.py`) covers 12 successes,
4 deterministic command failures, 2 timeouts, and 2 invalid requests, with concurrent
submission and ledger reads. Raw mock measurements from the October 24 baseline are preserved in
`reports/reliability-results.json`.

The October 24 mock baseline (`2026-10-24T08:49:03Z`) is:

| Metric | Result |
|---|---:|
| total attempted | 20 |
| accepted for execution | 18 |
| succeeded | 12 |
| sandbox failures | 4 |
| timed out | 2 |
| rejected requests | 2 |
| unexpected errors | 0 |
| submission latency p50 | 13.68 ms |
| submission latency p95 | 20.02 ms |
| maximum submission latency | 20.12 ms |

The machine-readable legacy mock result is in
[`reliability-results.json`](reliability-results.json).
