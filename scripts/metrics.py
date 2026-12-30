"""Produce transparent latency/token metrics; no guessed monetary prices."""
import json
import math
import statistics
from datetime import datetime
from pathlib import Path
from sqlalchemy import select
from app.domain import store


def distribution(values):
    ordered = sorted(values)
    return {"n": len(values), "p50": round(statistics.median(values), 3) if values else None,
            "p95": round(ordered[max(0, math.ceil(.95 * len(ordered)) - 1)], 3) if values else None}


evaluation = json.loads(Path("reports/evaluation.json").read_text())
report = {"cost_basis": "tokens as requested; no monetary estimate", "attempts": evaluation["attempts"],
          "passed_checks": evaluation["passed_checks"], "groups": {}, "examples": {},
          "evaluation_version": {key: evaluation[key] for key in
                                 ("definition_sha256", "code_sha256", "suite_sha256")},
          "notes": ["Failure requests may lack complete provider usage; tokens are reported usage, not a billing statement.",
                    "First useful queue time is server-side publication preparation, not actual display latency.",
                    "The 100-notification benchmark separately measures actual browser rendered receipts.",
                    "Examples below are separately dated historical runs; they are not rerun by this script or the current evaluation."]}
for group in sorted({r["group"] for r in evaluation["results"]}):
    rows = [r for r in evaluation["results"] if r["group"] == group]
    report["groups"][group] = {"attempts": len(rows), "passed": sum(r["passed_checks"] for r in rows),
        "elapsed_seconds": distribution([r["elapsed_seconds"] for r in rows]),
        "tokens": distribution([r["total_tokens"] for r in rows if "total_tokens" in r]),
        "reported_total_tokens": sum(r.get("total_tokens", 0) for r in rows)}
for name, key in (("live-smoke", "tools"), ("poster-live", "steps"), ("unseen-poster", None)):
    data = json.loads(Path("reports/" + name + ".json").read_text())
    run_id = data.get("run_id") or next(s["run_id"] for s in data[key])
    with store.engine.connect() as c:
        messages = c.execute(select(store.outbox.c.body).where(store.outbox.c.body["run_id"].as_string() == run_id)).scalars().all()
    first = min(datetime.fromisoformat(m["at"]) for m in messages if m["type"] in {"output.confirm", "output.answer"})
    report["examples"][name] = {"run_id": run_id, "first_useful_queued_ms": round(
        (first - datetime.fromisoformat(data["run"]["created_at"])).total_seconds() * 1000),
        "elapsed_ms": data["run"]["elapsed_ms"], "reported_usage": data["run"]["usage"]}
report["total_reported_tokens"] = sum(r.get("total_tokens", 0) for r in evaluation["results"])
Path("reports/metrics.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(json.dumps(report, ensure_ascii=False, indent=2))
