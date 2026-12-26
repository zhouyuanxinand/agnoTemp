"""内容级追踪：Agno 插桩生成记录，平台并入用量并提供查询。"""

import json
import sqlite3
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from shutil import copytree
from threading import get_ident
from types import SimpleNamespace

import httpx
import pytest
import yaml
from agno.agent import Agent
from agno.models.response import ModelResponse
from agno.workflow import Step, StepInput, StepOutput
from openinference.instrumentation.agno import AgnoInstrumentor
from opentelemetry import trace as trace_api
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from probe import (
    ProbeModel,
    ProbeRequest,
    ProbeResult,
    agui,
    finish,
    probe_spec,
    tool_team,
    workflow,
)
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from app import registry
from app.agents.factory import AgentSpec, build_structured_agent
from app.application import create_app
from app.core import tracing
from app.core.config import APP_DIR, load_settings

VIEW_KEY = "trace-reviewer-token"
VIEW_HEADERS = {"Authorization": f"Bearer {VIEW_KEY}"}


async def view(client, path, **kwargs):
    response = await client.get(path, headers=VIEW_HEADERS, **kwargs)
    assert response.headers["cache-control"] == "no-store"
    return response


class Count(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    value: int = Field(gt=0)


class InvalidModel(ProbeModel):
    # Agno 正常返回，但内容不满足输出约定。失败发生在平台校验最终结果时，晚于 Agno 的根环节。
    def invoke(self, messages, **kwargs) -> ModelResponse:
        return ModelResponse(role="assistant", content='{"value":0}')


def fetch(value: str) -> str:
    """本地模型用到的查询工具。"""
    return "synthetic-result"


class ToolModel(ProbeModel):
    # 第一轮申请调用工具，第二轮根据工具结果回答，与 Agno 的工具循环一致。
    def invoke(self, messages, **kwargs) -> ModelResponse:
        results = [m.get_content_string() for m in messages if m.role == "tool"]
        if results:
            return ModelResponse(role="assistant", content='{"value":"synthetic-result"}')
        call = {
            "id": "call-1",
            "type": "function",
            "function": {"name": "fetch", "arguments": '{"value":"synthetic-arg"}'},
        }
        return ModelResponse(role="assistant", tool_calls=[call])


def tool_spec() -> AgentSpec:
    def factory(model, *, streaming=False):
        return build_structured_agent(
            model,
            agent_id="probe",
            name="协议探针",
            output_schema=ProbeResult,
            streaming=streaming,
            instructions="仅返回约定的结构。",
            tools=(fetch,),
            tool_call_limit=1,
        )

    return AgentSpec(factory, ToolModel, ProbeRequest, "验证本地模型的工具循环")


def every_node(tree) -> list:
    # 同名的模型环节会出现多次，这里按出现顺序全部保留。
    def visit(node):
        yield node
        for child in node.get("spans") or []:
            yield from visit(child)

    return [node for root in tree["tree"] for node in visit(root)]


@pytest.fixture
def options(tmp_path):
    root = tmp_path / "app"
    copytree(APP_DIR / "resources", root / "resources")

    def configured(**env):
        return load_settings(
            root,
            {
                "AGENT_TRACE_ENABLED": "true",
                "AGENT_CONTENT_TRACE_ENABLED": "true",
                "AGENT_TRACE_API_KEY": VIEW_KEY,
                "AGENT_TRACE_SAMPLE_RATE": "1",
                **env,
            },
        )

    return configured


@asynccontextmanager
async def running(settings, monkeypatch, *entries):
    monkeypatch.setattr(registry, "ENTRIES", entries)
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield app, client


def lookup(agent: Agent, value: str) -> str:
    """查询一次，第二个成员收到可恢复的错误。"""
    if agent.id == "reader_b":
        raise ValueError("synthetic-error")
    return "synthetic-result"


def flatten(tree):
    nodes = {}

    def visit(node):
        nodes.setdefault((node["name"], node["status"]), node)
        for child in node.get("spans") or []:
            visit(child)

    for root in tree["tree"]:
        visit(root)
    return nodes


async def test_content_trace_keeps_tool_io_and_usage(options, monkeypatch, service_logs):
    settings = options(AGENT_REVISION="build-1", AGENT_CONFIG_REVISION="cfg.2")
    async with running(settings, monkeypatch, tool_team(lookup, [])) as (_, client):
        reply = await client.post(
            "/api/group",
            json={"text": "synthetic-body"},
            headers={"X-Correlation-ID": "content-01"},
        )
        assert reply.status_code == 200
        found = await view(client, "/api/v1/traces/lookup", params={"correlation_id": "content-01"})
        assert found.status_code == 200
        usage = found.json()
        assert usage["trace_id"] and usage["run_id"]
        assert (usage["revision"], usage["config_revision"]) == ("build-1", "cfg.2")
        assert usage["entry_id"] == "group" and usage["correlation_id"] == "content-01"
        assert (usage["input_tokens"], usage["output_tokens"], usage["model_calls"]) == (16, 8, 8)
        assert (usage["tool_calls"], usage["tool_errors"]) == (3, 1)
        assert usage["tool_limit_rejections"] == 2
        detail = await view(client, f"/traces/{usage['trace_id']}")
        assert detail.status_code == 200
        tree = detail.json()
        assert service_logs("run.finished")[0]["outcome"] == "success" and tree["status"] == "OK"
        assert tree["run_id"] == usage["run_id"]
        assert tree["input"] == "synthetic-body" and tree["error_count"] == 1
        nodes = flatten(tree)
        assert nodes[("lookup", "OK")]["output"] == "synthetic-result"
        assert ("lookup", "ERROR") in nodes
        assert nodes[("lookup", "OK")]["type"] == "TOOL"
        delegated = json.loads(nodes[("delegate_task_to_members", "OK")]["input"])
        assert delegated == {"task": "private-task"}
        listed = await view(client, "/traces", params={"run_id": usage["run_id"], "status": "OK"})
        assert [item["trace_id"] for item in listed.json()["data"]] == [usage["trace_id"]]
        by_trace = await view(
            client, "/api/v1/traces/usage", params={"trace_id": usage["trace_id"]}
        )
        assert by_trace.status_code == 200 and by_trace.json() == usage
    assert settings.content_trace_file.is_file()
    # 内容只进入追踪库，运行日志仍然只有元数据。
    assert "synthetic-body" not in json.dumps(service_logs("run.finished"))
    assert "private-task" not in json.dumps(service_logs("tool.finished"))


async def test_console_lists_content_without_fetching_span_payloads(options, monkeypatch):
    settings = options(AGENT_API_KEY="service-only")
    path = "/api/v1/traces/summaries"
    access = {"Authorization": "Bearer service-only"}
    async with running(settings, monkeypatch, probe_spec()) as (app, client):
        assert (await client.get(path, headers=access)).status_code == 401
        for index in range(2):
            data = {"text": f"synthetic-{index}", "biz_id": "private-user"}
            assert (await client.post("/api/probe", json=data, headers=access)).status_code == 200
        native = (await view(client, "/traces")).json()["data"]
        assert len(native) == 2 and native[0]["input"] == "synthetic-1"
        # 列表仍提供筛选和翻页，但不应逐条取整棵调用树。
        monkeypatch.setattr(
            app.state.trace_store, "get_spans", lambda **_: pytest.fail("列表读取了正文")
        )
        for page in (1, 2):
            result = await view(client, path, params={"page": page, "limit": 1, "status": "OK"})
            assert result.status_code == 200
            assert "synthetic-" not in result.text and "private-user" not in result.text
            [row] = result.json()["data"]
            assert row["trace_id"] == native[page - 1]["trace_id"]
            assert row["total_spans"] == native[page - 1]["total_spans"]
            assert result.json()["meta"]["total_pages"] == 2
        assert (await view(client, path, params={"status": "ERROR"})).json()["data"] == []
        assert (
            await view(client, path, params={"start_time": "2099-01-01T08:00:00+08:00"})
        ).json()["data"] == []
        for invalid in ({"limit": 101}, {"start_time": "2026-01-01T00:00:00"}):
            assert (await view(client, path, params=invalid)).status_code == 422


@pytest.mark.parametrize("token", ["configured-token-0123456789abcdef", "abc123"])
async def test_configured_credentials_never_reach_the_trace_store(options, monkeypatch, token):
    settings = options(AGENT_API_KEY=token)
    calls = []

    def lookup(agent: Agent, value: str) -> str:
        calls.append(agent.id)
        if agent.id == "reader_b":
            raise ValueError(f"private-exception {token} {VIEW_KEY}")
        return f"result {token} {VIEW_KEY}"

    async with running(settings, monkeypatch, tool_team(lookup, [])) as (_, client):
        headers = {"Authorization": f"Bearer {token}", "X-Correlation-ID": "secret-01"}
        assert (
            await client.post("/api/group", json={"text": token}, headers=headers)
        ).status_code == 200
        assert sorted(calls) == ["reader_a", "reader_b"]
        found = await view(client, "/api/v1/traces/lookup", params={"correlation_id": "secret-01"})
        assert found.status_code == 200 and found.json()["tool_errors"] == 1
        detail = await view(client, f"/traces/{found.json()['trace_id']}")
        assert detail.status_code == 200 and "[REDACTED]" in detail.text
        nodes = flatten(detail.json())
        assert "[REDACTED]" in nodes[("lookup", "OK")]["output"]
        assert nodes[("lookup", "ERROR")]["error"] == "执行失败"
        listed = await view(client, "/traces")
        for value in (token, VIEW_KEY):
            assert value not in detail.text and value not in listed.text
    for suffix in ("", "-wal", "-journal"):
        path = settings.content_trace_file.with_name(settings.content_trace_file.name + suffix)
        if path.exists():
            data = path.read_bytes()
            assert token.encode() not in data and VIEW_KEY.encode() not in data


async def test_compatible_model_spans_keep_tokens_but_not_the_key(options, monkeypatch, tmp_path):
    # 用模拟传输代替真实的 OpenAI 兼容接口，不产生外部调用。
    key = "sk-synthetic-compatible-0123456789"
    folder = tmp_path / "app" / "config"
    folder.mkdir(parents=True)
    (folder / "dev.openai.local.yml").write_text(
        yaml.safe_dump(
            {"base_url": "https://unit-test.invalid/v1/", "model": "chat-model", "api_key": key}
        ),
        encoding="utf-8",
    )
    settings = options(MODEL_PROVIDER="openai")
    content = json.dumps({"value": "结构化结果"})

    def respond(request):
        assert request.headers["X-Correlation-ID"] == "model-01"
        return httpx.Response(
            200,
            json={
                "id": "chat",
                "model": "chat-model",
                "created": 123,
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": content},
                    }
                ],
                "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15},
            },
        )

    spec = probe_spec()

    def factory(model, **kwargs):
        model.http_client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
        return spec.factory(model, **kwargs)

    async with running(settings, monkeypatch, replace(spec, factory=factory)) as (_, client):
        run = await client.post(
            "/api/probe", json={"text": "synthetic-body"}, headers={"X-Correlation-ID": "model-01"}
        )
        assert run.status_code == 200
        found = await view(client, "/api/v1/traces/lookup", params={"correlation_id": "model-01"})
        assert found.status_code == 200
        usage = found.json()
        assert (usage["input_tokens"], usage["output_tokens"]) == (11, 4)
        assert (usage["model_calls"], usage["metered_calls"]) == (1, 1)
        detail = await view(client, f"/traces/{usage['trace_id']}")
        nodes = flatten(detail.json())
        # 模型环节由插桩按真实的模型调用生成，输入提示词与模型输出都保留在追踪库中。
        [model_node] = [node for (name, _), node in nodes.items() if node["type"] == "LLM"]
        [message] = json.loads(model_node["output"])
        assert json.loads(message["content"]) == {"value": "结构化结果"}
        assert key not in detail.text + found.text
    for path in (
        settings.content_trace_file,
        settings.content_trace_file.with_name(settings.content_trace_file.name + "-wal"),
    ):
        if path.exists():
            assert key.encode() not in path.read_bytes()


