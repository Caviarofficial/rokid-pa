"""Real AgentComponent protocol probes with a deterministic model, no cloud calls."""
import json
import os
from pathlib import Path
from typing import Any
from pydantic import PrivateAttr
from sqlalchemy import create_engine
from fastapi import HTTPException
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from app.domain import store, service

original_engine=store.engine
database='pa_validation_'+store.uid()[:16]
root=Path(os.getenv('PA_STORAGE_ROOT','/mnt/pa-data/rokid-pa'))/'verification'/database
root.mkdir(parents=True)
os.environ['PA_STORAGE_ROOT']=str(root)
os.environ['PA_PROFILE']='replay'
with original_engine.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
    c.exec_driver_sql('CREATE DATABASE "'+database+'"')
store.engine=create_engine(original_engine.url.set(database=database))
store.initialize()
from app.harness import langflow_runtime as runtime
runtime.model_key=lambda:'synthetic-not-a-credential'
diagnosis={}
@runtime.app.exception_handler(HTTPException)
async def diagnose(request,error):
    diagnosis['native_exception_type']=type(error.__context__).__name__ if error.__context__ else None
    return JSONResponse(status_code=error.status_code,content={'detail':error.detail})

class ProtocolModel(BaseChatModel):
    name_to_call: str
    arguments: dict
    _calls: int=PrivateAttr(default=0)
    _feedback: bool=PrivateAttr(default=False)
    @property
    def _llm_type(self):return 'native-validation-probe'
    def bind_tools(self,tools,**kwargs):return self
    def _generate(self,messages,stop=None,run_manager=None,**kwargs: Any):
        self._calls+=1
        self._feedback=any(type(m).__name__=='ToolMessage' and any(t in str(m.content).lower() for t in ('error','validation','not a valid tool')) for m in messages)
        message=(AIMessage(content='',tool_calls=[{'name':self.name_to_call,'args':self.arguments,'id':'synthetic-call','type':'tool_call'}])
                 if self._calls==1 else AIMessage(content='已收到工具反馈，本轮没有提交任何业务操作。'))
        return ChatResult(generations=[ChatGeneration(message=message)])

report={'status':'running','provider_requests':0,'model':'deterministic scripted model; real native runtime', 'cases':[]}
path=Path('reports/native-validation.json')
path.write_text(json.dumps(report,ensure_ascii=False,indent=2))
try:
    for name,tool,args in [('missing_note_title','note_propose',{'content':'合成清单'}),
                           ('unknown_clock_parameter','clock',{'force':True}),
                           ('wrong_revision_type','draft_discard',{'draft_id':'placeholder','revision':'1'}),
                           ('unregistered_tool','delete_everything',{})]:
        owner='validation-'+store.uid()
        with store.transaction(owner) as c:run=store.put(c,owner,'run',{'status':'running'})
        if tool=='draft_discard':
            draft=service.draft(owner,{'title':'原草稿','due_at':'2030-01-01T18:00:00+08:00'},run)
            args={**args,'draft_id':draft['draft_id']}
        with store.engine.connect() as c:before=store.listing(c,owner,'draft')
        fake=ProtocolModel(name_to_call=tool,arguments=args)
        runtime.ChatOpenAI=lambda **kwargs:fake
        diagnosis.clear()
        with TestClient(runtime.app) as client:
            response=client.post('/invoke',headers={'X-Runtime-Key':runtime.bridge_key()},json={
                'owner':owner,'run_id':run,'system':'synthetic', 'messages':[{'role':'user','content':'合成协议校验测试'}]})
        with store.engine.connect() as c:
            unchanged=store.listing(c,owner,'draft')==before
            no_business=not store.listing(c,owner,'schedule') and not store.listing(c,owner,'note')
        report['cases'].append({'case':name,'tool':tool,'http':response.status_code,
            'native_exception_type':diagnosis.get('native_exception_type'), 'fake_model_calls':fake._calls,
            'error_feedback_reached_model':fake._feedback,'original_drafts_unchanged':unchanged,
            'no_formal_write':no_business,'result':response.json()})
        assert unchanged and no_business
        print(name,report['cases'][-1],flush=True)
    report['status']='completed'
finally:
    store.engine.dispose()
    with original_engine.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
        c.exec_driver_sql('DROP DATABASE "'+database+'" WITH (FORCE)')
    report['temporary_database_removed']=True
    path.write_text(json.dumps(report,ensure_ascii=False,indent=2))
