"""用真实 Agno 存储校验元数据、采样与生命周期。"""

import asyncio
import json
import logging
import sqlite3
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from datetime import timedelta, timezone
from hashlib import sha256
from shutil import copytree

import httpx
import pytest
from agno.agent import Agent
from agno.db.sqlite import SqliteDb
from agno.knowledge.knowledge import Knowledge
from agno.metrics import MessageMetrics
from agno.models.response import ModelResponse
from agno.workflow import Step, StepInput, StepOutput
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
from opentelemetry.trace import NonRecordingSpan, SpanContext, get_tracer_provider, use_span
from probe import ProbeModel, agui, events, finish, probe_spec, tool_team, workflow

from app import registry
from app.application import create_app
from app.core import trace_report
from app.core.config import APP_DIR, load_settings


@pytest.fixture
def options(tmp_path):
    root = tmp_path / "app"
    copytree(APP_DIR / "resources", root / "resources")

    def configured(**env):
        return load_settings(root, {"AGENT_TRACE_ENABLED": "true", **env})

    return configured


@asynccontextmanager
async def client_for(settings, monkeypatch, *, empty=False, entry=None):
    monkeypatch.setattr(registry, "ENTRIES", () if empty else (entry or probe_spec(),))
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield client


@pytest.mark.parametrize(
    "enabled,rate,empty", [("false", "1", False), ("true", "0", False), ("true", "1", True)]
)
async def test_empty_disabled_or_zero_sampling_creates_no_db(
    options, monkeypatch, enabled, rate, empty, service_logs
):
    settings = options(AGENT_TRACE_ENABLED=enabled, AGENT_TRACE_SAMPLE_RATE=rate)
    async with client_for(settings, monkeypatch, empty=empty) as client:
        assert (await client.get("/api/health")).status_code == 200
        if not empty:
            assert (await client.post("/api/probe", json={"text": "safe"})).status_code == 200
    assert not settings.trace_file.parent.exists()
    assert not any("trace_id" in row for row in service_logs("run.finished"))


TRACE_PATHS = ("/traces", "/traces/{trace_id}", "/trace_session_stats")


@pytest.mark.parametrize("enabled", ["true", "false"])
async def test_local_store_does_not_expose_unconfigured_agentos_routes(
    options, monkeypatch, enabled
):
    settings = options(
        AGENT_TRACE_ENABLED=enabled,
        AGENT_CONTENT_TRACE_ENABLED="true",
        AGENT_TRACE_API_KEY="viewer",
    )
    async with client_for(settings, monkeypatch) as client:
        paths = (await client.get("/openapi.json")).json()["paths"]
        for path in (
            "/metrics",
            "/metrics/refresh",
            "/traces",
            "/traces/{trace_id}",
            "/trace_session_stats",
            "/sessions",
            "/memories",
            "/memory_topics",
            "/user_memory_stats",
            "/eval-runs",
            "/knowledge/content",
            "/knowledge/config",
        ):
            method = "POST" if path.endswith("refresh") else "GET"
            status = (
                await client.request(
                    method,
                    path.replace("{trace_id}", "a" * 32),
                    headers={"Authorization": "Bearer viewer"} if path in TRACE_PATHS else {},
                )
            ).status_code
            if enabled == "true" and path in TRACE_PATHS:
                # 内容级追踪启用后，追踪查询由平台提供，其余存储路由仍然关闭。
                assert path in paths
                assert status in {200, 404}
            else:
                assert path not in paths
                assert status == 404
        assert "/agents/{agent_id}/runs" in paths
        assert "post" in paths["/agents/{agent_id}/runs"]
        assert not any(
            path.startswith(
                ("/sessions/", "/memories/", "/knowledge/", "/databases/", "/eval-runs/")
            )
            or path == "/optimize-memories"
            or ("/runs" in path and "get" in methods)
            for path, methods in paths.items()
        )
        assert (await client.post("/api/probe", json={"text": "ok"})).json() == {"value": "ok"}


