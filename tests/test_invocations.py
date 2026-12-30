from datetime import datetime, timedelta, timezone
import pytest
from fastapi import HTTPException
from app.domain import store, invocations


def test_ticket_hides_context_and_is_consumed_once():
    store.initialize()
    owner = "ticket-" + store.uid()
    with store.transaction(owner) as connection:
        run_id = store.put(connection, owner, "run", {"status": "running"})
    identifier = invocations.create(owner, run_id, {"owner": owner, "run_id": run_id,
        "system": "test", "messages": [{"role": "user", "content": "合成私密信息"}]})
    with store.engine.connect() as connection:
        assert "合成私密信息" not in str(store.get(connection, owner, identifier))
    record, payload = invocations.claim(identifier)
    assert payload["owner"] == owner
    with pytest.raises(HTTPException):
        invocations.claim(identifier)
    invocations.finish(record, {"answer": "完成", "steps": 0, "usage": {}})
    assert invocations.result(owner, identifier)["answer"] == "完成"
    with pytest.raises(ValueError):
        invocations.result(owner, identifier)


def test_expired_ticket_drops_encrypted_payload():
    owner = "ticket-" + store.uid()
    identifier = invocations.create(owner, "", {"owner": owner, "run_id": "", "messages": []})
    with store.transaction(owner) as connection:
        row = store.get(connection, owner, identifier)
        store.update(connection, row, {**row["body"], "expires_at": "2000-01-01T00:00:00+00:00"})
    invocations.cleanup()
    with store.engine.connect() as connection:
        body = store.get(connection, owner, identifier)["body"]
        assert body["status"] == "expired" and "encrypted" not in body
