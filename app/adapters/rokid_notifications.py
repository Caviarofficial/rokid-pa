"""Send reminder and saved-item notifications outside the AIUI page lifecycle."""
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from sqlalchemy import select

from app.adapters.devices import RokidChannel
from app.domain import preferences, store
from app.domain.clock import read
from app.ports.device import DeviceOutput


logger = logging.getLogger(__name__)
RETRY_DELAYS = (10, 30, 60, 120, 240)
SEND_LEASE = timedelta(seconds=60)
DISPLAY_INTERVAL = timedelta(seconds=8)
MAX_EVENT_AGE = timedelta(hours=24)
MAX_SAVED_NOTICE_AGE = timedelta(minutes=2)
IN_PROGRESS = ("attempting", "retryable", "unknown")


@lru_cache(maxsize=1)
def configured_channel():
    key_file = os.getenv("PA_ROKID_SK_FILE")
    bindings_file = os.getenv("PA_ROKID_BINDINGS_FILE")
    if not key_file and not bindings_file:
        return None
    if not key_file or not bindings_file:
        raise ValueError("Rokid notification credentials and bindings must both be configured")
    key = Path(key_file).read_text(encoding="utf-8").strip()
    bindings = json.loads(Path(bindings_file).read_text(encoding="utf-8"))
    if not key or not isinstance(bindings, dict) or not all(
        isinstance(binding, dict) and all(isinstance(binding.get(field), str) and binding[field]
                                         for field in ("account_id", "agent_id"))
        for binding in bindings.values()
    ):
        raise ValueError("Invalid Rokid notification configuration")
    return RokidChannel(key, bindings)


def dispatch(channel, *, now=None, start_at=None):
    wall_time = now or (lambda: datetime.now(timezone.utc))
    for owner in channel.bindings:
        receipt_id = "rokid-notification:" + owner + ":"
        lane_id = receipt_id + "lane"
        with store.transaction(owner) as db:
            current = wall_time()
            if preferences.read(db, owner)["all_paused"]:
                continue
            lane = store.get(db, owner, lane_id, "rokid_notification_lane")
            if lane and datetime.fromisoformat(lane["body"]["next_send_at"]) > current:
                continue
            events = store.events
            finished = select(store.records.c.id).where(
                store.records.c.owner == owner,
                store.records.c.id == receipt_id + events.c.message_id,
                store.records.c.body["status"].as_string().not_in(IN_PROGRESS),
            ).exists()
            cutoff = current - MAX_EVENT_AGE
            if start_at is not None:
                cutoff = max(cutoff, start_at)
            rows = db.execute(select(events.c.body).where(
                events.c.owner == owner,
                events.c.body["type"].as_string().in_(("output.reminder", "notification.saved")),
                events.c.body["at"].as_string() >= cutoff.isoformat(),
                ~finished,
            ).order_by(events.c.cursor).limit(30)).scalars().all()
        for event in rows:
            key = receipt_id + event["message_id"]
            payload = event["payload"]
            with store.transaction(owner) as db:
                current = wall_time()
                if preferences.read(db, owner)["all_paused"]:
                    break
                lane = store.get(db, owner, lane_id, "rokid_notification_lane")
                if lane and datetime.fromisoformat(lane["body"]["next_send_at"]) > current:
                    break
                previous = store.get(db, owner, key, "rokid_notification")
                old = previous["body"] if previous else {}
                if old and old["status"] not in IN_PROGRESS:
                    continue
                attempts = old.get("attempts", 0)
                if not is_current(db, owner, event, current):
                    skipped = {**old, "status": "skipped"}
                    if previous:
                        store.update(db, previous, skipped)
                    else:
                        store.put(db, owner, "rokid_notification", skipped, key)
                    continue
                if old.get("status") != "unknown" and old.get("retry_at") and datetime.fromisoformat(old["retry_at"]) > current:
                    break
                if old.get("status") in {"attempting", "unknown"}:
                    review(db, owner, previous, event, {**old, "status": "unresolved", "reason": "lost_checkpoint"})
                    continue
                claim = {"status": "attempting", "attempts": attempts + 1,
                         "retry_at": (current + SEND_LEASE).isoformat()}
                if previous:
                    store.update(db, previous, claim)
                else:
                    store.put(db, owner, "rokid_notification", claim, key)

            # Reuse the message ID for tracing, but do not retry a request that may have reached Rokid.
            display = payload["lines"]
            if event["type"] == "output.reminder":
                title, *details = display
                display = ["到点提醒", details[1], title] if len(details) > 1 else ["到点提醒", title]
            output = DeviceOutput(**{**event, "payload": {"lines": display}})
            result = channel.send(owner, output)
            with store.transaction(owner) as db:
                current = wall_time()
                previous = store.get(db, owner, key, "rokid_notification")
                if not previous or previous["body"] != claim:
                    break
                outcome = {**result.model_dump(), "attempts": attempts + 1, "received_at": current.isoformat()}
                if result.status == "retryable":
                    if attempts < len(RETRY_DELAYS):
                        outcome["retry_at"] = (current + timedelta(seconds=RETRY_DELAYS[attempts])).isoformat()
                    else:
                        outcome.update(status="failed", reason="connection_retries_exhausted")
                elif result.status == "unknown":
                    outcome["status"] = "unresolved"
                if result.status in {"accepted", "unknown"}:
                    lane = store.get(db, owner, lane_id, "rokid_notification_lane")
                    delay = {"next_send_at": (current + DISPLAY_INTERVAL).isoformat()}
                    if lane:
                        store.update(db, lane, delay)
                    else:
                        store.put(db, owner, "rokid_notification_lane", delay, lane_id)
                if outcome["status"] in {"failed", "unresolved"}:
                    review(db, owner, previous, event, outcome)
                else:
                    store.update(db, previous, outcome)
            if outcome["status"] in {"accepted", "retryable", "unresolved"}:
                break


