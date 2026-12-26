"""从 backend 目录执行 uv run --locked python -m app.main。"""

import errno
import logging
import socket
import sys

import uvicorn

from app.core.config import StartupError, load_settings
from app.core.log_files import DailyLog
from app.core.observability import configure_agno_logging, file_log, log_event, project

_HINTS = {
    "INITIALIZATION_FAILED": "检查环境名称、配置文件和必填项",
    "APP_IMPORT_FAILED": "检查入口模块的导入路径、依赖和语法",
    "ENTRY_SETUP_FAILED": "检查公开入口工厂和组件装配",
    "ENTRY_ID_INVALID": "检查入口 ID 的命名格式与保留字",
    "ENTRY_DUPLICATE_ID": "检查公开入口是否使用了相同 ID",
    "ENTRY_ROUTE_CONFLICT": "检查接口路径是否重复或使用了平台保留路由",
    "ENTRY_INPUT_MAPPING_MISSING": "新增请求字段后请实现 to_agent_input()",
    "ENTRY_OUTPUT_INVALID": "检查普通与流式入口的 ID 和输出模型是否一致，输出必须序列化为 JSON 对象",
    "ENTRY_PROMPT_INVALID": "检查入口的 prompt.md 是否存在、非空且为 UTF-8",
    "ENTRY_WORKFLOW_UNSUPPORTED": "公开工作流暂不支持人工确认、补充输入或非默认 on_error",
}

logging.basicConfig(format="%(message)s", stream=sys.stdout)
service_fields = {"environment": "unknown"}
stage = "INITIALIZATION_FAILED"
log_token = None
try:
    settings = load_settings()
    log_token = file_log.set(DailyLog(settings.log_root / project["name"]))
    service_fields = {"environment": settings.profile, **settings.revisions}
    logging.getLogger().setLevel(settings.log_level)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    configure_agno_logging(stream=sys.stdout, level=settings.log_level)
    stage = "APP_IMPORT_FAILED"
    from app.application import create_app

    stage = "ENTRY_SETUP_FAILED"
    app = create_app(settings)
except Exception as exc:
    code = stage
    if isinstance(exc, StartupError) and isinstance(exc.code, str) and exc.code in _HINTS:
        code = exc.code
    log_event(
        "service.start_failed",
        level=logging.ERROR,
        error_code=code,
        error_type=type(exc).__name__,
        **service_fields,
    )
    if log_token:
        file_log.reset(log_token)
    # 解析器和业务工厂抛出的异常可能包含整行配置，不能交给启动器打印。
    raise RuntimeError(f"服务初始化失败 [{code}]，{_HINTS[code]}") from None

if __name__ == "__main__":
    config = uvicorn.Config(
        app,
        host=settings.host,
        port=settings.port,
        # 应用生命周期已由 service.* 事件记录，沿用同一标准输出和脱敏处理。
        log_config=None,
        log_level="error" if settings.log_level == "ERROR" else "warning",
        access_log=False,
    )
    # Uvicorn 默认在应用生命周期开始后才绑定端口。用已监听的同一个套接字启动，
    # 避免先探测再释放端口的竞争，也避免误报就绪后才发现地址不可用。
    address = (settings.host, settings.port)
    family = socket.AF_INET6 if ":" in settings.host else socket.AF_INET
    try:
        listener = socket.create_server(address, family=family, backlog=config.backlog)
    except OSError as exc:
        code = "PORT_IN_USE" if exc.errno == errno.EADDRINUSE else "LISTEN_FAILED"
        log_event(
            "service.start_failed",
            level=logging.ERROR,
            port=settings.port,
            error_code=code,
            error_type=type(exc).__name__,
            **service_fields,
        )
        file_log.reset(log_token)
        raise SystemExit(f"服务监听失败 [{code}]，请检查地址和端口 {settings.port}") from None
    with listener:
        log_event("service.listening", port=settings.port, **service_fields)
        uvicorn.Server(config).run(sockets=[listener])
