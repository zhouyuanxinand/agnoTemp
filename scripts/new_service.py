"""创建包含完整前后端和部署文件的独立服务副本，只复制源文件和配置样例。"""

import argparse
import ast
import json
import re
import shutil
import tempfile
import tomllib
from fnmatch import fnmatchcase
from pathlib import Path

if __package__:
    from . import check_boundaries
else:
    import check_boundaries

ROOT = Path(__file__).resolve().parents[1]
# 文档和钩子逐个列出，避免把本机资料或个人配置带入新项目。
FILES = (
    "skills.yaml",
    "skills.lock",
    "skills.snapshot",
    "AGENTS.md",
    "README.md",
    "README.en.md",
    ".dockerignore",
    ".gitattributes",
    ".gitignore",
    ".codex/hooks.json",
    ".githooks/pre-commit",
    ".python-version",
    ".github/workflows/boundaries.yml",
    ".forgejo/workflows/ci.yml",
    "Dockerfile",
    "compose.yaml",
    "deploy/compose.openai.yaml",
    "deploy/compose.tracing.yaml",
    "build_.sh",
    "deploy/entrypoint.sh",
    "deploy/nginx.conf",
    "backend/AGENTS.md",
    "backend/README.md",
    "backend/.python-version",
    "backend/pyproject.toml",
    "backend/uv.lock",
    "backend/requirements.txt",
    "backend/app/config/dev.env.example",
    "backend/app/config/test.env.example",
    "backend/app/config/prod.env.example",
    "backend/app/config/openai.example.yml",
    "backend/app/resources/application.yml",
    "backend/app/resources/application-dev.yml",
    "backend/app/resources/application-test.yml",
    "backend/app/resources/application-prod.yml",
    "backend/app/resources/agent_id.json",
    "backend/tests/pytest.ini",
    "backend/tests/.coveragerc",
    "frontend/AGENTS.md",
    "frontend/README.md",
    "frontend/.nvmrc",
    "frontend/.env.example",
    "frontend/index.html",
    "frontend/package.json",
    "frontend/pnpm-lock.yaml",
    "frontend/pnpm-workspace.yaml",
    "frontend/tsconfig.json",
    "frontend/vite.config.ts",
    "frontend/tests/tsconfig.json",
    "tests/README.md",
    "documents/README.md",
    "documents/Agent开发操作手册.md",
    "documents/需求分析与架构选型指南.md",
    "documents/日志与可观测性规范.md",
    "documents/Docker打包准则.md",
    "scripts/new_service.py",
    "scripts/check_env.py",
    "scripts/check_boundaries.py",
    "scripts/codex_boundary.py",
    "scripts/docker_archive.py",
)

UI_CODE = {".ts", ".tsx", ".css"}
UI_ASSETS = {
    ".json",
    ".svg",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".avif",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
}
TEST_DATA = {".json", ".jsonl", ".yaml", ".yml", ".csv", ".txt"}
DEVELOPMENT_SKILL_FILES = (
    "*/SKILL.md",
    "*/agents/openai.yaml",
    "*/references/*.md",
    "*/references/*.txt",
    "*/assets/*.md",
    "*/assets/*.txt",
    "*/assets/*.svg",
)
# 每个目录分别列出必需的源码类型与可选资源类型。业务资源无需占位文件。
TREES = {
    "skillhub": ({".py"}, set()),
    "backend/app": ({".py"}, set()),
    "backend/app/resources": (set(), {".py", ".json", ".yaml", ".yml"}),
    "frontend/src": (UI_CODE, UI_ASSETS),
    "frontend/public": (set(), UI_ASSETS),
    ".agents/skills": ({".md"}, {".yaml", ".svg", ".txt"}),
    "backend/tests": ({".py"}, TEST_DATA),
    "frontend/tests": ({".ts", ".tsx"}, TEST_DATA),
    "tests": ({".py"}, TEST_DATA),
}
LOCAL_NAMES = (
    ".*",
    "*.[eE][nN][vV]*",
    "*.local.*",
    "*.tar.*",
    "*.sqlite*",
    "*.db-*",
    "node_modules",
    "__pycache__",
    "*.egg-info",
)
PRIVATE_DATA = (
    "credentials.*",
    "secret.*",
    "secrets.*",
    "secrets",
)


