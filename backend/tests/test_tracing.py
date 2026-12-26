"""用真实 Agno 存储校验元数据、采样与生命周期。"""

import asyncio
import hmac
import json
import logging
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
from agno.team import Team
from agno.tools.function import Function, FunctionCall
from agno.workflow import Step, StepInput, StepOutput
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
from opentelemetry.trace import NonRecordingSpan, SpanContext, get_tracer_provider, use_span
from probe import ProbeModel, agui, events, finish, probe_spec, tool_team, workflow

from app import registry
from app.application import create_app
from app.core import trace_report
from app.core.config import APP_DIR, load_settings
from app.core.observability import (
    RequestContext,
    configure_agno_logging,
    public_fields,
    request_context,
)
from app.harness.execution import RunStats
from app.models.local import LocalModel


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


@pytest.mark.parametrize("enabled", ["true", "false"])
async def test_local_store_does_not_expose_unconfigured_agentos_routes(
    options, monkeypatch, enabled
):
    async with client_for(options(AGENT_TRACE_ENABLED=enabled), monkeypatch) as client:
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
            assert path not in paths
            method = "POST" if path.endswith("refresh") else "GET"
            assert (
                await client.request(method, path.replace("{trace_id}", "a" * 32))
            ).status_code == 404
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
        assert "/traces" in paths and "/metrics" in paths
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
    other = "953ab420-82ef-4e8f-a868-ee5749764d39"
    settings = options(AGENT_API_KEY=key if protected else "")
    caplog.set_level(logging.DEBUG, logger="agent_service")
    async with client_for(settings, monkeypatch) as client:
        for run_id in (key, other):
            reply = await client.post(
                "/api/probe/agui",
                headers={"Authorization": f"Bearer {key}", "X-Correlation-ID": run_id},
                json=agui("ok", run_id=run_id),
            )
            frames = events(reply)
            assert frames[-1]["type"] == "RUN_FINISHED"
            assert frames[-1]["runId"] == run_id
            assert reply.headers["x-correlation-id"] != key
    assert key not in caplog.text
    first, second = service_logs("run.finished")
    assert "run_id" not in first and second["run_id"] == other
    spans = trace_report.report(settings.trace_file, correlation_id=first["correlation_id"])
    assert {row["name"] for row in spans} >= {"agent.run", "model.finished"}
    assert key not in json.dumps(spans)
    assert key.encode() not in settings.trace_file.read_bytes()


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
    keys = ("tool_call_id", "attempt_id", "receipt_id", "args_sha256")
    logs = service_logs("tool.finished")
    traced = [s for s in spans if s["name"] == "tool.finished"]
    for key in keys:
        assert sorted(r[key] for r in logs) == sorted(r[key] for r in traced)
    for key in keys[:3]:
        assert len({r[key] for r in logs}) == 3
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
    settings = options(AGENT_TRACE_SAMPLE_RATE="0.5")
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
    kept, dropped = service_logs("run.finished")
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


