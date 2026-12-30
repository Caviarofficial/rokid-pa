"""Confirmed mutations and recoverable reminder instances."""
from datetime import datetime, timedelta, timezone
from calendar import monthrange
import hashlib
import json
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from fastapi import HTTPException
from sqlalchemy import select, or_, and_
from app.domain import store


REMINDER_MESSAGE_NAMESPACE = UUID("676633be-8e54-4ae1-8dbe-b78a7a891961")


def now():
    return datetime.now(timezone.utc)


def validate_reminder(payload):
    if not isinstance(payload.get("title"), str) or not payload["title"].strip():
        raise HTTPException(422, "title required")
    try:
        due = datetime.fromisoformat(payload["due_at"])
        zone = ZoneInfo(payload.get("tz", "Asia/Shanghai"))
    except (ValueError, KeyError, TypeError, ZoneInfoNotFoundError):
        raise HTTPException(422, "valid due_at and IANA timezone required")
    if due.tzinfo is None:
        raise HTTPException(422, "due_at requires timezone")
    if payload.get("repeat", "once") not in {"once", "daily", "weekly", "monthly_last_day"}:
        raise HTTPException(422, "unsupported repeat")
    if payload.get("repeat") == "monthly_last_day":
        local = due.astimezone(zone)
        if local.day != monthrange(local.year, local.month)[1]:
            raise HTTPException(422, "monthly_last_day requires a month-end due_at")
    if payload.get("purpose", "agenda") not in {"agenda", "care"}:
        raise HTTPException(422, "invalid reminder purpose")
    action_text = payload.get("action_text")
    if action_text is not None and (not isinstance(action_text, str) or not action_text.strip() or len(action_text) > 200):
        raise HTTPException(422, "invalid reminder action text")
    values = {"title": payload["title"], "due_at": due.astimezone(zone).isoformat(),
              "tz": zone.key, "repeat": payload.get("repeat", "once"), "purpose": payload.get("purpose", "agenda")}
    if action_text and action_text.strip() != values["title"].strip():
        values["action_text"] = action_text.strip()
    return values


def instance(c, owner, schedule_id, body):
    return store.put(c, owner, "reminder", {
        "schedule_id": schedule_id, "title": body["title"], "due_at": body["due_at"],
        **({"action_text": body["action_text"]} if body.get("action_text") else {}),
        "status": "scheduled", "delivery_count": 0, "run_id": body["run_id"],
        "schedule_revision": body.get("generation", 1), "purpose": body.get("purpose", "agenda")})


def proposal_signature(values, operation, target_id, target_revision):
    return hashlib.sha256(json.dumps({"values": values, "operation": operation,
        "target": target_id, "revision": target_revision}, sort_keys=True).encode()).hexdigest()


