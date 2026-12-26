"""记录 Agno 每轮模型和工具调用，不复制消息或工具参数。"""

import asyncio
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import contextmanager
from time import perf_counter, time_ns

from agno.models.response import ModelResponse, ModelResponseEvent

from app.core.observability import correlation_headers
from app.core.tracing import record_detail
from app.harness.execution import active_run, error_code, milliseconds


def _token_fields(metrics):
    # 有的模型只提供 Agno 指标。其默认 0 不能证明供应商实际返回了该分项。
    reports = getattr(metrics, "provider_metrics", None) or {}
    metered = metrics and (metrics.input_tokens or metrics.output_tokens)
    cached = getattr(metrics, "cache_read_tokens", None)
    reasoning = getattr(metrics, "reasoning_tokens", None)
    return {
        "input_tokens": metrics.input_tokens if reports.get("input_reports", metered) else None,
        "output_tokens": metrics.output_tokens if reports.get("output_reports", metered) else None,
        "cache_read_tokens": cached if cached or reports.get("cache_read_reports") else None,
        "reasoning_tokens": reasoning if reasoning or reports.get("reasoning_reports") else None,
    }


def _record_model(stats, identity, *, tokens=None, end=None, **fields):
    tokens = tokens or {}
    if stats:
        stats.model_calls += 1
        fields["model_round"] = stats.model_calls
        if tokens.get("input_tokens") is not None and tokens.get("output_tokens") is not None:
            stats.metered_calls += 1
        stats.token_details.update({k: v for k, v in tokens.items() if v is not None})
    record_detail("model.finished", {**identity, **fields, **tokens}, end=end)


@contextmanager
def model_call(model_id: str):
    """直调第三方 SDK 时包围一次真实调用。只接受明确上报的计数，不传响应正文。"""
    stats = active_run.get()
    identity = dict(stats.identity if stats else {}, model_id=model_id)
    tokens = {}

    def usage(
        *, input_tokens=None, output_tokens=None, cache_read_tokens=None, reasoning_tokens=None
    ):
        for key, value in (
            ("input_tokens", input_tokens),
            ("output_tokens", output_tokens),
            ("cache_read_tokens", cache_read_tokens),
            ("reasoning_tokens", reasoning_tokens),
        ):
            if type(value) is int and value >= 0:
                tokens[key] = value

    started = perf_counter()
    fields = {"outcome": "success"}
    try:
        yield usage
    except (asyncio.CancelledError, GeneratorExit):
        fields.update(outcome="cancelled", error_code="RUN_CANCELLED")
        raise
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        fields.update(outcome="error", error_code=error_code(exc))
        if type(status) is int:
            fields["status"] = status
        raise
    finally:
        _record_model(
            stats,
            identity,
            tokens=tokens,
            duration_ms=milliseconds(perf_counter() - started),
            **fields,
        )


@contextmanager
def _observe_model(model, kwargs):
    # Agno 会把异常转成只含失败状态和原文的结果。在转换前只保留错误类别。
    stats = active_run.get()
    response = kwargs.get("run_response")
    if stats is None or response is None:
        yield
        return
    messages = kwargs.get("messages", ())
    offset = len(messages)
    component = getattr(response, "agent_id", None) or getattr(response, "team_id", None)
    identity = dict(stats.identity, component_id=component, model_id=model.id)
    started = perf_counter()
    failure = None
    status = None
    outcome = "error"
    try:
        yield
    except (asyncio.CancelledError, GeneratorExit):
        failure = "RUN_CANCELLED"
        outcome = "cancelled"
        raise
    except Exception as exc:
        status = getattr(exc, "status_code", None)
        failure = stats.errors[response.run_id] = error_code(exc)
        raise
    finally:
        stats.collect(response)
        # Agno 将每轮模型调用的指标放在本轮新增的助手消息上。只读指标，不复制正文。
        for message in messages[offset:]:
            if message.role != model.assistant_message_role or message.from_history:
                continue
            metrics = message.metrics
            end = metrics.timer.end_time if metrics and metrics.timer else None
            _record_model(
                stats,
                identity,
                outcome="success",
                tokens=_token_fields(metrics),
                duration_ms=milliseconds(metrics.duration) if metrics else None,
                ttft_ms=milliseconds(metrics.time_to_first_token) if metrics else None,
                end=time_ns() - int((perf_counter() - end) * 1e9) if end else None,
            )
        # 最后一条仍是本轮助手消息时，模型已返回，执行工具中断不能多算一轮。
        completed = len(messages) > offset and messages[-1].role == model.assistant_message_role
        if failure and not completed:
            _record_model(
                stats,
                identity,
                # 多轮失败时 Agno 缺少最后一轮计时，不能算上前几轮和工具耗时。
                duration_ms=(
                    milliseconds(perf_counter() - started) if len(messages) == offset else None
                ),
                outcome=outcome,
                error_code=failure,
                status=status if isinstance(status, int) else None,
            )