def test_explicit_agentos_database_keeps_native_routes(options, tmp_path, monkeypatch):
    definition = probe_spec()
    with closing(SqliteDb(db_file=str(tmp_path / "agent.db"))) as db:

        def factory(model, *, streaming=False):
            agent = definition.factory(model, streaming=streaming)
            agent.db = db
            return agent

        monkeypatch.setattr(registry, "ENTRIES", (replace(definition, factory=factory),))
        paths = create_app(options()).openapi()["paths"]
        # 原生会话库保留运行历史，不能绕过独立的追踪查询开关。
        assert "/traces" not in paths and "/metrics" in paths
        viewing = options(AGENT_CONTENT_TRACE_ENABLED="true", AGENT_TRACE_API_KEY="viewer")
        assert "/traces" in create_app(viewing).openapi()["paths"]
        assert {"/sessions", "/memories", "/eval-runs", "/memory_topics"} <= paths.keys()
        assert "get" in paths["/agents/{agent_id}/runs"]
        assert "/knowledge/content" not in paths


def test_knowledge_routes_follow_the_configured_store(options, tmp_path, monkeypatch):
    definition = probe_spec()
    with closing(SqliteDb(db_file=str(tmp_path / "contents.db"))) as db:

        def factory(model, *, streaming=False):
            agent = definition.factory(model, streaming=streaming)
            agent.knowledge = Knowledge(contents_db=db)
            return agent

        monkeypatch.setattr(registry, "ENTRIES", (replace(definition, factory=factory),))
        paths = create_app(options()).openapi()["paths"]
        assert {"/knowledge/content", "/knowledge/config"} <= paths.keys()
        assert "/sessions" not in paths


async def test_token_as_request_id_is_replaced_in_logs_and_spans(
    options, monkeypatch, service_logs, caplog
):
    key = "synthetic-token-as-request-id"
    settings = options(AGENT_API_KEY=key)
    headers = {"X-Correlation-ID": key}
    async with client_for(settings, monkeypatch) as client:
        denied = await client.get("/api/v1/catalog", headers=headers)
        assert denied.status_code == 401
        response = await client.post(
            "/api/probe", json={"text": "ok"}, headers={**headers, "Authorization": f"Bearer {key}"}
        )
        assert response.status_code == 200
    request_id = response.headers["x-correlation-id"]
    denied_id = denied.headers["x-correlation-id"]
    assert len({key, request_id, denied_id}) == 3
    assert key not in caplog.text
    assert service_logs("auth.denied")[0]["correlation_id"] == denied_id
    for event in ("run.started", "run.finished", "http.request.completed"):
        assert service_logs(event)[0]["correlation_id"] == request_id
    assert trace_report.report(settings.trace_file, correlation_id=request_id)
    assert not trace_report.report(settings.trace_file, correlation_id=key)


@pytest.mark.parametrize("protected", [True, False])
async def test_agui_run_id_never_records_the_bearer(
    options, monkeypatch, service_logs, caplog, protected
):
    key = "1234567890abcdef" * 2
    reader = "0011aabb" * 4
    other = "953ab420-82ef-4e8f-a868-ee5749764d39"
    settings = options(AGENT_API_KEY=key if protected else "", AGENT_TRACE_API_KEY=reader)
    caplog.set_level(logging.DEBUG, logger="agent_service")
    async with client_for(settings, monkeypatch) as client:
        for run_id in (key, other, reader):
            reply = await client.post(
                "/api/probe/agui",
                headers={"Authorization": f"Bearer {key}", "X-Correlation-ID": run_id},
                json=agui("ok", run_id=run_id),
            )
            frames = events(reply)
            assert frames[-1]["type"] == "RUN_FINISHED"
            assert frames[-1]["runId"] == run_id
            assert reply.headers["x-correlation-id"] != key
            assert reply.headers["x-correlation-id"] != reader
    assert key not in caplog.text
    assert reader not in caplog.text
    first, second, third = service_logs("run.finished")
    assert "run_id" not in first and second["run_id"] == other
    assert "run_id" not in third
    spans = trace_report.report(settings.trace_file, correlation_id=first["correlation_id"])
    assert {row["name"] for row in spans} >= {"agent.run", "model.finished"}
    assert key not in json.dumps(spans)
    assert key.encode() not in settings.trace_file.read_bytes()
    assert reader.encode() not in settings.trace_file.read_bytes()