def sources(root: Path) -> list[Path]:
    candidates = {root / name for name in FILES}
    for directory, (required, optional) in TREES.items():
        base = root / directory
        allowed = required | optional
        missing = required.copy()
        filters = LOCAL_NAMES if directory == "backend/app" else LOCAL_NAMES + PRIVATE_DATA
        for folder, dirs, filenames in base.walk():
            # 先剪掉本机目录，子树单独使用自己的白名单。
            dirs[:] = [
                d
                for d in dirs
                if (folder / d).relative_to(root).as_posix() not in TREES
                and not any(fnmatchcase(d, pattern) for pattern in filters)
            ]
            if folder.parent == root / "backend/app/skills":
                dirs.clear()
                if "SKILL.md" in filenames:
                    candidates.add(folder / "SKILL.md")
                continue
            for name in filenames:
                path = folder / name
                if directory == ".agents/skills" and not any(
                    path.relative_to(base).full_match(pattern, case_sensitive=True)
                    for pattern in DEVELOPMENT_SKILL_FILES
                ):
                    continue
                prompt = name == "prompt.md" and folder.parent in (
                    root / "backend/app/agents",
                    root / "backend/app/teams",
                )
                if (prompt or path.suffix in allowed) and not any(
                    fnmatchcase(name, p) for p in filters
                ):
                    candidates.add(path)
                    missing.discard(path.suffix)
        if missing:
            raise ValueError(f"缺少模板文件 {directory} 下的 {sorted(missing)}")
    for path in candidates:
        if not path.exists():
            raise ValueError(f"缺少模板文件 {path.relative_to(root)}")
        if not path.is_file() or path.is_symlink() or path.resolve() != path:
            raise ValueError(f"模板包含非本地文件 {path.name}")
    return sorted(candidates)


def service_guide(path: str, text: str, release: dict[str, str], name: str) -> str:
    """生成服务自己的交付命令，保留其余文档原文。"""
    for original, target in release.items():
        text = text.replace(original, target)
    if path == "documents/Agent开发操作手册.md":
        text = re.sub(
            r"(?m)^git archive --format=zip --prefix=\S+/ -o dist/\S+\.zip HEAD$",
            f"git archive --format=zip --prefix={name}/ -o dist/{name}.zip HEAD",
            text,
        )
    if path == "README.md":
        # 只替换项目来源。保留团队自定义的标题、建库步骤和折叠方式。
        start, end = "<!-- service-source:start -->", "<!-- service-source:end -->"
        before, _, rest = text.partition(start)
        _, _, after = rest.partition(end)
        if text.count(start) != 1 or text.count(end) != 1 or end not in rest:
            raise ValueError(f"README.md 需要一对按顺序排列的 {start} 和 {end} 标记")
        setup = f"""

从 `services/{name}/` 生成的副本包含完整源码。仅试运行时可直接启动 Docker。
使用[源码开发包](documents/Agent开发操作手册.md#源码开发包)时，核对 `dist/{name}.zip` 的 SHA-256，解压后进入 `{name}/`。
独立开发请从[独立服务初始化](documents/Agent开发操作手册.md#独立服务初始化)第 2 步迁出整个目录，保留隐藏文件。
已迁出时从第 3 步建库。已有独立仓库时直接克隆团队提供的地址，跳过迁出和建库。

"""
        text = before + start + setup + end + after
        text = re.sub(r"(?m)^(```text\n)[^\n/]+/\n", rf"\g<1>{name}/\n", text, count=1)
    if path in {"README.md", "README.en.md", "AGENTS.md"}:
        title = f"{name} 协作规范" if path == "AGENTS.md" else name
        text = f"# {title}\n" + text.split("\n", 1)[1]
    return text


def service_application(text: str, name: str) -> str:
    """只改 AgentOS 构造参数，保留其余业务代码与注释。"""
    identifiers = [
        arg.value
        for call in ast.walk(ast.parse(text))
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "AgentOS"
        for arg in call.keywords
        if arg.arg == "id"
    ]
    if len(identifiers) != 1 or not isinstance(identifiers[0], ast.Constant):
        raise ValueError("backend/app/application.py 中需要唯一的 AgentOS 字符串 ID")
    value = identifiers[0]
    if not isinstance(value.value, str) or value.lineno != value.end_lineno:
        raise ValueError("AgentOS ID 应为单行字符串")
    # AST 的列偏移按 UTF-8 字节计算。
    lines = text.splitlines(keepends=True)
    line = lines[value.lineno - 1].encode()
    lines[value.lineno - 1] = (
        line[: value.col_offset] + f'"{name}"'.encode() + line[value.end_col_offset :]
    ).decode()
    return "".join(lines)


