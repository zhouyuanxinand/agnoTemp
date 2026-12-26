# 平台测试工作包

项目只有三处测试目录。测试可以调用正式模块，正式模块不得反向引用测试。提交时将用例、模拟、夹具、快照和测试专用配置放在对应位置。

| 目标 | 位置 | 适合放入的内容 |
| --- | --- | --- |
| 平台验收 | [integration/](integration/) | 注册清单与样例一一对应、HTTP 与流式结果一致、部署页面和静态资源 |
| 质量评测 | [evals/](evals/) | 单入口 JSONL 比对、按需核验最终交付、汇总通过数与耗时 |
| 镜像交付 | [packaging/](packaging/) | 构建中止、保留旧包、legacy 目录、逐层校验、损坏归档 |
| 开发环境与服务模板 | [scaffold/](scaffold/) | 手册示例、工具版本与失败提示、Git 忽略规则、团队钩子保留、本机资料排除、名称替换与拒绝覆盖 |
| 协作机制 | [governance/](governance/) | 写入前的模拟补丁、暂存区、拒绝、超时和单次授权 |
| 后端 | [backend/tests/](../backend/tests/) | pytest 用例、服务夹具、模型模拟、HTTP 和页面集成 |
| 前端 | [frontend/tests/](../frontend/tests/) | Vitest 配置、测试类型、DOM 模拟、SSE、契约、React 交互与浏览器验收 |

## 测试数据交付

将合成数据放在 `tests/`、`backend/tests/` 或 `frontend/tests/`，例如 `tests/integration/data/events.jsonl`、`backend/tests/data/catalog.json`、`frontend/tests/browser.json`。独立服务支持小写的 `.json`、`.jsonl`、`.yaml`、`.yml`、`.csv`、`.txt`。提交后数据随开发包交付，三处测试目录都不进入 Docker 构建上下文。JSONL、CSV 和 TXT 夹具保留原始换行，便于复现分片与换行问题。

