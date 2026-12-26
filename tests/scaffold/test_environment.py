"""核对工具版本、镜像运行依赖和 Compose 配置，不连接 Docker 引擎。"""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from backend.app.core.profile import select_profile
from scripts import check_env
from tests.packaging.test_build import BASH, run_entrypoint


class EnvironmentTest(unittest.TestCase):
    def test_runtime_requirements_match_uv_lock(self):
        backend = Path(__file__).resolve().parents[2] / "backend"
        exported = subprocess.check_output(
            [
                "uv",
                "export",
                "--locked",
                "--no-dev",
                "--no-emit-project",
                "--no-hashes",
                "--no-annotate",
                "--no-header",
            ],
            cwd=backend,
            encoding="utf-8",
            timeout=30,
        )
        installed = (backend / "requirements.txt").read_text(encoding="utf-8")
        rows = [line for line in installed.splitlines() if line and not line.startswith("#")]
        self.assertEqual(
            rows,
            exported.splitlines(),
            "Docker 运行依赖与 uv.lock 不一致，请按 backend/AGENTS.md 重新导出 requirements.txt",
        )

    def run_checks(self, *args, python="3.13.4", missing="", environ=None, hooks=None, **overrides):
        versions = {
            "git": "git version 2.45.2.windows.1",
            "uv": "uv 0.11.25",
            "node": "v22.22.2",
            "pnpm": "11.28.5",
            "bash": "GNU bash, version 5.1.0(1)-release",
            "docker": "29.7.2 linux",
            "compose": "v2.24.0-desktop.1",
            **overrides,
        }
        git_meta = {"config": "", **(hooks or {})}
        hooks_dir = git_meta["config"] or ".git/hooks"
        git_meta.setdefault("rev-parse", f"{hooks_dir}/pre-commit")

        def execute(cmd, **kwargs):
            tool = Path(cmd[0]).stem
            if tool == "pnpm":
                self.assertEqual(kwargs["cwd"], check_env.ROOT / "frontend")
            if tool == "docker" and cmd[1] == "compose":
                tool = "compose"
            if tool == "git" and cmd[1] in git_meta:
                return subprocess.CompletedProcess(cmd, 0, stdout=git_meta[cmd[1]], stderr="")
            self.assertTrue("--version" in cmd or "version" in cmd)
            self.assertGreater(kwargs["timeout"], 0)
            text = versions[tool]
            if isinstance(text, Exception):
                raise text
            return subprocess.CompletedProcess(cmd, 0, stdout=text, stderr="")

        report = io.StringIO()
        with (
            patch.object(os, "environ", environ or {}),
            patch("platform.python_version", return_value=python),
            patch("shutil.which", side_effect=lambda name: None if name == missing else name),
            patch("subprocess.run", side_effect=execute),
            redirect_stdout(report),
        ):
            status = check_env.main(list(args))
        return status, report.getvalue()

    def test_preflight_identifies_worktree_instructions_and_registry(self):
        root = Path(__file__).resolve().parents[2]
        status, report = self.run_checks()
        self.assertEqual(status, 0)
        for path in (
            "AGENTS.md",
            "backend/AGENTS.md",
            "frontend/AGENTS.md",
            "backend/app/registry.py",
        ):
            self.assertTrue((root / path).is_file(), path)
            self.assertIn(path, report)
        self.assertIn("backend/app/registry.py", (root / "AGENTS.md").read_text(encoding="utf-8"))
        root_size = len((root / "AGENTS.md").read_bytes())
        for folder in ("backend", "frontend"):
            size = root_size + len((root / folder / "AGENTS.md").read_bytes())
            self.assertIn(f"根+{folder} {size} B", report)

    def test_preflight_validates_the_active_profile_without_showing_values_on_error(self):
        for profile in (None, "dev", "test", "prod"):
            env = {} if profile is None else {"SPRING_PROFILES_ACTIVE": profile}
            status, report = self.run_checks(environ=env)
            self.assertEqual(status, 0)
            self.assertIn(f"SPRING_PROFILES_ACTIVE={profile or 'dev'}", report)
        for env in (
            {"APP_ENV": "prod"},
            {"APP_ENV": "", "SPRING_PROFILES_ACTIVE": "test"},
            {"SPRING_PROFILES_ACTIVE": ""},
            {"SPRING_PROFILES_ACTIVE": "private-value"},
        ):
            with self.subTest(env=env):
                status, report = self.run_checks("--require-docker", environ=env)
                self.assertEqual(status, 1)
                self.assertIn("SPRING_PROFILES_ACTIVE", report)
                self.assertNotIn("private-value", report)

    def test_supported_versions_and_windows_git(self):
        for node in ("v22.22.2", "v24.15.0"):
            with self.subTest(node=node):
                status, report = self.run_checks("--require-docker", node=node)
                self.assertEqual(status, 0, report)
                for tool in ("Git", "uv", "Python", "Node.js", "pnpm", "Docker", "Compose"):
                    self.assertIn(tool, report)

    def test_pnpm_must_match_the_project_package_manager(self):
        status, report = self.run_checks(pnpm="10.30.3")
        self.assertEqual(status, 1)
        self.assertIn("[失败] pnpm", report)
        self.assertIn("frontend/package.json", report)

    def test_node_must_match_a_supported_stable_release(self):
        for node in ("v22.22.1", "v23.5.0", "v24.14.9", "v25.0.0", "v22.22.2-rc.1", "unknown"):
            with self.subTest(node=node):
                status, report = self.run_checks(node=node)
                self.assertEqual(status, 1, report)
                self.assertIn("[失败] Node.js", report)

    def test_collects_all_failures_without_echoing_command_output(self):
        status, report = self.run_checks(
            git="git version 2.35.9",
            missing="uv",
            python="3.14.0",
            pnpm=subprocess.TimeoutExpired("sensitive command", 10),
        )
        self.assertEqual(status, 1)
        for tool in ("Git", "uv", "Python", "pnpm"):
            self.assertIn("[失败] " + tool, report)
        self.assertNotIn("sensitive", report)
        self.assertIn("Compose", report)

    def test_uv_requires_a_recent_release(self):
        status, report = self.run_checks(uv="uv 0.10.9")
        self.assertEqual(status, 1)
        self.assertIn("[失败] uv", report)

    def test_hooks_hint_guides_until_the_clone_is_protected(self):
        status, report = self.run_checks(hooks={"config": ".githooks"})
        self.assertNotIn("Git 钩子", report)
        status, report = self.run_checks(hooks={"config": "hooks/shared"})
        self.assertIn("check_boundaries.py --staged", report)
        with tempfile.TemporaryDirectory() as tmp:
            hooks = {"rev-parse": str(Path(tmp) / "pre-commit")}
            (Path(tmp) / "pre-push.sample").touch()
            status, report = self.run_checks(hooks=hooks)
            self.assertEqual(status, 0)
            self.assertIn("core.hooksPath .githooks", report)
            for name in ("pre-push", "pre-commit", "commit-msg"):
                path = Path(tmp) / name
                path.touch()
                _, report = self.run_checks(hooks=hooks)
                self.assertIn("check_artifacts.py --push", report)
                self.assertNotIn("git config --local core.hooksPath", report)
                path.unlink()

    def test_nested_service_keeps_the_parent_hook_configuration(self):
        status, report = self.run_checks(
            hooks={"rev-parse": "../../.git/hooks/pre-commit\nmodules/example/\n"}
        )
        self.assertEqual(status, 0)
        self.assertIn("check_boundaries.py --staged", report)
        self.assertNotIn("git config --local core.hooksPath", report)

    def test_hooks_hint_checks_the_resolved_pre_commit_file(self):
        root = Path(__file__).resolve().parents[2]
        for path in ("other/.githooks", "not.githooks", str(root.parent / ".githooks")):
            with self.subTest(path=path):
                status, report = self.run_checks(hooks={"config": path})
                self.assertEqual(status, 0)
                self.assertIn("check_boundaries.py --staged", report)
        for path in ("./.githooks/", str(root / ".githooks")):
            with self.subTest(path=path):
                _, report = self.run_checks(hooks={"config": path})
                self.assertNotIn("Git 钩子", report)
        _, report = self.run_checks(
            hooks={"config": ".githooks", "rev-parse": "other/.githooks/pre-commit"}
        )
        self.assertIn("Git 钩子", report)
        with patch.object(Path, "is_file", return_value=False):
            status, report = self.run_checks(hooks={"config": ".githooks"})
            self.assertEqual(status, 0)
            self.assertIn("缺少 .githooks/pre-commit", report)
        with patch("os.access", return_value=False):
            _, report = self.run_checks(hooks={"config": ".githooks"})
            self.assertIn("不可执行", report)

    @unittest.skipIf(os.name == "nt", "Windows 入口测试单独查找 Git Bash")
    def test_entrypoint_bash_requirement_is_advisory(self):
        for change in (
            {"missing": "bash"},
            {"bash": "GNU bash, version 3.2.57(1)-release"},
            {"bash": "5.0.18"},
        ):
            with self.subTest(change=change):
                status, report = self.run_checks("--require-docker", **change)
                self.assertEqual(status, 0)
                self.assertIn("[可选] Bash", report)
                self.assertIn("5.1", report)
        status, report = self.run_checks()
        self.assertEqual(status, 0)
        self.assertIn("[通过] Bash 5.1.0", report)

    def test_container_requirements_are_optional_for_local_development(self):
        for change in (
            {"missing": "docker"},
            {"docker": "1.11.1 linux"},
            {"docker": "29.0.0 windows"},
            {"docker": subprocess.TimeoutExpired("docker", 10)},
            {"compose": "v2.23.9"},
        ):
            with self.subTest(change=change):
                status, report = self.run_checks(**change)
                self.assertEqual(status, 0)
                self.assertIn("[可选]", report)
                status, report = self.run_checks("--require-docker", **change)
                self.assertEqual(status, 1)
                self.assertIn("[失败]", report)


class ComposeProfileTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            output = check_env.version(("docker", "compose", "version", "--short"))
            release = check_env.numbers(output)
        except ValueError as exc:
            raise unittest.SkipTest(f"Docker Compose 不可用，{exc}") from exc
        if release < check_env.MIN_COMPOSE:
            raise unittest.SkipTest("解析 env_file 需要 Docker Compose 2.24.0 及以上")

    def setUp(self):
        self.template = (Path(__file__).resolve().parents[2] / "compose.yaml").read_bytes()
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("COMPOSE_", "AGENT_", "MODEL_", "AZURE_OPENAI_"))
            and k not in {"APP_ENV", "SPRING_PROFILES_ACTIVE"}
        }
        self.command = [
            "docker",
            "compose",
            "-p",
            "profile-check",
            "-f",
            "-",
            "config",
            "--format",
            "json",
        ]

    def service(self, tmp, case):
        config = subprocess.check_output(
            self.command, cwd=tmp, input=self.template, env={**self.env, **case}, timeout=10
        )
        return json.loads(config)["services"]["agent"]

    def test_application_log_volume_follows_profile(self):
        with tempfile.TemporaryDirectory() as tmp:
            for profile in ("dev", "test", "prod"):
                env = {} if profile == "dev" else {"SPRING_PROFILES_ACTIVE": profile}
                volumes = self.service(tmp, env)["volumes"]
                [logs] = [v for v in volumes if v["target"] == "/opt/logs"]
                self.assertEqual(logs["type"], "bind")
                expected = Path(tmp).resolve() / "backend/logs/app" / profile
                self.assertEqual(Path(logs["source"]).resolve(), expected)

    def test_env_file_token_sources(self):
        host = {"AGENT_API_KEY": "host-only"}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "backend/app/config/dev.env"
            path.parent.mkdir(parents=True)
            for statement, expected in (
                ("AGENT_API_KEY=", ""),
                ("AGENT_API_KEY", "host-only"),
                ("AGENT_API_KEY=${AGENT_API_KEY}", "host-only"),
            ):
                with self.subTest(statement=statement):
                    path.write_text(statement + "\n", encoding="utf-8")
                    actual = self.service(tmp, host)["environment"]
                    self.assertEqual(actual["AGENT_API_KEY"], expected)

    def test_service_uses_selected_file_and_keeps_host_credentials_out(self):
        host = {
            "SPRING_PROFILES_ACTIVE": "test",
            "AGENT_HTTP_PORT": "18778",
            "MODEL_PROVIDER": "azure",
            "AGENT_API_KEY": "host-only",
        }
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp) / "backend/app/config"
            folder.mkdir(parents=True)
            (folder / "dev.env").write_text("AGENT_API_KEY=wrong-profile\n", encoding="utf-8")
            service = self.service(tmp, host)
            self.assertNotIn("AGENT_API_KEY", service["environment"])
            self.assertNotIn("MODEL_PROVIDER", service["environment"])
            self.assertNotIn("AGENT_HOST", service["environment"])
            self.assertNotIn("AGENT_PORT", service["environment"])
            self.assertEqual(str(service["ports"][0]["published"]), "18778")
            self.assertEqual(service["ports"][0]["target"], 80)
            (folder / "test.env").write_text(
                "MODEL_PROVIDER=local\nAGENT_API_KEY=file-only\nAGENT_PORT=7778\n",
                encoding="utf-8",
            )
            configured = self.service(tmp, host)["environment"]
            self.assertEqual(configured["MODEL_PROVIDER"], "local")
            self.assertEqual(configured["AGENT_API_KEY"], "file-only")
            self.assertEqual(configured["AGENT_PORT"], "7778")
            if not BASH:
                self.skipTest("验证容器入口的最终监听地址需要 Bash")
            result = run_entrypoint(configured)
            self.assertEqual(result.returncode, 23, result.stderr)
            host, port = result.stdout.strip().split(":")
            actual = {"AGENT_HOST": host, "AGENT_PORT": port}
            self.assertEqual(actual["AGENT_HOST"], "127.0.0.1")
            self.assertEqual(actual["AGENT_PORT"], "7777")

    def test_rejects_legacy_selector_from_host_or_environment_file(self):
        for case, source in (
            ({}, None),
            ({"SPRING_PROFILES_ACTIVE": "test"}, None),
            ({"APP_ENV": "prod"}, None),
            ({"APP_ENV": "", "SPRING_PROFILES_ACTIVE": "dev"}, None),
            ({}, ".env"),
            ({}, "backend/app/config/dev.env"),
        ):
            with self.subTest(case=case, source=source), tempfile.TemporaryDirectory() as tmp:
                if source:
                    file = Path(tmp) / source
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_text("APP_ENV=prod\n", encoding="utf-8")
                actual = self.service(tmp, case)["environment"]
                profile = case.get("SPRING_PROFILES_ACTIVE", "dev")
                self.assertEqual(actual["SPRING_PROFILES_ACTIVE"], profile)
                effective = {key: value for key, value in actual.items() if value is not None}
                if source != "backend/app/config/dev.env":
                    self.assertNotIn("APP_ENV", effective)
                if "APP_ENV" in case or source:
                    with self.assertRaisesRegex(ValueError, "APP_ENV.*SPRING_PROFILES_ACTIVE"):
                        select_profile(effective)
                else:
                    self.assertEqual(select_profile(effective), profile)
