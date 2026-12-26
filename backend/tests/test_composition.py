"""真实 Agno 装配，所有模型和输入都在测试进程中离线构造。"""

import asyncio
import json
import logging
from dataclasses import replace

import pytest
from agno.agent import Agent
from agno.metrics import MessageMetrics
from agno.models.response import ModelResponse
from agno.run.workflow import (
    StepCompletedEvent,
    StepErrorEvent,
    StepStartedEvent,
    WorkflowCompletedEvent,
)
from agno.team import Team
from agno.team.mode import TeamMode
from agno.workflow import (
    Condition,
    Loop,
    OnError,
    Parallel,
    Router,
    Step,
    StepInput,
    StepOutput,
    Steps,
    Workflow,
    pause,
)
from probe import (
    GROUP,
    ProbeModel,
    ProbeRequest,
    ProbeResult,
    agui,
    connect,
    events,
    finish,
    make_group,
    probe_spec,
    workflow,
)
from pydantic import Field

from app import registry
from app.agents.factory import build_structured_agent
from app.application import create_app
from app.core.config import StartupError
from app.workflows import ValidatedWorkflow, WorkflowSpec


@pytest.mark.parametrize(
    ("spec", "kind", "key"), [(probe_spec(), Agent, "probe"), (GROUP, Team, "group")]
)
async def test_agui_isolates_simultaneous_runs(
    settings, monkeypatch, spec, kind, key, service_logs
):
    instances = []
    original = kind.arun

    def track(instance, *args, **kwargs):
        instances.append(instance)
        return original(instance, *args, **kwargs)

    monkeypatch.setattr(kind, "arun", track)
    async with connect(settings, monkeypatch, spec) as client:

        async def submit(text):
            body = agui(text, run_id=text, thread_id=text)
            headers = {"X-Correlation-ID": f"req-{text}"}
            stream = events(await client.post(f"/api/{key}/agui", json=body, headers=headers))
            assert stream[-1]["type"] == "RUN_FINISHED"
            assert stream[-1]["runId"] == text
            assert json.loads("".join(item.get("delta", "") for item in stream)) == {"value": text}

        await asyncio.gather(submit("one"), submit("two"))
        assert len(instances) == 2 and instances[0] is not instances[1]
        for event in ("run.started", "run.finished", "http.request.completed"):
            assert sorted(row["correlation_id"] for row in service_logs(event)) == [
                "req-one",
                "req-two",
            ]
        for row in service_logs("run.finished"):
            assert row["entry_id"] == key and row["outcome"] == "success"
            assert row["input_tokens"] is None and row["output_tokens"] is None


async def test_team_only_and_no_member_route(settings, monkeypatch):
    async with connect(settings, monkeypatch, GROUP) as client:
        assert (await client.get("/agents")).json() == []
        assert (await client.get("/workflows")).json() == []
        assert [x["id"] for x in (await client.get("/teams")).json()] == ["group"]
        assert (await client.get("/api/v1/catalog")).json() == [
            {
                "id": "group",
                "kind": "team",
                "name": "协作探针",
                "description": "验证团队",
                "json_path": "/api/group",
                "stream_path": "/api/group/agui",
                "protocol": "agui",
            }
        ]
        form = {"message": "协作", "stream": "false"}
        assert (await client.post("/agents/internal/runs", data=form)).status_code == 404
        assert (await client.post("/api/group", json={"text": ""})).status_code == 422
        expected = {"value": "协作"}
        assert (await client.post("/api/group", json={"text": "协作"})).json() == expected
        native = await client.post("/teams/group/runs", data=form)
        assert native.json()["content"] == expected
        assert not native.json().get("messages") and not native.json().get("member_responses")
        chunks = events(await client.post("/teams/group/runs", data={**form, "stream": "true"}))
        assert chunks[-1]["event"] == "TeamRunCompleted"
        assert chunks[-1]["content"] == expected
        stream = events(await client.post("/api/group/agui", json=agui("协作")))
        assert [stream[0]["type"], stream[-1]["type"]] == [
            "RUN_STARTED",
            "RUN_FINISHED",
        ]
        assert json.loads("".join(item.get("delta", "") for item in stream)) == expected


