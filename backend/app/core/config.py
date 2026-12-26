"""按环境读取配置。没有导入副作用，也不向进程写入凭据。"""

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit

import yaml
from dotenv.parser import parse_stream
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, SecretStr, model_validator

from .profile import select_profile

APP_DIR = Path(__file__).resolve().parents[1]
REVISION_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$"
Revision = Annotated[str, Field(pattern=REVISION_PATTERN)]
_OPENAI_FIELDS = {
    "base_url": "openai_base_url",
    "model": "openai_model",
    "api_key": "openai_api_key",
    "max_retries": "model_max_retries",
}
_PROTECTED = {
    "profile",
    "revision",
    "config_revision",
    "trace_file",
    "log_root",
    "content_trace_file",
    "api_key",
    "trace_api_key",
    "azure_api_key",
    "openai_api_key",
    "openai_model",
    "openai_base_url",
    "trace_db_url",
}
_OVERRIDES = {
    "AGENT_HOST": "host",
    "AGENT_PORT": "port",
    "AGENT_REVISION": "revision",
    "AGENT_CONFIG_REVISION": "config_revision",
    "AGENT_LOG_LEVEL": "log_level",
    "AGENT_LOG_ROOT": "log_root",
    "AGENT_LOG_HEALTH_CHECKS": "log_health_checks",
    "AGENT_WORKBENCH_ENABLED": "workbench_enabled",
    "AGENT_LOG_VIEWER_ENABLED": "log_viewer_enabled",
    "AGENT_TRACE_OVERVIEW_ENABLED": "trace_overview_enabled",
    "AGENT_TRACE_ENABLED": "trace_enabled",
    "AGENT_CONTENT_TRACE_ENABLED": "content_trace_enabled",
    "AGENT_TRACE_API_KEY": "trace_api_key",
    "AGENT_TRACE_SAMPLE_RATE": "trace_sample_rate",
    "AGENT_TRACE_DB_URL": "trace_db_url",
    "AGENT_TRACE_DASHBOARD_ORIGINS": "trace_dashboard_origins",
    "MODEL_PROVIDER": "model_provider",
    "AGENT_RUN_TIMEOUT_SECONDS": "run_timeout_seconds",
    "MODEL_TIMEOUT_SECONDS": "model_timeout_seconds",
    "MODEL_MAX_RETRIES": "model_max_retries",
    "MODEL_TEMPERATURE": "temperature",
    "MODEL_MAX_TOKENS": "max_tokens",
    "AZURE_OPENAI_ENDPOINT": "azure_endpoint",
    "AZURE_OPENAI_DEPLOYMENT_NAME": "azure_deployment",
    "AZURE_OPENAI_API_VERSION": "azure_api_version",
    "AZURE_OPENAI_API_KEY": "azure_api_key",
    "AGENT_API_KEY": "api_key",
}


