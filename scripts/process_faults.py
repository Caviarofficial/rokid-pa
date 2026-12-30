"""Restart API, worker, and model independently; retain real due-time evidence."""
import json
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import httpx
from sqlalchemy import select
from app.domain import store

command = ["docker", "compose", "--env-file", ".env.compose", "-f", "compose.yaml", "-f", "compose.apps.yaml"]
client = httpx.Client(base_url="http://127.0.0.1:8787", headers={"Authorization": "Bearer demo-bob-local"}, timeout=5)
assert client.get("/health").json()["profile"] == "replay"
report = {}


def control(operation, service):
    subprocess.run([*command, operation, service], check=True)


def healthy(service):
    for _ in range(50):
        try:
            rows = json.loads(subprocess.check_output([*command, "ps", "--format", "json", service], text=True))
            if rows.get("Health") == "healthy":
                return
        except (ValueError, subprocess.SubprocessError):
            pass
        time.sleep(.5)
    raise AssertionError(service + " did not recover")


def reminder():
    title = "process-fault-" + store.uid()
    due = datetime.now(timezone.utc) + timedelta(seconds=3)
    draft = client.post("/v1/dev/drafts", json={"title": title, "due_at": due.isoformat()}).json()
    response = client.post("/v1/actions", json={"event_id": store.uid(), "payload": {**draft, "action": "confirm"}})
    response.raise_for_status()
    return response.json()["reminder_id"]


def delivery(identifier):
    for _ in range(50):
        with store.engine.connect() as c:
            events = c.execute(select(store.events.c.body).where(store.events.c.owner == "bob")).scalars().all()
            messages = [e for e in events if e.get("type") == "output.reminder"
                        and e.get("payload", {}).get("reminder_id") == identifier]
            if messages:
                assert len(messages) == 1
                return messages[0]["message_id"]
        time.sleep(.2)
    raise AssertionError("due reminder not delivered")


ids = []
try:
    device = "process-fault-" + store.uid()
    client.post("/v1/devices/register", json={"device_id": device, "capabilities": {"text": True}}).raise_for_status()
    for service in ("api", "worker", "agent-runtime"):
        identifier = reminder()
        ids.append(identifier)
        control("stop", service)
        time.sleep(4)
        if service != "worker":
            message_id = delivery(identifier)
        if service == "agent-runtime":
            request = client.post("/v1/inputs", json={"event_id": store.uid(), "device_id": device,
                "text": "模型故障测试：请解释什么是彩虹"})
            request.raise_for_status()
            for _ in range(50):
                runs = client.get("/v1/state").json()["run"]
                task = next(r for r in runs if r["id"] == request.json()["run_id"])
                if task["body"]["status"] != "running":
                    break
                time.sleep(.2)
            assert task["body"]["status"] == "failed"
            report["model_down_request"] = {"status": "failed", "false_success": False, "run_id": task["id"]}
        control("start", service)
        healthy(service)
        message_id = delivery(identifier)
        report[service] = {"independent_restart": True, "one_due_message": True, "message_id": message_id,
            "delivery_while_stopped": service != "worker"}
finally:
    for service in ("api", "worker", "agent-runtime"):
        control("start", service)
    healthy("api")
    for identifier in ids:
        client.post("/v1/actions", json={"event_id": store.uid(), "payload": {"reminder_id": identifier, "action": "cancel"}}).raise_for_status()
    client.close()
Path("reports/process-faults.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(json.dumps(report))
