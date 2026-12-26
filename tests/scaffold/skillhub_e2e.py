"""Two disposable projects and a private copy of two fixed local Git objects."""

import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from scripts.check_boundaries import ROOT
from skillhub.contract import digest, encode, parse
from tests.scaffold.skillhub_baseline import (
    ALL,
    BASE,
    BUDGET,
    CTX,
    DEV,
    SOURCE,
    clean,
    destination,
    tools,
)
from tests.scaffold.skillhub_intent import tags
from tests.scaffold.test_delivery import local_env
from tests.scaffold.test_skillhub import command, git, save, select

NEXT = "fb1ae8668344400c2ebb12a3803cb15472ce1df8"


def snapshot(root):
    paths = [root / name for name in ("skills.lock", "skills.yaml", "skills.snapshot")]
    for sid in ALL:
        paths.extend(p for p in destination(root, sid).rglob("*") if p.is_file())
    return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns) for p in paths}


def content(root):
    return {k: v[0] for k, v in snapshot(root).items()}


def discover(root):
    candidates = {p.parent.name: p for p in (root / ".agents/skills").glob("*/SKILL.md")}
    assert set(candidates) == {
        "agno-selfcheck",
        "agno-architecture",
        "agno-entry-development",
        "agno-frontend-design",
    }
    doc = candidates["agno-selfcheck"].read_text()
    assert (
        "python -m tests selfcheck" in doc
        and "$agno-selfcheck"
        in (candidates["agno-selfcheck"].parent / "agents/openai.yaml").read_text()
    )
    description = doc.splitlines()[2]
    assert all(term in description for term in ("工具绑定", "离线自检"))
    cases = [
        ("$agno-selfcheck", True),
        ("检查新入口的输入和工具绑定，做离线自检", True),
        ("翻译一句话", False),
        ("选择新项目架构", False),
        ("自检一下", True),
        ("刚改了工具关联，请跑检查", True),
        ("请帮忙校验工具注册", True),
        ("翻译“工具绑定”", False),
        ("别跑离线自检，只需解释工具绑定", False),
        ("刚改了工具绑定，请勿执行自检", False),
        ("不要部署，只跑离线自检", True),
        ("自检按钮的颜色改成蓝色", False),
        ("工具绑定无需调整，请运行离线自检", True),
        ("运行自检后解释失败原因", True),
        ("自检一下用英语怎么讲", False),
    ]
    for prompt, expected in cases:
        assert tags(prompt) == ({DEV} if expected else set())
    print(
        "Z02 files",
        sorted(candidates),
        "simulated labels only",
        len(cases),
        "real assistant selection, read, execution and outcome untested",
    )


def provision(root, ids):
    started = time.perf_counter()
    clean(root)
    (root / "skills.snapshot").unlink()
    (root / "skills.lock").unlink()
    select(root, ids)
    command(root, "lock", "--ref", BASE)
    git(root, "init", "-q")
    ref = save(root, "skills.yaml", "skills.lock")
    shutil.rmtree(root / ".skillhub")
    ready = time.perf_counter()
    output = command(root, "sync", "--frozen")
    installed = time.perf_counter()
    tools(root)
    print(
        "Z01",
        root.name,
        "prep incl lock, sync, through tools",
        ready - started,
        installed - ready,
        time.perf_counter() - ready,
        output,
    )
    assert all(destination(root, sid).is_dir() == (sid in ids) for sid in ALL)
    first = snapshot(root)
    assert "unchanged" in command(root, "sync", "--frozen")
    assert snapshot(root) == first
    command(root, "check")
    discover(root)
    if CTX in ids:
        print(command(root, root.name, prefix=["-m", "tests.scaffold.skillhub_runtime"]))
    else:
        assert ids == [DEV] and not destination(root, CTX).exists()
        print("development-only selfcheck OK without runtime packages")
    return ref


def negative(root):
    before = snapshot(root)
    code = """import sys
from unittest.mock import patch
sys.path.insert(0,'backend')
from skillhub.__main__ import main
with patch('app.tools.context.recall_history',None):
    sys.exit(main())"""
    output = command(root, "sync", "--frozen", prefix=["-c", code], fail="history-recall")
    assert CTX in output and snapshot(root) == before
    other = destination(root, CTX)
    previous = root / "saved"
    other.rename(previous)
    other.mkdir()
    (other / "SKILL.md").write_text("handwritten")
    command(root, "sync", "--frozen", fail="conflict")
    assert (other / "SKILL.md").read_text() == "handwritten"
    shutil.rmtree(other)
    previous.rename(other)
    assert before == snapshot(root)
    print("Z04 missing history-recall and conflict refused")

    cache = root / ".skillhub/cache"
    artifacts = list(cache.rglob("*"))
    cached = next(p for p in artifacts if p.is_file() and b'"SKILL.md"' in p.read_bytes())
    data = cached.read_bytes()
    files = parse(data)
    files["SKILL.md"] += "tamper"
    cached.write_bytes(encode(files))
    command(root, "sync", "--frozen", "--offline", fail="digest mismatch")
    assert snapshot(root) == before
    cached.write_bytes(data)
    repo = root.parent / "agnoTempSkills"
    repo.rename(root.parent / "offline")
    shutil.rmtree(other)
    command(root, "sync", "--frozen", "--offline")
    assert content(root) == {k: v[0] for k, v in before.items()}
    before = snapshot(root)
    shutil.rmtree(cache)
    missing = command(root, "sync", "--frozen", "--offline", fail="cache missing")
    assert all(sid in missing for sid in ALL) and snapshot(root) == before
    (root.parent / "offline").rename(repo)
    command(root, "sync", "--frozen")
    print("Z05 tampering blocked; restored without source; empty cache blocked")


