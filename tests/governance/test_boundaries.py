"""用内存中的拟议改动验证边界。绝不向正式目录放入示例测试。"""

import ast
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

from scripts import check_boundaries as policy
from scripts import codex_boundary as hook
from tests.__main__ import main
from tests.ci import GROUPS, PYTEST, WORKBENCH


def event(command, tool="apply_patch"):
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": tool,
        "cwd": str(policy.ROOT),
        "tool_input": {"command": command},
    }


PROPOSAL = (
    "*** Begin Patch\n*** Update File: backend/app/entry.py\n@@\n+import pytest\n*** End Patch"
)


class SourceTest(unittest.TestCase):
    def test_docker_checks_the_project_config_used_at_runtime(self):
        dockerfile = (policy.ROOT / "Dockerfile").read_text(encoding="utf-8")
        stages = {"checked": [], "runtime": []}
        stage = ""
        for raw in dockerfile.splitlines():
            line = " ".join(raw.split())
            if line.startswith("FROM "):
                stage = line.split()[-1]
            elif stage in stages and line and not line.startswith("#"):
                stages[stage].append(line)
        checked = stages["checked"]
        scan = "RUN python scripts/check_boundaries.py --no-dialog --action docker"
        self.assertIn(scan, checked)
        before = checked[: checked.index(scan)]
        self.assertIn("COPY backend/pyproject.toml ./backend/pyproject.toml", before)
        self.assertIn("COPY --from=checked /check/backend/pyproject.toml .", stages["runtime"])
        for line in stages["runtime"]:
            self.assertFalse(line.startswith("COPY backend/pyproject.toml "), line)

    def test_backend_test_settings_are_isolated_but_dev_dependencies_are_allowed(self):
        project = "backend/pyproject.toml"
        dev = '[dependency-groups]\ndev = ["pytest", "pytest-cov"]'
        self.assertIsNone(policy.violation(project, dev))
        for section in ("[tool.pytest.ini_options]", "[tool.pytest]", "[tool.coverage.run]"):
            with self.subTest(section=section):
                self.assertIsNotNone(policy.violation(project, dev + "\n" + section))
                command = (
                    f"*** Begin Patch\n*** Update File: {project}\n@@\n+{section}\n*** End Patch"
                )
                self.assertTrue(hook.patch_problems(policy.ROOT, command))
        for name in ("pytest.ini", ".pytest.ini", "pytest.toml", ".coveragerc"):
            with self.subTest(name=name):
                self.assertIsNotNone(policy.violation("backend/" + name, ""))
                self.assertIsNone(policy.violation("backend/tests/" + name, ""))

    def test_test_named_documents_follow_the_same_rule_as_other_files(self):
        for name in ("notes.tests.patch", "notes.tests.txt"):
            with self.subTest(name=name):
                self.assertIsNone(policy.violation("tests/" + name, ""))
                self.assertIsNotNone(policy.violation("documents/" + name, ""))

    def test_test_data_names_are_checked_before_writes_and_on_disk(self):
        for name in (
            "frontend/src/sample.test.json",
            "backend/app/fixture.json",
            "backend/app/report.mock.csv",
            "services/agent-billing-service/frontend/src/login.spec.yaml",
        ):
            with self.subTest(name=name):
                self.assertIsNotNone(policy.violation(name, ""))
                command = f"*** Begin Patch\n*** Add File: {name}\n+{{}}\n*** End Patch"
                self.assertTrue(hook.patch_problems(policy.ROOT, command))
        for name in (
            "frontend/tests/sample.test.json",
            "backend/tests/fixture.json",
            "backend/app/resources/application-test.yml",
            "backend/app/config/test.env.example",
            "backend/app/config/test.env",
            "frontend/src/contest.json",
        ):
            with self.subTest(name=name):
                self.assertIsNone(policy.violation(name, ""))

    def test_only_dated_app_log_shards_are_runtime_data(self):
        root = "backend/logs/app/test/agent-example-service/"
        shard = "2026-12-26-0.log"
        for prefix in ("", "services/agent-example-service/"):
            self.assertFalse(policy.candidate(prefix + root + shard))
            self.assertFalse(policy.candidate(prefix + root + "2024-02-29-12.log"))
        for path in (
            root + shard + ".py", root + "2026-12-26-0.ts", root + "2026-12-26-01.log",
            root + "2026-02-29-0.log", root + "extra/" + shard, root + "test_helper.py",
            "backend/logs/app/test/" + shard, "backend/app/test/agent-example-service/" + shard,
            "backend/logs/app/Test/agent-example-service/" + shard,
        ):
            with self.subTest(path=path):
                self.assertIsNotNone(policy.violation(path, ""))

    def test_only_exact_profile_trace_files_are_runtime_data(self):
        for prefix in ("", "services/agent-billing-service/"):
            path = prefix + "backend/logs/traces/test.db"
            for suffix in ("", "-wal", "-shm", "-journal"):
                with self.subTest(path=path + suffix):
                    self.assertFalse(policy.candidate(path + suffix))
            for suffix in (".py", "-wal.py", ".json", "-backup"):
                with self.subTest(path=path + suffix):
                    self.assertIsNotNone(policy.violation(path + suffix, ""))
            # test 环境的内容级追踪库同样属于运行数据，其他位置的同名文件仍按用例处理。
            content = prefix + "backend/logs/traces/test-content.db"
            for suffix in ("", "-wal", "-shm", "-journal"):
                with self.subTest(path=content + suffix):
                    self.assertFalse(policy.candidate(content + suffix))
            self.assertIsNotNone(policy.violation(prefix + "backend/app/test-content.db", ""))
            self.assertIsNotNone(policy.violation(prefix + "backend/app/test.db", ""))
            self.assertIsNotNone(policy.violation(prefix + "backend/logs/traces/TEST.DB", ""))
            self.assertIsNotNone(policy.violation(prefix + "backend/logs/Traces/test.db-wal", ""))

    def test_allowed_test_roots_and_generated_service(self):
        for folder in policy.TEST_ROOTS:
            for prefix in ("", "services/agent-billing-service/"):
                with self.subTest(folder=folder, prefix=prefix):
                    name = prefix + folder + "fixtures/test_helper.py"
                    self.assertIsNone(policy.violation(name, "import pytest"))

    def test_misplaced_files_and_data(self):
        for name in (
            "scripts/tests/test_old.py",
            "backend/app/test_agent.py",
            "backend/app/agents/conftest.py",
            "backend/app/fixtures/samples.json",
            "frontend/src/__mocks__/store.ts",
            "frontend/src/state.spec.tsx",
            "frontend/src/Store.TEST.JS",
            "frontend/vitest.config.ts",
            "frontend/src/view.snap",
            "services/agent-customer-service/backend/app/agents/plan_test.py",
            "check.test.ps1",
        ):
            with self.subTest(name=name):
                self.assertIn(name, policy.violation(name, ""))

    def test_backend_inline(self):
        for source in (
            "from unittest.mock import patch",
            "import pytest as framework",
            "from ..tests import scenario",
            "import services.test_agent",
            "class Scenario(unittest.TestCase): pass",
            "async def test_lookup(): pass",
            "def test_user(",
            "    @pytest.fixture",
        ):
            with self.subTest(source=source):
                self.assertIsNotNone(policy.violation("backend/app/api/router.py", source))

    def test_frontend_inline_and_test_config(self):
        for source in (
            "import { x } from 'vitest/config'",
            "import '@testing-library/jest-dom'",
            "const m = require('../tests/dom')",
            "await import('./other.test')",
            "it.runIf(port)('confirms', () => {})",
            "describe('page', () => {})",
            "vi.mock('transport')",
            "const provider = vi.fn()",
            "export class StreamTest {}",
            "if (import.meta.vitest) {}",
        ):
            with self.subTest(source=source):
                self.assertIsNotNone(policy.violation("frontend/src/example.ts", source))
        self.assertIsNotNone(
            policy.violation("frontend/tsconfig.json", '{"include":["src","tests/**/*.tsx"]}')
        )
        self.assertIsNotNone(
            policy.violation(
                "frontend/tsconfig.json", '{"compilerOptions":{"types":["vitest/globals"]}}'
            )
        )

    def test_allow_real_application_code_and_documentation(self):
        for path, source in (
            ("backend/app/core/config.py", "PROFILE = 'test'\n# import pytest\nassert PROFILE"),
            ("backend/app/example.py", "def latest_run():\n    return 'def test_one():'"),
            ("backend/app/resources/application-test.yml", "model_provider: local"),
            ("backend/app/config/test.openai.local.yml", "enabled: false"),
            ("frontend/tsconfig.json", '{"include":["src"],"exclude":["tests"]}'),
            ("frontend/src/api.ts", "/^x/.test(value)\n// import { test } from 'vitest'"),
            ("frontend/vite.config.ts", "import { defineConfig } from 'vite'"),
            ("documents/manual.md", "import pytest"),
        ):
            with self.subTest(path=path):
                self.assertIsNone(policy.violation(path, source))

    def test_staged_scan_reads_the_index_instead_of_local_changes(self):
        changed = b"A\0frontend/tests/dom.ts\0M\0backend/app/entry.py\0"
        with patch.object(
            subprocess, "check_output", side_effect=[changed, b"\n", b"import pytest"]
        ) as git:
            problems = policy.scan(index=True)
        self.assertEqual(len(problems), 1)
        self.assertIn("backend/app/entry.py", problems[0])
        self.assertIn("--cached", git.call_args_list[0].args[0])
        self.assertEqual(
            git.call_args.args[0], ["git", "cat-file", "blob", ":backend/app/entry.py"]
        )

    def test_staged_move_of_unmarked_helper_is_not_a_normal_addition(self):
        changed = b"R100\0frontend/tests/dom.ts\0frontend/src/layout.ts\0"
        with patch.object(subprocess, "check_output", return_value=changed):
            problems = policy.scan(index=True)
        self.assertEqual(len(problems), 1)
        self.assertIn("frontend/tests/dom.ts", problems[0])
        self.assertIn("frontend/src/layout.ts", problems[0])

    def test_staged_copy_reports_both_locations(self):
        changed = b"C100\0frontend/tests/dom.ts\0frontend/src/layout.ts\0"
        with patch.object(subprocess, "check_output", return_value=changed) as git:
            problems = policy.scan(index=True)
        self.assertIn("--find-copies", git.call_args.args[0])
        self.assertIn("--find-copies-harder", git.call_args.args[0])
        self.assertEqual(len(problems), 1)
        self.assertIn("frontend/tests/dom.ts", problems[0])
        self.assertIn("frontend/src/layout.ts", problems[0])

    def test_moving_unmarked_test_data_is_checked_before_extension_filter(self):
        changed = b"R100\0frontend/tests/data.json\0frontend/src/data.json\0"
        with patch.object(subprocess, "check_output", return_value=changed):
            problems = policy.scan(index=True)
        self.assertEqual(len(problems), 1)
        self.assertIn("frontend/tests/data.json", problems[0])

    def test_nested_service_scans_only_its_index_and_reports_service_relative_paths(self):
        # 仅在本测试目录的临时 Git 索引中构造待检内容，不把越界文件写入工作区。
        folder = self.enterContext(tempfile.TemporaryDirectory(dir=Path(__file__).parent))
        repo = Path(folder)
        project = repo / "组合 项目" / "service"
        project.mkdir(parents=True)

        def git(*args, content=None):
            return subprocess.check_output(
                ["git", *args], input=content, cwd=repo, text=True, encoding="utf-8"
            ).strip()

        git("init", "--quiet")
        blob = git("hash-object", "-w", "--stdin", content="import pytest\n")
        for path in ("other/backend/app/one.py", "组合 项目/service/backend/tests/two.py"):
            git("update-index", "--add", "--cacheinfo", "100644", blob, path)
        self.assertEqual(policy.scan(project, index=True), [])
        path = "组合 项目/service/backend/app/three.py"
        git("update-index", "--add", "--cacheinfo", "100644", blob, path)
        self.assertEqual(
            policy.scan(project, index=True), ["backend/app/three.py · 引用测试模块 pytest"]
        )
        self.assertEqual(policy.scan(project), [])

    def test_ambiguous_names_still_block_with_a_production_naming_suggestion(self):
        for name, source, suggestion in (
            ("backend/app/spec_reader.py", "", "specification_"),
            ("backend/app/main.py", "from .spec_reader import read", "specification_"),
            ("backend/app/api.py", "async def test_connection(): pass", "probe_"),
        ):
            with self.subTest(path=name):
                issue = policy.violation(name, source)
                self.assertIn(suggestion, issue or "")
                self.assertIn(
                    suggestion,
                    hook.patch_problems(
                        policy.ROOT,
                        f"*** Begin Patch\n*** Add File: {name}\n+{source}\n*** End Patch",
                    )[0],
                )
        self.assertIsNone(policy.violation("backend/app/specification_reader.py", ""))
        self.assertIsNone(policy.violation("backend/app/api.py", "def probe_connection(): pass"))
        self.assertIsNotNone(policy.violation("backend/app/api.py", "def test_connection(): pass"))


