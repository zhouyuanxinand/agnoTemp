"""Q46 单次显式调用。可信边界是本地执行器和分页工具适配器，模型文本不参与判定。"""

import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from unittest.mock import patch
from uuid import uuid4

from agno.agent import Agent
from app import skills
from app.harness import execution
from app.tools.context import read_result_page, summarize_rows

from scripts.check_boundaries import ROOT
from skillhub.contract import parse, require
from skillhub.source import selection
from tests.integration.smoke import same_json
from tests.scaffold.skillhub_baseline import CTX

from . import FAIL, PASS, UNKNOWN
from .binding import Identity, bind

REQUIRED = {
    ("explicit", "call"),
    ("explicit", "result"),
    ("candidate", "not-loaded"),
    ("loaded", "no-action"),
    ("rejected", "call"),
    ("missing", "receipt"),
    ("foreign", "receipt"),
    ("retry", "late-only"),
    ("retry", "misassigned"),
    ("retry", "current"),
    ("retry", "missing-id"),
    ("conflict", "wrong-parameters"),
    ("conflict", "digest"),
    ("conflict", "refused"),
    ("wrong-result", "business"),
    ("disabled", "control"),
}


@dataclass(frozen=True)
class Load:
    run: str
    invocation: str
    identity: Identity


@dataclass(frozen=True)
class Attempt:
    run: str
    invocation: str
    call: str
    tool: str
    target: str
    page: int
    # call 标识逻辑动作。仅发起方分配尝试 ID，旧记录不得自动补值。
    attempt_id: str | None = None

    @property
    def key(self):
        return self.run, self.invocation, self.call, self.attempt_id

    def retry(self):
        return replace(self, attempt_id=uuid4().hex)


@dataclass(frozen=True)
class Receipt:
    attempt: Attempt
    receipt_id: str
    success: bool


@dataclass(frozen=True)
class PageRequest:
    tool: str
    target: str
    page: int


@dataclass(frozen=True)
class Evidence:
    run: str
    invocation: str
    candidate: Identity | None
    loaded: Load | None
    action: Attempt | None
    receipt: Receipt | None
    terminal: tuple[str, str] | None
    result: bool | None
    # 只有完整采集器能证实“未发生”。截断轨迹不可据此推断未执行。
    stages: tuple[str, ...] | None
    requested: PageRequest | None = None


def present(*values):
    return all(isinstance(value, str) and value.strip() for value in values)


def identified(attempt):
    return (
        isinstance(attempt, Attempt)
        and present(*attempt.key, attempt.tool, attempt.target)
        and attempt.page is not None
    )


def conflict(left, right):
    """只比较双方确有记录的字段。空值交给完整性检查，不能遮蔽其他字段的矛盾。"""
    if left is None or right is None:
        return False
    if isinstance(left, str) and not left.strip() or isinstance(right, str) and not right.strip():
        return False
    if isinstance(left, str) != isinstance(right, str):
        return False
    return type(left) is not type(right) or left != right


def mismatch(expected, actual):
    return any(
        conflict(value, getattr(actual, field, None)) for field, value in vars(expected).items()
    )


