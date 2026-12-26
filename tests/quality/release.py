"""Q50 冻结同步真实 A/B 项目。只在临时 Git 仓中生成合成的两个版本。"""

import tempfile
from dataclasses import dataclass
from pathlib import Path

from agno.agent import Agent
from app.tools.context import BriefHistory, recall_history

from skillhub.contract import digest, encode, parse, require
from tests.scaffold.skillhub_baseline import CTX, clean
from tests.scaffold.skillhub_e2e import content, snapshot
from tests.scaffold.test_skillhub import command, commit_source, git, sample, save, select

from . import FAIL, PASS, UNKNOWN
from .binding import Binding, Identity, bind
from .provenance import source_expectations

# 会话按创建时的消费者和状态格式固定。两项目都在三个时点建会话。
STAGES = ("before", "upgrade", "rollback")
REQUIRED = {
    (f"{project}-{stage}", cohort)
    for project in ("A", "B")
    for i, stage in enumerate(STAGES)
    for cohort in ("existing", *STAGES[: i + 1])
} | {
    ("A-rollback", "cache"),
    ("A-rollback", "restored"),
    ("B-rollback", "unchanged"),
    ("B-upgrade", "unchanged"),
    ("state", "ledger"),
    ("state", "incompatible"),
    ("state", "pending"),
}


def publish(repo, version):
    files = sample(CTX)
    body = f"Read verified history using schema {version}."
    files["SKILL.md"] = files["SKILL.md"].replace("Read only.", body)
    files["manifest.yaml"] = encode({**parse(files["manifest.yaml"]), "version": version}).decode()
    commit = commit_source(repo, {CTX: files})
    installed = digest(encode({"SKILL.md": files["SKILL.md"]}))
    return Identity(
        "task-context", version, commit, digest(encode(files)), installed, digest(body.encode())
    )


def provision(root, base):
    clean(root)
    for name in ("skills.lock", "skills.snapshot"):
        (root / name).unlink()
    select(root, [CTX])
    command(root, "lock", "--ref", base.commit)
    git(root, "init", "-q")
    reference = save(root, "skills.yaml", "skills.lock")
    command(root, "sync", "--frozen")
    command(root, "check")
    return reference


def resume(identity, state, ledger):
    """只回查已生效的动作，不模拟补发或静默迁移。"""
    if not state or not state.get("schema") or not state.get("operation"):
        return UNKNOWN
    if identity.version != state["schema"]:
        return FAIL
    return ledger.get(state["operation"]) or UNKNOWN


@dataclass(frozen=True)
class Session:
    binding: Binding
    expected: Identity
    operation: str


def _has_identity(value):
    # 小型配对样例使用文本版本，真实矩阵只用完整 Identity。
    if isinstance(value, Identity):
        return all(isinstance(field, str) and field.strip() for field in vars(value).values())
    return isinstance(value, str) and bool(value.strip())


def judge(expected, actual, available, receipt, operation):
    known = isinstance(operation, str) and bool(operation.strip())
    has_receipt = bool(receipt and receipt != UNKNOWN)
    if available is False or receipt == FAIL:
        return FAIL
    if _has_identity(expected) and _has_identity(actual) and expected != actual:
        return FAIL
    if known and has_receipt and receipt != f"receipt-{operation}":
        return FAIL
    if (
        not _has_identity(expected)
        or not _has_identity(actual)
        or available is not True
        or not known
        or not has_receipt
    ):
        return UNKNOWN
    return PASS


def create(root, cohort, expected, history, ledger, reader, *, sources=None):
    operation = f"{root.name}-{cohort}"
    binding = bind(root, sources=sources)
    binding.read()
    with history.bind(principal=root.name, session=cohort, component=reader.id):
        require(parse(recall_history(reader, "checkpoint")) == {"available": False}, "state leak")
        # 模拟已生效但客户端未收到回执，历史只存请求键。
        require(operation not in ledger, "duplicate action")
        ledger[operation] = f"receipt-{operation}"
        history.remember("checkpoint", {"schema": binding.expected.version, "operation": operation})
    return Session(binding, expected, operation)


