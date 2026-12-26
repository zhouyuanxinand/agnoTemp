# 中航 Agent 开发包

使用 Agno 开发单 Agent、Team、Workflow 和组合应用。默认 `dev + local`，无业务入口、无需模型密钥或数据库。运行调试、请求日志和追踪查看独立开启。

拿到 PRD 后，先按[选型指南](documents/需求分析与架构选型指南.md)确定执行方式、权限与验收标准，确认后再开发。

[开发操作手册](documents/Agent开发操作手册.md) · [接入已有平台](documents/Agent开发操作手册.md#接入已有平台) · [项目文件树](#项目文件树) · [协作规范](AGENTS.md) · [文档索引](documents/README.md) · [English](README.en.md)

## 1. 拉取与启动

### 获取源码

<!-- service-source:start -->

团队开发优先克隆仓库。克隆后已有 Git 历史，跳过建库步骤。

```sh
git clone --branch main https://github.com/zhouyuanxinand/agnoTemp.git
cd agnoTemp
```

使用[源码开发包](documents/Agent开发操作手册.md#源码开发包) `dist/zhonghang-agno-starter.zip` 时，核对同名 `.zip.sha256` 后完整解压，进入 `agnoTemp/`。仅试运行可直接启动。ZIP 不含 `.git/`，正式开发前按下方步骤建库。

<!-- service-source:end -->

<details>
<summary>从源码目录建立独立 Git 仓库（已克隆项目跳过）</summary>

使用 Git 2.36 及以上版本，并确认已配置提交身份。将完整源码目录（含隐藏文件）放在其他 Git 工作区之外。生成的服务副本先按[独立服务初始化](documents/Agent开发操作手册.md#独立服务初始化)迁出，禁止在 `services/` 下建库。

在迁出或解压后的源码根目录执行 `git rev-parse --show-toplevel`。若输出当前目录，跳过初始化。若输出上级目录，先迁出。仅在提示当前目录不属于 Git 仓库时执行以下命令。

```sh
git init -b main
git rev-parse --show-toplevel
git status --short --untracked-files=all
```

Linux 或 macOS 解压后如丢失可执行权限，先执行 `chmod +x .githooks/pre-commit .githooks/pre-push build_.sh deploy/entrypoint.sh`。按[测试工作包说明](tests/README.md)审阅并启用钩子。确认文件清单中只有源码、文档和示例配置后再暂存。以下命令也会为 Windows 首次建库记录脚本的可执行权限。

```sh
git add -- .
git update-index --chmod=+x .githooks/pre-commit build_.sh deploy/entrypoint.sh .githooks/pre-push
git diff --cached --check
git diff --cached --stat
```

确认检查通过且没有真实配置、凭据或构建产物后，执行 `git commit -m "Initial project"`。本地练习不需要配置远端。

</details>

准备提交或推送前，确认 uv 可用，按[新克隆启用保护](tests/README.md#新克隆启用保护)检查已有钩子并接入 `pre-commit` 和 `pre-push`。运行 `uv run python scripts/check_artifacts.py` 核对索引。推送前还会检查待推送历史，防止将本机日志、追踪数据库和私有配置上传 GitHub。

使用 Codex、DeepSeek Harness 或 ZCode 时，打开 `git rev-parse --show-toplevel` 输出的项目根目录，新建会话并[核对三个开发技能](#开发助手技能)。

### Docker 快速启动

需要 Docker 和 Compose 2.24.0 及以上。以下命令在仓库根执行。

```sh
docker compose config --quiet
docker compose up --build --wait --wait-timeout 100
docker compose ps
```

打开[服务首页](http://127.0.0.1:7777/)。首次启动显示「Agent 服务已就绪」，[健康检查](http://127.0.0.1:7777/api/health)返回 `status=ok`，未开启鉴权时[入口清单](http://127.0.0.1:7777/api/v1/catalog)返回 `[]`。

执行 `docker compose down` 停止服务。若要同时运行本机后端，先设置 `AGENT_HTTP_PORT` 更改容器映射端口。

### 本地开发

准备 Git 2.36 及以上、uv 0.11 及以上、Python 3.13、Node.js 和 pnpm（用 `corepack enable pnpm` 启用）。首次开发先在仓库根目录[检查环境](scripts/check_env.py)。需要容器验收时在第二条命令末尾加 `--require-docker`。仅本地开发时 Docker 和 Compose 可选。pnpm 检查使用 [前端项目指定的版本](frontend/README.md#pnpm-版本检查)。

```sh
uv python install 3.13
uv run python scripts/check_env.py
```

按提示处理失败项，再从仓库根目录打开两个终端。

**终端一 · [后端](backend/README.md)**

```sh
cd backend
uv sync --locked
uv run --locked python -m app.main
```

**终端二 · [前端](frontend/README.md)**

```sh
cd frontend
pnpm install --frozen-lockfile
pnpm run dev
```

打开 [Vite 首页](http://127.0.0.1:5173/) 或 [FastAPI 文档](http://127.0.0.1:7777/docs)。Vite 默认将 API 请求转发至 `127.0.0.1:7777`。浏览器打不开页面时，先确认端口未被系统占用，见 [Windows 端口被系统保留](frontend/README.md#windows-端口被系统保留)。

### 页面与接口命名

| 页面地址 | 用途 |
| --- | --- |
| `/` | 默认服务首页。业务项目可替换首页，在 `/app/<资源>` 增加业务页面 |
| `/console/playground` | 运行调试，按需开启 |
| `/console/traces`、`/console/traces/<trace_id>` | 运行概览、最近调用与单次时间轴 |
| `/console/logs?date=2026-12-25&correlation_id=check-01` | 按 UTC 日期、请求 ID 查日志，可加 `trace_id` 精确定位一次调用 |
| `/console/content-traces` | 已授权的内容追踪和原生调用树 |

本机需要运行调试时，在 `backend/app/config/dev.env` 设置 `AGENT_WORKBENCH_ENABLED=true` 并重启后端。若文件不存在，先复制同目录下的 `dev.env.example`。打开[运行调试](http://127.0.0.1:5173/console/playground)，未注册时显示「尚未接入 Agent」。所有环境默认隐藏调试。开关只控制页面，不改变接口和查看权限。

页面使用浏览器 History，路径用小写英文和连字符。新普通 API 使用 `/api/<领域>/<复数资源>`，平台接口保留 `/api/v1/`。已发布的 Agno 和注册入口协议保持原样。详见[页面路由](frontend/README.md#页面路由)和[普通 API](backend/README.md#普通-api)。

本地调试时，先从请求 ID 查起。

- **服务日志**写在启动后端的终端一，每行一个 JSON 对象。用响应头里的请求 ID（`X-Correlation-ID`）在其中查找同值的 `correlation_id`，公开入口以 `run.finished` 为准，普通 API 核对 `http.request.*` 和状态码。
- **元数据追踪**记录耗时、用量和调用次数。可按需开启[日志与观测](documents/日志与可观测性规范.md#追踪查看页)，也可在 `backend/` 运行只读查询命令。

默认不保存输入输出。若需查看提示词、模型输出和工具调用内容，先在受控环境[配置内容级追踪和查看令牌](documents/Agent开发操作手册.md#跟踪一次调用)。排查步骤见[按请求排查](documents/日志与可观测性规范.md#按请求排查)。

## 2. 技术规范与目录边界

| 模块 | 技术与约束 | 入口 |
| --- | --- | --- |
| 服务 | Python 3.13、Agno 2.5.5、AgentOS、FastAPI、Pydantic 2、uv | [backend/app/main.py](backend/app/main.py) |
| 平台 | 显式注册、结构化校验、执行时限、按需绑定工具与技能 | [后端注册表](backend/app/registry.py) · [调试台清单](frontend/src/features/catalog.tsx) |
| 页面 | React 19、TypeScript 5.9 严格模式、Ant Design 6、Vite 7、Zod 4 | [frontend/src/main.tsx](frontend/src/main.tsx) |
| Node.js | `^22.22.2` 或 `^24.15.0`，使用 pnpm 和 `pnpm-lock.yaml` 锁定依赖 | [frontend/package.json](frontend/package.json) |
| 测试 | 平台使用 unittest，后端使用 pytest，前端使用 Vitest、jsdom 和 Playwright | [平台测试](tests/README.md) · [后端规范](backend/AGENTS.md) · [前端规范](frontend/AGENTS.md) |
| 部署 | 多阶段 Docker 构建，Nginx 同源提供页面和代理，Bash 管理两个主进程 | [Dockerfile](Dockerfile) · [compose.yaml](compose.yaml) |

### 项目文件树

```text
agnoTemp/
├── backend/            Python 与 Agno AgentOS
│   ├── app/
│   │   ├── main.py      启动入口
│   │   ├── application.py  FastAPI 与 AgentOS 装配
│   │   ├── registry.py  公开入口清单
│   │   ├── agents/      单 Agent 工厂与执行
│   │   ├── teams/       多 Agent 协作
│   │   ├── workflows/   步骤与组合编排
│   │   ├── tools/       显式绑定的工具
│   │   ├── skills/      Agno 运行时只读技能
│   │   ├── harness/     执行时限、输出校验与运行统计
│   │   ├── api/         HTTP、鉴权、运行控制、AG-UI、步骤事件与追踪查询
│   │   ├── models/      本地、Azure、OpenAI 兼容适配与调用统计
│   │   ├── core/        请求契约、配置读取、日志与本机追踪
│   │   ├── config/      各环境与模型的配置样例
│   │   └── resources/   环境默认值与前后端共用的命名规则
│   └── tests/          后端测试、pytest 与覆盖率配置
├── frontend/           React、TypeScript 与 Ant Design 6
│   ├── src/
│   │   ├── app/         应用入口、主题和语言
│   │   ├── api/         HTTP、AG-UI、步骤流与追踪查询
│   │   ├── features/    入口清单与可选展示组件
│   │   ├── pages/       运行调试页面
│   │   ├── components/  共用界面组件
│   │   ├── hooks/       连接和运行状态
│   │   └── styles/      页面样式
│   └── tests/          前端测试
├── tests/              联调、迁移验收、离线评测、打包与边界检查
├── deploy/             Nginx、容器入口及可选的模型配置和追踪库挂载
├── scripts/            环境预检、服务生成、边界检查与镜像归档
├── .agents/skills/     开发助手共用的三个项目技能
├── documents/          选型指南、开发手册、日志规范与 Docker 打包准则
├── .codex/             Codex 写入前检查
├── .githooks/          Git 提交前与推送前检查
├── .github/workflows/  测试边界、开发包、依赖一致性和关键路径回归
├── .forgejo/workflows/ 自建仓库的等价回归（Gitea/Forgejo Actions）
├── AGENTS.md           跨端协作规范
├── README.md           技术规范与启动说明
├── Dockerfile          镜像构建
├── compose.yaml        本地编排
└── build_.sh           镜像构建、导出与校验
```

[后端分包](backend/README.md) · [前端分包](frontend/README.md) · [平台测试](tests/README.md)

### 开发助手技能

项目根目录同时包含 [AGENTS.md](AGENTS.md#按任务读取开发技能)、[`.agents/skills/`](.agents/skills/)、`backend/` 和 `frontend/`。未建库时单独打开前后端子目录，可能缺少根目录规范和技能。请在根目录新建会话，打开技能列表（Codex CLI 可输入 `/skills` 或 `$`），核对以下三项。

| 技能 | 使用时机 |
| --- | --- |
| [agno-architecture](.agents/skills/agno-architecture/SKILL.md) | 分析 PRD，核对调用方、必填字段、部署条件和验收标准，提出方案与风险，等待用户确认 |
| [agno-entry-development](.agents/skills/agno-entry-development/SKILL.md) | 只读排查已有运行的慢请求、失败与版本差异。确认方案后接入 Agent、Team 或 Workflow，联调并验证最终效果 |
| [agno-frontend-design](.agents/skills/agno-frontend-design/SKILL.md) | 确认后设计 React 与 Ant Design 6 页面，按契约展示运行与交付状态 |

首次练习在临时副本中核对[技能识别](documents/Agent开发操作手册.md#验证-codex-项目技能)，再直接提交 PRD，省略技能名。按[选型确认](documents/Agent开发操作手册.md#先确认架构)检查实际读取记录。只补充需求时继续分析，用户明确确认后再按范围开发。

已安装 Codex CLI 时，可从根目录运行 `uv run python -m tests check tests.scaffold.test_template.TemplateTest.test_codex_skill_discovery`，核对本仓库技能是否已启用、中文显示名和默认提示是否加载。该检查只查询本机技能列表，不发起推理。

DeepSeek Harness 和 ZCode 复用同一份项目规范和三个技能。按[客户端核对步骤](documents/Agent开发操作手册.md#其他开发助手)检查指令来源、技能发现与实际调用，在临时副本做[生成质量对照](tests/README.md#开发助手生成质量对照)。

只读阶段无需安装依赖。已备好工具时可用 Python 3.13 执行 `python -B scripts/check_env.py`。确认后完成[环境准备](documents/Agent开发操作手册.md#准备开发环境)和[空项目验证](documents/Agent开发操作手册.md#验证空项目)，再接入首个入口。复杂任务按[交接说明](documents/Agent开发操作手册.md#跨会话交接)核对进度、原始确认和未验项。

服务端另行[绑定运行时技能](documents/Agent开发操作手册.md#按需接入工具与技能)。

### 测试隔离和越界确认

测试代码、夹具、模拟和测试专用配置仅放在 `tests/`、`backend/tests/` 或 `frontend/tests/`。业务代码禁止导入测试模块。新增入口的专属测试按需放入 `backend/tests/entries/` 和 `frontend/tests/entries/`，CI 按目录执行。

本地检查发现越界时会暂停操作，只有在弹窗中明确同意后才能继续。授权仅限本次操作。CI 和 Docker 构建阶段遇到越界直接失败。Docker 构建检查前后端源码和 `backend/pyproject.toml`，运行镜像从检查阶段复制后端源码及项目配置。

首次克隆后可[启用本地钩子](tests/README.md#新克隆启用保护)，服务在[多项目仓库](tests/README.md#多项目仓库)时沿用父仓库的提交流程。GitHub 和 Forgejo 共用[定向用例清单](tests/ci.py)。本机可按[分组说明](tests/README.md#本地复现-github-actions)复现单项检查。

## 3. 环境与配置

本地与 Docker Compose 统一用 `SPRING_PROFILES_ACTIVE` 选择环境，只接受 `dev`、`test` 或 `prod`，默认 `dev`。显式留空、使用其他值或设置 `APP_ENV` 都会阻止启动。预检只核对当前终端的环境变量，不读取环境文件。启动后通过 `/api/health` 的 `profile` 确认实际环境。

### 启动方式与配置来源

| 启动方式 | 服务参数、Azure 配置与 `AGENT_API_KEY` | OpenAI 兼容模型 | 访问端口 |
| --- | --- | --- | --- |
| 本机 Python | 读取 `backend/app/config/<环境>.env`，启动进程的同名变量优先 | 自动读取同目录的 `<环境>.openai.local.yml` | `AGENT_PORT`，默认 7777 |
| [Docker Compose](compose.yaml) | `env_file` 读取同一份环境文件，注意下方的变量替换规则 | 追加 [compose.openai.yaml](deploy/compose.openai.yaml) 只读挂载 | `AGENT_HTTP_PORT`，默认 7777 |
| 直接运行镜像 | 用 `--env-file` 指定文件，另用 `--env SPRING_PROFILES_ACTIVE=环境名` 选择环境。入口脚本固定内部监听 | 通过 `--mount` 只读挂载到 `/app/app/config/<环境>.openai.local.yml` | `-p 127.0.0.1:宿主端口:80` |

Compose 从宿主终端或项目根目录的 `.env` 解析 `SPRING_PROFILES_ACTIVE` 和 `AGENT_HTTP_PORT`。首次启动可省略这些设置。服务参数写入上表的环境文件，修改后重建容器。运行命令见[部署手册](documents/Agent开发操作手册.md#生产配置与离线交付)。

共用环境文件时，每行显式写 `KEY=VALUE`。Compose 遇到裸键 `AGENT_API_KEY` 或 `AGENT_API_KEY=${AGENT_API_KEY}` 时可能取到宿主值。开发环境需要留空时写 `AGENT_API_KEY=`。本机 Python 还需清除启动进程中的同名变量。启动后核对 `/api/health` 的 `auth_required`。

### 后端加载顺序

以下顺序以实际运行的后端进程为准，后面的值覆盖前面的同名项。

1. 公共配置 [application.yml](backend/app/resources/application.yml)
2. 环境配置 `backend/app/resources/application-<环境>.yml`
3. 后端可见的 `app/config/<环境>.env`（本机开发）
4. 后端进程环境变量（包括容器通过环境文件注入的变量）
5. 已启用的私有模型文件 `backend/app/config/<环境>.openai.local.yml`，整体选择 OpenAI 兼容接口

各环境的 `.env.example` 将 `MODEL_PROVIDER` 保持为注释。沿用 YAML 默认模型时无需设置该项。

本机 Python 先检查所选环境的 `.env`，再应用进程变量，文件中的变量引用按原文读取。裸键或引号未闭合会阻止启动，即使进程已提供同名变量。遇到 `INITIALIZATION_FAILED` 时，先核对文件格式与必填项。容器的环境文件由 Compose 或 Docker CLI 解析。

| 环境 | 默认模型 | 文件与行为 |
| --- | --- | --- |
| `dev` | `local` | [开发样例](backend/app/config/dev.env.example)，可直接启动 |
| `test` | `local` | [测试样例](backend/app/config/test.env.example)，无模型重试。pytest 使用隔离配置 |
| `prod` | `azure` | [生产样例](backend/app/config/prod.env.example)，也可选择 `openai`。需要服务令牌，关闭文档，启动时探测模型服务 |

`AGENT_HOST`、`AGENT_PORT` 调整本机 Python 监听。Compose 和直接运行镜像时，[容器入口](deploy/entrypoint.sh)均将这两项固定为 `127.0.0.1:7777`，Nginx 监听 80。更改外部端口时分别使用 `AGENT_HTTP_PORT` 或 `-p`。复制 [frontend/.env.example](frontend/.env.example) 为 `frontend/.env`，按需指定开发端口 `AGENT_DEV_PORT`、预览端口 `AGENT_PREVIEW_PORT` 和代理目标 `API_PROXY_TARGET`。多服务用[按路径分流](frontend/README.md#自定义接口代理)。并行调试参见[独立服务端口设置](documents/Agent开发操作手册.md#5-开发和测试)。任何令牌都不能写入浏览器构建变量。

默认开发环境使用 `local`，无需密钥。[普通 API](backend/README.md#普通-api) 可以独立于 Agent 开发。即使注册表为空，`prod` 也需要服务令牌、云模型配置和启动探测。

| 提供方 | 后端配置 |
| --- | --- |
| `openai` · OpenAI 兼容 Chat Completions | 将[配置样例](backend/app/config/openai.example.yml)复制为同目录的 `dev.openai.local.yml`，核对 `base_url`、`model`，填写 `api_key`，重启后端。无需设置模型环境变量。参见[百炼接入与容器挂载](documents/Agent开发操作手册.md#接入-openai-兼容接口) |
| `azure` · Azure OpenAI | 在对应环境的 `.env` 中设置 `MODEL_PROVIDER=azure`、`AZURE_OPENAI_ENDPOINT`、`AZURE_OPENAI_DEPLOYMENT_NAME`、`AZURE_OPENAI_API_VERSION`、`AZURE_OPENAI_API_KEY` |

模型密钥仅由后端读取。服务令牌 `AGENT_API_KEY` 单独设置，仅允许无空格的可打印 ASCII 字符，生产至少 32 位。`AGENT_RUN_TIMEOUT_SECONDS` 控制整个 HTTP POST 执行的时限，开发和测试默认关闭，生产默认 90 秒。可设置大于 0 且不超过 110 的秒数，或使用 `off` 关闭。模型单次请求仍受 `MODEL_TIMEOUT_SECONDS` 限制。部署细节见[操作手册](documents/Agent开发操作手册.md#生产配置与离线交付)。

## 4. 接口契约

| 可用时机 | 接口 | 用途 |
| --- | --- | --- |
| 启动后 | `GET /api/health` | 状态、环境、模型提供方、是否需要令牌。开启调试后附 `X-Run-Debug: enabled` |
| 启动后 | `GET /health`、`GET /api/v1/catalog` | 存活检查、调试台公开入口清单 |
| 启动后 | `HEAD /api/v1/catalog` | 仅查询清单能力头，与 GET 同鉴权，无响应体 |
| 启动后 | `GET /agents`、`GET /teams`、`GET /workflows` | 各类顶层组件的原生清单 |
| 非生产环境 | `GET /docs`、`GET /openapi.json` | 当前实例的接口文档与契约 |
| 注册后 | `POST /api/<id>` | JSON 请求，返回通过输出校验的对象 |
| Agent 或 Team | `POST /api/<id>/agui` | AG-UI 消息与 SSE 事件流 |
| Workflow | `POST /api/<id>/events` | 与 JSON 接口相同的请求体，返回步骤进度与最终结果 |
| 可取消的运行 | `POST /{agents\|teams\|workflows}/<id>/runs/<run_id>/cancel` | 需本次运行的控制凭证，202 表示已受理 |
| 注册后 | `POST /agents/<id>/runs`、`/teams/<id>/runs`、`/workflows/<id>/runs` | Agno 原生表单接口 |
| 日志、概览按需开启 | `GET /api/v1/traces/logs`、`GET /api/v1/traces/overview`、`GET /api/v1/traces/timeline` | [查询应用日志、运行概览和调用时间轴](documents/日志与可观测性规范.md#追踪查看页) |
| 开放内容查看后 | `GET /api/v1/traces/summaries`、`GET /api/v1/traces/lookup`、`GET /api/v1/traces/usage` | 控制台列表只返回摘要，另可按请求 ID 或追踪 ID 查询用量 |
| 开放内容查看后 | `GET /traces`、`GET /traces/{trace_id}`、`GET /trace_session_stats` | [Agno 原生列表、调用树和会话统计](documents/日志与可观测性规范.md#内容级追踪) |

空注册表只装配 FastAPI 和平台接口。注册后重启后端即可启用 AgentOS。JSON 的 `text`、原生表单的 `message` 和 AG-UI 的每条用户正文去除首尾空白后均限 1 至 6000 个 Unicode 码点。平台 JSON 与 Workflow 步骤流支持可选的 `biz_id` 和[映射后的扩展字段](documents/Agent开发操作手册.md#扩展-json-请求字段)。原生表单和 AG-UI 不自动使用相同映射，选型前按[协议](backend/README.md#协议与请求字段)核对必填字段。

会话、记忆、评测、指标和运行历史查询依赖业务项目显式绑定的数据库。知识库接口需要带内容存储的知识实例。平台查询只读独立内容库，绑定会话库不会自动开放追踪接口。

平台 JSON 在输出不合规时返回 502。发送响应头前，执行超时返回 504，未处理异常返回 500 和请求 ID。流式调用需核对[完成事件与输出契约](backend/README.md#输出校验与失败处理)。

受保护的业务接口使用 `Authorization: Bearer <服务令牌>`。追踪查询单独使用 `Authorization: Bearer <查看令牌>`。健康检查和调试台静态资源可公开访问。内网 HTTP 可用合成数据调试，生产或传输令牌、业务正文时使用 HTTPS。

调试台的「请求示例」展示基础请求体和运行能力。扩展字段按 OpenAPI 中对应的 POST 接口填写。长编号按字符串传输，避免浏览器舍入。切到 AG-UI 时只发送正文。运行或等待取消期间不可刷新入口。「停止接收」、浏览器超时或网关返回未标明原因的 504 后，先查日志再决定是否重试。详见[运行控制](backend/README.md#单次运行控制)。

长时间等待且能保持连接时，优先使用 AG-UI 或步骤流。心跳维持连接，执行总时限仍然生效。Workflow 超时后不再启动下一顶层步骤。普通[步骤失败与重试策略](documents/Agent开发操作手册.md#步骤失败与重试)由用户按场景决定。平台只提供前台运行。需要断线续传、跨进程查询或重启恢复时，先确认[后台任务方案](documents/Agent开发操作手册.md#单次运行与后台任务)。

展开[运行诊断](documents/日志与可观测性规范.md#调试台运行诊断)核对连接、耗时、运行结果和错误码。「复制诊断」只包含本次运行的元数据。用请求 ID（`X-Correlation-ID`）查找请求，用运行 ID（`X-Run-ID`）核对 `run.finished`。步骤流按 `stepId` 区分同名步骤。流式请求即使返回 HTTP 200，也要确认完成事件与输出校验。

后端以 UTF-8 JSON Lines 记录每个请求和模型延迟，同一请求用 `correlation_id` 联查，异步任务另有 `task_id`。应用日志写入 `/opt/logs/{appname}/{yyyy-MM-dd}-{序号}.log`，按 UTC 日期或单文件 20 MiB 切分，每天从 0 开始。Compose 按环境持久化到 `backend/logs/app/<环境>/`，日志查看器仅返回当前应用和环境的记录。生产直接运行镜像时[显式挂载日志](documents/Agent开发操作手册.md#生产配置与离线交付)。Team 委派和并行步骤共用请求时限，各组件分别限制工具调用次数。排查同名工具时，在 DEBUG 日志或本机追踪中按 `component_id` 和 `tool_name` 核对调用方。

在所选 `backend/app/config/<环境>.env` 设置独立的 `AGENT_TRACE_API_KEY`，按需开启 `AGENT_LOG_VIEWER_ENABLED=true` 和 `AGENT_TRACE_OVERVIEW_ENABLED=true`。重启后从首页进入「日志与观测」，按日期、请求 ID 查[原始日志与调用时间轴](documents/日志与可观测性规范.md#追踪查看页)。两项查看默认关闭，均可独立于运行调试和正文采集使用。

注册公开入口或接入普通 `/api/` 路由后，开发和测试环境默认开启[元数据追踪](documents/日志与可观测性规范.md#本机追踪与查询)，生产环境默认关闭。`AGENT_TRACE_ENABLED` 控制总开关，`AGENT_TRACE_SAMPLE_RATE` 按运行采样，取值 0 到 1，默认 1。总开关关闭、采样率为 0 或两类入口都为空时不建库。

没有请求 ID 时，在 `backend/` 执行 `uv run --locked python -m app.core.trace_report --profile dev --list --sort slowest --limit 5`，用返回的 `trace_id` [定位具体环节](documents/日志与可观测性规范.md#本机追踪与查询)。同一服务版本有多个部署时，可用 `AGENT_REVISION` 和 `AGENT_CONFIG_REVISION` [标记构建与配置](documents/日志与可观测性规范.md#版本对照)。

[内容级追踪](documents/日志与可观测性规范.md#内容级追踪)需要注册公开入口并额外设置 `AGENT_CONTENT_TRACE_ENABLED=true`。正文写入 `backend/logs/traces/<环境>-content.db`，可用 `AGENT_TRACE_DB_URL` 改为 PostgreSQL。只有单独设置 `AGENT_TRACE_API_KEY` 才开放正文查询。令牌可查看该库中的全部记录。关闭采集并重启后，已有记录仍留在库内，按[保留期](documents/日志与可观测性规范.md#容器与存储)另行清理。

在 `service.ready` 核对 `trace_enabled`（元数据）和 `content_trace_enabled`（内容）。按请求 ID 找到 `run.finished` 确认最终结果。调用树保留中间错误，恢复成功的运行仍计为成功。

## 5. 开发和交付

### Agent ID

ID 以小写字母开头，单词由小写字母或数字组成，用单个下划线分隔。前后端和评测工具共用[命名规则与保留字](backend/app/resources/agent_id.json)。`secret`、`secrets`、`credentials` 会使同名页面或评测文件命中凭据过滤规则，已列为保留名称。`secret_review` 这类完整名称可用。

注册入口 JSON 路由优先使用 `/api/<id>`。自定义路径使用原文，支持中文，避免预先编码。须避开平台及框架保留的根路径和子路径，包括 `/app`、`/console`、`/home`、`/api/v1`、`/metrics`、`/traces` 和 `/trace_session_stats`。例如 `/api/metrics` 可用，`/metrics/report` 会被拒绝。调试台以 ID 区分同名入口。

`<id>` 表示公开入口标识。一个项目可以只发布一个入口，内部复用多个成员、函数和技能。

1. 选择 `agents/`、`teams/` 或 `workflows/` 中的单文件或业务包，把定义加入[注册表](backend/app/registry.py)的 `ENTRIES`。
2. 按需打开[运行调试](#页面与接口命名)，重启后端并刷新入口。需要专用展示时才添加 `frontend/src/features/<id>.feature.tsx` 或 `<id>/index.tsx`。自定义同源路径时同步[代理配置](frontend/README.md#自定义接口代理)。
3. 补齐[接口验收](tests/integration/smoke.py)和[页面预期](frontend/tests/previewCases.ts)。完整开发、调试和部署流程见[操作手册](documents/Agent开发操作手册.md)。

### 资源交付范围

开发包从 Git 提交导出。下表中的文件随源码提交，独立服务保留相对路径。扩展名使用小写。

| 位置 | 用途 | Docker 交付方式 |
| --- | --- | --- |
| `backend/app/agents/<id>/prompt.md`、`backend/app/teams/<id>/prompt.md` | 项目指令 | 与业务包同路径复制到镜像 |
| `.agents/skills/` | 开发技能的 `SKILL.md`、`agents/openai.yaml`、`references/*.md` 和 `assets/*.svg` | 不进入构建上下文和运行镜像 |
| `backend/app/skills/<技能名>/SKILL.md` | Agno 运行时技能 | 仅交付技能说明 |
| [backend/app/resources/](backend/README.md) | 非敏感 JSON、YAML 规则和字典 | 保留在 `/app/app/resources/` |
| [openai.example.yml](backend/app/config/openai.example.yml) | 只随源码提供空密钥样例 | 私有模型配置通过[可选编排](deploy/compose.openai.yaml)只读挂载，镜像内不含配置文件 |
| [frontend/src/](frontend/README.md#业务资源) | 业务代码导入的 JSON、图片和字体 | 由 Vite 打入页面或生成资源文件 |
| `frontend/public/`（按需创建） | 可公开访问的静态资源 | 按相对路径发布到 `/home/`，固定文件名复用前重新校验 |
| [三处测试目录](tests/README.md#测试数据交付) | 合成的测试数据与夹具 | 不进入构建上下文和运行镜像 |

真实凭据、业务原文、个人配置和依赖目录不参与交付。资源文件名避开 `*.env*`、`*.local.*`、`credentials.*`、`secret.*`、`secrets.*` 及隐藏目录和 `secrets/`。新增文件类型时同步核对 [Git 忽略规则](.gitignore)、[独立服务清单](scripts/new_service.py) 和 [Docker 白名单](.dockerignore)。

### 独立服务

需要单独部署时，在根目录执行 `uv run python scripts/new_service.py <短名>`。请用真实短名替换带尖括号的参数。短名以小写字母开头，可含小写字母、数字和分词用的短横线，最长 40 个字符。

生成的 `services/agent-<短名>-service/` 继承当前源码、配置样例、测试和文档，重名会中止。脚本同步设置项目名、AgentOS ID、前端包名、镜像标签与归档名。正式开发先按[独立服务初始化](documents/Agent开发操作手册.md#独立服务初始化)迁出，再建库。

### 定向验收

按用户确认的交付范围选择检查。对必交入口重复传入 `--expect-entry <ID>`，例如 `uv run python -m tests smoke --preflight --expect-entry <ID>`。预检只核对清单、路径与[写入隔离](tests/README.md#写入隔离)。执行真实样例前，在 `Sample` 声明只读或提供隔离检查。空项目无需填写 ID 或样例。

| 任务 | 目录 | 定向命令 |
| --- | --- | --- |
| 后端契约、执行与观测 | `backend` | 按[后端命令表](backend/README.md#按修改选测试)选择文件。新增入口验证 `tests/test_registry.py` 和对应的业务用例 |
| 离线 JSON 评测 | 根目录 | [准备独立用例](tests/README.md#离线评测)后执行 `uv run python -m tests eval <id>`，查看通过数、耗时和有效吞吐量。用例互相独立时可加 `--concurrency 2` |
| 最终交付与基准对比 | 根目录 | 按[手册步骤](documents/Agent开发操作手册.md#交付验收与基准对比)核对使用方结果，按需执行[端到端 Benchmark](tests/README.md#端到端-benchmark) |
| 前端类型、契约、流式处理、页面和构建 | `frontend` | 按[定向检查](frontend/README.md#定向检查)选择对应 Vitest 文件、类型检查或构建命令 |
| 当前项目跨端登记 | 根目录 | 安装前端依赖后执行 `uv run --project backend --locked python -X utf8 -m tests check tests.scaffold.test_delivery.DeliveryTest.test_current_project` |
| 手册示例端到端验收 | 根目录 | [手册完整演练](tests/README.md#手册完整演练)，含 Vite、离线评测、本机追踪与容器页面 |
| 原生表单运行 | `backend` | 在入口用例中分别核对普通与流式结果。`platform` 对原生接口只比对清单 |
| 测试边界检查 | 根目录 | `uv run python scripts/check_boundaries.py --no-dialog` |
| 冒烟判定回归 | 根目录 | `uv run python -m tests check tests.integration.test_smoke` |
| 历史资源与上传契约 | 根目录 | 用[迁移验收](tests/README.md#迁移验收)记录旧版基线并与新版比较 |
| 容器冒烟检查 | 根目录 | 启动容器后执行 `uv run python -m tests smoke --check-page` |
| 部署页面验收 | 根目录 | [准备浏览器](tests/README.md#本机平台验收)并启动容器后执行 `uv run python -m tests platform --check-page`，验证空页面或已接入的每个入口。已开放查看时按[追踪验收](documents/Agent开发操作手册.md#开启追踪查看时的部署验收)提供临时令牌。加 `--screenshots` 保存页面基线 |
| 离线镜像归档 | 根目录 | 按[打包准则](documents/Docker打包准则.md)构建并核对镜像 ID，成功后只上传 `dist/agno-starter.tar` |

慢任务可给 `smoke`、`platform` 或 `eval` 增加 `--run-timeout 45`，单位为秒。各层的[验收等待时间](tests/README.md#本机平台验收)和服务端执行时限分别设置。评测中断时按用例的 `correlation_id` 查日志，定位慢调用时可查看[本机追踪的阶段汇总](documents/日志与可观测性规范.md#本机追踪与查询)。

离线镜像采用 legacy Docker archive 格式，顶层包含 `manifest.json`。打包要求 Docker 服务端版本不低于 1.11.2，构建脚本同时生成 SHA-256 校验文件和验证报告。详见 [Docker 打包准则](documents/Docker打包准则.md)。
