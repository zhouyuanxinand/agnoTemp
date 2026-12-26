from shutil import copytree

import pytest
from pydantic import ValidationError

from app.core.config import APP_DIR, load_settings


@pytest.fixture
def app_dir(tmp_path):
    """每个写配置的用例使用独立目录，只复制公共资源。"""
    root = tmp_path / "app"
    copytree(APP_DIR / "resources", root / "resources")
    (root / "config").mkdir()
    return root


def test_default_config_is_relative_to_code(tmp_path, monkeypatch, config_root):
    monkeypatch.chdir(tmp_path)
    assert APP_DIR.is_absolute()
    settings = load_settings(config_root, {})
    assert settings.profile == "dev"
    assert settings.model_provider == "local"
    assert settings.port == 7777
    assert settings.api_key is None
    assert settings.revisions == {}
    assert settings.run_timeout_seconds is None
    assert settings.log_health_checks is False
    # 默认仅开启元数据追踪。
    assert settings.log_level == "INFO"
    assert settings.trace_enabled is True
    assert not settings.content_trace_enabled and settings.trace_api_key is None
    assert settings.trace_sample_rate == 1
    assert settings.trace_file == config_root.parent / "logs/traces/dev.db"


def test_revision_labels_are_optional_public_metadata(app_dir):
    (app_dir / "config/dev.env").write_text(
        "AGENT_REVISION=build-1\nAGENT_CONFIG_REVISION=cfg.2\n", encoding="utf-8"
    )
    assert load_settings(app_dir, {"AGENT_REVISION": "ab12cd34"}).revisions == {
        "revision": "ab12cd34",
        "config_revision": "cfg.2",
    }
    for env in (
        {"AGENT_REVISION": "private/path"},
        {"AGENT_CONFIG_REVISION": "x" * 65},
        {"AGENT_API_KEY": "build-1"},
        {"AGENT_TRACE_API_KEY": "cfg.2"},
    ):
        with pytest.raises(ValidationError) as failure:
            load_settings(app_dir, env)
        assert next(iter(env.values())) not in str(failure.value)


def test_observability_defaults_must_come_from_shared_config(app_dir):
    shared = app_dir / "resources/application.yml"
    keys = {"log_health_checks", "trace_enabled", "content_trace_enabled", "trace_sample_rate"}
    content = shared.read_text(encoding="utf-8").splitlines()
    shared.write_text(
        "\n".join(line for line in content if line.partition(":")[0] not in keys),
        encoding="utf-8",
    )
    with pytest.raises(ValidationError) as failure:
        load_settings(app_dir, {})
    assert {error["loc"][0] for error in failure.value.errors()} == keys


def test_tracing_is_on_by_default_and_profile_scoped(tmp_path, app_dir):
    (app_dir / "config/test.env").write_text(
        "AGENT_TRACE_ENABLED=false\nAGENT_TRACE_SAMPLE_RATE=0.25\n", encoding="utf-8"
    )
    env = {"SPRING_PROFILES_ACTIVE": "test"}
    settings = load_settings(app_dir, env)
    # 环境文件可以关闭追踪，进程环境变量优先于环境文件。
    assert not settings.trace_enabled and settings.trace_sample_rate == 0.25
    assert settings.trace_file == tmp_path / "logs/traces/test.db"
    assert settings.content_trace_file == tmp_path / "logs/traces/test-content.db"
    assert not settings.trace_file.parent.exists()
    assert not settings.content_trace_file.parent.exists()
    assert load_settings(app_dir, env | {"AGENT_TRACE_ENABLED": "true"}).trace_enabled
    # 未写入环境文件时沿用共享配置的默认值。
    assert load_settings(app_dir, {}).trace_enabled
    for bad in ("-1", "1.01", "NaN", "off"):
        with pytest.raises(ValidationError):
            load_settings(app_dir, env | {"AGENT_TRACE_SAMPLE_RATE": bad})
    with pytest.raises(ValidationError):
        load_settings(app_dir, env | {"AGENT_TRACE_ENABLED": "auto"})


