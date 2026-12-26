import json
from dataclasses import replace
from typing import Literal

import httpx
import pytest
from agno.agent import Agent
from agno.workflow import Step
from probe import GROUP, agui, connect, events, finish, probe_spec, workflow
from pydantic import BaseModel, RootModel
from tests.integration.smoke import SAMPLES

from app import registry
from app.application import create_app
from app.core.config import StartupError
from app.core.contracts import TextRequest
from app.workflows import WorkflowSpec


@pytest.fixture
def registration(monkeypatch):
    monkeypatch.setattr(registry, "ENTRIES", (probe_spec("other"),))
    return "probe", probe_spec()


async def test_one_definition_registers_json_native_and_stream(settings, monkeypatch, registration):
    agent_id, extra = registration
    path = f"/api/{agent_id}"
    monkeypatch.setattr(registry, "ENTRIES", (*registry.ENTRIES, extra))
    app = create_app(settings)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        catalog = (await client.get("/api/v1/catalog")).json()
        assert [item["id"] for item in catalog] == ["other", agent_id]
        assert catalog[1] == {
            "id": agent_id,
            "kind": "agent",
            "name": "协议探针",
            "description": "验证调用协议",
            "json_path": path,
            "stream_path": path + "/agui",
            "protocol": "agui",
        }
        assert agent_id in {item["id"] for item in (await client.get("/agents")).json()}
        document = (await client.get("/openapi.json")).json()
        paths = document["paths"]
        catalog_api = paths["/api/v1/catalog"]["get"]["responses"]["200"]["content"]
        item = catalog_api["application/json"]["schema"]["items"]["$ref"].split("/")[-1]
        fields = document["components"]["schemas"][item]["properties"]
        assert set(fields) == set(catalog[1])
        assert fields["kind"]["enum"] == ["agent", "team", "workflow"]
        operation = paths[path]["post"]
        assert operation["description"] == "验证调用协议"
        request = operation["requestBody"]["content"]["application/json"]["schema"]
        response = operation["responses"]["200"]["content"]["application/json"]["schema"]
        assert request["$ref"].endswith("/ProbeRequest")
        assert response["$ref"].endswith("/ProbeResult")
        assert (await client.post(path, json={"text": " "})).status_code == 422
        text = "协议探针输入内容"
        expected = {"value": "协议探针输入内容"}
        assert (await client.post(path, json={"text": text})).json() == expected
        form = {"message": text, "stream": "false"}
        native = await client.post(f"/agents/{agent_id}/runs", data=form)
        assert native.status_code == 200
        assert native.json()["content"] == expected
        frames = events(await client.post(path + "/agui", json=agui(text)))
        assert frames[0]["type"] == "RUN_STARTED"
        assert frames[-1]["type"] == "RUN_FINISHED"
        assert not any(e["type"] == "RUN_ERROR" for e in frames)
        assert json.loads("".join(e.get("delta", "") for e in frames)) == expected


@pytest.mark.parametrize(
    ("spec", "path", "native_path"),
    [
        (probe_spec(), "/api/probe", "/agents/probe/runs"),
        (GROUP, "/api/group", "/teams/group/runs"),
        (workflow(Step(name="prepare", executor=finish)), "/api/pipe", "/workflows/pipe/runs"),
    ],
)
async def test_custom_json_maps_validated_fields_to_agent_input(
    settings, monkeypatch, spec, path, native_path
):
    class ChoiceRequest(TextRequest):
        part: Literal["first", "last"]

        def to_agent_input(self) -> str:
            return self.model_dump_json(include={"part", "text"})

    async with connect(settings, monkeypatch, replace(spec, request=ChoiceRequest)) as client:
        body = {"text": "  甲  乙  ", "biz_id": "unshared"}
        assert (await client.post(path, json=body)).status_code == 422
        for part in ("first", "last"):
            reply = await client.post(path, json={**body, "part": part})
            assert reply.status_code == 200
            assert json.loads(reply.json()["value"]) == {"text": "甲  乙", "part": part}
        invalid = await client.post(path, json={**body, "part": "other"})
        assert invalid.status_code == 422
        native = await client.post(native_path, data={"message": "甲", "stream": "false"})
        assert native.json()["content"] == {"value": "甲"}

        if isinstance(spec, WorkflowSpec):
            assert (await client.post(path + "/events", json=body)).status_code == 422
            frames = events(await client.post(path + "/events", json={**body, "part": "last"}))
        else:
            forwarded = {**agui("甲"), "forwardedProps": {"part": "last"}}
            assert (await client.post(path + "/agui", json=forwarded)).status_code == 422
            frames = events(await client.post(path + "/agui", json=agui("甲")))
        assert frames[-1]["type"] == "RUN_FINISHED"
        streamed = json.loads("".join(e.get("delta", "") for e in frames))
        if isinstance(spec, WorkflowSpec):
            assert json.loads(streamed["value"]) == {"text": "甲  乙", "part": "last"}
        else:
            assert streamed == {"value": "甲"}


