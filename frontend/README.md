# 前端分包与调试入口

本机开发需安装 uv 与 Python 3.13，用于执行边界检查。从仓库根执行 `cd frontend`，使用 Node.js `^22.22.2` 或 `^24.15.0`，并用 `corepack enable pnpm` 启用 `packageManager` 字段固定的 pnpm。先按[后端说明](../backend/README.md)启动本地服务，再运行以下命令。

```sh
pnpm install --frozen-lockfile
pnpm run dev
```

打开 [服务首页](http://127.0.0.1:5173/)。后端默认地址是 `http://127.0.0.1:7777`。复制 [.env.example](.env.example) 为 `.env`。按需修改 `API_PROXY_TARGET`、`AGENT_DEV_PORT`（默认 5173）和 `AGENT_PREVIEW_PORT`（默认 4173），重启 Vite。端口须为 1 至 65535 的整数，冲突时启动失败。也可以临时用 `pnpm run dev --port 5174` 或 `pnpm run preview --port 4174` 覆盖。启动时报 `EACCES` 且端口上没有其他程序时，见 [Windows 端口被系统保留](#windows-端口被系统保留)。并行调试时[核对独立后端端口](../documents/Agent开发操作手册.md#5-开发和测试)。

## 页面路由

在 [routes.ts](src/app/routes.ts) 集中维护页面路径、标题和可分享的定位参数。浏览器按 History 导航，支持直接打开、刷新、后退与前进。新业务页面放在 `/app/<资源>`，路径段使用小写英文和连字符，组件按职责使用 PascalCase。零业务版本不注册示例页面。页面清单见[页面与接口命名](../README.md#页面与接口命名)。

- 首页和独立观测页先检查健康状态，再用 `HEAD /api/v1/catalog` 读取能力。开启服务鉴权时仍需服务令牌。只有访问已开启的 [运行调试](http://127.0.0.1:5173/console/playground) 才用 GET 拉取入口和加载定制展示。由后端 `AGENT_WORKBENCH_ENABLED=true` 控制，所有环境默认关闭。隐藏页面不会禁止调用执行接口。
- `/console/traces/<trace_id>` 精确定位一次调用。`/console/traces?correlation_id=<值>` 查最近一次匹配。`/console/logs` 可带 `date`、`correlation_id`、`trace_id` 和分页 `cursor`。`/console/content-traces` 按需查询正文。仅链接公开标识与筛选条件，禁止携带凭据、提示词、文件名或正文。
- `/home/` 和 `/home/index.html` 保留旧调试台书签，页面启动时切换至正式路径。Vite 开发、预览、FastAPI 静态托管与 Nginx 只对首页和页面前缀返回 HTML。未知页面显示「页面不存在」，缺失脚本、样式或 API 返回真实错误。
- 同一页内切换保留草稿和运行。刷新或关闭标签页后需要重新授权，页面不会自动重放。

空项目显示接入指引，保留服务连接状态和离线重试。清单为空时不展示运行表单或模拟结果。服务开启鉴权后，先提交服务令牌加载清单，401 后需重新输入。

调试台根据 `/api/health` 的 `provider` 显示本地模型、Azure 或 OpenAI 兼容。模型地址和密钥只在[后端配置](../README.md#3-环境与配置)。页面中的服务令牌仅用于平台鉴权。

调试台优先用 `crypto.randomUUID()` 生成请求 ID。普通内网 HTTP 缺少该方法时，使用 `crypto.getRandomValues()` 生成十六进制 ID。两者都不可用时，页面提示改用 HTTPS 或更换浏览器，停止发送正文。生产和携带令牌的访问使用 HTTPS。参见 [Web Crypto 接口](https://www.w3.org/TR/webcrypto-2/#crypto-interface)。

## pnpm 版本检查

从 `frontend/` 执行 `pnpm --version`，应与 [package.json](package.json) 的 `packageManager` 一致。根目录下的全局版本可能不同。若 Windows 上已有的 pnpm 抢先执行，或切换版本时报 `EPERM`，可在当前 PowerShell 窗口使用独立的 Corepack 启动目录。

```powershell
$bin = Join-Path $env:LOCALAPPDATA 'Corepack\agno-bin'
New-Item -ItemType Directory -Force -Path $bin | Out-Null
corepack enable --install-directory $bin pnpm
$env:Path = "$bin;$env:Path"
pnpm --version
```

在同一窗口回到仓库根执行 `uv run python scripts/check_env.py`。启动其他终端运行前端或平台验收时，确保它们也使用项目指定的 pnpm。

## Windows 端口被系统保留

`pnpm run dev` 报 `EACCES`，或浏览器打不开调试台，而该端口上并没有其他程序时，端口可能落在系统保留的范围内。Hyper-V、WSL 和 Docker 会成段保留 TCP 端口，保留范围在重启或这些组件启动后可能变化。

```powershell
netsh interface ipv4 show excludedportrange protocol=tcp
```

在输出的起止端口中查找正在使用的端口。默认的开发端口 5173 和备选的 5174 都可能被保留。在 `frontend/.env` 中把 `AGENT_DEV_PORT` 设为列表之外的端口（例如 `5273`，以本机输出为准），重启 Vite 后从新地址打开调试台。预览端口被保留时同样调整 `AGENT_PREVIEW_PORT`。[真实联调](#定向检查)使用的 `AGENT_TEST_PORT` 也按此处理。

## 入口能力与连接

「请求示例」只使用入口提供的示例正文或占位文本，不读取用户草稿。HTTP JSON 与 Workflow 的必填扩展字段请按 POST 路径查阅 OpenAPI，在「附加参数」中补齐。生产环境和启用令牌的服务不显示文档链接，向接口维护者核对字段。调试台从[清单响应头](../backend/README.md#单次运行控制)读取取消、心跳、步骤标识和服务端时限。清单未声明控制时只能停止接收，AG-UI 仍独立生成请求、运行与线程标识。未声明步骤标识且整条流都没有 `stepId` 时按同名步骤计数。

| 等待阶段 | 浏览器时限 |
| --- | --- |
| 声明心跳的流式请求 | 等待响应头 30 秒，之后每次收到字节重置 45 秒空闲计时 |
| JSON 或未声明心跳 | JSON 最长等待 130 秒。流式请求等待响应头和后续空闲时限各为 130 秒 |
| 服务端声明数值时限 | 以上等待还受「服务端总时限加 10 秒」约束，先到者生效 |

运行和等待取消期间禁用「刷新入口」。浏览器等待超时或 HTTP 504 缺少 `X-Error-Code: RUN_TIMEOUT` 时显示 `TRANSPORT_TIMEOUT`，表示结果未确认。服务端通过该响应头或 `RUN_ERROR` 明确报告 `RUN_TIMEOUT` 时才显示执行超时。先核对网关与运行日志，调试台不会自动重发 POST。

AG-UI 首尾事件必须与请求中的 `runId`、`threadId` 一致，分片须位于同一 `messageId` 的开始和结束事件之间。Workflow 首尾 `runId` 必须一致，所有步骤配对后只接收一条最终结果。两种协议都核对响应中的运行标识，整条流通过校验后才展示结果。

## 运行诊断

请求结束或主动停止后，在结果底部点击「运行诊断」。可复制完整请求 ID，在服务端查 `correlation_id`。网关未返回有效请求 ID 时，调试台保留发送的 ID。如有有效的 `X-Gateway-ID`，另显示网关 ID，按 `gateway_id` 查代理日志。「复制诊断」仅复制本次标识、状态、计时和计数。响应头、首个事件和首段内容耗时都从发起请求起算。心跳单独计数。「事件流」中的 `+N ms` 表示距发起请求的时间。连续文本分片合并展示，列表最多显示最近 64 组，结果仍按全部分片校验。

开发和测试环境默认开启元数据追踪，可按[排查步骤](../documents/日志与可观测性规范.md#调试台运行诊断)复制命令，在对应服务的 `backend/` 目录只读查询。运行诊断不执行命令，也不自动查询元数据。切换入口或协议、编辑输入和重新运行会清除上一次诊断。

## 追踪查看页

追踪详情中的请求 ID、运行 ID 和版本标签可复制。后端返回 `revision` 或 `config_revision` 时，分别显示构建版本和配置版本，旧记录缺少的标签不占位置。可用这些标识[核对不同发布的表现](../documents/日志与可观测性规范.md#版本对照)。

首页「日志与观测」和调试台「追踪查看」按清单响应头展示已开放的视图。`X-Trace-Overview: bearer` 对应已采样运行与时间轴，`X-Log-Viewer: bearer` 对应按 UTC 日期与请求 ID 查询的原始 JSON 日志，`X-Trace-Viewer: bearer` 对应内容追踪。日志和概览均可在尚无公开入口时打开。输入独立的 `AGENT_TRACE_API_KEY` 后才查询，点击「锁定追踪」或收到 401 时清除查看令牌和详情，不影响业务连接。切换视图不中断流式接收。

[诊断视图](src/components/Diagnostics.tsx)按需请求 `/api/v1/traces/overview`、`/api/v1/traces/timeline` 和 `/api/v1/traces/logs`。选择一次运行查看耗时、模型轮数、工具执行次数、超限拒绝次数与关联日志，从日志按追踪 ID 返回对应时间轴。从时间轴进入日志时按追踪 ID 精确过滤，跨 UTC 日期时默认查结束日。用「同一请求 ID 的全部日志」查看该日其他同编号的调用。只用请求 ID 查时间轴时取最近一次。未采样的请求仍可查日志。「最近调用」中的状态与类型仅筛选当前列表，统计范围由概览时段决定。日志按调用分组，默认折叠成功探活和查看请求。界面耗时满一秒显示 s，较短时显示 ms，展开原始 JSON 可核对毫秒读数。

内容追踪列表使用 `GET /api/v1/traces/summaries`，选中记录后才请求 `GET /traces/{trace_id}` 和对应用量。刷新时先清除旧详情，再核对选中的记录。部署时先更新后端，避免新页面找不到摘要接口。

响应一律先经 [Zod 校验](src/api/traces.ts)，校验失败时不展示原始内容。只有带 `TRACE_NOT_FOUND` 的用量 404 才提示没有用量记录。存储故障或数据格式错误时保留调用树，标明用量读取失败。列表展示最终状态，调用树保留恢复前的错误。调用链耗时与执行器的总耗时分别标注。仅展开 JSON 对象或数组，长编号等字符串保持原值。追踪库保存运行的输入输出，属于业务数据，页面只在当前标签页内展示，不写入浏览器存储。令牌只放在请求头。功能说明见[日志与可观测性规范](../documents/日志与可观测性规范.md#追踪查看页)。

## 从点击到展示

| 层 | 入口 | 适合修改的内容 |
| --- | --- | --- |
| 启动与主题 | [main.tsx](src/main.tsx)、[app/](src/app) | React 根节点、Ant Design 6 的中文区域和主题 |
| 页面 | [pages/Workbench.tsx](src/pages/Workbench.tsx) | Agent 切换、输入草稿、运行方式、快捷键和提交 |
| 清单 | [features/catalog.tsx](src/features/catalog.tsx) | 校验服务端清单，合并可选组件和通用 JSON 展示 |
| 定制展示 | `src/features/<id>.feature.tsx` 或 `src/features/<id>/index.tsx` | 输入说明、Zod 输出约定和独立结果组件 |
| 注册 | [features/agents.ts](src/features/agents.ts)、[features/defineAgent.tsx](src/features/defineAgent.tsx) | 发现业务包、确定顺序、推导地址并把校验后的值交给业务组件 |
| 请求状态 | [hooks/](src/hooks) | 健康检查、运行与取消、迟到响应隔离、错误及耗时 |
| 网络 | [api/](src/api) | `protocol.ts` 组织请求，`client.ts` 发送请求，`stream.ts` 处理 SSE，`traces.ts` 查询追踪并校验响应 |
| 共用视图 | [components/](src/components) | 连接状态、接口示例、输出选项卡、单次运行诊断和追踪查看页 |
| 页面样式 | [styles/workbench.css](src/styles/workbench.css) | 响应式布局、长文本与业务结果样式 |
| 测试 | [tests/](tests) | 流式字节边界、服务契约、组件交互及真实后端联调 |

主色、正文、次要文字与边框在 [theme.ts](src/app/theme.ts) 配置。工作台在 Ant Design 的 `App` 作用域中直接引用对应的 `--ant-color-*` 变量。调整主题时一起检查控件、空状态、运行视图和追踪页的计算样式。

`GET /api/v1/catalog` 是调试台入口来源。后端[注册](../backend/app/registry.py)后重启并刷新入口即可运行。通用页面初始正文为空，手动填入正文后可运行并查看 JSON 对象。Agent 和 Team 支持 AG-UI，Workflow 支持步骤 SSE。HTTP JSON 与 Workflow 步骤流可在「附加参数」中输入额外字段，正文通过主输入框填写。调试台校验附加参数和两种响应中的嵌套数值，拒绝绝对值超过 `Number.MAX_SAFE_INTEGER`（`9007199254740991`）的数字。长编号在前后端都声明为字符串，在 JSON 中加双引号。

需要专用视图时，按[手册](../documents/Agent开发操作手册.md#前端开发)默认导出 `defineAgent(...)`，文件名或目录名与 ID 一致。`order` 越小越靠前，默认 100，同值沿用服务端顺序。更新前端代码后重启 Vite 或重新构建页面。悬停在入口上可查看 ID，同名入口会直接显示「名称 · ID」。

前后端共用[命名规则](../backend/app/resources/agent_id.json)，请在完整仓库中安装、测试和构建。浏览器只接收公开的命名约束，禁止引入后端环境文件或敏感规则。

## 运行交互

调试台按清单响应头协商[运行控制](../backend/README.md#单次运行控制)。支持时「取消运行」会请求服务端中止本次执行，收到 202 后继续等原请求的完成、取消或失败事件。未声明能力时只提供「停止接收」。停止接收或断线后无法确认后端结果，请先查日志再决定是否重试。

切换到 AG-UI 时只发送正文。页面会提醒已填写的附加参数仍保留在该入口的 JSON 草稿中，切回即可继续编辑。调试台只在完成事件与输出契约校验通过后展示结果，诊断面板单独列出连接状态、请求和运行标识、错误码。

## 自定义接口代理

默认 URL 为 `/api/<id>`、`/api/<id>/agui` 或 `/api/<id>/events`。Vite 开发和预览共用[代理清单](vite.config.ts)，按路径段匹配 `/api`、`/agents`、`/teams`、`/workflows`、`/health`、`/docs`、`/openapi.json`、`/traces` 和 `/trace_session_stats`。`API_PROXY_TARGET` 指定主后端地址。开发与预览保留浏览器的 Host 和端口，便于同源回跳。

额外服务只在 `.env` 按需指定，例如 `API_PROXY_ROUTES={"/api/files":"http://127.0.0.1:7788"}`。键为不带尾斜杠的固定前缀，按最长完整路径段匹配，`/api/files-extra` 仍交给主后端。值仅填写受信任的 HTTP(S) 源地址。不要放凭据或转发到外部不可信服务。额外服务不能覆盖 `/api` 或[平台保留路径](../backend/app/resources/agent_id.json)，包括 `/api/v1`、`/traces` 和页面前缀。更换主后端使用 `API_PROXY_TARGET`。生产构建不读取这些代理目标，部署时须单独配置 [Nginx 路由与请求体上限](../documents/Agent开发操作手册.md#多服务代理与上传大小)。

其他同源路径先核对[保留路径](../README.md#agent-id)。同步设置后端 `json_path`、可用时的 `agui_prefix`，核对显式配置的前端 `endpoints`，更新平台 `Sample.json_path`、`stream_path`。AG-UI 在前缀后追加 `/agui`，Workflow 在 JSON 路径后追加 `/events`。在 `agentProxyPrefixes` 登记额外的最小前缀，末尾不加斜杠。重启后经 Vite 和部署页面分别核验。Nginx 保留 `/home/` 给前端，其余接口原路径转发。

路径始终填写原文，如 `/api/摘要`。代理匹配和 HTTP 客户端会在传输时编码。不要在注册表或样例中预先填写百分号编码。[当前项目联调](../tests/README.md#本地复现-github-actions)按服务端清单检查每个入口的开发与预览代理，通用页面同样适用。

## 业务资源

在 `src/features/<id>/` 下用 `import labels from './labels.json'` 读取文案，用 `import iconUrl from './contract.svg'` 引用图片。Vite 会处理实际引用的资源，文件可能内联或改名。需要保留固定路径时，按需创建 `frontend/public/`。例如 `public/guide/brand.svg` 部署后可由 `/home/guide/brand.svg` 访问。

Nginx 仅对 `/home/assets/` 下带 8 位内容哈希的脚本分块设置一年不可变缓存。入口文件和 `public/` 中的固定路径使用 `no-cache`，浏览器复用前需重新校验。已经按旧策略长期缓存的文件，首次迁移可更换文件名并更新引用。

独立服务和 Docker 支持这两个目录中的 `.json`、`.svg`、`.png`、`.jpg`、`.jpeg`、`.gif`、`.webp`、`.avif`、`.ico`、`.woff`、`.woff2`、`.ttf`、`.otf`。仅放可公开内容，尤其不要把本机配置放到 `public/`，本地 Vite 会直接提供该目录的文件。入口命名遵循[共享规则](../README.md#agent-id)，避开 `secret`、`secrets` 和 `credentials`。普通资源遵循[资源交付范围](../README.md#资源交付范围)。

## 定向检查

正式应用由 `vite.config.ts` 和 `tsconfig.json` 构建。Vitest 只加载 [tests/vitest.config.ts](tests/vitest.config.ts)，测试类型使用 [tests/tsconfig.json](tests/tsconfig.json)。所有测试、夹具和模拟都放在 `tests/`，禁止写入 `src/`。开发、测试与构建入口会先检查前端边界，越界时需弹窗并由用户单次确认。跨端联调见[平台测试工作包](../tests/README.md)。

在 `frontend/` 只执行受影响的检查，pnpm 直接接文件名，不加 `--`。

| 修改 | 命令 |
| --- | --- |
| 用例与测试配置 | `pnpm run typecheck:tests`，再选对应 Vitest 文件。测试启用 `noUncheckedIndexedAccess`，访问查找结果或解构出的数组项前先确认存在 |
| SSE、分片和错误事件 | `pnpm test tests/stream.test.ts` |
| 新增字段、枚举、请求形状 | `pnpm test tests/contracts.test.ts` |
| 开发端口、预览与代理分流 | `pnpm test tests/proxy.test.ts tests/agents.test.ts` |
| 新增业务包、默认排序与接口地址 | `pnpm test tests/agents.test.ts` |
| 页面、选项、取消、令牌 | `pnpm test tests/Workbench.test.tsx` |
| 日志与追踪查看 | `pnpm test tests/traces.test.tsx` |
| 入口、依赖、类型或构建配置 | `pnpm run build` 后核对[静态页面](../backend/README.md#按修改选测试) |

[Vitest 默认在 Node 中运行](tests/vitest.config.ts)。用 Testing Library 渲染组件或访问 DOM 时，文件首行写 `// @vitest-environment jsdom`，可参考[调试台用例](tests/Workbench.test.tsx)。纯契约测试沿用 Node。没有设置 `AGENT_TEST_PORT` 时联调用例会跳过。交付时说明是否另做了真实浏览器和移动端视觉验收。

首次拉取时，定制组件和页面样例均为空，`agents.test.ts` 会跳过样例检查。任一侧有登记时就会执行检查，定制组件缺少样例时检查失败。空页面的接入指引和运行按钮由 `Workbench.test.tsx` 验证。

`pnpm run build` 先检查 TypeScript，再得到 `dist/index.html`、`index.js`、`index.css` 和 `assets/` 中的分块文件。保留完整目录，静态资源基址为 `/home/`。本地预览用 `pnpm run preview`，地址为 [4173 端口](http://127.0.0.1:4173/)。

在[页面验收样例](tests/previewCases.ts)中用 `text` 登记原始输入。默认载入、「填入示例」和手动粘贴时，调试台都把 CRLF 和 CR 统一为 LF，保留草稿的首尾空白。计数和发送时去除首尾 Unicode 空白，正文允许 1 至 6000 个 Unicode 码点，内部空白计入长度。「请求示例」按同样规则处理入口自带的正文。

Vite 联调和部署验收逐条核对预览和 JSON。定制预览按完整行匹配，行内的标签、加粗值和标点按阅读顺序填写。组件联调检查 DOM 文本，部署验收使用浏览器实际显示的文本。需要保留空格或换行时，在结果文本上设置 `white-space: pre-wrap` 并用浏览器验收。

Workflow 样例可用 `steps` 声明按完成顺序排列的步骤名。动态顺序可省略。部署页面始终对照同一次响应，核对[事件流中可见的步骤](../tests/README.md#本机平台验收)。

真实联调需指定正在运行的本机端口，并让服务使用免令牌的 local 模型。

```powershell
$env:AGENT_TEST_PORT = "5173"
pnpm test tests/Workbench.live.test.tsx
Remove-Item Env:AGENT_TEST_PORT
```

Bash 可执行 `AGENT_TEST_PORT=5173 pnpm test tests/Workbench.live.test.tsx`。这是 jsdom 组件与真实服务的联调。上线前还需在目标浏览器确认视觉布局和键盘可用性。

部署验收从项目根目录运行 `uv run python -m tests platform --port 18777 --check-page`，端口替换为容器实际映射端口。[浏览器用例](tests/Workbench.deployed.test.ts)通过 Playwright 操作容器提供的页面，核对空页面或每个入口的示例、请求、预览与两种调用结果。需要[对比布局](../documents/Agent开发操作手册.md#类型与页面基线)时加 `--screenshots`。浏览器准备和命令区别见[本机平台验收](../tests/README.md#本机平台验收)。

[Ant Design 专用规范](AGENTS.md) · [开发操作手册](../documents/Agent开发操作手册.md) · [项目文件树](../README.md#项目文件树)
