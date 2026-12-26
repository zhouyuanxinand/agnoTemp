"""合成请求验证文件日志、元数据与原文查看的边界。"""

import asyncio
import json
from datetime import datetime

import httpx
import pytest
from agno.agent import Agent
from probe import ProbeModel, probe_spec

from app import registry
from app.application import create_app
from app.core.config import load_settings
from app.core.log_files import MAX_BYTES, DailyLog, read_logs
from app.core.observability import external_api, file_log, is_application_log, log_event, project
from app.core.trace_report import report
from app.models import model_call

AUTH = {"Authorization": "Bearer local-reader"}
LOGS = "/api/v1/traces/logs"
OVERVIEW = "/api/v1/traces/overview"
TIMELINE = "/api/v1/traces/timeline"


async def test_empty_observability_needs_no_registry_or_database(
    tmp_path, config_root, monkeypatch
):
    monkeypatch.setattr(registry, "ENTRIES", ())
    settings = load_settings(
        config_root,
        {
            "AGENT_TRACE_API_KEY": "local-reader",
            "AGENT_TRACE_OVERVIEW_ENABLED": "true",
            "AGENT_API_KEY": "service-only",
        },
    ).model_copy(update={"trace_file": tmp_path / "empty.db"})
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert "X-Run-Debug" not in (await client.get("/api/health")).headers
        assert (await client.head("/api/v1/catalog")).status_code == 401
        access = {"Authorization": "Bearer service-only"}
        head = await client.head("/api/v1/catalog", headers=access)
        catalog = await client.get("/api/v1/catalog", headers=access)
        assert catalog.json() == [] and head.content == b""
        assert head.headers["X-Trace-Overview"] == catalog.headers["X-Trace-Overview"] == "bearer"
        assert "X-Run-Control" not in head.headers
        assert (await client.get(OVERVIEW, headers=access)).status_code == 401
        assert (await client.get(OVERVIEW, headers=AUTH)).json()["store"] == "missing"
        assert not settings.trace_file.exists()


async def test_http_root_direct_model_internal_agent_and_failures(
    tmp_path, config_root, monkeypatch
):
    monkeypatch.setattr(registry, "ENTRIES", ())
    settings = load_settings(
        config_root,
        {
            "AGENT_TRACE_API_KEY": "local-reader",
            "AGENT_TRACE_OVERVIEW_ENABLED": "true",
            "AGENT_LOG_VIEWER_ENABLED": "true",
            "AGENT_WORKBENCH_ENABLED": "true",
            "AGENT_LOG_ROOT": str(tmp_path),
        },
    ).model_copy(update={"trace_file": tmp_path / "metadata.db"})
    app = create_app(settings)

    @app.post("/api/items/{item_id}", operation_id="processItem")
    async def process_item(item_id: str):
        with model_call("direct") as usage:
            await asyncio.sleep(0)
            if item_id == "private-error":
                raise TimeoutError("private-error")
            usage(input_tokens=7, output_tokens=2, cache_read_tokens=0)
        await Agent(id="member", model=ProbeModel(), telemetry=False).arun(item_id)
        return {"ok": True}

    token = file_log.set(DailyLog(settings.log_root / project["name"]))
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            assert (await client.get("/api/health")).headers["X-Run-Debug"] == "enabled"
            assert (await client.get("/api/v1/catalog")).json() == []
            good, bad = await asyncio.gather(
                client.post("/api/items/private-value", headers={"X-Correlation-ID": "direct-1"}),
                client.post("/api/items/private-error", headers={"X-Correlation-ID": "direct-2"}),
            )
            assert (good.status_code, bad.status_code) == (200, 500)
            overview = (await client.get(OVERVIEW, headers=AUTH)).json()
            assert overview["runs"] == 2 and overview["totals"]["error"] == 1
            for id_, calls, outcome in (("direct-1", 2, "success"), ("direct-2", 1, "error")):
                params = {"correlation_id": id_}
                spans = (await client.get(TIMELINE, params=params, headers=AUTH)).json()
                root, *children = spans
                assert root["entry_id"] == "POST /api/items/{item_id}"
                assert root["name"] == "http.request" and root["outcome"] == outcome
                assert root["end_time"] == next(
                    r["end_time"] for r in overview["items"] if r["trace_id"] == root["trace_id"]
                )
                assert root["entry_kind"] == "api" and root["protocol"] == "http"
                assert root["model_calls"] == len(children) == calls
                assert [s["model_round"] for s in children] == list(range(1, calls + 1))
                assert all(s["parent_span_id"] == root["span_id"] for s in children)
                if outcome == "success":
                    assert root["input_tokens"] == 7 and root["output_tokens"] == 2
                    assert root["cache_read_tokens"] == 0 and root["metered_calls"] == 1
                else:
                    assert children[0]["error_code"] == "MODEL_TIMEOUT"
                    assert "input_tokens" not in root and root["metered_calls"] == 0
                rows = (await client.get(LOGS, params=params, headers=AUTH)).json()["items"]
                assert {json.loads(r["line"])["trace_id"] for r in rows} == {root["trace_id"]}
                assert "private-" not in json.dumps([rows, spans])
            assert (await client.get(OVERVIEW, headers=AUTH)).json()["runs"] == 2
            trace = overview["items"][0]
            exact = await client.get(LOGS, headers=AUTH, params={"trace_id": trace["trace_id"]})
            assert {json.loads(r["line"])["trace_id"] for r in exact.json()["items"]} == {
                trace["trace_id"]
            }
            assert (
                await client.get(LOGS, headers=AUTH, params={"trace_id": "bad"})
            ).status_code == 422
    finally:
        file_log.reset(token)


