"""公开接口和独立调用的日志、Trace 出口。只使用合成内容和内存收集器。"""

import asyncio
import json
import logging
import runpy
import socket
import sys
import traceback
from dataclasses import replace
from io import StringIO

import httpx
import pytest
from agno.agent import Agent
from agno.models.openai import OpenAILike
from agno.utils.log import ColoredRichHandler, agent_logger, team_logger, workflow_logger
from openinference.instrumentation.agno import AgnoInstrumentor
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from probe import ProbeModel, agui, probe_spec, tool_team

from app import registry
from app.api.middleware import RequestMiddleware
from app.application import create_app
from app.core import config
from app.core.config import load_settings
from app.core.contracts import TextRequest
from app.core.observability import configure_agno_logging, log_event


async def test_gateway_id_links_http_logs_without_copying_credentials(config_root, service_logs):
    token = "b" * 32
    settings = load_settings(
        config_root, {"SPRING_PROFILES_ACTIVE": "test", "AGENT_API_KEY": token}
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(settings)), base_url="http://test"
    ) as client:
        headers = {"X-Gateway-ID": "a" * 32, "Authorization": "Bearer " + token}
        result = await client.get("/api/v1/catalog", headers=headers)
        assert result.status_code == 200 and "X-Gateway-ID" not in result.headers
        [record] = service_logs("http.request.completed")
        assert record["gateway_id"] == headers["X-Gateway-ID"]
        assert record["correlation_id"] == result.headers["X-Correlation-ID"]
        assert record["gateway_id"] != record["correlation_id"]
        for value, extra in [
            ("private-value", {}),
            (token, {}),
            ("c" * 32, {"Authorization": "Bearer " + "c" * 32}),
            ("d" * 32, {"X-Run-Key": "d" * 32}),
        ]:
            denied = await client.get("/api/v1/catalog", headers={"X-Gateway-ID": value, **extra})
            assert denied.status_code == 401
            assert "gateway_id" not in service_logs("auth.denied")[-1]


def test_initialization_failure_does_not_expose_config(monkeypatch, service_logs, caplog):
    def invalid_settings():
        raise ValueError("private-settings")

    monkeypatch.setattr(config, "load_settings", invalid_settings)
    with pytest.raises(RuntimeError, match="服务初始化失败") as failure:
        runpy.run_module("app.main")
    [row] = service_logs("service.start_failed")
    assert row["environment"] == "unknown"
    assert (row["error_code"], row["error_type"]) == ("INITIALIZATION_FAILED", "ValueError")
    assert "private-settings" not in caplog.text + "".join(
        traceback.format_exception(failure.value)
    )


@pytest.mark.parametrize(
    ("problem", "code", "hint"),
    [
        ("mapping", "ENTRY_INPUT_MAPPING_MISSING", "to_agent_input()"),
        ("duplicate", "ENTRY_DUPLICATE_ID", "ID"),
        ("bad_id", "ENTRY_ID_INVALID", "ID"),
        ("route", "ENTRY_ROUTE_CONFLICT", "路由"),
        ("output", "ENTRY_OUTPUT_INVALID", "输出"),
        ("import", "APP_IMPORT_FAILED", "导入"),
        ("factory", "ENTRY_SETUP_FAILED", "入口"),
    ],
)
def test_startup_classifies_failures_without_raw_messages(
    settings, monkeypatch, service_logs, caplog, problem, code, hint
):
    class Choice(TextRequest):
        part: str

    def broken_factory(model, **kwargs):
        if problem == "output":
            component = entry.factory(model, **kwargs)
            if kwargs.get("streaming"):
                component.id = "private-output"
            return component
        raise ValueError("private-factory")

    monkeypatch.setattr(config, "load_settings", lambda: settings)
    for name in ("", "httpx", "httpcore"):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "level", logger.level)
    for source in (agent_logger, team_logger, workflow_logger):
        monkeypatch.setattr(source, "handlers", list(source.handlers))
    monkeypatch.setattr(logging.getLogger("uvicorn.error"), "filters", [])
    entry = probe_spec()
    if problem == "import":
        monkeypatch.setitem(sys.modules, "app.application", None)
    elif problem == "mapping":
        monkeypatch.setattr(registry, "ENTRIES", (replace(entry, request=Choice),))
    elif problem == "duplicate":
        monkeypatch.setattr(registry, "ENTRIES", (entry, entry))
    elif problem == "bad_id":
        monkeypatch.setattr(registry, "ENTRIES", (probe_spec("private-id"),))
    elif problem == "route":
        monkeypatch.setattr(registry, "ENTRIES", (replace(entry, json_path="/metrics"),))
    else:
        monkeypatch.setattr(registry, "ENTRIES", (replace(entry, factory=broken_factory),))
    with pytest.raises(RuntimeError, match="服务初始化失败") as failure:
        runpy.run_module("app.main")
    [row] = service_logs("service.start_failed")
    assert row["error_code"] == code
    assert hint in str(failure.value)
    assert "private-" not in caplog.text + "".join(traceback.format_exception(failure.value))


