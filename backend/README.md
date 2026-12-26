# 后端分包与运行路径

从仓库根执行 `cd backend`。开发配置默认是 `dev + local`，不依赖前端构建、数据库或模型密钥。

```sh
uv sync --locked
uv run --locked python -m app.main
```

打开 [健康检查](http://127.0.0.1:7777/api/health)、[公开入口](http://127.0.0.1:7777/api/v1/catalog) 或 [接口文档](http://127.0.0.1:7777/docs)。需要热更新时，停止上面的进程并执行 `uv run --locked uvicorn app.main:app --reload --host 127.0.0.1 --port 7777 --no-access-log`。编辑提示词或 YAML 后重启进程。

业务代码使用 [load_settings()](app/core/config.py) 按[配置加载顺序](../README.md#后端加载顺序)读取默认值。探针日志、追踪开关和采样率统一在 [application.yml](app/resources/application.yml) 定义，生产默认值见 [application-prod.yml](app/resources/application-prod.yml)。直接构造 `Settings` 时须传入 `log_health_checks`、`trace_enabled`、`content_trace_enabled`、`trace_sample_rate`、`trace_file` 和 `content_trace_file`。

## 请求路径

| 入口 | 职责 |
| --- | --- |
| [app/main.py](app/main.py) | 读取配置，设置日志，启动 Uvicorn |
| [app/application.py](app/application.py) | 组装 FastAPI、鉴权中间件、静态页面和按需启用的 AgentOS |
| [app/api/routes.py](app/api/routes.py) | 健康检查、入口清单、按请求类型生成 JSON 路由和错误响应 |
| [app/api/middleware.py](app/api/middleware.py) | 服务鉴权、请求标识、表单与 AG-UI 正文检查、HTTP 访问日志与异常响应，放行已登记仪表盘来源的跨域访问 |
| [app/api/control.py](app/api/control.py) | 单次运行登记、凭证检查与取消 |
| [app/api/events.py](app/api/events.py) | 复用 Agno AG-UI 编码，提供 Workflow 步骤流 |
| [app/api/traces.py](app/api/traces.py) | 显式开启内容采集并配置查看令牌后提供 Agno 路径的追踪查询，以及按请求 ID 和追踪 ID 查询用量的接口 |
| [app/registry.py](app/registry.py) | 注册业务包，检查重复 ID、重叠路径与流式输出契约 |
| [app/agents/factory.py](app/agents/factory.py) | 定义 `AgentSpec`，加载提示词并创建普通或流式实例 |
| [app/agents/runner.py](app/agents/runner.py) | 分别适配原生调用与 AG-UI 流式调用 |
| [app/core/contracts.py](app/core/contracts.py) | 共享 `TextRequest`、入口清单、ID 与路由校验 |
| [app/models/](app/models/) | 离线、Azure OpenAI 和 OpenAI 兼容模型，统一记录[模型与工具调用](app/models/observed.py) |
| [app/teams/factory.py](app/teams/factory.py) | 团队工厂、成员和委派模式，公开接口从 `app.teams` 导入 |
| [app/workflows/](app/workflows/) | 组合步骤、最终输出校验与[步骤流](app/api/events.py) |
| [app/tools/](app/tools/)、[app/skills/](app/skills/) | 按组件绑定工具与只读技能 |
| [app/harness/](app/harness/) | 运行时限、普通和流式结果校验、[执行结果和用量统计](app/harness/execution.py) |
| [app/config/](app/config/) | 服务配置样例与[模型文件模板](app/config/openai.example.yml)。本机私有文件不进入源码包或镜像 |
| [app/core/](app/core/) | 环境与配置校验、日志字段与脱敏、元数据追踪、内容级追踪和[只读查询](app/core/trace_report.py) |

空项目由 FastAPI 提供 `/api/health`、`/health`、`/api/v1/catalog` 和三类原生清单，未开启鉴权时列表返回 `[]`。Agno 2.5.5 要求 AgentOS 至少有一个运行组件或数据库，注册后才创建 AgentOS。开发和测试环境提供 `/docs`、`/openapi.json`。如已有 `frontend/dist/index.html`，后端也能提供 `/home/`。镜像中页面由 Nginx 提供。

### 普通 API

规则可直接计算时优先用函数。需要独立 HTTP 接口时，在 `app/api/` 定义带输入输出模型的 FastAPI 路由，在 [api_router](app/api/routes.py) 返回前挂载，使用避开[保留路径](../README.md#agent-id)和已注册入口的固定地址。沿用服务鉴权和 `X-Correlation-ID`，需要页面调用时核对[同源代理](../frontend/README.md#自定义接口代理)。无需填充 `ENTRIES`。普通路由不会自动出现在调试台、获得 Agno 运行控制或产生 `run.finished`。

- 新普通路由用 `/api/<领域>/<复数资源>`，必要时追加 `/{resource_id}`。路径用小写英文和连字符，Python 函数名、查询参数与新业务 JSON 字段用 `snake_case`。用 HTTP 方法表示读写，OpenAPI 使用唯一的动词加资源 `operation_id`（如 `getItem`），并给出中文 `summary`。保留现有字段别名、Agno 原生协议、`/api/<id>` 和平台 `/api/v1/`。启动时检查页面前缀占用、同方法重复路径（含只换参数名）和重复操作名。
- 同一 HTTP 方法下，先登记固定路径，再登记可能匹配它的参数路径。例如 `/api/files/items/latest` 要放在 `/api/files/items/{item_id}` 前面。若路由转换器已限定 `/{item_id:int}`，则不会匹配 `latest`。只写 Python 参数类型注解不能改变路由匹配顺序。启动时发现固定 API 被遮挡会记录 `service.start_failed` 和 `ENTRY_ROUTE_CONFLICT`。
- 命中的普通 `/api/` 路由自动记录 HTTP 元数据，健康、平台诊断和注册入口不重复采集。根节点 `http.request` 按方法与路径模板命名，`entry_kind=api`、`protocol=http`。HTTP 状态和耗时在请求结束时记录，不采集查询值、路径实参或请求正文。自定义前缀沿用 HTTP 访问日志。
- 直调供应商 SDK 时用 `from app.models import model_call`，以 `with model_call(model_id) as usage:` 包住一次调用。使用静态模型标识，支持时传入 `extra_headers=correlation_headers()`。在上下文退出前调用 `usage(input_tokens=..., output_tokens=..., cache_read_tokens=..., reasoning_tokens=...)`，只传供应商实际返回的非负整数。可省略未上报字段，零值仍保留。使用已接入观测的 Agno 模型时无需再包一层。

在 `backend/tests/` 直接验证成功响应、非法参数 422、启用服务令牌后的未授权 401 及关联头。另从实际客户端验证结果。`platform --expect-entry` 仅检查已登记的平台入口，不能验收普通路由。

`dev` 和 `test` 可使用 `local`。即使注册表为空，`prod` 的[配置校验](app/core/config.py)仍要求 `azure` 或 `openai` 和至少 32 位的独立 `AGENT_API_KEY`，[启动时](app/application.py)仍探测模型服务。若目标环境没有模型账号，应在选型时说明部署限制，另行确认运行方案，保留生产鉴权。

### 接入业务包

从[选型指南](../documents/需求分析与架构选型指南.md)选择最简单的合适结构。单文件即可实现一个入口。需要独立提示词或多个模块时再拆包。[注册表](app/registry.py)的 `ENTRIES` 只包含对外公开的定义，不对整个文件系统做自动发现。

| 定义 | 工厂输入与返回 | Agno 原生表单 |
| --- | --- | --- |
| [AgentSpec](app/agents/factory.py) | `factory(model, *, streaming=False)` 返回 `build_structured_agent(...)` | `POST /agents/<id>/runs` |
| [TeamSpec](app/teams/) | `factory(settings, *, streaming=False)` 返回 `build_structured_team(...)` | `POST /teams/<id>/runs` |
| [WorkflowSpec](app/workflows/) | `factory(settings)` 返回 `ValidatedWorkflow(...)`，步骤可包含 Team | `POST /workflows/<id>/runs` |

### 协议与请求字段

先按调用方核对每个必填项。表中为默认路径，定制路径同步[前端代理](../frontend/README.md#自定义接口代理)和验收样例。

| 调用方式 | 正文与扩展字段 | 验收重点 |
| --- | --- | --- |
| 三种入口的 `POST /api/<id>` | `text` 和请求类声明的字段 | 必填字段缺失或非法时返回 422 |
| Workflow 的 `POST /api/<id>/events` | 与平台 JSON 共用请求类和映射 | 同样的校验，流式结果也应反映选项 |
| Agent 和 Team 的 `POST /api/<id>/agui` | 从 `messages` 取正文，另传 `threadId`、`runId` 等协议字段 | 不走请求类映射，非空 `forwardedProps` 返回 422 |
| Agno 原生表单 `POST /{agents,teams,workflows}/<id>/runs` | 显式指定 `message` 和 `stream` | 普通与流式都不自动处理平台扩展字段，需分别实测 |

平台 JSON 和步骤流调用 `TextRequest.to_agent_input()`，默认返回去除首尾空白的 `text`。`biz_id` 单独传入 `user_id`，不能作为鉴权依据。扩展时将请求子类绑定到入口的 `request` 并[显式映射](../documents/Agent开发操作手册.md#扩展-json-请求字段)。原生表单响应保留运行标识、状态、结果和统计，过滤消息历史、工具结果、成员响应和中间产物。

使用相同正文、不同选项和缺失选项核对效果。若所有渠道都必须执行同一选项，仅凭正文成功不能通过验收。先约定适用渠道或确认接口调整，只有业务允许省略时才采用默认行为。

平台 JSON 和步骤流的 `text`、原生表单的 `message`、AG-UI 每条用户正文都按去除首尾空白后的 1 至 6000 个 Unicode 码点校验。业务请求继承 `TextRequest` 后可用 `text: str = Field(description=...)` 补充说明，基类仍校验长度并在 OpenAPI 输入模型中声明限制。AG-UI 至少需要一条用户文本消息，同一条消息的多个文本块先按顺序拼接。JSON、步骤流和 AG-UI 传递去除首尾空白的正文，原生表单保留 Agno 收到的原文。非法输入在执行前返回 422 和 `X-Error-Code: INPUT_VALIDATION_FAILED`。

普通调用与 AG-UI 每次请求使用独立组件实例。模型客户端等资源可能被 SDK 复用，不在客户端对象或工具闭包中保存用户数据。

### 单次运行控制

`GET /api/v1/catalog` 返回入口数组，响应禁止缓存。空项目返回 `[]`，不发布运行能力，也不提供取消接口。注册后，清单每项的 `kind`、`protocol`、`json_path` 和 `stream_path` 指明该入口的调用方式。响应头补充服务能力。`HEAD /api/v1/catalog` 返回相同能力头和空响应体，鉴权规则一致。`GET /api/health` 只在开启调试页时声明 `X-Run-Debug: enabled`。

| 响应头 | 含义 |
| --- | --- |
| `X-Run-Control: cancel-v1` | 平台 JSON、AG-UI 和步骤流支持单次运行控制 |
| `X-Stream-Features` | 逗号分隔。`keepalive` 表示平台流支持空闲心跳。有 Workflow 时增加 `step-id`，仅适用于步骤流 |
| `X-Run-Timeout-Seconds` | `off` 表示关闭服务端总时限。数值为秒，大于 0 且不超过 110 |

代理需保留这些响应头。缺失时客户端按未声明处理。启用控制时遵守以下约定。

1. 每次 HTTP 请求单独生成 `X-Correlation-ID`。发起运行时另生成 `X-Run-ID`（随机 UUID，允许去掉连字符）和 `X-Run-Key`（32 个随机字节编码成 64 位小写十六进制）。这两个头一起发送，凭证仅供本次运行使用。AG-UI 正文的 `runId` 必须等于运行 ID，`threadId` 独立生成。不要用业务标识、服务令牌或会话 ID 代替控制凭证。
2. 需要取消时，向下表的地址发送 POST，沿用本次 `X-Run-Key` 和服务鉴权，换新的请求 ID。保留原请求，等待其结果。不要自动重发任务。
3. 202 表示接受取消意图。实际取消后，平台 JSON 返回 409 和 `X-Error-Code: RUN_CANCELLED`，已建立的流返回 `RUN_ERROR` 和 `code=RUN_CANCELLED`。如果执行先完成，以原调用通过校验的结果为准。断线后查日志，不推断执行结果。

| 入口 | 取消地址 |
| --- | --- |
| Agent | `/agents/<id>/runs/<run_id>/cancel` |
| Team | `/teams/<id>/runs/<run_id>/cancel` |
| Workflow | `/workflows/<id>/runs/<run_id>/cancel` |

无服务权限返回 401。控制头不成对、标识不一致或 AG-UI 带非空 `forwardedProps` 返回 422。重复启动仍在运行的 ID 返回 409。错误凭证、入口不匹配、尚未开始执行、已结束或不存在的运行统一返回 404。在途重复取消不会再次中断执行。原生表单也支持相同的控制头，保留原生流事件格式。无控制头仍可执行，仅凭 ID 无法取消。

登记表仅属于当前服务进程，结束即清理。默认单进程可直接使用。多进程或多副本需将执行与控制路由至同一进程，不能保证路由时只使用停止接收。外部写入和阻塞调用需要工具自行处理幂等、超时和补偿。

公开入口只支持前台运行。Agent、Team 和 Workflow 的原生表单传入 `background=true` 返回 400。AG-UI 传入 `background: true` 或非空 `resume` 返回 422。直接调用这些组件的 `arun(..., background=True)` 会抛出 `ValueError`。拒绝发生在模型、工具和步骤执行前。

`ValidatedWorkflow` 的 `db` 默认为 `None`。显式绑定 Agno 会话库后，普通请求、步骤流和原生表单的 Workflow 副本复用该库。Agno 可能保存输入、输出与步骤内容，接入前须核对访问权限、保留期限和数据范围。会话存储不会启用后台执行或断点恢复。跨请求任务见[单次运行与后台任务](../documents/Agent开发操作手册.md#单次运行与后台任务)。

升级依赖或迁移上传接口前后，用[迁移验收](../tests/README.md#迁移验收)比较 multipart 声明。用 `uv run --locked pytest -q tests/test_multipart.py` 核对原生 Agent 和 Team 的文件字段、实际传入的文件和拒绝路径。脚手架不默认创建上传接口或文件存储。

### 输出校验与失败处理

注册时检查普通与流式实例的 ID、输出模型和路由是否冲突。公开入口的 Pydantic 序列化 Schema 和实际输出都须为 JSON 对象。递归对象可用，根节点为列表或标量时会被拒绝。执行器用 `jsonschema-rs` 离线校验最终交付的对象，按模型复用校验器。自定义序列化器也必须满足公开契约，包括必填字段、类型、取值范围和模型声明的额外字段限制。校验失败记录 `OUTPUT_VALIDATION_FAILED`，不记录响应原文。

本地模型先使用输入字段名或字符串校验别名供 Agno 解析。所有 HTTP 入口按 `model_dump(mode="json", by_alias=True)` 返回公开字段，保留默认值和显式空值。前端契约、页面预期和评测数据使用序列化后的字段名。长编号请声明为字符串，调试台拒绝绝对值超过 `9007199254740991` 的数值。Python 内部组合调用仍可访问 Pydantic 模型属性。

AG-UI 校验实际文本分片拼出的对象和上游完成事件。两者不一致、缺少文本、根节点为数组或数值无法表示为标准 JSON 时，流以错误结束。仅含必填字符串且无需格式转换的输出可直传分片。涉及数值、嵌套对象、默认字段、别名、字符串规范化、自定义校验器或序列化器的模型，以及输入输出 Schema 不同的模型，在校验通过后一次发送完整对象。直传内容与最终对象不一致时，流以错误结束。客户端应在收到完成事件后使用结果。

| 入口 | 成功条件 | 模型异常或输出不合规 |
| --- | --- | --- |
| 平台 JSON | 返回符合模型的对象 | HTTP 502，`detail.code` 为 `<id>_failed` |
| 原生表单 `stream=false` | `status=COMPLETED`，`content` 为合规对象 | Agent 和 Team 返回 502。Agno 的 Workflow 路由将运行异常转成 500 |
| 原生流 | `RunCompleted`、`TeamRunCompleted` 或 `WorkflowCompleted` | `RunError`、`TeamRunError` 或 `WorkflowError` |
| AG-UI 与步骤流 | 收到 `RUN_FINISHED` 后解析完整 JSON | 收到 `RUN_ERROR` 或流中断时丢弃片段 |

Agent 和 Team 设置 `stream_events=false` 时只保留原生内容或错误事件。平台 AG-UI 复用 Agno 的事件转换。平台 AG-UI 和步骤流均由 FastAPI 分帧，空闲约 15 秒发送一条 `: ping` 注释。Nginx 关闭缓冲、压缩和上游重试，读取空闲时限为 120 秒。心跳不延长执行总时限。所有流的 HTTP 200 仅表示已建立连接。

AG-UI 请求的 `runId`、`threadId` 均须包含非空白字符，缺失或空白在执行前返回 422。`RUN_STARTED`、`RUN_FINISHED` 必须回传请求的 `runId`、`threadId`。每条消息以 `TEXT_MESSAGE_START` 开始，分片和 `TEXT_MESSAGE_END` 必须携带相同的 `messageId`。未启用取消时仍须核对标识。

步骤流的 `STEP_STARTED` 与 `STEP_FINISHED` 携带相同的 `stepId` 和 `stepName`。每次运行按开始顺序分配 `s1`、`s2` 等标识，同名并行步骤和循环中的每次执行都有独立编号。每次运行重新编号，日志联查还需 `run_id`。名称使用不含业务数据的静态标签。首尾运行 ID 必须一致。所有步骤结束后用唯一的 `TEXT_MESSAGE_CONTENT` 发送结果，再发送 `RUN_FINISHED`。服务端对照 Agno 最终结果中实际执行的叶子步骤，按原始步骤 ID 核对完成次数。跳过的分支不计入，并行无需按开始顺序结束。步骤缺失、重复或不匹配时流不能成功。原生接口保留 Agno 标识。

平台按请求复制工作流。[执行器](app/workflows/runner.py)补齐 Agno 2.5.5 复制时遗漏的 `Condition.else_steps`。条件为假时执行声明的备用步骤，未声明则跳过。

Agno 2.5.5 复制步骤时还可能丢失人工介入和错误策略。注册表检查声明的步骤及嵌套分支，出现 `requires_confirmation`、`requires_user_input`、相应的 `@pause` 或非默认 `on_error` 时以 `ENTRY_WORKFLOW_UNSUPPORTED` 阻止启动。涉及审批的操作需先落实独立的授权与恢复流程。若 Agno 仅在最终结果中标明某步失败，平台按内部标识关联已开始的步骤，在日志和追踪中记录失败，向客户端发送 `RUN_ERROR`，不补造 `STEP_FINISHED`。

`AGENT_RUN_TIMEOUT_SECONDS` 是可选的 HTTP POST 执行总时限。开发和测试默认关闭，生产默认 90 秒，显式设为 `off` 可关闭。超时后尚未发响应头时返回 504 和 `X-Error-Code: RUN_TIMEOUT`，已建立的事件流发送对应错误事件。

等待资源、模型重试、Team 委派和 Workflow 并行步骤共用上述时限。同步步骤可能阻塞事件循环，导致心跳和超时通知延迟。公开 Workflow 在每个顶层步骤开始前复查截止时间，防止阻塞步骤迟到后继续启动下一步。执行器丢弃迟到结果并记录 `RUN_TIMEOUT`。

普通步骤的重试、跳过、停止或补偿由接入项目按[用户确认的策略](../documents/Agent开发操作手册.md#步骤失败与重试)实现。已启动的步骤、嵌套编排和外部系统各自处理超时与写入，平台不会自动回滚。

超时、取消或失败时，执行器取消本次运行中尚未结束的异步任务，等它们清理后再汇总。工具应在 `finally` 释放资源，并继续传递 `CancelledError`。阻塞调用和收尾可能增加实际耗时。外部 I/O 和跨进程任务仍要单独设置超时，已完成的写入需由业务处理幂等与补偿。

每个 Agent 或 Team 分别使用 `tool_call_limit`，默认 8。一次广播委派计入协调器，成员执行的工具分别计入成员。工具超限后 Agno 会拒绝该次调用，模型仍可继续生成。按[手册](../documents/Agent开发操作手册.md#按需接入工具与技能)声明参数约束和授权条件，按[运行指标](../documents/日志与可观测性规范.md#如何读运行指标)核对整次运行的模型轮数、工具执行与超限拒绝次数。

Azure 适配器保留严格对象结构，将长度、数值范围、正则等约束留给本地 Pydantic 校验。字段名、嵌套对象和引用保持不变。选择支持[结构化输出](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/structured-outputs#unsupported-type-specific-keywords)的部署，按[生产验收步骤](../documents/Agent开发操作手册.md#生产配置与离线交付)实测模型。

OpenAI 兼容模式通过 Agno `OpenAILike` 调用 `POST /chat/completions`，使用 Bearer 鉴权和 `response_format.type=json_object`。Agno 在系统消息中添加输出字段说明。普通响应和流式最终结果均由 Pydantic 校验。配置与调试见[接入步骤](../documents/Agent开发操作手册.md#接入-openai-兼容接口)。

## 运行日志

通过 `python -m app.main` 启动时，`service.listening` 表示监听地址已绑定，`service.ready` 表示应用初始化完成。端口冲突会记录 `PORT_IN_USE` 并退出。外部 ASGI 启动器自行管理监听，联调或部署时仍应通过 `/api/health` 检查可用性。

用响应头 `X-Correlation-ID` 查找相同 `correlation_id` 的 JSON 事件。出现 5xx 时先找 `http.request.failed`。若已进入执行器，再看 `run.finished` 的执行结果、错误码、耗时和用量。组合调用只记录一次顶层运行。正常探针默认使用 DEBUG 级别，可设置 `AGENT_LOG_HEALTH_CHECKS=true` 切到 INFO。

[文件日志](app/core/log_files.py)默认写到 `/opt/logs/{appname}/{yyyy-MM-dd}-{序号}.log`，UTC 日切或 20 MiB 滚动，序号从 0 开始。每个请求及模型耗时都写文件，控制台单独按级别过滤。本机并行运行时用 `AGENT_LOG_ROOT` 为各实例指定独立可写目录。Compose 按环境挂载 `backend/logs/app/<环境>/`。查看器按应用名和当前环境过滤，避免混读历史记录。`asyncio.create_task` 继承请求上下文，每个任务单独生成 `task_id`。Azure 和 OpenAI 兼容模型逐轮传递 `X-Correlation-ID`。其他受信任的 HTTP 调用使用 [external_api](app/core/observability.py) 返回的关联头，在上下文中调用 `response.raise_for_status()`。错误仅记固定依赖名称、类型、耗时和可用的状态码。

独立令牌 `AGENT_TRACE_API_KEY` 配合 `AGENT_LOG_VIEWER_ENABLED=true` 可查应用日志。启用元数据采集后配合 `AGENT_TRACE_OVERVIEW_ENABLED=true` 可查看[运行概览和时间轴](../documents/日志与可观测性规范.md#追踪查看页)。这两项查看功能都独立于运行调试，无需开启内容采集。空项目可查日志和已有元数据，不会为查询新建数据库。

设置 `AGENT_LOG_LEVEL=DEBUG` 可在控制台查看模型、工具和步骤明细。开发与测试环境默认开启元数据追踪。生产环境按需在所选 `.env` 设置 `AGENT_TRACE_ENABLED=true` 并重启。在 `backend/` 运行 `uv run --locked python -m app.core.trace_report` 查看最近 100 次已采样运行。追加 `--by-protocol --by-stage` 按协议查看[各阶段耗时与模型用量](../documents/日志与可观测性规范.md#本机追踪与查询)，或单独使用 `--correlation-id=请求关联ID` 查看一次运行。

追加 `--list --outcome error` 查失败记录，或用 `--list --sort slowest` 查最慢的运行。用 `--trace-id` 复查明细。可选的 `AGENT_REVISION` 和 `AGENT_CONFIG_REVISION` 随当前应用写入生命周期日志、请求日志和公开运行的根 Span。用 `--by-revision` 做[版本对照](../documents/日志与可观测性规范.md#版本对照)，未标记的版本保持未知。

[追踪模块](app/core/tracing.py)为每次公开运行生成 Trace ID，元数据和内容级记录按同一 ID 采样。`service.ready` 的 `trace_enabled` 和 `content_trace_enabled` 分别表示元数据与内容采集状态。执行器在校验和统计完成后写入根环节，按 `run.finished` 区分最终结果和中间环节错误。既无公开入口也无普通 `/api/` 路由、总开关关闭或采样率为 0 时不建库。服务使用独立 Provider，检测到宿主的全局 Provider 或 Agno 插桩时停用本服务的内容采集，不替换或卸载宿主组件。详见[日志与可观测性规范](../documents/日志与可观测性规范.md)和[存储回归用例](tests/test_tracing.py)。

在总开关开启时，设置 `AGENT_CONTENT_TRACE_ENABLED=true` 才会启用[内容级追踪](../documents/日志与可观测性规范.md#内容级追踪)，保存提示词、模型输出和工具入参与结果。锁定的 OpenInference Agno 插桩为 Agent、Team、Workflow、模型和工具生成带输入输出的 Span。设置独立的 `AGENT_TRACE_API_KEY` 后，由[追踪接口](app/api/traces.py)沿用 Agno 的 `GET /traces`、`GET /traces/{trace_id}` 和 `GET /trace_session_stats` 路径提供查询，`GET /api/v1/traces/lookup` 和 `GET /api/v1/traces/usage` 返回并入的运行指标。控制台以 `GET /api/v1/traces/summaries` 分页查摘要，选择追踪后再查调用树。原生 `GET /traces` 仍可能包含输入。设置 `AGENT_TRACE_DB_URL` 时写入 PostgreSQL，否则写入 `logs/traces/<环境>-content.db`。平台在导出前剔除已配置的凭据。内容库连接失败、表结构不兼容或宿主已有插桩时，已开放的查询接口返回 503，其余接口照常可用，见[内容级追踪用例](tests/test_content_tracing.py)。

追踪库不注册到 AgentOS。业务单独绑定会话库可以开放相应的原生历史和指标接口，追踪查询始终只从独立内容库读取，使用查看令牌。

## 测试分包

`tests/` 保存 pytest 用例与隔离夹具。`app/` 只存正式实现，禁止测试导入和为断言增加业务分支。跨端验收从根目录的[平台测试工作包](../tests/README.md)运行。越界操作须先弹窗并获用户单次同意。

从 `backend/` 指定 `tests/` 下的文件或用例，pytest 会加载 [tests/pytest.ini](tests/pytest.ini)，自动启用异步用例。需要分支覆盖统计时使用 `uv run --locked pytest -q --cov --cov-report=term-missing tests/test_registry.py`。该命令按 [tests/.coveragerc](tests/.coveragerc) 统计 `app/`，结果只代表所选用例。IDE 工作目录设为 `backend/`，必要时显式传 `-c tests/pytest.ini`。

后端测试用 [probe.py](tests/probe.py) 的 `agui(text)` 构造请求，按需指定 `run_id` 和 `thread_id`，用 `events(response)` 检查 HTTP 状态、事件流类型并读取分片。修改环境和资源时核对[环境与配置](../README.md#3-环境与配置)和[资源交付范围](../README.md#资源交付范围)。

### 按修改选测试

只选受影响的文件。业务入口另跑 `tests/entries/` 中对应的用例。生产启动测试只用隔离配置和模拟传输。

| 修改 | 命令 |
| --- | --- |
| 配置读取与选择 | `uv run --locked pytest -q tests/test_config.py` |
| Team、Workflow、混合编排与本地工具执行效果 | `uv run --locked pytest -q tests/test_composition.py` |
| 时间预算、工具与技能 | `uv run --locked pytest -q tests/test_harness.py tests/test_capabilities.py` |
| 原生文件上传与 OpenAPI | `uv run --locked pytest -q tests/test_multipart.py`，迁移时[比较两个版本](../tests/README.md#迁移验收) |
| 运行标识、受控取消与并发隔离 | `uv run --locked pytest -q tests/test_control.py` |
| 入口注册、跨协议字段映射、路由冲突、普通与流式实例一致性 | `uv run --locked pytest -q tests/test_registry.py` |
| 输入输出、公共工厂和模型适配 | `uv run --locked pytest -q tests/test_agent.py` |
| 空项目、接口、公共鉴权、流式失败和文档 | `uv run --locked pytest -q tests/test_http.py` |
| 运行日志、SDK 诊断与本机追踪 | `uv run --locked pytest -q tests/test_observability.py tests/test_diagnostics.py tests/test_tracing.py`，按影响补验请求、编排和模型适配 |
| 内容级追踪、追踪查询接口与凭据剔除 | `uv run --locked pytest -q tests/test_content_tracing.py` |
| Azure SDK 和生产启动 | `uv run --locked pytest -q tests/test_azure.py`，仅模拟传输 |
| OpenAI 兼容接口和生产启动 | `uv run --locked pytest -q tests/test_openai.py`，仅模拟传输 |
| 本地生产构建的静态页面 | 先在 `../frontend` 执行 `pnpm install --frozen-lockfile` 和 `pnpm run build`，回到此目录执行 `uv run --locked pytest -q tests/test_ui_assets.py` |

静态页面检查覆盖首页、`/console/` 深链接、`/app/` 预留页面、`/home` 兼容跳转、分块加载以及缺失资源与接口的 404。无前端构建产物时保留 AgentOS 的根接口及其鉴权。