@pytest.mark.parametrize("fails", [False, True])
async def test_workflow_trace_matches_public_step_id(
    options, monkeypatch, caplog, service_logs, fails
):
    def execute(step_input: StepInput) -> StepOutput:
        if fails:
            raise RuntimeError("private-error")
        return finish(step_input)

    entry = workflow(
        Step(
            name="check",
            step_id="private-identifier",
            executor=execute,
            max_retries=0,
        )
    )
    settings = options()
    caplog.set_level(logging.DEBUG, logger="agent_service")
    async with client_for(settings, monkeypatch, entry=entry) as client:
        response = await client.post("/api/pipe/events", json={"text": "private-input"})
        frames = events(response)
        assert frames[-1]["type"] == ("RUN_ERROR" if fails else "RUN_FINISHED")
        assert frames[1]["type"] == "STEP_STARTED"
        assert "private-identifier" not in response.text and "private-error" not in response.text
    correlation = response.headers["X-Correlation-ID"]
    spans = trace_report.report(settings.trace_file, correlation_id=correlation)
    [detail] = [row for row in spans if row["name"] == "workflow.step.finished"]
    [record] = service_logs("workflow.step.finished")
    assert detail["run_id"] == record["run_id"] == response.headers["X-Run-ID"]
    assert detail["step_id"] == record["step_id"] == frames[1]["stepId"] == "s1"
    assert detail["outcome"] == record["outcome"] == ("error" if fails else "success")
    [entry] = trace_report.report(settings.trace_file, by_stage=True)["entries"]
    [stage] = entry["stages"]
    assert (stage["name"], stage["step_name"]) == ("workflow.step.finished", "check")
    assert (stage["calls"], stage["error"], stage["timed_calls"]) == (1, int(fails), 1)
    assert stage["total_ms"] == stage["p95_ms"] == detail["duration_ms"]
    assert "private-" not in json.dumps(entry)
    if fails:
        assert service_logs("run.finished")[0]["error_code"] == "WORKFLOW_STEP_FAILED"
        assert not any(frame["type"] == "STEP_FINISHED" for frame in frames)
    assert "private-" not in json.dumps(spans) + caplog.text


