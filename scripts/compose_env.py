"""Compose binds existing interpreters and external dependencies without image builds."""
import os
from pathlib import Path
from app.settings import load_local
load_local()
storage = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
python = (storage / "langflow-venv/bin/python").resolve()
key = Path(os.getenv("MODEL_API_KEY_FILE") or str(storage / "keys/empty-model.key"))
if not key.exists() and key.name == "empty-model.key":
    key.parent.mkdir(parents=True, exist_ok=True)
    key.touch(mode=0o600)
if not python.is_file() or not key.is_file():
    raise SystemExit("Run bootstrap and configure MODEL_API_KEY_FILE before Compose setup")
Path(".env.compose").write_text(
    "PA_STORAGE_ROOT=" + str(storage) + "\nPA_PYTHON312_ROOT=" + str(python.parent.parent) +
    "\nPA_MODEL_KEY_FILE=" + str(key) + "\nPA_UID=" + str(os.getuid()) + "\nPA_GID=" + str(os.getgid()) + "\n")
Path(".env.compose").chmod(0o600)
print("Prepared Compose bindings; all package and model volumes use external storage")
