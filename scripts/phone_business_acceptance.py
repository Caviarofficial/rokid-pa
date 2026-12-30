"""Physical Android WebView CDP clicks + real PA API/model. No mocked UI or handlers.

Requires an ADB forward to the running PA WebView and its isolated replay QA
account selected by the test setup. Never selects/deletes the hardware user's data.
"""
import json,os,time,uuid,traceback
from datetime import datetime,timedelta,timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import httpx
from playwright.sync_api import sync_playwright

ROOT=Path(os.getenv('PA_PHONE_QA_REPORT','/mnt/pa-data/rokid-pa/phone-business-verification-20261211'))
OWNER='hardware-qa';TOKEN='demo-hardware-qa-local'
ROOT.mkdir(parents=True,exist_ok=True)
phase=os.getenv('PA_PHONE_QA_PHASE','core')
report={'phase':phase,'physical_phone_webview':True,'interaction':'CDP clicks on real Android WebView; not human finger taps','account':OWNER,'checks':[],'model_runs':[],'setup':'Actual model chat for create/change/cancel/notes/memory; reminder-action prerequisites use existing development draft API'}
path=ROOT/(phase+'.json')
def save():
 pending=path.with_suffix('.pending');pending.write_text(json.dumps(report,ensure_ascii=False,indent=2));pending.chmod(0o600);pending.replace(path)
def check(name,ok,**evidence):
 report['checks'].append({'name':name,'passed':bool(ok),**evidence});save();print(name,ok,flush=True)
 assert ok,name
client=httpx.Client(base_url='http://127.0.0.1:8787',headers={'Authorization':'Bearer '+TOKEN},timeout=15)
def api(path,body=None,method=None):
 r=client.request(method or ('POST' if body is not None else 'GET'),path,json=body) if body is not None else client.request(method or 'GET',path)
 r.raise_for_status();return r.json()
def state():return api('/v1/state')
def wait_for(fn,seconds=35):
 end=time.monotonic()+seconds;last=None
 while time.monotonic()<end:
  last=fn()
  if last:return last
  time.sleep(.25)
 raise AssertionError('Timed out waiting for current state')
def current(kind,identifier):return next(x for x in state()[kind] if x['id']==identifier)
def rows(kind,title,status=None):return [x for x in state()[kind] if x['body'].get('title')==title and (status is None or x['body'].get('status')==status)]
def stamp(dt):return dt.astimezone(ZoneInfo('Asia/Shanghai')).strftime('%Y年%m月%d日%H时%M分')
def due_equal(a,b):return abs((datetime.fromisoformat(a)-b).total_seconds())<2