def test_production_run_timeout_can_be_overridden(config_root):
    env = {
        "SPRING_PROFILES_ACTIVE": "prod",
        "AGENT_API_KEY": "x" * 32,
        "AZURE_OPENAI_ENDPOINT": "https://example.invalid",
        "AZURE_OPENAI_API_KEY": "example",
        "AZURE_OPENAI_DEPLOYMENT_NAME": "model",
        "AZURE_OPENAI_API_VERSION": "2024-10-21",
    }
    assert load_settings(config_root, env).run_timeout_seconds == 90
    assert not load_settings(config_root, env).trace_enabled
    for value in ("short", env["AGENT_API_KEY"], env["AZURE_OPENAI_API_KEY"]):
        with pytest.raises(ValidationError, match="AGENT_TRACE_API_KEY"):
            load_settings(config_root, env | {"AGENT_TRACE_API_KEY": value})
    env["AGENT_RUN_TIMEOUT_SECONDS"] = "off"
    assert load_settings(config_root, env).run_timeout_seconds is None
    env["AGENT_RUN_TIMEOUT_SECONDS"] = "45.5"
    assert load_settings(config_root, env).run_timeout_seconds == 45.5


def test_selected_file_only_and_process_overrides(app_dir):
    config = app_dir / "config"
    (config / "dev.env").write_text("AGENT_PORT=8001\nAGENT_API_KEY=dev-only\n")
    (config / "test.env").write_text("AGENT_PORT=8100\n")
    dev = load_settings(app_dir, {})
    test = load_settings(app_dir, {"SPRING_PROFILES_ACTIVE": "test"})
    override = load_settings(app_dir, {"SPRING_PROFILES_ACTIVE": "test", "AGENT_PORT": "8200"})
    assert (dev.port, test.port, override.port) == (8001, 8100, 8200)
    assert test.api_key is None
    assert test.model_max_retries == 0
    assert "dev-only" not in repr(dev)
    assert "dev-only" not in dev.model_dump_json()


@pytest.mark.parametrize(
    "profile",
    ["staging", "../prod", "test,prod", "", "development", "testing", "production"],
)
def test_profile_must_be_allowlisted(profile):
    with pytest.raises(ValueError, match="dev、test、prod"):
        load_settings(environ={"SPRING_PROFILES_ACTIVE": profile})


def test_conflicting_selectors_fail():
    with pytest.raises(ValueError, match="冲突"):
        load_settings(environ={"SPRING_PROFILES_ACTIVE": "dev", "APP_ENV": "prod"})


@pytest.mark.parametrize("profile", ["test", "production", "prod"])
def test_obsolete_selector_requires_migration(config_root, profile):
    with pytest.raises(ValueError, match="APP_ENV.*SPRING_PROFILES_ACTIVE"):
        load_settings(config_root, {"APP_ENV": profile})


def test_invalid_file_and_missing_file(app_dir):
    (app_dir / "config/dev.env").write_text("AGENT_PRT=8050\n")
    with pytest.raises(ValueError, match="AGENT_PRT"):
        load_settings(app_dir, {})
    (app_dir / "resources/application-test.yml").write_text("api_key: never-in-yaml\n")
    with pytest.raises(ValueError, match="非敏感"):
        load_settings(app_dir, {"SPRING_PROFILES_ACTIVE": "test"})
    with pytest.raises(FileNotFoundError):
        load_settings(app_dir / "missing", {})


@pytest.mark.parametrize(
    ("statement", "environ"),
    [
        ('AGENT_API_KEY="synthetic-secret', {}),
        ("AGENT_API_KEY", {}),
        ("AGENT_PORT: 9010", {}),
        ("AGENT_API_KEY", {"AGENT_API_KEY": "process-only"}),
    ],
)
def test_broken_env_statement_prevents_startup(app_dir, statement, environ, caplog):
    (app_dir / "config/dev.env").write_text(
        f"AGENT_LOG_LEVEL=INFO\n{statement}\n", encoding="utf-8"
    )
    with pytest.raises(ValueError, match=r"dev\.env") as error:
        load_settings(app_dir, environ)
    assert "synthetic-secret" not in str(error.value) + caplog.text
    assert load_settings(app_dir, {"SPRING_PROFILES_ACTIVE": "test"}).profile == "test"


