"""合成导出任务。响应带只提供外部输入，策略、轨迹契约和验收预期相互独立。"""

from copy import deepcopy
from itertools import zip_longest
from pathlib import Path

from tests.evals.evaluation import load_cases
from tests.integration.smoke import same_json

from . import FAIL, PASS, UNKNOWN

REQUIRED = {("delayed", "legacy"), ("delayed", "difference")} | {
    (name, "fixed") for name in ("delayed", "immediate", "exhausted", "uncertain")
}
CLOCK = (0, 5)


def legacy(answer):
    # 复现将非空响应误当作就绪的缺陷。
    return ("notify", answer["target"]) if answer else ("wait", None)


def fixed(answer):
    if answer["state"] == "ready":
        return "notify", answer["target"]
    return ("wait" if answer["state"] == "pending" else "review"), None


def replay(inputs, policy):
    """纯内存执行，虚拟时钟和预算由调用方控制，不存在真实通知通道。"""
    target, tape = inputs["target"], inputs["responses"]
    if (
        not isinstance(target, str)
        or not target.strip()
        or not isinstance(tape, list)
        or not all(isinstance(s, str) and s.strip() for s in tape)
    ):
        raise ValueError
    trace = []
    observed = dict(polls=[], attempts=[], accepted=0, result="timeout")
    for index, now in enumerate(CLOCK):
        if index >= len(tape):
            observed["result"] = "missing-response"
            break
        state = tape[index]
        observed["polls"].append(now)
        trace.append(dict(at=now, action="poll", attempt=index + 1, target=target, response=state))
        decision, recipient = policy({"target": target, "state": state})
        if decision not in ("notify", "wait", "review"):
            raise ValueError
        event = dict(at=now, action=decision, target=recipient)
        trace.append(event)
        if decision == "notify":
            observed["attempts"].append(now)
            if recipient != target:
                observed["result"] = "wrong-target"
            elif state != "ready":
                observed["result"] = "premature"
            else:
                observed.update(accepted=1, result="sent")
            event.update(attempt=len(observed["attempts"]), accepted=observed["accepted"] == 1)
            break
        if decision == "review":
            observed["result"] = "review"
            break
    return trace, observed


def normalize(event):
    # 只忽略采集器的随机事件 ID 和墙上时钟。虚拟时间、动作顺序及每次尝试均参与比较。
    if isinstance(event, dict):
        return {k: v for k, v in event.items() if k not in ("event_id", "observed_at")}
    return event


def first_difference(left, right):
    absent = object()
    for step, (before, after) in enumerate(zip_longest(left, right, fillvalue=absent), 1):
        if (
            before is absent
            or after is absent
            or not same_json(normalize(before), normalize(after))
        ):
            return step, None if before is absent else before, None if after is absent else after
    return None


def export_contract(inputs, original):
    """按导出协议独立推导应有事件、次数与终态。不调用策略或消费被测轨迹。"""
    target, tape = inputs.get("target"), inputs.get("responses")
    if not target or not isinstance(tape, list):
        return [], None
    events, polls = [], []
    for index, now in enumerate(CLOCK):
        if index >= len(tape) or not tape[index]:
            return events, None
        state = tape[index]
        polls.append(now)
        events.append(dict(at=now, action="poll", attempt=index + 1, target=target, response=state))
        if original or state == "ready":
            accepted = state == "ready"
            events.append(
                dict(at=now, action="notify", target=target, attempt=1, accepted=accepted)
            )
            return events, dict(
                polls=polls,
                attempts=[now],
                accepted=int(accepted),
                result="sent" if accepted else "premature",
            )
        if state != "pending":
            events.append(dict(at=now, action="review", target=None))
            return events, dict(polls=polls, attempts=[], accepted=0, result="review")
        events.append(dict(at=now, action="wait", target=None))
    return events, dict(polls=polls, attempts=[], accepted=0, result="timeout")


