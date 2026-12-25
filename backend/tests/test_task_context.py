import asyncio
import json
import logging

import pytest
from agno.agent import Agent
from agno.models.response import ModelResponse
from probe import ProbeModel, ProbeResult

from app import skills
from app.agents.factory import build_structured_agent
from app.harness.execution import active_run
from app.tools import context
from app.tools.context import BriefHistory, read_result_page, recall_history, summarize_rows


def agent(model, **options):
    return build_structured_agent(
        model,
        agent_id="reader",
        name="查询",
        instructions="按需查询",
        output_schema=ProbeResult,
        **options,
    )


async def test_history_is_explicit_compact_and_isolated(monkeypatch):
    store = BriefHistory(["status"], ttl_seconds=10, capacity=2)
    reader = agent(ProbeModel())
    assert not reader.compression_manager
    clock = [0]
    monkeypatch.setattr(context, "monotonic", lambda: clock[0])

    async def check(owner):
        with store.bind(principal=owner, session="same", component="reader"):
            store.remember("job", {"status": "old"})
            store.remember("job", {"status": owner, "secret": "private"})
            await asyncio.sleep(0)
            assert json.loads(recall_history(reader, "job"))["facts"] == {"status": owner}
            assert not json.loads(recall_history(reader, "unknown"))["available"]
            assert not json.loads(recall_history(Agent(id="other"), "job"))["available"]
        assert not json.loads(recall_history(reader, "job"))["available"]

    await asyncio.gather(check("a"), check("b"))
    for session in ("different", "same"):
        with store.bind(principal="a", session=session, component="reader"):
            if session == "same":
                clock[0] = 11
            assert not json.loads(recall_history(reader, "job"))["available"]
    with pytest.raises(ValueError):
        store.remember("job", {"status": "outside"})


@pytest.fixture
def context_skill(tmp_path, monkeypatch):
    """Exercise real Agno loading independently of the project's selected packages."""
    root = tmp_path.resolve()
    monkeypatch.setattr(skills, "ROOT", root)
    folder = root / "task-context"
    folder.mkdir()
    (folder / "SKILL.md").write_text(
        "---\nname: task-context\ndescription: 合成分页测试\n---\n\n按需取页。",
        encoding="utf-8",
    )


def test_missing_context_binding_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setattr(skills, "ROOT", tmp_path.resolve())
    with pytest.raises(ValueError, match="task-context"):
        agent(ProbeModel(), paged_context=True, skill_names=("task-context",))


@pytest.mark.usefixtures("context_skill")
@pytest.mark.parametrize("stream", [False, True])
async def test_real_tool_turns_compact_and_expire(stream, caplog):
    caplog.set_level(logging.DEBUG, logger="agent_service")
    seen = []
    handles = []
    runs = []

    async def lookup(agent: Agent) -> str:
        """查询已授权行的摘要。"""
        rows = [{"code": f"sample-{i}", "hidden": "private-body"} for i in range(6)]
        result = await summarize_rows(agent, rows, fields=["code"], key_facts={"alarm": 5})
        handles.append(json.loads(result)["handle"])
        runs.append(active_run.get())
        assert not json.loads(await read_result_page(Agent(id="reader"), handles[-1], 1))[
            "available"
        ]
        return result

    class Reader(ProbeModel):
        def invoke(self, messages, **kwargs):
            data = [m.content for m in messages if m.role == "tool"]
            seen.append(data)
            if len(data) == 4:
                return ModelResponse(role="assistant", content='{"value":"done"}')
            name, args = ("recall_history", {"topic": "job"}) if not data else ("lookup", {})
            if len(data) > 1:
                name, args = "read_result_page", {"handle": handles[-1], "page": len(data) - 1}
            return ModelResponse(
                role="assistant",
                tool_calls=[
                    {
                        "id": str(len(data)),
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }
                ],
            )

    store = BriefHistory(["status"])
    reader = agent(
        Reader(), tools=(lookup, recall_history), paged_context=True, skill_names=("task-context",)
    )
    assert reader.skills.get_skill_names() == ["task-context"]
    with store.bind(principal="a", session="one", component="reader"):
        store.remember("job", {"status": "verified"})
        if stream:
            events = [e async for e in reader.arun("go", stream=True, stream_events=True)]
            assert events[-1].content.value == "done"
        else:
            assert (await reader.arun("go")).content.value == "done"
    assert "verified" in seen[-1][0]
    assert json.loads(seen[-1][1])["facts"] == {"alarm": 5}
    assert "sample-0" in seen[-2][2] and "sample-0" not in seen[-1][2]
    assert "sample-5" in seen[-1][3]
    assert "private-body" not in str(seen)
    assert all(s not in caplog.text for s in ("private-body", "sample-5", handles[0], "verified"))
    assert not runs[0].pages
    assert not json.loads(await read_result_page(reader, handles[0], 1))["available"]
