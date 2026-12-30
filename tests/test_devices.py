import json
import os
from datetime import datetime, timedelta, timezone
import httpx
import pytest
from app.domain import service, store
from app.adapters.devices import BrowserChannel, RokidChannel
from app.adapters.rokid_notifications import dispatch
from app.ports.device import DeviceOutput


def output():
    return DeviceOutput(message_id=store.uid(), type="output.confirm", payload={
        "lines": ["面试", "2030-01-01 16:00"], "draft_id": "synthetic", "revision": 1, "actions": ["confirm", "reject"]})


def test_same_envelope_across_browser_and_rokid():
    frame = output()
    owner = "device-" + store.uid()
    browser = BrowserChannel()
    assert browser.send(owner, frame).status == "queued"
    assert browser.send(owner, frame).status == "queued"

    def server(request):
        data = json.loads(request.content)
        assert data["message_id"] == frame.message_id
        assert data["account_id"] == "trusted-account"
        assert data["message"]["tool"]["parameters"]["properties"]["draft_id"] == "synthetic"
        assert request.headers["Authorization"] == "Bearer synthetic-secret"
        return httpx.Response(200, json={"code": 1, "data": {"success": True}, "uuid": "provider-reference"})

    with httpx.Client(transport=httpx.MockTransport(server)) as client:
        rokid = RokidChannel("synthetic-secret", {owner: {"account_id": "trusted-account",
            "agent_id": "trusted-agent", "page": "pages/assistant/index"}}, client)
        outcome = rokid.send(owner, frame)
        assert outcome.status == "accepted"
        assert outcome.provider_ref == "provider-reference"
        with pytest.raises(ValueError):
            rokid.send("unbound-owner", frame)


def test_timeout_is_unknown_and_is_not_retried():
    calls = []
    def server(request):
        calls.append(request)
        raise httpx.ReadTimeout("synthetic timeout", request=request)
    with httpx.Client(transport=httpx.MockTransport(server)) as client:
        rokid = RokidChannel("synthetic", {"alice": {"account_id": "a", "agent_id": "g", "page": "p"}}, client)
        assert rokid.send("alice", output()).status == "unknown"
        assert len(calls) == 1


def test_rokid_worker_sends_current_reminder_once_without_a_page():
    owner = "rokid-worker-" + store.uid()
    with store.transaction(owner) as db:
        at = store.timestamp()
        body = {"title": "喝水", "due_at": at, "delivery_count": 1, "last_delivered_at": at}
        current = store.put(db, owner, "reminder", {**body, "status": "delivered"})
        canceled = store.put(db, owner, "reminder", {**body, "status": "canceled"})
        for kind in ("output.confirm", "output.answer", "output.brief"):
            message_id = store.uid()
            db.execute(store.events.insert().values(owner=owner, message_id=message_id, body={
                "v": 1, "message_id": message_id, "type": kind, "at": at,
                "payload": {"lines": ["仅当前页面使用"]},
            }))
        for reminder, title in ((canceled, "已取消"), (current, "喝水")):
            message_id = store.uid()
            db.execute(store.events.insert().values(owner=owner, message_id=message_id, body={
                "v": 1, "message_id": message_id, "type": "output.reminder", "at": store.timestamp(),
                "payload": {"reminder_id": reminder, "delivery_attempt": 1, "lines": [title]},
            }))
    calls = []

    def server(request):
        calls.append(json.loads(request.content))
        return httpx.Response(200, json={"code": 1, "data": {"success": True}})

    with httpx.Client(transport=httpx.MockTransport(server)) as client:
        channel = RokidChannel("synthetic", {owner: {"account_id": "test-account",
                                                   "agent_id": "test-agent"}}, client)
        dispatch(channel)
        dispatch(channel)
    assert len(calls) == 1
    assert calls[0]["message"]["content"] == "到点提醒\n喝水"
    with store.transaction(owner) as db:
        outcomes = store.listing(db, owner, "rokid_notification")
    assert {row["body"]["status"] for row in outcomes} == {"skipped", "accepted"}