class StartupError(ValueError):
    """注册失败保留本机校验详情，启动入口只公开已知错误码对应的固定提示。"""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    profile: Literal["dev", "test", "prod"]
    host: str = Field(min_length=1)
    port: int = Field(ge=1, le=65535)
    revision: Revision | None = None
    config_revision: Revision | None = None
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"]
    log_root: Path = Path("/opt/logs")
    log_health_checks: bool
    workbench_enabled: bool = False
    log_viewer_enabled: bool
    trace_overview_enabled: bool
    trace_enabled: bool
    content_trace_enabled: bool
    trace_api_key: SecretStr | None = Field(default=None, repr=False)
    trace_sample_rate: float = Field(ge=0, le=1)
    # 保存输入输出原文的追踪库。未提供 PostgreSQL 连接地址时使用本机 SQLite。
    trace_db_url: SecretStr | None = Field(default=None, repr=False)
    # 允许跨域访问追踪接口的仪表盘来源，供浏览器直连的托管界面使用。
    trace_dashboard_origins: tuple[str, ...] = ()
    trace_file: Path = Field(exclude=True, repr=False)
    content_trace_file: Path = Field(exclude=True, repr=False)
    model_provider: Literal["local", "azure", "openai"]
    run_timeout_seconds: float | None = Field(default=None, gt=0, le=110)
    model_timeout_seconds: float = Field(gt=0, le=300)
    model_max_retries: int = Field(ge=0, le=5)
    temperature: float = Field(ge=0, le=2)
    max_tokens: int = Field(ge=1, le=32768)
    azure_endpoint: HttpUrl | None = None
    azure_deployment: str | None = None
    azure_api_version: str | None = None
    azure_api_key: SecretStr | None = Field(default=None, repr=False)
    openai_base_url: HttpUrl | None = None
    openai_model: str | None = None
    openai_api_key: SecretStr | None = Field(default=None, repr=False)
    api_key: SecretStr | None = Field(default=None, repr=False)

    @property
    def revisions(self) -> dict[str, str]:
        """只使用部署方显式声明的公开标签，不读取 Git 或计算私有配置摘要。"""
        labels = {"revision": self.revision, "config_revision": self.config_revision}
        return {key: value for key, value in labels.items() if value is not None}

    @property
    def collect_content(self) -> bool:
        return self.trace_enabled and self.content_trace_enabled and self.trace_sample_rate > 0

    @property
    def show_overview(self) -> bool:
        return (
            self.trace_overview_enabled
            and self.trace_api_key is not None
            and self.trace_enabled
            and self.trace_sample_rate > 0
        )

    @property
    def show_logs(self) -> bool:
        return self.log_viewer_enabled and self.trace_api_key is not None

    @model_validator(mode="after")
    def check_model(self) -> Self:
        for secret in (self.api_key, self.trace_api_key, self.azure_api_key, self.openai_api_key):
            if secret and secret.get_secret_value() in self.revisions.values():
                raise ValueError("公开版本标签不能复用服务令牌、追踪令牌或模型密钥")
        for name, key in (
            ("AGENT_API_KEY", self.api_key),
            ("AGENT_TRACE_API_KEY", self.trace_api_key),
        ):
            if key is None:
                continue
            token = key.get_secret_value()
            if not token or not token.isascii() or not token.isprintable() or " " in token:
                raise ValueError(f"{name} 只允许不含空格的可打印 ASCII 字符")
        if self.trace_api_key is not None:
            if self.trace_api_key in (self.api_key, self.azure_api_key, self.openai_api_key):
                raise ValueError("AGENT_TRACE_API_KEY 必须与服务令牌和模型密钥分开设置")
            if self.profile == "prod" and len(self.trace_api_key.get_secret_value()) < 32:
                raise ValueError("生产环境的 AGENT_TRACE_API_KEY 至少需要 32 位")
        if self.profile == "prod":
            if self.model_provider == "local":
                raise ValueError("生产环境必须使用 azure 或 openai 模型")
            if not self.api_key or len(self.api_key.get_secret_value()) < 32:
                raise ValueError("生产环境需要至少 32 位的 AGENT_API_KEY")
        if self.model_provider == "azure":
            if not all(
                (
                    self.azure_endpoint,
                    self.azure_deployment,
                    self.azure_api_version,
                    self.azure_api_key,
                )
            ):
                raise ValueError(
                    "请补齐 AZURE_OPENAI_ENDPOINT、DEPLOYMENT_NAME、API_VERSION 和 API_KEY"
                )
            if self.api_key == self.azure_api_key:
                raise ValueError("AGENT_API_KEY 与模型密钥必须分开设置")
            if self.azure_endpoint.scheme != "https":
                raise ValueError("AZURE_OPENAI_ENDPOINT 必须使用 HTTPS")
        elif self.model_provider == "openai":
            url = self.openai_base_url
            name = f"{self.profile}.openai.local.yml"
            if not all((url, self.openai_model, self.openai_api_key)):
                raise ValueError(f"请在 {name} 中补齐 base_url、model 和 api_key")
            if url.scheme != "https" or any((url.username, url.password, url.query, url.fragment)):
                raise ValueError(f"{name} 的 base_url 必须使用 HTTPS 且不含凭据、查询或片段")
            if url.path.rstrip("/").endswith("/chat/completions"):
                raise ValueError(f"{name} 的 base_url 请去掉 /chat/completions")
            key = self.openai_api_key.get_secret_value()
            if not key.isascii() or not key.isprintable() or " " in key:
                raise ValueError(f"{name} 的 api_key 请只填写密钥，不含空格或 Bearer 前缀")
            if self.api_key == self.openai_api_key:
                raise ValueError("AGENT_API_KEY 与模型 api_key 必须分开设置")
        if self.trace_db_url is not None:
            url = urlsplit(self.trace_db_url.get_secret_value())
            # 只带上 psycopg 驱动，地址需显式指定，避免落到未安装的 psycopg2。
            if url.scheme != "postgresql+psycopg" or not url.hostname:
                raise ValueError("AGENT_TRACE_DB_URL 请使用 postgresql+psycopg:// 连接地址")
        for origin in self.trace_dashboard_origins:
            url = urlsplit(origin)
            invalid = (
                url.scheme not in {"http", "https"}
                or not url.hostname
                or url.username is not None
                or "*" in url.netloc
                or url.path
                or url.query
                or url.fragment
            )
            if invalid or (self.profile == "prod" and url.scheme != "https"):
                raise ValueError(
                    "AGENT_TRACE_DASHBOARD_ORIGINS 请填写不带路径的完整来源，生产环境只接受 https"
                )
        return self