async def test_streaming_keeps_instrumentor_when_content_tracing_enabled(
    options, monkeypatch, service_logs
):
    async with running(options(), monkeypatch, probe_spec()) as (_, client):
        reply = await client.post(
            "/api/probe/agui",
            json=agui("synthetic-stream"),
            headers={"X-Correlation-ID": "stream-01"},
        )
        assert "RUN_FINISHED" in reply.text
        # 从时间轴直达内容详情，不应依赖先打开列表或按请求 ID 查询来刷新批次。
        trace_id = service_logs("run.finished")[0]["trace_id"]
        detail = await view(client, "/traces/" + trace_id)
        assert detail.status_code == 200 and detail.json()["trace_id"] == trace_id
        found = await view(client, "/api/v1/traces/lookup", params={"correlation_id": "stream-01"})
        assert found.status_code == 200 and found.json()["entry_id"] == "probe"
        # AG-UI 回传原标识，追踪与运行日志只保留 UUID。
        assert '"run"' in reply.text
        assert found.json()["trace_id"] == trace_id
        assert "run_id" not in detail.json() and "run_id" not in found.json()
        assert "run_id" not in service_logs("run.finished")[0]
    assert service_logs("tracing.agno_disabled") == []


async def test_disabled_tracing_records_no_content(options, monkeypatch):
    settings = options(AGENT_TRACE_ENABLED="false")
    async with running(settings, monkeypatch, probe_spec()) as (_, client):
        assert (await client.post("/api/probe", json={"text": "synthetic-body"})).status_code == 200
        assert (await view(client, "/traces")).status_code == 404
        lookup_reply = await view(
            client, "/api/v1/traces/lookup", params={"correlation_id": "any-01"}
        )
        assert lookup_reply.status_code == 404
        # 未启用时的 404 不带这一标识，前端据此说明如何开启，而不是提示「没有找到」。
        assert lookup_reply.headers.get("X-Error-Code") != "TRACE_NOT_FOUND"
    assert not settings.content_trace_file.exists()


