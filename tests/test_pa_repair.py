from datetime import datetime
from zoneinfo import ZoneInfo
import httpx
import pytest
from fastapi import HTTPException
from app.domain import store, service, preferences, controls
from app.domain.private_data import seal
from app.harness import tools
from app.harness.reliability import RequestBudget, ModelTransport


@pytest.fixture(scope="module", autouse=True)
def initialize_database():
    store.initialize()


def task(owner, text):
    with store.transaction(owner) as c:
        return store.put(c, owner, 'run', {'status': 'running', 'source_encrypted': seal(text)})


def test_control_paraphrases_change_real_flags_without_enabling_other_flag():
    owner = 'repair-control-' + store.uid()
    with store.transaction(owner) as c:
        preferences.save(c, owner, {'all_paused': True, 'proactive_enabled': True})
    run = task(owner, '之后不要主动问候我了，原来的日程提醒继续。')
    result = tools.execute(owner, run, 'preferences_update', {'proactive_enabled': False})
    assert result['settings']['all_paused'] is True
    assert result['settings']['proactive_enabled'] is False
    run = task(owner, '继续给我发之前的日程提醒，但不要开启主动陪聊。')
    result = tools.execute(owner, run, 'preferences_update', {'all_paused': False, 'proactive_enabled': False})
    assert result['settings']['all_paused'] is False
    assert result['settings']['proactive_enabled'] is False


@pytest.mark.parametrize('text', ['翻译“关闭主动关怀”', '如果恢复提醒会怎样', '不要恢复提醒',
                                  '不要关闭主动关怀', '我没说关闭主动问候', '帮我看看明天的日程'])
def test_preference_tool_cannot_take_authorization_from_tool_arguments(text):
    owner = 'repair-auth-' + store.uid()
    run = task(owner, text)
    with pytest.raises(ValueError):
        tools.execute(owner, run, 'preferences_update', {'all_paused': False})
    with pytest.raises(ValueError):
        tools.execute(owner, run, 'preferences_update', {'proactive_enabled': False})
    with store.engine.connect() as c:
        assert preferences.read(c, owner) == preferences.DEFAULT


def test_preferences_cancelled_run_and_foreign_run_are_rejected():
    owner = 'repair-scoped-' + store.uid()
    run = task(owner, '关闭主动关怀')
    with pytest.raises(ValueError):
        tools.execute('other', run, 'preferences_update', {'proactive_enabled': False})
    with store.transaction(owner) as c:
        row = store.get(c, owner, run)
        store.update(c, row, {**row['body'], 'status': 'cancelled'})
    with pytest.raises(ValueError):
        tools.execute(owner, run, 'preferences_update', {'proactive_enabled': False})


@pytest.mark.parametrize('start,current,expected', [
    ('2027-01-31T20:00:00+08:00', '2027-02-01T00:00:00+08:00', '2027-02-28T20:00:00+08:00'),
    ('2028-01-31T20:00:00+08:00', '2028-02-01T00:00:00+08:00', '2028-02-29T20:00:00+08:00'),
    ('2027-12-31T20:00:00+08:00', '2028-01-01T00:00:00+08:00', '2028-01-31T20:00:00+08:00'),
    ('2027-01-31T20:00:00+08:00', '2027-05-02T00:00:00+08:00', '2027-05-31T20:00:00+08:00'),
    ('2027-01-31T20:00:00+08:00', '2027-01-31T19:00:00+08:00', '2027-02-28T20:00:00+08:00'),
])
def test_month_end_confirmation_completion_and_catchup(start, current, expected):
    owner = 'repair-month-' + store.uid()
    draft = service.draft(owner, {'title': '月底结账', 'due_at': start, 'repeat': 'monthly_last_day'}, store.uid())
    with store.engine.connect() as c:
        assert not store.listing(c, owner, 'schedule')
    result = service.action(owner, store.uid(), {**draft, 'action': 'confirm'})
    service.action(owner, store.uid(), {'reminder_id': result['reminder_id'], 'action': 'complete'})
    service.tick(datetime.fromisoformat(current))
    service.tick(datetime.fromisoformat(current))
    with store.engine.connect() as c:
        active = [r for r in store.listing(c, owner, 'reminder') if r['body']['status'] == 'scheduled']
        assert len(active) == 1
        assert active[0]['body']['due_at'] == expected
        assert store.get(c, owner, result['schedule_id'])['body']['repeat'] == 'monthly_last_day'


