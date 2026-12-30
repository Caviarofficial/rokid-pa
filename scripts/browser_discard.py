"""Chrome dual-end invalidation check; scripted tools, no provider requests."""
import json
import uuid
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from playwright.sync_api import sync_playwright

path = Path("reports/browser-discard.json")
report = {"status": "running", "real_browser": True, "model": "explicit replay_tools, zero provider calls", "checks": {}}
def save():
    p = path.with_suffix(".pending")
    p.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    p.replace(path)
save()
try:
    with sync_playwright() as p:
        browser = p.chromium.launch(executable_path="/usr/bin/google-chrome", headless=True,
                                    args=["--disable-dev-shm-usage"])
        context = browser.new_context()
        pages = [context.new_page(), context.new_page()]
        for page, url in zip(pages, ["http://127.0.0.1:8787", "http://127.0.0.1:8787/?role=glasses"]):
            page.goto(url)
            page.locator("#user").select_option("bob")
            page.locator("#connect").click()
            page.locator("#connection").filter(has_text="已连接").wait_for()
        headers = {"Authorization": "Bearer demo-bob-local"}
        def request(endpoint, body=None):
            response = (context.request.post("http://127.0.0.1:8787"+endpoint, headers=headers, data=body)
                        if body is not None else context.request.get("http://127.0.0.1:8787"+endpoint, headers=headers))
            assert response.ok, response.status
            return response.json()
        baseline = request("/v1/state")
        device = "discard-browser-" + uuid.uuid4().hex
        title, note_title = "出发作废验证-"+uuid.uuid4().hex[:8], "保留清单-"+uuid.uuid4().hex[:8]
        request("/v1/devices/register", {"device_id": device, "capabilities": {"text": True}})
        first = request("/v1/inputs", {"event_id": uuid.uuid4().hex, "device_id": device, "text": "合成双端草稿测试", "replay_tools": [
            {"name": "reminder_propose", "arguments": {"title": title, "due_at": (datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()}},
            {"name": "note_propose", "arguments": {"title": note_title, "content": "身份证、取件码"}}]})
        report["run_ids"] = [first["run_id"]]
        save()
        deadline = time.monotonic() + 20
        while True:
            state = request("/v1/state")
            run = next(r for r in state["run"] if r["id"] == first["run_id"])
            if run["body"]["status"] != "running":
                assert run["body"]["status"] == "completed"
                break
            assert time.monotonic() < deadline, "creation run did not finish"
            time.sleep(.1)
        draft = next(d for d in state["draft"] if d["body"]["title"] == title)
        note = next(d for d in state["draft"] if d["body"]["title"] == note_title)
        selector = f'.card[data-target="{draft["id"]}"]'
        for page in pages:
            page.locator(selector).get_by_role("button", name="确认保存", exact=True).wait_for(timeout=15000)
        report["checks"]["old_confirmation_visible_both_ends"] = True
        retired = request("/v1/inputs", {"event_id": uuid.uuid4().hex, "device_id": device, "text": "作废这份未确认的出发草稿，保留清单", "replay_tools": [
            {"name": "draft_discard", "arguments": {"draft_id": draft["id"], "revision": draft["revision"]}}]})
        for page in pages:
            page.wait_for_function("""id => {
                const state=JSON.parse(document.getElementById('state').textContent);
                const row=state.draft.find(d=>d.id===id);
                const card=document.querySelector(`.card[data-target="${id}"]`);
                return row?.body.status==='rejected' && card && !card.querySelector('button');
            }""", arg=draft["id"], timeout=15000)
            page.locator(f'#cards .card[data-target="{note["id"]}"]').get_by_role(
                "button", name="确认保存", exact=True).wait_for(timeout=15000)
        report["checks"].update(old_buttons_removed_without_manual_refresh=True, checklist_still_confirmable_both_ends=True)
        stale = request("/v1/actions", {"event_id": uuid.uuid4().hex, "payload": {
            "draft_id": draft["id"], "revision": draft["revision"], "action": "confirm"}})
        state = request("/v1/state")
        report["checks"]["stale_confirmation_cannot_save"] = stale["status"] == "rejected" and state["schedule"] == baseline["schedule"]
        report["checks"]["original_checklist_unchanged"] = next(d for d in state["draft"] if d["id"] == note["id"]) == note
        # Clean up this synthetic note without touching pre-existing data.
        request("/v1/actions", {"event_id": uuid.uuid4().hex, "payload": {
            "draft_id": note["id"], "revision": note["revision"], "action": "reject"}})
        report.update(run_ids=[first["run_id"], retired["run_id"]], stale_card_result=stale)
        assert all(report["checks"].values())
        browser.close()
    report["status"] = "passed"
except Exception as error:
    report.update(status="failed", error_type=type(error).__name__)
    raise
finally:
    save()
print(json.dumps(report, ensure_ascii=False))
