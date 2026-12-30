"""Fresh source/state stack; uses already prepared external dependencies and images."""
import json
import os
import shutil
import subprocess
import argparse
from datetime import datetime, timezone
from pathlib import Path
from app.settings import load_local
load_local()
parser = argparse.ArgumentParser()
parser.add_argument("--offline", action="store_true")
args = parser.parse_args()

root = Path(__file__).resolve().parent.parent
storage = Path(os.getenv("PA_STORAGE_ROOT", "/mnt/pa-data/rokid-pa"))
verification = storage / "verification" / ("stack-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S"))
source, state = verification / "source", verification / "state"
shutil.copytree(root, source, ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache", ".env", ".env.compose", "reports", ".git"))
state.mkdir(parents=True)
for folder in ("venv", "langflow-venv", "models"):
    (state / folder).symlink_to(storage / folder, target_is_directory=True)
(state / "tmp").mkdir()
(source / ".env").write_text((root / ".env").read_text())
(source / ".env").chmod(0o600)
env = {**os.environ, "PA_STORAGE_ROOT": str(state), "COMPOSE_PROJECT_NAME": "rokid-pa-verification"}
compose = ["docker", "compose", "-p", "rokid-pa-verification", "--env-file", ".env.compose", "-f", "compose.yaml", "-f", "compose.apps.yaml"]
if args.offline:
    compose += ["-f", "compose.offline.yaml"]
report = {"source": str(source), "new_state": str(state), "preprepared_dependencies": True,
          "fresh_install_on_another_machine": False, "performed_by": "automated agent"}
started = False
try:
    subprocess.run(["make", "down"], cwd=root, check=True)
    started = True
    startup = ["make", "up", "PROFILE=replay", "COMPOSE=" + " ".join(compose)]
    if args.offline:
        startup.append("PROVISION=" + " ".join(compose) + " exec -T api python scripts/provision_langflow.py")
    subprocess.run(startup, cwd=source, env=env, check=True)
    if args.offline:
        network = json.loads(subprocess.check_output(["docker", "network", "inspect", "rokid-pa-verification_default"], text=True))[0]
        assert network["Internal"]
        subprocess.run([*compose, "exec", "-T", "api", "python", "-c",
            "import socket; s=socket.socket(); s.settimeout(2); result=s.connect_ex(('1.1.1.1',443)); s.close(); assert result != 0"],
            cwd=source, env=env, check=True)
        report.update(network_internal=True, external_tcp_blocked=True, offline_start=True)
    def probe(script, *arguments):
        prefix = [*compose, "exec", "-T", "api", "python"] if args.offline else [str(storage / "venv/bin/python")]
        subprocess.run([*prefix, script, *arguments], cwd=source, env=env, check=True)
    probe("scripts/seed_demo.py")
    probe("scripts/seed_demo.py")
    probe("scripts/verify_fresh_http.py")
    subprocess.run([*compose, "restart", "api", "worker"], cwd=source, env=env, check=True)
    probe("scripts/verify_fresh_http.py", "--after-restart")
    report.update(json.loads((state / "fresh-proof.json").read_text()))
finally:
    if started:
        subprocess.run([*compose, "down"], cwd=source, env=env, check=True)
        subprocess.run(["make", "up", "PROFILE=replay"], cwd=root, check=True)
        report["original_stack_restored"] = True
    Path(root / ("reports/offline-stack.json" if args.offline else "reports/fresh-stack.json")).write_text(json.dumps(report, ensure_ascii=False, indent=2))
print(json.dumps(report, ensure_ascii=False))
