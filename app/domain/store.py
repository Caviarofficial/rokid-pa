"""Persistent account-scoped ledger. PostgreSQL is the runtime database."""
import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from sqlalchemy import create_engine, MetaData, Table, Column, String, Integer, JSON, select, UniqueConstraint, Index, text

from app.settings import load_local
load_local()

engine = create_engine(os.getenv("DATABASE_URL", "postgresql+psycopg://pa:pa-local-dev@localhost:55432/pa"), pool_pre_ping=True)
metadata = MetaData()
records = Table("records", metadata,
    Column("id", String, primary_key=True), Column("owner", String, nullable=False),
    Column("kind", String, nullable=False), Column("revision", Integer, nullable=False, default=1),
    Column("body", JSON, nullable=False))
events = Table("events", metadata,
    Column("cursor", Integer, primary_key=True), Column("owner", String, nullable=False),
    Column("message_id", String, nullable=False), Column("body", JSON, nullable=False),
    UniqueConstraint("owner", "message_id"))
requests = Table("requests", metadata,
    Column("id", String, primary_key=True), Column("owner", String, nullable=False),
    Column("body", JSON, nullable=False))

outbox = Table("outbox", metadata,
    Column("id", String, primary_key=True), Column("owner", String, nullable=False),
    Column("message_id", String, nullable=False), Column("status", String, nullable=False),
    Column("body", JSON, nullable=False), UniqueConstraint("owner", "message_id"))
versions = Table("schema_versions", metadata, Column("version", String, primary_key=True),
                 Column("applied_at", String, nullable=False))
record_index = Index("ix_records_owner_kind", records.c.owner, records.c.kind)
outbox_index = Index("ix_outbox_owner_status", outbox.c.owner, outbox.c.status)

def uid():
    return uuid.uuid4().hex

def timestamp():
    return datetime.now(timezone.utc).isoformat()

def initialize():
    with engine.begin() as connection:
        if engine.dialect.name == "postgresql":
            connection.execute(text("SELECT pg_advisory_xact_lock(924107)"))
        metadata.create_all(connection)
        record_index.create(connection, checkfirst=True)
        outbox_index.create(connection, checkfirst=True)
        if not connection.execute(select(versions).where(versions.c.version == "001")).first():
            connection.execute(versions.insert().values(version="001", applied_at=timestamp()))

@contextmanager
def transaction(owner):
    with engine.begin() as connection:
        # Serializes writes from both devices and the worker for each account.
        if engine.dialect.name == "postgresql":
            from sqlalchemy import text
            connection.execute(text("SELECT pg_advisory_xact_lock(hashtext(:owner))"), {"owner": owner})
        yield connection

def put(connection, owner, kind, body, record_id=None, revision=1):
    record_id = record_id or uid()
    connection.execute(records.insert().values(id=record_id, owner=owner, kind=kind, body=body, revision=revision))
    return record_id

def get(connection, owner, record_id, kind=None):
    query = select(records).where(records.c.owner == owner, records.c.id == record_id)
    if kind:
        query = query.where(records.c.kind == kind)
    row = connection.execute(query).mappings().first()
    return dict(row) if row else None

def listing(connection, owner, kind):
    return [dict(row) for row in connection.execute(select(records).where(
        records.c.owner == owner, records.c.kind == kind)).mappings()]

def update(connection, record, body):
    connection.execute(records.update().where(records.c.id == record["id"],
        records.c.owner == record["owner"]).values(body=body, revision=record["revision"] + 1))

def emit(connection, owner, body, message_id=None):
    message_id = message_id or uid()
    envelope = {"v": 1, "message_id": message_id, "at": timestamp(), **body}
    if body.get("type", "").startswith("output."):
        connection.execute(outbox.insert().values(id=uid(), owner=owner,
            message_id=message_id, status="pending", body=envelope))
    else:
        connection.execute(events.insert().values(owner=owner, message_id=message_id, body=envelope))
    return message_id


def publish_outbox():
    """Publication and its ledger checkpoint commit together, per account."""
    with engine.connect() as connection:
        owners = connection.execute(select(outbox.c.owner).where(
            outbox.c.status == "pending").distinct()).scalars().all()
    for owner in owners:
        with transaction(owner) as connection:
            from app.domain.faults import read
            if read(connection, owner)["withhold_outbox"]:
                continue
            pending = connection.execute(select(outbox).where(outbox.c.owner == owner,
                outbox.c.status == "pending").order_by(outbox.c.body["at"].as_string(), outbox.c.id).limit(500)).mappings().all()
            for row in pending:
                if row["body"].get("type") == "output.brief":
                    from app.domain import preferences, clock
                    settings = preferences.read(connection, owner)
                    current, _ = clock.read(connection, owner)
                    expiry = datetime.fromisoformat(row["body"]["payload"]["expires_at"])
                    if (settings["all_paused"] or not settings["proactive_enabled"]
                            or not settings["wear_briefing_enabled"] or preferences.is_quiet(settings, current)
                            or expiry <= datetime.now(timezone.utc)):
                        connection.execute(outbox.update().where(
                            outbox.c.id == row["id"]).values(status="suppressed"))
                        continue
                if row["body"].get("type") == "output.reminder":
                    from app.domain import preferences
                    reminder = get(connection, owner, row["body"].get("payload", {}).get("reminder_id"), "reminder")
                    settings = preferences.read(connection, owner)
                    if settings["all_paused"]:
                        continue
                    from app.domain.clock import read as read_clock
                    current = read_clock(connection, owner)[0]
                    stale_care = False
                    if reminder and reminder["body"].get("purpose") == "care":
                        from zoneinfo import ZoneInfo
                        zone = ZoneInfo(settings["timezone"])
                        queued_date = row["body"].get("payload", {}).get("care_date") or datetime.fromisoformat(row["body"]["at"]).astimezone(zone).date().isoformat()
                        stale_care = (queued_date != current.astimezone(zone).date().isoformat()
                            or not settings["proactive_enabled"] or preferences.is_quiet(settings, current))
                    if reminder and (reminder["body"]["status"] not in {"scheduled", "delivered"} or stale_care):
                        connection.execute(outbox.update().where(outbox.c.id == row["id"]).values(status="suppressed"))
                        if stale_care and reminder["body"]["status"] in {"scheduled", "delivered"}:
                            update(connection, reminder, {**reminder["body"], "status": "expired"})
                            emit(connection, owner, {"type": "state.changed", "payload": {"id": reminder["id"], "status": "expired"}})
                        continue
                present = connection.execute(select(events.c.cursor).where(
                    events.c.owner == owner, events.c.message_id == row["message_id"])).first()
                if not present:
                    connection.execute(events.insert().values(owner=owner,
                        message_id=row["message_id"], body=row["body"]))
                connection.execute(outbox.update().where(outbox.c.id == row["id"]).values(status="published"))
