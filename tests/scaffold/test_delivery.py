"""按用例启动隔离的 local 服务。完整手册部署需显式选择。"""

import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing, contextmanager, redirect_stderr, suppress
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError, URLError
from uuid import uuid4

from scripts.check_boundaries import ROOT, authorize, scan
from tests.integration.smoke import local_service, workbench_assets
from tests.scaffold.test_handbook import HandbookFiles
from tests.scaffold.test_template import copy_template

PYTHON = [sys.executable, "-X", "utf8", "-m"]
MIGRATION_BASELINE = ["handbook", "--get", "/api/v1/catalog", "--uploads"]
# 来自手册约定的交付范围，不能从演练副本的注册表或样例推导。
HANDBOOK_ENTRIES = [
    arg for key in ("first_line", "counts", "clean", "checked") for arg in ("--expect-entry", key)
]
# 运行日志保留内部错误码，HTTP 和流式接口会另外映射成公开错误码。
DIAGNOSTIC_CODES = {
    "service.start_failed": (
        "INITIALIZATION_FAILED APP_IMPORT_FAILED ENTRY_SETUP_FAILED ENTRY_ID_INVALID "
        "ENTRY_DUPLICATE_ID ENTRY_ROUTE_CONFLICT ENTRY_INPUT_MAPPING_MISSING "
        "ENTRY_OUTPUT_INVALID ENTRY_PROMPT_INVALID ENTRY_WORKFLOW_UNSUPPORTED "
        "PORT_IN_USE LISTEN_FAILED MODEL_PROBE_FAILED"
    ).split(),
    "run.finished": (
        "RUN_TIMEOUT RUN_CANCELLED RUN_FAILED INTERNAL_ERROR OUTPUT_VALIDATION_FAILED "
        "WORKFLOW_STEP_FAILED STREAM_INCOMPLETE MODEL_AUTH_FAILED MODEL_RATE_LIMITED "
        "MODEL_TIMEOUT MODEL_UNAVAILABLE"
    ).split(),
}


def local_env(**options) -> dict[str, str]:
    prefixes = ("AGENT_", "MODEL_", "AZURE_", "OPENAI_", "COMPOSE_", "OTEL_")
    private = {
        "APP_ENV",
        "_AGNO_APP_ENV_SET",
        "DASHSCOPE_API_KEY",
        "PYTHONPATH",
        "API_PROXY_TARGET",
        "API_PROXY_ROUTES",
    }
    inherited = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(prefixes) and key not in private
    }
    return dict(
        inherited,
        SPRING_PROFILES_ACTIVE="dev",
        AGNO_TELEMETRY="false",
        MODEL_PROVIDER="local",
        **options,
    )


def events(log: Path, name: str):
    for line in log.read_text(encoding="utf-8").splitlines():
        if line.startswith("{"):
            row = json.loads(line)
            if row.get("event") == name:
                yield row


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def running(command, cwd: Path, port: int, log: Path, **options):
    with (
        log.open("wb") as output,
        subprocess.Popen(
            command, cwd=cwd, env=local_env(**options), stdout=output, stderr=subprocess.STDOUT
        ) as process,
    ):
        try:
            deadline = time.monotonic() + 90
            while process.poll() is None and time.monotonic() < deadline:
                try:
                    local_service(port)
                except (URLError, TimeoutError, ConnectionError):
                    time.sleep(0.25)
                    continue
                break
            else:
                raise RuntimeError(f"{cwd.name} 在端口 {port} 启动失败，退出码 {process.poll()}")
            yield
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=12)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise


def container_status(compose, *, timeout=120):
    status = json.loads(
        compose("ps", "-a", "--format", "json", "agent", capture=True, timeout=timeout)
    )
    if isinstance(status, list):
        [status] = status
    if not isinstance(status, dict):
        raise ValueError("缺少容器状态")
    return status


def report_deployment_failure(compose, stage):
    # 只输出固定枚举及退出码。状态与日志独立查询，失败时仍保留最初的验收异常。
    details = [f"部署演练失败 · {stage}"]
    with suppress(OSError, subprocess.SubprocessError, ValueError):
        status = container_status(compose, timeout=10)
        if status.get("State") in ("created", "running", "restarting", "paused", "exited", "dead"):
            details.append(status["State"])
        if type(status.get("ExitCode")) is int:
            details.append(f"退出码 {status['ExitCode']}")
    with suppress(OSError, subprocess.SubprocessError, ValueError):
        logs = compose(
            "logs",
            "--no-color",
            "--no-log-prefix",
            "--tail",
            "80",
            "agent",
            capture=True,
            timeout=10,
        )
        for line in reversed(logs.splitlines()):
            with suppress(json.JSONDecodeError, RecursionError):
                row = json.loads(line)
                match row:
                    case {
                        "event": str() as event,
                        "error_code": code,
                    } if code in DIAGNOSTIC_CODES.get(event, ()):
                        details.append(code)
                        break
    print(" · ".join(details), file=sys.stderr, flush=True)


