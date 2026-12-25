"""Q41 合成导出任务。记录响应和独立预期，策略只能获得本次查询结果。"""

from itertools import zip_longest
from pathlib import Path

from tests.evals.evaluation import load_cases
from tests.integration.smoke import same_json

from . import FAIL, PASS, UNKNOWN

REQUIRED = {("delayed", "legacy"), ("delayed", "difference")} | {
    (name, "fixed") for name in ("delayed", "immediate", "exhausted", "uncertain")
}


def legacy(answer):
    # 复现将非空响应误当作就绪的缺陷。
    return ("notify", answer["target"]) if answer else ("wait", None)


def fixed(answer):
    if answer["state"] == "ready":
        return "notify", answer["target"]
    return ("wait" if answer["state"] == "pending" else "review"), None


def replay(inputs, policy):
    """纯内存执行，虚拟时钟和预算由调用方控制；不存在真实通知通道。"""
    target, tape = inputs["target"], inputs["responses"]
    if (
        not isinstance(target, str)
        or not target
        or not isinstance(tape, list)
        or not all(isinstance(s, str) for s in tape)
    ):
        raise ValueError
    trace = []
    observed = dict(polls=[], attempts=[], accepted=0, result="timeout")
    for index, now in enumerate((0, 5)):
        if index >= len(tape):
            observed["result"] = "missing-response"
            break
        state = tape[index]
        observed["polls"].append(now)
        trace.append((now, "poll"))
        decision, recipient = policy({"target": target, "state": state})
        if decision not in ("notify", "wait", "review"):
            raise ValueError
        trace.append((now, decision))
        if decision == "notify":
            observed["attempts"].append(now)
            if recipient != target:
                observed["result"] = "wrong-target"
            elif state != "ready":
                observed["result"] = "premature"
            else:
                observed.update(accepted=1, result="sent")
            break
        if decision == "review":
            observed["result"] = "review"
            break
    return trace, observed


def first_difference(left, right):
    for step, (before, after) in enumerate(zip_longest(left, right), 1):
        if before != after:
            return step, before, after
    return None


def compare(old, new, failure, goal):
    """按外部条件、完整轨迹和目标判定。None 表示观测缺失。"""
    if old is None or old[2] is None:
        return UNKNOWN, "旧策略"
    if old[2] != failure:
        return FAIL, "旧策略"
    if new is None or old[0] is None or new[0] is None:
        return UNKNOWN, "条件"
    if old[0] != new[0]:
        return FAIL, "条件"
    if not old[1] or not new[1] or None in old[1] or None in new[1]:
        return UNKNOWN, "首个差异"
    if new[2] is None:
        return UNKNOWN, "修复结果"
    if new[2] != goal:
        return FAIL, "修复结果"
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
        if name == "delayed":
            report.at(name, "legacy")
            old_trace, old = replay(inputs, legacy)
            reproduced = same_json(
                old, dict(polls=[0], attempts=[0], accepted=0, result="premature")
            ) and inputs["responses"] == ["pending", "ready"]
            report.check(
                (
                    UNKNOWN
                    if old["result"] == "missing-response"
                    else (FAIL if reproduced else "not-reproduced")
                ),
                FAIL,
                detail=f"reason={old['result']} attempts={len(old['attempts'])} accepted={old['accepted']}",
                hint="核对原失败是否确为 pending 时提前通知",
            )
            if not reproduced:
                print("fixed=未测")
                return
        report.at(name, "fixed")
        trace, actual = replay(inputs, fixed)
        if name == "delayed":
            report.at(name, "difference")
            diff = first_difference(old_trace, trace)
            comparison, _ = compare(
                (inputs, old_trace, old["result"]),
                (inputs, trace, actual["result"]),
                "premature",
                "sent",
            )
            report.check(
                (
                    UNKNOWN
                    if actual["result"] == "missing-response"
                    else (comparison if diff == (2, (0, "notify"), (0, "wait")) else FAIL)
                ),
                detail=f"first={diff}",
                hint="核对第 2 步虚拟时刻 0 的策略分支",
            )
        report.at(name, "fixed")
        status = PASS if same_json(actual, expected) else FAIL
        if actual["result"] == "missing-response":
            status = UNKNOWN
        mismatch = next((k for k, v in actual.items() if not same_json(v, expected.get(k))), "none")
        report.check(
            status,
            detail=f"result={actual['result']} polls={actual['polls']} attempts={actual['attempts']} accepted={actual['accepted']} mismatch={mismatch}",
            hint="核对响应带、策略、时间预算和必要动作次数",
        )
