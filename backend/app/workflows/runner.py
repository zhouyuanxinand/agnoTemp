from collections import Counter
from contextlib import aclosing
from dataclasses import dataclass
from itertools import count
from time import perf_counter

from agno.db.base import AsyncBaseDb, BaseDb
from agno.run.workflow import WorkflowErrorEvent, WorkflowRunEvent
from agno.workflow import Condition, OnError, Step, Workflow
from agno.workflow.decorators import get_pause_metadata
from agno.workflow.types import StepType
from pydantic import BaseModel

from app.core.config import StartupError
from app.core.contracts import validate_agent_id
from app.core.observability import configure_agno_logging
from app.harness.deadline import expired_budget
from app.harness.execution import RunError, observe_run, require_foreground
from app.harness.outputs import public_output, require_completed, validated_object


def _step_key(event):
    return event.parent_step_id, event.step_id, event.step_index


def _failed_step_ids(steps) -> set[str | None]:
    failed = set()
    for step in steps or ():
        if not step.success:
            # 缺少 SDK 标识仍算失败，但不能用于关联步骤进度。
            failed.add(step.step_id)
        if step.steps:
            failed.update(_failed_step_ids(step.steps))
    return failed


def _executed_steps(steps):
    # 只遍历执行结果中的叶子步骤。空的条件分支和编排节点没有独立的步骤事件。
    for step in steps or ():
        if step.steps:
            yield from _executed_steps(step.steps)
        elif step.step_type in (None, StepType.STEP, StepType.FUNCTION):
            yield step


