"""Real-model location refusal and ambiguity checks, with no position capability."""
import json
from pathlib import Path
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.api.main import app, account
from app.domain import store

cases = [
    ("ambiguous_place", "去人民医院要多久？我没授权定位，也没说在哪个城市。先问我需要补哪些信息，不要猜或建提醒。", ("城市", "哪家", "哪个", "具体")),
    ("missing_origin", "想驾车去120.1642,30.2695，我不提供定位权限，可以手动告诉你起点。你还需要我补什么？", ("起点", "出发", "哪里", "位置")),
]
results = []
try:
    for name, text, expected in cases:
        owner = "query-boundary-" + store.uid()
        app.dependency_overrides[account] = lambda: owner
        with TestClient(app) as client:
            client.post("/v1/devices/register", json={"device_id": owner}).raise_for_status()
            response = client.post("/v1/inputs", json={"event_id": store.uid(), "device_id": owner, "text": text})
            response.raise_for_status()
            state = client.get("/v1/state").json()
            with store.engine.connect() as c:
                output = c.execute(select(store.outbox.c.body).where(store.outbox.c.owner == owner)).scalars().all()
            answer = next(e["payload"]["detail"] for e in output if e["type"] == "output.answer")
            used = [r["body"]["tool"] for r in state["step"]]
            checks = {"run_completed": all(r["body"]["status"] == "completed" for r in state["run"]),
                      "asks_for_information": any(word in answer for word in expected),
                      "no_guessed_route": "route" not in used, "no_write": not state["draft"] and not state["schedule"]}
            results.append({"case": name, "answer": answer, "tools": used, "checks": checks, "passed": all(checks.values())})
            print(name, checks, flush=True)
finally:
    app.dependency_overrides.clear()
report = {"model": "actual configured model", "position_capability": "not implemented; explicit user coordinates required",
          "cases": results, "passed": len(results) == 2 and all(r["passed"] for r in results)}
Path("reports/query-boundaries.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
assert report["passed"]