def propose(c, owner, payload, run_id):
    task = store.get(c, owner, run_id, "run")
    if task and task["body"]["status"] != "running":
        raise HTTPException(409, "run no longer active")
    operation = payload.get("operation", "create")
    if operation not in {"create", "update", "cancel", "note"}:
        raise HTTPException(422, "unsupported operation")
    target = None
    if operation in {"update", "cancel"}:
        target = store.get(c, owner, payload.get("schedule_id"), "schedule")
        if not target or target["body"]["status"] != "active":
            raise HTTPException(404, "active schedule not found")
    if operation == "note":
        title, content = payload.get("title"), payload.get("content")
        if not isinstance(title, str) or not 0 < len(title) <= 200 or not isinstance(content, str) or len(content) > 8000:
            raise HTTPException(422, "valid note title and content required")
        values = {"title": title, "content": content}
    else:
        merged = {**(target["body"] if target else {}), **payload}
        values = validate_reminder(target["body"] if operation == "cancel" else merged)
    signature = proposal_signature(values, operation, target["id"] if target else None, target["revision"] if target else None)
    related_runs = {run_id}
    previous = task
    while previous and previous["body"].get("continued_from") and len(related_runs) < 20:
        parent = previous["body"]["continued_from"]
        if parent in related_runs:
            break
        related_runs.add(parent)
        previous = store.get(c, owner, parent, "run")
    for existing in store.listing(c, owner, "draft"):
        previous_body = existing["body"]
        if previous_body.get("run_id") not in related_runs:
            continue
        if not (previous_body["status"] == "committed" or (previous_body["status"] == "pending"
                and datetime.fromisoformat(previous_body["expires_at"]) > now())):
            continue
        same = previous_body.get("signature") == signature
        if not same and previous_body["operation"] == operation:
            # Normalize legacy drafts without rewriting their IDs or invalidating open cards.
            try:
                old_values = ({key: previous_body[key] for key in ("title", "content")} if operation == "note"
                              else validate_reminder(previous_body if previous_body.get("due_at") else target["body"]))
                old_target = previous_body.get("schedule_id") if operation in {"update", "cancel"} else None
                same = proposal_signature(old_values, operation, old_target, previous_body.get("target_revision")) == signature
            except (HTTPException, KeyError, TypeError):
                same = False
        if same:
            return {"draft_id": existing["id"], "revision": existing["revision"]}
    replacement = payload.get("replaces_draft_id")
    if replacement:
        old = store.get(c, owner, replacement, "draft")
        if not old or old["body"]["status"] != "pending":
            raise HTTPException(409, "replacement draft unavailable")
        store.update(c, old, {**old["body"], "status": "superseded"})
    lifetime = timedelta(seconds=90) if task and task["body"].get("device_id", "").startswith("aiui-") else timedelta(minutes=15)
    identifier = store.put(c, owner, "draft", {
        **values, "operation": operation, "schedule_id": target["id"] if target else None, "signature": signature,
        "target_revision": target["revision"] if target else None,
        "run_id": run_id, "status": "pending",
        "expires_at": (now() + lifetime).isoformat()})
    store.emit(c, owner, {"type": "output.confirm", "run_id": run_id, "payload": {
        "draft_id": identifier, "revision": 1,
        "lines": [{"create": "新建提醒", "update": "修改提醒", "cancel": "取消日程", "note": "保存笔记"}[operation],
                  values["title"], (values.get("due_at", "") + " " + values.get("tz", "")).strip()],
        "actions": ["confirm", "reject"]}})
    return {"draft_id": identifier, "revision": 1}


def supersede_voice_turn(c, owner, run_id, preserve_drafts=()):
    """Invalidate the previous turn's card, including a run still drafting it."""
    task = store.get(c, owner, run_id, "run")
    if task and task["body"]["status"] == "running":
        store.update(c, task, {**task["body"], "status": "cancelled"})
    plan = (task["body"].get("departure_context") or {}) if task else {}
    carried = (plan.get("departure_id"), plan.get("note_id"))
    for record in store.listing(c, owner, "draft"):
        body = record["body"]
        if ((body.get("run_id") == run_id or record["id"] in carried)
                and body["status"] == "pending" and record["id"] not in preserve_drafts):
            store.update(c, record, {**body, "status": "superseded"})


def draft(owner, payload, run_id):
    with store.transaction(owner) as c:
        return propose(c, owner, payload, run_id)


def discard_draft(owner, run_id, draft_id, revision):
    """Retire a proposal, serialized with confirmation; never cancel saved facts."""
    with store.transaction(owner) as c:
        task = store.get(c, owner, run_id, "run")
        if not task or task["body"].get("status") != "running":
            raise HTTPException(409, "run no longer active")
        record = store.get(c, owner, draft_id, "draft")
        if not record:
            raise HTTPException(404, "draft not found")
        body = record["body"]
        if body["status"] == "committed":
            raise HTTPException(409, "draft already committed; saved changes require a new confirmed proposal")
        if body["status"] in {"rejected", "superseded", "expired"}:
            return {"draft_id": draft_id, "status": body["status"], "changed": False}
        if body["status"] != "pending":
            raise HTTPException(409, "draft cannot be discarded")
        if revision != record["revision"]:
            raise HTTPException(409, "refresh stale draft")
        if datetime.fromisoformat(body["expires_at"]) <= now():
            raise HTTPException(409, "draft expired")
        store.update(c, record, {**body, "status": "rejected", "discard_run_id": run_id,
                                 "discarded_at": store.timestamp()})
        result = {"draft_id": draft_id, "status": "rejected", "changed": True}
        store.emit(c, owner, {"type": "state.changed", "run_id": run_id,
                             "payload": {**result, "id": draft_id, "revision": revision + 1}})
        return result