async def test_team_bad_result_never_succeeds(settings, monkeypatch):
    async def invalid(*args, **kwargs):
        return ModelResponse(role="assistant", content='{"unexpected":"private-output"}')

    async def broken(*args, **kwargs):
        yield await invalid()

    monkeypatch.setattr(ProbeModel, "ainvoke", invalid)
    monkeypatch.setattr(ProbeModel, "ainvoke_stream", broken)
    async with connect(settings, monkeypatch, GROUP) as client:
        reply = await client.post("/api/group", json={"text": "协作"})
        assert reply.status_code == 502
        assert "private-output" not in reply.text
        native = events(await client.post("/teams/group/runs", data={"message": "正文"}))
        assert native[-1]["event"] == "TeamRunError"
        assert "private-output" not in json.dumps(native)
        stream = events(await client.post("/api/group/agui", json=agui("正文")))
        assert stream[-1]["type"] == "RUN_ERROR"
        assert not any(e["type"] == "RUN_FINISHED" for e in stream)


def test_combined_registry_rejects_ambiguous_names_and_routes(settings, monkeypatch):
    for entry in (
        probe_spec("group"),
        replace(probe_spec(), json_path="/api/group/agui"),
    ):
        monkeypatch.setattr(registry, "ENTRIES", (GROUP, entry))
        with pytest.raises(ValueError, match="重复"):
            create_app(settings)


@pytest.mark.parametrize("kind,key", [("agent", "probe"), ("team", "group"), ("workflow", "pipe")])
async def test_rejects_invalid_text_before_running(
    settings, monkeypatch, service_logs, caplog, kind, key
):
    entries = (probe_spec(), GROUP, workflow(Step(name="prepare", executor=finish)))
    async with connect(settings, monkeypatch, *entries) as client:
        for text in (" \u3000\t", "private-input" + "界" * 6000):
            payload = {"text": text}
            replies = [
                await client.post(f"/api/{key}", json=payload),
                (
                    await client.post(f"/api/{key}/events", json=payload)
                    if kind == "workflow"
                    else await client.post(f"/api/{key}/agui", json=agui(text))
                ),
            ]
            for mode in ("false", "true"):
                replies.append(
                    await client.post(
                        f"/{kind}s/{key}/runs", data={"message": text, "stream": mode}
                    )
                )
            for reply in replies:
                assert reply.status_code == 422
                assert reply.headers["X-Error-Code"] == "INPUT_VALIDATION_FAILED"
                assert "text/event-stream" not in reply.headers["content-type"]
    assert not service_logs("run.started")
    assert len(service_logs("http.request.rejected")) == 8
    assert "private-input" not in caplog.text


async def test_described_text_keeps_public_limits(settings, monkeypatch, service_logs):
    class Described(ProbeRequest):
        text: str = Field(description="用户输入正文")

    entries = [
        replace(entry, request=Described) for entry in (probe_spec(), GROUP, workflow(finish))
    ]
    async with connect(settings, monkeypatch, *entries) as client:
        for path in ("/api/probe", "/api/group", "/api/pipe", "/api/pipe/events"):
            for text in (" \u3000", "𠮷" * 6001):
                reply = await client.post(path, json={"text": text})
                assert reply.status_code == 422
                assert reply.headers["X-Error-Code"] == "INPUT_VALIDATION_FAILED"
        assert not service_logs("run.started")
        text = "𠮷" * 6000
        reply = await client.post("/api/probe", json={"text": f" {text} "})
        assert reply.json() == {"value": text}
        schema = Described.model_json_schema()["properties"]["text"]
        assert (schema["description"], schema["minLength"], schema["maxLength"]) == (
            "用户输入正文",
            1,
            6000,
        )