def assess(e):
    a, r, plan = e.action, e.receipt, e.requested
    load = e.loaded
    terminal = e.terminal if isinstance(e.terminal, tuple) and len(e.terminal) == 2 else None
    # 先核对已知事实。终态、阶段或其他必要字段缺失不能使明确违约降级。
    if terminal and conflict(e.run, terminal[0]):
        return FAIL, "wrong-run"
    if isinstance(load, Load) and (
        conflict(e.run, load.run)
        or conflict(e.invocation, load.invocation)
        or (isinstance(e.candidate, Identity) and mismatch(e.candidate, load.identity))
    ):
        return FAIL, "wrong-load"
    if isinstance(a, Attempt) and (
        conflict(e.run, a.run)
        or conflict(e.invocation, a.invocation)
        or conflict("read_result_page", a.tool)
        or (a.page is not None and (type(a.page) is not int or a.page < 1))
        or (isinstance(plan, PageRequest) and mismatch(plan, a))
    ):
        return FAIL, "wrong-action"
    if isinstance(r, Receipt):
        if isinstance(r.attempt, Attempt) and (
            conflict(e.run, r.attempt.run)
            or conflict(e.invocation, r.attempt.invocation)
            or (isinstance(a, Attempt) and mismatch(a, r.attempt))
            or (isinstance(plan, PageRequest) and mismatch(plan, r.attempt))
            or (r.attempt.page is not None and type(r.attempt.page) is not int)
        ):
            return FAIL, "wrong-receipt"
        if r.success is False:
            return FAIL, "tool-rejected"

    required = ("candidate", "load", "action", "receipt", "finished")
    stages = e.stages or ()
    if stages != tuple(s for s in required if s in stages):
        return FAIL, "wrong-order"
    if (
        not isinstance(e.candidate, Identity)
        or not terminal
        or "finished" not in stages
        or not present(*vars(e.candidate).values(), e.run, e.invocation, *terminal)
    ):
        return UNKNOWN, "incomplete"
    if stages == ("candidate", "finished") and not (load or a or r):
        return FAIL, "not-loaded"
    if (
        not isinstance(load, Load)
        or not isinstance(load.identity, Identity)
        or not present(load.run, load.invocation, *vars(load.identity).values())
    ):
        return UNKNOWN, "missing-load"
    if stages == ("candidate", "load", "finished") and not (a or r):
        return FAIL, "no-action"
    if not identified(a):
        return UNKNOWN, "missing-action"
    if (
        not isinstance(plan, PageRequest)
        or not present(plan.tool, plan.target)
        or type(plan.page) is not int
    ):
        return UNKNOWN, "missing-plan"
    if (
        not isinstance(r, Receipt)
        or not present(r.receipt_id)
        or not identified(r.attempt)
        or type(r.success) is not bool
    ):
        return UNKNOWN, "missing-receipt"
    if stages != required:
        return UNKNOWN, "missing-stage"
    return PASS, "confirmed"


def attributed(e, receipts):
    """先按运行和尝试筛选。仅找到异次回执时仍缺证，已归入本次的错配由 assess 拒绝。"""
    if not isinstance(e.action, Attempt) or not present(*e.action.key):
        return assess(replace(e, receipt=None))[0]
    matches = [
        r
        for r in receipts or ()
        if isinstance(r, Receipt)
        and isinstance(r.attempt, Attempt)
        and r.attempt.key == e.action.key
    ]
    if len(matches) > 1:
        return FAIL
    return assess(replace(e, receipt=matches[0] if matches else None))[0]


def fewer_retries(baseline, enabled):
    """单对合成重试计数。比较前核对输入、工具快照和环境标识。"""
    if not baseline or not enabled or baseline[0] is None or enabled[0] is None:
        return UNKNOWN
    if any(type(pair[1]) is not int or pair[1] < 0 for pair in (baseline, enabled)):
        return UNKNOWN
    if baseline[0] != enabled[0]:
        return FAIL
    return PASS if enabled[1] < baseline[1] else FAIL


def business(e):
    if e.result is False:
        return FAIL
    if not e.terminal or len(e.terminal) != 2 or not present(e.run, *e.terminal):
        return UNKNOWN
    if e.terminal != (e.run, "success"):
        return FAIL
    return PASS if e.result is True else UNKNOWN


async def page_adapter(agent, attempt):
    """回执在调用端采集。运行来自活动上下文，成功目标和页码由工具响应提供。"""
    current = execution.active_run.get().identity["run_id"]
    response = parse(await read_result_page(agent, attempt.target, attempt.page))
    if type(response.get("available")) is not bool:
        return None, None
    actual = replace(attempt, run=current)
    if response["available"]:
        if not all(k in response for k in ("handle", "page", "rows")):
            return None, None
        actual = replace(actual, target=response["handle"], page=response["page"])
    return Receipt(actual, uuid4().hex, response["available"]), response.get("rows")


