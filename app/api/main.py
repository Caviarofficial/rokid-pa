import asyncio
import json
import os
import secrets
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, Header, HTTPException, Depends, Request, Response
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select, func
from app.domain import store, service
from app.domain.private_data import memory_body
from app.ports.protocol import Registration, Action, Receipt
from app.settings import query_mode

@asynccontextmanager
async def lifespan(app):
    query_mode()
    store.initialize()
    yield

app = FastAPI(title="Rokid Personal Agent", lifespan=lifespan)

def account(authorization: str = Header(default="")):
    try:
        query_mode()
    except ValueError as error:
        raise HTTPException(503, str(error))
    tokens = {"demo-alice-local": "alice", "demo-bob-local": "bob", "demo-empty-local": "empty",
              "demo-hardware-local": "hardware", "demo-hardware-qa-local": "hardware-qa"}
    if os.getenv("PA_PROFILE", "replay") == "live":
        try:
            tokens = json.loads(os.getenv("PA_AUTH_TOKENS", "{}"))
            if not isinstance(tokens, dict) or not all(isinstance(k, str) and isinstance(v, str) for k,v in tokens.items()):
                raise ValueError()
        except (ValueError, TypeError):
            raise HTTPException(503, "authentication configuration invalid")
    parts = authorization.split()
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(401, "bearer token required")
    token = parts[1]
    for candidate, owner in tokens.items():
        if secrets.compare_digest(token.encode(), candidate.encode()):
            return owner
    if token.startswith("rpa_"):
        from app.api.aiui import session_owner
        if owner := session_owner(token):
            return owner
    raise HTTPException(401, "invalid bearer token")

@app.get("/v1/protocol")
def protocol():
    return {"versions": [1], "input_schema": "DeviceInput",
            "receipts": ["accepted", "rendered"], "cursor": "monotonic-account-event-stream"}


@app.get("/health")
def health():
    try:
        mode = query_mode()
    except ValueError as error:
        raise HTTPException(503, str(error))
    with store.engine.connect() as c:
        c.execute(select(1))
    from app.settings import model_key, query_configuration
    try:
        configured = bool(model_key() and os.getenv("MODEL_BASE_URL") and os.getenv("MODEL_NAME"))
    except (OSError, UnicodeError):
        configured = False
    return {"status": "ok", "profile": os.getenv("PA_PROFILE", "replay"),
            "model_configured": configured, "query_mode": mode,
            "query_configuration": query_configuration(mode), "protocol_versions": [1]}

@app.get("/v1/state")
def state(response: Response, authorization: str = Header(default=""), owner=Depends(account),
          voice_run: str | None = None):
    response.headers["Cache-Control"] = "no-store"
    if authorization.partition(" ")[2].strip().startswith("rpa_"):
        from app.api.aiui import voice_state
        return voice_state(owner, authorization, voice_run)
    with store.engine.connect() as c:
        cursor = c.execute(select(func.max(store.events.c.cursor)).where(store.events.c.owner == owner)).scalar() or 0
        recent = c.execute(select(store.events).where(store.events.c.owner == owner,
            store.events.c.cursor <= cursor).order_by(store.events.c.cursor.desc()).limit(20)).mappings().all()
        state = {kind: store.listing(c, owner, kind) for kind in ["draft", "schedule", "reminder", "note", "memory", "device", "run", "step"]}
        state["memory"] = [{**row, "body": memory_body(row["body"])} for row in state["memory"]]
        from app.api.aiui import format_legacy_drafts
        state["draft"] = format_legacy_drafts(c, owner, authorization, state["draft"], state["run"])
        state["run"] = [{**row, "body": {k:v for k,v in row["body"].items()
                        if k != "source_encrypted"}} for row in state["run"]]
        state["cursor"] = cursor
        state["conversation_clear_cursor"] = c.execute(select(func.max(store.events.c.cursor)).where(
            store.events.c.owner == owner, store.events.c.cursor <= cursor,
            store.events.c.body["type"].as_string() == "conversation.cleared")).scalar() or 0
        state["recent_events"] = [row["body"] for row in reversed(recent)]
        active_reminders = {row["id"]: row["body"] for row in state["reminder"]
                            if row["body"]["status"] == "delivered"}
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        native_reviews = c.execute(select(store.events.c.body).where(
            store.events.c.owner == owner,
            store.events.c.body["type"].as_string() == "reminder.native_review",
            store.events.c.body["at"].as_string() >= cutoff,
        ).order_by(store.events.c.cursor.desc()).limit(30)).scalars()
        state["native_reminder_reviews"] = [
            event["payload"] for event in native_reviews
            if (reminder := active_reminders.get(event["payload"]["reminder_id"]))
            and reminder["delivery_count"] == event["payload"]["delivery_attempt"]
            and (not event["payload"].get("due_at") or reminder["due_at"] == event["payload"]["due_at"])
        ]
        return state

