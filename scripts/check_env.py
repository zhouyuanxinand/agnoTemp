"""从项目配置读取版本要求。只执行版本查询和只读的 Git 配置检查，不安装工具、不读取凭据。"""

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.core.profile import select_profile
from scripts.docker_archive import check_engine

ROOT = Path(__file__).resolve().parents[1]
MIN_COMPOSE = (2, 24, 0)


def version(command: tuple[str, ...]) -> str:
    if not command:
        return platform.python_version()
    tool, *args = command
    if sys.platform == "win32" and tool == "pnpm":
        tool += ".cmd"
    executable = shutil.which(tool)
    if not executable:
        raise ValueError(f"找不到 {tool}")
    try:
        result = subprocess.run(
            [executable, *args],
            check=False,
            # Corepack 按当前目录的 packageManager 选择 pnpm。
            cwd=ROOT / "frontend" if command[0] == "pnpm" else ROOT,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except subprocess.TimeoutExpired:
        raise ValueError("查询超时") from None
    except OSError:
        raise ValueError("无法执行版本查询") from None
    if result.returncode:
        raise ValueError("版本查询失败")
    return result.stdout.strip()


def numbers(text: str) -> tuple[int, ...]:
    match = re.search(r"\b[vV]?(\d+)\.(\d+)\.(\d+)", text)
    if not match:
        raise ValueError("无法识别版本")
    return tuple(map(int, match.groups()))


def check_node(output: str, requirement: str) -> None:
    if not re.fullmatch(r"v?\d+\.\d+\.\d+", output):
        raise ValueError("需要稳定版 Node.js")
    release = numbers(output)
    # package.json 使用多个主版本的 ^x.y.z 并集，按各主版本分别比较。
    for spec in requirement.split("||"):
        if not re.fullmatch(r"\^[1-9]\d*\.\d+\.\d+", spec.strip()):
            raise ValueError("无法识别 engines.node")
        minimum = numbers(spec)
        if release[0] == minimum[0] and release >= minimum:
            return
    raise ValueError(output)


def hooks_hint() -> str | None:
    """提交前检查未启用时给出提示。只提示不阻断，CI 仍是兜底。"""
    try:
        configured = subprocess.run(
            ["git", "config", "--get", "core.hooksPath"],
            check=False,
            cwd=ROOT,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        location = subprocess.run(
            ["git", "rev-parse", "--git-path", "hooks/pre-commit", "--show-prefix"],
            check=False,
            cwd=ROOT,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if location.returncode:
        return None
    value = configured.stdout.strip() if configured.returncode == 0 else ""
    path, _, prefix = location.stdout.strip().partition("\n")
    hook = (ROOT / path).resolve()
    if hook == (ROOT / ".githooks/pre-commit").resolve():
        for name in ("pre-commit", "pre-push"):
            path = hook.with_name(name)
            if not path.is_file():
                return f"缺少 .githooks/{name}，请核对开发包是否完整"
            if not os.access(path, os.X_OK):
                return f".githooks/{name} 不可执行，请检查文件权限"
        return None
    # core.hooksPath 会替换整个目录，保留已有的 commit-msg 等其他钩子。
    if value or prefix or any(p.is_file() and p.suffix != ".sample" for p in hook.parent.glob("*")):
        return (
            "保留仓库原有钩子，按 tests/README 接入 check_boundaries.py --staged、"
            "check_artifacts.py --staged 和 check_artifacts.py --push"
        )
    return "审阅后运行 git config --local core.hooksPath .githooks 启用提交和推送前检查"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--require-docker", action="store_true", help="部署时要求引擎与 Compose 可用"
    )
    args = parser.parse_args(argv)
    python = (ROOT / "backend/.python-version").read_text(encoding="utf-8").strip()
    package = json.loads((ROOT / "frontend/package.json").read_text(encoding="utf-8"))
    node = package["engines"]["node"]
    manager = package["packageManager"].split("+", 1)[0]
    checks = [
        ("Git", ("git", "--version"), "安装 Git 2.36 或更高版本"),
        ("uv", ("uv", "--version"), "安装 uv 0.11 或更高版本并加入 PATH（CI 使用 0.11.25）"),
        ("Python", (), f"用 uv python install {python} 安装并选用 Python {python}.x"),
        ("Node.js", ("node", "--version"), f"切换到 package.json 要求的 {node}"),
        (
            "pnpm",
            ("pnpm", "--version"),
            f"按 frontend/package.json 启用 {manager}，检查 Corepack 和 PATH",
        ),
        (
            "Docker",
            ("docker", "version", "--format", "{{.Server.Version}} {{.Server.Os}}"),
            "启动 Docker 并切换到 Linux 容器",
        ),
        ("Compose", ("docker", "compose", "version", "--short"), "安装 Compose 2.24.0 或更高版本"),
    ]
    # 本机入口脚本回归要用 wait -n -p，容器运行使用镜像自己的 Bash。
    # Windows 测试从 Git 安装目录定位 Bash，不按 PATH 查找。
    if os.name != "nt":
        checks.append(
            ("Bash", ("bash", "--version"), "本机容器入口测试需要 Bash 5.1+，请检查 PATH")
        )
    failed = False
    guides = ("AGENTS.md", "backend/AGENTS.md", "frontend/AGENTS.md")
    registry = "backend/app/registry.py"
    missing = [path for path in (*guides, registry) if not (ROOT / path).is_file()]
    if missing:
        print(f"[提示] 请核对当前工作区，缺少 {', '.join(missing)}")
    else:
        root, backend, frontend = ((ROOT / path).stat().st_size for path in guides)
        print(f"[协作] 已找到 {', '.join(guides)} · 公开入口 {registry}")
        print(
            f"[协作] 指令文件大小 · 根+backend {root + backend} B · 根+frontend {root + frontend} B"
        )
    try:
        profile = select_profile(os.environ)
    except ValueError as exc:
        print(f"[失败] 环境选择 · {exc}")
        failed = True
    else:
        print(f"[通过] SPRING_PROFILES_ACTIVE={profile}")
    for name, command, hint in checks:
        optional = name == "Bash" or (name in {"Docker", "Compose"} and not args.require_docker)
        try:
            output = version(command)
            release = numbers(output)
            display = ".".join(map(str, release))
            if name == "Git" and release < (2, 36, 0):
                raise ValueError(display)
            if name == "uv" and release < (0, 11, 0):
                raise ValueError(display)
            if name == "Python" and not display.startswith(python + "."):
                raise ValueError(display)
            if name == "Node.js":
                check_node(output, node)
            if name == "pnpm" and f"pnpm@{output}" != manager:
                raise ValueError(display)
            if name == "Docker":
                server, _, system = output.partition(" ")
                check_engine(server)
                if system != "linux":
                    raise ValueError("未检测到 Linux 引擎")
                display += " linux"
            if name == "Compose" and release < MIN_COMPOSE:
                raise ValueError(display)
            if name == "Bash" and release < (5, 1, 0):
                raise ValueError(display)
        except ValueError as exc:
            print(f"[{'可选' if optional else '失败'}] {name} · {exc} · {hint}")
            failed |= not optional
        else:
            print(f"[通过] {name} {display}")
    hook_hint = hooks_hint()
    if hook_hint:
        print(f"[提示] Git 钩子 · {hook_hint}")
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