@pytest.mark.parametrize("protocol", ["json", "agui", "workflow", "events"])
async def test_delegated_tool_metrics_and_owner(
    options, monkeypatch, service_logs, caplog, protocol
):
    models, tools = [], []

    async def lookup(agent: Agent, value: str) -> str:
        """查询一次，第二个成员收到可恢复的错误。"""
        tools.append((agent.id, value))
        if agent.id == "reader_b":
            raise ValueError("private-error")
        return "private-result"

    settings = options()
    entry = tool_team(lookup, models)
    if protocol in ("workflow", "events"):
        entry = workflow(Step(name="group", team=entry.factory(settings)))
    path = {
        "json": "/api/group",
        "agui": "/api/group/agui",
        "workflow": "/api/pipe",
        "events": "/api/pipe/events",
    }[protocol]
    caplog.set_level(logging.DEBUG, logger="agent_service")
    async with client_for(settings, monkeypatch, entry=entry) as client:
        payload = agui("private-body") if protocol == "agui" else {"text": "private-body"}
        response = await client.post(path, json=payload)
        if protocol in ("agui", "events"):
            assert events(response)[-1]["type"] == "RUN_FINISHED"
        else:
            assert response.json() == {"value": "finished"}

    assert sorted(tools) == [("reader_a", "private-arg"), ("reader_b", "private-arg")]
    [run] = service_logs("run.finished")
    assert run["outcome"] == "success"
    assert run["model_calls"] == len(models) == 8
    assert (run["input_tokens"], run["output_tokens"]) == (16, 8)
    assert (run["tool_calls"], run["tool_errors"]) == (3, 1)
    # 两个成员都再次请求工具，Agno 拒绝后模型仍能各自生成最终结果。
    assert run["tool_limit_rejections"] == 2
    spans = trace_report.report(
        settings.trace_file, correlation_id=response.headers["X-Correlation-ID"]
    )
    [root] = [row for row in spans if not row["parent_span_id"]]
    assert root["trace_id"] == run["trace_id"]
    for key in ("model_calls", "tool_calls", "tool_errors", "input_tokens", "output_tokens"):
        assert root[key] == run[key]
    rounds = [s for s in spans if s["name"] == "model.finished"]
    assert len(rounds) == run["model_calls"]
    for metric in ("input_tokens", "output_tokens"):
        assert sum(row[metric] for row in rounds) == run[metric]
    [summary] = trace_report.report(settings.trace_file, by_stage=True)["entries"]
    assert summary["tool_limit_rejections"] == root["tool_limit_rejections"] == 2
    stages = summary["stages"]
    by_model = [s for s in stages if s["name"] == "model.finished"]
    assert sorted((s["component_id"], s["calls"]) for s in by_model) == [
        ("group", 2),
        ("reader_a", 3),
        ("reader_b", 3),
    ]
    for metric in ("input_tokens", "output_tokens", "metered_calls"):
        assert sum(row[metric] for row in by_model) == summary[metric] == run[metric]
    assert summary["metered_calls"] == 8
    assert {s["component_id"]: s["error"] for s in stages if s.get("tool_name") == "lookup"} == {
        "reader_a": 0,
        "reader_b": 1,
    }
    assert "private-" not in json.dumps(stages)
    for details in (
        service_logs("tool.finished"),
        [s for s in spans if s["name"] == "tool.finished"],
    ):
        assert sorted(
            (row["component_id"], row["tool_name"], row["outcome"]) for row in details
        ) == [
            ("group", "delegate_task_to_members", "success"),
            ("reader_a", "lookup", "success"),
            ("reader_b", "lookup", "error"),
        ]
    assert "private-" not in caplog.text + json.dumps(spans) + response.text
    assert b"private-" not in settings.trace_file.read_bytes()


async def test_rejected_bearer_is_not_echoed_as_correlation_id(options, monkeypatch, caplog):
    invalid = "invalid-synthetic-credential"
    async with client_for(options(AGENT_API_KEY="configured"), monkeypatch) as client:
        response = await client.get(
            "/api/v1/catalog",
            headers={"Authorization": f"bearer  {invalid}", "X-Correlation-ID": invalid},
        )
    assert response.status_code == 401
    assert response.headers["x-correlation-id"] != invalid
    assert invalid not in caplog.text


async def test_sqlite_trace_matches_run_without_raw_payloads(options, monkeypatch, service_logs):
    settings = options()
    previous = get_tracer_provider()
    async with client_for(settings, monkeypatch) as client:
        response = await client.post(
            "/api/probe",
            headers={"X-Correlation-ID": "req-1", "Authorization": "Bearer private-token"},
            json={"text": "private-payload", "biz_id": "private-user"},
        )
        assert response.json() == {"value": "private-payload"}
        assert get_tracer_provider() is previous
    assert get_tracer_provider() is previous
    [start] = service_logs("run.started")
    [result] = service_logs("run.finished")
    [request] = service_logs("http.request.completed")
    assert start["trace_id"] == result["trace_id"] == request["trace_id"]
    assert start["span_id"] == result["span_id"]
    assert result["model_calls"] == 1 and result["tool_calls"] == 0
    assert result["tool_limit_rejections"] == 0
    assert not service_logs("model.finished")
    assert settings.trace_file.is_file()
    with closing(SqliteDb(db_file=str(settings.trace_file))) as db:
        trace = db.get_trace(trace_id=result["trace_id"])
        assert trace.agent_id == "probe" and trace.status == "OK"
        assert trace.run_id == result["run_id"]
        assert trace.user_id is None and trace.session_id is None
        spans = db.get_spans(trace_id=trace.trace_id)
        [root] = [span for span in spans if not span.parent_span_id]
        assert root.span_id == result["span_id"]
        assert root.attributes["correlation_id"] == "req-1"
        assert root.attributes["outcome"] == "success"
        [model] = [span for span in spans if span.name == "model.finished"]
        assert model.parent_span_id == root.span_id and model.status_code == "OK"
        assert model.attributes["model_id"] == "probe-model"
        assert model.attributes["duration_ms"] >= 0
        assert b"private-" not in settings.trace_file.read_bytes()