class WorkflowTest(unittest.TestCase):
    def commands(self, path):
        return [
            line.strip().removeprefix("run: ")
            for line in (policy.ROOT / path).read_text(encoding="utf-8").splitlines()
            if line.strip().startswith("run: ")
        ]

    def test_self_hosted_checks_match_github(self):
        expected = self.commands(".github/workflows/boundaries.yml")
        # 自建运行器通过 uv 选择解释器，已有 pnpm 时无需启用 Corepack。
        actual = [
            command.removeprefix("uv run ").removeprefix("command -v pnpm >/dev/null 2>&1 || ")
            for command in self.commands(".forgejo/workflows/ci.yml")
        ]
        self.assertEqual(actual, [command.removeprefix("uv run ") for command in expected])

    def test_guide_reproduces_boundary_commands_in_workflow_order(self):
        guide = (policy.ROOT / "tests/README.md").read_text(encoding="utf-8")
        commands = self.commands(".github/workflows/boundaries.yml")
        self.assertTrue(any("scripts/check_boundaries.py" in command for command in commands))
        self.assertIn("(cd frontend && pnpm install --frozen-lockfile)", commands)
        groups = [line.split()[-1] for line in commands if "-m tests ci " in line]
        self.assertCountEqual(groups, GROUPS.keys())
        self.assertTrue(all(path.startswith("tests/") for path in WORKBENCH))
        for target in ("pytest -q tests/entries", "pnpm test tests/entries/"):
            self.assertTrue(any(target in item for item in commands), target)
        self.assert_required_coverage()
        steps = "\n".join(commands)
        self.assertTrue(steps in guide, f"请同步 tests/README.md 中的 CI 复现步骤\n{steps}")

    def assert_required_coverage(self):
        # 独立于执行清单。收缩某个 CI 分组时，关键行为不能跟着消失。
        required = {
            "governance": ("tests.governance.test_boundaries",),
            "archive": (
                "tests.scaffold.test_template.TemplateTest.test_documented_zip_matches_project_folder_and_readme",
                "tests.scaffold.test_template.TemplateTest.test_zip_preserves_resources_and_fixture_bytes",
            ),
            "standalone": (
                "tests.scaffold.test_template.TemplateTest.test_development_skill_metadata",
                "tests.scaffold.test_template.TemplateTest.test_standalone_copy_omits_local_data_and_rejects_overwrite",
            ),
            "platform": (
                "tests.scaffold.test_environment.EnvironmentTest.test_runtime_requirements_match_uv_lock",
                "tests.packaging.test_build.BuildTest.test_container_uses_nginx_upstream_with_local_env",
                "tests.packaging.test_build.BuildTest.test_build_failure_skips_save",
                "tests.packaging.test_build.BuildTest.test_save_failure_preserves_archive",
                "tests.packaging.test_docker_archive.DockerArchiveTest.test_exact_legacy_layout_and_ordered_layers",
                "tests.scaffold.test_environment.EnvironmentTest.test_preflight_identifies_worktree_instructions_and_registry",
                "tests.scaffold.test_environment.ComposeProfileTest.test_env_file_token_sources",
                "tests.integration.test_smoke.SmokeTest.test_unicode_catalog_paths_are_encoded_once_for_http",
            ),
            "current": ("tests.scaffold.test_delivery.DeliveryTest.test_current_project",),
            "handbook": ("tests.scaffold.test_handbook",),
            "registry": (
                "tests/test_registry.py::test_one_definition_registers_json_native_and_stream",
                "tests/test_registry.py::test_project_catalog_matches_acceptance_ids",
            ),
            "protocols": (
                "tests/test_http.py::test_empty_registry_serves_health_and_catalog",
                "tests/test_http.py::test_bearer_covers_custom_and_native_routes",
                "tests/test_http.py::test_native_stream_must_end_cleanly",
                "tests/test_http.py::test_agui_checks_delivered_object",
                "tests/test_http.py::test_agui_delivers_the_normalized_object",
                "tests/test_http.py::test_local_aliases_across_protocols",
            ),
            "runtime": (
                "tests/test_config.py::test_compatible_credentials_never_come_from_shared_yaml",
                "tests/test_openai.py::test_compatible_chat_sdk",
                "tests/test_azure.py::test_production_checks_azure_on_startup",
            ),
            "workbench": ("tests/agents.test.ts",),
        }
        for group, targets in required.items():
            for target in targets:
                self.assert_ci_target(group, target)

    def assert_ci_target(self, group, target):
        selected = GROUPS[group]
        if group == "workbench":
            self.assertIn(target, selected)
            self.assertTrue((policy.ROOT / "frontend" / target).is_file(), target)
        elif group in PYTEST:
            path, name = target.split("::")
            self.assertTrue(path in selected or target in selected, f"{group} 缺少 {target}")
            # 边界作业只有标准库。直接检查顶层定义，不导入后端和模型依赖。
            module = ast.parse((policy.ROOT / "backend" / path).read_bytes())
            functions = (ast.FunctionDef, ast.AsyncFunctionDef)
            self.assertIn(name, [n.name for n in module.body if isinstance(n, functions)], target)
        else:
            self.assertTrue(
                any(target == s or target.startswith(s + ".") for s in selected), target
            )
            loader = unittest.TestLoader()
            suite = loader.loadTestsFromName(target)
            self.assertFalse(loader.errors, target)
            self.assertGreater(suite.countTestCases(), 0, target)

    def test_ci_forwards_selected_tests_and_failure_status(self):
        for group in (*PYTEST, "workbench"):
            with (
                self.subTest(group=group),
                patch("sys.argv", ["tests", "ci", group]),
                patch("tests.__main__.shutil.which", return_value="pnpm"),
                patch("tests.__main__.subprocess.run") as run,
            ):
                run.return_value.returncode = 7
                self.assertEqual(main(), 7)
                self.assertTrue(GROUPS[group])
                if group == "workbench":
                    command = ["pnpm", "test", *WORKBENCH]
                    directory = policy.ROOT / "frontend"
                else:
                    command = ["uv", "run", "--directory", "backend", "--locked", "pytest", "-q"]
                    command.extend(PYTEST[group])
                    directory = policy.ROOT
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0], command)
                self.assertEqual(run.call_args.kwargs["cwd"], directory)

    def test_ci_coverage_accepts_parent_selectors_but_not_missing_checks(self):
        complete = {
            "protocols": ("tests/test_agent.py", "tests/test_http.py"),
            "archive": ("tests.scaffold.test_template.TemplateTest",),
        }
        with patch.dict(GROUPS, complete):
            self.assert_required_coverage()
        with (
            patch.dict(GROUPS, {"protocols": ("tests/test_agent.py",)}),
            self.assertRaisesRegex(AssertionError, "test_http.py"),
        ):
            self.assert_required_coverage()
        for group, target in (
            ("protocols", "tests/test_http.py::test_removed"),
            ("platform", "tests.packaging.test_build.BuildTest.test_removed"),
        ):
            with (
                self.subTest(target=target),
                self.assertRaisesRegex(AssertionError, "test_removed"),
            ):
                self.assert_ci_target(group, target)