def test_busy_port_never_reports_ready(settings, monkeypatch, service_logs):
    for name in ("", "httpx", "httpcore", "uvicorn.error", "uvicorn.access", "uvicorn.asgi"):
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "level", logger.level)
        monkeypatch.setattr(logger, "handlers", list(logger.handlers))
        monkeypatch.setattr(logger, "filters", list(logger.filters))
    for source in (agent_logger, team_logger, workflow_logger):
        monkeypatch.setattr(source, "handlers", list(source.handlers))
    monkeypatch.setattr(registry, "ENTRIES", ())
    with socket.create_server(("127.0.0.1", 0)) as busy:
        port = busy.getsockname()[1]
        options = settings.model_copy(update={"port": port, "log_level": "INFO", "revision": "r1"})
        monkeypatch.setattr(config, "load_settings", lambda: options)
        with pytest.raises(SystemExit) as failure:
            runpy.run_module("app.main", run_name="__main__")
        assert failure.value.code != 0
    assert not service_logs("service.ready")
    assert not service_logs("service.listening")
    [row] = service_logs("service.start_failed")
    assert (row["port"], row["error_code"]) == (port, "PORT_IN_USE")
    assert row["revision"] == "r1"


def test_standalone_factory_scrubs_child_diagnostics(monkeypatch):
    output = StringIO()
    monkeypatch.setattr(agent_logger, "handlers", [logging.StreamHandler(output)])
    probe_spec().factory(ProbeModel())
    logging.getLogger("agno.child").error("private-model\n%s", "private-argument")
    assert "private-" not in output.getvalue()
    assert json.loads(output.getvalue())["event"] == "sdk.diagnostic"


@pytest.mark.parametrize("request_id", [None, "mapping-01"])
async def test_unhandled_mapping_failure_is_correlated(
    settings, monkeypatch, service_logs, caplog, request_id
):
    class BrokenInput(TextRequest):
        def to_agent_input(self) -> str:
            raise ValueError("private-mapping")

    monkeypatch.setattr(registry, "ENTRIES", (replace(probe_spec(), request=BrokenInput),))
    transport = httpx.ASGITransport(app=create_app(settings), raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        headers = {"X-Correlation-ID": request_id} if request_id else {}
        reply = await client.post("/api/probe", json={"text": "private-input"}, headers=headers)
    assert reply.status_code == 500
    [failed] = service_logs("http.request.failed")
    assert reply.headers["x-correlation-id"] == failed["correlation_id"]
    if request_id:
        assert failed["correlation_id"] == request_id
    assert (failed["status"], failed["route"], failed["error_type"]) == (
        500,
        "/api/probe",
        "ValueError",
    )
    assert reply.json()["detail"]["code"] == "internal_error"
    assert "private-" not in caplog.text + reply.text
    assert not service_logs("run.started")


async def test_transport_failure_after_headers_does_not_log_success(settings, service_logs, caplog):
    async def broken_transport(message):
        if message["type"] == "http.response.body":
            raise OSError("private-connection")

    async def stream(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"private-contents"})

    scope = {"type": "http", "path": "/stream", "method": "POST", "headers": []}
    middleware = RequestMiddleware(stream, settings, {})
    with pytest.raises(OSError):
        await middleware(scope, None, broken_transport)
    assert not service_logs("http.request.completed")
    [failed] = service_logs("http.request.failed")
    assert (failed["status"], failed["error_type"]) == (200, "OSError")
    assert "private-" not in caplog.text


def test_server_emits_one_json_line_per_agno_diagnostic(monkeypatch):
    output = StringIO()
    monkeypatch.setattr(logging.getLogger("uvicorn.error"), "filters", [])
    sources = (agent_logger, team_logger, workflow_logger)
    for source in sources:
        monkeypatch.setattr(source, "handlers", list(source.handlers))
    configure_agno_logging(stream=output)
    configure_agno_logging()
    for source in (*sources, logging.getLogger("agno.child")):
        source.error("private-model\n%s", "private-argument")
    assert "private-" not in output.getvalue()
    diagnostics = [json.loads(line) for line in output.getvalue().splitlines()]
    assert len(diagnostics) == 4
    assert all(row["event"] == "sdk.diagnostic" and row["level"] == "ERROR" for row in diagnostics)