@pytest.mark.parametrize("entry,key", [(probe_spec(), "probe"), (GROUP, "group")])
async def test_agui_rejects_blank_ids_before_execution(
    settings, monkeypatch, service_logs, entry, key
):
    async with connect(settings, monkeypatch, entry) as client:
        for field in ("runId", "threadId"):
            for value in ("", " \t\u3000"):
                reply = await client.post(f"/api/{key}/agui", json={**agui("ok"), field: value})
                assert reply.status_code == 422
                assert reply.headers["X-Error-Code"] == "INPUT_VALIDATION_FAILED"
        assert not service_logs("run.started")
        frames = events(await client.post(f"/api/{key}/agui", json=agui("ok")))
        for frame in (frames[0], frames[-1]):
            assert (frame["runId"], frame["threadId"]) == ("run", "thread")


async def test_agui_requires_user_text_and_validates_joined_parts(
    settings, monkeypatch, service_logs
):
    path = "/api/probe/agui"
    async with connect(settings, monkeypatch, probe_spec()) as client:
        for messages in (
            [],
            [{"role": "assistant", "id": "prev", "content": "不能替代用户输入"}],
            agui([{"type": "text", "text": "a" * 6000}, {"type": "text", "text": "b"}])["messages"],
            [*agui("合规历史")["messages"], {"id": "next", "role": "user", "content": " "}],
        ):
            reply = await client.post(path, json={**agui(""), "messages": messages})
            assert reply.status_code == 422
            assert reply.headers["X-Error-Code"] == "INPUT_VALIDATION_FAILED"
        assert not service_logs("run.started")
        blocks = [{"type": "text", "text": " 第一"}, {"type": "text", "text": " 部分 "}]
        stream = events(await client.post(path, json=agui(blocks)))
        assert stream[-1]["type"] == "RUN_FINISHED"
        assert json.loads("".join(e.get("delta", "") for e in stream)) == {"value": "第一 部分"}


async def test_text_limit_counts_unicode_code_points(settings, monkeypatch):
    text = "𠮷" * 6000
    async with connect(settings, monkeypatch, probe_spec()) as client:
        reply = await client.post("/api/probe", json={"text": f" {text}\u3000"})
        assert reply.json() == {"value": text}
        stream = events(await client.post("/api/probe/agui", json=agui(f" {text}\u3000")))
        assert stream[-1]["type"] == "RUN_FINISHED"
        assert json.loads("".join(e.get("delta", "") for e in stream)) == reply.json()
        native = await client.post("/agents/probe/runs", data={"message": text, "stream": "false"})
        assert native.json()["content"] == reply.json()


def test_unsupported_workflow_options_stop_publication(settings, monkeypatch):
    @pause(requires_confirmation=True)
    def approval(step_input: StepInput) -> StepOutput:
        return finish(step_input)

    confirm = Step(executor=finish, requires_confirmation=True)
    ask = Step(executor=finish, requires_user_input=True)
    for node in (
        confirm,
        ask,
        approval,
        Step(executor=finish, on_error=OnError.pause),
        Step(executor=finish, on_error="fail"),
        Steps(name="group", steps=[Loop(steps=[Parallel(confirm)])]),
        Condition(evaluator=True, steps=[ask]),
        Condition(evaluator=False, steps=[finish], else_steps=[confirm]),
        Router(choices=[ask], selector=lambda _: [ask]),
        Router(choices=[finish], requires_user_input=True),
        Loop(steps=[finish], requires_confirmation=True),
    ):
        monkeypatch.setattr(registry, "ENTRIES", (workflow(node),))
        with pytest.raises(StartupError) as error:
            create_app(settings)
        assert error.value.code == "ENTRY_WORKFLOW_UNSUPPORTED"


