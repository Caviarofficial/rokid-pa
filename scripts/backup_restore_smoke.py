"""Verify a real PG dump can restore encrypted records into a disposable database."""
import hashlib
import json
import os
import subprocess
from pathlib import Path
from sqlalchemy import create_engine, select
from app.domain import store
from app.domain.private_data import seal, unseal

root = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa")) / "backups"
root.mkdir(parents=True, exist_ok=True, mode=0o700)
identifier = store.uid()
owner, database = "restore-" + identifier, "pa_restore_" + identifier[:16]
path = root / (identifier + ".dump")
command = ["docker", "compose", "--env-file", ".env.compose", "-f", "compose.yaml", "-f", "compose.apps.yaml", "exec", "-T", "postgres"]
with store.transaction(owner) as c:
    record = store.put(c, owner, "memory", {"status": "confirmed", "encrypted": seal("合成恢复验证")})
try:
    with path.open("wb") as output:
        path.chmod(0o600)
        subprocess.run([*command, "pg_dump", "-U", "pa", "-d", "pa", "-Fc"], stdout=output, check=True)
    with store.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.exec_driver_sql('CREATE DATABASE "' + database + '"')
    with path.open("rb") as source:
        subprocess.run([*command, "pg_restore", "-U", "pa", "-d", database], stdin=source, check=True)
    restored = create_engine(store.engine.url.set(database=database))
    try:
        with restored.connect() as c:
            row = c.execute(select(store.records.c.body).where(store.records.c.id == record)).scalar_one()
            assert unseal(row["encrypted"]) == "合成恢复验证"
            assert "001" in c.execute(select(store.versions.c.version)).scalars().all()
    finally:
        restored.dispose()
finally:
    with store.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.exec_driver_sql('DROP DATABASE IF EXISTS "' + database + '" WITH (FORCE)')
    with store.transaction(owner) as c:
        c.execute(store.records.delete().where(store.records.c.owner == owner))
report = {"dump": str(path), "bytes": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
          "restored_to_new_database": True, "schema_verified": True, "encrypted_memory_decrypted_with_original_key": True,
          "temporary_database_removed": True, "primary_database_replaced": False}
Path("reports/backup-restore.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(json.dumps(report, ensure_ascii=False))
