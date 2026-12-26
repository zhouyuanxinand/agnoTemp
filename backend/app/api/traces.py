"""追踪查询接口。复用 Agno 的查询逻辑，存储故障由平台返回固定提示。"""

import asyncio
import logging
import re
from functools import wraps

from agno.db.base import BaseDb
from agno.os.routers.traces import get_traces_router
from agno.os.settings import AgnoAPISettings
from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.exc import SQLAlchemyError

from app.core.observability import CORRELATION_ID, log_event
from app.core.tracing import check_store_errors, find_trace, flush_content


def _require_store(request: Request) -> None:
    if getattr(request.app.state, "trace_store", None) is None:
        raise HTTPException(503, "追踪存储未启用或暂时不可用")


def _not_found(detail: str) -> HTTPException:
    # 服务未登记追踪接口时返回不带标识的 404，前端据此区分「未启用」和「尚无记录」。
    return HTTPException(404, detail, headers={"X-Error-Code": "TRACE_NOT_FOUND"})


def _unavailable(exc: Exception) -> HTTPException:
    log_event("tracing.query_failed", level=logging.WARNING, error_type=type(exc).__name__)
    return HTTPException(503, "追踪存储暂时不可用")


def _guarded(endpoint, *, flush: bool):
    # Agno 2.5.5 的异步查询处理器直接调用同步 SQLite/PostgreSQL 接口。
    # 在工作线程内运行整个查询，避免写出批次或慢查询阻塞业务事件循环。
    async def read(*args, **kwargs):
        if flush:
            flush_content()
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
                _guarded(route.endpoint, flush=route.path == "/traces"),
                methods=list(route.methods),
                response_model=route.response_model,
                response_model_exclude_none=True,
                name=route.name,
                operation_id=route.operation_id,
                summary=route.summary,
                description=route.description,
            )

    @router.get("/api/v1/traces/lookup")
    def lookup(correlation_id: str, request: Request):
        """按请求 ID 找到最近结束的一次公开运行及其用量。批量写入时请稍后重试。"""
        if not CORRELATION_ID.fullmatch(correlation_id):
            raise HTTPException(422, "请求 ID 格式无效")
        found = _find(request.app.state.trace_store, correlation_id=correlation_id)
        if found is None:
            raise _not_found("没有找到该请求的追踪，请稍后重试")
        return found

    @router.get("/api/v1/traces/usage")
    def usage(trace_id: str, request: Request):
        """返回一次公开运行并入追踪记录的用量、入口和请求 ID。"""
        if not re.fullmatch(r"[a-f0-9]{32}", trace_id):
            raise HTTPException(422, "追踪 ID 格式无效")
        found = _find(request.app.state.trace_store, trace_id=trace_id)
        if found is None:
            raise _not_found("没有找到该追踪的用量记录")
        return found

    return router
