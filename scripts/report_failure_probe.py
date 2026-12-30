"""Prove failed setup/checksum attempts cannot leave old passing evidence behind."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from app.domain import store

root = Path(__file__).resolve().parent.parent
directory = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa")) / "verification" / ("report-failures-" + store.uid()[:12])
directory.mkdir(parents=True, mode=0o700)
cases = []
for kind, script, filename in (("database_unavailable", "run_tests.py", "tests.json"),
                               ("checksum_mismatch", "verify_package.py", "package-verification.json")):
    case = directory / kind
    (case / "scripts").mkdir(parents=True)
    (case / "reports").mkdir()
    shutil.copyfile(root / "scripts" / script, case / "scripts" / script)
    output = case / "reports" / filename
    output.write_text(json.dumps({"status": "passed", "exit_code": 0, "old_success_marker": True}))
    if kind == "checksum_mismatch":
        package = json.loads((root / "reports/package.json").read_text())
        package["sha256"] = "0" * 64
        (case / "reports/package.json").write_text(json.dumps(package))
    env = {**os.environ, "PYTHONPATH": str(root), "PA_STORAGE_ROOT": str(case / "state"),
           "DATABASE_URL": "postgresql+psycopg://synthetic:synthetic@127.0.0.1:1/unreachable?connect_timeout=1"}
    result = subprocess.run([sys.executable, str(case / "scripts" / script)], cwd=case, env=env,
                            text=True, capture_output=True)
    (case / "console.txt").write_text(result.stdout + result.stderr)
    report = json.loads(output.read_text())
    assert result.returncode != 0 and report["status"] == "failed" and report["exit_code"] != 0
    assert "old_success_marker" not in report
    cases.append({"case": kind, "returncode": result.returncode, "old_pass_invalidated": True,
                  "status": report["status"], "error_type": report.get("error_type"), "stage": report.get("failed_stage")})
proof = {"production_database_touched": False, "cases": cases, "evidence_directory": str(directory)}
(root / "reports/report-failures.json").write_text(json.dumps(proof, ensure_ascii=False, indent=2))
print(json.dumps(proof, ensure_ascii=False, indent=2))
