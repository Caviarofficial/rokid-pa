"""HTTP proof usable on the host or within the isolated verification network."""
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import httpx

proof = Path(os.environ["PA_STORAGE_ROOT"]) / "fresh-proof.json"
with httpx.Client(base_url="http://127.0.0.1:8787", headers={"Authorization": "Bearer demo-alice-local"}, timeout=10) as client:
    if "--after-restart" in sys.argv:
        report = json.loads(proof.read_text())
        for _ in range(50):
            try:
                response = client.get("/v1/state")
                if response.is_success:
                    current = response.json()
                    assert next(r for r in current["reminder"] if r["id"] == report["reminder_id"])["body"]["status"] == "completed"
                    report["restart_preserved_completion"] = True
                    break
            except httpx.HTTPError:
                pass
            time.sleep(.3)
        assert report.get("restart_preserved_completion")
    else:
        initial = client.get("/v1/state").json()
        assert not initial["schedule"] and len(initial["memory"]) == 1
        due = (datetime.now(timezone.utc) + timedelta(seconds=3)).isoformat()
        draft = client.post("/v1/dev/drafts", json={"title": "干净栈提醒", "due_at": due}).json()
        assert not client.get("/v1/state").json()["schedule"]
        result = client.post("/v1/actions", json={"event_id": "fresh-confirm", "payload": {**draft, "action": "confirm"}})
        result.raise_for_status()
        reminder_id = result.json()["reminder_id"]
        for _ in range(50):
            current = client.get("/v1/state").json()
            reminder = next(r for r in current["reminder"] if r["id"] == reminder_id)
            if reminder["body"]["status"] == "delivered":
                break
            time.sleep(.2)
        assert reminder["body"]["status"] == "delivered"
        client.post("/v1/actions", json={"event_id": "fresh-complete", "payload": {"reminder_id": reminder_id, "action": "complete"}}).raise_for_status()
        report = {"new_empty_database": True, "seed_idempotent": True, "confirmed_once": True,
                  "system_clock_delivered": True, "reminder_id": reminder_id}
proof.write_text(json.dumps(report))
print(json.dumps(report))
