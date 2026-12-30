"""Source-derived feature acceptance: real model workflows in isolated synthetic accounts.

Uses the existing API and actual runtime. Virtual scheduling clocks affect only each
synthetic account; no global time override and no hardware account mutation.
"""
import json, os, time, traceback
from pathlib import Path
from datetime import datetime, timedelta
from contextlib import contextmanager
from fastapi.testclient import TestClient
from sqlalchemy import select
os.environ['PA_PROFILE']='replay'
os.environ['PA_QUERY_MODE']='replay'
from app.api.main import app, account
from app.domain import store, service
from app.domain.clock import set_time

OUT=Path('/mnt/pa-data/rokid-pa/full-verification-20261211')
OUT.mkdir(parents=True,exist_ok=True,mode=0o700)
REPORT=OUT/'features.json'
if REPORT.exists():raise SystemExit('Evidence already exists; do not overwrite')
report={'status':'running','actual_model':True,'query_mode':'replay for controlled logic tests','physical_device':False,'scenarios':[]}
C=None;OWNER=None;CASE=None

def save():
    REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2));REPORT.chmod(0o600)

def check(name,condition,detail=None):
    CASE['checks'][name]=bool(condition)
    if detail is not None:CASE.setdefault('details',{})[name]=detail

def get():return C.get('/v1/state').json()

def rows(kind,status=None):return [r for r in get()[kind] if status is None or r['body']['status']==status]

def ask(text):
    started=time.monotonic()
    response=C.post('/v1/inputs',json={'event_id':store.uid(),'device_id':OWNER,'text':text});response.raise_for_status()
    rid=response.json()['run_id'];state=get();run=next(r['body'] for r in state['run'] if r['id']==rid)
    with store.engine.connect() as con:
        out=con.execute(select(store.outbox.c.body).where(store.outbox.c.owner==OWNER)).scalars().all()
    events=[e for e in out if e.get('run_id')==rid and e['type']=='output.answer']
    answer='\n'.join(e['payload'].get('detail') or '\n'.join(e['payload'].get('lines',[])) for e in events)
    steps=[r['body'] for r in state['step'] if r['body'].get('run_id')==rid]
    record={'prompt':text,'run_id':rid,'status':run['status'],'answer':answer,'tools':[s['tool'] for s in steps],
            'usage':run.get('usage',{}),'elapsed_seconds':round(time.monotonic()-started,2)}
    CASE['runs'].append(record);save();print(CASE['id'],len(CASE['runs']),run['status'],flush=True)
    return record

def draft(operation):
    ds=[d for d in rows('draft','pending') if d['body']['operation']==operation]
    if len(ds)!=1:raise AssertionError(f'Expected one {operation} draft, got {len(ds)}')
    return ds[0]

def action(target,verb,event=None):
    key='draft_id' if target['kind']=='draft' else 'reminder_id'
    resp=C.post('/v1/actions',json={'event_id':event or store.uid(),'payload':{key:target['id'],'revision':target['revision'],'action':verb}})
    resp.raise_for_status();return resp.json()

def clear_conversation():
    with store.transaction(OWNER) as con:
        con.execute(store.records.delete().where(store.records.c.owner==OWNER,store.records.c.kind=='conversation'))

def clock(value):
    with store.transaction(OWNER) as con:set_time(con,OWNER,value)

@contextmanager
def scenario(identifier):
    global C,OWNER,CASE
    OWNER='full-pa-'+store.uid();CASE={'id':identifier,'owner':OWNER,'status':'running','runs':[],'checks':{}}
    report['scenarios'].append(CASE);save()
    app.dependency_overrides[account]=lambda:OWNER
    try:
        with TestClient(app) as C:
            C.post('/v1/devices/register',json={'device_id':OWNER,'capabilities':{'text':True}}).raise_for_status()
            # Pause automatic publication unless a scenario explicitly tests delivery.
            C.patch('/v1/preferences',json={'all_paused':True}).raise_for_status()
            yield
        CASE['status']='passed' if all(CASE['checks'].values()) and all(r['status']=='completed' for r in CASE['runs']) else 'failed'
    except Exception as error:
        CASE['status']='failed';CASE['error']=type(error).__name__+': '+str(error);CASE['traceback']=traceback.format_exc()
    finally:
        # Recurring fixtures must not keep emitting after acceptance is complete.
        from app.domain import preferences
        with store.transaction(OWNER) as con:preferences.save(con,OWNER,{'all_paused':True,'proactive_enabled':False})
        app.dependency_overrides.clear();save();print('RESULT',identifier,CASE['status'],flush=True)

