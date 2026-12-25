"""Time scripted file copies and an actual tools selfcheck. No human timing implied."""

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from time import perf_counter

from scripts.check_boundaries import ROOT
from tests.scaffold.test_delivery import local_env
from tests.scaffold.test_template import copy_template

BASE = "7c258b5a764ea3ee19fac42951501dcb14b41eda"
DEV = "development/agno-selfcheck"
CTX = "runtime/task-context"
BUDGET = "runtime/bounded-investigation"
ALL = [DEV, CTX, BUDGET]
SOURCE = ROOT.parent / "agnoTempSkills"


def destination(root, sid):
    kind, name = sid.split("/")
    return root / (".agents/skills" if kind == "development" else "backend/app/skills") / name


def clean(root):
    copy_template(str(root))
    for sid in ALL:
        shutil.rmtree(destination(root, sid), ignore_errors=True)
    return root


def tools(root, error=False):
    result = subprocess.run(
        [sys.executable, "-m", "tests", "selfcheck", "--group", "tools"],
        cwd=root,
        env=local_env(),
        capture_output=True,
        text=True,
        timeout=360,
    )
    output = result.stdout + result.stderr
    assert result.returncode == int(error), output
    if error:
        assert (
            "[失败] tools" in output
            and "FAILED" in output
            and "test_skill_list_is_explicit_and_instruction_only" in output
        ), output
    print(
        root.name,
        "tools",
        result.returncode,
        next(line for line in output.splitlines() if ("FAILED " if error else " passed") in line),
    )


def manual():
    with tempfile.TemporaryDirectory() as tmp:
        for name, ids in (("A", ALL), ("B", ALL[:2])):
            start = perf_counter()
            root = clean(Path(tmp).resolve() / name)
            ready = perf_counter()
            for sid in ids:
                for path in (["SKILL.md", "agents/openai.yaml"] if sid == DEV else ["SKILL.md"]):
                    data = subprocess.check_output(
                        ["git", "-C", str(SOURCE), "show", f"{BASE}:skills/{sid}/{path}"]
                    )
                    target = destination(root, sid) / path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
            copied = perf_counter()
            tools(root)
            print(
                name,
                "template, copy, through selfcheck",
                ready - start,
                copied - ready,
                perf_counter() - ready,
            )


if __name__ == "__main__":
    manual()