def test_standalone_uses_json_and_keeps_host_handlers(monkeypatch, capsys):
    host = StringIO()
    custom = logging.StreamHandler(host)
    previous = type(
        ColoredRichHandler.__name__,
        (logging.StreamHandler,),
        {"__module__": ColoredRichHandler.__module__},
    )
    for source in (agent_logger, team_logger, workflow_logger):
        monkeypatch.setattr(source, "handlers", [previous(), ColoredRichHandler(), custom])
    configure_agno_logging()
    configure_agno_logging()
    for source in (agent_logger, team_logger, workflow_logger):
        source.error("private-model")
    out, err = capsys.readouterr()
    assert "private-" not in out + err + host.getvalue()
    assert len(host.getvalue().splitlines()) == 3
    assert [json.loads(line)["event"] for line in (out + err).splitlines()] == [
        "sdk.diagnostic"
    ] * 3


def test_handler_failure_never_prints_original_exception(monkeypatch, capsys):
    for source in (agent_logger, team_logger, workflow_logger):
        monkeypatch.setattr(source, "handlers", list(source.handlers))
    monkeypatch.setattr(logging.getLogger("uvicorn.error"), "filters", [])
    output = StringIO()
    configure_agno_logging(stream=output)
    output.close()
    try:
        raise RuntimeError("private-trace")
    except RuntimeError:
        agent_logger.exception("private-argument")
    out, err = capsys.readouterr()
    assert "private-" not in out + err
    assert json.loads(err)["event"] == "sdk.write_failed"


def test_server_does_not_repeat_raw_asgi_errors(caplog, monkeypatch):
    source = logging.getLogger("uvicorn.error")
    monkeypatch.setattr(source, "filters", [])
    for sdk in (agent_logger, team_logger, workflow_logger):
        monkeypatch.setattr(sdk, "handlers", list(sdk.handlers))
    configure_agno_logging(stream=StringIO())
    try:
        raise ValueError("private-asgi-error")
    except ValueError:
        source.exception("request failed %s", "private-argument")
    assert "private-" not in caplog.text
    assert json.loads(caplog.records[-1].message)["event"] == "sdk.diagnostic"


@pytest.mark.parametrize("direct_stream", [True, False])
async def test_existing_instrumentor_cannot_export_payloads(
    settings, monkeypatch, caplog, service_logs, direct_stream
):
    provider = TracerProvider(shutdown_on_exit=False)
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = AgnoInstrumentor()
    instrumentor.instrument(tracer_provider=provider)
    try:
        # 先确认真实插桩有效，避免把未安装插桩误判为脱敏成功。
        await Agent(model=ProbeModel(), telemetry=False).arun("control")
        assert exporter.get_finished_spans()
        exporter.clear()
        with provider.get_tracer("isolation").start_as_current_span("incoming") as parent:
            await probe_spec().factory(ProbeModel()).arun("private-direct", user_id="private-user")
            if direct_stream:
                agent = probe_spec().factory(ProbeModel())
                events = [
                    event
                    async for event in agent.arun(
                        "private-direct-stream", stream=True, stream_events=True
                    )
                ]
                assert events[-1].event == agent.event_family.run_completed
            monkeypatch.setattr(registry, "ENTRIES", (probe_spec(),))
            app = create_app(settings)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                reply = await client.post(
                    "/api/probe",
                    json={"text": "private-http", "biz_id": "private-user"},
                )
                assert reply.status_code == 200
                assert instrumentor.is_instrumented_by_opentelemetry
                reply = await client.post(
                    "/api/probe/agui",
                    json=agui(
                        "private-stream", thread_id="private-thread", run_id="private-raw-id"
                    ),
                )
                assert "RUN_FINISHED" in reply.text and "private-raw-id" in reply.text
        assert [span.name for span in exporter.get_finished_spans()] == ["incoming"]
        assert not service_logs("tracing.agno_disabled")
        assert instrumentor.is_instrumented_by_opentelemetry
        await Agent(model=ProbeModel(), telemetry=False).arun("host-after")
        assert len(exporter.get_finished_spans()) > 1
        summaries = service_logs("run.finished")
        assert len(summaries) == 3 + int(direct_stream)
        assert all(row["outcome"] == "success" for row in summaries)
        context = parent.get_span_context()
        for row in summaries:
            assert row["trace_id"] == f"{context.trace_id:032x}"
            assert row["span_id"] == f"{context.span_id:016x}"
        assert "private-" not in caplog.text
    finally:
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
        provider.shutdown()