def test_native_reminder_uses_the_spoken_action_even_with_a_custom_title():
    owner = "rokid-action-" + store.uid()
    due = datetime.now(timezone.utc) + timedelta(seconds=2)
    draft = service.draft(owner, {"title": "午间验收", "action_text": "喝水", "due_at": due.isoformat()}, store.uid())
    service.action(owner, store.uid(), {**draft, "action": "confirm"})
    service.tick(due + timedelta(seconds=1))
    store.publish_outbox()

    def server(request):
        assert json.loads(request.content)["message"]["content"] == "到点提醒\n喝水\n午间验收"
        return httpx.Response(200, json={"code": 1, "data": {"success": True}})

    with httpx.Client(transport=httpx.MockTransport(server)) as client:
        channel = RokidChannel("synthetic", {owner: {"account_id": "test", "agent_id": "test"}}, client)
        dispatch(channel, now=lambda: due + timedelta(seconds=1))
    with store.transaction(owner) as db:
        assert {row["body"]["status"] for row in store.listing(db, owner, "rokid_notification")} == {
            "accepted", "skipped",
        }


def test_only_saved_creations_and_due_reminders_push_without_opening_a_page():
    owner = "rokid-saved-" + store.uid()
    current = datetime.now(timezone.utc)
    due = current + timedelta(minutes=5)
    draft = service.draft(owner, {"title": "验收", "action_text": "喝水", "due_at": due.isoformat()}, store.uid())
    calls = []

    def server(request):
        message = json.loads(request.content)["message"]
        assert "tool" not in message
        calls.append(message["content"])
        return httpx.Response(200, json={"code": 1, "data": {"success": True}})

    with httpx.Client(transport=httpx.MockTransport(server)) as client:
        channel = RokidChannel("synthetic", {owner: {"account_id": "test", "agent_id": "test"}}, client)
        with store.transaction(owner) as db:
            store.emit(db, owner, {"type": "output.answer", "payload": {"lines": ["北京天气"]}})
        store.publish_outbox()
        dispatch(channel)
        assert calls == []
        request = {**draft, "action": "confirm"}
        event_id = store.uid()
        service.action(owner, event_id, request)
        service.action(owner, event_id, request)
        service.action(owner, store.uid(), request)
        dispatch(channel)
        assert calls == ["已新建提醒\n喝水\n验收"]

        note = service.draft(owner, {"operation": "note", "title": "不弹出的标题", "content": "笔记正文"}, store.uid())
        service.action(owner, store.uid(), {**note, "action": "confirm"})
        dispatch(channel, now=lambda: current + timedelta(seconds=10))
        assert calls[-1] == "已新建笔记"

        service.tick(due)
        store.publish_outbox()
        dispatch(channel, now=lambda: due)
        dispatch(channel, now=lambda: due + timedelta(seconds=10))
    assert calls == ["已新建提醒\n喝水\n验收", "已新建笔记", "到点提醒\n喝水\n验收"]


def native_event(db, owner, title, due, status="delivered"):
    at = due.isoformat()
    reminder = store.put(db, owner, "reminder", {"title": title, "due_at": at, "delivery_count": 1,
                         "last_delivered_at": at, "status": status})
    message = store.uid()
    db.execute(store.events.insert().values(owner=owner, message_id=message, body={
        "v": 1, "message_id": message, "type": "output.reminder", "at": store.timestamp(),
        "payload": {"reminder_id": reminder, "delivery_attempt": 1, "lines": [title]},
    }))
    return reminder, message


def native_channel(owner, provider):
    return RokidChannel("synthetic", {owner: {"account_id": "test-account", "agent_id": "test-agent"}},
                        httpx.Client(transport=httpx.MockTransport(provider)))


def test_rokid_retries_unsent_in_order_and_rechecks_cancellation():
    owner = "rokid-retry-" + store.uid()
    start = datetime.now(timezone.utc) + timedelta(seconds=1)
    with store.transaction(owner) as db:
        _, first = native_event(db, owner, "甲", start)
        cancelled, _ = native_event(db, owner, "中途取消", start)
        native_event(db, owner, "早已过期", start - timedelta(days=2))
        _, second = native_event(db, owner, "乙", start)
    requests = []
    displayed = {}

    def provider(request):
        body = json.loads(request.content)
        message = body["message_id"]
        requests.append(message)
        if len(requests) == 1:
            raise httpx.ConnectTimeout("request did not connect", request=request)
        displayed.setdefault(message, body["message"]["content"])
        return httpx.Response(200, json={"code": 1, "data": {"success": True}})

    channel = native_channel(owner, provider)
    with channel.client:
        dispatch(channel, now=lambda: start)
        dispatch(channel, now=lambda: start + timedelta(seconds=9))
        assert requests == [first]
        with store.transaction(owner) as db:
            row = store.get(db, owner, cancelled)
            store.update(db, row, {**row["body"], "status": "cancelled"})
        for elapsed in (10, 17, 18, 26):
            dispatch(channel, now=lambda: start + timedelta(seconds=elapsed))
    assert requests == [first, first, second]
    assert list(displayed.values()) == ["到点提醒\n甲", "到点提醒\n乙"]


