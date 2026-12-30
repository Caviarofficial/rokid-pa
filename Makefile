STORAGE ?= $(if $(PA_STORAGE_ROOT),$(PA_STORAGE_ROOT),/mnt/pa-data/rokid-pa)
PYTHON ?= $(STORAGE)/venv/bin/python
LF_PYTHON ?= $(STORAGE)/langflow-venv/bin/python
PROFILE ?= replay
COMPOSE = docker compose --env-file .env.compose -f compose.yaml -f compose.apps.yaml
PROVISION ?= PYTHONPATH=. $(PYTHON) scripts/provision_langflow.py
.PHONY: bootstrap test test-e2e up down
bootstrap:
	python scripts/bootstrap.py
	PYTHONPATH=. $(PYTHON) scripts/compose_env.py
test test-e2e:
	PYTHONPATH=. $(PYTHON) scripts/run_tests.py
up:
	PYTHONPATH=. $(PYTHON) scripts/compose_env.py
	PA_PROFILE=$(PROFILE) $(COMPOSE) up -d --wait --wait-timeout 120
	$(PROVISION)
down:
	$(COMPOSE) stop
restart:
	$(COMPOSE) restart api worker agent-runtime
status:
	$(COMPOSE) ps
logs:
	$(COMPOSE) logs --tail 30
up-host:
	$(PYTHON) scripts/manage.py up --profile $(PROFILE)
down-host:
	$(PYTHON) scripts/manage.py down
db-up:
	docker compose up -d postgres
live-smoke:
	PYTHONPATH=. $(PYTHON) scripts/live_smoke.py
vision-smoke:
	PYTHONPATH=. $(PYTHON) scripts/vision_smoke.py
speech-smoke:
	PYTHONPATH=. $(PYTHON) scripts/speech_smoke.py
query-smoke:
	PYTHONPATH=. $(PYTHON) scripts/query_smoke.py
poster-smoke:
	PYTHONPATH=. $(PYTHON) scripts/poster_smoke.py
chat-smoke:
	PYTHONPATH=. $(PYTHON) scripts/chat_smoke.py
unseen-poster:
	PYTHONPATH=. $(PYTHON) scripts/unseen_poster.py
recheck-memory:
	PYTHONPATH=. $(PYTHON) scripts/recheck_memory.py
native-budget:
	PYTHONPATH=. $(LF_PYTHON) scripts/native_budget_probe.py
golden-scenarios:
	PYTHONPATH=. $(PYTHON) scripts/golden_scenarios.py
query-boundaries:
	PYTHONPATH=. $(PYTHON) scripts/query_boundaries.py
test-contract:
	PYTHONPATH=. $(PYTHON) scripts/run_tests.py tests/test_contracts.py tests/test_devices.py
test-discard:
	PYTHONPATH=. $(PYTHON) scripts/run_tests.py tests/test_draft_discard.py
browser-discard:
	TMPDIR=$(STORAGE)/tmp PYTHONPATH=. $(PYTHON) scripts/browser_discard.py
export-contracts:
	PYTHONPATH=. $(PYTHON) scripts/export_contracts.py
export-flow:
	PYTHONPATH=. $(LF_PYTHON) scripts/export_langflow.py
	PYTHONPATH=. $(PYTHON) scripts/provision_langflow.py
seed-demo:
	PYTHONPATH=. $(PYTHON) scripts/seed_demo.py
browser-smoke:
	TMPDIR=$(STORAGE)/tmp PYTHONPATH=. $(PYTHON) scripts/browser_smoke.py
browser-contracts:
	TMPDIR=$(STORAGE)/tmp PYTHONPATH=. $(PYTHON) scripts/browser_contracts.py
delivery-benchmark:
	TMPDIR=$(STORAGE)/tmp PYTHONPATH=. $(PYTHON) scripts/delivery_benchmark.py
fault-e2e:
	PYTHONPATH=. $(PYTHON) scripts/fault_e2e.py
process-faults:
	PYTHONPATH=. $(PYTHON) scripts/process_faults.py
evaluate:
	PYTHONPATH=. $(PYTHON) scripts/evaluate.py
langflow-editor:
	$(PYTHON) scripts/langflow_service.py
setup-speech:
	HF_HOME=$(STORAGE)/cache/huggingface $(LF_PYTHON) scripts/prepare_speech.py --with-fixture
verify-clean:
	PYTHONPATH=. $(PYTHON) scripts/verify_clean.py
verify-stack:
	PYTHONPATH=. $(PYTHON) scripts/verify_stack.py
verify-stack-offline:
	PYTHONPATH=. $(PYTHON) scripts/verify_stack.py --offline
backup-restore:
	PYTHONPATH=. $(PYTHON) scripts/backup_restore_smoke.py
release-manifest:
	PYTHONPATH=. $(PYTHON) scripts/release_manifest.py
metrics:
	PYTHONPATH=. $(PYTHON) scripts/metrics.py
package: release-manifest
	PYTHONPATH=. $(PYTHON) scripts/package.py
verify-package:
	PYTHONPATH=. $(PYTHON) scripts/verify_package.py
postgres-init-probe:
	PYTHONPATH=. $(PYTHON) scripts/postgres_init_probe.py
report-failures:
	PYTHONPATH=. $(PYTHON) scripts/report_failure_probe.py
sbom:
	PYTHONPATH= $(PYTHON) scripts/sbom.py --environment app
	PYTHONPATH= $(LF_PYTHON) scripts/sbom.py --environment langflow
