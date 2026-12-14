import asyncio
import json
import os
import statistics
import sys
import time
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("SANDBOX_MODE", "mock")
os.environ.setdefault("DATABASE_URL", "sqlite:///data/evaluation.db")
from api.main import app


async def main() -> None:
    transport = httpx.ASGITransport(app=app)
    latencies: list[float] = []
    counts = {
        "attempted": 0,
        "accepted": 0,
        "succeeded": 0,
        "failed": 0,
        "timed_out": 0,
        "rejected": 0,
        "unexpected_errors": 0,
    }
    async with httpx.AsyncClient(transport=transport, base_url="http://evaluation") as client:
        token = uuid.uuid4().hex[:6]
        requests = (
            [
                {
                    "run_id": f"run-eval-ok-{i}-{token}",
                    "sandbox_name": f"sbx-evalok{i:02d}{token}",
                    "problem_id": "eval-prob-01",
                    "state": "created",
                    "execution_target": "celesto_sandbox",
                    "command": "echo hello",
                }
                for i in range(12)
            ]
            + [
                {
                    "run_id": f"run-eval-fail-{i}-{token}",
                    "sandbox_name": f"sbx-evalfl{i:02d}{token}",
                    "problem_id": "eval-prob-02",
                    "state": "created",
                    "execution_target": "celesto_sandbox",
                    "command": "false",
                }
                for i in range(4)
            ]
            + [
                {
                    "run_id": f"run-eval-to-{i}-{token}",
                    "sandbox_name": f"sbx-evalto{i:02d}{token}",
                    "problem_id": "eval-prob-03",
                    "state": "created",
                    "execution_target": "celesto_sandbox",
                    "command": "sleep forever",
                    "timeout_seconds": 1,
                }
                for i in range(2)
            ]
            + [
                {
                    "run_id": f"run-eval-bad-{i}-{token}",
                    "sandbox_name": "invalid",
                    "problem_id": "eval-prob-04",
                    "state": "created",
                    "execution_target": "docker_host",
                    "command": "echo invalid",
                }
                for i in range(2)
            ]
        )
        counts["attempted"] = len(requests)

        async def submit(payload: dict) -> str | None:
            started = time.perf_counter()
            result = await client.post("/api/runs", json=payload)
            latencies.append((time.perf_counter() - started) * 1000)
            if result.status_code == 400:
                counts["rejected"] += 1
                return None
            if result.status_code != 201:
                counts["unexpected_errors"] += 1
                return None
            counts["accepted"] += 1
            return result.json()["run_id"]

        run_ids = [
            run_id
            for run_id in await asyncio.gather(*(submit(item) for item in requests))
            if run_id
        ]

        async def poll(run_id: str) -> str:
            for _ in range(150):
                result = await client.get(f"/api/runs/{run_id}")
                if result.status_code != 200:
                    return "unexpected_errors"
                state = result.json()["state"]
                if state in {"succeeded", "failed", "timed_out"}:
                    return state
                await asyncio.sleep(0.02)
            return "unexpected_errors"

        for state in await asyncio.gather(*(poll(run_id) for run_id in run_ids)):
            if state in counts:
                counts[state] += 1
            else:
                counts["unexpected_errors"] += 1

    result = {
        **counts,
        "latency_ms": {
            "p50": round(statistics.median(latencies), 2),
            "p95": round(sorted(latencies)[max(0, int(len(latencies) * 0.95) - 1)], 2),
            "max": round(max(latencies), 2),
        },
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