def commit(c, owner, body):
    operation = body["operation"]
    if operation == "note":
        note_id = store.put(c, owner, "note", {"title": body["title"], "content": body["content"],
                            "status": "active", "created_at": store.timestamp()})
        return {"note_id": note_id}
    schedule = None
    if operation != "create":
        schedule = store.get(c, owner, body["schedule_id"], "schedule")
        if not schedule or schedule["revision"] != body["target_revision"]:
            raise HTTPException(409, "schedule changed; create a new draft")
        for reminder in store.listing(c, owner, "reminder"):
            if reminder["body"].get("schedule_id") == schedule["id"] and reminder["body"]["status"] in {"scheduled", "delivered"}:
                store.update(c, reminder, {**reminder["body"], "status": "cancelled"})
    if operation == "cancel":
        store.update(c, schedule, {**schedule["body"], "status": "cancelled"})
        return {"schedule_id": schedule["id"]}
    values = {**validate_reminder(body), "run_id": body["run_id"]}
    values.update(status="active", generation=schedule["revision"] + 1 if schedule else 1)
    if schedule:
        store.update(c, schedule, values)
        schedule_id = schedule["id"]
    else:
        schedule_id = store.put(c, owner, "schedule", values)
    reminder_id = instance(c, owner, schedule_id, values)
    return {"schedule_id": schedule_id, "reminder_id": reminder_id}


def action(owner, event_id, payload):
    if not event_id or len(event_id) > 200:
        raise HTTPException(422, "event_id required")
    key = owner + ":" + event_id
    with store.transaction(owner) as c:
        prior = c.execute(select(store.requests).where(store.requests.c.id == key)).mappings().first()
        if prior:
            if prior["body"]["request"] != payload:
                raise HTTPException(409, "event_id reused with different payload")
            return prior["body"]["result"]
        record = store.get(c, owner, payload.get("draft_id") or payload.get("reminder_id"))
        if not record or record["kind"] not in {"draft", "reminder"}:
            raise HTTPException(404, "action target not found")
        body = dict(record["body"])
        verb = payload.get("action")
        result = {"id": record["id"], "status": body["status"]}
        if record["kind"] == "draft":
            if verb not in {"confirm", "reject"}:
                raise HTTPException(422, "invalid draft action")
            if payload.get("revision") != record["revision"] and body["status"] == "pending":
                raise HTTPException(409, "refresh stale draft")
            if body["status"] == "pending":
                if datetime.fromisoformat(body["expires_at"]) <= now():
                    raise HTTPException(409, "draft expired")
                if verb == "confirm":
                    result.update(commit(c, owner, body))
                    body.update(result)
                    operation = body["operation"]
                    if operation in {"create", "note"}:
                        lines = ["已新建笔记"]
                        if operation == "create":
                            lines = ["已新建提醒", body["title"]]
                            if body.get("action_text"):
                                lines.insert(1, body["action_text"])
                        store.emit(c, owner, {"type": "notification.saved", "payload": {
                            "draft_id": record["id"], "lines": lines,
                        }})
                body["status"] = "committed" if verb == "confirm" else "rejected"
                store.update(c, record, body)
            if body["status"] == "committed":
                result.update({k: body[k] for k in ("schedule_id", "reminder_id", "note_id") if body.get(k)})
        else:
            if verb not in {"complete", "snooze", "cancel"}:
                raise HTTPException(422, "invalid reminder action")
            if payload.get("revision") is not None and (
                payload["revision"] != record["revision"] or
                body["status"] not in ({"scheduled", "delivered"} if verb == "cancel" else {"delivered"})
            ):
                raise HTTPException(409, "提醒已变更，请刷新后再操作")
            if body["status"] in {"scheduled", "delivered"}:
                body["status"] = {"complete": "completed", "cancel": "cancelled", "snooze": "scheduled"}[verb]
                if verb == "snooze":
                    from app.domain.clock import read
                    schedule = store.get(c, owner, body.get("schedule_id"), "schedule")
                    zone = ZoneInfo(schedule["body"].get("tz", "Asia/Shanghai") if schedule else "Asia/Shanghai")
                    body.update(due_at=(read(c, owner)[0] + timedelta(hours=1)).astimezone(zone).isoformat(), delivery_count=0)
                store.update(c, record, body)
                if verb in {"complete", "cancel"}:
                    schedule = store.get(c, owner, body.get("schedule_id"), "schedule")
                    if schedule and schedule["body"].get("repeat", "once") == "once":
                        store.update(c, schedule, {**schedule["body"], "status": body["status"]})
        result["status"] = body["status"]
        store.emit(c, owner, {"type": "state.changed", "payload": result})
        c.execute(store.requests.insert().values(id=key, owner=owner,
            body={"request": payload, "result": result}))
        return result


