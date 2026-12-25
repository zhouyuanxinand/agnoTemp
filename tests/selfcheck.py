"""组合已有离线探针和隔离的当前项目验收。仅选择项目维护的固定用例。"""

import shutil
import subprocess
import sys
import tempfile

from scripts.check_boundaries import ROOT

BACKEND = {
    "models": ("test_openai.py", "test_azure.py", "test_agent.py"),
    "inputs": ("test_registry.py", "test_composition.py::test_rejects_invalid_text_before_running"),
    "tools": (
        "test_capabilities.py",
        "test_budget.py",
        "test_task_context.py",
        "test_composition.py::test_local_tool_effects_match_across_protocols",
    ),
    "errors": ("test_harness.py", "test_control.py"),
    "outputs": (
        "test_http.py",
        "test_composition.py::test_public_protocols_share_serialization_aliases",
    ),
}
GROUPS = (*BACKEND, "workbench", "delivery", "project")
OPTIONAL = {
    "skill-effectiveness": "effectiveness",
    "badcase-replay": "replay",
    "release-verification": "release",
}


def _project(entry: str | None):
    from .scaffold.test_delivery import DeliveryTest
    from .scaffold.test_template import copy_template

    # 对空模板只核对空清单和页面。业务数据集必须显式选择，避免批量重复提交。
    check = DeliveryTest()
    with tempfile.TemporaryDirectory() as tmp:
        root = copy_template(tmp)
        if entry is not None:
            from .evals.evaluation import load_cases

            load_cases(root / "tests/evals", entry)
        with check.backend(root) as (port, _):
            check.verify(ROOT, port, "platform")
            if entry is not None:
                check.verify(root, port, "eval", entry)


def _check(group: str, entry: str | None):
    from .scaffold.test_delivery import local_env

    if group in OPTIONAL:
        flags = ["-S"] if sys.flags.no_site else []
        subprocess.run(
            [sys.executable, *flags, "-m", "tests.quality", group],
            cwd=ROOT,
            env=local_env(),
            check=True,
            timeout=180,
        )
        return
    if group == "project":
        _project(entry)
        return
    cwd = ROOT
    if group in BACKEND:
        cwd /= "backend"
        cmd = [sys.executable, "-m", "pytest", "-q", "--tb=short"]
        cmd.extend(f"tests/{case}" for case in BACKEND[group])
        if group == "inputs" and (cwd / "tests/entries").is_dir():
            cmd.append("tests/entries")
    elif group == "workbench":
        cwd /= "frontend"
        pnpm = shutil.which("pnpm")
        if not pnpm:
            raise FileNotFoundError("pnpm")
        cmd = [
            pnpm,
            "test",
            "tests/contracts.test.ts",
            "tests/stream.test.ts",
            "tests/agents.test.ts",
        ]
        if (cwd / "tests/entries").is_dir():
            cmd.append("tests/entries/")
    else:
        cmd = [
            sys.executable,
            "-m",
            "tests",
            "check",
            "tests.evals.test_evaluation",
            "tests.integration.test_migration.MigrationTest.test_identical_downloads_can_still_fail_at_the_consumer",
        ]
    subprocess.run(cmd, cwd=cwd, env=local_env(), check=True, timeout=300)


def run(group: str | None, entry: str | None) -> int:
    groups = (group,) if group else GROUPS
    for name in groups:
        print(f"[自检] {name}", flush=True)
        try:
            _check(name, entry)
        except (
            AssertionError,
            OSError,
            RuntimeError,
            ValueError,
            subprocess.SubprocessError,
        ) as error:
            if name == "project" and entry is not None:
                print("请检查入口 ID、注册清单和 tests/evals 下的 JSONL 样例", file=sys.stderr)
            print(
                f"[失败] {name} · {type(error).__name__} · 请核对该组输出与依赖后复验",
                file=sys.stderr,
            )
            return 1
    if group not in OPTIONAL:
        print(f"[通过] {len(groups)} 组 · 离线检查完成，外部交付须另行核验。")
    return 0