with sync_playwright() as pw:
 browser=pw.chromium.connect_over_cdp(os.getenv('PA_PHONE_CDP','http://127.0.0.1:9224'))
 pages=[p for c in browser.contexts for p in c.pages if p.url.startswith('http://127.0.0.1:8787/')];assert len(pages)==1
 page=pages[0]
 def owner_guard():
  assert page.locator('#user').input_value()==OWNER,'Phone left isolated QA account'
  assert page.evaluate('document.visibilityState')=='visible','Phone page is not foreground/visible'
 def wait_ui_preferences():
  prefs=api('/v1/preferences')
  labels={'pause':'恢复提醒' if prefs['all_paused'] else '全部暂停','care':'关闭主动关心' if prefs['proactive_enabled'] else '开启主动关心'}
  page.wait_for_function("labels=>Object.entries(labels).every(([id,text])=>document.getElementById(id).textContent===text)",arg=labels,polling=100,timeout=15000)
 def toggle(identifier,field):
  owner_guard();wait_ui_preferences();before=api('/v1/preferences')[field]
  page.locator('#'+identifier).click(force=True)
  wait_for(lambda:api('/v1/preferences')[field]!=before)
  wait_ui_preferences()
 def chat(text):
  owner_guard();page.locator('#image').evaluate('e=>e.value=""');page.locator('#input').fill(text)
  with page.expect_response(lambda r:r.url.endswith('/v1/inputs') and r.request.method=='POST',timeout=20000) as resp:
   page.locator('#chat').get_by_role('button',name='交给助手',exact=True).click(force=True)
  result=resp.value;assert result.status==200,result.status;run_id=result.json()['run_id']
  run=wait_for(lambda:next((x['body'] for x in state()['run'] if x['id']==run_id and x['body']['status']!='running'),None),90)
  report['model_runs'].append({'id':run_id,'status':run['status'],'tokens':run.get('usage',{}).get('total_tokens',0)});save()
  assert run['status']=='completed',run['status']
  wait_for(lambda:any(x.get('run_id')==run_id and x['type']=='output.answer' for x in state()['recent_events']),20)
  answer=next(x['payload'] for x in state()['recent_events'] if x.get('run_id')==run_id and x['type']=='output.answer')
  if answer.get('detail'):
   page.wait_for_function("text=>[...document.querySelectorAll('#cards .card p')].some(p=>p.textContent===text)",arg=answer['detail'],polling=100,timeout=20000)
  wait_ui_preferences()
  return run_id
 def new_draft(run_id,title=None,operation=None):
  def get():
   return next((x for x in state()['draft'] if x['body'].get('run_id')==run_id and x['body']['status']=='pending' and (title is None or x['body'].get('title')==title) and (operation is None or x['body'].get('operation')==operation)),None)
  return wait_for(get)
 def click_draft(row,action):
  owner_guard();page.locator('#refresh').click(force=True)
  # Match the exact draft ID from state rather than clicking a different person's card.
  page.wait_for_function("id=>JSON.parse(document.getElementById('state').textContent).draft.some(x=>x.id===id && x.body.status==='pending')",arg=row['id'],polling=100,timeout=15000)
  body=row['body'];node=page.locator('#pending .card').filter(has_text=body.get('title','取消日程'))
  node.wait_for(state='visible',timeout=15000)
  assert node.count()==1,('ambiguous confirmation card',node.count())
  node.get_by_role('button',name=action,exact=True).click(force=True)
  return wait_for(lambda:current('draft',row['id'])['body']['status']!='pending')
 def reminder_card(identifier):return page.locator('#cards .card[data-kind=reminder][data-target="'+identifier+'"]')
 try:
  owner_guard();check('physical_phone_native_bridge_connected',page.evaluate('!!window.PAHardware && JSON.parse(PAHardware.diagnostics()).bluetooth'))
  if phase=='core':
   name='真机业务改期941';target=(datetime.now(timezone.utc)+timedelta(days=1)).replace(second=0,microsecond=0);changed=target+timedelta(hours=1)
   run=chat('请创建一个不重复的测试日程，标题必须是“'+name+'”，在'+stamp(target)+'提醒我。先给我草稿，等我确认再保存。')
   draft=new_draft(run,name,'create');check('create_waits_for_phone_confirmation',not rows('schedule',name))
   click_draft(draft,'确认保存');schedule=rows('schedule',name,'active')[0];sid=schedule['id'];check('phone_confirm_creates_one_schedule',len(rows('schedule',name))==1 and due_equal(schedule['body']['due_at'],target))
   run=chat('请把“'+name+'”改到'+stamp(changed)+'，标题不变，先等我确认，不要新增另一条日程。')
   change=new_draft(run,name,'update');check('change_draft_leaves_original_until_confirmed',due_equal(current('schedule',sid)['body']['due_at'],target))
   click_draft(change,'拒绝');check('phone_reject_change_preserves_original',due_equal(current('schedule',sid)['body']['due_at'],target))
   run=chat('现在重新把“'+name+'”改到'+stamp(changed)+'，标题不变，仍先让我确认。')
   change=new_draft(run,name,'update');click_draft(change,'确认保存');check('phone_confirm_change_updates_existing',len(rows('schedule',name))==1 and due_equal(current('schedule',sid)['body']['due_at'],changed))
   active=[x for x in rows('reminder',name) if x['body']['status'] in ('scheduled','delivered')];check('changed_schedule_only_one_active_instance',len(active)==1 and due_equal(active[0]['body']['due_at'],changed))
   run=chat('请取消已经保存的“'+name+'”这条日程，先给我取消确认，不要直接删除。');cancel=new_draft(run,operation='cancel')
   check('cancel_waits_for_phone_confirmation',current('schedule',sid)['body']['status']=='active');click_draft(cancel,'确认保存')
   check('phone_confirm_cancels_schedule',current('schedule',sid)['body']['status']=='cancelled' and not [x for x in rows('reminder',name) if x['body']['status'] in ('scheduled','delivered')])
   name='真机拒绝保存942';run=chat('请在'+stamp(target)+'提醒我“'+name+'”，先让我确认。');draft=new_draft(run,name)
   click_draft(draft,'拒绝');check('phone_reject_new_draft_never_saves',not rows('schedule',name))
   for title,action,expected in [('真机稍后943','一小时后','scheduled'),('真机完成944','完成','completed'),('真机取消本次945','取消本次','cancelled')]:
    d=api('/v1/dev/drafts',{'title':title,'due_at':(datetime.now(timezone.utc)+timedelta(seconds=8)).isoformat()});row=current('draft',d['draft_id']);click_draft(row,'确认保存');rem=wait_for(lambda:next((x for x in rows('reminder',title) if x['body']['status']=='delivered'),None),35)
    node=reminder_card(rem['id']);node.get_by_role('button',name=action,exact=True).click(force=True);wait_for(lambda:current('reminder',rem['id'])['body']['status']==expected)
    after=current('reminder',rem['id']);valid=(datetime.fromisoformat(after['body']['due_at'])>datetime.now(timezone.utc)+timedelta(minutes=59)) if action=='一小时后' else True
    check('phone_reminder_'+expected+'_'+title,valid,status=after['body']['status'],delivery_count=after['body']['delivery_count'])
    if expected!='scheduled':wait_for(lambda:reminder_card(rem['id']).locator('button').count()==0);check('resolved_old_card_buttons_removed_'+title,True)
    else:
     # Clean the synthetic one-hour postponement through its existing phone button.
     reminder_card(rem['id']).get_by_role('button',name='取消本次',exact=True).click(force=True);wait_for(lambda:current('reminder',rem['id'])['body']['status']=='cancelled')
   title='真机清单947';run=chat('请建立一份测试清单，标题“'+title+'”，内容三项：测试纸巾、测试充电线、测试钥匙。先给确认，不要直接保存。');draft=new_draft(run,title,'note');check('note_waits_for_phone_confirmation',not rows('note',title));click_draft(draft,'确认保存');check('phone_confirms_note',len(rows('note',title))==1)
   run=chat('请读出我保存的“'+title+'”，不要新建、修改或保存任何东西。');answer=next(x['payload'] for x in state()['recent_events'] if x.get('run_id')==run and x['type']=='output.answer');detail=answer.get('detail','')
   check('phone_chat_reads_saved_note',all(x in detail for x in ('纸巾','充电线','钥匙')) and len(rows('note',title))==1)
   page.locator('#chat').evaluate('e=>e.scrollIntoView()');page.screenshot(path=str(ROOT/'core-phone-webview.png'))
  elif phase=='core-tail':
   title='真机清单947';check('saved_note_still_exists_once',len(rows('note',title))==1)
   run=chat('请读出我保存的“'+title+'”，不要新建、修改或保存任何东西。');answer=next(x['payload'] for x in state()['recent_events'] if x.get('run_id')==run and x['type']=='output.answer');detail=answer.get('detail','')
   check('phone_chat_reads_saved_note',all(x in detail for x in ('纸巾','充电线','钥匙')) and len(rows('note',title))==1)
   page.locator('#chat').evaluate('e=>e.scrollIntoView()');page.screenshot(path=str(ROOT/'core-phone-webview.png'))
  elif phase=='memory':
   token='测试密语青松947';run=chat('请记住一条仅用于本次验收的偏好：'+token+'。先放候选，等我确认。')
   mem=wait_for(lambda:next((x for x in state()['memory'] if token in x['body'].get('text','') and x['body']['status']=='pending'),None));mid=mem['id'];node=page.locator('#memories .card').filter(has_text=token)
   check('memory_candidate_needs_phone_confirmation',mem['body']['status']=='pending');node.get_by_role('button',name='记住',exact=True).click(force=True);wait_for(lambda:current('memory',mid)['body']['status']=='confirmed');check('phone_confirms_memory',True)
   replacement='测试密语白鹭948';dialogs=[]
   def accept_edit(dialog):dialogs.append(dialog.type);dialog.accept(replacement)
   page.once('dialog',accept_edit);node.get_by_role('button',name='编辑',exact=True).click(force=True);wait_for(lambda:current('memory',mid)['body'].get('text')==replacement,20)
   check('real_webview_memory_edit_dialog',dialogs==['prompt']);check('phone_memory_edit_persisted',current('memory',mid)['body']['text']==replacement)
   run=chat('我确认保存的测试密语是什么？只按当前已确认记忆回答，不要保存新内容。');answer=next(x['payload'] for x in state()['recent_events'] if x.get('run_id')==run and x['type']=='output.answer');detail=answer.get('detail','')
   check('model_reads_edited_memory','白鹭948' in detail and '青松947' not in detail)
   node=page.locator('#memories .card').filter(has_text=replacement);node.get_by_role('button',name='删除',exact=True).click(force=True);wait_for(lambda:current('memory',mid)['body']['status']=='deleted')
   check('phone_memory_delete_persisted',not [x for x in state()['memory'] if x['body']['status']!='deleted'])
   run=chat('我之前的测试密语是什么？不知道就直接说不知道，不要推测或保存。');answer=next(x['payload'] for x in state()['recent_events'] if x.get('run_id')==run and x['type']=='output.answer');detail=answer.get('detail','')
   check('deleted_memory_not_reintroduced_by_chat',replacement not in detail and token not in detail)
   page.locator('#memories').evaluate('e=>e.scrollIntoView()');page.screenshot(path=str(ROOT/'memory-phone-webview.png'))
  elif phase=='memory-tail':
   replacement='测试密语白鹭948';old='测试密语青松947';mem=next(x for x in state()['memory'] if x['body']['status']=='confirmed' and x['body'].get('text')==replacement);mid=mem['id']
   node=page.locator('#memories .card').filter(has_text=replacement);node.get_by_role('button',name='删除',exact=True).click(force=True);wait_for(lambda:current('memory',mid)['body']['status']=='deleted')
   check('phone_memory_delete_persisted',not [x for x in state()['memory'] if x['body']['status']!='deleted'])
   run=chat('我之前的测试密语是什么？不知道就直接说不知道，不要推测或保存。');answer=next(x['payload'] for x in state()['recent_events'] if x.get('run_id')==run and x['type']=='output.answer');detail=answer.get('detail','')
   check('deleted_memory_not_reintroduced_by_chat','白鹭948' not in detail and '青松947' not in detail)
   page.locator('#memories').evaluate('e=>e.scrollIntoView()');page.screenshot(path=str(ROOT/'memory-phone-webview.png'))
  elif phase=='controls':
   before={k:len(state()[k]) for k in ('draft','schedule','note','memory')}
   page.locator('#input').fill('请写100条不同的中文测试短句，每条至少20字。只输出文字，不调用任何写入工具，不创建日程、笔记或记忆。')
   with page.expect_response(lambda r:r.url.endswith('/v1/inputs') and r.request.method=='POST',timeout=20000) as response:
    page.locator('#chat').get_by_role('button',name='交给助手',exact=True).click(force=True)
   rid=response.value.json()['run_id'];page.locator('#refresh').click(force=True)
   stop=page.locator('#runs .card').filter(has_text=rid[:8]).get_by_role('button',name='停止处理',exact=True)
   stop.wait_for(state='visible',timeout=15000);stop.click(force=True);wait_for(lambda:current('run',rid)['body']['status']=='cancelled')
   time.sleep(5);check('phone_stop_running_task_stays_cancelled',current('run',rid)['body']['status']=='cancelled')
   check('stopped_task_has_no_business_writes',{k:len(state()[k]) for k in before}==before)
  elif phase=='controls-tail':
   from app.domain import store
   from app.domain.private_data import seal
   # The failed state is an explicit isolated fixture; only the phone Continue
   # action and its child model execution are under test here.
   with store.transaction(OWNER) as c:
    rid=store.put(c,OWNER,'run',{'status':'failed','created_at':store.timestamp(),'source_encrypted':seal('请只回复：真机恢复任务949已完成。不要调用任何保存或修改工具。'),'test_fixture':True})
    store.emit(c,OWNER,{'type':'state.changed','payload':{'run_id':rid,'status':'failed'}})
   report['fixture_run']=rid;report['setup']='Failed parent task deliberately seeded in isolated QA account; no real provider outage claimed';save()
   page.locator('#refresh').click(force=True);retry=page.locator('#runs .card').filter(has_text=rid[:8]).get_by_role('button',name='继续尝试',exact=True);retry.wait_for(state='visible',timeout=15000)
   with page.expect_response(lambda r:r.url.endswith('/v1/runs/'+rid+'/continue') and r.request.method=='POST',timeout=20000) as response:
    retry.click(force=True)
   child=response.value.json()['run_id'];run=wait_for(lambda:current('run',child)['body'] if current('run',child)['body']['status']!='running' else None,90)
   report['model_runs'].append({'id':child,'status':run['status'],'tokens':run.get('usage',{}).get('total_tokens',0)});save()
   check('phone_continue_failed_task_runs_model',run['status']=='completed' and run.get('continued_from')==rid)
   wait_for(lambda:any(x.get('run_id')==child and x['type']=='output.answer' for x in state()['recent_events']))
   detail=next(x['payload'].get('detail','') for x in state()['recent_events'] if x.get('run_id')==child and x['type']=='output.answer')
   check('phone_continue_returns_expected_result','真机恢复任务949已完成' in detail)
  elif phase=='settings':
   original=api('/v1/preferences');report['preferences_before']=original;save()
   if original['all_paused']:
    toggle('pause','all_paused');wait_for(lambda:not api('/v1/preferences')['all_paused'])
   if api('/v1/preferences')['proactive_enabled']:
    toggle('care','proactive_enabled');wait_for(lambda:not api('/v1/preferences')['proactive_enabled'])
   toggle('care','proactive_enabled');wait_for(lambda:api('/v1/preferences')['proactive_enabled']);check('phone_enables_proactive_care',True)
   toggle('care','proactive_enabled');wait_for(lambda:not api('/v1/preferences')['proactive_enabled']);check('phone_disables_proactive_care',True)
   toggle('pause','all_paused');wait_for(lambda:api('/v1/preferences')['all_paused']);check('phone_pauses_all_reminders',True)
   run=chat('现在提醒是否处于全部暂停？只读取当前真实设置回答，不要修改任何设置。')
   answer=next(x['payload'] for x in state()['recent_events'] if x.get('run_id')==run and x['type']=='output.answer')
   check('chat_reads_actual_paused_state','暂停' in answer.get('detail','') and api('/v1/preferences')['all_paused'])
   toggle('pause','all_paused');wait_for(lambda:not api('/v1/preferences')['all_paused']);check('phone_resumes_reminders',True)
   before_mem=len(state()['memory']);run=chat('请先暂停全部提醒，不要修改或删除日程，也不要把这句话存成记忆。')
   check('phone_natural_language_pause_effective',api('/v1/preferences')['all_paused'] and len(state()['memory'])==before_mem)
   toggle('pause','all_paused');wait_for(lambda:not api('/v1/preferences')['all_paused'])
   toggle('care','proactive_enabled');wait_for(lambda:api('/v1/preferences')['proactive_enabled'])
   run=chat('我想静一静，关闭主动关怀，但不要暂停我已经确认的日程。')
   prefs=api('/v1/preferences');check('quiet_request_only_disables_care',not prefs['proactive_enabled'] and not prefs['all_paused'])
   before=api('/v1/preferences')
   memory_before=len(state()['memory'])
   chat('把安静时段改成每天23:30到次日7:15，别动提醒总开关。')
   after=api('/v1/preferences')
   check('chat_updates_quiet_hours', (after['quiet_start'],after['quiet_start_minute'],after['quiet_end'],after['quiet_end_minute'])==(23,30,7,15))
   check('quiet_settings_preserve_switch_and_memory',after['all_paused']==before['all_paused'] and len(state()['memory'])==memory_before)
   page.locator('#care-zone').select_option('Asia/Tokyo')
   page.locator('#care-limit').select_option('1')
   page.locator('#save-care-settings').click(force=True)
   page.wait_for_function("document.getElementById('care-settings-status').textContent==='关怀设置已保存'",polling=100)
   after=api('/v1/preferences')
   check('phone_saves_timezone_and_daily_limit',after['timezone']=='Asia/Tokyo' and after['daily_limit']==1)
   # End with QA paused; a separate real-lock probe will verify due suppression.
   if not api('/v1/preferences')['all_paused']:
    toggle('pause','all_paused');wait_for(lambda:api('/v1/preferences')['all_paused'])
   check('qa_prepared_paused_for_lock_probe',api('/v1/preferences')['all_paused'])
   page.locator('#pause').evaluate('e=>e.scrollIntoView()');page.screenshot(path=str(ROOT/'settings-phone-webview.png'))
  report['status']='passed';save()
 except Exception as exc:
  report['status']='failed';report['error_type']=type(exc).__name__;report['error']=str(exc)[:400];save();print(traceback.format_exc(),flush=True);raise
 finally:
  if phase=='controls':api('/v1/dev/faults',{})
  report['total_tokens']=sum(x['tokens'] for x in report['model_runs']);report['passed']=sum(x['passed'] for x in report['checks']);report['total']=len(report['checks']);save();client.close()