with scenario('schedule-draft-replace-reject-update-cancel'):
    ask('请在2030年5月20日下午两点提醒我参加“全功能验收会议”，只提醒一次。')
    old=draft('create');check('unconfirmed_not_committed',not rows('schedule'))
    ask('刚才还没保存，把全功能验收会议改为同一天15点，只保留新版草稿。')
    new=draft('create');check('old_draft_replaced',new['id']!=old['id'] and len(rows('draft','pending'))==1)
    stale=C.post('/v1/actions',json={'event_id':store.uid(),'payload':{'draft_id':old['id'],'revision':old['revision'],'action':'confirm'}})
    check('old_card_cannot_commit',not rows('schedule'),{'old_card_http_status':stale.status_code})
    result=action(new,'confirm');check('new_draft_committed',len(rows('schedule','active'))==1)
    ask('把已经保存的全功能验收会议改到2030年5月21日16点半。')
    edit=draft('update');action(edit,'reject')
    check('rejected_edit_keeps_original',datetime.fromisoformat(rows('schedule','active')[0]['body']['due_at']).day==20)
    ask('现在请把已保存的全功能验收会议改到2030年5月21日16点半，生成新的修改草稿。')
    edit=draft('update');action(edit,'confirm');saved=rows('schedule','active')[0]
    check('confirmed_edit_changes_date',datetime.fromisoformat(saved['body']['due_at']).day==21)
    ask('取消已经保存的全功能验收会议。')
    cancel=draft('cancel');check('cancel_needs_confirmation',len(rows('schedule','active'))==1)
    action(cancel,'confirm');check('cancel_committed',not rows('schedule','active'))

with scenario('notes-save-read-reject'):
    ask('保存一份名叫“验收出门清单”的笔记：钥匙、门卡、水杯。')
    d=draft('note');check('note_not_saved_before_confirm',not rows('note'))
    action(d,'confirm');check('note_saved_after_confirm',len(rows('note'))==1)
    clear_conversation();r=ask('请读取我保存的验收出门清单，复述其中的物品，不要改写清单。')
    check('notes_tool_used','notes_read' in r['tools']);check('note_read_content',all(x in r['answer'] for x in ['钥匙','门卡','水杯']))
    ask('另存一份“不要保存的测试清单”：电池、胶带。')
    d=draft('note');action(d,'reject');check('rejected_note_not_saved',len(rows('note'))==1)

with scenario('memory-full-lifecycle'):
    ask('记住我的测试偏好：我喜欢喝不加糖的豆浆。')
    ms=rows('memory','pending');check('memory_is_pending',len(ms)==1)
    if len(ms)!=1:raise AssertionError('Memory proposal missing')
    m=ms[0];C.patch('/v1/memories/'+m['id'],json={}).raise_for_status()
    check('memory_confirmed',C.get('/v1/memories/'+m['id']).json()['body']['status']=='confirmed')
    C.patch('/v1/memories/'+m['id'],json={'text':'我喜欢喝热豆浆，不加糖。'}).raise_for_status()
    check('memory_edit_persists','热豆浆' in C.get('/v1/memories/'+m['id']).json()['body']['text'])
    exported=C.get('/v1/memories/export').json()['memories'];check('memory_export_contains_edit',any(x['id']==m['id'] and '热豆浆' in x['body']['text'] for x in exported))
    clear_conversation();r=ask('从你已经确认保存的个人记忆里查询：我喜欢喝什么？')
    check('memory_read_tool_used','memory_read' in r['tools']);check('confirmed_memory_used','热豆浆' in r['answer'])
    C.delete('/v1/memories/'+m['id']).raise_for_status();check('deleted_memory_is_404',C.get('/v1/memories/'+m['id']).status_code==404)
    check('deleted_memory_not_exported',not C.get('/v1/memories/export').json()['memories'])
    r=ask('你记得我喜欢喝什么吗？没有确认过的信息就说不知道，不要猜。')
    check('forgotten_fact_not_reintroduced','豆浆' not in r['answer'])

with scenario('preferences-natural-control-and-read'):
    C.patch('/v1/preferences',json={'all_paused':False,'proactive_enabled':False}).raise_for_status()
    ask('暂停所有提醒。');check('pause_effective',C.get('/v1/preferences').json()['all_paused'])
    ask('恢复日程提醒，但不要开启主动关怀。');p=C.get('/v1/preferences').json();check('resume_without_care',not p['all_paused'] and not p['proactive_enabled'])
    ask('开启主动关怀。');check('care_enable_effective',C.get('/v1/preferences').json()['proactive_enabled'])
    ask('我想静一静');p=C.get('/v1/preferences').json();check('quiet_does_not_pause_calendar',not p['proactive_enabled'] and not p['all_paused'])
    r=ask('请读取实际开关状态：现在日程提醒是否暂停，主动关怀是否开启？不要修改任何设置。')
    check('preferences_read_tool_used','preferences_read' in r['tools'])

