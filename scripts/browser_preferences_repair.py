"""Actual Chrome verifies settings chat results on phone and glasses views; no model calls."""
import json
import uuid
from pathlib import Path
from playwright.sync_api import sync_playwright
path=Path('reports/repair-browser-preferences.json')
assert not path.exists()
report={'status':'running','real_browser':True,'provider_calls':0,'checks':{}}
path.write_text(json.dumps(report))
with sync_playwright() as p:
    browser=p.chromium.launch(executable_path='/usr/bin/google-chrome',headless=True,args=['--disable-dev-shm-usage'])
    context=browser.new_context()
    headers={'Authorization':'Bearer demo-empty-local'}
    def get(endpoint):
        r=context.request.get('http://127.0.0.1:8787'+endpoint,headers=headers);assert r.ok;return r.json()
    def patch(body):
        r=context.request.patch('http://127.0.0.1:8787/v1/preferences',headers=headers,data=body);assert r.ok;return r.json()
    original=get('/v1/preferences');before=get('/v1/state')['schedule']
    try:
        patch({'all_paused':False,'proactive_enabled':True})
        pages=[context.new_page(),context.new_page()]
        for page,url in zip(pages,['http://127.0.0.1:8787','http://127.0.0.1:8787/?role=glasses']):
            page.goto(url);page.locator('#user').select_option('empty');page.locator('#connect').click()
            page.locator('#connection').filter(has_text='已连接').wait_for()
        phone=pages[0]
        phone.locator('#input').fill('之后不要主动问候我了，原来的日程提醒继续。')
        phone.locator('#chat button').last.click()
        for page in pages:
            page.wait_for_function("document.getElementById('care').textContent==='开启主动关心' && document.getElementById('pause').textContent==='全部暂停'",timeout=20000)
        report['checks']['care_off_both_views']=not get('/v1/preferences')['proactive_enabled']
        phone.locator('#pause').click()
        phone.wait_for_function("document.getElementById('pause').textContent==='恢复提醒'")
        phone.locator('#input').fill('继续给我发之前的日程提醒，但不要开启主动陪聊。')
        phone.locator('#chat button').last.click()
        for page in pages:
            page.wait_for_function("document.getElementById('care').textContent==='开启主动关心' && document.getElementById('pause').textContent==='全部暂停'",timeout=20000)
        state=get('/v1/preferences')
        report['checks']['resume_without_enabling_care']=not state['all_paused'] and not state['proactive_enabled']
        report['checks']['schedules_unchanged']=get('/v1/state')['schedule']==before
        directory=Path('/mnt/pa-data/rokid-pa/repair-20261211/browser');directory.mkdir(exist_ok=True)
        for i,page in enumerate(pages):page.screenshot(path=str(directory/f'preferences-{i}.png'),full_page=True)
        report['screenshots']=str(directory)
        assert all(report['checks'].values())
        report['status']='passed'
    finally:
        patch(original)
        report['original_preferences_restored']=get('/v1/preferences')==original
        path.write_text(json.dumps(report,ensure_ascii=False,indent=2))
        browser.close()
print(json.dumps(report,ensure_ascii=False))