检查[资源交付范围](../README.md#资源交付范围)时，运行 `tests.scaffold.test_template`。用例在临时仓库分别验证 `.gitignore` 和 `export-ignore`，后者使用已登记到临时索引的合成文件。独立服务对比生成前后的文件集合，单独核对启动入口、团队钩子和技能文件。Docker 用例由 BuildKit 导出实际可复制的合成文件清单，无需拉取基础镜像。没有 Linux 容器引擎时该用例跳过，交付前应在可用环境补验。

## 开发自检

SkillHub 离线回归在项目根用后端锁定环境运行 `python -m tests check tests.scaffold.test_skillhub`。完整双仓演练要求同级本地来源保留固定提交，依次执行 `python -m tests.scaffold.skillhub_baseline`、`python -m tests.scaffold.skillhub_e2e`。前者计时脚本复制，后者在独立临时项目与隔离缓存中计时冻结同步，均以 tools 自检结束为终点。不得加 `-O`。开发助手需另开会话复核显式、自然语言、无关和相似任务，预设各项目各一次，正例须命中、两类负例均不误选。模拟路由与真实触发单列。

安装后端开发依赖和前端冻结依赖后，在根目录用后端 Python 3.13 执行。使用 uv 时可改用 `uv run --project backend --locked python -m tests selfcheck`。只执行显式列出的探针和入口专属用例。业务工具须先提供隔离的离线实现，local 模型不能阻止自定义工具联网或写入。

```sh
python -m tests selfcheck
python -m tests selfcheck --group tools
```

| 组名 | 验收内容 |
| --- | --- |
| models | 本地模型和 Azure、OpenAI 兼容模拟传输，含切换、用量与异常 |
| inputs | 请求字段校验、实际映射、原生与 JSON 差异、后端入口专属用例 |
| tools | 工具授权与副作用、共享预算、上下文隔离和旧页压缩 |
| errors | 超时、取消、并行清理 |
| outputs | 结构化结果、别名、分片、错误和终态校验 |
| workbench | 前端契约、AG-UI 与 Workflow 字段差异、流式解析和入口专属用例 |
| delivery | 复用离线评测器和下载反例，验证 JSON 通过但最终文件不可用时会失败 |
| project | 在临时源码副本启动免令牌 local 后端，自动选择本机端口并执行接口和组件联调，结束后关闭 |

按[手册](../documents/Agent开发操作手册.md)在临时副本完成 first_line 后，执行 `python -m tests selfcheck --group project --entry first_line`，追加该入口 JSONL 核对。改变其中一条预期后应看到失败用例和退出码 1。空模板不加 --entry，验收空清单和接入引导。参数错误返回 2，检查失败返回 1 并标出失败组，成功返回 0。交付组验证检查机制，实际业务文件与写入仍需按[最终交付验收](#最终交付验收)编写独立断言。自检不自动触发容器、线上推理或发布。

### SkillHub 可选验证

从根目录用 Python 3.13 和后端锁定环境运行。支持 macOS 和 Linux，版本验证另需 Git 和支持目录原子交换的临时文件系统。可用 `uv run --project backend --locked python` 代替 `python`。只执行指定组，不需要 pnpm、端口、API 密钥或真实服务。

```sh
python -m tests selfcheck --group skill-effectiveness
python -m tests selfcheck --group badcase-replay
python -m tests selfcheck --group release-verification
```

每行的 `actual` 是样本判定。证据完整且满足目标为 PASS，明确违约为 FAIL，缺必需证据为 UNKNOWN。对照 `expected` 后才得到断言结果，例如 `expected=UNKNOWN actual=UNKNOWN` 表示正确识别缺证。汇总按断言计数。空跑、关键步骤缺失、全未知、样本判错、缺依赖或平台不支持均不能验收。退出 0 只说明这组探针符合预期，1 表示失败或未能验证，2 表示参数错误。按首个问题的 `case`、`step`、期望、实测和 `next` 排查。输出限合成标签和摘要，不打印句柄、私有输入或工具响应。

- **生效证据**　[采集器](quality/effectiveness.py)在宿主 `observe_run` 中显式读取锁定的 `runtime/task-context`，比对清单、安装快照、包摘要、实际投影摘要和 Agno 返回的正文摘要。仅装开发包时，由测试驱动显式读取 `development/skill-effectiveness`，不把开发包注入 Agno。所选包缺文件时停止。适配器用运行、调用、尝试、工具、目标句柄、页码、回执 ID 和阶段顺序核对同次分页。业务结果另查 `run.finished` 与合成末页内容。完整观测确认未加载或未执行判 FAIL，仅有候选或缺动作日志判 UNKNOWN。找不到本次回执为 UNKNOWN，冒用异次回执为 FAIL。关闭技能也能读到同一结果。单对实测不推断自动选择和普遍提升。

  每条证据只记录一次尝试。执行器在发起时分配 `attempt_id`，超时后即使沿用同一逻辑动作 `call`，重试也要换新编号。适配器保留原编号，不能按回执到达顺序补填。`attributed` 先比对内嵌与池内同号回执的已知字段，再按 `run + invocation + call + attempt_id` 精确筛选，再核对工具、目标、页码和回执 ID。仅有旧回执或必要标识缺失（含旧格式缺少尝试编号）判 UNKNOWN。新旧回执并存只核本次，明确将旧回执传给 `assess` 冒充本次、同次有冲突或明确执行失败均判 FAIL。回执由本机分页适配器收到工具响应后签发，进程内保留独立登记。一个尝试只签发一次，重复交付会撤销首单并在本进程保留冲突，之后单交成功件也不能确认。取消未交付不签发，重试必须更换尝试号。未签发编号判 UNKNOWN，借号、同号异文、同次重复、内嵌冲突与拒绝判 FAIL。池独立核验，缺动作时不借用池证。超时演练只对只读分页工具启用，首个协程暂缓交付，超时后重试完成才释放旧回执，不重发外部写入。

  在发起调用前保留独立的 `PageRequest`，核对预定工具、目标和页码。动作和回执彼此相符也不能替代此项。先检查已知摘要冲突、参数偏离和明确拒绝，再判断其余证据是否齐全。

- **失败回放**　[合成录制](quality/replay_cases.jsonl)与[独立核验规则](quality/replay.py)分开维护。CLI 在运行旧策略前，按事前声明的 `PLANS` 检查起始目标、完整响应序列、输入字段及修复预期。扩展用例时同时评审独立计划和 JSONL。变更录制时不能用它覆盖基准。每轮从零次查询、零次通知开始，策略只见当前查询的目标和响应。通知仅在内存中记账。

  多步导出协议从 0 秒开始，每轮最多查两次。一次查询和其决策占两个步骤。原失败必须在第 1 步查到 pending，随后第 2 步立即尝试通知并被拒绝，原因为 premature。仅允许该轮保留一条供修复轮使用的 ready。修复轮先等待，5 秒时第 3 步收到 ready，第 4 步通知一次并获准。另有立即就绪、等待超时、未知状态三个单轮对照。未声明的剩余响应、额外动作、次数或顺序漂移均失败。首个失配会给出步骤、脱敏字段名和原因，输入值与未知键名不进入诊断。缺字段与显式 null 分别显示 missing 和 null，均不能证明必需证据已取得。等待时明确记录无通知对象的 null 是合法值。协议状态字符串 unknown 只在预定的未知状态对照中触发复核。

  `compare(old, new, failure, goal, *, plan=None, detailed=False)` 接收两份（条件、事件序列、终态或汇总）。用 `plan=ExportPlan(事前目标, ("pending", "ready"))` 核实原失败与修复。省略计划时只能确认两轮目标一致，无法证明目标符合外部记录。用 `detailed=True` 获取字段级定位。只忽略事件顶层的随机 `event_id` 和采集时刻 `observed_at`，保留虚拟时间、业务顺序和尝试。单轮核查用 `check_trace`。紧凑映射只支持固定零库存的一次查询和一次决策，核对同一目标下 allow 改为 reject。它无法证明真实请求、时序、重试或外部交付。其他协议、任意长度的原始轨迹及混用两种格式均不能通过。

- **版本一致性**　[演练](quality/release.py)在临时 Git 仓生成两个合成版本，调用真实 lock、update、sync --frozen、check 和离线 rollback。预定 A 默认 2.0.0 → 2.0.1 → 2.0.0，B 始终 2.0.0。矩阵分列事先策略、绑定版本和独立 Git 来源版本。回退断源时沿用断源前从固定 Git 树读出的包，逐项核对进程内独立留存的来源摘要。手工注入或改写预读对象不能代替来源证明。消费者只实测名称和正文摘要，不返回版本号，标为 consumer_version=UNKNOWN。缺少独立来源的本地绑定不能证明版本。生效组仅验证显式调用与结果，断源时版本证明单列 UNKNOWN。空白或错型身份只算缺证，明确拒绝和冲突优先。每个会话保留创建时的 Agno 消费者，用相同会话身份读取正文和 BriefHistory 检查点。基线先有存量会话，每阶段各建一个并复测全部旧会话，共 18 格。回退后升级期创建的 A 会话仍用 2.0.1。缺旧缓存时应拒绝并保持现场，恢复缓存后另验真正回退。版本冲突停止，未决动作只查合成账本，不自动重发。回退无法撤销已生效操作。此策略只适用于探针，未验证分布式缓存、持久队列或生产会话。

**双仓复验**　保留本机完整宿主历史（含 `945a2e8`）、模板三包锁、完整技能 Git 仓及 tar。默认从同级 `agnoTempSkills` 只读取得指定提交。技能仓位于其他目录时可加 `--source <本机仓库路径>`。以下三条配对命令分别适用于持有对应候选对象的开发副本。

```sh
python -m tests check tests.quality.test_quality tests.quality.test_evidence
python -m tests.quality.paired --ref ab57423f6e88e64f60f2566f718e3875d1f85caf
python -m tests.quality.paired --ref 0b0c42796f224cdbb8f69af5fda54a3606df3311
python -m tests.quality.paired --ref 9ff105dfb396101219de766ef322d81c3ff5977c
```

[配对脚本](quality/paired.py)在临时副本复核原锁、旧宿主逐包拒绝、逐包单装及六包组合。写锁前先从指定提交的 Git 文件独立读取各自版本并计算完整包摘要，核对安装快照、投影和正文。0b0c427 中生效和回退指引为 1.0.2，回放指引为 1.0.1。9ff105d 仅将生效指引升至 1.0.3。单装生效组还要核对显式读取的提交、版本及正文摘要。缺包、错版、包摘要不符或正文漂移均应拒绝。同名自检都要实际执行。24 条选用样例由人工转写为合成条件，宿主计算判定后再核对答案和步骤。重试次数是题设数据。9 条拒选计入样例库存，33 条输入另做离线标签对照。实际自动选择、首动作前正文和执行仍须另开助手会话验证。脚本不执行来源仓代码。参考阿里云 Agent Handbook 的 [Q46](https://github.com/aliyun/ai-agent-handbook/blob/d7ba32eaa08dd084920e7c14bc7b1394a6288b18/problems/q46-skill-evidence.md)、[Q41](https://github.com/aliyun/ai-agent-handbook/blob/d7ba32eaa08dd084920e7c14bc7b1394a6288b18/problems/q41-replay.md) 和 [Q50](https://github.com/aliyun/ai-agent-handbook/blob/d7ba32eaa08dd084920e7c14bc7b1394a6288b18/problems/q50-rollback-state.md)。

## 离线评测

在 `tests/evals/<id>.jsonl` 中为指定入口编写独立的合成用例。入口 ID 遵循[共享命名规则](../README.md#agent-id)。每行包含唯一的非敏感用例 `id`、对象型 `input` 和 `expected`。从仓库根执行 `uv run python -m tests eval <id> --port 7777`。只接受免令牌的本机 `local` 服务，严格比较 JSON 对象，区分布尔值和数值。空数据、重复 ID、请求失败或结果不符时返回非零退出码。参见[手册示例](../documents/Agent开发操作手册.md#离线评测示例)。

默认串行，每条只执行一次。慢任务可加 `--run-timeout 45`，按秒调整 POST 的套接字等待时间，范围 1 到 3600，默认 10。健康检查、清单和其他 GET 仍使用 10 秒。服务端执行时限独立配置。

确认输入、输出位置和交付检查互相独立后，使用 `--concurrency 2` 同时调度多条用例。客户端并发上限为 1 到 16，空位释放后再取下一条，单条样本不会被复制。共享同一个文件、会话或外部状态的用例保持串行。

遇到请求或交付检查异常时停止续发，逐条报告异常和其余在途请求的结果，最终以非零状态退出。中断批次不计算完整吞吐量，不自动重发。每条评测 POST 都预先生成 `X-Correlation-ID`。未收到响应头时也可用输出的 `correlation_id` 查服务日志。若查不到记录，先核对请求是否到达和实际写入状态。

命令行汇总标为“仅 JSON”。每条从发出 POST 前计到读完并核对响应，批次从第一条开始计到最后一条核验结束，排除健康检查和清单查询。通过用例报告耗时中位数，没有通过项时显示“无”。有效吞吐量按通过数除以批次秒数计算，失败和未验证都消耗批次时间。[联查请求](../documents/日志与可观测性规范.md#本机追踪与查询)时仅显示 32 位小写十六进制标识。

## 最终交付验收

先确认谁用什么方式接收成果，为每个必验项选取独立证据。运行成功只证明入口完成了约定的执行。涉及外部结果时，以使用方能观察到的最终状态判定。[Anthropic 的 Agent 评测方法](https://www.anthropic.com/engineering/demystifying-evals-for-ai-agents)

| 交付对象 | 验证终点 | 应能发现的失败 |
| --- | --- | --- |
| 结构化结果或页面 | 独立预期与实际 JSON、可见内容相符 | 格式正确，关键值错误或预览仍是上次结果 |
| 下载或导入 | 用指定客户端打开或导入最终下载件，核对必要内容 | 两版字节一致，使用方仍拒绝读取 |
| 工具写入或跨步骤任务 | 独立读取目标状态，核对归属、值与次数 | 返回成功但未写入、重复执行或只完成中间步骤 |

JSON 就是最终成果时直接使用 `eval`。有额外必验项且响应可精确比对时，在项目的 `tests/integration/` 用例中调用 [evaluate](evals/evaluation.py) 并传入 `verify_delivery`。先比对 JSON，通过后才调用 `verify_delivery(request, case_id, result)`。报告列出 JSON 耗时和交付检查耗时，单条与整批计时都包含交付检查。用例 ID 对应独立预期，`request` 复用本机连接规则。只读取测试指定的固定路径，不跟随模型提供的地址。用例数据不加载代码。Python 调用可传 `run_timeout=45` 和 `concurrency=2`，开启并发时回调需支持多线程。

检查返回 `True` 表示验证通过，`False` 表示失败，缺少客户端或待人工复核时返回 `None`。后两项都阻止本次验收通过。检查抛出异常则停止批次，只报告用例 ID 和异常类型。需要动态任务 ID、异步等待或外部系统时，直接在项目集成测试中核对实际终态，保留原有鉴权与超时。按[手册步骤](../documents/Agent开发操作手册.md#交付验收与基准对比)运行[下载用例](integration/test_migration.py)，可复现两个版本都交付了无效文件的情况。

涉及工具写入时，在 `backend/tests/entries/` 用内存夹具或隔离存储独立核对前置条件、实际写入值和次数，拒绝时应无写入。只约束必要顺序，允许独立查询交换次序。禁止用模型回复或日志计数代替状态断言。

从 `backend/` 运行 `uv run --locked pytest -q tests/test_composition.py::test_local_tool_effects_match_across_protocols`。这个[通用探针](../backend/tests/test_composition.py)让模型固定回复成功，分别检查 JSON、原生表单、原生流和 AG-UI 是否先校验本次值，再恰好写入一次。无需注册业务入口。

在 `backend/` 按需选择以下离线用例，用合成工具核对实际效果与运行记录。

| 验收目标 | `uv run --locked pytest -q` 后追加的用例 |
| --- | --- |
| 参数约束、未绑定与未审批时零写入 | `tests/test_capabilities.py::test_tool_constraints_apply_before_effects tests/test_capabilities.py::test_unavailable_or_unapproved_tool_never_writes` |
| Team 委派与 Workflow 并行步骤在超时后退出 | `tests/test_harness.py::test_deadline_stops_delegated_and_parallel_workers` |
| 超时后不交付结果、不启动下一顶层步骤 | `tests/test_harness.py::test_late_step_cannot_publish_success` |
| 主动取消只影响所属运行 | `tests/test_control.py::test_cancelling_a_team_only_drains_its_own_workers` |
| 同名工具的调用方、组件限额、日志与本机追踪的用量及脱敏 | `tests/test_tracing.py::test_delegated_tool_metrics_and_owner` |

## 端到端 Benchmark

复杂任务、迁移或有性能指标时使用。先冻结输入、验收规则、预算和计时终点。新旧版本复用同一批用例，按用例 ID 配对，隔离每次运行的状态。保留成功样例和能复现已知问题的反例。[火山引擎 AgentKit 评测](https://docs.volcengine.com/docs/agentkit/whatisareview?lang=zh)

| 记录项 | 比较口径 |
| --- | --- |
| 条件 | 两端提交、用例版本、环境、模型及参数、权限、并发数、轮数、冷启动或预热。标明唯一计划改变的变量及无法控制的差异 |
| 质量 | 先报必验项通过数和总数，列出错误、遗漏、待人工复核、未验证和不适用项。缺少必要证据不能宣称交付通过 |
| 时间 | 分清首响应、首 Token、完整 JSON、可见预览和最终交付。按约定终点记录逐条耗时与中位数，比较两端均通过的配对样本，同时披露失败、超时和中断 |
| 成本 | 真实推理另行授权。按供应商 usage 记录调用与重试、输入、输出及缓存用量，子项不重复累加。缺失标未知，离线结果不折算云费用 |
| 负载 | 有并发要求时，记录执行槽、排队和整批起止时间。有效吞吐量为通过约定终点的任务数除以批次实际时长，包含失败消耗的时间 |

命令只自动报告各自覆盖的指标。记录范围时区分请求成功和任务交付，批次计时采用首个请求开始至最后一个结束的口径。[EvalScope 指标说明](https://evalscope.readthedocs.io/zh-cn/latest/user_guides/stress_test/quick_start.html)

按同一组样本分别测串行和预期并发数。对照通过率、有效吞吐量和单条延迟，流式调用另看首 Token 耗时。并发上限只描述客户端，服务端有队列时以实际入队和执行时间为准。若吞吐量增长很少而延迟明显升高，先按[模型、工具与步骤](../documents/日志与可观测性规范.md#本机追踪与查询)排查，再决定是否增加并发。[vLLM 在 X 上对照吞吐量与首 Token 延迟的实例](https://x.com/vllm_project/status/2107934571014836375)

小样本保留逐条读数，不推断生产容量。按用例 ID 定位异常样本，有[请求关联 ID](../documents/日志与可观测性规范.md#调试台运行诊断)时联查脱敏记录。区分入口错误、交付失败和验证环境问题，再把最小合成反例留在对应测试目录。[Sahil 在 X 上的失败分析实践](https://x.com/sahkho/status/2131060530592829854)

## 在根目录运行

使用 uv 和 Python 3.13。按本次变更选命令，`check` 必须给出具体模块或用例。

本机执行容器入口脚本的用例需要 Bash 5.1 及以上，脚本用到了关联数组和 `wait -n -p`。直接启动 Python 服务或使用 Compose 启动镜像不要求宿主机升级 Bash。

- Linux 和 macOS 的预检会提示 Bash 版本。用 `bash --version` 核对，版本过低时将新版 Bash 所在目录放到当前终端的 `PATH` 前面。
- Windows 预检跳过 Bash。[入口测试](packaging/test_build.py)通过 `git.exe` 定位同一 Git 安装目录下的 `bin/bash.exe`。在对应的 Git Bash 中运行 `bash --version`，版本过低时更新 Git for Windows。单独调整其他 Bash 的 `PATH` 不会改变测试使用的解释器。

```sh
uv run python -m tests check tests.governance.test_boundaries
uv run python -m tests check tests.integration.test_smoke
uv run python -m tests check tests.evals.test_evaluation
uv run python -m tests check tests.packaging.test_build
uv run python -m tests check tests.packaging.test_docker_archive
uv run python -m tests check tests.scaffold.test_template
uv run python -m tests check tests.scaffold.test_environment
```

只检查后端或前端时，按[后端命令表](../backend/AGENTS.md)和[前端命令表](../frontend/AGENTS.md)选择文件。失败后先复现具体用例，修复后复验所在文件。保留断言和超时，只有明确的依赖变化才扩大验证范围。未经用户本轮明确要求不跑无筛选全量。

后端覆盖率目标为 80%，按[后端测试说明](../backend/README.md)选择文件并启用 `--cov`。记录用例范围和分支覆盖结果。

### 本地复现 GitHub Actions

[Scaffold checks](../.github/workflows/boundaries.yml) 在拉取请求和推送到 `main` 时运行。先检查测试边界、源码包和独立服务中的四个开发技能，再验证空项目、实际注册清单、组合调用、执行限制、工具、日志脱敏、本机追踪和[手册示例](../documents/Agent开发操作手册.md)。技能检查核对文件与元数据，不调用模型。[自动选择和确认流程](../documents/Agent开发操作手册.md#先确认架构)需在 Codex 会话中验证。

GitHub、Forgejo 和本机共用 [CI 用例清单](ci.py)。[工作流测试](governance/test_boundaries.py)独立检查关键用例。即使选中整个文件或模块，也会检查指定的 pytest 顶层函数是否存在、unittest 用例是否能加载。前端按文件核对。`ci` 每次只运行指定组，单个文件或用例仍用 `check`、pytest 或 Vitest。下面按工作流顺序列出命令，按变更选择需要的组。

| 组名 | 核对内容 |
| --- | --- |
| `governance`、`archive`、`standalone` | 测试隔离与工作流、源码包、独立服务和开发技能 |
| `platform` | 自检命令、环境与锁文件、Compose 变量解析、Nginx、协议、迁移、离线评测、构建失败保护与 Docker 归档校验 |
| `registry` | 注册、路由、输入映射与实际清单 |
| `protocols` | 空项目、鉴权、结构化输出、AG-UI 与原生流终态 |
| `runtime` | 上下文与共享预算、配置、OpenAI 兼容和 Azure 模拟传输、组合执行、工具、运行控制与可观测性 |
| `workbench` | 前端组件、请求契约、流式事件和代理 |
| `current`、`handbook` | 当前入口联调、手册示例测试和构建 |

工作流使用 Ubuntu、Git、Python 3.13、uv、Node.js 22 和 pnpm。从项目根目录用 Bash 执行。Windows 可用 Git Bash。若本机 Python 版本不同，在以 `python -X utf8` 开头的命令前加 `uv run`，由根目录 `.python-version` 选择 3.13。

```sh
python -X utf8 scripts/check_boundaries.py --no-dialog
python -X utf8 -m tests ci governance
python -X utf8 -m tests ci archive
python -X utf8 -m tests ci standalone
python -X utf8 -m tests ci platform
uv run --project backend --locked python -m tests check tests.scaffold.test_skillhub tests.quality.test_quality
python -X utf8 -m tests ci registry
python -X utf8 -m tests ci protocols
python -X utf8 -m tests ci runtime
corepack enable pnpm
(cd frontend && pnpm install --frozen-lockfile)
python -X utf8 -m tests ci workbench
if [ -d backend/tests/entries ]; then uv run --directory backend --locked pytest -q tests/entries; fi
if [ -d frontend/tests/entries ]; then (cd frontend && pnpm test tests/entries/); fi
uv run --project backend --locked python -X utf8 -m tests ci current
uv run --project backend --locked python -X utf8 -m tests ci handbook
```

以上分组无需启动 Docker 引擎。`ci platform` 检查平台测试工具，使用 `docker compose config` 和合成令牌验证环境选择、裸键、变量引用和显式空值。Compose 不可用或版本低于 2.24.0 时跳过这些解析用例。`platform --port <端口>` 连接真实服务。`git hook run pre-commit` 仅检查暂存区。

前端步骤在子目录运行，Corepack 会读取 `frontend/package.json` 中固定的 pnpm 版本。`ci current` 运行 `test_current_project`，用当前交付源码启动隔离的免令牌 `local` 服务，复用工作区前端依赖执行 `platform`。原生清单、公开清单、`SAMPLES` 和 `previewCases` 的 ID 必须一致，包括使用通用 JSON 展示的入口。零业务时验证空清单和调试台引导页。

新增入口的接口测试放在 `backend/tests/entries/test_*.py`，前端契约和组件测试放在 `frontend/tests/entries/*.test.ts(x)`。GitHub 和 Forgejo 在目录存在时分别运行这两组用例。已有项目要把入口测试纳入这一步，需移入对应目录并调整相对导入。只在有测试时创建目录。

慢任务可给 `test_current_project` 设置环境变量 `AGENT_TEST_RUN_TIMEOUT=45`，CI 在仓库变量中设置同名秒数。它只向本次 `platform` 传递 `--run-timeout 45`，不改服务配置。省略或留空时沿用快检时限。单次等待可设为 1 至 3600 秒，联调子进程仍限 300 秒，CI 作业仍限 15 分钟。耗时超过这些限制时，单独运行[本机平台验收](#本机平台验收)。

`ci handbook` 在临时副本中从手册提取示例，先验证接口与注册清单，再执行前端类型检查、契约测试、构建和组合调用。首次运行需下载依赖。手册中的 shell 代码只检查复验步骤，不会执行。

维护手册时保留代码块起始行的 `example` 和 `file` 标记，例如 `python example=agent file=backend/app/registry.py`。`agent`、`extension`、`composition`、`eval` 分别标记单入口、请求扩展、组合示例和评测数据。目标路径须符合[演练用例](scaffold/test_handbook.py)的文件清单。扩展练习按 Python 语法树查找唯一的入口常量，允许类型标注、多行声明和不同的空格。标题和说明可自由调整。

### 手册完整演练

在干净脚手架中按[本机平台验收](#本机平台验收)准备浏览器，启动 Docker，确认开发环境预检通过。从仓库根执行下列命令。它包含手册的构建和示例测试，无需为同一次演练重复构建。

```sh
uv run python scripts/check_env.py --require-docker
uv run --project backend --locked python -X utf8 -m tests check tests.scaffold.test_delivery.DeliveryTest.test_handbook_deployment
```

完整演练只在临时副本登记手册中的四个入口，使用独立端口。依次验证 Vite 代理、接口与 React 联调、串行与并发 JSONL 评测、响应头与日志及 SQLite 追踪联查、按协议分组的阶段汇总。记录入口清单与 multipart 基线，再构建独立 Compose 项目，对比两端契约并核对入口和分块缓存策略、网关与应用日志的关联、413 拒绝记录、部署页面及容器退出码 0。结束时清理本次副本、容器、网络与项目镜像。演练使用内置 `local` 模型，不复制本机密钥。日常 CI 只运行上面的定向检查。

部署阶段失败时，先看失败步骤和原始异常。清理前会查询容器状态和退出码，并从最近 80 行日志中倒序提取 `service.start_failed` 或 `run.finished` 对应的首个已知[内部错误码](../documents/日志与可观测性规范.md)。只输出错误码，不回显日志原文。诊断命令失败时保留原始失败，清理失败时另行提示项目名。需要保留现场时，按[手动部署步骤](../documents/Agent开发操作手册.md#容器部署)复现。

### 自建仓库的工作流

[自建仓库工作流](../.forgejo/workflows/ci.yml)在 Gitea 或 Forgejo 上执行同一组检查。通过 uv 调用 Python，优先使用运行器已有的 pnpm。运行器负责检出源码，需预装 Git 2.36+、uv 0.11+、Bash 5.1+ 和带 Corepack 的 Node.js 22。uv 按根目录的 `.python-version` 选择 Python 3.13。请按运行器标签设置 `runs-on`，Gitea 项目将工作流放在 `.gitea/workflows/`。调整分组选择器时修改 [ci.py](ci.py)。重命名关键用例时同步更新[工作流测试](governance/test_boundaries.py)中的独立清单。新增分组或调整执行顺序时，同步两份工作流和本地复现步骤。

### 本机平台验收

按[快速启动](../README.md)启动免令牌的 `local` 服务。命令从项目根目录执行，默认端口为 7777，其他端口加 `--port`。按目标选一条即可。脚手架默认未注册 Agent，健康检查和空清单仍必须通过。

| 目标 | 命令 | 范围 |
| --- | --- | --- |
| 只验接口 | `uv run python -m tests smoke` | Python 标准库检查原生清单、公开入口、HTTP JSON 与 AG-UI 或步骤流 |
| 验收静态资源 | `uv run python -m tests smoke --check-page` | 另查入口 HTML、脚本、样式及 React、Ant Design、契约分块的引用和响应类型，不执行页面脚本 |
| Vite 代理联调 | `uv run python -m tests platform --port 5173` | 接口检查加 [jsdom 组件联调](../frontend/tests/Workbench.live.test.tsx)，使用当前源码 |
| 部署验收 | `uv run python -m tests platform --check-page` | 接口、静态资源、组件联调及[部署页面浏览器测试](../frontend/tests/Workbench.deployed.test.ts) |

可选 `platform --screenshots` 包含 `--check-page`。部署页面在填写样例、执行入口之前保存 1280×720、320×844、390×844 三个视口下的整页图。浏览器按 `zh-CN`、UTC 和 1 倍缩放打开。每次新建 `dist/screenshots-*/`，其中 `environment.json` 记录平台、浏览器版本、语言、时区、像素比、浏览器时间和首页响应的 HTTP 日期。品牌文字存在时还记录其实际字体。HTTP 日期以 UTC 表示，容器本地时区须另查。仅限合成数据，初始页也可能包含业务名称和示例。截图不进入交付包，视觉差异需人工核对。

默认快检保留接口请求的 10 秒套接字超时，以及组件和浏览器原有的等待时间。慢任务可加 `--run-timeout 45`（1 至 3600 秒），只调整 POST 的套接字超时和 `platform` 等待单次运行响应与结果的时间。传输中的数据和心跳会重置套接字的空闲计时。健康检查、清单、静态资源、[浏览器自身时限](../frontend/README.md#入口能力与连接)和服务执行预算保持不变。验收超时不代表服务端已停止，重试前先查 `run.finished`。

`platform` 运行前先在 `frontend/` 执行 `pnpm install --frozen-lockfile`。部署验收还会在执行命令的机器上依次尝试 Playwright 管理的 Chromium、已安装的 Chrome 和 Edge。没有可用浏览器时，在 `frontend/` 执行 `pnpm exec playwright-core install chromium`，再回到根目录。离线环境提前准备浏览器。启动失败会返回非零退出码。

`smoke --check-page` 检查 `application-name` 元数据（`Agno Agent Workbench`）、React 挂载节点 `#root`、入口与分块。`/home/index.js` 须由 `script type="module"` 引入，`/home/index.css` 须由 `link rel="stylesheet"` 引入。只有预加载链接会验收失败。页面标题、描述和 Agent 名称可独立调整。

`platform` 核对前后端注册清单。空项目验证接入指引和连接状态，不调用模型。注册后逐条运行每个入口的[页面样例](../frontend/tests/previewCases.ts)，分别核对流式和 JSON 请求的结果。

`smoke` 和 `platform` 校验首尾运行 ID。AG-UI 还须回传本次线程 ID，消息按 `messageId` 开始、传递分片并结束。清单声明 `step-id` 时，每个 Workflow 步骤都必须有标识。所有步骤结束后只能发送一条最终结果。收到 `RUN_ERROR`、跨运行事件、重复或缺失边界时验收失败。

`platform --check-page` 串行执行组件联调和浏览器用例。浏览器打开目标端口的 `/home/index.html`，检查 320 和 390 像素宽度下的页面溢出，并对每条样例用两种协议核对请求路径、预览、JSON 和流式完成事件。每次运行还会核对请求头、响应头和诊断查询命令中的关联 ID。该检查不访问追踪库。目标设备上的布局和键盘体验仍需人工确认。

已注册入口的浏览器用例按入口 ID、协议和样例序号报告“提交至预览核验”耗时。计时包含 Playwright 点击、等待和可见内容检查，不含后续切换标签、诊断检查或下载后使用。复用同一请求，空项目没有运行读数。

在 [previewCases.ts](../frontend/tests/previewCases.ts) 用业务 ID 登记页面样例。`text` 是原始输入，定制组件第一条对应调试台默认示例。浏览器先直接提交默认值，再清空并点击「填入示例」执行流式调用。两次都核对换行统一为 LF 的草稿和去除两端 Unicode 空白后的请求正文。附加参数 `fields` 用于 HTTP JSON 和 Workflow 步骤流。

Workflow 的 `steps` 按固定的完成顺序列出步骤名，覆盖完整运行。完成顺序不固定时省略此字段。浏览器复用此次 POST 的步骤流，对照最近 64 组事件中每个步骤的开始或完成状态、编号和名称，核对项不包含心跳。

| 展示方式 | `expected` | `visible` 和可选的 `absent` |
| --- | --- | --- |
| 通用 JSON | 独立填写完整对象，额外字段、缺失字段或数值类型变化均失败 | 按预览中的 JSON 文本片段匹配，包含嵌套字段值，排除旁边的步骤列表 |
| 定制组件 | 可指定需核对的关键字段 | 按完整行匹配，忽略行首尾空白，保留行内连续空格 |

浏览器对每条样例执行 HTTP 和流式两种调用，分别核对预览和 JSON。默认两种调用的结果须一致。带参数的 HTTP JSON 和只传正文的 AG-UI 若有差异，用 `stream` 单独声明流式结果的完整 `expected`、`visible` 和可选 `absent`。涉及判断时覆盖正反例，详见[开发手册](../documents/Agent开发操作手册.md#登记页面验收预期)。

在 `frontend/` 执行 `pnpm test tests/agents.test.ts` 可检查定制组件、默认输入、样例和代理规则。`test_current_project` 与 `platform` 还会检查真实清单中每个入口的 JSON 与流式路径能否命中开发和预览代理，覆盖通用页面。路径按原文登记，传输时自动编码。同名入口通过 ID 选择并核对展示名。新增[自定义接口](../frontend/README.md#自定义接口代理)后先通过 Vite 联调，再做容器验收。

`smoke` 在调用前比对 `/api/v1/catalog`、三种原生清单与 [SAMPLES](integration/smoke.py)。每个公开入口都要登记合成输入，`Sample.expected` 使用独立填写的完整字典，比较时区分布尔值与数字。用 `Sample.json_path` 和 `stream_path` 指定非默认路径，用 `fields` 提交附加 JSON 字段。Workflow 用 `stepId` 核对同名步骤配对，存在固定完成顺序时还可设置 `steps`。AG-UI 只接收正文，若与带参数的 HTTP 结果有意不同，单独提供 `stream_expected`。`platform` 还会核对清单能力、页面预期、`/openapi.json` 路由和页面选择器。

在 `backend/` 运行 `uv run --locked pytest -q tests/test_control.py tests/test_harness.py`。核对心跳、取消、后台和恢复请求被拒绝、显式会话库的传递，以及迟到结果被丢弃后只记录一次超时。用例使用合成输入和内存存储，无需配置数据库。浏览器等待时限与事件配对分别在 `frontend/tests/contracts.test.ts`、`frontend/tests/stream.test.ts` 验证。部署页面检查窄屏请求示例、步骤编号和诊断元数据。

短 JSON 可以只含一个文本分片。冒烟检查会拒绝 `RUN_ERROR`、重复开始或完成、缺失或不完整的内容和 JSON 结果不一致。需要验证多分片行为时，使用专门的长样例和接口断言。

## 迁移验收

[迁移命令](integration/migration.py)只读访问 `127.0.0.1` 上的免令牌 `local` 服务，先检查健康状态与公开清单，不跟随跳转。仅用合成数据。在同一份源码目录中分别对旧版、新版执行，按[存储恢复步骤](../documents/Agent开发操作手册.md#存储恢复与上传契约)选取真实存在的稳定资源。

```sh
uv run python -m tests migration --port 17777 --record release1 --get /api/v1/catalog
uv run python -m tests migration --port 18777 --compare release1 --get /api/v1/catalog
```

- `--get` 可重复，使用不含查询参数、片段和凭据的原始路径，顺序保持一致。检查 HTTP 200、非空内容、MIME 类型、长度和 SHA-256。`dist/release1.migration.json` 只保存路径摘要和比对元数据，不覆盖已有基线。
- 迁移一致性与[最终交付验收](#最终交付验收)分别记录。即使摘要相同，也要按约定检查原版和新版交付物能否正常使用。
- `--uploads` 可单独使用。它比较 `/openapi.json` 的 POST、PUT、PATCH 中 multipart 路径、请求体必填标记和表单结构，解析 FastAPI 的顶层组件引用。没有表单时返回失败。它不会发送文件，实际上传须另跑[后端用例](../backend/tests/test_multipart.py)及项目的旧客户端。
- 失败时先按序号核对路径、数据卷和下载字节。契约摘要变化时比对两个版本的 OpenAPI，确认兼容性再更新基线。迁移命令本身的回归可运行 `uv run python -m tests check tests.integration.test_migration`。

## 越界确认

1. **写入前**，团队成员和 Harness 先确认目的目录。移动或复制时同时确认来源和目标。应用外部补丁前需人工审阅全部路径和内容，无法完整识别时按越界处理。遇到测试要写入正式文件、从测试目录移出、正式代码导入测试或混用测试配置时，立即暂停。通过交互弹窗列出路径、拟执行动作、原因和建议位置。只有用户明确同意才可执行所列动作。不得自动选择、缓存同意或另换工具绕过。
2. **执行前**，`python -m tests` 和 `scripts/new_service.py` 检查项目，后端 pytest、前端 `pnpm run dev`、`pnpm test`、`pnpm run build` 各自检查对应工程。`bash build_.sh dist` 检查工作区，Docker 构建阶段独立检查前后端源码和 `backend/pyproject.toml`，运行镜像只复制检查通过的后端源码和项目配置。通过外部编辑器改动后，可在根目录运行 `uv run python scripts/check_boundaries.py`。
3. **提交前**，Git 钩子读取暂存区的文件，检查 Git 识别出的重命名和复制的来源与目标。部分暂存时检查将要提交的那份内容。每次授权只针对当前动作，后续提交或构建仍会重新判断。

交互检查通过 Windows 原生对话框或其他桌面系统的 Tk 窗口确认。默认选“否”。拒绝、关闭、超过 90 秒、无法显示窗口都停止操作。CI、Docker 构建阶段和 `--no-dialog` 模式遇到越界直接失败。将测试移回对应目录，再重新运行原命令。

正式模块中的 `spec_reader.py`、`from .spec_reader import …` 或 `def test_connection()` 可能命中测试标记。若实际表达产品规范或连接探测，建议用 `specification_reader.py` 和 `probe_connection`。已触发时仍须先暂停并取得本次弹窗确认，再改名、同步引用和复验。对外路由及已发布的操作标识须单独核对。真实测试移到测试目录。

### 新克隆启用保护

Git 2.36 及以上可用 `git hook run`。新克隆需自行启用本地钩子；`scripts/check_env.py` 按 Git 实际生效的 `pre-commit` 路径和文件可执行性给出提示。自定义目录请核对是否已接入边界检查。最终用 `git hook run pre-commit` 确认。需要阻止不合格的提交合并时，在仓库规则中将 `boundaries` 和 `starter` 设为必需检查。

先审阅 [Git 钩子](../.githooks/pre-commit)、[Codex 钩子定义](../.codex/hooks.json)、[写入检查](../scripts/codex_boundary.py)和[边界检查](../scripts/check_boundaries.py)。确认 uv 可用，检查机器上是否已有 Git 钩子配置和本地 `.git/hooks/pre-commit`。

```sh
git config --show-origin --get core.hooksPath
git rev-parse --git-path hooks/pre-commit
```

仅当服务根目录就是 Git 仓库根目录、第一条无输出且第二条指向的位置没有现有钩子时执行下列命令。子目录服务使用[多项目仓库](#多项目仓库)的做法。

```sh
git config --local core.hooksPath .githooks
git hook run pre-commit
uv run python scripts/check_boundaries.py --no-dialog
```

已有钩子时保留原配置，把 `uv run python -X utf8 scripts/check_boundaries.py --staged` 接入原有提交前流程，并传递非零退出码。提交前流程和远端检查的范围见[本地复现 GitHub Actions](#本地复现-github-actions)。

使用 Codex CLI 时，在可信 Git 工作区打开 `/hooks`，审阅并信任本仓库的 `PreToolUse` 定义。新定义或变更后需再次审阅。详见 [Codex Hooks](https://developers.openai.com/codex/hooks/)。未信任时钩子不会执行，Harness 仍必须遵守[根规范](../AGENTS.md)的事前确认规则。

### 多项目仓库

在服务目录执行 `git rev-parse --show-prefix`。非空表示当前服务在仓库子目录中。保留父仓库已有的 `core.hooksPath`，从仓库根把下面第二条命令接入已有的提交前流程，传递非零退出码。路径换成实际服务目录。第一条用于单独检查工作区。

```sh
uv run --quiet --directory "services/my-service" python -X utf8 scripts/check_boundaries.py --no-dialog
uv run --quiet --directory "services/my-service" python -X utf8 scripts/check_boundaries.py --staged
```

暂存检查只检查服务内的变更，从 Git 索引按仓库前缀读取将要提交的内容。其他项目由各自的检查负责。跨服务移动仍需核查来源与目标。Codex 钩子默认从 Git 根加载，父仓库接入时需在原有钩子中明确将 `--directory` 指向该服务，保留输入事件与退出码。确认本地钩子可信且能执行。

### 检查范围

写入检查识别 `apply_patch` 和部分直接指定目标路径的 shell 写入或移动。静态检查识别测试文件名、目录、Python 测试类与函数、常用测试框架导入、前端用例与模拟调用。它无法拦截所有外部编辑器、动态拼接路径或任意脚本，也无法判定每段普通业务代码的用途。优先使用可审阅补丁，在执行和提交时再次检查。

后端 [pytest 配置](../backend/tests/pytest.ini)和 [coverage 配置](../backend/tests/.coveragerc)放在 `backend/tests/`。边界检查会识别正式 `pyproject.toml` 中的相关配置节，开发依赖组可正常声明工具包。测试数据也按名称检查，包括 `sample.test.json`、`fixture.json`、`report.mock.csv` 等。`application-test.yml` 和 `config/test.env` 及其样例属于后端运行环境。没有测试标识的普通数据文件需要人工复核用途。