def test_month_end_rejects_non_end_date_and_update_inherits_rule():
    owner = 'repair-month-update-' + store.uid()
    with pytest.raises(HTTPException):
        service.draft(owner, {'title': '错日期', 'due_at': '2027-02-27T20:00:00+08:00', 'repeat': 'monthly_last_day'}, store.uid())
    original = service.draft(owner, {'title': '月底结账', 'due_at': '2027-02-28T20:00:00+08:00', 'repeat': 'monthly_last_day'}, store.uid())
    saved = service.action(owner, store.uid(), {**original, 'action': 'confirm'})
    update = service.draft(owner, {'operation': 'update', 'schedule_id': saved['schedule_id'], 'due_at': '2027-02-28T21:00:00+08:00'}, store.uid())
    service.action(owner, store.uid(), {**update, 'action': 'confirm'})
    with store.engine.connect() as c:
        assert store.get(c, owner, saved['schedule_id'])['body']['repeat'] == 'monthly_last_day'
        assert store.get(c, owner, saved['reminder_id'])['body']['status'] == 'cancelled'


def test_model_retry_is_once_per_run_not_per_tool_or_model_turn():
    seen = []
    def handle(request):
        seen.append(request.content)
        if len(seen) in (1, 3):
            return httpx.Response(503, json={'error': 'synthetic'})
        return httpx.Response(200, json={'ok': True})
    budget = RequestBudget()
    with httpx.Client(transport=ModelTransport(budget, httpx.MockTransport(handle))) as client:
        assert client.post('https://synthetic.invalid/model', json={'synthetic': True}).status_code == 200
        assert client.post('https://synthetic.invalid/model', json={'synthetic': True}).status_code == 503
    assert len(seen) == 3 and seen[0] == seen[1]
    assert budget.retried


@pytest.mark.parametrize('status,headers', [(400, {}), (401, {}), (429, {'retry-after': '60'})])
def test_model_retry_respects_nontransient_errors_and_retry_after(status, headers):
    calls = []
    def handle(request):
        calls.append(1)
        return httpx.Response(status, headers=headers)
    budget = RequestBudget()
    with httpx.Client(transport=ModelTransport(budget, httpx.MockTransport(handle))) as client:
        assert client.post('https://synthetic.invalid/model').status_code == status
    assert len(calls) == 1 and not budget.retried


def test_model_retry_checks_cancellation_before_retry():
    calls = []
    def check():
        if calls:
            raise ValueError('run_cancelled')
    def handle(request):
        calls.append(1)
        raise httpx.ReadTimeout('synthetic')
    with httpx.Client(transport=ModelTransport(RequestBudget(check=check), httpx.MockTransport(handle))) as client:
        with pytest.raises(ValueError, match='run_cancelled'):
            client.post('https://synthetic.invalid/model')
    assert len(calls) == 1


@pytest.mark.parametrize('text,crisis', [('给我拟一份清单。',False),('合成测试：我不想活了。',True)])
def test_exhausted_model_failure_is_not_success_or_duplicate_write(monkeypatch,text,crisis):
    from app.harness import runner
    from sqlalchemy import select
    import json
    owner='repair-failed-'+store.uid()
    run=task(owner,text)
    calls=[]
    def provider(messages,budget):
        calls.append(1)
        if len(calls)==1:
            return {'choices':[{'message':{'role':'assistant','content':None,'tool_calls':[
                {'id':'synthetic-note','type':'function','function':{'name':'note_propose',
                 'arguments':json.dumps({'title':'合成清单','content':'带材料'})}}]}}]}
        raise httpx.ReadTimeout('SYNTHETIC_SECRET_SHOULD_NOT_APPEAR')
    monkeypatch.setenv('PA_AGENT_ENGINE','direct')
    monkeypatch.setattr(runner,'provider',provider)
    runner.run(owner,run,text)
    with store.engine.connect() as c:
        body=store.get(c,owner,run)['body']
        drafts=store.listing(c,owner,'draft')
        events=list(c.execute(select(store.outbox.c.body).where(store.outbox.c.owner==owner)).scalars())
        assert not store.listing(c,owner,'note') and not store.listing(c,owner,'schedule')
    answer=next(e['payload']['detail'] for e in events if e['type']=='output.answer')
    assert body['status']=='failed' and not body['usage_complete']
    assert len(drafts)==1 and drafts[0]['body']['status']=='pending'
    assert body['execution_error']['types']==['ReadTimeout']
    assert 'SYNTHETIC_SECRET' not in answer
    assert ('助手服务暂时不可用' in answer) if crisis else ('1份待确认草稿' in answer and '本轮未完成' in answer)