@pytest.mark.parametrize(
    "env", [{}, {"AGENT_TRACE_ENABLED": "true"}, {"AGENT_TRACE_API_KEY": VIEW_KEY}]
)
async def test_metadata_does_not_opt_in_to_content(tmp_path, monkeypatch, env):
    root = tmp_path / "app"
    copytree(APP_DIR / "resources", root / "resources")
    settings = load_settings(root, env)
    assert settings.trace_enabled and not settings.content_trace_enabled
    async with running(settings, monkeypatch, probe_spec()) as (app, client):
        assert app.state.trace_store is None
        assert (
            await client.post("/api/probe", json={"text": "synthetic-default"})
        ).status_code == 200
        assert (await view(client, "/traces")).status_code == 404
        assert (await view(client, "/api/v1/traces/summaries")).status_code == 404
    assert settings.trace_file.is_file() and not settings.content_trace_file.exists()


async def test_explicit_content_with_and_without_viewer(options, monkeypatch):
    settings = options(AGENT_TRACE_API_KEY="", SPRING_PROFILES_ACTIVE="test")
    async with running(settings, monkeypatch, probe_spec()) as (app, client):
        assert app.state.trace_store is not None
        reply = await client.post(
            "/api/probe",
            json={"text": "synthetic-default"},
            headers={"X-Correlation-ID": "default-01"},
        )
        assert reply.status_code == 200
        assert (await client.get("/traces")).status_code == 404
        assert (await client.get("/api/v1/traces/summaries")).status_code == 404
        assert (await client.get("/api/v1/traces/lookup")).status_code == 404
    assert settings.trace_file.is_file() and settings.content_trace_file.is_file()
    assert settings.content_trace_file == settings.trace_file.with_name("test-content.db")
    async with running(options(SPRING_PROFILES_ACTIVE="test"), monkeypatch, probe_spec()) as (
        _,
        client,
    ):
        found = await view(client, "/api/v1/traces/lookup", params={"correlation_id": "default-01"})
        assert found.status_code == 200 and found.json()["entry_id"] == "probe"


