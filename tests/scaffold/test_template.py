import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path
from threading import Timer
from unittest.mock import patch

from scripts.new_service import ROOT, create_service, sources

RESOURCES = (
    "backend/app/resources/knowledge.json",
    "backend/app/resources/tags.yaml",
    "backend/app/resources/knowledge/labels.yml",
    "backend/app/resources/knowledge/zh/terms.json",
    "backend/app/resources/__init__.py",
    "backend/app/agents/dist/__init__.py",
    "backend/app/agents/dist/agent.py",
    "backend/app/agents/dist/prompt.md",
    "backend/app/teams/group/prompt.md",
    "backend/app/skills/read-only/SKILL.md",
    "frontend/src/features/custom.feature.tsx",
    "frontend/src/features/dist/index.tsx",
    "frontend/src/features/secrets_review/index.tsx",
    "frontend/src/features/secret_review.feature.tsx",
    "frontend/src/features/secrets_review/contract.ts",
    "frontend/src/features/contract_review/labels.json",
    "frontend/src/features/contract_review/contract.svg",
    "frontend/src/features/contract_review/assets/cover.png",
    "frontend/src/assets/font.woff2",
    "frontend/public/assets/brand.svg",
    "frontend/public/favicon.ico",
    *(
        f"frontend/{directory}/icons/sample.{extension}"
        for directory in ("src", "public")
        for extension in (
            "json",
            "svg",
            "png",
            "jpg",
            "jpeg",
            "gif",
            "webp",
            "avif",
            "ico",
            "woff",
            "woff2",
            "ttf",
            "otf",
        )
    ),
)

PROJECT_SKILLS = ("agno-architecture", "agno-entry-development", "agno-frontend-design")
DEVELOPMENT_SKILLS = (
    ".agents/skills/authoring/SKILL.md",
    ".agents/skills/authoring/agents/openai.yaml",
    ".agents/skills/authoring/references/layout.md",
    ".agents/skills/authoring/assets/icon.svg",
)

TEST_DATA = (
    "tests/evals/secret_review.jsonl",
    "backend/tests/data/catalog.json",
    "backend/tests/fixtures/rules.yaml",
    "frontend/tests/browser.json",
    "frontend/tests/fixtures/errors.yml",
    "tests/integration/data/events.jsonl",
    "tests/evals/entry.jsonl",
    "tests/integration/fixtures/rows.csv",
    "tests/packaging/data/expected.txt",
)

PRIVATE_RESOURCES = (
    ".agents/skills/authoring/references/credentials.md",
    "backend/app/resources/knowledge/credentials.json",
    "backend/app/resources/secrets/token.yaml",
    "backend/app/resources/secret.backup/values.json",
    "frontend/credentials.json",
    "frontend/src/features/review/credentials.json",
    "frontend/src/features/secret.feature.tsx",
    "frontend/src/features/credentials.feature.tsx",
    "tests/evals/secrets.jsonl",
    "frontend/src/features/secrets/index.tsx",
    "frontend/src/features/secrets/contract.ts",
    "frontend/src/features/secrets/style.css",
    "frontend/src/features/secrets/private.json",
    "frontend/src/features/secrets/client.env.ts",
    "frontend/src/features/review/secrets/values.json",
    "frontend/public/secrets/private.json",
    "frontend/public/credentials.old/values.json",
    "backend/tests/data/secret.yaml",
    "frontend/tests/fixtures/secrets/values.json",
    "tests/integration/credentials.backup/values.json",
)

