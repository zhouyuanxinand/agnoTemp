"""Trusted capability adapter for the pinned starter, independent of package text."""

import ast
import inspect
import shutil
import sys
from importlib.metadata import version

from .contract import require
from .source import ROOT


def quality_capabilities():
    """Inspect the host CLI registry without importing or running test code during sync."""
    tests = ROOT / "tests"
    quality = tests / "quality"
    try:
        files = ("__main__.py", "selfcheck.py", "quality/__main__.py", "quality/__init__.py")
        if not all((tests / name).is_file() for name in files):
            return set()
        registry = ast.parse((tests / "selfcheck.py").read_bytes())
        groups = next(
            ast.literal_eval(node.value)
            for node in registry.body
            if isinstance(node, ast.Assign)
            and any(isinstance(t, ast.Name) and t.id == "OPTIONAL" for t in node.targets)
        )
        if not isinstance(groups, dict):
            return set()
    except (OSError, SyntaxError, StopIteration, ValueError):
        return set()

    caps = set()
    required = {
        "skill-effectiveness": ("effectiveness", "binding.py", "provenance.py"),
        "badcase-replay": ("replay", "replay_cases.jsonl"),
        "release-verification": (
            "release",
            "binding.py",
            "provenance.py",
            "../scaffold/skillhub_e2e.py",
            "../scaffold/test_skillhub.py",
        ),
    }
    for group, (module, *files) in required.items():
        if groups.get(group) != module or not all((quality / path).is_file() for path in files):
            continue
        if module == "release" and not shutil.which("git"):
            continue
        if module != "replay" and sys.platform not in ("linux", "darwin"):
            continue
        try:
            tree = ast.parse((quality / f"{module}.py").read_bytes())
        except (OSError, SyntaxError):
            continue
        if any(
            isinstance(n, ast.FunctionDef) and n.name == "verify" and len(n.args.args) == 1
            for n in tree.body
        ):
            caps.add(f"selfcheck-{group}")
    return caps


def probe():
    caps = set()
    tools = set()
    if (ROOT / "tests/selfcheck.py").is_file() and (ROOT / "tests/__main__.py").is_file():
        caps.add("offline-selfcheck")
        caps.update(quality_capabilities())
    sys.path.insert(0, str(ROOT / "backend"))
    try:
        from app.harness import budget
        from app.skills import load_skills
        from app.tools import context

        require(version("agno") == "2.5.5" and callable(load_skills), "restore locked Agno 2.5.5")
        for name, args, cap in (
            ("read_result_page", ("agent", "handle", "page"), "paged-context"),
            ("recall_history", ("agent", "topic"), "history-recall"),
        ):
            method = getattr(context, name, None)
            if callable(method) and tuple(inspect.signature(method).parameters) == args:
                caps.add(cap)
                tools.add(name)
        for method, cap in (
            ("reserve_tool", "shared-budget"),
            ("slot", "concurrency"),
            ("reserve_turn", "token-budget"),
        ):
            if callable(getattr(budget.Budget, method, None)):
                caps.add(cap)
    finally:
        sys.path.pop(0)
    return caps, tools


def compatible(locked):
    caps, tools = probe()
    for row in locked["packages"]:
        req = row["requires"]
        sid = row["skill_id"]
        require(
            (req["host"], req["host_contract"], req["tool_contract"]) == ("agno-starter", "1", "1"),
            f"{sid}: restore host/tool contract 1",
        )
        missing = (set(req["capabilities"]) - caps) | (set(row["tools"]) - tools)
        if any(item.startswith("selfcheck-") for item in missing):
            raise ValueError(
                f"{sid}: missing {sorted(missing)}. Restore the matching host, check "
                "python -m tests selfcheck --help and run the named group before enabling"
            )
        require(
            not missing,
            f"{sid}: missing {sorted(missing)}. Restore adapter or deselect and re-lock",
        )