@pytest.mark.parametrize("fails", [False, True])
async def test_workflow_final_metrics_match_log_across_protocols(
    options, monkeypatch, service_logs, fails
):
    def complete(step_input: StepInput) -> StepOutput:
        return StepOutput(success=False, content="failed") if fails else finish(step_input)

    entry = workflow(
        Step(name="prepare", executor=finish),
        Step(name="complete", executor=complete, max_retries=0),
    )
    async with running(options(), monkeypatch, entry) as (_, client):
        for path, body in (
            ("/api/pipe/events", {"json": {"text": "synthetic"}}),
            ("/api/pipe", {"json": {"text": "synthetic"}}),
            ("/workflows/pipe/runs", {"data": {"message": "synthetic", "stream": "true"}}),
            ("/workflows/pipe/runs", {"data": {"message": "synthetic", "stream": "false"}}),
        ):
            reply = await client.post(path, **body)
            cid = reply.headers["X-Correlation-ID"]
            log = service_logs("run.finished")[-1]
            assert log["correlation_id"] == cid
            assert (log["workflow_steps"], log["step_errors"]) == (2, int(fails))
            found = await view(client, "/api/v1/traces/lookup", params={"correlation_id": cid})
            assert found.status_code == 200
            usage = found.json()
            assert usage.get("outcome", "success") == log["outcome"]
            for key in ("trace_id", "duration_ms", "workflow_steps", "step_errors"):
                assert usage[key] == log[key], (path, key)
            detail = (await view(client, "/traces/" + usage["trace_id"])).json()
            assert detail["status"] == ("ERROR" if fails else "OK")
            if fails:
                assert usage["error_code"] == "WORKFLOW_STEP_FAILED"
                assert ("run.failed", "ERROR") in flatten(detail)
            else:
                assert json.loads(detail["output"]) == {"value": "synthetic"}


async def test_direct_call_has_usage_without_request_id(options, monkeypatch, service_logs):
    settings = options()
    async with running(settings, monkeypatch, probe_spec()) as (_, client):
        [entry] = registry.build_registry(settings)
        await entry.component.arun("synthetic")
        [trace] = (await view(client, "/traces")).json()["data"]
        usage = await view(client, "/api/v1/traces/usage", params={"trace_id": trace["trace_id"]})
        data = usage.json()
        assert data["protocol"] == "python" and "correlation_id" not in data
        assert data["model_calls"] == 1
        assert data["duration_ms"] == service_logs("run.finished")[0]["duration_ms"]