def test_rejects_non_object_output_at_registration(settings, monkeypatch, registration):
    _, spec = registration

    def build(model, *, streaming=False):
        component = spec.factory(model, streaming=streaming)
        component.output_schema = RootModel[list[str]]
        return component

    monkeypatch.setattr(registry, "ENTRIES", (replace(spec, factory=build),))
    with pytest.raises(ValueError, match="probe.*JSON 对象"):
        create_app(settings)


def test_registration_resolves_recursive_output_schemas(settings, monkeypatch, registration):
    class Branch(BaseModel):
        child: "Branch | None" = None

    class NestedList(RootModel[list["NestedList"]]):
        pass

    _, spec = registration

    def build(model, *, streaming=False):
        component = spec.factory(model, streaming=streaming)
        component.output_schema = schema
        return component

    monkeypatch.setattr(registry, "ENTRIES", (replace(spec, factory=build),))
    schema = Branch
    assert registry.build_registry(settings)[0].component.output_schema is Branch
    schema = NestedList
    with pytest.raises(ValueError, match="probe.*JSON 对象"):
        registry.build_registry(settings)


def test_registration_rejects_unmapped_fields(settings, monkeypatch, registration):
    class UnmappedRequest(TextRequest):
        part: str

    _, spec = registration
    monkeypatch.setattr(registry, "ENTRIES", (replace(spec, request=UnmappedRequest),))
    with pytest.raises(ValueError, match="probe.*to_agent_input"):
        create_app(settings)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"factory": probe_spec("other").factory}, "重复.*other"),
        ({"json_path": "/api/other"}, "重复.*/api/other"),
        ({"agui_prefix": "/api/other"}, "重复.*/agui"),
    ],
)
def test_ambiguous_registrations_fail_at_startup(
    settings, monkeypatch, registration, changes, reason
):
    _, spec = registration
    extra = replace(spec, **changes)
    monkeypatch.setattr(registry, "ENTRIES", (*registry.ENTRIES, extra))
    with pytest.raises(ValueError, match=reason):
        create_app(settings)


@pytest.mark.parametrize(
    "changes",
    [
        {"json_path": ""},
        {"json_path": "/home"},
        {"json_path": "/home/review"},
        {"json_path": "/app/review"},
        {"agui_prefix": "/console/traces"},
        {"json_path": "/health"},
        {"json_path": "/api/v1/catalog"},
        {"json_path": "/metrics"},
        {"json_path": "/metrics/refresh"},
        {"json_path": "/traces"},
        {"json_path": "/trace_session_stats"},
        {"agui_prefix": "/traces/custom"},
        {"json_path": "/agents/other/runs"},
        {"json_path": "/workflows"},
        {"json_path": "/openapi.json"},
        {"agui_prefix": "/teams/other"},
        {"json_path": "/api/health"},
        {"json_path": "/api/../home/review"},
        {"json_path": "/business/review?source=app"},
        {"agui_prefix": "/home"},
        {"agui_prefix": "business/review"},
        {"agui_prefix": "/business/review/"},
        {"agui_prefix": "//other.example"},
    ],
)
def test_unusable_routes_are_rejected(settings, monkeypatch, registration, changes):
    _, spec = registration
    monkeypatch.setattr(registry, "ENTRIES", (replace(spec, **changes),))
    with pytest.raises(ValueError, match="Agent 路由"):
        registry.build_registry(settings)


