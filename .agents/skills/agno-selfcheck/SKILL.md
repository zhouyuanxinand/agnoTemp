---
name: agno-selfcheck
description: 在 Agno 脚手架修改输入、工具绑定、模型或输出后运行离线自检，不用于方案选型、线上诊断或部署。
---

# Agno 开发自检与评测

先读取仓库 AGENTS.md 和 tests/README.md。仅在已安装锁定依赖、提供 tests/selfcheck.py 的项目根使用。入口不存在时说明缺项，不能把技能被发现当成检查通过。

1. 按影响执行 `python -m tests selfcheck --group 组名`。整体验收用 `python -m tests selfcheck`。仅在确认业务工具使用隔离的合成数据后运行 project 组及入口专属测试。
2. 换模型选 models 和 outputs。用模拟传输分别核对兼容接口 JSON 与 Azure 结构化输出，检查非法枚举、嵌套字段、流式终态缺失、无用量。不要用模型列表可访问证明真实推理兼容。
3. 改输入选 inputs 和 workbench。用同一正文、两个选项和一个非法值比较实际工具输入。AG-UI 仅带正文，Workflow 步骤流带 JSON 字段。必需选项无法表达时不能声称模式等价。
4. 改工具或成员选 tools 和 errors。检查越权零写入、已写但响应丢失后的回查、并发预占、取消释放、分页跨会话拒绝。用业务侧独立读数核对效果。
5. 交付选 delivery 和 project。已注册且有合成 JSONL 时运行 `python -m tests selfcheck --group project --entry 入口ID`。另有文件或写入时，用 evaluate 的 verify_delivery 独立验证最终状态，加入“接口成功但文件不可用”的反例。仅 JSON 通过不能替代外部验收。
6. 记录失败组、用例、退出码、缺失证据及未覆盖的真实供应商和部署环境。失败先定位原因，不自动重放有副作用的操作。输出报告不附业务原文或令牌。
