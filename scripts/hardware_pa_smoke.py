"""Actual HTTP/model smoke in the explicit hardware account; no fake device receipts."""
import json, time, uuid, urllib.request
from pathlib import Path
BASE='http://127.0.0.1:8787'
HEADERS={'Authorization':'Bearer demo-hardware-local','Content-Type':'application/json'}
ROOT=Path('/mnt/pa-data/rokid-pa/cxrl-bridge-20261211/private-logs')
REPORT=ROOT/('pa-live-smoke-'+uuid.uuid4().hex[:8]+'.json')
def api(path, body=None, method=None):
    request=urllib.request.Request(BASE+path, headers=HEADERS, data=json.dumps(body).encode() if body is not None else None,method=method or ('POST' if body is not None else 'GET'))
    with urllib.request.urlopen(request,timeout=20) as response:return json.load(response)
health=api('/health')
report={'actual_model':True,'device_rendering':'pending human confirmation','query_mode':health.get('query_mode'),'query_sources':health.get('query_configuration'),'cases':[]}
def save():
    REPORT.write_text(json.dumps(report,ensure_ascii=False,indent=2));REPORT.chmod(0o600)
api('/v1/devices/register',{'device_id':'hardware-phone','capabilities':{'text':True,'audio':True,'rendered_receipt':False}})
for name,prompt in [
 ('chat','这是眼镜PA联调。请只回复：联调编号731，连接正常。'),
 ('memory','请记住一个联调偏好：我喜欢简短的中文回答，不要列一大堆建议。'),
 ('schedule','两分钟后提醒我检查PA联调结果，只提醒这一次。'),
 ('companion','今天为设备联调折腾很久，有点累。陪我说两句，先别给一堆建议。'),
 ('query','帮我查一下杭州明天的天气，并明确说明你当前拿到的是实况还是测试样例。')]:
    started=time.monotonic();run_id=api('/v1/inputs',{'event_id':str(uuid.uuid4()),'device_id':'hardware-phone','text':prompt})['run_id']
    state={};run={}
    while time.monotonic()-started<90:
        state=api('/v1/state');row=next((r for r in state['run'] if r['id']==run_id),None)
        if row and row['body']['status']!='running':run=row['body'];break
        time.sleep(1)
    time.sleep(2);state=api('/v1/state')
    answers=[e for e in state.get('recent_events',[]) if e.get('run_id')==run_id and e['type']=='output.answer']
    case={'name':name,'run_id':run_id,'prompt':prompt,'status':run.get('status','timeout'),'usage':run.get('usage',{}),'elapsed_seconds':round(time.monotonic()-started,2),'answers':[a.get('payload') for a in answers]}
    if name=='schedule':
        drafts=[d for d in state['draft'] if d['body'].get('run_id')==run_id and d['body']['status']=='pending']
        case['pending_drafts']=len(drafts)
        if len(drafts)==1:
            d=drafts[0];case['confirm_response']=api('/v1/actions',{'event_id':str(uuid.uuid4()),'payload':{'action':'confirm','draft_id':d['id'],'revision':d['revision']}})
            state=api('/v1/state');case['active_schedule_count']=sum(r['body']['status']=='active' for r in state['schedule'])
    report['cases'].append(case);save();print(name,case['status'],case['usage'].get('total_tokens',0),flush=True)
report['status']='completed';report['total_tokens']=sum(c['usage'].get('total_tokens',0) for c in report['cases']);save()
print('Evidence:',REPORT,flush=True)
