"""在临时源码副本运行手册中的代码块，命令和写入位置由测试限定。"""

import ast
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from scripts.check_boundaries import ROOT, authorize, scan, violation
from tests.scaffold.test_template import copy_template


def declaration(module: ast.Module, name: str) -> ast.Assign | ast.AnnAssign:
    """只定位模块级声明，不依赖类型标注、空格或下一条语句。"""
    found = []
    for node in module.body:
        if isinstance(node, ast.Assign | ast.AnnAssign):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == name for t in targets):
                found.append(node)
    if len(found) != 1:
        raise AssertionError(f"应有唯一的 {name} 声明")
    return found[0]


class HandbookFiles(unittest.TestCase):
    @staticmethod
    def blocks(guide: str, example: str) -> list[tuple[str, str]]:
        # 只读围栏上的示例名与目标路径，标题、正文和代码块前的空行可自由编辑。
        return re.findall(
            rf"^```\w+[ \t]+example={example}[ \t]+file=([\w./-]+)[ \t]*\n(.*?)^```[ \t]*$",
            guide,
            re.M | re.S,
        )

    def before_registry_check(self, guide: str, test: str) -> str:
        required = {"--locked", "pytest", "-q", test, "tests/test_registry.py"}
        for block in re.finditer(r"^```(?:sh|bash)[ \t]*\n(.*?)^```[ \t]*$", guide, re.M | re.S):
            for line in block[1].splitlines():
                args = line.split()
                if args[:2] == ["uv", "run"] and required.issubset(args):
                    return guide[: block.start()]
        self.fail(f"请在注册后复验 {test} 和注册清单")

    def handbook_copy(self, project: Path = ROOT) -> Path:
        """只在临时副本重建练习。业务分支可修改同名实现、用例和登记数据。"""
        guide = (project / "documents/Agent开发操作手册.md").read_text(encoding="utf-8")
        omit = {
            path
            for example in ("agent", "composition", "eval")
            for path, _ in self.blocks(guide, example)
        } - {
            "backend/app/registry.py",
            "frontend/tests/previewCases.ts",
            "tests/integration/smoke.py",
        }
        # 仅排除与练习同名的两种组件入口。其他页面仍会被现有源码和测试引用。
        omit |= {
            path.removesuffix("/index.tsx") + ".feature.tsx"
            for path in omit
            if path.startswith("frontend/src/features/") and path.endswith("/index.tsx")
        }
        root = copy_template(
            self.enterContext(tempfile.TemporaryDirectory()), source_root=project, exclude=omit
        )

        registry = "backend/app/registry.py"
        samples = "tests/integration/smoke.py"
        self.write_files(
            root,
            {
                registry: self.empty_entries(root / registry, "ENTRIES"),
                samples: self.empty_entries(root / samples, "SAMPLES"),
            },
        )
        return root

    @staticmethod
    def empty_entries(path: Path, name: str) -> str:
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines(keepends=True)
        module = ast.parse(source)
        target = declaration(module, name)
        for node in reversed(module.body):
            if node is target:
                node.value = (
                    ast.Tuple(elts=[]) if name == "ENTRIES" else ast.Dict(keys=[], values=[])
                )
                lines[node.lineno - 1 : node.end_lineno] = [ast.unparse(node) + "\n"]
            elif name == "ENTRIES" and isinstance(node, ast.ImportFrom):
                package = (node.module or "").removeprefix("app.")
                if package.startswith(("agents.", "teams.", "workflows.")) and package not in {
                    "agents.factory",
                    "agents.runner",
                    "teams.factory",
                    "workflows.runner",
                }:
                    del lines[node.lineno - 1 : node.end_lineno]
            elif name == "SAMPLES":
                # 只移除样例登记，保留相邻的校验函数和其他平台代码。
                match node:
                    case ast.Assign(targets=[ast.Subscript(value=ast.Name(id="SAMPLES"))]):
                        del lines[node.lineno - 1 : node.end_lineno]
                    case ast.Expr(
                        value=ast.Call(
                            func=ast.Attribute(value=ast.Name(id="SAMPLES"), attr="update")
                        )
                    ):
                        del lines[node.lineno - 1 : node.end_lineno]
        return "".join(lines)

    def prepare_example(self, root: Path, *, backend_only=False, extended=False) -> tuple[str, str]:
        guide = (root / "documents/Agent开发操作手册.md").read_text(encoding="utf-8")
        blocks = self.blocks(guide, "agent")
        names = [
            match[1]
            for path, _ in blocks
            if (match := re.fullmatch(r"backend/app/agents/([a-z][a-z0-9_]*)/agent.py", path))
        ]
        self.assertEqual(len(names), 1, "手册应标记唯一的 Agent 实现")
        name = names[0]
        first, *rest = name.split("_")
        feature = first + "".join(word.title() for word in rest)
        backend_test = f"tests/entries/test_{name}.py"
        frontend_test = f"tests/entries/{feature}.test.ts"
        registry = "backend/app/registry.py"
        previews = "frontend/tests/previewCases.ts"
        samples = "tests/integration/smoke.py"
        self.assertCountEqual(
            [path for path, _ in blocks],
            [
                f"backend/{backend_test}",
                f"backend/app/agents/{name}/__init__.py",
                f"backend/app/agents/{name}/prompt.md",
                f"backend/app/agents/{name}/agent.py",
                registry,
                f"frontend/{frontend_test}",
                f"frontend/src/features/{name}/index.tsx",
                previews,
                samples,
            ],
        )
        backend = self.before_registry_check(guide, backend_test)
        before = dict(self.blocks(backend, "agent"))
        self.assertIn(samples, before.keys(), "运行注册表测试前应先添加平台验收样例")
        self.assertIn(registry, before)
        if backend_only:
            self.apply_blocks(root, before)
            return backend_test, frontend_test
        files = dict(blocks)
        if extended:
            agent = f"backend/app/agents/{name}/agent.py"
            changes = self.blocks(guide, "extension")
            self.assertCountEqual([path for path, _ in changes], [f"backend/{backend_test}", agent])
            extension = dict(changes)
            files[f"backend/{backend_test}"] += "\n\n" + extension[f"backend/{backend_test}"]
            module = ast.parse(files[agent])
            target = declaration(module, name.upper())
            lines = files[agent].splitlines(keepends=True)
            lines[target.lineno - 1 : target.end_lineno] = [extension[agent]]
            imports = [
                node.end_lineno
                for node in module.body
                if isinstance(node, ast.ImportFrom)
                and node.module in sys.stdlib_module_names
                and node.lineno < target.lineno
            ]
            lines.insert(max(imports, default=0), "from typing import Literal\n")
            files[agent] = "".join(lines)
        self.apply_blocks(root, files)
        dataset = self.blocks(guide, "eval")
        self.assertEqual([path for path, _ in dataset], [f"tests/evals/{name}.jsonl"])
        self.write_files(root, dict(dataset))
        return backend_test, frontend_test

    def prepare_composition(self, root: Path) -> None:
        guide = (root / "documents/Agent开发操作手册.md").read_text(encoding="utf-8")
        before = self.before_registry_check(guide, "tests/entries/test_combinations.py")
        blocks = self.blocks(guide, "composition")
        self.assertEqual(self.blocks(before, "composition"), blocks, "登记组合入口后再复验注册表")
        self.assertCountEqual(
            [path for path, _ in blocks],
            [
                "backend/tests/entries/test_combinations.py",
                "backend/app/teams/counts.py",
                "backend/app/workflows/clean.py",
                "backend/app/workflows/checked.py",
                "backend/app/registry.py",
                "frontend/tests/previewCases.ts",
                "tests/integration/smoke.py",
            ],
        )
        self.apply_blocks(root, dict(blocks))

    def apply_blocks(self, root: Path, files: dict[str, str]) -> None:
        registry = "backend/app/registry.py"
        previews = "frontend/tests/previewCases.ts"
        samples = "tests/integration/smoke.py"

        source = (root / registry).read_text(encoding="utf-8")
        module = ast.parse(source)
        block = ast.parse(files[registry])
        current = declaration(module, "ENTRIES")
        addition = declaration(block, "ENTRIES")
        self.assertIsInstance(current.value, ast.Tuple)
        self.assertIsInstance(addition.value, ast.Tuple)
        entries = {ast.unparse(item): item for item in current.value.elts}
        entries.update({ast.unparse(item): item for item in addition.value.elts})
        current.value.elts = list(entries.values())
        lines = source.splitlines(keepends=True)
        lines[current.lineno - 1 : current.end_lineno] = [ast.unparse(current) + "\n"]
        imports = [
            n for n in module.body if isinstance(n, ast.ImportFrom) and n.lineno < current.lineno
        ]
        known = {ast.unparse(n) for n in imports}
        # 从后往前插入，保留原文件的多行导入和行号，按手册排列应用内导入。
        for node in reversed(block.body):
            if not isinstance(node, ast.ImportFrom) or ast.unparse(node) in known:
                continue
            anchor = next(
                (
                    n.lineno - 1
                    for n in imports
                    if (n.module or "").startswith("app.") and n.module > node.module
                ),
                imports[-1].end_lineno,
            )
            lines.insert(anchor, ast.unparse(node) + "\n")
        files[registry] = "".join(lines)

        content = (root / samples).read_text(encoding="utf-8")
        lines = content.splitlines(keepends=True)
        anchor = declaration(ast.parse(content), "SAMPLES").end_lineno
        if files[samples] not in content:
            lines.insert(anchor, files[samples])
        files[samples] = "".join(lines)
        if previews in files:
            # Map.set 覆盖同名练习数据，保留其他定制组件的验收样例。
            content = (root / previews).read_text(encoding="utf-8")
            addition = files[previews]
            files[previews] = (
                content if addition in content else content.rstrip() + "\n\n" + addition
            )
        self.write_files(root, files)

    def write_files(self, root: Path, files: dict[str, str]) -> None:
        problems = [error for path, body in files.items() if (error := violation(path, body))]
        self.assertTrue(authorize(problems, "写入手册示例副本"))
        for path, body in files.items():
            destination = root / path
            if destination.exists() and path not in {
                "backend/app/registry.py",
                "frontend/tests/previewCases.ts",
                "tests/integration/smoke.py",
            }:
                self.assertEqual(
                    destination.read_text(encoding="utf-8"),
                    body,
                    f"已存在同名文件 {path}",
                )
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(body, encoding="utf-8")
        self.assertTrue(authorize(scan(root), "运行手册示例"))

    def build_handbook(self) -> Path:
        root = self.handbook_copy()
        pytest = [sys.executable, "-X", "utf8", "-m", "pytest", "-q"]
        backend_test, _ = self.prepare_example(root, backend_only=True)
        subprocess.run(
            [*pytest, backend_test, "tests/test_registry.py"],
            cwd=root / "backend",
            check=True,
            timeout=180,
        )
        backend_test, frontend_test = self.prepare_example(root)
        self.prepare_composition(root)
        pnpm = shutil.which("pnpm")
        self.assertIsNotNone(pnpm, "请先安装 Node.js，并用 corepack enable pnpm 启用包管理器")
        frontend = root / "frontend"
        for args in (
            ["install", "--frozen-lockfile"],
            ["run", "typecheck:tests"],
            ["test", frontend_test, "tests/agents.test.ts"],
            ["run", "build"],
        ):
            subprocess.run([pnpm, *args], cwd=frontend, check=True, timeout=300)
        subprocess.run(
            [
                *pytest,
                backend_test,
                "tests/entries/test_combinations.py",
                "tests/test_registry.py::test_project_catalog_matches_acceptance_ids",
                "tests/test_ui_assets.py",
            ],
            cwd=root / "backend",
            check=True,
            timeout=180,
        )
        return root


