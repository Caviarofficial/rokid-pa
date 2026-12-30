"""Minimal state for the phone bridge. No conversation or memory data."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Response

from app.domain import clock, preferences, store


def router(account):
    routes = APIRouter()

    @routes.get("/v1/mobile/snapshot")
    def snapshot(response: Response, owner=Depends(account)):
        with store.transaction(owner) as db:
            settings = preferences.read(db, owner)
            current, clock_mode = clock.read(db, owner)
            rows = []
            enabled = (settings["offline_reminders_enabled"] and not settings["all_paused"]
                       and clock_mode != "virtual")
            if enabled:
                for record in store.listing(db, owner, "reminder"):
                    body = record["body"]
                    if body["status"] != "scheduled" or body.get("purpose") == "care":
                        continue
                    due_at = datetime.fromisoformat(body["due_at"])
                    if current <= due_at <= current + timedelta(days=7):
                        rows.append({"id": record["id"], "due_at": body["due_at"], "title": body["title"]})
            rows.sort(key=lambda row: datetime.fromisoformat(row["due_at"]))
        response.headers["Cache-Control"] = "no-store"
        return {"offline_enabled": enabled, "reminders": rows[:128],
                "wear_briefing_enabled": settings["wear_briefing_enabled"] and not settings["all_paused"]}

    @routes.post("/v1/mobile/wearing-brief")
    def wearing_brief(owner=Depends(account)):
        with store.transaction(owner) as db:
            settings = preferences.read(db, owner)
            current, _ = clock.read(db, owner)
            local = current.astimezone(ZoneInfo(settings["timezone"]))
            day = local.date().isoformat()
            key = f"{owner}:wear-brief:{day}"
            if (not settings["wear_briefing_enabled"] or local.hour >= 12
                    or not preferences.may_send(db, owner, current, care=True)
                    or store.get(db, owner, key, "wear_brief")):
                return {"status": "skipped"}
            upcoming = []
            for record in store.listing(db, owner, "reminder"):
                body = record["body"]
                if body["status"] != "scheduled" or body.get("purpose") == "care":
                    continue
                due = datetime.fromisoformat(body["due_at"]).astimezone(local.tzinfo)
                if local <= due and due.date() == local.date():
                    upcoming.append(due)
            lines = ["早上好", f"今天还有 {len(upcoming)} 项提醒"]
            if upcoming:
                lines.append("下一项 " + min(upcoming).strftime("%H:%M"))
            store.put(db, owner, "wear_brief", {"date": day}, key)
            preferences.record_care(db, owner, current)
            store.emit(db, owner, {"type": "output.brief", "payload": {
                "lines": lines, "expires_at": (datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat()
            }})
            return {"status": "queued"}
    return routes
