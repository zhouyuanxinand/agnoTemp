"""平台 JSON Lines 日志。请求只保留路由模板和可公开的运行元数据。"""

import json
import logging
import re
import sys
import tomllib
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import TYPE_CHECKING, TextIO

from agno.utils.log import agent_logger, team_logger, workflow_logger
from openinference.instrumentation.agno import AgnoInstrumentor
from opentelemetry.trace import Span, Tracer, get_current_span

from .config import APP_DIR

if TYPE_CHECKING:
    from app.api.control import ActiveRun

logger = logging.getLogger("agent_service")
CORRELATION_ID = re.compile(r"[a-zA-Z0-9._-]{1,64}")
_LOG_FIELDS = frozenset(
    "environment provider port entry_count entry_id entry_kind protocol run_id gateway_id method route status "
    "outcome duration_ms input_tokens output_tokens budget_ms error_code error_type source "
    "component_id model_id model_calls metered_calls cache_read_tokens reasoning_tokens "
    "ttft_ms tool_name tool_calls tool_errors tool_call_id attempt_id receipt_id args_sha256 "
    "step_id step_name workflow_steps step_errors trace_enabled trace_sample_rate".split()
)
RUN_ID = re.compile(r"[a-fA-F0-9]{32}|[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
with (APP_DIR.parent / "pyproject.toml").open("rb") as manifest:
    project = tomllib.load(manifest)["project"]


@dataclass(slots=True)
class RequestContext:
    correlation_id: str
    environment: str
    provider: str
    protocol: str
    tracer: Tracer | None = None
    run_span: Span | None = None
    bearer_digest: bytes | None = None
    run: "ActiveRun | None" = None


request_context = ContextVar[RequestContext | None]("request_context", default=None)


def _redact_sdk(record: logging.LogRecord) -> bool:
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


def guard_stream_tracing() -> None:
    # 1.2.9 在抑制追踪时错误 await Agno 异步生成器。只有实际流式运行受影响，
    # 仅停用已开启的进程级 Agno 自动插桩，保留宿主的 OTel Provider。
    instrumentor = AgnoInstrumentor()
    if instrumentor.is_instrumented_by_opentelemetry:
        instrumentor.uninstrument()
        log_event("tracing.agno_disabled", level=logging.WARNING)


def public_fields(fields: dict) -> dict:
    """日志和 Span 共用同一组可公开的标量。"""
    data = {}
    for key, value in fields.items():
        if key not in _LOG_FIELDS:
            continue
        if key in {"tool_call_id", "attempt_id", "receipt_id", "args_sha256"}:
            pattern = r"[a-f0-9]{64}" if key == "args_sha256" else r"[a-f0-9]{32}"
            if not isinstance(value, str) or not re.fullmatch(pattern, value):
                continue
            context = request_context.get()
            if context and context.bearer_digest == sha256(value.encode()).digest():
                continue
        if key == "gateway_id" and not (
            isinstance(value, str) and re.fullmatch(r"[a-f0-9]{32}", value)
        ):
            continue
        if key == "step_id" and not (
            isinstance(value, str) and re.fullmatch(r"s[1-9][0-9]{0,8}", value)
        ):
            continue
        if key in {"component_id", "model_id", "tool_name", "step_name"} and not (
            isinstance(value, str) and re.fullmatch(r"[\w.:-]{1,96}", value)
        ):
            continue
        if key == "run_id":
            # AG-UI 仍按协议回传 runId。日志和 Span 只接受未复用令牌的 UUID。
            if not isinstance(value, str) or not RUN_ID.fullmatch(value):
                continue
            context = request_context.get()
            digest = context.bearer_digest if context else None
            if digest and digest == sha256(value.encode()).digest():
                continue
        if value is None or isinstance(value, (str, int, float, bool)):
            data[key] = value
    return data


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
    }
    if context:
        data["correlation_id"] = context.correlation_id
    current = event_span or (context.run_span if context else None) or get_current_span()
    span = current.get_span_context()
    if span.is_valid:
        data.update(trace_id=f"{span.trace_id:032x}", span_id=f"{span.span_id:016x}")
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def log_event(event: str, *, level: int = logging.INFO, **fields) -> None:
    if logger.isEnabledFor(level):
        logger.log(level, _serialize(event, level, **fields))
