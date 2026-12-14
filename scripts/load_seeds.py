import json
import os
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from api.ledger import RunLedger


def main() -> None:
    seed_path = Path(__file__).resolve().parents[1] / "seeds" / "runs.json"
    db_url = os.getenv("DATABASE_URL") or os.getenv("DATABASE_PATH", "sqlite:///data/runs.db")
    ledger = RunLedger(db_url)
    seeds = json.loads(seed_path.read_text(encoding="utf-8"))
    loaded = 0
    for index, item in enumerate(seeds):
        run_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f"celesto-seed:{index}"))
        try:
            ledger.get(run_id)
            continue
        except KeyError:
            pass
        ledger.create(
            run_id=run_id,
            sandbox_name=f"sbx-seed{index:08d}",
            problem_id=f"seed-problem-{index:03d}",
            state="created",
            execution_target="celesto_sandbox",
            command=item["command"],
            metadata={
                "provider": "seed",
                "network": "disabled",
                "expected_status": item["expected_status"],
            },
        )
        loaded += 1
    print(f"loaded {loaded} new seed rows")


if __name__ == "__main__":
    main()
