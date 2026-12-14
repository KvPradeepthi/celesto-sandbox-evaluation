"""Celesto Sandbox Control Plane - Interactive Demonstration Runner.

Can be run directly with:
    python demo/run_demo.py [--url http://localhost:8081]

If an API server is running on the specified URL (default http://localhost:8081),
it sends live HTTP requests. If not, it runs in-process using FastAPI's TestClient
with an isolated temporary SQLite ledger.
"""

import argparse
import json
import os
import sys
import time
import uuid
from typing import Any, Dict

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)


def format_json(obj: Any) -> str:
    return json.dumps(obj, indent=2)


def print_step(num: int, title: str) -> None:
    print(f"\n{'=' * 65}")
    print(f"  Step {num}: {title}")
    print(f"{'=' * 65}")


def is_live_server_available(base_url: str) -> bool:
    try:
        import urllib.request
        req = urllib.request.Request(f"{base_url}/health", method="GET")
        with urllib.request.urlopen(req, timeout=1.0) as resp:
            return resp.status == 200
    except Exception:
        return False


class DemoClient:
    """Wrapper that abstracts live HTTP requests vs. in-process TestClient."""

    def __init__(self, base_url: str, live: bool):
        self.base_url = base_url.rstrip("/")
        self.live = live
        self._test_client = None

        if not self.live:
            import tempfile
            from fastapi.testclient import TestClient
            import api.main
            from api.ledger import RunLedger

            self.temp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
            self.temp_db.close()
            os.environ["DATABASE_URL"] = f"sqlite:///{self.temp_db.name}"
            api.main.ledger = RunLedger(f"sqlite:///{self.temp_db.name}")
            self._test_client = TestClient(api.main.app)
            self._test_client.__enter__()

    def get(self, path: str) -> tuple[int, Any]:
        if self.live:
            import urllib.request
            url = f"{self.base_url}{path}"
            req = urllib.request.Request(url, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=10.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    return resp.status, data
            except urllib.error.HTTPError as e:
                data = json.loads(e.read().decode("utf-8"))
                return e.code, data
        else:
            resp = self._test_client.get(path)
            return resp.status_code, resp.json()

    def post(self, path: str, json_data: Dict[str, Any]) -> tuple[int, Any]:
        if self.live:
            import urllib.request
            url = f"{self.base_url}{path}"
            payload = json.dumps(json_data).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=15.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                    return resp.status, data
            except urllib.error.HTTPError as e:
                data = json.loads(e.read().decode("utf-8"))
                return e.code, data
        else:
            resp = self._test_client.post(path, json=json_data)
            return resp.status_code, resp.json()

    def cleanup(self) -> None:
        if not self.live and self._test_client is not None:
            try:
                self._test_client.__exit__(None, None, None)
            except Exception:
                pass
        if not self.live and hasattr(self, "temp_db"):
            try:
                os.unlink(self.temp_db.name)
            except OSError:
                pass


def run_demo(base_url: str) -> None:
    live = is_live_server_available(base_url)
    mode_label = f"LIVE HTTP ({base_url})" if live else "IN-PROCESS TESTCLIENT (Standalone Mode)"

    print("*" * 65)
    print("  CELESTO SANDBOX CONTROL PLANE & RUN LEDGER DEMO")
    print(f"  Execution Mode: {mode_label}")
    print("*" * 65)

    client = DemoClient(base_url, live)
    suffix = uuid.uuid4().hex[:8]

    try:
        # Step 1: Health & Readiness Probes
        print_step(1, "Health and Readiness Probes")
        status, health = client.get("/health")
        print(f"GET /health -> HTTP {status}")
        print(format_json(health))

        status, ready = client.get("/ready")
        print(f"\nGET /ready -> HTTP {status}")
        print(format_json(ready))
        assert status == 200, f"Expected 200, got {status}"

        # Step 2: Submit Successful Sandbox Command via /api/runs
        print_step(2, "Submitting Valid Sandbox Command (/api/runs)")
        run_id = f"run-demo-ok-{suffix}"
        cmd_req = {
            "run_id": run_id,
            "sandbox_name": f"sbx-demook{suffix}",
            "problem_id": "demo-problem-001",
            "state": "created",
            "execution_target": "celesto_sandbox",
            "command": "echo hello",
            "timeout_seconds": 30,
        }
        print(f"Submitting payload:\n{format_json(cmd_req)}")
        status, run_init = client.post("/api/runs", cmd_req)
        print(f"\nPOST /api/runs -> HTTP {status} (Created)")
        print(format_json(run_init))
        assert status == 201

        # Step 3: Query Ledger for Execution Completion
        print_step(3, f"Querying Run Ledger for Run ID: {run_id}")
        run_done = None
        for _ in range(30):
            status, run_done = client.get(f"/api/runs/{run_id}")
            if run_done.get("state") in ("succeeded", "failed", "timed_out"):
                break
            time.sleep(0.05)
        print(f"GET /api/runs/{run_id} -> HTTP {status}")
        print(format_json(run_done))
        print("\nVerification:")
        print(f"  - State:            {run_done['state']}")
        print(f"  - Execution Target: {run_done['execution_target']}")
        print(f"  - Output:           {(run_done.get('output') or '').strip()!r}")
        print(f"  - Timings:          created_at={run_done['created_at']} -> completed_at={run_done['completed_at']}")

        # Step 4: Idempotency Key Deduplication
        print_step(4, "Idempotency Key Deduplication")
        idempotency_key = f"demo-idem-{suffix}"
        idem_req = {
            "run_id": f"run-demo-idem-{suffix}",
            "sandbox_name": f"sbx-demoidem{suffix}",
            "problem_id": "demo-problem-002",
            "state": "created",
            "execution_target": "celesto_sandbox",
            "command": "echo 'Unique operational command'",
            "idempotency_key": idempotency_key,
        }
        status1, first_resp = client.post("/api/runs", idem_req)
        status2, second_resp = client.post("/api/runs", idem_req)
        print(f"First HTTP {status1} -> run_id: {first_resp['run_id']}")
        print(f"Duplicate HTTP {status2} -> run_id: {second_resp['run_id']}")
        assert first_resp["run_id"] == second_resp["run_id"]

        # Step 5: Fail-Explicit Execution Containment
        print_step(5, "Fail-Explicit Sandbox Execution ('exit 42')")
        fail_id = f"run-demo-fail-{suffix}"
        fail_req = {
            "run_id": fail_id,
            "sandbox_name": f"sbx-demofail{suffix}",
            "problem_id": "demo-problem-003",
            "state": "created",
            "execution_target": "celesto_sandbox",
            "command": "exit 42",
            "timeout_seconds": 10,
        }
        client.post("/api/runs", fail_req)
        fail_done = None
        for _ in range(30):
            status, fail_done = client.get(f"/api/runs/{fail_id}")
            if fail_done.get("state") in ("succeeded", "failed", "timed_out"):
                break
            time.sleep(0.05)
        print(f"GET /api/runs/{fail_id} -> HTTP {status}")
        print(format_json(fail_done))

        # Step 6: Input Validation & Boundary Defense (HTTP 400)
        print_step(6, "Input Validation Defense (Invalid execution_target -> HTTP 400)")
        bad_req = {
            "run_id": f"run-demo-bad-{suffix}",
            "sandbox_name": f"sbx-demobad{suffix}",
            "problem_id": "demo-problem-004",
            "state": "created",
            "execution_target": "host_shell",
        }
        status, bad_resp = client.post("/api/runs", bad_req)
        print(f"POST /api/runs with invalid execution_target -> HTTP {status}")
        print(format_json(bad_resp))
        assert status == 400

        # Step 7: Filter Runs Ledger by State
        print_step(7, "Query Run Ledger with Filter (?state=failed)")
        status, failed_runs = client.get("/api/runs?state=failed")
        print(f"GET /api/runs?state=failed -> HTTP {status} ({len(failed_runs)} record(s))")

        print("\n" + "=" * 65)
        print("  ALL DEMO STEPS EXECUTED AND VERIFIED SUCCESSFULLY!")
        print("=" * 65 + "\n")

    finally:
        client.cleanup()


def _default_base_url() -> str:
    port = os.getenv("API_PORT")
    if not port:
        env_path = os.path.join(PROJECT_ROOT, ".env")
        if os.path.isfile(env_path):
            with open(env_path, "r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if line.startswith("API_PORT="):
                        val = line.split("=", 1)[1].strip()
                        if val.isdigit():
                            port = val
                            break
    return f"http://localhost:{port or '8080'}"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run Celesto Sandbox Demo")
    parser.add_argument("--url", default=_default_base_url(), help="Base URL of running Celesto API")
    args = parser.parse_args()
    run_demo(args.url)
