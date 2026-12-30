"""Observe account-isolated streams and text-only degradation in actual Chrome."""
import json
from pathlib import Path
from datetime import datetime, timedelta, timezone
from playwright.sync_api import sync_playwright

with sync_playwright() as p:
    browser = p.chromium.launch(executable_path="/usr/bin/google-chrome", headless=True, args=["--disable-dev-shm-usage"])
    alice, bob = browser.new_page(), browser.new_page()
    alice.goto("http://127.0.0.1:8787")
    bob.goto("http://127.0.0.1:8787/?role=glasses")
    bob.locator("#user").select_option("bob")
    bob.locator("#capabilities").select_option("text")
    for page in (alice, bob):
        page.locator("#connect").click()
        page.locator("#connection").filter(has_text="已连接").wait_for()
    assert bob.locator("#image").is_disabled()
    drafts = []
    names = []
    for page, owner in ((alice, "alice"), (bob, "bob")):
        name = "account-isolation-" + owner + "-" + __import__("uuid").uuid4().hex[:8]
        names.append(name)
        response = page.request.post("http://127.0.0.1:8787/v1/dev/drafts",
            headers={"Authorization": "Bearer demo-" + owner + "-local"},
            data={"title": name, "due_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()})
        assert response.ok
        drafts.append((page, owner, response.json()))
        page.locator("#cards .card").filter(has_text=name).wait_for()
    assert names[1] not in alice.locator("#cards").inner_text()
    assert names[0] not in bob.locator("#cards").inner_text()
    assert "渠道已受理" in bob.locator("#cards").inner_text()
    state = json.loads(bob.locator("#state").inner_text())
    assert not next(r for r in state["device"] if r["id"] == "bob-glasses")["body"]["rendered_receipt"]
    for page, owner, draft in drafts:
        response = page.request.post("http://127.0.0.1:8787/v1/actions",
            headers={"Authorization": "Bearer demo-" + owner + "-local"},
            data={"event_id": __import__("uuid").uuid4().hex, "payload": {**draft, "action": "reject"}})
        assert response.ok
    browser.close()
report = {"actual_browser": True, "both_own_streams_observed": True,
          "cross_account_card_count": 0, "text_only_camera_disabled": True,
          "text_only_status": "accepted, no rendered claim"}
Path("reports/browser-contracts.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(json.dumps(report))