async def test_failed_run_is_marked_in_the_trace(options, monkeypatch):
    entry = replace(probe_spec(schema=Count), local_type=InvalidModel)
    async with running(options(), monkeypatch, entry) as (_, client):
        reply = await client.post(
            "/api/probe",
            json={"text": "synthetic-invalid"},
            headers={"X-Correlation-ID": "invalid-01"},
        )
        assert reply.headers["X-Error-Code"] == "OUTPUT_INVALID"
        usage = (
            await view(client, "/api/v1/traces/lookup", params={"correlation_id": "invalid-01"})
        ).json()
        # 用量记录并入最终的运行结果、失败类别和总耗时。
        assert (usage["outcome"], usage["error_code"], usage["error_type"]) == (
            "error",
            "OUTPUT_VALIDATION_FAILED",
            "ValidationError",
        )
        assert usage["duration_ms"] > 0
        detail = (await view(client, f"/traces/{usage['trace_id']}")).json()
        assert detail["status"] == "ERROR"
        failed = flatten(detail)[("run.failed", "ERROR")]
        assert "OUTPUT_VALIDATION_FAILED" in failed["error"]
        # 出错筛选能找到这次运行。
        listed = (await view(client, "/traces", params={"status": "ERROR"})).json()["data"]
        assert [item["trace_id"] for item in listed] == [usage["trace_id"]]


async def test_local_model_turns_appear_in_the_trace(options, monkeypatch):
    # 本地模型不经过供应商 SDK，Agno 插桩看不到模型调用。平台在每一轮真正被调用的位置生成环节：
    # Agno 把「调用模型、执行工具、再次调用模型」放在同一次模型入口里完成，只在外层记录会漏掉第二轮。
    async with running(options(), monkeypatch, tool_spec()) as (_, client):
        for path, body, identifier in (
            ("/api/probe", {"text": "synthetic-local"}, "local-json-01"),
            ("/api/probe/agui", agui("synthetic-local"), "local-agui-01"),
        ):
            reply = await client.post(path, json=body, headers={"X-Correlation-ID": identifier})
            assert reply.status_code == 200
            usage = (
                await view(client, "/api/v1/traces/lookup", params={"correlation_id": identifier})
            ).json()
            assert usage["duration_ms"] > 0 and "outcome" not in usage
            detail = (await view(client, f"/traces/{usage['trace_id']}")).json()
            assert detail["status"] == "OK"
            nodes = every_node(detail)
            turns = [node for node in nodes if node["type"] == "LLM"]
            assert len(turns) == 2
            assert all(
                node["name"] == "probe-model.model" and node["status"] == "OK" for node in turns
            )
            # 第一轮收到用户消息，返回工具调用；第二轮收到工具结果，返回最终回答。
            requested = [node for node in turns if "synthetic-arg" in node["output"]][0]
            answered = [node for node in turns if node is not requested][0]
            assert "synthetic-local" in requested["input"]
            assert "fetch" in requested["output"]
            assert "synthetic-result" in answered["input"]
            assert "synthetic-result" in answered["output"]
            tool = [node for node in nodes if node["type"] == "TOOL"]
            assert tool and tool[0]["name"] == "fetch" and tool[0]["output"] == "synthetic-result"


async def test_content_trace_survives_metadata_failure(
    options, monkeypatch, tmp_path, service_logs
):
    settings = options().model_copy(update={"trace_file": tmp_path})
    async with running(settings, monkeypatch, probe_spec()) as (_, client):
        [ready] = service_logs("service.ready")
        assert not ready["trace_enabled"] and ready["content_trace_enabled"]
        assert ready["trace_sample_rate"] == 1 and ready["trace_backend"] == "sqlite"
        reply = await client.post("/api/probe", json={"text": "synthetic"})
        found = await view(
            client,
            "/api/v1/traces/lookup",
            params={"correlation_id": reply.headers["X-Correlation-ID"]},
        )
        assert found.json()["trace_id"] == service_logs("run.finished")[0]["trace_id"]


async def test_unavailable_store_keeps_service_online(options, monkeypatch, tmp_path, service_logs):
    (tmp_path / "blocker").write_text("not a directory", encoding="utf-8")
    settings = options().model_copy(
        update={"content_trace_file": tmp_path / "blocker" / "content.db"}
    )
    async with running(settings, monkeypatch, probe_spec()) as (app, client):
        assert app.state.trace_store is None
        assert (await client.post("/api/probe", json={"text": "synthetic-body"})).status_code == 200
        for path in (
            "/traces",
            "/traces/" + "a" * 32,
            "/trace_session_stats",
            "/api/v1/traces/summaries",
        ):
            reply = await view(client, path)
            assert reply.status_code == 503 and reply.json() == {
                "detail": "追踪存储未启用或暂时不可用"
            }
        reply = await view(client, "/api/v1/traces/lookup", params={"correlation_id": "any-01"})
        assert reply.status_code == 503
    [warning] = service_logs("tracing.unavailable")
    # 追踪库对象无法创建时同样只告警，查询接口统一说明存储不可用。
    assert warning["trace_backend"] == "sqlite" and warning["error_type"] == "FileExistsError"


