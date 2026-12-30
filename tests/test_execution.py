from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import pytest
from sqlalchemy import select
from fastapi import HTTPException
from app.domain import store, service

@pytest.fixture
def owner():
    store.initialize()
    return "test-" + store.uid()

def create(owner):
    return service.draft(owner, {"title": "测试提醒", "due_at":
        (datetime.now(timezone.utc) + timedelta(seconds=2)).isoformat()}, store.uid())

def test_concurrent_confirm(owner):
    draft = create(owner)
    payload = {**draft, "action": "confirm"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: service.action(owner, store.uid(), payload), range(8)))
    with store.engine.connect() as c:
        assert len(store.listing(c, owner, "reminder")) == 1

def test_account_boundary(owner):
    draft = create(owner)
    with pytest.raises(HTTPException) as caught:
        service.action("other-account", store.uid(), {**draft, "action": "confirm"})
    assert caught.value.status_code == 404

def test_repeat_event_and_changed_payload(owner):
    draft = create(owner)
    event = store.uid()
    payload = {**draft, "action": "confirm"}
    first = service.action(owner, event, payload)
    assert service.action(owner, event, payload) == first
    with pytest.raises(HTTPException):
        service.action(owner, event, {**payload, "action": "reject"})

def test_dispatch_and_complete(owner):
    draft = create(owner)
    result = service.action(owner, store.uid(), {**draft, "action": "confirm"})
    now = datetime.now(timezone.utc) + timedelta(seconds=3)
    service.tick(now)
    service.tick(now)
    with store.engine.connect() as c:
        reminder = store.get(c, owner, result["reminder_id"])
        assert reminder["body"]["delivery_count"] == 1
    service.action(owner, store.uid(), {"reminder_id": result["reminder_id"], "action": "complete"})
    service.tick(now + timedelta(minutes=16))
    with store.engine.connect() as c:
        reminder = store.get(c, owner, result["reminder_id"])
        assert reminder["body"]["status"] == "completed"
        assert reminder["body"]["delivery_count"] == 1

def test_reschedule_invalidates_old_instance(owner):
    original = service.action(owner, store.uid(), {**create(owner), "action": "confirm"})
    changed = service.draft(owner, {"operation": "update", "schedule_id": original["schedule_id"],
        "title": "改期", "due_at": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()}, store.uid())
    revised = service.action(owner, store.uid(), {**changed, "action": "confirm"})
    assert revised["schedule_id"] == original["schedule_id"]
    with store.engine.connect() as c:
        assert store.get(c, owner, original["reminder_id"])["body"]["status"] == "cancelled"
    service.action(owner, store.uid(), {"reminder_id": original["reminder_id"], "action": "complete"})
    with store.engine.connect() as c:
        assert store.get(c, owner, original["reminder_id"])["body"]["status"] == "cancelled"

