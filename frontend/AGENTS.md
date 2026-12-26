# 前端协作规范 · Ant Design 6

先读取[根规范](../AGENTS.md)，再按本文件执行。若客户端只加载了当前目录，先从仓库根目录打开项目。从 `frontend/` 执行命令，分包示例见 [README](README.md)。

## 技术边界

涉及组件选型、页面设计或 Agent 结果呈现时，按[前端选型与视觉规范](../.agents/skills/agno-frontend-design/SKILL.md)查阅相关参考资料。以当前依赖、类型和主题为准，按需引入新组件。

- 按[确认范围](../AGENTS.md#先分析需求再确认方案)开发。以 `GET /api/v1/catalog` 为准，空清单只显示接入指引、健康状态和刷新按钮，不加演示数据。Agent、Team、Workflow 复用调试台。按 [ID](../README.md#agent-id) 选择入口、保存草稿和验收，允许重名，草稿用 `Map`。
- React 函数组件、TypeScript 严格模式、Ant Design 6、Vite。用 `pnpm install --frozen-lockfile` 和项目锁定的 pnpm。依赖变化同步清单与锁文件。禁用第二套 UI 框架、CDN 脚本和独立 DOM 渲染流程。
- 在 [App.tsx](src/app/App.tsx) 集中配置简体中文和 Ant Design 上下文，消息用 `App.useApp()`，优先使用[主题](src/app/theme.ts) token。以已安装的 6.x 类型为准。保留 [application-name 和 #root](index.html)，平台文案不绑定特定业务。
- 按[分包说明](README.md)组织页面、组件和运行状态。定制展示用 `export default defineAgent(...)`，文件或目录名与 ID 一致，保留原始定义。与后端同步地址和验收样例，验证清单中的两条路径。
- 按[页面路由](README.md#页面路由)统一声明 History 地址和标题。注册入口沿用 `/api/<id>`，普通接口按领域和资源命名。按[代理说明](README.md#自定义接口代理)同步开发、预览与 Nginx，保留 `/home/` 静态资源基址和分块加载，禁止用页面回退覆盖 API 或缺失资源。路径使用原文，传输与代理匹配时编码。迁移先留[类型与截图基线](../documents/Agent开发操作手册.md#类型与页面基线)。

## 契约与交互

- 网络结果按 `unknown` 处理，用 Zod 严格校验序列化别名、枚举、类型、空值与默认值。避免 `any`、非必要断言和关闭类型检查。正文与结果用文本展示，禁用 `dangerouslySetInnerHTML`。
- 核对[各协议的字段能力](../backend/README.md#协议与请求字段)。切到 AG-UI 提醒附加参数只保留在草稿中。示例只用基础输入，禁止读取实际草稿或凭据。默认、手动与填入示例共用[文本处理](src/api/protocol.ts)，按 LF 换行计数与提交。覆盖内网 HTTP 缺少 `randomUUID` 的情形。
- 使用 `fetch` 与 `AbortController`，按 UTF-8 和 SSE 空行解码，顺序拼接 `delta`。按[连接能力](README.md#入口能力与连接)校验运行、线程、消息和步骤配对，心跳只刷新空闲等待。中断、缺失首尾、错误或未校验的片段不得展示或复制为成功结果。
- 按[运行控制](../backend/README.md#单次运行控制)区分请求和运行 ID，运行或等待取消时禁用刷新。控制凭证仅保留在请求闭包。202 后等待原请求，停止接收时隔离迟到响应。浏览器超时或无 `RUN_TIMEOUT` 的 504 提示结果未确认，禁止自动重发。
- 服务与查看令牌分开，仅存内存、仅发对应请求头。禁止写入地址、环境变量、日志、浏览器存储或示例。[运行诊断](README.md#运行诊断)和复制内容只用本次元数据白名单，区分 HTTP、客户端校验和服务端结果，不展示原始异常。
- [日志与追踪](README.md#追踪查看页)按用户操作查询，分别核对权限。仅展示校验通过的脱敏数据，禁止持久化。查看 401 清空查看状态，保留业务连接。视图切换不中断运行。用 UTC 日期、请求或追踪 ID 联查，区分缺失、查询失败和零值。直接访问观测页只读取清单能力头。验证独立开启、浏览器前进后退、深链接刷新和同一请求 ID 下的多次调用。
- 覆盖空输入、离线重试、鉴权、超长、运行、停止、异常及成功状态。表单关联标签，图标按钮提供可访问名称。核对键盘、中文输入法、窄屏、长文本与错误反馈。

## 测试边界

每个公开入口在 [previewCases.ts](tests/previewCases.ts) 中提供独立预期。通用页面填写完整 JSON 对象，按文本片段检查必显与禁显内容。定制组件的首条输入对应默认示例，按完整文本行检查展示。新入口专属的契约和组件测试放在 `tests/entries/` 下，使用 `*.test.ts` 或 `*.test.tsx`，CI 自动运行此目录。涉及允许和拒绝、有无结果等分支时同时覆盖正反例。期望值不得从业务组件或接口响应自动生成。

`*.test.ts(x)`、`*.spec.ts(x)`、DOM 模拟、测试数据和测试专用配置只放在 `frontend/tests/`。平台验收由根目录 `tests/` 编排。`src/` 不得导入测试模块、Vitest 或 Testing Library，不添加测试专用组件和模拟响应。`vite.config.ts` 与根 `tsconfig.json` 仅服务于正式应用，测试配置独立放在 [tests/vitest.config.ts](tests/vitest.config.ts) 和 [tests/tsconfig.json](tests/tsconfig.json)。

越界时按[根规范](../AGENTS.md#测试隔离与越界确认)暂停并弹窗确认，未获本次同意不执行。

## 定向验证

按[定向检查](README.md#定向检查)选择测试和构建命令。改测试后执行 `pnpm run typecheck:tests`，指定 Vitest 文件时不加 `--`。区分组件、真实接口与浏览器验收，报告移动端与视觉检查范围。
