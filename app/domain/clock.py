"""Per-account scheduling clock. Authentication expiry always uses wall time."""
import os
from datetime import datetime, timezone
from app.domain import store


def read(connection, owner):
    if os.getenv("PA_PROFILE", "replay") == "replay":
        row = store.get(connection, owner, owner + ":clock", "clock")
        if row and row["body"].get("now"):
            return datetime.fromisoformat(row["body"]["now"]), "virtual"
    return datetime.now(timezone.utc), "system"


def set_time(connection, owner, value):
    identifier = owner + ":clock"
    row = store.get(connection, owner, identifier, "clock")
    body = {"now": value}
    if row:
        store.update(connection, row, body)
    else:
        store.put(connection, owner, "clock", body, identifier)
    return body
