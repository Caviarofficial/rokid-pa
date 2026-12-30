from datetime import datetime, timedelta, timezone
from fastapi.testclient import TestClient
from app.api.main import app
from app.domain import store
from app.harness import tools
import pytest

def client_for(owner):
    import app.api.main as api
    app.dependency_overrides[api.account] = lambda: owner
    return TestClient(app)

def test_replay_tool_loop_cannot_commit_and_memory_requires_consent():
    owner = "harness-" + store.uid()
    with client_for(owner) as client:
        client.post("/v1/devices/register", json={"device_id": owner + "-phone", "capabilities": {"text": True}})
        payload = {"event_id": store.uid(), "device_id": owner + "-phone", "text": "合成任务",
            "replay_tools": [
                {"name": "reminder_propose", "arguments": {"title": "测试",
                 "due_at": (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()}},
                {"name": "memory_propose", "arguments": {"text": "喜欢散步"}}]}
        response = client.post("/v1/inputs", json=payload)
        assert response.status_code == 200, response.text
        assert client.post("/v1/inputs", json=payload).json() == response.json()
        state = client.get("/v1/state").json()
        assert state["draft"][0]["body"]["status"] == "pending"
        assert state["schedule"] == []
        assert tools.execute(owner, "", "memory_read", {}) == []
        memory_id = state["memory"][0]["id"]
        assert client.patch("/v1/memories/" + memory_id, json={}).status_code == 200
        assert tools.execute(owner, "", "memory_read", {})[0]["body"]["text"] == "喜欢散步"
        assert client.delete("/v1/memories/" + memory_id).status_code == 200
        assert tools.execute(owner, "", "memory_read", {}) == []
    app.dependency_overrides.clear()

def test_unbound_device_rejected():
    with client_for("isolated-" + store.uid()) as client:
        assert client.post("/v1/inputs", json={"event_id": store.uid(),
            "device_id": "unbound", "text": "测试"}).status_code == 403
    app.dependency_overrides.clear()


def test_continuation_is_scoped_idempotent_and_deduplicates_parent_draft(monkeypatch):
    from app.domain.private_data import seal
    from app.domain import service
    import app.api.assistant as assistant
    monkeypatch.setattr(assistant, "run", lambda *args: None)
    owner = "continue-" + store.uid()
    with client_for(owner) as client:
        client.post("/v1/devices/register", json={"device_id": owner})
        with store.transaction(owner) as c:
            parent = store.put(c, owner, "run", {"status": "running", "source_encrypted": seal("继续处理日程")})
        values = {"title": "继续任务的同一事项", "due_at": "2030-01-01T15:00:00+08:00"}
        original = service.draft(owner, values, parent)
        with store.transaction(owner) as c:
            task = store.get(c, owner, parent)
            store.update(c, task, {**task["body"], "status": "limited"})
        payload = {"device_id": owner, "event_id": store.uid()}
        response = client.post("/v1/runs/" + parent + "/continue", json=payload)
        assert response.is_success
        assert client.post("/v1/runs/" + parent + "/continue", json=payload).json() == response.json()
        child = response.json()["run_id"]
        assert service.draft(owner, values, child) == original
        with store.transaction(owner) as c:
            another = store.put(c, owner, "run", {"status": "limited", "source_encrypted": seal("继续处理日程")})
        assert client.post("/v1/runs/" + another + "/continue", json=payload).status_code == 409
        with store.engine.connect() as c:
            assert store.get(c, owner, child)["body"]["continued_from"] == parent
        assert client.post("/v1/runs/unknown/continue", json=payload).status_code == 404
        with store.transaction(owner) as c:
            task = store.get(c, owner, parent)
            store.update(c, task, {**task["body"], "context_revoked": True})
        assert client.post("/v1/runs/" + parent + "/continue", json=payload).status_code == 409
    app.dependency_overrides.clear()


def test_candidate_memory_dedup_does_not_promote_or_merge_conflicting_facts():
    owner = "memory-dedup-" + store.uid()
    first = tools.execute(owner, "", "memory_propose", {"text": "用户通常18:00下班。"})
    repeated = tools.execute(owner, "", "memory_propose", {"text": "用户通常18:00下班"})
    assert repeated["memory_id"] == first["memory_id"]
    assert repeated["status"] == "pending"
    assert tools.execute(owner, "", "memory_read", {}) == []
    changed = tools.execute(owner, "", "memory_propose", {"text": "用户通常17:30下班"})
    assert changed["memory_id"] != first["memory_id"]

def test_live_never_uses_fixture(monkeypatch):
    from app.adapters.providers import search
    monkeypatch.setenv("PA_PROFILE", "live")
    monkeypatch.delenv("SEARCH_API_KEY", raising=False)
    monkeypatch.setenv("SEARCH_PROVIDER", "tavily")
    assert search("杭州") == {"error": "search_not_configured", "results": []}


@pytest.mark.parametrize("tool,arguments", [("note_propose", {"title": "部分结果", "content": "synthetic"}),
                                           ("memory_propose", {"text": "合成待确认记忆"})])
def test_tool_limit_reports_actual_partial_state_without_committing(tool, arguments):
    from sqlalchemy import select
    owner = "partial-budget-" + store.uid()
    with client_for(owner) as client:
        client.post("/v1/devices/register", json={"device_id": owner})
        response = client.post("/v1/inputs", json={"event_id": store.uid(), "device_id": owner, "text": "合成预算回归",
            "replay_tools": [{"name": tool, "arguments": arguments}] * 7})
        assert response.is_success
        state = client.get("/v1/state").json()
        assert state["run"][0]["body"]["status"] == "limited"
        assert len(state["step"]) == 6
        pending = len(state["draft"]) + sum(r["body"]["status"] == "pending" for r in state["memory"])
        assert pending == 1
        assert not state["note"] and not state["schedule"]
        with store.engine.connect() as c:
            outputs = c.execute(select(store.outbox.c.body).where(store.outbox.c.owner == owner)).scalars().all()
        reply = next(e["payload"]["detail"] for e in outputs if e["type"] == "output.answer")
        assert "已确认0项，待确认1项" in reply
    app.dependency_overrides.clear()


@pytest.mark.parametrize("utterance", [
    "确认P123",
    '{"description":"原样复制本轮用户话语，保留四位编号","type":"string"}',
])
def test_invalid_glasses_confirmation_preserves_the_pending_draft(monkeypatch, utterance):
    from app.api import assistant
    from app.domain import service

    owner = "partial-voice-" + store.uid()
    device = "aiui-" + store.uid()
    run_id = store.uid()
    with store.transaction(owner) as db:
        store.put(db, owner, "device", {"text": True}, device)
        store.put(db, owner, "run", {"status": "running", "device_id": device}, run_id)
        draft = service.propose(db, owner, {"title": "窗口笔记验收", "content": "周五带文件夹",
                                           "operation": "note"}, run_id)
        row = store.get(db, owner, run_id)
        store.update(db, row, {**row["body"], "status": "completed"})
        pointer = owner + ":aiui-voice-turn:" + device
        store.put(db, owner, "aiui_voice_turn", {"run_id": run_id}, pointer)
    monkeypatch.setattr(assistant, "run", lambda *args: pytest.fail("confirmation reached the model"))
    try:
        with client_for(owner) as client:
            payload = {"device_id": device, "event_id": store.uid(), "text": utterance}
            response = client.post("/v1/inputs", json=payload)
            assert response.is_success
            assert client.post("/v1/inputs", json=payload).json() == response.json()
        with store.engine.connect() as db:
            assert store.get(db, owner, pointer)["body"]["run_id"] == run_id
            assert store.get(db, owner, draft["draft_id"])["body"]["status"] == "pending"
            assert not store.listing(db, owner, "note")
    finally:
        app.dependency_overrides.clear()


def test_unbacked_reminder_draft_claim_retries_once(monkeypatch):
    from app.harness import runner

    monkeypatch.setenv("PA_AGENT_ENGINE", "direct")
    owner = "draft-evidence-" + store.uid()
    attempts = []
    claim = {"choices": [{"message": {"role": "assistant", "content": "已拟好提醒草稿，请确认。"}}]}

    def fake_provider(messages, budget):
        attempts.append(messages[0]["content"])
        return claim

    monkeypatch.setattr(runner, "provider", fake_provider)
    with store.transaction(owner) as db:
        run_id = store.put(db, owner, "run", {"status": "running"})
    runner.execute_run(owner, run_id, "一分钟后提醒我拿测试文件夹")
    assert len(attempts) == 2 and "本轮还没有生成任何提醒草稿" in attempts[1]
    with store.engine.connect() as db:
        assert not store.listing(db, owner, "draft")
        [reply] = [row["body"]["payload"]["detail"] for row in
                   db.execute(store.outbox.select().where(store.outbox.c.owner == owner)).mappings()
                   if row["body"]["type"] == "output.answer"]
    assert reply == "这次未生成提醒草稿。请重新说出事项和时间。"


@pytest.mark.parametrize("complete", [True, False])
def test_combined_spoken_creation_reports_only_persisted_drafts(monkeypatch, complete):
    import json
    from app.harness import runner

    owner = "paired-voice-" + store.uid()
    due = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    fields = {"action": "提醒我", "reminder_title": "双编号复测提醒",
              "due": due if complete else None, "checklist_title": "双编号复测清单",
              "checklist_content": ["带购物袋"]}

    def fake_provider(messages, budget, *, visual_only):
        assert visual_only
        return {"choices": [{"message": {"content": json.dumps(fields)}}]}

    monkeypatch.setattr(runner, "provider", fake_provider)
    with store.transaction(owner) as db:
        run_id = store.put(db, owner, "run", {"status": "running", "device_id": "aiui-" + owner})
    runner.execute_run(owner, run_id, "明晚7:40提醒我买牛奶,标题叫双编号复测提醒在新建双编号复测清单,内容是带购物袋。")
    with store.engine.connect() as db:
        drafts = store.listing(db, owner, "draft")
        [reply] = [row["body"]["payload"]["detail"] for row in
                   db.execute(store.outbox.select().where(store.outbox.c.owner == owner)).mappings()
                   if row["body"]["type"] == "output.answer"]
        assert not store.listing(db, owner, "schedule")
        assert not store.listing(db, owner, "note")
    assert {row["body"]["operation"] for row in drafts} == ({"create", "note"} if complete else set())
    if complete:
        assert next(row["body"]["action_text"] for row in drafts if row["body"]["operation"] == "create") == "买牛奶"
    assert ("两份分别确认" if complete else "还没有生成草稿") in reply


def test_live_visual_question_uses_only_current_frame_and_no_tools(monkeypatch):
    from app.domain import media, private_data
    from app.harness import runner

    owner = "visual-" + store.uid()
    calls = []
    monkeypatch.setattr(media, "data_url", lambda owner, ref: "data:image/jpeg;base64,frame")
    monkeypatch.setattr(private_data, "history", lambda owner: pytest.fail("image recognition read history"))
    monkeypatch.setattr(runner.tools, "execute", lambda *args: pytest.fail("image recognition used a tool"))

    def fake_provider(messages, budget, *, visual_only):
        assert visual_only
        assert [message["role"] for message in messages] == ["system", "user"]
        assert messages[1]["content"][1]["image_url"]["url"] == "data:image/jpeg;base64,frame"
        calls.append(messages)
        return {"choices": [{"message": {"content": "蓝色文件夹"}}]}

    monkeypatch.setattr(runner, "provider", fake_provider)
    with store.transaction(owner) as db:
        run_id = store.put(db, owner, "run", {"status": "running"})
    runner.execute_run(owner, run_id, "请根据当前图片回答。读一下眼前的字", media_ref="frame")
    assert len(calls) == 1
    with store.engine.connect() as db:
        run = store.get(db, owner, run_id)["body"]
        assert run["status"] == "completed"
        assert run["steps"] == 0


@pytest.mark.parametrize("source, expected", [
    ("慢慢PA,我眼前的东西是什么?", "这轮没有收到当前画面"),
    (". A, 我眼前的东西是什么?", "这轮没有收到当前画面"),
    ("乐奇，问问 PA，我眼前的东西是什么", "这轮没有收到当前画面"),
    ("乐奇，问问 PA", "PA 已就绪"),
    ("慢慢 PA。", "PA 已就绪"),
    ("打开 PA", "PA 已就绪"),
])
def test_pa_entry_without_question_or_frame_never_changes_preferences(monkeypatch, source, expected):
    from app.domain import preferences, private_data
    from app.harness import runner

    monkeypatch.setattr(runner, "provider", lambda *args, **kwargs: pytest.fail("missing frame called the model"))
    monkeypatch.setattr(private_data, "history", lambda owner: pytest.fail("missing frame read earlier answers"))
    monkeypatch.setattr(preferences, "save", lambda *args: pytest.fail("missing frame modified preferences"))
    owner = "missing-visual-" + store.uid()
    with store.transaction(owner) as db:
        run_id = store.put(db, owner, "run", {"status": "running"})
    runner.execute_run(owner, run_id, source)
    with store.engine.connect() as db:
        assert store.get(db, owner, run_id)["body"]["steps"] == 0
        events = db.execute(store.outbox.select().where(store.outbox.c.owner == owner)).mappings()
        [reply] = [event["body"] for event in events]
        assert reply["type"] == "output.answer"
        assert expected in reply["payload"]["lines"][0]
