# 中航 Agent 开发包

使用 Agno 开发单 Agent、Team、Workflow 和组合应用。调试台根据后端注册表展示可运行入口。默认 `dev + local`，空项目无需模型密钥或数据库。

拿到 PRD 后，先按[选型指南](documents/需求分析与架构选型指南.md)确定执行方式、权限与验收标准，确认后再开发。

[开发操作手册](documents/Agent开发操作手册.md) · [接入已有平台](documents/Agent开发操作手册.md#接入已有平台) · [项目文件树](#项目文件树) · [协作规范](AGENTS.md) · [文档索引](documents/README.md) · [English](README.en.md)

## 1. 拉取与启动

### 获取源码

<!-- service-source:start -->

首次验证 SkillHub M0 时，在同一个空父目录中完整克隆脚手架和[技能仓库](https://github.com/zhouyuanxinand/agnoTempSkills/tree/feat/skillhub-m0)。两个仓库都选择 `feat/skillhub-m0`，保留完整历史以便恢复旧锁。克隆后跳过建库步骤，按 [SkillHub 本地接入](#skillhub-本地接入)同步和验证。

```sh
git clone --branch feat/skillhub-m0 https://github.com/zhouyuanxinand/agnoTemp.git
git clone --branch feat/skillhub-m0 https://github.com/zhouyuanxinand/agnoTempSkills.git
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

Linux 或 macOS 解压后如丢失可执行权限，先执行 `chmod +x .githooks/pre-commit build_.sh deploy/entrypoint.sh`。按[测试工作包说明](tests/README.md)审阅并启用钩子。确认文件清单中只有源码、文档和示例配置后再暂存。以下命令也会为 Windows 首次建库记录脚本的可执行权限。

```sh
git add -- .
git update-index --chmod=+x .githooks/pre-commit build_.sh deploy/entrypoint.sh
git diff --cached --check
git diff --cached --stat
```

确认检查通过且没有真实配置、凭据或构建产物后，执行 `git commit -m "Initial project"`。本地练习不需要配置远端。

</details>

使用 Codex 开发时，打开 `git rev-parse --show-toplevel` 输出的项目根目录，新建会话并[核对四个开发技能](#开发助手技能)。

### Docker 快速启动

需要 Docker 和 Compose 2.24.0 及以上。以下命令在仓库根执行。

```sh
docker compose config --quiet
docker compose up --build --wait --wait-timeout 100
docker compose ps
```

打开[调试台](http://127.0.0.1:7777/home/index.html)。首次启动显示「尚未接入 Agent」，[健康检查](http://127.0.0.1:7777/api/health)返回 `status=ok`，未开启鉴权时 [入口清单](http://127.0.0.1:7777/api/v1/catalog)返回 `[]`。这是可用的空项目。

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

打开 [Vite 调试台](http://127.0.0.1:5173/home/) 或 [FastAPI 文档](http://127.0.0.1:7777/docs)。Vite 默认将 API 请求转发至 `127.0.0.1:7777`。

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
│   │   ├── tools/       显式绑定的工具、按需历史与分页
│   │   ├── skills/      Agno 运行时只读技能
│   │   ├── harness/     执行时限、共享预算、输出校验与运行统计
│   │   ├── api/         HTTP、鉴权、运行控制、AG-UI 与步骤事件
│   │   ├── models/      本地、Azure、OpenAI 兼容适配与调用统计
│   │   ├── core/        请求契约、配置读取、日志与本机追踪
│   │   ├── config/      各环境与模型的配置样例
│   │   └── resources/   环境默认值与前后端共用的命名规则
│   └── tests/          后端测试、pytest 与覆盖率配置
├── frontend/           React、TypeScript 与 Ant Design 6
│   ├── src/
│   │   ├── app/         应用入口、主题和语言
│   │   ├── api/         HTTP、AG-UI 与步骤流
│   │   ├── features/    入口清单与可选展示组件
│   │   ├── pages/       调试台
│   │   ├── components/  共用界面组件
│   │   ├── hooks/       连接和运行状态
│   │   └── styles/      页面样式
│   └── tests/          前端测试
├── tests/              联调、迁移验收、离线评测、打包与边界检查
│   └── quality/        SkillHub 离线证据、失败回放与版本验证
├── deploy/             Nginx、容器入口及可选的模型配置和追踪库挂载
├── scripts/            环境预检、服务生成、边界检查与镜像归档
├── skillhub/           固定本地 Git 提交的技能校验与同步
├── skills.yaml         项目选用清单，配套 skills.lock 与 skills.snapshot
├── .agents/skills/     Codex 项目技能
├── documents/          选型指南、开发手册、日志规范与 Docker 打包准则
├── .codex/             Codex 写入前检查
├── .githooks/          Git 提交前检查
├── .github/workflows/  测试边界、开发包、依赖一致性和关键路径回归
├── .forgejo/workflows/ 自建仓库的等价回归（Gitea/Forgejo Actions）
├── AGENTS.md           跨端协作规范
├── README.md           技术规范与启动说明
├── Dockerfile          镜像构建
├── compose.yaml        本地编排
└── build_.sh           镜像构建、导出与校验
```

[后端分包](backend/README.md) · [前端分包](frontend/README.md) · [平台测试](tests/README.md)

### SkillHub 本地接入

在 macOS 或 Linux 上，按[获取源码](#获取源码)准备两个同级目录。以下命令从脚手架根目录执行，使用 uv 和 Python 3.13，后端依赖锁定 Agno 2.5.5。CLI 只读取 `../agnoTempSkills` 的本地 Git 对象，不自动联网或跟随分支升级。独立服务需先迁出，再准备同级来源。

模板随附受管副本。[项目锁](skills.lock)固定在 `7c258b5a764ea3ee19fac42951501dcb14b41eda`，首次同步恢复三个 1.0.0 包。技能分支当前的 `task-context` 已升到 1.0.1，保留初始锁可验证不同项目独立升级与回退。若同步显示 `unchanged`，说明已安装的文件与锁一致。

```sh
uv sync --project backend --locked
source backend/.venv/bin/activate
git -C ../agnoTempSkills cat-file -t 7c258b5a764ea3ee19fac42951501dcb14b41eda
python -m skillhub sync --frozen
python -m skillhub check
python -m skillhub list --kind runtime --capability history-recall
python -m tests selfcheck --group tools
```

`cat-file` 应显示 `commit`。在同一个终端运行以下命令可检查技能仓索引、预览上下文技能的升级并演练[单包与双项目测试](tests/README.md#开发自检)。预览保留项目锁，演练使用临时副本和独立缓存。示例中的技能仓提交为 `0eecbcb`，两端校验器和共用样例需一致。

```sh
(cd ../agnoTempSkills && python index.py && python -m unittest discover -s tests)
python -m skillhub update runtime/task-context --ref 0eecbcb8b0d88c5043be22d85dfca226195930be --dry-run
python -m tests.scaffold.skillhub_e2e
```

同步校验来源、完整包、目录索引和宿主契约。离线用 `sync --frozen --offline`，缺包时恢复同级本地源并重新冻结同步。`check` 只做本地诊断，输出 `local-only source=unverified`，核对完整锁结构、清单、投影文件、快照及可用接口。版本须为三段十进制数字，各段除零本身外不带前导零。本地自洽仍可能与来源不符。固定源验收请用 `python -m skillhub check --ref <独立评审的技能仓完整提交>`，从同级 Git 对象重建整份锁并核对安装，成功输出 `source=fixed-ref verified`。不要从待验锁中提取验收值。该检查不写锁或缓存，缺源即失败。入口实际效果另用自检验证。缓存、暂存区和事务日志位于本机 `.skillhub/`，中断后保留该目录，在下一次命令自动恢复。每个目录独立原子切换，多目录靠日志回退，升级期间暂停读取并在完成检查后重启消费者。并发写入会被拒绝。

列表中的 `desired`（兼容字段 `selected`）来自当前清单，`locked` 和 `locked_version` 来自锁。`installed` 仅在磁盘投影与受管快照相符时为 true，缺失为 false，冲突或无法核对为 null。`drift` 表示该项意向、锁与磁盘不一致，另看项目级 `manifest_drift`、`snapshot_drift`。缺锁时用 `list --ref <完整提交>`，锁及相关漂移字段为 null。`version` 只指 `catalog_ref` 对应的目录版本，显式指定来源不会切换安装。新增意向不在该目录时仍列出 ID 并标记 `in_catalog=false`，版本为 null。

维护者按 `list` 的用途、排除场景、负责人、示例及工具要求选包。编辑 `skills.yaml`（采用 JSON 兼容的 YAML 子集），执行 `python -m skillhub lock --ref <完整提交>`，审核输出。单项升级先用 `python -m skillhub update runtime/task-context --ref <完整提交> --dry-run`，复核后去掉预览参数，只生成候选锁。连带变化须另加 `--include-related`。删除选项后重新锁定。再同步、检查并提交清单、锁、快照及受管副本，来源和锁变更需非作者复核。保留三项开发规范技能，避免手改副本。发生冲突先备份并核对归属，工具不会接管同名手写目录。

回退执行 `python -m skillhub rollback --ref <本项目此前评审的完整提交>`，可加 `--offline`。该命令恢复旧清单、锁和对应副本，无法撤销业务操作。构建前先完成同步与检查。Docker 中间阶段复核快照及运行期摘要，最终镜像仅复制所选运行期指令，手写目录留在工作区。容器不拉取仓库。

开发技能的 `SKILL.md` 可按相对路径直接引用同包 `references/`、`assets/` 下的单层 Markdown 和纯文本文件。同步保留这些文件并校验摘要，助手按需读取。运行期只安装 `SKILL.md`，不接受独立资料或资料链接。两端按 Agno 2.5.5 使用的 PyYAML 解析描述，含冒号空格、井号注释或类似布尔值的文本须整体加引号，如 `description: "查询: 结果 #1"`。

### SkillHub 可选验证

保留模板的 M0 三包锁。根目录激活后端锁定环境后，可直接按需运行以下三组。无参数自检仍只跑原八组。详见[判定规则与双仓演练](tests/README.md#skillhub-可选验证)。

```sh
python -m tests selfcheck --group skill-effectiveness
python -m tests selfcheck --group badcase-replay
python -m tests selfcheck --group release-verification
```

若要给开发助手安装对应指引，先在隔离副本把所需的 `development/skill-effectiveness`、`development/badcase-replay` 或 `development/release-verification` 加到 `skills.yaml`，按上节用完整来源提交锁定、复核差异并冻结同步。可单选。三个开发包从 1.0.1 起需要 `offline-selfcheck` 和对应的 `selfcheck-<组名>`。宿主基线 `945a2e8` 缺这三组，旧开发包 1.0.0 只检查通用能力，会被该宿主接受。遇到缺项请恢复配套版本并执行 `python -m tests selfcheck --help` 确认组名，再运行目标组。同步和检查只说明安装兼容。

### 开发助手技能

项目根目录同时包含 [AGENTS.md](AGENTS.md#按任务读取开发技能)、[`.agents/skills/`](.agents/skills/)、`backend/` 和 `frontend/`。未建库时单独打开前后端子目录，可能缺少根目录规范和技能。请在根目录新建会话，打开技能列表（Codex CLI 可输入 `/skills` 或 `$`），核对以下四项。

| 技能 | 使用时机 |
| --- | --- |
| [agno-architecture](.agents/skills/agno-architecture/SKILL.md) | 分析 PRD，提出方案、验收标准和成本风险，等待用户确认 |
| [agno-entry-development](.agents/skills/agno-entry-development/SKILL.md) | 确认后接入 Agent、Team 或 Workflow，联调并验证最终效果 |
| [agno-frontend-design](.agents/skills/agno-frontend-design/SKILL.md) | 确认后设计 React 与 Ant Design 6 页面，按契约展示运行与交付状态 |
| [agno-selfcheck](.agents/skills/agno-selfcheck/SKILL.md) | 选择[离线自检组](tests/README.md#开发自检)，验证协议、工具与最终交付 |

首次练习在临时副本中核对[技能识别](documents/Agent开发操作手册.md#验证-codex-项目技能)，再直接提交 PRD，省略技能名。按[选型确认](documents/Agent开发操作手册.md#先确认架构)检查实际读取记录。只补充需求时继续分析，用户明确确认后再按范围开发。

只读阶段无需安装依赖。已备好工具时可用 Python 3.13 执行 `python -B scripts/check_env.py`。确认后完成[环境准备](documents/Agent开发操作手册.md#准备开发环境)和[空项目验证](documents/Agent开发操作手册.md#验证空项目)，再接入首个入口。

服务端另行[绑定运行时技能](documents/Agent开发操作手册.md#按需接入工具与技能)。可按业务启用[按需上下文](backend/README.md#按需上下文)和[整次运行预算](backend/README.md#整次运行预算)，均默认关闭。`task-context` 与 `bounded-investigation` 可独立选用，权限、隔离和额度由宿主代码执行。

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

默认开发环境使用 `local`，无需密钥。注册 Agent 后可选择云模型。

| 提供方 | 后端配置 |
| --- | --- |
| `openai` · OpenAI 兼容 Chat Completions | 将[配置样例](backend/app/config/openai.example.yml)复制为同目录的 `dev.openai.local.yml`，核对 `base_url`、`model`，填写 `api_key`，重启后端。无需设置模型环境变量。参见[百炼接入与容器挂载](documents/Agent开发操作手册.md#接入-openai-兼容接口) |
| `azure` · Azure OpenAI | 在对应环境的 `.env` 中设置 `MODEL_PROVIDER=azure`、`AZURE_OPENAI_ENDPOINT`、`AZURE_OPENAI_DEPLOYMENT_NAME`、`AZURE_OPENAI_API_VERSION`、`AZURE_OPENAI_API_KEY` |

模型密钥仅由后端读取。服务令牌 `AGENT_API_KEY` 单独设置，仅允许无空格的可打印 ASCII 字符，生产至少 32 位。`AGENT_RUN_TIMEOUT_SECONDS` 控制整个 HTTP POST 执行的时限，开发和测试默认关闭，生产默认 90 秒。可设置大于 0 且不超过 110 的秒数，或使用 `off` 关闭。模型单次请求仍受 `MODEL_TIMEOUT_SECONDS` 限制。部署细节见[操作手册](documents/Agent开发操作手册.md#生产配置与离线交付)。

## 4. 接口契约

| 可用时机 | 接口 | 用途 |
| --- | --- | --- |
| 启动后 | `GET /api/health` | 状态、环境、模型提供方、是否需要令牌 |
| 启动后 | `GET /health`、`GET /api/v1/catalog` | 存活检查、调试台公开入口清单 |
| 启动后 | `GET /agents`、`GET /teams`、`GET /workflows` | 各类顶层组件的原生清单 |
| 非生产环境 | `GET /docs`、`GET /openapi.json` | 当前实例的接口文档与契约 |
| 注册后 | `POST /api/<id>` | JSON 请求，返回通过输出校验的对象 |
| Agent 或 Team | `POST /api/<id>/agui` | AG-UI 消息与 SSE 事件流 |
| Workflow | `POST /api/<id>/events` | 与 JSON 接口相同的请求体，返回步骤进度与最终结果 |
| 可取消的运行 | `POST /{agents\|teams\|workflows}/<id>/runs/<run_id>/cancel` | 需本次运行的控制凭证，202 表示已受理 |
| 注册后 | `POST /agents/<id>/runs`、`/teams/<id>/runs`、`/workflows/<id>/runs` | Agno 原生表单接口 |

空注册表只装配 FastAPI 和平台接口。注册后重启后端即可启用 AgentOS。JSON 的 `text`、原生表单的 `message` 和 AG-UI 的每条用户正文去除首尾空白后均限 1 至 6000 个 Unicode 码点。JSON 还支持可选的 `biz_id`，扩展字段需在请求类中[实现输入映射](documents/Agent开发操作手册.md#扩展-json-请求字段)。

默认不开放依赖 AgentOS 数据库的历史查询、会话、记忆、评测、指标和追踪接口。知识库接口需要带内容存储的知识实例。执行接口可独立使用，开启[本机追踪](documents/日志与可观测性规范.md#本机追踪与查询)也不会公开数据库。

平台 JSON 在输出不合规时返回 502。发送响应头前，执行超时返回 504，未处理异常返回 500 和请求 ID。流式调用需核对[完成事件与输出契约](backend/README.md#输出校验与失败处理)。

配置服务令牌后，访问受保护接口使用 `Authorization: Bearer <令牌>`。健康检查和调试台静态资源可公开访问。内网 HTTP 可用合成数据调试，生产或传输令牌、业务正文时使用 HTTPS。

调试台的「请求示例」展示基础请求体和运行能力。扩展字段按 OpenAPI 中对应的 POST 接口填写。长编号按字符串传输，避免浏览器舍入。切到 AG-UI 时只发送正文。运行或等待取消期间不可刷新入口。「停止接收」、浏览器超时或网关返回未标明原因的 504 后，先查日志再决定是否重试。详见[运行控制](backend/README.md#单次运行控制)。

长时间等待且能保持连接时，优先使用 AG-UI 或步骤流。心跳维持连接，执行总时限仍然生效。Workflow 超时后不再启动下一顶层步骤。普通[步骤失败与重试策略](documents/Agent开发操作手册.md#步骤失败与重试)由用户按场景决定。平台只提供前台运行。需要断线续传、跨进程查询或重启恢复时，先确认[后台任务方案](documents/Agent开发操作手册.md#单次运行与后台任务)。

展开[运行诊断](documents/日志与可观测性规范.md#调试台运行诊断)核对连接、耗时、运行结果和错误码。「复制诊断」只包含本次运行的元数据。用请求 ID（`X-Correlation-ID`）查找请求，用运行 ID（`X-Run-ID`）核对 `run.finished`。步骤流按 `stepId` 区分同名步骤。流式请求即使返回 HTTP 200，也要确认完成事件与输出校验。

默认记录耗时、用量和调用次数，不建追踪库。Team 委派和并行步骤共用请求时限，各组件分别限制工具调用次数。排查同名工具时，在 DEBUG 日志或本机追踪中按 `component_id` 和 `tool_name` 核对调用方。

注册公开入口后，可在当前环境配置 `AGENT_TRACE_ENABLED=true`，重启后按需[查看单次追踪和汇总指标](documents/日志与可观测性规范.md#本机追踪与查询)。`AGENT_TRACE_SAMPLE_RATE` 控制采样比例，范围为 0 到 1，启用时默认采集全部运行。

## 5. 开发和交付

### Agent ID

ID 以小写字母开头，单词由小写字母或数字组成，用单个下划线分隔。前后端和评测工具共用[命名规则与保留字](backend/app/resources/agent_id.json)。`secret`、`secrets`、`credentials` 会使同名页面或评测文件命中凭据过滤规则，已列为保留名称。`secret_review` 这类完整名称可用。

业务路由优先使用 `/api/<id>`。自定义路径使用原文，支持中文，避免预先编码。须避开平台及框架保留的根路径和子路径，包括 `/metrics`、`/traces` 和 `/trace_session_stats`。例如 `/api/metrics` 可用，`/metrics/report` 会被拒绝。调试台以 ID 区分同名入口。

`<id>` 表示公开入口标识。一个项目可以只发布一个入口，内部复用多个成员、函数和技能。

1. 选择 `agents/`、`teams/` 或 `workflows/` 中的单文件或业务包，把定义加入[注册表](backend/app/registry.py)的 `ENTRIES`。
2. 重启后端，在调试台刷新入口。需要专用展示时才添加 `frontend/src/features/<id>.feature.tsx` 或 `<id>/index.tsx`。自定义同源路径时同步[代理配置](frontend/README.md#自定义接口代理)。
3. 补齐[接口验收](tests/integration/smoke.py)和[页面预期](frontend/tests/previewCases.ts)。完整开发、调试和部署流程见[操作手册](documents/Agent开发操作手册.md)。

### 资源交付范围

开发包从 Git 提交导出。下表中的文件随源码提交，独立服务保留相对路径。扩展名使用小写。

| 位置 | 用途 | Docker 交付方式 |
| --- | --- | --- |
| `backend/app/agents/<id>/prompt.md`、`backend/app/teams/<id>/prompt.md` | 项目指令 | 与业务包同路径复制到镜像 |
| `.agents/skills/` | 开发技能的 `SKILL.md`、`agents/openai.yaml`、`references/` 和 `assets/` 下的 `.md`、`.txt`，自有技能另保留 `assets/*.svg` | 不进入构建上下文和运行镜像 |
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

| 任务 | 目录 | 定向命令 |
| --- | --- | --- |
| 健康检查、空注册表、鉴权 | `backend` | `uv run --locked pytest -q tests/test_http.py` |
| 单次运行控制、标识和取消 | `backend` | `uv run --locked pytest -q tests/test_control.py` |
| 请求关联、日志脱敏和本机追踪 | `backend` | `uv run --locked pytest -q tests/test_observability.py tests/test_tracing.py` |
| 修改 Agent 命名或注册 | `backend` | `uv run --locked pytest -q tests/test_agent.py tests/test_registry.py` |
| Team、Workflow 和组合调用 | `backend` | `uv run --locked pytest -q tests/test_composition.py` |
| 工具、技能与执行时限 | `backend` | `uv run --locked pytest -q tests/test_capabilities.py tests/test_harness.py` |
| 离线 JSON 评测 | 根目录 | [准备独立用例](tests/README.md#离线评测)后执行 `uv run python -m tests eval <id>`，查看通过数、耗时和有效吞吐量。用例互相独立时可加 `--concurrency 2` |
| 最终交付与基准对比 | 根目录 | 按[手册步骤](documents/Agent开发操作手册.md#交付验收与基准对比)核对使用方结果，按需执行[端到端 Benchmark](tests/README.md#端到端-benchmark) |
| 修改调试台入口 | `frontend` | `pnpm test tests/agents.test.ts tests/Workbench.test.tsx` |
| 当前项目跨端登记 | 根目录 | 安装前端依赖后执行 `uv run --project backend --locked python -X utf8 -m tests check tests.scaffold.test_delivery.DeliveryTest.test_current_project` |
| 手册示例端到端验收 | 根目录 | [手册完整演练](tests/README.md#手册完整演练)，含 Vite、离线评测、本机追踪与容器页面 |
| 修改前端契约和交互 | `frontend` | `pnpm test tests/contracts.test.ts tests/Workbench.test.tsx` |
| 修改分片处理 | `frontend` | `pnpm test tests/stream.test.ts` |
| 前端测试类型 | `frontend` | `pnpm run typecheck:tests` |
| 生产前端构建 | `frontend` | `pnpm run build` |
| 调试台 `/home` 跳转和静态文件 | `backend` | 构建前端后执行 `uv run --locked pytest -q tests/test_ui_assets.py` |
| 测试边界检查 | 根目录 | `uv run python scripts/check_boundaries.py --no-dialog` |
| 冒烟判定回归 | 根目录 | `uv run python -m tests check tests.integration.test_smoke` |
| 历史资源与上传契约 | 根目录 | 用[迁移验收](tests/README.md#迁移验收)记录旧版基线并与新版比较 |
| 容器冒烟检查 | 根目录 | 启动容器后执行 `uv run python -m tests smoke --check-page` |
| 部署页面验收 | 根目录 | [准备浏览器](tests/README.md#本机平台验收)并启动容器后执行 `uv run python -m tests platform --check-page`，验证空页面或已接入的每个入口。加 `--screenshots` 保存页面基线 |
| 离线镜像归档 | 根目录 | 按[打包准则](documents/Docker打包准则.md)构建并核对镜像 ID，成功后只上传 `dist/agno-starter.tar` |

慢任务可给 `smoke`、`platform` 或 `eval` 增加 `--run-timeout 45`，单位为秒。各层的[验收等待时间](tests/README.md#本机平台验收)和服务端执行时限分别设置。评测中断时按用例的 `correlation_id` 查日志，定位慢调用时可查看[本机追踪的阶段汇总](documents/日志与可观测性规范.md#本机追踪与查询)。

离线镜像采用 legacy Docker archive 格式，顶层包含 `manifest.json`。打包要求 Docker 服务端版本不低于 1.11.2，构建脚本同时生成 SHA-256 校验文件和验证报告。详见 [Docker 打包准则](documents/Docker打包准则.md)。