COMPOSE_ACTIONS = ("config", "up", "ps", "logs", "down")


def compose_action(command: list[str]) -> str:
    """项目名和编排文件等选项之后才是子命令，按名称查找，不依赖固定位置。"""
    return next(arg for arg in command if arg in COMPOSE_ACTIONS)


class DeploymentFailureTest(unittest.TestCase):
    def test_latest_run_failure_uses_internal_log_code(self):
        for code in ("OUTPUT_VALIDATION_FAILED", "WORKFLOW_STEP_FAILED", "STREAM_INCOMPLETE"):
            with self.subTest(code=code), redirect_stderr(io.StringIO()) as errors:
                logs = "\n".join(
                    json.dumps({"event": "run.finished", "error_code": value, "text": "private"})
                    for value in ("RUN_TIMEOUT", code, "OUTPUT_INVALID", "PRIVATE_VALUE")
                )
                report_deployment_failure(Mock(side_effect=["{}", logs]), "接口验收")
                self.assertEqual(errors.getvalue().strip(), f"部署演练失败 · 接口验收 · {code}")

    def test_startup_failure_reports_safe_status_before_cleanup(self):
        failure = subprocess.CalledProcessError(1, ["docker", "compose", "up"])
        logs = (
            "private-raw\n"
            '{"event":"service.start_failed","error_code":"ENTRY_ID_INVALID","text":"private-body"}\n'
            '{"event":"service.start_failed","error_code":"PRIVATE_VALUE"}\n{'
        )
        calls = []

        def run(command, **options):
            action = compose_action(command)
            calls.append(action)
            if action == "up":
                raise failure
            if action in ("ps", "logs"):
                self.assertEqual(options["stdout"], subprocess.PIPE)
                self.assertEqual(options["stderr"], subprocess.PIPE)
            output = {"ps": '{"State":"exited","ExitCode":7,"Command":"private-cmd"}', "logs": logs}
            return subprocess.CompletedProcess(command, 0, stdout=output.get(action))

        errors = io.StringIO()
        with patch("subprocess.run", side_effect=run), redirect_stderr(errors):
            with self.assertRaises(subprocess.CalledProcessError) as caught:
                DeliveryTest().check_deployment(ROOT)
        self.assertIs(caught.exception, failure)
        self.assertEqual(calls, ["config", "up", "ps", "logs", "down"])
        report = errors.getvalue()
        for field in ("启动", "exited", "7", "ENTRY_ID_INVALID"):
            self.assertIn(field, report)
        self.assertNotIn("private", report.lower())

    def test_diagnostic_failure_keeps_original_exception_and_cleanup(self):
        failure = subprocess.TimeoutExpired(["docker", "compose", "up"], 900)
        errors = io.StringIO()
        steps = [
            subprocess.CompletedProcess([], 0),
            failure,
            OSError("private-status"),
            OSError("private-logs"),
            OSError("private-cleanup"),
        ]
        with patch("subprocess.run", side_effect=steps) as run, redirect_stderr(errors):
            with self.assertRaises(subprocess.TimeoutExpired) as caught:
                DeliveryTest().check_deployment(ROOT)
        self.assertIs(caught.exception, failure)
        actions = [compose_action(call.args[0]) for call in run.call_args_list]
        self.assertEqual(actions, ["config", "up", "ps", "logs", "down"])
        self.assertIn("清理", errors.getvalue())
        self.assertNotIn("private", errors.getvalue())


