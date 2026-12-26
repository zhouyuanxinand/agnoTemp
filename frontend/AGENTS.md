# 前端协作规范 · Ant Design 6

先读取[根规范](../AGENTS.md)，再按本文件执行。若客户端只加载了当前目录，先从仓库根目录打开项目。从 `frontend/` 执行命令，分包示例见 [README](README.md)。

## 技术边界

涉及组件选型、页面设计或 Agent 结果呈现时，按[前端选型与视觉规范](../.agents/skills/agno-frontend-design/SKILL.md)查阅相关参考资料。以当前依赖、类型和主题为准，按需引入新组件。

- 先按[需求确认流程](../AGENTS.md#先分析需求再确认方案)选择需要的页面能力。服务端 `GET /api/v1/catalog` 决定可运行入口。空清单显示接入指引、健康状态和刷新按钮，不渲染运行表单或注册演示数据。
- Agent、Team、Workflow 共用通用调试台。定制展示按 [ID 规范](../README.md#agent-id)选择 `src/features/<id>.feature.tsx` 或 `src/features/<id>/index.tsx`。用 `Map` 按 ID 保存草稿，避免与原型属性重名。
- React 函数组件、TypeScript 严格模式、Ant Design 6、Vite。使用 `pnpm install --frozen-lockfile` 复现锁文件，pnpm 版本由 `packageManager` 字段固定。新增依赖同步 `package.json` 和 `pnpm-lock.yaml`。不要在页面引入第二套 UI 框架、CDN 脚本或独立的 DOM 渲染流程。
- `src/app/App.tsx` 集中配置 `ConfigProvider`、简体中文和 Ant Design `App` 上下文。用 `App.useApp()` 发出消息。颜色、圆角、控件尺寸优先使用 `src/app/theme.ts` 的 token。组件 API 以已安装的 6.x 类型声明和[迁移指南](https://ant.design/docs/react/migration-v6-cn/)为准。
- `src/pages/` 编排业务流程，`src/components/` 放可复用视图，`src/hooks/` 管理连接、取消、竞态和运行状态。定制组件定义契约、默认输入与结果视图，使用 `export default defineAgent(...)`。工厂校验 ID 格式和保留字。自动注册只接收工厂返回的原始定义，校验文件名或目录与 ID 一致、接口地址无冲突。定制地址时与后端注册表、平台验收样例同步。
- [页面入口](index.html)保留 `application-name` 和 `#root`。平台描述不列举具体 Agent。业务名称和结果文案分别由 Agent 用例和[页面样例](tests/previewCases.ts)验证。
- 展示名称可以重复，入口选择、草稿和自动验收按 ID 定位。通用页面与定制页面都要验证清单中的两条接口路径。自定义路径使用原文，在 HTTP 传输和代理匹配时编码。
- API 地址用同源路径，优先使用 `/api/<id>`。其他前缀按[自定义接口代理](README.md#自定义接口代理)同步 `vite.config.ts` 的 `agentProxyPrefixes`、后端和联调用例。开发与预览共用代理，部署由 Nginx 代理。保留 `/home/` 基路径、入口资源名和分块加载。`frontend/.env` 仅配置本地端口与可信代理，额外路由要同步部署配置。迁移已有页面先留存[类型检查与截图基线](../documents/Agent开发操作手册.md#类型与页面基线)。

## 契约与交互

- 将网络响应视为 `unknown`。先用 Zod 严格校验，再交给类型化结果组件。字段名使用后端的序列化别名，核对枚举、类型、空值和默认值。通用页面同样需要 `previewCases`，用[当前项目联调](../tests/README.md#本地复现-github-actions)比对真实清单。避免 `any`、非必要类型断言或关闭编译检查。
- 使用 `fetch` 与 `AbortController`。按 UTF-8 字节流和 SSE 空行解码，按顺序拼接 `delta`。校验运行和线程标识、AG-UI 消息边界和 Workflow 步骤配对。缺少开始或完成事件、解析失败、`RUN_ERROR`、已取消请求均不得展示为成功。禁止展示或复制未经校验的片段。
- 从清单声明读取[连接能力与时限](README.md#入口能力与连接)。心跳只刷新空闲等待，不增加业务事件。运行和等待取消时禁用刷新入口。无 `RUN_TIMEOUT` 标记的 504 和浏览器超时都提示结果未确认，禁止自动重发。复制诊断只从标识、状态、计时和计数白名单取值。
- 令牌仅存在页面内存并放入 `Authorization`。禁止写入前端环境变量、地址、日志、浏览器持久存储或示例。用户正文与模型结果以文本展示，不使用 `dangerouslySetInnerHTML`。
- 按[运行控制契约](../backend/README.md#单次运行控制)区分请求 ID、运行 ID 和 AG-UI 线程 ID。控制凭证只保留在当前请求闭包中。收到 202 继续等原请求，停止接收时隔离迟到响应。切到 AG-UI 时提醒附加参数仅保存在草稿中。「请求示例」只用基础示例，禁止读取实际草稿或凭据。
- 修改请求逻辑时覆盖内网 HTTP 缺少 `randomUUID` 的情形。默认正文、「填入示例」和手动输入共用[文本处理](src/api/protocol.ts)，按 LF 换行计数与提交。定制预览在组件联调中按 DOM 顺序读取行内文本，用浏览器核对实际可见行、连续空格与 JSON。
- [运行诊断](../documents/日志与可观测性规范.md#调试台运行诊断)仅保留本次请求的元数据。区分 HTTP 状态、客户端校验和服务端结果。遇到 5xx 先提示核对请求失败日志，进入执行器后才会有运行日志。关联 ID 和网关 ID 按各自格式校验，查询命令仅使用环境枚举和关联 ID。禁止自动查询元数据追踪库、展示原始异常或把流分片放进事件列表。新增事件类型时核对脱敏、长流和取消场景。
- [追踪查看页](../documents/日志与可观测性规范.md#追踪查看页)只在用户打开后请求追踪接口，运行诊断和复制内容仍不包含追踪中的输入输出。响应一律经 Zod 校验，校验失败时给出固定提示，不展示原始内容。令牌只放在请求头，追踪数据不写入浏览器存储。切换视图不得中断进行中的运行。查看令牌只随追踪请求发送。追踪 401 清空查看状态，保留业务连接。区分没有用量记录和用量查询失败。 按清单分别识别应用日志、元数据与内容权限。原始 JSON 仅展示服务端已脱敏的行。日志日期用 UTC，按请求 ID 或追踪 ID 联查。缺失计时和用量保持未知。
- 处理等待、空输入、离线重试、鉴权、超长、运行中、停止、异常及成功状态。表单提供关联标签，图标按钮提供可访问名称。核对键盘操作、中文输入法、窄屏、长文本及错误反馈。

## 测试边界

每个公开入口在 [previewCases.ts](tests/previewCases.ts) 中提供独立预期。通用页面填写完整 JSON 对象，按文本片段检查必显与禁显内容。定制组件的首条输入对应默认示例，按完整文本行检查展示。新入口专属的契约和组件测试放在 `tests/entries/` 下，使用 `*.test.ts` 或 `*.test.tsx`，CI 自动运行此目录。涉及允许和拒绝、有无结果等分支时同时覆盖正反例。期望值不得从业务组件或接口响应自动生成。

`*.test.ts(x)`、`*.spec.ts(x)`、DOM 模拟、测试数据和测试专用配置只放在 `frontend/tests/`。平台验收由根目录 `tests/` 编排。`src/` 不得导入测试模块、Vitest 或 Testing Library，不添加测试专用组件和模拟响应。`vite.config.ts` 与根 `tsconfig.json` 仅服务于正式应用，测试配置独立放在 [tests/vitest.config.ts](tests/vitest.config.ts) 和 [tests/tsconfig.json](tests/tsconfig.json)。

越界时按[根规范](../AGENTS.md#测试隔离与越界确认)暂停并弹窗确认，未获本次同意不执行。

## 定向验证

| 修改 | 命令 |
| --- | --- |
| 用例与测试配置 | `pnpm run typecheck:tests`，再选对应 Vitest 文件。测试同样启用 `noUncheckedIndexedAccess`，访问查找结果或解构出的数组项前先确认存在 |
| SSE、分片和错误事件 | `pnpm test tests/stream.test.ts` |
| 新增字段、枚举、请求形状 | `pnpm test tests/contracts.test.ts` |
| 开发端口、预览与代理分流 | `pnpm test tests/proxy.test.ts tests/agents.test.ts` |
| 新增业务包、默认排序与接口地址 | `pnpm test tests/agents.test.ts` |
| 页面、选项、取消、令牌 | `pnpm test tests/Workbench.test.tsx` |
| 本机真实接口联调 | 指定 `AGENT_TEST_PORT` 后执行 `pnpm test tests/Workbench.live.test.tsx`，仅连接免令牌的 local 服务。空项目验证接入指引，注册后验证各入口的两种调用 |
| 部署页面与 Agent 列表 | 按[本机平台验收](../tests/README.md#本机平台验收)准备浏览器，在根目录执行 `uv run python -m tests platform --port <宿主端口> --check-page`，逐个核对真实页面上的两种调用 |
| 入口、依赖、类型或构建配置 | `pnpm run build`，包含 `pnpm run typecheck`，再从根目录检验部署后的五个静态资源和页面 |

pnpm 与 npm 传参不同：`--` 及其后的内容会被拼接到脚本字符串末尾，使过滤失效。指定测试文件时直接写文件名（如上表），不加 `--`。

[Vitest 默认在 Node 中运行](tests/vitest.config.ts)。用 Testing Library 渲染组件或访问 DOM 时，文件首行写 `// @vitest-environment jsdom`，可参考[调试台用例](tests/Workbench.test.tsx)。纯契约测试沿用 Node。没有设置 `AGENT_TEST_PORT` 时联调用例会跳过。交付时说明是否另做了真实浏览器和移动端视觉验收。
