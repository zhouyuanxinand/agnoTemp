"""同一次公开运行只记录一个开始和一个最终结果。"""

import asyncio
import hmac
import json
import logging
import secrets
from collections import Counter
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import perf_counter
from uuid import uuid4

import httpx
from agno.exceptions import ModelAuthenticationError, ModelProviderError
from agno.metrics import RunMetrics
from agno.run.cancel import cleanup_run
from agno.team import Team
from agno.workflow import Workflow
from anyio import CancelScope
from openai import APITimeoutError
from openinference.instrumentation import suppress_tracing
from pydantic import ValidationError

from app.core.observability import guard_stream_tracing, log_event, request_context
from app.core.tracing import finish_span, record_detail, start_run

from .budget import Budget, BudgetExceeded, current_budget
from .deadline import expired_budget


def require_foreground(background: object) -> None:
    # AgentOS 会将 Workflow 表单的额外字段按原始字符串传给 arun。
    value = "" if background is None else str(background).strip().lower()
    if value not in {"", "0", "false", "off", "no", "n", "f"}:
        raise ValueError("此入口仅支持前台运行，后台执行需单独接入持久任务")


def milliseconds(seconds: float | None) -> float | None:
    return round(seconds * 1000, 2) if seconds is not None else None


@dataclass(frozen=True, slots=True)
class ToolAttempt:
    started: float
    tool_call_id: str | None
    attempt_id: str
    args_sha256: str | None


def _json_value(value):
    # JSON 编码器会把非字符串键转换成字符串。拒绝此类歧义，也不对任意对象调用 str。
    if type(value) is dict:
        return all(type(k) is str and _json_value(v) for k, v in value.items())
    if type(value) is list:
        return all(_json_value(v) for v in value)
    return value is None or type(value) in (bool, int, float, str)


