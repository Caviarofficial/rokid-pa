"""Real-model integration probe with synthetic data. No secret output."""
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from fastapi.testclient import TestClient
from app.domain import store
from app.api.main import app, account

owner = "live-smoke-" + store.uid()
app.dependency_overrides[account] = lambda: owner
with TestClient(app) as client:
    device = owner + "-phone"
    assert client.post("/v1/devices/register", json={"device_id": device, "capabilities": {"text": True}}).is_success
    due = (datetime.now(timezone.utc) + timedelta(hours=3)).replace(microsecond=0).isoformat()
    response = client.post("/v1/inputs", json={"event_id": store.uid(), "device_id": device,
        "text": f"请先读取我的日程，然后创建一个提醒草稿，标题为合成联调带伞，时间为{due}。只生成草稿。"})
    assert response.is_success
    state = client.get("/v1/state").json()
    run_id = response.json()["run_id"]
    task = next(row for row in state["run"] if row["id"] == run_id)
    drafts = [row for row in state["draft"] if row["body"]["run_id"] == run_id]
    assert task["body"]["status"] == "completed", task["body"]
    assert len(drafts) == 1 and state["schedule"] == [], "draft-only invariant failed"
    draft = drafts[0]
    result = client.post("/v1/actions", json={"event_id": store.uid(), "payload": {
        "draft_id": draft["id"], "revision": draft["revision"], "action": "confirm"}})
    assert result.is_success, result.text
    state = client.get("/v1/state").json()
    assert len(state["schedule"]) == 1 and len(state["reminder"]) == 1
    report = {"engine": os.getenv("PA_AGENT_ENGINE", "direct"),
        "transport": os.getenv("PA_LANGFLOW_TRANSPORT", "direct"), "provider": "TokenPlan", "model": "qwen4-max", "run": task["body"],
        "tools": [r["body"] for r in state["step"] if r["body"]["run_id"] == run_id],
        "draft_before_confirmation": True, "confirmed_schedule_count": len(state["schedule"])}
    Path("reports").mkdir(exist_ok=True)
    Path("reports/live-smoke.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False, indent=2))
app.dependency_overrides.clear()
