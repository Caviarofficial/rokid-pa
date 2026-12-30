import os
import hashlib
import json
import re
import unicodedata
from pathlib import Path
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks, Response
from pydantic import BaseModel, Field, ConfigDict
from sqlalchemy import select
from app.domain import service, store
from app.domain.private_data import seal, memory_body
from app.harness.runner import run
from app.settings import query_mode

from app.ports.protocol import DeviceInput as Input


def glass_confirmation_text(text):
    command = re.sub(r"[。！!，,、：:\s]", "", unicodedata.normalize("NFKC", text))
    return re.fullmatch(
        r"(?:乐奇)?(?:(?:让|向|对|请)?PA)?(?:确认(?:保存)?|取消草稿)(?:编号)?"
        r"[a-z0-9零〇一二两三四五六七八九幺]{0,16}(?:号|号草稿|的草稿)?", command, re.IGNORECASE)


def glass_schema_echo(text):
    if not text.lstrip().startswith("{"):
        return False
    try:
        value = json.loads(text)
    except ValueError:
        return False
    return (isinstance(value, dict) and set(value) == {"description", "type"}
            and value["type"] == "string" and isinstance(value["description"], str))


class ContinueInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    event_id: str = Field(min_length=1, max_length=200)
    device_id: str = Field(min_length=1, max_length=160)

