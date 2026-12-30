"""Encrypted per-account conversational records; keys live outside the repository."""
import json
import os
from pathlib import Path
from cryptography.fernet import Fernet
from app.domain import store


def cipher():
    directory = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa")) / "keys"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    keyfile = directory / "conversation.key"
    try:
        fd = os.open(keyfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "wb") as file:
            file.write(Fernet.generate_key())
    return Fernet(keyfile.read_bytes())


def seal(value):
    return cipher().encrypt(json.dumps(value, ensure_ascii=False).encode()).decode()


def unseal(value):
    return json.loads(cipher().decrypt(value.encode()))


def memory_body(body):
    if body.get("status") == "deleted":
        return body
    result = {**{k: v for k, v in body.items() if k not in {"encrypted", "source_encrypted"}},
              "text": unseal(body["encrypted"]) if "encrypted" in body else body.get("text", "")}
    if body.get("source_encrypted"):
        result["source_text"] = unseal(body["source_encrypted"])
    return result


def history(owner):
    with store.engine.connect() as c:
        rows = store.listing(c, owner, "conversation")
    rows.sort(key=lambda row: row["body"].get("at", ""))
    return [unseal(row["body"]["encrypted"]) for row in rows[-12:] if "encrypted" in row["body"]]


def append(owner, role, content, run_id=None):
    with store.transaction(owner) as c:
        if run_id:
            task = store.get(c, owner, run_id, "run")
            if not task or task["body"]["status"] != "completed" or task["body"].get("context_revoked"):
                return
        store.put(c, owner, "conversation", {"at": store.timestamp(),
                  "encrypted": seal({"role": role, "content": content})})
        rows = store.listing(c, owner, "conversation")
        rows.sort(key=lambda row: row["body"].get("at", ""))
        for row in rows[:-12]:
            c.execute(store.records.delete().where(store.records.c.id == row["id"],
                      store.records.c.owner == owner))