@pytest.mark.parametrize(
    ("path", "operation", "reason"),
    [
        ("/api/items/{key}", "getOther", "重复的接口"),
        ("/api/items/latest", "getLatest", "被.*遮挡"),
        ("/api/others", "getItem", "operationId"),
        ("/console/other", "getOther", "页面路径"),
    ],
)
async def test_custom_api_conflicts_fail_before_serving(
    settings, path, operation, reason, service_logs
):
    app = create_app(settings)

    async def read_item():
        return {}

    app.add_api_route("/api/items/{item_id}", read_item, operation_id="getItem")
    app.add_api_route(path, read_item, operation_id=operation)
    with pytest.raises(StartupError, match=reason):
        async with app.router.lifespan_context(app):
            pytest.fail("存在冲突时不可启动")
    [failure] = service_logs("service.start_failed")
    assert failure["error_code"] == "ENTRY_ROUTE_CONFLICT"
    assert path not in str(failure) and not service_logs("service.ready")


async def test_fixed_route_precedence_respects_method_and_converter(settings):
    app = create_app(settings)

    async def read_item():
        return {}

    app.add_api_route("/api/items/latest", read_item, operation_id="getLatest")
    app.add_api_route("/api/items/{item_id:int}", read_item, operation_id="getItem")
    app.add_api_route("/api/items/current", read_item, operation_id="getCurrent")
    app.add_api_route("/api/items/123", read_item, methods=["POST"], operation_id="updateItem")
    async with app.router.lifespan_context(app):
        assert "/api/items/current" in app.openapi()["paths"]


def test_custom_routes_allow_distinct_prefixes(settings, monkeypatch, registration):
    _, spec = registration
    custom = replace(spec, json_path="/homework/review", agui_prefix="/business/v1.1")
    monkeypatch.setattr(registry, "ENTRIES", (custom,))
    paths = create_app(settings).openapi()["paths"]
    assert "post" in paths["/homework/review"]
    assert "post" in paths["/business/v1.1/agui"]
    custom = replace(spec, json_path="/metrics-v2", agui_prefix="/traces_view")
    monkeypatch.setattr(registry, "ENTRIES", (custom,))
    paths = create_app(settings).openapi()["paths"]
    assert "post" in paths["/metrics-v2"]
    assert "post" in paths["/traces_view/agui"]


def test_inconsistent_stream_id_is_rejected(settings, monkeypatch, registration):
    agent_id, spec = registration

    def inconsistent(model, *, streaming=False):
        if streaming:
            return probe_spec("different").factory(model, streaming=True)
        return spec.factory(model)

    extra = replace(spec, factory=inconsistent)
    monkeypatch.setattr(registry, "ENTRIES", (*registry.ENTRIES, extra))
    with pytest.raises(ValueError, match=f"{agent_id}.*流式"):
        create_app(settings)


@pytest.mark.parametrize("unguarded_stream", [False, True])
def test_registration_rejects_an_unguarded_entry(
    settings, monkeypatch, registration, unguarded_stream
):
    _, spec = registration

    def unguarded(model, *, streaming=False):
        agent = spec.factory(model, streaming=streaming)
        if streaming == unguarded_stream:
            return Agent(
                id=agent.id,
                model=model,
                output_schema=agent.output_schema,
                telemetry=False,
            )
        return agent

    monkeypatch.setattr(registry, "ENTRIES", (replace(spec, factory=unguarded),))
    with pytest.raises(ValueError, match="build_structured_agent"):
        create_app(settings)


async def test_project_catalog_matches_acceptance_ids(client):
    """使用实际注册表，不因空项目夹具而漏掉误注册的业务。"""
    public = (await client.get("/api/v1/catalog")).json()
    assert sorted(row["id"] for row in public) == sorted(SAMPLES)
    for kind in ("agent", "team", "workflow"):
        native = (await client.get(f"/{kind}s")).json()
        assert sorted(row["id"] for row in native) == sorted(
            row["id"] for row in public if row["kind"] == kind
        )
