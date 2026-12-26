"""在写入、执行和提交前检查测试与正式代码的边界。无持久放行选项。"""

import argparse
import ast
import json
import os
import re
import subprocess
import sys
import threading
import tomllib
from datetime import date
from pathlib import Path, PurePosixPath

ROOT = Path(__file__).resolve().parents[1]
TEST_ROOTS = ("tests/", "backend/tests/", "frontend/tests/")
# test 是可独立部署的运行环境，配置文件并非用例或夹具。
PROFILE_FILES = {
    "backend/app/resources/application-test.yml",
    "backend/app/config/test.env",
    "backend/app/config/test.env.example",
    "backend/app/config/test.openai.local.yml",
}
# SQLite 库及伴随文件只匹配以下运行路径，保留大小写。test 环境的内容级追踪库名称同样含 test。
TRACE_FILES = {
    "backend/logs/traces/test.db",
    "backend/logs/traces/test.db-wal",
    "backend/logs/traces/test.db-shm",
    "backend/logs/traces/test.db-journal",
    "backend/logs/traces/test-content.db",
    "backend/logs/traces/test-content.db-wal",
    "backend/logs/traces/test-content.db-shm",
    "backend/logs/traces/test-content.db-journal",
}
# Compose 的 test 运行环境会生成按 UTC 日期轮转的应用日志。
PROFILE_LOG = re.compile(
    r"backend/logs/app/test/[a-z][a-z0-9]*(?:-[a-z0-9]+)*/"
    r"([0-9]{4}-[0-9]{2}-[0-9]{2})-(?:0|[1-9][0-9]*)\.log"
)
SKIP = {
    ".git",
    ".venv",
    "node_modules",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    "__pycache__",
    "dist",
    "build",
    "coverage",
    ".vite",
    "htmlcov",
}
CODE = {".py", ".pyi", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".mts", ".cjs", ".cts"}
TEST_DIRS = {"tests", "test", "__tests__", "__mocks__", "__snapshots__", "fixtures", "mocks", "e2e"}
TEST_CONFIGS = {"pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", ".coveragerc"}
TEST_NAME = re.compile(
    r"(?:^|[._-])(?:tests?|spec|e2e|fixtures?|mocks?|conftest|vitest|jest|playwright|cypress)(?:[._-]|$)",
    re.I,
)
PY_TEST_MODULES = {"pytest", "_pytest", "pytest_asyncio", "unittest", "hypothesis", "mock"}
JS_TEST_MODULE = re.compile(
    r"""(?:\bfrom\s*|\bimport\s*(?:\(\s*)?|\brequire\s*\(\s*)['"]"""
    r"""(?:vitest|@vitest|@testing-library|jest|@jest|node:test|@playwright/test|cypress|"""
    r"""(?:[^'"]*/)?(?:tests?|__tests__|__mocks__|fixtures|mocks)|[^'"]*\.(?:spec|test))(?=['"/.])"""
)
JS_CASE = re.compile(
    r"(?:^|[;{}])\s*(?:describe|it|test|suite|beforeEach|afterEach|beforeAll|afterAll)"
    r"(?:\.(?:only|skip|each|todo|concurrent|runIf|skipIf))*\s*\("
    r"|\b(?:vi|jest)\.(?:mock|fn|spyOn|stubGlobal)\s*\("
    r"|\bclass\s+(?:Test[A-Z_]\w*|\w+(?:Test|Tests|TestCase))\b",
    re.M,
)
PY_FRAGMENT = re.compile(
    r"(?m)^\s*(?:(?:async\s+)?def\s+test_\w+|class\s+(?:Test\w*|\w+Tests?)\b|"
    r"(?:import|from)\s+(?:pytest|pytest_asyncio|unittest|hypothesis|tests)\b|@pytest\.)"
)


def project_path(name: str) -> str:
    # 模板生成的独立服务沿用相同的三处测试目录。
    return re.sub(r"^(?:services/agent-[a-z0-9-]+-service/)+", "", name.replace("\\", "/"))


def is_test_root(name: str) -> bool:
    return project_path(name).startswith(TEST_ROOTS)


def candidate(name: str) -> bool:
    if is_test_root(name):
        return False
    path = PurePosixPath(project_path(name))
    return (
        path.suffix.lower() in CODE | {".sh", ".ps1"}
        or path.name.lower() == "pyproject.toml"
        or path.match("tsconfig*.json")
        or misplaced(name)
    )