class DeliveryTest(HandbookFiles):
    @contextmanager
    def backend(self, root: Path, *, tracing=False, viewer=""):
        self.assertTrue(authorize(scan(root), "启动本机联调副本"))
        port = free_port()
        log = root / "backend/logs/service.log"
        log.parent.mkdir(exist_ok=True)
        with running(
            [*PYTHON, "app.main"],
            root / "backend",
            port,
            log,
            AGENT_HOST="127.0.0.1",
            AGENT_PORT=str(port),
            AGENT_LOG_LEVEL="INFO",
            AGENT_WORKBENCH_ENABLED="true",
            AGENT_LOG_ROOT=str(log.parent / "app"),
            AGENT_TRACE_ENABLED=str(tracing).lower(),
            AGENT_LOG_VIEWER_ENABLED=str(bool(viewer)).lower(),
            AGENT_TRACE_OVERVIEW_ENABLED=str(bool(viewer)).lower(),
            AGENT_TRACE_API_KEY=viewer,
            AGENT_TRACE_SAMPLE_RATE="1",
        ):
            self.assertEqual([row["port"] for row in events(log, "service.listening")], [port])
            self.assertEqual([row["port"] for row in events(log, "service.ready")], [port])
            yield port, log

    def verify(self, root: Path, port: int, *args: str, trace_key=""):
        subprocess.run(
            [*PYTHON, "tests", *args, "--port", str(port)],
            cwd=root,
            env=local_env(AGENT_TEST_TRACE_KEY=trace_key),
            timeout=300,
            check=True,
        )

    def test_current_project(self):
        # 只复制交付源码，使用当前工作区已安装的前端依赖及真实验收清单。
        root = copy_template(self.enterContext(tempfile.TemporaryDirectory()))
        wait = os.environ.get("AGENT_TEST_RUN_TIMEOUT", "").strip()
        options = ["--run-timeout", wait] if wait else []
        with self.backend(root) as (port, _):
            self.verify(ROOT, port, "platform", *options)

    def check_trace(self, root: Path, port: int, log: Path, batch: dict):
        request, entries, _ = local_service(port)
        dataset = root / "tests/evals/first_line.jsonl"
        case = json.loads(dataset.read_text(encoding="utf-8").splitlines()[0])
        with request(entries["first_line"]["json_path"], case["input"]) as response:
            correlation = response.headers["X-Correlation-ID"]
            self.assertTrue(correlation)
            run_id = response.headers["X-Run-ID"]
            self.assertTrue(run_id)
            self.assertNotEqual(run_id, correlation)
            self.assertEqual(json.load(response), case["expected"])
        matched = [
            row for row in events(log, "run.finished") if row["correlation_id"] == correlation
        ]
        self.assertEqual(len(matched), 1)
        self.assertEqual(matched[0]["run_id"], run_id)
        self.assertEqual(matched[0]["outcome"], "success")

        # SQLite Span 批量落库，命令行首次读取时可能仍在等待刷新。
        def trace_report(*flags):
            return json.loads(
                subprocess.check_output(
                    [*PYTHON, "app.core.trace_report", "--profile", "dev", *flags],
                    cwd=root / "backend",
                    env=local_env(),
                    timeout=60,
                )
            )

        deadline = time.monotonic() + 10
        while True:
            spans = trace_report("--correlation-id", correlation)
            if spans or time.monotonic() >= deadline:
                break
            time.sleep(0.25)
        self.assertTrue(
            any(
                span.get("correlation_id") == correlation
                and span["trace_id"] == matched[0]["trace_id"]
                and span.get("entry_id") == "first_line"
                and span.get("outcome") == "success"
                for span in spans
            ),
            "无法通过关联 ID 将成功日志与追踪对应",
        )
        runs = trace_report(
            "--list", "--entry-id", "first_line", "--protocol", "json", "--limit", "1"
        )
        [recent] = runs["items"]
        self.assertEqual(
            (recent["correlation_id"], recent["trace_id"]), (correlation, matched[0]["trace_id"])
        )
        summary = trace_report("--limit", "20", "--by-protocol", "--by-stage")
        [entry] = [
            row
            for row in summary["entries"]
            if row["entry_id"] == "first_line" and row["protocol"] == "json"
        ]
        [model] = [row for row in entry["stages"] if row["name"] == "model.finished"]
        self.assertEqual(model["calls"], entry["model_calls"])
        self.assertIsNone(model["input_tokens"])
        ids = [row["correlation_id"] for row in batch["cases"]]
        self.assertTrue(all(ids))
        cohort = trace_report("--overview", "--correlations", *ids)
        self.assertEqual(cohort["runs"], batch["passed"])
        self.assertEqual(cohort["matched"], len(ids))
        self.assertNotIn(correlation, {run["correlation_id"] for run in cohort["items"]})
        self.assertIsNone(cohort["totals"]["input_tokens"])
        print("通过 · 响应头、运行日志、运行列表、本机追踪和阶段汇总一致", flush=True)

    def check_gateway(self, port: int):
        supplied = uuid4().hex
        headers = {"X-Gateway-ID": supplied}
        with closing(HTTPConnection("127.0.0.1", port, timeout=10)) as client:
            client.request("GET", "/api/v1/catalog", headers=headers)
            with client.getresponse() as reply:
                self.assertEqual(reply.status, 200)
                gateway = reply.headers["X-Gateway-ID"]
                correlation = reply.headers["X-Correlation-ID"]
                self.assertRegex(gateway, r"^[a-f0-9]{32}$")
                self.assertNotEqual(gateway, supplied)
                self.assertTrue(correlation)
                reply.read()
            # 超过 Nginx 的 1 MiB 限制，在发送正文前被拒绝，后端没有响应头。
            headers.update({"Content-Length": str(1024**2 + 1), "Expect": "100-continue"})
            client.request("POST", "/api/v1/catalog", headers=headers)
            with client.getresponse() as reply:
                self.assertEqual(reply.status, 413)
                rejected = reply.headers["X-Gateway-ID"]
                self.assertRegex(rejected, r"^[a-f0-9]{32}$")
                self.assertNotIn(rejected, (supplied, gateway))
                self.assertNotIn("X-Correlation-ID", reply.headers)
        return gateway, correlation, rejected

    def check_page_routes(self, request):
        for path in ("/", "/console/playground", "/console/traces/" + "a" * 32,
                     "/console/logs", "/console/content-traces", "/app/example"):
            with self.subTest(page=path), request(path) as reply:
                self.assertEqual(reply.headers.get_content_type(), "text/html")
                self.assertIn(b'id="root"', reply.read())
        for path in ("/console/missing.js", "/app/missing.css", "/api/missing"):
            with self.assertRaises(HTTPError) as missing:
                request(path)
            with missing.exception as error:
                self.assertEqual(error.code, 404)
                self.assertNotIn(b'id="root"', error.read())

    def check_deployment(self, root: Path):
        port = free_port()
        # 仅本次手册演练使用临时查看令牌，配置通过标准输入传给 Compose。
        # 不读取开发者的凭据，也不把测试配置写进服务源码或镜像。
        trace_key = uuid4().hex
        env = local_env(AGENT_HTTP_PORT=str(port))
        environment = {
            "AGENT_REVISION": "handbook-build",
            "AGENT_CONFIG_REVISION": "handbook-config",
            "AGENT_WORKBENCH_ENABLED": "true",
            "AGENT_TRACE_ENABLED": "true",
            "AGENT_TRACE_OVERVIEW_ENABLED": "true",
            "AGENT_LOG_VIEWER_ENABLED": "true",
            "AGENT_CONTENT_TRACE_ENABLED": "true",
            "AGENT_TRACE_SAMPLE_RATE": "1",
            "AGENT_TRACE_API_KEY": trace_key,
        }
        overlay = json.dumps({"services": {"agent": {"environment": environment}}})
        project = "agno-rehearsal-" + uuid4().hex[:12]

        def compose(*args, timeout=120, capture=False):
            # 容器附加追踪编排，把追踪库保留到本机，验收时才能用查询命令核对。
            return subprocess.run(
                [
                    "docker",
                    "compose",
                    "-p",
                    project,
                    "-f",
                    "compose.yaml",
                    "-f",
                    "deploy/compose.tracing.yaml",
                    "-f",
                    "-",
                    *args,
                ],
                cwd=root,
                env=env,
                input=overlay,
                timeout=timeout,
                check=True,
                text=True,
                stdout=subprocess.PIPE if capture else None,
                stderr=subprocess.PIPE if capture else None,
            ).stdout

        compose("config", "--quiet")
        failed = False
        stage = "构建与启动"
        try:
            compose("up", "--build", "--wait", "--wait-timeout", "100", timeout=900)
            stage = "健康检查、网关与静态资源"
            request, _, _ = local_service(port)
            self.check_page_routes(request)
            gateway, correlation, rejected = self.check_gateway(port)
            with request("/home/index.html") as page:
                self.assertEqual(page.headers["Cache-Control"], "no-cache")
                assets = workbench_assets(page.read().decode("utf-8"))
            for path in assets:
                with request(path) as resource:
                    if path.startswith("/home/assets/") and path.endswith(".js"):
                        self.assertIn("immutable", resource.headers["Cache-Control"])
                    else:
                        self.assertEqual(resource.headers["Cache-Control"], "no-cache")
            # 不在镜像中放样例图片。固定路径即便首次未命中也必须重新校验。
            with self.assertRaises(HTTPError) as missing:
                request(f"/home/assets/{uuid4().hex}.svg")
            with missing.exception as error:
                self.assertEqual(error.code, 404)
                self.assertEqual(error.headers["Cache-Control"], "no-cache")
            stage = "接口与部署页面"
            self.verify(
                root, port, "platform", "--check-page", *HANDBOOK_ENTRIES, trace_key=trace_key
            )
            stage = "迁移契约"
            self.verify(root, port, "migration", "--compare", *MIGRATION_BASELINE)
            stage = "停止、日志关联与退出码"
            compose("stop")
            output = compose("logs", "--no-color", "--no-log-prefix", "agent", capture=True)
            rows = [json.loads(line) for line in output.splitlines() if line.startswith("{")]
            logs = list((root / "backend/logs/app/dev").glob("*/*.log"))
            self.assertTrue(logs, "应用日志没有持久化到宿主目录")
            for path in logs:
                self.assertRegex(path.name, r"^\d{4}-\d{2}-\d{2}-\d+\.log$")
                self.assertLessEqual(path.stat().st_size, 20 * 1024 * 1024)
                self.assertNotIn(trace_key.encode(), path.read_bytes())
            stored = [item for path in logs for item in events(path, "http.request.completed")]
            self.assertTrue(
                any(
                    r["correlation_id"] == correlation and r["gateway_id"] == gateway
                    for r in stored
                )
            )
            self.assertTrue(all(r["task_id"] and r["correlation_id"] for r in stored))
            for name in ("service.listening", "service.ready", "run.finished"):
                event = next(row for row in rows if row["event"] == name)
                self.assertEqual(event["revision"], environment["AGENT_REVISION"])
                self.assertEqual(event["config_revision"], environment["AGENT_CONFIG_REVISION"])
            linked = {
                row["event"]
                for row in rows
                if row.get("gateway_id") == gateway and row.get("correlation_id") == correlation
            }
            self.assertEqual(linked, {"proxy.response", "http.request.completed"})
            [denied] = [row for row in rows if row.get("gateway_id") == rejected]
            self.assertEqual((denied["event"], denied["status"]), ("proxy.response", 413))
            print("通过 · 网关与后端的访问日志可关联，413 仅有网关记录", flush=True)
            status = container_status(compose)
            self.assertEqual((status["State"], status["ExitCode"]), ("exited", 0))
            print("通过 · 容器正常退出", flush=True)
        except Exception:
            failed = True
            report_deployment_failure(compose, stage)
            raise
        finally:
            try:
                compose("down", "--rmi", "local")
            except (OSError, subprocess.SubprocessError):
                if not failed:
                    raise
                print(f"清理失败，请检查 Compose 项目 {project}", file=sys.stderr)

    def test_handbook_deployment(self):
        root = self.build_handbook()
        viewer = uuid4().hex
        with self.backend(root, tracing=True, viewer=viewer) as (port, log):
            preview = free_port()
            with running(
                ["node", "node_modules/vite/bin/vite.js", "preview", "--strictPort"],
                root / "frontend",
                preview,
                root / "backend/logs/preview.log",
                API_PROXY_TARGET=f"http://127.0.0.1:{port}",
                AGENT_PREVIEW_PORT=str(preview),
            ):
                self.check_page_routes(local_service(preview)[0])
            proxy = free_port()
            with running(
                ["node", "node_modules/vite/bin/vite.js", "--strictPort"],
                root / "frontend",
                proxy,
                root / "backend/logs/vite.log",
                API_PROXY_TARGET=f"http://127.0.0.1:{port}",
                AGENT_DEV_PORT=str(proxy),
            ):
                self.check_page_routes(local_service(proxy)[0])
                self.verify(root, proxy, "platform", *HANDBOOK_ENTRIES)
                self.verify(root, port, "eval", "first_line")
                batch = json.loads(
                    subprocess.check_output(
                        [
                            *PYTHON,
                            "tests",
                            "eval",
                            "first_line",
                            "--concurrency",
                            "2",
                            "--run-timeout",
                            "45",
                            "--port",
                            str(port),
                            "--report-json",
                        ],
                        cwd=root,
                        env=local_env(),
                        timeout=300,
                    )
                )
                self.check_trace(root, proxy, log, batch)
                self.verify(root, proxy, "migration", "--record", *MIGRATION_BASELINE)
        self.check_deployment(root)