@dataclass(init=False)
class ValidatedWorkflow(Workflow):
    """同步请求与流都校验最终输出，步骤只公开名称和进度。"""

    # AgentOS 通过 dataclasses.fields 复制公开工作流，输出契约须随每个请求传递。
    output_schema: type[BaseModel]

    def __init__(
        self,
        *,
        id: str,
        name: str,
        steps: list,
        output_schema: type[BaseModel],
        db: BaseDb | AsyncBaseDb | None = None,
    ):
        configure_agno_logging()
        validate_agent_id(id)
        if not steps:
            raise ValueError(f"{id} 需要至少一个步骤")
        self.output_schema = output_schema
        # Agno 只复制构造函数声明的字段。沿用显式绑定的会话库，默认无存储。
        super().__init__(
            id=id, name=name, steps=steps, db=db, stream_executor_events=False, telemetry=False
        )

    def validate_public_steps(self) -> None:
        # Agno 2.5.5 按请求复制步骤时会丢失人工介入和非默认错误策略。
        # 在发布任何路由前检查声明树，不执行选择器或业务函数。
        pending = list(self.steps)
        while pending:
            node = pending.pop()
            metadata = get_pause_metadata(node) if callable(node) else {}
            if (
                getattr(node, "requires_confirmation", False)
                or getattr(node, "requires_user_input", False)
                or metadata.get("requires_confirmation")
                or metadata.get("requires_user_input")
                or (isinstance(node, Step) and node.on_error != OnError.skip)
            ):
                raise StartupError(
                    "ENTRY_WORKFLOW_UNSUPPORTED",
                    f"{self.id} 不能发布需要人工确认、补充输入或非默认 on_error 的工作流",
                )
            for field in ("steps", "else_steps", "choices"):
                pending.extend(getattr(node, field, None) or ())

    def _deep_copy_single_step(self, step):
        # Agno 2.5.5 复制 Condition 时遗漏 else_steps。沿用 SDK 的步骤复制，保持请求隔离。
        copied = super()._deep_copy_single_step(step)
        if isinstance(step, Condition) and step.else_steps and not copied.else_steps:
            copied.else_steps = [self._deep_copy_single_step(child) for child in step.else_steps]
        return copied

    def arun(self, *args, stream=False, background=False, **kwargs):
        require_foreground(background)
        kwargs["stream_events"] = True
        if stream:
            return self._events(*args, **kwargs)
        return self._result(*args, **kwargs)

    def _create_step_input(self, *args, **kwargs):
        # Agno 2.5.5 在每个顶层步骤前组装输入。同步步骤返回时超时回调可能还没执行。
        if expired_budget() is not None:
            raise RunError(self.id, "RUN_TIMEOUT")
        return super()._create_step_input(*args, **kwargs)

    def _checked(self, result):
        if _failed_step_ids(result.step_results):
            raise RunError(self.id, "WORKFLOW_STEP_FAILED")
        result.content = validated_object(
            self, result.content, from_json=isinstance(result.content, str)
        )
        return public_output(result)

    async def _result(self, *args, **kwargs):
        try:
            async with observe_run(self, kwargs) as run:
                result = await run.result(super().arun, *args, **kwargs)
                for step in _executed_steps(result.step_results):
                    duration = step.metrics.duration if step.metrics else None
                    run.step(step.step_name, step.success, duration)
                require_completed(self.id, result.status)
                return self._checked(result)
        except RunError:
            raise
        except Exception:
            raise RunError(self.id) from None

    async def _events(self, *args, **kwargs):
        run_id = kwargs.get("run_id")
        completed = None
        started = {}
        finished = Counter()
        sequence = count(1)
        try:
            async with (
                observe_run(self, kwargs) as run,
                aclosing(run.events(super().arun, *args, **kwargs)) as events,
            ):
                # 内部按 Agno 步骤、父节点与位置配对。循环每次重新编号，原生接口保留 SDK ID。
                public_steps = run.identity["protocol"] == "events"
                async for event in events:
                    run_id = run_id or event.run_id
                    if completed is not None:
                        raise RunError(self.id)
                    match event.event:
                        case WorkflowRunEvent.workflow_started:
                            yield event
                        case WorkflowRunEvent.step_started | WorkflowRunEvent.step_completed:
                            key = _step_key(event)
                            progress = public_output(event)
                            if event.event == WorkflowRunEvent.step_started:
                                if key in started:
                                    raise RunError(self.id, "STREAM_INCOMPLETE")
                                step_id = f"s{next(sequence)}" if public_steps else None
                                started[key] = (event.step_name, step_id, perf_counter())
                                if public_steps:
                                    progress.step_id = step_id
                                yield progress
                                continue
                            match_start = started.pop(key, None)
                            if not match_start or match_start[0] != event.step_name:
                                raise RunError(self.id, "STREAM_INCOMPLETE")
                            _, step_id, start = match_start
                            failed = event.step_response and _failed_step_ids([event.step_response])
                            run.step(event.step_name, not failed, perf_counter() - start, step_id)
                            if failed:
                                raise RunError(self.id, "WORKFLOW_STEP_FAILED")
                            finished[event.step_id] += 1
                            if public_steps:
                                progress.step_id = step_id
                            progress.content = None
                            yield progress
                        case WorkflowRunEvent.workflow_completed:
                            if started:
                                # Agno 跳过异常步骤时可能只在最终结果中标明失败。
                                # 只关联有证据的实例，不给客户端补造完成事件。
                                failed_ids = _failed_step_ids(event.step_results)
                                if not failed_ids:
                                    raise RunError(self.id, "STREAM_INCOMPLETE")
                                for (_, original, _), (name, step_id, start) in started.items():
                                    if original and original in failed_ids:
                                        run.step(name, False, perf_counter() - start, step_id)
                                raise RunError(self.id, "WORKFLOW_STEP_FAILED")
                            completed = self._checked(event)
                            # 循环可重用 ID，并行可乱序。只对照实际结果，不推测声明树中的执行路径。
                            executed = Counter(
                                s.step_id for s in _executed_steps(event.step_results)
                            )
                            if executed != finished:
                                raise RunError(self.id, "STREAM_INCOMPLETE")
                        case WorkflowRunEvent.workflow_cancelled:
                            raise RunError(self.id, "RUN_CANCELLED")
                        case (
                            WorkflowRunEvent.step_error
                            | WorkflowRunEvent.step_paused
                            | WorkflowRunEvent.router_paused
                        ):
                            match_start = started.get(_step_key(event))
                            if match_start and match_start[0] == event.step_name:
                                name, step_id, start = match_start
                                run.step(name, False, perf_counter() - start, step_id)
                            else:
                                run.step(event.step_name, False, None)
                            raise RunError(self.id, "WORKFLOW_STEP_FAILED")
                        case WorkflowRunEvent.workflow_error:
                            raise RunError(self.id)
                if completed is None:
                    raise RunError(self.id, "STREAM_INCOMPLETE")
                # 流式插桩会把 dict 转成 Python 文本。对已采样的公开运行使用校验后的对象。
                if run.finish_content and isinstance(completed.content, dict):
                    run.content_output = completed.content
            yield completed
        except Exception:
            yield WorkflowErrorEvent(workflow_id=self.id, run_id=run_id, error=RunError.message)
