"""Package reviewable software/documents/evidence on external storage, excluding secrets."""
import hashlib
import json
import os
import tarfile
import tempfile
from pathlib import Path
from app.settings import load_local
load_local()

root = Path(__file__).resolve().parent.parent
manifest = json.loads((root / "reports/release-manifest.json").read_text())
for name, digest in manifest["files"].items():
    assert hashlib.sha256((root / name).read_bytes()).hexdigest() == digest, name
storage = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
destination = storage / "deliverables"
destination.mkdir(parents=True, exist_ok=True, mode=0o700)
descriptor, build_path = tempfile.mkstemp(prefix=".pa-build-", suffix=".tar.gz", dir=destination)
os.close(descriptor)
build = Path(build_path)
paths = []
for path in root.rglob("*"):
    relative = path.relative_to(root)
    if not path.is_file() or any(p in {".git", "__pycache__", ".pytest_cache"} for p in relative.parts):
        continue
    if (path.name in {".env", ".env.compose"} or relative in {Path("reports/package.json"), Path("reports/package-verification.json")}
        or path.suffix in {".pyc", ".log", ".png", ".jpg", ".mp3", ".wav", ".dump"}):
        continue
    paths.append((path, relative))
with tarfile.open(build, "w:gz") as archive:
    for path, relative in sorted(paths):
        archive.add(path, arcname=str(Path("rokid-pa") / relative), recursive=False)
digest = hashlib.sha256(build.read_bytes()).hexdigest()
target = destination / ("rokid-pa-software-" + digest[:16] + ".tar.gz")
if target.exists():
    assert hashlib.sha256(target.read_bytes()).hexdigest() == digest
    build.unlink()
else:
    build.rename(target)
target.chmod(0o600)
with tarfile.open(target) as archive:
    names = archive.getnames()
    assert not any(Path(name).name in {".env", ".env.compose"} or "keys" in Path(name).parts for name in names)
report = {"path": str(target), "sha256": digest, "bytes": target.stat().st_size,
          "files": len(paths), "runtime_sha256": manifest["runtime_sha256"],
          "not_bundled": ["private configuration/keys", "models", "venv/caches", "database/backups", "browser screenshots"],
          "dependencies": "Install locked dependencies or reuse prepared external assets according to docs/运行手册.md"}
(root / "reports/package.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(json.dumps(report, ensure_ascii=False))
