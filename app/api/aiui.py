"""Operator-approved pairing for the Rokid AIUI client."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import re
import secrets

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.adapters.rokid_notifications import configured_channel
from app.domain import store
from app.domain.private_data import seal, unseal

PAIR_OWNER = "aiui-pairing"


def now():
    return datetime.now(timezone.utc)


def digest(value):
    return sha256(value.encode("ascii")).hexdigest()


def unexpired(body):
    return datetime.fromisoformat(body["expires_at"]) > now()


def token_id(token):
    return "aiui-session:" + digest(token)


def session_owner(token):
    if not re.fullmatch(r"rpa_[A-Za-z0-9_-]{43}", token):
        return None
    with store.engine.connect() as db:
        row = db.execute(select(store.records).where(
            store.records.c.id == token_id(token),
            store.records.c.kind == "aiui_session",
        )).mappings().first()
        return row["owner"] if row and unexpired(row["body"]) else None


def approve(code, owner, minutes, label):
    if not re.fullmatch(r"[A-F0-9]{12}", code):
        raise ValueError("Invalid pairing code")
    if not 1 <= minutes <= 43200:
        raise ValueError("Invalid session duration")
    body = {
        "target": owner, "label": label, "session_minutes": minutes,
        "expires_at": (now() + timedelta(minutes=5)).isoformat(),
    }
    key = "aiui-approval:" + code
    with store.transaction(PAIR_OWNER) as db:
        if store.get(db, PAIR_OWNER, key, "aiui_approval"):
            raise ValueError("This pairing code has already been used")
        store.put(db, PAIR_OWNER, "aiui_approval", body, key)


def revoke(token):
    identifier = token_id(token)
    with store.engine.begin() as db:
        db.execute(store.records.delete().where(store.records.c.id == identifier,
                                                store.records.c.kind == "aiui_session"))


def format_legacy_drafts(db, owner, authorization, drafts, runs):
    """Supply a complete card to cached AIUI builds that only display the title."""
    parts = authorization.split()
    if len(parts) != 2 or not re.fullmatch(r"rpa_[A-Za-z0-9_-]{43}", parts[1]):
        return drafts
    session = store.get(db, owner, token_id(parts[1]), "aiui_session")
    if not session or not unexpired(session["body"]):
        return drafts
    device_id = session["body"]["device"]
    device = store.get(db, owner, device_id, "device")
    if not device or not device["body"].get("rendered_receipt"):
        return drafts
    sources = {run["id"]: run["body"]["source_encrypted"] for run in runs
               if run["body"].get("device_id") == device_id and run["body"].get("source_encrypted")}
    action_names = {"create": "新建提醒", "update": "修改提醒", "cancel": "取消日程", "note": "保存笔记"}
    result = []
    for draft in drafts:
        body = draft["body"]
        source = sources.get(body.get("run_id"))
        if body["status"] == "pending" and source:
            text = " ".join(unseal(source).split())[:64]
            lines = ["听到 · " + text, action_names.get(body.get("operation"), "待确认") + " · " + body["title"]]
            if body.get("action_text"):
                lines.append("事项 · " + body["action_text"])
            if body.get("due_at"):
                lines.append("时间 · " + body["due_at"][:16].replace("T", " "))
            if body.get("content"):
                lines.append("内容 · " + body["content"])
            draft = {**draft, "body": {**body, "title": "\n".join(lines)}}
        result.append(draft)
    return result


def voice_state(owner, authorization, run_id=None):
    """Return only the records the glasses can act on, without dashboard history."""
    record, events = store.records, store.events
    with store.engine.connect() as db:
        run = store.get(db, owner, run_id, "run") if run_id else None
        if run_id and not run:
            raise HTTPException(404, "Run not found")

        def scoped(kind, statuses, run_field=None):
            query = select(record).where(record.c.owner == owner, record.c.kind == kind,
                                         record.c.body["status"].as_string().in_(statuses))
            if run_id and run_field:
                query = query.where(record.c.body[run_field].as_string() == run_id)
            return [dict(row) for row in db.execute(query).mappings()]

        drafts = scoped("draft", ["pending"], "run_id")
        context = run["body"].get("departure_context") or {} if run else {}
        for identifier in (context.get("departure_id"), context.get("note_id")):
            if identifier and all(row["id"] != identifier for row in drafts):
                row = store.get(db, owner, identifier, "draft")
                if row and row["body"]["status"] == "pending":
                    drafts.append(row)
        drafts = [row for row in drafts if unexpired(row["body"])]
        runs = [store.get(db, owner, identifier, "run") for identifier in
                {row["body"]["run_id"] for row in drafts if row["body"].get("run_id")}]
        drafts = format_legacy_drafts(db, owner, authorization, drafts, [row for row in runs if row])

        memories = []
        for row in scoped("memory", ["pending"] if run_id else ["pending", "confirmed"], "source_run"):
            body = row["body"]
            content = unseal(body["encrypted"]) if "encrypted" in body else body.get("text", "")
            memories.append({**row, "body": {"status": body["status"], "source_run": body.get("source_run"),
                                              "text": content}})
        query = select(events.c.body).where(events.c.owner == owner, events.c.body["type"].as_string() == "output.answer")
        if run_id:
            query = query.where(events.c.body["run_id"].as_string() == run_id)
        answers = []
        for event in db.execute(query.order_by(events.c.cursor.desc()).limit(1 if run_id else 12)).scalars():
            payload = event["payload"]
            answer = {"lines": payload.get("lines", [])[:3], "status": payload.get("status"),
                      "detail": (payload.get("detail") or "")[:1500]}
            answers.append({"type": "output.answer", "run_id": event.get("run_id"), "payload": answer})
        return {"recent_events": answers, "draft": drafts, "memory": memories,
                "reminder": [] if run_id else scoped("reminder", ["scheduled", "delivered"])}


def uses_native_reminders(owner):
    try:
        channel = configured_channel()
    except (OSError, ValueError):
        return False
    return channel is not None and owner in channel.bindings


class PairRequest(BaseModel):
    proof: str = Field(pattern=r"^[0-9a-f]{64}$")
    device: str = Field(pattern=r"^aiui-[0-9a-f-]{36}$")


class AccountRecovery(BaseModel):
    account_id: str = Field(pattern=r"^[A-Za-z0-9._~+=/-]{3,200}$")
    code: str = Field(pattern=r"^[A-Za-z0-9_-]{16,128}$")
    device: str = Field(pattern=r"^aiui-[0-9a-f-]{36}$")
    window: bool = False


class WindowContext(BaseModel):
    revision: int = Field(default=0, ge=0)
    decision: dict | None = None
    reply: dict | None = None


class NotificationEnrollment(BaseModel):
    token: str = Field(pattern=r"^[A-Za-z0-9_-]{43}$")
    account_id: str = Field(pattern=r"^[A-Za-z0-9._~+=/-]{3,200}$")


def router(account):
    routes = APIRouter(prefix="/v1/aiui")

    @routes.get("/usage-and-privacy", include_in_schema=False)
    def usage_and_privacy():
        return FileResponse("web/aiui-usage-and-privacy.html", media_type="text/html")

    @routes.post("/recover-session")
    def recover_session(body: AccountRecovery, response: Response):
        channel = configured_channel()
        owners = [owner for owner, binding in channel.bindings.items()
                  if binding["account_id"] == body.account_id] if channel else []
        if len(owners) != 1:
            raise HTTPException(403, "Rokid account is not uniquely bound to PA")
        try:
            result = httpx.post("https://rcs.rokid.com/metis/openApi/v1/checkAccountCode", json={
                "accountId": body.account_id, "code": body.code, "developerSk": channel.key,
            }, timeout=5)
            result.raise_for_status()
            result = result.json()
        except (httpx.HTTPError, ValueError):
            raise HTTPException(503, "Rokid account verification unavailable") from None
        if not (isinstance(result, dict) and type(result.get("code")) is int and result["code"] == 1
                and isinstance(result.get("data"), dict) and result["data"].get("checkResult") is True):
            raise HTTPException(403, "Rokid account verification failed")
        owner = owners[0]
        token = "rpa_" + secrets.token_urlsafe(32)
        device = "aiui-window-" + sha256(owner.encode()).hexdigest()[:32] if body.window else body.device
        with store.transaction(owner) as db:
            store.put(db, owner, "aiui_session", {"device": device, "window": body.window,
                "expires_at": (now() + timedelta(days=30)).isoformat()}, token_id(token))
        response.headers["Cache-Control"] = "no-store"
        return {"token": token, "label": "日常账户", "device": device, "window": body.window}

    def window_key(db, owner, authorization):
        token = authorization.partition(" ")[2].strip()
        if not re.fullmatch(r"rpa_[A-Za-z0-9_-]{43}", token):
            raise HTTPException(403, "Window session required")
        session = store.get(db, owner, token_id(token), "aiui_session")
        if not session or not session["body"].get("window") or not unexpired(session["body"]):
            raise HTTPException(403, "Window session required")
        return "aiui-context:" + session["body"]["device"]

    @routes.get("/window-context")
    def get_window_context(response: Response, authorization: str = Header(default=""), owner=Depends(account)):
        with store.engine.connect() as db:
            key = window_key(db, owner, authorization)
            row = store.get(db, owner, key, "aiui_context")
        response.headers["Cache-Control"] = "no-store"
        if row and unexpired(row["body"]):
            return {**json.loads(unseal(row["body"]["encrypted"])), "revision": row["revision"]}
        return WindowContext()

    @routes.put("/window-context")
    def put_window_context(body: WindowContext, response: Response, authorization: str = Header(default=""),
                           owner=Depends(account)):
        encoded = body.model_dump_json(exclude={"revision"})
        if len(encoded.encode()) > 8192:
            raise HTTPException(413, "Window context too large")
        with store.transaction(owner) as db:
            key = window_key(db, owner, authorization)
            values = {"encrypted": seal(encoded), "expires_at": (now() + timedelta(minutes=10)).isoformat()}
            row = store.get(db, owner, key, "aiui_context")
            if body.revision != (row["revision"] if row and unexpired(row["body"]) else 0):
                raise HTTPException(409, "Window context changed")
            if row:
                store.update(db, row, values)
            else:
                store.put(db, owner, "aiui_context", values, key)
        response.headers["Cache-Control"] = "no-store"
        return {"status": "saved"}

    @routes.post("/notification-enrollment")
    def enroll_notification(body: NotificationEnrollment, response: Response):
        key = "aiui-notification-enrollment:" + digest(body.token)
        with store.transaction(PAIR_OWNER) as db:
            row = store.get(db, PAIR_OWNER, key, "aiui_notification_enrollment")
            if not row or not unexpired(row["body"]):
                raise HTTPException(404, "Enrollment unavailable")
            if row["body"].get("account_id") not in (None, body.account_id):
                raise HTTPException(409, "Enrollment already used")
            if not row["body"].get("account_id"):
                store.update(db, row, {**row["body"], "account_id": body.account_id})
        response.headers["Cache-Control"] = "no-store"
        return {"status": "registered"}

    @routes.post("/pair")
    def pair(body: PairRequest, response: Response):
        code = digest(body.proof)[:12].upper()
        key = "aiui-approval:" + code
        with store.transaction(PAIR_OWNER) as db:
            row = store.get(db, PAIR_OWNER, key, "aiui_approval")
            if not row or row["body"].get("redeemed") or not unexpired(row["body"]):
                raise HTTPException(404, "Pairing not approved or expired")
            approval = row["body"]
            token = "rpa_" + secrets.token_urlsafe(32)
            store.put(db, approval["target"], "aiui_session", {
                "device": body.device,
                "expires_at": (now() + timedelta(minutes=approval["session_minutes"])).isoformat(),
            }, token_id(token))
            store.update(db, row, {**approval, "redeemed": True})
        response.headers["Cache-Control"] = "no-store"
        return {"token": token, "label": approval["label"]}

    @routes.post("/unpair")
    def unpair(authorization: str = Header(default=""), owner=Depends(account)):
        token = authorization.split()[-1]
        if session_owner(token) != owner:
            raise HTTPException(403, "Not an AIUI session")
        revoke(token)
        return {"status": "unpaired"}

    @routes.get("/reminders")
    def reminders(after: int = 0, owner=Depends(account)):
        with store.transaction(owner) as db:
            latest = db.execute(select(func.max(store.events.c.cursor)).where(
                store.events.c.owner == owner)).scalar() or 0
            event_type = "reminder.native_review" if uses_native_reminders(owner) else "output.reminder"
            rows = db.execute(select(store.events.c.cursor, store.events.c.body).where(
                store.events.c.owner == owner,
                store.events.c.cursor > after,
                store.events.c.body["type"].as_string() == event_type,
            ).order_by(store.events.c.cursor).limit(30)).all()
            results = []
            current = now()
            for cursor, event in rows:
                payload = event["payload"]
                reminder = store.get(db, owner, payload["reminder_id"], "reminder")
                if (reminder and reminder["body"]["status"] == "delivered"
                        and reminder["body"]["delivery_count"] == payload["delivery_attempt"]
                        and (not payload.get("due_at") or reminder["body"]["due_at"] == payload["due_at"])
                        and current - datetime.fromisoformat(event["at"]) < timedelta(minutes=15)):
                    results.append({"cursor": cursor, "message_id": event["message_id"],
                                    "lines": payload["lines"][:3]})
        return {"cursor": rows[-1][0] if len(rows) == 30 else latest, "reminders": results}

    return routes