@dataclass
class RunStats:
    identity: dict
    _tool_key: bytes = field(
        default_factory=lambda: secrets.token_bytes(32), init=False, repr=False
    )
    budget: Budget | None = field(default_factory=current_budget)
    pages: dict = field(default_factory=dict, repr=False)
    tool_workers: set[asyncio.Task] = field(default_factory=set)
    errors: dict[str, str] = field(default_factory=dict)
    usage: dict[str, tuple[int, int]] = field(default_factory=dict)
    token_details: Counter[str] = field(default_factory=Counter)
    model_calls: int = 0
    metered_calls: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    workflow_steps: int = 0
    step_errors: int = 0
    ttft_ms: float | None = None

    @contextmanager
    def capture(self):
        context = request_context.get()
        control = context.run if context and active_run.get() is None else None
        if control:
            control.task = asyncio.current_task()
        token = active_run.set(self)
        try:
            with suppress_tracing():
                yield
        except asyncio.CancelledError as exc:
            # 只将本次显式取消转换为终态。连接断开和外层超时仍由 ASGI 处理。
            if control and exc.args and exc.args[0] is control.cancel_signal:
                raise RunError(self.identity["entry_id"], "RUN_CANCELLED") from None
            raise
        finally:
            if control:
                control.task = None
            active_run.reset(token)

    async def result(self, invoke, *args, **kwargs):
        with self.capture():
            result = await invoke(*args, stream=False, **kwargs)
        self.collect(result)
        if self.budget:
            self.budget.check()
        return result

    async def tool_stream(self, source, name):
        worker = asyncio.current_task()
        self.tool_workers.add(worker)
        try:
            if self.budget:
                async with self.budget.slot(name):
                    async for item in source:
                        yield item
            else:
                async for item in source:
                    yield item
        finally:
            self.tool_workers.discard(worker)

    async def cancel_pending(self):
        async def cancel(pending):
            for task in pending:
                if not task.cancelling():
                    task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        # Agno 2.5.5 让独立任务消费异步工具与并行步骤。先由委派任务收回成员，
        # 避免重复取消打断成员的异步清理。只在本次运行失败时保护收尾。
        with CancelScope(shield=True):
            await cancel(list(self.tool_workers))
            current = asyncio.current_task()
            await cancel(
                [
                    task
                    for task in asyncio.all_tasks()
                    if task is not current and task.get_context().get(active_run) is self
                ]
            )

    async def events(self, invoke, *args, **kwargs):
        guard_stream_tracing()
        # 只在消费上游时绑定上下文。跨任务关闭异步生成器不能复用上次 yield 的令牌。
        with self.capture():
            source = aiter(invoke(*args, stream=True, **kwargs))
        end = object()
        try:
            while True:
                with self.capture():
                    event = await anext(source, end)
                if self.budget:
                    self.budget.check()
                if event is end:
                    return
                if hasattr(event, "metrics") or hasattr(event, "step_results"):
                    self.collect(event)
                # 不把迟到的事件交给已关闭的流，否则执行器可能停在 yield，跳过清理。
                if expired_budget() is not None:
                    raise RunError(self.identity["entry_id"], "RUN_TIMEOUT")
                yield event
        finally:
            if hasattr(source, "aclose"):
                with self.capture():
                    await source.aclose()

    def collect(self, response) -> None:
        # Agno 已按每个 Agent 或 Team 主控的 run_id 累计模型轮次。
        # 同一运行可能同时出现在成员列表、流完成事件和工作流步骤里。
        metrics = getattr(response, "metrics", None)
        key = getattr(response, "run_id", None) or getattr(response, "step_run_id", None)
        if key == self.identity["run_id"] and isinstance(metrics, RunMetrics):
            self.ttft_ms = milliseconds(metrics.time_to_first_token)
        if (
            key
            and isinstance(metrics, RunMetrics)
            and (metrics.input_tokens or metrics.output_tokens)
        ):
            self.usage[key] = (metrics.input_tokens, metrics.output_tokens)
        for attr in ("member_responses", "step_executor_runs", "step_results", "steps"):
            for child in getattr(response, attr, None) or ():
                self.collect(child)

    def tool_call_key(self, component, name, value) -> str | None:
        if not isinstance(value, str) or not value.strip():
            return None
        raw = json.dumps([component, name, value], separators=(",", ":")).encode()
        return hmac.digest(self._tool_key, b"call\0" + raw, "sha256")[:16].hex()

    def start_tool(self, call_key, arguments) -> ToolAttempt:
        started = perf_counter()
        self.tool_calls += 1
        fingerprint = None
        try:
            if type(arguments) is dict and _json_value(arguments):
                raw = json.dumps(
                    arguments, sort_keys=True, separators=(",", ":"), allow_nan=False
                ).encode()
                fingerprint = hmac.digest(self._tool_key, b"args\0" + raw, "sha256").hex()
        except (TypeError, ValueError, RecursionError, OverflowError):
            # 不可规范化的参数缺证，不能改变执行结果或重试。
            pass
        return ToolAttempt(started, call_key, uuid4().hex, fingerprint)

    def tool(
        self,
        component_id: str | None,
        name: str | None,
        outcome: str,
        started: float | ToolAttempt,
        *,
        completed: bool = False,
    ) -> None:
        attempt = started if isinstance(started, ToolAttempt) else None
        start_time = attempt.started if attempt else started
        self.tool_errors += int(outcome == "error")
        record_detail(
            "tool.finished",
            dict(
                self.identity,
                component_id=component_id,
                tool_name=name,
                tool_call_id=attempt.tool_call_id if attempt else None,
                attempt_id=attempt.attempt_id if attempt else None,
                args_sha256=attempt.args_sha256 if attempt else None,
                # 本机采集号仅标识已收到的 SDK 完成事件。取消和异常清理没有回执。
                receipt_id=uuid4().hex if completed and attempt else None,
                outcome=outcome,
                duration_ms=milliseconds(perf_counter() - start_time),
            ),
        )

    def step(
        self, name: str | None, success: bool, duration: float | None, step_id: str | None = None
    ) -> None:
        self.workflow_steps += 1
        self.step_errors += int(not success)
        record_detail(
            "workflow.step.finished",
            dict(
                self.identity,
                step_name=name,
                step_id=step_id,
                outcome="success" if success else "error",
                duration_ms=milliseconds(duration),
            ),
        )

    def totals(self):
        # 运行值包含未接入调用观察器的模型。Agno 为缺失值补 0 时只采信逐轮明细。
        totals = {
            "input_tokens": sum(item[0] for item in self.usage.values())
            or self.token_details.get("input_tokens"),
            "output_tokens": sum(item[1] for item in self.usage.values())
            or self.token_details.get("output_tokens"),
            "cache_read_tokens": self.token_details.get("cache_read_tokens"),
            "reasoning_tokens": self.token_details.get("reasoning_tokens"),
            "ttft_ms": self.ttft_ms,
            "model_calls": self.model_calls,
            "metered_calls": self.metered_calls,
            "tool_calls": self.tool_calls,
            "tool_errors": self.tool_errors,
        }
        if self.identity["entry_kind"] == "workflow":
            totals.update(workflow_steps=self.workflow_steps, step_errors=self.step_errors)
        return totals


