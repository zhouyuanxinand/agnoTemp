"""按服务启用 Agno 本地追踪。平台主动创建元数据 Span，内容级 Span 由 Agno 插桩生成。"""

import asyncio
import inspect
import json
import logging
import re
from contextlib import asynccontextmanager, contextmanager, nullcontext
from contextvars import ContextVar
from datetime import datetime
from functools import partial
from time import time_ns
from typing import Any
from urllib.parse import unquote, urlsplit

from agno.db.base import BaseDb
from agno.tracing import DatabaseSpanExporter
from agno.tracing.schemas import create_trace_from_spans
from openinference.instrumentation import suppress_tracing
from openinference.instrumentation.agno import AgnoInstrumentor
from opentelemetry import trace as trace_api
from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SpanExportResult
from opentelemetry.sdk.trace.id_generator import RandomIdGenerator
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.trace import (
    INVALID_SPAN,
    NonRecordingSpan,
    Span,
    Status,
    StatusCode,
    get_current_span,
    set_span_in_context,
    use_span,
)
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, scoped_session, sessionmaker

from .config import Settings
from .observability import (
    CORRELATION_ID,
    log_event,
    project,
    public_fields,
    request_context,
    task_id,
)

_store_failed = ContextVar("trace_store_failed", default=False)


class _TraceSession(Session):
    # Agno 2.5.5 在退出数据库会话后捕获异常，读返回空值，写返回 None。
    # 只在本服务独立的追踪库中标记本次操作失败，不保存异常、语句或参数。
    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None:
            _store_failed.set(True)
        return super().__exit__(exc_type, exc, tb)


@contextmanager
def check_store_errors():
    token = _store_failed.set(False)
    try:
        yield
    finally:
        failed = _store_failed.get()
        _store_failed.reset(token)
        if failed:
            raise SQLAlchemyError("追踪存储操作失败") from None


class _LocalExporter(DatabaseSpanExporter):
    def __init__(self, db, profile: str):
        super().__init__(db)
        # 复用 SQLite/PostgreSQL 各自的绑定与事务选项，不改宿主会话或业务数据库。
        factory = sessionmaker(class_=_TraceSession, **db.Session.session_factory.kw)
        db.Session = scoped_session(factory)
        self.profile = profile

    def export(self, spans):
        try:
            with check_store_errors():
                result = super().export(spans)
        except SQLAlchemyError:
            result = SpanExportResult.FAILURE
        if result == SpanExportResult.FAILURE:
            log_event("tracing.export_failed", level=logging.WARNING, environment=self.profile)
        return result

    def _export_sync(self, spans_by_trace):
        # Agno 默认将任一环节出错视为整次失败。根环节随最终结果最后导出，
        # 按公开运行的终态更新汇总，保留中间错误和原始环节计数。
        for spans in spans_by_trace.values():
            trace = create_trace_from_spans(spans)
            if trace:
                root = next((s for s in spans if not s.parent_span_id), None)
                if root and (outcome := root.attributes.get("outcome")):
                    trace.status = "OK" if outcome == "success" else "ERROR"
                self.db.upsert_trace(trace)
            self.db.create_spans(spans)


@asynccontextmanager
async def trace_store(settings: Settings, *, has_sources: bool):
    if not (has_sources and settings.trace_enabled and settings.trace_sample_rate):
        yield None
        return

    from agno.db.sqlite import SqliteDb

    db = None
    try:
        db = SqliteDb(db_file=str(settings.trace_file))
        # 引擎按需连接，在报告就绪前检查路径和数据库。离开连接即回滚。
        with db.db_engine.connect() as connection:
            connection.exec_driver_sql("BEGIN IMMEDIATE")
            connection.exec_driver_sql("PRAGMA schema_version")
    except (OSError, SQLAlchemyError) as exc:
        if db is not None:
            db.close()
        log_event(
            "tracing.unavailable",
            level=logging.WARNING,
            environment=settings.profile,
            error_type=type(exc).__name__,
        )
        yield None
        return
    # 独立 Provider，不更改宿主配置，也不把追踪数据库作为会话库交给 AgentOS。
    provider = TracerProvider(
        sampler=ParentBased(TraceIdRatioBased(settings.trace_sample_rate)), shutdown_on_exit=False
    )
    try:
        provider.add_span_processor(
            BatchSpanProcessor(_LocalExporter(db, settings.profile), schedule_delay_millis=1000)
        )
        yield provider.get_tracer(project["name"], project["version"])
    finally:
        await asyncio.to_thread(provider.shutdown)
        db.close()