@pytest.mark.skipif(not hasattr(os, "fork"), reason="requires a separate Worker process")
def test_rokid_worker_reconciles_after_exit_between_send_and_checkpoint(tmp_path):
    owner = "rokid-crash-" + store.uid()
    start = datetime.now(timezone.utc) + timedelta(seconds=1)
    with store.transaction(owner) as db:
        _, message = native_event(db, owner, "故障验收", start)
    vendor = tmp_path / "vendor-accepted"

    def crash_after_accepting(request):
        vendor.write_text(json.loads(request.content)["message_id"])
        os._exit(73)

    process = os.fork()
    if process == 0:
        store.engine.dispose(close=False)
        with native_channel(owner, crash_after_accepting).client as client:
            channel = RokidChannel("synthetic", {owner: {"account_id": "a", "agent_id": "g"}}, client)
            dispatch(channel, now=lambda: start)
        os._exit(1)
    _, exit_status = os.waitpid(process, 0)
    assert os.waitstatus_to_exitcode(exit_status) == 73
    assert vendor.read_text() == message

    requests = []

    def accept_replay(request):
        requests.append(json.loads(request.content)["message_id"])
        assert requests[-1] == vendor.read_text()
        return httpx.Response(200, json={"code": 1, "data": {"success": True}})

    channel = native_channel(owner, accept_replay)
    with channel.client:
        for elapsed in (59, 60, 120):
            dispatch(channel, now=lambda: start + timedelta(seconds=elapsed))
    assert requests == []
    with store.transaction(owner) as db:
        body = store.get(db, owner, f"rokid-notification:{owner}:{message}")["body"]
        events = db.execute(store.events.select().where(store.events.c.owner == owner)).mappings().all()
    assert body["status"] == "unresolved"
    assert body["attempts"] == 1
    assert [row["body"]["payload"]["message_id"]
            for row in events if row["body"]["type"] == "reminder.native_review"] == [message]


def test_rokid_exhausted_connect_retries_stay_visible_in_ledger(caplog):
    owner = "rokid-unresolved-" + store.uid()
    start = datetime.now(timezone.utc) + timedelta(seconds=1)
    with store.transaction(owner) as db:
        _, message = native_event(db, owner, "长期超时", start)
    requests = []

    def timeout(request):
        requests.append(json.loads(request.content)["message_id"])
        raise httpx.ConnectTimeout("synthetic provider connect timeout", request=request)

    channel = native_channel(owner, timeout)
    with channel.client:
        for seconds in (0, 10, 40, 100, 220, 460, 760):
            dispatch(channel, now=lambda: start + timedelta(seconds=seconds))
    assert requests == [message] * 6
    with store.transaction(owner) as db:
        body = store.get(db, owner, f"rokid-notification:{owner}:{message}")["body"]
    assert body["status"] == "failed"
    assert body["reason"] == "connection_retries_exhausted"
    assert "notification failed" in caplog.text


def test_rokid_ambiguous_timeout_is_reviewed_without_another_push():
    owner = "rokid-unknown-" + store.uid()
    start = datetime.now(timezone.utc) + timedelta(seconds=1)
    with store.transaction(owner) as db:
        _, message = native_event(db, owner, "结果未知", start)
    requests = []

    def provider(request):
        requests.append(json.loads(request.content)["message_id"])
        raise httpx.ReadTimeout("possibly accepted", request=request)

    channel = native_channel(owner, provider)
    with channel.client:
        for seconds in (0, 10, 60):
            dispatch(channel, now=lambda: start + timedelta(seconds=seconds))
    assert requests == [message]
    with store.transaction(owner) as db:
        assert store.get(db, owner, f"rokid-notification:{owner}:{message}")["body"]["status"] == "unresolved"