def test_report_cli_is_read_only_without_traces(options, monkeypatch, capsys):
    path = options().trace_file
    monkeypatch.setattr(trace_report, "APP_DIR", path.parents[2] / "app")
    trace_report.main(["--profile", "dev"])
    assert json.loads(capsys.readouterr().out) == {"runs": 0, "entries": []}
    assert not path.parent.exists()
    for args in (
        ["--limit", "0"],
        ["--limit", "1001"],
        ["--trace-id", "not-a-trace"],
        ["--correlation-id", "a b"],
        ["--protocol", "unknown"],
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


def test_receipt_fields_are_strict():
    for key in ("tool_call_id", "attempt_id", "receipt_id", "args_sha256"):
        size = 64 if key == "args_sha256" else 32
        valid = "a" * size
        assert public_fields({key: valid}) == {key: valid}
        for invalid in (
            None,
            True,
            1,
            [],
            "value",
            valid[:-1],
            valid + "a",
            "A" * size,
            valid + "\n",
        ):
            assert public_fields({key: invalid}) == {}
        context = RequestContext(
            "id", "test", "local", "json", bearer_digest=sha256(valid.encode()).digest()
        )
        token = request_context.set(context)
        try:
            assert public_fields({key: valid}) == {}
        finally:
            request_context.reset(token)
    for key in ("call", "call_id", "session_id", "tool_args", "result", "unknown"):
        assert public_fields({key: "a" * 32}) == {}


async def test_tool_receipts_follow_overlapping_attempts(service_logs, caplog):
    configure_agno_logging()
    caplog.set_level(logging.DEBUG, logger="agent_service")
    model = LocalModel(id="local", name="offline")
    entered, release = asyncio.Event(), asyncio.Event()
    visits = []

    async def lookup(value: str, page: int):
        visits.append(page)
        if page == 1 and visits.count(1) == 1:
            entered.set()
            await release.wait()
            raise ValueError("private-failure")
        return "private-output"

    async def batch(*entries):
        calls = [
            FunctionCall(function=Function.from_callable(lookup), call_id=key, arguments=args)
            for key, args in entries
        ]
        return [event async for event in model.arun_function_calls(calls, [])]

    stats = RunStats({"run_id": "a" * 32})
    first = {"value": "private-input", "page": 1}
    retry = {"page": 1, "value": "private-input"}
    async with asyncio.timeout(5):
        with stats.capture():
            late = asyncio.create_task(batch(("private-call", first)))
            await entered.wait()
            try:
                await batch(("private-call", retry), ("other", dict(first, page=2)))
            finally:
                release.set()
                await late
    assert visits == [1, 1, 2]
    assert (stats.tool_calls, stats.tool_errors) == (3, 1)
    rows = service_logs("tool.finished")
    early, other, delayed = rows
    assert [r["outcome"] for r in rows] == ["success", "success", "error"]
    assert len({r["attempt_id"] for r in rows}) == len({r["receipt_id"] for r in rows}) == 3
    assert early["tool_call_id"] == delayed["tool_call_id"] != other["tool_call_id"]
    assert early["args_sha256"] == delayed["args_sha256"] != other["args_sha256"]
    assert len(early["args_sha256"]) == 64
    with RunStats({"run_id": "b" * 32}).capture():
        await batch(("private-call", first))
    last = service_logs("tool.finished")[-1]
    assert last["tool_call_id"] != early["tool_call_id"]
    assert last["args_sha256"] != early["args_sha256"]
    assert "private-" not in caplog.text


async def test_tool_stream_failure_and_incomplete_attempt(service_logs, caplog):
    configure_agno_logging()
    caplog.set_level(logging.DEBUG, logger="agent_service")
    stats = RunStats({"run_id": "c" * 32})
    model = LocalModel(id="local", name="offline")

    async def stream():
        yield "private-part"
        raise ValueError("private-end")

    def invoke():
        call = FunctionCall(function=Function.from_callable(stream), call_id=None, arguments={})
        return model.arun_function_calls([call], [])

    with stats.capture():
        async for _ in invoke():
            pass
        source = invoke()
        await anext(source)
        await source.aclose()
    error, closed = service_logs("tool.finished")
    assert error["outcome"] == "error" and error["receipt_id"]
    assert closed["outcome"] == "cancelled" and "receipt_id" not in closed
    assert error["attempt_id"] != closed["attempt_id"]
    assert "tool_call_id" not in error and "tool_call_id" not in closed
    assert "private-" not in caplog.text
    for value in (None, {"unsupported": object()}, {"nested": {1: "a"}}, {"nan": float("nan")}):
        assert stats.start_tool(None, value).args_sha256 is None


@pytest.mark.parametrize(
    ("owners", "ids"),
    [
        (("reader", "other"), ("private-call", "private-call")),
        (("other", "reader"), ("private-a", "private-b")),
        (("reader", "other"), (None, None)),
        (("other", "reader"), ("", " ")),
        (("reader", "reader"), ("private-call", "private-call")),
        (("reader", "other"), ("private-left", "private-right")),
        (("team", None), ("private-call", "private-call")),
        (("team", "reader"), ("private-call", "private-call")),
        ((None, "other"), ("private-call", "private-call")),
    ],
)
async def test_batch_owner_per_attempt(owners, ids, service_logs, caplog):
    configure_agno_logging()
    caplog.set_level(logging.DEBUG, logger="agent_service")
    model = LocalModel(id="local", name="offline")
    provider = TracerProvider(shutdown_on_exit=False)
    memory = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(memory))
    tracer = provider.get_tracer("offline")
    root = tracer.start_span("root")
    stats = RunStats({"run_id": "d" * 32})
    visits = []
    release = asyncio.Event()

    async def lookup(page: int, secret: str, agent: Agent = None, team: Team = None):
        owner = agent or team
        visits.append((owner.id if owner else None, page))
        if page == 1 and len(visits) == 1:
            await release.wait()
            raise ValueError("private-error")
        release.set()
        return "private-result"

    def call(owner, cid, page):
        func = Function.from_callable(lookup)
        if owner == "team":
            func._team = Team(id=owner, members=[])
        elif owner:
            func._agent = Agent(id=owner)
        return FunctionCall(
            function=func, call_id=cid, arguments={"page": page, "secret": "private-input"}
        )

    token = request_context.set(
        RequestContext("id", "test", "local", "json", tracer=tracer, run_span=root)
    )
    try:
        async with asyncio.timeout(5):
            with stats.capture():
                calls = [call(owners[i], ids[i], i + 1) for i in range(2)]
                async for _ in model.arun_function_calls(calls, []):
                    pass
                # Same IDs and owners, reverse input order, retry the failed call.
                async for _ in model.arun_function_calls(
                    [call(owners[i], ids[i], i + 1) for i in (1, 0)], []
                ):
                    pass
    finally:
        request_context.reset(token)
        root.end()
        provider.shutdown()

    expected = [0, 1, 1, 0]
    assert visits == [(owners[i], i + 1) for i in expected]
    logs = service_logs("tool.finished")
    assert [r["outcome"] for r in logs] == ["error", "success", "success", "success"]
    spans = {
        f"{s.context.span_id:016x}": dict(s.attributes)
        for s in memory.get_finished_spans()
        if s.name == "tool.finished"
    }
    assert (
        len(spans)
        == len({r["attempt_id"] for r in logs})
        == len({r["receipt_id"] for r in logs})
        == 4
    )
    for row, i in zip(logs, expected, strict=True):
        detail = spans[row["span_id"]]
        assert row.get("component_id") == detail.get("component_id") == owners[i]
        for field in ("attempt_id", "receipt_id", "args_sha256", "outcome", "tool_call_id"):
            assert row.get(field) == detail.get(field)
        if ids[i] and ids[i].strip():
            raw = json.dumps([owners[i], "lookup", ids[i]], separators=(",", ":")).encode()
            assert (
                row["tool_call_id"]
                == hmac.digest(stats._tool_key, b"call\0" + raw, "sha256")[:16].hex()
            )
        else:
            assert "tool_call_id" not in row
    assert logs[0]["args_sha256"] == logs[3]["args_sha256"] != logs[1]["args_sha256"]
    assert "private-" not in caplog.text + json.dumps(spans)