class ObservedModel:
    """沿用 Agno 的异步执行、重试和工具循环。"""

    async def aresponse(self, *args, **kwargs):
        with _observe_model(self, kwargs):
            return await super().aresponse(*args, **kwargs)

    async def aresponse_stream(self, *args, **kwargs):
        messages = kwargs.get("messages")
        with _observe_model(self, kwargs):
            async for event in super().aresponse_stream(*args, **kwargs):
                # Agno 合并流片段时保留新计时器，但部分供应商只停止了合并前的计时器。
                if (
                    messages
                    and isinstance(event, ModelResponse)
                    and event.event == ModelResponseEvent.model_request_completed
                ):
                    metrics = messages[-1].metrics
                    if metrics and metrics.duration is None:
                        metrics.stop_timer()
                yield event

    def create_tool_call_limit_error_result(self, function_call):
        # 超限时 Agno 不启动工具，也不产生工具事件。只统计拒绝次数。
        stats = active_run.get()
        if stats:
            stats.tool_limit_rejections += 1
        return super().create_tool_call_limit_error_result(function_call)

    async def arun_function_call(self, function_call):
        result = await super().arun_function_call(function_call)
        stats = active_run.get()
        if stats and isinstance(function_call.result, AsyncIterator):
            function_call.result = stats.tool_stream(function_call.result)
        return result

    async def arun_function_calls(self, function_calls, *args, **kwargs):
        # 生成器工具返回后还要迭代，Agno 在迭代结束时才报告真实结果。
        stats = active_run.get()
        # 同批调用属于同一组件。技能名仅取自该组件已绑定的技能，不记录调用参数。
        owner = None
        if function_calls:
            bound = function_calls[0].function
            owner = bound._agent or bound._team
        component_id = owner.id if owner else None
        pending = defaultdict(deque)
        outcome = "error"
        try:
            async for event in super().arun_function_calls(function_calls, *args, **kwargs):
                if stats and isinstance(event, ModelResponse):
                    for tool in event.tool_executions or ():
                        key = (tool.tool_call_id, tool.tool_name)
                        if event.event == ModelResponseEvent.tool_call_started:
                            stats.tool_calls += 1
                            pending[key].append(perf_counter())
                        elif event.event == ModelResponseEvent.tool_call_completed and pending[key]:
                            skill = None
                            if tool.tool_name == "get_skill_instructions" and getattr(
                                owner, "skills", None
                            ):
                                requested = (tool.tool_args or {}).get("skill_name")
                                if isinstance(requested, str):
                                    skill = owner.skills.get_skill(requested)
                            stats.tool(
                                component_id,
                                tool.tool_name,
                                (
                                    "error"
                                    if tool.tool_call_error
                                    or (tool.tool_name == "get_skill_instructions" and not skill)
                                    else "success"
                                ),
                                pending[key].popleft(),
                                skill=skill.name if skill else None,
                            )
                yield event
        except (asyncio.CancelledError, GeneratorExit):
            outcome = "cancelled"
            raise
        finally:
            for (_, name), timers in pending.items():
                for started in timers:
                    stats.tool(component_id, name, outcome, started)


class ObservedChat(ObservedModel):
    """兼容接口和 Azure 共用 Agno 的 Chat Completions 用量解析。"""

    def get_request_params(self, *args, **kwargs):
        params = super().get_request_params(*args, **kwargs)
        if headers := correlation_headers():
            # 每轮单独构造，不在跨请求复用的模型或客户端上保留请求标识。
            params["extra_headers"] = {**(params.get("extra_headers") or {}), **headers}
        return params

    def _get_metrics(self, response_usage):
        metrics = super()._get_metrics(response_usage)
        # Agno 合并流片段时保留 provider_metrics。只记录字段出现次数，不保存原始 usage。
        reports = dict(metrics.provider_metrics or {})
        reports["input_reports"] = int(response_usage.prompt_tokens is not None)
        reports["output_reports"] = int(response_usage.completion_tokens is not None)
        if getattr(response_usage.prompt_tokens_details, "cached_tokens", None) is not None:
            reports["cache_read_reports"] = 1
        if getattr(response_usage.completion_tokens_details, "reasoning_tokens", None) is not None:
            reports["reasoning_reports"] = 1
        metrics.provider_metrics = reports
        return metrics