@pytest.mark.parametrize(
    ("kind", "key"), [("agents", "probe"), ("teams", "group"), ("workflows", "pipe")]
)
async def test_public_protocols_share_serialization_aliases(
    settings, monkeypatch, service_logs, kind, key
):
    class Named(ProbeResult):
        value: str = Field(serialization_alias="displayName")
        note: str | None = None

    def team(settings, *, streaming=False):
        return make_group(settings, streaming=streaming, schema=Named)

    def complete(step_input: StepInput) -> StepOutput:
        return StepOutput(content=Named(value=str(step_input.input)))

    def flow(settings):
        return ValidatedWorkflow(
            id="pipe",
            name="流程",
            output_schema=Named,
            steps=[Step(name="finish", executor=complete)],
        )

    entry = {
        "agents": probe_spec(schema=Named),
        "teams": replace(GROUP, factory=team),
        "workflows": WorkflowSpec(flow, ProbeRequest, "流程"),
    }[kind]
    expected = {"displayName": "合成输入", "note": None}
    body = {"text": "合成输入"}
    async with connect(settings, monkeypatch, entry) as client:
        [item] = (await client.get("/api/v1/catalog")).json()
        assert (await client.post(item["json_path"], json=body)).json() == expected
        data = body if kind == "workflows" else agui("合成输入")
        stream = events(await client.post(item["stream_path"], json=data))
        assert stream[-1]["type"] == "RUN_FINISHED"
        assert json.loads("".join(e.get("delta", "") for e in stream)) == expected
        url = f"/{kind}/{key}/runs"
        form = {"message": "合成输入", "stream": "false"}
        assert (await client.post(url, data=form)).json()["content"] == expected
        chunks = events(await client.post(url, data={**form, "stream": "true"}))
        assert chunks[-1]["content"] == expected
        assert all(e["content"] == expected for e in chunks if e["event"].endswith("RunContent"))
    assert [row["outcome"] for row in service_logs("run.finished")] == ["success"] * 4


async def test_workflow_native_json_and_steps(settings, monkeypatch, service_logs, caplog):
    caplog.set_level(logging.DEBUG, logger="agent_service")
    entry = workflow(
        Condition(
            evaluator=False,
            steps=[Step(name="skipped", executor=finish)],
            else_steps=[Step(name="prepare", executor=finish)],
        )
    )
    async with connect(settings, monkeypatch, entry) as client:
        assert (await client.get("/agents")).json() == []
        assert (await client.get("/teams")).json() == []
        assert [x["id"] for x in (await client.get("/workflows")).json()] == ["pipe"]
        assert (await client.get("/api/v1/catalog")).json() == [
            {
                "id": "pipe",
                "kind": "workflow",
                "name": "流程探针",
                "description": "验证工作流",
                "json_path": "/api/pipe",
                "stream_path": "/api/pipe/events",
                "protocol": "events",
            }
        ]
        paths = (await client.get("/openapi.json")).json()["paths"]
        response = paths["/api/pipe/events"]["post"]["responses"]["200"]
        assert set(response["content"]) == {"text/event-stream"}
        for path in ("/api/pipe", "/api/pipe/events"):
            assert (await client.post(path, json={"text": ""})).status_code == 422
        assert (await client.post("/api/pipe/agui", json=agui("内容"))).status_code == 404
        expected = {"value": "内容"}
        assert (await client.post("/api/pipe", json={"text": "内容"})).json() == expected
        url = "/workflows/pipe/runs"
        native = await client.post(url, data={"message": "内容", "stream": "false"})
        assert native.json()["content"] == expected
        chunks = events(await client.post(url, data={"message": "内容", "stream": "true"}))
        assert chunks[-1]["event"] == "WorkflowCompleted"
        assert chunks[-1]["content"] == expected
        data = events(await client.post("/api/pipe/events", json={"text": "内容"}))
        assert [item["type"] for item in data] == [
            "RUN_STARTED",
            "STEP_STARTED",
            "STEP_FINISHED",
            "TEXT_MESSAGE_CONTENT",
            "RUN_FINISHED",
        ]
        assert data[1]["stepName"] == data[2]["stepName"] == "prepare"
        assert json.loads(data[3]["delta"]) == expected
    details = service_logs("workflow.step.finished")
    assert [row["step_name"] for row in details] == ["prepare"] * 4
    assert all(row["outcome"] == "success" for row in details)
    assert all(row["duration_ms"] >= 0 for row in details[-2:])
    assert [row["workflow_steps"] for row in service_logs("run.finished")] == [1] * 4


