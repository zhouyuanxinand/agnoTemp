"""可选双仓验收。只读取完整提交，手工转写合成条件，不执行来源仓代码。"""

import argparse
import asyncio
import re
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import replace
from pathlib import Path

from scripts.check_boundaries import ROOT
from skillhub.contract import digest, encode, parse, require
from skillhub.source import REPO, commit, git
from tests.scaffold.skillhub_baseline import ALL
from tests.scaffold.test_delivery import local_env
from tests.scaffold.test_skillhub import command, select
from tests.scaffold.test_template import copy_template
from tests.selfcheck import OPTIONAL

from . import FAIL, PASS, replay


def effect_cases():
    from .effectiveness import assess, attributed, business, collect, fewer_retries

    e = asyncio.run(collect())
    require(assess(e)[0] == PASS, "incomplete call")
    foreign = replace(e.receipt, attempt=replace(e.action, run="other"))
    altered = replace(e.loaded, identity=replace(e.loaded.identity, artifact="0" * 64))
    conditions = ("K", "fixed", "local")
    # 2、1 是样例指定的成对读数，不能代替实际提升实验。
    return [
        ("独立读取产物", business(e), "结果核验"),
        (
            "只有候选清单",
            assess(replace(e, loaded=None, action=None, receipt=None, terminal=None))[0],
            "加载",
        ),
        ("未提供动作记录", assess(replace(e, action=None, receipt=None))[0], "动作"),
        ("实际加载包摘要与预期不同", assess(replace(e, loaded=altered))[0], "身份"),
        ("仅找到 S/X", attributed(e, [foreign]), "回执"),
        ("把 S/X", assess(replace(e, receipt=foreign))[0], "回执"),
        ("确认未生成", business(replace(e, result=False)), "结果核验"),
        ("没有基线读数", fewer_retries(None, (conditions, 1)), "对照"),
        ("无技能重试两次", fewer_retries((conditions, 2), (conditions, 1)), "对照"),
    ]


def replay_cases():
    def stock(quantity, policy):
        answer = {"stock": quantity}
        decision = "allow" if policy(answer) else "reject"
        return ("K", quantity), ("poll", decision), decision

    old = stock(0, bool)

    def fixed(answer):
        return answer["stock"] > 0

    new = stock(0, fixed)
    for cue, before, after in (
        ("修复策略查得 0 后拒绝", old, new),
        ("旧策略已拒绝", new, None),
        ("旧策略查询超时", (old[0], ("timeout",), "timeout"), None),
        ("缺少最终决策", (old[0], ("poll",), None), None),
        ("改为返回 1", old, stock(1, fixed)),
        ("中间轨迹丢失", old, (new[0], (None, "reject"), new[2])),
        ("修复轮仍放行", old, stock(0, bool)),
    ):
        yield cue, *replay.compare(before, after, "allow", "reject")


def release_cases(output):
    from .release import REQUIRED, judge

    # 正例取实际矩阵。其余对照只变异一个观测值。
    read = set(re.findall(r"case=(\S+) step=(\S+) expected=\S+ actual=\S+ .*断言=PASS", output))
    yield "升级期会话 v2、新建 v1", PASS if REQUIRED <= read else FAIL, "三阶段"
    for cue, expected, actual, available, step in (
        ("拟按实测补写", None, "v1", True, "事前策略"),
        ("新会话仍实际用 v1", "v2", "v1", True, "升级 A 新建"),
        ("B 存量由 v1 变 v2", "v1", "v2", True, "升级 B 存量"),
        ("被切到 v1", "v2", "v1", True, "回退 A 存量"),
        ("从可用变为不可用", "v1", "v1", False, "回退 B 新建"),
        ("缺所有会话测量", "v1", None, None, "基线 A 存量"),
        ("唯独缺回退后 B", "v1", "v1", None, "回退 B 新建"),
    ):
        yield cue, judge(expected, actual, available, "receipt-one", "one"), step


def compare_cases(repo, ref, name, observations):
    rows = parse(git(repo, "show", f"{ref}:skills/development/{name}/evals/cases.json"))
    selected = [row for row in rows if row["select"]]
    require(len(rows) - len(selected) == 3, "review exclusions")
    counts = Counter()
    for cue, actual, step in observations:
        matches = [row for row in selected if cue in row["input"]]
        require(len(matches) == 1, f"{name}: review inputs")
        row = matches[0]
        selected.remove(row)
        expected = row["expect"].split("｜")[:2]
        require([actual, step] == expected, f"{name}: case {rows.index(row)+1} mismatch")
        counts[actual] += 1
    require(not selected, "unreviewed cases")
    print(name, dict(counts), "拒选样例 3 条 · 自动路由未测")


