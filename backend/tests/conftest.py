import json
import logging
from shutil import copytree

import httpx
import pytest
from scripts.check_boundaries import authorize, scan


def pytest_configure(config):
    if not authorize(scan(scope="backend"), "运行后端测试"):
        pytest.exit("测试代码越界，未获本次许可", returncode=2)


@pytest.fixture
def service_logs(caplog):
    caplog.set_level(logging.INFO, logger="agent_service")

    def select(event):
        rows = (json.loads(r.message) for r in caplog.records if r.name == "agent_service")
        return [row for row in rows if row["event"] == event]

    return select


@pytest.fixture(scope="session")
def config_root(tmp_path_factory):
    from app.core.config import APP_DIR

    # 只复制非敏感模板，测试从不读取开发者本机的 .env。
    root = tmp_path_factory.mktemp("isolated_config")
    copytree(APP_DIR / "resources", root / "resources")
    return root


@pytest.fixture
def settings(config_root):
    from app.core.config import load_settings

    return load_settings(
        config_root, {"SPRING_PROFILES_ACTIVE": "test", "AGENT_LOG_ROOT": str(config_root / "logs")}
    )


@pytest.fixture
async def client(settings):
    from app.application import create_app

    app = create_app(settings)
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client