async def test_unreachable_store_at_startup_keeps_service_online(
    options, monkeypatch, tmp_path, service_logs
):
    # 追踪库对象可以创建，但目标位置是一个目录，启动时的连接检查会失败。
    (tmp_path / "occupied").mkdir()
    settings = options().model_copy(update={"content_trace_file": tmp_path / "occupied"})
    async with running(settings, monkeypatch, probe_spec()) as (app, client):
        assert app.state.trace_store is None
        assert (await client.post("/api/probe", json={"text": "synthetic-body"})).status_code == 200
        assert (await view(client, "/traces")).status_code == 503
    [warning] = service_logs("tracing.unavailable")
    assert warning["trace_backend"] == "sqlite" and warning["error_type"] == "OperationalError"


async def test_unreachable_postgres_keeps_service_online(options, monkeypatch, service_logs):
    # 端口 1 没有服务监听，连接会被立即拒绝，不依赖任何外部数据库。
    url = "postgresql+psycopg://postgres:synthetic-secret@127.0.0.1:1/traces"
    settings = options(AGENT_TRACE_DB_URL=url)
    assert settings.trace_db_url.get_secret_value() == url
    assert "synthetic-secret" not in repr(settings)
    async with running(settings, monkeypatch, probe_spec()) as (app, client):
        assert app.state.trace_store is None
        assert (await client.post("/api/probe", json={"text": "synthetic-body"})).status_code == 200
        assert (await view(client, "/traces")).status_code == 503
    [warning] = service_logs("tracing.unavailable")
    assert warning["trace_backend"] == "postgres"
    assert "synthetic-secret" not in json.dumps(warning)


async def test_host_trace_provider_disables_content_tracing(options, monkeypatch, service_logs):
    # 宿主已安装全局 Provider 时，内容级 Span 不随它的处理器导出到未知目标。
    host = TracerProvider(shutdown_on_exit=False)
    monkeypatch.setattr(trace_api, "_TRACER_PROVIDER", host)
    monkeypatch.setattr(tracing, "_content", None)
    async with running(options(), monkeypatch, probe_spec()) as (app, client):
        assert app.state.trace_store is None
        assert (await client.post("/api/probe", json={"text": "synthetic-body"})).status_code == 200
        assert (await view(client, "/traces")).status_code == 503
    [warning] = service_logs("tracing.host_provider")
    assert warning["level"] == "WARNING"


async def test_store_errors_are_not_echoed(options, monkeypatch, service_logs):
    def broken(**_):
        raise RuntimeError("private-store-detail")

    class BrokenEngine:
        # 用量查询直接使用存储引擎，这里模拟连接建立后查询失败。
        dialect = SimpleNamespace(name="sqlite")

        def connect(self):
            raise OperationalError("private-store-detail", None, None)

        def dispose(self):
            return None

    async with running(options(), monkeypatch, probe_spec()) as (app, client):
        monkeypatch.setattr(app.state.trace_store, "get_traces", broken)
        monkeypatch.setattr(app.state.trace_store, "get_trace", broken)
        monkeypatch.setattr(app.state.trace_store, "db_engine", BrokenEngine())
        for path in ("/traces", "/traces/" + "a" * 32, "/api/v1/traces/summaries"):
            reply = await view(client, path)
            assert reply.status_code == 503
            assert reply.json() == {"detail": "追踪存储暂时不可用"}
            assert "private-store-detail" not in reply.text
        # 存储故障不同于没有记录，按请求 ID 和追踪 ID 查询用量时不能提示未找到。
        for path, key, value in (
            ("/api/v1/traces/lookup", "correlation_id", "any-01"),
            ("/api/v1/traces/usage", "trace_id", "a" * 32),
        ):
            reply = await view(client, path, params={key: value})
            assert reply.status_code == 503
            assert reply.json() == {"detail": "追踪存储暂时不可用"}
            assert "private-store-detail" not in reply.text

    warnings = service_logs("tracing.query_failed")
    assert len(warnings) == 5 and all(row["level"] == "WARNING" for row in warnings)
    assert "private-store-detail" not in json.dumps(warnings)