async def test_sampling_keeps_whole_runs_and_preserves_upstream_context(
    options, monkeypatch, service_logs, caplog
):
    settings = options(
        AGENT_TRACE_SAMPLE_RATE="0.5",
        AGENT_CONTENT_TRACE_ENABLED="true",
        AGENT_TRACE_API_KEY="viewer",
    )
    caplog.set_level(logging.DEBUG, logger="agent_service")
    # 按 Trace ID 的低 64 位确定采样结果，不依赖随机试验。
    ids = iter((1, 2**64 - 1))
    monkeypatch.setattr(RandomIdGenerator, "generate_trace_id", lambda self: next(ids))
    incoming = NonRecordingSpan(SpanContext(trace_id=42, span_id=123, is_remote=True))
    async with client_for(settings, monkeypatch) as client:
        with use_span(incoming):
            for name in ("kept", "dropped"):
                result = await client.post(
                    "/api/probe", json={"text": "demo"}, headers={"X-Correlation-ID": name}
                )
                assert result.status_code == 200
        headers = {"Authorization": "Bearer viewer"}
        found = await client.get("/api/v1/traces/lookup?correlation_id=kept", headers=headers)
        missing = await client.get("/api/v1/traces/lookup?correlation_id=dropped", headers=headers)
        assert found.status_code == 200 and missing.status_code == 404
        assert missing.headers["X-Error-Code"] == "TRACE_NOT_FOUND"
        assert len((await client.get("/traces", headers=headers)).json()["data"]) == 1
    kept, dropped = service_logs("run.finished")
    assert found.json()["trace_id"] == kept["trace_id"]
    assert kept["trace_id"] == f"{1:032x}"
    assert dropped["trace_id"] == f"{42:032x}"
    assert trace_report.report(settings.trace_file)["runs"] == 1
    assert trace_report.report(settings.trace_file, correlation_id="dropped") == []
    spans = trace_report.report(settings.trace_file, trace_id=kept["trace_id"])
    [child] = [row for row in spans if row["parent_span_id"]]
    assert child["parent_span_id"] == kept["span_id"]
    detail = service_logs("model.finished")[0]
    assert detail["span_id"] == child["span_id"] and detail["trace_id"] == kept["trace_id"]
    [root] = [row for row in spans if not row["parent_span_id"]]
    assert root["upstream_trace_id"] == dropped["trace_id"]


async def test_storage_unavailable_keeps_service_online(options, monkeypatch, service_logs, caplog):
    settings = options()
    settings.trace_file.parent.mkdir(parents=True)
    settings.trace_file.mkdir()
    async with client_for(settings, monkeypatch) as client:
        response = await client.post("/api/probe", json={"text": "private-payload"})
        assert response.status_code == 200
    [warning] = service_logs("tracing.unavailable")
    assert warning["level"] == "WARNING"
    assert service_logs("service.ready")[0]["trace_enabled"] is False
    assert "trace_id" not in service_logs("run.finished")[0]
    assert str(settings.trace_file) not in caplog.text
    assert "private-" not in caplog.text


async def test_export_failure_is_reported_without_payload(
    options, monkeypatch, service_logs, caplog
):
    def fail(*args, **kwargs):
        raise OSError("private-database-path")

    monkeypatch.setattr(SqliteDb, "create_spans", fail)
    async with client_for(options(), monkeypatch) as client:
        response = await client.post("/api/probe", json={"text": "private-input"})
        assert response.status_code == 200
    assert service_logs("run.finished")[0]["outcome"] == "success"
    assert service_logs("tracing.export_failed")[0]["environment"] == "dev"
    assert "private-" not in caplog.text


