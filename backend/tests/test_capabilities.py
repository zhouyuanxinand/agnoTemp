import asyncio
import json
import logging
from pathlib import Path

import pytest
from agno.agent import Agent
from agno.models.response import ModelResponse
from agno.team import Team
from agno.tools.function import Function
from probe import ProbeModel, ProbeResult
from pydantic import PositiveInt

from app.agents.factory import build_structured_agent
from app.harness.execution import RunError
from app.skills import load_skills
from app.teams import build_structured_team


def build(model=None, **options):
    return build_structured_agent(
        model or ProbeModel(),
        agent_id="caps",
        name="能力验证",
        output_schema=ProbeResult,
        instructions="按约定返回结果。",
        **options,
    )


def test_default_does_not_mount_tools_or_skills():
    agent = build()
    assert not agent.tools
    assert agent.skills is None


async def test_agno_calls_only_the_explicit_function(caplog, service_logs):
    caplog.set_level(logging.DEBUG, logger="agent_service")
    calls = []

    def transform(value: str) -> str:
        """返回处理后的内容。"""
        calls.append(value)
        return value.upper()

    class Chooser(ProbeModel):
        async def ainvoke(self, **kwargs):
            result = next((msg for msg in kwargs["messages"] if msg.role == "tool"), None)
            if result:
                return ModelResponse(
                    role="assistant",
                    content=ProbeResult(value=result.content).model_dump_json(),
                )
            return ModelResponse(
                role="assistant",
                tool_calls=[
                    {
                        "id": "r1",
                        "type": "function",
                        "function": {
                            "name": "transform",
                            "arguments": '{"value":"abc"}',
                        },
                    }
                ],
            )

    agent = build(Chooser(), tools=(transform,), tool_call_limit=2)
    assert agent.tool_call_limit == 2
    assert (await agent.arun("工具")).content.value == "ABC"
    assert calls == ["abc"]
    [summary] = service_logs("run.finished")
    assert (summary["model_calls"], summary["tool_calls"], summary["tool_errors"]) == (2, 1, 0)
    [tool] = service_logs("tool.finished")
    assert tool["tool_name"] == "transform" and tool["outcome"] == "success"
    assert tool["duration_ms"] >= 0 and tool["run_id"] == summary["run_id"]
    rounds = service_logs("model.finished")
    assert len(rounds) == 2 and all(r["level"] == "DEBUG" for r in rounds)
    assert all(r["model_id"] == "probe-model" for r in rounds)
    assert all(
        '"ABC"' not in json.dumps(r) and '"abc"' not in json.dumps(r) for r in [tool, *rounds]
    )
    with pytest.raises(ValueError, match="重复"):
        build(tools=(transform, transform))


class LookupModel(ProbeModel):
    arguments = "{}"

    async def ainvoke(self, **kwargs):
        if any(row.role == "tool" for row in kwargs["messages"]):
            return ModelResponse(role="assistant", content='{"value":"recovered"}')
        return ModelResponse(
            role="assistant",
            tool_calls=[
                {
                    "id": "r1",
                    "type": "function",
                    "function": {"name": "lookup", "arguments": self.arguments},
                }
            ],
        )


@pytest.mark.parametrize("kind", ["generator", "agent", "team"])
@pytest.mark.parametrize("value", [-1, 2])
async def test_tool_constraints_apply_before_effects(kind, value, service_logs):
    writes = []
    model = LookupModel()
    model.arguments = json.dumps({"value": value})

    async def lookup(value: PositiveInt):
        """异步生成器。"""
        writes.append(value)
        yield "ok"

    def record(agent: Agent, value: PositiveInt) -> str:
        """接收注入的 Agent。"""
        writes.append((agent.id, value))
        return "ok"

    async def team_record(team: Team, value: PositiveInt) -> str:
        """接收注入的 Team。"""
        writes.append((team.id, value))
        return "ok"

    if kind == "team":
        entry = build_structured_team(
            model,
            team_id="group",
            name="group",
            members=[build()],
            output_schema=ProbeResult,
            tools=(Function(name="lookup", entrypoint=team_record),),
        )
    else:
        tool = lookup if kind == "generator" else Function(name="lookup", entrypoint=record)
        entry = build(model, tools=(tool,))
    assert (await entry.arun("工具")).content.value == "recovered"
    expected = value if kind == "generator" else (entry.id, value)
    assert writes == ([expected] if value > 0 else [])
    [summary] = service_logs("run.finished")
    assert (summary["tool_calls"], summary["tool_errors"]) == (1, int(value < 0))


@pytest.mark.parametrize("bound", [True, False])
async def test_unavailable_or_unapproved_tool_never_writes(bound, service_logs):
    writes = []

    def lookup(agent: Agent, value: PositiveInt) -> str:
        """审批完成前不允许执行。"""
        writes.append(value)
        return "ok"

    model = LookupModel()
    model.arguments = '{"value":1}'
    tool = Function(name="lookup", entrypoint=lookup, requires_confirmation=True)
    entry = build(model, tools=(tool,) if bound else ())
    if bound:
        with pytest.raises(RunError):
            await entry.arun("工具")
    else:
        assert (await entry.arun("工具")).content.value == "recovered"
    assert not writes
    assert service_logs("run.finished")[0]["tool_calls"] == 0