async def test_sql_faults_do_not_look_like_empty_traces(options, monkeypatch, service_logs):
    # 在 Agno 自己的异常处理之下制造故障，覆盖返回空列表、None 和导出成功的情形。
    blocked = "SELECT"

    def interrupt(conn, cursor, statement, *args):
        if statement.lstrip().startswith(blocked) and "agno_" in statement:
            raise OperationalError("private-sql", None, None)

    async with running(options(), monkeypatch, probe_spec()) as (app, client):
        await client.post("/api/probe", json={"text": "first"})
        [row] = (await view(client, "/traces")).json()["data"]
        engine = app.state.trace_store.db_engine
        event.listen(engine, "before_cursor_execute", interrupt)
        try:
            for path in ("/traces", "/traces/" + row["trace_id"], "/trace_session_stats"):
                reply = await view(client, path)
                assert reply.status_code == 503
                assert reply.json() == {"detail": "追踪存储暂时不可用"}
            blocked = "INSERT"
            reply = await client.post("/api/probe", json={"text": "second"})
            assert reply.status_code == 200
            tracing.flush_content()
        finally:
            event.remove(engine, "before_cursor_execute", interrupt)
        assert (await view(client, "/traces")).json()["data"] == [row]
    assert len(service_logs("tracing.query_failed")) == 3
    assert service_logs("tracing.export_failed")
    assert "private-sql" not in json.dumps(service_logs("tracing.export_failed"))


async def test_invalid_stored_time_reports_query_failure(options, monkeypatch, service_logs):
    async with running(options(), monkeypatch, probe_spec()) as (app, client):
        run = await client.post("/api/probe", json={"text": "safe"})
        assert run.status_code == 200
        trace = (await view(client, "/traces")).json()["data"][0]
        with app.state.trace_store.db_engine.begin() as conn:
            conn.exec_driver_sql(
                "UPDATE agno_spans SET end_time='invalid-time' WHERE parent_span_id IS NULL"
            )
        reply = await view(client, "/api/v1/traces/usage", params={"trace_id": trace["trace_id"]})
        assert reply.status_code == 503
        assert reply.json() == {"detail": "追踪存储暂时不可用"}
    [warning] = service_logs("tracing.query_failed")
    assert warning["error_type"] == "ValueError" and "invalid-time" not in json.dumps(warning)


async def test_lookup_and_usage_validate_identifiers(options, monkeypatch):
    async with running(options(), monkeypatch, probe_spec()) as (_, client):
        # 尚未写入任何记录的空库按空列表返回，不按存储故障处理。
        fresh = await view(client, "/traces")
        assert fresh.status_code == 200 and fresh.json()["data"] == []
        for path, key, bad in (
            ("/api/v1/traces/lookup", "correlation_id", "bad id"),
            ("/api/v1/traces/usage", "trace_id", "xyz"),
        ):
            assert (await view(client, path, params={key: bad})).status_code == 422
            good = "a" * 32 if key == "trace_id" else "missing-01"
            missing = await view(client, path, params={key: good})
            assert missing.status_code == 404
            # 已启用但没有记录时附带固定标识，区别于未启用时的 404。
            assert missing.headers["X-Error-Code"] == "TRACE_NOT_FOUND"
            assert "未启用" not in missing.text
        # 按追踪 ID 读取详情时，记录不存在与未启用同样靠这个标识区分。
        absent = await view(client, "/traces/" + "a" * 32)
        assert absent.status_code == 404 and absent.headers["X-Error-Code"] == "TRACE_NOT_FOUND"


async def test_dashboard_origin_may_preflight_without_token(options, monkeypatch):
    settings = options(
        AGENT_API_KEY="configured-token",
        AGENT_TRACE_DASHBOARD_ORIGINS="https://dashboard.example",
    )
    preflight = {
        "Access-Control-Request-Method": "GET",
        "Access-Control-Request-Headers": "authorization",
    }
    async with running(settings, monkeypatch, probe_spec()) as (app, client):
        # 预检请求按浏览器约定不携带令牌，登记的仪表盘来源可以直接通过。
        allowed = await client.options(
            "/traces", headers={**preflight, "Origin": "https://dashboard.example"}
        )
        assert allowed.status_code != 401
        assert allowed.headers["access-control-allow-origin"] == "https://dashboard.example"
        # 其他来源的预检仍按未授权处理，也不会得到跨域许可。
        other = await client.options(
            "/traces", headers={**preflight, "Origin": "https://other.example"}
        )
        assert other.status_code == 401
        assert "access-control-allow-origin" not in other.headers
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as anonymous:
            rejected = await anonymous.get(
                "/traces", headers={"Origin": "https://dashboard.example"}
            )
            assert rejected.status_code == 401
            # 平台直接应答的拒绝结果同样带跨域头，浏览器才能读到请求 ID。
            assert rejected.headers["access-control-allow-origin"] == "https://dashboard.example"
            assert rejected.headers["x-correlation-id"]

        origin = {"Origin": "https://dashboard.example"}
        for path in (
            "/traces",
            "/traces/" + "a" * 32,
            "/trace_session_stats",
            "/api/v1/traces/lookup",
            "/api/v1/traces/usage",
        ):
            business = await client.get(
                path, headers={**origin, "Authorization": "Bearer configured-token"}
            )
            assert business.status_code == 401 and business.headers["cache-control"] == "no-store"
        permitted = await client.get("/traces", headers={**origin, **VIEW_HEADERS})
        assert permitted.status_code == 200 and permitted.headers["cache-control"] == "no-store"
        assert permitted.headers["access-control-allow-origin"] == origin["Origin"]
        for path in ("/api/probe", "/api/v1/catalog", "/api/v1/traces/summaries"):
            pre = await client.options(path, headers={**preflight, **origin})
            assert pre.status_code == 401 and "access-control-allow-origin" not in pre.headers
        denied = await client.post("/api/probe", headers=VIEW_HEADERS, json={"text": "safe"})
        assert denied.status_code == 401
        native = await client.get(
            "/traces", headers={**VIEW_HEADERS, "Origin": "http://localhost:3000"}
        )
        assert "access-control-allow-origin" not in native.headers