async def test_step_ids_pair_parallel_and_repeated_steps(
    settings, monkeypatch, service_logs, caplog
):
    caplog.set_level(logging.DEBUG, logger="agent_service")
    release = asyncio.Event()

    async def left(step_input: StepInput) -> StepOutput:
        await release.wait()
        return finish(step_input)

    async def right(step_input: StepInput) -> StepOutput:
        release.set()
        return finish(step_input)

    entry = workflow(
        Parallel(
            Step(name="work", step_id="private-left", executor=left),
            Step(name="work", step_id="private-right", executor=right),
        ),
        Loop(
            steps=[Step(name="work", step_id="private-repeat", executor=finish)], max_iterations=2
        ),
        Step(name="done", executor=finish),
    )
    async with connect(settings, monkeypatch, entry) as client, asyncio.timeout(8):
        response = await client.post("/api/pipe/events", json={"text": "合成"})
        frames = events(response)
        assert frames[-1]["type"] == "RUN_FINISHED"
        start = [e for e in frames if e["type"] == "STEP_STARTED"]
        end = [e for e in frames if e["type"] == "STEP_FINISHED"]
        assert [e["stepName"] for e in start] == ["work"] * 4 + ["done"]
        assert [e["stepId"] for e in start] == ["s1", "s2", "s3", "s4", "s5"]
        assert sorted(e["stepId"] for e in end) == [e["stepId"] for e in start]
        assert all(set(e) == {"type", "stepName", "stepId"} for e in start + end)
        details = service_logs("workflow.step.finished")
        assert [row["step_id"] for row in details] == [e["stepId"] for e in end]
        assert "private-" not in response.text + str(details)
        assert service_logs("run.finished")[0]["workflow_steps"] == 5


async def test_workflow_filters_unsafe_step_metadata(settings, monkeypatch, service_logs, caplog):
    caplog.set_level(logging.DEBUG, logger="agent_service")
    entry = workflow(Step(name="unsafe=private", step_id="private-id", executor=finish))
    async with connect(settings, monkeypatch, entry) as client:
        response = await client.post("/api/pipe/events", json={"text": "合成"})
        frames = events(response)
        assert frames[1]["stepName"] == frames[2]["stepName"] == "未显示步骤名"
        assert frames[1]["stepId"] == frames[2]["stepId"] == "s1"
        assert "private" not in response.text + str(service_logs("workflow.step.finished"))


async def test_workflow_counts_only_executed_branch_steps(settings, monkeypatch):
    entry = workflow(
        Condition(evaluator=False, steps=[Step(name="skipped", executor=finish)]),
        Condition(evaluator=True, steps=[Step(name="chosen", executor=finish)]),
        Step(name="end", executor=finish),
    )
    async with connect(settings, monkeypatch, entry) as client:
        frames = events(await client.post("/api/pipe/events", json={"text": "合成"}))
    assert frames[-1]["type"] == "RUN_FINISHED"
    assert [e["stepName"] for e in frames if e["type"] == "STEP_FINISHED"] == ["chosen", "end"]


@pytest.mark.parametrize("delivered", [0, 1])
async def test_workflow_detects_missing_whole_step_pair(
    settings, monkeypatch, service_logs, delivered
):
    async def stream(*args, **kwargs):
        results = []
        for index, name in enumerate(("one", "two")):
            step = dict(step_id=name, step_name=name)
            results.append(StepOutput(**step, content=ProbeResult(value="private")))
            if index < delivered:
                yield StepStartedEvent(**step, step_index=index)
                yield StepCompletedEvent(**step, step_index=index, step_response=results[-1])
        yield WorkflowCompletedEvent(content=ProbeResult(value="private"), step_results=results)

    monkeypatch.setattr(Workflow, "arun", stream)
    async with connect(settings, monkeypatch, workflow(finish)) as client:
        reply = await client.post("/api/pipe/events", json={"text": "合成"})
    assert events(reply)[-1]["type"] == "RUN_ERROR"
    assert "private" not in reply.text
    [record] = service_logs("run.finished")
    assert (record["outcome"], record["error_code"]) == ("error", "STREAM_INCOMPLETE")