class HandbookTest(HandbookFiles):
    def test_examples_are_independent_of_prose_and_spacing(self):
        project = self.handbook_copy()
        manual = project / "documents/Agent开发操作手册.md"
        guide = manual.read_text(encoding="utf-8")
        # 只保留代码块，换掉所有说明和标题，命令参数间允许有额外空格。
        fences = re.findall(r"^```[^\n]+\n.*?^```$", guide, re.M | re.S)
        rewritten = "\n\n创建文件。\n\n\n".join(fences).replace("pytest -q", "pytest  -q")
        rewritten = rewritten.replace(
            "FIRST_LINE = AgentSpec(", "FIRST_LINE: AgentSpec =  AgentSpec("
        )
        rewritten = rewritten.replace(
            "from dataclasses import dataclass\n", "from dataclasses import (dataclass,)\n"
        )
        manual.write_text(rewritten, encoding="utf-8")
        root = self.handbook_copy(project)
        self.prepare_example(root, extended=True)
        self.prepare_composition(root)
        self.assertTrue((root / "tests/evals/first_line.jsonl").is_file())
        agent = (root / "backend/app/agents/first_line/agent.py").read_text(encoding="utf-8")
        self.assertIn("LineRequest", agent)
        self.assertIn("from typing import Literal", agent)
        self.assertIn("LineRequest", ast.unparse(declaration(ast.parse(agent), "FIRST_LINE")))

    @staticmethod
    def replace_declaration(path: Path, name: str, replacement: str) -> str:
        source = path.read_text(encoding="utf-8")
        node = declaration(ast.parse(source), name)
        lines = source.splitlines(keepends=True)
        lines[node.lineno - 1 : node.end_lineno] = [replacement + "\n"]
        return "".join(lines)

    def test_uses_declarations_instead_of_exact_source_layout(self):
        project = self.handbook_copy()
        registry = "backend/app/registry.py"
        samples = "tests/integration/smoke.py"
        self.write_files(
            project,
            {
                registry: self.replace_declaration(project / registry, "ENTRIES", "ENTRIES = (\n)"),
                samples: self.replace_declaration(
                    project / samples,
                    "SAMPLES",
                    "SAMPLES = dict()\n\n\ndef nearby_helper():\n    return len(SAMPLES)",
                ),
            },
        )
        root = self.handbook_copy(project)
        self.prepare_example(root)
        self.prepare_composition(root)
        result = (root / samples).read_text(encoding="utf-8")
        self.assertIn("def nearby_helper()", result)
        self.assertIn('SAMPLES["first_line"]', result)
        self.assertIn('SAMPLES["checked"]', result)
        entries = (root / registry).read_text(encoding="utf-8")
        self.assertIn("ENTRIES = (FIRST_LINE, COUNTS, CLEAN, CHECKED)", entries)

    def test_registered_example_is_not_duplicated(self):
        root = self.handbook_copy()
        self.prepare_example(root)
        self.prepare_composition(root)
        targets = (
            root / "backend/app/registry.py",
            root / "frontend/tests/previewCases.ts",
            root / "tests/integration/smoke.py",
        )
        registered = [path.read_bytes() for path in targets]
        self.prepare_example(root)
        self.prepare_composition(root)
        self.assertEqual([path.read_bytes() for path in targets], registered)

    def test_handbook_is_independent_of_an_extended_project(self):
        project = self.handbook_copy()
        backend_test, _ = self.prepare_example(project, extended=True)
        self.prepare_composition(project)
        samples = "tests/integration/smoke.py"
        self.write_files(
            project,
            {samples: self.replace_declaration(project / samples, "SAMPLES", "SAMPLES = {}")},
        )
        target = Path("backend") / backend_test
        original = (project / target).read_bytes()
        exercise = self.handbook_copy(project)
        self.prepare_example(exercise)
        self.prepare_composition(exercise)
        self.assertNotEqual((exercise / target).read_bytes(), original)
        self.assertEqual((project / target).read_bytes(), original)
        subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                "-m",
                "pytest",
                "-q",
                backend_test,
                "tests/test_registry.py::test_project_catalog_matches_acceptance_ids",
            ],
            cwd=project / "backend",
            check=True,
            timeout=180,
        )

    def test_agent_from_handbook(self):
        self.build_handbook()
