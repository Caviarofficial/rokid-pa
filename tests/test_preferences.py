from datetime import datetime, timezone
from app.domain import store, service, preferences
from app.domain.recovery import recover


def test_care_requires_consent_and_is_limited():
    owner = "care-" + store.uid()
    instant = datetime.fromisoformat("2030-01-01T12:00:00+08:00")
    with store.transaction(owner) as c:
        assert not preferences.may_send(c, owner, instant, care=True)
        preferences.save(c, owner, {"proactive_enabled": True})
        assert preferences.may_send(c, owner, instant, care=True)
        preferences.record_care(c, owner, instant)
        preferences.record_care(c, owner, instant)
        assert not preferences.may_send(c, owner, instant, care=True)
        assert preferences.may_send(c, owner, instant, care=False)
        preferences.save(c, owner, {"all_paused": True})
        assert not preferences.may_send(c, owner, instant, care=False)


def test_quiet_hours_and_day_boundary():
    owner = "quiet-" + store.uid()
    with store.transaction(owner) as c:
        preferences.save(c, owner, {"proactive_enabled": True})
        assert not preferences.may_send(c, owner, datetime.fromisoformat("2030-01-01T23:00:00+08:00"), True)
        assert not preferences.may_send(c, owner, datetime.fromisoformat("2030-01-02T07:00:00+08:00"), True)
        assert preferences.may_send(c, owner, datetime.fromisoformat("2030-01-02T08:00:00+08:00"), True)


def test_recovery_invalidates_orphaned_draft():
    owner = "recovery-" + store.uid()
    with store.transaction(owner) as c:
        run_id = store.put(c, owner, "run", {"status": "running", "created_at": "2000-01-01T00:00:00+00:00"})
    draft = service.draft(owner, {"title": "中断任务", "due_at": "2030-01-01T12:00:00+08:00"}, run_id)
    recover()
    with store.engine.connect() as c:
        assert store.get(c, owner, run_id)["body"]["status"] == "failed"
        assert store.get(c, owner, draft["draft_id"])["body"]["status"] == "superseded"
