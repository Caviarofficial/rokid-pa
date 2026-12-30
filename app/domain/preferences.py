"""Deterministic proactive-message policy, separate from model generation."""
from datetime import datetime
from zoneinfo import ZoneInfo
from app.domain import store

DEFAULT = {"proactive_enabled": False, "all_paused": False, "quiet_start": 22,
           "quiet_end": 8, "quiet_start_minute": 0, "quiet_end_minute": 0,
           "timezone": "Asia/Shanghai", "daily_limit": 2,
           "wear_briefing_enabled": False, "offline_reminders_enabled": False}


def read(c, owner):
    row = store.get(c, owner, owner + ":preferences", "preferences")
    return {**DEFAULT, **(row["body"] if row else {})}


def save(c, owner, values):
    identifier = owner + ":preferences"
    row = store.get(c, owner, identifier, "preferences")
    body = {**read(c, owner), **values}
    if row:
        store.update(c, row, body)
    else:
        store.put(c, owner, "preferences", body, identifier)
    return body


def is_quiet(settings, current):
    local = current.astimezone(ZoneInfo(settings["timezone"]))
    start = settings["quiet_start"] * 60 + settings.get("quiet_start_minute", 0)
    end = settings["quiet_end"] * 60 + settings.get("quiet_end_minute", 0)
    minute = local.hour * 60 + local.minute
    quiet = start <= minute < end if start < end else minute >= start or minute < end
    return start != end and quiet


def may_send(c, owner, current, care=False):
    settings = read(c, owner)
    if settings["all_paused"]:
        return False
    if not care:
        return True
    if not settings["proactive_enabled"] or is_quiet(settings, current):
        return False
    local = current.astimezone(ZoneInfo(settings["timezone"]))
    used = sum(row["body"]["date"] == local.date().isoformat()
               for row in store.listing(c, owner, "care_delivery"))
    return used < settings["daily_limit"]


def record_care(c, owner, current):
    local = current.astimezone(ZoneInfo(read(c, owner)["timezone"]))
    store.put(c, owner, "care_delivery", {"date": local.date().isoformat()})
