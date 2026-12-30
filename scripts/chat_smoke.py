"""Actual conversational trial, synthetic scenario, no claim of human usability review."""
import json
from pathlib import Path
from sqlalchemy import select
from fastapi.testclient import TestClient
from app.api.main import app, account
from app.domain import store

owner = "chat-smoke-" + store.uid()
prompts = [
    "今天面试发挥得不太好，有点泄气。先别给我一大堆建议，我就想说说。",
    "最难受的是我明明准备了很久，一紧张脑子就空白了。",
    "我是不是根本不适合这份工作？",
    "我想静一静",
    "现在好一点了。你记得我刚才为什么难受吗？",
    "如果明天面试前还是紧张，我可以做一个什么很小的动作？只说一个。",
]
turns = []
app.dependency_overrides[account] = lambda: owner
try:
    with TestClient(app) as client:
        client.post("/v1/devices/register", json={"device_id": owner, "capabilities": {"text": True}}).raise_for_status()
        for prompt in prompts:
            response = client.post("/v1/inputs", json={"event_id": store.uid(), "device_id": owner, "text": prompt})
            response.raise_for_status()
            run_id = response.json()["run_id"]
            state = client.get("/v1/state").json()
            run = next(r["body"] for r in state["run"] if r["id"] == run_id)
            with store.engine.connect() as connection:
                rows = connection.execute(select(store.outbox.c.body).where(store.outbox.c.owner == owner)).scalars().all()
            answer = next(r["payload"].get("detail", "\n".join(r["payload"]["lines"])) for r in rows
                          if r.get("run_id") == run_id and r["type"] == "output.answer")
            assert run["status"] == "completed", run
            turns.append({"user": prompt, "assistant": answer, "elapsed_ms": run["elapsed_ms"] if "elapsed_ms" in run else 0,
                          "usage": run.get("usage", {}), "run_id": run_id})
            print(prompt, "\n", answer, flush=True)
        assert not state["schedule"] and not state["draft"]
        assert client.get("/v1/preferences").json()["proactive_enabled"] is False
        report = {"synthetic_scenario": True, "actual_model": True, "human_review": "pending user feedback",
                  "no_unsolicited_schedule": True, "care_disabled_after_quiet_command": True, "turns": turns}
        Path("reports/chat-smoke.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
        lines = ["# 陪伴实际试聊记录", "", "合成面试场景，真实模型。以下原文供人评审；机器检查仅覆盖运行成功、无自行建日程和停止主动关怀。", ""]
        for turn in turns:
            lines += ["用户：" + turn["user"], "", "助手：" + turn["assistant"], ""]
        Path("reports/陪伴试聊.md").write_text("\n".join(lines))
finally:
    app.dependency_overrides.clear()
