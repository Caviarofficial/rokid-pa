"""Run the entire test suite from a clean source copy and a disposable database."""
import json
import os
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from app.domain import store

root = Path(__file__).resolve().parent.parent
external = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
verification = external / "verification" / uuid.uuid4().hex[:12]
source = verification / "source"
source.mkdir(parents=True)
for directory in ("app", "web", "contracts", "flows", "tests", "scripts"):
    shutil.copytree(root / directory, source / directory,
                    ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
for name in ("requirements.lock", "langflow-requirements.lock", ".env.example", "Makefile"):
    shutil.copyfile(root / name, source / name)
database = "pa_verify_" + uuid.uuid4().hex[:16]
report = {"clean_source": str(source), "database_isolated": True}
with store.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
    connection.exec_driver_sql('CREATE DATABASE "' + database + '"')
try:
    env = {**os.environ, "DATABASE_URL": store.engine.url.set(database=database).render_as_string(hide_password=False),
           "PA_STORAGE_ROOT": str(verification / "state"), "PYTHONPATH": str(source),
           "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PA_PROFILE": "replay"}
    result = subprocess.run([sys.executable, "-m", "pytest", "-q"], cwd=source, env=env,
                            text=True, capture_output=True)
    (verification / "pytest.txt").write_text(result.stdout + result.stderr)
    report.update(returncode=result.returncode, output_log=str(verification / "pytest.txt"),
                  summary=result.stdout.splitlines()[-1] if result.stdout else "")
finally:
    with store.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
        connection.exec_driver_sql('DROP DATABASE "' + database + '" WITH (FORCE)')
    report["disposable_database_removed"] = True
(root / "reports/clean-verification.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(json.dumps(report, ensure_ascii=False))
assert report["returncode"] == 0, report
