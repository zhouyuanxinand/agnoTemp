# 后端协作规范 · Agno

先读取[根规范](../AGENTS.md)，再按本文件执行。若客户端只加载了当前目录，先从仓库根目录打开项目。本文件的命令从 `backend/` 执行。包职责和请求链路见 [README](README.md)。

## 选择与装配入口

排查已有运行时，按[入口开发与运行排障](../.agents/skills/agno-entry-development/SKILL.md)自主选择可用的日志和追踪证据。新增或调整公开入口时，用同一技能核对契约、注册和验收。`skill_names` 仅指向本工程 `app/skills/` 下的运行时技能。

- 按[确认范围](../AGENTS.md#先分析需求再确认方案)自主选最小实现。普通代码能满足时使用[普通 API](README.md#普通-api)或函数。模板保持 `ENTRIES` 为空，不加业务占位、模拟响应或仅供启动使用的库。
- 在 `app/agents/`、`app/teams/` 或 `app/workflows/` 按职责选择单文件或分包。遵循[命名规则](../README.md#agent-id)，在 [registry.py](app/registry.py) 仅登记公开的最外层组件。业务文件不反向导入注册表。
- 按[工厂契约](README.md#接入业务包)装配 Agent、Team 和 Workflow。普通与流式实例的 ID、输出模型保持一致。指令与用户数据分开。离线路径用 [LocalModel](app/models/local.py)，模型选择复用 [build_model](app/models/factory.py)。外部 I/O 设置超时、重试上限和失败路径。
- [工具](app/tools/)和[运行时技能](app/skills/)按组件显式绑定。校验参数与调用预算。写前核对服务端权限、批准和幂等条件，验证非法或未授权请求无写入。业务特例优先在本入口解决。保留 [Harness](app/harness/) 的校验、时限与失败语义，禁止用模型自评代替代码校验或鉴权。

## 运行控制

- 复用[活动运行登记](app/api/control.py)和[运行协议](README.md#单次运行控制)。取消须校验服务鉴权、入口、运行和单次凭证，仅最外层管理。执行前拒绝后台运行和 AG-UI 恢复请求。超时后不交付迟到结果或启动下一顶层步骤。
- 输入校验与登记在发送 SSE 响应头前完成，非法输入返回 422。验证空白、超长、Unicode 边界，核对原生普通与流式调用、平台 JSON 和对应事件流。按[输出契约](README.md#输出校验与失败处理)检查真实分片、终止事件、错误码和日志，覆盖同名并行、循环、未闭合与取消。
- Workflow 注册检查嵌套步骤。需要暂停审批、补充输入或非默认 `on_error` 时保持启动失败。不得删除审批继续发布。升级 Agno 时，复验按请求复制后的条件分支（含 `else_steps`）、显式绑定的会话库传递和 `ValidatedWorkflow._create_step_input` 的调用时机，保持默认无库。
- [步骤失败与重试](../documents/Agent开发操作手册.md#步骤失败与重试)由用户按场景决定。核对步骤和客户端的重试次数、实际写入与补偿结果。跨请求任务先确认[状态与恢复](../documents/Agent开发操作手册.md#单次运行与后台任务)。

## JSON 请求映射

- 按[协议与请求字段](README.md#协议与请求字段)核对必填参数。扩展 [TextRequest](app/core/contracts.py) 时绑定 `request`，覆盖 `to_agent_input()`，仅映射获准且已校验的字段。保留必填 `text`、空白与长度校验及 `biz_id` 的独立处理。禁止展开整个请求为 Agno 参数或传入令牌。
- 以相同正文验证不同选项、缺失和非法值。避免假定原生表单与 AG-UI 支持附加字段。Pydantic 输出须为对象，限定枚举、空值、长度、未知字段和跨字段约束，Schema 只用本地引用。离线返回业务模型，核对序列化别名、嵌套默认值、数值转换和自定义序列化的实际 JSON。

## 运行与配置

- Python 3.13，`uv sync --locked` 后用 `uv run --locked python -m app.main`。按包导入，禁止依赖当前目录解析配置。环境选择复用纯标准库 [profile.py](app/core/profile.py)，覆盖和凭据校验集中在 [config.py](app/core/config.py)。同步 YAML、适用的环境样例和手册。生产保留服务鉴权与模型探测，禁止静默回退。
- 业务资源仅放非敏感 JSON 或 YAML，核对独立服务和镜像相对路径。共享字段显式更新 Vite 与 Docker 输入。Azure 仅在[适配层](app/models/azure.py)调整供应商 Schema。OpenAI 兼容配置只读对应环境的本机 YAML，禁止进程变量覆盖或补齐。只提交[空密钥样例](app/config/openai.example.yml)。自动化测试使用隔离目录与模拟传输。
- [普通 API](README.md#普通-api)使用领域、复数资源和稳定的路径模板，明确方法、唯一 `operation_id` 与摘要。新增接口核对保留前缀和 OpenAPI 冲突。普通 API 的模型直调复用 `app.models.model_call` 和关联头，已观测的模型不重复包装。
- 复用[中间件](app/api/middleware.py)处理鉴权、请求 ID 和访问日志。复用[公共执行器](app/harness/execution.py)校验最终输出、记录最外层终态和用量。实例不保存跨用户状态或临时凭据。失败返回固定错误，响应开始后禁止二次响应。新增错误同步日志、前端白名单及用例。
- 遵循[日志与可观测性规范](../documents/日志与可观测性规范.md)。异步任务继承 `correlation_id` 并记录 `task_id`，外部请求用 `external_api` 传递关联头并在块内核对状态。保留 SDK 过滤、追踪隔离、静态标识和元数据白名单。禁止自动采集宿主或把追踪库作为会话库。内容采集与查看各自授权，日志和追踪查询禁用服务令牌和任意路径。
- 修改追踪时核对开关、空清单、存储故障、采样、宿主插桩及并发隔离。用量按实际调用去重，缺失与零分开。并行阶段耗时不得相加当作总耗时。验证异常脱敏、子任务退出和其他运行不受影响。
- 变更依赖后执行 `uv lock` 和 `uv export --locked --no-dev --no-emit-project --no-hashes --no-annotate -o requirements.txt`。按[本地复现步骤](../tests/README.md#本地复现-github-actions)核对 Docker 运行依赖，提交 `pyproject.toml`、`uv.lock`、`requirements.txt` 的一致变更。

## 测试边界

测试类、`test_*` 函数、模拟模型、测试夹具和替身只放在 `backend/tests/`。平台验收放根目录 `tests/`。禁止在 `app/` 导入测试模块、添加仅供用例触发的路由或分支。离线模型和环境配置属于产品功能，禁止在其中嵌入测试逻辑。pytest 由 [tests/conftest.py](tests/conftest.py) 在收集用例前检查后端。

通用 Agent、Team、Workflow 探针和 ASGI 客户端复用 [tests/probe.py](tests/probe.py)，避免从其他 `test_*.py` 导入用例或辅助函数。

pytest 与 coverage 设置分别放在 [tests/pytest.ini](tests/pytest.ini) 和 [tests/.coveragerc](tests/.coveragerc)。`pyproject.toml` 只在开发依赖组中声明测试工具。越界时按[根规范](../AGENTS.md#测试隔离与越界确认)暂停并弹窗确认，未获本次同意不执行。

新增入口的接口与业务规则用例放在 `tests/entries/test_*.py`，CI 自动运行此目录。平台契约的通用回归仍放在对应的 `tests/test_*.py`。

## 按修改选测试

从[后端命令表](README.md#按修改选测试)选择受影响文件，新增公开入口时同步检查注册表与独立验收样例。生产启动和供应商测试只用模拟传输。

对修改的文件运行 `uv run --locked ruff check <路径>` 与 `uv run --locked black --check <路径>`。测试使用隔离配置，禁止为了通过测试加载开发者的真实环境文件。覆盖率目标为 80%，按实测范围说明，定向测试通过数不能替代覆盖率。