async def test_batch_pauses_limits_and_close_keep_owner(service_logs, caplog):
    caplog.set_level(logging.DEBUG, logger="agent_service")
    model = LocalModel(id="local", name="offline")
    visits = []

    async def lookup(agent: Agent):
        visits.append(agent.id)
        return "ok"

    def call(owner):
        func = Function.from_callable(lookup)
        func._agent = Agent(id=owner)
        return FunctionCall(function=func, call_id="reused", arguments={})

    with RunStats({"run_id": "a" * 32}).capture():
        paused = call("paused")
        paused.function.requires_confirmation = True
        paused.function.external_execution = True
        async for _ in model.arun_function_calls(
            [paused, call("other"), call("limited")], [], function_call_limit=2
        ):
            pass
        stream = model.arun_function_calls([call("first"), call("second")], [])
        await anext(stream)
        await anext(stream)
        await stream.aclose()
    assert visits == ["other"]
    rows = service_logs("tool.finished")
    assert [(r["component_id"], r["outcome"], "receipt_id" in r) for r in rows] == [
        ("other", "success", True),
        ("first", "cancelled", False),
        ("second", "cancelled", False),
    ]


async def test_concurrent_batches_do_not_share_owner_queues(service_logs, caplog):
    caplog.set_level(logging.DEBUG, logger="agent_service")
    model = LocalModel(id="local", name="offline")
    entered, release = asyncio.Event(), asyncio.Event()

    async def lookup(agent: Agent):
        if agent.id == "slow":
            entered.set()
            await release.wait()
        return "ok"

    async def run(*owners):
        calls = []
        for owner in owners:
            func = Function.from_callable(lookup)
            func._agent = Agent(id=owner)
            calls.append(FunctionCall(function=func, call_id="repeat", arguments={}))
        async for _ in model.arun_function_calls(calls, []):
            pass

    async with asyncio.timeout(5):
        with RunStats({"run_id": "c" * 32}).capture():
            slow = asyncio.create_task(run("slow", "second"))
            await entered.wait()
            try:
                await run("other", "second")
            finally:
                release.set()
                await slow
    rows = service_logs("tool.finished")
    assert [r["component_id"] for r in rows] == ["other", "second", "slow", "second"]
    assert rows[1]["tool_call_id"] == rows[3]["tool_call_id"]
    assert len({r["tool_call_id"] for r in rows}) == 3
