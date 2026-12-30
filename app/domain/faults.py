"""Account-scoped replay-only failure controls, persisted across process restarts."""
import os
from app.domain import store

DEFAULT = {"provider_unavailable": False, "drop_receipts": False, "withhold_outbox": False,
           "tool_rate_limited": False, "tool_timeout": False}


def read(connection, owner):
    if os.getenv("PA_PROFILE", "replay") != "replay":
        return DEFAULT.copy()
    row = store.get(connection, owner, owner + ":faults", "faults")
    return {**DEFAULT, **(row["body"] if row else {})}


def save(connection, owner, values):
    identifier = owner + ":faults"
    row = store.get(connection, owner, identifier, "faults")
    result = {**read(connection, owner), **values}
    if row:
        store.update(connection, row, result)
    else:
        store.put(connection, owner, "faults", result, identifier)
    return result
