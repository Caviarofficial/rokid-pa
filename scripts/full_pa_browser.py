"""Actual Chrome + actual API in a temporary local listener with a synthetic account.

The authentication owner is overridden only in this isolated process. Business
handlers, persistent database, worker dispatch and UI actions are unchanged.
"""
import json,socket,threading,time,os
from datetime import datetime,timedelta,timezone
from pathlib import Path
import httpx,uvicorn
from playwright.sync_api import sync_playwright
os.environ['PA_PROFILE']='replay'
os.environ['PA_QUERY_MODE']='replay'
from app.api.main import app,account
from app.domain import store,preferences
from app.domain.private_data import seal
ROOT=Path('/mnt/pa-data/rokid-pa/full-verification-20261211')
owner='browser-full-'+store.uid();app.dependency_overrides[account]=lambda:owner
with store.transaction(owner) as con:
    memory=store.put(con,owner,'memory',{'status':'pending','encrypted':seal('合成偏好：测试颜色蓝色')})
    preferences.save(con,owner,{'all_paused':False,'proactive_enabled':False})
sock=socket.socket();sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
server=uvicorn.Server(uvicorn.Config(app,host='127.0.0.1',port=port,log_level='error'))
thread=threading.Thread(target=lambda:server.run(sockets=[sock]),daemon=True);thread.start()
for _ in range(100):
 if server.started:break
 time.sleep(.05)
base=f'http://127.0.0.1:{port}';checks={};errors=[];finished=False
try:
 with sync_playwright() as p, httpx.Client(base_url=base,timeout=10) as client:
  browser=p.chromium.launch(executable_path='/usr/bin/google-chrome',headless=True,args=['--disable-dev-shm-usage'])
  page=browser.new_page(accept_downloads=True);page.on('pageerror',lambda e:errors.append(str(e)))
  page.goto(base);page.locator('#user').evaluate('(e,owner)=>{e.add(new Option("合成界面验收",owner));e.value=owner}',owner)
  page.locator('#connect').click();page.locator('#connection').filter(has_text='已连接').wait_for()
  node=page.locator('#memories .card').filter(has_text='合成偏好')
  node.get_by_role('button',name='记住',exact=True).click();page.wait_for_function("document.getElementById('memories').textContent.includes('已确认')")
  checks['memory_confirm_button']=client.get('/v1/memories/'+memory).json()['body']['status']=='confirmed'
  page.once('dialog',lambda d:d.accept('合成偏好：测试颜色绿色'))
  node.get_by_role('button',name='编辑',exact=True).click();page.wait_for_function("document.getElementById('memories').textContent.includes('测试颜色绿色')")
  checks['memory_edit_prompt']=client.get('/v1/memories/'+memory).json()['body']['text']=='合成偏好：测试颜色绿色'
  with page.expect_download() as download:page.locator('#export-memory').click()
  exported=ROOT/'memory-browser-export.json';download.value.save_as(str(exported));exported.chmod(0o600)
  data=json.loads(exported.read_text());checks['memory_download_contains_edit']=any('绿色' in x['body']['text'] for x in data['memories'])
  node.get_by_role('button',name='删除',exact=True).click();page.wait_for_function("document.querySelectorAll('#memories .card').length===0")
  checks['memory_delete_button']=client.get('/v1/memories/'+memory).status_code==404
  for name,verb in [('界面稍后验收','snooze'),('界面取消验收','cancel'),('界面完成验收','complete')]:
   due=(datetime.now(timezone.utc)+timedelta(seconds=4)).isoformat()
   d=client.post('/v1/dev/drafts',json={'title':name,'due_at':due});d.raise_for_status()
   card=page.locator('#pending .card').filter(has_text=name);card.wait_for();card.get_by_role('button',name='确认保存',exact=True).click()
   expected={'snooze':'一小时后','cancel':'取消本次','complete':'完成'}[verb]
   message=page.locator('#cards .card').filter(has_text=name).filter(has=page.get_by_role('button',name=expected,exact=True)).first
   message.wait_for(timeout=20000);message.get_by_role('button',name=expected,exact=True).click()
   expected_status={'snooze':'scheduled','cancel':'cancelled','complete':'completed'}[verb]
   page.wait_for_function("arg=>JSON.parse(document.getElementById('state').textContent).reminder.some(r=>r.body.title===arg.title && r.body.status===arg.status)",arg={'title':name,'status':expected_status})
   state=client.get('/v1/state').json();rem=next(x for x in state['reminder'] if x['body']['title']==name)
   checks[verb+'_button']=rem['body']['status']=={'snooze':'scheduled','cancel':'cancelled','complete':'completed'}[verb]
   if verb=='snooze':checks['snooze_changes_due']=datetime.fromisoformat(rem['body']['due_at'])>datetime.now(timezone.utc)+timedelta(minutes=59)
  name='界面拒绝验收';client.post('/v1/dev/drafts',json={'title':name,'due_at':(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat()}).raise_for_status()
  card=page.locator('#pending .card').filter(has_text=name);card.wait_for();card.get_by_role('button',name='拒绝',exact=True).click()
  page.wait_for_function("name=>!document.getElementById('pending').textContent.includes(name)",arg=name)
  checks['reject_button']=not any(x['body']['title']==name for x in client.get('/v1/state').json()['schedule'])
  page.locator('#care').click();page.wait_for_function("document.getElementById('care').textContent==='关闭主动关心'")
  checks['care_toggle_persisted']=client.get('/v1/preferences').json()['proactive_enabled']
  page.locator('#pause').click();page.wait_for_function("document.getElementById('pause').textContent==='恢复提醒'")
  checks['pause_toggle_persisted']=client.get('/v1/preferences').json()['all_paused']
  page.locator('#pause').click();page.wait_for_function("document.getElementById('pause').textContent==='全部暂停'")
  checks['resume_toggle_persisted']=not client.get('/v1/preferences').json()['all_paused']
  checks['no_page_errors']=not errors
  assert all(checks.values()),checks
  browser.close();finished=True
finally:
 with store.transaction(owner) as con:preferences.save(con,owner,{'all_paused':True,'proactive_enabled':False})
 server.should_exit=True;thread.join(timeout=5);app.dependency_overrides.clear()
 report={'status':'passed' if finished else 'failed','actual_chrome':True,'actual_api_and_worker':True,'physical_phone':False,'synthetic_owner':owner,'checks':checks,'errors':errors,'passed':sum(checks.values()),'total':len(checks)}
 (ROOT/'browser-all-functions-fixed.json').write_text(json.dumps(report,ensure_ascii=False,indent=2));print(json.dumps(report),flush=True)
