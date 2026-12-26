# 后端协作规范 · Agno

先读取[根规范](../AGENTS.md)，再按本文件执行。若客户端只加载了当前目录，先从仓库根目录打开项目。本文件的命令从 `backend/` 执行。包职责和请求链路见 [README](README.md)。

## 选择与装配入口

排查已有运行时，按[入口开发与运行排障](../.agents/skills/agno-entry-development/SKILL.md)自主选择可用的日志和追踪证据。新增或调整公开入口时，用同一技能核对契约、注册和验收。`skill_names` 仅指向本工程 `app/skills/` 下的运行时技能。

1. 执行根规范的[需求确认流程](../AGENTS.md#先分析需求再确认方案)。根据控制权和依赖直接从 Agent、Team、Workflow 或组合开始。普通代码能满足时使用普通代码。
2. 保持模板 `ENTRIES` 为空。FastAPI 提供健康检查和空清单，注册首个公开组件后装配 AgentOS。不要加入占位业务、模拟响应或仅供启动使用的数据库。
3. 遵循[命名规则](../README.md#agent-id)。在 `app/agents/`、`app/teams/` 或 `app/workflows/` 中按需使用单文件或分包。导出有意义的常量，在 [registry.py](app/registry.py) 的 `ENTRIES` 显式登记。业务文件不反向导入注册表，内部成员和步骤不自动发布。
4. 单 Agent 使用 [AgentSpec 和公共工厂](app/agents/factory.py)。工厂接收 `model` 和关键字 `streaming=False`，用 `instructions` 或同名目录内的 `prompt.md` 提供指令。用户正文只用作数据。输出 Pydantic 模型明确枚举、空值、长度、未知字段和跨字段约束。
5. Team 使用 [TeamSpec 和团队工厂](app/teams/)。业务工厂接收 `settings` 和关键字 `streaming=False`，显式创建各成员和模型，声明协调方式与工具预算。普通和流式组件的 ID 与输出类型必须相同。Workflow 使用 [WorkflowSpec 和 ValidatedWorkflow](app/workflows/)，工厂接收 `settings`。混合方案按外层执行结构注册。
6. 用 [build_model](app/models/factory.py) 选择本地、Azure OpenAI 或兼容模型。用 [LocalModel](app/models/local.py) 实现不联网的确定性路径。对外部 I/O 设置超时、重试上限和失败路径。
7. [工具](app/tools/)按组件显式列出，技能按名称加载只读 [SKILL.md](app/skills/)。工具用类型和范围约束业务参数，在执行写入前核对服务端权限、批准和幂等条件。验证非法输入及未授权调用均无写入。保留 [Harness](app/harness/) 的输出校验、执行时限与失败语义。禁止用模型自评代替代码校验或鉴权。
8. 按[后端契约](README.md#输出校验与失败处理)验证原生表单、JSON 和流式接口。比较实际分片拼出的对象、序列化别名、默认值和空值，失败时同时核对终止事件和运行日志。自定义路径同步[前端代理](../frontend/README.md#自定义接口代理)和平台验收。内部委派和步骤要验证最终效果、异常与取消。
9. 先区分输入别名和公开序列化别名，离线实现返回业务模型。覆盖嵌套默认值、数值转换及自定义序列化器的实际 JSON。输出 Schema 只使用本地引用，执行器离线校验后才能报告成功。

## 运行控制

平台 JSON、AG-UI 与步骤流共用 [control.py](app/api/control.py) 的活动运行登记。保留服务鉴权，取消还必须校验入口、运行和单次凭证。只有最外层运行管理取消状态。复用 Agno 的取消与事件转换，避免开放仅凭运行 ID 即可操作的旁路。新增错误类别时同步公开错误码、内部日志和前端白名单。

平台 SSE 用 FastAPI 发送事件和空闲心跳，请求校验与登记在响应头发出前完成。Workflow 步骤标识只在本次运行内有效，公开事件与 DEBUG 明细共用短标识，原生接口保留 Agno 标识。变更时核对并行同名、循环、未闭合和超时取消。保持[清单声明](README.md#单次运行控制)与实际行为一致。

- JSON、原生表单与 AG-UI 共用正文长度约束。非法输入必须在执行和发送流式响应头前返回 422。用相同的空白、超长和 Unicode 边界输入核对各协议。
- 公开 Workflow 在注册时检查嵌套步骤。需要人工确认、补充输入或非默认 `on_error` 时保持启动失败，禁止去掉审批继续发布。变更 SDK 后重新验证复制语义。显式绑定的会话库必须随请求副本传递，默认无库。
- 公开入口只允许前台执行。验证后台请求和 AG-UI 恢复请求在运行前被拒绝，超时后不得交付迟到结果或启动下一顶层步骤。升级 Agno 时复验 `ValidatedWorkflow._create_step_input` 的调用时机。跨请求任务先确认[状态与恢复约定](../documents/Agent开发操作手册.md#单次运行与后台任务)。
- [步骤失败与重试](../documents/Agent开发操作手册.md#步骤失败与重试)由用户按场景决定。分别核对步骤和客户端的重试次数、失败后的实际动作及最终结果，不能仅凭失败响应推断没有写入。

## JSON 请求映射

继承 [TextRequest](app/core/contracts.py) 添加业务字段时，在请求类覆盖 `to_agent_input() -> str`，显式选取已校验的字段生成用户消息。为 `text` 补充字段说明时保留其必填字符串类型，复用基类的长度与空白校验。将该类绑定到对应定义的 `request` 字段，保留执行器对 `biz_id` 的处理。禁止把整个请求展开成 Agno 运行参数或将令牌写入模型输入。用相同正文、不同选项和非法选项验证映射与 422 响应，Workflow 步骤流复用该输入映射，另行核对原生表单与 AG-UI。参见[扩展 JSON 请求字段](../documents/Agent开发操作手册.md#扩展-json-请求字段)。

## 运行与配置

- 使用 Python 3.13、`uv sync --locked`、`uv run --locked python -m app.main`。按包导入，禁止依赖当前工作目录解析配置文件。
- 本地和 Compose 统一使用 `SPRING_PROFILES_ACTIVE`，只接受 `dev`、`test`、`prod`。预检与服务共用 `app/core/profile.py` 选择环境，保持该模块只依赖标准库。覆盖规则与凭据校验集中在 `app/core/config.py`。修改字段时同步 YAML、适用的三套 `.env.example` 和手册。生产使用 `azure` 或 `openai`，启用服务令牌和模型列表探测，不做静默回退。
- 新增[业务资源](README.md)只放非敏感 JSON 或 YAML，检查独立服务和镜像内相对路径。前端需要共享字段时显式更新 Vite 与 Docker 构建输入，避免把后端资源整体注入页面。
- Agent 实例不保留跨用户的可变状态、消息或临时凭据。业务标识只传给执行器，日志按[字段白名单](app/core/observability.py)记录元数据。保留公共工厂对 SDK 诊断的过滤，以及未启用内容级追踪时执行期间的追踪隔离。异常回归同时检查独立 Python 调用和 HTTP 入口。
- 通过[公共执行器](app/harness/execution.py)记录最外层运行。流式结果通过终止事件和最终输出校验后才算成功。按 Agno 运行标识汇总用量，避免重复累计成员、步骤和父级统计。并发委派要对照实际调用、组件上限和工具归属，验证超时或取消时子任务退出且其他运行不受影响。保持[事件和错误码](../documents/日志与可观测性规范.md)与用例同步。
- HTTP 鉴权、请求 ID 和访问日志集中在[请求中间件](app/api/middleware.py)。发送响应头前的未处理异常返回固定错误和请求 ID，发送后禁止二次响应。启动失败使用[固定错误码与提示](app/main.py)，不得回显异常原文。 复用 [JSON 日志](app/core/observability.py) 和 [日期分片](app/core/log_files.py)，日志、任务与模型请求继承 `correlation_id`，异步任务另记 `task_id`。外部 HTTP 调用用 `external_api` 传递关联头并在块内核对状态。日志及元数据网页查看各自显式授权，禁止用服务令牌读取或透传路径。
- [模型和工具调用](app/models/observed.py)与工作流步骤的明细复用[本机追踪](app/core/tracing.py)与日志的字段白名单。名称只用静态标识。业务代码不得开启宿主的自动采集，也不把追踪库注册为 AgentOS 的会话库。[内容级追踪](../documents/日志与可观测性规范.md#内容级追踪)仅在总开关和内容开关都开启时采集。查看令牌与服务令牌分离，导出前检查属性、异常说明和事件。变更采样和存储时验证关闭、空注册表、存储不可用、已有宿主 Provider 或插桩、采样一致性、并发隔离及只读汇总。
- 修改[阶段汇总](../documents/日志与可观测性规范.md#本机追踪与查询)时，按根运行筛选后再统计明细。区分缺失用量与明确的零值，缓存读取和推理 Token 只作分项。并行阶段耗时不能相加当作整次运行耗时。
- Azure 只在 [模型适配层](app/models/azure.py) 调整发送给供应商的 JSON Schema。保留业务模型的完整校验、OpenAPI 约束和前端契约。改动后检查普通和流式请求实际发送的结构、嵌套字段及不合规响应。
- OpenAI 兼容接口使用 `OpenAILike` 和 JSON 对象模式。地址、模型和密钥只从当前环境的 `app/config/<环境>.openai.local.yml` 读取。禁止从进程环境补齐或覆盖其中的凭据。只提交[空密钥样例](app/config/openai.example.yml)。保留系统消息中的字段说明及两种实例的输出校验。自动化用例使用隔离目录和模拟传输。获准实测时只发送合成输入，限制输出和重试次数。
- 变更依赖后执行 `uv lock` 和 `uv export --locked --no-dev --no-emit-project --no-hashes --no-annotate -o requirements.txt`。按[本地复现步骤](../tests/README.md#本地复现-github-actions)核对 Docker 运行依赖，提交 `pyproject.toml`、`uv.lock`、`requirements.txt` 的一致变更。

## 测试边界

测试类、`test_*` 函数、模拟模型、测试夹具和替身只放在 `backend/tests/`。平台验收放根目录 `tests/`。禁止在 `app/` 导入测试模块、添加仅供用例触发的路由或分支。离线模型和环境配置属于产品功能，禁止在其中嵌入测试逻辑。pytest 由 [tests/conftest.py](tests/conftest.py) 在收集用例前检查后端。

通用 Agent、Team、Workflow 探针和 ASGI 客户端复用 [tests/probe.py](tests/probe.py)，避免从其他 `test_*.py` 导入用例或辅助函数。

pytest 与 coverage 设置分别放在 [tests/pytest.ini](tests/pytest.ini) 和 [tests/.coveragerc](tests/.coveragerc)。`pyproject.toml` 只在开发依赖组中声明测试工具。越界时按[根规范](../AGENTS.md#测试隔离与越界确认)暂停并弹窗确认，未获本次同意不执行。

新增入口的接口与业务规则用例放在 `tests/entries/test_*.py`，CI 自动运行此目录。平台契约的通用回归仍放在对应的 `tests/test_*.py`。

## 按修改选测试

| 修改 | 命令 |
| --- | --- |
| 配置读取与选择 | `uv run --locked pytest -q tests/test_config.py` |
| Team、Workflow、混合编排与本地工具执行效果 | `uv run --locked pytest -q tests/test_composition.py` |
| 时间预算、工具与技能 | `uv run --locked pytest -q tests/test_harness.py tests/test_capabilities.py` |
| 原生文件上传与 OpenAPI | `uv run --locked pytest -q tests/test_multipart.py`，迁移时[比较两个版本](../tests/README.md#迁移验收) |
| 运行标识、受控取消与并发隔离 | `uv run --locked pytest -q tests/test_control.py` |
| Agent 注册、JSON 参数映射、路由冲突、普通与流式实例一致性 | `uv run --locked pytest -q tests/test_registry.py` |
| 输入输出、公共工厂和模型适配 | `uv run --locked pytest -q tests/test_agent.py` |
| 空项目、接口、公共鉴权、流式失败和文档 | `uv run --locked pytest -q tests/test_http.py` |
| 运行日志、SDK 诊断与本机追踪 | `uv run --locked pytest -q tests/test_observability.py tests/test_diagnostics.py tests/test_tracing.py`，按影响补验请求、编排和模型适配 |
| 内容级追踪、追踪查询接口与凭据剔除 | `uv run --locked pytest -q tests/test_content_tracing.py` |
| Azure SDK 和生产启动 | `uv run --locked pytest -q tests/test_azure.py`，仅模拟传输 |
| OpenAI 兼容接口和生产启动 | `uv run --locked pytest -q tests/test_openai.py`，仅模拟传输 |
| 本地生产构建的静态页面 | 先在 `../frontend` 执行 `pnpm install --frozen-lockfile` 和 `pnpm run build`，回到此目录执行 `uv run --locked pytest -q tests/test_ui_assets.py` |

对修改的文件运行 `uv run --locked ruff check <路径>` 与 `uv run --locked black --check <路径>`。测试使用隔离配置，禁止为了通过测试加载开发者的真实环境文件。覆盖率目标为 80%，按实测范围说明，定向测试通过数不能替代覆盖率。
