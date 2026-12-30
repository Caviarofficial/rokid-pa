"""Reconcile orphaned model runs after process interruption."""
from datetime import datetime, timedelta, timezone
from sqlalchemy import select
from app.domain import store


def recover(current=None):
    current = current or datetime.now(timezone.utc)
    with store.engine.connect() as c:
        owners = c.execute(select(store.records.c.owner).where(
            ((store.records.c.kind == "run") & (store.records.c.body["status"].as_string() == "running")) |
            ((store.records.c.kind == "draft") & (store.records.c.body["status"].as_string() == "pending"))
        ).distinct()).scalars().all()
    for owner in owners:
        with store.transaction(owner) as c:
            for draft in store.listing(c, owner, "draft"):
                if draft["body"]["status"] == "pending" and datetime.fromisoformat(draft["body"]["expires_at"]) <= current:
                    store.update(c, draft, {**draft["body"], "status": "expired"})
                    store.emit(c, owner, {"type": "state.changed", "payload": {"id": draft["id"], "status": "expired"}})
            for run in store.listing(c, owner, "run"):
                body = run["body"]
                if body["status"] != "running" or not body.get("created_at"):
                    continue
                if datetime.fromisoformat(body["created_at"]) + timedelta(seconds=120) > current:
                    continue
                store.update(c, run, {**body, "status": "failed", "error": "execution_interrupted_or_expired"})
                for draft in store.listing(c, owner, "draft"):
                    if draft["body"]["run_id"] == run["id"] and draft["body"]["status"] == "pending":
                        store.update(c, draft, {**draft["body"], "status": "superseded"})
                store.emit(c, owner, {"type": "output.answer", "run_id": run["id"], "payload": {
                    "status": "failed", "lines": ["上次处理被中断，未确认的草稿已失效。已保存的事项可在日程中查看。"]}})
