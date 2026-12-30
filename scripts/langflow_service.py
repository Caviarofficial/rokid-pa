"""Local visual editor, external storage, private generated login."""
import os
import sys
import json
import secrets
import subprocess
from pathlib import Path

storage = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
credentials = storage / "keys/langflow-login.json"
credentials.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
if not credentials.exists():
    credentials.write_text(json.dumps({"username": "pa-admin", "password": secrets.token_urlsafe(32)}))
    credentials.chmod(0o600)
login = json.loads(credentials.read_text())
env = {**os.environ, "PYTHONPATH": os.getenv("PA_VENDOR_PATH", ""), "LANGFLOW_CONFIG_DIR": str(storage / "langflow-data"),
       "LANGFLOW_DATABASE_URL": "sqlite:///" + str(storage / "langflow-data/langflow.db"),
       "LANGFLOW_SUPERUSER": login["username"], "LANGFLOW_SUPERUSER_PASSWORD": login["password"],
       "LANGFLOW_AUTO_LOGIN": "false", "DO_NOT_TRACK": "true", "TMPDIR": str(storage / "tmp"), "LANGFLOW_DO_NOT_TRACK": "true",
       "LANGFLOW_CORS_ORIGINS": '["http://127.0.0.1:7860"]'}
if "--foreground" in sys.argv:
    command = [sys.executable, "-m", "langflow", "run", "--host", os.getenv("PA_BIND_HOST", "127.0.0.1"),
               "--port", "7860", "--workers", "1", "--log-file", str(storage / "langflow.log")]
    os.execve(sys.executable, command, env)
with (storage / "langflow-console.log").open("ab") as log:
    process = subprocess.Popen([str(storage / "langflow-venv/bin/langflow"), "run",
        "--host", "127.0.0.1", "--port", "7860", "--workers", "1",
        "--log-file", str(storage / "langflow.log")], env=env, stdout=log, stderr=log,
        start_new_session=True)
(storage / "langflow.pid").write_text(str(process.pid))
print("Langflow PID", process.pid, "Login file", credentials)
