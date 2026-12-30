"""Reproduce orphan exit handling on disposable PG containers, never the PA database."""
import json
import os
import subprocess
import time
from pathlib import Path
from app.domain import store

storage = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
directory = storage / "verification" / ("pg-init-" + store.uid()[:12])
directory.mkdir(parents=True)
results = []
image = "pgvector/pgvector:pg18-trixie"
for use_init in (False, True):
    name = "pa-pg-init-probe-" + store.uid()[:10]
    data = directory / ("with-init" if use_init else "without-init")
    data.mkdir()
    command = ["docker", "run", "-d", "--pull", "never", "--name", name, "--network", "none",
        "-e", "POSTGRES_USER=probe", "-e", "POSTGRES_DB=probe", "-e", "POSTGRES_PASSWORD=synthetic-probe-only",
        "--mount", "type=bind,source=" + str(data) + ",target=/var/lib/postgresql"]
    if use_init:
        command.append("--init")
    command.append(image)
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
    try:
        for _ in range(150):
            logs = subprocess.check_output(["docker", "logs", name], stderr=subprocess.STDOUT, text=True)
            processes = subprocess.check_output(["docker", "exec", name, "ps", "-eo", "pid,ppid,comm"], text=True)
            final_postmaster = any(len(fields := line.split()) == 3 and fields[2] == "postgres" and
                ((use_init and fields[1] == "1") or (not use_init and fields[0] == "1")) for line in processes.splitlines())
            ready = subprocess.run(["docker", "exec", name, "pg_isready", "-U", "probe", "-d", "probe"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
            if final_postmaster and ready:
                break
            time.sleep(.2)
        else:
            raise AssertionError("probe database did not start")
        pid1 = subprocess.check_output(["docker", "exec", name, "cat", "/proc/1/comm"], text=True).strip()
        before = logs.count("all server processes terminated; reinitializing")
        # A deliberately orphaned shell exits 2, matching pg_isready's no-response code.
        subprocess.run(["docker", "exec", name, "sh", "-c", "(sleep 0.2; exit 2) >/dev/null 2>&1 &"], check=True)
        time.sleep(2)
        logs = subprocess.check_output(["docker", "logs", name], stderr=subprocess.STDOUT, text=True)
        (directory / ("with-init.log" if use_init else "without-init.log")).write_text(logs)
        restarts = logs.count("all server processes terminated; reinitializing") - before
        results.append({"init": use_init, "pid1": pid1, "cluster_reinitializations_after_orphan_exit2": restarts,
                        "matching_untracked_exit": "untracked child process" in logs and "exited with exit code 2" in logs})
        assert (restarts == 0) if use_init else (restarts >= 1), results
    finally:
        logs = subprocess.check_output(["docker", "logs", name], stderr=subprocess.STDOUT, text=True)
        (directory / ("with-init.log" if use_init else "without-init.log")).write_text(logs)
        subprocess.run(["docker", "rm", "-f", name], check=True, stdout=subprocess.DEVNULL)
report = {"production_database_touched": False, "images_downloaded": False,
          "isolated_network": "none", "evidence_directory": str(directory), "cases": results}
Path("reports/postgres-init-probe.json").write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(json.dumps(report, ensure_ascii=False, indent=2))
