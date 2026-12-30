"""Exercise a restored database on a disposable, network-isolated stack."""
import os
import sys
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select

from app.adapters.devices import RokidChannel
from app.adapters.rokid_notifications import dispatch
from app.domain import service, store
from app.domain.private_data import memory_body, unseal


owner = "restore-drill"
drill_id = "restore-drill-future"
seed_id = "restore-drill-already-sent"
clock = datetime.now(timezone.utc)


def verify_archive():
    with store.engine.connect() as db:
        archive = db.execute(select(store.records).where(store.records.c.owner != owner)).mappings().all()
        stats = db.execute(select(store.events.c.owner, func.count()).group_by(store.events.c.owner)).all()
    memory_count = encrypted_count = 0
    accepted = {}
    for row in archive:
        body = row["body"]
        if row["kind"] == "memory" and body.get("status") != "deleted":
            memory_body(body)
            memory_count += bool(body.get("encrypted"))
        for field in ("encrypted", "source_encrypted"):
            if body.get(field):
                unseal(body[field])
                encrypted_count += 1
        if row["kind"] == "rokid_notification" and body.get("status") == "accepted":
            accepted.setdefault(row["owner"], set()).add(body["message_id"])
    assert encrypted_count > 0, "backup did not exercise the encryption key"
    print(f"archive records={len(archive)} events={sum(count for key, count in stats if key != owner)} "
          f"decrypted_fields={encrypted_count} encrypted_memories={memory_count} "
          f"archived_accepted={sum(len(ids) for ids in accepted.values())}")
    return accepted


def seed():
    with store.transaction(owner) as db:
        assert store.get(db, owner, drill_id) is None
        past = (clock - timedelta(minutes=2)).isoformat()
        future = (clock + timedelta(minutes=2)).isoformat()
        old = store.put(db, owner, "reminder", {"title": "restore sent", "status": "delivered",
                        "due_at": past, "last_delivered_at": past, "delivery_count": 1})
        store.put(db, owner, "reminder", {"title": "restore future", "status": "scheduled",
                  "due_at": future, "delivery_count": 0}, drill_id)
        store.emit(db, owner, {"type": "output.reminder", "payload": {"reminder_id": old,
                   "delivery_attempt": 1, "lines": ["restore sent"]}}, seed_id)
        store.put(db, owner, "rokid_notification", {"status": "accepted", "message_id": seed_id},
                  f"rokid-notification:{owner}:{seed_id}")
    store.publish_outbox()


def exercise(expect_new):
    with store.transaction(owner) as db:
        due = datetime.fromisoformat(store.get(db, owner, drill_id)["body"]["due_at"])
    # The restored service still carries out the real tick/publish path.
    service.tick(due + timedelta(seconds=1))
    store.publish_outbox()
    requests = []

    def provider(request):
        import json
        requests.append(json.loads(request.content)["message_id"])
        return httpx.Response(200, json={"code": 1, "data": {"success": True}})

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        channel = RokidChannel("drill", {owner: {"account_id": "drill", "agent_id": "drill"}}, client)
        dispatch(channel)
        dispatch(channel)
    assert len(requests) == expect_new, requests
    assert seed_id not in requests
    with store.transaction(owner) as db:
        assert store.get(db, owner, drill_id)["body"]["delivery_count"] == 1
        assert len([row for row in store.listing(db, owner, "rokid_notification")
                    if row["body"]["status"] == "accepted"]) == 2
    print(f"restore reminder sends={len(requests)} prior resend=0")


def verify_prior_acceptance(accepted):
    sent = []

    def provider(request):
        import json
        sent.append(json.loads(request.content)["message_id"])
        return httpx.Response(200, json={"code": 1, "data": {"success": True}})

    with httpx.Client(transport=httpx.MockTransport(provider)) as client:
        channel = RokidChannel("drill", {account: {"account_id": account, "agent_id": "drill"}
                                       for account in accepted}, client)
        dispatch(channel)
    previously_sent = set().union(*accepted.values()) if accepted else set()
    assert not previously_sent.intersection(sent)
    print(f"archived acceptance checkpoints preserved={len(previously_sent)}")


if __name__ == "__main__":
    target = urlsplit(os.environ.get("DATABASE_URL", ""))
    if target.hostname != "restore-db" or target.path != "/pa_restore_drill":
        raise SystemExit("This command requires the disposable database from verify-restore-hk.sh")
    phase = sys.argv[1]
    store.initialize()
    accepted = verify_archive()
    if phase == "baseline":
        seed()
    elif phase == "upgrade":
        exercise(1)
        verify_prior_acceptance(accepted)
    elif phase == "rollback":
        exercise(0)
    else:
        raise SystemExit("phase must be baseline, upgrade or rollback")
