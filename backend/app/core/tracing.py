"""按服务启用 Agno 本地追踪。平台主动创建元数据 Span，内容级 Span 由 Agno 插桩生成。"""

import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from time import time_ns
from typing import Any

from agno.db.base import BaseDb
from agno.tracing import DatabaseSpanExporter
from openinference.instrumentation.agno import AgnoInstrumentor
from opentelemetry import trace as trace_api
from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    SpanExportResult,
    SpanProcessor,
)
from opentelemetry.sdk.trace.sampling import ParentBased, TraceIdRatioBased
from opentelemetry.trace import (
    NonRecordingSpan,
    Span,
    StatusCode,
    get_current_span,
    set_span_in_context,
)
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import observability
from .config import Settings
from .observability import (
    CORRELATION_ID,
    log_event,
    project,
    public_fields,
    request_context,
)


class _LocalExporter(DatabaseSpanExporter):
    def __init__(self, db, profile: str):
        super().__init__(db)
        self.profile = profile

    def export(self, spans):
        result = super().export(spans)
        if result == SpanExportResult.FAILURE:
            log_event("tracing.export_failed", level=logging.WARNING, environment=self.profile)
        return result


@asynccontextmanager
async def trace_store(settings: Settings, *, has_entries: bool):
    if not (has_entries and settings.trace_enabled and settings.trace_sample_rate):
        yield None
        return

    from agno.db.sqlite import SqliteDb
    from sqlalchemy.exc import SQLAlchemyError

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
        f"agno.{kind}.id": fields["entry_id"],
    }
    upstream = get_current_span().get_span_context()
    if upstream.is_valid:
        attributes["upstream_trace_id"] = f"{upstream.trace_id:032x}"
    # 各次公开运行独立采样，避免同一上游请求中的多个入口互相覆盖。
    root = context.tracer.start_span(f"{kind}.run", context=Context(), attributes=attributes)
    if root.is_recording():
        context.run_span = root
        return root
    return None


def finish_span(span: Span | None, fields: dict, *, end: int | None = None) -> None:
    if span is None:
        return
    span.set_attributes({k: v for k, v in public_fields(fields).items() if v is not None})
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


class _UsageProcessor(SpanProcessor):
    """导出前把最外层公开运行的用量并入 Agno 生成的根 Span。"""

    def __init__(self, inner: SpanProcessor):
        self.inner = inner

    def on_start(self, span, parent_context=None) -> None:
        self.inner.on_start(span, parent_context)

    def on_end(self, span: ReadableSpan) -> None:
        self.inner.on_end(_with_usage(span))

    def shutdown(self) -> None:
        self.inner.shutdown()

    def force_flush(self, timeout_millis: int = 30000) -> bool:
        return self.inner.force_flush(timeout_millis)


def _copy(span: ReadableSpan, attributes) -> ReadableSpan:
    # 结束后的 Span 属性不可修改，只能带着新的属性集生成副本再交给存储。
    return ReadableSpan(
        name=span.name,
        context=span.get_span_context(),
        parent=span.parent,
        resource=span.resource,
        attributes=attributes,
        events=span.events,
        links=span.links,
        kind=span.kind,
        instrumentation_scope=span.instrumentation_scope,
        status=span.status,
        start_time=span.start_time,
        end_time=span.end_time,
    )


def _with_usage(span: ReadableSpan) -> ReadableSpan:
    try:
        # 执行器在调用期间登记最外层运行，避免模块导入互相依赖。
        from app.harness.execution import active_run

        stats = active_run.get()
        if (
            span.parent is not None
            or stats is None
            or span.attributes.get("agno.run.id") != stats.identity["run_id"]
        ):
            return span
        context = request_context.get()
        attributes = public_fields({**stats.identity, **stats.totals()})
        if context:
            attributes["correlation_id"] = context.correlation_id
        # 记住根 Span，运行结束后才能在它下面补记平台判定的结果。
        stats.content_root = span.get_span_context()
        return _copy(span, {**dict(span.attributes), **attributes})
    except Exception:
        # 用量只是补充信息，任何异常都不能影响追踪记录本身。
        return span


