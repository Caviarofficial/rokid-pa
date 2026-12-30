import pytest
from fastapi import HTTPException
from sqlalchemy import select
from app.domain import store, service
from app.domain.clock import set_time
from app.harness.tools import execute


def test_virtual_clock_drives_real_ledger_and_keeps_wall_expiry():
    owner = "virtual-" + store.uid()
    with store.transaction(owner) as c:
        set_time(c, owner, "2026-12-11T17:00:00+08:00")
    d = service.draft(owner, {"title": "固定时钟", "due_at": "2026-12-11T17:45:00+08:00"}, "")
    result = service.action(owner, store.uid(), {**d, "action": "confirm"})
    service.tick()
    with store.engine.connect() as c:
        assert store.get(c, owner, result["reminder_id"])["body"]["delivery_count"] == 0
    with store.transaction(owner) as c:
        set_time(c, owner, "2026-12-11T17:45:00+08:00")
    service.tick()
    with store.engine.connect() as c:
        assert store.get(c, owner, result["reminder_id"])["body"]["delivery_count"] == 1
    assert execute(owner, "", "clock", {})["mode"] == "virtual"
    service.action(owner, store.uid(), {"reminder_id": result["reminder_id"], "action": "snooze"})
    with store.engine.connect() as c:
        assert store.get(c, owner, result["reminder_id"])["body"]["due_at"] == "2026-12-11T18:45:00+08:00"


def test_unanswered_reminder_retries_at_15_minutes_once_only():
    owner = "retry-boundary-" + store.uid()
    with store.transaction(owner) as c:
        set_time(c, owner, "2030-01-01T17:00:00+08:00")
    d = service.draft(owner, {"title": "未响应规则", "due_at": "2030-01-01T17:00:00+08:00"}, "")
    saved = service.action(owner, store.uid(), {**d, "action": "confirm"})
    for instant, expected in (("17:00:00", 1), ("17:14:59", 1), ("17:15:00", 2), ("18:00:00", 2)):
        with store.transaction(owner) as c:
            set_time(c, owner, "2030-01-01T" + instant + "+08:00")
        service.tick()
        service.tick()
        store.publish_outbox()
        store.publish_outbox()
        with store.engine.connect() as c:
            record = store.get(c, owner, saved["reminder_id"])
            assert record["body"]["delivery_count"] == expected
            events = c.execute(select(store.events.c.body).where(store.events.c.owner == owner)).scalars().all()
            notifications = [e for e in events if e["type"] == "output.reminder"]
            assert len(notifications) == expected
            assert len({e["message_id"] for e in notifications}) == expected


def test_versioned_reminder_snooze_can_only_apply_to_displayed_revision():
    owner = "physical-key-" + store.uid()
    with store.transaction(owner) as c:
        set_time(c, owner, "2030-01-01T17:00:00+08:00")
    draft = service.draft(owner, {"title": "实体键验收", "due_at": "2030-01-01T17:00:00+08:00"}, "")
    reminder = service.action(owner, store.uid(), {**draft, "action": "confirm"})["reminder_id"]
    service.tick()
    with store.engine.connect() as c:
        displayed = store.get(c, owner, reminder)
    action = {"action": "snooze", "reminder_id": reminder, "revision": displayed["revision"]}
    result = service.action(owner, "same-gesture", action)
    assert service.action(owner, "same-gesture", action) == result
    with pytest.raises(HTTPException) as conflict:
        service.action(owner, "different-gesture", action)
    assert conflict.value.status_code == 409
    with store.engine.connect() as c:
        after = store.get(c, owner, reminder)
    assert after["revision"] == displayed["revision"] + 1
    assert after["body"]["due_at"] == "2030-01-01T18:00:00+08:00"


def test_worker_catchup_orders_reminders_by_due_time_and_spaces_retries():
    owner = "worker-recovery-" + store.uid()
    prefix = "2030-01-01T"
    with store.transaction(owner) as c:
        set_time(c, owner, prefix + "09:00:00+08:00")
    for title, due in (("乙", "09:05:00"), ("甲", "09:04:00")):
        draft = service.draft(owner, {"title": title, "due_at": prefix + due + "+08:00"}, "")
        service.action(owner, store.uid(), {**draft, "action": "confirm"})

    def dispatch(instant):
        with store.transaction(owner) as c:
            set_time(c, owner, prefix + instant + "+08:00")
        service.tick()
        service.tick()
        store.publish_outbox()
        store.publish_outbox()
        with store.engine.connect() as c:
            events = c.execute(select(store.events.c.body).where(
                store.events.c.owner == owner).order_by(store.events.c.cursor)).scalars()
            return [e["payload"]["lines"][0] for e in events if e["type"] == "output.reminder"]

    assert dispatch("10:00:00") == ["甲", "乙"]
    assert dispatch("10:14:59") == ["甲", "乙"]
    assert dispatch("10:15:00") == ["甲", "乙", "甲", "乙"]
    assert dispatch("11:00:00") == ["甲", "乙", "甲", "乙"]