async def test_explicit_step_error_keeps_instance_id(settings, monkeypatch, service_logs, caplog):
    caplog.set_level(logging.DEBUG, logger="agent_service")

    async def stream(*args, **kwargs):
        step = dict(step_id="private-id", step_name="same", step_index=0)
        yield StepStartedEvent(**step)
        yield StepErrorEvent(**step, error="private-error")

    monkeypatch.setattr(Workflow, "arun", stream)
    async with connect(settings, monkeypatch, workflow(finish)) as client:
        response = await client.post("/api/pipe/events", json={"text": "合成"})
    frames = events(response)
    assert [frame["type"] for frame in frames] == ["RUN_STARTED", "STEP_STARTED", "RUN_ERROR"]
    [record] = service_logs("workflow.step.finished")
    assert record["step_id"] == frames[1]["stepId"] == "s1"
    assert record["outcome"] == "error"
    assert "private-" not in response.text + caplog.text


@pytest.mark.parametrize("broken", ["missing", "duplicate", "mismatch", "renamed"])
async def test_invalid_step_pairs_never_report_success(settings, monkeypatch, service_logs, broken):
    async def stream(*args, **kwargs):
        yield StepStartedEvent(step_id="first", step_name="same", step_index=0)
        if broken == "duplicate":
            yield StepStartedEvent(step_id="first", step_name="same", step_index=0)
        if broken != "missing":
            yield StepCompletedEvent(
                step_id="other" if broken == "mismatch" else "first",
                step_name="other" if broken == "renamed" else "same",
                step_index=0,
            )
        yield WorkflowCompletedEvent(content=ProbeResult(value="private-result"))

    monkeypatch.setattr(Workflow, "arun", stream)
    async with connect(settings, monkeypatch, workflow(finish)) as client:
        response = await client.post("/api/pipe/events", json={"text": "合成"})
        assert events(response)[-1]["code"] == "STREAM_INTERRUPTED"
        assert "RUN_FINISHED" not in response.text and "private-result" not in response.text
        assert service_logs("run.finished")[0]["outcome"] == "error"


@pytest.mark.parametrize("succeeds", [True, False])
async def test_invalid_workflow_result_is_not_published(
    settings, monkeypatch, succeeds, service_logs
):
    def broken(step_input: StepInput) -> StepOutput:
        return StepOutput(content={"wrong": "private-output"}, success=succeeds)

    entry = workflow(Step(name="transform", executor=broken))
    async with connect(settings, monkeypatch, entry) as client:
        result = await client.post("/api/pipe", json={"text": "输入"})
        assert result.status_code == 502
        assert "private-output" not in result.text
        stream = events(await client.post("/api/pipe/events", json={"text": "输入"}))
        assert stream[-1]["type"] == "RUN_ERROR"
        assert not any(e["type"] == "RUN_FINISHED" for e in stream)
        native = events(
            await client.post("/workflows/pipe/runs", data={"message": "输入", "stream": "true"})
        )
        assert native[-1]["event"] == "WorkflowError"
        assert "private-output" not in json.dumps([stream, native])
    summaries = service_logs("run.finished")
    assert [r["protocol"] for r in summaries] == ["json", "events", "native"]
    expected = "OUTPUT_VALIDATION_FAILED" if succeeds else "WORKFLOW_STEP_FAILED"
    assert [(r["outcome"], r["error_code"]) for r in summaries] == [("error", expected)] * 3
    assert [(r["workflow_steps"], r["step_errors"]) for r in summaries] == [
        (1, int(not succeeds))
    ] * 3