def is_current(db, owner, event, current):
    payload = event["payload"]
    if event["type"] == "notification.saved":
        if current - datetime.fromisoformat(event["at"]) > MAX_SAVED_NOTICE_AGE:
            return False
        draft = store.get(db, owner, payload["draft_id"], "draft")
        if not draft or draft["body"]["status"] != "committed":
            return False
        body = draft["body"]
        if body["operation"] == "note":
            note = store.get(db, owner, body["note_id"], "note")
            return bool(note and note["body"]["status"] == "active")
        reminder = store.get(db, owner, body["reminder_id"], "reminder")
        return bool(reminder and reminder["body"]["status"] == "scheduled" and reminder["revision"] == 1)
    reminder = store.get(db, owner, payload["reminder_id"], "reminder")
    reminder_time, _ = read(db, owner)
    event_due = payload["lines"][1] if len(payload["lines"]) > 1 else None
    return bool(reminder and reminder["body"]["status"] == "delivered" and
                reminder["body"]["delivery_count"] == payload["delivery_attempt"] and
                (event_due is None or reminder["body"]["due_at"] == event_due) and
                reminder_time - datetime.fromisoformat(reminder["body"]["due_at"]) <= MAX_EVENT_AGE)


def review(db, owner, receipt, event, outcome):
    store.update(db, receipt, outcome)
    if event["type"] == "output.reminder":
        store.emit(db, owner, {"type": "reminder.native_review", "payload": {
            "reminder_id": event["payload"]["reminder_id"],
            "message_id": event["message_id"],
            "delivery_attempt": event["payload"]["delivery_attempt"],
            "due_at": event["payload"]["lines"][1] if len(event["payload"]["lines"]) > 1 else None,
            "status": outcome["status"],
            "lines": ["请核对镜片提醒 · " + event["payload"]["lines"][0]],
        }})
    logger.error("Rokid notification %s message_id=%s attempts=%s",
                 outcome["status"], event["message_id"], outcome.get("attempts", 0))


def dispatch_configured():
    channel = configured_channel()
    if channel:
        start = os.getenv("PA_ROKID_RECOVERY_START_AT")
        dispatch(channel, start_at=datetime.fromisoformat(start).astimezone(timezone.utc) if start else None)