@pytest.mark.parametrize("cancel", [True, False])
async def test_tool_error_or_cancel_does_not_invent_a_model_call(cancel, caplog, service_logs):
    caplog.set_level(logging.DEBUG, logger="agent_service")
    entered = asyncio.Event()

    async def lookup() -> str:
        """执行一次受控查询。"""
        entered.set()
        if cancel:
            await asyncio.Event().wait()
        raise ValueError("private-tool-failure")

    agent = build(LookupModel(), tools=(lookup,), tool_call_limit=2)
    async with asyncio.timeout(5):
        task = asyncio.create_task(agent.arun("工具"))
        await entered.wait()
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            assert (await task).content.value == "recovered"
    [summary] = service_logs("run.finished")
    [tool] = service_logs("tool.finished")
    assert summary["tool_errors"] == int(not cancel)
    assert summary["tool_calls"] == 1
    assert tool["outcome"] == ("cancelled" if cancel else "error")
    assert summary["outcome"] == ("cancelled" if cancel else "success")
    assert summary["model_calls"] == (1 if cancel else 2)
    assert "private-" not in caplog.text


async def test_generator_tool_failure_is_measured_after_iteration(caplog, service_logs):
    caplog.set_level(logging.DEBUG, logger="agent_service")
    in_progress = []

    async def lookup():
        """部分返回后失败。"""
        yield "private-partial"
        in_progress.extend(service_logs("tool.finished"))
        raise ValueError("private-error")

    result = await build(LookupModel(), tools=(lookup,)).arun("工具")
    assert result.content.value == "recovered"
    [tool] = service_logs("tool.finished")
    assert not in_progress
    assert tool["outcome"] == "error"
    assert service_logs("run.finished")[0]["tool_errors"] == 1
    assert "private-" not in caplog.text


async def test_later_round_failure_does_not_count_prior_tool_time(caplog, service_logs):
    caplog.set_level(logging.DEBUG, logger="agent_service")

    async def lookup() -> str:
        """完成查询。"""
        return "ok"

    class Broken(LookupModel):
        async def ainvoke(self, **kwargs):
            if any(row.role == "tool" for row in kwargs["messages"]):
                raise ValueError("private-second-round")
            return await super().ainvoke(**kwargs)

    with pytest.raises(RunError):
        await build(Broken(), tools=(lookup,)).arun("工具")
    first, second = service_logs("model.finished")
    assert first["outcome"] == "success" and second["outcome"] == "error"
    assert second["duration_ms"] is None
    assert "private-" not in caplog.text


@pytest.mark.parametrize("limit", [0, -1, True, 0.5])
def test_bad_limit_rejected_at_assembly(limit):
    with pytest.raises(ValueError, match="tool_call_limit"):
        build(tool_call_limit=limit)


def write_skill(root: Path, name: str):
    directory = root / name
    directory.mkdir()
    (directory / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: 只读说明\n---\n\n按约定处理输入。",
        encoding="utf-8",
    )


@pytest.mark.parametrize("requested", ["allowed", "unknown-private"])
async def test_skill_read_counts_one_tool_and_only_names_bound_skills(
    requested, tmp_path, monkeypatch, caplog, service_logs
):
    from app import skills

    monkeypatch.setattr(skills, "ROOT", tmp_path)
    write_skill(tmp_path, "allowed")
    caplog.set_level(logging.DEBUG, logger="agent_service")

    class Reader(ProbeModel):
        async def ainvoke(self, **kwargs):
            if any(row.role == "tool" for row in kwargs["messages"]):
                return ModelResponse(role="assistant", content='{"value":"ok"}')
            return ModelResponse(
                role="assistant",
                tool_calls=[
                    {
                        "id": "read",
                        "type": "function",
                        "function": {
                            "name": "get_skill_instructions",
                            "arguments": json.dumps({"skill_name": requested}),
                        },
                    }
                ],
            )

    await build(Reader(), skill_names=("allowed",)).arun("read")
    [tool] = service_logs("tool.finished")
    [summary] = service_logs("run.finished")
    assert summary["tool_calls"] == 1 and summary["model_calls"] == 2
    assert tool.get("skill_name") == ("allowed" if requested == "allowed" else None)
    assert summary["tool_errors"] == int(requested != "allowed")
    assert "unknown-private" not in json.dumps(tool)


def test_skill_list_is_explicit_and_instruction_only(tmp_path, monkeypatch):
    from app import skills

    monkeypatch.setattr(skills, "ROOT", tmp_path)
    write_skill(tmp_path, "allowed")
    write_skill(tmp_path, "hidden")
    agent = build(skill_names=("allowed",))
    loaded = agent.skills
    assert loaded.get_skill_names() == ["allowed"]
    hint = loaded.get_system_prompt_snippet()
    assert "allowed" in hint and "hidden" not in hint and "按约定" not in hint
    assert [tool.name for tool in loaded.get_tools()] == ["get_skill_instructions"]
    read = loaded.get_tools()[0].entrypoint
    assert "按约定" in json.loads(read("allowed"))["instructions"]
    assert "error" in json.loads(read("hidden"))
    for names in (
        ("allowed", "allowed"),
        ("../allowed",),
        ("missing",),
        (".",),
        ("a/b",),
    ):
        with pytest.raises(ValueError):
            load_skills(names)
    (tmp_path / "allowed/scripts").mkdir()
    with pytest.raises(ValueError, match="SKILL.md"):
        load_skills(("allowed",))