def test_two_edit_drafts_cannot_overwrite_each_other(owner):
    original = service.action(owner, store.uid(), {**create(owner), "action": "confirm"})
    values = {"operation": "update", "schedule_id": original["schedule_id"], "title": "改期",
              "due_at": (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()}
    first = service.draft(owner, values, store.uid())
    second = service.draft(owner, values, store.uid())
    service.action(owner, store.uid(), {**first, "action": "confirm"})
    with pytest.raises(HTTPException) as caught:
        service.action(owner, store.uid(), {**second, "action": "confirm"})
    assert caught.value.status_code == 409

def test_daily_recurrence_and_expiration(owner):
    due = datetime.now(timezone.utc) - timedelta(days=3)
    d = service.draft(owner, {"title": "每日", "due_at": due.isoformat(), "repeat": "daily",
                             "tz": "Asia/Shanghai"}, store.uid())
    result = service.action(owner, store.uid(), {**d, "action": "confirm"})
    service.tick()
    with store.engine.connect() as c:
        assert store.get(c, owner, result["reminder_id"])["body"]["status"] == "expired"
        active = [r for r in store.listing(c, owner, "reminder") if r["body"]["status"] == "scheduled"]
        assert len(active) == 1
        assert datetime.fromisoformat(active[0]["body"]["due_at"]) > datetime.now(timezone.utc)

def test_expired_draft_does_not_commit(owner):
    d = create(owner)
    with store.transaction(owner) as c:
        row = store.get(c, owner, d["draft_id"])
        store.update(c, row, {**row["body"], "expires_at": "2000-01-01T00:00:00+00:00"})
    with pytest.raises(HTTPException):
        service.action(owner, store.uid(), {**d, "revision": 2, "action": "confirm"})
    with store.engine.connect() as c:
        assert not store.listing(c, owner, "schedule")

def test_note_is_saved_only_after_confirmation(owner):
    d = service.draft(owner, {"operation": "note", "title": "出门清单",
                      "content": "- 带伞\n- 带钥匙"}, store.uid())
    with store.engine.connect() as c:
        assert store.listing(c, owner, "note") == []
    response = service.action(owner, store.uid(), {**d, "action": "confirm"})
    with store.engine.connect() as c:
        notes = store.listing(c, owner, "note")
        assert len(notes) == 1
        assert notes[0]["id"] == response["note_id"]

def test_repeated_tool_call_reuses_same_draft(owner):
    run_id = store.uid()
    payload = {"title": "相同工具重试", "due_at": "2030-01-01T12:00:00+08:00"}
    first = service.draft(owner, payload, run_id)
    second = service.draft(owner, payload, run_id)
    assert first == second
    with store.engine.connect() as c:
        assert len(store.listing(c, owner, "draft")) == 1


def test_replacing_pending_draft_disables_old_confirmation(owner):
    old = create(owner)
    new = service.draft(owner, {"title": "改到四点", "due_at": "2030-01-01T16:00:00+08:00",
                        "replaces_draft_id": old["draft_id"]}, store.uid())
    result = service.action(owner, store.uid(), {**old, "action": "confirm"})
    assert result["status"] == "superseded"
    with store.engine.connect() as c:
        assert store.listing(c, owner, "schedule") == []
    service.action(owner, store.uid(), {**new, "action": "confirm"})
    with store.engine.connect() as c:
        assert len(store.listing(c, owner, "schedule")) == 1


def test_weekly_update_preserves_rule_and_snooze_only_moves_one_instance(owner):
    due = datetime.now(timezone.utc) + timedelta(days=7)
    original = service.draft(owner, {"title": "每周复盘", "due_at": due.isoformat(),
                             "tz": "Asia/Shanghai", "repeat": "weekly"}, store.uid())
    created = service.action(owner, store.uid(), {**original, "action": "confirm"})
    changed_due = due + timedelta(hours=1)
    change = service.draft(owner, {"operation": "update", "schedule_id": created["schedule_id"],
                          "due_at": changed_due.isoformat()}, store.uid())
    result = service.action(owner, store.uid(), {**change, "action": "confirm"})
    service.action(owner, store.uid(), {"reminder_id": result["reminder_id"], "action": "snooze"})
    with store.engine.connect() as c:
        schedule = store.get(c, owner, result["schedule_id"])
        assert schedule["body"]["repeat"] == "weekly"
        assert schedule["body"]["tz"] == "Asia/Shanghai"
        assert datetime.fromisoformat(schedule["body"]["due_at"]) == changed_due
        assert store.get(c, owner, created["reminder_id"])["body"]["status"] == "cancelled"
    service.action(owner, store.uid(), {"reminder_id": result["reminder_id"], "action": "complete"})
    service.tick(changed_due + timedelta(seconds=1))
    with store.engine.connect() as c:
        future = [r for r in store.listing(c, owner, "reminder") if r["body"]["status"] == "scheduled"]
        assert len(future) == 1
        assert datetime.fromisoformat(future[0]["body"]["due_at"]) == changed_due + timedelta(days=7)


def test_defaults_are_persisted_and_cancel_confirmation_identifies_original(owner):
    due = "2030-01-01T07:00:00+00:00"
    proposal = service.draft(owner, {"title": "原始面试", "due_at": due}, store.uid())
    created = service.action(owner, store.uid(), {**proposal, "action": "confirm"})
    with store.engine.connect() as c:
        saved = store.get(c, owner, created["schedule_id"])["body"]
        assert saved["tz"] == "Asia/Shanghai" and saved["repeat"] == "once" and saved["purpose"] == "agenda"
        assert saved["due_at"] == "2030-01-01T15:00:00+08:00"
    cancel = service.draft(owner, {"operation": "cancel", "schedule_id": created["schedule_id"],
                           "title": "错误的预览标题", "due_at": "2040-01-01T08:00:00+08:00"}, store.uid())
    with store.engine.connect() as c:
        snapshot = store.get(c, owner, cancel["draft_id"])["body"]
        assert snapshot["title"] == "原始面试" and snapshot["due_at"] == saved["due_at"]
        frames = c.execute(select(store.outbox.c.body).where(store.outbox.c.owner == owner)).scalars().all()
        frame = next(f for f in frames if f.get("payload", {}).get("draft_id") == cancel["draft_id"])
        assert frame["payload"]["lines"] == ["取消日程", "原始面试", "2030-01-01T15:00:00+08:00 Asia/Shanghai"]
    service.action(owner, store.uid(), {**cancel, "action": "confirm"})
    with store.engine.connect() as c:
        assert store.get(c, owner, created["schedule_id"])["body"]["status"] == "cancelled"


def test_legacy_open_draft_survives_normalization_and_continuation(owner):
    import hashlib
    import json
    values = {"title": "旧版待确认提醒", "due_at": "2030-01-01T07:00:00+00:00"}
    signature = hashlib.sha256(json.dumps({"values": values, "operation": "create", "target": None,
                                          "revision": None}, sort_keys=True).encode()).hexdigest()
    with store.transaction(owner) as c:
        parent = store.put(c, owner, "run", {"status": "limited"})
        child = store.put(c, owner, "run", {"status": "running", "continued_from": parent})
        identifier = store.put(c, owner, "draft", {**values, "operation": "create", "schedule_id": None,
            "target_revision": None, "signature": signature, "run_id": parent, "status": "pending",
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=15)).isoformat()})
    proposal = service.draft(owner, values, child)
    assert proposal == {"draft_id": identifier, "revision": 1}
    result = service.action(owner, store.uid(), {**proposal, "action": "confirm"})
    assert service.draft(owner, values, child)["draft_id"] == identifier
    with store.engine.connect() as c:
        assert len(store.listing(c, owner, "schedule")) == 1
        assert store.get(c, owner, result["schedule_id"])["body"]["tz"] == "Asia/Shanghai"