class ConfirmationTest(unittest.TestCase):
    def setUp(self):
        self.enterContext(redirect_stderr(io.StringIO()))
        # Windows 逐项恢复进程环境时会丢失空值，影响后续的 Git 子进程。
        self.enterContext(patch.object(os, "environ", {**os.environ, "CI": ""}))

    def test_approval_is_only_for_this_action(self):
        with patch.object(policy, "dialog", side_effect=[True, False]) as prompt:
            self.assertEqual(hook.decision(event(PROPOSAL)), {})
            output = hook.decision(event(PROPOSAL))["hookSpecificOutput"]
        self.assertEqual(prompt.call_count, 2)
        self.assertIn("backend/app/entry.py", prompt.call_args.args[0])
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertIn("backend/app/entry.py", output["permissionDecisionReason"])

    def test_move_requires_confirmation_for_each_write(self):
        command = (
            "*** Begin Patch\n*** Update File: tests/notes.py\n"
            "*** Move to: backend/app/notes.py\n*** End Patch"
        )
        with patch.object(policy, "dialog", side_effect=[True, False]) as prompt:
            self.assertEqual(hook.decision(event(command)), {})
            second = hook.decision(event(command))["hookSpecificOutput"]
        self.assertEqual(second["permissionDecision"], "deny")
        self.assertEqual(prompt.call_count, 2)
        self.assertIn("backend/app/notes.py", prompt.call_args.args[0])

    def test_headless_or_ci_cannot_approve(self):
        with patch.object(policy, "dialog") as prompt:
            self.assertFalse(policy.authorize(["problem"], "test", interactive=False))
            with patch.dict(os.environ, {"CI": "true"}):
                self.assertFalse(policy.authorize(["problem"], "test"))
                self.assertTrue(policy.authorize([], "test"))
        prompt.assert_not_called()

    def test_unavailable_or_unanswered_dialog_denies(self):
        with patch.object(policy, "dialog", side_effect=[OSError(), None]):
            self.assertFalse(policy.authorize(["problem"], "test"))
            self.assertFalse(policy.authorize(["problem"], "test"))

    def test_timeout_denies(self):
        with (
            patch.object(sys, "platform", "win32"),
            patch.object(policy.threading, "Thread") as thread,
        ):
            thread.return_value.is_alive.return_value = True
            self.assertFalse(policy.authorize(["problem"], "test"))
        thread.return_value.join.assert_called_once_with(timeout=90)

    def test_windows_only_explicit_yes_accepts_and_no_is_default(self):
        import ctypes

        with (
            patch.object(sys, "platform", "win32"),
            patch.object(ctypes, "windll", create=True) as dll,
        ):
            window = dll.user32.MessageBoxW
            window.side_effect = [6, 7, 0]
            self.assertTrue(policy.dialog("question"))
            self.assertFalse(policy.dialog("question"))
            self.assertFalse(policy.dialog("question"))
            self.assertEqual(window.call_args.args[-1] & 0x100, 0x100)


