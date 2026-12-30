"""Single scheduler per deployment; database locks and outbox make retries safe."""
import json
import os
import signal
import threading
from datetime import datetime, timezone
from pathlib import Path
from apscheduler.events import EVENT_JOB_ERROR, EVENT_JOB_EXECUTED
from apscheduler.schedulers.background import BackgroundScheduler
from app.domain.store import initialize, publish_outbox
from app.domain.service import tick
from app.domain.recovery import recover
from app.domain.media import cleanup
from app.adapters.rokid_notifications import dispatch_configured


def main():
    initialize()
    root = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
    errors = {}
    scheduler = BackgroundScheduler(timezone="UTC")

    def observe(event):
        if event.exception:
            errors[event.job_id] = type(event.exception).__name__
        else:
            errors.pop(event.job_id, None)

    def heartbeat():
        path = root / "worker-health.json"
        temporary = root / "worker-health.pending"
        temporary.write_text(json.dumps({"at": datetime.now(timezone.utc).isoformat(),
            "pid": os.getpid(), "running": scheduler.running, "job_errors": dict(errors)}))
        temporary.replace(path)

    scheduler.add_listener(observe, EVENT_JOB_ERROR | EVENT_JOB_EXECUTED)
    scheduler.add_job(tick, "interval", seconds=1, id="ledger-dispatch", max_instances=1, coalesce=True)
    scheduler.add_job(publish_outbox, "interval", seconds=1, id="publish-outbox", max_instances=1, coalesce=True)
    if os.getenv("PA_ROKID_SK_FILE") or os.getenv("PA_ROKID_BINDINGS_FILE"):
        scheduler.add_job(dispatch_configured, "interval", seconds=2,
                          id="rokid-notifications", max_instances=1, coalesce=True)
    scheduler.add_job(recover, "interval", seconds=10, id="recover-orphaned-runs", max_instances=1)
    scheduler.add_job(cleanup, "interval", minutes=1, id="temporary-media-cleanup", max_instances=1)
    from app.domain.invocations import cleanup as cleanup_invocations
    scheduler.add_job(cleanup_invocations, "interval", minutes=1, id="temporary-invocation-cleanup", max_instances=1)
    scheduler.add_job(heartbeat, "interval", seconds=5, id="worker-health", max_instances=1)
    scheduler.start()
    heartbeat()
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    signal.signal(signal.SIGINT, lambda *_: stopped.set())
    stopped.wait()
    scheduler.shutdown()


if __name__ == "__main__":
    main()
