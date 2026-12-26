from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse
from fastapi.sse import EventSourceResponse

from app.core.config import Settings
from app.core.contracts import CatalogItem
from app.harness.execution import RunError
from app.registry import Entry

from .control import begin_run
from .events import workflow_events


async def run_error_response(_: Request, exc: RunError) -> JSONResponse:
    if exc.code == "RUN_CANCELLED":
        return JSONResponse(
            status_code=409, content={"detail": {"code": exc.code, "message": "运行已取消"}}
        )
    return JSONResponse(
        status_code=502,
        content={"detail": {"code": f"{exc.agent_id}_failed", "message": str(exc)}},
    )


def _handler(entry: Entry):
    # 为每个入口绑定独立的请求类型，保留 FastAPI 的输入校验和 OpenAPI 示例。
    request_model = entry.spec.request

    async def run(request: request_model, http: Request):
        component = entry.component.deep_copy()
        run = begin_run(http, component)
        result = await component.arun(
            input=request.to_agent_input(), user_id=request.biz_id, run_id=run.run_id
        )
        # 公开字段已在执行器中按输出别名序列化，避免把序列化别名再次当作输入校验。
        return JSONResponse(result.content)

    return run


def api_router(settings: Settings, registry: list[Entry]) -> APIRouter:
    router = APIRouter(tags=["平台"])
    items = [entry.catalog_item() for entry in registry]

    @router.get("/api/health", summary="查询服务状态")
    async def health(response: Response):
        """返回服务状态、环境、模型提供方及鉴权要求。"""
        if settings.workbench_enabled:
            response.headers["X-Run-Debug"] = "enabled"
        return {
            "status": "ok",
            "profile": settings.profile,
            "provider": settings.model_provider,
            "auth_required": settings.api_key is not None,
        }

    def capabilities(response: Response) -> None:
        response.headers["Cache-Control"] = "no-store"
        if settings.show_logs:
            response.headers["X-Log-Viewer"] = "bearer"
        if settings.show_overview:
            response.headers["X-Trace-Overview"] = "bearer"
        if items:
            response.headers["X-Run-Control"] = "cancel-v1"
            if settings.collect_content and settings.trace_api_key:
                response.headers["X-Trace-Viewer"] = "bearer"
            features = ["keepalive"]
            if any(item.protocol == "events" for item in items):
                features.append("step-id")
            response.headers["X-Stream-Features"] = ", ".join(features)
            response.headers["X-Run-Timeout-Seconds"] = str(settings.run_timeout_seconds or "off")

    @router.head("/api/v1/catalog", operation_id="getCatalogCapabilities", summary="查询可用能力")
    async def catalog_headers():
        response = Response()
        capabilities(response)
        return response

    @router.get("/api/v1/catalog", summary="获取公开入口清单")
    async def catalog(response: Response) -> list[CatalogItem]:
        """按注册顺序返回调试台所需的公开入口，不暴露内部模型与凭据。"""
        capabilities(response)
        return items

    for entry in registry:
        router.add_api_route(
            entry.json_path,
            _handler(entry),
            methods=["POST"],
            name=entry.spec.operation or f"run_{entry.component.id}",
            description=entry.spec.description,
            response_model=entry.component.output_schema,
        )

        if entry.kind == "workflow":
            router.add_api_route(
                entry.stream_path,
                workflow_events(entry.component, entry.spec.request),
                methods=["POST"],
                name=f"stream_{entry.component.id}",
                response_class=EventSourceResponse,
                responses={200: {"content": {"text/event-stream": {}}}},
            )

    return router
