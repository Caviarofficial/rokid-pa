"""Independent running worker delivers month-end occurrence then advances to March."""
import json
import time
from pathlib import Path
from app.domain import store, service, preferences
from app.domain.clock import set_time

path=Path('reports/repair-month-end-worker.json');assert not path.exists()
owner='month-worker-'+store.uid()
report={'status':'running','synthetic_owner':owner,'real_separate_worker':True,'provider_calls':0}
path.write_text(json.dumps(report))
try:
    with store.transaction(owner) as c:
        set_time(c,owner,'2028-02-29T20:00:00+08:00')
        preferences.save(c,owner,{'all_paused':False,'proactive_enabled':False})
    draft=service.draft(owner,{'title':'合成闰年月底结账','due_at':'2028-02-29T20:00:00+08:00',
                             'repeat':'monthly_last_day'},store.uid())
    saved=service.action(owner,store.uid(),{**draft,'action':'confirm'})
    deadline=time.monotonic()+40
    while True:
        with store.engine.connect() as c:r=store.get(c,owner,saved['reminder_id'])['body']
        if r['status']=='delivered':break
        assert time.monotonic()<deadline,'separate worker did not deliver'
        time.sleep(.2)
    report['delivered']=r
    service.action(owner,store.uid(),{'reminder_id':saved['reminder_id'],'action':'complete'})
    deadline=time.monotonic()+40
    while True:
        with store.engine.connect() as c:
            reminders=store.listing(c,owner,'reminder')
        future=[r for r in reminders if r['body']['status']=='scheduled']
        if future:break
        assert time.monotonic()<deadline,'separate worker did not advance'
        time.sleep(.2)
    assert len(future)==1 and future[0]['body']['due_at']=='2028-03-31T20:00:00+08:00'
    report['next_instance']=future[0]['body'];report['status']='passed'
finally:
    with store.transaction(owner) as c:preferences.save(c,owner,{'all_paused':True})
    if 'saved' in locals():
        cancel=service.draft(owner,{'operation':'cancel','schedule_id':saved['schedule_id']},store.uid())
        service.action(owner,store.uid(),{**cancel,'action':'confirm'})
        report['synthetic_schedule_cancelled']=True
    path.write_text(json.dumps(report,ensure_ascii=False,indent=2))
print('Actual worker month-end delivery and March advancement:',report['status'])