async def test_only_safe_fields_reach_log_handlers(
    settings, monkeypatch, caplog, capsys, service_logs
):
    monkeypatch.setattr(registry, "ENTRIES", (probe_spec(),))
    app = create_app(settings)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        missing = await client.get("/private-path?message=private-query")
        assert missing.status_code == 404
        assert service_logs("http.request.rejected")[0]["route"] == "unmatched"
    log_event(
        "service.ready",
        user_id="private-user",
        authorization="private-auth",
        messages=["private-prompt"],
        output="private-model",
        detail="private-exception",
        tool_args={"value": "private-tool"},
        environment="test",
    )
    [ready] = service_logs("service.ready")
    assert ready["environment"] == "test"
    for name in ("agno.os.interfaces.agui.router", "openai._base_client"):
        try:
            raise RuntimeError("private-trace")
        except RuntimeError:
            logging.getLogger(name).exception("error %s", "private-argument")
    out, err = capsys.readouterr()
    assert "private-" not in caplog.text + out + err
    [diagnostic] = [r for r in caplog.records if r.name == "openai._base_client"]
    assert json.loads(diagnostic.message)["event"] == "sdk.diagnostic"
    assert diagnostic.exc_info is None


@pytest.mark.parametrize("enabled", [False, True])
async def test_empty_service_logs_startup_and_optional_probes(
    config_root, monkeypatch, service_logs, enabled
):
    env = {"AGENT_LOG_HEALTH_CHECKS": "true"} if enabled else {}
    settings = load_settings(config_root, env)
    monkeypatch.setattr(registry, "ENTRIES", ())
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        for path in ("/api/health", "/health"):
            assert (await client.get(path)).status_code == 200
        assert (await client.get("/api/v1/catalog")).json() == []
    assert len(service_logs("service.starting")) == 1
    [ready] = service_logs("service.ready")
    assert ready["port"] == settings.port
    assert (ready["entry_count"], ready["environment"], ready["provider"]) == (
        0,
        "dev",
        "local",
    )
    assert len(service_logs("service.stopping")) == 1
    requests = service_logs("http.request.completed")
    expected = ["/api/health", "/health", "/api/v1/catalog"] if enabled else ["/api/v1/catalog"]
    assert [row["route"] for row in requests] == expected
    assert not service_logs("run.started") and not service_logs("run.finished")


async def test_custom_agno_model_uses_run_metrics(service_logs):
    def respond(request):
        return httpx.Response(
            200,
            json={
                "id": "chat",
                "model": "external",
                "object": "chat.completion",
                "created": 123,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": '{"value":"ok"}'},
                    }
                ],
                "usage": {
                    "prompt_tokens": 11,
                    "completion_tokens": 4,
                    "total_tokens": 15,
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as http:
        # 允许调用者将原生 Agno 模型传给公共工厂，无须继承项目的模型适配。
        model = OpenAILike(
            id="external",
            base_url="https://unit-test.invalid/v1",
            api_key="synthetic",
            http_client=http,
        )
        result = await probe_spec().factory(model).arun("合成输入")
        assert result.content.value == "ok"
    [summary] = service_logs("run.finished")
    assert (summary["input_tokens"], summary["output_tokens"]) == (11, 4)


async def test_failed_details_are_logged_at_warning(settings, monkeypatch, service_logs):
    # 失败的明细按 WARNING 输出，默认级别下不必开 DEBUG 就能看到出错的环节。成功的明细仍只在 DEBUG。
    def lookup(agent, value):
        # 第二个成员收到可恢复的错误，整次运行仍然成功。
        if agent.id == "reader_b":
            raise ValueError("private-tool-detail")
        return "synthetic-result"

    monkeypatch.setattr(registry, "ENTRIES", (tool_team(lookup, []),))
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        reply = await client.post("/api/group", json={"text": "synthetic-body"})
        assert reply.status_code == 200
    tools = service_logs("tool.finished")
    [failed] = [row for row in tools if row["outcome"] == "error"]
    assert (failed["level"], failed["tool_name"], failed["component_id"]) == (
        "WARNING",
        "lookup",
        "reader_b",
    )
    # 默认级别下只出现失败的明细，且不含工具抛出的原文。
    assert [row for row in tools if row["outcome"] == "success"] == []
    assert "private-tool-detail" not in json.dumps(tools, ensure_ascii=False)
    [result] = service_logs("run.finished")
    assert result["outcome"] == "success" and result["tool_errors"] == 1


async def test_abandoned_stream_does_not_capture_the_next_run(service_logs):
    stream = probe_spec().factory(ProbeModel(), streaming=True).arun(input="first")
    await anext(stream)
    # 流式生成器可能由服务器的另一任务关闭。调用方不应继承它的采集上下文。
    await asyncio.create_task(stream.aclose())
    await probe_spec().factory(ProbeModel()).arun("second")
    cancelled, success = service_logs("run.finished")
    assert (cancelled["outcome"], success["outcome"]) == ("cancelled", "success")
    assert cancelled["run_id"] != success["run_id"]
