"""Run tests in a disposable DB and never retain an old success after a failure."""
import json
import os
import subprocess
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path
from app.domain import store

name = "contract-tests" if sys.argv[1:] == ["tests/test_contracts.py", "tests/test_devices.py"] else ("selected-tests" if sys.argv[1:] else "tests")
Path("reports").mkdir(exist_ok=True)
report_path = Path("reports") / (name + ".json")
report = {"status": "running", "exit_code": None, "started_at": datetime.now(timezone.utc).isoformat(),
          "isolated_database": True, "removed_after_run": False}

def save():
    pending = report_path.with_suffix(".pending")
    pending.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    pending.replace(report_path)

save()
database = "pa_test_" + store.uid()[:16]
report["database"] = database
log_root = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa")) / "verification" / database
log_root.mkdir(parents=True, mode=0o700)
log = ""
code = 1
try:
    with store.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
        c.exec_driver_sql('CREATE DATABASE "' + database + '"')
    env = {**os.environ, "DATABASE_URL": store.engine.url.set(database=database).render_as_string(hide_password=False),
           "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1", "PA_PROFILE": "replay", "PA_ENV_FILE": os.devnull, "PYTHONPATH": ""}
    # Tests choose their own replay/live mode; the running desktop's .env must not override it.
    env.pop("PA_QUERY_MODE", None)
    result = subprocess.run([sys.executable, "-m", "pytest", "-q", *sys.argv[1:]], env=env,
                            text=True, capture_output=True)
    log = result.stdout + result.stderr
    code = result.returncode
    report["tests_exit_code"] = code
    report["summary"] = result.stdout.splitlines()[-1] if result.stdout else "No pytest output"
except Exception as error:
    report.update(error_type=type(error).__name__, summary="Test setup or execution failed")
    log += traceback.format_exc()
finally:
    try:
        with store.engine.connect().execution_options(isolation_level="AUTOCOMMIT") as c:
            c.exec_driver_sql('DROP DATABASE IF EXISTS "' + database + '" WITH (FORCE)')
        report["removed_after_run"] = True
    except Exception as error:
        report["cleanup_error"] = type(error).__name__
        log += traceback.format_exc()
        code = code or 1
    full_log = log_root / "pytest.txt"
    full_log.write_text(log)
    report.update(output_log=str(full_log), exit_code=code, status="passed" if code == 0 else "failed")
    save()
    tail = "\n".join(log.splitlines()[-30:])
    Path("reports", name + ".txt").write_text(tail + "\nFull log: " + str(full_log))
    print(tail)
    print("Full log:", full_log)
raise SystemExit(code)