def service_files(root: Path, name: str) -> tuple[dict[str, str], dict[str, str]]:
    """从实际声明定位模板标识。副本的服务、镜像和包名均由目标服务名派生。"""

    def read(path: str) -> str:
        return (root / path).read_text(encoding="utf-8")

    project = read("backend/pyproject.toml")
    original = tomllib.loads(project)["project"]["name"]
    # uv 在锁文件中将 Python 包名转为小写并合并连字符、下划线和点。
    normalized = re.sub(r"[-_.]+", "-", original.lower())
    lock = read("backend/uv.lock")
    packages = tomllib.loads(lock)["package"]
    if not any(p["name"] == normalized and p["source"].get("virtual") == "." for p in packages):
        raise ValueError("backend/uv.lock 与项目名不一致，请先在 backend 执行 uv lock")
    files = {}
    for path, text, old in (
        ("backend/pyproject.toml", project, original),
        ("backend/uv.lock", lock, normalized),
    ):
        pattern = rf"""(?m)^[ \t]*name[ \t]*=[ \t]*(["']){re.escape(old)}\1(?=[ \t]*(?:#.*)?$)"""
        files[path], count = re.subn(pattern, f'name = "{name}"', text)
        if count != 1:
            raise ValueError(f"{path} 中未找到唯一的项目名，请检查项目配置和锁文件")

    application = "backend/app/application.py"
    files[application] = service_application(read(application), name)

    ui_name = f"{name}-ui"
    # pnpm-lock.yaml 不含项目名，随通用路径原样复制。
    package = json.loads(read("frontend/package.json"))
    package["name"] = ui_name
    files["frontend/package.json"] = json.dumps(package, ensure_ascii=False, indent=2) + "\n"

    build = read("build_.sh")
    release = {}
    for key, suffix in (("image", ":latest"), ("archive", ".tar")):
        pattern = rf"""(?m)^{key}=(["']?)([\w./-]+{re.escape(suffix)})\1$"""
        matches = re.findall(pattern, build)
        if len(matches) != 1:
            raise ValueError(f"build_.sh 中需要唯一的 {key}=<名称>{suffix} 声明")
        target = name + suffix
        release[matches[0][1]] = target
        build = re.sub(pattern, f"{key}={target}", build)
    files["build_.sh"] = build
    return files, release


def create_service(slug: str, root: Path = ROOT) -> Path:
    if len(slug) > 40 or not re.fullmatch(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*", slug):
        raise ValueError("名称应在 40 字符以内，以小写字母开头，单词间可用短横线")
    root = root.resolve()
    services = root / "services"
    name = f"agent-{slug}-service"
    service = services / name
    if services.resolve() != services or services.is_symlink():
        raise ValueError("services 必须是项目内的普通目录")
    if service.exists() or service.is_symlink():
        raise FileExistsError(service)
    files = sources(root)
    problems = check_boundaries.scan(root)
    if not check_boundaries.authorize(problems, f"生成 services/{name}/"):
        raise ValueError("测试越界未获本次许可，未创建服务")
    changes, release = service_files(root, name)
    services.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=services) as staging:
        folder = Path(staging) / name
        for file in files:
            relative = file.relative_to(root)
            output = folder / relative
            output.parent.mkdir(exist_ok=True, parents=True)
            path = relative.as_posix()
            if path in changes:
                text = changes[path]
            elif path in {"README.md", "README.en.md", "AGENTS.md"} or path.startswith(
                "documents/"
            ):
                text = file.read_text(encoding="utf-8")
                text = service_guide(path, text, release, name)
            else:
                shutil.copy(file, output)
                continue
            output.write_text(text, encoding="utf-8", newline="\n")
            shutil.copymode(file, output)
        folder.rename(service)
    return service


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slug", help="例如 review 或 data-review")
    args = parser.parse_args()
    try:
        path = create_service(args.slug)
    except FileExistsError:
        parser.error("目标服务已存在，未覆盖任何文件")
    except ValueError as exc:
        parser.error(str(exc))
    print(f"已创建 {path}")
    print("独立开发请先将完整目录复制到其他 Git 工作区之外，再初始化仓库。")
    print("见副本 README.md 的“独立服务初始化”。")
    print("仅试运行可在副本中执行 docker compose up --build。")
