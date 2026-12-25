"""合成导出任务。响应带只提供外部输入，策略、轨迹契约和验收预期相互独立。"""

from copy import deepcopy
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path

from skillhub.contract import parse
from tests.integration.smoke import same_json

from . import FAIL, PASS, UNKNOWN

CLOCK = (0, 5)
_MISSING = object()


@dataclass(frozen=True)
class ExportPlan:
    """独立于待验记录的导出协议。一次查询及随后的唯一决策占两个步骤。"""

    target: str
    responses: tuple[str, ...]


# 评审时固定的合成条件。旧策略仅在等待态提前通知这一种失败上有复现契约。
PLANS = {
    "delayed": ExportPlan("D7", ("pending", "ready")),
    "immediate": ExportPlan("D8", ("ready",)),
    "exhausted": ExportPlan("D9", ("pending", "pending")),
    "uncertain": ExportPlan("D10", ("unknown",)),
}
REQUIRED = {("delayed", "legacy"), ("delayed", "difference")} | {(name, "fixed") for name in PLANS}


@dataclass(frozen=True)
class Issue:
    status: str
    step: int
    field: str
    reason: str
    label: str = ""

    def describe(self):
        return f"第 {self.step} 步轨迹 field={self.field} reason={self.reason}"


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
    consumed = len(observed["polls"])
    allowed_stop = (
        observed["result"] == "premature" and consumed == 1 and tape == ["pending", "ready"]
    )
    if consumed < len(tape) and not allowed_stop:
        # 保留真实终态，单列多余响应，防止掩盖原始失败原因。
        observed["unconsumed_at"] = consumed * 2 + 1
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


def _field(expected, actual, step, field):
    """仅报告由契约给出的字段名。缺字段与显式 null 采用不同诊断。"""
    if actual is _MISSING:
        return Issue(UNKNOWN, step, field, "missing")
    if actual is None and expected is not None:
        return Issue(UNKNOWN, step, field, "null")
    if not same_json(expected, actual):
        return Issue(FAIL, step, field, "mismatch")
    return None


def _fields(expected, actual, step):
    if not isinstance(actual, dict):
        return Issue(
            UNKNOWN if actual is None else FAIL,
            step,
            "record",
            "null" if actual is None else "type",
        )
    for field, value in expected.items():
        if error := _field(value, actual.get(field, _MISSING), step, field):
            return error
    if actual.keys() - expected.keys():
        return Issue(FAIL, step, "schema", "extra-field")
    return None


def recording_issue(inputs, plan):
    """先校验完整响应带，包括旧策略提前结束时尚未用到的尾部。"""
    if not isinstance(inputs, dict):
        return Issue(
            UNKNOWN if inputs is None else FAIL, 1, "input", "null" if inputs is None else "type"
        )
    if error := _field(plan.target, inputs.get("target", _MISSING), 1, "target"):
        return error
    if inputs.keys() - {"target", "responses"}:
        return Issue(FAIL, 1, "protocol", "extra-field")
    tape = inputs.get("responses", _MISSING)
    if tape is _MISSING or tape is None:
        return _field([], tape, 1, "responses")
    if not isinstance(tape, list):
        return Issue(FAIL, 1, "responses", "type")
    for i, (expected, actual) in enumerate(zip_longest(plan.responses, tape, fillvalue=_MISSING)):
        step = 2 * i + 1
        if expected is _MISSING:
            return Issue(FAIL, step, "response", "unconsumed")
        if error := _field(expected, actual, step, "response"):
            return error
    return None


def export_contract(plan, original):
    """独立于被测时钟、策略与录制文件。只有旧轮允许在首个 pending 后留下修复轮的 ready。"""
    if original:
        if plan.responses != ("pending", "ready"):
            raise ValueError("unsupported original")
        return [
            dict(at=0, action="poll", attempt=1, target=plan.target, response="pending"),
            dict(at=0, action="notify", target=plan.target, attempt=1, accepted=False),
        ], dict(polls=[0], attempts=[0], accepted=0, result="premature")

    events, polls = [], []
    for index, state in enumerate(plan.responses):
        now = index * 5
        polls.append(now)
        events.append(
            dict(at=now, action="poll", attempt=index + 1, target=plan.target, response=state)
        )
        if state == "ready":
            events.append(
                dict(at=now, action="notify", target=plan.target, attempt=1, accepted=True)
            )
            return events, dict(polls=polls, attempts=[now], accepted=1, result="sent")
        if state == "unknown":
            events.append(dict(at=now, action="review", target=None))
            return events, dict(polls=polls, attempts=[], accepted=0, result="review")
        events.append(dict(at=now, action="wait", target=None))
    return events, dict(polls=polls, attempts=[], accepted=0, result="timeout")


