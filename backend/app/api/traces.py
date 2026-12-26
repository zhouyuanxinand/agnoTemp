"""追踪查询接口。复用 Agno 的查询逻辑，存储故障由平台返回固定提示。"""

import asyncio
import logging
import re
import sqlite3
from datetime import UTC, date, datetime
from functools import wraps
from typing import Annotated, Literal

from agno.db.base import BaseDb
from agno.os.routers.traces import get_traces_router
from agno.os.routers.traces.schemas import TraceSummary
from agno.os.settings import AgnoAPISettings
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import AwareDatetime
from sqlalchemy.exc import SQLAlchemyError

from app.core.config import Settings
from app.core.log_files import read_logs
from app.core.observability import CORRELATION_ID, is_application_log, log_event, project
from app.core.trace_report import report
from app.core.tracing import check_store_errors, find_trace, flush_content

OVERVIEW = "/api/v1/traces/overview"
TIMELINE = "/api/v1/traces/timeline"
LOGS = "/api/v1/traces/logs"
SUMMARIES = "/api/v1/traces/summaries"


def _require_store(request: Request) -> None:
    if getattr(request.app.state, "trace_store", None) is None:
        raise HTTPException(503, "追踪存储未启用或暂时不可用")
    # 列表、直达详情和用量可能并发读取。鉴权后在同步依赖的工作线程里
    # 等已结束的批次写完，避免先读到子节点却找不到根节点及其用量。
    flush_content()


def _not_found(detail: str) -> HTTPException:
    # 服务未登记追踪接口时返回不带标识的 404，前端据此区分「未启用」和「尚无记录」。
    return HTTPException(404, detail, headers={"X-Error-Code": "TRACE_NOT_FOUND"})


def _unavailable(exc: Exception) -> HTTPException:
    log_event("tracing.query_failed", level=logging.WARNING, error_type=type(exc).__name__)
    return HTTPException(503, "追踪存储暂时不可用")


def diagnostics_router(settings: Settings) -> APIRouter:
    """独立于内容库的同源只读查询。同步 I/O 由 FastAPI 放在线程池执行。"""
    router = APIRouter(tags=["运行诊断"])

    def metadata(request: Request, **filters):
        tracer = getattr(request.app.state, "run_tracer", None)
        if tracer is None and getattr(request.app.state, "has_sources", True):
            raise HTTPException(503, "元数据追踪暂时不可用")
        try:
            # 空项目只读历史记录，不为查询建库。已有采集器先提交已结束的批次。
            if tracer and not tracer.span_processor.force_flush(timeout_millis=1000):
                raise HTTPException(503, "元数据追踪尚未写入")
            return report(settings.trace_file, **filters)
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError) as exc:
            raise _unavailable(exc) from None

    if settings.show_overview:

        @router.get(OVERVIEW, summary="获取运行概览")
        def overview(
            request: Request,
            limit: int = Query(100, ge=1, le=500),
            entry_id: str | None = None,
            since: datetime | None = None,
            until: datetime | None = None,
        ):
            if any(t and t.tzinfo is None for t in (since, until)) or (
                since and until and since >= until
            ):
                raise HTTPException(422, "请提供带时区的有效起止时间")
            return metadata(
                request,
                overview=True,
                limit=limit,
                entry_id=entry_id,
                since=since.astimezone(UTC).isoformat() if since else None,
                until=until.astimezone(UTC).isoformat() if until else None,
            )

        @router.get(TIMELINE, summary="查看调用时间轴")
        def timeline(
            request: Request, trace_id: str | None = None, correlation_id: str | None = None
        ):
            if (
                (trace_id is None) == (correlation_id is None)
                or (trace_id is not None and not re.fullmatch(r"[a-f0-9]{32}", trace_id))
                or (correlation_id is not None and not CORRELATION_ID.fullmatch(correlation_id))
            ):
                raise HTTPException(422, "请提供一个有效的追踪 ID 或请求 ID")
            rows = metadata(request, trace_id=trace_id, correlation_id=correlation_id)
            if not rows:
                raise _not_found("尚无该请求的元数据追踪")
            return rows

    if settings.show_logs:

        @router.get(LOGS, summary="查询应用日志")
        def logs(
            day: Annotated[date | None, Query(alias="date")] = None,
            correlation_id: str | None = None,
            trace_id: str | None = Query(None, pattern=r"^[a-f0-9]{32}$"),
            cursor: str | None = Query(None, pattern=r"^[0-9]{1,9}-[0-9]{1,10}$"),
        ):
            if correlation_id is not None and not CORRELATION_ID.fullmatch(correlation_id):
                raise HTTPException(422, "请求 ID 格式无效")
            try:
                return read_logs(
                    settings.log_root / project["name"],
                    day or datetime.now(UTC).date(),
                    correlation_id=correlation_id,
                    trace_id=trace_id,
                    cursor=cursor,
                    allowed=lambda row: is_application_log(row)
                    and row["environment"] == settings.profile,
                )
            except OSError:
                raise HTTPException(503, "日志文件暂时不可读") from None

    return router


