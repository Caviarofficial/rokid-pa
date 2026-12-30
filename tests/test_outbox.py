import pytest
from sqlalchemy import select
from app.domain import store


def test_fact_and_message_rollback_together():
    store.initialize()
    owner = "outbox-" + store.uid()
    with pytest.raises(RuntimeError):
        with store.transaction(owner) as c:
            store.put(c, owner, "note", {"title": "rollback"})
            store.emit(c, owner, {"type": "output.answer", "payload": {"lines": ["rollback"]}})
            raise RuntimeError("simulated failure")
    with store.engine.connect() as c:
        assert store.listing(c, owner, "note") == []
        assert not c.execute(select(store.outbox).where(store.outbox.c.owner == owner)).first()


def test_publish_is_recoverable_and_idempotent():
    owner = "outbox-" + store.uid()
    with store.transaction(owner) as c:
        identifier = store.emit(c, owner, {"type": "output.answer", "payload": {"lines": ["persisted"]}})
    store.publish_outbox()
    store.publish_outbox()
    with store.engine.connect() as c:
        messages = c.execute(select(store.events).where(store.events.c.owner == owner,
            store.events.c.message_id == identifier)).all()
        assert len(messages) == 1
        assert c.execute(select(store.outbox.c.status).where(
            store.outbox.c.owner == owner)).scalar() == "published"


def test_pause_and_cancel_are_rechecked_at_publication():
    from app.domain import preferences
    owner = "outbox-" + store.uid()
    with store.transaction(owner) as c:
        reminder = store.put(c, owner, "reminder", {"status": "delivered", "purpose": "agenda"})
        message = store.emit(c, owner, {"type": "output.reminder", "payload": {"reminder_id": reminder}})
        preferences.save(c, owner, {"all_paused": True})
    store.publish_outbox()
    with store.transaction(owner) as c:
        assert not c.execute(select(store.events).where(store.events.c.message_id == message)).first()
        row = store.get(c, owner, reminder)
        store.update(c, row, {**row["body"], "status": "cancelled"})
        preferences.save(c, owner, {"all_paused": False})
    store.publish_outbox()
    with store.engine.connect() as c:
        assert not c.execute(select(store.events).where(store.events.c.message_id == message)).first()
        assert c.execute(select(store.outbox.c.status).where(store.outbox.c.message_id == message)).scalar() == "suppressed"


def test_care_queued_before_quiet_is_suppressed_if_delayed_into_quiet():
    from app.domain import preferences, service
    from app.domain.clock import set_time
    owner = "quiet-outbox-" + store.uid()
    with store.transaction(owner) as c:
        preferences.save(c, owner, {"proactive_enabled": True})
        set_time(c, owner, "2026-12-11T21:59:59+08:00")
    d = service.draft(owner, {"title": "关心", "due_at": "2026-12-11T21:59:59+08:00", "purpose": "care"}, "")
    saved = service.action(owner, store.uid(), {**d, "action": "confirm"})
    service.tick()
    with store.transaction(owner) as c:
        set_time(c, owner, "2026-12-11T22:00:01+08:00")
    store.publish_outbox()
    with store.engine.connect() as c:
        assert store.get(c, owner, saved["reminder_id"])["body"]["status"] == "expired"
        messages = c.execute(select(store.events.c.body).where(store.events.c.owner == owner)).scalars().all()
        assert not any(m["type"] == "output.reminder" for m in messages)
