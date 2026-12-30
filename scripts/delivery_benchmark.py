"""100 actual browser notifications measured against the system clock."""
import json
import statistics
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from playwright.sync_api import sync_playwright
from sqlalchemy import select
from app.domain import store, service

prefix = "delivery-" + uuid.uuid4().hex[:8]
due = datetime.now(timezone.utc) + timedelta(seconds=45)
reminders = set()
for index in range(100):
    draft = service.draft("alice", {"title": prefix + "-" + str(index),
                          "due_at": due.isoformat()}, prefix)
    saved = service.action("alice", store.uid(), {**draft, "action": "confirm"})
    reminders.add(saved["reminder_id"])
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(executable_path="/usr/bin/google-chrome",
        headless=True, args=["--disable-dev-shm-usage"])
    page = browser.new_page()
    page.goto("http://127.0.0.1:8787")
    page.locator("#connect").click()
    page.locator("#connection").filter(has_text="已连接").wait_for()
    deadline = due + timedelta(seconds=60)
    latencies = {}
    while datetime.now(timezone.utc) < deadline:
        page.wait_for_timeout(500)
        with store.engine.connect() as c:
            notifications = c.execute(select(store.events).where(store.events.c.owner == "alice")).mappings().all()
            message_ids = {r["message_id"] for r in notifications
                if r["body"].get("payload", {}).get("reminder_id") in reminders}
            receipts = store.listing(c, "alice", "receipt")
        for row in receipts:
            body = row["body"]
            if body.get("message_id") in message_ids and body.get("status") == "rendered" and body.get("received_at"):
                latency = (datetime.fromisoformat(body["received_at"]) - due).total_seconds()
                latencies.setdefault(body["message_id"], latency)
        if len(latencies) >= 100:
            break
    browser.close()
samples = sorted(latencies.values())
report = {"notifications": 100, "rendered": len(samples),
    "within_60_seconds": sum(0 <= value <= 60 for value in samples),
    "p50_seconds": statistics.median(samples) if samples else None,
    "p95_seconds": samples[min(len(samples)-1, int(len(samples)*0.95))] if samples else None,
    "channel": "real Chromium simulated phone", "clock": "system", "run_id": prefix}
Path("reports/delivery-100.json").write_text(json.dumps(report, indent=2))
print(json.dumps(report))
# Only the 100 synthetic benchmark records are retired; user data is preserved.
for reminder in reminders:
    service.action("alice", store.uid(), {"reminder_id": reminder, "action": "cancel"})
assert report["within_60_seconds"] >= 95, report
