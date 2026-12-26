"""先在 frontend/ 完成 pnpm install --frozen-lockfile 和 pnpm run build，再从 backend/ 执行本文件。"""

import httpx
import pytest
from probe import probe_spec
from pydantic import SecretStr
from tests.integration.smoke import workbench_assets

from app import application, registry
from app.core.config import APP_DIR


async def test_page_and_home_redirect(client):
    assert (
        APP_DIR.parent.parent / "frontend/dist/index.html"
    ).is_file(), "请在 frontend/ 执行 pnpm install --frozen-lockfile 和 pnpm run build"
    redirect = await client.get("/home", follow_redirects=False)
    assert redirect.is_redirect
    assert redirect.headers["location"] == "/home/index.html"
    page = await client.get(redirect.headers["location"])
    assert page.status_code == 200
    assert page.headers["content-type"].startswith("text/html")
    directory = await client.get("/home/", follow_redirects=True)
    assert directory.status_code == 200 and directory.content == page.content
    for path in (
        "/",
        "/console/playground",
        "/console/logs?date=2026-12-10",
        "/console/traces",
        "/console/traces/" + "f" * 32,
        "/console/content-traces",
        "/app/example",
    ):
        response = await client.get(path)
        assert response.status_code == 200 and response.content == page.content
        assert response.headers["cache-control"] == "no-cache"
    for path in ("/console/missing.js", "/app/missing.css", "/api/missing", "/outside"):
        assert (await client.get(path)).status_code == 404
    assets = workbench_assets(page.text)
    assert any(path.startswith("/home/assets/") and path.endswith(".js") for path in assets)
    for resource in sorted(assets):
        response = await client.get(resource)
        assert response.status_code == 200
        expected = "javascript" if resource.endswith(".js") else "text/css"
        assert expected in response.headers["content-type"]


@pytest.mark.parametrize("with_page", [True, False])
async def test_registered_app_home_and_api_permissions(settings, tmp_path, monkeypatch, with_page):
    monkeypatch.setattr(registry, "ENTRIES", (probe_spec(),))
    if not with_page:
        monkeypatch.setattr(application, "APP_DIR", tmp_path / "backend/app")
    app = application.create_app(
        settings.model_copy(update={"api_key": SecretStr("service-only"), "trace_enabled": False})
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
    ):
        assert (await client.get("/api/v1/catalog")).status_code == 401
        root = await client.get("/")
        if with_page:
            assert root.status_code == 200 and root.headers["content-type"].startswith("text/html")
            assert (await client.get("/console/traces")).content == root.content
        else:
            assert root.status_code == 401
            info = await client.get("/", headers={"Authorization": "Bearer service-only"})
            assert info.json()["name"] == "AgentOS API"