def test_daily_rotation_resumes_by_numeric_index_and_utf8_size(tmp_path):
    day = "2026-03-01"
    current = tmp_path / f"{day}-10.log"
    (tmp_path / f"{day}-9.log").touch()
    with current.open("wb") as stream:
        stream.truncate(MAX_BYTES - len("好\n".encode()))
    DailyLog(tmp_path).write(day, "好")
    assert current.stat().st_size == MAX_BYTES == 20 * 1024 * 1024
    log = DailyLog(tmp_path)
    log.write(day, "次")
    log.write("2026-03-02", "新")
    assert (tmp_path / f"{day}-11.log").read_bytes() == "次\n".encode()
    assert (tmp_path / "2026-03-02-0.log").read_bytes() == "新\n".encode()


@pytest.mark.parametrize("trace_id", [None, "a" * 32])
def test_log_cursor_across_chunks_files_and_new_writes(tmp_path, trace_id):
    day = datetime.fromisoformat("2026-03-02").date()
    row = dict(
        service=project["name"],
        version=project["version"],
        environment="dev",
        timestamp="2026-03-02T18:10:02.321+00:00",
        level="INFO",
        event="http.request.completed",
        trace_id=trace_id,
        span_id=None,
        task_id=None,
        route="/api/入口",
        correlation_id="req-1",
    )
    lines = [
        json.dumps(dict(row, duration_ms=i), ensure_ascii=False, separators=(",", ":"))
        for i in range(360)
    ]
    older, current = [tmp_path / f"{day}-{index}.log" for index in (9, 10)]
    older.write_bytes(("\n".join(lines[:40]) + "\n").encode())
    newer = [lines[-1].replace("req-1", "req-10")]
    if trace_id:
        # 同一请求 ID 下的其他调用占满一个读取块，翻页仍只返回所选追踪。
        newer.extend([lines[-1].replace(trace_id, "b" * 32)] * 300)
    current.write_bytes(("\n".join(lines[40:] + newer) + "\n").encode())
    assert current.stat().st_size > 65536
    result = []
    cursor = None
    for size in (100, 100, 100, 60):
        page = read_logs(
            tmp_path,
            day,
            correlation_id="req-1",
            trace_id=trace_id,
            cursor=cursor,
            allowed=is_application_log,
        )
        assert len(page["items"]) == size
        result.extend(item["line"] for item in page["items"])
        cursor = page["next"]
        if len(result) == 100:
            DailyLog(tmp_path).write(str(day), lines[-1])
    assert cursor is None and result == lines[::-1]


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"AGENT_TRACE_API_KEY": "local-reader"},
        {"AGENT_LOG_VIEWER_ENABLED": "true", "AGENT_TRACE_OVERVIEW_ENABLED": "true"},
    ],
)
async def test_readers_are_independent_and_closed_by_default(config_root, monkeypatch, env):
    monkeypatch.setattr(registry, "ENTRIES", (probe_spec(),))
    settings = load_settings(config_root, env)
    assert settings.log_root.as_posix() == "/opt/logs"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(settings)), base_url="http://test"
    ) as client:
        catalog = await client.get("/api/v1/catalog")
        for header in ("X-Trace-Viewer", "X-Trace-Overview", "X-Log-Viewer"):
            assert header not in catalog.headers
        for url in (LOGS, OVERVIEW, TIMELINE):
            assert (await client.get(url, headers=AUTH)).status_code == 404


