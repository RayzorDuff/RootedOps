.PHONY: version validate release-check prepare-release

version:
	@cat VERSION

recovery-test:
	@bash scripts/run_recovery_tests.sh

validate:
	@bash -n linode_bootstrap.sh backup/*.sh docker/*.sh scripts/commerce_pg_roundtrip.sh scripts/install_omnigent_host.sh
	@python3 -m compileall -q erpnext/apps/rootedops_payroll/rootedops_payroll erpnext/apps/rootedops_commerce/rootedops_commerce erpnext/scripts integrations/commerce integrations/omnigent_migration scripts/commerce_staging.py scripts/commerce_restore.py
	@python3 -m py_compile scripts/authentik_google_verified_email.py scripts/check_omnigent_config.py scripts/omnigent_chatgpt_migrate.py scripts/ai_workspace_cleanup.py scripts/ai_worker_omnigent_client.py scripts/ai_dell_availability_probe.py scripts/ai_free_providers.py scripts/ai_antigravity_config.py scripts/ai_task_recovery.py scripts/ai_dell_inference_benchmark.py scripts/ai_dell_coding_qualification.py scripts/ai_omnigent_agents.py scripts/recovery_artifact_cleanup.py scripts/clean_install_apps.py scripts/deployment_component.py scripts/deployment_orchestrator.py scripts/github_broker_recovery.py
	@python3 -m unittest discover -s tests -p 'test_omnigent*.py' -v
	@python3 -m unittest discover -s tests -p 'test_ai_worker_*.py' -v
	@python3 -m unittest discover -s tests -p 'test_ai_workspace_cleanup.py' -v
	@python3 -m unittest discover -s tests -p 'test_recovery_artifact_cleanup.py' -v
	@python3 -m unittest discover -s tests -p 'test_clean_install_apps.py' -v
	@python3 -m unittest discover -s tests -p 'test_erpnext_image_parity.py' -v
	@python3 -m unittest discover -s tests -p 'test_erpnext_lifecycle.py' -v
	@python3 -m unittest discover -s tests -p 'test_erpnext_public_url.py' -v
	@python3 -m unittest discover -s tests -p 'test_deployment_orchestrator.py' -v
	@python3 -m unittest discover -s tests -p 'test_github_broker_recovery.py' -v
	@python3 -m unittest discover -s tests -p 'test_ai_free_providers.py' -v
	@python3 -m unittest discover -s tests -p 'test_ai_antigravity_config.py' -v
	@python3 -m unittest discover -s tests -p 'test_ai_task_recovery.py' -v
	@python3 -m unittest discover -s tests -p 'test_ai_dell_qualification.py' -v
	@python3 -m unittest discover -s tests -p 'test_ai_omnigent_agents.py' -v
	@python3 -m unittest discover -s tests -p 'test_omnigent_github_broker.py' -v
	@python3 -m unittest discover -s tests -p 'test_ai_issue_lifecycle.py' -v
	@python3 -m unittest discover -s tests -p 'test_ai_agentworks_integration.py' -v
	@python3 -m unittest discover -s tests -p 'test_agentworks_*.py' -v
	@python3 scripts/agentworks_release.py validate >/dev/null
	@python3 -m unittest discover -s tests -p 'test_authentik*.py' -v
	@python3 -m unittest discover -s tests -p 'test_external_mount_recovery.py' -v
	@python3 -m unittest discover -s tests -p 'test_backup_recovery_health.py' -v
	@python3 -m unittest discover -s tests -p 'test_dank_wordpress_*.py' -v
	@python3 -m unittest discover -s tests -p 'test_publish_release.py' -v

release-check: validate
	@python3 scripts/validate_release.py

prepare-release:
	@if [ -z "$(VERSION)" ]; then echo "Usage: make prepare-release VERSION=x.y.z [RELEASE_DATE=YYYY-MM-DD]"; exit 1; fi
	@python3 scripts/prepare_release.py --version "$(VERSION)" $(if $(RELEASE_DATE),--release-date "$(RELEASE_DATE)",)

# Preview by default. APPLY=1 PLAN=<sha256 from the preview> publishes. REPO_DIR releases a sibling checkout.
.PHONY: release
release:
	@if [ -z "$(STATUS)" ]; then echo "Usage: make release STATUS=<file> [REPO_DIR=../Repo] [COMMIT=sha] [ASSETS='a b'] [APPLY=1 PLAN=sha256]"; exit 1; fi
	@python3 scripts/publish_release.py --checkout "$(or $(REPO_DIR),.)" --status "$(STATUS)" \
		--commit "$(or $(COMMIT),HEAD)" $(foreach a,$(ASSETS),--asset "$(a)") \
		$(if $(filter 1,$(APPLY)),--apply --plan "$(PLAN)")

.PHONY: commerce-test
commerce-test: validate
	@python3 -m unittest discover -s tests -p "test_commerce*.py" -v
