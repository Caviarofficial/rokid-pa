"""Keep Python packages and caches on writable external storage."""
import os
import shutil
import subprocess
from pathlib import Path

for executable in ("uv", "docker"):
    if not shutil.which(executable):
        raise SystemExit("Missing prerequisite: " + executable)
subprocess.run(["docker", "compose", "version"], check=True)
for image in ("python:3.14-slim", "pgvector/pgvector:pg18-trixie"):
    if subprocess.run(["docker", "image", "inspect", image], stdout=subprocess.DEVNULL,
                      stderr=subprocess.DEVNULL).returncode:
        raise SystemExit("Prepare required image on approved storage first: " + image)

storage = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
mount = Path("/mnt/pa-data")
if not mount.is_mount() and "PA_STORAGE_ROOT" not in os.environ:
    raise SystemExit("External drive unavailable. Set PA_STORAGE_ROOT to an approved storage path.")
storage.mkdir(parents=True, exist_ok=True)
free = shutil.disk_usage(storage).free
if free < 2 * 1024**3:
    raise SystemExit("Storage needs at least 2 GiB free.")
env = {**os.environ, "UV_PYTHON_INSTALL_DIR": str(storage / "python"), "UV_CACHE_DIR": str(storage / "cache"), "TMPDIR": str(storage / "tmp")}
Path(env["TMPDIR"]).mkdir(exist_ok=True)
python = storage / "venv/bin/python"
if not python.exists():
    subprocess.run(["uv", "venv", "--python", "3.14", str(storage / "venv")], env=env, check=True)
subprocess.run(["uv", "pip", "sync", "--python", str(python), "requirements.lock"], env=env, check=True)
if not Path(".env").exists():
    shutil.copyfile(".env.example", ".env")
    Path(".env").chmod(0o600)
print("Python:", python)
print("External storage:", storage)
print("Compose:", shutil.which("docker") is not None)

langflow_python = storage / "langflow-venv/bin/python"
if not langflow_python.exists():
    subprocess.run(["uv", "venv", "--python", "3.12", str(storage / "langflow-venv")], env=env, check=True)
subprocess.run(["uv", "pip", "sync", "--python", str(langflow_python),
                "langflow-requirements.lock"], env=env, check=True)
subprocess.run([str(python), "-c",
    "from app.settings import load_local,model_key; load_local(); print('Model credential configured:',bool(model_key())); print('Live queries require explicitly configured providers; see .env.example')"],
    env={**env, "PYTHONPATH": "."}, check=True)