def start_run(fields: dict) -> Span | None:
    context = request_context.get()
    if not context or not context.tracer:
        return None
    kind = fields["entry_kind"]
    attributes = {
        "service.name": project["name"],
        "service.version": project["version"],
        "environment": context.environment,
        "correlation_id": context.correlation_id,
    }
    if kind != "api":
        attributes[f"agno.{kind}.id"] = fields["entry_id"]
    upstream = get_current_span().get_span_context()
    if upstream.is_valid:
        attributes["upstream_trace_id"] = f"{upstream.trace_id:032x}"
    # 各次公开运行独立采样，避免同一上游请求中的多个入口互相覆盖。
    name = "http.request" if kind == "api" else f"{kind}.run"
    root = context.tracer.start_span(name, context=Context(), attributes=attributes)
    context.run_trace_id = root.get_span_context().trace_id
    if root.is_recording():
        context.run_span = root
        return root
    return None


def finish_span(span: Span | None, fields: dict, *, end: int | None = None) -> None:
    if span is None:
        return
    span.set_attributes({k: v for k, v in public_fields(fields).items() if v is not None})
    if identity := task_id():
        span.set_attribute("task_id", identity)
    span.set_status(StatusCode.OK if fields["outcome"] == "success" else StatusCode.ERROR)
    span.end(end_time=end)


def record_detail(event: str, fields: dict, *, end: int | None = None) -> None:
    """明细写入已采样的追踪。成功的明细只写 DEBUG，失败的明细同时按 WARNING 写入日志。"""
    context = request_context.get()
    child = None
    if context and context.tracer and context.run_span and context.run_span.is_recording():
        end = end or time_ns()
        duration = fields.get("duration_ms") or 0
        child = context.tracer.start_span(
            event,
            context=set_span_in_context(context.run_span),
            start_time=end - int(duration * 1_000_000),
        )
        finish_span(child, fields, end=end)
    # SDK 诊断只有代码位置。失败的环节按 WARNING 输出，默认级别下就能看到出错的是哪个工具、模型或步骤。
    level = logging.WARNING if fields.get("outcome") == "error" else logging.DEBUG
    log_event(event, level=level, event_span=child, **fields)


class _ContentProcessor(BatchSpanProcessor):
    """只暂存当前公开运行的根环节，等执行器校验完输出、汇总完步骤再投递。"""

    def on_end(self, span: ReadableSpan) -> None:
        from app.harness.execution import active_run

        stats = active_run.get()
        run_id = span.attributes.get("agno.run.id")
        # 流提前关闭时 OpenInference 来不及设置 agno.run.id，归属由当前执行上下文确定。
        if stats and span.parent is None and run_id in (None, stats.identity["run_id"]):
            stats.finish_content = partial(self._finish, span)
            return
        super().on_end(span)

    def _finish(self, span: ReadableSpan, fields: dict, output: dict | None) -> None:
        context = request_context.get()
        attributes = dict(span.attributes)
        metadata = public_fields(fields)
        if "run_id" not in metadata:
            attributes.pop("agno.run.id", None)
            attributes.pop("run_id", None)
        attributes.update(metadata)
        if context:
            attributes["correlation_id"] = context.correlation_id
            context.run_trace_id = span.get_span_context().trace_id
        if fields["outcome"] != "success":
            _record_failure(span, fields)
        elif output is not None:
            attributes["output.value"] = json.dumps(output, ensure_ascii=False)
        super().on_end(_copy(span, attributes))


def _copy(span: ReadableSpan, attributes, *, name=None, status=None) -> ReadableSpan:
    # 结束后的 Span 属性不可修改，只能带着新的属性集生成副本再交给存储。
    return ReadableSpan(
        name=name or span.name,
        context=span.get_span_context(),
        parent=span.parent,
        resource=span.resource,
        attributes=attributes,
        events=(),
        links=(),
        kind=span.kind,
        instrumentation_scope=span.instrumentation_scope,
        status=status or span.status,
        start_time=span.start_time,
        end_time=span.end_time,
    )


