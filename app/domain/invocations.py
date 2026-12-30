"""Encrypted tickets keep dialogue and media out of visual-editor logs."""
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException
from sqlalchemy import select
from app.domain import store
from app.domain.private_data import seal, unseal


def create(owner, run_id, payload):
    with store.transaction(owner) as connection:
        return store.put(connection, owner, "invocation", {
            "run_id": run_id, "status": "pending", "encrypted": seal(payload),
            "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=2)).isoformat()})


def claim(identifier):
    with store.engine.connect() as connection:
        row = connection.execute(select(store.records).where(
            store.records.c.id == identifier, store.records.c.kind == "invocation")).mappings().first()
    if not row:
        raise HTTPException(404, "invocation not found")
    with store.transaction(row["owner"]) as connection:
        current = store.get(connection, row["owner"], identifier, "invocation")
        body = current["body"]
        if body["status"] == "completed":
            return current, None
        if body["status"] != "pending":
            raise HTTPException(409, "invocation already executing or failed")
        if datetime.fromisoformat(body["expires_at"]) < datetime.now(timezone.utc):
            raise HTTPException(410, "invocation expired")
        payload = unseal(body["encrypted"])
        if payload["owner"] != row["owner"]:
            raise HTTPException(403)
        store.update(connection, current, {**body, "status": "executing"})
        return current, payload


def finish(record, result=None):
    with store.transaction(record["owner"]) as connection:
        current = store.get(connection, record["owner"], record["id"], "invocation")
        task = store.get(connection, record["owner"], current["body"]["run_id"], "run")
        if not task or task["body"]["status"] != "running":
            body = {"status": "revoked", "run_id": current["body"]["run_id"]}
        elif result is None:
            body = {"status": "failed", "run_id": current["body"]["run_id"]}
        else:
            body = {"status": "completed", "run_id": current["body"]["run_id"], "result": seal(result), "expires_at": current["body"].get("expires_at")}
        store.update(connection, current, body)


def result(owner, identifier):
    with store.transaction(owner) as connection:
        row = store.get(connection, owner, identifier, "invocation")
        if not row or row["body"]["status"] != "completed":
            raise ValueError("invocation_result_unavailable")
        value = unseal(row["body"]["result"])
        store.update(connection, row, {"status": "consumed", "run_id": row["body"]["run_id"]})
        return value


def cleanup():
    current = datetime.now(timezone.utc)
    with store.engine.connect() as connection:
        rows = connection.execute(select(store.records).where(
            store.records.c.kind == "invocation")).mappings().all()
    for row in rows:
        if row["body"].get("expires_at") and datetime.fromisoformat(row["body"]["expires_at"]) <= current:
            with store.transaction(row["owner"]) as connection:
                latest = store.get(connection, row["owner"], row["id"], "invocation")
                if latest["body"].get("expires_at") and datetime.fromisoformat(latest["body"]["expires_at"]) <= current:
                    store.update(connection, latest, {"status": "expired", "run_id": latest["body"]["run_id"]})