class PreToolUseTest(unittest.TestCase):
    def test_moving_or_copying_test_data_checks_both_paths(self):
        for operation in ("mv", "cp", "Move-Item", "Copy-Item"):
            for dest, blocked in (
                ("tests/data.csv", False),
                ("backend/app/data.csv", True),
                ("tests/../frontend/src/data.csv", True),
            ):
                with self.subTest(operation=operation, dest=dest):
                    command = f"{operation} frontend/tests/input.csv {dest}"
                    problems = hook.shell_problems(policy.ROOT, command)
                    self.assertEqual(bool(problems), blocked)
                    if blocked:
                        self.assertIn("frontend/tests/input.csv", problems[0])
                        self.assertIn("data.csv", problems[0])

    def test_patch_paths_multiple_files_and_normalized_traversal(self):
        command = (
            "*** Begin Patch\n"
            "*** Add File: ../tests/valid.test.ts\n+import 'vitest'\n"
            "*** Update File: ../tests/../src/store.ts\n@@\n+import 'vitest'\n"
            f"*** Add File: {policy.ROOT / 'backend/app/agent.py'}\n+def test_call(): pass\n"
            "*** End Patch"
        )
        problems = hook.patch_problems(policy.ROOT / "frontend/src", command)
        self.assertEqual(len(problems), 2)
        self.assertIn("frontend/src/store.ts", problems[0])
        self.assertIn("backend/app/agent.py", problems[1])

    def test_test_move_is_blocked_even_if_renamed(self):
        command = (
            "*** Begin Patch\n*** Update File: frontend/tests/dom.ts\n"
            "*** Move to: frontend/src/layout.ts\n*** End Patch"
        )
        self.assertEqual(len(hook.patch_problems(policy.ROOT, command)), 1)

    def test_removal_normal_write_and_read_only_shell_do_not_prompt(self):
        command = (
            "*** Begin Patch\n*** Delete File: backend/app/test_bad.py\n"
            "*** Update File: frontend/vite.config.ts\n@@\n-import 'vitest'\n"
            "+import {defineConfig} from 'vite'\n*** End Patch"
        )
        with patch.object(policy, "dialog") as prompt:
            self.assertEqual(hook.decision(event(command)), {})
            for shell in (
                "git diff -- frontend/src/a.test.ts",
                "Get-Content backend/tests/test_agent.py",
                "pnpm test tests/contracts.test.ts",
                "Set-Content tests/helper.py 'import pytest'",
                "mv scripts/smoke.py tests/integration/smoke.py",
            ):
                self.assertEqual(hook.decision(event(shell, "Bash")), {})
        prompt.assert_not_called()

    def test_common_direct_writes(self):
        for command in (
            "echo 'import pytest' > backend/app/example.py",
            "Set-Content -LiteralPath 'frontend/src/x.spec.ts' -Value x",
            r"Move-Item -LiteralPath backend\tests\helpers.py -Destination backend\app\helper.py",
            "cp frontend/tests/dom.ts frontend/src/dom.ts",
            "Path('backend/app/handler.py').write_text('import pytest')",
            "cat > frontend/src/x.ts <<'EOF'\nimport { it } from 'vitest'\nEOF",
        ):
            with self.subTest(command=command):
                self.assertTrue(hook.shell_problems(policy.ROOT, command))

    def test_hook_protocol_in_ci(self):
        for command, denied in (
            (json.dumps(event(PROPOSAL)), True),
            ("not json", True),
            (json.dumps(event(PROPOSAL.replace("backend/app/", "backend/tests/"))), False),
        ):
            with self.subTest(denied=denied):
                response = subprocess.run(
                    [sys.executable, "-X", "utf8", str(policy.ROOT / "scripts/codex_boundary.py")],
                    input=command,
                    capture_output=True,
                    encoding="utf-8",
                    cwd=policy.ROOT / "frontend",
                    env={**os.environ, "CI": "true"},
                    check=True,
                    timeout=10,
                )
                result = json.loads(response.stdout)
                if denied:
                    self.assertEqual(result["hookSpecificOutput"]["permissionDecision"], "deny")
                else:
                    self.assertEqual(result, {})