def _secret_values(settings: Settings) -> tuple[str, ...]:
    """过滤平台凭据的原值及其出现在 JSON 消息中的转义形式。"""
    values = (
        settings.api_key,
        settings.trace_api_key,
        settings.azure_api_key,
        settings.openai_api_key,
        settings.trace_db_url,
    )
    secrets = {value.get_secret_value() for value in values if value}
    if settings.trace_db_url:
        password = urlsplit(settings.trace_db_url.get_secret_value()).password
        if password:
            secrets.update((password, unquote(password)))
    for value in tuple(secrets):
        # 工具结果可能再次作为模型消息序列化。
        for _ in range(2):
            value = json.dumps(value, ensure_ascii=False)[1:-1]
            secrets.add(value)
    return tuple(sorted(secrets, key=len, reverse=True))


def _without_secrets(span: ReadableSpan, secrets: tuple[str, ...]) -> ReadableSpan:
    def clean(value):
        if isinstance(value, str):
            for secret in secrets:
                value = value.replace(secret, "[REDACTED]")
        elif isinstance(value, (tuple, list)):
            return [clean(item) for item in value]
        return value

    # Agno 单独保存 status.description。只保留平台定义的失败类别，
    # 不把 SDK 异常原文、异常事件或栈信息交给存储。
    status = span.status
    if status.status_code == StatusCode.ERROR:
        code = span.attributes.get("error_code") if span.name == "run.failed" else None
        message = f"{_OUTCOME_REASONS[code]}（{code}）" if code in _OUTCOME_REASONS else "执行失败"
        status = Status(StatusCode.ERROR, clean(message))
    attrs = {clean(key): clean(value) for key, value in span.attributes.items()}
    for key in ("run_id", "agno.run.id"):
        if key in attrs and not public_fields({"run_id": attrs[key]}):
            del attrs[key]
    return _copy(span, attrs, name=clean(span.name), status=status)


class _ContentIds(RandomIdGenerator):
    """两个独立的库使用同一次运行的 Trace ID，按相同采样率保留整次运行。"""

    def generate_trace_id(self) -> int:
        context = request_context.get()
        if context and context.run_trace_id is not None:
            return context.run_trace_id
        return super().generate_trace_id()


class _StoreExporter(_LocalExporter):
    def __init__(self, db: BaseDb, settings: Settings):
        super().__init__(db, settings.profile)
        self.secrets = _secret_values(settings)

    def export(self, spans) -> SpanExportResult:
        return super().export([_without_secrets(span, self.secrets) for span in spans])


_content: TracerProvider | None = None


def flush_content() -> None:
    if _content is not None:
        _content.force_flush(5000)


_OUTCOME_REASONS = {
    "WORKFLOW_STEP_FAILED": "工作流步骤失败",
    "OUTPUT_VALIDATION_FAILED": "输出校验未通过",
    "RUN_TIMEOUT": "运行超时",
    "RUN_CANCELLED": "运行已取消",
    "STREAM_INCOMPLETE": "输出流未正常结束",
}


def _content_tracer():
    context = request_context.get()
    if _content is None or (context and not context.content_tracing):
        return None
    return _content.get_tracer(project["name"], project["version"])


def capture_context():
    """隔离宿主插桩。只让本次运行的内容环节继承同一次运行的父节点。"""
    if _content_tracer() is None:
        return suppress_tracing()
    context = request_context.get()
    parent = get_current_span().get_span_context()
    if context and parent.is_valid and parent.trace_id != context.run_trace_id:
        return use_span(INVALID_SPAN)
    return nullcontext()


def isolated_stream(source):
    # OpenInference 1.2.9 的抑制分支会 await 异步生成器。仅在宿主已包装的
    # 本次调用上取原始迭代器，保留宿主对其他请求的插桩，也不改写 Agno 方法。
    if _content_tracer() is None and inspect.isasyncgen(source):
        if source.__qualname__ == "_RunWrapper.arun_stream":
            call = inspect.getasyncgenlocals(source)
            return call["wrapped"](*call["args"], **call["kwargs"])
    return source