def contention(root):
    before = snapshot(root)
    # Stop a real CLI process while it holds flock and has staged its first write.
    prefix = """import sys,os,time
from pathlib import Path
import skillhub.install as inst
from skillhub.__main__ import main
original=inst.write
def hold(path,data):
    original(path,data)
    if path.is_relative_to(inst.STAGE):
        Path("ready").touch()
        time.sleep(45)
inst.write=hold
sys.exit(main())"""
    with subprocess.Popen(
        [sys.executable, "-c", prefix, "sync", "--frozen"], cwd=root, env=local_env()
    ) as p:
        try:
            for _ in range(300):
                if (root / "ready").exists():
                    break
                assert p.poll() is None
                time.sleep(0.05)
            assert (root / "ready").exists()
            command(root, "sync", "--frozen", fail="concurrent")
            assert snapshot(root) == before
        finally:
            p.kill()
            p.wait(timeout=10)
    assert snapshot(root) == before
    # Also crash immediately after a real atomic exchange and verify journal recovery.
    code = """import os
import skillhub.install as inst
from skillhub.__main__ import main
switch=inst.switch
def interrupt(*args):
    switch(*args)
    os._exit(73)
inst.switch=interrupt
main()"""
    result = subprocess.run(
        [sys.executable, "-c", code, "sync", "--frozen"], cwd=root, env=local_env(), timeout=30
    )
    assert result.returncode == 73 and (root / ".skillhub/pending").exists()
    assert "recovered" in command(root, "check", fail="installation drift")
    assert snapshot(root) == before
    print("Z07 interrupted preparation, competing process refused, post-exchange recovery OK")


def run():
    with tempfile.TemporaryDirectory() as directory:
        parent = Path(directory).resolve()
        a, b = parent / "A", parent / "B"
        repo = parent / "agnoTempSkills"
        git(parent, "clone", "-q", "--no-local", str(SOURCE), str(repo))
        assert (repo / "contract.py").read_bytes() == (ROOT / "skillhub/contract.py").read_bytes()
        assert (repo / "tests/contract_cases.json").read_bytes() == (
            ROOT / "tests/scaffold/skillhub_cases.json"
        ).read_bytes()
        provision(parent / "single", [DEV])
        ref = provision(a, ALL)
        provision(b, ALL[:2])
        original = content(a)
        untouched = snapshot(b)
        negative(a)
        args = ["update", CTX, "--ref", NEXT]
        preview = command(a, *args, "--dry-run")
        assert (
            "1.0.1" in preview
            and CTX in preview
            and BUDGET not in preview
            and content(a) == original
        )
        command(a, *args)
        contention(a)
        command(a, "sync", "--frozen")
        assert (
            "1.0.1" in command(a, "check")
            and "来源页码" in (destination(a, CTX) / "SKILL.md").read_text()
        )
        assert snapshot(b) == untouched
        command(a, "rollback", "--offline", "--ref", ref)
        assert content(a) == original and snapshot(b) == untouched
        print(
            "Z06 A",
            BASE,
            NEXT,
            BASE,
            "B unchanged",
            digest(original["skills.lock"]),
            digest(untouched["skills.lock"][0]),
        )
        # Deliberate wrong expectation is confined to the temporary project's tests.
        case = a / "backend/tests/test_capabilities.py"
        old = case.read_text()
        case.write_text(
            old.replace(
                'assert loaded.get_skill_names() == ["allowed"]',
                'assert loaded.get_skill_names() == ["wrong"]',
            )
        )
        tools(a, error=True)
        print("Z08 deliberate failure located")
        # New Git commit with an unchanged index must never update the project lock.
        doc = repo / "skills/runtime/task-context/SKILL.md"
        doc.write_text(doc.read_text() + "tamper")
        invalid = save(repo, "skills")
        command(a, "lock", "--ref", invalid, fail="catalog drift")
        assert content(a) == original
        print("Z05 Git catalog drift blocked")


if __name__ == "__main__":
    run()
