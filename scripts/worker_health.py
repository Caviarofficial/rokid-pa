import json
import os
from datetime import datetime, timezone
from pathlib import Path

root = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
data = json.loads((root / "worker-health.json").read_text())
age = (datetime.now(timezone.utc) - datetime.fromisoformat(data["at"])).total_seconds()
if age > 30 or not data["running"] or data["job_errors"]:
    raise SystemExit(1)
