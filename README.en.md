# Agno Agent starter

This starter pairs Agno AgentOS with a React, TypeScript and Ant Design 6 workbench. The public registry starts empty. It supports Agents, Teams and Workflows, including Teams inside Workflows. The default local setup needs no model credentials or database.

## Quick start

From the repository root, use Docker with Linux containers and Compose 2.24 or later.

```sh
docker compose up --build --wait --wait-timeout 100
```

Open the [service home](http://127.0.0.1:7777/) and check that the service is ready. In the default setup, [health](http://127.0.0.1:7777/api/health) reports `ok` and [the catalog](http://127.0.0.1:7777/api/v1/catalog) returns `[]`. Stop the service with `docker compose down`.

To debug, set `AGENT_WORKBENCH_ENABLED=true` in the selected backend profile and restart. Open `/console/playground`. The control is off by default and does not change API permissions. Home and diagnostics request only the headers of `/api/v1/catalog` with HEAD. The enabled playground fetches the complete catalog. Pages use browser history. Reserve `/app/` for business pages, `/console/` for platform pages and `/api/v1/` for platform APIs.

## Run controls

The workbench reads the catalog headers `X-Run-Control`, `X-Stream-Features` and `X-Run-Timeout-Seconds`. **Request example** shows the base payload. Check the entry’s OpenAPI schema for additional required fields. Each user text must contain 1–6000 Unicode code points after trimming. Workflow streams pair each step by its run-local `stepId`. Idle SSE connections send heartbeat comments.

Check [field support](backend/README.md#协议与请求字段) before promising the same behavior on every channel. Platform JSON and Workflow step streams share the request mapping. AG-UI and native run forms use their own inputs. Verify native runs directly in both modes. The platform check compares native catalogs only.

**Cancel run** waits for the original response to confirm the outcome. Catalog refresh stays disabled during runs and cancellation. After **Stop receiving**, a browser timeout or an HTTP 504 without `X-Error-Code: RUN_TIMEOUT`, check the gateway and server logs before retrying. **Copy diagnostics** includes only IDs, status, timings and counters. Keep the per-run key in memory and out of logs. See the [control contract](backend/README.md#单次运行控制). For jobs that must survive disconnects or restarts, agree on persistent state, replay and cancellation before implementing [background execution](documents/Agent开发操作手册.md#单次运行与后台任务).

Use AG-UI or Workflow SSE for long waits within one request. Heartbeats keep the connection open. The HTTP deadline applies to all members and parallel steps. A Workflow checks that deadline before starting each top-level step. Agree on [step failures, retries and compensation](documents/Agent开发操作手册.md#步骤失败与重试) with the user for each project. Native forms reject `background=true` with HTTP 400. AG-UI rejects background execution and nonempty `resume` requests with HTTP 422.

Each component has its own tool call limit. Use `component_id` and `tool_name` in [debug logs and local traces](documents/日志与可观测性规范.md#如何读运行指标) to distinguish calls to the same tool. Tool code must check permissions before writing and handle cancellation during cleanup.

## Development

Open the repository root in [Codex, DeepSeek Harness or ZCode](documents/Agent开发操作手册.md#其他开发助手). Check that all three [development skills](README.md#开发助手技能) come from this checkout’s `.agents/skills/`. To check automatic selection, submit a PRD without naming a skill in a fresh session. Check which instructions were read and confirm that implementation waits for your approval. Follow the [walkthrough](documents/Agent开发操作手册.md#先确认架构) to verify backend, frontend and combined tasks. These skills ship with the source and stay outside the Docker build. Agno loads runtime skills from [backend/app/skills/](backend/app/skills/) only when explicitly bound.

For new requirements, compare the [execution options](documents/需求分析与架构选型指南.md) and agree on the design with the user before making changes. Publish top-level entries in [the registry](backend/app/registry.py). The workbench reads `GET /api/v1/catalog` and renders structured JSON without a custom UI. Agents and Teams use AG-UI. Workflows stream step events. See the [composition examples](documents/Agent开发操作手册.md#直接开发-team-或-workflow).

Read-only planning requires no installation. If the tools are already available, use Python 3.13 to run `python -B scripts/check_env.py` without initializing the uv cache. After approval, run `uv run python scripts/check_env.py` in a writable checkout before installing dependencies. For container checks, add `--require-docker`. Unset `APP_ENV` and select `dev`, `test` or `prod` with `SPRING_PROFILES_ACTIVE`. The default is `dev`.

A [plain API](backend/README.md#普通-api) can run without registering an Agent. Even with an empty registry, `prod` requires a separate service token and probes the configured Azure or OpenAI-compatible provider at startup.

For [OpenAI-compatible Chat Completions](documents/Agent开发操作手册.md#接入-openai-兼容接口), copy [openai.example.yml](backend/app/config/openai.example.yml) to `backend/app/config/dev.openai.local.yml`. Set `base_url`, `model` and `api_key` in the private copy and restart the backend. The HTTPS base URL excludes `/chat/completions`. Only the empty template belongs in Git.

Use explicit `KEY=VALUE` assignments in `backend/app/config/<profile>.env`. Compose can resolve bare keys and variable references from the host. Local Python rejects bare keys and malformed statements before applying process overrides and reads variable references literally. To leave the development token blank, write `AGENT_API_KEY=` and unset the same variable in the Python process. Verify `auth_required` at `/api/health`. See [configuration by launch method](README.md#启动方式与配置来源).

For OpenAI-compatible models, follow the [Compose verification steps](documents/Agent开发操作手册.md#验证与部署) to mount the private file read-only, check the provider and verify a clean exit before removing the container.

For a local container using the offline model without authentication, run `uv run python -m tests platform --check-page` after `pnpm install --frozen-lockfile` in `frontend/`. This opens the deployed page and checks either the empty state or each published entry in Chromium, Chrome or Edge. Add `--screenshots` for desktop and narrow browser captures under `dist/`. See the [browser setup](tests/README.md#本机平台验收).

When [migrating a service](documents/Agent开发操作手册.md#接入已有平台), run `uv run python -m tests migration --help` to compare stable resources and upload contracts. Configure `AGENT_DEV_PORT`, `AGENT_PREVIEW_PORT` and optional `API_PROXY_ROUTES` in `frontend/.env`. Use specific business prefixes for extra services. Keep `/api` and reserved routes on `API_PROXY_TARGET`. Mirror extra routes in Nginx. Register fixed API paths before parameters that would match them. In a [shared Git repository](tests/README.md#多项目仓库), keep the existing hook and run the staged check from the service directory.

For slower local runs, append `--run-timeout 45` to `smoke`, `platform` or `eval`. This adjusts test waits only. [Offline evaluation](tests/README.md#离线评测) submits each case once, serially by default. For independent cases, add `--concurrency 2` and compare passing cases per second alongside latency. If the batch stops, check the reported results and look up each unresolved request by `correlation_id` before retrying. Metadata tracing defaults to on in dev and test, and off in production. Run `uv run --locked python -m app.core.trace_report --by-stage` in `backend/` to inspect model, tool and workflow step timings.

Each application writes redacted JSON Lines to `/opt/logs/{appname}/{yyyy-MM-dd}-{index}.log`. Indexes start at zero each UTC day and roll at 20 MiB. Compose persists files under `backend/logs/app/<profile>/`. The log viewer only returns records for the active service and profile. For a direct production run, [mount a dedicated directory](documents/Agent开发操作手册.md#生产配置与离线交付) at `/opt/logs`. Search by `correlation_id` across requests and model calls, then use `task_id` to separate asynchronous work. Review and enable the [Git hooks](tests/README.md) to block local logs, trace databases and private configuration before commits and pushes.

To inspect application logs or sampled metadata, enable `AGENT_LOG_VIEWER_ENABLED` or `AGENT_TRACE_OVERVIEW_ENABLED` in the selected backend environment file, set a separate `AGENT_TRACE_API_KEY` and restart. Both views default to off and work without content collection. Open `/console/logs` or `/console/traces`. A link to `/console/traces/<trace_id>` selects one run. Its log link keeps the trace ID and defaults to the UTC completion date. Use `--protocol http` with `app.core.trace_report` to filter ordinary API calls. Ordinary `/api/` handlers use HTTP spans and can wrap direct SDK calls with `app.models.model_call`. Viewer tokens stay in page memory. Screen durations use seconds for values of at least one second. JSON uses milliseconds.

[Content tracing](documents/日志与可观测性规范.md#内容级追踪) is opt-in. In `backend/app/config/<profile>.env`, enable both `AGENT_TRACE_ENABLED` and `AGENT_CONTENT_TRACE_ENABLED` to store prompts, outputs and tool data. Set a separate `AGENT_TRACE_API_KEY` to allow read access from `/console/content-traces` and trace endpoints. This key grants access to the whole content store. The console lists summaries via `/api/v1/traces/summaries` and fetches the selected tree on demand. The native `/traces` list can still include inputs. Restrict access and manage retention separately. Disabling collection does not delete existing records. Content goes to `backend/logs/traces/<profile>-content.db` or PostgreSQL via `AGENT_TRACE_DB_URL`. Metadata stays in SQLite. Restart after changing settings. For [troubleshooting by request](documents/日志与可观测性规范.md#按请求排查), read the JSON service logs in the backend terminal.

Public workflows reject steps requiring confirmation, user input or a non-default `on_error` policy at startup. See the [workflow constraints](backend/README.md#输出校验与失败处理).

| Task | Guide |
| --- | --- |
| Get started and run both projects | [Setup](README.md#获取源码) · [Backend](backend/README.md) · [Frontend](frontend/README.md) |
| Add the first Agent | [Development, debugging and deployment](documents/Agent开发操作手册.md) |
| Check final outcomes and compare versions | [Delivery checks](tests/README.md#最终交付验收) · [End-to-end benchmarks](tests/README.md#端到端-benchmark) |
| Find where service logs and traces are, match a workbench request ID to them, or open a run's prompts, model outputs and tool calls | [Troubleshooting by request](documents/日志与可观测性规范.md#按请求排查) · [Run diagnostics, timing and trace queries](documents/日志与可观测性规范.md#调试台运行诊断) · [Content-level tracing](documents/日志与可观测性规范.md#内容级追踪) |
| Run targeted tests and enable hooks | [Test guide](tests/README.md) · [Team conventions](AGENTS.md) |
| Export `dist/agno-starter.tar` | [Docker packaging](documents/Docker打包准则.md) |

The [Chinese README](README.md) covers the project layout, configuration and API contracts.