def _secret_values(settings: Settings) -> tuple[str, ...]:
    """服务令牌、模型密钥和追踪库地址的实际值。过短的值不参与剔除，避免改动正常内容。"""
    values = (
        settings.api_key,
        settings.azure_api_key,
        settings.openai_api_key,
        settings.trace_db_url,
    )
    return tuple(
        dict.fromkeys(
            value.get_secret_value()
            for value in values
            if value is not None and len(value.get_secret_value()) >= 8
        )
    )


def _redact(value, secrets: tuple[str, ...]):
    def clean(text: str) -> str:
        for secret in secrets:
            text = text.replace(secret, "[REDACTED]")
        return text

    if isinstance(value, str):
        return clean(value)
    return [clean(item) if isinstance(item, str) else item for item in value]


def _without_secrets(span: ReadableSpan, secrets: tuple[str, ...]) -> ReadableSpan:
    """插桩按参数名过滤密钥。这里再按已配置凭据的实际值检查全部属性，覆盖自定义参数名。"""
    if not secrets:
        return span
    changed = {}
    for key, value in span.attributes.items():
        items = value if isinstance(value, (list, tuple)) else [value]
        if any(
            isinstance(item, str) and any(secret in item for secret in secrets) for item in items
        ):
            changed[key] = _redact(value, secrets)
    return _copy(span, {**dict(span.attributes), **changed}) if changed else span


@dataclass(slots=True)
class _ContentTracing:
    exporter: DatabaseSpanExporter
    batch: BatchSpanProcessor
    provider: TracerProvider


_content: _ContentTracing | None = None


class _StoreExporter(DatabaseSpanExporter):
    """服务未启用追踪或已经停止时，不向任何库写入。"""

    def __init__(self):
        super().__init__(db=None)
        self.secrets: tuple[str, ...] = ()

    def export(self, spans) -> SpanExportResult:
        if self.db is None:
            return SpanExportResult.SUCCESS
        return super().export([_without_secrets(span, self.secrets) for span in spans])


def _content_tracing(settings: Settings) -> _ContentTracing | None:
    # OpenTelemetry 每个进程只安装一个 Provider。重复启动时沿用，只更换导出目标。
    global _content
    if _content is not None:
        return _content
    if isinstance(trace_api.get_tracer_provider(), TracerProvider):
        # 宿主已安装全局 Provider，内容级 Span 会随它的处理器导出到未知目标，因此不启用。
        log_event("tracing.host_provider", level=logging.WARNING)
        return None
    exporter = _StoreExporter()
    batch = BatchSpanProcessor(exporter, schedule_delay_millis=1000)
    current = TracerProvider(
        sampler=ParentBased(TraceIdRatioBased(settings.trace_sample_rate)), shutdown_on_exit=False
    )
    trace_api.set_tracer_provider(current)
    current.add_span_processor(_UsageProcessor(batch))
    _content = _ContentTracing(exporter, batch, current)
    return _content


def flush_content() -> None:
    """把尚未写入的内容级 Span 交给存储，查询前调用可读到刚结束的运行。"""
    if _content is not None:
        _content.batch.force_flush(5000)


_OUTCOME_REASONS = {
    "OUTPUT_VALIDATION_FAILED": "输出校验未通过",
    "RUN_TIMEOUT": "运行超时",
    "RUN_CANCELLED": "运行已取消",
    "STREAM_INCOMPLETE": "输出流未正常结束",
}


def _content_tracer():
    # 只有服务正在使用内容级追踪时才有导出目标，其余情况不生成任何 Span。
    if _content is None or not observability.content_tracing_enabled:
        return None
    return _content.provider.get_tracer(project["name"], project["version"])


