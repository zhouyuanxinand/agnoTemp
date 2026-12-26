"""平台 JSON Lines 日志。请求只保留路由模板和可公开的运行元数据。"""

import asyncio
import json
import logging
import re
import sys
import tomllib
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from hashlib import sha256
from time import perf_counter
from typing import TYPE_CHECKING, TextIO
from uuid import uuid4
from weakref import WeakKeyDictionary

from agno.utils.log import agent_logger, team_logger, workflow_logger
from opentelemetry.trace import Span, Tracer, get_current_span

from .config import APP_DIR, REVISION_PATTERN
from .log_files import DailyLog

if TYPE_CHECKING:
    from app.api.control import ActiveRun
    from app.harness.execution import RunStats

logger = logging.getLogger("agent_service")
file_log = ContextVar[DailyLog | None]("file_log", default=None)
_tasks = WeakKeyDictionary()
CORRELATION_ID = re.compile(r"[a-zA-Z0-9._-]{1,64}")
_LOG_FIELDS = frozenset(
    "environment provider port entry_count entry_id entry_kind protocol run_id gateway_id method route status "
    "outcome duration_ms input_tokens output_tokens budget_ms error_code error_type source dependency "
    "component_id model_id model_calls metered_calls cache_read_tokens reasoning_tokens "
    "ttft_ms model_round skill_name tool_name tool_calls tool_errors tool_limit_rejections "
    "step_id step_name workflow_steps step_errors trace_enabled content_trace_enabled "
    "trace_sample_rate trace_backend revision config_revision task_id".split()
)
_ENVELOPE = {
    "timestamp",
    "level",
    "event",
    "service",
    "version",
    "environment",
    "correlation_id",
    "task_id",
    "trace_id",
    "span_id",
}
RUN_ID = re.compile(r"[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
with (APP_DIR.parent / "pyproject.toml").open("rb") as manifest:
    project = tomllib.load(manifest)["project"]


def task_id() -> str | None:
    """协程继承请求上下文，但每个 Task 各有一个与任务名称无关的 ID。"""
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None
    if task is None:
        return None
    if task not in _tasks:
        _tasks[task] = uuid4().hex
    return _tasks[task]


@dataclass(slots=True)
class RequestContext:
    correlation_id: str
    environment: str
    provider: str
    protocol: str
    tracer: Tracer | None = None
    run_span: Span | None = None
    credential_digests: frozenset[bytes] = frozenset()
    run: "ActiveRun | None" = None
    api_stats: "RunStats | None" = None
    run_trace_id: int | None = None
    content_tracing: bool = False
    revisions: dict[str, str] = field(default_factory=dict)
    owner_task: str | None = field(default_factory=task_id)


request_context = ContextVar[RequestContext | None]("request_context", default=None)


def _redact_sdk(record: logging.LogRecord) -> bool:
    if getattr(record, "_agent_redacted", False):
        return True
    # AG-UI 会把主动取消再次按异常记录。保留 run.finished 的取消终态，避免误报。
    if record.name == "agno.os.interfaces.agui.router" and record.exc_info:
        context = request_context.get()
        if context and context.run and context.run.error_code == "RUN_CANCELLED":
            return False
    # Agno 的独立处理器会直接打印模型内容、格式化参数和异常堆栈。
    record.msg = _serialize(
        "sdk.diagnostic",
        record.levelno,
        source=f"{record.name}.{record.module}.{record.funcName}:{record.lineno}",
    )
    record.args = ()
    record.exc_info = record.exc_text = record.stack_info = None
    record._agent_redacted = True
    return True


def _redact_child(record: logging.LogRecord) -> bool:
    # 传播到父处理器时不会再经过父日志器。共享处理器上的其他应用日志保持不变。
    if record.name.startswith(("agno.", "agno-team.", "agno-workflow.")):
        return _redact_sdk(record)
    return True


class _DiagnosticHandler(logging.StreamHandler):
    def handleError(self, record: logging.LogRecord) -> None:
        # 标准处理器写入失败时会打印当前异常链，即使 LogRecord 已脱敏。
        with suppress(OSError, ValueError):
            print(_serialize("sdk.write_failed", logging.ERROR), file=sys.stderr)


def configure_agno_logging(*, stream: TextIO | None = None, level: str = "INFO") -> None:
    sources = (agent_logger, team_logger, workflow_logger)
    if stream is not None:
        # 服务进程使用单行输出，避免 RichHandler 自动换行。
        handler = _DiagnosticHandler(stream)
        handler.setLevel(level)
        for source in sources:
            source.handlers = [handler]
        # Uvicorn 会在应用异常退出时再次记录 ASGI 堆栈。
        logging.getLogger("uvicorn.error").addFilter(_redact_sdk)
    for source in sources:
        # 模块重新载入后旧处理器的类对象会改变。按来源识别，合并 Agno 默认输出，保留宿主处理器。
        installed = any(isinstance(handler, _DiagnosticHandler) for handler in source.handlers)
        for handler in tuple(source.handlers):
            kind = type(handler)
            if kind.__module__ != "agno.utils.log" or kind.__name__ != "ColoredRichHandler":
                continue
            source.removeHandler(handler)
            if not installed:
                plain = _DiagnosticHandler()
                plain.setLevel(handler.level)
                source.addHandler(plain)
                installed = True
        for handler in source.handlers:
            handler.addFilter(_redact_child)
    # 在创建 Agent 时安装，直接调用和 HTTP 服务均受保护。重复注册同一过滤器只生效一次。
    for source in (
        *sources,
        logging.getLogger("agno.os.interfaces.agui.router"),
        logging.getLogger("openai._base_client"),
    ):
        source.addFilter(_redact_sdk)
    # OpenAI SDK 的 DEBUG 日志包含完整 messages 和供应商错误详情。
    sdk_logger = logging.getLogger("openai")
    sdk_logger.setLevel(max(logging.INFO, sdk_logger.getEffectiveLevel()))


def public_fields(fields: dict) -> dict:
    """日志和 Span 共用同一组可公开的标量。"""
    data = {}
    for key, value in fields.items():
        if key not in _LOG_FIELDS:
            continue
        if key in {"revision", "config_revision"} and not (
            isinstance(value, str) and re.fullmatch(REVISION_PATTERN, value)
        ):
            continue
        if key in {"gateway_id", "task_id"} and not (
            isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value)
        ):
            continue
        if key == "step_id" and not (
            isinstance(value, str) and re.fullmatch(r"s[1-9][0-9]{0,8}", value)
        ):
            continue
        if key in {
            "component_id",
            "model_id",
            "tool_name",
            "skill_name",
            "step_name",
            "dependency",
        } and not (isinstance(value, str) and re.fullmatch(r"[\w.:-]{1,96}", value)):
            continue
        if key in {"model_id", "skill_name", "tool_name", "run_id"}:
            # AG-UI 仍按协议回传 runId。日志和 Span 只接受未复用令牌的 UUID。
            if key == "run_id" and (not isinstance(value, str) or not RUN_ID.fullmatch(value)):
                continue
            context = request_context.get()
            if value.lower().startswith("sk-") or (
                context and sha256(value.encode()).digest() in context.credential_digests
            ):
                continue
        if value is None or isinstance(value, (str, int, float, bool)):
            data[key] = value
    return data