def _openai_file(path: Path) -> dict:
    """地址、模型和凭据来自同一份私有文件，避免混用其他服务的进程变量。"""
    if not path.is_file():
        return {}
    try:
        values = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except (UnicodeError, yaml.YAMLError):
        # YAML 解析错误可能包含原始密钥所在行。
        raise ValueError(f"{path.name} 必须是 UTF-8 编码的有效 YAML") from None
    if not isinstance(values, dict) or values.keys() - _OPENAI_FIELDS.keys() - {"enabled"}:
        raise ValueError(f"{path.name} 配置项无效，请对照 openai.example.yml")
    enabled = values.pop("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError(f"{path.name} 的 enabled 必须为 true 或 false")
    if not enabled:
        return {}
    return {
        "model_provider": "openai",
        **{
            _OPENAI_FIELDS[key]: value.strip() if isinstance(value, str) else value
            for key, value in values.items()
        },
    }


def trace_path(app_dir: Path, profile: str) -> Path:
    return app_dir.resolve().parent / "logs" / "traces" / f"{profile}.db"


def _origins(value: str) -> tuple[str, ...]:
    # 逗号分隔的来源列表，去重后保持填写顺序。
    return tuple(dict.fromkeys(item.strip() for item in value.split(",") if item.strip()))


def _env_file(path: Path) -> dict[str, str]:
    # dotenv_values 会跳过语法错误，可能让配置了令牌的服务在无鉴权状态下启动。
    # 直接读取解析结果，保留原有的引号、注释和不展开变量的语义。
    values = {}
    with path.open(encoding="utf-8-sig") as stream:
        for item in parse_stream(stream):
            if item.error or (item.key is not None and item.value is None):
                raise ValueError(f"{path.name} 第 {item.original.line} 行附近应使用 KEY=VALUE")
            if item.key is not None:
                values[item.key] = item.value
    unknown = set(values) - _OVERRIDES.keys()
    if unknown:
        raise ValueError(f"{path.name} 存在未知配置项 {sorted(unknown)}")
    return values


def load_settings(app_dir: Path = APP_DIR, environ: Mapping[str, str] | None = None) -> Settings:
    env = os.environ if environ is None else environ
    profile = select_profile(env)
    data = {}
    for filename in ("application.yml", f"application-{profile}.yml"):
        path = app_dir / "resources" / filename
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        if not isinstance(config, dict) or _PROTECTED & config.keys():
            raise ValueError(f"{filename} 必须是非敏感配置映射")
        data.update(config)

    env_file = app_dir / "config" / f"{profile}.env"
    values = _env_file(env_file) if env_file.is_file() else {}
    for key, field in _OVERRIDES.items():
        value = env.get(key, values.get(key))
        if value is not None and value.strip():
            value = value.strip()
            data[field] = (
                None if field == "run_timeout_seconds" and value.lower() == "off" else value
            )
    if "trace_dashboard_origins" in data:
        data["trace_dashboard_origins"] = _origins(data["trace_dashboard_origins"])
    data.update(_openai_file(app_dir / "config" / f"{profile}.openai.local.yml"))
    # 内容级追踪与平台元数据分开存放，避免互相计入对方的统计。
    return Settings(
        profile=profile,
        trace_file=trace_path(app_dir, profile),
        content_trace_file=trace_path(app_dir, profile).with_name(f"{profile}-content.db"),
        **data,
    )
