"""Real API protocol acceptance in a synthetic account.

Tool scripts and seeded run states are explicit fixtures. Continuation calls the
actual model, but the initial failed/running records are not real provider failures.
"""
import io,json,uuid,os
from pathlib import Path
from fastapi.testclient import TestClient
from sqlalchemy import select
from PIL import Image
os.environ['PA_PROFILE']='replay'
os.environ['PA_QUERY_MODE']='replay'
from app.api.main import app,account
from app.domain import store,preferences
from app.domain.private_data import seal
from app.harness.tools import execute
root=Path('/mnt/pa-data/rokid-pa/full-verification-20261211')
owner='protocol-'+store.uid();holder={'owner':owner};checks={};details={}
app.dependency_overrides[account]=lambda:holder['owner']
def check(name,value,detail=None):
 checks[name]=bool(value)
 if detail is not None:details[name]=detail
try:
 with TestClient(app) as c:
  registration={'device_id':owner,'capabilities':{'text':True,'rendered_receipt':False}}
  check('device_registration',c.post('/v1/devices/register',json=registration).is_success)
  check('protocol_version',c.get('/v1/protocol').json()['versions']==[1])
  check('reject_unknown_wire_version',c.post('/v1/devices/register',json={**registration,'v':2}).status_code==422)
  check('reject_unknown_wire_fields',c.post('/v1/devices/register',json={**registration,'owner':'other'}).status_code==422)
  event=store.uid();body={'event_id':event,'device_id':owner,'text':'协议重放测试','replay_tools':[{'name':'clock','arguments':{}}]}
  first=c.post('/v1/inputs',json=body);first.raise_for_status();second=c.post('/v1/inputs',json=body)
  check('input_idempotency',first.json()==second.json())
  check('input_conflict',c.post('/v1/inputs',json={**body,'text':'不同内容'}).status_code==409)
  check('unbound_input_rejected',c.post('/v1/inputs',json={**body,'event_id':store.uid(),'device_id':'unbound'}).status_code==403)
  with store.transaction(owner) as con:
   message=store.emit(con,owner,{'type':'output.answer','payload':{'lines':['协议专用输出']}})
  store.publish_outbox()
  check('message_retrieval',c.get('/v1/messages/'+message).is_success)
  receipt={'device_id':owner,'message_id':message,'status':'accepted'}
  check('accepted_receipt',c.post('/v1/receipts',json=receipt).is_success)
  c.post('/v1/receipts',json=receipt).raise_for_status()
  with store.engine.connect() as con:count=sum(x['body']['message_id']==message for x in store.listing(con,owner,'receipt'))
  check('receipt_deduplicated',count==1)
  check('cannot_claim_rendered',c.post('/v1/receipts',json={**receipt,'status':'rendered'}).status_code==422)
  picture=io.BytesIO();Image.new('RGB',(16,16),'blue').save(picture,format='PNG')
  uploaded=c.post('/v1/media',files={'file':('test.png',picture.getvalue(),'image/png')});uploaded.raise_for_status();media=uploaded.json()['media_ref']
  check('image_upload',bool(media))
  check('invalid_image_rejected',c.post('/v1/media',files={'file':('bad.png',b'not an image','image/png')}).status_code==415)
  check('invalid_audio_rejected',c.post('/v1/transcribe',files={'file':('bad.wav',b'not WAV','audio/wav')}).status_code==415)
  holder['owner']=owner+'-foreign'
  check('foreign_message_denied',c.get('/v1/messages/'+message).status_code==404)
  check('foreign_media_delete_denied',c.delete('/v1/media/'+media).status_code==404)
  check('device_owner_cannot_change',c.post('/v1/devices/register',json=registration).status_code==409)
  holder['owner']=owner
  check('media_revocation',c.delete('/v1/media/'+media).is_success)
  patch={'quiet_start':23,'quiet_end':7,'timezone':'Asia/Tokyo','daily_limit':1}
  c.patch('/v1/preferences',json=patch).raise_for_status();settings=c.get('/v1/preferences').json()
  check('advanced_preferences_persist',all(settings[k]==v for k,v in patch.items()))
  check('invalid_quiet_hour_rejected',c.patch('/v1/preferences',json={'quiet_start':24}).status_code==422)
  check('care_daily_limit_above_two_rejected',c.patch('/v1/preferences',json={'daily_limit':3}).status_code==422)
  check('invalid_timezone_rejected',c.patch('/v1/preferences',json={'timezone':'Invalid/TestZone'}).status_code==422)
  virtual='2032-01-01T08:00:00+08:00'
  check('virtual_clock_api',c.post('/v1/dev/clock',json={'now':virtual}).json()['now']==virtual)
  check('clock_without_timezone_rejected',c.post('/v1/dev/clock',json={'now':'2032-01-01T08:00:00'}).status_code==422)
  check('virtual_clock_reset',c.post('/v1/dev/clock',json={'now':None}).json()['now'] is None)
  check('fault_injection_api',c.post('/v1/dev/faults',json={'provider_unavailable':True}).json()['provider_unavailable'])
  check('fault_injection_reset',not c.post('/v1/dev/faults',json={}).json()['provider_unavailable'])
  check('invalid_preferences_rejected',c.patch('/v1/preferences',json={'all_paused':'yes'}).status_code==422)
  with store.transaction(owner) as con:
   rid=store.put(con,owner,'run',{'status':'running','created_at':store.timestamp(),'source_encrypted':seal('暂停所有提醒')})
  check('preferences_update_tool',execute(owner,rid,'preferences_update',{'all_paused':True})['settings']['all_paused'])
  with store.transaction(owner) as con:
   row=store.get(con,owner,rid,'run');store.update(con,row,{**row['body'],'source_encrypted':seal('只读取设置，不要修改任何开关')})
  try:execute(owner,rid,'preferences_update',{'all_paused':False});denied=False
  except ValueError:denied=True
  check('preferences_tool_rejects_missing_user_authorization',denied and c.get('/v1/preferences').json()['all_paused'])
  d=c.post('/v1/dev/drafts',json={'title':'取消运行的待确认草稿','due_at':'2035-01-01T09:00:00+08:00'}).json()
  with store.transaction(owner) as con:
   row=store.get(con,owner,d['draft_id'],'draft');store.update(con,row,{**row['body'],'run_id':rid})
  cancel=c.post('/v1/runs/'+rid+'/cancel');cancel.raise_for_status();s=c.get('/v1/state').json()
  check('cancel_running_run',next(x for x in s['run'] if x['id']==rid)['body']['status']=='cancelled')
  check('cancel_invalidates_pending_draft',next(x for x in s['draft'] if x['id']==d['draft_id'])['body']['status']=='superseded')
  check('cancelled_run_cannot_continue',c.post('/v1/runs/'+rid+'/continue',json={'event_id':store.uid(),'device_id':owner}).status_code==409)
  with store.transaction(owner) as con:
   failed=store.put(con,owner,'run',{'status':'failed','created_at':store.timestamp(),'source_encrypted':seal('只回复“继续测试完成”，不要创建事项或记忆。')})
  continuation={'event_id':store.uid(),'device_id':owner}
  child=c.post('/v1/runs/'+failed+'/continue',json=continuation);child.raise_for_status();child_id=child.json()['run_id']
  again=c.post('/v1/runs/'+failed+'/continue',json=continuation);check('continuation_idempotent',again.json()==child.json())
  s=c.get('/v1/state').json();run=next(x['body'] for x in s['run'] if x['id']==child_id)
  check('continuation_actual_model_completed',run['status']=='completed');details['continuation_usage']=run.get('usage',{})
  terminal=c.post('/v1/runs/'+child_id+'/cancel');terminal.raise_for_status()
  holder['owner']=owner+'-foreign'
  check('foreign_run_cancel_denied',c.post('/v1/runs/'+child_id+'/cancel').status_code==404)
  check('foreign_run_continue_denied',c.post('/v1/runs/'+failed+'/continue',json=continuation).status_code==404)
  holder['owner']=owner
  actual=next(x['body']['status'] for x in c.get('/v1/state').json()['run'] if x['id']==child_id)
  check('cancel_terminal_run_reports_actual_state',terminal.json()['status']==actual,{'response':terminal.json(),'ledger_status':actual})
finally:
 app.dependency_overrides.clear()
 with store.transaction(owner) as con:preferences.save(con,owner,{'all_paused':True,'proactive_enabled':False})
 report={'status':'completed','owner':owner,'checks':checks,'details':details,'passed':sum(checks.values()),'total':len(checks),
         'physical_device':False,'fixtures':'scripted tools and seeded run states; continuation uses actual model'}
 path=root/os.getenv('PA_PROTOCOL_REPORT','protocol.json');path.write_text(json.dumps(report,ensure_ascii=False,indent=2));path.chmod(0o600)
 print(json.dumps(report,ensure_ascii=False),flush=True)