def advance_recurrence(c, owner, schedule, current):
    body = schedule["body"]
    if body.get("repeat", "once") == "once":
        return
    if any(r["body"].get("schedule_id") == schedule["id"] and
           r["body"]["status"] in {"scheduled", "delivered"}
           for r in store.listing(c, owner, "reminder")):
        return
    due = datetime.fromisoformat(body["due_at"]).astimezone(ZoneInfo(body.get("tz", "Asia/Shanghai")))
    # A completed month-end occurrence must advance even if completed early.
    advance_once = body["repeat"] == "monthly_last_day"
    while advance_once or due <= current:
        advance_once = False
        if body["repeat"] == "monthly_last_day":
            year, month = (due.year + 1, 1) if due.month == 12 else (due.year, due.month + 1)
            due = due.replace(year=year, month=month, day=monthrange(year, month)[1])
        else:
            due += timedelta(days=1 if body["repeat"] == "daily" else 7)
    values = {**body, "due_at": due.isoformat()}
    store.update(c, schedule, values)
    instance(c, owner, schedule["id"], values)


def tick(current=None):
    requested_current = current
    with store.engine.connect() as c:
        eligible = or_(
            and_(store.records.c.kind == "reminder",
                 store.records.c.body["status"].as_string().in_(["scheduled", "delivered"])),
            and_(store.records.c.kind == "schedule",
                 store.records.c.body["status"].as_string() == "active",
                 store.records.c.body["repeat"].as_string().in_(["daily", "weekly", "monthly_last_day"])))
        owners = list(c.execute(select(store.records.c.owner).where(eligible).distinct()).scalars())
    for owner in owners:
        with store.transaction(owner) as c:
            from app.domain.clock import read
            current = requested_current or read(c, owner)[0]
            reminders = store.listing(c, owner, "reminder")
            reminders.sort(key=lambda record: (datetime.fromisoformat(record["body"]["due_at"]), record["id"]))
            for record in reminders:
                body = dict(record["body"])
                if body["status"] not in {"scheduled", "delivered"}:
                    continue
                due = datetime.fromisoformat(body["due_at"])
                count = body["delivery_count"]
                if current - due > timedelta(hours=24):
                    store.update(c, record, {**body, "status": "expired"})
                    continue
                next_delivery = due
                if count:
                    last_delivery = datetime.fromisoformat(body.get("last_delivered_at") or body["due_at"])
                    next_delivery = last_delivery + timedelta(minutes=15)
                if next_delivery > current or count >= 2:
                    continue
                from app.domain import preferences
                care = body.get("purpose") == "care"
                if care and count > 0:
                    continue
                if not preferences.may_send(c, owner, current, care):
                    continue
                if care:
                    preferences.record_care(c, owner, current)
                delivery_id = uuid5(REMINDER_MESSAGE_NAMESPACE,
                                    f"{owner}:{record['id']}:{due.astimezone(timezone.utc).isoformat()}:{count + 1}").hex
                display_lines = [body["title"], body["due_at"]]
                if body.get("action_text"):
                    display_lines.append(body["action_text"])
                store.emit(c, owner, {"type": "output.reminder", "payload": {
                    "reminder_id": record["id"], "lines": display_lines, "silent": care,
                    "delivery_attempt": count + 1,
                    "care_date": current.astimezone(ZoneInfo(preferences.read(c, owner)["timezone"])).date().isoformat() if care else None,
                    "actions": ["complete", "snooze", "cancel"]}}, delivery_id)
                store.update(c, record, {**body, "delivery_count": count + 1, "status": "delivered",
                                         "last_delivered_at": current.isoformat()})
            for schedule in store.listing(c, owner, "schedule"):
                if schedule["body"]["status"] == "active":
                    advance_recurrence(c, owner, schedule, current)