async def test_dashboard_origin_does_not_open_business_cors(options, monkeypatch):
    site = "https://dashboard.example"
    for enabled in ("false", "true"):
        settings = options(AGENT_CONTENT_TRACE_ENABLED=enabled, AGENT_TRACE_DASHBOARD_ORIGINS=site)
        async with running(settings, monkeypatch, probe_spec()) as (_, client):
            for path in ("/api/probe", "/api/v1/catalog"):
                pre = await client.options(
                    path, headers={"Origin": site, "Access-Control-Request-Method": "POST"}
                )
                assert "access-control-allow-origin" not in pre.headers
            actual = await client.post(
                "/api/probe",
                headers={"Origin": site, "X-Correlation-ID": VIEW_KEY},
                json={"text": "safe"},
            )
            assert actual.status_code == 200 and "access-control-allow-origin" not in actual.headers
            assert actual.headers["x-correlation-id"] != VIEW_KEY
            anonymous = await client.get("/traces", headers={"Origin": site})
            assert anonymous.status_code == (401 if enabled == "true" else 404)
            assert anonymous.headers["cache-control"] == "no-store"
            if enabled == "false":
                assert "access-control-allow-origin" not in anonymous.headers


async def test_mismatched_table_preserves_data_and_service(options, monkeypatch, service_logs):
    settings = options()
    path = settings.content_trace_file
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE agno_traces (trace_id TEXT PRIMARY KEY)")
        db.execute("INSERT INTO agno_traces VALUES ('retained')")
        db.commit()
    async with running(settings, monkeypatch, probe_spec()) as (_, client):
        assert (await client.post("/api/probe", json={"text": "safe"})).status_code == 200
        assert (await view(client, "/traces")).status_code == 503
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT * FROM agno_traces").fetchall() == [("retained",)]
    assert service_logs("tracing.unavailable")[0]["error_type"] == "ValueError"


async def test_existing_instrumentor_survives_without_receiving_service_data(
    options, monkeypatch, service_logs
):
    host = TracerProvider(shutdown_on_exit=False)
    exporter = InMemorySpanExporter()
    host.add_span_processor(SimpleSpanProcessor(exporter))
    instrumentor = AgnoInstrumentor()
    instrumentor.instrument(tracer_provider=host)
    try:
        async with running(options(), monkeypatch, probe_spec()) as (_, client):
            assert (await view(client, "/traces")).status_code == 503
            assert (
                await client.post("/api/probe", json={"text": "private-body"})
            ).status_code == 200
            stream = await client.post("/api/probe/agui", json=agui("private-stream"))
            assert "RUN_FINISHED" in stream.text
        assert service_logs("tracing.host_provider")
        assert not exporter.get_finished_spans()
        assert instrumentor.is_instrumented_by_opentelemetry
        await Agent(model=ProbeModel(), telemetry=False).arun("host-after")
        assert exporter.get_finished_spans()
    finally:
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
        host.shutdown()


async def test_trace_queries_run_off_event_loop(options, monkeypatch):
    main_thread = get_ident()
    reads = []
    async with running(options(), monkeypatch, probe_spec()) as (app, client):

        def observe_sql(*args):
            reads.append(get_ident())

        event.listen(app.state.trace_store.db_engine, "before_cursor_execute", observe_sql)
        for path in (
            "/traces",
            "/api/v1/traces/lookup?correlation_id=absent",
            "/api/v1/traces/usage?trace_id=" + "a" * 32,
        ):
            reads.clear()
            assert (await view(client, path)).status_code in {200, 404}
            assert reads and main_thread not in reads