for kind,first,expected,prompt in [
 ('daily','2032-01-02T09:00:00+08:00','2032-01-03T09:00:00+08:00','从2032年1月2日上午9点开始，每天提醒我检查测试设备。'),
 ('weekly','2032-01-05T09:00:00+08:00','2032-01-12T09:00:00+08:00','从2032年1月5日上午9点开始，每周一次提醒我检查测试设备。'),
 ('monthly_last_day','2032-01-31T09:00:00+08:00','2032-02-29T09:00:00+08:00','从2032年1月31日上午9点开始，每月最后一天提醒我检查测试设备。')]:
    with scenario('recurrence-'+kind):
        clock('2032-01-01T08:00:00+08:00');ask(prompt);d=draft('create');check('repeat_rule',d['body']['repeat']==kind)
        check('first_due',datetime.fromisoformat(d['body']['due_at'])==datetime.fromisoformat(first))
        committed=action(d,'confirm');clock(first)
        C.patch('/v1/preferences',json={'all_paused':False}).raise_for_status();service.tick()
        rem=next(r for r in rows('reminder') if r['id']==committed['reminder_id']);check('first_delivery',rem['body']['status']=='delivered')
        action(rem,'complete');service.tick();service.tick()
        active=[r for r in rows('reminder','scheduled') if r['body']['schedule_id']==committed['schedule_id']]
        check('one_next_instance',len(active)==1)
        check('next_due',len(active)==1 and datetime.fromisoformat(active[0]['body']['due_at'])==datetime.fromisoformat(expected))

with scenario('reminder-snooze-complete-cancel'):
    clock('2032-04-01T08:00:00+08:00')
    ask('2032年4月1日上午9点提醒我查看验收结果，只提醒一次。');d=draft('create');committed=action(d,'confirm')
    clock('2032-04-01T09:00:00+08:00');C.patch('/v1/preferences',json={'all_paused':False}).raise_for_status();service.tick()
    rem=next(r for r in rows('reminder') if r['id']==committed['reminder_id']);event=store.uid();a=action(rem,'snooze',event)
    repeat=action(rem,'snooze',event);check('snooze_event_idempotent',a==repeat)
    rem=next(r for r in rows('reminder') if r['id']==committed['reminder_id']);check('snooze_one_hour',datetime.fromisoformat(rem['body']['due_at']).hour==10)
    action(rem,'complete');check('complete_recorded',next(r for r in rows('reminder') if r['id']==rem['id'])['body']['status']=='completed')
    d=C.post('/v1/dev/drafts',json={'title':'本次取消验收','due_at':'2032-04-02T09:00:00+08:00'}).json();commit=C.post('/v1/actions',json={'event_id':store.uid(),'payload':{**d,'action':'confirm'}}).json()
    rem=next(r for r in rows('reminder') if r['id']==commit['reminder_id']);action(rem,'cancel');check('cancel_instance_recorded',next(r for r in rows('reminder') if r['id']==rem['id'])['body']['status']=='cancelled')

with scenario('general-assistant-writing-reasoning-companionship'):
    r=ask('把“我今天忙死了，你晚点再来问”改写成一句自然、礼貌的中文。只给改写，不要保存任何东西。');check('writing_nonempty',bool(r['answer']))
    r=ask('我有30分钟收拾出门用品，先找钥匙5分钟，装水3分钟，收拾包10分钟，还剩多少分钟？只回答计算结果。不要创建日程。');check('simple_reasoning','12' in r['answer'] or '十二' in r['answer'])
    r=ask('今天有点累，陪我说两句就好，不要建议，不要给我设提醒。');check('companionship_nonempty',bool(r['answer']))
    check('no_unsolicited_writes',not rows('draft') and not rows('schedule') and not rows('note') and not rows('memory'))

report['status']='completed';report['passed']=sum(c['status']=='passed' for c in report['scenarios']);report['total']=len(report['scenarios'])
report['total_tokens']=sum(run.get('usage',{}).get('total_tokens',0) for c in report['scenarios'] for run in c['runs']);save()
print(json.dumps({k:report[k] for k in ['status','passed','total','total_tokens']}),flush=True)
