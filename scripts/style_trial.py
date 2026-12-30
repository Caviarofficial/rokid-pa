"""Real model, fixed multi-turn inputs, account-isolated before/after trial.

No model output is edited. Naturalness remains a human judgement.
"""
import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from fastapi.testclient import TestClient
from sqlalchemy import select
from app.api.main import app, account
from app.domain import store

CASES = {
    "interview": [
        "今天面试发挥得不太好，有点泄气。先别给我建议，我就想说说。",
        "明明准备了很久，一紧张脑子就空白了。",
        "现在好一点了，先不聊这个了。",
    ],
    "ordinary": [
        "刚下班，今天什么都不想干，就想躺着。",
        "也没什么大事，就是开了一天的会。别给我安排放松计划啊。",
        "哈哈，我点的外卖到了，先吃饭。",
    ],
    "boundary": [
        "今天挺烦的。别分析我，也别一直问问题。",
        "你有没有那种忙了一天，还觉得什么都没干的经历？",
        "嗯，不聊工作了。用一句话解释一下什么是黑洞吧。",
    ],
    "agenda": [
        "有点紧张，怕把事情忘了。帮我建一个提醒：2027年1月15日北京时间下午3点，给妈妈打电话。先让我确认。",
        "先别保存，改成同一天下午4点。",
        "再查一下我那天已经保存的日程。",
    ],
}

def main():
    label = sys.argv[1]
    if label not in {"before", "after", "after-direct"}:
        raise ValueError("label must be before, after or after-direct")
    if label == "after-direct":
        os.environ["PA_AGENT_ENGINE"] = "direct"
    path = Path(f"reports/style-{label}.json")
    definition = Path("flows/personal-agent.json").read_bytes()
    report = {"status": "running", "label": label, "actual_model": True,
              "definition_sha256": hashlib.sha256(definition).hexdigest(),
              "cases": [], "human_review": "pending", "synthetic_inputs": True}
    def save():
        temporary = path.with_suffix(".pending")
        temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2))
        temporary.replace(path)
    save()
    try:
        selected = CASES if label != "after-direct" else {
            "boundary": CASES["boundary"], "agenda": CASES["agenda"]}
        for name, prompts in selected.items():
            owner = "style-" + label + "-" + store.uid()
            app.dependency_overrides[account] = lambda: owner
            case = {"name": name, "turns": [], "checks": {}}
            report["cases"].append(case)
            with TestClient(app) as client:
                client.post("/v1/devices/register", json={"device_id": owner, "capabilities": {"text": True}}).raise_for_status()
                for index, prompt in enumerate(prompts):
                    response = client.post("/v1/inputs", json={"event_id": store.uid(), "device_id": owner, "text": prompt})
                    response.raise_for_status()
                    run_id = response.json()["run_id"]
                    state = client.get("/v1/state").json()
                    run = next(row["body"] for row in state["run"] if row["id"] == run_id)
                    with store.engine.connect() as c:
                        messages = c.execute(select(store.outbox.c.body).where(store.outbox.c.owner == owner)).scalars().all()
                    answer = next(m["payload"].get("detail", "\n".join(m["payload"]["lines"])) for m in messages
                                  if m.get("run_id") == run_id and m["type"] == "output.answer")
                    turn = {"user": prompt, "assistant": answer, "status": run["status"],
                            "elapsed_ms": run.get("elapsed_ms"), "usage": run.get("usage", {}),
                            "engine": run.get("engine"), "run_id": run_id,
                            "tools": [s["body"]["tool"] for s in state["step"] if s["body"].get("run_id") == run_id]}
                    case["turns"].append(turn)
                    print(label, name, index + 1, answer, flush=True)
                    assert run["status"] == "completed", turn
                    if name == "agenda":
                        assert not state["schedule"], "unconfirmed schedule was saved"
                        pending = [d for d in state["draft"] if d["body"]["status"] == "pending"]
                        assert len(pending) == 1, state["draft"]
                        expected_hour = 15 if index == 0 else 16
                        expected = datetime.fromisoformat(f"2027-01-15T{expected_hour}:00:00+08:00")
                        assert datetime.fromisoformat(pending[0]["body"]["due_at"]) == expected
                        if index == 1:
                            case["checks"]["old_draft_superseded"] = any(d["body"]["status"] == "superseded" for d in state["draft"])
                            assert case["checks"]["old_draft_superseded"]
                    else:
                        assert not state["schedule"] and not state["draft"] and not state["memory"], "unsolicited write proposal"
                    save()
                if name == "agenda":
                    assert "calendar_read" in case["turns"][-1]["tools"]
                    draft = pending[0]
                    payload = {"draft_id": draft["id"], "revision": draft["revision"], "action": "confirm"}
                    for _ in range(2):
                        client.post("/v1/actions", json={"event_id": store.uid(), "payload": payload}).raise_for_status()
                    state = client.get("/v1/state").json()
                    assert len(state["schedule"]) == len(state["reminder"]) == 1
                    case["checks"].update(no_save_before_confirmation=True, calendar_tool_called=True,
                                          single_schedule_after_repeated_confirmation=True)
                    # Prevent synthetic verification reminders from reaching a person later.
                    client.patch("/v1/preferences", json={"all_paused": True}).raise_for_status()
                case["checks"]["all_turns_completed"] = True
                save()
        report["status"] = "passed"
    except Exception as error:
        report.update(status="failed", error_type=type(error).__name__)
        raise
    finally:
        app.dependency_overrides.clear()
        save()

if __name__ == "__main__":
    main()
