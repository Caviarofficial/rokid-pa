"""Verify the actual artifact in an empty DB; failures invalidate prior success."""
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import traceback
from datetime import datetime, timezone
from pathlib import Path
from app.domain import store

root = Path(__file__).resolve().parent.parent
report_path = root / "reports/package-verification.json"
report = {"status": "running", "exit_code": None, "started_at": datetime.now(timezone.utc).isoformat(),
          "disposable_database_removed": False, "preprepared_dependencies_reused": True, "independent_human_operator": False}

def save():
    pending = report_path.with_suffix(".pending")
    pending.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    pending.replace(report_path)

save()
storage = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
verification = storage / "verification" / ("package-" + store.uid()[:12])
verification.mkdir(parents=True, mode=0o700)
database = "pa_package_" + store.uid()[:16]
created_or_attempted = False
log, stage, code = "", "archive_hash", 1
try:
    package = json.loads((root / "reports/package.json").read_text())
    archive = Path(package["path"])
    report["archive"] = str(archive)
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == package["sha256"], "archive checksum mismatch"
    report["sha256_verified"] = True
    stage = "extract_and_hash_files"
    with tarfile.open(archive) as source_archive:
        names = source_archive.getnames()
        assert not any(Path(n).name in {".env", ".env.compose"} or "keys" in Path(n).parts for n in names)
        source_archive.extractall(verification, filter="data")
    source = verification / "rokid-pa"
    manifest = json.loads((source / "reports/release-manifest.json").read_text())
    assert manifest["runtime_sha256"] == package["runtime_sha256"]
    for path, digest in manifest["files"].items():
        assert hashlib.sha256((source / path).read_bytes()).hexdigest() == digest, path
    report.update(runtime_files_verified=len(manifest["files"]), private_configuration_excluded=True, extracted_source=str(source))
    stage = "create_database"
    created_or_attempted = True
    with store.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.exec_driver_sql('CREATE DATABASE "' + database + '"')
    stage = "pytest"
    env = {**os.environ, "DATABASE_URL": store.engine.url.set(database=database).render_as_string(hide_password=False),
           "PA_STORAGE_ROOT": str(verification / "state"), "PYTHONPATH": str(source),
           "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PA_PROFILE": "replay"}
    result = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=source, env=env, text=True, capture_output=True)
    log = result.stdout + result.stderr
    code = result.returncode
    report.update(tests_exit_code=code, summary=result.stdout.splitlines()[-1] if result.stdout else "No pytest output")
except Exception as error:
    report.update(error_type=type(error).__name__, failed_stage=stage, summary="Package verification failed")
    log += traceback.format_exc()
finally:
    if created_or_attempted:
        try:
            with store.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
                c.exec_driver_sql('DROP DATABASE IF EXISTS "' + database + '" WITH (FORCE)')
            report["disposable_database_removed"] = True
        except Exception as error:
            report["cleanup_error"] = type(error).__name__
            log += traceback.format_exc()
            code = code or 1
    else:
        report["database_not_created"] = True
    path = verification / "pytest.txt"
    path.write_text(log)
    report.update(output_log=str(path), exit_code=code, status="passed" if code == 0 else "failed")
    save()
print(json.dumps(report, ensure_ascii=False))
raise SystemExit(code)