async def test_concurrent_json_and_failed_stream_are_separate(options, monkeypatch, service_logs):
    async def invalid(*args, **kwargs):
        yield ModelResponse(role="assistant", content='{"unexpected":"private-output"}')

    settings = options()
    monkeypatch.setattr(ProbeModel, "ainvoke_stream", invalid)
    async with client_for(settings, monkeypatch) as client:
        normal, stream = await asyncio.gather(
            client.post(
                "/api/probe", headers={"X-Correlation-ID": "req-a"}, json={"text": "private-text"}
            ),
            client.post(
                "/api/probe/agui",
                headers={"X-Correlation-ID": "req-b"},
                json=agui("private-input", thread_id="private-thread", run_id="private-run"),
            ),
        )
        assert normal.status_code == stream.status_code == 200
        assert "RUN_ERROR" in stream.text
    rows = {r["correlation_id"]: r for r in service_logs("run.finished")}
    assert len({r["trace_id"] for r in rows.values()}) == 2
    with closing(SqliteDb(db_file=str(settings.trace_file))) as db:
        for req, status in (("req-a", "OK"), ("req-b", "ERROR")):
            row = rows[req]
            spans = db.get_spans(trace_id=row["trace_id"])
            [root] = [span for span in spans if not span.parent_span_id]
            assert root.status_code == status and root.attributes["correlation_id"] == req
            [model] = [s for s in spans if s.name == "model.finished"]
            assert model.attributes["duration_ms"] >= 0
            assert all(span.parent_span_id in (None, root.span_id) for span in spans)
            if status == "ERROR":
                assert root.attributes["error_code"] == "OUTPUT_VALIDATION_FAILED"
                assert "run_id" not in root.attributes
        assert "private-" not in json.dumps(rows)
        assert b"private-" not in settings.trace_file.read_bytes()

    report = trace_report.report
    digest = sha256(settings.trace_file.read_bytes()).digest()
    summary = report(settings.trace_file)
    assert summary["runs"] == 2
    [entry] = summary["entries"]
    assert (entry["entry_kind"], entry["entry_id"]) == ("agent", "probe")
    assert (entry["success"], entry["error"], entry["model_calls"]) == (1, 1, 2)
    assert entry["input_tokens"] is entry["output_tokens"] is None
    assert entry["p95_ms"] == max(row["duration_ms"] for row in rows.values())
    assert report(settings.trace_file, limit=1)["runs"] == 1
    spans = report(settings.trace_file, correlation_id="req-b")
    assert spans == report(settings.trace_file, trace_id=rows["req-b"]["trace_id"])
    assert len(spans) == 2
    [root] = [s for s in spans if not s["parent_span_id"]]
    assert (root["outcome"], root["correlation_id"]) == ("error", "req-b")
    assert "private-" not in json.dumps(spans)
    assert report(settings.trace_file, trace_id="0" * 32) == []
    failures = report(
        settings.trace_file, list_runs=True, outcome="error", error_code="OUTPUT_VALIDATION_FAILED"
    )
    [failed] = failures["items"]
    assert failures["store"] == "ready" and not failures["has_more"]
    assert failed["trace_id"] == root["trace_id"] and failed["correlation_id"] == "req-b"
    assert "private-" not in json.dumps(failures) and "revision" not in failed
    [untagged] = report(settings.trace_file, by_revision=True)["entries"]
    assert untagged["version"] == failed["version"] == rows["req-b"]["version"]
    assert untagged["revision"] is untagged["config_revision"] is None
    assert (
        report(settings.trace_file, outcome="success", error_code=failed["error_code"])["runs"] == 0
    )
    assert sha256(settings.trace_file.read_bytes()).digest() == digest