def _trace_issue(expected, actual):
    if not isinstance(actual, (list, tuple)) or not actual:
        return Issue(UNKNOWN, 1, "trace", "missing")
    for step, (wanted, event) in enumerate(zip_longest(expected, actual, fillvalue=_MISSING), 1):
        if wanted is _MISSING:
            return Issue(FAIL, step, "event", "extra")
        if event is _MISSING:
            return Issue(FAIL, step, "event", "truncated")
        if event is None:
            return Issue(UNKNOWN, step, "event", "null", "首个差异")
        if isinstance(wanted, dict):
            if error := _fields(wanted, normalize(event), step):
                return error
        elif not same_json(event, wanted):
            return Issue(FAIL, step, "decision" if step == 2 else "action", "mismatch")
    return None


def _compact_issue(record, outcome, phase):
    conditions, trace, result = record
    if len(conditions) != 2:
        return Issue(UNKNOWN, 1, "conditions", "unsupported", "条件")
    target, response = conditions
    if not isinstance(target, str) or not target.strip() or response is None:
        return Issue(UNKNOWN, 1, "conditions", "missing", "条件")
    if type(response) is not int or response != 0:
        return Issue(FAIL, 1, "response", "mismatch", "条件")
    if result is None:
        return Issue(UNKNOWN, 2, "result", "missing", phase)
    if result != outcome:
        return Issue(FAIL, 2, "result", "mismatch", phase)
    return _trace_issue(("poll", outcome), trace)


def _inspect(record, outcome, original, plan):
    phase = "旧策略" if original else "修复结果"
    if not isinstance(record, (tuple, list)) or len(record) != 3:
        return Issue(UNKNOWN, 1, "record", "unsupported", phase)
    inputs, trace, result = record
    if isinstance(inputs, tuple) and plan is None:
        return _compact_issue(record, outcome, phase)
    if plan is None:
        return Issue(UNKNOWN, 1, "protocol", "unsupported", "条件")
    if error := recording_issue(inputs, plan):
        return error
    expected, totals = export_contract(plan, original)
    if error := _trace_issue(expected, trace):
        if error.status == FAIL and not error.label:
            return Issue(FAIL, error.step, error.field, error.reason, f"第 {error.step} 步轨迹")
        return error
    if isinstance(result, dict):
        if error := _fields(totals, result, len(expected)):
            return error
    elif error := _field(totals["result"], result, len(expected), "result"):
        return error
    return _field(outcome, totals["result"], len(expected), "outcome")


def check_trace(record, outcome, *, original, plan=None, detailed=False):
    """单轮兼容接口。没有外部计划时仅检查支持的协议，不能认证来源目标。"""
    phase = "旧策略" if original else "修复结果"
    if not isinstance(record, (list, tuple)) or len(record) != 3:
        return UNKNOWN, phase
    if isinstance(record[0], dict):
        protocols = (
            {"premature": "delayed"}
            if original
            else {"sent": "delayed", "timeout": "exhausted", "review": "uncertain"}
        )
        if not isinstance(outcome, str) or outcome not in protocols:
            return UNKNOWN, "协议"
        if plan is None:
            target = record[0].get("target")
            if not isinstance(target, str) or not target.strip():
                return UNKNOWN, "目标"
            # 单轮 sent 允许已声明的立即就绪协议。两轮归因只允许 delayed。
            if not original and outcome == "sent" and record[0].get("responses") == ["ready"]:
                plan = ExportPlan(target, PLANS["immediate"].responses)
            else:
                plan = ExportPlan(target, PLANS[protocols[outcome]].responses)
        if (
            not isinstance(plan, ExportPlan)
            or not isinstance(plan.target, str)
            or not plan.target.strip()
            or plan.responses not in [p.responses for p in PLANS.values()]
            or (original and plan.responses != PLANS["delayed"].responses)
        ):
            return UNKNOWN, "协议"
    elif (
        not isinstance(record[0], tuple)
        or plan is not None
        or outcome != ("allow" if original else "reject")
    ):
        return UNKNOWN, "协议"
    error = _inspect(record, outcome, original, plan)
    if not error:
        return PASS, phase
    return error.status, error.describe() if detailed else (error.label or error.describe())


