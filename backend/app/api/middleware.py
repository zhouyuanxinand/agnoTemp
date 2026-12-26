"""HTTP 请求关联、访问控制与异常响应。流式响应逐条转发。"""

import asyncio
import logging
from hashlib import sha256
from hmac import compare_digest
from time import perf_counter
from uuid import uuid4

from pydantic import ValidationError
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import ClientDisconnect, HTTPConnection, Request
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.config import Settings
from app.core.contracts import user_text
from app.core.observability import (
    CORRELATION_ID,
    RequestContext,
    log_event,
    public_fields,
    request_context,
)
from app.core.tracing import finish_span, start_run
from app.harness.execution import RunStats, require_foreground

from .control import begin_run
from .traces import LOGS, OVERVIEW, SUMMARIES, TIMELINE


def checked_text(content: object) -> str:
    """表单和 AG-UI 不经过 JSON 请求模型，复用同一正文约束。"""
    try:
        return user_text.validate_python(content)
    except ValidationError:
        raise HTTPException(422, "请检查正文是否为空或超过允许长度") from None


async def validate_native_message(request: HTTPConnection) -> None:
    # 复用 FastAPI 缓存的表单校验正文和执行方式，保留 Agno 收到的原文。
    context = request_context.get()
    if isinstance(request, Request) and context and context.protocol == "native" and context.run:
        form = await request.form()
        checked_text(form.get("message"))
        # 绑定会话存储后，Agno 能在返回前写入待执行记录。平台只管理本次请求。
        try:
            require_foreground(form.get("background"))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None


def _trace_path(path: str) -> bool:
    path = path.rstrip("/")
    return path in {
        "/traces",
        "/trace_session_stats",
        "/api/v1/traces/lookup",
        "/api/v1/traces/usage",
    } or path.startswith("/traces/")


def business_api(path: str) -> bool:
    return path.startswith("/api/") and path != "/api/health" and not path.startswith("/api/v1/")


async def observe_api(request: HTTPConnection):
    """在 FastAPI 匹配路由后记录模板。已登记的协议沿用执行器自己的根节点。"""
    context = request_context.get()
    path = request.scope["route"].path
    if not (
        isinstance(request, Request)
        and context
        and context.protocol == "native"
        and business_api(path)
        and request.method != "OPTIONS"
    ):
        yield
        return
    context.protocol = "http"
    context.content_tracing = False
    fields = dict(
        entry_kind="api",
        entry_id=f"{request.method} {path}",
        protocol="http",
        provider=context.provider,
        **context.revisions,
    )
    start_run(fields)
    context.api_stats = RunStats(fields)
    with context.api_stats.capture():
        yield