def naming_hint(name: str) -> str:
    # 只提供重命名建议。文件名、导入和内容仍按相同规则拦截。
    if re.search(r"(?:^|[._-])spec(?:[._-]|$)", name, re.I):
        return "。若指业务规范，可改用 specification_ 前缀或完整的业务名称"
    if name.startswith("test_"):
        return "。若为正式连接检测，可用 probe_ 或 check_ 前缀并保留原接口路径"
    return ""


def python_reason(text: str) -> str | None:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        # 编辑中的片段可能不完整。合法源码用 AST 识别，避免注释和文档字符串误报。
        return "包含测试代码片段" if PY_FRAGMENT.search(text) else None
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [item.name for item in node.names]
        elif isinstance(node, ast.ImportFrom):
            modules = [node.module or ""]
            if node.level:
                modules.extend(item.name for item in node.names)
        else:
            modules = []
        for module in modules:
            if (
                module.split(".")[0] in PY_TEST_MODULES
                or TEST_NAME.search(module)
                or TEST_DIRS.intersection(module.split("."))
            ):
                return "引用测试模块 " + module + naming_hint(module)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith(
            "test_"
        ):
            return "包含测试函数 " + node.name + naming_hint(node.name)
        if isinstance(node, ast.ClassDef) and (
            re.match(r"Test(?:[A-Z_]|$)", node.name)
            or node.name.endswith(("Test", "Tests", "TestCase"))
            or any(ast.unparse(base).endswith("TestCase") for base in node.bases)
        ):
            return "包含测试类 " + node.name
    return None


def misplaced(name: str) -> bool:
    relative = project_path(name)
    path = PurePosixPath(relative.lower())
    if relative in TRACE_FILES or path.as_posix() in PROFILE_FILES:
        return False
    if match := PROFILE_LOG.fullmatch(relative):
        try:
            date.fromisoformat(match[1])
        except ValueError:
            return True
        return False
    return (
        bool(TEST_DIRS.intersection(path.parts[:-1]))
        or path.name in TEST_CONFIGS
        or bool(TEST_NAME.search(path.name))
        or path.suffix == ".snap"
    )


def violation(name: str, text: str) -> str | None:
    if not candidate(name):
        return None
    if misplaced(name):
        return f"{name} · 测试文件或测试目录位置错误" + naming_hint(PurePosixPath(name).name)
    path = PurePosixPath(project_path(name).lower())
    if path.name == "pyproject.toml":
        try:
            tools = tomllib.loads(text).get("tool", {})
            mixed = isinstance(tools, dict) and bool({"pytest", "coverage"} & tools.keys())
        except tomllib.TOMLDecodeError:
            # 写入前检查可能只收到片段，不能把开发依赖列表当作测试配置。
            mixed = bool(re.search(r"(?m)^\s*\[tool\.(pytest|coverage)(?:\.|\])", text))
        if mixed:
            return f"{name} · pytest 和 coverage 配置必须放在测试目录"
    elif path.match("tsconfig*.json"):
        try:
            config = json.loads(text)
            targets = [target for key in ("include", "files") for target in config.get(key, [])]
            targets.extend(config.get("compilerOptions", {}).get("types", []))
        except (json.JSONDecodeError, AttributeError, TypeError):
            # 补丁可能只包含一行，或配置含 JSONC 注释。
            targets = re.findall(r'"([^"]+)"', text)
        if any(
            (TEST_DIRS | {"vitest", "jest", "@testing-library"}).intersection(
                PurePosixPath(str(target)).parts
            )
            for target in targets
        ):
            return f"{name} · 正式 TypeScript 配置包含测试目录"
    elif path.suffix in {".py", ".pyi"}:
        reason = python_reason(text)
        if reason:
            return f"{name} · {reason}"
    elif path.suffix in CODE:
        # 忽略注释，保留 import 声明和调用，识别常见 JS/TS 测试框架。
        source = re.sub(r"/\*.*?\*/|(?m:^\s*//[^\n]*)", "", text, flags=re.S)
        if (
            JS_TEST_MODULE.search(source)
            or JS_CASE.search(source)
            or "import.meta.vitest" in source
        ):
            return f"{name} · 包含前端测试框架、测试用例或模拟调用"
    return None


