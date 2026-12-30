"""Actual Chrome, controlled SSE fixture: native sink failure and resume after >20 missed events.

This checks browser recovery logic, not physical glasses or a live server stream.
"""
import json
from pathlib import Path
from playwright.sync_api import sync_playwright
root=Path('/mnt/pa-data/rokid-pa/speech-verification-20261211')
state={'latest':1,'events_requests':[],'receipts':0}
def event(i):return {'message_id':f'recovery-{i}','type':'output.answer','payload':{'lines':[f'恢复事件{i}'],'detail':f'恢复事件{i}第一行\n第二行完整内容\n第三行完整内容\n第四行必须保留','status':'completed'}}
def handle(route):
    request=route.request;path=request.url.split('8787',1)[-1]
    if path.startswith('/v1/events?'):
        after=int(path.split('after=')[1]);state['events_requests'].append(after)
        end=state['latest']
        if after>=end:return  # Intentionally pending: simulate a stalled stream, not a closed TCP request.
        body=''.join(f'id: {i}\ndata: {json.dumps(event(i))}\n\n' for i in range(after+1,end+1))
        route.fulfill(status=200,content_type='text/event-stream',body=body);return
    if path=='/v1/state':
        body={k:[] for k in ['draft','schedule','reminder','note','memory','device','run','step']}
        body.update(cursor=state['latest'],recent_events=[event(i) for i in range(max(1,state['latest']-19),state['latest']+1)])
    elif path=='/health':body={'status':'ok','profile':'replay','query_mode':'replay','model_configured':False,'query_configuration':{}}
    elif path=='/v1/memories/export':body={'memories':[{'id':'synthetic','body':{'text':'合成偏好'}}]}
    elif path=='/v1/preferences':body={'proactive_enabled':False,'all_paused':False}
    elif path=='/v1/receipts':state['receipts']+=1;body={'status':'recorded'}
    else:body={'device_id':'hardware-phone'}
    route.fulfill(status=200,content_type='application/json',body=json.dumps(body))
with sync_playwright() as p:
    browser=p.chromium.launch(executable_path='/usr/bin/google-chrome',headless=True,args=['--disable-dev-shm-usage'])
    page=browser.new_page(viewport={'width':390,'height':844});errors=[];page.on('pageerror',lambda error:errors.append(str(error)))
    page.add_init_script('window.nativeConfigs=[];window.nativeDisconnects=0;window.PAHardware={configureTransport:(token,device,cursor)=>window.nativeConfigs.push({token,device,cursor}),disconnectTransport:()=>window.nativeDisconnects++,exportMemories:raw=>window.savedExport=JSON.parse(raw),hasCamera:()=>false,present:raw=>{window.lastNative=JSON.parse(raw);throw Error("synthetic hardware unavailable")}}')
    page.route('**/v1/**',handle);page.route('**/health',handle)
    page.goto('http://127.0.0.1:8787/')
    page.wait_for_function("document.querySelectorAll('#cards .card').length===1")
    page.wait_for_timeout(1300)
    assert len(state['events_requests'])>=1
    config=page.evaluate('window.nativeConfigs[0]');assert config=={'token':'demo-hardware-local','device':'hardware-phone','cursor':1},config
    state['latest']=31
    page.evaluate("window.dispatchEvent(new Event('pa-native-resume'))")
    page.wait_for_function("document.querySelectorAll('#cards .card').length===31",timeout=15000)
    texts=page.locator('#cards .card p').all_text_contents();assert len(set(texts))==31
    page.wait_for_timeout(1200)
    assert page.locator('#cards .card').count()==31
    assert page.evaluate("window.lastNative.payload.detail.endsWith('第四行必须保留')")
    assert '第四行必须保留' in page.locator('#cards .card').last.inner_text()
    assert 1 in state['events_requests'],state['events_requests']
    page.evaluate("document.getElementById('disconnect').click()")
    before=len(state['events_requests']);page.evaluate("window.dispatchEvent(new Event('pa-native-resume'))");page.wait_for_timeout(700)
    assert len(state['events_requests'])==before
    assert page.evaluate('window.nativeDisconnects')==1
    page.evaluate("document.getElementById('export-memory').click()")
    page.wait_for_function("window.savedExport && window.savedExport.memories.length===1")
    assert not errors,errors
    report={'status':'passed','actual_chrome':True,'server_and_native_interface':'controlled fixtures',
            'native_failure_keeps_phone_output':True,'stalled_stream_resumed_from_old_cursor':True,
            'thirty_missed_events_recovered_beyond_twenty_event_snapshot':True,'duplicate_cards':0,
            'explicit_disconnect_respected':True,'native_export_handoff':True,'native_transport_configured_from_authenticated_ui':True,'native_transport_explicit_stop':True,'complete_detail_forwarded_beyond_three_lines':True,'page_errors':errors,'requested_cursors':state['events_requests']}
    (root/'browser-mobile-recovery.json').write_text(json.dumps(report,ensure_ascii=False,indent=2));print(json.dumps(report))
    browser.close()