class RequestMiddleware:
    """在最外层同时保护 AgentOS、AG-UI 与业务路由，逐条转发 SSE。"""

    def __init__(
        self,
        app: ASGIApp,
        settings: Settings,
        protocols: dict[str, str],
        native=None,
        viewer=False,
        pages=False,
    ):
        self.app = app
        self.key = settings.api_key
        self.pages = pages
        self.environment = settings.profile
        self.provider = settings.model_provider
        self.revisions = settings.revisions
        self.log_health_checks = settings.log_health_checks
        # 暂停查看时仍须从关联 ID 中排除已配置的令牌。
        self.trace_key = settings.trace_api_key
        self.credential_digests = frozenset(
            sha256(item.get_secret_value().encode()).digest()
            for item in (self.key, self.trace_key, settings.openai_api_key, settings.azure_api_key)
            if item
        )
        self.viewer = viewer and self.trace_key is not None
        self.readers = {
            OVERVIEW: settings.show_overview,
            TIMELINE: settings.show_overview,
            LOGS: settings.show_logs,
            SUMMARIES: self.viewer,
        }
        self.dashboard_origins = settings.trace_dashboard_origins if self.viewer else ()
        self.dashboard = CORSMiddleware(
            self._dispatch,
            allow_origins=self.dashboard_origins,
            allow_methods=["GET"],
            allow_headers=["Authorization"],
            expose_headers=["X-Correlation-ID", "X-Error-Code"],
        )
        self.protocols = protocols
        self.native = native or {}

    def _authorized(self, path: str, headers: Headers, query: bool, method: str | None) -> bool:
        key = self.trace_key if query else self.key
        if (
            self.pages
            and method in {"GET", "HEAD"}
            and (path == "/" or path.startswith(("/console/", "/app/")))
        ):
            return True
        if not key or path in {"/health", "/api/health", "/home"} or path.startswith("/home/"):
            return True
        expected = f"Bearer {key.get_secret_value()}"
        return compare_digest(headers.get("authorization", "").encode(), expected.encode())

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        if (
            self.dashboard_origins
            and scope.get("method") in {"GET", "OPTIONS"}
            and _trace_path(scope["path"])
            and Headers(scope=scope).get("origin") in self.dashboard_origins
        ):
            await self.dashboard(scope, receive, send)
            return
        await self._dispatch(scope, receive, send)

    async def _dispatch(self, scope: Scope, receive: Receive, send: Send) -> None:
        headers = Headers(scope=scope)
        path = scope["path"]
        route = path.rstrip("/")
        query = scope["type"] == "http" and (route in self.readers or _trace_path(path))
        # 在鉴权和建立日志、追踪上下文之前替换误用的令牌，拒绝响应也遵循相同规则。
        scheme, _, credential = headers.get("authorization", "").strip().partition(" ")
        bearer = credential.strip() if scheme.lower() == "bearer" else ""
        digests = self.credential_digests
        if bearer:
            digests = digests | {sha256(bearer.encode()).digest()}

        def public_id(name: str) -> str:
            value = headers.get(name, "")
            if (
                not CORRELATION_ID.fullmatch(value)
                or value in headers.getlist("x-run-key")
                or value.lower().startswith("sk-")
                or sha256(value.encode()).digest() in digests
            ):
                return ""
            return value

        request_id = public_id("x-correlation-id") or uuid4().hex
        gateway_id = public_id("x-gateway-id")
        state = getattr(scope.get("app"), "state", None)
        context = RequestContext(
            request_id,
            self.environment,
            self.provider,
            self.protocols.get(path, "native"),
            getattr(state, "run_tracer", None),
            credential_digests=digests,
            content_tracing=getattr(state, "trace_store", None) is not None,
            revisions=self.revisions,
        )
        token = request_context.set(context)
        started = perf_counter()
        status = None
        failure = None

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                outgoing = MutableHeaders(scope=message)
                outgoing["x-correlation-id"] = request_id
                if query:
                    outgoing["cache-control"] = "no-store"
                if status in {401, 403}:
                    outgoing["x-error-code"] = "AUTH_FAILED"
                elif status == 422:
                    outgoing["x-error-code"] = "INPUT_VALIDATION_FAILED"
                elif status >= 400:
                    outgoing.setdefault("x-error-code", "RUN_FAILED")
                if run := context.run:
                    outgoing["cache-control"] = "no-store"
                    if public_fields({"run_id": run.run_id}):
                        outgoing["x-run-id"] = run.run_id
                    if run.error_code:
                        outgoing["x-error-code"] = run.error_code
            elif message["type"] == "websocket.accept":
                status = 101
            await send(message)

        try:
            if query and not self.readers.get(route, self.viewer):
                await JSONResponse({"detail": "Not Found"}, status_code=404)(
                    scope, receive, send_with_id
                )
                return
            if not self._authorized(path, headers, query, scope.get("method")):
                if scope["type"] == "websocket":
                    status = 403
                    await send({"type": "websocket.close", "code": 1008})
                else:
                    error = JSONResponse(
                        {"detail": "需要有效的追踪查看令牌" if query else "需要有效的服务访问令牌"},
                        status_code=401,
                        headers={"WWW-Authenticate": "Bearer"},
                    )
                    await error(scope, receive, send_with_id)
                return
            # 原生表单由 AgentOS 直接处理，在请求进入 SDK 前使用同一套登记和冲突检查。
            if scope.get("method") == "POST" and path in self.native:
                try:
                    begin_run(Request(scope), self.native[path])
                except HTTPException as exc:
                    error = JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
                    await error(scope, receive, send_with_id)
                    return
            await self.app(scope, receive, send_with_id)
        except (asyncio.CancelledError, ClientDisconnect) as exc:
            failure = exc
            raise
        except Exception as exc:
            failure = exc
            # 头已发出时只能保留原状态并中断，禁止对同一次请求发送第二个响应。
            if scope["type"] != "http" or status is not None:
                raise
            error = JSONResponse(
                {
                    "detail": {
                        "code": "internal_error",
                        "message": "服务处理失败，请按请求 ID 查看日志",
                    }
                },
                status_code=500,
            )
            await error(scope, receive, send_with_id)
        finally:
            if context.run:
                scope["app"].state.active_runs.pop(context.run.run_id, None)
            try:
                self._log_request(scope, status, started, failure, gateway_id)
            finally:
                request_context.reset(token)

    def _log_request(
        self,
        scope: Scope,
        status: int | None,
        started: float,
        failure: BaseException | None,
        gateway_id: str,
    ) -> None:
        event, level = "http.request.completed", logging.INFO
        reason = {}
        context = request_context.get()
        run = context.run
        if run and run.error_code == "RUN_CANCELLED":
            event = "http.request.cancelled"
            reason["error_code"] = "RUN_CANCELLED"
        elif isinstance(failure, (asyncio.CancelledError, ClientDisconnect)):
            event = "http.request.cancelled"
        elif failure is not None:
            event, level = "http.request.failed", logging.ERROR
            reason["error_type"] = type(failure).__name__
        elif status in {401, 403}:
            event, level = "auth.denied", logging.WARNING
            reason["error_code"] = "AUTH_FAILED"
        elif status is None or status >= 500:
            event, level = "http.request.failed", logging.ERROR
        elif status >= 400:
            event, level = "http.request.rejected", logging.WARNING
            if status == 422:
                reason["error_code"] = "INPUT_VALIDATION_FAILED"
        elif scope["path"] in {"/health", "/api/health"} and not self.log_health_checks:
            level = logging.DEBUG
        fields = dict(
            method=scope.get("method", "WS"),
            route=getattr(scope.get("route"), "path", "unmatched"),
            gateway_id=gateway_id,
            status=status,
            duration_ms=round((perf_counter() - started) * 1000, 1),
            **reason,
        )
        if stats := context.api_stats:
            if event == "http.request.cancelled":
                outcome = "cancelled"
            elif status == 504:
                outcome = "timeout"
            else:
                outcome = "success" if event == "http.request.completed" else "error"
            fields.update(stats.identity, outcome=outcome, **stats.totals())
            finish_span(context.run_span, fields)
        log_event(event, level=level, **fields)