async def test_raw_log_lookup_matches_disk_and_isolates_tasks(tmp_path, config_root, monkeypatch):
    monkeypatch.setattr(registry, "ENTRIES", ())
    settings = load_settings(
        config_root,
        {
            "AGENT_LOG_ROOT": str(tmp_path),
            "AGENT_LOG_VIEWER_ENABLED": "true",
            "AGENT_TRACE_ENABLED": "false",
            "AGENT_TRACE_API_KEY": "local-reader",
            "AGENT_API_KEY": "only-business",
        },
    )
    directory = tmp_path / project["name"]
    app = create_app(settings)

    @app.get("/dispatch")
    async def dispatch():
        async def child():
            log_event("task.started", api_key="private-param")
            with pytest.raises(httpx.HTTPStatusError), external_api("inventory") as headers:
                assert headers == {"X-Correlation-ID": "req-1"}
                request = httpx.Request("GET", "https://example.invalid/private-url")
                httpx.Response(503, request=request, text="private-body").raise_for_status()

        await asyncio.gather(child(), child())

    token = file_log.set(DailyLog(directory))
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            access = {"Authorization": "Bearer only-business"}
            catalog = await client.get("/api/v1/catalog", headers=access)
            assert catalog.headers["X-Log-Viewer"] == "bearer"
            assert "X-Trace-Overview" not in catalog.headers
            assert (await client.get(OVERVIEW, headers=AUTH)).status_code == 404
            rejected = await client.get(LOGS, headers=access)
            assert rejected.status_code == 401 and rejected.headers["Cache-Control"] == "no-store"
            await client.get("/api/health", headers={"X-Correlation-ID": "local-reader"})
            done = await client.get("/dispatch", headers={**access, "X-Correlation-ID": "req-1"})
            assert done.status_code == 200 and done.headers["X-Correlation-ID"] == "req-1"
            path = next(directory.glob("*.log"))
            day = path.name[:10]
            expected = [s for s in path.read_text("utf-8").splitlines() if '"req-1"' in s]
            with path.open("ab") as stream:
                stream.write(b'not-json\n{"message":"private-unstructured"}\n')
                # 共用旧目录时，同一服务、同一请求 ID 也不能读到其他环境的记录。
                other = dict(json.loads(expected[0]), environment="prod")
                stream.write((json.dumps(other, separators=(",", ":")) + "\n").encode())
            query = {"date": day, "correlation_id": "req-1"}
            raw = await client.get(LOGS, params=query, headers=AUTH)
            assert raw.status_code == 200 and raw.headers["cache-control"] == "no-store"
            assert [item["line"] for item in raw.json()["items"]] == expected[::-1]
            rows = [json.loads(line) for line in expected]
            assert len(rows) == 5 and len({row["task_id"] for row in rows}) == 3
            failures = [r for r in rows if r["event"] == "external_api.failed"]
            assert {r["task_id"] for r in failures} == {
                r["task_id"] for r in rows if r["event"] == "task.started"
            }
            assert all(r["status"] == 503 and r["duration_ms"] >= 0 for r in failures)
            daily = await client.get(LOGS, headers=AUTH, params={"date": day})
            assert "private-" not in daily.text and "local-reader" not in daily.text
            assert "only-business" not in daily.text and "/api/health" in daily.text
            records = [json.loads(item["line"]) for item in daily.json()["items"]]
            assert {row["environment"] for row in records} == {settings.profile}
            assert any(row["event"] == "service.ready" for row in records)
            assert (
                await client.get(LOGS, headers=AUTH, params={"date": "../x"})
            ).status_code == 422
            assert (
                await client.get(LOGS, headers=AUTH, params={"cursor": "../x"})
            ).status_code == 422
    finally:
        file_log.reset(token)


