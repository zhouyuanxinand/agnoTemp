import asyncio

import pytest
from agno.agent import Agent
from agno.metrics import MessageMetrics
from agno.models.response import ModelResponse
from agno.workflow import Step
from probe import ProbeModel, ProbeResult, agui, connect, events, tool_team, workflow

from app.agents.factory import build_structured_agent
from app.harness.budget import Budget, BudgetExceeded, BudgetMiddleware, RunLimits
from app.harness.execution import RunError, active_run


@pytest.mark.parametrize(
    "options",
    [
        {"tools": True},
        {"concurrency": 0},
        {"tokens": 10},
        {"per_turn": 1},
        {"tokens": 10, "per_turn": 11},
        {"tokens": 10, "per_turn": -1},
    ],
)
def test_limits_are_explicit(options):
    with pytest.raises(ValueError):
        RunLimits(**options)


@pytest.mark.parametrize("protocol", ["json", "agui", "workflow", "events"])
async def test_shared_across_members_and_fresh_per_request(settings, monkeypatch, protocol):
    calls = []
    workers = {}
    peak = {}
    budgets = []

    async def lookup(agent: Agent, value: str) -> str:
        """并行查询。"""
        budget = active_run.get().budget
        budgets.append(budget)
        workers[budget] = workers.get(budget, 0) + 1
        peak[budget] = max(peak.get(budget, 0), workers[budget])
        try:
            await asyncio.sleep(0.01)
            return "ok"
        finally:
            workers[budget] -= 1

    spec = tool_team(lookup, calls)
    if protocol in ("workflow", "events"):
        spec = workflow(Step(name="team", team=spec.factory(settings), max_retries=0))
    path = {
        "json": "/api/group",
        "agui": "/api/group/agui",
        "workflow": "/api/pipe",
        "events": "/api/pipe/events",
    }[protocol]
    async with connect(settings, monkeypatch, spec) as client:

        async def request(i):
            body = agui("go", run_id=f"r{i}") if protocol == "agui" else {"text": "go"}
            res = await client.post(path, json=body)
            if protocol in ("agui", "events"):
                assert events(res)[-1]["type"] == "RUN_FINISHED"
            else:
                assert res.json() == {"value": "finished"}

        with RunLimits(tools=3, concurrency=1, tokens=24, per_turn=3).activate():
            await asyncio.wait_for(asyncio.gather(request(1), request(2)), timeout=10)
    assert len(budgets) == 4
    assert sorted(peak.values()) == [1, 1]
    assert all(b.calls == 3 and b.remaining == 0 and not b.slots.locked() for b in budgets)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("reason", ["tools", "tokens"])
async def test_team_exhaustion_blocks_success(settings, monkeypatch, service_logs, stream, reason):
    calls, actions = [], []

    async def lookup(value: str) -> str:
        """记录实际执行次数。"""
        actions.append(value)
        return "ok"

    spec = tool_team(lookup, calls)
    limits = RunLimits(tools=2) if reason == "tools" else RunLimits(tokens=6, per_turn=3)
    with limits.activate():
        async with connect(settings, monkeypatch, spec) as client:
            if stream:
                result = events(await client.post("/api/group/agui", json=agui("go")))
                assert result[-1]["type"] == "RUN_ERROR"
                assert not any(e["type"] == "RUN_FINISHED" for e in result)
            else:
                res = await client.post("/api/group", json={"text": "go"})
                assert res.status_code == 502
    assert len(actions) <= 1
    if reason == "tokens":
        assert len(calls) <= 2
    [row] = service_logs("run.finished")
    assert row["model_calls"] == len(calls)
    assert row["error_code"] == (
        "TOKEN_BUDGET_EXCEEDED" if reason == "tokens" else "TOOL_BUDGET_EXCEEDED"
    )


@pytest.mark.parametrize("used,expected", [(None, 6), (3, 7), (0, 10), (5, 5), (12, -2)])
async def test_charge_actual_or_keep_reservation(used, expected, service_logs):
    reserved = []

    class Meter(ProbeModel):
        def invoke(self, messages, **kwargs):
            reserved.append(active_run.get().budget)
            assert reserved[0].remaining == 6
            usage = (
                None
                if used is None
                else MessageMetrics(
                    input_tokens=used,
                    output_tokens=0,
                    provider_metrics={"input_reports": 1, "output_reports": 1},
                )
            )
            return ModelResponse(role="assistant", content='{"value":"ok"}', response_usage=usage)

    agent = build_structured_agent(
        Meter(), agent_id="budget", name="额度", instructions="执行", output_schema=ProbeResult
    )
    with RunLimits(tokens=10, per_turn=4).activate():
        if expected < 0:
            with pytest.raises(RunError):
                await agent.arun("go")
        else:
            assert (await agent.arun("go")).content.value == "ok"
    assert reserved[0].remaining == expected
    [row] = service_logs("run.finished")
    assert row["model_calls"] == 1
    if used:
        assert row["input_tokens"] == used


async def test_partial_usage_no_refund_and_nested_tool_fails_closed():
    budget = Budget(RunLimits(concurrency=1, tokens=20, per_turn=6))
    budget.reserve_turn()
    budget.settle(None, 2)
    assert budget.remaining == 14
    budget.reserve_turn()
    budget.settle(7, None)
    assert budget.remaining == 7
    with pytest.raises(BudgetExceeded, match="NESTED_TOOL_LIMIT"):
        async with budget.slot("outer"), budget.slot("inner"):
            pytest.fail("不应执行嵌套工具")
    assert not budget.slots.locked()


async def test_cancel_waiter_and_holder_release_slots():
    budget = Budget(RunLimits(concurrency=1))
    gate = asyncio.Event()

    async def block():
        async with budget.slot("lookup"):
            gate.set()
            await asyncio.Event().wait()

    holder = asyncio.create_task(block())
    await gate.wait()
    waiter = asyncio.create_task(block())
    await asyncio.sleep(0)
    for task in (waiter, holder):
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    async with asyncio.timeout(1), budget.slot("lookup"):
        assert budget.slots.locked()
    assert not budget.slots.locked()


async def test_concurrent_token_reservations_do_not_overbook():
    budget = Budget(RunLimits(tokens=10, per_turn=6))

    async def run():
        budget.reserve_turn()
        await asyncio.sleep(0)
        budget.settle(3, 1)

    results = await asyncio.gather(run(), run(), return_exceptions=True)
    assert sum(isinstance(x, BudgetExceeded) for x in results) == 1
    assert budget.remaining == 6


async def test_middleware_counts_async_generator_lifetime(settings, monkeypatch):
    import httpx

    from app import registry
    from app.application import create_app

    active = 0
    peak = 0
    count = 0

    async def lookup(value: str):
        """分段查询。"""
        nonlocal active, peak, count
        active += 1
        count += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.01)
            yield "ok"
        finally:
            active -= 1

    monkeypatch.setattr(registry, "ENTRIES", (tool_team(lookup, []),))
    app = create_app(settings)
    app.add_middleware(BudgetMiddleware, limits=RunLimits(concurrency=1, tools=3))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        res = await asyncio.wait_for(client.post("/api/group/agui", json=agui("go")), timeout=5)
    assert events(res)[-1]["type"] == "RUN_FINISHED"
    assert (count, peak, active) == (2, 1, 0)
