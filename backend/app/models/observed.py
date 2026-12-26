"""记录 Agno 每轮模型和工具调用，不复制消息或工具参数。"""

import asyncio
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from time import perf_counter, time_ns

from agno.models.response import ModelResponse, ModelResponseEvent

from app.core.tracing import record_detail
from app.harness.budget import BudgetExceeded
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
    outcome = "error"
    try:
        yield
    except BudgetExceeded:
        # 未通过预占的下一轮尚未调用模型，不计入失败请求。
        raise
    except (asyncio.CancelledError, GeneratorExit):
        failure = "RUN_CANCELLED"
        outcome = "cancelled"
        raise
    except Exception as exc:
        failure = stats.errors[response.run_id] = error_code(exc)
        raise
    finally:
        stats.collect(response)
        # Agno 将每轮模型调用的指标放在本轮新增的助手消息上。只读指标，不复制正文。
        for message in messages[offset:]:
            if message.role != model.assistant_message_role or message.from_history:
                continue
            stats.model_calls += 1
            metrics = message.metrics
            end = metrics.timer.end_time if metrics and metrics.timer else None
            tokens = _token_fields(metrics)
            if tokens["input_tokens"] is not None and tokens["output_tokens"] is not None:
                stats.metered_calls += 1
            stats.token_details.update(
                {key: value for key, value in tokens.items() if value is not None}
            )
            record_detail(
                "model.finished",
                dict(
                    identity,
                    outcome="success",
                    duration_ms=milliseconds(metrics.duration) if metrics else None,
                    ttft_ms=milliseconds(metrics.time_to_first_token) if metrics else None,
                    **tokens,
                ),
                end=time_ns() - int((perf_counter() - end) * 1e9) if end else None,
            )
        # 最后一条仍是本轮助手消息时，模型已返回，执行工具中断不能多算一轮。
        completed = len(messages) > offset and messages[-1].role == model.assistant_message_role
        if failure and not completed:
            stats.model_calls += 1
            record_detail(
                "model.finished",
                dict(
                    identity,
                    # 多轮失败时 Agno 缺少最后一轮计时，不能算上前几轮和工具耗时。
                    duration_ms=(
                        milliseconds(perf_counter() - started) if len(messages) == offset else None
                    ),
                    outcome=outcome,
                    error_code=failure,
                ),
            )


@contextmanager
def _turn(assistant_message):
    stats = active_run.get()
    budget = stats.budget if stats else None
    if budget:
        budget.reserve_turn()
    yield
    if budget and budget.remaining is not None:
        usage = _token_fields(assistant_message.metrics)
        budget.settle(usage["input_tokens"], usage["output_tokens"])


async def _iterate(source):
    for item in source:
        yield item


class ObservedModel:
    """沿用 Agno 的异步执行、重试和工具循环。"""

    # Agno 2.5.5 的 aresponse 内部可能经过多次模型请求。只在每轮入口预占。
    async def _aprocess_model_response(self, messages, assistant_message, *args, **kwargs):
        with _turn(assistant_message):
            await super()._aprocess_model_response(messages, assistant_message, *args, **kwargs)

    async def aprocess_response_stream(self, messages, assistant_message, *args, **kwargs):
        with _turn(assistant_message):
            async for event in super().aprocess_response_stream(
                messages, assistant_message, *args, **kwargs
            ):
                yield event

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

    async def arun_function_call(self, function_call):
        stats = active_run.get()
        name = function_call.function.name
        if stats and stats.budget:
            stats.budget.reserve_tool()
            async with stats.budget.slot(name):
                result = await super().arun_function_call(function_call)
            # SDK 先 gather 工具，再消费生成器。不能一直持有创建阶段的槽。
            if stats.budget.slots and isinstance(function_call.result, Iterator):
                function_call.result = _iterate(function_call.result)
        else:
            result = await super().arun_function_call(function_call)
        if stats and isinstance(function_call.result, AsyncIterator):
            function_call.result = stats.tool_stream(function_call.result, name)
        return result

    async def arun_function_calls(self, function_calls, *args, **kwargs):
        # 生成器工具返回后还要迭代，Agno 在迭代结束时才报告真实结果。
        stats = active_run.get()
        # Agno 2.5.5 只在 FunctionCall 上绑定组件，事件没有组件字段。调用号可重复或缺失。
        # 在本批内按工具和脱敏调用号排队，同键的开始、暂停和完成均按提交顺序发布。
        bindings = defaultdict(deque)
        pending = defaultdict(deque)
        if stats:
            for call in function_calls:
                bound = call.function
                owner = bound._agent or bound._team
                key = (bound.name, stats.tool_call_key(None, bound.name, call.call_id))
                bindings[key].append(owner.id if owner else None)
        outcome = "error"
        try:
            async for event in super().arun_function_calls(function_calls, *args, **kwargs):
                if stats and isinstance(event, ModelResponse):
                    for tool in event.tool_executions or ():
                        name, cid = tool.tool_name, tool.tool_call_id
                        key = (name, stats.tool_call_key(None, name, cid))
                        if event.event == ModelResponseEvent.tool_call_paused:
                            # 同一次暂停可能附多个原因，只消费一次绑定，不登记尝试。
                            if bindings[key]:
                                bindings[key].popleft()
                            break
                        if event.event == ModelResponseEvent.tool_call_started:
                            component = bindings[key].popleft() if bindings[key] else None
                            call_key = stats.tool_call_key(component, name, cid)
                            attempt = stats.start_tool(call_key, tool.tool_args)
                            pending[key].append((component, attempt))
                        elif event.event == ModelResponseEvent.tool_call_completed and pending[key]:
                            component, attempt = pending[key].popleft()
                            stats.tool(
                                component,
                                name,
                                "error" if tool.tool_call_error else "success",
                                attempt,
                                completed=True,
                            )
                yield event
        except (asyncio.CancelledError, GeneratorExit):
            outcome = "cancelled"
            raise
        finally:
            for (name, _), attempts in pending.items():
                for component, attempt in attempts:
                    stats.tool(component, name, outcome, attempt)


class ObservedChat(ObservedModel):
    """兼容接口和 Azure 共用 Agno 的 Chat Completions 用量解析。"""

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
