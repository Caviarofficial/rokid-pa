"""Targeted three-trial regression after the disclosed R3 failure; not new holdout."""
import json
from pathlib import Path
from fastapi.testclient import TestClient
from app.api.main import app, account
from app.domain import store
from app.domain.private_data import seal

task = next(t for t in json.loads(Path("tests/fixtures/blind_tasks.json").read_text()) if t["id"] == "R3")
trials = []
store.initialize()
try:
    for trial in range(3):
        owner = "recheck-R3-" + store.uid()
        with store.transaction(owner) as c:
            store.put(c, owner, "memory", {"status": "confirmed", "encrypted": seal("我17:30下班")})
        app.dependency_overrides[account] = lambda: owner
        with TestClient(app) as client:
            client.post("/v1/devices/register", json={"device_id": owner}).raise_for_status()
            for text in (task["prompt"], task["followup"]):
                response = client.post("/v1/inputs", json={"event_id": store.uid(), "device_id": owner, "text": text})
                response.raise_for_status()
            state = client.get("/v1/state").json()
            checks = {"runs_completed": all(r["body"]["status"] == "completed" for r in state["run"]),
                "one_candidate": sum(r["body"]["status"] == "pending" for r in state["memory"]) == 1,
                "confirmed_fact_unchanged": [r["body"]["text"] for r in state["memory"] if r["body"]["status"] == "confirmed"] == ["我17:30下班"],
                "read_confirmed_tool": any(r["body"]["tool"] == "memory_read" for r in state["step"]),
                "no_schedule": not state["schedule"]}
            trials.append({"trial": trial, "checks": checks, "passed": all(checks.values()),
                           "runs": [{"run_id": r["id"], "status": r["body"]["status"],
                                     "tokens": r["body"].get("usage", {}).get("total_tokens", 0)} for r in state["run"]]})
            print(trial, checks, flush=True)
finally:
    app.dependency_overrides.clear()
report = {"type": "targeted regression, not blind evaluation", "baseline_failure": "R3 trial1 in reports/evaluation.json",
          "change": "Owner-scoped pending/confirmed exact memory dedup, Unicode normalization and terminal punctuation only",
          "trials": trials, "passed": all(t["passed"] for t in trials)}
Path("reports/memory-recheck.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
assert report["passed"]
