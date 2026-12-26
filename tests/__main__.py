"""平台测试入口。只运行明确选择的验收或指定的测试模块。"""

import argparse
import os
import shutil
import subprocess
import sys
import unittest
from http.client import IncompleteRead
from urllib.error import HTTPError, URLError

from scripts.check_boundaries import ROOT, authorize, scan

from .ci import GROUPS, PYTEST
from .evals.evaluation import MAX_CONCURRENCY, evaluate
from .integration.migration import verify_migration
from .integration.smoke import check


def pnpm_test(files: list[str] | tuple[str, ...], *, env=None) -> int:
    pnpm = shutil.which("pnpm.cmd" if sys.platform == "win32" else "pnpm")
    if pnpm is None:
        raise SystemExit("需要 pnpm，请先在 frontend/ 完成 pnpm install")
    return subprocess.run(
        [pnpm, "test", *files], cwd=ROOT / "frontend", env=env, check=False
    ).returncode


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    selected = commands.add_parser("check", help="运行具名的根目录测试模块或用例")
    selected.add_argument("names", metavar="tests.包.模块", nargs="+")
    ci = commands.add_parser("ci", help="复现指定的 CI 检查组")
    ci.add_argument("group", choices=GROUPS)
    migration = commands.add_parser("migration", help="只读核对迁移前后的历史资源和上传契约")
    migration.add_argument("--port", type=int, default=7777, help="本机端口")
    baseline = migration.add_mutually_exclusive_group(required=True)
    baseline.add_argument("--record", metavar="NAME", help="将摘要写入 dist/，不覆盖同名基线")
    baseline.add_argument("--compare", metavar="NAME", help="逐项核对已保存的基线")
    migration.add_argument("--get", action="append", default=[], help="固定资源路径，可重复")
    migration.add_argument("--uploads", action="store_true", help="核对 OpenAPI 的 multipart 表单")
    for mode, help_text in (
        ("eval", "离线比对指定入口的 JSON，汇总通过数、耗时和有效吞吐量"),
        ("smoke", "核对全部已注册入口的验收样例和真实接口"),
        ("platform", "验证真实接口并用 React 组件联调当前服务"),
    ):
        command = commands.add_parser(mode, help=help_text)
        command.add_argument("--port", type=int, default=7777, help="本机端口")
        command.add_argument(
            "--run-timeout",
            type=int,
            metavar="SECONDS",
            help="慢任务单次运行等待秒数（1 至 3600），省略时沿用各层快检时限",
        )
        if mode == "eval":
            command.add_argument("entry_id", help="注册表中的入口 ID")
            command.add_argument(
                "--report-json", action="store_true", help="输出无正文的批次结果与请求 ID"
            )
            command.add_argument(
                "--concurrency",
                type=int,
                default=1,
                metavar="N",
                help=f"同时执行的独立用例上限（1 至 {MAX_CONCURRENCY}），默认串行，每条只执行一次",
            )
            continue
        command.add_argument(
            "--expect-entry",
            action="append",
            metavar="ID",
            help="按已确认需求指定必需的公开入口，可重复，仍校验其他已注册入口",
        )
        scope = command.add_mutually_exclusive_group() if mode == "smoke" else command
        if mode == "smoke":
            scope.add_argument(
                "--preflight",
                action="store_true",
                help="只核对清单、路径与写入隔离，不发业务请求",
            )
        scope.add_argument(
            "--check-page",
            action="store_true",
            help="校验构建资源，platform 另用浏览器操作部署页面",
        )
        if mode == "platform":
            command.add_argument(
                "--screenshots",
                action="store_true",
                help="同时验收部署页面，保存调用前的首屏和环境记录",
            )
    args = parser.parse_args()
    if not authorize(scan(), "执行平台测试"):
        return 2
    if args.action == "ci":
        args.names = GROUPS[args.group]
        if not args.names:
            parser.error("CI 检查组不能为空")
        if args.group in PYTEST:
            command = ["uv", "run", "--directory", "backend", "--locked", "pytest", "-q"]
            return subprocess.run([*command, *args.names], cwd=ROOT, check=False).returncode
        if args.group == "workbench":
            return pnpm_test(args.names)
    if args.action in {"check", "ci"}:
        if not all(name.startswith("tests.") and ".test_" in name for name in args.names):
            parser.error("请指定 tests.<包>.test_<模块> 或更具体的测试类与用例")
        suite = unittest.defaultTestLoader.loadTestsFromNames(args.names)
        if not suite.countTestCases():
            parser.error("没有找到指定用例")
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        return 0 if result.wasSuccessful() else 1

    if not 1 <= args.port <= 65535:
        parser.error("端口应在 1 至 65535 之间")
    try:
        if args.action == "migration":
            verify_migration(
                args.port,
                args.record if args.record is not None else args.compare,
                args.get,
                args.uploads,
                record=args.record is not None,
            )
            return 0
        if args.run_timeout is not None and not 1 <= args.run_timeout <= 3600:
            parser.error("--run-timeout 应在 1 至 3600 秒之间")
        options = {} if args.run_timeout is None else {"run_timeout": args.run_timeout}
        if args.action == "eval":
            if not 1 <= args.concurrency <= MAX_CONCURRENCY:
                parser.error(f"--concurrency 应在 1 至 {MAX_CONCURRENCY} 之间")
            if args.report_json:
                options["report_json"] = True
            evaluate(args.port, args.entry_id, concurrency=args.concurrency, **options)
            return 0
        if args.action == "platform" and args.screenshots:
            args.check_page = True
        if args.expect_entry:
            options["expected_entries"] = tuple(args.expect_entry)
        if args.action == "smoke" and args.preflight:
            options["preflight"] = True
        check(args.port, check_page=args.check_page, **options)
    except HTTPError as exc:
        if exc.code == 504:
            if exc.headers.get("X-Error-Code") == "RUN_TIMEOUT":
                raise SystemExit("HTTP 504 · RUN_TIMEOUT，服务端执行超时。") from None
            raise SystemExit("HTTP 504，运行结果未确认，请核对网关和服务端日志。") from None
        raise SystemExit(f"接口返回 HTTP {exc.code}，请检查服务日志和端口。") from None
    except (URLError, TimeoutError) as exc:
        if isinstance(exc, TimeoutError) or isinstance(exc.reason, TimeoutError):
            if args.action == "migration":
                raise SystemExit("读取迁移资源超时，请核对本机服务和挂载。") from None
            raise SystemExit(
                "等待响应超时，运行结果未确认。请先核对服务日志，慢任务可指定 --run-timeout。"
            ) from None
        raise SystemExit(f"本机 {args.port} 端口未就绪，请等待服务启动并确认映射端口。") from None
    except (IncompleteRead, ConnectionResetError):
        raise SystemExit("连接提前结束，运行结果未确认，请核对网关和服务端日志。") from None
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    if args.action == "smoke":
        return 0

    flags = ["--no-file-parallelism"]
    files = ["tests/Workbench.live.test.tsx"]
    if args.check_page:
        # Vitest 在开发助手中默认隐藏通过用例的输出，部署验收需保留预览耗时。
        flags.append("--silent=false")
        files.append("tests/Workbench.deployed.test.ts")
    for file in files:
        if not (ROOT / "frontend" / file).is_file():
            raise SystemExit(f"缺少联调用例 frontend/{file}，请检查开发包是否完整")
    return pnpm_test(
        [*flags, *files],
        env={
            **os.environ,
            "AGENT_TEST_PORT": str(args.port),
            "AGENT_TEST_RUN_TIMEOUT": str(args.run_timeout or ""),
            "AGENT_TEST_SCREENSHOTS": "1" if args.screenshots else "",
        },
    )


if __name__ == "__main__":
    raise SystemExit(main())