@app.post("/v1/devices/register")
def register(request: Registration, owner=Depends(account)):
    body = request.model_dump()
    with store.transaction(owner) as c:
        identifier = body.get("device_id", "")
        existing = store.get(c, owner, identifier, "device")
        capabilities = {key: bool(body.get("capabilities", {}).get(key, False))
                        for key in ["text", "camera", "rendered_receipt", "audio"]}
        if existing:
            store.update(c, existing, capabilities)
        else:
            if not identifier:
                raise HTTPException(422, "device_id required")
            if c.execute(select(store.records.c.id).where(store.records.c.id == identifier)).first():
                raise HTTPException(409, "device already bound")
            store.put(c, owner, "device", capabilities, identifier)
    return {"device_id": identifier, "capabilities": capabilities}

@app.post("/v1/actions")
def actions(body: Action, owner=Depends(account)):
    return service.action(owner, body.event_id, body.payload.model_dump())

@app.post("/v1/receipts")
def receipt(request: Receipt, owner=Depends(account)):
    body = request.model_dump()
    with store.transaction(owner) as c:
        from app.domain.faults import read
        if read(c, owner)["drop_receipts"]:
            return {"status": "unknown", "reason": "simulated_receipt_loss"}
        device = store.get(c, owner, body.get("device_id"), "device")
        message = c.execute(select(store.events).where(store.events.c.owner == owner,
            store.events.c.message_id == body.get("message_id"))).first()
        if not device or not message:
            raise HTTPException(404, "device or message not found")
        if body["status"] == "rendered" and (
            body["device_id"].startswith("aiui-") or not device["body"]["rendered_receipt"]
        ):
            raise HTTPException(422, "rendered receipt unsupported")
        receipt_id = owner + ":" + body["device_id"] + ":" + body["message_id"] + ":" + body["status"]
        if not store.get(c, owner, receipt_id, "receipt"):
            store.put(c, owner, "receipt", {**body, "received_at": store.timestamp()}, receipt_id)
    return {"status": "recorded"}

@app.post("/v1/dev/drafts")
def dev_draft(body: dict, owner=Depends(account)):
    if os.getenv("PA_PROFILE", "replay") != "replay":
        raise HTTPException(404)
    return service.draft(owner, body, store.uid())

@app.get("/v1/events")
async def stream(request: Request, after: int = 0, owner=Depends(account), surface: str = ""):
    # Older Android bridges identify their native event stream through HttpURLConnection.
    phone_bridge = surface == "phone_bridge" or request.headers.get("user-agent", "").startswith("Dalvik/")
    from app.api.aiui import uses_native_reminders
    native_reminders = phone_bridge and uses_native_reminders(owner)

    async def generate():
        cursor = after
        while not await request.is_disconnected():
            with store.engine.connect() as c:
                rows = c.execute(select(store.events).where(store.events.c.owner == owner,
                    store.events.c.cursor > cursor).order_by(store.events.c.cursor).limit(100)).mappings().all()
            for row in rows:
                cursor = row["cursor"]
                event = row["body"]
                event_type = event.get("type")
                inline_reply = event_type in {"output.confirm", "output.answer"}
                native_account_output = native_reminders and isinstance(event_type, str) and event_type.startswith("output.")
                inspection_hidden = event_type == "mobile.inspection" and surface != "phone_bridge"
                if inspection_hidden or (phone_bridge and (inline_reply or native_account_output)):
                    # Keep the phone's checkpoint advancing without opening its lens view.
                    event = {**{k: v for k, v in event.items() if k != "payload"}, "type": "state.changed"}
                yield f"id: {cursor}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"
            if not rows:
                yield ": heartbeat\n\n"
            await asyncio.sleep(1)
    return StreamingResponse(generate(), media_type="text/event-stream")

from app.api.assistant import router
app.include_router(router(account))
from app.api.media import router as media_router
app.include_router(media_router(account))
from app.api.preferences import router as preferences_router
app.include_router(preferences_router(account))
from app.api.development import router as development_router
app.include_router(development_router(account))
from app.api.mobile import router as mobile_router
app.include_router(mobile_router(account))
from app.api.aiui import router as aiui_router
app.include_router(aiui_router(account))
from app.api.voice_camera import router as voice_camera_router
app.include_router(voice_camera_router(account))

app.mount("/", StaticFiles(directory="web", html=True), name="web")