async def test_report_filters_roots_before_limit(options, monkeypatch, service_logs, capsys):
    invoke = ProbeModel.invoke

    def measured(model, **kwargs):
        response = invoke(model, **kwargs)
        if "private-input" in response.content:
            response.response_usage = MessageMetrics(
                input_tokens=7,
                output_tokens=3,
                total_tokens=10,
                cache_read_tokens=5,
                reasoning_tokens=1,
            )
        return response

    monkeypatch.setattr(ProbeModel, "invoke", measured)
    settings = options()
    path = settings.trace_file
    async with client_for(settings, monkeypatch) as client:
        response = await client.post("/api/probe", json={"text": "private-text"})
        assert response.status_code == 200
        response = await client.post(
            "/agents/probe/runs", data={"message": "private-input", "stream": "false"}
        )
        assert response.status_code == 200
    [first, last] = service_logs("run.finished")
    with closing(SqliteDb(db_file=str(path))) as db:
        start, stop = [
            span.end_time.astimezone(timezone(timedelta(hours=8))).isoformat()
            for row in (first, last)
            for span in db.get_spans(trace_id=row["trace_id"])
            if not span.parent_span_id
        ]
    monkeypatch.setattr(trace_report, "APP_DIR", path.parents[2] / "app")
    capsys.readouterr()

    def summary(*args):
        trace_report.main(["--profile", "dev", *args])
        report = capsys.readouterr().out
        assert "private-" not in report
        return json.loads(report)

    digest = sha256(path.read_bytes()).digest()
    groups = summary("--by-protocol")["entries"]
    assert [(g["protocol"], g["runs"]) for g in groups] == [("json", 1), ("native", 1)]
    assert summary("--limit", "1", "--protocol", "json")["entries"] == groups[:1]
    assert "stages" not in groups[0]
    [selected] = summary("--by-stage", "--limit", "1", "--protocol", "json")["entries"]
    [model] = selected.pop("stages")
    assert selected == groups[0]
    assert (model["name"], model["model_id"], model["calls"]) == (
        "model.finished",
        "probe-model",
        1,
    )
    assert model["metered_calls"] == 0 and model["input_tokens"] is None
    [mixed] = summary("--by-stage")["entries"]
    [both] = mixed["stages"]
    assert mixed["model_calls"] == both["calls"] == 2
    assert summary("--over-model-calls", "1")["runs"] == 0
    assert len(summary("--list", "--over-model-calls", "0")["items"]) == 2
    assert both["provider"] == "local"
    assert both["cache_read_reports"] == both["reasoning_reports"] == 1
    for row in (both, mixed):
        assert row["metered_calls"] == 1
        assert (row["input_tokens"], row["output_tokens"]) == (7, 3)
        assert (row["cache_read_tokens"], row["reasoning_tokens"]) == (5, 1)
    assert summary("--since", start, "--until", stop, "--by-protocol")["entries"] == groups[:1]
    assert summary("--since", stop, "--protocol", "json")["runs"] == 0
    assert summary("--until", start)["runs"] == 0
    assert sha256(path.read_bytes()).digest() == digest


