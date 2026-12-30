"""Idempotent synthetic fixtures; does not replace existing account records."""
import os
from app.domain import store
from app.domain.private_data import seal

if os.getenv("PA_PROFILE", "replay") != "replay":
    raise SystemExit("Synthetic seeding requires replay profile")
store.initialize()
for owner in ["alice", "bob"]:
    with store.transaction(owner) as connection:
        for role in ["phone", "glasses"]:
            identifier = owner + "-" + role
            if not store.get(connection, owner, identifier, "device"):
                store.put(connection, owner, "device",
                    {"text": True, "camera": role == "phone", "rendered_receipt": True, "audio": False}, identifier)
        identifier = "seed:" + owner + ":work-hours"
        if not store.get(connection, owner, identifier, "memory"):
            store.put(connection, owner, "memory", {"status": "confirmed",
                "encrypted": seal("合成演示资料：工作日17:30下班"), "source": "fixture://demo",
                "created_at": store.timestamp()}, identifier)
print("Synthetic alice/bob fixtures ready; repeat execution preserves existing data")