def workspace(root: Path, scope: str):
    base = root if scope == "all" else root / scope
    if not base.is_dir():
        raise FileNotFoundError(base)
    for folder, dirs, names in os.walk(base, onerror=raise_error):
        folder_path = Path(folder)
        relative = folder_path.relative_to(root)
        in_source = project_path(relative.as_posix() + "/").startswith(
            ("backend/app/", "frontend/src/")
        )
        dirs[:] = [
            d
            for d in dirs
            if (d not in SKIP or (in_source and d in {"build", "dist", "coverage", "htmlcov"}))
            and not is_test_root((relative / d).as_posix() + "/")
        ]
        for file in names:
            path = folder_path / file
            name = path.relative_to(root).as_posix()
            if candidate(name):
                yield violation(
                    name, "" if misplaced(name) else path.read_text(encoding="utf-8-sig")
                )


def raise_error(error: OSError):
    raise error


def staged(root: Path):
    # 读取暂存区里的实际版本，不能用工作区同名文件代替部分暂存的内容。
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=root)

    # 保留重命名的相似度检测，复制时也考虑未修改的来源文件。
    changed = git(
        "diff",
        "--cached",
        "--relative",
        "--name-status",
        "--find-copies",
        "--find-copies-harder",
        "--diff-filter=ACMRT",
        "-z",
    )
    fields = iter(changed.decode("utf-8").split("\0"))
    prefix = None
    for status in fields:
        if not status:
            break
        origin = next(fields) if status[0] in ("R", "C") else ""
        name = next(fields)
        if is_test_root(origin) and not is_test_root(name):
            yield f"{origin} → {name} · 将测试移出测试目录"
            continue
        if not candidate(name):
            continue
        # diff 给出服务相对路径，:path 按仓库根解释。保持部分暂存与工作区独立。
        content = ""
        if not misplaced(name):
            if prefix is None:
                prefix = git("rev-parse", "--show-prefix").decode("utf-8").rstrip("\n")
            content = git("cat-file", "blob", ":" + prefix + name).decode("utf-8-sig")
        yield violation(name, content)


def scan(root: Path = ROOT, *, scope: str = "all", index: bool = False) -> list[str]:
    results = staged(root) if index else workspace(root, scope)
    return [reason for reason in results if reason]


def dialog(message: str) -> bool:
    title = "测试代码越界 · 需要本次确认"
    if sys.platform == "win32":
        import ctypes

        # Yes/No、警告图标、默认选中 No，并将确认窗口带到前台。
        return ctypes.windll.user32.MessageBoxW(None, message, title, 0x10134) == 6

    from tkinter import Tk, messagebox

    window = Tk()
    window.withdraw()
    window.after(90000, window.destroy)
    try:
        return messagebox.askyesno(title, message, default=messagebox.NO, parent=window)
    finally:
        window.destroy()


def authorize(problems: list[str], action: str, *, interactive: bool = True) -> bool:
    if not problems:
        return True
    listing = "\n".join(problems)
    print(f"测试代码越界，已暂停{action}。\n{listing}", file=sys.stderr)
    if not interactive or os.getenv("CI", "").lower() not in ("", "false", "0"):
        return False

    message = (
        f"操作：{action}\n\n{listing}\n\n"
        "请优先将测试移至 tests/、backend/tests/ 或 frontend/tests/。\n"
        "继续可能使测试依赖或模拟逻辑进入正式代码。仅允许本次操作吗？"
    )
    decision = []

    def prompt():
        try:
            decision.append(dialog(message))
        except Exception as error:
            print(f"确认窗口不可用，操作已阻止 · {type(error).__name__}", file=sys.stderr)

    # 不让无响应的窗口拖过工具钩子的超时。未明确选择“是”时一律拒绝。
    if sys.platform == "win32":
        thread = threading.Thread(target=prompt, daemon=True)
        thread.start()
        thread.join(timeout=90)
        if thread.is_alive():
            return False
    else:
        # macOS 和部分 Unix 桌面要求在主线程启动 Tk。
        prompt()
    return len(decision) == 1 and decision[0] is True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scope", choices=("all", "backend", "frontend"), default="all")
    parser.add_argument("--staged", action="store_true", help="只读取本次提交的暂存内容")
    parser.add_argument("--no-dialog", action="store_true", help="发现越界直接拒绝")
    parser.add_argument("--action", default="检查工作区")
    args = parser.parse_args()
    action = "提交暂存内容" if args.staged else args.action
    issues = scan(scope=args.scope, index=args.staged)
    if not authorize(issues, action, interactive=not args.no_dialog):
        print("未获得本次许可，已终止。请将测试放入相应测试目录。", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