def check_baseline(parent, ref):
    old = parent / "old"
    baseline = "945a2e853698eeec0e2540ff2716c431a6598aad"
    # 仅从本机宿主历史导出固定基线，旧宿主无需改动工作树。
    old.mkdir()
    data = git(ROOT, "archive", baseline)
    subprocess.run(["tar", "xf", "-"], input=data, cwd=old, timeout=30, check=True)
    command(old, "sync", "--frozen")
    command(old, "check")
    lock = old / "skills.lock"
    original = lock.read_bytes()
    for name in OPTIONAL:
        select(old, ["development/" + name])
        command(old, "lock", "--ref", ref, fail="selfcheck-" + name)
        require(lock.read_bytes() == original, "baseline lock drift")
        require(not (old / ".agents/skills" / name).exists(), "unexpected installation")
        print("baseline refused before lock", name)


def check_single(parent, ref, name):
    single = copy_template(str(parent / name))
    sid = "development/" + name
    for group, module in OPTIONAL.items():
        if group != name:
            (single / f"tests/quality/{module}.py").unlink()
    select(single, [sid])
    command(single, "lock", "--ref", ref)
    command(single, "sync", "--frozen")
    command(single, "check")
    (row,) = parse((single / "skills.lock").read_bytes())["packages"]
    require(row["skill_id"] == sid and row["version"] == "1.0.1", "wrong single")
    output = command(single, "selfcheck", "--group", name, prefix=["-m", "tests"])
    require("FAIL=0 UNKNOWN=0 exit=0" in output, "missing single result")
    print("single", name, row["version"], output.splitlines()[-1], flush=True)


def verify(ref):
    commit(REPO, ref)
    with tempfile.TemporaryDirectory() as tmp:
        parent = Path(tmp).resolve()
        repo = parent / "agnoTempSkills"
        subprocess.run(
            ["git", "clone", "--quiet", "--no-local", "--no-checkout", str(REPO), str(repo)],
            cwd=parent,
            env={**local_env(), "GIT_ALLOW_PROTOCOL": "file"},
            check=True,
            timeout=60,
        )
        check_baseline(parent, ref)
        for name in OPTIONAL:
            check_single(parent, ref, name)
        host = copy_template(str(parent / "host"))
        before = (host / "skills.lock").read_bytes()
        require(
            [p["skill_id"] for p in parse(before)["packages"]] == sorted(ALL), "restore M0 lock"
        )
        command(host, "sync", "--frozen")
        command(host, "check")
        require((host / "skills.lock").read_bytes() == before, "M0 lock drift")
        print("M0 frozen", parse(before)["commit"])
        select(host, ALL + ["development/" + group for group in OPTIONAL])
        command(host, "lock", "--ref", ref)
        command(host, "sync", "--frozen")
        command(host, "check")
        locked = parse((host / "skills.lock").read_bytes())
        require(locked["commit"] == ref and len(locked["packages"]) == 6, "lock drift")
        for name in OPTIONAL:
            doc = host / ".agents/skills" / name / "SKILL.md"
            installed = doc.read_text()
            row = next(r for r in locked["packages"] if r["skill_id"] == "development/" + name)
            require(
                row["installed_sha256"] == digest(encode({"SKILL.md": installed})),
                "installed digest",
            )
            require(
                f"name: {name}\n" in installed
                and f"python -m tests selfcheck --group {name}" in installed,
                "discovery",
            )
            require(row["version"] == "1.0.1", "unexpected quality package")
            print(name, row["version"], row["artifact_sha256"])
            output = command(host, "selfcheck", "--group", name, prefix=["-m", "tests"])
            print(output)
            require("FAIL=0 UNKNOWN=0 exit=0" in output, "missing group result")
            if name == "skill-effectiveness":
                observations = effect_cases()
            elif name == "badcase-replay":
                observations = replay_cases()
            else:
                observations = release_cases(output)
            compare_cases(repo, ref, name, observations)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref", required=True)
    sys.path.insert(0, str(ROOT / "backend"))
    verify(parser.parse_args().ref)
