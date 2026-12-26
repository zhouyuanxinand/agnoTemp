"""合成请求验证文件日志、元数据与原文查看的边界。"""

import asyncio
import json
from datetime import datetime

import httpx
import pytest
from probe import probe_spec

from app import registry
from app.application import create_app
from app.core.config import load_settings
from app.core.log_files import MAX_BYTES, DailyLog, read_logs
from app.core.observability import external_api, file_log, is_application_log, log_event, project
from app.core.trace_report import report

AUTH = {"Authorization": "Bearer local-reader"}
LOGS = "/api/v1/traces/logs"
OVERVIEW = "/api/v1/traces/overview"
TIMELINE = "/api/v1/traces/timeline"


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


def test_log_cursor_across_chunks_files_and_new_writes(tmp_path):
    day = datetime.fromisoformat("2026-03-02").date()
    row = dict(
        service=project["name"],
        version=project["version"],
        environment="dev",
        timestamp="2026-03-02T18:10:02.321+00:00",
        level="INFO",
        event="http.request.completed",
        trace_id=None,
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
    current.write_bytes(
        ("\n".join(lines[40:] + [lines[-1].replace("req-1", "req-10")]) + "\n").encode()
    )
    assert current.stat().st_size > 65536
    result = []
    cursor = None
    for size in (100, 100, 100, 60):
        page = read_logs(
            tmp_path, day, correlation_id="req-1", cursor=cursor, allowed=is_application_log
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