LOCAL_ONLY = (
    *PRIVATE_RESOURCES,
    ".agents/config.toml",
    ".agents/skills/authoring.zip",
    ".agents/skills/authoring/draft.md",
    ".agents/skills/authoring/agents/private.yaml",
    ".agents/skills/authoring/scripts/helper.py",
    ".agents/skills/authoring/references/.notes.md",
    ".agents/skills/authoring/references/private.local.md",
    "documents/archive/notes.md",
    "documents/archive/drafts/outline.txt",
    ".codex/config.toml",
    ".codex/local/state.json",
    ".githooks/post-commit",
    "services/agent-sample-service/backend/app/application.py",
    "services/agent-data-review-service/.github/workflows/boundaries.yml",
    "services/tmp-export/agent-data-review-service/README.md",
    "cache/download.bin",
    "build/output.bin",
    "dist/release.sha256",
    "logs/server.txt",
    "backend/logs/app/agent-sample-service/2026-03-01-0.log",
    "backend/app/resources/2026-03-01-1.log.json",
    "frontend/public/events.LOG",
    "pids/server.pid",
    "output/result.json",
    "coverage/index.html",
    "backend/build/lib/app.py",
    "backend/dist/package.whl",
    "backend/htmlcov/index.html",
    "backend/logs/traces/dev.db",
    "backend/logs/traces/test.db",
    "backend/logs/traces/test.db-shm",
    "backend/logs/traces/test.db-journal",
    "backend/logs/traces/test.db-wal",
    "backend/logs/traces/prod.db-shm",
    "backend/logs/traces/dev-content.db",
    "backend/logs/traces/test-content.db",
    "backend/logs/traces/test-content.db-wal",
    "backend/logs/traces/prod-content.db-shm",
    "backend/app/config/dev.openai.local.yml",
    "backend/app/config/test.openai.local.yml",
    "backend/app/config/prod.openai.local.yml",
    "backend/app/resources/.private.json",
    "backend/app/resources/.cache/data.yaml",
    "backend/app/resources/knowledge/rules.local.yml",
    "backend/app/resources/application.env.yml",
    "backend/app/resources/status_check/rules.environment.json",
    "backend/app/resources/status_check/debug.envrc.json",
    "backend/app/resources/status_check/backup.ENV.json",
    "backend/app/resources/build.tar.verification.json",
    "backend/app/.codex/helper.py",
    "backend/app/agents/.venv/lib/helper.py",
    "backend/app/agents/.cache/prompt.md",
    "backend/app/skills/read-only/scripts/helper.py",
    "backend/app/skills/read-only/draft.md",
    "frontend/src/features/review/node_modules/pkg/index.ts",
    "frontend/src/features/review/.vscode/settings.json",
    "frontend/src/features/review/labels.local.json",
    "frontend/public/local.sqlite.json",
    "tests/integration/data/session.envrc.json",
    "backend/tests/data/previous.db-backup.json",
    "frontend/tests/fixtures/.cache/labels.json",
    "frontend/tests/fixtures/mapping.local.json",
    "frontend/dist/index.html",
    "frontend/coverage/index.html",
)


def copy_template(tmp: str, *, source_root: Path = ROOT, exclude=()) -> Path:
    root = Path(tmp).resolve()
    for source in sources(source_root):
        copy = root / source.relative_to(source_root)
        if copy.relative_to(root).as_posix() in exclude:
            continue
        copy.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(source, copy)
    return root