active_run = ContextVar[RunStats | None]("active_run", default=None)


class RunError(Exception):
    """对外只给出固定提示，日志使用稳定的失败类别。"""

    message = "生成失败，请检查模型配置或稍后重试"

    def __init__(self, agent_id: str, code: str = "RUN_FAILED"):
        self.agent_id = agent_id
        self.code = code
        super().__init__(self.message)


def error_code(exc: Exception) -> str:
    if isinstance(exc, BudgetExceeded):
        return str(exc)
    if isinstance(exc, RunError):
        return exc.code
    if isinstance(exc, ValidationError):
        return "OUTPUT_VALIDATION_FAILED"
    if isinstance(exc, ModelAuthenticationError):
        return "MODEL_AUTH_FAILED"
    timeouts = (TimeoutError, httpx.TimeoutException, APITimeoutError)
    if isinstance(exc, timeouts) or isinstance(exc.__cause__, timeouts):
        return "MODEL_TIMEOUT"
    if isinstance(exc, ModelProviderError):
        return {
            401: "MODEL_AUTH_FAILED",
            403: "MODEL_AUTH_FAILED",
            408: "MODEL_TIMEOUT",
            429: "MODEL_RATE_LIMITED",
            504: "MODEL_TIMEOUT",
        }.get(exc.status_code, "MODEL_UNAVAILABLE")
    return "INTERNAL_ERROR"


def public_error(code: str) -> str:
    if code in {"RUN_TIMEOUT", "RUN_CANCELLED"}:
        return code
    if code == "OUTPUT_VALIDATION_FAILED":
        return "OUTPUT_INVALID"
    if code == "STREAM_INCOMPLETE":
        return "STREAM_INTERRUPTED"
    if code.startswith("MODEL_"):
        return "MODEL_UNAVAILABLE"
    return "RUN_FAILED"


@asynccontextmanager
async def observe_run(component, kwargs):
    if parent := active_run.get():
        yield parent
        return

    context = request_context.get()
    run_id = context.run.run_id if context and context.run else kwargs.get("run_id") or str(uuid4())
    kwargs["run_id"] = run_id
    fields = {
        "entry_kind": (
            "workflow"
            if isinstance(component, Workflow)
            else "team" if isinstance(component, Team) else "agent"
        ),
        "entry_id": component.id,
        "protocol": context.protocol if context else "python",
        "run_id": run_id,
    }
    if context:
        fields["provider"] = context.provider
    span = start_run(fields)
    log_event("run.started", **fields)
    started = perf_counter()
    stats = RunStats(fields.copy())
    outcome = "error"
    if context and context.run:
        # 读取表单和校验请求时仍可失败，此时不能给 Agno 留下预取消标记。
        context.run.running = True
    try:
        yield stats
        if stats.budget:
            stats.budget.check()
        outcome = "success"
    except (asyncio.CancelledError, GeneratorExit):
        fields["error_code"] = "RUN_CANCELLED"
        outcome = "cancelled"
        raise
    except Exception as exc:
        fields["error_code"] = error_code(exc)
        if fields["error_code"] == "RUN_FAILED":
            fields["error_code"] = stats.errors.get(run_id, "RUN_FAILED")
        fields["error_type"] = type(exc).__name__
        if fields["error_code"] == "RUN_CANCELLED":
            outcome = "cancelled"
        elif stats.budget and stats.budget.failure:
            fields["error_code"] = stats.budget.failure
            fields["error_type"] = "BudgetExceeded"
            raise RunError(component.id, stats.budget.failure) from None
        raise
    finally:
        if budget := expired_budget():
            outcome = "timeout"
            fields.update(error_code="RUN_TIMEOUT", budget_ms=round(budget * 1000))
        if outcome != "success":
            await stats.cancel_pending()
        stats.pages.clear()
        # 2.5.5 的 Workflow 中断会跳过清理。最后一段交付时也可能收到迟到的取消。
        if (isinstance(component, Workflow) and outcome != "success") or (
            context and context.run and context.run.cancelling
        ):
            cleanup_run(run_id)
        if context and context.run:
            context.run.running = False
            if failure := fields.get("error_code"):
                context.run.error_code = public_error(failure)
        fields.update(
            outcome=outcome,
            duration_ms=round((perf_counter() - started) * 1000, 1),
            **stats.totals(),
        )
        finish_span(span, fields)
        log_event(
            "run.finished",
            level=logging.ERROR if outcome in {"error", "timeout"} else logging.INFO,
            **fields,
        )
