"""Controlled client. Uses real Agno loaders and tools, no provider or model selection."""

import asyncio
import json
import sys
from pathlib import Path
from time import perf_counter
from unittest.mock import patch

from agno.agent import Agent
from agno.tools.function import Function, FunctionCall

sys.path.insert(0, str(Path.cwd() / "backend"))
from app.harness.budget import BudgetExceeded, RunLimits
from app.harness.execution import RunStats
from app.models.local import LocalModel
from app.skills import load_skills
from app.tools.context import BriefHistory, read_result_page, recall_history, summarize_rows


def read(names):
    start = perf_counter()
    skills = load_skills(names)
    hint = skills.get_system_prompt_snippet()
    assert skills.get_skill_names() == list(names)
    assert all(name in hint for name in names) and "先看当前问题" not in hint
    assert [tool.name for tool in skills.get_tools()] == ["get_skill_instructions"]
    fn = skills.get_tools()[0].entrypoint
    assert "error" in json.loads(fn("agno-selfcheck"))
    assert "error" in json.loads(fn("unbound"))
    body = json.loads(fn("task-context"))["instructions"]
    assert "read_result_page" in body and "recall_history" in body
    print(
        "Z03",
        names,
        "UTF8 bytes",
        0,
        len(hint.encode()),
        len((hint + body).encode()),
        "load+read ms",
        round((perf_counter() - start) * 1000, 2),
    )
    if "bounded-investigation" in names:
        assert "不得自行提高" in json.loads(fn("bounded-investigation"))["instructions"]
    else:
        assert "bounded-investigation" not in hint and "error" in json.loads(
            fn("bounded-investigation")
        )


async def context():
    reader = Agent(id="reader")
    rows = [{"code": "OK"} for _ in range(10)] + [{"code": "E-42"}]
    start = perf_counter()
    with RunStats({}).capture():
        summary = json.loads(
            await summarize_rows(reader, rows, fields=["code"], key_facts={"latest": 11})
        )
        assert "E-42" not in str(summary) and summary["pages"] == 3
        handle = summary["handle"]
        page = json.loads(await read_result_page(reader, handle, summary["pages"]))
        evidence = page["rows"][0]["code"], page["page"]
        assert evidence == ("E-42", 3)
        assert not json.loads(await read_result_page(Agent(id="reader"), handle, 3))["available"]
    assert not json.loads(await read_result_page(reader, handle, 3))["available"]
    history = BriefHistory(["code"], ttl_seconds=2)
    with patch("app.tools.context.monotonic", return_value=0) as clock:
        with history.bind(principal="one", session="s", component="reader"):
            history.remember("fault", page["rows"][0])
            assert json.loads(recall_history(reader, "fault"))["facts"] == {"code": "E-42"}
        with history.bind(principal="two", session="s", component="reader"):
            assert not json.loads(recall_history(reader, "fault"))["available"]
        with history.bind(principal="one", session="s", component="reader"):
            clock.return_value = 3
            assert not json.loads(recall_history(reader, "fault"))["available"]
    print(
        "Z08",
        evidence,
        "one requested page; wrong agent, run, owner and TTL denied; ms",
        round((perf_counter() - start) * 1000, 2),
    )


async def budget():
    actors = [Agent(id=str(i), model=LocalModel(id="local", name="isolated")) for i in range(2)]
    calls = []

    async def lookup(member: str) -> str:
        """Observe only calls admitted by the host."""
        calls.append(member)
        await asyncio.sleep(0)
        return "OK"

    async def work(actor):
        for _ in range(2):
            call = FunctionCall(
                function=Function.from_callable(lookup), arguments={"member": actor.id}
            )
            success, *_ = await actor.model.arun_function_call(call)
            assert success and call.result == "OK"

    start = perf_counter()
    with RunLimits(tools=3, concurrency=2).activate(), RunStats({}).capture():
        results = await asyncio.gather(*(work(a) for a in actors), return_exceptions=True)
    assert len(calls) == 3 and set(calls) == {"0", "1"}, (calls, results)
    assert (
        sum(isinstance(r, BudgetExceeded) and str(r) == "TOOL_BUDGET_EXCEEDED" for r in results)
        == 1
    )
    print("Z08 members", calls, "rejected 4th; ms", round((perf_counter() - start) * 1000, 2))


async def main():
    assert load_skills(()) is None
    read(("task-context",))
    if sys.argv[1] == "A":
        read(("task-context", "bounded-investigation"))
        await budget()
        await budget()
    else:
        try:
            load_skills(("bounded-investigation",))
        except ValueError:
            pass
        else:
            raise AssertionError("B unexpectedly loaded A-only skill")
    await context()


if __name__ == "__main__":
    asyncio.run(main())