def test_env_supports_example_blanks_quotes_and_literal_values(app_dir):
    path = app_dir / "config/dev.env"
    path.write_bytes((APP_DIR / "config/dev.env.example").read_bytes())
    assert load_settings(app_dir, {}).api_key is None
    overridden = load_settings(app_dir, {"AGENT_API_KEY": "process-only"})
    assert overridden.api_key.get_secret_value() == "process-only"
    path.write_text(
        "# local\n\nexport AGENT_PORT=\"8010\" # port\nAGENT_API_KEY='${LITERAL}#value'\n",
        encoding="utf-8-sig",
    )
    settings = load_settings(app_dir, {})
    assert settings.port == 8010
    assert settings.api_key.get_secret_value() == "${LITERAL}#value"


@pytest.mark.parametrize(
    ("env", "message"),
    [
        ({"AGENT_PORT": "65536"}, "port"),
        ({"MODEL_MAX_RETRIES": "-1"}, "retries"),
        ({"MODEL_TIMEOUT_SECONDS": "0"}, "timeout"),
        ({"AGENT_RUN_TIMEOUT_SECONDS": "0"}, "run_timeout"),
        ({"AGENT_RUN_TIMEOUT_SECONDS": "inf"}, "run_timeout"),
        ({"AGENT_LOG_HEALTH_CHECKS": "maybe"}, "log_health_checks"),
        ({"AGENT_API_KEY": "bad key"}, "AGENT_API_KEY"),
        ({"AGENT_API_KEY": "bad\nkey"}, "AGENT_API_KEY"),
        ({"AGENT_API_KEY": "令牌"}, "AGENT_API_KEY"),
        ({"MODEL_PROVIDER": "azure"}, "AZURE_OPENAI_ENDPOINT"),
        ({"SPRING_PROFILES_ACTIVE": "prod", "MODEL_PROVIDER": "local"}, "azure"),
        ({"SPRING_PROFILES_ACTIVE": "prod"}, "AGENT_API_KEY"),
    ],
)
def test_invalid_settings_fail_closed(env, message, config_root):
    with pytest.raises(ValidationError, match=message):
        load_settings(config_root, env)


def test_compatible_credentials_never_come_from_shared_yaml(app_dir):
    (app_dir / "resources/application-dev.yml").write_text("openai_api_key: never-in-yaml\n")
    with pytest.raises(ValueError, match="非敏感"):
        load_settings(app_dir, {})


def test_unselected_openai_environment_does_not_change_offline_startup(config_root):
    settings = load_settings(
        config_root, {"OPENAI_API_KEY": "unrelated", "OPENAI_BASE_URL": "not-a-url"}
    )
    assert settings.model_provider == "local"
    assert settings.openai_api_key is settings.openai_base_url is None


def test_compatible_file_is_profile_specific_and_ignores_shell_credentials(app_dir):
    path = app_dir / "config/dev.openai.local.yml"
    path.write_text(
        "base_url: https://unit-test.invalid/v1\nmodel: chat-model\n"
        "api_key: synthetic-file-value\nmax_retries: 0\n",
        encoding="utf-8-sig",
    )
    env = {
        "MODEL_PROVIDER": "local",
        "OPENAI_BASE_URL": "https://different.invalid/v1",
        "OPENAI_API_KEY": "other-account",
        "DASHSCOPE_API_KEY": "unrelated",
        "OPENAI_MODEL": "unrelated",
        "MODEL_MAX_RETRIES": "3",
    }
    settings = load_settings(app_dir, env)
    assert settings.model_provider == "openai"
    assert settings.openai_api_key.get_secret_value() == "synthetic-file-value"
    assert str(settings.openai_base_url) == "https://unit-test.invalid/v1"
    assert settings.openai_model == "chat-model"
    assert settings.model_max_retries == 0
    assert "synthetic-file-value" not in repr(settings) + settings.model_dump_json()
    assert env["OPENAI_API_KEY"] == "other-account"
    other = load_settings(app_dir, {**env, "SPRING_PROFILES_ACTIVE": "test"})
    assert other.model_provider == "local" and other.openai_api_key is None
    path.write_text("enabled: false\n", encoding="utf-8")
    disabled = load_settings(app_dir, env)
    assert disabled.model_provider == "local" and disabled.openai_api_key is None