def matrix(report, projects, stage, base, upgrade, history, ledger, sessions, *, sources=None):
    reader = Agent(id="reader")
    for root in projects:
        project = root.name
        case = f"{project}-{stage}"
        report.at(case, stage)
        expected = upgrade if case == "A-upgrade" else base
        try:
            fresh = create(root, stage, expected, history, ledger, reader, sources=sources)
        except ValueError:
            report.check(FAIL, detail="binding=conflict", hint="复核固定来源、安装身份、正文和会话")
            continue
        sessions[project][stage] = fresh
        for cohort, session in sessions[project].items():
            report.at(case, cohort)
            observed = session.binding.read()
            pinned = session.binding.expected
            actual = session.binding.source
            with history.bind(principal=project, session=cohort, component=reader.id):
                observation = parse(recall_history(reader, "checkpoint"))
                state = observation.get("facts")
                receipt = resume(pinned, state, ledger)
            status = judge(
                session.expected, actual, observation.get("available"), receipt, session.operation
            )
            if _has_identity(session.expected) and session.expected != pinned:
                status = FAIL
            matched = receipt == f"receipt-{session.operation}"
            report.check(
                status,
                detail=(
                    f"default={fresh.binding.expected.version} "
                    f"policy={session.expected.version if isinstance(session.expected, Identity) and _has_identity(session.expected) else UNKNOWN} "
                    f"bound={pinned.version} source={actual.version if actual else UNKNOWN} "
                    f"commit={pinned.commit} artifact_sha256={pinned.artifact} "
                    f"observed_name={observed.name} body_sha256={observed.body} "
                    f"consumer_version={UNKNOWN} "
                    f"state={state and state.get('schema')} receipt_match={matched}"
                ),
                hint="核对消费者正文、会话状态及已生效操作的原回执",
            )


def verify(report):
    report.at("source", "synthetic")
    with tempfile.TemporaryDirectory() as directory:
        parent = Path(directory).resolve()
        repo = parent / "agnoTempSkills"
        repo.mkdir()
        git(repo, "init", "-q")
        base = publish(repo, "2.0.0")
        upgrade = publish(repo, "2.0.1")
        sources = {
            identity.commit: source_expectations(repo, identity.commit, [CTX])
            for identity in (base, upgrade)
        }
        a, b = parent / "A", parent / "B"
        report.at("A-before", "sync")
        reference = provision(a, base)
        report.at("B-before", "sync")
        provision(b, base)
        original, untouched = content(a), snapshot(b)
        history = BriefHistory(["schema", "operation"])
        ledger = {}
        print(
            "policy=pin-at-creation A=2.0.0/2.0.1/2.0.0 B=2.0.0 "
            f"base_sha256={base.body} upgrade_sha256={upgrade.body}"
        )
        sessions = {}
        for root in (a, b):
            report.at(f"{root.name}-before", "existing")
            sessions[root.name] = {
                "existing": create(
                    root, "existing", base, history, ledger, Agent(id="reader"), sources=sources
                )
            }

        def observe(stage):
            matrix(report, (a, b), stage, base, upgrade, history, ledger, sessions, sources=sources)

        observe("before")
        report.at("A-upgrade", "sync")
        command(a, "update", CTX, "--ref", upgrade.commit)
        command(a, "sync", "--frozen")
        command(a, "check")
        observe("upgrade")
        report.at("B-upgrade", "unchanged")
        report.check(PASS if snapshot(b) == untouched else FAIL)
        # 切断本地源。先验证缺缓存时拒绝且保持升级版本，再恢复旧缓存真正回退。
        report.at("A-rollback", "cache")
        repo.rename(parent / "disconnected")
        upgraded = content(a)
        (cache,) = (a / ".skillhub/cache").glob(f"*/{base.commit}")
        saved = parent / "saved"
        cache.rename(saved)
        rollback = ("rollback", "--ref", reference, "--offline")
        command(a, *rollback, fail="cache missing")
        report.check(
            FAIL if content(a) == upgraded else "unexpected-change",
            FAIL,
            detail="cache=missing recovery=blocked",
        )
        saved.rename(cache)
        report.at("A-rollback", "restored")
        command(a, *rollback)
        command(a, "sync", "--frozen", "--offline")
        command(a, "check")
        report.check(PASS if content(a) == original else FAIL)
        report.at("B-rollback", "unchanged")
        command(b, "check")
        report.check(PASS if snapshot(b) == untouched else FAIL)
        observe("rollback")
        report.at("state", "incompatible")
        with history.bind(principal="A", session="upgrade", component="reader"):
            state = parse(recall_history(Agent(id="reader"), "checkpoint")).get("facts")
        rejected = resume(base, state, ledger)
        report.check(
            rejected if rejected in (FAIL, UNKNOWN) else PASS,
            FAIL,
            detail="incompatible=blocked recovered=false",
        )
        report.at("state", "pending")
        report.check(resume(upgrade, state, {}), UNKNOWN, detail="pending=hold")
        report.at("state", "ledger")
        expected = {f"{p}-{s}": f"receipt-{p}-{s}" for p in sessions for s in ("existing", *STAGES)}
        report.check(PASS if ledger == expected else FAIL, detail=f"retained={len(ledger)}")