class TemplateTest(unittest.TestCase):
    def test_documented_zip_matches_project_folder_and_readme(self):
        manual = (ROOT / "documents/Agent开发操作手册.md").read_text(encoding="utf-8")
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        command = re.findall(
            r"^git archive --format=zip --prefix=([\w-]+)/ -o dist/([\w-]+\.zip) HEAD$",
            manual,
            re.MULTILINE,
        )
        self.assertEqual(len(command), 1)
        folder, archive = command[0]
        self.assertIn(f"`dist/{archive}`", readme)
        self.assertIn(f"`{folder}/`", readme)
        self.assertIn(f"\n{folder}/\n", readme)

    def test_bad_slug(self):
        for value in ("", "Team", "../outside", "a--b", "x" * 41):
            with self.subTest(value=value), self.assertRaises(ValueError):
                create_service(value)

    def test_service_setup_survives_edited_heading_and_folding(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = copy_template(tmp)
            (root / "README.md").write_text(
                "# 示例服务\n\n### 获取项目\n\n"
                "<!-- service-source:start -->\n"
                "git clone https://github.com/zhouyuanxinand/agnoTemp.git\n"
                "<!-- service-source:end -->\n\n团队建库说明\n",
                encoding="utf-8",
            )
            for slug in ("alpha", "beta"):
                root = create_service(slug, root)
                result = (root / "README.md").read_text(encoding="utf-8")
                self.assertIn("### 获取项目", result)
                self.assertIn("团队建库说明", result)
                self.assertIn(f"dist/agent-{slug}-service.zip", result)
                self.assertNotIn("zhouyuanxinand/agnoTemp", result)
                self.assertEqual(result.count("<!-- service-source:start -->"), 1)
                self.assertEqual(result.count("<!-- service-source:end -->"), 1)
                if slug == "beta":
                    self.assertNotIn("agent-alpha-service", result)

    def test_service_guides_match_its_own_archive_and_repository(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = copy_template(tmp)
            for slug in ("data-review", "support"):
                service = create_service(slug, root)
                name = f"agent-{slug}-service"
                for doc in (
                    "README.md",
                    "README.en.md",
                    "documents/Agent开发操作手册.md",
                    "documents/Docker打包准则.md",
                ):
                    text = (service / doc).read_text(encoding="utf-8")
                    with self.subTest(service=name, doc=doc):
                        self.assertNotIn("zhouyuanxinand/agnoTemp", text)
                        self.assertNotIn("agno-starter.tar", text)
                        self.assertNotIn("agno-starter:latest", text)
                        self.assertIn(f"dist/{name}.tar", text)
                        if doc.startswith("documents/"):
                            self.assertIn(f"{name}:latest", text)
                readme = (service / "README.md").read_text(encoding="utf-8")
                self.assertIn(f"# {name}\n", readme)
                self.assertIn(f"\n{name}/\n", readme)
                self.assertIn(f"`services/{name}/`", readme)
                self.assertIn(f"`dist/{name}.zip`", readme)
                self.assertIn(f"`{name}/`", readme)
                self.assertIn("documents/Agent开发操作手册.md#独立服务初始化", readme)
                self.assertIn("git init -b main", readme)
                self.assertIn(
                    "git update-index --chmod=+x .githooks/pre-commit build_.sh deploy/entrypoint.sh",
                    readme,
                )
                self.assertFalse((service / ".git").exists())
                guide = (service / "documents/Agent开发操作手册.md").read_text(encoding="utf-8")
                self.assertIn("## 独立服务初始化", guide)
                self.assertIn("git remote add origin", guide)
                self.assertIn(
                    f"git archive --format=zip --prefix={name}/ -o dist/{name}.zip HEAD",
                    guide,
                )
                self.assertNotIn('id="zhonghang-starter"', guide)
                self.assertFalse((service / "examples").exists())
                root = service

    def test_service_identity_is_independent_of_the_template_package_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = copy_template(tmp)
            project = root / "backend/pyproject.toml"
            original = tomllib.loads(project.read_text(encoding="utf-8"))["project"]["name"]
            for path, replacement in (
                (project, "name='Custom_Python.Package'"),
                (root / "backend/uv.lock", 'name = "custom-python-package"'),
            ):
                text = path.read_text(encoding="utf-8").replace(f'name = "{original}"', replacement)
                path.write_text(text, encoding="utf-8")

            service = create_service("claims", root)
            self.assertIn(
                'id="agent-claims-service"',
                (service / "backend/app/application.py").read_text(encoding="utf-8"),
            )
            build = (service / "build_.sh").read_text(encoding="utf-8")
            self.assertIn("image=agent-claims-service:latest", build)
            self.assertIn("archive=agent-claims-service.tar", build)
            guide = (service / "documents/Docker打包准则.md").read_text(encoding="utf-8")
            self.assertIn("dist/agent-claims-service.tar", guide)
            self.assertIn("agent-claims-service:latest", guide)
            metadata = tomllib.loads(
                (service / "backend/pyproject.toml").read_text(encoding="utf-8")
            )
            self.assertEqual(metadata["project"]["name"], "agent-claims-service")
            lock = tomllib.loads((service / "backend/uv.lock").read_text(encoding="utf-8"))
            projects = [p["name"] for p in lock["package"] if p["source"].get("virtual") == "."]
            self.assertEqual(projects, ["agent-claims-service"])

    def test_second_copy_only_renames_service_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            seed = create_service("base", copy_template(tmp))
            application = seed / "backend/app/application.py"
            source = application.read_text(encoding="utf-8")
            source = source.replace('            id="agent-base-service",\n', "")
            source = source.replace(
                "            agents=[",
                '            id="custom-os",\n            agents=[',
            )
            application.write_text(source + '\n# Other(id="custom-os")\n', encoding="utf-8")
            package_path = seed / "frontend/package.json"
            package = json.loads(package_path.read_text(encoding="utf-8"))
            package["author"] = {"name": package["name"]}
            package_path.write_text(json.dumps(package, separators=(",", ":")), encoding="utf-8")

            service = create_service("support", seed)
            app = (service / "backend/app/application.py").read_text(encoding="utf-8")
            self.assertIn('id="agent-support-service"', app)
            self.assertIn('# Other(id="custom-os")', app)
            data = json.loads((service / "frontend/package.json").read_text(encoding="utf-8"))
            self.assertEqual(data["name"], "agent-support-service-ui")
            self.assertEqual(data["author"]["name"], "agent-base-service-ui")
            self.assertEqual(
                (service / "frontend/pnpm-lock.yaml").read_bytes(),
                (seed / "frontend/pnpm-lock.yaml").read_bytes(),
            )

    def test_archive_and_tag_follow_the_actual_build_declarations(self):
        with tempfile.TemporaryDirectory() as tmp:
            seed = create_service("base", copy_template(tmp))
            for path in (
                seed / "build_.sh",
                *seed.glob("*.md"),
                *seed.glob("documents/*.md"),
            ):
                text = path.read_text(encoding="utf-8")
                text = text.replace("agent-base-service:latest", "ops-image:latest")
                text = text.replace("agent-base-service.tar", "internal-bundle.tar")
                path.write_text(text, encoding="utf-8")
            service = create_service("claims", seed)
            build = (service / "build_.sh").read_text(encoding="utf-8")
            self.assertIn("image=agent-claims-service:latest", build)
            self.assertIn("archive=agent-claims-service.tar", build)
            guide = (service / "documents/Docker打包准则.md").read_text(encoding="utf-8")
            self.assertIn("dist/agent-claims-service.tar.sha256", guide)
            self.assertIn("agent-claims-service:latest", guide)
            self.assertNotIn("internal-bundle.tar", guide)
            self.assertNotIn("ops-image:latest", guide)

    def test_boundary_declined_before_writing_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            with (
                patch("scripts.new_service.sources", return_value=[]),
                patch(
                    "scripts.new_service.check_boundaries.scan",
                    return_value=["violation"],
                ),
                patch(
                    "scripts.new_service.check_boundaries.authorize", return_value=False
                ) as prompt,
                self.assertRaisesRegex(ValueError, "未创建服务"),
            ):
                create_service("review", root)
            prompt.assert_called_once_with(["violation"], "生成 services/agent-review-service/")
            self.assertEqual(list(root.iterdir()), [])

    @unittest.skipUnless(shutil.which("git"), "需要 Git 检查忽略规则")
    def test_git_ignores_local_files_but_keeps_team_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copy(ROOT / ".gitignore", root)
            subprocess.run(["git", "init", "--quiet"], cwd=root, check=True, timeout=10)
            paths = [
                *LOCAL_ONLY,
                *RESOURCES,
                *TEST_DATA,
                *DEVELOPMENT_SKILLS,
                ".codex/hooks.json",
                ".githooks/pre-commit",
                ".githooks/pre-push",
                "backend/tests/.coveragerc",
                "backend/app/config/dev.env.example",
                "backend/app/config/test.env.example",
                "backend/app/config/prod.env.example",
                "backend/app/config/openai.example.yml",
                "frontend/.env.example",
                "documents/README.md",
                "backend/app/agents/runner.py",
                "backend/app/cache/client.py",
                "frontend/src/cache/model.ts",
                "backend/app/target/resolver.py",
                "backend/app/wandb/client.py",
                "frontend/src/output_lora/view.ts",
                "frontend/src/unsloth_compiled_cache/info.ts",
            ]
            for name in (
                "output",
                "logs",
                "pids",
                "build",
                "dist",
                "coverage",
                "htmlcov",
            ):
                paths.extend(
                    (
                        f"backend/app/agents/{name}/agent.py",
                        f"backend/app/agents/{name}/rules.py",
                        f"frontend/src/features/{name}/index.tsx",
                        f"frontend/src/features/{name}/contract.ts",
                    )
                )
            # 只验证项目的规则，避免开发机的全局忽略清单影响结果。
            result = subprocess.run(
                [
                    "git",
                    "-c",
                    "core.excludesFile=",
                    "-c",
                    "core.ignorecase=false",
                    "check-ignore",
                    "--no-index",
                    "--",
                    *paths,
                ],
                cwd=root,
                capture_output=True,
                text=True,
                check=True,
                timeout=10,
            )
            self.assertCountEqual(result.stdout.splitlines(), LOCAL_ONLY)

    @unittest.skipUnless(shutil.which("git"), "需要 Git 检查源码归档")
    def test_zip_preserves_resources_and_fixture_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def git(*args):
                return subprocess.check_output(
                    [
                        "git",
                        "-c",
                        "core.excludesFile=",
                        "-c",
                        "core.autocrlf=true",
                        *args,
                    ],
                    cwd=root,
                    timeout=10,
                )

            git("init", "--quiet")
            shutil.copy(ROOT / ".gitattributes", root)
            private = root / "backend/app/config/dev.openai.local.yml"
            private.parent.mkdir(parents=True, exist_ok=True)
            private.write_bytes(b"api_key: synthetic-only\n")
            example = private.with_name("openai.example.yml")
            shutil.copy(ROOT / "backend/app/config/openai.example.yml", example)
            for name in PRIVATE_RESOURCES:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"")
            # 先在临时索引登记合成文件，让归档排除规则独立于 .gitignore 接受验证。
            logs = root / "backend/logs/app/agent-sample-service/2026-03-01-0.log"
            logs.parent.mkdir(parents=True)
            logs.write_bytes(b"{}\n")
            store = root / "backend/logs/traces/dev.db-wal"
            store.parent.mkdir()
            store.touch()
            protected = [p.relative_to(root).as_posix() for p in (private, logs, store)]
            protected.extend(PRIVATE_RESOURCES)
            git("add", "--", *protected)
            for name in protected:
                self.assertIn(b"export-ignore: set", git("check-attr", "export-ignore", "--", name))
            shutil.copy(ROOT / ".gitignore", root)
            for name in (*RESOURCES, *TEST_DATA, *DEVELOPMENT_SKILLS):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                if path.suffix in {".jsonl", ".csv", ".txt"}:
                    path.write_bytes(b"{}\r\n{}\n")
                else:
                    path.write_bytes(b"first\nsecond\n")
            (root / ".agents/skills/authoring.zip").write_bytes(b"local")
            git("add", "--", ".")
            git("diff", "--cached", "--check")
            tree = git("write-tree").decode().strip()
            with zipfile.ZipFile(io.BytesIO(git("archive", "--format=zip", tree))) as archive:
                for name in protected:
                    self.assertNotIn(name, archive.namelist())
                self.assertIn(b'api_key: ""', archive.read(example.relative_to(root).as_posix()))
                self.assertNotIn(".agents/skills/authoring.zip", archive.namelist())
                for name in (*RESOURCES, *TEST_DATA, *DEVELOPMENT_SKILLS):
                    with self.subTest(path=name):
                        self.assertEqual(archive.read(name), (root / name).read_bytes())

    def test_private_artifacts_blocked_in_index_and_outgoing_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "scripts").mkdir()
            for name in (".gitattributes", ".gitignore", "scripts/check_artifacts.py"):
                shutil.copy(ROOT / name, root / name)

            def git(*args):
                return (
                    subprocess.check_output(
                        [
                            "git",
                            "-c",
                            "user.name=Local",
                            "-c",
                            "user.email=local@example.invalid",
                            "-c",
                            "commit.gpgsign=false",
                            *args,
                        ],
                        cwd=root,
                        timeout=10,
                    )
                    .decode()
                    .strip()
                )

            def check(*args, updates=""):
                return subprocess.run(
                    [sys.executable, "-X", "utf8", "scripts/check_artifacts.py", *args],
                    cwd=root,
                    input=updates,
                    capture_output=True,
                    encoding="utf-8",
                    timeout=10,
                )

            git("init", "--quiet")
            git("add", ".")
            git("commit", "-qm", "base")
            # 新分支只上传目标仓库还没有的提交。历史上示例配置的位置可能已经变动。
            template = "previous/app/config/dev.env.example"
            example = root / template
            example.parent.mkdir(parents=True)
            example.write_bytes(b"AGENT_API_KEY=\n")
            git("add", "-f", "--", template)
            git("commit", "-qm", "published template")
            git("rm", "-q", "--", template)
            git("commit", "-qm", "moved template")
            base = git("rev-parse", "HEAD")
            git("update-ref", "refs/remotes/origin/main", base)
            new_branch = f"HEAD {base} refs/heads/new {'0' * len(base)}\n"
            self.assertEqual(check("--push", "origin", updates=new_branch).returncode, 0)
            self.assertEqual(check("--push", "other", updates=new_branch).returncode, 1)
            private = ("backend/logs/app/starter/2026-03-01-0.log", *PRIVATE_RESOURCES)
            for name in private:
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"synthetic-only")
            git("add", "--force", "--", *private)
            for args in (("--staged",), ()):
                denied = check(*args)
                self.assertEqual(denied.returncode, 1, denied.stderr)
                for name in private:
                    self.assertIn(name, denied.stderr)
                self.assertNotIn("synthetic-only", denied.stderr)
            git("commit", "-qm", "local")
            git("rm", "-q", "--", *private)
            self.assertEqual(check("--staged").returncode, 0)
            git("commit", "-qm", "removed")
            head = git("rev-parse", "HEAD")
            self.assertEqual(check().returncode, 0)
            result = check("--push", "origin", updates=new_branch.replace(base, head))
            self.assertEqual(result.returncode, 1, result.stderr)
            for name in private:
                self.assertIn(name, result.stderr)
            self.assertNotIn(template, result.stderr)
            for previous in (base, "0" * len(base)):
                result = check(
                    "--push", updates=f"refs/heads/main {head} refs/heads/main {previous}\n"
                )
                self.assertEqual(result.returncode, 1, result.stderr)
                for name in private:
                    self.assertIn(name, result.stderr)
            self.assertEqual(
                check("--push", updates=f"HEAD {base} refs/heads/main {base}\n").returncode, 0
            )

    def test_docker_context_keeps_business_files_only(self):
        docker = shutil.which("docker")
        if not docker:
            self.skipTest("需要 Docker 和 BuildKit")
        try:
            engine = subprocess.run(
                [docker, "version", "--format", "{{.Server.Os}}"],
                capture_output=True,
                check=False,
                timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired):
            self.skipTest("无法连接 Docker 引擎")
        if engine.returncode or engine.stdout.strip() != b"linux":
            self.skipTest("需要可用的 Linux 容器引擎")
        # 只发送合成文件和真实忽略规则。直接核对 BuildKit 收到的文件，不发布镜像。
        with tempfile.TemporaryDirectory() as tmp:
            context = Path(tmp) / "context"
            context.mkdir()
            shutil.copy(ROOT / ".dockerignore", context)
            runtime = (*RESOURCES, "backend/pyproject.toml")
            for name in (*runtime, *TEST_DATA, *DEVELOPMENT_SKILLS, *LOCAL_ONLY):
                path = context / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"{}")
            result = subprocess.run(
                [
                    docker,
                    "build",
                    "-f",
                    "-",
                    "--output",
                    "type=local,dest=out",
                    "context",
                ],
                input=b"FROM scratch\nCOPY . /\n",
                cwd=tmp,
                capture_output=True,
                check=False,
                timeout=60,
            )
            self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
            out = Path(tmp) / "out"
            files = [p.relative_to(out).as_posix() for p in out.rglob("*") if p.is_file()]
            self.assertCountEqual(files, runtime)

    def test_development_skill_metadata(self):
        for skill in PROJECT_SKILLS:
            folder = ROOT / ".agents/skills" / skill
            instructions = (folder / "SKILL.md").read_text(encoding="utf-8")
            self.assertTrue(instructions.startswith("---\n"), skill)
            header, end, _ = instructions[4:].partition("\n---\n")
            self.assertTrue(end, skill)
            self.assertIn(f"name: {skill}", header.splitlines())
            self.assertRegex(header, r"(?m)^description:[ \t]+\S", skill)
            metadata = (folder / "agents/openai.yaml").read_text(encoding="utf-8")
            self.assertRegex(metadata, r"(?m)^interface:\s*$", skill)
            self.assertRegex(metadata, r"(?m)^ +display_name:[ \t]+\S", skill)
            self.assertRegex(metadata, r"(?m)^ +short_description:[ \t]+\S", skill)
            self.assertIn(f"${skill}", metadata)
            self.assertRegex(metadata, rf"(?m)^ +default_prompt:.*\${skill}\b", skill)
            # 仓库技能不限制客户端。无效的 products 枚举会使 Codex 忽略整份元数据。
            self.assertNotRegex(metadata, r"(?m)^\s*products\s*:", skill)
            self.assertNotRegex(metadata, r"allow_implicit_invocation:\s*false\b", skill)

    def test_codex_skill_discovery(self):
        """本机可选检查。只查技能列表，不启动对话或提交模型请求。"""
        codex = shutil.which("codex")
        if not codex or not (ROOT / ".git").exists():
            self.skipTest("需要 Codex CLI 和已初始化的 Git 工作区")
        client = {"name": "skill_check", "version": "1"}
        query = {"cwds": [str(ROOT)], "forceReload": True}
        with subprocess.Popen(
            [codex, "app-server"],
            cwd=ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            encoding="utf-8",
        ) as server:
            timeout = Timer(30, server.kill)
            timeout.start()
            try:
                for message in (
                    {"id": 1, "method": "initialize", "params": {"clientInfo": client}},
                    {"method": "initialized"},
                    {"id": 2, "method": "skills/list", "params": query},
                ):
                    print(json.dumps(message), file=server.stdin, flush=True)
                for line in server.stdout:
                    reply = json.loads(line)
                    if reply.get("id") == 2:
                        break
                else:
                    self.fail("Codex 未返回 skills/list，请核对 CLI 版本和工作区")
            finally:
                server.stdin.close()
                server.wait()
                timeout.cancel()

        self.assertNotIn("error", reply, "Codex 拒绝了 skills/list 请求，请核对 CLI 版本")
        [listing] = reply["result"]["data"]
        local = {Path(s["path"]).resolve(): s for s in listing["skills"] if s["scope"] == "repo"}
        for name in PROJECT_SKILLS:
            skill = local.get((ROOT / ".agents/skills" / name / "SKILL.md").resolve())
            self.assertTrue(skill and skill["enabled"] and skill["name"] == name, name)
            interface = skill.get("interface") or {}
            self.assertRegex(interface.get("displayName") or "", r"[\u4e00-\u9fff]", name)
            self.assertIn(f"${name}", interface.get("defaultPrompt") or "")

    def test_standalone_copy_omits_local_data_and_rejects_overwrite(self):
        def inventory(folder):
            return {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()}

        with tempfile.TemporaryDirectory() as tmp:
            root = copy_template(tmp)
            # 先记录干净副本。生成后必须恰好增加合成的交付资源，不能带入本机文件。
            expected = inventory(root)
            private = [
                *LOCAL_ONLY,
                "backend/app/config/dev.env",
                "backend/.venv/ignore.py",
                "frontend/.env.local",
                "frontend/node_modules/package/index.ts",
                "frontend/dist/index.js",
                "deploy/private.key",
                "backend/app/resources/raw.txt",
                "services/unrelated/README.md",
            ]
            delivered = (*RESOURCES, *TEST_DATA, *DEVELOPMENT_SKILLS)
            for name in (*private, *delivered):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"{}" if name in delivered else b"local")
            service = create_service("data-check", root)
            self.assertSetEqual(inventory(service), expected | set(delivered))
            self.assertFalse(list((service / ".agents/skills").rglob("*.zip")))
            for skill in PROJECT_SKILLS:
                folder = Path(".agents/skills") / skill
                for file in ("SKILL.md", "agents/openai.yaml"):
                    name = folder / file
                    self.assertEqual(
                        (service / name).read_bytes(), (ROOT / name).read_bytes(), name
                    )
            self.assertFalse((service / "documents/archive").exists())
            for name in private:
                self.assertFalse((service / name).exists(), name)
            for name in delivered:
                self.assertEqual((service / name).read_bytes(), (root / name).read_bytes(), name)
            # 初始副本与生成器共用来源筛选，关键入口须独立核对。
            for name in (
                "backend/app/main.py",
                "backend/app/registry.py",
                "frontend/index.html",
                "frontend/src/main.tsx",
                "frontend/src/pages/Workbench.tsx",
                "Dockerfile",
                "compose.yaml",
                "deploy/entrypoint.sh",
                "deploy/nginx.conf",
                "scripts/new_service.py",
                "scripts/check_boundaries.py",
                "scripts/check_artifacts.py",
                ".codex/hooks.json",
                ".githooks/pre-commit",
                ".githooks/pre-push",
                "backend/tests/conftest.py",
                "frontend/tests/vitest.config.ts",
                "tests/__main__.py",
                "tests/ci.py",
            ):
                self.assertTrue((service / name).is_file(), name)
            self.assertFalse((service / "scripts/tests").exists())
            self.assertFalse((service / "scripts/smoke.py").exists())
            info = json.loads((service / "frontend/package.json").read_text(encoding="utf-8"))
            self.assertEqual(info["name"], "agent-data-check-service-ui")
            self.assertEqual(
                (service / "frontend/pnpm-lock.yaml").read_bytes(),
                (root / "frontend/pnpm-lock.yaml").read_bytes(),
            )
            self.assertIn(
                'id="agent-data-check-service"',
                (service / "backend/app/application.py").read_text(encoding="utf-8"),
            )
            build = (service / "build_.sh").read_text(encoding="utf-8")
            self.assertIn("image=agent-data-check-service:latest", build)
            self.assertIn("archive=agent-data-check-service.tar", build)
            with self.assertRaises(FileExistsError):
                create_service("data-check", root)