def _record_failure(root: ReadableSpan, fields: dict) -> None:
    """保留 Agno 原始环节状态，另标出平台最终失败的类别。"""
    tracer = _content_tracer()
    if tracer is None:
        return
    try:
        span = tracer.start_span(
            "run.failed",
            context=set_span_in_context(NonRecordingSpan(root.get_span_context())),
            attributes=public_fields(
                {
                    key: fields[key]
                    for key in ("outcome", "error_code", "error_type", "duration_ms")
                    if fields.get(key) is not None
                }
            ),
        )
        span.set_status(StatusCode.ERROR)
        span.end()
    except Exception:
        # 结果说明只是补充信息，不能影响运行本身的收尾。
        return


def _content_text(content) -> str | None:
    """模型消息的正文统一转成文本。非文本内容按 JSON 保留，不丢弃。"""
    if content is None:
        return None
    if isinstance(content, str):
        return content or None
    return json.dumps(content, ensure_ascii=False, default=str)


def start_model_turn(model, messages) -> Span | None:
    """本地模型不经过供应商客户端，Agno 插桩看不到它，由平台为每一轮调用生成模型环节。

    Agno 把「调用模型、执行工具、再次调用模型」放在同一次模型入口里完成，所以在本地模型
    每一轮真正被调用的地方记录，工具调用之后的那一轮才能带上工具结果单独成为环节。
    """
    tracer = _content_tracer()
    if tracer is None:
        return None
    try:
        return tracer.start_span(
            f"{model.id}.model",
            attributes={
                "openinference.span.kind": "LLM",
                "llm.model_name": model.id,
                "input.value": json.dumps(
                    [
                        {
                            "role": item.role,
                            "content": _content_text(getattr(item, "content", None)),
                        }
                        for item in messages
                    ],
                    ensure_ascii=False,
                ),
            },
        )
    except Exception:
        return None


def finish_model_turn(span: Span | None, response, failure: str | None) -> None:
    """结束本地模型的一轮调用。response 是这一轮的响应，可以是工具调用或文本，失败时为空。"""
    if span is None:
        return
    try:
        if response is not None:
            calls = [
                call.to_dict() if hasattr(call, "to_dict") else call
                for call in getattr(response, "tool_calls", None) or []
            ]
            output = (
                json.dumps(calls, ensure_ascii=False, default=str)
                if calls
                else _content_text(getattr(response, "content", None))
            )
            if output:
                span.set_attribute("output.value", output)
        # 与 Agno 插桩的环节一致：成功时明确标记，页面上不显示为「未标记」。
        if failure:
            span.set_status(StatusCode.ERROR, failure)
        else:
            span.set_status(StatusCode.OK)
        span.end()
    except Exception:
        span.end()


def trace_database(settings: Settings) -> BaseDb | None:
    """按配置创建内容级追踪库对象，此时不建立连接。缺少驱动或路径不可用时保持追踪关闭。"""
    try:
        if settings.trace_db_url:
            from agno.db.postgres import PostgresDb

            return PostgresDb(id="traces", db_url=settings.trace_db_url.get_secret_value())
        from agno.db.sqlite import SqliteDb

        return SqliteDb(id="traces", db_file=str(settings.content_trace_file))
    except (ImportError, OSError, SQLAlchemyError, ValueError) as exc:
        log_event(
            "tracing.unavailable",
            level=logging.WARNING,
            environment=settings.profile,
            error_type=type(exc).__name__,
            trace_backend="postgres" if settings.trace_db_url else "sqlite",
        )
        return None