def is_application_log(row: object) -> bool:
    """查看器只返回当前应用生成的固定结构，不透传自由文本和其他日志格式。"""
    return (
        isinstance(row, dict)
        and _ENVELOPE <= row.keys() <= _ENVELOPE | _LOG_FIELDS
        and row["service"] == project["name"]
        and isinstance(row["timestamp"], str)
        and all(value is None or type(value) in (str, int, float, bool) for value in row.values())
    )


def _serialize(event: str, level: int, *, event_span: Span | None = None, **fields) -> str:
    context = request_context.get()
    data = {
        "timestamp": datetime.now(UTC).isoformat(timespec="milliseconds"),
        "level": logging.getLevelName(level),
        "event": event,
        "service": project["name"],
        "version": project["version"],
        "environment": context.environment if context else "standalone",
        **public_fields(fields),
        "task_id": task_id() or (context.owner_task if context else None),
    }
    if context:
        data["correlation_id"] = context.correlation_id
        data.update(context.revisions)
    current = event_span or (context.run_span if context else None) or get_current_span()
    span = current.get_span_context()
    if span.is_valid:
        data.update(trace_id=f"{span.trace_id:032x}", span_id=f"{span.span_id:016x}")
    elif context and context.tracer is None and context.run_trace_id is not None:
        data["trace_id"] = f"{context.run_trace_id:032x}"
    if sink := file_log.get():
        # 文件的基础要素固定。未采样、非请求事件的空标识不伪造为有效 ID。
        for key in ("correlation_id", "trace_id", "span_id"):
            data.setdefault(key, None)
    line = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    if sink:
        try:
            sink.write(data["timestamp"][:10], line)
        except (OSError, ValueError):
            # 磁盘故障时保留标准输出和明确告警，不打印原始异常或日志参数。
            with suppress(OSError, ValueError):
                print('{"event":"log.write_failed","level":"ERROR"}', file=sys.stderr)
    return line


def log_event(event: str, *, level: int = logging.INFO, **fields) -> None:
    if file_log.get() or logger.isEnabledFor(level):
        logger.log(level, _serialize(event, level, **fields))


def correlation_headers() -> dict[str, str]:
    context = request_context.get()
    return {"X-Correlation-ID": context.correlation_id} if context else {}


@contextmanager
def external_api(dependency: str):
    """调用方传固定依赖名，在块内检查响应状态。保留异常语义，不记录 URL 和异常消息。"""
    started = perf_counter()
    try:
        yield correlation_headers()
    except Exception as exc:
        status = getattr(getattr(exc, "response", None), "status_code", None)
        log_event(
            "external_api.failed",
            level=logging.WARNING,
            dependency=dependency,
            status=status if isinstance(status, int) else None,
            error_type=type(exc).__name__,
            error_code="EXTERNAL_API_FAILED",
            duration_ms=round((perf_counter() - started) * 1000, 2),
        )
        raise
