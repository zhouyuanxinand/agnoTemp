"""Trusted capability adapter for the pinned starter, independent of package text."""

import inspect
import sys
from importlib.metadata import version

from .contract import require
from .source import ROOT


def probe():
    caps = set()
    tools = set()
    if (ROOT / "tests/selfcheck.py").is_file() and (ROOT / "tests/__main__.py").is_file():
        caps.add("offline-selfcheck")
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
        require(
            not missing,
            f"{sid}: missing {sorted(missing)}. Restore adapter or deselect and re-lock",
        )