def _comparison(old, new, failure, goal, plan):
    if not isinstance(old, (tuple, list)) or len(old) != 3:
        return Issue(UNKNOWN, 1, "record", "missing", "旧策略")
    if isinstance(old[0], dict):
        if (failure, goal) != ("premature", "sent"):
            return Issue(UNKNOWN, 1, "protocol", "unsupported")
        # 四参数接口接受调用方给出的查询目标。需要验证该目标来源时必须另传事前计划。
        if plan is None:
            target = old[0].get("target")
            if not isinstance(target, str) or not target.strip():
                return Issue(UNKNOWN, 1, "target", "missing")
            plan = ExportPlan(target, ("pending", "ready"))
        if (
            not isinstance(plan, ExportPlan)
            or plan.responses != ("pending", "ready")
            or not isinstance(plan.target, str)
            or not plan.target.strip()
        ):
            return Issue(UNKNOWN, 1, "plan", "unsupported")
    elif (
        plan is not None or not isinstance(old[0], tuple) or (failure, goal) != ("allow", "reject")
    ):
        return Issue(UNKNOWN, 1, "protocol", "unsupported", "条件")
    if error := _inspect(old, failure, True, plan):
        return error
    if not isinstance(new, (tuple, list)) or len(new) != 3 or new[0] is None:
        return Issue(UNKNOWN, 1, "record", "missing", "条件")
    if plan is None and (not isinstance(new[0], tuple) or not same_json(old[0], new[0])):
        if isinstance(new[0], tuple) and len(new[0]) == 2 and None in new[0]:
            return Issue(UNKNOWN, 1, "conditions", "null", "条件")
        return Issue(FAIL, 1, "conditions", "mismatch", "条件")
    return _inspect(new, goal, False, plan)


def compare(old, new, failure, goal, *, plan=None, detailed=False):
    """默认沿用旧步骤标签。detailed=True 返回脱敏步骤、字段和原因。"""
    error = _comparison(old, new, failure, goal, plan)
    if error:
        location = error.describe()
        if not detailed:
            location = error.label or location
        return error.status, location
    diff = first_difference(old[1], new[1])
    if not diff:
        return FAIL, "首个差异"
    return PASS, f"第 {diff[0]} 步决策"


def _stop(report, error):
    hint = (
        "缺录制响应时恢复原响应带，其余缺证按所示字段补采"
        if error.status == UNKNOWN
        else "恢复对应步骤的合成条件或检查该步实现"
    )
    report.check(error.status, detail=error.describe(), hint=hint)


def verify(report):
    report.at("replay", "fixtures")
    source = Path(__file__).with_name("replay_cases.jsonl")
    if not source.is_file() or source.is_symlink() or not source.stat().st_size:
        report.check(UNKNOWN, hint="恢复 tests/quality/replay_cases.jsonl 并核对合成响应")
        return
    seen = set()
    for number, line in enumerate(source.read_bytes().splitlines(), 1):
        report.at(f"row-{number}", "schema")
        try:
            case = parse(line)
        except ValueError:
            _stop(report, Issue(FAIL, 1, "record", "invalid"))
            return
        name = case.get("id") if isinstance(case, dict) else None
        if (
            not isinstance(name, str)
            or name not in PLANS
            or name in seen
            or case.keys() - {"id", "input", "expected"}
        ):
            _stop(report, Issue(FAIL, 1, "schema", "unsupported"))
            return
        seen.add(name)
        plan = PLANS[name]
        report.at(name, "conditions")
        inputs = case.get("input", _MISSING)
        if inputs is _MISSING:
            _stop(report, Issue(UNKNOWN, 1, "input", "missing"))
            return
        if error := recording_issue(inputs, plan):
            _stop(report, error)
            return
        events, goal = export_contract(plan, False)
        if "expected" not in case:
            _stop(report, Issue(UNKNOWN, len(events), "expected", "missing"))
            return
        if error := _fields(goal, case["expected"], len(events)):
            _stop(report, error)
            return
        if name == "delayed":
            report.at(name, "legacy")
            original = deepcopy(inputs)
            old_trace, old = replay(original, legacy)
            before = (original, old_trace, old)
            if not isinstance(old, dict):
                _stop(report, Issue(UNKNOWN, 2, "summary", "missing"))
                return
            if error := _inspect(before, "premature", True, plan):
                _stop(report, error)
                print("fixed=未测")
                return
            report.check(FAIL, FAIL, detail="step=2 reason=premature reproduced=True")
        report.at(name, "fixed")
        current = deepcopy(inputs)
        trace, actual = replay(current, fixed)
        after = (current, trace, actual)
        if error := _inspect(after, goal["result"], False, plan):
            _stop(report, error)
            return
        if not isinstance(actual, dict):
            _stop(report, Issue(UNKNOWN, len(events), "summary", "missing"))
            return
        if name == "delayed":
            report.at(name, "difference")
            status, step = compare(
                before, after, "premature", goal["result"], plan=plan, detailed=True
            )
            report.check(status, detail=f"location={step}", hint="检查查询、决策及通知")
            if status != PASS:
                return
            index, left, right = first_difference(old_trace, trace)
            print(f"first={index} at={left['at']} old={left['action']} fixed={right['action']}")
        report.at(name, "fixed")
        report.check(
            PASS,
            detail=f"result={actual['result']} polls={actual['polls']} attempts={actual['attempts']} accepted={actual['accepted']}",
        )
    for name in sorted(PLANS.keys() - seen):
        report.at(name, "conditions")
        _stop(report, Issue(UNKNOWN, 1, "record", "missing"))