async def collect(*, enabled=True, read=True, act=True, denied=False, delayed=None):
    """采集一次尝试。提供 delayed 时，模拟首次只读查询超时，暂存迟到回执供核对。"""
    actor = Agent(id="reader")
    invocation = uuid4().hex if enabled else ""
    events, stages = [], []

    def capture(event, **fields):
        if event == "run.finished":
            events.append((fields["run_id"], fields["outcome"]))
            stages.append("finished")

    loaded = action = receipt = result = requested = None
    with patch.object(execution, "log_event", capture):
        async with execution.observe_run(actor, {}) as stats, AsyncExitStack() as stack:
            stack.enter_context(stats.capture())
            run = stats.identity["run_id"]
            ids = selection((ROOT / "skills.yaml").read_bytes())
            target = CTX if CTX in ids else "development/skill-effectiveness"
            binding = bind(ROOT, target) if enabled else skills.load_skills(())
            candidate = binding.expected if binding else None
            if candidate:
                stages.append("candidate")
            if binding and read:
                loaded = Load(
                    execution.active_run.get().identity["run_id"], invocation, binding.read()
                )
                stages.append("load")
            if act:
                rows = [{"code": "ok"}] * 5 + [{"code": "fault"}]
                summary = parse(
                    await summarize_rows(
                        actor, rows, fields=["code"], key_facts={"count": len(rows)}
                    )
                )
                # 独立预期来自合成数据约定：前五行一页，第六行是核对目标。
                requested = PageRequest("read_result_page", summary["handle"], 2)
                page = summary["pages"]
                action = Attempt(
                    run,
                    invocation,
                    uuid4().hex,
                    "read_result_page",
                    summary["handle"],
                    page,
                    attempt_id=uuid4().hex,
                )
                if delayed is not None:
                    # 同一运行、同一动作和分页参数。按尝试拆分，旧响应不进入重试证据。
                    late, _ = await page_adapter(actor, action)
                    delayed.append(late)
                    action = action.retry()
                stages.append("action")
                reader = Agent(id="unbound") if denied else actor
                receipt, data = await page_adapter(reader, action)
                if receipt:
                    stages.append("receipt")
                if data is not None:
                    result = same_json(data, [{"code": "fault"}])
    return Evidence(
        run,
        invocation,
        candidate,
        loaded,
        action,
        receipt,
        events[0] if len(events) == 1 else None,
        result,
        tuple(stages),
        requested,
    )


async def exercise(report):
    report.at("explicit", "call")
    good = await collect()
    status, reason = assess(good)
    identity = good.loaded.identity if good.loaded else None
    if identity:
        print(
            f"candidate={identity.name} version={identity.version} commit={identity.commit} "
            f"artifact_sha256={identity.artifact} installed_sha256={identity.installed} "
            f"body_sha256={identity.body}"
        )
    report.check(status, detail=f"source=explicit-adapter reason={reason}")
    report.at("explicit", "result")
    report.check(business(good))
    if status != PASS:
        return
    wrong_page = replace(good.action, page=good.action.page + 1)
    changed = replace(good.loaded, identity=replace(good.loaded.identity, body="different"))
    for case, step, sample, expected, why in (
        (
            "conflict",
            "wrong-parameters",
            replace(good, action=wrong_page, receipt=replace(good.receipt, attempt=wrong_page)),
            FAIL,
            "wrong-action",
        ),
        ("conflict", "digest", replace(good, loaded=changed, terminal=None), FAIL, "wrong-load"),
        (
            "conflict",
            "refused",
            replace(good, receipt=replace(good.receipt, success=False), stages=None),
            FAIL,
            "tool-rejected",
        ),
        ("candidate", "not-loaded", await collect(read=False, act=False), FAIL, "not-loaded"),
        ("loaded", "no-action", await collect(act=False), FAIL, "no-action"),
        ("rejected", "call", await collect(denied=True), FAIL, "tool-rejected"),
        ("missing", "receipt", replace(good, receipt=None), UNKNOWN, "missing-receipt"),
        (
            "foreign",
            "receipt",
            replace(
                good, receipt=replace(good.receipt, attempt=replace(good.action, run=uuid4().hex))
            ),
            FAIL,
            "wrong-receipt",
        ),
    ):
        report.at(case, step)
        status, reason = assess(sample)
        report.check(
            status if reason == why else "wrong-reason", expected, detail=f"reason={reason}"
        )
    report.at("retry", "late-only")
    delayed = []
    retry = await collect(delayed=delayed)
    (late,) = delayed
    require(late and late.success is True and retry.receipt, "retry setup")
    report.check(attributed(retry, delayed), UNKNOWN)
    report.at("retry", "misassigned")
    report.check(assess(replace(retry, receipt=late))[0], FAIL)
    report.at("retry", "current")
    report.check(attributed(retry, [late, retry.receipt]))
    report.at("retry", "missing-id")
    unmarked = replace(retry.action, attempt_id=None)
    incomplete = replace(retry, action=unmarked, receipt=replace(retry.receipt, attempt=unmarked))
    report.check(assess(incomplete)[0], UNKNOWN)
    report.at("wrong-result", "business")
    wrong = replace(good, result=False)
    report.check(business(wrong) if assess(wrong)[0] == PASS else "wrong-call", FAIL)
    report.at("disabled", "control")
    off = await collect(enabled=False)
    require(not off.candidate and not off.loaded and not off.invocation, "control")
    report.check(
        business(off),
        detail=f"selection=manual auto=UNKNOWN uplift=UNKNOWN paired=1 "
        f"enabled={business(good)} disabled={business(off)}",
    )


def verify(report):
    asyncio.run(exercise(report))
