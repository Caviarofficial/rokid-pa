"""Start/stop only processes owned by this project's launcher."""
import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNTIME = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
RUNTIME.mkdir(parents=True, exist_ok=True)
parser = argparse.ArgumentParser()
parser.add_argument("action", choices=["up", "down"])
parser.add_argument("--profile", default="replay", choices=["replay", "live"])
args = parser.parse_args()
for name, command in [
    ("api", [sys.executable, "-m", "uvicorn", "app.api.main:app", "--host", "127.0.0.1", "--port", "8787"]),
    ("worker", [sys.executable, "-m", "app.worker.main"]),
    ("agent-runtime", [str(RUNTIME / "langflow-venv/bin/python"), "-m", "app.harness.langflow_runtime"])]:
    pidfile = RUNTIME / (name + ".pid")
    if pidfile.exists():
        pid = int(pidfile.read_text())
        try:
            cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().decode().replace("\x00", " ")
        except FileNotFoundError:
            cmdline = ""
        expected = {"api": "app.api.main:app", "worker": "app.worker.main", "agent-runtime": "app.harness.langflow_runtime"}[name]
        if expected in cmdline:
            if args.action == "down":
                os.kill(pid, signal.SIGTERM)
                pidfile.unlink(missing_ok=True)
            else:
                print(name, "already running", pid)
            continue
        pidfile.unlink(missing_ok=True)
    if args.action == "up":
        env = {**os.environ, "PA_PROFILE": args.profile, "DO_NOT_TRACK": "true",
               "TMPDIR": str(RUNTIME / "tmp"),
               "HF_HOME": str(RUNTIME / "cache/huggingface"),
               "LANGCHAIN_TRACING_V2": "false"}
        (RUNTIME / "tmp").mkdir(exist_ok=True)
        env.pop("PYTHONPATH", None)
        with (RUNTIME / (name + ".log")).open("ab") as output:
            process = subprocess.Popen(command, cwd=ROOT, env=env, stdout=output,
                                       stderr=output, start_new_session=True)
        pidfile.write_text(str(process.pid))
        print(name, "started", process.pid)
