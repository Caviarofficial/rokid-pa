"""Real browser verifies two software endpoints and a system-clock reminder."""
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from playwright.sync_api import sync_playwright

title = "双端验证-" + uuid.uuid4().hex[:6]
errors = []
with sync_playwright() as p:
    browser = p.chromium.launch(executable_path="/usr/bin/google-chrome",
                               headless=True, args=["--disable-dev-shm-usage"])
    context = browser.new_context()
    phone = context.new_page()
    glasses = context.new_page()
    for page, url in [(phone, "http://127.0.0.1:8787"), (glasses, "http://127.0.0.1:8787/?role=glasses")]:
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(url)
        page.locator("#connect").click()
        page.locator("#connection").filter(has_text="已连接").wait_for()
    due = (datetime.now(timezone.utc) + timedelta(seconds=8)).isoformat()
    result = context.request.post("http://127.0.0.1:8787/v1/dev/drafts",
        headers={"Authorization": "Bearer demo-alice-local"},
        data={"title": title, "due_at": due})
    assert result.ok, result.text()
    draft = phone.locator(".card").filter(has_text=title).filter(has=phone.get_by_role("button", name="确认保存"))
    draft.first.wait_for()
    draft.first.get_by_role("button", name="确认保存").click()
    context.set_offline(True)
    phone.wait_for_function("document.getElementById('connection').textContent.includes('重连')", timeout=10000)
    context.set_offline(False)
    phone.locator("#connection").filter(has_text="已连接").wait_for()
    glasses.locator("#connection").filter(has_text="已连接").wait_for()
    reminder = glasses.locator(".card").filter(has_text=title).filter(has=glasses.get_by_role("button", name="完成", exact=True))
    reminder.first.wait_for(timeout=20000)
    reminder.first.get_by_role("button", name="完成", exact=True).click()
    phone.locator("#refresh").click()
    phone.wait_for_function("""title => {
      const state=JSON.parse(document.getElementById('state').textContent);
      return state.reminder.some(r=>r.body.title===title && r.body.status==='completed');
    }""", arg=title)
    state = json.loads(phone.locator("#state").text_content())
    matched = [r for r in state["reminder"] if r["body"]["title"] == title]
    assert len(matched) == 1 and matched[0]["body"]["status"] == "completed"
    assert not errors, errors
    Path("reports").mkdir(exist_ok=True)
    phone.screenshot(path="reports/phone-smoke.png", full_page=True)
    glasses.screenshot(path="reports/glasses-smoke.png", full_page=True)
    report = {"status": "passed", "system_clock_delivery": True, "two_endpoints": True,
              "single_completed_instance": True, "offline_recovered": True, "browser_errors": errors}
    Path("reports/browser-smoke.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps(report, ensure_ascii=False))
    browser.close()
