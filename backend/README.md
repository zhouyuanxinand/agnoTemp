# 后端分包与运行路径

从仓库根执行 `cd backend`。开发配置默认是 `dev + local`，不依赖前端构建、数据库或模型密钥。

```sh
uv sync --locked
uv run --locked python -m app.main
```

打开 [健康检查](http://127.0.0.1:7777/api/health)、[公开入口](http://127.0.0.1:7777/api/v1/catalog) 或 [接口文档](http://127.0.0.1:7777/docs)。需要热更新时，停止上面的进程并执行 `uv run --locked uvicorn app.main:app --reload --host 127.0.0.1 --port 7777 --no-access-log`。编辑提示词或 YAML 后重启进程。

业务代码使用 [load_settings()](app/core/config.py) 按[配置加载顺序](../README.md#后端加载顺序)读取默认值。探针日志、追踪开关和采样率统一在 [application.yml](app/resources/application.yml) 定义。直接构造 `Settings` 时须传入 `log_health_checks`、`trace_enabled`、`trace_sample_rate`。

## 请求路径

| 入口 | 职责 |
| --- | --- |
| [app/main.py](app/main.py) | 读取配置，设置日志，启动 Uvicorn |
| [app/application.py](app/application.py) | 组装 FastAPI、鉴权中间件、静态页面和按需启用的 AgentOS |
| [app/api/routes.py](app/api/routes.py) | 健康检查、入口清单、按请求类型生成 JSON 路由和错误响应 |
| [app/api/middleware.py](app/api/middleware.py) | 服务鉴权、请求标识、表单与 AG-UI 正文检查、HTTP 访问日志与异常响应 |
| [app/api/control.py](app/api/control.py) | 单次运行登记、凭证检查与取消 |
| [app/api/events.py](app/api/events.py) | 复用 Agno AG-UI 编码，提供 Workflow 步骤流 |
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
| [app/core/](app/core/) | 环境与配置校验、日志字段与脱敏、本机追踪和[只读查询](app/core/trace_report.py) |

空项目由 FastAPI 提供 `/api/health`、`/health`、`/api/v1/catalog` 和三类原生清单，未开启鉴权时列表返回 `[]`。Agno 2.5.5 要求 AgentOS 至少有一个运行组件或数据库，注册后才创建 AgentOS。开发和测试环境提供 `/docs`、`/openapi.json`。如已有 `frontend/dist/index.html`，后端也能提供 `/home/`。镜像中页面由 Nginx 提供。

### 接入业务包

从[选型指南](../documents/需求分析与架构选型指南.md)选择最简单的合适结构。单文件即可实现一个入口。需要独立提示词或多个模块时再拆包。[注册表](app/registry.py)的 `ENTRIES` 只包含对外公开的定义，不对整个文件系统做自动发现。

| 定义 | 工厂输入与返回 | Agno 原生表单 |
| --- | --- | --- |
| [AgentSpec](app/agents/factory.py) | `factory(model, *, streaming=False)` 返回 `build_structured_agent(...)` | `POST /agents/<id>/runs` |
| [TeamSpec](app/teams/) | `factory(settings, *, streaming=False)` 返回 `build_structured_team(...)` | `POST /teams/<id>/runs` |
| [WorkflowSpec](app/workflows/) | `factory(settings)` 返回 `ValidatedWorkflow(...)`，步骤可包含 Team | `POST /workflows/<id>/runs` |

原生表单显式指定 `message` 和 `stream`。响应保留运行标识、状态、结果和统计，过滤消息历史、工具结果、成员响应和中间产物。平台 JSON 默认使用 `POST /api/<id>`。Agent 与 Team 的 AG-UI 使用 `POST /api/<id>/agui`，输入 `messages`、`threadId` 和 `runId` 等。Workflow 使用 `POST /api/<id>/events`，接收与 JSON 接口相同的请求体。完整示例见[操作手册](../documents/Agent开发操作手册.md)。

平台 JSON 与 Workflow 步骤流接收 `TextRequest`。`request.to_agent_input()` 默认返回去除首尾空白的 `text`。`biz_id` 单独传入 `user_id`，不能作为鉴权依据。添加字段后需[显式映射](../documents/Agent开发操作手册.md#扩展-json-请求字段)，并把请求子类传入入口的 `request`。自定义路径按[前端代理规则](../frontend/README.md#自定义接口代理)同步配置。

平台 JSON 和步骤流的 `text`、原生表单的 `message`、AG-UI 每条用户正文都按去除首尾空白后的 1 至 6000 个 Unicode 码点校验。业务请求继承 `TextRequest` 后可用 `text: str = Field(description=...)` 补充说明，基类仍校验长度并在 OpenAPI 输入模型中声明限制。AG-UI 至少需要一条用户文本消息，同一条消息的多个文本块先按顺序拼接。JSON、步骤流和 AG-UI 传递去除首尾空白的正文，原生表单保留 Agno 收到的原文。非法输入在执行前返回 422 和 `X-Error-Code: INPUT_VALIDATION_FAILED`。

普通调用与 AG-UI 每次请求使用独立组件实例。模型客户端等资源可能被 SDK 复用，不在客户端对象或工具闭包中保存用户数据。

### 单次运行控制

`GET /api/v1/catalog` 返回入口数组，响应禁止缓存。空项目返回 `[]`，不发布运行能力，也不提供取消接口。注册后，清单每项的 `kind`、`protocol`、`json_path` 和 `stream_path` 指明该入口的调用方式。响应头补充服务能力。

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

平台按请求复制工作流。锁定的 Agno 2.5.5 在复制步骤时可能丢失人工介入和错误策略。注册表检查声明的步骤及嵌套分支，出现 `requires_confirmation`、`requires_user_input`、相应的 `@pause` 或非默认 `on_error` 时以 `ENTRY_WORKFLOW_UNSUPPORTED` 阻止启动。涉及审批的操作需先落实独立的授权与恢复流程。若 Agno 仅在最终结果中标明某步失败，平台按内部标识关联已开始的步骤，在日志和追踪中记录失败，向客户端发送 `RUN_ERROR`，不补造 `STEP_FINISHED`。

`AGENT_RUN_TIMEOUT_SECONDS` 是可选的 HTTP POST 执行总时限。开发和测试默认关闭，生产默认 90 秒，显式设为 `off` 可关闭。超时后尚未发响应头时返回 504 和 `X-Error-Code: RUN_TIMEOUT`，已建立的事件流发送对应错误事件。

等待资源、模型重试、Team 委派和 Workflow 并行步骤共用上述时限。同步步骤可能阻塞事件循环，导致心跳和超时通知延迟。公开 Workflow 在每个顶层步骤开始前复查截止时间，防止阻塞步骤迟到后继续启动下一步。执行器丢弃迟到结果并记录 `RUN_TIMEOUT`。

普通步骤的重试、跳过、停止或补偿由接入项目按[用户确认的策略](../documents/Agent开发操作手册.md#步骤失败与重试)实现。已启动的步骤、嵌套编排和外部系统各自处理超时与写入，平台不会自动回滚。

超时、取消或失败时，执行器取消本次运行中尚未结束的异步任务，等它们清理后再汇总。工具应在 `finally` 释放资源，并继续传递 `CancelledError`。阻塞调用和收尾可能增加实际耗时。外部 I/O 和跨进程任务仍要单独设置超时，已完成的写入需由业务处理幂等与补偿。

异步生成器工具请保留宿主的 `observe_run` 收尾路径。Agno 2.5.5 下，如果只用 `RunStats.capture()` 直调 `arun_function_calls`，取消外层任务后，底层生成器仍可能继续运行并迟写。日志中的 `cancelled` 和缺少完成回执都不能证明写入已停止。

本机双生成器测试中，使用 `observe_run` 或通过单 Agent、Team 的 JSON 和 AG-UI 接口取消时，未观察到取消返回后的模拟写入。该验证仅覆盖进程内任务和合成内存写入，实际断网及外部系统的写入结果仍需独立核查。

每个 Agent 或 Team 分别使用 `tool_call_limit`，默认 8。一次广播委派计入协调器，成员执行的工具分别计入成员。按[手册](../documents/Agent开发操作手册.md#按需接入工具与技能)声明参数约束和授权条件，按[运行指标](../documents/日志与可观测性规范.md#如何读运行指标)核对整次调用。

Azure 适配器保留严格对象结构，将长度、数值范围、正则等约束留给本地 Pydantic 校验。字段名、嵌套对象和引用保持不变。选择支持[结构化输出](https://learn.microsoft.com/en-us/azure/foundry/openai/how-to/structured-outputs#unsupported-type-specific-keywords)的部署，按[生产验收步骤](../documents/Agent开发操作手册.md#生产配置与离线交付)实测模型。

OpenAI 兼容模式通过 Agno `OpenAILike` 调用 `POST /chat/completions`，使用 Bearer 鉴权和 `response_format.type=json_object`。Agno 在系统消息中添加输出字段说明。普通响应和流式最终结果均由 Pydantic 校验。配置与调试见[接入步骤](../documents/Agent开发操作手册.md#接入-openai-兼容接口)。

## 整次运行预算

默认只应用原有组件限额和超时。需要跨成员约束时，在业务应用创建后、接收请求前安装[预算中间件](app/harness/budget.py)。额度由服务端指定，不接受模型或请求参数覆盖。

```python
from app.harness.budget import BudgetMiddleware, RunLimits

limits = RunLimits(tools=12, concurrency=3, tokens=24000, per_turn=4000)
app.add_middleware(BudgetMiddleware, limits=limits)
```

独立 Python 调用用 `with limits.activate():` 包围 `await team.arun(...)` 或整个异步消费循环。未填的维度不限，tokens 与 per_turn 一起设置。移除中间件或作用域即可关闭。可另给协调成员绑定 [bounded-investigation](app/skills/bounded-investigation/SKILL.md) 引导优先级和停止重复查询，执行器独立强制限额。

- 每次顶层运行分配一次，子工作流、Team、成员复用。每次进入项目模型适配器的工具执行前扣一次，失败不退。委派也计次，但等待成员时不占并发槽。并发限制覆盖叶子工具与异步生成器消费；叶子工具内再次嵌套启动工具会被拒绝，请用 Team 编排。已进入阻塞线程或外部系统的动作无法撤销。
- 普通和流式每轮模型请求前同步预占 per_turn，不足即停止。按实际输入加输出结算，不重复加缓存和推理分项。缺任一项、失败或中断不退预占额，已知用量更高时补扣。预留应覆盖输入、工具定义及最大输出。若实际超出总额，拒绝继续和成功终态，已发生的费用和已发送的分片无法收回。
- 范围为同一事件循环中经公共执行器和项目 ObservedModel 的异步调用。SDK 内部重试、模型外的普通函数步骤、自定义客户端、第三方工具内部 I/O 不单独扣次。限额约束下一轮准入，无法保证供应商账单硬上限；严格费用控制另需供应端配额。运行日志的工具开始事件可早于实际执行。内部错误码为 TOOL_BUDGET_EXCEEDED、TOKEN_BUDGET_EXCEEDED 或 NESTED_TOOL_LIMIT，对外沿用 RUN_FAILED。

## 按需上下文

按[根目录接入说明](../README.md#skillhub-本地接入)同步后，给 `build_structured_agent` 显式传入 `skill_names=("task-context",)`，按需再加入 `"bounded-investigation"`。默认空绑定。Team 由成员 Agent 各自绑定，`build_structured_team` 不接收 `skill_names`。Agno 2.5.5 在宿主加载本地文件，模型提示仅列出绑定名称及描述，正文通过 `get_skill_instructions` 获取。运行期目录只接收 `SKILL.md`。工具、分页、历史归属与限额要另行配置，技能说明不会打开任何权限。

默认不保存历史也不注册分页工具。按需给 `build_structured_agent` 传入 `tools=(lookup, recall_history)`、`paged_context=True` 和 `skill_names=("task-context",)`。只要分页时省去 `recall_history`。运行时 [Skill](app/skills/task-context/SKILL.md) 提供取证指引，实际隔离和压缩由[工具适配器](app/tools/context.py)执行。离线模型需自行决定何时调用工具，见[多轮用例](tests/test_task_context.py)。

```python
from agno.agent import Agent
from app.tools.context import BriefHistory, recall_history, summarize_rows

history = BriefHistory(("status", "alarm"), ttl_seconds=900)

async def lookup(agent: Agent) -> str:
    """读取当前授权范围内的报警摘要。"""
    rows = await authorized_rows()  # 业务侧查权限并过滤
    return await summarize_rows(agent, rows, fields=("code", "level"),
                                key_facts={"urgent": sum(r["level"] == 1 for r in rows)})

# 业务服务在验证用户、租户和会话归属后包围完整执行，流式时在范围内消费完。
with history.bind(principal=trusted_subject, session=owned_session, component=reader.id):
    response = await reader.arun(question)
    history.remember("维修进度", verified_record)  # 独立核实后更新，不自动存模型输出
```

每次运行最多 4 份结果、每份 1000 行，每页 5 行，仅创建查询的 Agent 实例可读。Agno 在后续轮次压缩旧页，保留业务摘要和最近一批分页。只投影允许交给模型的短标量，最多 12 列，每值 256 字符。业务端必须自行筛掉敏感列、检查关键事实并限制最终可返回字段，原始查询及授权凭据不得传给模型。此能力不改变普通工具的返回值。

跨请求按主体、会话、组件和精确主题取最近一份核实摘要，默认进程内最多 128 份，过期后读写时清理。不要从请求自报的 biz_id、threadId 直接绑定身份。无绑定、主题缺失、过期、超量或句柄不可读时返回 available=false，要求补充或重新授权查询。非法投影拒绝处理。重启不恢复，日志和追踪不作为记忆。撤销时停止绑定，去掉上述工具、选项与技能并重启。显式点名但缺少技能文件会阻止装配。

## 运行日志

通过 `python -m app.main` 启动时，`service.listening` 表示监听地址已绑定，`service.ready` 表示应用初始化完成。端口冲突会记录 `PORT_IN_USE` 并退出。外部 ASGI 启动器自行管理监听，联调或部署时仍应通过 `/api/health` 检查可用性。

用响应头 `X-Correlation-ID` 查找相同 `correlation_id` 的 JSON 事件。出现 5xx 时先找 `http.request.failed`。若已进入执行器，再看 `run.finished` 的执行结果、错误码、耗时和用量。组合调用只记录一次顶层运行。正常探针默认使用 DEBUG 级别，可设置 `AGENT_LOG_HEALTH_CHECKS=true` 切到 INFO。

设置 `AGENT_LOG_LEVEL=DEBUG` 可查看模型、工具和步骤明细。需要本机追踪时，在所选环境的 `.env` 配置 `AGENT_TRACE_ENABLED=true`，重启服务并执行已注册的入口。运行 `uv run --locked python -m app.core.trace_report` 查看最近 100 次已采样运行。追加 `--by-protocol --by-stage` 按协议查看[各阶段耗时与模型用量](../documents/日志与可观测性规范.md#本机追踪与查询)，或单独使用 `--correlation-id=请求关联ID` 查看一次运行。

[追踪模块](app/core/tracing.py)独立管理 Agno SQLite 存储。默认关闭，空注册表或采样率为 0 时不建库。首次流式执行遇到已启用的进程级 Agno 自动插桩时，会停用该插桩并告警，保留宿主的 OpenTelemetry Provider 和平台本机追踪。详见[日志与可观测性规范](../documents/日志与可观测性规范.md)和[存储回归用例](tests/test_tracing.py)。

本机追踪库不注册到 AgentOS。AgentOS 没有可查询的数据库时，服务和 OpenAPI 均不提供原生追踪与指标路由。项目自行接入 AgentOS 数据库后，保留框架的原生路由，发布前需核对鉴权和数据范围。

## 测试分包

`tests/` 保存 pytest 用例与隔离夹具。`app/` 只存正式实现，禁止测试导入和为断言增加业务分支。跨端验收从根目录的[平台测试工作包](../tests/README.md)运行。越界操作须先弹窗并获用户单次同意。

从 `backend/` 指定 `tests/` 下的文件或用例，pytest 会加载 [tests/pytest.ini](tests/pytest.ini)，自动启用异步用例。需要分支覆盖统计时使用 `uv run --locked pytest -q --cov --cov-report=term-missing tests/test_registry.py`。该命令按 [tests/.coveragerc](tests/.coveragerc) 统计 `app/`，结果只代表所选用例。IDE 工作目录设为 `backend/`，必要时显式传 `-c tests/pytest.ini`。

- 验证空项目、鉴权和错误处理时执行 `uv run --locked pytest -q tests/test_http.py`。
- 修改工厂、注册或模型适配时按 [Agno 规范](AGENTS.md#按修改选测试)选文件。后端测试用 [probe.py](tests/probe.py) 的 `agui(text)` 构造请求，按需指定 `run_id` 和 `thread_id`，用 `events(response)` 检查 HTTP 状态、事件流类型并读取分片。
- 在 `frontend/` 完成 `pnpm install --frozen-lockfile` 和 `pnpm run build`，回到 `backend/` 运行 `uv run --locked pytest -q tests/test_ui_assets.py`。确认 `/home` 跳转到 `/home/index.html`，`/home/` 提供相同页面，脚本和样式均可加载。
- 修改环境和资源时核对[环境与配置](../README.md#3-环境与配置)和[资源交付范围](../README.md#资源交付范围)。环境文件中包含真实值时不可提交。