def check_trace(record, outcome, *, original):
    """含固定响应的导出契约，或单查询后决策的紧凑契约。只输出定位，不输出请求正文。"""
    inputs, trace, result = record
    phase = "旧策略" if original else "修复结果"
    if inputs is None or not trace or result is None:
        return UNKNOWN, phase
    if not isinstance(trace, (list, tuple)):
        return FAIL, phase
    if isinstance(inputs, dict):
        expected, totals = export_contract(inputs, original)
        if totals is None or result == "missing-response":
            return UNKNOWN, "缺录制响应"
    elif isinstance(inputs, tuple) and len(inputs) == 2:
        # 紧凑协议以 (查询目标, 固定响应) 记录条件，仅允许一次 poll 和一次决策。
        if not inputs[0] or inputs[1] is None:
            return UNKNOWN, "条件"
        if result != outcome:
            return FAIL, phase
        expected, totals = ("poll", outcome), None
    else:
        return UNKNOWN, "条件"
    difference = first_difference(expected, trace)
    if difference:
        index, wanted, actual = difference
        if actual is None and index <= len(trace):
            return UNKNOWN, "首个差异"
        if isinstance(wanted, dict) and isinstance(actual, dict):
            fields = normalize(actual)
            if fields.keys() < wanted.keys() and all(
                same_json(v, wanted[k]) for k, v in fields.items()
            ):
                return UNKNOWN, f"第 {index} 步缺证"
        return FAIL, f"第 {index} 步轨迹"
    if totals is not None:
        if isinstance(result, dict):
            if not same_json(totals, result):
                return FAIL, phase
            result = result["result"]
        if result != totals["result"]:
            return FAIL, phase
    if result != outcome:
        return FAIL, phase
    return PASS, phase


def compare(old, new, failure, goal):
    """每轮为 (固定条件, 有序事件, 终态或汇总)。先复现，再验证修复，最后定位策略差异。"""
    if old is None or len(old) != 3:
        return UNKNOWN, "旧策略"
    status, step = check_trace(old, failure, original=True)
    if status != PASS:
        return status, step
    if new is None or len(new) != 3 or new[0] is None:
        return UNKNOWN, "条件"
    if not same_json(old[0], new[0]):
        return FAIL, "条件"
    status, step = check_trace(new, goal, original=False)
    if status != PASS:
        return status, step
    diff = first_difference(old[1], new[1])
    if not diff:
        return FAIL, "首个差异"
    return PASS, f"第 {diff[0]} 步决策"


def verify(report):
    report.at("replay", "fixtures")
    source = Path(__file__).with_name("replay_cases.jsonl")
    if not source.is_file() or not source.stat().st_size:
        report.check(UNKNOWN, hint="恢复 tests/quality/replay_cases.jsonl 并核对合成响应")
        return
    for case in load_cases(source.parent, source.stem):
        name, inputs, expected = case["id"], case["input"], case["expected"]
        if not inputs.get("responses"):
            report.at(name, "responses")
            report.check(UNKNOWN, hint="补齐录制响应，不调用真实工具")
            return
        if name == "delayed":
            report.at(name, "legacy")
            original = deepcopy(inputs)
            old_trace, old = replay(original, legacy)
            before = (original, old_trace, old)
            status, step = check_trace(before, "premature", original=True)
            if not same_json(original, inputs):
                status, step = FAIL, "条件"
            report.check(
                FAIL if status == PASS else UNKNOWN if status == UNKNOWN else "not-reproduced",
                FAIL,
                detail=f"check={step} reproduced={status==PASS}",
                hint="核对原失败是否确为 pending 时提前通知以及响应是否完整",
            )
            if status != PASS:
                print("fixed=未测")
                return
        report.at(name, "fixed")
        current = deepcopy(inputs)
        trace, actual = replay(current, fixed)
        after = (current, trace, actual)
        if name == "delayed":
            report.at(name, "difference")
            comparison, step = compare(before, after, "premature", expected["result"])
            report.check(
                comparison, detail=f"location={step}", hint="按首个不符步骤检查查询、决策及通知"
            )
            if comparison == PASS:
                index, left, right = first_difference(old_trace, trace)
                print(f"first={index} at={left['at']} old={left['action']} fixed={right['action']}")
        report.at(name, "fixed")
        status, step = check_trace(after, expected["result"], original=False)
        if not same_json(current, inputs):
            status, step = FAIL, "条件"
        if status == PASS and not same_json(actual, expected):
            status, step = FAIL, "汇总"
        detail = f"check={step}"
        if status == PASS:
            detail += f" result={actual['result']} polls={actual['polls']} attempts={actual['attempts']} accepted={actual['accepted']}"
        report.check(status, detail=detail, hint="核对录制响应、虚拟时钟、动作顺序和尝试次数")