@asynccontextmanager
async def content_store(settings: Settings, db: BaseDb | None, *, has_entries: bool):
    """私有 Provider 仅服务本次启动。已有宿主采集器或存储异常时只停用内容追踪。"""
    global _content
    if db is None or not has_entries or not settings.collect_content:
        yield None
        return
    instrumentor = AgnoInstrumentor()
    if (
        _content is not None
        or instrumentor.is_instrumented_by_opentelemetry
        or not isinstance(trace_api.get_tracer_provider(), trace_api.ProxyTracerProvider)
    ):
        log_event("tracing.host_provider", level=logging.WARNING)
        db.close()
        yield None
        return
    backend = "postgres" if settings.trace_db_url else "sqlite"
    try:
        # 沿用 Agno 的建表及结构校验，不删除已有记录，也不自行迁移。
        with db.db_engine.connect() as connection:
            if backend == "postgres":
                connection.exec_driver_sql("SELECT 1")
            else:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
                connection.exec_driver_sql("PRAGMA schema_version")
        for kind in ("traces", "spans"):
            db._get_table(table_type=kind, create_table_if_not_found=True)
    except (OSError, SQLAlchemyError, AttributeError, TypeError, ValueError) as store_error:
        db.close()
        log_event(
            "tracing.unavailable",
            level=logging.WARNING,
            environment=settings.profile,
            error_type=type(store_error).__name__,
            trace_backend=backend,
        )
        yield None
        return
    provider = TracerProvider(
        sampler=ParentBased(TraceIdRatioBased(settings.trace_sample_rate)),
        id_generator=_ContentIds(),
        shutdown_on_exit=False,
    )
    provider.add_span_processor(
        _ContentProcessor(_StoreExporter(db, settings), schedule_delay_millis=1000)
    )
    try:
        instrumentor.instrument(tracer_provider=provider)
        _content = provider
        yield db
    finally:
        _content = None
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
        await asyncio.to_thread(provider.shutdown)
        db.close()


def find_trace(
    db: BaseDb, *, correlation_id: str | None = None, trace_id: str | None = None
) -> dict[str, Any] | None:
    """读取一次公开运行的根 Span：按请求关联 ID 取最近结束的一次，或按追踪 ID。只读查询。

    没有记录时返回空值，存储异常向调用方抛出，由接口区分未找到和存储不可用。
    """
    if correlation_id is not None and not CORRELATION_ID.fullmatch(correlation_id):
        return None
    if trace_id is not None and not re.fullmatch(r"[a-f0-9]{32}", trace_id):
        return None
    engine = db.db_engine
    postgres = engine.dialect.name == "postgresql"
    # Agno 的 PostgreSQL 后端默认把表建在独立的 Schema 中，查询时需要带上。
    schema = getattr(db, "db_schema", None)
    if postgres and isinstance(schema, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", schema):
        table = f'"{schema}".agno_spans'
    else:
        table = "agno_spans"
    if correlation_id is not None:
        attribute = (
            "attributes ->> 'correlation_id'"
            if postgres
            else "json_extract(attributes, '$.correlation_id')"
        )
        condition, key = f"{attribute} = :key ORDER BY end_time DESC", correlation_id
    elif trace_id is not None:
        condition, key = "trace_id = :key", trace_id
    else:
        return None
    query = text(
        f"SELECT trace_id, attributes, start_time, end_time FROM {table} "
        f"WHERE parent_span_id IS NULL AND {condition} LIMIT 1"
    )
    with engine.connect() as connection:
        row = connection.execute(query, {"key": key}).first()
        if row is None:
            return None
        fields = _attributes(row[1])
        # 兼容未在根环节保存终态的历史记录。
        if "outcome" not in fields:
            outcome_query = text(
                f"SELECT attributes FROM {table} WHERE trace_id = :trace "
                "AND parent_span_id IS NOT NULL AND name = 'run.failed' LIMIT 1"
            )
            outcome = connection.execute(outcome_query, {"trace": row[0]}).first()
            if outcome:
                fields.update(_attributes(outcome[0]))
    public = public_fields(fields)
    # 用量接口只在非成功时附加 outcome，正常运行的终态由列表、详情的 status 表达。
    if public.get("outcome") == "success":
        del public["outcome"]
    if row[2] and row[3]:
        started, ended = _moment(row[2]), _moment(row[3])
        public.setdefault("duration_ms", round((ended - started).total_seconds() * 1000, 1))
    # 请求 ID 不在通用白名单里，单独按格式校验后返回，供页面显示和复制。
    identifier = fields.get("correlation_id")
    if isinstance(identifier, str) and CORRELATION_ID.fullmatch(identifier):
        public["correlation_id"] = identifier
    return {"trace_id": row[0], **public}


def _attributes(stored) -> dict:
    return json.loads(stored) if isinstance(stored, str) else dict(stored or {})


def _moment(value) -> datetime:
    # SQLite 以文本保存时间，PostgreSQL 返回时间对象。
    if isinstance(value, str):
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    return value
