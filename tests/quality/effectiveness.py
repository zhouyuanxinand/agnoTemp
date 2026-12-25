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


@dataclass(frozen=True)
class Receipt:
    attempt: Attempt
    receipt_id: str
    success: bool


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


def complete(record):
    return record is not None and all(vars(record).values())


def assess(e):
    if (
        not complete(e.candidate)
        or not e.run
        or not e.invocation
        or not e.terminal
        or not all(e.terminal)
    ):
        return UNKNOWN, "incomplete"
    if e.terminal[0] != e.run:
        return FAIL, "wrong-run"
    if not e.stages or e.stages[-1] != "finished":
        return UNKNOWN, "incomplete"
    if e.stages == ("candidate", "finished") and not (e.loaded or e.action or e.receipt):
        return FAIL, "not-loaded"
    if not complete(e.loaded) or not complete(e.loaded.identity):
        return UNKNOWN, "missing-load"
    if e.loaded != Load(e.run, e.invocation, e.candidate):
        return FAIL, "wrong-load"
    if e.stages == ("candidate", "load", "finished") and not (e.action or e.receipt):
        return FAIL, "no-action"
    a, r = e.action, e.receipt
    if not complete(a):
        return UNKNOWN, "missing-action"
    if (a.run, a.invocation, a.tool) != (e.run, e.invocation, "read_result_page"):
        return FAIL, "wrong-action"
    if not r or not r.receipt_id or not complete(r.attempt) or r.success is None:
        return UNKNOWN, "missing-receipt"
    required = ("candidate", "load", "action", "receipt", "finished")
    if set(required) - set(e.stages):
        return UNKNOWN, "missing-stage"
    if e.stages != required:
        return FAIL, "wrong-order"
    if r.attempt != a or type(r.attempt.page) is not int or type(a.page) is not int:
        return FAIL, "wrong-receipt"
    if r.success is not True:
        return FAIL, "tool-rejected"
    return PASS, "confirmed"


def attributed(e, receipts):
    """先按运行和尝试筛选。仅找到异次回执时仍缺证，已归入本次的错配由 assess 拒绝。"""
    matches = [r for r in receipts if r.attempt.run == e.run and r.attempt.call == e.action.call]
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
    if not e.terminal or e.result is None:
        return UNKNOWN
    return PASS if e.terminal == (e.run, "success") and e.result is True else FAIL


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


async def collect(*, enabled=True, read=True, act=True, denied=False):
    actor = Agent(id="reader")
    invocation = uuid4().hex if enabled else ""
    events, stages = [], []

    def capture(event, **fields):
        if event == "run.finished":
            events.append((fields["run_id"], fields["outcome"]))
            stages.append("finished")

    loaded = action = receipt = result = None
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
                page = summary["pages"] + int(denied)
                action = Attempt(
                    run, invocation, uuid4().hex, "read_result_page", summary["handle"], page
                )
                stages.append("action")
                receipt, data = await page_adapter(actor, action)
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
    for case, step, sample, expected, why in (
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