@pytest.mark.parametrize("protocol", ["json", "native", "native-stream", "agui"])
async def test_local_tool_effects_match_across_protocols(
    settings, monkeypatch, service_logs, protocol
):
    verified = []
    writes = []

    def verify(value: str) -> str:
        """校验当前值。"""
        verified.append(value)
        return "ok"

    def record(value: str) -> str:
        """在内存中保留写入值和写入前的校验状态。"""
        writes.append((value, value in verified))
        return "ok"

    class ToolModel(ProbeModel):
        def invoke(self, messages, **kwargs):
            step = sum(m.role == "tool" for m in messages)
            if step >= 2:
                # 模型始终声称成功。实际效果必须独立核对。
                return ModelResponse(role="assistant", content='{"value":"done"}')
            value = next(m.get_content_string() for m in messages if m.role == "user")
            call = {
                "id": f"call-{step}",
                "type": "function",
                "function": {
                    "name": ("verify", "record")[step],
                    "arguments": json.dumps({"value": value}),
                },
            }
            # 首轮只有工具请求，下一轮另带一段不能进入最终结果的说明。
            return ModelResponse(
                role="assistant", content="intermediate" if step else None, tool_calls=[call]
            )

    def factory(model, *, streaming=False):
        return build_structured_agent(
            model,
            agent_id="probe",
            name="工具探针",
            instructions="先校验，再记录。",
            output_schema=ProbeResult,
            tools=(verify, record),
            tool_call_limit=2,
            streaming=streaming,
        )

    entry = replace(probe_spec(), factory=factory, local_type=ToolModel)
    text = "current-value"
    async with connect(settings, monkeypatch, entry) as client:
        if protocol == "json":
            result = (await client.post("/api/probe", json={"text": text})).json()
        elif protocol == "agui":
            stream = events(await client.post("/api/probe/agui", json=agui(text)))
            assert stream[-1]["type"] == "RUN_FINISHED"
            assert "intermediate" not in json.dumps(stream)
            result = json.loads("".join(e.get("delta", "") for e in stream))
        else:
            form = {"message": text, "stream": "true" if protocol == "native-stream" else "false"}
            reply = await client.post("/agents/probe/runs", data=form)
            assert "intermediate" not in reply.text
            result = (events(reply)[-1] if protocol == "native-stream" else reply.json())["content"]

    assert result == {"value": "done"}
    assert verified == [text]
    assert writes == [(text, True)]
    [run] = service_logs("run.finished")
    assert run["model_calls"] == 3
    assert (run["outcome"], run["tool_calls"], run["tool_errors"]) == ("success", 2, 0)


async def test_hybrid_delegates_to_two_members_then_runs_code(
    settings, monkeypatch, service_logs, caplog
):
    caplog.set_level(logging.DEBUG, logger="agent_service")
    calls = []

    class Worker(ProbeModel):
        async def ainvoke(self, **kwargs):
            calls.append(self.id)
            return ModelResponse(
                role="assistant",
                content="private-member",
                response_usage=MessageMetrics(input_tokens=3, output_tokens=1, total_tokens=4),
            )

    class Dispatcher(ProbeModel):
        async def ainvoke(self, **kwargs):
            if any(msg.role == "tool" for msg in kwargs["messages"]):
                calls.append("join")
                return ModelResponse(
                    role="assistant",
                    content="private-intermediate",
                    response_usage=MessageMetrics(input_tokens=7, output_tokens=3, total_tokens=10),
                )
            calls.append("dispatch")
            return ModelResponse(
                role="assistant",
                response_usage=MessageMetrics(input_tokens=5, output_tokens=2, total_tokens=7),
                tool_calls=[
                    {
                        "id": "r1",
                        "type": "function",
                        "function": {
                            "name": "delegate_task_to_members",
                            "arguments": '{"task":"ok"}',
                        },
                    }
                ],
            )

    def merge(step_input: StepInput) -> StepOutput:
        assert step_input.previous_step_content == "private-intermediate"
        calls.append("finish")
        return StepOutput(content=ProbeResult(value="done"))

    group = Team(
        id="inside",
        name="inside",
        members=[
            Agent(id=key, name=key, model=Worker(id=key), telemetry=False)
            for key in ("worker_a", "worker_b")
        ],
        mode=TeamMode.broadcast,
        model=Dispatcher(),
        tool_call_limit=2,
        telemetry=False,
    )
    entry = workflow(Step(name="group", team=group), Step(name="merge", executor=merge))
    async with connect(settings, monkeypatch, entry) as client:
        assert (await client.get("/teams")).json() == []
        assert (await client.get("/agents")).json() == []
        result = await client.post("/api/pipe", json={"text": "合并"})
        assert result.json() == {"value": "done"}
        assert calls[0] == "dispatch"
        assert sorted(calls[1:3]) == ["worker_a", "worker_b"]
        assert calls[3:] == ["join", "finish"]
        native = await client.post(
            "/workflows/pipe/runs", data={"message": "合并", "stream": "false"}
        )
        assert native.json()["content"] == {"value": "done"}
        assert "private-intermediate" not in native.text
        assert "private-member" not in native.text
        assert not native.json().get("step_executor_runs")
        runs = service_logs("run.finished")
        assert [r["protocol"] for r in runs] == ["json", "native"]
        # 两次调度共 12/5，两个成员各 3/1。步骤和父级汇总不能重复相加。
        assert [(r["input_tokens"], r["output_tokens"]) for r in runs] == [
            (18, 7),
            (18, 7),
        ]
        assert [(r["model_calls"], r["workflow_steps"]) for r in runs] == [(4, 2)] * 2
        assert all(r["tool_calls"] > 0 and r["tool_errors"] == 0 for r in runs)
        details = service_logs("model.finished")
        for run in runs:
            ids = [row["component_id"] for row in details if row["run_id"] == run["run_id"]]
            assert sorted(ids) == ["inside", "inside", "worker_a", "worker_b"]
        assert "private-" not in json.dumps(details)


