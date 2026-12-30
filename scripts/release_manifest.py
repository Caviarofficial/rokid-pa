"""Hash runtime assets and exact local images without reading credentials."""
import hashlib
import json
import platform
import subprocess
from datetime import datetime, timezone
from pathlib import Path

files = []
for folder in ("app", "web", "flows", "contracts", "scripts", "tests"):
    files.extend(p for p in Path(folder).rglob("*") if p.is_file()
                 and "__pycache__" not in p.parts and p.suffix not in {".pyc"})
files.extend(p for p in Path("docs").rglob("*") if p.is_file())
files.extend(Path(".").glob("*.md"))
files.extend(Path(p) for p in ("requirements.lock", "langflow-requirements.lock", "compose.yaml", "compose.apps.yaml", "compose.offline.yaml", "Makefile", ".env.example"))
digests = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(files)}
images = []
for name in ("python:3.14-slim", "pgvector/pgvector:pg18-trixie"):
    data = json.loads(subprocess.check_output(["docker", "image", "inspect", name], text=True))[0]
    images.append({"tag": name, "id": data["Id"], "repo_digests": data.get("RepoDigests", []),
                   "architecture": data["Architecture"], "os": data["Os"]})
report = {"at": datetime.now(timezone.utc).isoformat(), "machine": platform.machine(),
          "runtime_sha256": hashlib.sha256(json.dumps(digests, sort_keys=True).encode()).hexdigest(),
          "files": digests, "images": images, "secrets_included": False}
Path("reports/release-manifest.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
print("Runtime manifest", report["runtime_sha256"], len(digests), "files")