def router(account):
    routes = APIRouter()

    def submit(body: Input, background: BackgroundTasks, owner, continued_from=None):
        from sqlalchemy import select
        key = owner + ":input:" + body.event_id
        fingerprint_data = body.model_dump()
        if continued_from:
            fingerprint_data["continued_from"] = continued_from
        fingerprint = hashlib.sha256(json.dumps(fingerprint_data, sort_keys=True).encode()).hexdigest()
        with store.transaction(owner) as c:
            if continued_from:
                previous = store.get(c, owner, continued_from, "run")
                if (not previous or previous["body"]["status"] not in {"failed", "limited"}
                        or previous["body"].get("context_revoked")):
                    raise HTTPException(409, "run cannot be continued")
            if not store.get(c, owner, body.device_id, "device"):
                raise HTTPException(403, "device not bound")
            old = c.execute(select(store.requests).where(store.requests.c.id == key)).mappings().first()
            if old:
                if old["body"].get("fingerprint") != fingerprint:
                    raise HTTPException(409, "event_id reused with different input")
                return {"run_id": old["body"]["run_id"]}
            if body.replay_tools is not None and os.getenv("PA_PROFILE", "replay") != "replay":
                raise HTTPException(403, "replay tools disabled")
            schema_echo = body.device_id.startswith("aiui-") and glass_schema_echo(body.text)
            if (body.device_id.startswith("aiui-") and not continued_from and not body.media_ref
                    and body.replay_tools is None and (schema_echo or glass_confirmation_text(body.text))):
                message = ("本轮没有收到实际语音，草稿未改动。请再说确认编号，或说读草稿。"
                           if schema_echo else "这次没有处理确认。请核对草稿并逐位重报四位编号。")
                identifier = store.put(c, owner, "run", {"status": "completed", "created_at": store.timestamp(),
                    "device_id": body.device_id, "steps": 0, "usage": {}})
                store.emit(c, owner, {"type": "output.answer", "run_id": identifier, "payload": {
                    "status": "completed", "lines": [message]}})
                c.execute(store.requests.insert().values(id=key, owner=owner,
                    body={"run_id": identifier, "fingerprint": fingerprint}))
                return {"run_id": identifier}
            voice_turn = None
            voice_key = owner + ":aiui-voice-turn:" + body.device_id
            if body.device_id.startswith("aiui-"):
                voice_turn = store.get(c, owner, voice_key, "aiui_voice_turn")
                if voice_turn:
                    previous_id = voice_turn["body"]["run_id"]
                    preserve = ()
                    if not body.media_ref:
                        from app.harness.combinations import departure_followup, new_departure_request
                        if departure_followup(body.text) and not new_departure_request(body.text):
                            previous = store.get(c, owner, previous_id, "run")
                            if previous and previous["body"]["status"] == "completed":
                                plan = previous["body"].get("departure_context") or {}
                                preserve = (plan.get("departure_id"), plan.get("note_id"))
                    service.supersede_voice_turn(c, owner, previous_id, preserve_drafts=preserve)
            definition = Path("flows/personal-agent.json")
            identifier = store.put(c, owner, "run", {"status": "running", "created_at": store.timestamp(),
                "source_encrypted": seal(body.text), "media_ref": body.media_ref,
                "device_id": body.device_id,
                "query_mode": query_mode(),
                "definition_sha256": hashlib.sha256(definition.read_bytes()).hexdigest() if definition.exists() else None,
                "model": os.getenv("MODEL_NAME"), "engine": os.getenv("PA_AGENT_ENGINE", "direct")})
            if continued_from:
                child = store.get(c, owner, identifier, "run")
                store.update(c, child, {**child["body"], "continued_from": continued_from})
            if body.device_id.startswith("aiui-"):
                if voice_turn:
                    store.update(c, voice_turn, {"run_id": identifier})
                else:
                    store.put(c, owner, "aiui_voice_turn", {"run_id": identifier}, voice_key)
            c.execute(store.requests.insert().values(id=key, owner=owner, body={"run_id": identifier, "fingerprint": fingerprint}))
        background.add_task(run, owner, identifier, body.text, body.replay_tools, body.media_ref)
        return {"run_id": identifier}

    @routes.post("/v1/inputs")
    def inputs(body: Input, background: BackgroundTasks, owner=Depends(account)):
        return submit(body, background, owner)

    @routes.get("/v1/messages/{identifier}")
    def message(identifier: str, response: Response, owner=Depends(account)):
        with store.engine.connect() as c:
            row = c.execute(select(store.events.c.body).where(store.events.c.owner == owner,
                store.events.c.message_id == identifier)).first()
            if not row:
                row = c.execute(select(store.outbox.c.body).where(store.outbox.c.owner == owner,
                    store.outbox.c.message_id == identifier)).first()
            if not row:
                raise HTTPException(404)
            response.headers["Cache-Control"] = "no-store"
            return row[0]

    @routes.post("/v1/runs/{identifier}/continue")
    def continue_run(identifier: str, body: ContinueInput, background: BackgroundTasks, owner=Depends(account)):
        from app.domain.private_data import unseal
        with store.engine.connect() as c:
            previous = store.get(c, owner, identifier, "run")
            if not previous:
                raise HTTPException(404)
            data = previous["body"]
            if data["status"] not in {"failed", "limited"} or data.get("context_revoked") or not data.get("source_encrypted"):
                raise HTTPException(409, "run cannot be continued")
            if data.get("media_ref"):
                raise HTTPException(409, "image was removed; upload it again to retry")
            text = unseal(data["source_encrypted"])
        return submit(Input(event_id=body.event_id, device_id=body.device_id, text=text), background, owner, identifier)

    @routes.post("/v1/runs/{identifier}/cancel")
    def cancel(identifier: str, owner=Depends(account)):
        with store.transaction(owner) as c:
            row = store.get(c, owner, identifier, "run")
            if not row:
                raise HTTPException(404)
            status = row["body"]["status"]
            if row["body"]["status"] == "running":
                store.update(c, row, {**row["body"], "status": "cancelled"})
                status = "cancelled"
                for draft in store.listing(c, owner, "draft"):
                    if draft["body"]["run_id"] == identifier and draft["body"]["status"] == "pending":
                        store.update(c, draft, {**draft["body"], "status": "superseded"})
        return {"status": status}

    @routes.get("/v1/memories/export")
    def export_memories(owner=Depends(account)):
        with store.engine.connect() as c:
            return {"version": 1, "exported_at": store.timestamp(), "memories": [
                {**row, "body": memory_body(row["body"])}
                for row in store.listing(c, owner, "memory") if row["body"]["status"] != "deleted"]}

    @routes.get("/v1/memories/{identifier}")
    def get_memory(identifier: str, owner=Depends(account)):
        with store.engine.connect() as c:
            row = store.get(c, owner, identifier, "memory")
            if not row or row["body"]["status"] == "deleted":
                raise HTTPException(404)
            return {**row, "body": memory_body(row["body"])}

    @routes.patch("/v1/memories/{identifier}")
    def memory(identifier: str, body: dict, revision: int | None = None, owner=Depends(account)):
        with store.transaction(owner) as c:
            row = store.get(c, owner, identifier, "memory")
            if not row or row["body"]["status"] == "deleted":
                raise HTTPException(404)
            if revision is not None and revision != row["revision"]:
                raise HTTPException(409, "memory changed; review it again")
            text = body.get("text", memory_body(row["body"])["text"])
            if not isinstance(text, str) or not 0 < len(text) <= 1000:
                raise HTTPException(422)
            store.update(c, row, {**{k:v for k,v in row["body"].items() if k != "text"}, "encrypted": seal(text), "status": "confirmed"})
        return {"status": "confirmed"}

    @routes.delete("/v1/memories/{identifier}")
    def forget(identifier: str, revision: int | None = None, owner=Depends(account)):
        with store.transaction(owner) as c:
            row = store.get(c, owner, identifier, "memory")
            if not row:
                raise HTTPException(404)
            if row["body"]["status"] == "deleted":
                return {"status": "deleted"}
            if revision is not None and revision != row["revision"]:
                raise HTTPException(409, "memory changed; review it again")
            if revision is not None and row["body"]["status"] == "pending":
                store.update(c, row, {"status": "deleted"})
                store.emit(c, owner, {"type": "state.changed", "payload": {"id": identifier}})
                return {"status": "deleted"}
            store.update(c, row, {"status": "deleted"})
            # Stop in-flight runs that may already hold the withdrawn information.
            for task in store.listing(c, owner, "run"):
                status = "cancelled" if task["body"]["status"] == "running" else task["body"]["status"]
                store.update(c, task, {**{k:v for k,v in task["body"].items() if k != "source_encrypted"}, "status": status, "context_revoked": True})
            for invocation in store.listing(c, owner, "invocation"):
                store.update(c, invocation, {"status": "revoked", "run_id": invocation["body"].get("run_id")})
            for pending in store.listing(c, owner, "draft"):
                if pending["body"]["status"] == "pending":
                    store.update(c, pending, {**pending["body"], "status": "superseded"})
            for event in c.execute(select(store.events).where(store.events.c.owner == owner)).mappings():
                if event["body"].get("type") == "output.answer":
                    cleaned = {**event["body"], "payload": {"lines": ["这段历史对话已清除。"], "status": "cleared"}}
                    c.execute(store.events.update().where(store.events.c.cursor == event["cursor"]).values(body=cleaned))
            for queued in c.execute(select(store.outbox).where(store.outbox.c.owner == owner)).mappings():
                if queued["body"].get("type") == "output.answer":
                    cleaned = {**queued["body"], "payload": {"lines": ["这段历史对话已清除。"], "status": "cleared"}}
                    c.execute(store.outbox.update().where(store.outbox.c.id == queued["id"]).values(body=cleaned))
            # Remove conversational derivatives so forgotten facts cannot re-enter context.
            c.execute(store.records.delete().where(store.records.c.owner == owner,
                      store.records.c.kind == "conversation"))
            store.emit(c, owner, {"type": "conversation.cleared"})
        return {"status": "deleted"}

    return routes
