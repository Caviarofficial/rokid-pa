"""Real native graph and OpenAI client against controlled HTTP failures; zero cloud calls."""
import json
import os
from pathlib import Path
from sqlalchemy import create_engine
import httpx
from fastapi.testclient import TestClient
from app.domain import store

original_engine = store.engine
database = 'pa_reliability_' + store.uid()[:16]
root = Path('/mnt/pa-data/rokid-pa/repair-20261211/verification') / database
root.mkdir(parents=True)
os.environ['PA_STORAGE_ROOT'] = str(root)
with original_engine.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
    c.exec_driver_sql('CREATE DATABASE "' + database + '"')
store.engine = create_engine(original_engine.url.set(database=database))
store.initialize()
from app.harness import langflow_runtime as runtime
from app.harness.reliability import ModelTransport
runtime.model_key = lambda: 'synthetic-only'
report = {'status': 'running', 'provider_calls': 0, 'cases': []}
path = Path('reports/repair-native-reliability.json')
assert not path.exists()
path.write_text(json.dumps(report))
try:
    for mode in ('recover_after_tool', 'exhaust_after_tool'):
        owner = mode + store.uid()
        with store.transaction(owner) as c:
            run = store.put(c, owner, 'run', {'status': 'running'})
        calls = []
        def handle(request):
            payload = json.loads(request.content)
            calls.append(payload)
            if len(calls) == 1:
                message = {'role': 'assistant', 'content': None, 'tool_calls': [{'id': 'synthetic-note', 'type': 'function',
                    'function': {'name': 'note_propose', 'arguments': json.dumps({'title': '合成清单', 'content': '带材料'})}}]}
            elif len(calls) == 2 or mode == 'exhaust_after_tool':
                return httpx.Response(503, json={'error': {'message': 'controlled unavailable', 'type': 'server_error'}})
            else:
                message = {'role': 'assistant', 'content': '清单草稿已生成，确认后保存。'}
            return httpx.Response(200, json={'id': 'synthetic-response', 'object': 'chat.completion',
                'created': 1, 'model': 'synthetic', 'choices': [{'index': 0, 'message': message, 'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 10, 'completion_tokens': 10, 'total_tokens': 20}})
        runtime.ModelTransport = lambda budget: ModelTransport(budget, httpx.MockTransport(handle))
        with TestClient(runtime.app) as client:
            response = client.post('/invoke', headers={'X-Runtime-Key': runtime.bridge_key()}, json={
                'owner': owner, 'run_id': run, 'system': 'synthetic', 'messages': [{'role': 'user', 'content': '拟一份清单草稿'}]})
        with store.engine.connect() as c:
            drafts = store.listing(c, owner, 'draft')
            steps = store.listing(c, owner, 'step')
            task = store.get(c, owner, run)['body']
            assert not store.listing(c, owner, 'note') and not store.listing(c, owner, 'schedule')
        assert len(calls) == 3 and len(steps) == 1 and len(drafts) == 1 and drafts[0]['body']['status'] == 'pending'
        assert response.status_code == (200 if mode == 'recover_after_tool' else 502)
        assert task['model_http']['retried']
        if mode == 'exhaust_after_tool':
            assert task['execution_error']['http_status'] == 503
            assert 'APIStatusError' in task['execution_error']['types'] or 'InternalServerError' in task['execution_error']['types']
        report['cases'].append({'mode': mode, 'http': response.status_code, 'model_http_attempts': len(calls),
            'tool_executions': len(steps), 'pending_drafts': len(drafts), 'formal_writes': 0,
            'model_http': task['model_http'], 'execution_error': task.get('execution_error')})
        print(mode, response.status_code, 'one tool execution, one pending draft', flush=True)
    report['status'] = 'passed'
finally:
    store.engine.dispose()
    with original_engine.connect().execution_options(isolation_level='AUTOCOMMIT') as c:
        c.exec_driver_sql('DROP DATABASE "' + database + '" WITH (FORCE)')
    report['temporary_database_removed'] = True
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
