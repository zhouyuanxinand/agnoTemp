"""GitHub、Forgejo 和本机共用的定向用例。每组都可从仓库根单独运行。"""

TEMPLATE = "tests.scaffold.test_template.TemplateTest"

CHECKS = {
    "governance": ("tests.governance.test_boundaries",),
    "archive": (
        f"{TEMPLATE}.test_documented_zip_matches_project_folder_and_readme",
        f"{TEMPLATE}.test_git_ignores_local_files_but_keeps_team_hooks",
        f"{TEMPLATE}.test_private_artifacts_blocked_in_index_and_outgoing_history",
        f"{TEMPLATE}.test_zip_preserves_resources_and_fixture_bytes",
    ),
    "standalone": (
        f"{TEMPLATE}.test_development_skill_metadata",
        f"{TEMPLATE}.test_standalone_copy_omits_local_data_and_rejects_overwrite",
        f"{TEMPLATE}.test_service_setup_survives_edited_heading_and_folding",
    ),
    "platform": (
        "tests.evals.test_evaluation",
        "tests.scaffold.test_delivery.DeploymentFailureTest",
        "tests.scaffold.test_environment",
        "tests.integration.test_smoke",
        "tests.integration.test_migration",
        "tests.packaging.test_build",
        "tests.packaging.test_docker_archive",
    ),
    "current": ("tests.scaffold.test_delivery.DeliveryTest.test_current_project",),
    "handbook": ("tests.scaffold.test_handbook",),
}

PYTEST = {
    "registry": ("tests/test_registry.py",),
    "protocols": ("tests/test_agent.py", "tests/test_http.py"),
    "runtime": (
        "tests/test_config.py",
        "tests/test_openai.py",
        "tests/test_azure.py",
        "tests/test_composition.py",
        "tests/test_harness.py",
        "tests/test_control.py",
        "tests/test_multipart.py",
        "tests/test_capabilities.py",
        "tests/test_observability.py",
        "tests/test_diagnostics.py",
        "tests/test_tracing.py",
        "tests/test_content_tracing.py",
    ),
}

WORKBENCH = (
    "tests/Workbench.test.tsx",
    "tests/stream.test.ts",
    "tests/agents.test.ts",
    "tests/contracts.test.ts",
    "tests/proxy.test.ts",
    "tests/traces.test.tsx",
)

GROUPS = {**CHECKS, **PYTEST, "workbench": WORKBENCH}