def record_outcome(stats, fields: dict) -> None:
    """运行在 Agno 结束之后才判定失败时，在追踪里补一个出错的子环节。

    根 Span 由 Agno 插桩生成，Agent 正常返回后它的状态已是成功。平台的输出校验、超时和
    取消发生在其后，只有补记这个环节，追踪才会标为出错并说明原因。
    """
    if fields.get("outcome") in (None, "success"):
        return
    tracer = _content_tracer()
    parent = getattr(stats, "content_root", None)
    if tracer is None or parent is None:
        return
    code = fields.get("error_code") or "RUN_FAILED"
    reason = _OUTCOME_REASONS.get(code, "运行失败")
    try:
        span = tracer.start_span(
            "run.failed",
            context=set_span_in_context(NonRecordingSpan(parent)),
            attributes=public_fields(
                {
                    key: fields[key]
                    for key in ("outcome", "error_code", "error_type", "duration_ms")
                    if fields.get(key) is not None
                }
            ),
        )
        span.set_status(StatusCode.ERROR, f"{reason}（{code}）")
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
    except (ImportError, OSError) as exc:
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
    """启动时检查内容级追踪库。不可用时服务照常运行，追踪查询返回 503。"""
    if db is None or not (has_entries and settings.trace_enabled and settings.trace_sample_rate):
        yield None
        return
    backend = "postgres" if settings.trace_db_url else "sqlite"
    try:
        with db.db_engine.connect() as connection:
            if backend == "postgres":
                connection.exec_driver_sql("SELECT 1")
            else:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
                connection.exec_driver_sql("PRAGMA schema_version")
        # Agno 在第一条记录写入时才建表。启动时沿用同一条建表路径，空库查询才能按没有记录处理。
        for kind in ("traces", "spans"):
            db._get_table(table_type=kind, create_table_if_not_found=True)
    except (OSError, SQLAlchemyError, AttributeError, TypeError) as store_error:
        log_event(
            "tracing.unavailable",
            level=logging.WARNING,
            environment=settings.profile,
            error_type=type(store_error).__name__,
            trace_backend=backend,
        )
        yield None
        return
    tracing = _content_tracing(settings)
    if tracing is None:
        db.close()
        yield None
        return
    tracing.exporter.db = db
    tracing.exporter.secrets = _secret_values(settings)
    # 内容级 Span 由 OpenInference 的 Agno 插桩生成，与 Agno 的 setup_tracing 做法一致。
    observability.content_tracing_enabled = True
    instrumentor = AgnoInstrumentor()
    if not instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.instrument(tracer_provider=tracing.provider)
    try:
        yield db
    finally:
        tracing.batch.force_flush(5000)
        observability.content_tracing_enabled = False
        tracing.exporter.db = None
        tracing.exporter.secrets = ()
        # 服务停止属于正常收尾，直接停用插桩，不按异常告警处理。
        if instrumentor.is_instrumented_by_opentelemetry:
            instrumentor.uninstrument()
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
    flush_content()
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
    # 平台在运行结束后补记的结果环节，带有最终的运行结果和总耗时。
    outcome_query = text(
        f"SELECT attributes FROM {table} WHERE trace_id = :trace "
        "AND parent_span_id IS NOT NULL AND name = 'run.failed' LIMIT 1"
    )
    with engine.connect() as connection:
        row = connection.execute(query, {"key": key}).first()
        outcome = (
            connection.execute(outcome_query, {"trace": row[0]}).first()
            if row is not None
            else None
        )
    if row is None:
        return None
    fields = _attributes(row[1])
    public = public_fields(fields)
    if row[2] and row[3]:
        started, ended = _moment(row[2]), _moment(row[3])
        public["duration_ms"] = round((ended - started).total_seconds() * 1000, 1)
    if outcome is not None:
        public.update(public_fields(_attributes(outcome[0])))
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
