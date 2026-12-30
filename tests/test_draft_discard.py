from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import pytest
from fastapi import HTTPException
from sqlalchemy import select
from app.domain import store, service
from app.harness import tools


@pytest.fixture
def context():
    store.initialize()
    owner = "discard-" + store.uid()
    with store.transaction(owner) as c:
        run = store.put(c, owner, "run", {"status": "running"})
    draft = service.draft(owner, {"title": "出发", "due_at": "2030-01-01T18:15:00+08:00"}, run)
    return owner, run, draft


def test_tool_discard_blocks_old_card_and_preserves_checklist(context):
    owner, run, draft = context
    note = service.draft(owner, {"operation": "note", "title": "携带清单", "content": "身份证、取件码"}, run)
    result = tools.execute(owner, run, "draft_discard", draft)
    assert result == {"draft_id": draft["draft_id"], "status": "rejected", "changed": True}
    assert tools.execute(owner, run, "draft_discard", draft)["changed"] is False
    assert service.action(owner, store.uid(), {**draft, "action": "confirm"})["status"] == "rejected"
    service.action(owner, store.uid(), {**note, "action": "confirm"})
    with store.engine.connect() as c:
        assert not store.listing(c, owner, "schedule") and not store.listing(c, owner, "reminder")
        assert len(store.listing(c, owner, "note")) == 1
        retired = store.get(c, owner, draft["draft_id"], "draft")
        assert retired["body"]["discard_run_id"] == run and retired["revision"] == 2
        events = c.execute(select(store.events.c.body).where(store.events.c.owner == owner)).scalars().all()
        assert len([e for e in events if e.get("run_id") == run and e["type"] == "state.changed"]) == 1


def test_discard_foreign_draft_is_rejected(context):
    owner, run, draft = context
    other = "other-" + store.uid()
    with store.transaction(other) as c:
        other_run = store.put(c, other, "run", {"status": "running"})
    with pytest.raises(HTTPException) as caught:
        tools.execute(other, other_run, "draft_discard", draft)
    assert caught.value.status_code == 404
    with store.engine.connect() as c:
        assert store.get(c, owner, draft["draft_id"])["body"]["status"] == "pending"


def test_stale_revision_cannot_discard_updated_proposal(context):
    owner, run, draft = context
    with store.transaction(owner) as c:
        row = store.get(c, owner, draft["draft_id"])
        store.update(c, row, {**row["body"], "title": "更新过的出发"})
    with pytest.raises(HTTPException) as caught:
        tools.execute(owner, run, "draft_discard", draft)
    assert caught.value.status_code == 409
    with store.engine.connect() as c:
        assert store.get(c, owner, draft["draft_id"])["body"]["status"] == "pending"


@pytest.mark.parametrize("kind", ["schedule", "note"])
def test_discard_cannot_delete_committed_business_records(context, kind):
    owner, run, draft = context
    if kind == "note":
        draft = service.draft(owner, {"operation": "note", "title": "已保存清单", "content": "钥匙"}, run)
    saved = service.action(owner, store.uid(), {**draft, "action": "confirm"})
    with pytest.raises(HTTPException) as caught:
        tools.execute(owner, run, "draft_discard", draft)
    assert caught.value.status_code == 409
    with store.engine.connect() as c:
        assert len(store.listing(c, owner, kind)) == 1
        assert store.get(c, owner, saved[kind + "_id"])["body"]["status"] == "active"


@pytest.mark.parametrize("status", ["cancelled", "completed", "failed", "missing"])
def test_inactive_run_cannot_discard(context, status):
    owner, run, draft = context
    if status == "missing":
        run = store.uid()
    else:
        with store.transaction(owner) as c:
            row = store.get(c, owner, run)
            store.update(c, row, {**row["body"], "status": status})
    with pytest.raises(HTTPException) as caught:
        tools.execute(owner, run, "draft_discard", draft)
    assert caught.value.status_code == 409
    with store.engine.connect() as c:
        assert store.get(c, owner, draft["draft_id"])["body"]["status"] == "pending"


def test_expired_proposal_cannot_be_discarded_or_committed(context):
    owner, run, draft = context
    with store.transaction(owner) as c:
        row = store.get(c, owner, draft["draft_id"])
        store.update(c, row, {**row["body"], "expires_at": (datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat()})
    with pytest.raises(HTTPException) as caught:
        tools.execute(owner, run, "draft_discard", {**draft, "revision": 2})
    assert caught.value.detail == "draft expired"
    with pytest.raises(HTTPException):
        service.action(owner, store.uid(), {**draft, "revision": 2, "action": "confirm"})


def test_confirm_discard_race_serializes_without_deleting_saved_schedule(context):
    owner, run, _ = context
    for _ in range(8):
        draft = service.draft(owner, {"title": store.uid(), "due_at": "2030-01-01T18:15:00+08:00"}, run)
        def apply(discard):
            try:
                return (tools.execute(owner, run, "draft_discard", draft) if discard else
                        service.action(owner, store.uid(), {**draft, "action": "confirm"}))
            except HTTPException as error:
                assert error.status_code == 409
                return {"error": error.detail}
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(apply, [True, False]))
        with store.engine.connect() as c:
            row = store.get(c, owner, draft["draft_id"])
            schedules = [s for s in store.listing(c, owner, "schedule") if s["body"]["title"] == row["body"]["title"]]
        if row["body"]["status"] == "rejected":
            assert not schedules and results[1]["status"] == "rejected"
        else:
            assert row["body"]["status"] == "committed" and len(schedules) == 1
            assert "error" in results[0]


def test_discard_superseded_proposal_does_not_touch_replacement(context):
    owner, run, draft = context
    replacement = service.draft(owner, {"title": "新出发时间", "due_at": "2030-01-01T19:00:00+08:00",
                                       "replaces_draft_id": draft["draft_id"]}, run)
    assert tools.execute(owner, run, "draft_discard", draft)["status"] == "superseded"
    with store.engine.connect() as c:
        assert store.get(c, owner, replacement["draft_id"])["body"]["status"] == "pending"


def test_checklist_revision_replaces_old_card_without_duplicate_notes(context):
    owner, run, _ = context
    first = tools.execute(owner, run, "note_propose", {"title": "携带清单", "content": "手机、袋子"})
    revised = tools.execute(owner, run, "note_propose", {"title": "携带清单", "content": "身份证、取件码",
                                                         "replaces_draft_id": first["draft_id"]})
    assert service.action(owner, store.uid(), {"draft_id": first["draft_id"], "revision": first["revision"], "action": "confirm"})["status"] == "superseded"
    for _ in range(2):
        service.action(owner, store.uid(), {"draft_id": revised["draft_id"], "revision": revised["revision"], "action": "confirm"})
    with store.engine.connect() as c:
        notes = store.listing(c, owner, "note")
        assert len(notes) == 1 and notes[0]["body"]["content"] == "身份证、取件码"