def _guarded(endpoint):
    # Agno 2.5.5 的异步查询处理器直接调用同步 SQLite/PostgreSQL 接口。
    # 在工作线程内运行整个查询，避免慢查询阻塞业务事件循环。
    async def read(*args, **kwargs):
        with check_store_errors():
            return await endpoint(*args, **kwargs)

    @wraps(endpoint)
    async def call(*args, **kwargs):
        try:
            return await asyncio.to_thread(asyncio.run, read(*args, **kwargs))
        except HTTPException as exc:
            if exc.status_code == 404:
                exc.headers = {**(exc.headers or {}), "X-Error-Code": "TRACE_NOT_FOUND"}
            if exc.status_code < 500:
                raise
            raise _unavailable(exc) from None
        except Exception as exc:
            raise _unavailable(exc) from None

    return call


def _find(store, **keys):
    try:
        return find_trace(store, **keys)
    except (SQLAlchemyError, ValueError, TypeError) as exc:
        # 库可连接时，历史记录的 JSON 或起止时间也可能无法解析。
        raise _unavailable(exc) from None


def traces_router(db: BaseDb | None) -> APIRouter:
    """沿用 Agno 的路径，便于托管仪表盘直连。不把追踪库交给 AgentOS 充当会话库。"""
    router = APIRouter(tags=["追踪"], dependencies=[Depends(_require_store)])

    async def unavailable():
        # 追踪库对象无法创建时仍登记路径，由上面的依赖统一说明存储不可用。
        return None

    if db is None:
        for path in ("/traces", "/traces/{trace_id}", "/trace_session_stats"):
            router.add_api_route(path, unavailable, methods=["GET"])
    else:
        agno = get_traces_router(dbs={db.id: [db]}, settings=AgnoAPISettings(os_security_key=None))
        for route in agno.routes:
            router.add_api_route(
                route.path,
                _guarded(route.endpoint),
                methods=list(route.methods),
                response_model=route.response_model,
                response_model_exclude_none=True,
                name=route.name,
                operation_id=route.operation_id,
                summary=route.summary,
                description=route.description,
            )

    @router.get(SUMMARIES, operation_id="listTraceSummaries", summary="分页查看内容追踪摘要")
    def summaries(
        request: Request,
        page: int = Query(1, ge=1),
        limit: int = Query(10, ge=1, le=100),
        status: Literal["OK", "ERROR"] | None = None,
        start_time: AwareDatetime | None = None,
    ):
        # Agno 原生 /traces 会逐条读取所有 Span 并附带输入。控制台选中详情后才需要正文。
        try:
            with check_store_errors():
                rows, total = request.app.state.trace_store.get_traces(
                    page=page,
                    limit=limit,
                    status=status,
                    start_time=start_time.astimezone(UTC) if start_time else None,
                )
            fields = {
                "trace_id",
                "name",
                "status",
                "duration",
                "start_time",
                "end_time",
                "total_spans",
                "error_count",
            }
            return {
                "data": [TraceSummary.from_trace(row).model_dump(include=fields) for row in rows],
                "meta": {
                    "page": page,
                    "limit": limit,
                    "total_count": total,
                    "total_pages": (total + limit - 1) // limit,
                },
            }
        except Exception as exc:
            raise _unavailable(exc) from None

    @router.get("/api/v1/traces/lookup", summary="按请求关联内容追踪")
    def lookup(correlation_id: str, request: Request):
        """按请求 ID 找到最近结束的一次公开运行及其用量。批量写入时请稍后重试。"""
        if not CORRELATION_ID.fullmatch(correlation_id):
            raise HTTPException(422, "请求 ID 格式无效")
        found = _find(request.app.state.trace_store, correlation_id=correlation_id)
        if found is None:
            raise _not_found("没有找到该请求的追踪，请稍后重试")
        return found

    @router.get("/api/v1/traces/usage", summary="查询追踪用量")
    def usage(trace_id: str, request: Request):
        """返回一次公开运行并入追踪记录的用量、入口和请求 ID。"""
        if not re.fullmatch(r"[a-f0-9]{32}", trace_id):
            raise HTTPException(422, "追踪 ID 格式无效")
        found = _find(request.app.state.trace_store, trace_id=trace_id)
        if found is None:
            raise _not_found("没有找到该追踪的用量记录")
        return found

    return router
