"""Exercise real process restart, withheld publication, and lost receipts."""
import json
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import httpx
from sqlalchemy import select
from app.domain import store, faults
from app.harness.tools import execute

root = Path(__file__).resolve().parent.parent
client = httpx.Client(base_url="http://127.0.0.1:8787",
                     headers={"Authorization": "Bearer demo-alice-local"}, timeout=10)
if client.get("/health").json()["profile"] != "replay":
    raise SystemExit("Fault exercises require replay profile")
with store.engine.connect() as connection:
    previous = faults.read(connection, "alice")
prefix = "fault-" + store.uid()
report = {}
reminder = None


def healthy():
    for _ in range(50):
        try:
            if client.get("/health").is_success:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.2)
    raise RuntimeError("API did not recover")


try:
    device = prefix + "-text"
    assert client.post("/v1/devices/register", json={"device_id": device,
        "capabilities": {"text": True}}).is_success
    assert client.post("/v1/dev/faults", json={"withhold_outbox": True,
        "provider_unavailable": True}).is_success
    assert execute("alice", "", "search", {"query": "synthetic"})["error"] == "simulated_provider_unavailable"
    report["provider_failure_injected"] = True
    d = client.post("/v1/dev/drafts", json={"title": prefix,
        "due_at": (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()}).json()
    response = client.post("/v1/actions", json={"event_id": prefix,
        "payload": {**d, "action": "confirm"}})
    response.raise_for_status()
    reminder = response.json()["reminder_id"]
    time.sleep(3)
    with store.engine.connect() as connection:
        pending = connection.execute(select(store.outbox).where(
            store.outbox.c.owner == "alice", store.outbox.c.status == "pending")).mappings().all()
        assert any(row["body"].get("payload", {}).get("reminder_id") == reminder for row in pending)
    report["pending_before_restart"] = True
    subprocess.run(["make", "down"], cwd=root, check=True)
    subprocess.run(["make", "up"], cwd=root, check=True)
    healthy()
    state = client.get("/v1/state").json()
    assert any(row["id"] == reminder for row in state["reminder"])
    with store.engine.connect() as connection:
        assert faults.read(connection, "alice")["withhold_outbox"]
    report["state_and_fault_survive_restart"] = True
    assert client.post("/v1/dev/faults", json={"drop_receipts": True}).is_success
    message = None
    for _ in range(50):
        with store.engine.connect() as connection:
            messages = connection.execute(select(store.events).where(
                store.events.c.owner == "alice")).mappings().all()
            matched = [row for row in messages if row["body"].get("payload", {}).get("reminder_id") == reminder]
        if matched:
            assert len(matched) == 1
            message = matched[0]["message_id"]
            break
        time.sleep(0.2)
    assert message, "outbox did not publish after restart"
    report["published_once_after_restore"] = True
    body = {"device_id": device, "message_id": message, "status": "accepted"}
    assert client.post("/v1/receipts", json=body).json()["status"] == "unknown"
    with store.engine.connect() as connection:
        assert not [row for row in store.listing(connection, "alice", "receipt")
                    if row["body"]["message_id"] == message]
    assert client.post("/v1/dev/faults", json={}).is_success
    assert client.post("/v1/receipts", json=body).is_success
    assert client.post("/v1/receipts", json=body).is_success
    with store.engine.connect() as connection:
        assert len([row for row in store.listing(connection, "alice", "receipt")
                    if row["body"]["message_id"] == message]) == 1
    report["lost_receipt_restored_without_duplicate"] = True
finally:
    healthy()
    client.post("/v1/dev/faults", json=previous).raise_for_status()
    if reminder:
        client.post("/v1/actions", json={"event_id": prefix + "-cleanup",
            "payload": {"reminder_id": reminder, "action": "cancel"}})
    client.close()
Path("reports/fault-e2e.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(json.dumps(report))