async def test_list_slow_runs_and_compare_revisions(options, monkeypatch, service_logs, capsys):
    for revision in ("build-1", "build-2"):
        settings = options(AGENT_REVISION=revision, AGENT_CONFIG_REVISION="cfg.2")
        async with client_for(settings, monkeypatch) as client:
            response = await client.post("/api/probe", json={"text": "private-text"})
            assert response.status_code == 200
    for event in ("service.ready", "http.request.completed", "run.finished"):
        first, last = service_logs(event)
        assert first["version"] == last["version"]
        assert (first["revision"], last["revision"]) == ("build-1", "build-2")
        assert first["config_revision"] == last["config_revision"] == "cfg.2"

    path = settings.trace_file
    # 让旧请求稳定慢于新请求，同时验证列表不会直接返回原始属性。
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE agno_spans SET attributes=json_set(attributes, '$.duration_ms', "
            "CASE trace_id WHEN ? THEN 500 ELSE 10 END, '$.input', 'private-input') "
            "WHERE parent_span_id IS NULL",
            (first["trace_id"],),
        )
    monkeypatch.setattr(trace_report, "APP_DIR", path.parents[2] / "app")
    capsys.readouterr()

    def query(*args):
        trace_report.main(["--profile", "dev", *args])
        output = capsys.readouterr().out
        assert "private-" not in output
        return json.loads(output)

    recent = query("--list", "--limit", "1")
    assert recent["has_more"] and recent["items"][0]["trace_id"] == last["trace_id"]
    slow = query("--list", "--sort", "slowest", "--entry-id", "probe", "--limit", "1")
    [item] = slow["items"]
    assert slow["has_more"] and item["duration_ms"] == 500
    assert item["trace_id"] == first["trace_id"] and item["end_time"]
    assert item["revision"] == "build-1" and item["config_revision"] == "cfg.2"
    assert query("--list", "--min-ms", "500", "--limit", "1")["items"] == [item]
    assert query("--list", "--revision", "build-1", "--limit", "1")["items"] == [item]
    assert query("--list", "--config-revision", "cfg.1") == {
        "store": "ready",
        "items": [],
        "has_more": False,
    }
    groups = query("--by-revision", "--by-stage")["entries"]
    assert [(g["revision"], g["p95_ms"]) for g in groups] == [("build-1", 500), ("build-2", 10)]
    assert all(g["config_revision"] == "cfg.2" and g["stages"][0]["calls"] == 1 for g in groups)
    assert query("--entry-id", "unknown")["runs"] == 0
    [root] = [s for s in query("--trace-id", item["trace_id"]) if not s["parent_span_id"]]
    assert root["revision"] == "build-1" and root["correlation_id"] == item["correlation_id"]
    # 旧记录缺少的计数不能按 0 汇总。
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(
            "UPDATE agno_spans SET attributes=json_remove(attributes, '$.metered_calls', "
            "'$.tool_limit_rejections') "
            "WHERE parent_span_id IS NULL AND trace_id=?",
            (first["trace_id"],),
        )
    overview = query("--overview")
    assert overview["totals"]["metered_calls"] is overview["entries"][0]["metered_calls"] is None
    assert any(bucket["metered_calls"] is None for bucket in overview["buckets"])
    assert overview["totals"]["tool_limit_rejections"] is None


def test_report_cli_is_read_only_without_traces(options, monkeypatch, capsys):
    path = options().trace_file
    monkeypatch.setattr(trace_report, "APP_DIR", path.parents[2] / "app")
    trace_report.main(["--profile", "dev"])
    assert json.loads(capsys.readouterr().out) == {"runs": 0, "entries": []}
    trace_report.main(["--profile", "dev", "--list"])
    assert json.loads(capsys.readouterr().out) == {
        "store": "missing",
        "items": [],
        "has_more": False,
    }
    trace_report.main(["--profile", "dev", "--protocol", "http"])
    assert json.loads(capsys.readouterr().out) == {"runs": 0, "entries": []}
    assert not path.parent.exists()
    path.parent.mkdir(parents=True)
    path.touch()
    assert trace_report.report(path, list_runs=True)["store"] == "uninitialized"
    assert path.read_bytes() == b""
    for args in (
        ["--limit", "0"],
        ["--limit", "1001"],
        ["--trace-id", "not-a-trace"],
        ["--correlation-id", "a b"],
        ["--protocol", "unknown"],
        ["--min-ms", "-1"],
        ["--min-ms", "nan"],
        ["--over-model-calls", "-1"],
        ["--correlation-id", "req-1", "--over-model-calls", "0"],
        ["--sort", "slowest"],
        ["--list", "--by-stage"],
        ["--list", "--correlation-id", "req-1"],
        ["--trace-id", "a" * 32, "--revision", "build-1"],
        ["--since", "2026-01-01T10:00:00"],
        ["--until", "not-a-date"],
        ["--since", "2026-01-01T08:00:00+08:00", "--until", "2026-01-01T00:00:00Z"],
        ["--correlation-id", "req-1", "--by-protocol"],
        ["--correlation-id", "req-1", "--by-stage"],
        ["--trace-id", "a" * 32, "--protocol", "agui"],
        ["--profile", "../local"],
    ):
        with pytest.raises(SystemExit) as exc:
            trace_report.main(args)
        assert exc.value.code == 2