async def test_metadata_only_timeline_matches_model_logs(tmp_path, config_root, monkeypatch):
    monkeypatch.setattr(registry, "ENTRIES", (probe_spec(),))
    settings = load_settings(
        config_root,
        {
            "AGENT_TRACE_OVERVIEW_ENABLED": "true",
            "AGENT_TRACE_API_KEY": "local-reader",
            "AGENT_TRACE_DASHBOARD_ORIGINS": "https://other.invalid",
        },
    ).model_copy(update={"trace_file": tmp_path / "meta.db"})
    app = create_app(settings)
    token = file_log.set(DailyLog(tmp_path))
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            catalog = await client.get("/api/v1/catalog")
            assert catalog.headers["X-Trace-Overview"] == "bearer"
            assert "X-Trace-Viewer" not in catalog.headers and "X-Log-Viewer" not in catalog.headers
            for path in (LOGS, "/traces", "/api/v1/traces/lookup"):
                assert (await client.get(path, headers=AUTH)).status_code == 404
            for path in (OVERVIEW, TIMELINE):
                assert (await client.get(path)).status_code == 401
            for i in range(2):
                run = await client.post(
                    "/api/probe",
                    json={"text": "private-payload"},
                    headers={"X-Correlation-ID": f"probe-{i}"},
                )
                assert run.status_code == 200
            page = await client.get(OVERVIEW, headers={**AUTH, "Origin": "https://other.invalid"})
            assert page.status_code == 200 and page.headers["cache-control"] == "no-store"
            assert "access-control-allow-origin" not in page.headers
            actual = page.json()
            assert actual == report(settings.trace_file, overview=True)
            assert actual["totals"]["success"] == actual["runs"] == 2
            assert actual["totals"]["p50_ms"] <= actual["totals"]["p95_ms"]
            assert sum(b["runs"] for b in actual["buckets"]) == 2
            assert actual["stages"][0]["calls"] == 2 and actual["errors"] == {}
            recent = (await client.get(OVERVIEW, params={"limit": 1}, headers=AUTH)).json()
            assert recent["has_more"] and recent["runs"] == recent["stages"][0]["calls"] == 1
            row = actual["items"][0]
            cohort = report(
                settings.trace_file, correlations=[row["correlation_id"], "unknown"], overview=True
            )
            assert (cohort["requested"], cohort["matched"], cohort["runs"]) == (2, 1, 1)
            assert cohort["items"] == [row] and cohort["stages"][0]["calls"] == 1
            found = await client.get(TIMELINE, params={"trace_id": row["trace_id"]}, headers=AUTH)
            assert found.status_code == 200 and "private-payload" not in page.text + found.text
            assert (
                found.json()
                == (
                    await client.get(
                        TIMELINE, headers=AUTH, params={"correlation_id": row["correlation_id"]}
                    )
                ).json()
            )
            [turn] = [s for s in found.json() if s["name"] == "model.finished"]
            assert turn["offset_ms"] >= 0
            logs = [
                json.loads(s)
                for p in tmp_path.glob("*.log")
                for s in p.read_text("utf-8").splitlines()
            ]
            [log] = [r for r in logs if r["span_id"] == turn["span_id"]]
            assert log["duration_ms"] == turn["duration_ms"] >= 0
            assert log["task_id"] == turn["task_id"] and log["trace_id"] == row["trace_id"]
            assert datetime.fromisoformat(log["timestamp"]).tzinfo
    finally:
        file_log.reset(token)