async def test_combined_catalog_and_nested_structured_stream(settings, monkeypatch, service_logs):
    async def metered(model, **kwargs):
        response = model.invoke(**kwargs)
        response.response_usage = MessageMetrics(input_tokens=4, output_tokens=1, total_tokens=5)
        return response

    async def metered_stream(model, **kwargs):
        yield await metered(model, **kwargs)

    monkeypatch.setattr(ProbeModel, "ainvoke", metered)
    monkeypatch.setattr(ProbeModel, "ainvoke_stream", metered_stream)
    entry = workflow(
        Step(name="first", agent=probe_spec("inner").factory(ProbeModel())),
        Step(name="second", team=make_group(settings)),
        Step(name="last", executor=finish),
    )
    async with connect(settings, monkeypatch, probe_spec(), GROUP, entry) as client:
        rows = (await client.get("/api/v1/catalog")).json()
        assert [row["kind"] for row in rows] == ["agent", "team", "workflow"]
        stream = events(await client.post("/api/pipe/events", json={"text": "abc"}))
        assert [e["stepName"] for e in stream if e["type"] == "STEP_FINISHED"] == [
            "first",
            "second",
            "last",
        ]
        assert stream[-1]["type"] == "RUN_FINISHED"
        assert [json.loads(e["delta"]) for e in stream if "delta" in e] == [{"value": "abc"}]
        [start] = service_logs("run.started")
        [summary] = service_logs("run.finished")
        assert start["run_id"] == summary["run_id"]
        assert (summary["entry_kind"], summary["entry_id"]) == ("workflow", "pipe")
        assert (summary["protocol"], summary["outcome"]) == ("events", "success")
        # 只累计第一步的 Agent 和第二步的 Team，最后一步纯函数不产生用量。
        assert (summary["input_tokens"], summary["output_tokens"]) == (8, 2)
        assert (summary["model_calls"], summary["workflow_steps"], summary["step_errors"]) == (
            2,
            3,
            0,
        )


@pytest.mark.parametrize("kind,key", [("agent", "probe"), ("team", "group"), ("workflow", "pipe")])
async def test_run_summary_for_native_and_json(settings, monkeypatch, service_logs, kind, key):
    entries = (probe_spec(), GROUP, workflow(Step(name="prepare", executor=finish)))
    async with connect(settings, monkeypatch, *entries) as client:
        response = await client.post(f"/api/{key}", json={"text": "合成输入"})
        assert response.json() == {"value": "合成输入"}
        for stream in ("false", "true"):
            reply = await client.post(
                f"/{kind}s/{key}/runs", data={"message": "合成输入", "stream": stream}
            )
            assert reply.status_code == 200
            if stream == "false":
                assert reply.json()["run_id"] == service_logs("run.finished")[-1]["run_id"]
            else:
                assert events(reply)[-1]["run_id"] == service_logs("run.finished")[-1]["run_id"]
    runs = service_logs("run.finished")
    assert [r["protocol"] for r in runs] == ["json", "native", "native"]
    assert len({r["run_id"] for r in runs}) == 3
    assert all(r["entry_kind"] == kind and r["entry_id"] == key for r in runs)
    assert all(r["outcome"] == "success" for r in runs)