@pytest.mark.parametrize(
    "bad",
    [
        "api_key: [synthetic-secret",
        "synthetic-secret: unrecognized\n",
        "enabled: 'false'\napi_key: synthetic-secret\n",
        "- synthetic-secret\n",
    ],
)
def test_malformed_model_file_is_reported_without_contents(app_dir, bad):
    (app_dir / "config/dev.openai.local.yml").write_text(bad, encoding="utf-8")
    with pytest.raises(ValueError, match="dev.openai.local.yml") as error:
        load_settings(app_dir, {})
    assert "synthetic-secret" not in str(error.value)


def test_trace_store_and_dashboard_origins_come_from_env(tmp_path, app_dir, config_root):
    url = "postgresql+psycopg://traces:synthetic-secret@db.example:5432/traces"
    (app_dir / "config/dev.env").write_text(
        f"AGENT_TRACE_DB_URL={url}\n"
        "AGENT_CONTENT_TRACE_ENABLED=true\nAGENT_TRACE_API_KEY=synthetic-viewer\n"
        "AGENT_TRACE_DASHBOARD_ORIGINS=https://a.example, https://b.example,https://a.example\n",
        encoding="utf-8",
    )
    settings = load_settings(app_dir, {})
    assert settings.trace_db_url.get_secret_value() == url
    assert (
        settings.collect_content and settings.trace_api_key.get_secret_value() == "synthetic-viewer"
    )
    assert "synthetic-viewer" not in repr(settings) + settings.model_dump_json()
    assert not load_settings(app_dir, {"AGENT_TRACE_ENABLED": "false"}).collect_content
    assert not load_settings(app_dir, {"AGENT_CONTENT_TRACE_ENABLED": "false"}).collect_content
    assert not load_settings(app_dir, {"AGENT_TRACE_SAMPLE_RATE": "0"}).collect_content
    assert load_settings(app_dir, {"AGENT_TRACE_API_KEY": ""}).trace_api_key is None
    with pytest.raises(ValidationError):
        load_settings(app_dir, {"AGENT_CONTENT_TRACE_ENABLED": "unknown"})
    assert "synthetic-secret" not in repr(settings) + settings.model_dump_json()
    assert settings.trace_dashboard_origins == ("https://a.example", "https://b.example")
    # 内容级追踪与平台元数据分库保存，未配置 PostgreSQL 时使用本机文件。
    assert settings.content_trace_file == tmp_path / "logs/traces/dev-content.db"
    assert not settings.content_trace_file.parent.exists()
    defaults = load_settings(config_root, {})
    assert defaults.trace_db_url is None and defaults.trace_dashboard_origins == ()
    assert defaults.content_trace_file.name == "dev-content.db"
    assert load_settings(app_dir, {"AGENT_TRACE_DB_URL": ""}).trace_db_url is None
    for bad in (
        "postgresql://db.example/traces",
        "mysql://db.example/traces",
        "postgresql+psycopg:///traces",
    ):
        with pytest.raises(ValidationError):
            load_settings(app_dir, {"AGENT_TRACE_DB_URL": bad})
    for bad in (
        "https://a.example/home",
        "a.example",
        "https://a.example?x=1",
        "ftp://a.example",
        "https://u@a.example",
        "https://*",
    ):
        with pytest.raises(ValidationError):
            load_settings(app_dir, {"AGENT_TRACE_DASHBOARD_ORIGINS": bad})
    local = load_settings(app_dir, {"AGENT_TRACE_DASHBOARD_ORIGINS": "http://localhost:5173"})
    assert local.trace_dashboard_origins == ("http://localhost:5173",)
    with pytest.raises(ValidationError, match="https"):
        load_settings(
            app_dir,
            {"SPRING_PROFILES_ACTIVE": "prod", "AGENT_TRACE_DASHBOARD_ORIGINS": "http://a.example"},
        )
